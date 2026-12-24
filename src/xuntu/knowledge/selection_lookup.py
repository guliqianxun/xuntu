"""查 · 本地: where a term occurs in this document, in the rest of the library and in the reader's notes.

Nothing here calls a model or the network. Every hit is a chunk of indexed original text or a saved
highlight, returned with its page or block so the reader can jump to it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.paper_types import PaperRecord
from xuntu.library.paper_critique import flagged_paper_ids
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.search_index import (
    load_library_state,
    search_indexed_chunks,
)

MAX_HERE = 8
MAX_PAPERS = 5
MAX_KEPT = 5
_ORIGINAL_TEXT = ("pdf_", "web_")


class LookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    term: str = Field(min_length=1, max_length=200)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _around(text: str, needle: str, pad: int = 70) -> str | None:
    """The passage around the first occurrence of `needle`, or None when it does not occur."""
    flat = _flat(text)
    at = flat.casefold().find(needle)
    if at < 0:
        return None
    start, end = max(0, at - pad), min(len(flat), at + len(needle) + pad)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


def _hit(page: Any, block_id: Any, snippet: str) -> dict[str, Any]:
    return {"page": int(page) if page else None, "block_id": block_id or None, "snippet": snippet}


def lookup_term(
    db: sqlite3.Connection, data_root: Path, paper_id: str, term: str
) -> dict[str, Any]:
    needle = _flat(term).casefold()
    papers, _org, _by_id, collection_names, _collection_ids = load_library_state(db)
    # The ranked query also brings the index up to date, so it runs first and only once.
    others = set(papers) - {paper_id} - flagged_paper_ids(db)
    found = search_indexed_chunks(db, data_root, papers, collection_names, term, others)

    # This document: every chunk of its original text is checked, so the count is exact.
    here: list[dict[str, Any]] = []
    parsed = False
    for row in db.execute(
        "SELECT chunk_kind, page, block_id, content FROM paper_search_fts WHERE paper_id = ?",
        (paper_id,),
    ):
        if not str(row["chunk_kind"]).startswith(_ORIGINAL_TEXT):
            continue
        parsed = True
        snippet = _around(row["content"], needle)
        if snippet:
            here.append(_hit(row["page"], row["block_id"], snippet))

    # ponytail: the library side goes through the ranked index query (500 chunks at most), so a
    # very common word can miss documents. Scan the index per document if that starts to matter.
    library: list[dict[str, Any]] = []
    for other_id, chunks in found.items():
        hits = [
            _hit(chunk["page"], chunk["block_id"], snippet)
            for chunk in chunks
            if chunk["kind"].startswith(_ORIGINAL_TEXT)
            and (snippet := _around(chunk["text"], needle))
        ]
        if hits:
            library.append(
                {
                    "paper_id": other_id,
                    "title": str(papers[other_id].get("title") or other_id),
                    "count": len(hits),
                    "hits": hits[:2],
                }
            )
    library.sort(key=lambda item: -item["count"])

    # What the reader wrote down before: highlights with a note that quote or mention the term.
    kept: list[dict[str, Any]] = []
    if table_exists(db, "highlights"):
        rows = db.execute(
            """
            SELECT h.id, h.quote, h.comment, h.locator_json, s.material_id
            FROM highlights h JOIN material_snapshots s ON s.id = h.snapshot_id
            WHERE h.comment != ''
            ORDER BY LENGTH(h.quote), h.updated_at DESC
            """
        )
        seen: set[tuple[str, str]] = set()
        for row in rows:
            owner = str(row["material_id"])
            if owner not in papers or (owner, row["id"]) in seen:
                continue
            if (
                needle not in _flat(row["quote"]).casefold()
                and needle not in _flat(row["comment"]).casefold()
            ):
                continue
            seen.add((owner, row["id"]))
            locator = json.loads(row["locator_json"] or "{}")
            position = locator.get("position") if isinstance(locator, dict) else None
            page_index = position.get("pageIndex") if isinstance(position, dict) else None
            block_id = locator.get("blockId") if isinstance(locator, dict) else None
            kept.append(
                {
                    "paper_id": owner,
                    "title": str(papers[owner].get("title") or owner),
                    "highlight_id": row["id"],
                    "quote": _flat(row["quote"])[:300],
                    "comment": str(row["comment"]).strip()[:600],
                    "page": page_index + 1 if isinstance(page_index, int) else None,
                    "block_id": block_id if isinstance(block_id, str) else None,
                    "here": owner == paper_id,
                }
            )
            if len(kept) >= MAX_KEPT:
                break

    return {
        "term": _flat(term),
        # False: this document's text is not indexed yet (an unparsed PDF), so `here` is empty.
        "here_indexed": parsed,
        "here_count": len(here),
        "here": here[:MAX_HERE],
        "library": library[:MAX_PAPERS],
        "kept": kept,
    }


def create_lookup_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.post("/lookup-selection")
    def lookup_selection(ident: str, body: LookupRequest):
        get_paper(ident)
        with closing(connect()) as db, db:
            return lookup_term(db, data_root(), ident, body.term)

    return router
