"""Syncing one category with another Xuntu over HTTP: metadata and PDFs as separate channels.

The side being synced from answers three requests, each its own endpoint:

- manifest: per paper, whether it holds the PDF and a digest of everything else about it;
- records: those papers' rows and per-paper files, as a metadata bundle without PDFs;
- file: one PDF, with Range, so a cut transfer picks up where it stopped.

The puller compares the two manifests, fetches the records of the papers whose digests differ and
merges them with `import_archive` (the same rules as a carried bundle, conflicts and all), then the
missing PDFs one at a time. A PDF lands only if it hashes to its record's sha256.

Only the peers in `XUNTU_SYNC_PEERS` are called, without following redirects, and the peer
endpoints answer only to the `XUNTU_SYNC_TOKEN` both sides share. The token never goes to the page;
settings and API keys never travel.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pypdf.errors import PdfReadError
from starlette.background import BackgroundTask

from xuntu.core.settings import SettingsStore
from xuntu.library.paper_store import MAX_PDF_BYTES, SourceIntegrityError, source_pdf_path
from xuntu.migration.bundle import build_export_archive, import_archive
from xuntu.migration.common import (
    MAX_IMPORT_ARCHIVE_BYTES,
    PAPER_ID_RE,
    SHA256_RE,
    MigrationError,
    safe_regular_file,
    sha256_file,
    unlink_quietly,
)
from xuntu.migration.paper_files import (
    backup_sqlite_bytes,
    iter_lightweight_paper_files,
    knowledge_graph_state,
)
from xuntu.migration.registry import collect_tables
from xuntu.migration_sync import select_papers
from xuntu.parsing.document import inspect_pdf

TOKEN_HEADER = "X-Xuntu-Sync-Token"
#: Tests route the peer to the other installation here; None is the real network.
TRANSPORT: httpx2.BaseTransport | None = None
PDF_ID_RE = re.compile(r"^[0-9a-f]{24}$")
# ponytail: one pull at a time on this machine, whatever the peer or category; part files and
# merges never race. Per-peer locks if several peers ever need to sync at once.
_PULLING = threading.Lock()
#: Row fields that say when or how often this machine did something, not what the content is:
#: `version` counts saves here (for base_version checks); the same PDF imported on both sides
#: gets each side's own `created_at` / `captured_at`, which a merge keeps as they are.
PER_MACHINE = frozenset({"version", "created_at", "captured_at"})


class SyncError(Exception):
    """The peer could not be synced with; the local library is as it was."""


def _token() -> str:
    return os.getenv("XUNTU_SYNC_TOKEN", "").strip()


def peers() -> list[str]:
    found = []
    for raw in os.getenv("XUNTU_SYNC_PEERS", "").split(","):
        url = raw.strip().rstrip("/")
        if url.startswith(("http://", "https://")):
            found.append(url)
    return found


def _require_token(x_xuntu_sync_token: str = Header(default="")) -> None:
    expected = _token()
    if not expected or not hmac.compare_digest(x_xuntu_sync_token.encode(), expected.encode()):
        raise HTTPException(401, "同步口令不对")


def _allowed_peer(url: str) -> str:
    peer = url.strip().rstrip("/")
    if peer not in peers():
        raise HTTPException(403, "这台机器不在同步名单里（XUNTU_SYNC_PEERS）")
    if not _token():
        raise HTTPException(400, "本机没有设置同步口令（XUNTU_SYNC_TOKEN）")
    return peer


# --- What one side holds --------------------------------------------------------------------


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _rows_by_paper(tables: dict[str, Any], paper_ids: set[str]) -> dict[str, list[Any]]:
    """Every row that belongs to one paper, under that paper; global rows are left out."""
    snapshots = {row["id"]: row["material_id"] for row in tables.get("material_snapshots", [])}
    owned: dict[str, list[Any]] = {pid: [] for pid in paper_ids}
    for name, rows in tables.items():
        for row in rows:
            if name in ("papers", "materials"):
                owner = row.get("id")
            elif "material_id" in row:
                owner = row["material_id"]
            elif "paper_id" in row:
                owner = row["paper_id"]
            elif "snapshot_id" in row:
                owner = snapshots.get(row["snapshot_id"])
            else:
                continue
            if owner in owned:
                local = {k: v for k, v in row.items() if k not in PER_MACHINE}
                owned[owner].append([name, local])
    for rows in owned.values():
        rows.sort(key=_canonical)
    return owned


def _annotations_state(raw: bytes) -> Any:
    """The highlights in a `pdf_annotations.json`, in an order both sides agree on."""
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return hashlib.sha256(raw).hexdigest()
    if not isinstance(document, dict):
        return None
    return {
        "annotations": sorted(document.get("annotations") or [], key=_canonical),
        "entities": sorted(document.get("entities") or [], key=_canonical),
    }


def _files_state(paper_dir: Path, paper_id: str) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for path, rel, kind in iter_lightweight_paper_files(
        paper_dir, paper_id, include_parse_artifacts=True
    ):
        if kind == "annotations":
            state[rel] = _annotations_state(path.read_bytes())
        elif kind == "legacy_knowledge":
            state[rel] = knowledge_graph_state(backup_sqlite_bytes(path))[1]
        else:
            state[rel] = sha256_file(path)
    return state


def manifest(db: sqlite3.Connection, root: Path, collection_id: str) -> list[dict[str, Any]]:
    paper_ids = select_papers(db, {collection_id}, unfiled=False)
    if not paper_ids:
        return []
    tables = collect_tables(
        db, include_agent=False, paper_ids=paper_ids, collection_ids={collection_id}
    )
    owned = _rows_by_paper(tables, paper_ids)
    entries = []
    for row in tables["papers"]:
        pid, paper = row["id"], row["payload"]
        content = {"rows": owned[pid], "files": _files_state(root / pid, pid)}
        entries.append(
            {
                "paper_id": pid,
                "has_pdf": paper.get("media_kind", "pdf") != "web"
                and safe_regular_file(root / pid / "source.pdf"),
                "sha256": paper.get("sha256") or "",
                "records_digest": hashlib.sha256(_canonical(content)).hexdigest(),
                "updated_at": paper.get("updated_at"),
            }
        )
    return sorted(entries, key=lambda entry: entry["paper_id"])


# --- Pulling from a peer --------------------------------------------------------------------


def _client(peer: str) -> httpx2.Client:
    return httpx2.Client(
        base_url=peer,
        headers={TOKEN_HEADER: _token()},
        follow_redirects=False,
        trust_env=False,
        timeout=httpx2.Timeout(120.0, connect=10.0),
        transport=TRANSPORT,
    )


def _check(response: httpx2.Response) -> None:
    if response.is_redirect:
        raise SyncError("对方返回了重定向，已拒绝")
    if response.status_code == 401:
        raise SyncError("对方不认这个同步口令")
    if response.status_code not in (200, 206):
        raise SyncError(f"对方返回 {response.status_code}")


def _get_list(client: httpx2.Client, path: str, key: str, **params: str) -> list[dict[str, Any]]:
    try:
        response = client.get(path, params=params)
    except httpx2.HTTPError as error:
        raise SyncError(f"连不上对方：{error}") from error
    _check(response)
    try:
        body = response.json()
    except ValueError as error:
        raise SyncError("对方的回答看不懂") from error
    if not isinstance(body, dict) or not isinstance(body.get(key), list):
        raise SyncError("对方的回答看不懂")
    return [item for item in body[key] if isinstance(item, dict)]


def peer_collections(peer: str) -> list[dict[str, Any]]:
    with _client(peer) as client:
        return _get_list(client, "/api/sync/collections", "collections")


def _fetch_pdf(client: httpx2.Client, root: Path, paper_id: str, sha256: str) -> int:
    """Lands one PDF as `source.pdf`, or raises; a cut transfer leaves its part to resume from.

    The file must hash to `sha256`, and a content-derived id must be that hash's prefix.
    """
    if not SHA256_RE.fullmatch(sha256):
        raise SyncError("对方没有给出这份 PDF 的内容指纹")
    try:
        dest = source_pdf_path(root, paper_id)
    except SourceIntegrityError as error:
        raise SyncError(str(error)) from error
    if dest.exists() or dest.is_symlink():
        raise SyncError("本地已有一份原文，未覆盖")
    part = root / f".sync-{paper_id}.part"
    if part.is_symlink():
        part.unlink()
    have = part.stat().st_size if safe_regular_file(part) else 0
    moved = 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    with client.stream("GET", f"/api/sync/files/{paper_id}", headers=headers) as response:
        if response.status_code == 416:
            unlink_quietly(part)
            raise SyncError("续传位置不对，下次重新下载")
        _check(response)
        if response.status_code == 200:
            have = 0
        with part.open("ab" if have else "wb") as out:
            for chunk in response.iter_bytes():
                have += len(chunk)
                moved += len(chunk)
                if have > MAX_PDF_BYTES:
                    out.close()
                    unlink_quietly(part)
                    raise SyncError("PDF 超过大小限制")
                out.write(chunk)
    try:
        digest = sha256_file(part)
        named = not PDF_ID_RE.fullmatch(paper_id) or digest[:24] == paper_id
        if not named or digest != sha256:
            raise SyncError("PDF 与它的编号对不上，已丢弃")
        inspect_pdf(part)
    except (SyncError, ValueError, PdfReadError) as error:
        unlink_quietly(part)
        raise SyncError(str(error)) from error
    if dest.exists() or dest.is_symlink():
        unlink_quietly(part)
        raise SyncError("本地已有一份原文，未覆盖")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part.replace(dest)
    return moved


def _reattach(connect: Callable[[], sqlite3.Connection], paper_ids: list[str]) -> None:
    """Papers that were here without their PDF have it now."""
    with closing(connect()) as db, db:
        for pid in paper_ids:
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (pid,)).fetchone()
            paper = json.loads(row["payload"]) if row else {}
            if paper.pop("pdf_detached", None) is not None:
                db.execute(
                    "UPDATE papers SET payload = ? WHERE id = ?",
                    (json.dumps(paper, ensure_ascii=False), pid),
                )


def _fetch_records(
    client: httpx2.Client, root: Path, collection_id: str, paper_ids: list[str]
) -> tuple[Path, int]:
    handle = tempfile.NamedTemporaryFile(
        dir=root, prefix=".sync-records-", suffix=".zip", delete=False
    )
    path = Path(handle.name)
    handle.close()
    total = 0
    try:
        body = {"collection_id": collection_id, "paper_ids": paper_ids}
        with client.stream("POST", "/api/sync/records", json=body) as response:
            _check(response)
            with path.open("wb") as out:
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > MAX_IMPORT_ARCHIVE_BYTES:
                        raise SyncError("对方的记录超过 2 GB")
                    out.write(chunk)
        return path, total
    except BaseException:
        unlink_quietly(path)
        raise


def pull(
    *,
    peer: str,
    collection_id: str,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
) -> dict[str, Any]:
    started = time.monotonic()
    root = data_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    fetched: list[str] = []
    failed: list[str] = []
    moved = 0
    conflicts = 0
    # What the record merge did to the custom fields; see import_archive.
    fields: dict[str, Any] = {"custom_fields_updated": 0, "rule_conflicts": [], "rules_version": 0}
    with _client(peer) as client:
        theirs = {
            str(entry["paper_id"]): entry
            for entry in _get_list(
                client, "/api/sync/manifest", "papers", collection_id=collection_id
            )
            if PAPER_ID_RE.fullmatch(str(entry.get("paper_id")))
        }
        with closing(connect()) as db:
            ours = {entry["paper_id"]: entry for entry in manifest(db, root, collection_id)}

        # Records first: if they cannot be had, nothing here has changed. A paper they bring
        # without its PDF is marked missing until the file below arrives.
        stale = sorted(
            pid
            for pid, entry in theirs.items()
            if ours.get(pid, {}).get("records_digest") != entry.get("records_digest")
        )
        if stale:
            try:
                archive, size = _fetch_records(client, root, collection_id, stale)
            except httpx2.HTTPError as error:
                raise SyncError(f"连不上对方：{error}") from error
            try:
                result = import_archive(
                    archive_path=archive,
                    data_root=root,
                    connect=connect,
                    settings=settings,
                    include_agent=True,
                    include_settings=False,
                )
            finally:
                unlink_quietly(archive)
            moved += size
            conflicts = int(result["conflict_count"])
            fields = {key: result[key] for key in fields}
            warnings.extend(result["warnings"])

        with closing(connect()) as db:
            local_sha = {
                row["id"]: str(json.loads(row["payload"]).get("sha256") or "")
                for row in db.execute("SELECT id, payload FROM papers")
                if row["id"] in theirs
            }
        for pid in sorted(theirs):
            if safe_regular_file(root / pid / "source.pdf"):
                unlink_quietly(root / f".sync-{pid}.part")  # it came some other way meanwhile
                continue
            if not theirs[pid].get("has_pdf"):
                continue
            sha256 = str(theirs[pid].get("sha256") or "")
            if local_sha.get(pid) != sha256:
                # A DOI record here still waiting for its PDF, or a different file under one id:
                # binding that is 补齐 PDF's job, not a sync's.
                warnings.append(f"{pid}：本地这篇的内容指纹与对方不同，没有下载 PDF")
                continue
            try:
                moved += _fetch_pdf(client, root, pid, sha256)
                fetched.append(pid)
            except (SyncError, httpx2.HTTPError, OSError) as error:
                failed.append(pid)
                warnings.append(f"PDF {pid} 没拉下来：{error}")
        if fetched:
            _reattach(connect, fetched)
    return {
        "records_merged": len(stale),
        "files_fetched": len(fetched),
        "files_failed": failed,
        "bytes": moved,
        "conflict_count": conflicts,
        **fields,
        "seconds": round(time.monotonic() - started, 3),
        "warnings": warnings,
    }


# --- Endpoints ------------------------------------------------------------------------------


class RecordsBody(BaseModel):
    collection_id: str = Field(min_length=1, max_length=200)
    paper_ids: list[str] = Field(min_length=1, max_length=20_000)


class PullBody(BaseModel):
    peer: str = Field(min_length=1, max_length=2048)
    collection_id: str = Field(min_length=1, max_length=200)


def create_peer_sync_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
    app_version: str,
    on_imported: Callable[[], None],
) -> APIRouter:
    router = APIRouter(prefix="/api/sync")
    peer_only = [Depends(_require_token)]

    @router.get("/manifest", dependencies=peer_only)
    def get_manifest(collection_id: str = Query(min_length=1, max_length=200)):
        with closing(connect()) as db:
            return {"papers": manifest(db, data_root().resolve(), collection_id)}

    @router.get("/collections", dependencies=peer_only)
    def get_collections():
        with closing(connect()) as db:
            rows = db.execute("SELECT id, name, parent_id FROM collections ORDER BY name, id")
            return {"collections": [dict(row) for row in rows]}

    @router.post("/records", dependencies=peer_only)
    def get_records(body: RecordsBody):
        try:
            path, _, _ = build_export_archive(
                data_root=data_root(),
                connect=connect,
                settings=settings,
                app_version=app_version,
                scope="full",
                include_settings=False,
                collection_ids={body.collection_id},
                only_paper_ids=set(body.paper_ids),
                with_pdfs=False,
            )
        except MigrationError as error:
            raise HTTPException(error.status_code, str(error)) from error
        return FileResponse(
            path,
            media_type="application/zip",
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(unlink_quietly, path),
        )

    @router.get("/files/{paper_id}", dependencies=peer_only)
    def get_file(paper_id: str):
        try:
            path = (
                source_pdf_path(data_root(), paper_id) if PAPER_ID_RE.fullmatch(paper_id) else None
            )
        except SourceIntegrityError:
            path = None
        if path is None or not safe_regular_file(path, max_bytes=MAX_PDF_BYTES):
            raise HTTPException(404, "没有这份 PDF")
        return FileResponse(path, media_type="application/pdf")

    @router.get("/peers")
    def get_peers():
        return {"enabled": bool(_token()), "peers": peers()}

    @router.get("/peer-collections")
    def get_peer_collections(peer: str = Query(min_length=1, max_length=2048)):
        try:
            return {"collections": peer_collections(_allowed_peer(peer))}
        except SyncError as error:
            raise HTTPException(502, str(error)) from error

    @router.post("/pull")
    def post_pull(body: PullBody):
        peer = _allowed_peer(body.peer)
        if not _PULLING.acquire(blocking=False):
            raise HTTPException(409, "已经在同步了，等这一次做完")
        try:
            result = pull(
                peer=peer,
                collection_id=body.collection_id,
                data_root=data_root(),
                connect=connect,
                settings=settings,
            )
        except SyncError as error:
            raise HTTPException(502, str(error)) from error
        except MigrationError as error:
            raise HTTPException(502, f"对方的记录合并不进来：{error}") from error
        finally:
            _PULLING.release()
        if result["records_merged"] or result["files_fetched"]:
            on_imported()
        return result

    return router
