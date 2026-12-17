"""Where the reader left off in a PDF: page, place in the page and zoom.

One row per paper and PDF hash (`reading_positions`, created by schema migration 3). The browser
keeps a copy for an instant start and says when the reader was there, so the later of two places
wins whichever way they meet: another browser, a late request, or a migration bundle.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.errors import Conflict, Invalid

SHA256_PATTERN = r"^[0-9a-f]{64}$"


class ReadingPosition(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source_sha256: str = Field(pattern=SHA256_PATTERN)
    page_index: int = Field(ge=0, le=1_000_000)
    fraction: float = Field(ge=0, le=1)
    zoom: float = Field(ge=0.1, le=10)
    #: Epoch seconds. 0 = kept by a browser before places had a time: never replaces anything.
    updated_at: float = Field(ge=0)


def save_position(db: sqlite3.Connection, paper_id: str, position: ReadingPosition) -> None:
    """Store a place unless a later one is already there."""
    db.execute(
        """
        INSERT INTO reading_positions(paper_id, source_sha256, page_index, fraction, zoom, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(paper_id, source_sha256) DO UPDATE SET
            page_index = excluded.page_index,
            fraction = excluded.fraction,
            zoom = excluded.zoom,
            updated_at = excluded.updated_at
        WHERE excluded.updated_at > reading_positions.updated_at
        """,
        (
            paper_id,
            position.source_sha256,
            position.page_index,
            position.fraction,
            position.zoom,
            # A clock running ahead must not make a place that nothing can replace.
            min(position.updated_at, time.time()),
        ),
    )


def create_reading_positions_router(
    *,
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], dict[str, Any]],
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.get("/reading-position")
    def load(ident: str, source_sha256: str = Query(pattern=SHA256_PATTERN)):
        paper_id = get_paper(ident)["id"]
        with closing(connect()) as db:
            row = db.execute(
                "SELECT source_sha256, page_index, fraction, zoom, updated_at"
                " FROM reading_positions WHERE paper_id = ? AND source_sha256 = ?",
                (paper_id, source_sha256),
            ).fetchone()
        return dict(row) if row else None

    @router.put("/reading-position", status_code=204)
    def save(ident: str, body: ReadingPosition) -> None:
        paper = get_paper(ident)
        if body.source_sha256 != paper.get("sha256"):
            raise Conflict("阅读位置不属于当前的 PDF")
        if body.page_index >= int(paper.get("page_count") or 0):
            raise Invalid("阅读位置超出 PDF 页数")
        with closing(connect()) as db, db:
            save_position(db, paper["id"], body)

    return router
