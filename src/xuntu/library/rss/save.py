"""One entry fetched in full: its page text, and the paper it becomes in the library."""

from __future__ import annotations

import inspect
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from xuntu.core import paper_records
from xuntu.core.errors import Invalid, NotFound, TooLarge, Unavailable
from xuntu.core.limits import MAX_PDF_BYTES
from xuntu.core.paper_types import PublicPaper
from xuntu.library.metadata_extractor import extract_local_identifiers
from xuntu.library.paper_store import PaperImportError, PaperStore, PDFTooLarge
from xuntu.library.rss.store import _card_sources, _is_link_only, ensure_rss_schema
from xuntu.library.topic_recommend import topic_params
from xuntu.library.web_papers import keep_web_version
from xuntu.parsing.web_import_worker import absolutize_markdown_urls
from xuntu.parsing.web_snapshot import (
    SSRFBlockedError,
    WebSnapshotError,
    fetch_safe_url,
    validate_public_url,
)

logger = logging.getLogger(__name__)

def save_rss_entry_to_library(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    public: PublicPaper,
    web_importer: Any,
    entry_id: str,
    mode: Literal["auto", "arxiv_html", "pdf", "web", "github_repo"] = "auto",
) -> dict[str, Any]:
    with closing(connect()) as db:
        ensure_rss_schema(db)
        row = db.execute(
            """
            SELECT e.*, f.source_kind AS feed_source_kind, f.feed_url AS feed_url
            FROM rss_entries e JOIN rss_feeds f ON f.id = e.feed_id
            WHERE e.id = ?
            """,
            (entry_id,),
        ).fetchone()
        if row is None:
            raise NotFound("订阅条目不存在")
        entry = dict(row)

    arxiv_id = str(entry.get("arxiv_id") or "").strip() or None
    html_url = str(entry.get("html_url") or "").strip() or None
    pdf_url = str(entry.get("pdf_url") or "").strip() or None
    link = str(entry.get("link") or "").strip() or None
    authors: list[str] = []
    try:
        authors = json.loads(entry.get("authors_json") or "[]")
    except ValueError:
        authors = []
    try:
        metrics = json.loads(entry.get("metrics_json") or "{}")
        if not isinstance(metrics, dict):
            metrics = {}
    except ValueError:
        metrics = {}
    title = str(entry.get("title") or "").strip()
    now = time.time()

    is_recommended = entry.get("feed_source_kind") == "openalex"
    chosen_mode = mode
    if is_recommended and mode in ("auto", "pdf"):
        # The importer takes a DOI or arXiv link, looks for an open PDF and files the result.
        chosen_mode = "web"
    if chosen_mode == "auto":
        if _is_link_only(
            link,
            str(entry.get("feed_source_kind") or "rss"),
            has_paper_source=bool(arxiv_id or pdf_url or html_url),
        ):
            raise Invalid(
                "仓库 / 模型页不是文章，不做网页快照：请直接收藏该条目；"
                "GitHub 仓库可在「⋯」菜单中保存 README 原文。",
            )
        if pdf_url or arxiv_id:
            chosen_mode = "pdf"
        elif html_url:
            chosen_mode = "arxiv_html"
        elif link and not (link.lower().endswith(".pdf") or "/pdf/" in link.lower()):
            chosen_mode = "web"
        elif link:
            chosen_mode = "pdf"
        else:
            raise Invalid("该订阅条目缺少可转存的链接")

    if chosen_mode == "pdf":
        target_pdf = pdf_url or (
            f"https://arxiv.org/pdf/{arxiv_id}"
            if arxiv_id
            else (link if link and ".pdf" in link.lower() else None)
        )
        if not target_pdf:
            raise Invalid("该订阅条目未提供 PDF 下载链接，可改用网页快照方式抓取")
        try:
            _final_url, _ctype, pdf_bytes = fetch_safe_url(target_pdf, max_bytes=MAX_PDF_BYTES)
        except (SSRFBlockedError, WebSnapshotError, ValueError) as exc:
            raise Invalid(str(exc)) from exc

        data_root.mkdir(parents=True, exist_ok=True)
        store = PaperStore(data_root, connect)
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", arxiv_id or title[:40] or "rss-paper").strip(
            "_"
        )
        filename = f"{safe_stem or 'rss-paper'}.pdf"
        try:
            with store.temporary_snapshot() as snapshot:
                snapshot.write_bytes(pdf_bytes)
                local_meta = extract_local_identifiers(snapshot)
                pub_year = str(entry.get("published_at") or "")[:4]
                year = pub_year if pub_year.isdigit() else local_meta.get("year")
                final_authors = authors or local_meta.get("authors") or []
                meta: dict[str, Any] = {
                    "title": title or local_meta.get("title") or Path(filename).stem,
                    "filename": filename,
                    "year": year,
                    "import_source": "rss",
                }
                if final_authors:
                    meta["authors"] = final_authors
                    meta["author"] = "; ".join(final_authors)
                if entry.get("doi") or local_meta.get("doi"):
                    meta["doi"] = entry.get("doi") or local_meta.get("doi")
                if arxiv_id or local_meta.get("arxiv_id"):
                    meta["arxiv_id"] = arxiv_id or local_meta.get("arxiv_id")
                if entry.get("summary"):
                    meta["abstract"] = entry["summary"]
                if link:
                    meta["origin_url"] = link
                imported = store.import_snapshot(snapshot, meta)
        except PDFTooLarge as exc:
            raise TooLarge(str(exc)) from exc
        except PaperImportError as exc:
            raise Invalid(str(exc)) from exc

        companion_url = html_url or (f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None)
        if (
            companion_url
            and web_importer is not None
            and hasattr(web_importer, "submit_companion_html")
            and keep_web_version(data_root, connect, str(imported["id"])) is None
        ):
            try:
                web_importer.submit_companion_html(
                    paper_id=str(imported["id"]),
                    url=companion_url,
                    title=str(imported.get("title") or title),
                    archive_images=True,
                )
            except Exception:
                logger.warning(
                    "queueing companion HTML failed for %s", imported.get("id"), exc_info=True
                )

        with closing(connect()) as db, db:
            db.execute(
                """
                UPDATE rss_entries
                SET saved_paper_id = ?, is_read = 1, curated_at = ?,
                    follow_up_at = NULL, follow_up_note = ''
                WHERE id = ?
                """,
                (imported["id"], now, entry_id),
            )
            imported = paper_records.load(db, imported["id"]) or imported
        return {"kind": "paper", "paper": public(imported)}

    job_title = title
    if chosen_mode == "github_repo":
        repo_url = str(metrics.get("github_repo") or "").strip()
        target_url = repo_url or None
        if title and repo_url:
            job_title = f"{title} · GitHub Repo"
    elif chosen_mode == "arxiv_html":
        target_url = html_url or (f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None)
    else:
        target_url = link or html_url

    if not target_url:
        raise Invalid("该订阅条目缺少可抓取的网页、仓库或 arXiv HTML 链接")
    if web_importer is None:
        raise Unavailable("网页抓取任务调度器未就绪")
    try:
        validated = validate_public_url(target_url)
    except (SSRFBlockedError, WebSnapshotError, ValueError) as exc:
        raise Invalid(str(exc)) from exc

    submit_params = inspect.signature(web_importer.submit).parameters
    submit_kwargs: dict[str, Any] = {
        "url": validated,
        "title": job_title,
        "archive_images": True,
    }
    if chosen_mode == "arxiv_html" and "prefer_html_only" in submit_params:
        submit_kwargs["prefer_html_only"] = True
    if is_recommended:
        # Saved into the collection that asked for it, so the next refresh asks with it too.
        submit_kwargs["collection_id"] = topic_params(str(entry["feed_url"]))[0]
    has_rss_hook = "rss_entry_id" in submit_params
    if has_rss_hook:
        submit_kwargs["rss_entry_id"] = entry_id
    job = web_importer.submit(**submit_kwargs)
    if not has_rss_hook:
        with closing(connect()) as db, db:
            db.execute(
                """
                UPDATE rss_entries
                SET saved_web_job_id = ?, is_read = 1, curated_at = ?,
                    follow_up_at = NULL, follow_up_note = ''
                WHERE id = ?
                """,
                (job["job_id"], now, entry_id),
            )
    return {"kind": "web_job", "job": job}


MAX_DETAIL_CHARS = 200_000
_FRONT_MATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.DOTALL)


def load_entry_detail(
    connect: Callable[[], sqlite3.Connection], entry_id: str, *, refresh: bool = False
) -> dict[str, Any]:
    """Return the entry's model card / README, fetching and keeping it on first request."""
    with closing(connect()) as db:
        ensure_rss_schema(db)
        row = db.execute(
            "SELECT link, detail_md, detail_fetched_at FROM rss_entries WHERE id = ?", (entry_id,)
        ).fetchone()
    if row is None:
        raise NotFound("订阅条目不存在")
    if row["detail_fetched_at"] and not refresh:
        return {"markdown": row["detail_md"] or "", "fetched_at": float(row["detail_fetched_at"])}

    sources = _card_sources(str(row["link"] or ""))
    if not sources:
        raise Invalid("该条目没有可保存的模型卡或 README")
    markdown = ""
    error = "未取到模型卡或 README"
    for readme_url, asset_base in sources:
        try:
            _final, _ctype, raw = fetch_safe_url(readme_url, max_bytes=1024 * 1024)
        except (WebSnapshotError, ValueError) as exc:
            error = str(exc)
            continue
        text = _FRONT_MATTER_RE.sub("", raw.decode("utf-8", errors="replace"), count=1)
        markdown = absolutize_markdown_urls(text, asset_base).strip()[:MAX_DETAIL_CHARS]
        if markdown:
            break
    if not markdown:
        raise Invalid(f"{error}（需申请访问的模型无法匿名读取模型卡）")

    now = time.time()
    with closing(connect()) as db, db:
        db.execute(
            "UPDATE rss_entries SET detail_md = ?, detail_fetched_at = ? WHERE id = ?",
            (markdown, now, entry_id),
        )
    return {"markdown": markdown, "fetched_at": now}
