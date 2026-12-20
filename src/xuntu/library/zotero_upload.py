"""Browser directory import: preview metadata, then stream only matched PDFs."""

import itertools
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from xuntu.library import paper_store
from xuntu.library.organization import link_zotero, sync_zotero
from xuntu.library.paper_store import (
    PaperImportError,
    PaperStore,
    PDFTooLarge,
    SourceIntegrityError,
)
from xuntu.library.zotero_import_enricher import enrich_imported_paper
from xuntu.library.zotero_library import ZoteroLibraryError, read_zotero

MAX_DATABASE_BYTES = 256 * 1024 * 1024
SESSION_SECONDS = 24 * 60 * 60
MAX_SESSIONS = 16


def check_upload(request: Request, content_type: str, limit: int) -> None:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != content_type:
        raise HTTPException(415, f"请以 {content_type} 上传文件内容")
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError as exc:
            raise HTTPException(400, "Content-Length 无效") from exc
        if length < 0:
            raise HTTPException(400, "Content-Length 无效")
        if length > limit:
            raise HTTPException(413, f"文件超过 {limit // (1024 * 1024)} MB 限制")


def create_zotero_upload_router(*, data_root: Callable, connect: Callable, public: Callable):
    router = APIRouter(prefix="/api/zotero/uploads")
    sessions: dict[str, dict] = {}
    lock = threading.RLock()
    sequence = itertools.count(1)

    def prune():
        now = time.monotonic()
        for token, session in list(sessions.items()):
            if now - session["touched"] > SESSION_SECONDS or session["data"] != data_root():
                del sessions[token]

    def get_session(token: str, *, started: bool = False) -> dict:
        prune()
        session = sessions.get(token)
        if session is None:
            raise HTTPException(410, "导入会话已失效，请重新选择目录；已导入的论文会自动去重")
        if started and not session["started"]:
            raise HTTPException(409, "请先确认开始导入")
        session["touched"] = time.monotonic()
        return session

    def prepare(path: Path) -> dict:
        try:
            snapshot = read_zotero(path, path.parent, uploaded=True)
        except (ZoteroLibraryError, TypeError, KeyError, AttributeError) as exc:
            message = str(exc) if isinstance(exc, ZoteroLibraryError) else "Zotero 数据库内容无效"
            raise HTTPException(422, message) from exc
        with lock:
            prune()
            if len(sessions) >= MAX_SESSIONS:
                # Abandoned previews can be replaced; never evict an active batch.
                idle = [key for key, value in sessions.items() if not value["started"]]
                if not idle:
                    raise HTTPException(429, "同时导入的文库过多，请稍后重试")
                del sessions[idle[0]]
            token = uuid.uuid4().hex
            sessions[token] = {
                "snapshot": snapshot,
                "started": False,
                "data": data_root(),
                "order": next(sequence),
                "created": time.monotonic(),
                "touched": time.monotonic(),
                "attachments": {a["attachment_id"]: a for a in snapshot["attachments"]},
            }
        return {
            "session_id": token,
            "source_id": snapshot["source_id"],
            "collections": [{**c, "source": "zotero"} for c in snapshot["collections"]],
            "attachments": [
                {
                    k: v
                    for k, v in a.items()
                    if k not in ("path", "zotero_annotations", "zotero_notes")
                }
                for a in snapshot["attachments"]
            ],
        }

    @router.post("", status_code=201)
    async def preview(request: Request):
        check_upload(request, "application/octet-stream", MAX_DATABASE_BYTES)
        try:
            # No client path is used for local storage. The database is deleted after parsing.
            with TemporaryDirectory(prefix="zotero-upload-", dir=data_root()) as directory:
                path = Path(directory) / "zotero.sqlite"
                total = 0
                with path.open("xb") as output:
                    async for chunk in request.stream():
                        total += len(chunk)
                        if total > MAX_DATABASE_BYTES:
                            raise HTTPException(413, "Zotero 数据库超过 256 MB 限制")
                        output.write(chunk)
                return await run_in_threadpool(prepare, path)
        except OSError as exc:
            raise HTTPException(503, "无法保存临时数据库，请检查存储空间") from exc

    @router.post("/{token}/start")
    def start(token: str):
        with lock:
            session = get_session(token)
            if not session["started"]:
                same_source = [
                    key
                    for key, value in sessions.items()
                    if key != token
                    and value["started"]
                    and value["snapshot"]["source_id"] == session["snapshot"]["source_id"]
                ]
                if any(sessions[key]["order"] > session["order"] for key in same_source):
                    raise HTTPException(409, "此文库已有更新的导入，请重新选择目录")
                with closing(connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    sync_zotero(db, session["snapshot"])
                for key in same_source:
                    del sessions[key]
                session["started"] = True
            return {"source_id": session["snapshot"]["source_id"]}

    @router.post("/{token}/attachments", status_code=202)
    async def upload(token: str, request: Request, attachment_id: str = Query(max_length=100)):
        check_upload(request, "application/pdf", paper_store.MAX_PDF_BYTES)
        with lock:
            session = get_session(token, started=True)
            entry = session["attachments"].get(attachment_id)
            if entry is None or not entry["relative_path"]:
                raise HTTPException(404, "此附件不在文库的 storage 目录中")
        store = PaperStore(data_root(), connect)

        def publish(path: Path):
            with lock:
                current = get_session(token, started=True)
                filename = paper_store.upload_filename(entry["relative_path"])
                meta = {
                    "title": entry["title"] or Path(filename).stem,
                    "filename": filename,
                    "year": entry["year"],
                    "relative_path": entry["relative_path"],
                    "import_source": "zotero-upload",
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
                    "tags",
                ):
                    if entry.get(field):
                        meta[field] = entry[field]
                paper = store.import_snapshot(path, meta)
                with closing(connect()) as db, db:
                    link_zotero(
                        db,
                        paper["id"],
                        {
                            "zotero_source_id": current["snapshot"]["source_id"],
                            "zotero_attachment_ids": [attachment_id],
                        },
                    )
                import json as _json

                def _load_paper(pid: str) -> dict:
                    with closing(connect()) as db:
                        row = db.execute("SELECT payload FROM papers WHERE id=?", (pid,)).fetchone()
                    if row is None:
                        raise HTTPException(404, "论文不存在")
                    return _json.loads(row[0])

                paper = enrich_imported_paper(
                    data_root=data_root(),
                    connect=connect,
                    get_paper=_load_paper,
                    paper=paper,
                    entry=entry,
                )
                return public(paper)

        try:
            with store.temporary_snapshot() as path:
                await paper_store.write_pdf_upload(path, request.stream())
                return await run_in_threadpool(publish, path)
        except PDFTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        except SourceIntegrityError as exc:
            raise HTTPException(409, str(exc)) from exc
        except PaperImportError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, "无法保存 PDF，请检查存储空间") from exc

    @router.delete("/{token}", status_code=204)
    def finish(token: str):
        with lock:
            sessions.pop(token, None)

    return router
