"""Reading events: one row each time the reader does something in a document, written then.

Only the reader's own reading is recorded: opening a document (once a day, from the same request
that sets 「最近阅读」), a new highlight (a 留 translation, an area, a 朱批), a note written in
「笔记」, a locked source, a paper's first 综合判断 and a grade. Imports, backups being restored,
syncing, upgrades, sample content and 寻之's drafts are never recorded: they reach the library by
other paths, never open a document, and the save endpoints record only ids that were not there
before the save.

Append-only. Deleting or editing a highlight or note later keeps its row and its time, and the same
thing is recorded once (`INSERT OR IGNORE` on kind, paper and object). The time is the server's
clock; which day it falls on is decided when reading, in the browser's time zone.

The time column is named `created_at` on purpose: syncing two libraries compares rows without it
(`peer_sync.PER_MACHINE`), so when both sides recorded the same thing at different moments each
keeps its own and the two still agree.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import time
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

logger = logging.getLogger(__name__)

EventKind = Literal["open", "highlight", "note", "anchor", "synthesis", "grade", "gloss"]
# `open` is a document opened in the reader, one row per local day: its object is the date.
# `gloss` marks a highlight kept from 译 (留): its comment is a machine translation, never quoted
# back to the reader as their own words. It is recorded beside the highlight's own event.
EVENT_KINDS: frozenset[str] = frozenset(
    {"open", "highlight", "note", "anchor", "synthesis", "grade", "gloss"}
)
# Before 留 translations were marked, they were purple highlights like this one.
GLOSS_COLOR = "#a28ae5"

# Notes whose id says the reader did not write them here: 寻之's drafts (synthesised, or a
# selection suggestion the reader accepted) and notes imported from Zotero.
DRAFTED_OR_IMPORTED_NOTE_PREFIXES = ("ai-inbox-", "zotero_note_")
# Free notes carried over from the old store on upgrade: the reader's own, but never new.
CARRIED_NOTE_PREFIX = "note-"

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS reading_events (
    kind TEXT NOT NULL CHECK(
        kind IN ('open', 'highlight', 'note', 'anchor', 'synthesis', 'grade', 'gloss')
    ),
    paper_id TEXT NOT NULL,
    object_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (kind, paper_id, object_id)
)
"""


def record(
    db: sqlite3.Connection,
    kind: EventKind,
    paper_id: str,
    object_ids: Iterable[str],
    *,
    at: float | None = None,
) -> int:
    """Record these objects once each; returns how many were new. Commits with the caller's
    transaction."""
    when = time.time() if at is None else at
    rows = [(kind, paper_id, str(ident), when) for ident in object_ids if ident]
    if not rows:
        return 0
    before = db.total_changes
    db.executemany(
        "INSERT OR IGNORE INTO reading_events (kind, paper_id, object_id, created_at)"
        " VALUES (?, ?, ?, ?)",
        rows,
    )
    return db.total_changes - before


def note_time(item: dict[str, Any], fallback: float) -> float:
    """Notes carry their own `createdAt`, in seconds or (older writers) milliseconds."""
    raw = item.get("createdAt")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return float(raw) / 1000 if raw > 1e11 else float(raw)
    return fallback


def is_readers_note(item: Any) -> bool:
    """A note the reader wrote (here or, carried over, in the old store) and not left empty."""
    if not isinstance(item, dict):
        return False
    ident = str(item.get("id") or "")
    text = str(item.get("title") or "").strip() or str(item.get("body") or "").strip()
    return bool(ident and text) and not ident.startswith(DRAFTED_OR_IMPORTED_NOTE_PREFIXES)


def new_readers_notes(before: Any, after: Any) -> list[str]:
    """Ids of notes the reader wrote in this save: in `after`, not in `before`."""
    old = {item.get("id") for item in before or [] if isinstance(item, dict)}
    return [
        str(item["id"])
        for item in after or []
        if is_readers_note(item)
        and item["id"] not in old
        and not str(item["id"]).startswith(CARRIED_NOTE_PREFIX)
    ]


def _exists(db: sqlite3.Connection, table: str) -> bool:
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
    return db.execute(query, (table,)).fetchone() is not None


def backfill(db: sqlite3.Connection) -> dict[str, int]:
    """Version 5: record what the library already shows the reader did, at the time it shows.
    Highlights are left out: imported and own ones cannot be told apart.

    Never stops the library from opening: a row that is not what the app writes (a guide whose
    `inbox` is not a list, a time that is not a number, as a hand-edited backup could bring) is
    skipped; any other failure undoes only this backfill and is logged."""
    added = {"anchor": 0, "synthesis": 0, "note": 0}
    db.execute("SAVEPOINT reading_events_backfill_v5")
    try:
        if _exists(db, "anchors") and _exists(db, "material_snapshots"):
            for row in db.execute(
                "SELECT ms.material_id, a.id, a.pinned_at FROM anchors a"
                " JOIN material_snapshots ms ON ms.id = a.snapshot_id"
            ).fetchall():
                try:
                    pinned = float(row[2])
                except (TypeError, ValueError, OverflowError):
                    continue
                added["anchor"] += record(db, "anchor", str(row[0]), [str(row[1])], at=pinned)
        if _exists(db, "material_overviews"):
            for row in db.execute(
                "SELECT material_id, recall, guide_json, updated_at FROM material_overviews"
                " WHERE COALESCE(example, 0) = 0"
            ).fetchall():
                try:
                    paper_id, updated = str(row[0]), float(row[3])
                    guide = json.loads(row[2])
                except (TypeError, ValueError, OverflowError):
                    continue
                if not isinstance(guide, dict) or guide.get("example") is True:
                    continue
                inbox = guide.get("inbox") or []
                if not isinstance(inbox, list):
                    continue
                if str(row[1] or "").strip():
                    added["synthesis"] += record(db, "synthesis", paper_id, [paper_id], at=updated)
                for item in inbox:
                    if is_readers_note(item):
                        added["note"] += record(
                            db, "note", paper_id, [str(item["id"])], at=note_time(item, updated)
                        )
    except Exception:  # an upgrade must never keep the library from opening
        logger.warning("reading events backfill (version 5) was undone", exc_info=True)
        db.execute("ROLLBACK TO reading_events_backfill_v5")
        added = {"anchor": 0, "synthesis": 0, "note": 0}
    db.execute("RELEASE reading_events_backfill_v5")
    return added


CREATE_INDEX = "CREATE INDEX IF NOT EXISTS idx_reading_events_created ON reading_events(created_at)"


def allow_open(db: sqlite3.Connection) -> None:
    """Make the table take `open` rows: a library at version 5 has the older CHECK, which SQLite
    cannot alter, so the table is copied into the current definition."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reading_events'"
    ).fetchone()
    if row is None:
        db.execute(CREATE_TABLE)
    elif "'open'" not in str(row[0]):
        db.execute("ALTER TABLE reading_events RENAME TO reading_events_v5")
        db.execute(CREATE_TABLE)
        db.execute(
            "INSERT OR IGNORE INTO reading_events (kind, paper_id, object_id, created_at)"
            " SELECT kind, paper_id, object_id, created_at FROM reading_events_v5"
        )
        db.execute("DROP TABLE reading_events_v5")
    db.execute(CREATE_INDEX)


def local_date(ts: float, tz_offset_minutes: int | None = None) -> str:
    """The reader's local date of a moment (`tz_offset_minutes` as the browser's
    `getTimezoneOffset()`), else this machine's."""
    if tz_offset_minutes is None:
        return datetime.fromtimestamp(ts).date().isoformat()
    return (
        datetime.fromtimestamp(ts, timezone(timedelta(minutes=-tz_offset_minutes)))
        .date()
        .isoformat()
    )


def _moment(raw: Any, now: float) -> float | None:
    """A stored time that can be trusted: seconds (or older milliseconds), not in the future."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw) / 1000 if raw > 1e11 else float(raw)
    if not math.isfinite(value) or value <= 0 or value > now + 86400:
        return None
    return value


def _rows(db: sqlite3.Connection, part: str, query: str) -> list[sqlite3.Row | tuple[Any, ...]]:
    """The rows a part of the backfill reads, or none if the table is not as expected."""
    try:
        return db.execute(query).fetchall()
    except sqlite3.Error:
        logger.warning("reading events backfill: %s skipped", part, exc_info=True)
        return []


def backfill_opened_and_marked(db: sqlite3.Connection) -> dict[str, int]:
    """Version 6: what the library already shows was read, from before opening a document was
    recorded. Each document's last opening (only the last was ever kept, so earlier days stay
    unknown), the reader's own highlights and the grades, each at its own time. Highlights whose
    origin is unclear are left out: imported from Zotero, made by a model, or a purple one that
    may be a 留 translation from before those were marked. 朱批 are left out too: one the reader
    made and one adopted from 审读 look the same.

    Never stops the library from opening: a row with a missing, malformed or future time, or for
    a document no longer there, is skipped; any other failure undoes only this backfill."""
    added = {"open": 0, "highlight": 0, "grade": 0}
    now = time.time()
    db.execute("SAVEPOINT reading_events_backfill_v6")
    try:
        papers: set[str] = set()
        for ident, payload in _rows(db, "opened documents", "SELECT id, payload FROM papers"):
            try:
                paper = json.loads(payload) if isinstance(payload, (str, bytes)) else None
                pid = str(ident) if ident is not None else ""
                if not pid:
                    continue
                papers.add(pid)
                when = (
                    _moment(paper.get("last_opened_at"), now) if isinstance(paper, dict) else None
                )
                if when is not None:
                    added["open"] += record(db, "open", pid, [local_date(when)], at=when)
            except (ValueError, TypeError, OverflowError, OSError):
                continue

        glossed = {
            (str(row[0]), str(row[1]))
            for row in _rows(
                db,
                "kept translations",
                "SELECT paper_id, object_id FROM reading_events WHERE kind = 'gloss'",
            )
        }
        for hid, paper_id, color, locator_json, updated in _rows(
            db,
            "highlights",
            "SELECT h.id, ms.material_id, h.color, h.locator_json, h.updated_at"
            " FROM highlights h JOIN material_snapshots ms ON ms.id = h.snapshot_id",
        ):
            try:
                hid, paper_id = str(hid or ""), str(paper_id or "")
                when = _moment(updated, now)
                if not hid or paper_id not in papers or when is None:
                    continue
                if hid.startswith("zotero-") or (paper_id, hid) in glossed:
                    continue
                if str(color or "").lower() == GLOSS_COLOR:
                    continue
                locator = json.loads(locator_json)
                if not isinstance(locator, dict):
                    continue
                entity = locator.get("entity")
                if isinstance(entity, dict) and entity.get("annotator_id", "local") != "local":
                    continue
                added["highlight"] += record(db, "highlight", paper_id, [hid], at=when)
            except (ValueError, TypeError, OverflowError):
                continue

        for paper_id, updated in _rows(
            db, "grades", "SELECT paper_id, updated_at FROM paper_verdicts"
        ):
            pid, when = str(paper_id or ""), _moment(updated, now)
            if pid in papers and when is not None:
                added["grade"] += record(db, "grade", pid, [pid], at=when)
    except Exception:  # an upgrade must never keep the library from opening
        logger.warning("reading events backfill (version 6) was undone", exc_info=True)
        db.execute("ROLLBACK TO reading_events_backfill_v6")
        added = {"open": 0, "highlight": 0, "grade": 0}
    db.execute("RELEASE reading_events_backfill_v6")
    return added
