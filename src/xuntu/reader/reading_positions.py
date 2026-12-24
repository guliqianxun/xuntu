"""Where the reader left off: a PDF page, or a block of a flowing document; the place in it; zoom.

One row per paper and source hash (`reading_positions`, created by schema migration 3; blocks since
migration 9). A PDF and its web version have different hashes, so each keeps its own place. The
browser keeps a copy for an instant start and says when the reader was there, so the later of two
places wins whichever way they meet: another browser, a late request, or a migration bundle.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from xuntu.core.errors import Conflict, Invalid
from xuntu.core.paper_types import PaperRecord

SHA256_PATTERN = r"^[0-9a-f]{64}$"
#: What a block id may look like. Snapshots number their blocks `b-0001`; this leaves room for more.
BLOCK_ID = re.compile(r"[A-Za-z0-9_.:-]{1,120}")


class ReadingPosition(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source_sha256: str = Field(pattern=SHA256_PATTERN)
    #: `pdf_page`: a page of a PDF (page_index). `web_block`: a block of a flowing document
    #: (block_id; page_index is 0). Places written before there were blocks have neither field.
    locator_kind: Literal["pdf_page", "web_block"] = "pdf_page"
    page_index: int = Field(ge=0, le=1_000_000)
    block_id: str = ""
    #: How far into the page or block the top of the reader is: the same at any width or zoom.
    fraction: float = Field(ge=0, le=1)
    zoom: float = Field(ge=0.1, le=10)
    #: Epoch seconds. 0 = kept by a browser before places had a time: never replaces anything.
    updated_at: float = Field(ge=0)

    @model_validator(mode="after")
    def _one_kind_of_place(self) -> ReadingPosition:
        if self.locator_kind == "pdf_page" and self.block_id:
            raise ValueError("PDF 的阅读位置没有段落")
        if self.locator_kind == "web_block" and (
            not BLOCK_ID.fullmatch(self.block_id) or self.page_index != 0
        ):
            raise ValueError("段落位置无效")
        return self


def save_position(db: sqlite3.Connection, paper_id: str, position: ReadingPosition) -> None:
    """Store a place unless a later one is already there."""
    db.execute(
        """
        INSERT INTO reading_positions(paper_id, source_sha256, locator_kind, page_index, block_id,
            fraction, zoom, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(paper_id, source_sha256) DO UPDATE SET
            locator_kind = excluded.locator_kind,
            page_index = excluded.page_index,
            block_id = excluded.block_id,
            fraction = excluded.fraction,
            zoom = excluded.zoom,
            updated_at = excluded.updated_at
        WHERE excluded.updated_at > reading_positions.updated_at
        """,
        (
            paper_id,
            position.source_sha256,
            position.locator_kind,
            position.page_index,
            position.block_id,
            position.fraction,
            position.zoom,
            # A clock running ahead must not make a place that nothing can replace.
            min(position.updated_at, time.time()),
        ),
    )


def locator_kind_of(paper: PaperRecord, source_sha256: str) -> str | None:
    """What a place in this hash is for this paper: a block of the document itself when it is a web
    document, or of its web version; a page of its PDF; None for a hash the paper does not have."""
    companion = (paper.get("companion_html") or {}).get("sha256")
    if source_sha256 == companion:
        return "web_block"
    if source_sha256 == paper.get("sha256"):
        return "web_block" if paper.get("media_kind") == "web" else "pdf_page"
    return None


def create_reading_positions_router(
    *,
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.get("/reading-position")
    def load(ident: str, source_sha256: str = Query(pattern=SHA256_PATTERN)):
        paper_id = get_paper(ident)["id"]
        with closing(connect()) as db:
            row = db.execute(
                "SELECT source_sha256, page_index, fraction, zoom, updated_at, locator_kind,"
                " block_id FROM reading_positions WHERE paper_id = ? AND source_sha256 = ?",
                (paper_id, source_sha256),
            ).fetchone()
        return dict(row) if row else None

    @router.put("/reading-position", status_code=204)
    def save(ident: str, body: ReadingPosition) -> None:
        paper = get_paper(ident)
        # A web document has one page and its own hash: without this, a page 0 would replace a block.
        if locator_kind_of(paper, body.source_sha256) != body.locator_kind:
            raise Conflict("阅读位置不属于当前的文档")
        if body.locator_kind == "pdf_page" and body.page_index >= int(paper.get("page_count") or 0):
            raise Invalid("阅读位置超出 PDF 页数")
        with closing(connect()) as db, db:
            save_position(db, paper["id"], body)

    return router
