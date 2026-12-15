"""Isolated child-process entrypoint for web URL snapshot fetching and parsing.

Runs network fetches, HTML/Markdown parsing, and image archival outside the main
FastAPI/Uvicorn process so heavy pages (e.g. arXiv LaTeXML HTML) cannot starve
the web server's GIL, leak memory into it, or crash it, and so hung jobs can be
forcibly terminated on cancellation, timeout, or server shutdown.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from xuntu.parsing.format_plugins import resolve_plugin_for_mime
from xuntu.parsing.web_snapshot import (
    MAX_HTML_BYTES,
    MAX_REDIRECTS,
    USER_AGENT,
    SSRFBlockedError,
    WebSnapshotError,
    _NoRedirectHandler,
    archive_snapshot_images,
    fetch_safe_url,
    parse_html_snapshot,
    validate_public_url,
)

_GITHUB_RESERVED_OWNERS = frozenset(
    {
        "about",
        "collections",
        "codespaces",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "join",
        "login",
        "marketplace",
        "notifications",
        "orgs",
        "pricing",
        "pulls",
        "search",
        "settings",
        "signup",
        "sponsors",
        "topics",
        "trending",
        "users",
    }
)
_REL_MD_LINK_RE = re.compile(r"(!?\[[^\]]*\]\()([^)\s]+)(\))")
_REL_HTML_SRC_RE = re.compile(r"""(<img\b[^>]*\bsrc=["'])([^"']+)(["'])""", re.IGNORECASE)


def _match_github_repo_root(url: str) -> tuple[str, str] | None:
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        return None
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) != 2:
        return None
    owner, repo = parts[0], parts[1].removesuffix(".git")
    if not owner or not repo or owner.lower() in _GITHUB_RESERVED_OWNERS:
        return None
    if not re.match(r"^[A-Za-z0-9._-]+$", owner) or not re.match(r"^[A-Za-z0-9._-]+$", repo):
        return None
    return owner, repo


def _rewrite_github_relative_urls(markdown: str, owner: str, repo: str) -> str:
    return absolutize_markdown_urls(
        markdown, f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/"
    )


def absolutize_markdown_urls(markdown: str, raw_base: str) -> str:
    """Point a README's relative links and images at the repository they came from."""

    def _absolutize(target: str) -> str:
        clean = target.strip()
        if not clean or clean.startswith(("#", "http://", "https://", "data:", "mailto:")):
            return target
        if clean.startswith("//"):
            return f"https:{clean}"
        return urljoin(raw_base, clean.lstrip("/"))

    text = _REL_MD_LINK_RE.sub(
        lambda m: f"{m.group(1)}{_absolutize(m.group(2))}{m.group(3)}",
        markdown,
    )
    return _REL_HTML_SRC_RE.sub(
        lambda m: f"{m.group(1)}{_absolutize(m.group(2))}{m.group(3)}",
        text,
    )


def _try_fetch_github_readme(owner: str, repo: str, *, timeout: int) -> str | None:
    api_url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    try:
        current = validate_public_url(api_url)
    except WebSnapshotError:
        return None
    opener = urllib.request.build_opener(_NoRedirectHandler)
    for _ in range(MAX_REDIRECTS + 1):
        req = urllib.request.Request(
            current,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/vnd.github.raw+json",
            },
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_HTML_BYTES:
                        return None
                    chunks.append(chunk)
                data = b"".join(chunks)
                enc = (resp.headers.get("Content-Encoding") or "").strip().lower()
                if enc == "gzip":
                    data = gzip.decompress(data)
                elif enc == "deflate":
                    data = zlib.decompress(data)
                if len(data) > MAX_HTML_BYTES:
                    return None
                text = data.decode("utf-8", errors="replace").strip()
                return text or None
        except urllib.error.HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    return None
                try:
                    current = validate_public_url(urljoin(current, location))
                    continue
                except WebSnapshotError:
                    return None
            return None
        except (urllib.error.URLError, OSError, ValueError):
            return None
    return None


def _emit(payload: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except OSError:
        pass


def _write_result(output_path: Path, payload: dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(output_path)


def run_web_import_pipeline(
    *,
    url: str,
    title: str,
    archive_images: bool,
    data_root: Path,
    timeout_seconds: float | None = None,
    fetcher=fetch_safe_url,
    on_progress=None,
    cancel_check=None,
    target_paper_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Fetch, sanitize, and optionally archive images for a public web URL."""
    deadline = (
        time.monotonic() + float(timeout_seconds)
        if timeout_seconds is not None and timeout_seconds > 0
        else None
    )

    def _report(status: str, progress: str, **extra: Any) -> None:
        if on_progress is not None:
            on_progress(status=status, progress=progress, **extra)

    def _cancelled() -> bool:
        return bool(cancel_check is not None and cancel_check())

    def _remaining(default_seconds: int) -> int:
        if deadline is None:
            return default_seconds
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise WebSnapshotError("抓取任务超时，已自动中止")
        return max(1, min(default_seconds, int(rem)))

    _report("fetching", "正在独立进程中抓取并净化网页正文…")
    if _cancelled():
        raise WebSnapshotError("抓取任务已取消")

    fetch_kwargs: dict[str, Any] = {}
    if fetcher is fetch_safe_url:
        fetch_kwargs["timeout"] = _remaining(15)

    gh_target = _match_github_repo_root(url)
    readme_text = (
        _try_fetch_github_readme(gh_target[0], gh_target[1], timeout=_remaining(15))
        if (gh_target is not None and fetcher is fetch_safe_url)
        else None
    )

    if gh_target is not None and fetcher is fetch_safe_url and readme_text is None:
        # Repo pages are not articles: no HTML-scrape fallback, fail loudly instead of a broken snapshot.
        raise WebSnapshotError(
            "未能通过 GitHub API 取得该仓库的 README（可能触发未登录频率限制，或仓库没有 README）。"
            "仓库页不做 HTML 抓取，请稍后重试，或直接收藏链接。"
        )

    if readme_text is not None and gh_target is not None:
        owner, repo = gh_target
        canon_url = f"https://github.com/{owner}/{repo}"
        md_body = f"> GitHub Repository: {canon_url}\n\n" + _rewrite_github_relative_urls(
            readme_text, owner, repo
        )
        plugin = resolve_plugin_for_mime("text/markdown", fallback_id="markdown")
        fmt = plugin.id if plugin is not None else "markdown"
        snapshot = (
            plugin.parse_text(
                md_body,
                origin_url=canon_url,
                title_override=title or f"{owner}/{repo}",
            )
            if plugin is not None and plugin.supports_paste
            else parse_html_snapshot(md_body, origin_url=canon_url, title_override=title)
        )
    else:
        final_url, content_type, raw = fetcher(url, **fetch_kwargs)

        if _cancelled():
            raise WebSnapshotError("抓取任务已取消")

        charset_match = re.search(r"charset=([A-Za-z0-9_.-]+)", content_type, re.IGNORECASE)
        encoding = charset_match.group(1) if charset_match else "utf-8"
        try:
            text = raw.decode(encoding, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")

        plugin = resolve_plugin_for_mime(content_type, fallback_id="html")
        fmt = plugin.id if plugin is not None else "html"
        snapshot = (
            plugin.parse_text(text, origin_url=final_url, title_override=title)
            if plugin is not None and plugin.supports_paste
            else parse_html_snapshot(text, origin_url=final_url, title_override=title)
        )

    if _cancelled():
        raise WebSnapshotError("抓取任务已取消")

    _report(
        "archiving_images" if archive_images else "saving",
        "正在并发归档正文配图…" if archive_images else "正在写入本地快照…",
        title=snapshot["title"],
    )

    if archive_images and not _cancelled():
        root = data_root.resolve()
        if target_paper_id:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", target_paper_id):
                raise WebSnapshotError("目标文献目录标识无效")
            assets_dir = (root / target_paper_id / "assets").resolve()
            if assets_dir.parent.parent != root:
                raise WebSnapshotError("目标资源目录无效")
            snapshot = archive_snapshot_images(
                snapshot,
                assets_dir,
                on_progress=lambda done, total: _report(
                    "archiving_images",
                    f"正在并发归档配图至同目录（{done}/{total}）…",
                    title=snapshot["title"],
                ),
                deadline=deadline,
                cancel_check=_cancelled,
            )
        else:
            temp_ident = f"web-{snapshot['source_sha256'][:20]}"
            assets_dir = root / temp_ident / "assets"
            archived = archive_snapshot_images(
                snapshot,
                assets_dir,
                on_progress=lambda done, total: _report(
                    "archiving_images",
                    f"正在并发归档正文配图（{done}/{total}）…",
                    title=snapshot["title"],
                ),
                deadline=deadline,
                cancel_check=_cancelled,
            )
            if archived["source_sha256"] != snapshot["source_sha256"]:
                new_ident = f"web-{archived['source_sha256'][:20]}"
                if new_ident != temp_ident and assets_dir.is_dir():
                    dest_assets = (root / new_ident / "assets").resolve()
                    if dest_assets.parent.parent == root:
                        dest_assets.mkdir(parents=True, exist_ok=True)
                        for asset in assets_dir.iterdir():
                            if asset.is_file() and not (dest_assets / asset.name).exists():
                                asset.replace(dest_assets / asset.name)
                    try:
                        if not any(assets_dir.iterdir()):
                            assets_dir.rmdir()
                        temp_dir = assets_dir.parent
                        if temp_dir.parent == root and not any(temp_dir.iterdir()):
                            temp_dir.rmdir()
                    except OSError:
                        pass
            snapshot = archived

    return fmt, snapshot


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("PYTHONUTF8", "1")
    if hasattr(sys.stdout, "reconfigure") and sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Isolated web snapshot import worker.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    output_path = Path(args.output)
    try:
        req = json.loads(input_path.read_text(encoding="utf-8"))
        fmt, snapshot = run_web_import_pipeline(
            url=str(req["url"]),
            title=str(req.get("title") or ""),
            archive_images=bool(req.get("archive_images", True)),
            data_root=Path(str(req["data_root"])),
            timeout_seconds=req.get("timeout_seconds"),
            on_progress=lambda **patch: _emit({"event": "progress", **patch}),
            target_paper_id=req.get("target_paper_id"),
        )
        _write_result(output_path, {"ok": True, "fmt": fmt, "snapshot": snapshot})
        return 0
    except SSRFBlockedError as error:
        _write_result(output_path, {"ok": False, "error_kind": "ssrf", "error": str(error)})
        return 0
    except WebSnapshotError as error:
        _write_result(output_path, {"ok": False, "error_kind": "snapshot", "error": str(error)})
        return 0
    except BaseException as error:
        _write_result(
            output_path,
            {"ok": False, "error_kind": "unexpected", "error": f"后台抓取发生异常：{error}"},
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
