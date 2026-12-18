"""Cross-platform backup export, import, and split metadata/PDF migration."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import platform
import re
import sqlite3
import stat
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError
from pypdf.errors import PdfReadError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from xuntu.agent.pi_agent import PI_AGENT_SCHEMA
from xuntu.core.paper_types import PublicPaper
from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.organization import bump_version, init_organization
from xuntu.library.paper_conversations import ensure_tables as ensure_conversation_tables
from xuntu.library.paper_critique import KIND_LABELS as CRITIQUE_KIND_LABELS
from xuntu.library.paper_critique import ensure_tables as ensure_critique_tables
from xuntu.library.paper_critique import grade_map as critique_grade_map
from xuntu.library.paper_store import (
    COPY_CHUNK_BYTES,
    MAX_PDF_BYTES,
    PaperImportError,
    PaperStore,
    PDFTooLarge,
    SourceIntegrityError,
    copy_pdf_snapshot,
    source_pdf_path,
    upload_filename,
    write_pdf_upload,
)
from xuntu.library.rss_adapters import SourceKind
from xuntu.library.rss_feeds import DEFAULT_INTERVAL_MINUTES, ensure_rss_schema
from xuntu.migration_sync import (
    CONFLICT_FILE_RE,
    Base,
    Conflict,
    both_changed,
    conflicts_dir,
    describe_side,
    files_held_elsewhere,
    keep_only,
    last_exchange,
    list_conflicts,
    record_received,
    select_papers,
)
from xuntu.migration_sync import ensure_tables as ensure_sync_tables
from xuntu.parsing.document import inspect_pdf
from xuntu.parsing.web_snapshot import MAX_IMAGE_BYTES
from xuntu.reader.figure_editor import IMAGE_ANNOTATIONS_SCHEMA
from xuntu.reader.latex_macros import ensure_table as ensure_latex_macros_table
from xuntu.reader.reading_positions import ReadingPosition, save_position

BACKUP_SCHEMA = "xuntu-backup@1"
MAX_IMPORT_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_UNCOMPRESSED_TOTAL_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
MAX_ARCHIVE_ENTRIES = 20_000
MAX_METADATA_ENTRY_BYTES = 64 * 1024 * 1024  # 64 MiB

PAPER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_ASSET_RE = re.compile(r"^[A-Za-z0-9._-]{1,180}$")
METRAIL_FILE_RE = re.compile(r"^metrail-[0-9a-f]{64}\.jsonl$")
STRUCTURE_FILE_RE = re.compile(r"^structure-[0-9a-f]{64}\.json$")

ExportScope = Literal["metadata", "files", "full"]

PORTABLE_SETTINGS_KEYS = (
    "parser_mode",
    "vlm_provider",
    "vlm_url",
    "vlm_model",
    "vlm_timeout",
    "vlm_max_output_tokens",
    "vlm_render_scale",
    "vlm_response_format",
    "vlm_use_proxy",
    "model_url",
    "model_name",
    "model_timeout",
    "model_max_input_chars",
    "model_max_output_tokens",
    "model_response_format",
    "model_enable_thinking",
    "ai_models",
    "ai_roles",
    "enabled_format_plugins",
)


class MigrationError(ValueError):
    """Domain error mapped cleanly to an HTTP status code."""

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _fetch_dicts(
    db: sqlite3.Connection, table_name: str, order_by: str = ""
) -> list[dict[str, Any]]:
    if not _table_exists(db, table_name):
        return []
    suffix = f" ORDER BY {order_by}" if order_by else ""
    return [dict(row) for row in db.execute(f"SELECT * FROM {table_name}{suffix}")]


def _ensure_all_tables(db: sqlite3.Connection) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    init_organization(db)
    WorkbenchStore.initialize(db)
    db.executescript(PI_AGENT_SCHEMA)
    db.executescript(IMAGE_ANNOTATIONS_SCHEMA)
    ensure_rss_schema(db)
    ensure_latex_macros_table(db)
    ensure_critique_tables(db)
    ensure_conversation_tables(db)
    ensure_sync_tables(db)
    run_schema_migrations(db)
    if db.in_transaction:
        db.commit()


def _safe_regular_file(path: Path, *, max_bytes: int | None = None) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    if max_bytes is not None:
        try:
            if path.stat().st_size > max_bytes:
                return False
        except OSError:
            return False
    return True


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _sanitize_exported_paper(paper: dict[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in paper.items() if k not in ("path", "pdf_detached")}
    if cleaned.get("state") in ("queued", "uploading", "parsing"):
        if cleaned.get("parse_artifact") and cleaned.get("structure_snapshot"):
            cleaned["state"] = "ready"
        else:
            cleaned["state"] = "imported"
        cleaned.pop("parse_progress", None)
    if isinstance(cleaned.get("companion_html"), dict):
        comp = dict(cleaned["companion_html"])
        comp["job_id"] = None
        if comp.get("status") in ("queued", "fetching"):
            if comp.get("sha256"):
                comp["status"] = "ready"
                comp["error"] = None
            else:
                comp["status"] = "failed"
                comp["error"] = comp.get("error") or "导出时伴随 HTML 尚未完成同步"
        cleaned["companion_html"] = comp
    return cleaned


# What a parse run writes on the paper. These move as a set: half of one run is not a parse.
PARSE_FIELDS = (
    "state",
    "parser_provider",
    "remote_id",
    "remote_state",
    "mineru_data_id",
    "started_at",
    "error",
    "parse_artifact",
    "parse_provenance",
    "parse_progress",
    "parse_service_url",
    "parse_attempts",
    "structure_snapshot",
    "block_count",
    "region_count",
)


def _merge_paper(current: dict[str, Any], incoming: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """The newer record, with whichever side's finished parse; and whether that is theirs."""
    theirs_newer = float(incoming.get("updated_at") or 0.0) > float(
        current.get("updated_at") or 0.0
    )
    newer, older = (incoming, current) if theirs_newer else (current, incoming)
    if older.get("state") != "ready" or newer.get("state") == "ready":
        return dict(newer), theirs_newer
    merged = {key: value for key, value in newer.items() if key not in PARSE_FIELDS}
    merged.update({key: older[key] for key in PARSE_FIELDS if key in older})
    return merged, not theirs_newer


def _topological_collections(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order collections so parent rows always precede children."""
    by_id = {row["id"]: row for row in rows if isinstance(row.get("id"), str)}
    ordered: list[dict[str, Any]] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(cid: str) -> None:
        if cid in visited or cid in visiting:
            return
        row = by_id.get(cid)
        if row is None:
            return
        visiting.add(cid)
        parent_id = row.get("parent_id")
        if isinstance(parent_id, str) and parent_id in by_id:
            visit(parent_id)
        visiting.remove(cid)
        visited.add(cid)
        ordered.append(row)

    for cid in sorted(by_id):
        visit(cid)
    return ordered


def _configured_library_roots(values: dict[str, Any]) -> list[Path]:
    raw_library = str(values.get("library_path") or "").strip()
    library_root = Path(raw_library).expanduser().resolve() if raw_library else None
    raw_db = str(values.get("zotero_database") or "").strip()
    explicit_db = Path(raw_db).expanduser().resolve() if raw_db else None
    storage_root = (explicit_db.parent / "storage").resolve() if explicit_db else None

    candidates = [
        root for root in (library_root, storage_root) if root is not None and root.is_dir()
    ]
    deduped: list[Path] = []
    for root in candidates:
        if any(existing == root or root.is_relative_to(existing) for existing in deduped):
            continue
        deduped = [existing for existing in deduped if not existing.is_relative_to(root)]
        deduped.append(root)
    return deduped


def _iter_lightweight_paper_files(
    paper_dir: Path,
    paper_id: str,
    *,
    include_parse_artifacts: bool,
) -> list[tuple[Path, str, str]]:
    """Return `(disk_path, zip_rel_path, kind)` for non-binary-PDF per-paper files."""
    if not paper_dir.is_dir() or paper_dir.is_symlink():
        return []
    entries: list[tuple[Path, str, str]] = []
    fixed = [
        ("data/pdf_annotations.json", "annotations"),
        ("data/knowledge.sqlite3", "legacy_knowledge"),
        ("web_snapshot.json", "web_snapshot"),
    ]
    if include_parse_artifacts:
        fixed.append(("document.json", "parse_document"))
    for rel, kind in fixed:
        candidate = paper_dir / rel
        if _safe_regular_file(candidate, max_bytes=MAX_METADATA_ENTRY_BYTES):
            entries.append((candidate, f"papers/{paper_id}/{rel}", kind))

    revisions_dir = paper_dir / "data" / "revisions"
    if revisions_dir.is_dir() and not revisions_dir.is_symlink():
        for rev_file in sorted(revisions_dir.iterdir()):
            if (
                SAFE_ASSET_RE.fullmatch(rev_file.name)
                and rev_file.name.endswith(".json")
                and not CONFLICT_FILE_RE.fullmatch(rev_file.name)
                and _safe_regular_file(rev_file, max_bytes=MAX_METADATA_ENTRY_BYTES)
            ):
                entries.append(
                    (
                        rev_file,
                        f"papers/{paper_id}/data/revisions/{rev_file.name}",
                        "annotation_revision",
                    )
                )

    if include_parse_artifacts:
        for child in sorted(paper_dir.iterdir()):
            if (
                METRAIL_FILE_RE.fullmatch(child.name) or STRUCTURE_FILE_RE.fullmatch(child.name)
            ) and (_safe_regular_file(child, max_bytes=MAX_METADATA_ENTRY_BYTES)):
                entries.append((child, f"papers/{paper_id}/{child.name}", "parse_artifact"))
    return entries


def migration_status(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
) -> dict[str, Any]:
    """Return current inventory, missing PDF list, and estimated split-bundle sizes."""
    root = data_root.resolve()
    pdf_count = 0
    web_count = 0
    present_pdf_count = 0
    missing_papers: list[dict[str, Any]] = []
    metadata_bytes = 0
    pdf_bytes = 0
    web_asset_bytes = 0
    collections_count = 0
    highlights_count = 0
    guides_count = 0
    agent_sessions_count = 0
    papers_by_id: dict[str, dict[str, Any]] = {}

    with closing(connect()) as db:
        papers_rows = _fetch_dicts(db, "papers") if _table_exists(db, "papers") else []
        for row in papers_rows:
            paper_id = str(row["id"])
            if not PAPER_ID_RE.fullmatch(paper_id):
                continue
            paper = json.loads(row["payload"])
            papers_by_id[paper_id] = paper
            media_kind = paper.get("media_kind", "pdf")
            paper_dir = root / paper_id
            for disk_path, _, _ in _iter_lightweight_paper_files(
                paper_dir, paper_id, include_parse_artifacts=True
            ):
                try:
                    metadata_bytes += disk_path.stat().st_size
                except OSError:
                    pass
            if media_kind == "web":
                web_count += 1
            else:
                pdf_count += 1
                src_pdf = paper_dir / "source.pdf"
                if _safe_regular_file(src_pdf):
                    present_pdf_count += 1
                    try:
                        pdf_bytes += src_pdf.stat().st_size
                    except OSError:
                        pass
                else:
                    missing_papers.append(
                        {
                            "id": paper_id,
                            "title": paper.get("title") or paper.get("filename") or paper_id,
                            "filename": paper.get("filename") or f"{paper_id}.pdf",
                            "sha256": paper.get("sha256") or "",
                            "bytes": int(paper.get("bytes") or 0),
                            "page_count": int(paper.get("page_count") or 0),
                        }
                    )
            assets_dir = paper_dir / "assets"
            if assets_dir.is_dir() and not assets_dir.is_symlink():
                for asset in assets_dir.iterdir():
                    if SAFE_ASSET_RE.fullmatch(asset.name) and _safe_regular_file(
                        asset, max_bytes=MAX_IMAGE_BYTES
                    ):
                        try:
                            web_asset_bytes += asset.stat().st_size
                        except OSError:
                            pass

        if _table_exists(db, "collections"):
            collections_count = int(
                db.execute("SELECT COUNT(*) FROM collections WHERE source = 'local'").fetchone()[0]
            )
        if _table_exists(db, "highlights"):
            highlights_count = int(db.execute("SELECT COUNT(*) FROM highlights").fetchone()[0])
        if _table_exists(db, "material_overviews"):
            guides_count = int(db.execute("SELECT COUNT(*) FROM material_overviews").fetchone()[0])
        if _table_exists(db, "agent_sessions"):
            agent_sessions_count = int(
                db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0]
            )

    sqlite_file = root / "xuntu.sqlite3"
    if sqlite_file.is_file():
        try:
            # Add conservative overhead estimate beyond raw DB size when small.
            metadata_bytes += min(sqlite_file.stat().st_size, 64 * 1024 * 1024)
        except OSError:
            pass

    settings_values = settings.read()["values"]
    library_roots = _configured_library_roots(settings_values)
    missing_papers.sort(key=lambda item: (item["title"].casefold(), item["id"]))
    return {
        "schema": BACKUP_SCHEMA,
        "paper_count": pdf_count + web_count,
        "pdf_count": pdf_count,
        "web_count": web_count,
        "present_pdf_count": present_pdf_count,
        "missing_pdf_count": len(missing_papers),
        "missing_papers": missing_papers,
        "collections_count": collections_count,
        "highlights_count": highlights_count,
        "guides_count": guides_count,
        "agent_sessions_count": agent_sessions_count,
        "estimated_metadata_bytes": metadata_bytes,
        "estimated_pdf_bytes": pdf_bytes,
        "estimated_web_asset_bytes": web_asset_bytes,
        "estimated_files_bytes": pdf_bytes + web_asset_bytes,
        "estimated_full_bytes": metadata_bytes + pdf_bytes + web_asset_bytes,
        "library_path_configured": len(library_roots) > 0,
        "conflicts": list_conflicts(root, papers_by_id),
    }


def _backup_sqlite_bytes(src_path: Path) -> bytes:
    """Create a WAL-consistent snapshot of a per-paper SQLite database."""
    handle = tempfile.NamedTemporaryFile(prefix="xuntu-kb-", suffix=".sqlite3", delete=False)
    tmp_path = Path(handle.name)
    handle.close()
    try:
        with (
            closing(sqlite3.connect(src_path)) as src_db,
            closing(sqlite3.connect(tmp_path)) as dst_db,
        ):
            src_db.backup(dst_db)
        return tmp_path.read_bytes()
    finally:
        _unlink_quietly(tmp_path)


def _knowledge_graph_state(raw: bytes) -> tuple[int, str]:
    """`(version, payload)` of a serialized per-paper `knowledge.sqlite3`; version -1 if unreadable."""
    if not raw.startswith(b"SQLite format 3\x00"):
        return -1, ""
    handle = tempfile.NamedTemporaryFile(prefix="xuntu-kbver-", suffix=".sqlite3", delete=False)
    tmp_path = Path(handle.name)
    handle.close()
    try:
        tmp_path.write_bytes(raw)
        with closing(sqlite3.connect(tmp_path)) as db:
            if not _table_exists(db, "graph"):
                return -1, ""
            row = db.execute("SELECT payload FROM graph WHERE id = 1").fetchone()
            if row is None:
                return -1, ""
            ver = json.loads(row[0]).get("version")
            return (ver, row[0]) if type(ver) is int and ver >= 0 else (-1, "")
    except (OSError, sqlite3.DatabaseError, ValueError, TypeError):
        return -1, ""
    finally:
        _unlink_quietly(tmp_path)


def _merge_pdf_annotations_json(
    existing_bytes: bytes,
    incoming_bytes: bytes,
    *,
    updated_ids: set[str],
    newer_here_ids: set[str],
    prefer_incoming: bool,
) -> bytes | None:
    """Non-destructively merge incoming `data/pdf_annotations.json` with existing file.

    `prefer_incoming` (their paper record is newer) decides only for annotations whose own
    timestamps do not: one that was edited later here is in `newer_here_ids` and stays.
    """
    try:
        incoming = json.loads(incoming_bytes)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(incoming, dict) or not isinstance(incoming.get("annotations"), list):
        return None
    try:
        existing = json.loads(existing_bytes)
    except (ValueError, UnicodeDecodeError):
        return incoming_bytes
    if not isinstance(existing, dict) or not isinstance(existing.get("annotations"), list):
        return incoming_bytes

    ex_sha = existing.get("source_sha256")
    in_sha = incoming.get("source_sha256")
    if isinstance(ex_sha, str) and isinstance(in_sha, str) and ex_sha != in_sha:
        return None

    def take(annotation_id: str) -> bool:
        return annotation_id in updated_ids or (
            prefer_incoming and annotation_id not in newer_here_ids
        )

    merged = dict(existing)
    merged_anns = [dict(a) if isinstance(a, dict) else a for a in existing["annotations"]]
    ann_pos_by_id: dict[str, int] = {}
    for idx, item in enumerate(merged_anns):
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            ann_pos_by_id[item["id"]] = idx

    changed = False
    for item in incoming["annotations"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        aid = item["id"]
        if aid not in ann_pos_by_id:
            ann_pos_by_id[aid] = len(merged_anns)
            merged_anns.append(item)
            changed = True
        elif take(aid) and merged_anns[ann_pos_by_id[aid]] != item:
            merged_anns[ann_pos_by_id[aid]] = item
            changed = True
    merged["annotations"] = merged_anns

    ex_entities_raw = existing.get("entities")
    merged_entities = list(ex_entities_raw) if isinstance(ex_entities_raw, list) else []
    ent_pos_by_key: dict[tuple[str, str], int] = {}
    for idx, ent in enumerate(merged_entities):
        if isinstance(ent, dict) and isinstance(ent.get("annotation_id"), str):
            key = (ent["annotation_id"], str(ent.get("annotator_id") or "local"))
            ent_pos_by_key[key] = idx

    in_entities_raw = incoming.get("entities")
    if isinstance(in_entities_raw, list):
        for ent in in_entities_raw:
            if not isinstance(ent, dict) or not isinstance(ent.get("annotation_id"), str):
                continue
            key = (ent["annotation_id"], str(ent.get("annotator_id") or "local"))
            if key not in ent_pos_by_key:
                ent_pos_by_key[key] = len(merged_entities)
                merged_entities.append(ent)
                changed = True
            elif take(key[0]) and merged_entities[ent_pos_by_key[key]] != ent:
                merged_entities[ent_pos_by_key[key]] = ent
                changed = True
    merged["entities"] = merged_entities

    ex_cfg = existing.get("configuration")
    in_cfg = incoming.get("configuration")
    if isinstance(ex_cfg, dict) and isinstance(in_cfg, dict):
        ex_ann_list = ex_cfg.get("annotators")
        in_ann_list = in_cfg.get("annotators")
        if isinstance(ex_ann_list, list) and isinstance(in_ann_list, list):
            seen_ann_ids = {
                a.get("id")
                for a in ex_ann_list
                if isinstance(a, dict) and isinstance(a.get("id"), str)
            }
            next_anns = list(ex_ann_list)
            for ann in in_ann_list:
                if (
                    isinstance(ann, dict)
                    and isinstance(ann.get("id"), str)
                    and ann["id"] not in seen_ann_ids
                ):
                    seen_ann_ids.add(ann["id"])
                    next_anns.append(ann)
                    changed = True
            if changed:
                merged["configuration"] = {**ex_cfg, "annotators": next_anns}

    if not changed:
        return None
    return (json.dumps(merged, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(
        "utf-8"
    )


def _collect_sqlite_tables(
    db: sqlite3.Connection,
    *,
    include_agent: bool,
    paper_ids: set[str] | None = None,
    collection_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Every portable row; with `paper_ids`, only those papers', filed only in `collection_ids`."""
    partial = paper_ids is not None
    picked_collections = collection_ids or set()
    raw_papers = _fetch_dicts(db, "papers", "id")
    papers_out: list[dict[str, Any]] = []
    exported_paper_ids: set[str] = set()
    for row in raw_papers:
        pid = str(row["id"])
        if not PAPER_ID_RE.fullmatch(pid) or (paper_ids is not None and pid not in paper_ids):
            continue
        payload = _sanitize_exported_paper(json.loads(row["payload"]))
        papers_out.append({"id": pid, "payload": payload})
        exported_paper_ids.add(pid)

    paper_zotero_sources = [
        row
        for row in _fetch_dicts(db, "paper_zotero_sources", "paper_id, source_id, attachment_id")
        if row["paper_id"] in exported_paper_ids
    ]
    referenced_attachments = {
        (row["source_id"], row["attachment_id"]) for row in paper_zotero_sources
    }
    zotero_memberships = [
        row
        for row in _fetch_dicts(db, "zotero_memberships", "source_id, attachment_id, collection_id")
        if (row["source_id"], row["attachment_id"]) in referenced_attachments
        and (not partial or row["collection_id"] in picked_collections)
    ]
    all_collections = _fetch_dicts(db, "collections", "id")
    collections_by_id = {row["id"]: row for row in all_collections}
    needed_collection_ids: set[str] = (
        set(picked_collections)
        if partial
        else {row["id"] for row in all_collections if row.get("source") == "local"}
    )
    local_memberships = [
        row
        for row in _fetch_dicts(db, "local_memberships", "paper_id, collection_id")
        if row["paper_id"] in exported_paper_ids
        and (not partial or row["collection_id"] in picked_collections)
    ]
    needed_collection_ids.update(row["collection_id"] for row in local_memberships)
    needed_collection_ids.update(row["collection_id"] for row in zotero_memberships)

    # Walk parent pointers so every referenced Zotero collection preserves its full ancestor tree.
    queue = list(needed_collection_ids)
    while queue:
        cid = queue.pop()
        col_row = collections_by_id.get(cid)
        if col_row is None:
            continue
        parent_id = col_row.get("parent_id")
        if (
            isinstance(parent_id, str)
            and parent_id in collections_by_id
            and parent_id not in needed_collection_ids
        ):
            needed_collection_ids.add(parent_id)
            queue.append(parent_id)

    exported_collections = _topological_collections(
        [collections_by_id[cid] for cid in needed_collection_ids if cid in collections_by_id]
    )

    tables: dict[str, Any] = {
        "papers": papers_out,
        "collections": exported_collections,
        "local_memberships": local_memberships,
        "paper_zotero_sources": paper_zotero_sources,
        "zotero_memberships": zotero_memberships,
        "materials": _fetch_dicts(db, "materials", "id"),
        "material_snapshots": _fetch_dicts(db, "material_snapshots", "id"),
        "highlights": _fetch_dicts(db, "highlights", "snapshot_id, id"),
        "anchors": _fetch_dicts(db, "anchors", "id"),
        "evidence_links": _fetch_dicts(db, "evidence_links", "id"),
        "atomic_units": _fetch_dicts(db, "atomic_units", "material_id, id"),
        "material_overviews": _fetch_dicts(db, "material_overviews", "material_id"),
        "claims": _fetch_dicts(db, "claims", "material_id, sort_order, id"),
        "argument_items": _fetch_dicts(db, "argument_items", "material_id, id"),
        "comparisons": _fetch_dicts(db, "comparisons", "material_id, sort_order, id"),
        "relations": _fetch_dicts(db, "relations", "material_id, scope_id, id"),
        "canvas_layouts": _fetch_dicts(db, "canvas_layouts", "scope_key"),
        "formula_overrides": _fetch_dicts(db, "formula_overrides", "paper_id, target_key"),
        "verdict_grades": _fetch_dicts(db, "verdict_grades", "position, key"),
        "paper_verdicts": [
            row
            for row in _fetch_dicts(db, "paper_verdicts", "paper_id")
            if row["paper_id"] in exported_paper_ids
        ],
        "paper_problems": [
            row
            for row in _fetch_dicts(db, "paper_problems", "paper_id, created_at")
            if row["paper_id"] in exported_paper_ids
        ],
        # With the annotations, not with the chat history: the reader put these on the document.
        "paper_conversations": [
            row
            for row in _fetch_dicts(db, "paper_conversations", "paper_id, asked_at, id")
            if row["paper_id"] in exported_paper_ids
        ],
        "paper_conversation_links": [
            row
            for row in _fetch_dicts(db, "paper_conversation_links", "conversation_id, created_at")
            if row["paper_id"] in exported_paper_ids
        ],
        "latex_macros": [
            row
            for row in _fetch_dicts(db, "latex_macros", "paper_id, name")
            if row["paper_id"] == "" or row["paper_id"] in exported_paper_ids
        ],
        "image_annotations": _fetch_dicts(db, "image_annotations", "paper_id, target_key"),
        "material_curation": _fetch_dicts(db, "material_curation", "paper_id, item_id"),
        "pdf_ink_strokes": _fetch_dicts(db, "pdf_ink_strokes", "paper_id"),
        "reading_positions": [
            row
            for row in _fetch_dicts(db, "reading_positions", "paper_id, source_sha256")
            if row["paper_id"] in exported_paper_ids
        ],
        "rss_feeds": _fetch_dicts(db, "rss_feeds", "id"),
        "rss_scheduler_state": _fetch_dicts(db, "rss_scheduler_state", "id"),
        "rss_entries": [
            {
                **row,
                "saved_web_job_id": None,
                "saved_paper_id": (
                    row.get("saved_paper_id")
                    if isinstance(row.get("saved_paper_id"), str)
                    and row.get("saved_paper_id") in exported_paper_ids
                    else None
                ),
            }
            for row in _fetch_dicts(db, "rss_entries", "feed_id, created_at, id")
        ],
    }
    if include_agent:
        tables["agent_sessions"] = _fetch_dicts(db, "agent_sessions", "created_at, id")
        tables["agent_messages"] = _fetch_dicts(db, "agent_messages", "created_at, id")
        tables["agent_proposals"] = _fetch_dicts(db, "agent_proposals", "created_at, id")
    if partial:
        keep_only(tables, exported_paper_ids)
    return tables


def _papers_with_files(root: Path, papers: dict[str, dict[str, Any]]) -> set[str]:
    return {
        pid
        for pid, paper in papers.items()
        if paper.get("media_kind") == "web" or _safe_regular_file(root / pid / "source.pdf")
    }


def partial_selection(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    collection_ids: set[str],
    unfiled: bool,
) -> dict[str, Any]:
    """What a partial bundle would hold and weigh, before building it."""
    root = data_root.resolve()
    with closing(connect()) as db:
        paper_ids = select_papers(db, collection_ids, unfiled=unfiled)
        held_elsewhere = files_held_elsewhere(db)
    metadata_bytes = files_bytes = held_bytes = 0
    for pid in paper_ids:
        paper_dir = root / pid
        metadata_bytes += sum(
            path.stat().st_size
            for path, _, _ in _iter_lightweight_paper_files(
                paper_dir, pid, include_parse_artifacts=True
            )
        )
        assets = paper_dir / "assets"
        size = sum(
            path.stat().st_size
            for path in [paper_dir / "source.pdf", *(assets.iterdir() if assets.is_dir() else [])]
            if _safe_regular_file(path)
        )
        files_bytes += size
        if pid in held_elsewhere:
            held_bytes += size
    return {
        "paper_count": len(paper_ids),
        "metadata_bytes": metadata_bytes,
        "files_bytes": files_bytes,
        "held_count": len(paper_ids & held_elsewhere),
        "held_bytes": held_bytes,
        "max_bytes": MAX_IMPORT_ARCHIVE_BYTES,
    }


def build_export_archive(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
    app_version: str,
    scope: ExportScope = "metadata",
    include_parse_artifacts: bool = True,
    include_agent: bool = True,
    include_settings: bool = True,
    collection_ids: set[str] | None = None,
    unfiled: bool = False,
    skip_held_files: bool = False,
    only_paper_ids: set[str] | None = None,
    with_pdfs: bool = True,
) -> tuple[Path, str, dict[str, Any]]:
    """Build a portable POSIX ZIP archive under the chosen split/full scope.

    With `collection_ids` or `unfiled`, only those papers (see `select_papers`), narrowed further
    to `only_paper_ids` if given. With `skip_held_files`, without the PDFs the other side was last
    seen to have; without `with_pdfs`, without any PDF (web page assets still come).
    """
    root = data_root.resolve()
    partial = bool(collection_ids) or unfiled
    now = dt.datetime.now(dt.UTC)
    stamp = now.astimezone().strftime("%Y%m%d-%H%M%S")
    download_name = f"xuntu-{'partial' if partial else scope}-{stamp}.zip"

    handle = tempfile.NamedTemporaryFile(prefix="xuntu-export-", suffix=".zip", delete=False)
    zip_path = Path(handle.name)
    handle.close()

    manifest_files: list[dict[str, Any]] = []
    warnings: list[str] = []
    stats: dict[str, int] = {
        "papers": 0,
        "collections": 0,
        "highlights": 0,
        "guides": 0,
        "agent_sessions": 0,
        "pdfs": 0,
        "web_assets": 0,
        "paper_artifacts": 0,
    }

    try:
        with closing(connect()) as db:
            paper_ids = (
                select_papers(db, collection_ids or set(), unfiled=unfiled) if partial else None
            )
            if paper_ids is not None and only_paper_ids is not None:
                paper_ids &= only_paper_ids
            if paper_ids is not None and not paper_ids:
                raise MigrationError("所选分类里没有文献", 422)
            papers_meta = []
            for row in _fetch_dicts(db, "papers", "id"):
                pid = str(row["id"])
                if PAPER_ID_RE.fullmatch(pid) and (paper_ids is None or pid in paper_ids):
                    papers_meta.append((pid, _sanitize_exported_paper(json.loads(row["payload"]))))
            stats["papers"] = len(papers_meta)
            tables_payload = (
                _collect_sqlite_tables(
                    db,
                    include_agent=include_agent,
                    paper_ids=paper_ids,
                    collection_ids=collection_ids,
                )
                if scope in ("metadata", "full")
                else None
            )
            if tables_payload is not None:
                papers_by_id = dict(papers_meta)
                tables_payload.update(
                    describe_side(db, set(papers_by_id), _papers_with_files(root, papers_by_id))
                )
            held_elsewhere = files_held_elsewhere(db) if skip_held_files else set()

        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            if tables_payload is not None:
                stats["collections"] = len(tables_payload["collections"])
                stats["highlights"] = len(tables_payload["highlights"])
                stats["guides"] = len(tables_payload["material_overviews"])
                stats["agent_sessions"] = len(tables_payload.get("agent_sessions", []))

                tables_bytes = json.dumps(
                    tables_payload, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                zf.writestr("db/tables.json", tables_bytes)
                manifest_files.append(
                    {
                        "path": "db/tables.json",
                        "kind": "db_tables",
                        "sha256": hashlib.sha256(tables_bytes).hexdigest(),
                        "bytes": len(tables_bytes),
                    }
                )

                if include_settings:
                    values = settings.read()["values"]
                    portable = {key: values[key] for key in PORTABLE_SETTINGS_KEYS if key in values}
                    settings_bytes = json.dumps(portable, ensure_ascii=False, indent=2).encode(
                        "utf-8"
                    )
                    zf.writestr("db/portable_settings.json", settings_bytes)
                    manifest_files.append(
                        {
                            "path": "db/portable_settings.json",
                            "kind": "portable_settings",
                            "sha256": hashlib.sha256(settings_bytes).hexdigest(),
                            "bytes": len(settings_bytes),
                        }
                    )

                for pid, _ in papers_meta:
                    paper_dir = root / pid
                    for disk_path, zip_rel, kind in _iter_lightweight_paper_files(
                        paper_dir, pid, include_parse_artifacts=include_parse_artifacts
                    ):
                        raw = (
                            _backup_sqlite_bytes(disk_path)
                            if kind == "legacy_knowledge"
                            else disk_path.read_bytes()
                        )
                        zf.writestr(zip_rel, raw)
                        manifest_files.append(
                            {
                                "path": zip_rel,
                                "paper_id": pid,
                                "kind": kind,
                                "sha256": hashlib.sha256(raw).hexdigest(),
                                "bytes": len(raw),
                            }
                        )
                        stats["paper_artifacts"] += 1

            if scope in ("files", "full"):
                for pid, paper in papers_meta:
                    if pid in held_elsewhere:
                        continue
                    paper_dir = root / pid
                    media_kind = paper.get("media_kind", "pdf")
                    if media_kind != "web" and with_pdfs:
                        src_pdf = paper_dir / "source.pdf"
                        if src_pdf.exists() or src_pdf.is_symlink():
                            if not _safe_regular_file(src_pdf, max_bytes=MAX_PDF_BYTES):
                                warnings.append(
                                    f"已跳过异常或超限 PDF 源文件：{paper.get('title', pid)}"
                                )
                            else:
                                digest = _sha256_file(src_pdf)
                                if digest != paper.get("sha256") or digest[:24] != pid:
                                    warnings.append(
                                        f"PDF SHA-256 校验不一致，已跳过以免污染迁移包：{paper.get('title', pid)}"
                                    )
                                else:
                                    zip_rel = f"files/{pid}/source.pdf"
                                    zf.write(
                                        src_pdf, arcname=zip_rel, compress_type=zipfile.ZIP_STORED
                                    )
                                    size = src_pdf.stat().st_size
                                    manifest_files.append(
                                        {
                                            "path": zip_rel,
                                            "paper_id": pid,
                                            "kind": "pdf",
                                            "sha256": digest,
                                            "bytes": size,
                                            "filename": paper.get("filename") or f"{pid}.pdf",
                                            "title": paper.get("title") or pid,
                                        }
                                    )
                                    stats["pdfs"] += 1
                    assets_dir = paper_dir / "assets"
                    if not assets_dir.is_dir() or assets_dir.is_symlink():
                        continue
                    for asset in sorted(assets_dir.iterdir()):
                        if not SAFE_ASSET_RE.fullmatch(asset.name) or not _safe_regular_file(
                            asset, max_bytes=MAX_IMAGE_BYTES
                        ):
                            continue
                        digest = _sha256_file(asset)
                        zip_rel = f"files/{pid}/assets/{asset.name}"
                        zf.write(asset, arcname=zip_rel, compress_type=zipfile.ZIP_STORED)
                        manifest_files.append(
                            {
                                "path": zip_rel,
                                "paper_id": pid,
                                "kind": "web_asset",
                                "sha256": digest,
                                "bytes": asset.stat().st_size,
                            }
                        )
                        stats["web_assets"] += 1

            manifest: dict[str, Any] = {
                "schema": BACKUP_SCHEMA,
                "scope": scope,
                "created_at": now.timestamp(),
                "created_at_iso": now.isoformat(),
                "app_version": app_version,
                "platform": platform.system().lower(),
                "includes": {
                    "metadata": scope in ("metadata", "full"),
                    "files": scope in ("files", "full"),
                    "parse_artifacts": include_parse_artifacts and scope in ("metadata", "full"),
                    "agent": include_agent and scope in ("metadata", "full"),
                    "settings": include_settings and scope in ("metadata", "full"),
                },
                "stats": stats,
                "files": manifest_files,
                "warnings": warnings,
            }
            zf.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        if partial and zip_path.stat().st_size > MAX_IMPORT_ARCHIVE_BYTES:
            raise MigrationError("所选内容超过 2 GB，另一台机器收不下，请少选几个分类", 413)
        return zip_path, download_name, manifest
    except Exception:
        _unlink_quietly(zip_path)
        raise


def _validate_archive_entry(info: zipfile.ZipInfo) -> tuple[str, str, int]:
    """Validate path safety, symlink bit, allowlist, and return `(path, category, max_bytes)`."""
    raw_name = info.filename
    mode = info.external_attr >> 16
    if mode and stat.S_ISLNK(mode):
        raise MigrationError(f"迁移包禁止包含符号链接：{raw_name}", 422)
    if (
        not raw_name
        or raw_name.startswith("/")
        or "\\" in raw_name
        or ":" in raw_name
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_name)
    ):
        raise MigrationError(f"迁移包包含非法路径：{raw_name}", 422)

    cleaned = raw_name.rstrip("/") if info.is_dir() else raw_name
    parts = cleaned.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise MigrationError(f"迁移包路径存在目录穿越风险：{raw_name}", 422)
    if info.is_dir():
        if parts[0] not in ("db", "papers", "files"):
            raise MigrationError(f"迁移包包含不受支持的目录：{raw_name}", 422)
        return cleaned, "dir", 0

    if parts == ["manifest.json"]:
        return raw_name, "manifest", MAX_METADATA_ENTRY_BYTES
    if parts == ["db", "tables.json"]:
        return raw_name, "db_tables", MAX_METADATA_ENTRY_BYTES
    if parts == ["db", "portable_settings.json"]:
        return raw_name, "portable_settings", MAX_METADATA_ENTRY_BYTES

    if len(parts) >= 3 and parts[0] == "files" and PAPER_ID_RE.fullmatch(parts[1]):
        if parts[2:] == ["source.pdf"]:
            return raw_name, "pdf", MAX_PDF_BYTES
        if len(parts) == 4 and parts[2] == "assets" and SAFE_ASSET_RE.fullmatch(parts[3]):
            return raw_name, "web_asset", MAX_IMAGE_BYTES

    if len(parts) >= 3 and parts[0] == "papers" and PAPER_ID_RE.fullmatch(parts[1]):
        sub = parts[2:]
        if sub == ["document.json"] or sub == ["web_snapshot.json"]:
            return raw_name, "mutable_artifact", MAX_METADATA_ENTRY_BYTES
        if len(sub) == 1 and (
            METRAIL_FILE_RE.fullmatch(sub[0]) or STRUCTURE_FILE_RE.fullmatch(sub[0])
        ):
            return raw_name, "immutable_artifact", MAX_METADATA_ENTRY_BYTES
        if sub == ["data", "pdf_annotations.json"] or sub == ["data", "knowledge.sqlite3"]:
            return raw_name, "mutable_artifact", MAX_METADATA_ENTRY_BYTES
        if (
            len(sub) == 3
            and sub[:2] == ["data", "revisions"]
            and SAFE_ASSET_RE.fullmatch(sub[2])
            and sub[2].endswith(".json")
        ):
            return raw_name, "immutable_artifact", MAX_METADATA_ENTRY_BYTES

    raise MigrationError(f"迁移包包含不受支持的条目：{raw_name}", 422)


def _read_zip_member_to_file(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    dest: Path,
    *,
    max_bytes: int,
) -> tuple[int, str]:
    total = 0
    hasher = hashlib.sha256()
    with zf.open(info, "r") as src, dest.open("wb") as out:
        while chunk := src.read(COPY_CHUNK_BYTES):
            total += len(chunk)
            if total > max_bytes:
                raise MigrationError(f"迁移包条目超过大小限制：{info.filename}", 413)
            hasher.update(chunk)
            out.write(chunk)
    return total, hasher.hexdigest()


def _read_zip_member_bytes(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as src:
        while chunk := src.read(COPY_CHUNK_BYTES):
            total += len(chunk)
            if total > max_bytes:
                raise MigrationError(f"迁移包条目超过大小限制：{info.filename}", 413)
            chunks.append(chunk)
    return b"".join(chunks)


def _atomic_write_bytes(dest: Path, payload: bytes, tmp_dir: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f".mig-{uuid.uuid4().hex}.tmp"
    try:
        tmp_path.write_bytes(payload)
        tmp_path.replace(dest)
    except Exception:
        _unlink_quietly(tmp_path)
        raise


def _merge_tables_in_tx(
    db: sqlite3.Connection,
    *,
    tables: dict[str, Any],
    data_root: Path,
    include_agent: bool,
    warnings: list[str],
    bases: dict[str, Base],
    conflicts: list[Conflict],
) -> tuple[dict[str, int], set[str], dict[str, set[str]], dict[str, set[str]]]:
    summary: dict[str, int] = {
        "papers_added": 0,
        "papers_updated": 0,
        "collections_added": 0,
        "highlights_merged": 0,
        "guides_merged": 0,
        "agent_sessions_added": 0,
    }
    newer_paper_ids: set[str] = set()
    updated_highlight_ids_by_paper: dict[str, set[str]] = {}
    newer_here_ids_by_paper: dict[str, set[str]] = {}
    changed_web_snapshots: set[str] = set()

    # 1. Papers
    existing_papers = {
        row["id"]: json.loads(row["payload"])
        for row in db.execute("SELECT id, payload FROM papers")
    }
    for row in tables.get("papers") or []:
        if not isinstance(row, dict):
            continue
        pid = row.get("id")
        payload = row.get("payload")
        if (
            not isinstance(pid, str)
            or not PAPER_ID_RE.fullmatch(pid)
            or not isinstance(payload, dict)
        ):
            continue
        incoming = _sanitize_exported_paper(payload)
        incoming["id"] = pid
        media_kind = incoming.get("media_kind", "pdf")
        has_pdf = media_kind == "web" or _safe_regular_file(data_root / pid / "source.pdf")

        current = existing_papers.get(pid)
        if current is None:
            if not has_pdf:
                incoming["pdf_detached"] = True
            db.execute(
                "INSERT INTO papers(id, payload) VALUES (?, ?)",
                (pid, json.dumps(incoming, ensure_ascii=False)),
            )
            existing_papers[pid] = incoming
            newer_paper_ids.add(pid)
            summary["papers_added"] += 1
        else:
            if current.get("sha256") != incoming.get("sha256"):
                warnings.append(f"文献 ID {pid} 的内容摘要不一致，已保留本地现有版本")
                continue
            merged, parse_is_theirs = _merge_paper(current, incoming)
            if parse_is_theirs or merged != current:
                if media_kind != "web":
                    if has_pdf:
                        merged.pop("pdf_detached", None)
                    else:
                        merged["pdf_detached"] = True
                db.execute(
                    "UPDATE papers SET payload = ? WHERE id = ?",
                    (json.dumps(merged, ensure_ascii=False), pid),
                )
                existing_papers[pid] = merged
                # Parse files go with the parse they belong to, not with a newer title.
                if parse_is_theirs:
                    newer_paper_ids.add(pid)
                summary["papers_updated"] += 1
            elif media_kind != "web" and has_pdf and current.get("pdf_detached"):
                current.pop("pdf_detached", None)
                db.execute(
                    "UPDATE papers SET payload = ? WHERE id = ?",
                    (json.dumps(current, ensure_ascii=False), pid),
                )

    valid_paper_ids = set(existing_papers.keys())

    # 2. Collections & memberships
    existing_collection_ids = {row["id"] for row in db.execute("SELECT id FROM collections")}
    for row in _topological_collections(
        [r for r in (tables.get("collections") or []) if isinstance(r, dict)]
    ):
        cid = row.get("id")
        name = row.get("name")
        source = row.get("source")
        if (
            not isinstance(cid, str)
            or not isinstance(name, str)
            or source not in ("local", "zotero")
        ):
            continue
        if cid not in existing_collection_ids:
            db.execute(
                "INSERT OR IGNORE INTO collections(id, name, parent_id, source, source_id) VALUES (?, ?, ?, ?, ?)",
                (cid, name, row.get("parent_id"), source, row.get("source_id")),
            )
            existing_collection_ids.add(cid)
            summary["collections_added"] += 1

    for row in tables.get("local_memberships") or []:
        if (
            isinstance(row, dict)
            and row.get("paper_id") in valid_paper_ids
            and row.get("collection_id") in existing_collection_ids
        ):
            db.execute(
                "INSERT OR IGNORE INTO local_memberships(paper_id, collection_id) VALUES (?, ?)",
                (row["paper_id"], row["collection_id"]),
            )

    for row in tables.get("paper_zotero_sources") or []:
        if (
            isinstance(row, dict)
            and row.get("paper_id") in valid_paper_ids
            and isinstance(row.get("source_id"), str)
            and isinstance(row.get("attachment_id"), str)
        ):
            db.execute(
                "INSERT OR IGNORE INTO paper_zotero_sources(paper_id, source_id, attachment_id) VALUES (?, ?, ?)",
                (row["paper_id"], row["source_id"], row["attachment_id"]),
            )

    for row in tables.get("zotero_memberships") or []:
        if (
            isinstance(row, dict)
            and isinstance(row.get("source_id"), str)
            and isinstance(row.get("attachment_id"), str)
            and row.get("collection_id") in existing_collection_ids
        ):
            db.execute(
                "INSERT OR IGNORE INTO zotero_memberships(source_id, attachment_id, collection_id) VALUES (?, ?, ?)",
                (row["source_id"], row["attachment_id"], row["collection_id"]),
            )

    # 3. Workbench core tables (FK order: materials -> snapshots -> highlights/anchors -> evidence -> overviews -> children)
    for row in tables.get("materials") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        mid = row["id"]
        cur = db.execute("SELECT updated_at FROM materials WHERE id = ?", (mid,)).fetchone()
        if cur is None:
            db.execute(
                """
                INSERT INTO materials(
                    id, media_kind, active_snapshot_id, title, origin_url,
                    visibility_policy, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    row["media_kind"],
                    row.get("active_snapshot_id"),
                    row["title"],
                    row.get("origin_url"),
                    row.get("visibility_policy", "default"),
                    float(row["created_at"]),
                    float(row["updated_at"]),
                ),
            )
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            db.execute(
                """
                UPDATE materials
                SET active_snapshot_id = ?, title = ?, origin_url = ?, visibility_policy = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    row.get("active_snapshot_id"),
                    row["title"],
                    row.get("origin_url"),
                    row.get("visibility_policy", "default"),
                    float(row["updated_at"]),
                    mid,
                ),
            )

    valid_materials = {row["id"] for row in db.execute("SELECT id FROM materials")}
    for row in tables.get("material_snapshots") or []:
        if isinstance(row, dict) and row.get("material_id") in valid_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO material_snapshots(
                    id, material_id, source_sha256, byte_size, metadata_json, supersedes_id, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row["source_sha256"],
                    int(row["byte_size"]),
                    row["metadata_json"],
                    row.get("supersedes_id"),
                    float(row["captured_at"]),
                ),
            )

    snap_rows = db.execute("SELECT id, material_id FROM material_snapshots").fetchall()
    valid_snapshots = {str(row["id"]) for row in snap_rows}
    snapshot_to_material = {str(row["id"]): str(row["material_id"]) for row in snap_rows}
    for row in tables.get("highlights") or []:
        if not isinstance(row, dict) or row.get("snapshot_id") not in valid_snapshots:
            continue
        cur = db.execute(
            "SELECT updated_at FROM highlights WHERE snapshot_id = ? AND id = ?",
            (row["snapshot_id"], row["id"]),
        ).fetchone()
        if cur is None:
            db.execute(
                """
                INSERT INTO highlights(
                    id, snapshot_id, mark_type, color, quote, comment, locator_json, sort_index, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["snapshot_id"],
                    row["mark_type"],
                    row["color"],
                    row.get("quote", ""),
                    row.get("comment", ""),
                    row["locator_json"],
                    row.get("sort_index", ""),
                    float(row["updated_at"]),
                ),
            )
            summary["highlights_merged"] += 1
            if row["mark_type"] == "web_highlight":
                changed_web_snapshots.add(str(row["snapshot_id"]))
            mat_id = snapshot_to_material.get(str(row["snapshot_id"]))
            if mat_id:
                updated_highlight_ids_by_paper.setdefault(mat_id, set()).add(str(row["id"]))
        elif float(row["updated_at"]) < float(cur["updated_at"]):
            mat_id = snapshot_to_material.get(str(row["snapshot_id"]))
            if mat_id:
                newer_here_ids_by_paper.setdefault(mat_id, set()).add(str(row["id"]))
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            if row["mark_type"] == "web_highlight":
                changed_web_snapshots.add(str(row["snapshot_id"]))
            db.execute(
                """
                UPDATE highlights
                SET mark_type = ?, color = ?, quote = ?, comment = ?, locator_json = ?, sort_index = ?, updated_at = ?
                WHERE snapshot_id = ? AND id = ?
                """,
                (
                    row["mark_type"],
                    row["color"],
                    row.get("quote", ""),
                    row.get("comment", ""),
                    row["locator_json"],
                    row.get("sort_index", ""),
                    float(row["updated_at"]),
                    row["snapshot_id"],
                    row["id"],
                ),
            )
            summary["highlights_merged"] += 1
            mat_id = snapshot_to_material.get(str(row["snapshot_id"]))
            if mat_id:
                updated_highlight_ids_by_paper.setdefault(mat_id, set()).add(str(row["id"]))

    for row in tables.get("anchors") or []:
        if isinstance(row, dict) and row.get("snapshot_id") in valid_snapshots:
            db.execute(
                """
                INSERT OR IGNORE INTO anchors(
                    id, snapshot_id, source_sha256, anchor_kind, quote, locator_json, pinned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["snapshot_id"],
                    row["source_sha256"],
                    row["anchor_kind"],
                    row.get("quote", ""),
                    row["locator_json"],
                    float(row["pinned_at"]),
                ),
            )

    valid_anchors = {row["id"] for row in db.execute("SELECT id FROM anchors")}

    for row in tables.get("atomic_units") or []:
        if not isinstance(row, dict) or row.get("material_id") not in valid_materials:
            continue
        cur = db.execute(
            "SELECT updated_at FROM atomic_units WHERE material_id = ? AND id = ?",
            (row["material_id"], row["id"]),
        ).fetchone()
        if cur is None:
            db.execute(
                """
                INSERT INTO atomic_units(
                    id, material_id, unit_kind, epistemic_status, review_state, title, body_json, revision_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row["unit_kind"],
                    row["epistemic_status"],
                    row["review_state"],
                    row.get("title", ""),
                    row["body_json"],
                    row["revision_id"],
                    float(row["updated_at"]),
                ),
            )
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            db.execute(
                """
                UPDATE atomic_units
                SET unit_kind = ?, epistemic_status = ?, review_state = ?, title = ?, body_json = ?, revision_id = ?, updated_at = ?
                WHERE material_id = ? AND id = ?
                """,
                (
                    row["unit_kind"],
                    row["epistemic_status"],
                    row["review_state"],
                    row.get("title", ""),
                    row["body_json"],
                    row["revision_id"],
                    float(row["updated_at"]),
                    row["material_id"],
                    row["id"],
                ),
            )

    replaced_overview_materials: set[str] = set()
    kept_overview_materials: set[str] = set()
    for row in tables.get("material_overviews") or []:
        if (
            not isinstance(row, dict)
            or row.get("material_id") not in valid_materials
            or row.get("snapshot_id") not in valid_snapshots
        ):
            continue
        mid = row["material_id"]
        cur = db.execute(
            "SELECT version, updated_at, example, guide_json FROM material_overviews"
            " WHERE material_id = ?",
            (mid,),
        ).fetchone()
        if cur is not None:
            theirs_newer = float(row["updated_at"]) > float(cur["updated_at"])
            if not theirs_newer:
                kept_overview_materials.add(mid)
            base = bases.get(mid)
            lost = cur if theirs_newer else row
            if (
                base is not None
                and both_changed(
                    base.guide_updated_at, float(cur["updated_at"]), float(row["updated_at"])
                )
                and cur["guide_json"] != row["guide_json"]
                and not lost["example"]
            ):
                stamp = int(float(lost["updated_at"]) * 1000)
                conflicts.append(Conflict(mid, "guide", stamp, lost["guide_json"]))
        if cur is None:
            db.execute(
                """
                INSERT INTO material_overviews(
                    material_id, snapshot_id, source_sha256, version, example, framework_json, recall, guide_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    row["snapshot_id"],
                    row["source_sha256"],
                    int(row.get("version") or 1),
                    int(row.get("example") or 0),
                    row["framework_json"],
                    row.get("recall", ""),
                    row["guide_json"],
                    float(row["updated_at"]),
                ),
            )
            replaced_overview_materials.add(mid)
            summary["guides_merged"] += 1
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            next_version = max(int(cur["version"]), int(row.get("version") or 1)) + 1
            db.execute(
                """
                UPDATE material_overviews
                SET snapshot_id = ?, source_sha256 = ?, version = ?, example = ?, framework_json = ?, recall = ?, guide_json = ?, updated_at = ?
                WHERE material_id = ?
                """,
                (
                    row["snapshot_id"],
                    row["source_sha256"],
                    next_version,
                    int(row.get("example") or 0),
                    row["framework_json"],
                    row.get("recall", ""),
                    row["guide_json"],
                    float(row["updated_at"]),
                    mid,
                ),
            )
            replaced_overview_materials.add(mid)
            summary["guides_merged"] += 1

    for mid in replaced_overview_materials:
        db.execute(
            "DELETE FROM evidence_links WHERE material_id = ? AND owner_type != 'atomic_unit'",
            (mid,),
        )
        for tbl in ("claims", "argument_items", "comparisons", "relations"):
            db.execute(f"DELETE FROM {tbl} WHERE material_id = ?", (mid,))

    # The rows below spell out a guide. Where the one here was kept, theirs would only bring back
    # what it no longer says.
    guide_materials = valid_materials - kept_overview_materials

    for row in tables.get("evidence_links") or []:
        if not isinstance(row, dict) or row.get("material_id") not in (
            valid_materials if row.get("owner_type") == "atomic_unit" else guide_materials
        ):
            continue
        anchor_id = row.get("anchor_id")
        if anchor_id is not None and anchor_id not in valid_anchors:
            anchor_id = None
        db.execute(
            """
            INSERT OR IGNORE INTO evidence_links(
                id, material_id, owner_type, owner_id, field_key, state, highlight_id, anchor_id, locator_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["material_id"],
                row["owner_type"],
                row["owner_id"],
                row.get("field_key", ""),
                row["state"],
                row.get("highlight_id"),
                anchor_id,
                row["locator_json"],
            ),
        )

    for row in tables.get("claims") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO claims(
                    id, material_id, sort_order, title, summary, detail_markdown, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    int(row["sort_order"]),
                    row["title"],
                    row["summary"],
                    row["detail_markdown"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("argument_items") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO argument_items(
                    id, material_id, claim_id, parent_item_id, role, epistemic_status,
                    review_state, summary, detail_body, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row.get("claim_id"),
                    row.get("parent_item_id"),
                    row["role"],
                    row["epistemic_status"],
                    row["review_state"],
                    row["summary"],
                    row["detail_body"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("comparisons") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO comparisons(
                    id, material_id, claim_id, sort_order, dimension, baseline, proposal,
                    conditions, judgement, epistemic_status, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row.get("claim_id"),
                    int(row["sort_order"]),
                    row["dimension"],
                    row["baseline"],
                    row["proposal"],
                    row["conditions"],
                    row["judgement"],
                    row["epistemic_status"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("relations") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO relations(
                    id, material_id, scope_kind, scope_id, source_ref_json, target_ref_json,
                    relation_type, review_state, explanation, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row["scope_kind"],
                    row["scope_id"],
                    row["source_ref_json"],
                    row["target_ref_json"],
                    row["relation_type"],
                    row["review_state"],
                    row["explanation"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("canvas_layouts") or []:
        if not isinstance(row, dict) or row.get("material_id") not in valid_materials:
            continue
        cur = db.execute(
            "SELECT version, updated_at FROM canvas_layouts WHERE scope_key = ?",
            (row["scope_key"],),
        ).fetchone()
        incoming_version = int(row.get("version") or 1)
        if cur is None:
            db.execute(
                """
                INSERT INTO canvas_layouts(
                    scope_key, material_id, version, viewport_json, collapsed_ids_json,
                    node_positions_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["scope_key"],
                    row["material_id"],
                    incoming_version,
                    row.get("viewport_json", "{}"),
                    row.get("collapsed_ids_json", "[]"),
                    row.get("node_positions_json", "{}"),
                    float(row.get("updated_at") or 0.0),
                ),
            )
        # The later save wins; layouts that never stamp a time (web highlights) go by version.
        # The version only ever rises here, so a page open on the old layout is told it changed.
        elif (float(row.get("updated_at") or 0.0), incoming_version) > (
            float(cur["updated_at"] or 0.0),
            int(cur["version"]),
        ):
            db.execute(
                """
                UPDATE canvas_layouts
                SET version = ?, viewport_json = ?, collapsed_ids_json = ?, node_positions_json = ?,
                    updated_at = ?
                WHERE scope_key = ?
                """,
                (
                    max(incoming_version, int(cur["version"]) + 1),
                    row.get("viewport_json", "{}"),
                    row.get("collapsed_ids_json", "[]"),
                    row.get("node_positions_json", "{}"),
                    float(row.get("updated_at") or 0.0),
                    row["scope_key"],
                ),
            )

    # 4. Reader overlays
    for row in tables.get("formula_overrides") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO formula_overrides(paper_id, target_key, tex, source, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, target_key) DO UPDATE SET
                tex = excluded.tex,
                source = excluded.source,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > formula_overrides.updated_at
            """,
            (
                row["paper_id"],
                row["target_key"],
                row["tex"],
                row.get("source", "manual"),
                float(row["updated_at"]),
            ),
        )

    # Grades travel with the verdicts that use them, and line up after the ones defined here; one
    # already defined here keeps its local form.
    after_local = db.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM verdict_grades"
    ).fetchone()[0]
    for row in tables.get("verdict_grades") or []:
        if isinstance(row, dict):
            db.execute(
                "INSERT OR IGNORE INTO verdict_grades"
                "(key, seal, label, negative, reference_only, position) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(row["key"]),
                    str(row["seal"]),
                    str(row["label"]),
                    int(bool(row["negative"])),
                    int(bool(row.get("reference_only"))),  # absent from older bundles
                    after_local + int(row.get("position", 0)),
                ),
            )
    known_grades = critique_grade_map(db)
    for row in tables.get("paper_verdicts") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        if row["verdict"] not in known_grades:
            raise MigrationError(f"迁移包含未知的判定等级：{row['verdict']}", 422)
        db.execute(
            """
            INSERT INTO paper_verdicts(paper_id, verdict, reason, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET
                verdict = excluded.verdict,
                reason = excluded.reason,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > paper_verdicts.updated_at
            """,
            (row["paper_id"], row["verdict"], row.get("reason", ""), float(row["updated_at"])),
        )

    for row in tables.get("paper_problems") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        if row["kind"] and row["kind"] not in CRITIQUE_KIND_LABELS:
            raise MigrationError(f"迁移包含未知的朱批类型：{row['kind']}", 422)
        db.execute(
            """
            INSERT INTO paper_problems(id, paper_id, highlight_id, kind, severity, note, quote,
                location, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                kind = excluded.kind,
                severity = excluded.severity,
                note = excluded.note,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > paper_problems.updated_at
            """,
            (
                row["id"],
                row["paper_id"],
                row["highlight_id"],
                row["kind"],
                row["severity"],
                row.get("note", ""),
                row.get("quote", ""),
                row.get("location", ""),
                float(row["created_at"]),
                float(row["updated_at"]),
            ),
        )

    for row in tables.get("paper_conversations") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT OR IGNORE INTO paper_conversations(id, paper_id, message_id, question, answer,
                model_label, pages_here, asked_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["paper_id"],
                row["message_id"],
                row["question"],
                row["answer"],
                row.get("model_label", ""),
                int(bool(row.get("pages_here"))),
                float(row["asked_at"]),
                float(row["created_at"]),
            ),
        )
    for row in tables.get("paper_conversation_links") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        # The same answer kept on both machines stays as the local one, under its own id.
        db.execute(
            """
            INSERT OR IGNORE INTO paper_conversation_links(conversation_id, highlight_id, paper_id,
                quote, location, created_at)
            SELECT ?, ?, ?, ?, ?, ?
            WHERE EXISTS (SELECT 1 FROM paper_conversations WHERE id = ? AND paper_id = ?)
            """,
            (
                row["conversation_id"],
                row["highlight_id"],
                row["paper_id"],
                row.get("quote", ""),
                row.get("location", ""),
                float(row["created_at"]),
                row["conversation_id"],
                row["paper_id"],
            ),
        )

    # Global macros (paper_id "") belong to no paper and always come along.
    for row in tables.get("latex_macros") or []:
        if not isinstance(row, dict) or (
            row.get("paper_id") != "" and row.get("paper_id") not in valid_paper_ids
        ):
            continue
        db.execute(
            """
            INSERT INTO latex_macros(paper_id, name, definition, source, evidence, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, name) DO UPDATE SET
                definition = excluded.definition,
                source = excluded.source,
                evidence = excluded.evidence,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > latex_macros.updated_at
            """,
            (
                row["paper_id"],
                row["name"],
                row["definition"],
                row.get("source", "manual"),
                row.get("evidence", ""),
                float(row["updated_at"]),
            ),
        )

    # Absent from older bundles.
    for row in tables.get("reading_positions") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        try:
            position = ReadingPosition.model_validate(
                {key: value for key, value in row.items() if key in ReadingPosition.model_fields}
            )
        except ValidationError:
            continue  # Losing a place is no reason to refuse the rest of the bundle.
        save_position(db, row["paper_id"], position)

    for row in tables.get("image_annotations") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO image_annotations(paper_id, target_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(paper_id, target_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > image_annotations.updated_at
            """,
            (
                row["paper_id"],
                row["target_key"],
                row["payload_json"],
                float(row["updated_at"]),
            ),
        )

    for row in tables.get("material_curation") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO material_curation(paper_id, item_id, op, payload_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, item_id) DO UPDATE SET
                op = excluded.op,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > material_curation.updated_at
            """,
            (
                row["paper_id"],
                row["item_id"],
                row["op"],
                row["payload_json"],
                float(row["updated_at"]),
            ),
        )

    for row in tables.get("pdf_ink_strokes") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO pdf_ink_strokes(paper_id, payload_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > pdf_ink_strokes.updated_at
            """,
            (row["paper_id"], row["payload_json"], float(row["updated_at"])),
        )

    # 5. PI Agent sessions
    if include_agent:
        for row in tables.get("agent_sessions") or []:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            cur = db.execute(
                "SELECT updated_at FROM agent_sessions WHERE id = ?", (row["id"],)
            ).fetchone()
            if cur is None:
                db.execute(
                    "INSERT INTO agent_sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (
                        row["id"],
                        row["title"],
                        float(row["created_at"]),
                        float(row["updated_at"]),
                    ),
                )
                summary["agent_sessions_added"] += 1
            elif float(row["updated_at"]) > float(cur["updated_at"]):
                db.execute(
                    "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
                    (row["title"], float(row["updated_at"]), row["id"]),
                )

        valid_sessions = {row["id"] for row in db.execute("SELECT id FROM agent_sessions")}
        for row in tables.get("agent_messages") or []:
            if isinstance(row, dict) and row.get("session_id") in valid_sessions:
                db.execute(
                    """
                    INSERT OR IGNORE INTO agent_messages(
                        id, session_id, role, content, trace_json, cited_papers_json,
                        external_papers_json, proposal_ids_json, model_label, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["id"],
                        row["session_id"],
                        row["role"],
                        row["content"],
                        row.get("trace_json", "[]"),
                        row.get("cited_papers_json", "[]"),
                        row.get("external_papers_json", "[]"),
                        row.get("proposal_ids_json", "[]"),
                        row.get("model_label", ""),
                        float(row["created_at"]),
                    ),
                )

        for row in tables.get("agent_proposals") or []:
            if isinstance(row, dict) and row.get("session_id") in valid_sessions:
                db.execute(
                    """
                    INSERT OR IGNORE INTO agent_proposals(
                        id, session_id, action_type, title, summary, payload_json,
                        status, result_json, error, created_at, resolved_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["id"],
                        row["session_id"],
                        row["action_type"],
                        row["title"],
                        row["summary"],
                        row["payload_json"],
                        row["status"],
                        row.get("result_json"),
                        row.get("error"),
                        float(row["created_at"]),
                        row.get("resolved_at"),
                    ),
                )

    # A page left open before the import holds the old list of web highlights and would save it
    # over the merged one; a new version makes the server refuse that.
    for snapshot_id in changed_web_snapshots:
        db.execute(
            """
            INSERT INTO canvas_layouts(
                scope_key, material_id, version, viewport_json, collapsed_ids_json,
                node_positions_json
            ) VALUES (?, ?, 1, '{}', '[]', '{}')
            ON CONFLICT(scope_key) DO UPDATE SET version = version + 1
            """,
            (f"web-highlights:{snapshot_id}", snapshot_to_material[snapshot_id]),
        )

    _merge_rss_tables_in_tx(db, tables=tables, valid_paper_ids=valid_paper_ids)
    bump_version(db)
    return (
        summary,
        newer_paper_ids,
        updated_highlight_ids_by_paper,
        newer_here_ids_by_paper,
    )


def _merge_rss_tables_in_tx(
    db: sqlite3.Connection,
    *,
    tables: dict[str, Any],
    valid_paper_ids: set[str],
) -> None:
    """Non-destructively merge RSS subscriptions, entries, follow-up timers, and scheduler config."""
    for srow in tables.get("rss_scheduler_state") or []:
        if not isinstance(srow, dict):
            continue
        local_sched = db.execute(
            "SELECT configured_at FROM rss_scheduler_state WHERE id = 1"
        ).fetchone()
        in_cfg_ts = float(srow.get("configured_at") or 0.0)
        if local_sched is not None and in_cfg_ts > float(local_sched["configured_at"] or 0.0):
            interval = int(srow.get("default_interval_minutes") or DEFAULT_INTERVAL_MINUTES)
            bounded_interval = max(15, min(interval, 10080))
            db.execute(
                """
                UPDATE rss_scheduler_state
                SET enabled = ?, default_interval_minutes = ?, configured_at = ?
                WHERE id = 1
                """,
                (1 if srow.get("enabled", 1) else 0, bounded_interval, in_cfg_ts),
            )
        break

    existing_feed_ids = {str(r["id"]) for r in db.execute("SELECT id FROM rss_feeds")}
    feed_id_remap: dict[str, str] = {}
    now = time.time()

    for frow in tables.get("rss_feeds") or []:
        if not isinstance(frow, dict):
            continue
        src_id = str(frow.get("id") or "").strip()
        feed_url = str(frow.get("feed_url") or "").strip()
        if not src_id or not feed_url:
            continue
        parsed_url = urlsplit(feed_url)
        if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.netloc:
            continue

        existing_feed = db.execute(
            "SELECT id, updated_at FROM rss_feeds WHERE feed_url = ?",
            (feed_url,),
        ).fetchone()
        if existing_feed is None:
            existing_feed = db.execute(
                "SELECT id, updated_at FROM rss_feeds WHERE id = ?",
                (src_id,),
            ).fetchone()

        in_updated = float(frow.get("updated_at") or now)
        in_interval = int(frow.get("refresh_interval_minutes") or 0)
        if in_interval not in (-1, 0) and not (15 <= in_interval <= 10080):
            in_interval = 0
        source_kind = str(frow.get("source_kind") or "rss")
        if source_kind not in get_args(SourceKind):
            source_kind = "rss"

        if existing_feed is not None:
            target_id = str(existing_feed["id"])
            feed_id_remap[src_id] = target_id
            if in_updated > float(existing_feed["updated_at"] or 0.0):
                db.execute(
                    """
                    UPDATE rss_feeds
                    SET title = ?, site_url = ?, category = ?, source_kind = ?,
                        refresh_interval_minutes = ?, next_refresh_at = ?,
                        config_updated_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(frow.get("title") or feed_url),
                        str(frow.get("site_url") or ""),
                        str(frow.get("category") or ""),
                        source_kind,
                        in_interval,
                        frow.get("next_refresh_at"),
                        float(frow.get("config_updated_at") or in_updated),
                        in_updated,
                        target_id,
                    ),
                )
        else:
            target_id = src_id
            feed_id_remap[src_id] = target_id
            existing_feed_ids.add(target_id)
            db.execute(
                """
                INSERT INTO rss_feeds (
                    id, title, feed_url, site_url, category, source_kind,
                    refresh_interval_minutes, next_refresh_at, config_updated_at,
                    etag, last_modified, last_checked_at, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', NULL, NULL, ?, ?)
                """,
                (
                    target_id,
                    str(frow.get("title") or feed_url),
                    feed_url,
                    str(frow.get("site_url") or ""),
                    str(frow.get("category") or ""),
                    source_kind,
                    in_interval,
                    frow.get("next_refresh_at"),
                    float(frow.get("config_updated_at") or in_updated),
                    float(frow.get("created_at") or in_updated),
                    in_updated,
                ),
            )

    for erow in tables.get("rss_entries") or []:
        if not isinstance(erow, dict):
            continue
        src_feed_id = str(erow.get("feed_id") or "").strip()
        entry_uid = str(erow.get("entry_uid") or "").strip()
        target_feed_id = feed_id_remap.get(src_feed_id) or (
            src_feed_id if src_feed_id in existing_feed_ids else ""
        )
        if not target_feed_id or not entry_uid:
            continue

        raw_saved = erow.get("saved_paper_id")
        in_saved_pid = (
            str(raw_saved) if isinstance(raw_saved, str) and raw_saved in valid_paper_ids else None
        )
        in_created = float(erow.get("created_at") or now)
        in_last_seen = float(erow.get("last_seen_at") or in_created)
        in_curated = float(erow["curated_at"]) if erow.get("curated_at") is not None else None
        in_follow_up = float(erow["follow_up_at"]) if erow.get("follow_up_at") is not None else None
        in_follow_note = str(erow.get("follow_up_note") or "")
        in_starred = 1 if erow.get("is_starred") else 0
        in_read = 1 if erow.get("is_read") else 0
        # Kept model card / README (absent in older packages): fill in, never overwrite a local copy.
        keep_detail = (
            "UPDATE rss_entries SET detail_md = ?, detail_fetched_at = ?"
            " WHERE feed_id = ? AND entry_uid = ? AND detail_fetched_at IS NULL AND ? IS NOT NULL",
            (
                erow.get("detail_md"),
                erow.get("detail_fetched_at"),
                target_feed_id,
                entry_uid,
                erow.get("detail_fetched_at"),
            ),
        )

        existing_entry = db.execute(
            """
            SELECT id, is_starred, saved_paper_id, curated_at, last_seen_at, created_at
            FROM rss_entries
            WHERE feed_id = ? AND entry_uid = ?
            """,
            (target_feed_id, entry_uid),
        ).fetchone()
        if existing_entry is None:
            eid = str(erow.get("id") or "").strip() or f"rsse_{uuid.uuid4().hex[:16]}"
            if db.execute("SELECT 1 FROM rss_entries WHERE id = ?", (eid,)).fetchone() is not None:
                eid = f"rsse_{uuid.uuid4().hex[:16]}"
            db.execute(
                """
                INSERT INTO rss_entries (
                    id, feed_id, entry_uid, title, link, summary, authors_json,
                    published_at, published_ts, arxiv_id, doi, html_url, pdf_url,
                    is_read, is_starred, saved_paper_id, saved_web_job_id,
                    last_seen_at, curated_at, follow_up_at, follow_up_note, metrics_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    target_feed_id,
                    entry_uid,
                    str(erow.get("title") or entry_uid),
                    str(erow.get("link") or ""),
                    str(erow.get("summary") or ""),
                    str(erow.get("authors_json") or "[]"),
                    str(erow.get("published_at") or ""),
                    float(erow.get("published_ts") or 0.0),
                    erow.get("arxiv_id"),
                    erow.get("doi"),
                    erow.get("html_url"),
                    erow.get("pdf_url"),
                    in_read,
                    in_starred,
                    in_saved_pid,
                    in_last_seen,
                    in_curated,
                    in_follow_up,
                    in_follow_note,
                    str(erow.get("metrics_json") or "{}"),
                    in_created,
                ),
            )
            db.execute(*keep_detail)
            continue

        db.execute(*keep_detail)

        merged_starred = 1 if (int(existing_entry["is_starred"] or 0) or in_starred) else 0
        ex_saved_raw = existing_entry["saved_paper_id"]
        ex_saved = (
            str(ex_saved_raw)
            if isinstance(ex_saved_raw, str) and ex_saved_raw in valid_paper_ids
            else None
        )
        merged_saved = ex_saved or in_saved_pid
        ex_curated = (
            float(existing_entry["curated_at"])
            if existing_entry["curated_at"] is not None
            else None
        )
        merged_last_seen = max(
            float(existing_entry["last_seen_at"] or existing_entry["created_at"] or 0.0),
            in_last_seen,
        )
        if (in_curated or 0.0) > (ex_curated or 0.0):
            db.execute(
                """
                UPDATE rss_entries
                SET is_read = ?, is_starred = ?, saved_paper_id = ?,
                    follow_up_at = ?, follow_up_note = ?, curated_at = ?,
                    last_seen_at = ?, metrics_json = ?
                WHERE id = ?
                """,
                (
                    in_read,
                    merged_starred,
                    merged_saved,
                    in_follow_up,
                    in_follow_note,
                    in_curated,
                    merged_last_seen,
                    str(erow.get("metrics_json") or "{}"),
                    existing_entry["id"],
                ),
            )
        else:
            db.execute(
                """
                UPDATE rss_entries
                SET is_starred = ?, saved_paper_id = ?, last_seen_at = ?
                WHERE id = ?
                """,
                (merged_starred, merged_saved, merged_last_seen, existing_entry["id"]),
            )


def import_archive(
    *,
    archive_path: Path,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
    include_agent: bool = True,
    include_settings: bool = False,
) -> dict[str, Any]:
    """Safely validate and non-destructively merge a metadata, files, or full ZIP archive."""
    root = data_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    try:
        zf = zipfile.ZipFile(archive_path, "r")
    except zipfile.BadZipFile as exc:
        raise MigrationError("无效的 ZIP 迁移包", 422) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise MigrationError("迁移包包含的条目数量超出限制", 413)
        declared_total = sum(max(0, int(info.file_size)) for info in infos)
        if declared_total > MAX_UNCOMPRESSED_TOTAL_BYTES:
            raise MigrationError("迁移包解压后总大小超出限制", 413)

        categorized: dict[str, list[tuple[zipfile.ZipInfo, str]]] = {
            "manifest": [],
            "db_tables": [],
            "portable_settings": [],
            "pdf": [],
            "web_asset": [],
            "mutable_artifact": [],
            "immutable_artifact": [],
        }
        seen_names: set[str] = set()
        for info in infos:
            rel_path, kind, _ = _validate_archive_entry(info)
            if kind == "dir":
                continue
            if rel_path in seen_names:
                raise MigrationError(f"迁移包存在重复条目：{rel_path}", 422)
            seen_names.add(rel_path)
            categorized[kind].append((info, rel_path))

        if len(categorized["manifest"]) != 1:
            raise MigrationError("迁移包缺少有效的 manifest.json 清单", 422)

        manifest_info, _ = categorized["manifest"][0]
        try:
            manifest = json.loads(
                _read_zip_member_bytes(zf, manifest_info, max_bytes=MAX_METADATA_ENTRY_BYTES)
            )
        except (ValueError, UnicodeDecodeError) as exc:
            raise MigrationError("manifest.json 内容损坏，无法解析", 422) from exc
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema") != BACKUP_SCHEMA
            or manifest.get("scope") not in ("metadata", "files", "full")
        ):
            raise MigrationError("不支持的迁移包格式或版本", 422)

        manifest_files: dict[str, dict[str, Any]] = {}
        for item in manifest.get("files") or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                manifest_files[item["path"]] = item

        pdfs_restored = 0
        pdfs_already_present = 0
        web_assets_restored = 0
        restored_pdf_ids: set[str] = set()

        # Phase A: Verify & extract binary PDFs and web assets BEFORE merging SQLite rows
        # so full/files-first imports immediately mark papers as readable.
        for info, rel_path in categorized["pdf"]:
            parts = rel_path.split("/")
            paper_id = parts[1]
            expected_meta = manifest_files.get(rel_path)
            tmp_pdf = root / f".mig-pdf-{uuid.uuid4().hex}.tmp"
            try:
                _, digest = _read_zip_member_to_file(zf, info, tmp_pdf, max_bytes=MAX_PDF_BYTES)
                if digest[:24] != paper_id:
                    raise MigrationError(f"PDF 校验失败（内容指纹与目录不匹配）：{rel_path}", 422)
                if expected_meta and isinstance(expected_meta.get("sha256"), str):
                    if digest != expected_meta["sha256"]:
                        raise MigrationError(f"PDF SHA-256 校验失败：{rel_path}", 422)
                try:
                    inspect_pdf(tmp_pdf)
                except (ValueError, PdfReadError) as exc:
                    raise MigrationError(f"迁移包中的 PDF 文件已损坏：{rel_path}", 422) from exc

                dest = source_pdf_path(root, paper_id)
                if dest.exists() or dest.is_symlink():
                    if _safe_regular_file(dest) and _sha256_file(dest) == digest:
                        pdfs_already_present += 1
                    else:
                        warnings.append(f"本地已存在同名文献目录 {paper_id} 的源文件，未覆盖")
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp_pdf.replace(dest)
                    pdfs_restored += 1
                    restored_pdf_ids.add(paper_id)
            finally:
                _unlink_quietly(tmp_pdf)

        for info, rel_path in categorized["web_asset"]:
            parts = rel_path.split("/")
            paper_id, asset_name = parts[1], parts[3]
            expected_meta = manifest_files.get(rel_path)
            raw = _read_zip_member_bytes(zf, info, max_bytes=MAX_IMAGE_BYTES)
            digest = hashlib.sha256(raw).hexdigest()
            if expected_meta and isinstance(expected_meta.get("sha256"), str):
                if digest != expected_meta["sha256"]:
                    raise MigrationError(f"网页媒体资源校验失败：{rel_path}", 422)
            dest = (root / paper_id / "assets" / asset_name).resolve()
            if dest.parent != (root / paper_id / "assets").resolve():
                raise MigrationError(f"非法的资源目标路径：{rel_path}", 422)
            if not dest.exists() and not dest.is_symlink():
                _atomic_write_bytes(dest, raw, root)
                web_assets_restored += 1

        # Phase B: Merge SQLite tables, or clear pdf_detached flags for pure `files` imports.
        merge_summary: dict[str, int] = {
            "papers_added": 0,
            "papers_updated": 0,
            "collections_added": 0,
            "highlights_merged": 0,
            "guides_merged": 0,
            "agent_sessions_added": 0,
        }
        newer_paper_ids: set[str] = set()
        updated_highlight_ids_by_paper: dict[str, set[str]] = {}
        newer_here_ids_by_paper: dict[str, set[str]] = {}
        tables: dict[str, Any] = {}
        bases: dict[str, Base] = {}
        conflicts: list[Conflict] = []
        notes_versions: dict[str, int] = {}

        if categorized["db_tables"]:
            tables_info, _ = categorized["db_tables"][0]
            raw_tables = _read_zip_member_bytes(zf, tables_info, max_bytes=MAX_METADATA_ENTRY_BYTES)
            expected_tables = manifest_files.get("db/tables.json")
            if expected_tables and isinstance(expected_tables.get("sha256"), str):
                if hashlib.sha256(raw_tables).hexdigest() != expected_tables["sha256"]:
                    raise MigrationError("db/tables.json SHA-256 校验失败", 422)
            try:
                tables = json.loads(raw_tables)
            except (ValueError, UnicodeDecodeError) as exc:
                raise MigrationError("db/tables.json 解析失败", 422) from exc
            if not isinstance(tables, dict):
                raise MigrationError("db/tables.json 格式无效", 422)

            with closing(connect()) as db:
                _ensure_all_tables(db)
                bases = last_exchange(db, tables)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("PRAGMA foreign_keys = ON")
                    (
                        merge_result,
                        newer_paper_ids,
                        updated_highlight_ids_by_paper,
                        newer_here_ids_by_paper,
                    ) = _merge_tables_in_tx(
                        db,
                        tables=tables,
                        data_root=root,
                        include_agent=include_agent,
                        warnings=warnings,
                        bases=bases,
                        conflicts=conflicts,
                    )
                    merge_summary.update(merge_result)
        elif restored_pdf_ids:
            with closing(connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if _table_exists(db, "papers"):
                    for pid in restored_pdf_ids:
                        row = db.execute(
                            "SELECT payload FROM papers WHERE id = ?", (pid,)
                        ).fetchone()
                        if row is None:
                            continue
                        paper = json.loads(row["payload"])
                        if (
                            paper.get("media_kind", "pdf") != "web"
                            and _safe_regular_file(source_pdf_path(root, pid))
                            and paper.get("pdf_detached")
                        ):
                            paper.pop("pdf_detached", None)
                            paper["updated_at"] = time.time()
                            db.execute(
                                "UPDATE papers SET payload = ? WHERE id = ?",
                                (json.dumps(paper, ensure_ascii=False), pid),
                            )
                            merge_summary["papers_updated"] += 1

        # Phase C: Restore per-paper parse artifacts, annotations, revisions, and web snapshots.
        artifacts_restored = 0
        for kind in ("immutable_artifact", "mutable_artifact"):
            for info, rel_path in categorized[kind]:
                parts = rel_path.split("/")
                paper_id = parts[1]
                sub_parts = parts[2:]
                raw = _read_zip_member_bytes(zf, info, max_bytes=MAX_METADATA_ENTRY_BYTES)
                expected_meta = manifest_files.get(rel_path)
                if expected_meta and isinstance(expected_meta.get("sha256"), str):
                    if hashlib.sha256(raw).hexdigest() != expected_meta["sha256"]:
                        raise MigrationError(f"元数据附件 SHA-256 校验失败：{rel_path}", 422)
                if sub_parts == ["data", "knowledge.sqlite3"]:
                    if not raw.startswith(b"SQLite format 3\x00"):
                        raise MigrationError(f"无效的 SQLite 知识库文件：{rel_path}", 422)
                paper_dir = (root / paper_id).resolve()
                if paper_dir.parent != root or paper_dir.name != paper_id:
                    raise MigrationError(f"非法论文目录：{rel_path}", 422)
                dest = (paper_dir / "/".join(sub_parts)).resolve()
                if not dest.is_relative_to(paper_dir):
                    raise MigrationError(f"非法目标路径：{rel_path}", 422)

                if sub_parts == ["data", "pdf_annotations.json"] and not dest.is_symlink():
                    if not dest.exists():
                        _atomic_write_bytes(dest, raw, root)
                        artifacts_restored += 1
                    elif dest.is_file():
                        merged_ann = _merge_pdf_annotations_json(
                            dest.read_bytes(),
                            raw,
                            updated_ids=updated_highlight_ids_by_paper.get(paper_id, set()),
                            newer_here_ids=newer_here_ids_by_paper.get(paper_id, set()),
                            prefer_incoming=paper_id in newer_paper_ids,
                        )
                        if merged_ann is not None:
                            _atomic_write_bytes(dest, merged_ann, root)
                            artifacts_restored += 1
                    continue

                if sub_parts == ["data", "knowledge.sqlite3"] and not dest.is_symlink():
                    incoming_ver, incoming_notes = _knowledge_graph_state(raw)
                    notes_versions[paper_id] = incoming_ver
                    if not dest.exists():
                        _atomic_write_bytes(dest, raw, root)
                        artifacts_restored += 1
                    elif dest.is_file():
                        existing_ver, existing_notes = _knowledge_graph_state(
                            _backup_sqlite_bytes(dest)
                        )
                        theirs_newer = incoming_ver > existing_ver
                        base = bases.get(paper_id)
                        lost_ver, lost_notes = (
                            (existing_ver, existing_notes)
                            if theirs_newer
                            else (incoming_ver, incoming_notes)
                        )
                        if (
                            base is not None
                            and lost_ver > 0
                            and both_changed(base.notes_version, existing_ver, incoming_ver)
                            and existing_notes != incoming_notes
                        ):
                            conflicts.append(Conflict(paper_id, "notes", lost_ver, lost_notes))
                        if theirs_newer:
                            _atomic_write_bytes(dest, raw, root)
                            artifacts_restored += 1
                    continue

                should_write = (
                    (not dest.exists() and not dest.is_symlink())
                    if kind == "immutable_artifact"
                    else (
                        not dest.exists()
                        and not dest.is_symlink()
                        or (paper_id in newer_paper_ids and not dest.is_symlink())
                    )
                )
                if should_write:
                    _atomic_write_bytes(dest, raw, root)
                    artifacts_restored += 1

        for conflict in conflicts:
            _atomic_write_bytes(
                conflicts_dir(root, conflict.paper_id)
                / f"conflict-{conflict.kind}-{conflict.stamp}.json",
                conflict.payload.encode("utf-8"),
                root,
            )
        # Last, so an import that failed half-way is not remembered as an exchange.
        if tables:
            with closing(connect()) as db, db:
                record_received(db, tables, notes_versions)

        # Phase D: Optional portable settings merge (never alters library_path or zotero_database).
        settings_applied = False
        if include_settings and categorized["portable_settings"]:
            settings_info, _ = categorized["portable_settings"][0]
            raw_settings = _read_zip_member_bytes(
                zf, settings_info, max_bytes=MAX_METADATA_ENTRY_BYTES
            )
            try:
                imported_settings = json.loads(raw_settings)
                if isinstance(imported_settings, dict):
                    current_state = settings.read()
                    merged_values = dict(current_state["values"])
                    for key in PORTABLE_SETTINGS_KEYS:
                        if key in imported_settings:
                            merged_values[key] = imported_settings[key]
                    validated = RuntimeSettings.model_validate(merged_values)
                    settings.save(
                        SettingsChange(version=current_state["version"], values=validated)
                    )
                    settings_applied = True
            except Exception as exc:
                warnings.append(f"模型与解析配置未自动应用（可稍后在设置中手动调整）：{exc}")

        with closing(connect()) as db:
            missing_pdf_count = 0
            if _table_exists(db, "papers"):
                for row in db.execute("SELECT id, payload FROM papers"):
                    paper = json.loads(row["payload"])
                    if paper.get("media_kind", "pdf") != "web" and not _safe_regular_file(
                        root / row["id"] / "source.pdf"
                    ):
                        missing_pdf_count += 1

        return {
            "schema": BACKUP_SCHEMA,
            "scope": manifest["scope"],
            **merge_summary,
            "pdfs_restored": pdfs_restored,
            "pdfs_already_present": pdfs_already_present,
            "web_assets_restored": web_assets_restored,
            "artifacts_restored": artifacts_restored,
            "settings_applied": settings_applied,
            "missing_pdf_count": missing_pdf_count,
            "conflict_count": len(conflicts),
            "warnings": warnings,
        }


def relink_missing_pdfs_from_library(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
) -> dict[str, Any]:
    """Scan configured server library / Zotero folders and re-attach missing PDFs by SHA-256."""
    root = data_root.resolve()
    library_roots = _configured_library_roots(settings.read()["values"])
    if not library_roots:
        raise MigrationError("尚未配置有效的服务器文献库路径，请先在「存储路径」中设置", 400)

    missing_by_size: dict[int, set[str]] = {}
    need_all_sizes = False
    missing_shas: set[str] = set()

    with closing(connect()) as db:
        if _table_exists(db, "papers"):
            for row in db.execute("SELECT id, payload FROM papers"):
                paper = json.loads(row["payload"])
                if paper.get("media_kind", "pdf") == "web":
                    continue
                if _safe_regular_file(root / row["id"] / "source.pdf"):
                    continue
                sha = paper.get("sha256")
                if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
                    continue
                missing_shas.add(sha)
                byte_size = int(paper.get("bytes") or 0)
                if byte_size > 0:
                    missing_by_size.setdefault(byte_size, set()).add(sha)
                else:
                    need_all_sizes = True

    if not missing_shas:
        return {
            "scanned_files": 0,
            "hashed_files": 0,
            "matched_count": 0,
            "restored_ids": [],
            "still_missing_count": 0,
            "warnings": [],
        }

    store = PaperStore(root, connect)
    scanned_files = 0
    hashed_files = 0
    restored_ids: list[str] = []
    warnings: list[str] = []

    for lib_dir in library_roots:
        for folder, dirnames, filenames in os.walk(lib_dir, followlinks=False):
            folder_resolved = Path(folder).resolve()
            dirnames[:] = [
                d
                for d in dirnames
                if (folder_resolved / d).resolve() != root
                and not (folder_resolved / d).is_symlink()
            ]
            if folder_resolved == root or folder_resolved.is_relative_to(root):
                continue
            for name in filenames:
                if not name.lower().endswith(".pdf"):
                    continue
                scanned_files += 1
                if not missing_shas:
                    break
                candidate = Path(folder) / name
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                try:
                    size = candidate.stat().st_size
                except OSError:
                    continue
                if size <= 0 or size > MAX_PDF_BYTES:
                    continue
                if not need_all_sizes and size not in missing_by_size:
                    continue
                try:
                    digest = _sha256_file(candidate)
                    hashed_files += 1
                except OSError:
                    continue
                if digest not in missing_shas:
                    continue
                try:
                    with store.temporary_snapshot() as snapshot:
                        copy_pdf_snapshot(candidate, snapshot)
                        result = store.restore_detached_pdf(snapshot)
                    if result.get("status") == "restored":
                        restored_ids.append(result["paper"]["id"])
                        missing_shas.discard(digest)
                        bucket = missing_by_size.get(size)
                        if bucket is not None:
                            bucket.discard(digest)
                            if not bucket:
                                missing_by_size.pop(size, None)
                except (PaperImportError, PDFTooLarge, SourceIntegrityError, OSError) as exc:
                    warnings.append(f"文件 {name} 匹配到摘要但恢复失败：{exc}")
            if not missing_shas:
                break

    return {
        "scanned_files": scanned_files,
        "hashed_files": hashed_files,
        "matched_count": len(restored_ids),
        "restored_ids": restored_ids,
        "still_missing_count": len(missing_shas),
        "warnings": warnings,
    }


def create_data_migration_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
    public: PublicPaper,
    app_version: str,
    on_imported: Callable[[], None],
) -> APIRouter:
    router = APIRouter(prefix="/api/migration")

    @router.get("/status")
    def get_migration_status():
        return migration_status(
            data_root=data_root(),
            connect=connect,
            settings=settings,
        )

    @router.get("/export")
    async def export_backup(
        scope: ExportScope = Query("metadata"),
        include_parse_artifacts: bool = Query(True),
        include_agent: bool = Query(True),
        include_settings: bool = Query(True),
        collection_id: list[str] = Query(default=[], max_length=2000),
        unfiled: bool = Query(False),
        skip_held_files: bool = Query(False),
    ):
        try:
            zip_path, filename, _ = await run_in_threadpool(
                build_export_archive,
                data_root=data_root(),
                connect=connect,
                settings=settings,
                app_version=app_version,
                scope=scope,
                include_parse_artifacts=include_parse_artifacts,
                include_agent=include_agent,
                include_settings=include_settings,
                collection_ids=set(collection_id),
                unfiled=unfiled,
                skip_held_files=skip_held_files,
            )
        except MigrationError as error:
            raise HTTPException(error.status_code, str(error)) from error
        except OSError as error:
            raise HTTPException(503, f"生成迁移包失败：{error}") from error
        return FileResponse(
            zip_path,
            media_type="application/zip",
            filename=filename,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(_unlink_quietly, zip_path),
        )

    @router.get("/selection")
    def get_selection(
        collection_id: list[str] = Query(default=[], max_length=2000),
        unfiled: bool = Query(False),
    ):
        return partial_selection(
            data_root=data_root(),
            connect=connect,
            collection_ids=set(collection_id),
            unfiled=unfiled,
        )

    def conflict_path(paper_id: str, name: str) -> Path:
        if not PAPER_ID_RE.fullmatch(paper_id) or not CONFLICT_FILE_RE.fullmatch(name):
            raise HTTPException(422, "无效的文件名")
        path = conflicts_dir(data_root().resolve(), paper_id) / name
        if not _safe_regular_file(path):
            raise HTTPException(404, "这份记录已不在，请刷新")
        return path

    @router.get("/conflicts/{paper_id}/{name}")
    def get_conflict(paper_id: str, name: str):
        return FileResponse(
            conflict_path(paper_id, name),
            media_type="application/json",
            filename=f"{paper_id}-{name}",
            headers={"Cache-Control": "no-store"},
        )

    @router.delete("/conflicts/{paper_id}/{name}", status_code=204)
    def delete_conflict(paper_id: str, name: str) -> None:
        conflict_path(paper_id, name).unlink()

    @router.post("/import")
    async def import_backup(
        request: Request,
        include_agent: bool = Query(True),
        include_settings: bool = Query(False),
    ):
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type not in {
            "application/zip",
            "application/x-zip-compressed",
            "application/octet-stream",
        }:
            raise HTTPException(415, "请以 ZIP 二进制流上传迁移包（application/zip）")
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                length = int(declared)
            except ValueError as exc:
                raise HTTPException(400, "Content-Length 无效") from exc
            if length < 0:
                raise HTTPException(400, "Content-Length 无效")
            if length > MAX_IMPORT_ARCHIVE_BYTES:
                raise HTTPException(413, "迁移包超过 2 GB 上传限制")

        root = data_root().resolve()
        root.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            dir=root, prefix=".mig-import-", suffix=".zip", delete=False
        )
        archive_path = Path(handle.name)
        handle.close()
        total = 0
        try:
            with archive_path.open("wb") as out:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_IMPORT_ARCHIVE_BYTES:
                        raise HTTPException(413, "迁移包超过 2 GB 上传限制")
                    out.write(chunk)
            result = await run_in_threadpool(
                import_archive,
                archive_path=archive_path,
                data_root=root,
                connect=connect,
                settings=settings,
                include_agent=include_agent,
                include_settings=include_settings,
            )
            await run_in_threadpool(on_imported)
            return result
        except MigrationError as error:
            raise HTTPException(error.status_code, str(error)) from error
        except OSError as error:
            raise HTTPException(503, f"导入迁移包时写入失败：{error}") from error
        finally:
            _unlink_quietly(archive_path)

    @router.post("/attach-pdf")
    async def attach_pdf(
        request: Request,
        filename: str = Query("paper.pdf", min_length=1, max_length=255),
        paper_id: str | None = Query(None, min_length=24, max_length=24),
    ):
        if paper_id is not None and not PAPER_ID_RE.fullmatch(paper_id):
            raise HTTPException(422, "无效的文献 ID")
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/pdf":
            raise HTTPException(415, "请以 application/pdf 上传原始 PDF 文件")
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                length = int(declared)
            except ValueError as exc:
                raise HTTPException(400, "Content-Length 无效") from exc
            if length < 0:
                raise HTTPException(400, "Content-Length 无效")
            if length > MAX_PDF_BYTES:
                raise HTTPException(413, "PDF 超过 80 MB 限制")

        store = PaperStore(data_root(), connect)
        try:
            safe_filename = upload_filename(filename)
            with store.temporary_snapshot() as snapshot:
                await write_pdf_upload(snapshot, request.stream())
                result = await run_in_threadpool(
                    store.restore_detached_pdf,
                    snapshot,
                    expected_paper_id=paper_id,
                    filename=safe_filename,
                )
        except PDFTooLarge as error:
            raise HTTPException(413, str(error)) from error
        except SourceIntegrityError as error:
            raise HTTPException(409, str(error)) from error
        except PaperImportError as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            raise HTTPException(503, "无法读取或保存 PDF，请检查存储空间") from error

        response: dict[str, Any] = {
            "status": result["status"],
        }
        if "paper" in result:
            response["paper"] = public(result["paper"])
        if "sha256" in result:
            response["sha256"] = result["sha256"]
        if "paper_id" in result:
            response["paper_id"] = result["paper_id"]
        return response

    @router.post("/relink-library")
    async def relink_library():
        try:
            return await run_in_threadpool(
                relink_missing_pdfs_from_library,
                data_root=data_root(),
                connect=connect,
                settings=settings,
            )
        except MigrationError as error:
            raise HTTPException(error.status_code, str(error)) from error
        except OSError as error:
            raise HTTPException(503, f"扫描服务器文献库失败：{error}") from error

    return router
