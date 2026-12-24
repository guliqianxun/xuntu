"""Normal-paper routes for the same annotation and note commands as projects."""

import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from xuntu.core import reading_events
from xuntu.core.paper_types import PaperRecord
from xuntu.knowledge import note_graph, selection_assist
from xuntu.knowledge.canvas_export import (
    CanvasExportError,
    build_canvas_export_bundle,
    build_rfc5987_content_disposition,
    export_obsidian_canvas_json,
    export_obsidian_canvas_zip,
    export_rich_docx_report,
    export_standalone_html_report,
)
from xuntu.knowledge.reading_export import reading_markdown, reading_snapshot
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    load_verified_web_snapshot,
    verify_web_anchor_in_snapshot,
)
from xuntu.reader import pdf_annotations
from xuntu.reader.machine_text_selection import validate_machine_selection
from xuntu.reader.reader_machine_text import (
    MachineTextConflict,
    MachineTextUnavailable,
    load_machine_text,
)
from xuntu.reader.reader_workspace import (
    EvidenceLookup,
    PaperLookup,
    ReaderWorkspace,
    paper_workspace,
)

logger = logging.getLogger(__name__)


class SaveReadingGuideBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0)
    guide: dict[str, Any]


class PinAnchorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: dict[str, Any]


class SynthesizeGuideBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "highlights_only"] = "auto"


def matches_etag(header: str, etag: str) -> bool:
    return any(value.strip().removeprefix("W/") in (etag, "*") for value in header.split(","))


def create_paper_reader_router(
    *,
    data_root: Callable[[], Path],
    get_paper: PaperLookup,
    evidence_sources: EvidenceLookup,
    workbench: WorkbenchStore | None = None,
    settings: Any | None = None,
) -> APIRouter:
    """Resolve the application's current data root and lookup per request.

    Example registration: ``app.include_router(create_paper_reader_router(
    data_root=lambda: DATA, get_paper=get_paper, evidence_sources=evidence_sources))``.
    The callbacks use the existing paper store; no second configuration is read.
    """
    router = APIRouter(prefix="/api/papers/{ident}")

    def _default_connect() -> sqlite3.Connection:
        db = sqlite3.connect(data_root().resolve() / "xuntu.sqlite3", timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def _workbench() -> WorkbenchStore:
        return workbench or WorkbenchStore(connect=_default_connect, data_root=data_root)

    def _sync_highlights_if_initialized(ident: str, document: dict[str, Any]) -> None:
        if workbench is None:
            return
        paper = get_paper(ident)
        with closing(workbench.connect()) as db, db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='highlights'"
            ).fetchone():
                WorkbenchStore.sync_highlights_from_document(db, paper, document)

    def _sync_knowledge_if_initialized(ident: str, state: dict[str, Any]) -> None:
        if workbench is None:
            return
        paper = get_paper(ident)
        with closing(workbench.connect()) as db, db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='atomic_units'"
            ).fetchone():
                WorkbenchStore.sync_knowledge_state(db, paper, state)

    def workspace(ident: str) -> ReaderWorkspace:
        return paper_workspace(
            ident, data_root=data_root(), get_paper=get_paper, evidence_sources=evidence_sources
        )

    def _verify_material(ident: str) -> PaperRecord:
        paper = get_paper(ident)
        if paper.get("media_kind") == "web":
            try:
                load_verified_web_snapshot(data_root(), paper)
            except WebSnapshotError as error:
                raise HTTPException(409, str(error)) from error
            return paper
        workspace(ident)
        return get_paper(ident)

    @router.api_route("/pdf", methods=["GET", "HEAD"])
    def pdf(
        ident: str, request: Request, sha256: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")
    ):
        info, file = workspace(ident).read_pdf_source()
        if sha256 is not None and sha256 != info["pdf_sha256"]:
            raise HTTPException(409, "请求的 PDF 版本与当前原文不一致，请重新载入")
        response = FileResponse(
            file,
            media_type="application/pdf",
            stat_result=file.stat(),
            headers={
                "ETag": f'"{info["pdf_sha256"]}"',
                # Fingerprinted URLs can retain verified ranges briefly. A new
                # original uses a different URL; unversioned links always revalidate.
                "Cache-Control": "private, max-age=300" if sha256 else "private, no-cache",
            },
        )
        # Verify the original before considering any conditional or Range request.
        if "if-none-match" in request.headers:
            unchanged = matches_etag(request.headers["if-none-match"], response.headers["etag"])
        else:
            unchanged = False
            try:
                since = parsedate_to_datetime(request.headers["if-modified-since"])
                modified = parsedate_to_datetime(response.headers["last-modified"])
                unchanged = modified <= since
            except (KeyError, ValueError, TypeError, OverflowError):
                pass
        if unchanged:
            return Response(
                status_code=304,
                headers={
                    key: response.headers[key] for key in ("etag", "cache-control", "last-modified")
                },
            )
        return response

    @router.get("/machine-text")
    def machine_text(ident: str):
        paper = get_paper(ident)
        if paper.get("id") != ident:
            raise HTTPException(409, "论文标识与保存的记录不一致")
        try:
            return load_machine_text(data_root(), paper, get_paper=get_paper)
        except MachineTextUnavailable as error:
            raise HTTPException(404, str(error)) from error
        except MachineTextConflict as error:
            raise HTTPException(409, str(error)) from error

    @router.get("/pdf-annotations")
    def load_annotations(ident: str):
        return pdf_annotations.load_workspace(workspace(ident))

    @router.get("/reading-export")
    def export_reading(ident: str, format: Literal["json", "markdown"] = "json"):
        snapshot = reading_snapshot(data_root(), ident)
        extension = "json" if format == "json" else "md"
        headers = {"Content-Disposition": f'attachment; filename="reading-{ident}.{extension}"'}
        if format == "json":
            return JSONResponse(snapshot, headers=headers)
        return Response(reading_markdown(snapshot), media_type="text/markdown", headers=headers)

    @router.get("/canvas-export")
    def export_canvas(
        ident: str,
        format: Literal["obsidian_zip", "canvas_json", "docx", "html"] = "obsidian_zip",
    ):
        paper = _verify_material(ident)
        wb = _workbench()
        title = str(paper.get("title") or ident)
        try:
            if format == "obsidian_zip":
                content: bytes | str = export_obsidian_canvas_zip(data_root(), paper, wb)
                media_type = "application/zip"
                ext = "zip"
            elif format == "canvas_json":
                bundle = build_canvas_export_bundle(data_root(), paper, wb)
                content = export_obsidian_canvas_json(bundle)
                media_type = "application/json"
                ext = "canvas"
            elif format == "docx":
                content = export_rich_docx_report(data_root(), paper, wb)
                media_type = (
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                )
                ext = "docx"
            else:
                content = export_standalone_html_report(data_root(), paper, wb)
                media_type = "text/html; charset=utf-8"
                ext = "html"
        except HTTPException:
            raise
        except (CanvasExportError, ValueError, OSError) as error:
            raise HTTPException(409, str(error)) from error

        headers = {
            "Content-Disposition": build_rfc5987_content_disposition(title, ident, ext),
            "Cache-Control": "private, no-store",
        }
        return Response(content=content, media_type=media_type, headers=headers)

    def _record(ident: str, *entries: tuple[reading_events.EventKind, list[str]]) -> None:
        """Record what the reader just did, all in one transaction. Never at the save's expense:
        the save is done by now, so a failure here (a locked or older library) is only logged."""
        # Like the highlights table: only the library's own store, which the app passes in.
        if workbench is None or not any(ids for _, ids in entries):
            return
        try:
            with closing(workbench.connect()) as db, db:
                for kind, object_ids in entries:
                    reading_events.record(db, kind, ident, object_ids)
        except sqlite3.Error:
            logger.warning("reading events of %s were not recorded", ident, exc_info=True)

    @router.put("/pdf-annotations")
    def save_annotations(ident: str, body: pdf_annotations.Save):
        ws = workspace(ident)
        before = {
            item.get("id") for item in pdf_annotations.load_workspace(ws)["document"]["annotations"]
        }
        saved = pdf_annotations.save_workspace(ws, body)
        _sync_highlights_if_initialized(ident, saved["document"])
        config = body.document.configuration
        human = any(
            item.id == config.current_annotator and item.kind == "human"
            for item in config.annotators
        )
        if human:  # The reader's own: highlights, 留 translations, areas.
            added = [
                str(item["id"])
                for item in saved["document"]["annotations"]
                if isinstance(item.get("id"), str) and item["id"] not in before
            ]
            present = {item.get("id") for item in saved["document"]["annotations"]}
            _record(
                ident,
                ("highlight", added),
                ("gloss", [gid for gid in body.gloss_ids if gid in present]),
            )
        return saved

    @router.get("/reading-guide")
    def load_reading_guide(ident: str):
        paper = _verify_material(ident)
        return _workbench().get_reading_guide(paper)

    @router.put("/reading-guide")
    def save_reading_guide(ident: str, body: SaveReadingGuideBody):
        paper = _verify_material(ident)
        wb = _workbench()
        before = wb.get_reading_guide(paper).get("guide") or {}
        saved = wb.save_reading_guide(paper, base_version=body.base_version, guide=body.guide)
        guide = saved["guide"]
        if not guide.get("example"):
            # Only what this save brought: notes kept from imports or 寻之 were there already.
            first_synthesis = (
                str(guide.get("recall") or "").strip()
                and not str(before.get("recall") or "").strip()
            )
            _record(
                ident,
                ("note", reading_events.new_readers_notes(before.get("inbox"), guide.get("inbox"))),
                ("synthesis", [ident] if first_synthesis else []),
            )
        return saved

    @router.post("/ai-synthesize")
    def ai_synthesize_guide(ident: str, body: SynthesizeGuideBody | None = Body(default=None)):
        from xuntu.knowledge.graph_synthesis import GraphSynthesisError, synthesize_reading_guide

        paper = _verify_material(ident)
        if settings is None:
            raise HTTPException(503, "当前服务未挂载运行时模型设置")
        wb = _workbench()
        current = wb.get_reading_guide(paper)
        mode: Literal["auto", "highlights_only"] = body.mode if body is not None else "auto"
        try:
            merged, stats = synthesize_reading_guide(
                data_root=data_root(),
                paper=paper,
                settings=settings.read()["values"],
                existing_guide=current.get("guide"),
                mode=mode,
            )
        except GraphSynthesisError as error:
            raise HTTPException(422, str(error)) from error
        saved = wb.save_reading_guide(
            paper, base_version=int(current.get("version") or 0), guide=merged
        )
        return {**saved, "stats": stats}

    @router.post("/ai-suggest-selection")
    def ai_suggest_selection(ident: str, body: selection_assist.SelectionAssistRequest):
        paper = _verify_material(ident)
        if settings is None:
            raise HTTPException(503, "当前服务未挂载运行时模型设置")
        try:
            return selection_assist.suggest_selection_role(
                paper=paper,
                body=body,
                settings=settings.read()["values"],
            )
        except selection_assist.SelectionAssistError as error:
            raise HTTPException(422, str(error)) from error

    @router.post("/translate-selection")
    async def translate_selection(ident: str, body: selection_assist.TranslateSelectionRequest):
        """Runs on the server's event loop, where the model client it keeps warm lives."""

        def prepare() -> tuple[PaperRecord, dict[str, Any]]:
            paper = _verify_material(ident)
            if settings is None:
                raise HTTPException(503, "当前服务未挂载运行时模型设置")
            with closing(_workbench().connect()) as db:
                row = db.execute(
                    "SELECT visibility_policy FROM materials WHERE id = ?", (ident,)
                ).fetchone()
            # ponytail: refused for every model; allow a loopback model here once a document
            # can actually be marked local_only in the interface.
            if paper.get("visibility_policy") == "local_only" or (row and row[0] == "local_only"):
                raise HTTPException(409, "这篇文档仅限本地，选区不发给模型")
            return paper, settings.read()["values"]

        paper, values = await run_in_threadpool(prepare)
        try:
            return await selection_assist.translate_selection(
                paper=paper, body=body, settings=values
            )
        except selection_assist.SelectionAssistError as error:
            raise HTTPException(422, str(error)) from error

    @router.get("/anchors")
    def list_confirmed_anchors(ident: str):
        paper = _verify_material(ident)
        return {"anchors": _workbench().list_anchors(paper)}

    @router.post("/anchors/pin")
    def pin_confirmed_anchor(ident: str, body: PinAnchorBody):
        paper = _verify_material(ident)
        source = body.source
        has_web_anchor = isinstance(source, dict) and source.get("webAnchor") is not None
        if paper.get("media_kind") == "web" or has_web_anchor:
            web_anchor = source.get("webAnchor") if isinstance(source, dict) else None
            if not isinstance(web_anchor, dict):
                raise HTTPException(422, "网页证据锚点缺少段落块定位信息")
            try:
                snapshot = load_verified_web_snapshot(data_root(), paper)
                verify_web_anchor_in_snapshot(snapshot, web_anchor, str(source.get("quote") or ""))
            except WebSnapshotError as error:
                raise HTTPException(422, str(error)) from error
            pinned = _workbench().pin_reading_source(paper, source)
            _record(ident, ("anchor", [str(pinned["anchor_id"])]))
            return pinned
        ws = workspace(ident)
        if isinstance(source, dict) and source.get("machineText") is not None:
            if ws.read_machine_text is None:
                raise HTTPException(422, "当前论文工作区不支持机器文字锚点核验")
            layout = ws.read_machine_text()
            try:
                validate_machine_selection(
                    {
                        "type": "highlight",
                        "text": source.get("quote") or "",
                        "position": source.get("position"),
                        "xuntu_text_source": source["machineText"],
                    },
                    layout,
                )
            except (ValueError, TypeError, KeyError) as error:
                raise HTTPException(422, f"机器文字出处无效：{error}") from error
        pinned = _workbench().pin_reading_source(paper, source)
        _record(ident, ("anchor", [str(pinned["anchor_id"])]))
        return pinned

    @router.get("/knowledge")
    def load_knowledge(
        ident: str,
        request: Request,
        view: Literal["full", "reader"] = "full",
        history: str | None = Query(None, min_length=1, max_length=256),
    ):
        result = note_graph.load_workspace(
            workspace(ident), lightweight=view == "reader", history=history
        )
        response = JSONResponse(result, headers={"Cache-Control": "private, no-cache"})
        if view == "reader":
            paper = get_paper(ident)
            # Include parse identity even though the reader uses only pinned sources.
            # No cross-request cache of unverified parser artifacts is introduced.
            identity = json.dumps(
                {
                    key: paper.get(key)
                    for key in (
                        "sha256",
                        "state",
                        "parser_provider",
                        "structure_snapshot",
                        "parse_provenance",
                    )
                },
                sort_keys=True,
            ).encode()
            response.headers["ETag"] = (
                '"reader-v1-' + hashlib.sha256(identity + response.body).hexdigest() + '"'
            )
            if matches_etag(request.headers.get("if-none-match", ""), response.headers["etag"]):
                return Response(
                    status_code=304,
                    headers={key: response.headers[key] for key in ("etag", "cache-control")},
                )
        return response

    @router.put("/knowledge")
    def save_knowledge(
        ident: str, body: note_graph.Change, view: Literal["full", "reader"] = "full"
    ):
        result = note_graph.save_workspace(workspace(ident), body)
        _sync_knowledge_if_initialized(ident, result)
        return note_graph.reader_view(result) if view == "reader" else result

    @router.post("/knowledge/merges")
    def propose_merge(
        ident: str, body: note_graph.Propose, view: Literal["full", "reader"] = "full"
    ):
        result = note_graph.propose_workspace(workspace(ident), body)
        _sync_knowledge_if_initialized(ident, result)
        return note_graph.reader_view(result) if view == "reader" else result

    @router.post("/knowledge/merges/{merge_id}")
    def decide_merge(
        ident: str,
        merge_id: str,
        body: note_graph.Decision,
        view: Literal["full", "reader"] = "full",
    ):
        result = note_graph.decide_workspace(workspace(ident), merge_id, body)
        _sync_knowledge_if_initialized(ident, result)
        return note_graph.reader_view(result) if view == "reader" else result

    return router
