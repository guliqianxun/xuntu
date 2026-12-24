"""Routes for local web article / blog snapshot ingestion, reading, and highlights."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core import materials, reading_events
from xuntu.core.materials import snapshot_id_for
from xuntu.core.paper_types import PaperRecord, PublicPaper
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.web_import_jobs import WebImportJobs
from xuntu.library.web_papers import (
    ASSET_NAME_RE,
    _store_web_snapshot,
    find_duplicate_web_papers,
    public_with_overwrite_loss,
)
from xuntu.parsing.arxiv_companion import (
    canonical_arxiv_urls,
    extract_arxiv_id_from_url_or_text,
    paper_arxiv_id,
)
from xuntu.parsing.doi_lookup import normalize_exact_url, parse_batch_import_line
from xuntu.parsing.format_plugins import (
    FormatPlugin,
    default_enabled_format_plugin_ids,
    enabled_accept_extensions,
    get_format_plugin,
    list_format_plugins,
    resolve_plugin_for_filename,
)
from xuntu.parsing.web_snapshot import (
    MAX_HTML_BYTES,
    SSRFBlockedError,
    WebSnapshotError,
    load_verified_web_snapshot,
    validate_public_url,
)
from xuntu.reader.web_highlights import (
    SaveWebHighlightsBody,
    stored_web_highlights,
    write_web_highlights,
)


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


class ImportWebContentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=MAX_HTML_BYTES)
    format: str = Field(default="html", min_length=1, max_length=64)
    title: str = Field(default="", max_length=300)
    origin_url: str = Field(default="", max_length=2048)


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


def create_web_reader_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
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
            "duplicates": public_with_overwrite_loss(connect, matches, public),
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

    def _companion_target_sha(paper: PaperRecord) -> str | None:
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
            materials.initialize(db)
            version, items = stored_web_highlights(db, snap_id)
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

        now = time.time()
        with closing(connect()) as db, db:
            materials.initialize(db)  # first: it commits what is open
            db.execute("BEGIN IMMEDIATE")
            next_version, before = write_web_highlights(
                db, paper, snapshot, body.highlights, body.base_version, now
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
