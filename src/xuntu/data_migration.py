"""Backup export, import and PDF relinking over HTTP (`/api/migration/*`).

The bundle code lives in `xuntu.migration`, split by what each part of a library holds (#37). This
module keeps the routes, and every name callers imported from it before the split.
"""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from xuntu.core.paper_types import PublicPaper
from xuntu.core.settings import SettingsStore
from xuntu.library.paper_store import (
    MAX_PDF_BYTES,
    PaperImportError,
    PaperStore,
    PDFTooLarge,
    SourceIntegrityError,
    upload_filename,
    write_pdf_upload,
)
from xuntu.migration.bundle import build_export_archive, import_archive
from xuntu.migration.common import (
    BACKUP_SCHEMA,
    MAX_IMPORT_ARCHIVE_BYTES,
    PAPER_ID_RE,
    SHA256_RE,
    ExportScope,
    MigrationError,
)
from xuntu.migration.common import fetch_dicts as _fetch_dicts
from xuntu.migration.common import safe_regular_file as _safe_regular_file
from xuntu.migration.common import sha256_file as _sha256_file
from xuntu.migration.common import unlink_quietly as _unlink_quietly
from xuntu.migration.domains.papers import merge_paper as _merge_paper
from xuntu.migration.domains.papers import sanitize_exported_paper as _sanitize_exported_paper
from xuntu.migration.domains.rss import merge_rss_tables as _merge_rss_tables_in_tx
from xuntu.migration.inventory import (
    migration_status,
    partial_selection,
    relink_missing_pdfs_from_library,
)
from xuntu.migration.paper_files import backup_sqlite_bytes as _backup_sqlite_bytes
from xuntu.migration.paper_files import (
    iter_lightweight_paper_files as _iter_lightweight_paper_files,
)
from xuntu.migration.paper_files import knowledge_graph_state as _knowledge_graph_state
from xuntu.migration.registry import collect_tables as _collect_sqlite_tables
from xuntu.migration_sync import CONFLICT_FILE_RE, conflicts_dir

# The names callers imported from here before the split; kept so none of them breaks.
__all__ = [
    "BACKUP_SCHEMA",
    "MAX_IMPORT_ARCHIVE_BYTES",
    "PAPER_ID_RE",
    "SHA256_RE",
    "ExportScope",
    "MigrationError",
    "build_export_archive",
    "create_data_migration_router",
    "import_archive",
    "migration_status",
    "partial_selection",
    "relink_missing_pdfs_from_library",
    "_backup_sqlite_bytes",
    "_collect_sqlite_tables",
    "_fetch_dicts",
    "_iter_lightweight_paper_files",
    "_knowledge_graph_state",
    "_merge_paper",
    "_merge_rss_tables_in_tx",
    "_safe_regular_file",
    "_sanitize_exported_paper",
    "_sha256_file",
    "_unlink_quietly",
]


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
