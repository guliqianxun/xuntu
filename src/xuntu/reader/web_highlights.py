"""A web document's highlights: as the reader gets them, and putting a whole new list in place."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core import materials
from xuntu.core.paper_types import PaperRecord
from xuntu.library.web_papers import _ensure_companion_snapshot_row
from xuntu.parsing.web_snapshot import WebSnapshotError, verify_web_anchor_in_snapshot

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class WebHighlightItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=120)
    blockId: str = Field(min_length=1, max_length=40)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    quote: str = Field(default="", max_length=20000)
    color: str = Field(default="#ffd400", max_length=16)
    comment: str = Field(default="", max_length=20000)
    lineRange: list[int] | None = None
    selector: dict[str, str] | None = None


class SaveWebHighlightsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0)
    highlights: list[WebHighlightItem] = Field(max_length=2000)
    # Highlights kept from 译 (留): their comment is a translation, not the reader's words.
    gloss_ids: list[str] = Field(default_factory=list, max_length=2000)


def stored_web_highlights(db: sqlite3.Connection, snap_id: str) -> tuple[int, list[dict[str, Any]]]:
    """A web document's highlights as the reader gets them, and their version."""
    rows = db.execute(
        """
        SELECT id, color, quote, comment, locator_json, sort_index, updated_at
        FROM highlights
        WHERE snapshot_id = ? AND mark_type = 'web_highlight'
        ORDER BY sort_index ASC, updated_at ASC, id ASC
        """,
        (snap_id,),
    ).fetchall()
    ver_row = db.execute(
        "SELECT version FROM canvas_layouts WHERE scope_key = ?",
        (f"web-highlights:{snap_id}",),
    ).fetchone()
    items = []
    for row in rows:
        locator = json.loads(row[4])
        items.append(
            {
                "id": row[0],
                "blockId": locator["blockId"],
                "start": locator["start"],
                "end": locator["end"],
                "quote": row[2],
                "color": row[1],
                "comment": row[3],
                **({"lineRange": locator["lineRange"]} if locator.get("lineRange") else {}),
                **({"selector": locator["selector"]} if locator.get("selector") else {}),
            }
        )
    return (int(ver_row[0]) if ver_row else 0), items


def write_web_highlights(
    db: sqlite3.Connection,
    paper: PaperRecord,
    snapshot: dict[str, Any],
    highlights: list[WebHighlightItem],
    base_version: int,
    now: float,
) -> tuple[int, set[str]]:
    """Checks and puts in place a web document's whole list of highlights, in the caller's
    transaction. The version always moves on, so that a page holding the old list cannot save over
    what was written here (#57 writes from the server). Returns (the new version, the ids that were
    there before)."""
    seen: set[str] = set()
    for item in highlights:
        if item.id in seen:
            raise HTTPException(422, "网页高亮 ID 重复")
        seen.add(item.id)
        if not HEX_COLOR_RE.fullmatch(item.color):
            raise HTTPException(422, "网页高亮颜色无效")
        try:
            verify_web_anchor_in_snapshot(
                snapshot,
                {"blockId": item.blockId, "start": item.start, "end": item.end},
                item.quote,
            )
        except WebSnapshotError as error:
            raise HTTPException(422, str(error)) from error
    # The tables are there already: the route sets them up first, and an `executescript` here would
    # commit what a caller wrote before in the same transaction.
    if paper.get("media_kind") == "web":
        snap_id = materials.ensure_material_from_paper(db, paper)
    else:
        snap_id = _ensure_companion_snapshot_row(db, paper, snapshot)
    scope_key = f"web-highlights:{snap_id}"
    ver_row = db.execute(
        "SELECT version FROM canvas_layouts WHERE scope_key = ?", (scope_key,)
    ).fetchone()
    current_version = int(ver_row[0]) if ver_row else 0
    if base_version != current_version:
        raise HTTPException(409, "网页高亮已在其他窗口更新，请重新载入")
    next_version = current_version + 1
    db.execute(
        """
        INSERT INTO canvas_layouts (
            scope_key, material_id, version, viewport_json,
            collapsed_ids_json, node_positions_json
        ) VALUES (?, ?, ?, '{}', '[]', '{}')
        ON CONFLICT(scope_key) DO UPDATE SET version = excluded.version
        """,
        (scope_key, paper["id"], next_version),
    )
    # A highlight keeps its time unless it changed: merging with another machine's copy
    # goes by these, highlight by highlight.
    before = {
        row[0]: (tuple(row[1:5]), row[5])
        for row in db.execute(
            "SELECT id, color, quote, comment, locator_json, updated_at FROM highlights"
            " WHERE snapshot_id = ? AND mark_type = 'web_highlight'",
            (snap_id,),
        )
    }
    db.execute(
        "DELETE FROM highlights WHERE snapshot_id = ? AND mark_type = 'web_highlight'",
        (snap_id,),
    )
    for item in highlights:
        locator = {
            "blockId": item.blockId,
            "start": item.start,
            "end": item.end,
            **({"lineRange": item.lineRange} if item.lineRange else {}),
            **({"selector": item.selector} if item.selector else {}),
        }
        sort_index = f"{item.blockId}:{item.start:06d}"
        locator_json = json.dumps(locator, ensure_ascii=False, sort_keys=True)
        content = (item.color.lower(), item.quote, item.comment, locator_json)
        was, saved_at = before.get(item.id, (None, now))
        db.execute(
            """
            INSERT INTO highlights (
                id, snapshot_id, mark_type, color, quote, comment,
                locator_json, sort_index, updated_at
            ) VALUES (?, ?, 'web_highlight', ?, ?, ?, ?, ?, ?)
            """,
            (
                item.id,
                snap_id,
                *content,
                sort_index,
                saved_at if was == content else now,
            ),
        )
    return next_version, set(before)
