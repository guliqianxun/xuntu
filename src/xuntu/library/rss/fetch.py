"""Getting a feed over the network: which addresses may be asked, the conditional request, and
OpenAlex."""

from __future__ import annotations

import http.client
import json
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import closing
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from xuntu.core.errors import Invalid
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.rss.parse import RSSHUB_SCHEME, _collapse_ws, normalize_rsshub_route
from xuntu.library.scholarly_sources import with_openalex_key
from xuntu.parsing.web_snapshot import (
    SSRFBlockedError,
    WebSnapshotError,
    build_pinned_opener,
    decompress_bounded,
    validate_public_url,
    validate_public_url_target,
)

MAX_FEED_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 5
FEED_TIMEOUT_SECONDS = 15
FEED_USER_AGENT = "xuntu-rss-reader/0.2 (+local-research-workbench)"


def rsshub_base_url(db: sqlite3.Connection) -> str:
    """The RSSHub instance the user set on this machine; never taken from a feed, OPML or 寻之."""
    if not table_exists(db, "application_settings"):
        return ""
    row = db.execute("SELECT value FROM application_settings WHERE id = 1").fetchone()
    try:
        values = json.loads(row[0]) if row is not None else {}
    except ValueError:
        return ""
    return str(values.get("rsshub_base_url") or "").strip().rstrip("/")


def resolve_rsshub_url(feed_url: str, base: str) -> str:
    """The HTTP address of an `rsshub://` route on the configured instance, same host and port."""
    route = normalize_rsshub_route(feed_url)[len(RSSHUB_SCHEME) :]
    if not base:
        raise Invalid("尚未设置 RSSHub 实例地址：请先在订阅源管理里填写，再订阅 rsshub:// 路由")
    url = f"{base.rstrip('/')}/{route}"
    if not _within_base(url, base):
        raise Invalid("RSSHub 路由无效：不能切换到其他主机")
    return url


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        port = -1
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def _within_base(url: str, base: str) -> bool:
    """Same origin, no userinfo, and under the base path when the instance is mounted on one."""
    parts = urlsplit(url)
    prefix = urlsplit(base).path.rstrip("/")
    # Judge the path as a proxy in front of the instance would see it once decoded.
    path = unquote(parts.path)
    return (
        _origin(url) == _origin(base)
        and "@" not in parts.netloc
        and ".." not in path
        and "\\" not in path
        and (not prefix or path == prefix or path.startswith(prefix + "/"))
    )


def validate_feed_url(connect: Callable[[], sqlite3.Connection], feed_url: str) -> str:
    """A public http(s) URL, or an `rsshub://` route when this machine has an RSSHub instance."""
    if feed_url.strip().lower().startswith(RSSHUB_SCHEME):
        clean = normalize_rsshub_route(feed_url)
        with closing(connect()) as db:
            resolve_rsshub_url(clean, rsshub_base_url(db))
        return clean
    try:
        return validate_public_url(feed_url)
    except (SSRFBlockedError, WebSnapshotError, ValueError) as exc:
        raise Invalid(str(exc)) from exc


class FeedFetchError(ValueError):
    """A source that answered with an HTTP error (`status`), or could not be reached (None)."""

    def __init__(
        self, message: str, *, status: int | None = None, retry_after: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        # The same request may work after this many seconds; None: there is no use in asking again.
        self.retry_after: int | None = None
        if status is None or status == 429:
            self.retry_after = int(retry_after) if retry_after and retry_after.isdigit() else 2


def fetch_rss_conditional(
    url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    max_bytes: int = MAX_FEED_BYTES,
    timeout: int = FEED_TIMEOUT_SECONDS,
    trusted_base: str = "",
    max_redirects: int = MAX_REDIRECTS,
    hops: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch a public RSS/Atom/JSON/Trending resource safely with SSRF checks, IP pinning, and conditional headers.

    `trusted_base` is the user's own RSSHub instance: hops on its exact origin skip the public-IP
    check (it may sit on the LAN), every hop anywhere else is validated as usual.
    """

    def target(next_url: str) -> tuple[str, str, list[str], bool]:
        if trusted_base and _within_base(next_url, trusted_base):
            return next_url, urlsplit(next_url).hostname or "", [], False
        return validate_public_url_target(next_url)

    current, hostname, validated_ips, used_fake_ip = target(url)
    for _ in range(max_redirects + 1):
        pinned_ip = None if used_fake_ip else (validated_ips[0] if validated_ips else None)
        opener = build_pinned_opener(hostname, pinned_ip)
        headers = {
            "User-Agent": FEED_USER_AGENT,
            "Accept": (
                "application/rss+xml,application/atom+xml,application/feed+json,"
                "application/json,text/html,application/xhtml+xml,application/xml,text/xml;q=0.9,*/*;q=0.5"
            ),
            "Accept-Encoding": "gzip",
        }
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        req = urllib.request.Request(current, headers=headers)
        if hops is not None:
            hops.append(current)
        try:
            with opener.open(req, timeout=timeout) as resp:
                content_type = resp.headers.get("Content-Type", "application/xml")
                resp_etag = _collapse_ws(resp.headers.get("ETag")) or etag
                resp_lm = _collapse_ws(resp.headers.get("Last-Modified")) or last_modified
                declared = resp.headers.get("Content-Length")
                if declared is not None:
                    try:
                        if int(declared) > max_bytes:
                            raise ValueError("订阅源内容体积超过 4 MB 限制")
                    except ValueError as exc:
                        if "体积超过" in str(exc):
                            raise
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("订阅源内容体积超过 4 MB 限制")
                    chunks.append(chunk)
                encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
                data = decompress_bounded(
                    b"".join(chunks),
                    encoding,
                    max_bytes=max_bytes,
                    error_cls=ValueError,
                    label="订阅源",
                )
                return {
                    "not_modified": False,
                    "final_url": current,
                    "content_type": content_type,
                    "etag": resp_etag,
                    "last_modified": resp_lm,
                    "body": data,
                }
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                return {
                    "not_modified": True,
                    "final_url": current,
                    "content_type": "",
                    "etag": _collapse_ws(exc.headers.get("ETag")) or etag,
                    "last_modified": _collapse_ws(exc.headers.get("Last-Modified"))
                    or last_modified,
                    "body": b"",
                }
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise ValueError("订阅源重定向缺少 Location 头") from exc
                current, hostname, validated_ips, used_fake_ip = target(urljoin(current, location))
                continue
            reason = "，请求过于频繁或当日免费额度已用完" if exc.code == 429 else ""
            raise FeedFetchError(
                f"拉取订阅源失败（HTTP {exc.code}{reason}）",
                status=exc.code,
                retry_after=exc.headers.get("Retry-After"),
            ) from exc
        except urllib.error.URLError as exc:
            raise FeedFetchError(f"无法连接订阅源：{exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            # urllib leaves timeouts and dropped connections during the response unwrapped.
            raise FeedFetchError(f"无法连接订阅源：{exc or type(exc).__name__}") from exc
    raise ValueError("订阅源重定向次数过多，已中止拉取")


def _get_openalex(url: str) -> dict[str, Any]:
    """One OpenAlex answer. A refresh asks seven times in a row, so one drop must not lose it all."""
    attempt = 1
    while True:
        try:
            body = fetch_rss_conditional(with_openalex_key(url), timeout=40)["body"]
            break
        except FeedFetchError as exc:
            if exc.status == 401:
                raise ValueError("OpenAlex 不认这个 API Key，请检查或清空后重试") from exc
            # Searches without a key are throttled for seconds; a spent daily budget names hours.
            if exc.retry_after is None or exc.retry_after > 30 or attempt == 4:
                raise
            time.sleep(exc.retry_after * attempt)
            attempt += 1
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise ValueError("OpenAlex 返回了无法识别的内容")
    return payload
