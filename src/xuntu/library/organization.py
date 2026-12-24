"""Library organization is independent of immutable PDFs and reading workspaces."""

import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

# Cleared while the startup library scan runs: it may write the Zotero sync and bump the
# organization version, so a client reading the version before that would get a 409.
STARTUP_SYNC_DONE = threading.Event()
STARTUP_SYNC_DONE.set()


def wait_for_startup_sync() -> None:
    STARTUP_SYNC_DONE.wait()


def init_organization(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS organization_version (id INTEGER PRIMARY KEY, version INTEGER);
        INSERT OR IGNORE INTO organization_version VALUES (1, 0);
        CREATE TABLE IF NOT EXISTS collections (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT,
            source TEXT NOT NULL, source_id TEXT
        );
        CREATE TABLE IF NOT EXISTS local_memberships (
            paper_id TEXT NOT NULL, collection_id TEXT NOT NULL,
            PRIMARY KEY (paper_id, collection_id)
        );
        CREATE TABLE IF NOT EXISTS zotero_memberships (
            source_id TEXT NOT NULL, attachment_id TEXT NOT NULL, collection_id TEXT NOT NULL,
            PRIMARY KEY (source_id, attachment_id, collection_id)
        );
        CREATE TABLE IF NOT EXISTS paper_zotero_sources (
            paper_id TEXT NOT NULL, source_id TEXT NOT NULL, attachment_id TEXT NOT NULL,
            PRIMARY KEY (paper_id, source_id, attachment_id)
        );
    """)


def bump_version(db: sqlite3.Connection) -> None:
    db.execute("UPDATE organization_version SET version = version + 1 WHERE id = 1")


def organization(db: sqlite3.Connection) -> dict:
    return {
        "version": db.execute("SELECT version FROM organization_version WHERE id = 1").fetchone()[
            0
        ],
        "collections": [
            dict(row)
            for row in db.execute(
                "SELECT id, name, parent_id, source, source_id FROM collections ORDER BY name, id"
            )
        ],
        "memberships": [
            dict(row)
            for row in db.execute("""
            SELECT paper_id, collection_id FROM local_memberships
            UNION
            SELECT p.paper_id, z.collection_id FROM paper_zotero_sources p
            JOIN zotero_memberships z
              ON p.source_id = z.source_id AND p.attachment_id = z.attachment_id
            ORDER BY paper_id, collection_id
        """)
        ],
    }


def sync_zotero(db: sqlite3.Connection, snapshot: dict) -> None:
    """Replace only this source's mirror after the entire source has been read successfully."""
    source_id = snapshot["source_id"]
    db.execute("DELETE FROM collections WHERE source_id = ?", (source_id,))
    db.execute("DELETE FROM zotero_memberships WHERE source_id = ?", (source_id,))
    db.executemany(
        "INSERT INTO collections VALUES (:id, :name, :parent_id, 'zotero', :source_id)",
        snapshot["collections"],
    )
    db.executemany(
        "INSERT INTO zotero_memberships VALUES (?, ?, ?)",
        [
            (source_id, item["attachment_id"], collection_id)
            for item in snapshot["attachments"]
            for collection_id in item["collection_ids"]
        ],
    )
    bump_version(db)


def link_zotero(db: sqlite3.Connection, paper_id: str, entry: dict) -> None:
    for attachment_id in entry.get("zotero_attachment_ids", []):
        db.execute(
            "INSERT OR IGNORE INTO paper_zotero_sources VALUES (?, ?, ?)",
            (paper_id, entry["zotero_source_id"], attachment_id),
        )
    if entry.get("zotero_attachment_ids"):
        bump_version(db)


class VersionedChange(BaseModel):
    base_version: int = Field(ge=0)


class CollectionChange(VersionedChange):
    name: str = Field(min_length=1, max_length=120)
    parent_id: str | None = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(character) < 32 for character in value):
            raise ValueError("请填写有效的分类名称")
        return value


class MembershipChange(VersionedChange):
    collection_ids: list[str] = Field(max_length=1000)


def create_organization_router(connect: Callable[[], sqlite3.Connection]) -> APIRouter:
    router = APIRouter(prefix="/api", dependencies=[Depends(wait_for_startup_sync)])

    @contextmanager
    def change(base_version: int) -> Iterator[sqlite3.Connection]:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute(
                "SELECT version FROM organization_version WHERE id = 1"
            ).fetchone()[0]
            if base_version != version:
                raise HTTPException(409, "分类已在其他操作中更新，请刷新后重试")
            yield db
            bump_version(db)

    def local_collection(db: sqlite3.Connection, ident: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM collections WHERE id = ?", (ident,)).fetchone()
        if row is None:
            raise HTTPException(404, "分类不存在")
        if row["source"] != "local":
            raise HTTPException(409, "Zotero 分类由来源维护，请在「我的分类」中独立整理")
        return row

    def validate_parent(db: sqlite3.Connection, ident: str, parent_id: str | None) -> None:
        seen = {ident}
        while parent_id is not None:
            if parent_id in seen:
                raise HTTPException(422, "不能把分类移入自身或其子分类")
            seen.add(parent_id)
            parent_id = local_collection(db, parent_id)["parent_id"]

    def validate_name(db: sqlite3.Connection, ident: str, body: CollectionChange) -> None:
        siblings = db.execute(
            "SELECT id, name FROM collections WHERE source = 'local' AND parent_id IS ?",
            (body.parent_id,),
        )
        if any(
            row["id"] != ident and row["name"].casefold() == body.name.casefold()
            for row in siblings
        ):
            raise HTTPException(409, "同一层级已有同名分类")

    @router.get("/organization")
    def get_organization():
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            return organization(db)

    @router.post("/collections", status_code=201)
    def create_collection(body: CollectionChange):
        ident = "local:" + uuid.uuid4().hex
        with change(body.base_version) as db:
            validate_parent(db, ident, body.parent_id)
            validate_name(db, ident, body)
            db.execute(
                "INSERT INTO collections VALUES (?, ?, ?, 'local', NULL)",
                (ident, body.name, body.parent_id),
            )
        return get_organization()

    @router.put("/collections/{ident}")
    def update_collection(ident: str, body: CollectionChange):
        with change(body.base_version) as db:
            local_collection(db, ident)
            validate_parent(db, ident, body.parent_id)
            validate_name(db, ident, body)
            db.execute(
                "UPDATE collections SET name = ?, parent_id = ? WHERE id = ?",
                (body.name, body.parent_id, ident),
            )
        return get_organization()

    @router.delete("/collections/{ident}")
    def delete_collection(ident: str, base_version: int = Query(ge=0)):
        with change(base_version) as db:
            local_collection(db, ident)
            if db.execute("SELECT 1 FROM collections WHERE parent_id = ?", (ident,)).fetchone():
                raise HTTPException(409, "请先移动或删除子分类")
            db.execute("DELETE FROM local_memberships WHERE collection_id = ?", (ident,))
            db.execute("DELETE FROM collections WHERE id = ?", (ident,))
        return get_organization()

    @router.put("/papers/{ident}/collections")
    def organize_paper(ident: str, body: MembershipChange):
        with change(body.base_version) as db:
            if not db.execute("SELECT 1 FROM papers WHERE id = ?", (ident,)).fetchone():
                raise HTTPException(404, "论文不存在")
            ids = set(body.collection_ids)
            for collection_id in ids:
                local_collection(db, collection_id)
            db.execute("DELETE FROM local_memberships WHERE paper_id = ?", (ident,))
            db.executemany(
                "INSERT INTO local_memberships VALUES (?, ?)",
                [(ident, collection_id) for collection_id in ids],
            )
        return get_organization()

    return router
