"""What an import from the web leaves in the library: web snapshots, a PDF's companion HTML,
downloaded PDFs, and DOI records still waiting for their PDF.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, TypedDict, cast
from urllib.parse import urlsplit

from fastapi import HTTPException

from xuntu.core import materials, paper_records
from xuntu.core.limits import MAX_PDF_BYTES
from xuntu.core.materials import snapshot_id_for
from xuntu.core.paper_types import CompanionHtmlMeta, PaperRecord, PublicPaper
from xuntu.library.metadata_extractor import extract_local_identifiers
from xuntu.library.paper_hierarchy import (
    bump_org_version,
    delete_single_paper_in_tx,
    safe_remove_paper_dir,
    table_exists,
)
from xuntu.library.paper_store import PaperStore, PDFTooLarge, upload_filename
from xuntu.library.zotero_library import build_citation_key
from xuntu.parsing.arxiv_companion import (
    clear_companion_materials_cache,
    extract_arxiv_id_from_url_or_text,
    load_or_build_companion_materials,
    paper_arxiv_id,
    strip_arxiv_version,
)
from xuntu.parsing.doi_lookup import _normalize_doi_key, normalize_exact_url
from xuntu.parsing.format_plugins import get_format_plugin
from xuntu.parsing.web_snapshot import WebSnapshotError, load_verified_web_snapshot

logger = logging.getLogger(__name__)

# From a web version's file being replaced until it is committed or put back. The database's own lock
# does not do: SQLite lets it go before it says that a commit failed.
_COMPANION_FILE_LOCK = threading.Lock()

ASSET_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(?:png|jpg|webp|gif)$")


def find_duplicate_web_papers(
    connect: Callable[[], sqlite3.Connection],
    url: str,
    *,
    prefer_html_only: bool = False,
) -> list[PaperRecord]:
    target = normalize_exact_url(url)
    target_arxiv = None if prefer_html_only else extract_arxiv_id_from_url_or_text(url)
    target_arxiv_base = strip_arxiv_version(target_arxiv).lower() if target_arxiv else None
    matches: list[PaperRecord] = []
    with closing(connect()) as db:
        papers = paper_records.load_all(db)
    for item in papers.values():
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


class OverwriteLoss(TypedDict):
    """How many of each thing the reader made go with a web article when it is replaced (#103)."""

    highlights: int
    comments: int
    ink: int
    problems: int
    verdict: int
    conversations: int
    figure_edits: int
    guide: int


def _overwrite_loss(db: sqlite3.Connection, paper: PaperRecord) -> OverwriteLoss:
    """Counted from what `delete_single_paper_in_tx` deletes. A PDF is never replaced."""

    def count(table: str, where: str = "paper_id = ?", what: str = "COUNT(*)") -> int:
        if paper.get("media_kind") != "web" or not table_exists(db, table):
            return 0
        row = db.execute(f"SELECT {what} FROM {table} WHERE {where}", (paper["id"],)).fetchone()
        return int(row[0] or 0)

    marked = "snapshot_id IN (SELECT id FROM material_snapshots WHERE material_id = ?)"
    commented = f"{marked} AND TRIM(comment, ' ' || char(9, 10, 13)) <> ''"
    strokes = "SUM(json_array_length(payload_json))"
    return {
        "highlights": count("highlights", marked),
        "comments": count("highlights", commented),
        "ink": count("pdf_ink_strokes", "json_valid(payload_json) AND paper_id = ?", strokes),
        "problems": count("paper_problems"),
        "verdict": count("paper_verdicts"),
        "conversations": count("paper_conversations"),
        "figure_edits": count("image_annotations")
        + count("formula_overrides")
        + count("material_curation")
        + count("latex_macros"),
        "guide": count("material_overviews", "material_id = ?"),
    }


def public_with_overwrite_loss(
    connect: Callable[[], sqlite3.Connection], papers: list[PaperRecord], public: PublicPaper
) -> list[dict[str, Any]]:
    with closing(connect()) as db:
        return [{**public(p), "overwrite_loss": _overwrite_loss(db, p)} for p in papers]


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
) -> PaperRecord:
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
        old_paper: PaperRecord | None = None
        if replace_paper_id and replace_paper_id != ident:
            candidate = paper_records.load(db, replace_paper_id)
            if candidate is not None and candidate.get("media_kind") == "web":
                old_paper = candidate

        existing = paper_records.load(db, ident)
        if existing is not None:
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
            paper_records.save(db, paper)
            materials.initialize(db)
            materials.ensure_material_from_paper(db, paper)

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
            for item in paper_records.load_all(db).values():
                if item.get("parent_paper_id") == superseded_id and item["id"] != ident:
                    item["parent_paper_id"] = ident
                    item["updated_at"] = now
                    paper_records.save(db, item)
            delete_single_paper_in_tx(db, superseded_id)
            bump_org_version(db)

    if superseded_id is not None:
        safe_remove_paper_dir(data_root, superseded_id)
    return paper


def has_web_version(data_root: Path, paper: PaperRecord) -> bool:
    """Whether the PDF's stored web version is whole, whatever its last fetch came to (#104)."""
    if paper.get("media_kind") == "web" or not (paper.get("companion_html") or {}).get("sha256"):
        return False
    try:
        load_verified_web_snapshot(data_root, paper)
    except (OSError, ValueError):  # WebSnapshotError is a ValueError
        return False
    return True


def _keep_in_tx(db: sqlite3.Connection, data_root: Path, paper: PaperRecord) -> bool:
    if not has_web_version(data_root, paper):
        return False
    companion = paper.get("companion_html") or {}
    if companion.get("status") != "ready":
        # `updated_at` stays: the reader changed nothing, and a merge keeps the later record.
        opened = {**companion, "status": "ready", "error": None, "job_id": None}
        paper["companion_html"] = cast(CompanionHtmlMeta, opened)
        paper_records.save(db, paper)
    return True


def keep_web_version(
    data_root: Path, connect: Callable[[], sqlite3.Connection], paper_id: str
) -> PaperRecord | None:
    """The paper, its web version open, if it has a whole one: then none needs fetching."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        paper = paper_records.load(db, paper_id)
        return paper if paper is not None and _keep_in_tx(db, data_root, paper) else None


def _set_companion_status(
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    **fields: Any,
) -> PaperRecord | None:
    """Persist partial companion_html status fields onto a PDF paper record. A whole web version
    stays open while another is fetched, and when that fails."""
    try:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            paper = paper_records.load(db, paper_id)
            if paper is None or paper.get("media_kind") == "web":
                return None
            if _keep_in_tx(db, data_root, paper):
                return paper
            companion = {**(paper.get("companion_html") or {}), **fields}
            paper["companion_html"] = cast(CompanionHtmlMeta, companion)
            if fields.get("status") in {"ready", "unavailable", "failed"}:
                paper["updated_at"] = time.time()
            paper_records.save(db, paper)
            return paper
    except sqlite3.Error:
        return None


def _ensure_companion_snapshot_row(
    db: sqlite3.Connection,
    paper: PaperRecord,
    snapshot: dict[str, Any],
) -> str:
    """Register companion web_snapshot.json in material_snapshots without altering PDF active_snapshot_id.

    The caller sets the tables up before its transaction: `materials.initialize` commits."""
    materials.ensure_material_from_paper(db, paper)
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
) -> PaperRecord:
    """Write co-located `web_snapshot.json` into DATA/<paper_id>/ and update companion_html metadata.

    The file and the record change together: if either cannot be written, the web version that was
    there is still the one that opens."""
    root = data_root.resolve()
    directory = (root / paper_id).resolve()
    if directory.parent != root or directory.name != paper_id:
        raise WebSnapshotError("文献目录无效")
    directory.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")

    blocks = snapshot.get("blocks") or []
    fig_cnt = sum(1 for b in blocks if b.get("kind") == "figure")
    tbl_cnt = sum(1 for b in blocks if b.get("kind") == "table")
    eq_cnt = sum(1 for b in blocks if b.get("kind") == "math_block")
    now = time.time()

    snap_file = directory / "web_snapshot.json"
    new_file = directory / f"web_snapshot.json.{uuid.uuid4().hex}.tmp"
    old_file = new_file.with_suffix(".old")
    replaced = False
    try:
        new_file.write_bytes(encoded)
        with _COMPANION_FILE_LOCK, closing(connect()) as db:
            materials.initialize(db)  # first: it commits what is open
            db.execute("BEGIN IMMEDIATE")
            try:
                paper = paper_records.load(db, paper_id)
                if paper is None:
                    raise WebSnapshotError("关联 PDF 文献不存在，无法保存伴随 HTML")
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
                paper_records.save(db, paper)
                _ensure_companion_snapshot_row(db, paper, snapshot)
                if snap_file.is_file():
                    shutil.copyfile(snap_file, old_file)
                new_file.replace(snap_file)
                replaced = True
                db.commit()
            except BaseException:
                if replaced and old_file.is_file():
                    old_file.replace(snap_file)  # refused while it is read: the old one stays beside
                elif replaced:
                    snap_file.unlink(missing_ok=True)
                else:
                    old_file.unlink(missing_ok=True)
                raise
        old_file.unlink(missing_ok=True)
    finally:
        new_file.unlink(missing_ok=True)
    clear_companion_materials_cache(root, paper_id)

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
) -> PaperRecord:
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
            current = paper_records.load(db, imported["id"])
            if current is not None:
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
                    paper_records.save(db, current)
                imported = current
    return imported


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


def _find_paper_by_doi(connect: Callable[[], sqlite3.Connection], doi: str) -> PaperRecord | None:
    target = _normalize_doi_key(doi)
    if not target:
        return None
    with closing(connect()) as db:
        if not table_exists(db, "papers"):
            return None
        for item in paper_records.load_all(db).values():
            if _normalize_doi_key(item.get("doi")) == target:
                return item
    return None


def _patch_paper_metadata(
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    meta: dict[str, Any],
    *,
    origin_url: str | None = None,
) -> PaperRecord | None:
    """Enrich an imported paper with resolved DOI/bibliographic metadata without overwriting user edits."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = paper_records.load(db, paper_id)
        if current is None:
            return None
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
            paper_records.save(db, current)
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
) -> PaperRecord:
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
) -> PaperRecord:
    """Create a metadata-only PDF placeholder (`pdf_detached=True`) awaiting later PDF attachment."""
    norm = _normalize_doi_key(doi)
    ident = f"doi-{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:20]}"
    now = time.time()
    title = str(meta.get("title") or f"DOI:{doi}").strip()
    authors = list(meta.get("authors") or [])
    citation_key = build_citation_key(authors, meta.get("year"), title)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", doi).strip("._-")[:80] or ident
    paper: PaperRecord = {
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
        existing = paper_records.load(db, ident)
        if existing is not None:
            return existing
        paper_records.save(db, paper)
        materials.initialize(db)
        materials.ensure_material_from_paper(db, paper)
    return paper
