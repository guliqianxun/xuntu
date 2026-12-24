"""What confirming a proposal would write over. 寻之 notes it when the proposal is made; if it has
changed by the time the reader confirms, the proposal is refused and what they changed stays."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from typing import Any

from xuntu.core import paper_records
from xuntu.library.rss.store import ensure_rss_schema
from xuntu.library.rss_adapters import detect_source_kind
from xuntu.library.topic_recommend import topic_params


def _each(payload: dict[str, Any], items: str, key: str = "id") -> list[Any]:
    """That key of each. What is missing is left out: the handler says what is wrong with it."""
    listed = payload.get(items) or []
    return [item[key] for item in listed if isinstance(item, dict) and item.get(key)]


def _categories(db: sqlite3.Connection, payload: dict[str, Any]) -> Any:
    if payload.get("mode") != "replace":
        return None
    return db.execute(
        "SELECT paper_id, collection_id FROM local_memberships"
        " WHERE paper_id IN (SELECT value FROM json_each(?)) ORDER BY paper_id, collection_id",
        (json.dumps(_each(payload, "assignments", "paper_id")),),
    )


def _parents(db: sqlite3.Connection, payload: dict[str, Any]) -> Any:
    """Of the papers that move, of the ones under them, which move along, and of the one they go
    under: if that is under another by now, they would go there."""
    moved = _each(payload, "child_papers")
    named = [*moved, payload.get("target_parent_id")]
    papers = paper_records.load_all(db, page_sizes=False)
    parents = ((ident, paper.get("parent_paper_id")) for ident, paper in sorted(papers.items()))
    return [(ident, parent) for ident, parent in parents if ident in named or parent in moved]


def _whiteboard(db: sqlite3.Connection, payload: dict[str, Any]) -> Any:
    """All of it, or the cards that would be replaced when new ones are merged in."""
    row = db.execute(
        "SELECT guide_json FROM material_overviews WHERE material_id = ?",
        (payload.get("paper_id"),),
    ).fetchone()
    try:
        guide = json.loads(row[0]) if row else None
    except ValueError:
        guide = None  # confirming starts a new guide, as for a paper that has none
    canvas = guide.get("objectCanvas") if isinstance(guide, dict) else None
    if not isinstance(canvas, dict):
        canvas = {}
    nodes = canvas.get("nodes") or []
    if payload.get("mode") == "replace":
        return [nodes, canvas.get("edges") or []]
    given = _each(payload, "nodes")
    return [node for node in nodes if isinstance(node, dict) and node.get("id") in given]


def _macros(db: sqlite3.Connection, payload: dict[str, Any]) -> Any:
    return db.execute(
        "SELECT name, definition, source, evidence FROM latex_macros WHERE paper_id = ?"
        " AND name IN (SELECT value FROM json_each(?)) ORDER BY name",
        (
            "" if payload.get("scope") == "global" else payload.get("paper_id"),
            json.dumps(_each(payload, "macros", "name")),
        ),
    )


def _subscription(db: sqlite3.Connection, payload: dict[str, Any]) -> Any:
    """To this address; for recommendations, to this category whatever the keywords."""
    ensure_rss_schema(db)
    url = payload["feed_url"]
    category = topic_params(url)[0] if detect_source_kind(url) == "openalex" else ""
    feeds = db.execute(
        "SELECT feed_url, title, category, refresh_interval_minutes FROM rss_feeds ORDER BY id"
    )
    return [
        row for row in feeds if row[0] == url or (category and topic_params(row[0])[0] == category)
    ]


def _reminders(db: sqlite3.Connection, payload: dict[str, Any], also: str = "") -> Any:
    ensure_rss_schema(db)
    return db.execute(
        f"SELECT id, follow_up_at, follow_up_note{also} FROM rss_entries"
        " WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (json.dumps(_each(payload, "items")),),
    )


def _saved(db: sqlite3.Connection, payload: dict[str, Any]) -> Any:
    """Saving an entry takes its reminder away and notes what it was saved as."""
    return _reminders(db, payload, ", saved_paper_id, saved_web_job_id")


# Every kind of proposal of ours. None: it only adds, or (a canvas frame) checks what it fills.
WRITES_OVER: dict[str, Callable[[sqlite3.Connection, dict[str, Any]], Any] | None] = {
    "create_collection": None,
    "organize_papers": _categories,
    "attach_papers": _parents,
    "import_web_urls": None,
    "subscribe_rss_feed": _subscription,
    "save_rss_entries": _saved,
    "follow_up_rss_entries": _reminders,
    "build_object_canvas": _whiteboard,
    "save_latex_macros": _macros,
    "fill_topic_frame": None,
}


def version_of(
    connect: Callable[[], sqlite3.Connection], action_type: str, payload: dict[str, Any]
) -> str | None:
    """A fingerprint of what confirming would write over, as it is now; None if it only adds."""
    writes_over = WRITES_OVER.get(action_type)
    if writes_over is None:
        return None
    with closing(connect()) as db:
        over = writes_over(db, payload)
        text = json.dumps(over, default=list)  # rows, and what a query found
    return None if over is None else hashlib.sha256(text.encode()).hexdigest()[:16]
