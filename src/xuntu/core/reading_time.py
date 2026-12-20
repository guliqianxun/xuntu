"""Reading time: how long the reader actually read each document, per local day.

The reader counts it (`apps/web/src/reader/reading-time.ts`): only while a document is open in a
reader, the page is in front and something was done in the last five minutes. It reports the
seconds every half minute; this module only adds them up. No sessions, no timeline: one row per
document, reader's local day and library that counted it.

`origin` is the library that counted the seconds, a random id made once per library by schema
migration 7 (`reading_time_origin`). Syncing and bundles carry every origin's rows and keep the
larger of two counts for the same origin, so the same half hour never counts twice and what two
machines read each on their own adds up. A library copied as a whole file (not through a bundle)
keeps the same origin as the one it was copied from: what those two count is then merged as
one machine's, so the larger count wins instead of the sum.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from datetime import time as day_time

from xuntu.core import reading_events

#: The most one report may carry: the reader keeps at most ten minutes it could not send.
MAX_REPORT_SECONDS = 600
DAY_SECONDS = 86400

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS reading_time (
    paper_id TEXT NOT NULL,
    day TEXT NOT NULL,
    origin TEXT NOT NULL,
    seconds INTEGER NOT NULL CHECK(seconds >= 0 AND seconds <= 86400),
    PRIMARY KEY (paper_id, day, origin)
)
"""
CREATE_ORIGIN = """
CREATE TABLE IF NOT EXISTS reading_time_origin (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    origin TEXT NOT NULL,
    started_at REAL NOT NULL
)
"""


def create(db: sqlite3.Connection) -> None:
    """Schema migration 7: the table, and this library's origin with the time counting began."""
    db.execute(CREATE_TABLE)
    db.execute(CREATE_ORIGIN)
    db.execute(
        "INSERT OR IGNORE INTO reading_time_origin (id, origin, started_at) VALUES (1, ?, ?)",
        (uuid.uuid4().hex, time.time()),
    )


def origin(db: sqlite3.Connection) -> tuple[str, float]:
    row = db.execute("SELECT origin, started_at FROM reading_time_origin WHERE id = 1").fetchone()
    return str(row[0]), float(row[1])


#: How far back a report may name its day: a laptop shut over a long weekend still counts.
MAX_REPORT_AGE_DAYS = 7


class TooOld(ValueError):
    """A report for a day further back than `MAX_REPORT_AGE_DAYS`: refused, never put on today."""


def reading_day(reported: str | None, *, now: float, tz_offset: int | None) -> tuple[str, float]:
    """The reader's date a report is for, and the moment its `open` is recorded at. The reader
    names the day of the action the time belongs to (a machine that slept, a report sent after
    midnight or days later). A day in the last week is believed; an older one is refused
    (`TooOld`), since putting it on today would leave a hoofprint on a day not read. A day still
    to come (clocks a little apart), none, or one that is not a date counts as today. A past
    day's `open` is put at its last second, so it lands on that day and no other."""
    today = date.fromisoformat(reading_events.local_date(now, tz_offset))
    try:
        asked = date.fromisoformat(reported) if reported and len(reported) == 10 else today
    except ValueError:
        asked = today
    if asked >= today:
        return today.isoformat(), now
    if asked < today - timedelta(days=MAX_REPORT_AGE_DAYS):
        raise TooOld(asked.isoformat())
    tz = timezone(timedelta(minutes=-tz_offset)) if tz_offset is not None else None
    end = datetime.combine(asked + timedelta(days=1), day_time(), tz).timestamp() - 1
    return asked.isoformat(), end


def add(db: sqlite3.Connection, paper_id: str, seconds: int, *, day: str, opened_at: float) -> int:
    """Add a report to the document's day (from `reading_day`), never past a day in all, and
    record the day as read. Returns the day's total. Commits with the caller's transaction."""
    mine, _ = origin(db)
    (total,) = db.execute(
        "SELECT COALESCE(SUM(seconds), 0) FROM reading_time WHERE paper_id = ? AND day = ?",
        (paper_id, day),
    ).fetchone()
    gained = max(0, min(seconds, DAY_SECONDS - int(total)))
    if gained:
        db.execute(
            "INSERT INTO reading_time (paper_id, day, origin, seconds) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(paper_id, day, origin) DO UPDATE SET"
            " seconds = MIN(?, reading_time.seconds + excluded.seconds)",
            (paper_id, day, mine, gained, DAY_SECONDS),
        )
    # A day read on is a day on the road, also when it is read on past midnight.
    reading_events.record(db, "open", paper_id, [day], at=opened_at)
    return int(total) + gained


def merge(db: sqlite3.Connection, row: dict[str, object]) -> None:
    """One row from a bundle or a peer: the larger count of the same origin wins. Each origin's
    row is capped at a day, not the day's total across origins: capping the total here would make
    the result depend on the order rows arrive in. The total is capped where it is shown
    (`footprints`), and `add` never adds past it."""
    paper_id, day, source, seconds = (row.get(k) for k in ("paper_id", "day", "origin", "seconds"))
    if not (isinstance(paper_id, str) and isinstance(source, str) and source):
        return
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        return
    try:
        day = date.fromisoformat(str(day)).isoformat()
    except ValueError:
        return
    db.execute(
        "INSERT INTO reading_time (paper_id, day, origin, seconds) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(paper_id, day, origin) DO UPDATE SET"
        " seconds = MAX(reading_time.seconds, excluded.seconds)",
        (paper_id, day, source, max(0, min(seconds, DAY_SECONDS))),
    )
