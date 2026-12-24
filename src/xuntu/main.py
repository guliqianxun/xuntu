"""Local paper reader and source-anchored token graph service."""

import hashlib
import ipaddress
import json
import logging
import mimetypes
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path, PurePath
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from xuntu.agent import PiAgentService, create_pi_agent_router
from xuntu.core import paper_records
from xuntu.core.ai_provider import record_key_origins
from xuntu.core.app_info import create_app_info_router
from xuntu.core.appearance_backgrounds import create_appearance_router
from xuntu.core.appearance_backgrounds import ensure_table as ensure_appearance_table
from xuntu.core.credentials import set_credentials_root
from xuntu.core.data_lock import application_locks
from xuntu.core.errors import DomainError
from xuntu.core.license import LicenseStore, create_license_router, load_pro_plugin
from xuntu.core.locale import create_locale_router, locale_middleware
from xuntu.core.paper_types import PaperRecord, PublicPaperRecord, paper_media_kind
from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.core.settings import RuntimeSettings, SettingsStore, create_settings_router
from xuntu.core.upgrade_backup import keep_library_before_upgrade
from xuntu.core.usage_stats import create_usage_router, route_feature
from xuntu.core.usage_stats import ensure_tables as ensure_usage_tables
from xuntu.core.usage_stats import record as record_usage
from xuntu.core.usage_stats import record_error as record_usage_error
from xuntu.data_migration import create_data_migration_router
from xuntu.knowledge.analytics import create_analytics_router
from xuntu.knowledge.critique_review import create_review_router
from xuntu.knowledge.critique_review import ensure_tables as ensure_review_tables
from xuntu.knowledge.free_notes import carry_free_notes
from xuntu.knowledge.multi_paper import create_comparison_router, ensure_comparison_schema
from xuntu.knowledge.recall import create_recall_router
from xuntu.knowledge.selection_lookup import create_lookup_router
from xuntu.knowledge.topic_spaces import create_topic_spaces_router
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library import paper_store
from xuntu.library.answers import Bootstrap, ListedPaper, PaperWithFields
from xuntu.library.custom_fields import paper_extras, schema_payload
from xuntu.library.custom_fields_routes import create_custom_fields_router
from xuntu.library.metadata_extractor import create_metadata_router, extract_local_identifiers
from xuntu.library.organization import (
    STARTUP_SYNC_DONE,
    create_organization_router,
    init_organization,
    link_zotero,
    organization,
    sync_zotero,
    wait_for_startup_sync,
)
from xuntu.library.paper_batch import create_paper_batch_router
from xuntu.library.paper_conversations import create_conversations_router
from xuntu.library.paper_conversations import ensure_tables as ensure_conversation_tables
from xuntu.library.paper_critique import create_critique_router
from xuntu.library.paper_critique import ensure_tables as ensure_critique_tables
from xuntu.library.paper_critique import verdicts as paper_verdicts
from xuntu.library.paper_hierarchy import create_paper_hierarchy_router
from xuntu.library.paper_store import (
    PaperImportError,
    PaperStore,
    PDFTooLarge,
    SourceIntegrityError,
)
from xuntu.library.rss.routes import create_rss_router
from xuntu.library.rss.schedule import RssScheduler
from xuntu.library.rss.store import ensure_rss_schema, feeds_summary
from xuntu.library.search_index import ensure_search_schema
from xuntu.library.web_import_jobs import WebImportJobs
from xuntu.library.zotero_import_enricher import enrich_imported_paper
from xuntu.library.zotero_library import ZoteroLibraryError, read_zotero, zotero_source_id
from xuntu.library.zotero_upload import create_zotero_upload_router
from xuntu.migration_sync import ensure_tables as ensure_sync_tables
from xuntu.parsing.document import normalize_structure
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.parse_jobs import ParseJobs, create_parse_router
from xuntu.parsing.token_graph import create_token_source_router
from xuntu.peer_sync import create_peer_sync_router
from xuntu.reader.figure_editor import create_figure_editor_router
from xuntu.reader.latex_macros import create_latex_macros_router, effective_macros
from xuntu.reader.latex_macros import ensure_table as ensure_latex_macros_table
from xuntu.reader.paper_reader import create_paper_reader_router
from xuntu.reader.reading_positions import create_reading_positions_router
from xuntu.reader.web_reader import create_web_reader_router

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = Path(os.getenv("XUNTU_LIBRARY", str(ROOT / "library"))).resolve()
DATA = Path(os.getenv("XUNTU_DATA", str(ROOT / "data"))).resolve()
set_credentials_root(lambda: DATA)
CATALOG: dict[str, dict] = {}
CATALOG_COLLECTIONS: list[dict] = []
LIBRARY_STATUS: dict = {}
LIBRARY_LOCK = threading.RLock()


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DATA / "xuntu.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    keep_library_before_upgrade(DATA / "xuntu.sqlite3")  # before any table is made
    with closing(connect()) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        # Which library this is (#50): a page keeps its document list per library.
        db.execute(
            "CREATE TABLE IF NOT EXISTS library_instance "
            "(id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL)"
        )
        db.execute("INSERT OR IGNORE INTO library_instance VALUES (1, ?)", (uuid.uuid4().hex,))
        init_organization(db)
        SettingsStore.initialize(db, initial_runtime_settings)
        ParseJobs.initialize(db)
        WorkbenchStore.initialize(db)
        PiAgentService.initialize(db)
        ensure_search_schema(db)
        ensure_comparison_schema(db)
        ensure_rss_schema(db)
        ensure_latex_macros_table(db)
        ensure_usage_tables(db)
        ensure_critique_tables(db)
        ensure_review_tables(db)
        ensure_conversation_tables(db)
        ensure_sync_tables(db)
        ensure_appearance_table(db)
        run_schema_migrations(db)
    record_key_origins(SETTINGS.read()["values"])
    WORKBENCH.bootstrap_legacy_storage()
    carry_notes()


def carry_notes() -> None:
    carry_free_notes(data_root=DATA, connect=connect, workbench=WORKBENCH)


def initial_runtime_settings() -> RuntimeSettings:
    database = os.getenv("XUNTU_ZOTERO_DB", "").strip()
    raw_vlm_provider = os.getenv("XUNTU_VLM_PROVIDER", "").strip()
    vlm_provider = (
        raw_vlm_provider
        if raw_vlm_provider in {"openai_compatible", "google", "deepseek", "xuntu_cloud"}
        else "openai_compatible"
    )
    raw_parser_mode = os.getenv("XUNTU_PARSER_MODE", "").strip()
    parser_mode = (
        raw_parser_mode
        if raw_parser_mode in {"local_vlm", "cloud_hybrid", "cloud_only"}
        else "local_vlm"
    )
    return RuntimeSettings(
        library_path=str(LIBRARY),
        zotero_database=str(Path(database).expanduser().resolve()) if database else "",
        parser_mode=cast(Any, parser_mode),
        cloud_parse_url=os.getenv("XUNTU_CLOUD_PARSE_URL", "").strip(),
        vlm_provider=cast(Any, vlm_provider),
        vlm_url=os.getenv("XUNTU_VLM_BASE_URL", "").strip(),
        vlm_model=os.getenv("XUNTU_VLM_MODEL", "").strip(),
        model_url=os.getenv("XUNTU_MODEL_BASE_URL", "").strip(),
        model_name=os.getenv("XUNTU_MODEL", "").strip(),
    )


def get_paper(ident: str) -> PaperRecord:
    with closing(connect()) as db:
        paper = paper_records.load(db, ident)
    if paper is None:
        raise HTTPException(404, "论文不存在")
    return paper


def public(paper: PaperRecord | dict[str, Any]) -> PublicPaperRecord:
    media_kind = paper_media_kind(paper)
    ident = str(paper["id"])
    readable = (
        (DATA / ident / "web_snapshot.json").is_file()
        if media_kind == "web"
        else (DATA / ident / "source.pdf").is_file()
    )
    cleaned: dict[str, Any] = {
        key: value for key, value in paper.items() if key not in ("path", "pdf_info")
    }
    cleaned["media_kind"] = media_kind
    # Never without a name: the list sorts and searches by it.
    cleaned["title"] = paper.get("title") or paper.get("filename") or ident
    cleaned["parent_paper_id"] = paper.get("parent_paper_id")
    cleaned["readable"] = readable
    cleaned["reader_url"] = f"/?paper={ident}"
    return cast(PublicPaperRecord, cleaned)


SETTINGS = SettingsStore(connect)
LICENSE = LicenseStore(data_root=lambda: DATA)
WORKBENCH = WorkbenchStore(connect=connect, data_root=lambda: DATA)
PARSER = ParseJobs(connect=connect, data_root=lambda: DATA, settings=SETTINGS, get_paper=get_paper)
WEB_IMPORTER = WebImportJobs(data_root=lambda: DATA, connect=connect, public=public)
RSS_SCHEDULER = RssScheduler(connect=connect, poll_check_seconds=15.0)
PI_AGENT = PiAgentService(
    connect=connect,
    data_root=lambda: DATA,
    settings=SETTINGS,
    get_paper=get_paper,
    public=public,
    web_importer=WEB_IMPORTER,
)


def settings_library_changed():
    global CATALOG, CATALOG_COLLECTIONS, LIBRARY_STATUS
    CATALOG, CATALOG_COLLECTIONS, LIBRARY_STATUS = {}, [], {}
    try:
        refresh_library_catalog()
    except (OSError, ZoteroLibraryError) as error:
        LIBRARY_STATUS = {"error": str(error)}
        return "设置已保存，但文献库刷新失败；请检查目录或数据库后重试"
    return None


def refresh_library_catalog() -> None:
    with LIBRARY_LOCK:
        _refresh_library_catalog()


def _configured_library_roots(values: dict) -> tuple[Path | None, Path | None, Path | None]:
    library_root = Path(values["library_path"]).resolve() if values["library_path"] else None
    explicit_db = values["zotero_database"]
    database = (
        Path(explicit_db).expanduser().resolve()
        if explicit_db
        else (library_root / "zotero.sqlite" if library_root else None)
    )
    storage_root = (database.parent / "storage").resolve() if explicit_db and database else None
    return library_root, database, storage_root


def _refresh_library_catalog() -> None:
    global CATALOG, CATALOG_COLLECTIONS, LIBRARY_STATUS
    found: dict[str, dict] = {}
    values = SETTINGS.read()["values"]
    library_root, database, storage_root = _configured_library_roots(values)
    if library_root is None or database is None:
        CATALOG, CATALOG_COLLECTIONS = {}, []
        LIBRARY_STATUS = {"mode": "directory", "error": None, "disabled": True}
        return
    explicit_db = values["zotero_database"]
    snapshot = None
    with closing(connect()) as db:
        known_source = db.execute(
            "SELECT 1 FROM collections WHERE source_id = ? LIMIT 1", (zotero_source_id(database),)
        ).fetchone()
    if explicit_db or database.exists() or known_source:
        try:
            snapshot = read_zotero(database, library_root)
        except ZoteroLibraryError as exc:
            LIBRARY_STATUS = {**LIBRARY_STATUS, "mode": "zotero", "error": str(exc)}
            raise

    def add_file(
        path: Path, metadata: dict | None = None, *, already_resolved: bool = False
    ) -> None:
        try:
            resolved = path if already_resolved else path.resolve()
            if resolved.is_relative_to(library_root):
                relative = resolved.relative_to(library_root).as_posix()
            elif storage_root is not None and resolved.is_relative_to(storage_root):
                relative = "storage/" + resolved.relative_to(storage_root).as_posix()
            else:
                return
            size = resolved.stat().st_size
        except (OSError, RuntimeError):
            return
        ident = hashlib.sha256(relative.encode()).hexdigest()[:20]
        title = re.sub(r"^.*? - (?:19|20)\d{2} - ", "", path.stem).strip()
        year = re.search(r"\b(?:19|20)\d{2}\b", path.stem)
        entry = found.setdefault(
            ident,
            {
                "id": ident,
                "title": title,
                "filename": path.name,
                "relative_path": relative,
                "year": year.group() if year else None,
                "bytes": size,
                "path": str(resolved),
                "collection_ids": [],
            },
        )
        if metadata is not None and snapshot is not None:
            entry.update(
                title=metadata["title"] or title,
                year=metadata["year"] or entry["year"],
                zotero_source_id=snapshot["source_id"],
            )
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
                "zotero_annotations",
                "zotero_notes",
            ):
                if metadata.get(field) and not entry.get(field):
                    entry[field] = metadata[field]
            entry.setdefault("zotero_attachment_ids", []).append(metadata["attachment_id"])
            entry["collection_ids"] = sorted(
                set(entry["collection_ids"]) | set(metadata["collection_ids"])
            )

    if snapshot is not None:
        for attachment in snapshot["attachments"]:
            if attachment["path"]:
                add_file(Path(attachment["path"]), attachment, already_resolved=True)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            sync_zotero(db, snapshot)
    else:
        for folder, _, files in os.walk(library_root, followlinks=False):
            for filename in files:
                if filename.lower().endswith(".pdf"):
                    add_file(Path(folder) / filename)
    CATALOG = found
    CATALOG_COLLECTIONS = (
        [{**row, "source": "zotero"} for row in snapshot["collections"]] if snapshot else []
    )
    LIBRARY_STATUS = {
        "mode": "zotero" if snapshot else "directory",
        "error": None,
        "skipped": snapshot["skipped"] if snapshot else 0,
        "refreshed_at": time.time(),
    }


def evidence_sources(ident: str) -> list[dict]:
    """Keep existing note anchors resolvable after removing the old extraction UI."""
    paper = get_paper(ident)
    if paper.get("state") != "ready":
        return []
    if paper.get("parser_provider") in CANONICAL_PROVIDERS:
        try:
            parsed = load_verified_parse(DATA, paper)
            verified: dict[str, dict] = {}
            for source in [*parsed.blocks, *parsed.sources]:
                if source["id"] in verified and verified[source["id"]] != source:
                    raise ValueError("同一来源 ID 的内容不一致，请先核对原文")
                verified[source["id"]] = source
            return list(verified.values())
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
    directory = DATA / ident
    collected: dict[str, dict] = {}
    document = directory / "document.json"
    if document.is_file():
        for source in json.loads(document.read_text(encoding="utf-8")):
            collected[source["id"]] = source
    for path in sorted(directory.glob("structure-*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        for source in normalize_structure(payload, paper["pdf_info"], paper["sha256"]):
            previous = collected.get(source["id"])
            if previous is not None and previous != source:
                raise HTTPException(409, "同一来源 ID 的内容不一致，请先核对原文")
            collected[source["id"]] = source
    return list(collected.values())


@contextmanager
def paper_import_errors():
    try:
        yield
    except PDFTooLarge as error:
        raise HTTPException(413, str(error)) from error
    except SourceIntegrityError as error:
        raise HTTPException(409, str(error)) from error
    except PaperImportError as error:
        raise HTTPException(422, str(error)) from error
    except OSError as error:
        raise HTTPException(503, "无法读取或保存 PDF，请检查本地文件与存储空间") from error


def _start_library_scan() -> threading.Thread:
    """Scan the library off the startup path; `/api/library` waits on the lock until it is done."""
    holding = threading.Event()

    def run() -> None:
        global LIBRARY_STATUS
        try:
            with LIBRARY_LOCK:
                STARTUP_SYNC_DONE.clear()  # In the thread: if it never runs, nothing waits forever.
                holding.set()
                try:
                    _refresh_library_catalog()
                except ZoteroLibraryError:
                    pass  # Imported PDFs and the last successful organization remain readable.
                except Exception as error:
                    logging.getLogger(__name__).exception("library scan failed")
                    LIBRARY_STATUS = {"error": str(error)}
        finally:
            STARTUP_SYNC_DONE.set()

    thread = threading.Thread(target=run, name="xuntu-library-scan", daemon=True)
    thread.start()
    holding.wait()  # Hold the lock before serving, so no request sees a half-built catalog.
    return thread


@asynccontextmanager
async def lifespan(_: FastAPI):
    with application_locks(DATA):
        init_db()
        scan = _start_library_scan()
        try:
            WEB_IMPORTER.start()
            PARSER.start()
            if os.getenv("XUNTU_DISABLE_RSS_SCHEDULER") != "1":
                RSS_SCHEDULER.start()
            try:
                yield
            finally:
                RSS_SCHEDULER.close()
                WEB_IMPORTER.close()
                PARSER.close()
        finally:
            scan.join()  # It may be writing the Zotero sync: finish before releasing the data lock.


app = FastAPI(title="xuntu", version="0.2.0b6", lifespan=lifespan)


@app.exception_handler(DomainError)
async def domain_error(_request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse({"detail": str(exc), **exc.more}, status_code=exc.status)


def _allowed_hosts() -> set[str]:
    allowed = {"127.0.0.1", "localhost", "::1"}
    if (
        "PYTEST_CURRENT_TEST" in os.environ
        or "pytest" in sys.modules
        or os.getenv("XUNTU_ALLOW_TEST_HOSTS") == "1"
    ):
        allowed.update({"testserver", "test"})
    bind_host = os.getenv("XUNTU_BIND_HOST", "").strip().strip("[]").lower()
    if bind_host and bind_host not in {"0.0.0.0", "::"}:
        allowed.add(bind_host)
    for raw in os.getenv("XUNTU_ALLOWED_HOSTS", "").split(","):
        entry = raw.strip().strip("[]").lower()
        if entry:
            allowed.add(entry)
    return allowed


def _trusted_host(host_header: str) -> bool:
    allowed = _allowed_hosts()
    if "*" in allowed:
        return True
    value = host_header.strip()
    if not value or any(c in value or ord(c) < 32 for c in ("/", "?", "#", "@", "\\", " ")):
        return False
    try:
        parsed = urlsplit(f"//{value}")
        _ = parsed.port
    except ValueError:
        return False
    return bool(parsed.hostname and parsed.hostname.lower() in allowed)


app.middleware("http")(locale_middleware)


@app.middleware("http")
async def local_write_boundary(request: Request, call_next):
    if not _trusted_host(request.headers.get("host", "")):
        return JSONResponse({"detail": "不受信任的 Host 请求头"}, status_code=400)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
            return JSONResponse({"detail": "跨站写入被拒绝"}, status_code=403)
    return await call_next(request)


def _record_usage(feature: str) -> None:
    try:
        # Short timeout: the response waits on this, and a lost counter beats a stalled write.
        with closing(sqlite3.connect(DATA / "xuntu.sqlite3", timeout=1)) as db, db:
            record_usage(db, [(feature, time.time())])
    except sqlite3.Error:
        logging.getLogger(__name__).warning("usage statistics not recorded", exc_info=True)


def _record_usage_error(feature: str, status_code: int) -> None:
    try:
        with closing(sqlite3.connect(DATA / "xuntu.sqlite3", timeout=1)) as db, db:
            record_usage_error(db, feature, status_code, time.time())
    except sqlite3.Error:
        logging.getLogger(__name__).warning("usage error statistics not recorded", exc_info=True)


@app.middleware("http")
async def count_feature_use(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception:
        route = request.scope.get("route")
        feature = route_feature(request.method, getattr(route, "path", None))
        if feature:
            await run_in_threadpool(_record_usage_error, feature, 500)
        raise
    route = request.scope.get("route")
    feature = route_feature(request.method, getattr(route, "path", None))
    if feature:
        if response.status_code < 400:
            await run_in_threadpool(_record_usage, feature)
        else:
            await run_in_threadpool(_record_usage_error, feature, response.status_code)
    return response


@app.get("/api/health")
def health():
    with closing(connect()) as db:
        count = db.execute("SELECT count(*) FROM papers").fetchone()[0]
    return {"status": "ok", "library_count": len(CATALOG), "paper_count": count}


@app.get("/api/library")
def library(
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
    collection_id: str | None = Query(None, max_length=200),
):
    needle = q.casefold().strip()
    with LIBRARY_LOCK:
        selected = {collection_id} if collection_id else set()
        if collection_id and collection_id not in {row["id"] for row in CATALOG_COLLECTIONS}:
            raise HTTPException(404, "分类不存在，请刷新文献库")
        while selected:
            descendants = {row["id"] for row in CATALOG_COLLECTIONS if row["parent_id"] in selected}
            if descendants <= selected:
                break
            selected.update(descendants)
        matches = [
            item
            for item in CATALOG.values()
            if needle in f"{item['title']} {item['filename']} {item['relative_path']}".casefold()
            and (not selected or selected.intersection(item["collection_ids"]))
        ]
        matches.sort(
            key=lambda item: (
                item["title"].casefold(),
                item["relative_path"].casefold(),
                item["id"],
            )
        )
        return {
            "total": len(matches),
            "items": [
                {
                    key: value
                    for key, value in item.items()
                    if key not in ("path", "zotero_annotations", "zotero_notes")
                }
                for item in matches[offset : offset + limit]
            ],
            "collections": CATALOG_COLLECTIONS,
            "status": LIBRARY_STATUS,
        }


@app.post("/api/library/refresh")
def refresh_library():
    with LIBRARY_LOCK:
        try:
            refresh_library_catalog()
        except ZoteroLibraryError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"count": len(CATALOG), "status": LIBRARY_STATUS}


class ImportPaper(BaseModel):
    library_id: str = Field(min_length=20, max_length=20)
    parse: bool = False


@app.post("/api/papers", status_code=202)
def import_paper(body: ImportPaper):
    with LIBRARY_LOCK:
        return _import_paper(body)


def _import_paper(body: ImportPaper):
    if body.parse:
        raise HTTPException(422, "请先导入 PDF，再通过论文的解析入口提交任务")
    entry = CATALOG.get(body.library_id)
    if entry is None:
        raise HTTPException(404, "未找到本地论文，请刷新论文库")
    path = Path(entry["path"]).resolve()
    library_root, _, storage_root = _configured_library_roots(SETTINGS.read()["values"])
    allowed_roots = [root for root in (library_root, storage_root) if root is not None]
    if (
        not allowed_roots
        or not any(path.is_relative_to(root) for root in allowed_roots)
        or not path.is_file()
    ):
        raise HTTPException(400, "论文文件不可访问")
    store = PaperStore(DATA, connect)
    metadata = {key: entry[key] for key in ("title", "filename", "relative_path", "year")}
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
            metadata[field] = entry[field]
    metadata.update(library_id=entry["id"], import_source="library")
    with paper_import_errors(), store.temporary_snapshot() as snapshot:
        paper_store.copy_pdf_snapshot(path, snapshot)
        imported = store.import_snapshot(snapshot, metadata)
    with closing(connect()) as db, db:
        link_zotero(db, imported["id"], entry)
    imported = enrich_imported_paper(
        data_root=DATA,
        connect=connect,
        get_paper=get_paper,
        paper=imported,
        entry=entry,
    )
    return public(imported)


@app.post("/api/papers/upload", status_code=202)
async def upload_paper(
    request: Request,
    filename: str = Query("paper.pdf", min_length=1, max_length=255),
    parse: bool = Query(False),
):
    if parse:
        raise HTTPException(422, "请先导入 PDF，再通过论文的解析入口提交任务")
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/pdf"
    ):
        raise HTTPException(415, "请以 application/pdf 上传原始 PDF 内容")
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError as error:
            raise HTTPException(400, "Content-Length 无效") from error
        if length < 0:
            raise HTTPException(400, "Content-Length 无效")
        if length > paper_store.MAX_PDF_BYTES:
            raise HTTPException(413, "PDF 超过 80 MB 限制")
    store = PaperStore(DATA, connect)
    with paper_import_errors(), store.temporary_snapshot() as snapshot:
        name = paper_store.upload_filename(filename)
        await paper_store.write_pdf_upload(snapshot, request.stream())

        def _import_uploaded():
            local_meta = extract_local_identifiers(snapshot)
            meta = {
                "title": local_meta.get("title") or Path(name).stem,
                "filename": name,
                "year": local_meta.get("year"),
                "import_source": "upload",
            }
            for field in ("authors", "author", "doi", "arxiv_id", "citation_key"):
                if local_meta.get(field):
                    meta[field] = local_meta[field]
            return store.import_snapshot(snapshot, meta)

        imported = await run_in_threadpool(_import_uploaded)
    return public(imported)


def with_fields(db: sqlite3.Connection, rows: list[PaperRecord]) -> list[PaperWithFields]:
    """Each paper public, with its projected custom fields, `tags` from the system field (for
    older clients) and its venue group (`venue_key`, `venue_label`: aliases folded together)."""
    extras = paper_extras(db, rows)
    return [{**public(paper), **extras[str(paper["id"])]} for paper in rows]


def listed_papers(db: sqlite3.Connection) -> list[ListedPaper]:
    """The library list, newest first: each paper public, with its fields and verdict."""
    rows = list(paper_records.load_all(db, page_sizes=False).values())
    critiques = paper_verdicts(db)
    listed: list[ListedPaper] = [
        {**paper, "critique": critiques.get(str(paper["id"]))} for paper in with_fields(db, rows)
    ]
    return sorted(listed, key=lambda paper: paper.get("created_at") or 0, reverse=True)


def library_instance(db: sqlite3.Connection) -> str:
    """This library's random id ('' if it has none: then no page shows a kept list)."""
    row = db.execute("SELECT value FROM library_instance WHERE id = 1").fetchone()
    return row[0] if row else ""


@app.get("/api/papers", response_model=list[ListedPaper])
def list_papers() -> JSONResponse:
    with closing(connect()) as db:
        # Already JSON: rendered once by json.dumps, not walked again by jsonable_encoder.
        return JSONResponse(listed_papers(db))


# It returns the organization version, which the startup Zotero sync may still bump (#48).
@app.get("/api/bootstrap", response_model=Bootstrap, dependencies=[Depends(wait_for_startup_sync)])
def bootstrap() -> JSONResponse:
    """The library home's first state in one read on one connection (#50). Each part is what its
    own endpoint returns; those stay, for refreshing one part. Macros are the global ones only:
    a paper's own come with that paper."""
    with closing(connect()) as db, db:
        # One read snapshot, and only reads (init_db made every table): a writer holding the
        # lock (an import, a feed refresh) never holds up the first screen.
        db.execute("BEGIN")
        body = {
            "instance_id": library_instance(db),
            "papers": listed_papers(db),
            "organization": organization(db),
            "custom_fields": schema_payload(db),
            "rss_summary": feeds_summary(db),
            "latex_macros": effective_macros(db, ""),
        }
    return JSONResponse(body)


class MigrateReadingGuideItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paper_id: str = Field(min_length=1, max_length=100)
    guide: dict


class MigrateReadingGuidesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[MigrateReadingGuideItem] = Field(max_length=200)


@app.post("/api/reading-guides/migrate")
def migrate_reading_guides(body: MigrateReadingGuidesBody):
    return WORKBENCH.migrate_reading_guides(
        [{"paper_id": item.paper_id, "guide": item.guide} for item in body.items]
    )


@app.get("/api/papers/{ident}", response_model=PaperWithFields)
def paper(ident: str) -> JSONResponse:
    record = get_paper(ident)
    with closing(connect()) as db:
        return JSONResponse(with_fields(db, [record])[0])


app.include_router(
    create_app_info_router(
        data_root=lambda: DATA, library_root=lambda: LIBRARY, version=app.version, settings=SETTINGS
    )
)
app.include_router(create_license_router(LICENSE))
app.include_router(create_locale_router())
app.include_router(create_appearance_router(connect=connect, data_root=lambda: DATA))
app.include_router(
    create_settings_router(
        store=SETTINGS,
        data_root=lambda: DATA,
        library_lock=LIBRARY_LOCK,
        on_library_changed=settings_library_changed,
    )
)
app.include_router(
    create_data_migration_router(
        data_root=lambda: DATA,
        connect=connect,
        settings=SETTINGS,
        public=public,
        app_version=app.version,
        on_imported=carry_notes,
    )
)
app.include_router(
    create_peer_sync_router(
        data_root=lambda: DATA,
        connect=connect,
        settings=SETTINGS,
        app_version=app.version,
        on_imported=carry_notes,
    ),
    # Peers and the agent read Zotero collections the startup scan may still be syncing.
    dependencies=[Depends(wait_for_startup_sync)],
)
app.include_router(
    create_parse_router(jobs=PARSER, get_paper=get_paper, public=public, data_root=lambda: DATA)
)
app.include_router(
    create_metadata_router(
        data_root=lambda: DATA,
        connect=connect,
        get_paper=get_paper,
        public=public,
        settings=SETTINGS,
    )
)
app.include_router(create_organization_router(connect))
app.include_router(create_topic_spaces_router(connect))
app.include_router(
    create_paper_hierarchy_router(
        data_root=lambda: DATA,
        connect=connect,
        get_paper=get_paper,
        public=public,
        cancel_parse=PARSER.cancel,
    )
)
app.include_router(
    create_zotero_upload_router(
        data_root=lambda: DATA, connect=connect, get_paper=get_paper, public=public
    )
)
app.include_router(
    create_paper_reader_router(
        data_root=lambda: DATA,
        get_paper=get_paper,
        evidence_sources=evidence_sources,
        workbench=WORKBENCH,
        settings=SETTINGS,
    )
)
app.include_router(
    create_web_reader_router(
        data_root=lambda: DATA,
        connect=connect,
        get_paper=get_paper,
        public=public,
        jobs=WEB_IMPORTER,
        settings=SETTINGS,
    )
)
app.include_router(create_token_source_router(data_root=lambda: DATA, get_paper=get_paper))
app.include_router(
    create_figure_editor_router(
        data_root=lambda: DATA,
        connect=connect,
        get_paper=get_paper,
        settings=SETTINGS,
    )
)
app.include_router(create_latex_macros_router(connect=connect, get_paper=get_paper))
app.include_router(create_reading_positions_router(connect=connect, get_paper=get_paper))
app.include_router(create_usage_router(connect, app_version=app.version))
app.include_router(create_critique_router(connect=connect, get_paper=get_paper))
app.include_router(create_custom_fields_router(connect=connect, get_paper=get_paper))
app.include_router(create_conversations_router(connect=connect, get_paper=get_paper))
app.include_router(
    create_review_router(
        data_root=lambda: DATA, connect=connect, get_paper=get_paper, settings=SETTINGS
    )
)
app.include_router(
    create_lookup_router(data_root=lambda: DATA, connect=connect, get_paper=get_paper)
)
app.include_router(create_pi_agent_router(PI_AGENT), dependencies=[Depends(wait_for_startup_sync)])
app.include_router(
    create_comparison_router(data_root=lambda: DATA, connect=connect, settings=SETTINGS)
)
app.include_router(create_analytics_router(data_root=lambda: DATA, connect=connect))
app.include_router(create_recall_router(connect=connect))
app.include_router(
    create_paper_batch_router(
        data_root=lambda: DATA,
        connect=connect,
        get_paper=get_paper,
        cancel_parse=PARSER.cancel,
    )
)
app.include_router(
    create_rss_router(
        data_root=lambda: DATA,
        connect=connect,
        public=public,
        web_importer=WEB_IMPORTER,
        scheduler=RSS_SCHEDULER,
    )
)
# What the Pro add-on may reach in the host; it reads this in its `register(app, store)`.
app.state.xuntu_host = SimpleNamespace(
    connect=connect, data_root=lambda: DATA, public=public, agent_registry=PI_AGENT.registry
)
load_pro_plugin(
    app, LICENSE
)  # Before the catch-all static mount below, or its routes are shadowed.


def page_instance() -> str:
    """The id a page names; '' when the database cannot say, so the page still opens."""
    try:
        with closing(connect()) as db:
            return library_instance(db)
    except sqlite3.Error:
        return ""


class NoCacheStaticFiles(StaticFiles):
    """Only Vite's content-hashed `assets/` may be cached as-is. Other stable URLs (theme-boot.js,
    favicon) revalidate, so an upgrade shows at once (#32).

    A page names the library behind it in its head (#50), before any script runs: the client
    shows the document list it kept only to the same library. In the page, not a cookie, since a
    cookie is shared by every port on a host; so a page is never stored or revalidated (304)."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if PurePath(path).parts[:1] != ("assets",) and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-cache"
        return response

    def file_response(self, full_path, stat_result, scope, status_code=200):
        if not str(full_path).endswith(".html"):
            return super().file_response(full_path, stat_result, scope, status_code)
        meta = f'<meta name="xuntu-instance" content="{page_instance()}">'
        page = Path(full_path).read_text(encoding="utf-8").replace("<head>", "<head>" + meta, 1)
        return HTMLResponse(page, status_code, headers={"Cache-Control": "no-store"})


class RemoteGZip(GZipMiddleware):
    """Compresses for other machines only: over loopback, gzip costs CPU and saves no time."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            loopback = ipaddress.ip_address((scope.get("client") or ("",))[0]).is_loopback
        except ValueError:  # no client, or a name (a test client): treat it as remote
            loopback = False
        await (self.app if loopback else super().__call__)(scope, receive, send)


def static_web(dist: Path) -> ASGIApp:
    """The built client. JS/worker/CSS are gzipped for LAN clients; API responses, especially PDF
    byte ranges and their strong validators, stay outside."""
    return RemoteGZip(
        NoCacheStaticFiles(directory=dist, html=True), minimum_size=1024, compresslevel=5
    )


mimetypes.add_type("text/javascript", ".mjs")
dist = Path(os.getenv("XUNTU_WEB_DIST", str(ROOT / "apps/web/dist")))
if dist.is_dir():
    app.mount("/", static_web(dist), name="web")
