"""Finding the feeds behind a page address someone pasted."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from xuntu.core.errors import Invalid
from xuntu.library.rss.fetch import fetch_rss_conditional, validate_feed_url
from xuntu.library.rss.parse import RSSHUB_SCHEME, _collapse_ws, parse_feed_payload
from xuntu.library.rss.store import _HF_NON_REPO_ROOTS
from xuntu.library.rss_adapters import adapter_default_title, detect_source_kind
from xuntu.parsing.web_snapshot import WebSnapshotError, validate_public_url

# Discovery: one request for the page plus at most this many guessed feed paths.
DISCOVERY_PROBE_PATHS = ("/feed.xml", "/rss.xml", "/atom.xml", "/feed")
DISCOVERY_MAX_BYTES = 2 * 1024 * 1024
DISCOVERY_TIMEOUT_SECONDS = 8


_FEED_MIME_TYPES = frozenset(
    {"application/rss+xml", "application/atom+xml", "application/feed+json", "application/json"}
)
# First path segments on github.com that are site pages, not an account.
_GITHUB_NON_ACCOUNT = frozenset(
    "about apps collections contact copilot enterprise events explore features issues login"
    " marketplace new notifications organizations orgs pricing pulls search security settings"
    " site sponsors topics trending".split()
)
DISCOVERY_HINT = (
    "没有在这个页面找到订阅源。没有 RSS 的站点可以交给 RSSHub 或 changedetection.io 转成订阅源："
    "填好 RSSHub 实例地址后用 rsshub://<路由> 订阅，或直接粘贴它们生成的订阅地址。"
)


class _FeedLinkParser(HTMLParser):
    """`<link rel="alternate" type="application/rss+xml" href=...>` declarations in a page head."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        rel = set(a.get("rel", "").lower().split())
        mime = a.get("type", "").split(";")[0].strip().lower()
        if tag == "link" and "alternate" in rel and mime in _FEED_MIME_TYPES and a.get("href"):
            self.links.append((a["href"].strip(), _collapse_ws(a.get("title"))))


_GITHUB_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_HF_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
DISCOVERY_MAX_REQUESTS = 1 + len(DISCOVERY_PROBE_PATHS)


def _known_candidates(url: str) -> list[dict[str, Any]] | None:
    """Candidates that need no request at all: built-in adapters, GitHub and Hub accounts."""
    kind = detect_source_kind(url)
    if kind not in ("rss", "openalex"):
        return [
            {
                "feed_url": url,
                "title": adapter_default_title(url, kind) or url,
                "source_kind": kind,
                "reason": "adapter",
            }
        ]
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.path.lower().endswith(".atom"):
        return None  # Already a feed (GitHub tags.atom, a user's .atom, ...): fetch it as is.
    if host in {"github.com", "www.github.com"} and parts:
        if parts[0].lower() == "orgs" and len(parts) >= 2:
            parts = parts[1:2]
        elif parts[0].lower() in _GITHUB_NON_ACCOUNT:
            return None
        if not _GITHUB_ACCOUNT_RE.match(parts[0]):
            return None
        if len(parts) == 1:
            # `/users/` also lists an organisation's public repositories; `/orgs/` 404s on a person.
            api = f"https://api.github.com/users/{parts[0]}/repos?sort=created&direction=desc&per_page=30"
            return [
                {
                    "feed_url": api,
                    "title": adapter_default_title(api, "github_org") or api,
                    "source_kind": "github_org",
                    "reason": "github_org",
                }
            ]
        name = parts[1].removesuffix(".git")
        if not _GITHUB_REPO_RE.match(name) or name in {".", ".."}:
            return None
        repo = f"{parts[0]}/{name}"
        return [
            {
                "feed_url": f"https://github.com/{repo}/{feed}.atom",
                "title": f"{repo} · {label}",
                "source_kind": "rss",
                "reason": f"github_{feed}",
            }
            for feed, label in (("releases", "Releases"), ("commits", "Commits"))
        ]
    if (
        host in {"huggingface.co", "www.huggingface.co"}
        and len(parts) == 1
        and parts[0].lower() not in _HF_NON_REPO_ROOTS
        and _HF_ACCOUNT_RE.match(parts[0])
    ):
        api = f"https://huggingface.co/api/models?author={parts[0]}&sort=lastModified&direction=-1"
        return [
            {
                "feed_url": api,
                "title": adapter_default_title(api, "hf_models") or api,
                "source_kind": "hf_models",
                "reason": "hf_org",
            }
        ]
    return None


def discover_feeds(connect: Callable[[], sqlite3.Connection], url: str) -> dict[str, Any]:
    """Read-only: what could be subscribed for a pasted page; at most 5 requests in all
    (redirects included), each one SSRF-checked."""
    raw = url.strip()
    if raw.lower().startswith(RSSHUB_SCHEME):
        route = validate_feed_url(connect, raw)
        return {
            "input_url": route,
            "candidates": [
                {"feed_url": route, "title": route, "source_kind": "rss", "reason": "rsshub"}
            ],
            "hint": None,
        }
    clean = validate_feed_url(connect, raw)
    known = _known_candidates(clean)
    if known is not None:
        return {"input_url": clean, "candidates": known, "hint": None}

    hops: list[str] = []

    def fetch(target: str, max_redirects: int) -> dict[str, Any]:
        return fetch_rss_conditional(
            target,
            max_bytes=DISCOVERY_MAX_BYTES,
            timeout=DISCOVERY_TIMEOUT_SECONDS,
            max_redirects=max_redirects,
            hops=hops,
        )

    candidates: list[dict[str, Any]] = []
    try:
        page = fetch(clean, 2)
    except WebSnapshotError as exc:
        # The page itself, or a redirect from it, points somewhere private.
        raise Invalid(str(exc)) from exc
    except ValueError:
        page = None
    if page is not None:
        try:
            # Some servers label feeds text/html, so the body decides, not the header.
            parsed = parse_feed_payload(page["body"], page["content_type"])
            candidates.append(
                {
                    "feed_url": page["final_url"],
                    "title": parsed.get("title") or page["final_url"],
                    "source_kind": "rss",
                    "reason": "feed",
                }
            )
        except ValueError:
            links = _FeedLinkParser()
            links.feed(page["body"].decode("utf-8", errors="replace"))
            seen: set[str] = set()
            for href, title in links.links[:8]:
                try:
                    feed_url = validate_public_url(urljoin(page["final_url"], href))
                except ValueError:
                    continue
                if feed_url not in seen:
                    seen.add(feed_url)
                    candidates.append(
                        {
                            "feed_url": feed_url,
                            "title": title or feed_url,
                            "source_kind": "rss",
                            "reason": "link",
                        }
                    )
    if not candidates:
        # Probe where the page ended up, not where it started.
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(hops[-1] if hops else clean))
        for path in DISCOVERY_PROBE_PATHS:
            left = DISCOVERY_MAX_REQUESTS - len(hops)
            if left <= 0:
                break
            try:
                fetched = fetch(origin + path, min(1, left - 1))
                parsed = parse_feed_payload(fetched["body"], fetched["content_type"])
            except ValueError:
                continue
            candidates.append(
                {
                    "feed_url": fetched["final_url"],
                    "title": parsed.get("title") or fetched["final_url"],
                    "source_kind": "rss",
                    "reason": "probe",
                }
            )
            break
    return {
        "input_url": clean,
        "candidates": candidates,
        "hint": None if candidates else DISCOVERY_HINT,
    }
