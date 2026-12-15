"""Batch library operations for BibTeX export, collection membership, and cascading deletion."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xuntu.library.metadata_extractor import format_paper_bibtex
from xuntu.library.organization import bump_version, organization
from xuntu.library.paper_hierarchy import delete_paper_cascade
from xuntu.library.paper_store import PaperStore


class BatchPaperIdsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paper_ids: list[str] = Field(min_length=1, max_length=200)


class BatchDeleteBody(BatchPaperIdsBody):
    cascade: bool = True


class BatchMembershipsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0)
    paper_ids: list[str] = Field(min_length=1, max_length=200)
    collection_ids: list[str] = Field(default_factory=list, max_length=200)
    mode: Literal["add", "replace", "remove"] = "add"


def create_paper_batch_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], dict[str, Any]],
    cancel_parse: Callable[[str], Any] | None = None,
) -> APIRouter:
    """Create atomic batch action endpoints for the library contextual batch bar."""
    router = APIRouter(prefix="/api")

    @router.post("/papers/{ident}/touch")
    def touch_paper_opened(ident: str) -> dict[str, Any]:
        now = time.time()
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (ident,)).fetchone()
            if row is None:
                raise HTTPException(404, "论文不存在")
            paper = json.loads(row["payload"])
            paper["last_opened_at"] = now
            PaperStore._save(db, paper)
        return {"id": ident, "last_opened_at": now}

    @router.post("/papers/batch/bibtex")
    def batch_bibtex(body: BatchPaperIdsBody) -> dict[str, Any]:
        entries: list[str] = []
        seen: set[str] = set()
        for ident in body.paper_ids:
            if ident in seen:
                continue
            seen.add(ident)
            paper = get_paper(ident)
            entries.append(format_paper_bibtex(paper))
        return {
            "count": len(entries),
            "bibtex": "\n\n".join(entries) + ("\n" if entries else ""),
        }

    @router.post("/papers/batch/delete")
    def batch_delete(body: BatchDeleteBody) -> dict[str, Any]:
        deleted_all: list[str] = []
        deleted_set: set[str] = set()
        seen: set[str] = set()
        root = data_root()
        for ident in body.paper_ids:
            if ident in seen or ident in deleted_set:
                continue
            seen.add(ident)
            res = delete_paper_cascade(
                data_root=root,
                connect=connect,
                paper_id=ident,
                cascade=body.cascade,
                cancel_parse=cancel_parse,
            )
            for item in res.get("deleted_ids") or []:
                sid = str(item)
                deleted_set.add(sid)
                deleted_all.append(sid)
        return {"deleted_ids": list(dict.fromkeys(deleted_all))}

    @router.post("/organization/batch-memberships")
    def batch_memberships(body: BatchMembershipsBody) -> dict[str, Any]:
        unique_papers = list(dict.fromkeys(pid.strip() for pid in body.paper_ids if pid.strip()))
        unique_collections = list(
            dict.fromkeys(cid.strip() for cid in body.collection_ids if cid.strip())
        )
        if not unique_papers:
            raise HTTPException(422, "请至少选择一篇论文")

        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version_row = db.execute(
                "SELECT version FROM organization_version WHERE id = 1"
            ).fetchone()
            current_version = int(version_row[0]) if version_row else 0
            if body.base_version != current_version:
                raise HTTPException(409, "分类已在其他操作中更新，请刷新后重试")

            for pid in unique_papers:
                if not db.execute("SELECT 1 FROM papers WHERE id = ?", (pid,)).fetchone():
                    raise HTTPException(404, f"论文不存在：{pid}")

            for cid in unique_collections:
                crow = db.execute("SELECT source FROM collections WHERE id = ?", (cid,)).fetchone()
                if crow is None:
                    raise HTTPException(404, f"分类不存在：{cid}")
                if crow["source"] != "local":
                    raise HTTPException(409, "Zotero 分类由来源维护，请在「我的分类」中批量整理")

            if body.mode == "replace":
                placeholders = ",".join("?" for _ in unique_papers)
                db.execute(
                    f"DELETE FROM local_memberships WHERE paper_id IN ({placeholders})",
                    unique_papers,
                )
                if unique_collections:
                    db.executemany(
                        "INSERT OR IGNORE INTO local_memberships VALUES (?, ?)",
                        [(pid, cid) for pid in unique_papers for cid in unique_collections],
                    )
            elif body.mode == "add":
                if unique_collections:
                    db.executemany(
                        "INSERT OR IGNORE INTO local_memberships VALUES (?, ?)",
                        [(pid, cid) for pid in unique_papers for cid in unique_collections],
                    )
            elif body.mode == "remove":
                if unique_collections:
                    db.executemany(
                        "DELETE FROM local_memberships WHERE paper_id = ? AND collection_id = ?",
                        [(pid, cid) for pid in unique_papers for cid in unique_collections],
                    )

            bump_version(db)
            return organization(db)

    return router
