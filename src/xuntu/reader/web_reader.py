"""Routes for local web article / blog snapshot ingestion, reading, and highlights."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core import reading_events
from xuntu.core.limits import MAX_PDF_BYTES
from xuntu.core.paper_types import PublicPaper
from xuntu.knowledge.workbench_store import WorkbenchStore, snapshot_id_for
from xuntu.library.metadata_extractor import (
    crossref_issns,
    extract_local_identifiers,
    openalex_issns,
)
from xuntu.library.paper_hierarchy import (
    all_papers_in_tx,
    bump_org_version,
    delete_single_paper_in_tx,
    safe_remove_paper_dir,
    save_paper_in_tx,
    table_exists,
)
from xuntu.library.paper_store import PaperImportError, PaperStore, PDFTooLarge, upload_filename
from xuntu.library.scholarly_sources import reconstruct_openalex_abstract
from xuntu.library.zotero_library import build_citation_key
from xuntu.parsing.arxiv_companion import (
    canonical_arxiv_urls,
    clear_companion_materials_cache,
    extract_arxiv_id_from_url_or_text,
    load_or_build_companion_materials,
    paper_arxiv_id,
    strip_arxiv_version,
)
from xuntu.parsing.format_plugins import (
    FormatPlugin,
    default_enabled_format_plugin_ids,
    enabled_accept_extensions,
    get_format_plugin,
    list_format_plugins,
    resolve_plugin_for_filename,
)
from xuntu.parsing.web_import_worker import run_web_import_pipeline
from xuntu.parsing.web_snapshot import (
    MAX_HTML_BYTES,
    SSRFBlockedError,
    WebSnapshotError,
    fetch_safe_url,
    load_verified_web_snapshot,
    validate_public_url,
    verify_web_anchor_in_snapshot,
)

logger = logging.getLogger(__name__)

_DEFAULT_FETCH_SAFE_URL = fetch_safe_url
ASSET_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(?:png|jpg|webp|gif)$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_LIST_PREFIX_RE = re.compile(r"^(?:(?:\[\d+\]|\(?\d+\)?[.)、])\s+|[-*•·]\s+)")
_DOI_URL_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+)$", re.IGNORECASE)
_DOI_PREFIX_RE = re.compile(r"^(?:doi\s*:\s*)?(10\.\d{4,9}/\S+)$", re.IGNORECASE)
_BARE_ARXIV_RE = re.compile(
    r"^(?:arxiv\s*:\s*)?((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)$",
    re.IGNORECASE,
)


def _clean_doi_value(raw: str) -> str:
    return raw.strip().rstrip(".,;)]}>\"'")


def parse_batch_import_line(raw: str) -> dict[str, Any]:
    """Parse one line of batch input into a normalized DOI, arXiv, PDF URL, or Web URL target."""
    text = raw.strip()
    text = _LIST_PREFIX_RE.sub("", text).strip()
    if len(text) >= 2 and text[0] in "<\"'(" and text[-1] in ">\"')":
        text = text[1:-1].strip()
    if not text:
        raise WebSnapshotError("空行")

    doi_url_match = _DOI_URL_RE.match(text)
    if doi_url_match:
        doi = _clean_doi_value(doi_url_match.group(1))
        return {
            "kind": "doi",
            "doi": doi,
            "url": f"https://doi.org/{doi}",
            "dedupe_key": f"doi:{doi.lower()}",
            "label": f"DOI: {doi}",
        }

    doi_match = _DOI_PREFIX_RE.match(text)
    if doi_match:
        doi = _clean_doi_value(doi_match.group(1))
        return {
            "kind": "doi",
            "doi": doi,
            "url": f"https://doi.org/{doi}",
            "dedupe_key": f"doi:{doi.lower()}",
            "label": f"DOI: {doi}",
        }

    bare_arxiv = _BARE_ARXIV_RE.match(text)
    if bare_arxiv:
        aid = bare_arxiv.group(1).removesuffix(".pdf")
        base_id = strip_arxiv_version(aid).lower()
        return {
            "kind": "arxiv",
            "arxiv_id": aid,
            "url": f"https://arxiv.org/abs/{aid}",
            "dedupe_key": f"arxiv:{base_id}",
            "label": f"arXiv:{aid}",
        }

    if text.lower().startswith(("http://", "https://")):
        validated = validate_public_url(text)
        arxiv_id = extract_arxiv_id_from_url_or_text(validated)
        if arxiv_id:
            return {
                "kind": "arxiv",
                "arxiv_id": arxiv_id,
                "url": validated,
                "dedupe_key": f"arxiv:{strip_arxiv_version(arxiv_id).lower()}",
                "label": f"arXiv:{arxiv_id}",
            }
        path_lower = (urlsplit(validated).path or "").lower()
        kind = "pdf_url" if path_lower.endswith(".pdf") else "url"
        return {
            "kind": kind,
            "url": validated,
            "dedupe_key": f"url:{normalize_exact_url(validated)}",
            "label": validated,
        }

    raise WebSnapshotError("无法识别为有效链接、DOI 或 arXiv 编号")


class ImportWebUrlBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=4, max_length=2048)
    title: str = Field(default="", max_length=300)
    archive_images: bool = True
    replace_paper_id: str | None = Field(default=None, max_length=120)
    prefer_html_only: bool = False
    collection_id: str | None = Field(default=None, max_length=120)


class ImportBatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[str] = Field(min_length=1, max_length=50)
    collection_id: str | None = Field(default=None, max_length=120)
    archive_images: bool = True


class SyncCompanionHtmlBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(default=None, max_length=2048)
    archive_images: bool = True


def normalize_exact_url(url: str) -> str:
    """Normalize an HTTP(S) URL for exact-URL duplicate checks (scheme/host/port/trailing slash)."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port
    default_port = 443 if scheme == "https" else 80
    netloc = host if (port is None or port == default_port) else f"{host}:{port}"
    path = parsed.path or ""
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    elif path == "/":
        path = ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def find_duplicate_web_papers(
    connect: Callable[[], sqlite3.Connection],
    url: str,
    *,
    prefer_html_only: bool = False,
) -> list[dict[str, Any]]:
    target = normalize_exact_url(url)
    target_arxiv = None if prefer_html_only else extract_arxiv_id_from_url_or_text(url)
    target_arxiv_base = strip_arxiv_version(target_arxiv).lower() if target_arxiv else None
    matches: list[dict[str, Any]] = []
    with closing(connect()) as db:
        rows = db.execute("SELECT payload FROM papers").fetchall()
    for row in rows:
        item = json.loads(row["payload"])
        if target_arxiv_base:
            item_arxiv = paper_arxiv_id(item)
            if item_arxiv and strip_arxiv_version(item_arxiv).lower() == target_arxiv_base:
                matches.append(item)
                continue
        if item.get("media_kind") != "web":
            continue
        origin = str(item.get("origin_url") or "").strip()
        if origin and normalize_exact_url(origin) == target:
            matches.append(item)
    matches.sort(
        key=lambda item: float(item.get("updated_at") or item.get("created_at") or 0.0),
        reverse=True,
    )
    return matches


class ImportWebContentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=MAX_HTML_BYTES)
    format: str = Field(default="html", min_length=1, max_length=64)
    title: str = Field(default="", max_length=300)
    origin_url: str = Field(default="", max_length=2048)


class WebHighlightItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=120)
    blockId: str = Field(min_length=1, max_length=40)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    quote: str = Field(default="", max_length=20000)
    color: str = Field(default="#ffd400", max_length=16)
    comment: str = Field(default="", max_length=20000)
    lineRange: list[int] | None = None
    selector: dict[str, str] | None = None


class SaveWebHighlightsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0)
    highlights: list[WebHighlightItem] = Field(max_length=2000)
    # Highlights kept from 译 (留): their comment is a translation, not the reader's words.
    gloss_ids: list[str] = Field(default_factory=list, max_length=2000)


def _display_filename(origin_url: str, title: str, fmt: str, original_name: str = "") -> str:
    if original_name:
        cleaned = Path(original_name).name.strip()
        if cleaned:
            return cleaned[:120]
    if origin_url:
        host = urlsplit(origin_url).hostname or ""
        if host:
            return host
    plugin = get_format_plugin(fmt)
    ext = plugin.primary_extension() if plugin else "txt"
    safe = re.sub(r"[^\w.-]+", "-", title).strip("-")[:48] or "document"
    return f"{safe}.{ext}"


def _write_embedded_assets(directory: Path, embedded_assets: dict[str, bytes] | None) -> None:
    if not embedded_assets:
        return
    assets_dir = (directory / "assets").resolve()
    if assets_dir.parent != directory.resolve():
        raise HTTPException(400, "资源目录无效")
    assets_dir.mkdir(parents=True, exist_ok=True)
    for asset_name, asset_bytes in embedded_assets.items():
        if not ASSET_NAME_RE.fullmatch(asset_name):
            continue
        target = (assets_dir / asset_name).resolve()
        if target.parent != assets_dir or target.exists():
            continue
        tmp = assets_dir / f"{asset_name}.tmp"
        tmp.write_bytes(asset_bytes)
        tmp.replace(target)


def _store_web_snapshot(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    snapshot: dict[str, Any],
    fmt: str,
    original_filename: str = "",
    embedded_assets: dict[str, bytes] | None = None,
    replace_paper_id: str | None = None,
) -> dict[str, Any]:
    digest = snapshot["source_sha256"]
    ident = f"web-{digest[:20]}"
    now = time.time()
    directory = (data_root.resolve() / ident).resolve()
    if directory.parent != data_root.resolve():
        raise HTTPException(400, "网页快照目录无效")

    superseded_id: str | None = None
    encoded = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        old_paper: dict[str, Any] | None = None
        if replace_paper_id and replace_paper_id != ident:
            old_row = db.execute(
                "SELECT payload FROM papers WHERE id = ?", (replace_paper_id,)
            ).fetchone()
            if old_row is not None:
                candidate = json.loads(old_row["payload"])
                if candidate.get("media_kind") == "web":
                    old_paper = candidate

        row = db.execute("SELECT payload FROM papers WHERE id = ?", (ident,)).fetchone()
        if row is not None:
            existing = json.loads(row["payload"])
            if existing.get("sha256") != digest:
                raise HTTPException(409, "网页快照标识冲突，未覆盖已有文章")
            _write_embedded_assets(directory, embedded_assets)
            paper = existing
        else:
            source_format = snapshot.get("source_format") or fmt
            paper = {
                "id": ident,
                "media_kind": "web",
                "source_format": source_format,
                "parent_paper_id": old_paper.get("parent_paper_id") if old_paper else None,
                "title": snapshot["title"],
                "filename": _display_filename(
                    snapshot.get("origin_url", ""), snapshot["title"], fmt, original_filename
                ),
                "origin_url": snapshot.get("origin_url", ""),
                "year": None,
                "sha256": digest,
                "bytes": len(encoded),
                "state": "imported",
                "remote_id": None,
                "created_at": now,
                "updated_at": now,
                "page_count": 1,
                "block_count": len(snapshot["blocks"]),
                "pdf_info": {"pages": [{"width": 800, "height": 1000, "rotation": 0}]},
                "import_source": "web" if snapshot.get("origin_url") else source_format,
                "error": None,
            }
            directory.mkdir(parents=True, exist_ok=True)
            _write_embedded_assets(directory, embedded_assets)
            snap_file = directory / "web_snapshot.json"
            tmp_file = directory / "web_snapshot.json.tmp"
            tmp_file.write_bytes(encoded)
            tmp_file.replace(snap_file)
            db.execute(
                "INSERT INTO papers (id, payload) VALUES (?, ?)",
                (ident, json.dumps(paper, ensure_ascii=False)),
            )
            WorkbenchStore.initialize(db)
            WorkbenchStore.ensure_material_from_paper(db, paper)

        if old_paper is not None:
            superseded_id = old_paper["id"]
            if table_exists(db, "local_memberships"):
                old_cols = db.execute(
                    "SELECT collection_id FROM local_memberships WHERE paper_id = ?",
                    (superseded_id,),
                ).fetchall()
                for c_row in old_cols:
                    db.execute(
                        "INSERT OR IGNORE INTO local_memberships (paper_id, collection_id) VALUES (?, ?)",
                        (ident, c_row["collection_id"]),
                    )
            if table_exists(db, "paper_field_values"):
                db.execute(
                    "INSERT OR IGNORE INTO paper_field_values "
                    "SELECT ?, field_key, value_json, updated_at FROM paper_field_values "
                    "WHERE paper_id = ?",
                    (ident, superseded_id),
                )
            all_items = all_papers_in_tx(db)
            for item in all_items.values():
                if item.get("parent_paper_id") == superseded_id and item["id"] != ident:
                    reattached = dict(item)
                    reattached["parent_paper_id"] = ident
                    reattached["updated_at"] = now
                    save_paper_in_tx(db, reattached)
            delete_single_paper_in_tx(db, superseded_id)
            bump_org_version(db)

    if superseded_id is not None:
        safe_remove_paper_dir(data_root, superseded_id)
    return paper


def _set_companion_status(
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    **fields: Any,
) -> dict[str, Any] | None:
    """Persist partial companion_html status fields onto a PDF paper record."""
    try:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()
            if row is None:
                return None
            paper = json.loads(row["payload"])
            if paper.get("media_kind") == "web":
                return None
            current = dict(paper.get("companion_html") or {})
            current.update(fields)
            paper["companion_html"] = current
            if fields.get("status") in {"ready", "unavailable", "failed"}:
                paper["updated_at"] = time.time()
            save_paper_in_tx(db, paper)
            return paper
    except sqlite3.Error:
        return None


def _ensure_companion_snapshot_row(
    db: sqlite3.Connection,
    paper: dict[str, Any],
    snapshot: dict[str, Any],
) -> str:
    """Register companion web_snapshot.json in material_snapshots without altering PDF active_snapshot_id."""
    WorkbenchStore.initialize(db)
    WorkbenchStore.ensure_material_from_paper(db, paper)
    comp_sha = str(snapshot["source_sha256"])
    comp_snap_id = snapshot_id_for(paper["id"], comp_sha)
    raw_bytes = len(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    db.execute(
        """
        INSERT OR IGNORE INTO material_snapshots (
            id, material_id, source_sha256, byte_size, metadata_json, supersedes_id, captured_at
        ) VALUES (?, ?, ?, ?, ?, NULL, ?)
        """,
        (
            comp_snap_id,
            paper["id"],
            comp_sha,
            raw_bytes,
            json.dumps({"companion_html": True}, ensure_ascii=False),
            time.time(),
        ),
    )
    return comp_snap_id


def _is_generic_paper_title(title: str, filename: str = "") -> bool:
    cleaned = title.strip().lower()
    if not cleaned:
        return True
    if cleaned.startswith("arxiv:") or cleaned.startswith("rss-paper"):
        return True
    stem = Path(filename).stem.strip().lower() if filename else ""
    return bool(stem and cleaned == stem and re.fullmatch(r"[0-9._v-]+", stem))


def _store_companion_web_snapshot(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    snapshot: dict[str, Any],
    url: str,
) -> dict[str, Any]:
    """Write co-located `web_snapshot.json` into DATA/<paper_id>/ and update companion_html metadata."""
    root = data_root.resolve()
    directory = (root / paper_id).resolve()
    if directory.parent != root or directory.name != paper_id:
        raise WebSnapshotError("文献目录无效")
    directory.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    snap_file = directory / "web_snapshot.json"
    tmp_file = directory / f"web_snapshot.json.{uuid.uuid4().hex}.tmp"
    try:
        tmp_file.write_bytes(encoded)
        tmp_file.replace(snap_file)
    finally:
        tmp_file.unlink(missing_ok=True)
    clear_companion_materials_cache(root, paper_id)

    blocks = snapshot.get("blocks") or []
    fig_cnt = sum(1 for b in blocks if b.get("kind") == "figure")
    tbl_cnt = sum(1 for b in blocks if b.get("kind") == "table")
    eq_cnt = sum(1 for b in blocks if b.get("kind") == "math_block")
    now = time.time()

    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()
        if row is None:
            raise WebSnapshotError("关联 PDF 文献不存在，无法保存伴随 HTML")
        paper = json.loads(row["payload"])
        if paper.get("media_kind") == "web":
            raise WebSnapshotError("目标文献已是纯网页快照")

        snap_title = str(snapshot.get("title") or "").strip()
        if snap_title and _is_generic_paper_title(
            str(paper.get("title") or ""), str(paper.get("filename") or "")
        ):
            paper["title"] = snap_title

        paper["companion_html"] = {
            "status": "ready",
            "url": str(snapshot.get("origin_url") or url),
            "sha256": str(snapshot["source_sha256"]),
            "title": snap_title,
            "block_count": len(blocks),
            "figure_count": fig_cnt,
            "table_count": tbl_cnt,
            "equation_count": eq_cnt,
            "fetched_at": now,
            "error": None,
            "job_id": None,
        }
        paper["updated_at"] = now
        save_paper_in_tx(db, paper)
        _ensure_companion_snapshot_row(db, paper, snapshot)

    try:
        load_or_build_companion_materials(root, paper)
    except Exception:
        logger.warning("building companion materials failed for %s", paper_id, exc_info=True)
    return paper


def _import_arxiv_pdf_bytes(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    pdf_bytes: bytes,
    arxiv_id: str,
    title: str,
    urls: dict[str, str],
) -> dict[str, Any]:
    """Import downloaded arXiv PDF bytes into PaperStore as the primary PDF record."""
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise PDFTooLarge()
    from xuntu.library.metadata_extractor import extract_local_identifiers

    data_root.mkdir(parents=True, exist_ok=True)
    store = PaperStore(data_root, connect)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", arxiv_id).strip("_") or "arxiv-paper"
    filename = f"{safe_stem}.pdf"
    with store.temporary_snapshot() as snapshot:
        snapshot.write_bytes(pdf_bytes)
        local_meta = extract_local_identifiers(snapshot)
        meta: dict[str, Any] = {
            "title": title.strip() or local_meta.get("title") or f"arXiv:{arxiv_id}",
            "filename": filename,
            "year": local_meta.get("year"),
            "arxiv_id": arxiv_id,
            "origin_url": urls["abs_url"],
            "import_source": "arxiv",
        }
        if local_meta.get("authors"):
            meta["authors"] = local_meta["authors"]
            meta["author"] = local_meta.get("author")
        if local_meta.get("doi"):
            meta["doi"] = local_meta["doi"]
        imported = store.import_snapshot(snapshot, meta)

    # Ensure existing deduplicated PDF records also retain arXiv/origin identifiers.
    needs_patch = (
        not imported.get("arxiv_id")
        or not imported.get("origin_url")
        or (title.strip() and _is_generic_paper_title(str(imported.get("title") or ""), filename))
    )
    if needs_patch:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT payload FROM papers WHERE id = ?", (imported["id"],)
            ).fetchone()
            if row is not None:
                current = json.loads(row["payload"])
                changed = False
                if not current.get("arxiv_id"):
                    current["arxiv_id"] = arxiv_id
                    changed = True
                if not current.get("origin_url"):
                    current["origin_url"] = urls["abs_url"]
                    changed = True
                if title.strip() and _is_generic_paper_title(
                    str(current.get("title") or ""), filename
                ):
                    current["title"] = title.strip()
                    changed = True
                if changed:
                    current["updated_at"] = time.time()
                    save_paper_in_tx(db, current)
                imported = current
    return imported


def _validate_local_collection_id(
    connect: Callable[[], sqlite3.Connection], collection_id: str | None
) -> str | None:
    cleaned = (collection_id or "").strip()
    if not cleaned:
        return None
    with closing(connect()) as db:
        if not table_exists(db, "collections"):
            raise HTTPException(404, "目标分类不存在")
        row = db.execute("SELECT source FROM collections WHERE id = ?", (cleaned,)).fetchone()
    if row is None:
        raise HTTPException(404, "目标分类不存在")
    if row["source"] != "local":
        raise HTTPException(409, "Zotero 分类由来源维护，请选择「我的分类」")
    return cleaned


def _assign_paper_to_collection(
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    collection_id: str | None,
) -> None:
    cleaned = (collection_id or "").strip()
    if not cleaned or not paper_id:
        return
    try:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not table_exists(db, "collections") or not table_exists(db, "local_memberships"):
                return
            row = db.execute("SELECT source FROM collections WHERE id = ?", (cleaned,)).fetchone()
            if row is None or row["source"] != "local":
                return
            cur = db.execute(
                "INSERT OR IGNORE INTO local_memberships (paper_id, collection_id) VALUES (?, ?)",
                (paper_id, cleaned),
            )
            if cur.rowcount:
                bump_org_version(db)
    except sqlite3.Error:
        logger.warning(
            "failed to assign paper %s to collection %s", paper_id, cleaned, exc_info=True
        )


def _normalize_doi_key(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", str(raw).strip(), flags=re.IGNORECASE)
    return _clean_doi_value(cleaned).lower()


def _find_paper_by_doi(
    connect: Callable[[], sqlite3.Connection], doi: str
) -> dict[str, Any] | None:
    target = _normalize_doi_key(doi)
    if not target:
        return None
    with closing(connect()) as db:
        if not table_exists(db, "papers"):
            return None
        for row in db.execute("SELECT payload FROM papers"):
            try:
                item = json.loads(row["payload"])
            except ValueError:
                continue
            if _normalize_doi_key(item.get("doi")) == target:
                return item
    return None


def _patch_paper_metadata(
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    meta: dict[str, Any],
    *,
    origin_url: str | None = None,
) -> dict[str, Any] | None:
    """Enrich an imported paper with resolved DOI/bibliographic metadata without overwriting user edits."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()
        if row is None:
            return None
        current = json.loads(row["payload"])
        changed = False
        filename = str(current.get("filename") or "")
        if meta.get("title") and _is_generic_paper_title(str(current.get("title") or ""), filename):
            current["title"] = str(meta["title"]).strip()
            changed = True
        for field in ("authors", "author", "year", "venue", "issn", "doi", "arxiv_id", "abstract"):
            if meta.get(field) and not current.get(field):
                current[field] = meta[field]
                changed = True
        if origin_url and not current.get("origin_url"):
            current["origin_url"] = origin_url
            changed = True
        if not current.get("citation_key") and (current.get("title") or current.get("authors")):
            ck = build_citation_key(
                list(current.get("authors") or []),
                current.get("year"),
                current.get("title"),
            )
            if ck:
                current["citation_key"] = ck
                changed = True
        if changed:
            current["updated_at"] = time.time()
            save_paper_in_tx(db, current)
        return current


def _import_pdf_bytes_with_meta(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    pdf_bytes: bytes,
    filename: str,
    origin_url: str,
    import_source: str,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    store = PaperStore(data_root, connect)
    safe_name = upload_filename(filename or "paper.pdf")
    if not safe_name.lower().endswith(".pdf"):
        safe_name = f"{safe_name}.pdf"
    with store.temporary_snapshot() as snapshot:
        snapshot.write_bytes(pdf_bytes)
        local_meta = extract_local_identifiers(snapshot)
        merged_meta: dict[str, Any] = {
            "title": (
                (meta or {}).get("title") or local_meta.get("title") or Path(safe_name).stem
            ),
            "filename": safe_name,
            "year": (meta or {}).get("year") or local_meta.get("year"),
            "origin_url": origin_url,
            "import_source": import_source,
        }
        for field in (
            "authors",
            "author",
            "venue",
            "issn",
            "doi",
            "arxiv_id",
            "abstract",
            "citation_key",
        ):
            val = (meta or {}).get(field) or local_meta.get(field)
            if val:
                merged_meta[field] = val
        imported = store.import_snapshot(snapshot, merged_meta)
    if meta:
        patched = _patch_paper_metadata(connect, str(imported["id"]), meta, origin_url=origin_url)
        if patched is not None:
            imported = patched
    return imported


def _store_doi_metadata_stub(
    *,
    connect: Callable[[], sqlite3.Connection],
    doi: str,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Create a metadata-only PDF placeholder (`pdf_detached=True`) awaiting later PDF attachment."""
    norm = _normalize_doi_key(doi)
    ident = f"doi-{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:20]}"
    now = time.time()
    title = str(meta.get("title") or f"DOI:{doi}").strip()
    authors = list(meta.get("authors") or [])
    citation_key = build_citation_key(authors, meta.get("year"), title)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", doi).strip("._-")[:80] or ident
    paper: dict[str, Any] = {
        "id": ident,
        "media_kind": "pdf",
        "title": title,
        "filename": f"{safe_stem}.pdf",
        "sha256": "",
        "bytes": 0,
        "page_count": 0,
        "state": "imported",
        "pdf_detached": True,
        "remote_id": None,
        "error": None,
        "origin_url": f"https://doi.org/{doi}",
        "import_source": "doi",
        "doi": doi,
        "created_at": now,
        "updated_at": now,
    }
    for field in ("authors", "author", "year", "venue", "issn", "arxiv_id", "abstract"):
        if meta.get(field):
            paper[field] = meta[field]
    if citation_key:
        paper["citation_key"] = citation_key
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT payload FROM papers WHERE id = ?", (ident,)).fetchone()
        if existing is not None:
            return json.loads(existing["payload"])
        db.execute(
            "INSERT INTO papers (id, payload) VALUES (?, ?)",
            (ident, json.dumps(paper, ensure_ascii=False)),
        )
        WorkbenchStore.initialize(db)
        WorkbenchStore.ensure_material_from_paper(db, paper)
    return paper


def _pick_public_http_url(candidates: list[Any]) -> str | None:
    for raw in candidates:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned.lower().startswith(("http://", "https://")):
            continue
        try:
            return validate_public_url(cleaned)
        except (SSRFBlockedError, WebSnapshotError):
            continue
    return None


def _resolve_doi_via_safe_fetch(doi: str, *, timeout_sec: int) -> dict[str, Any] | None:
    """Resolve DOI bibliographic metadata plus optional arXiv ID / open-access PDF URL via SSRF-safe fetch."""
    encoded = quote(doi, safe="")
    fetch_kwargs: dict[str, Any] = {"max_bytes": 2 * 1024 * 1024}
    if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
        fetch_kwargs["timeout"] = min(20, max(5, timeout_sec))

    # 1. OpenAlex first (richer OA PDF + arXiv discovery alongside full metadata).
    try:
        _final, _ctype, raw = fetch_safe_url(
            f"https://api.openalex.org/works/https://doi.org/{encoded}",
            **fetch_kwargs,
        )
        item = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(item, dict):
            title = " ".join(str(item.get("display_name") or item.get("title") or "").split())
            if title:
                authors = [
                    str((a.get("author") or {}).get("display_name") or "").strip()
                    for a in (item.get("authorships") or [])
                    if isinstance(a, dict)
                ]
                authors = [a for a in authors if a][:12]
                year = str(item["publication_year"]) if item.get("publication_year") else None
                venue = (
                    str(
                        ((item.get("primary_location") or {}).get("source") or {}).get(
                            "display_name"
                        )
                        or ""
                    ).strip()
                    or None
                )
                abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index")) or None
                best_oa = item.get("best_oa_location") or {}
                primary = item.get("primary_location") or {}
                oa_info = item.get("open_access") or {}
                locations = item.get("locations") or []
                arxiv_candidates: list[Any] = [
                    (item.get("ids") or {}).get("arxiv"),
                    best_oa.get("landing_page_url"),
                    best_oa.get("pdf_url"),
                    primary.get("landing_page_url"),
                    oa_info.get("oa_url"),
                    *(
                        loc.get("landing_page_url")
                        for loc in locations
                        if isinstance(loc, dict)
                    ),
                ]
                arxiv_id: str | None = None
                for cand in arxiv_candidates:
                    if isinstance(cand, str) and cand.strip():
                        found = extract_arxiv_id_from_url_or_text(cand)
                        if found:
                            arxiv_id = found
                            break
                pdf_candidates: list[Any] = [
                    best_oa.get("pdf_url"),
                    primary.get("pdf_url"),
                    *(loc.get("pdf_url") for loc in locations if isinstance(loc, dict)),
                    oa_info.get("oa_url"),
                ]
                oa_pdf_url = _pick_public_http_url(pdf_candidates)
                return {
                    "title": title,
                    "authors": authors,
                    "author": "; ".join(authors) if authors else None,
                    "year": year,
                    "venue": venue,
                    "issn": openalex_issns(item),
                    "doi": doi,
                    "arxiv_id": arxiv_id,
                    "abstract": abstract,
                    "oa_pdf_url": oa_pdf_url,
                }
    except Exception:
        logger.warning("OpenAlex DOI resolution failed for %s", doi, exc_info=True)

    # 2. Crossref fallback.
    try:
        _final, _ctype, raw = fetch_safe_url(
            f"https://api.crossref.org/works/{encoded}",
            **fetch_kwargs,
        )
        msg = (json.loads(raw.decode("utf-8", errors="replace")) or {}).get("message") or {}
        titles = msg.get("title") or []
        title = " ".join(str(titles[0]).split()) if titles else ""
        if title:
            authors = []
            for a in msg.get("author") or []:
                if not isinstance(a, dict):
                    continue
                given = str(a.get("given") or "").strip()
                family = str(a.get("family") or "").strip()
                full = f"{given} {family}".strip() if (given or family) else ""
                if full:
                    authors.append(full)
            year = None
            for date_key in ("published-print", "published-online", "issued", "created"):
                parts = ((msg.get(date_key) or {}).get("date-parts") or [[]])[0]
                if parts and isinstance(parts[0], int):
                    year = str(parts[0])
                    break
            venues = msg.get("container-title") or msg.get("short-container-title") or []
            venue = " ".join(str(venues[0]).split()) if venues else None
            abstract = re.sub(r"<[^>]+>", "", str(msg.get("abstract") or "")).strip() or None
            pdf_links = [
                lk.get("URL")
                for lk in (msg.get("link") or [])
                if isinstance(lk, dict)
                and "pdf" in str(lk.get("content-type") or "").lower()
                and lk.get("URL")
            ]
            return {
                "title": title,
                "authors": authors[:12],
                "author": "; ".join(authors[:12]) if authors else None,
                "year": year,
                "venue": venue,
                "issn": crossref_issns(msg),
                "doi": doi,
                "arxiv_id": None,
                "abstract": abstract,
                "oa_pdf_url": _pick_public_http_url(pdf_links),
            }
    except Exception:
        logger.warning("Crossref DOI resolution failed for %s", doi, exc_info=True)

    return None


class _JobCancelled(Exception):
    """Internal sentinel raised when a web import job is cancelled by the user."""


def _terminate_process(proc: subprocess.Popen[str], grace: float = 1.5) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
        proc.wait(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _default_worker_command(input_path: Path, output_path: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [
            sys.executable,
            "--web-import-worker",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
        ]
    return [
        sys.executable,
        "-m",
        "xuntu.parsing.web_import_worker",
        "--input",
        str(input_path),
        "--output",
        str(output_path),
    ]


def _sync_rss_web_job(
    connect: Callable[[], sqlite3.Connection],
    job_id: str | None = None,
    *,
    data_root: Path | None = None,
    saved_paper_id: str | None = None,
    clear_all_stale: bool = False,
) -> None:
    """Keep rss_entries links consistent when async web import jobs finish, fail, cancel, or reset."""
    if saved_paper_id is None and data_root is not None:
        if not (data_root.resolve() / "xuntu.sqlite3").is_file():
            return
    try:
        with closing(connect()) as db, db:
            if not table_exists(db, "rss_entries"):
                return
            if clear_all_stale:
                db.execute(
                    "UPDATE rss_entries SET saved_web_job_id = NULL WHERE saved_web_job_id IS NOT NULL"
                )
            elif job_id and saved_paper_id:
                db.execute(
                    """
                    UPDATE rss_entries
                    SET saved_paper_id = ?, saved_web_job_id = NULL, curated_at = COALESCE(curated_at, ?)
                    WHERE saved_web_job_id = ?
                    """,
                    (saved_paper_id, time.time(), job_id),
                )
            elif job_id:
                db.execute(
                    "UPDATE rss_entries SET saved_web_job_id = NULL WHERE saved_web_job_id = ?",
                    (job_id,),
                )
    except sqlite3.Error:
        pass


def _clear_stale_companion_jobs(
    connect: Callable[[], sqlite3.Connection],
    *,
    data_root: Path,
) -> None:
    """Recover papers whose companion HTML sync was interrupted by a process restart."""
    root = data_root.resolve()
    if not (root / "xuntu.sqlite3").is_file():
        return
    try:
        with closing(connect()) as db, db:
            if not table_exists(db, "papers"):
                return
            rows = db.execute(
                """
                SELECT id, payload FROM papers
                WHERE payload LIKE '%"companion_html"%'
                """
            ).fetchall()
            now = time.time()
            for row in rows:
                paper_id = str(row["id"])
                try:
                    paper = json.loads(row["payload"])
                except ValueError:
                    continue
                if paper.get("media_kind") == "web":
                    continue
                comp = paper.get("companion_html")
                if not isinstance(comp, dict) or comp.get("status") not in {"queued", "fetching"}:
                    continue
                next_comp = dict(comp)
                next_comp["job_id"] = None
                if (root / paper_id / "web_snapshot.json").is_file() and next_comp.get("sha256"):
                    next_comp["status"] = "ready"
                    next_comp["error"] = None
                else:
                    next_comp["status"] = "failed"
                    next_comp["error"] = "服务重启导致伴随 HTML 同步中断，可重新同步"
                paper["companion_html"] = next_comp
                paper["updated_at"] = now
                save_paper_in_tx(db, paper)
    except sqlite3.Error:
        pass


class WebImportJobs:
    """Process-isolated background supervisor for web URL snapshot ingestion.

    Each scrape job runs in an independent child OS process by default so heavy
    HTML/LaTeXML parsing cannot block the web server's GIL, crashes/OOMs stay
    contained to the single job, and cancellation / timeout / server shutdown
    cleanly terminate the worker process.
    """

    MAX_HISTORY = 80
    DEFAULT_TIMEOUT_SECONDS = 90.0

    def __init__(
        self,
        *,
        data_root: Callable[[], Path],
        connect: Callable[[], sqlite3.Connection],
        public: PublicPaper,
        max_workers: int = 2,
        job_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        isolation: str = "subprocess",
        worker_command_factory: Callable[[Path, Path], list[str]] | None = None,
    ) -> None:
        self._data_root = data_root
        self._connect = connect
        self._public = public
        self._max_workers = max(1, int(max_workers))
        self._job_timeout_seconds = max(1.0, float(job_timeout_seconds))
        self._isolation = isolation
        self._worker_command_factory = worker_command_factory or _default_worker_command
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._futures: dict[str, Future[Any]] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._cancelled: set[str] = set()
        self._executor: ThreadPoolExecutor | None = None

    def start(self) -> None:
        self._closed.clear()
        staging_root = self._data_root().resolve() / ".web-import-staging"
        if staging_root.is_dir():
            shutil.rmtree(staging_root, ignore_errors=True)
        _sync_rss_web_job(self._connect, data_root=self._data_root(), clear_all_stale=True)
        _clear_stale_companion_jobs(self._connect, data_root=self._data_root())

    def _pool(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._closed.is_set():
                raise WebSnapshotError("服务正在停止，已暂停接受新的抓取任务")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_workers, thread_name_prefix="xuntu-web-supervisor"
                )
            return self._executor

    def close(self, timeout: float = 3.0) -> None:
        self._closed.set()
        with self._lock:
            pool = self._executor
            self._executor = None
            active_futures = list(self._futures.values())
            active_procs = list(self._procs.values())
        for proc in active_procs:
            _terminate_process(proc, grace=0.8)
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        if active_futures:
            wait_futures(active_futures, timeout=timeout)

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancelled

    def _update(self, job_id: str, **patch: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if job_id in self._cancelled and patch.get("status") not in {None, "cancelled"}:
                return
            job.update(patch, updated_at=time.time())

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(job) for job in self._jobs.values()]
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return items

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job["status"] in {"completed", "failed", "cancelled"}:
                return dict(job)
            self._cancelled.add(job_id)
            now = time.time()
            job.update(
                status="cancelled",
                progress="已取消抓取",
                error="已手动取消该后台抓取任务",
                finished_at=now,
                updated_at=now,
            )
            proc = self._procs.get(job_id)
            fut = self._futures.get(job_id)
        if fut is not None:
            fut.cancel()
        if proc is not None:
            _terminate_process(proc, grace=1.0)
        _sync_rss_web_job(self._connect, job_id, data_root=self._data_root(), saved_paper_id=None)
        return self.get_job(job_id)

    def remove_job(self, job_id: str) -> bool:
        """Delete a finished (completed/failed/cancelled) job record from history."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job["status"] not in {"completed", "failed", "cancelled"}:
                raise WebSnapshotError("任务仍在运行中，请先取消后再移除")
            self._jobs.pop(job_id, None)
            self._cancelled.discard(job_id)
            return True

    def clear_finished(self) -> int:
        """Remove all finished (completed/failed/cancelled) job records from history."""
        with self._lock:
            finished_ids = [
                jid
                for jid, job in self._jobs.items()
                if job["status"] in {"completed", "failed", "cancelled"}
            ]
            for jid in finished_ids:
                self._jobs.pop(jid, None)
                self._cancelled.discard(jid)
            return len(finished_ids)

    def submit(
        self,
        *,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        prefer_html_only: bool = False,
        rss_entry_id: str | None = None,
        collection_id: str | None = None,
    ) -> dict[str, Any]:
        # Parse & validate target (DOI / arXiv / PDF URL / Web URL) and SSRF boundary synchronously.
        target = parse_batch_import_line(url)
        validated_url = str(target["url"])
        kind = str(target["kind"])
        pool = self._pool()
        job_id = uuid.uuid4().hex[:16]
        now = time.time()
        if kind == "doi" and not prefer_html_only:
            job_kind = "doi_import"
            initial_progress = "已加入队列：正在准备解析 DOI 题录与开放全文…"
        elif kind == "arxiv" and not prefer_html_only:
            job_kind = "arxiv_pdf_companion"
            initial_progress = "已加入队列：将优先下载 arXiv PDF 并同目录同步 HTML…"
        elif kind == "pdf_url" and not prefer_html_only:
            job_kind = "pdf_url"
            initial_progress = "已加入队列：准备下载 PDF 原文…"
        else:
            job_kind = "web_import"
            initial_progress = "已加入独立进程抓取队列…"

        record: dict[str, Any] = {
            "job_id": job_id,
            "url": validated_url,
            "title": title.strip() or (str(target["label"]) if kind in {"doi", "arxiv"} else ""),
            "archive_images": archive_images,
            "replace_paper_id": replace_paper_id,
            "collection_id": (collection_id or "").strip() or None,
            "job_kind": job_kind,
            "status": "queued",
            "progress": initial_progress,
            "paper": None,
            "error": None,
            "finished_at": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._jobs[job_id] = record
            if len(self._jobs) > self.MAX_HISTORY:
                self._prune_finished_locked()
        if rss_entry_id:
            with closing(self._connect()) as db, db:
                if table_exists(db, "rss_entries"):
                    db.execute(
                        """
                        UPDATE rss_entries
                        SET saved_web_job_id = ?, is_read = 1, curated_at = ?,
                            follow_up_at = NULL, follow_up_note = ''
                        WHERE id = ?
                        """,
                        (job_id, now, rss_entry_id),
                    )
        fut = pool.submit(
            self._run,
            job_id,
            validated_url,
            title,
            archive_images,
            replace_paper_id,
            prefer_html_only,
            (collection_id or "").strip() or None,
            target,
        )
        with self._lock:
            self._futures[job_id] = fut
        fut.add_done_callback(lambda _f, jid=job_id: self._on_future_done(jid))
        return dict(record)

    def submit_companion_html(
        self,
        *,
        paper_id: str,
        url: str,
        title: str = "",
        archive_images: bool = True,
    ) -> dict[str, Any]:
        """Queue a co-located companion HTML fetch into an existing PDF paper's directory."""
        validated_url = validate_public_url(url)
        with self._lock:
            for existing in self._jobs.values():
                if (
                    existing.get("job_kind") == "companion_html"
                    and existing.get("target_paper_id") == paper_id
                    and existing.get("status") in {"queued", "fetching", "saving"}
                ):
                    return dict(existing)
        job_id = uuid.uuid4().hex[:16]
        now = time.time()
        _set_companion_status(
            self._connect,
            paper_id,
            status="queued",
            url=validated_url,
            error=None,
            job_id=job_id,
        )
        record: dict[str, Any] = {
            "job_id": job_id,
            "url": validated_url,
            "title": title.strip(),
            "archive_images": archive_images,
            "replace_paper_id": None,
            "target_paper_id": paper_id,
            "job_kind": "companion_html",
            "status": "queued",
            "progress": "已加入伴随 HTML 同步队列（将写入同目录并共享图表公式）…",
            "paper": None,
            "error": None,
            "finished_at": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._jobs[job_id] = record
            if len(self._jobs) > self.MAX_HISTORY:
                self._prune_finished_locked()
        pool = self._pool()
        fut = pool.submit(
            self._run_companion,
            job_id,
            validated_url,
            title,
            archive_images,
            paper_id,
        )
        with self._lock:
            self._futures[job_id] = fut
        fut.add_done_callback(lambda _f, jid=job_id: self._on_future_done(jid))
        return dict(record)

    def _prune_finished_locked(self) -> None:
        removable = sorted(
            (
                (k, v["created_at"])
                for k, v in self._jobs.items()
                if v["status"] in {"completed", "failed", "cancelled"}
            ),
            key=lambda pair: pair[1],
        )
        for old_id, _ in removable[: len(self._jobs) - self.MAX_HISTORY]:
            self._jobs.pop(old_id, None)
            self._cancelled.discard(old_id)

    def _on_future_done(self, job_id: str) -> None:
        with self._lock:
            self._futures.pop(job_id, None)
            self._procs.pop(job_id, None)

    def _use_subprocess(self) -> bool:
        if self._isolation != "subprocess":
            return False
        # Preserve in-process monkeypatching of fetch_safe_url in unit tests.
        return fetch_safe_url is _DEFAULT_FETCH_SAFE_URL

    def _run_subprocess(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        *,
        target_paper_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        staging_root = (self._data_root().resolve() / ".web-import-staging").resolve()
        staging_dir = (staging_root / job_id).resolve()
        if staging_dir.parent != staging_root:
            raise WebSnapshotError("临时抓取目录路径无效")
        staging_dir.mkdir(parents=True, exist_ok=True)
        input_path = staging_dir / "request.json"
        output_path = staging_dir / "result.json"
        req_payload: dict[str, Any] = {
            "url": url,
            "title": title,
            "archive_images": archive_images,
            "data_root": str(self._data_root().resolve()),
            "timeout_seconds": self._job_timeout_seconds,
        }
        if target_paper_id:
            req_payload["target_paper_id"] = target_paper_id
        input_path.write_text(
            json.dumps(req_payload, ensure_ascii=False),
            encoding="utf-8",
        )
        cmd = self._worker_command_factory(input_path, output_path)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        src_dir = str(Path(__file__).resolve().parents[2])
        existing_pp = env.get("PYTHONPATH", "")
        if not getattr(sys, "frozen", False) and src_dir not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=creationflags,
        )
        with self._lock:
            self._procs[job_id] = proc
        self._update(
            job_id,
            status="fetching",
            progress="正在独立进程中抓取并净化网页正文…",
        )

        stderr_chunks: list[str] = []

        def _read_stdout() -> None:
            if proc.stdout is None:
                return
            try:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("event") == "progress":
                        patch: dict[str, Any] = {}
                        for key in ("status", "progress", "title"):
                            if key in event and event[key]:
                                patch[key] = event[key]
                        if patch:
                            self._update(job_id, **patch)
            except OSError:
                pass

        def _read_stderr() -> None:
            if proc.stderr is None:
                return
            total = 0
            try:
                for chunk in proc.stderr:
                    if total < 4096:
                        stderr_chunks.append(chunk)
                        total += len(chunk)
            except OSError:
                pass

        out_thread = threading.Thread(target=_read_stdout, daemon=True)
        err_thread = threading.Thread(target=_read_stderr, daemon=True)
        out_thread.start()
        err_thread.start()

        deadline = time.monotonic() + self._job_timeout_seconds
        try:
            while proc.poll() is None:
                if self._is_cancelled(job_id):
                    _terminate_process(proc, grace=1.0)
                    raise _JobCancelled()
                if self._closed.is_set():
                    _terminate_process(proc, grace=0.8)
                    raise WebSnapshotError("服务正在关闭，已终止独立抓取进程")
                if time.monotonic() >= deadline:
                    _terminate_process(proc, grace=1.0)
                    raise WebSnapshotError(
                        f"网页抓取超时（超过 {int(self._job_timeout_seconds)} 秒），已自动终止独立抓取进程"
                    )
                time.sleep(0.08)

            out_thread.join(timeout=1.5)
            err_thread.join(timeout=1.5)

            if self._is_cancelled(job_id):
                raise _JobCancelled()
            if self._closed.is_set():
                raise WebSnapshotError("服务正在关闭，未写入数据库")

            if output_path.is_file():
                try:
                    payload = json.loads(output_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise WebSnapshotError("独立抓取进程返回了损坏的快照结果") from exc
                if payload.get("ok"):
                    return str(payload.get("fmt") or "html"), payload["snapshot"]
                raise WebSnapshotError(str(payload.get("error") or "后台抓取失败"))

            stderr_tail = "".join(stderr_chunks).strip().splitlines()
            detail = f"（{stderr_tail[-1][:160]}）" if stderr_tail else ""
            raise WebSnapshotError(
                f"独立抓取进程异常退出（exit={proc.returncode}），主服务未受影响{detail}"
            )
        finally:
            with self._lock:
                self._procs.pop(job_id, None)
            shutil.rmtree(staging_dir, ignore_errors=True)

    def _fetch_html_pipeline(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        *,
        target_paper_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if self._use_subprocess():
            return self._run_subprocess(
                job_id, url, title, archive_images, target_paper_id=target_paper_id
            )
        return run_web_import_pipeline(
            url=url,
            title=title,
            archive_images=archive_images,
            data_root=self._data_root(),
            timeout_seconds=self._job_timeout_seconds,
            fetcher=fetch_safe_url,
            on_progress=lambda **patch: self._update(job_id, **patch),
            cancel_check=lambda: self._closed.is_set() or self._is_cancelled(job_id),
            target_paper_id=target_paper_id,
        )

    def _run_html_flow(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        collection_id: str | None = None,
    ) -> None:
        fmt, snapshot = self._fetch_html_pipeline(job_id, url, title, archive_images)
        if self._is_cancelled(job_id):
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            return
        if self._closed.is_set():
            self._update(
                job_id,
                status="failed",
                progress="服务关闭",
                error="服务正在关闭，未写入数据库",
            )
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            return

        self._update(job_id, status="saving", progress="正在写入本地数据库…")
        paper = _store_web_snapshot(
            data_root=self._data_root(),
            connect=self._connect,
            snapshot=snapshot,
            fmt=fmt,
            replace_paper_id=replace_paper_id,
        )
        _assign_paper_to_collection(self._connect, str(paper["id"]), collection_id)
        _sync_rss_web_job(
            self._connect,
            job_id,
            data_root=self._data_root(),
            saved_paper_id=str(paper["id"]),
        )
        self._update(
            job_id,
            status="completed",
            progress="抓取完成",
            title=paper["title"],
            paper=self._public(paper),
            error=None,
            finished_at=time.time(),
        )

    def _run_direct_pdf_flow(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        collection_id: str | None = None,
    ) -> None:
        self._update(job_id, status="fetching", progress="正在安全下载 PDF 原文…")
        timeout_sec = max(5, min(60, int(self._job_timeout_seconds)))
        fetch_kwargs: dict[str, Any] = {"max_bytes": MAX_PDF_BYTES}
        if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
            fetch_kwargs["timeout"] = timeout_sec
        final_url, _ctype, raw_bytes = fetch_safe_url(url, **fetch_kwargs)
        if self._is_cancelled(job_id):
            raise _JobCancelled()
        if self._closed.is_set():
            raise WebSnapshotError("服务正在关闭，已终止下载")

        if not raw_bytes.lstrip().startswith(b"%PDF-"):
            # Some links ending in `.pdf` redirect to an HTML landing page; fall back seamlessly.
            self._run_html_flow(
                job_id, final_url or url, title, archive_images, replace_paper_id, collection_id
            )
            return

        self._update(job_id, status="saving", progress="正在校验并入库 PDF 原文…")
        leaf = Path(urlsplit(final_url or url).path).name or "paper.pdf"
        meta = {"title": title.strip()} if title.strip() else None
        try:
            paper = _import_pdf_bytes_with_meta(
                data_root=self._data_root(),
                connect=self._connect,
                pdf_bytes=raw_bytes,
                filename=leaf,
                origin_url=final_url or url,
                import_source="url_pdf",
                meta=meta,
            )
        except (PDFTooLarge, PaperImportError) as exc:
            raise WebSnapshotError(str(exc)) from exc
        _assign_paper_to_collection(self._connect, str(paper["id"]), collection_id)
        _sync_rss_web_job(
            self._connect, job_id, data_root=self._data_root(), saved_paper_id=str(paper["id"])
        )
        self._update(
            job_id,
            status="completed",
            progress="PDF 原文已下载入库",
            title=paper["title"],
            paper=self._public(paper),
            error=None,
            finished_at=time.time(),
        )

    def _run_doi_flow(
        self,
        job_id: str,
        doi: str,
        title: str,
        archive_images: bool,
        collection_id: str | None = None,
    ) -> None:
        existing = _find_paper_by_doi(self._connect, doi)
        if existing is not None:
            _assign_paper_to_collection(self._connect, str(existing["id"]), collection_id)
            self._update(
                job_id,
                status="completed",
                progress="文献库中已存在该 DOI 文献，已保留并同步归类",
                title=str(existing.get("title") or f"DOI: {doi}"),
                paper=self._public(existing),
                error=None,
                finished_at=time.time(),
            )
            return

        self._update(
            job_id,
            status="fetching",
            progress="正在查询 DOI 题录与开放获取原文（OpenAlex / Crossref）…",
        )
        timeout_sec = max(5, min(40, int(self._job_timeout_seconds)))
        meta = _resolve_doi_via_safe_fetch(doi, timeout_sec=timeout_sec)
        if self._is_cancelled(job_id):
            raise _JobCancelled()
        if self._closed.is_set():
            raise WebSnapshotError("服务正在关闭，已终止解析")
        if meta is None:
            raise WebSnapshotError(f"无法从 OpenAlex / Crossref 解析 DOI（{doi}），请核对编号或网络")
        if title.strip() and not meta.get("title"):
            meta["title"] = title.strip()

        # 1. If OpenAlex links an arXiv preprint, use the PDF + companion HTML pipeline and enrich DOI metadata.
        if meta.get("arxiv_id"):
            arxiv_id = str(meta["arxiv_id"])
            self._run_arxiv_pdf_first(
                job_id,
                f"https://arxiv.org/abs/{arxiv_id}",
                arxiv_id,
                str(meta.get("title") or title),
                archive_images,
                None,
                collection_id=collection_id,
                extra_meta=meta,
            )
            return

        # 2. Try lawful open-access PDF URL if available.
        oa_pdf_url = meta.get("oa_pdf_url")
        if isinstance(oa_pdf_url, str) and oa_pdf_url:
            self._update(job_id, status="fetching", progress="发现开放获取链接，正在尝试下载 PDF…")
            try:
                fetch_kwargs: dict[str, Any] = {"max_bytes": MAX_PDF_BYTES}
                if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
                    fetch_kwargs["timeout"] = timeout_sec
                final_url, _ctype, raw_bytes = fetch_safe_url(oa_pdf_url, **fetch_kwargs)
                if self._is_cancelled(job_id):
                    raise _JobCancelled()
                if raw_bytes.lstrip().startswith(b"%PDF-"):
                    self._update(job_id, status="saving", progress="正在入库开放获取 PDF 原文…")
                    leaf = Path(urlsplit(final_url or oa_pdf_url).path).name or f"{doi}.pdf"
                    paper = _import_pdf_bytes_with_meta(
                        data_root=self._data_root(),
                        connect=self._connect,
                        pdf_bytes=raw_bytes,
                        filename=leaf,
                        origin_url=f"https://doi.org/{doi}",
                        import_source="doi",
                        meta=meta,
                    )
                    _assign_paper_to_collection(self._connect, str(paper["id"]), collection_id)
                    self._update(
                        job_id,
                        status="completed",
                        progress="已导入 DOI 开放获取 PDF 全文",
                        title=paper["title"],
                        paper=self._public(paper),
                        error=None,
                        finished_at=time.time(),
                    )
                    return
            except _JobCancelled:
                raise
            except Exception:
                logger.info(
                    "Open-access PDF unavailable for DOI %s; saving metadata stub", doi
                )

        # 3. Paywalled / no OA PDF: persist clean metadata-only record (`pdf_detached=True`) for later PDF attachment.
        self._update(job_id, status="saving", progress="未找到开放 PDF，正在保存 DOI 题录…")
        stub = _store_doi_metadata_stub(connect=self._connect, doi=doi, meta=meta)
        _assign_paper_to_collection(self._connect, str(stub["id"]), collection_id)
        self._update(
            job_id,
            status="completed",
            progress="已导入 DOI 题录（待补齐 PDF，可点击行内「补齐 PDF」关联本地原文）",
            title=stub["title"],
            paper=self._public(stub),
            error=None,
            finished_at=time.time(),
        )

    def _run_arxiv_pdf_first(
        self,
        job_id: str,
        url: str,
        arxiv_id: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        collection_id: str | None = None,
        extra_meta: dict[str, Any] | None = None,
    ) -> None:
        urls = canonical_arxiv_urls(arxiv_id)
        self._update(job_id, status="fetching", progress="正在优先下载 arXiv PDF 原文…")
        timeout_sec = max(5, min(60, int(self._job_timeout_seconds)))
        fetch_kwargs: dict[str, Any] = {"max_bytes": MAX_PDF_BYTES}
        if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
            fetch_kwargs["timeout"] = timeout_sec
        _final_pdf_url, _ctype, raw_bytes = fetch_safe_url(urls["pdf_url"], **fetch_kwargs)

        if self._is_cancelled(job_id):
            raise _JobCancelled()
        if self._closed.is_set():
            raise WebSnapshotError("服务正在关闭，已终止下载")

        if not raw_bytes.lstrip().startswith(b"%PDF-"):
            if "/pdf/" in url.lower():
                raise WebSnapshotError("目标 arXiv 链接未返回有效的 PDF 文件")
            self._run_html_flow(
                job_id, url, title, archive_images, replace_paper_id, collection_id
            )
            return

        self._update(job_id, status="saving", progress="正在入库 arXiv PDF 原文…")
        try:
            pdf_paper = _import_arxiv_pdf_bytes(
                data_root=self._data_root(),
                connect=self._connect,
                pdf_bytes=raw_bytes,
                arxiv_id=arxiv_id,
                title=title,
                urls=urls,
            )
        except (PDFTooLarge, PaperImportError) as exc:
            raise WebSnapshotError(str(exc)) from exc

        if extra_meta:
            patched = _patch_paper_metadata(
                self._connect, str(pdf_paper["id"]), extra_meta, origin_url=urls["abs_url"]
            )
            if patched is not None:
                pdf_paper = patched
        pdf_id = str(pdf_paper["id"])
        _assign_paper_to_collection(self._connect, pdf_id, collection_id)
        _sync_rss_web_job(
            self._connect,
            job_id,
            data_root=self._data_root(),
            saved_paper_id=pdf_id,
        )
        _set_companion_status(
            self._connect,
            pdf_id,
            status="fetching",
            url=urls["html_url"],
            error=None,
            job_id=job_id,
        )
        self._update(
            job_id,
            status="fetching",
            progress="PDF 已就绪，正在同目录同步抓取 HTML 与图表公式…",
            title=pdf_paper["title"],
            paper=self._public(pdf_paper),
        )

        try:
            _fmt, snapshot = self._fetch_html_pipeline(
                job_id,
                urls["html_url"],
                pdf_paper.get("title") or title,
                archive_images,
                target_paper_id=pdf_id,
            )
            if self._is_cancelled(job_id):
                _set_companion_status(
                    self._connect,
                    pdf_id,
                    status="failed",
                    url=urls["html_url"],
                    error="已取消伴随 HTML 同步",
                    fetched_at=time.time(),
                    job_id=None,
                )
                raise _JobCancelled()
            if self._closed.is_set():
                raise WebSnapshotError("服务正在关闭，伴随 HTML 尚未写入")
            updated_paper = _store_companion_web_snapshot(
                data_root=self._data_root(),
                connect=self._connect,
                paper_id=pdf_id,
                snapshot=snapshot,
                url=urls["html_url"],
            )
            self._update(
                job_id,
                status="completed",
                progress="PDF 与同目录 HTML 图表公式同步完成",
                title=updated_paper["title"],
                paper=self._public(updated_paper),
                error=None,
                finished_at=time.time(),
            )
        except _JobCancelled:
            raise
        except Exception as comp_exc:
            err_msg = str(comp_exc)
            is_unavail = "404" in err_msg or "未找到" in err_msg
            updated = _set_companion_status(
                self._connect,
                pdf_id,
                status="unavailable" if is_unavail else "failed",
                url=urls["html_url"],
                error=("arXiv 官网暂未提供该论文的 HTML 版本" if is_unavail else err_msg),
                fetched_at=time.time(),
                job_id=None,
            )
            final_paper = updated or pdf_paper
            self._update(
                job_id,
                status="completed",
                progress=(
                    "PDF 原文已入库（官网暂无可用 HTML，已启用 PDF 原生图表识别）"
                    if is_unavail
                    else "PDF 原文已入库（伴随 HTML 同步失败，可稍后重试）"
                ),
                title=final_paper["title"],
                paper=self._public(final_paper),
                error=None,
                finished_at=time.time(),
            )

    def _run_companion(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        paper_id: str,
    ) -> None:
        try:
            if self._is_cancelled(job_id) or self._closed.is_set():
                _set_companion_status(
                    self._connect,
                    paper_id,
                    status="failed",
                    url=url,
                    error="伴随 HTML 同步已中止",
                    fetched_at=time.time(),
                    job_id=None,
                )
                return
            _set_companion_status(
                self._connect,
                paper_id,
                status="fetching",
                url=url,
                error=None,
                job_id=job_id,
            )
            self._update(
                job_id, status="fetching", progress="正在同目录同步抓取 arXiv HTML 与图表公式…"
            )
            _fmt, snapshot = self._fetch_html_pipeline(
                job_id,
                url,
                title,
                archive_images,
                target_paper_id=paper_id,
            )
            if self._is_cancelled(job_id):
                raise _JobCancelled()
            if self._closed.is_set():
                raise WebSnapshotError("服务正在关闭，未写入伴随 HTML")
            self._update(job_id, status="saving", progress="正在对齐 HTML 图表公式到 PDF 页面…")
            updated_paper = _store_companion_web_snapshot(
                data_root=self._data_root(),
                connect=self._connect,
                paper_id=paper_id,
                snapshot=snapshot,
                url=url,
            )
            self._update(
                job_id,
                status="completed",
                progress="伴随 HTML 已写入同目录并共享图表公式",
                title=updated_paper["title"],
                paper=self._public(updated_paper),
                error=None,
                finished_at=time.time(),
            )
        except _JobCancelled:
            _set_companion_status(
                self._connect,
                paper_id,
                status="failed",
                url=url,
                error="已手动取消同步",
                fetched_at=time.time(),
                job_id=None,
            )
            self._update(
                job_id,
                status="cancelled",
                progress="已取消同步",
                error="已手动取消该伴随 HTML 同步任务",
                finished_at=time.time(),
            )
        except Exception as exc:
            err_msg = str(exc)
            is_unavail = "404" in err_msg or "未找到" in err_msg
            updated = _set_companion_status(
                self._connect,
                paper_id,
                status="unavailable" if is_unavail else "failed",
                url=url,
                error=("arXiv 官网暂未提供该论文的 HTML 版本" if is_unavail else err_msg),
                fetched_at=time.time(),
                job_id=None,
            )
            if self._is_cancelled(job_id):
                return
            if is_unavail:
                self._update(
                    job_id,
                    status="completed",
                    progress="arXiv 官网暂无该论文 HTML 版本，已保留 PDF 原生识别",
                    paper=self._public(updated) if updated else None,
                    error=None,
                    finished_at=time.time(),
                )
            else:
                self._update(
                    job_id,
                    status="failed",
                    progress="伴随 HTML 同步失败",
                    paper=self._public(updated) if updated else None,
                    error=err_msg,
                    finished_at=time.time(),
                )

    def _run(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        prefer_html_only: bool = False,
        collection_id: str | None = None,
        target: dict[str, Any] | None = None,
    ) -> None:
        try:
            if self._is_cancelled(job_id):
                _sync_rss_web_job(
                    self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
                )
                return
            if self._closed.is_set():
                self._update(
                    job_id,
                    status="failed",
                    progress="服务关闭",
                    error="服务正在关闭，抓取已中断",
                )
                _sync_rss_web_job(
                    self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
                )
                return

            kind = str((target or {}).get("kind") or "")
            if kind == "doi" and not prefer_html_only and not replace_paper_id:
                self._run_doi_flow(
                    job_id, str(target["doi"]), title, archive_images, collection_id
                )
                return

            arxiv_id = (
                None
                if prefer_html_only
                else (target or {}).get("arxiv_id") or extract_arxiv_id_from_url_or_text(url)
            )
            if arxiv_id and not (replace_paper_id and replace_paper_id.startswith("web-")):
                self._run_arxiv_pdf_first(
                    job_id,
                    url,
                    str(arxiv_id),
                    title,
                    archive_images,
                    replace_paper_id,
                    collection_id=collection_id,
                )
                return

            if kind == "pdf_url" and not prefer_html_only and not replace_paper_id:
                self._run_direct_pdf_flow(
                    job_id, url, title, archive_images, replace_paper_id, collection_id
                )
                return

            self._run_html_flow(
                job_id, url, title, archive_images, replace_paper_id, collection_id
            )
        except _JobCancelled:
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            self._update(
                job_id,
                status="cancelled",
                progress="已取消抓取",
                error="已手动取消该后台抓取任务",
                finished_at=time.time(),
            )
        except WebSnapshotError as error:
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            if self._is_cancelled(job_id):
                return
            self._update(
                job_id,
                status="failed",
                progress="抓取失败",
                error=str(error),
                finished_at=time.time(),
            )
        except Exception as error:
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            if self._is_cancelled(job_id):
                return
            self._update(
                job_id,
                status="failed",
                progress="抓取失败",
                error=f"后台抓取发生异常：{error}",
                finished_at=time.time(),
            )


def create_web_reader_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], dict[str, Any]],
    public: PublicPaper,
    jobs: WebImportJobs | None = None,
    settings: Any | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api")
    importer = jobs or WebImportJobs(data_root=data_root, connect=connect, public=public)

    def _enabled_plugins() -> set[str]:
        if settings is None:
            return set(default_enabled_format_plugin_ids())
        raw = settings.read()["values"].get("enabled_format_plugins")
        return set(raw) if isinstance(raw, list) else set(default_enabled_format_plugin_ids())

    @router.get("/format-plugins")
    def get_format_plugins():
        enabled = _enabled_plugins()
        exts = [".pdf", *enabled_accept_extensions(enabled)]
        return {
            "plugins": list_format_plugins(enabled),
            "accept": ",".join(exts),
        }

    @router.get("/web/check-duplicate")
    def check_web_duplicate(
        url: str = Query(..., min_length=8, max_length=2048),
        prefer_html_only: bool = Query(False),
    ):
        try:
            validated = validate_public_url(url)
        except SSRFBlockedError as error:
            raise HTTPException(403, str(error)) from error
        except WebSnapshotError as error:
            raise HTTPException(422, str(error)) from error
        matches = find_duplicate_web_papers(connect, validated, prefer_html_only=prefer_html_only)
        return {
            "normalized_url": normalize_exact_url(validated),
            "duplicates": [public(item) for item in matches],
        }

    @router.post("/web/import-url", status_code=202)
    def import_web_url(body: ImportWebUrlBody):
        target_collection = _validate_local_collection_id(connect, body.collection_id)
        try:
            return importer.submit(
                url=body.url,
                title=body.title,
                archive_images=body.archive_images,
                replace_paper_id=body.replace_paper_id,
                prefer_html_only=body.prefer_html_only,
                collection_id=target_collection,
            )
        except SSRFBlockedError as error:
            raise HTTPException(403, str(error)) from error
        except WebSnapshotError as error:
            raise HTTPException(422, str(error)) from error

    @router.post("/web/import-batch", status_code=202)
    def import_web_batch(body: ImportBatchBody):
        target_collection = _validate_local_collection_id(connect, body.collection_id)
        queued: list[dict[str, Any]] = []
        rejected: list[dict[str, str]] = []
        seen_keys: set[str] = set()
        skipped_duplicates = 0

        for raw in body.items:
            cleaned = raw.strip()
            if not cleaned:
                continue
            try:
                parsed = parse_batch_import_line(cleaned)
            except (SSRFBlockedError, WebSnapshotError) as error:
                rejected.append({"input": cleaned, "error": str(error)})
                continue
            dedupe_key = str(parsed["dedupe_key"])
            if dedupe_key in seen_keys:
                skipped_duplicates += 1
                continue
            seen_keys.add(dedupe_key)
            try:
                job = importer.submit(
                    url=cleaned,
                    title="",
                    archive_images=body.archive_images,
                    collection_id=target_collection,
                )
                queued.append(job)
            except (SSRFBlockedError, WebSnapshotError) as error:
                rejected.append({"input": cleaned, "error": str(error)})

        if not queued and not rejected and skipped_duplicates == 0:
            raise HTTPException(422, "请至少提供一条有效的链接、DOI 或 arXiv 编号")
        return {
            "queued": queued,
            "rejected": rejected,
            "skipped_duplicates": skipped_duplicates,
        }

    @router.get("/web/import-jobs")
    def list_web_import_jobs():
        return {"jobs": importer.list_jobs()}

    @router.get("/web/import-jobs/{job_id}")
    def get_web_import_job(job_id: str):
        job = importer.get_job(job_id)
        if job is None:
            raise HTTPException(404, "抓取任务不存在")
        return job

    @router.post("/web/import-jobs/{job_id}/cancel")
    def cancel_web_import_job(job_id: str):
        job = importer.cancel(job_id)
        if job is None:
            raise HTTPException(404, "抓取任务不存在")
        return job

    @router.delete("/web/import-jobs/{job_id}")
    def delete_web_import_job(job_id: str):
        try:
            removed = importer.remove_job(job_id)
        except WebSnapshotError as error:
            raise HTTPException(409, str(error)) from error
        if not removed:
            raise HTTPException(404, "抓取任务不存在")
        return {"deleted": job_id}

    @router.delete("/web/import-jobs")
    def clear_finished_web_import_jobs():
        return {"cleared": importer.clear_finished()}

    def _require_enabled_plugin(plugin: FormatPlugin) -> None:
        if plugin.id not in _enabled_plugins():
            raise HTTPException(
                403, f"格式插件「{plugin.name}」未启用，请在顶部「设置 → 文档格式插件」中开启"
            )

    @router.post("/web/import-content", status_code=201)
    def import_web_content(body: ImportWebContentBody):
        origin = body.origin_url.strip()
        if origin and not origin.startswith(("http://", "https://")):
            raise HTTPException(422, "来源网址仅支持 http:// 或 https://")
        plugin = get_format_plugin(body.format)
        if plugin is None:
            raise HTTPException(422, f"不支持的文档格式：{body.format}")
        _require_enabled_plugin(plugin)
        try:
            snapshot = plugin.parse_text(body.content, origin_url=origin, title_override=body.title)
        except WebSnapshotError as error:
            raise HTTPException(422, str(error)) from error
        paper = _store_web_snapshot(
            data_root=data_root(), connect=connect, snapshot=snapshot, fmt=plugin.id
        )
        return public(paper)

    @router.post("/web/import-file", status_code=201)
    async def import_format_file(
        request: Request,
        filename: str = Query(..., min_length=1, max_length=255),
        title: str = Query(default="", max_length=300),
    ):
        plugin = resolve_plugin_for_filename(filename)
        if plugin is None:
            raise HTTPException(422, f"暂不支持该文件格式：{Path(filename).suffix or filename}")
        _require_enabled_plugin(plugin)
        raw = await request.body()
        if not raw:
            raise HTTPException(422, "上传文件为空")
        if len(raw) > plugin.max_bytes:
            raise HTTPException(413, "上传文档体积超过上限")

        embedded_assets: dict[str, bytes] = {}
        try:
            snapshot = plugin.parse_bytes(
                raw,
                origin_url="",
                title_override=title,
                filename=Path(filename).name,
                assets_out=embedded_assets,
            )
        except WebSnapshotError as error:
            raise HTTPException(422, str(error)) from error
        paper = _store_web_snapshot(
            data_root=data_root(),
            connect=connect,
            snapshot=snapshot,
            fmt=plugin.id,
            original_filename=Path(filename).name,
            embedded_assets=embedded_assets or None,
        )
        return public(paper)

    def _companion_target_sha(paper: dict[str, Any]) -> str | None:
        if paper.get("media_kind") == "web":
            return str(paper.get("sha256") or "") or None
        companion = paper.get("companion_html")
        if isinstance(companion, dict) and companion.get("status") == "ready":
            sha = companion.get("sha256")
            return str(sha) if sha else None
        return None

    @router.post("/papers/{ident}/companion-html/sync", status_code=202)
    def sync_companion_html(
        ident: str,
        body: SyncCompanionHtmlBody | None = Body(default=None),
    ):
        paper = get_paper(ident)
        if paper.get("media_kind") == "web":
            raise HTTPException(409, "网页文章快照无需同步伴随 HTML")
        raw_url = (body.url if body else None) or ""
        resolved_arxiv = (
            extract_arxiv_id_from_url_or_text(raw_url) if raw_url.strip() else paper_arxiv_id(paper)
        )
        if resolved_arxiv:
            target_url = canonical_arxiv_urls(resolved_arxiv)["html_url"]
        elif raw_url.strip():
            target_url = raw_url.strip()
        else:
            raise HTTPException(422, "未能识别该文献的 arXiv 编号，请提供有效的 arXiv 地址")
        try:
            job = importer.submit_companion_html(
                paper_id=ident,
                url=target_url,
                title=str(paper.get("title") or ""),
                archive_images=body.archive_images if body else True,
            )
        except SSRFBlockedError as error:
            raise HTTPException(403, str(error)) from error
        except WebSnapshotError as error:
            raise HTTPException(422, str(error)) from error
        return {"job": job, "paper": public(get_paper(ident))}

    @router.get("/papers/{ident}/web-snapshot")
    def get_web_snapshot(ident: str):
        paper = get_paper(ident)
        if _companion_target_sha(paper) is None:
            raise HTTPException(404, "该文献暂无可用的网页文章或伴随 HTML 快照")
        try:
            return load_verified_web_snapshot(data_root(), paper)
        except WebSnapshotError as error:
            raise HTTPException(409, str(error)) from error

    @router.get("/papers/{ident}/assets/{asset_name}")
    def get_web_asset(ident: str, asset_name: str):
        paper = get_paper(ident)
        if not ASSET_NAME_RE.fullmatch(asset_name):
            raise HTTPException(404, "资源名称无效")
        root = data_root().resolve()
        asset_path = (root / ident / "assets" / asset_name).resolve()
        if not asset_path.is_relative_to(root / ident / "assets") or not asset_path.is_file():
            raise HTTPException(404, "图片资源不存在")
        if paper.get("media_kind") != "web" and not (
            (root / ident / "web_snapshot.json").is_file()
            or isinstance(paper.get("companion_html"), dict)
        ):
            raise HTTPException(404, "资源不存在")
        return FileResponse(asset_path, headers={"Cache-Control": "private, max-age=86400"})

    @router.get("/papers/{ident}/web-highlights")
    def get_web_highlights(ident: str):
        paper = get_paper(ident)
        target_sha = _companion_target_sha(paper)
        if target_sha is None:
            raise HTTPException(404, "该文献不是网页文章快照，也无伴随 HTML")
        try:
            load_verified_web_snapshot(data_root(), paper)
        except WebSnapshotError as error:
            raise HTTPException(409, str(error)) from error
        snap_id = snapshot_id_for(paper["id"], target_sha)
        with closing(connect()) as db:
            WorkbenchStore.initialize(db)
            rows = db.execute(
                """
                SELECT id, color, quote, comment, locator_json, sort_index, updated_at
                FROM highlights
                WHERE snapshot_id = ? AND mark_type = 'web_highlight'
                ORDER BY sort_index ASC, updated_at ASC, id ASC
                """,
                (snap_id,),
            ).fetchall()
            ver_row = db.execute(
                "SELECT version FROM canvas_layouts WHERE scope_key = ?",
                (f"web-highlights:{snap_id}",),
            ).fetchone()
        version = int(ver_row[0]) if ver_row else 0
        items = []
        for row in rows:
            locator = json.loads(row[4])
            items.append(
                {
                    "id": row[0],
                    "blockId": locator["blockId"],
                    "start": locator["start"],
                    "end": locator["end"],
                    "quote": row[2],
                    "color": row[1],
                    "comment": row[3],
                    **({"lineRange": locator["lineRange"]} if locator.get("lineRange") else {}),
                    **({"selector": locator["selector"]} if locator.get("selector") else {}),
                }
            )
        return {"version": version, "source_sha256": target_sha, "highlights": items}

    @router.put("/papers/{ident}/web-highlights")
    def save_web_highlights(ident: str, body: SaveWebHighlightsBody):
        paper = get_paper(ident)
        target_sha = _companion_target_sha(paper)
        if target_sha is None:
            raise HTTPException(404, "该文献不是网页文章快照，也无伴随 HTML")
        try:
            snapshot = load_verified_web_snapshot(data_root(), paper)
        except WebSnapshotError as error:
            raise HTTPException(409, str(error)) from error

        seen: set[str] = set()
        for item in body.highlights:
            if item.id in seen:
                raise HTTPException(422, "网页高亮 ID 重复")
            seen.add(item.id)
            if not HEX_COLOR_RE.fullmatch(item.color):
                raise HTTPException(422, "网页高亮颜色无效")
            try:
                verify_web_anchor_in_snapshot(
                    snapshot,
                    {"blockId": item.blockId, "start": item.start, "end": item.end},
                    item.quote,
                )
            except WebSnapshotError as error:
                raise HTTPException(422, str(error)) from error

        now = time.time()
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if paper.get("media_kind") == "web":
                WorkbenchStore.initialize(db)
                snap_id = WorkbenchStore.ensure_material_from_paper(db, paper)
            else:
                snap_id = _ensure_companion_snapshot_row(db, paper, snapshot)
            scope_key = f"web-highlights:{snap_id}"
            ver_row = db.execute(
                "SELECT version FROM canvas_layouts WHERE scope_key = ?", (scope_key,)
            ).fetchone()
            current_version = int(ver_row[0]) if ver_row else 0
            if body.base_version != current_version:
                raise HTTPException(409, "网页高亮已在其他窗口更新，请重新载入")
            next_version = current_version + 1
            db.execute(
                """
                INSERT INTO canvas_layouts (
                    scope_key, material_id, version, viewport_json,
                    collapsed_ids_json, node_positions_json
                ) VALUES (?, ?, ?, '{}', '[]', '{}')
                ON CONFLICT(scope_key) DO UPDATE SET version = excluded.version
                """,
                (scope_key, paper["id"], next_version),
            )
            # A highlight keeps its time unless it changed: merging with another machine's copy
            # goes by these, highlight by highlight.
            before = {
                row[0]: (tuple(row[1:5]), row[5])
                for row in db.execute(
                    "SELECT id, color, quote, comment, locator_json, updated_at FROM highlights"
                    " WHERE snapshot_id = ? AND mark_type = 'web_highlight'",
                    (snap_id,),
                )
            }
            db.execute(
                "DELETE FROM highlights WHERE snapshot_id = ? AND mark_type = 'web_highlight'",
                (snap_id,),
            )
            for item in body.highlights:
                locator = {
                    "blockId": item.blockId,
                    "start": item.start,
                    "end": item.end,
                    **({"lineRange": item.lineRange} if item.lineRange else {}),
                    **({"selector": item.selector} if item.selector else {}),
                }
                sort_index = f"{item.blockId}:{item.start:06d}"
                locator_json = json.dumps(locator, ensure_ascii=False, sort_keys=True)
                content = (item.color.lower(), item.quote, item.comment, locator_json)
                was, saved_at = before.get(item.id, (None, now))
                db.execute(
                    """
                    INSERT INTO highlights (
                        id, snapshot_id, mark_type, color, quote, comment,
                        locator_json, sort_index, updated_at
                    ) VALUES (?, ?, 'web_highlight', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        snap_id,
                        *content,
                        sort_index,
                        saved_at if was == content else now,
                    ),
                )
            # Ids this save brought are the reader's: imports and syncs never come through here.
            reading_events.record(
                db,
                "highlight",
                paper["id"],
                [item.id for item in body.highlights if item.id not in before],
                at=now,
            )
            glossed = set(body.gloss_ids)
            reading_events.record(
                db,
                "gloss",
                paper["id"],
                [item.id for item in body.highlights if item.id in glossed],
                at=now,
            )
        return {
            "version": next_version,
            "source_sha256": target_sha,
            "highlights": [item.model_dump(exclude_none=True) for item in body.highlights],
        }

    return router
