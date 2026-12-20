"""What this library holds before a bundle is made: counts, missing PDFs, the weight of a whole or
partial bundle, and finding missing PDFs again in the configured library folders."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from xuntu.core.settings import SettingsStore
from xuntu.library.paper_store import (
    MAX_PDF_BYTES,
    PaperImportError,
    PaperStore,
    PDFTooLarge,
    SourceIntegrityError,
    copy_pdf_snapshot,
)
from xuntu.migration.common import (
    BACKUP_SCHEMA,
    MAX_IMPORT_ARCHIVE_BYTES,
    PAPER_ID_RE,
    SAFE_ASSET_RE,
    SHA256_RE,
    MigrationError,
    fetch_dicts,
    safe_regular_file,
    sha256_file,
    table_exists,
)
from xuntu.migration.paper_files import iter_lightweight_paper_files
from xuntu.migration_sync import files_held_elsewhere, list_conflicts, select_papers
from xuntu.parsing.web_snapshot import MAX_IMAGE_BYTES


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
        papers_rows = fetch_dicts(db, "papers") if table_exists(db, "papers") else []
        for row in papers_rows:
            paper_id = str(row["id"])
            if not PAPER_ID_RE.fullmatch(paper_id):
                continue
            paper = json.loads(row["payload"])
            papers_by_id[paper_id] = paper
            media_kind = paper.get("media_kind", "pdf")
            paper_dir = root / paper_id
            for disk_path, _, _ in iter_lightweight_paper_files(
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
                if safe_regular_file(src_pdf):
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
                    if SAFE_ASSET_RE.fullmatch(asset.name) and safe_regular_file(
                        asset, max_bytes=MAX_IMAGE_BYTES
                    ):
                        try:
                            web_asset_bytes += asset.stat().st_size
                        except OSError:
                            pass

        if table_exists(db, "collections"):
            collections_count = int(
                db.execute("SELECT COUNT(*) FROM collections WHERE source = 'local'").fetchone()[0]
            )
        if table_exists(db, "highlights"):
            highlights_count = int(db.execute("SELECT COUNT(*) FROM highlights").fetchone()[0])
        if table_exists(db, "material_overviews"):
            guides_count = int(db.execute("SELECT COUNT(*) FROM material_overviews").fetchone()[0])
        if table_exists(db, "agent_sessions"):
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
            for path, _, _ in iter_lightweight_paper_files(
                paper_dir, pid, include_parse_artifacts=True
            )
        )
        assets = paper_dir / "assets"
        size = sum(
            path.stat().st_size
            for path in [paper_dir / "source.pdf", *(assets.iterdir() if assets.is_dir() else [])]
            if safe_regular_file(path)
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
        if table_exists(db, "papers"):
            for row in db.execute("SELECT id, payload FROM papers"):
                paper = json.loads(row["payload"])
                if paper.get("media_kind", "pdf") == "web":
                    continue
                if safe_regular_file(root / row["id"] / "source.pdf"):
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
                    digest = sha256_file(candidate)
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
