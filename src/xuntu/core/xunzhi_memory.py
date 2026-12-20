"""寻之's memory: a small, capped table of what it has brought back to the reader.

One row per thing remembered, as a kind, a key and a little JSON, so later kinds (words the reader
uses, standards they care about) fit without new columns. For now there is one kind, `quote`: a
passage the reader wrote, keyed by where it lives. A row never holds the passage itself; it is read
from its place each time, so an edited or deleted note is shown, or not, as it now is.

It stays on this machine: neither what was brought back nor 「不再提」 goes into bundles or syncs,
and 「清空它的记性」 clears only this machine's.
"""

from __future__ import annotations

import sqlite3
import time

MEMORY_LIMIT = 300  # rows brought back; past it the longest-unmentioned are forgotten. Muted
# rows (「不再提」) are never forgotten: forgetting one would bring its passage back.
QUOTE = "quote"

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS xunzhi_memory (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    paper_id TEXT NOT NULL DEFAULT '',
    muted INTEGER NOT NULL DEFAULT 0,
    mentioned INTEGER NOT NULL DEFAULT 0,
    mentioned_at REAL NOT NULL DEFAULT 0,
    data_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (kind, key)
)
"""


def forget_beyond_limit(db: sqlite3.Connection, limit: int = MEMORY_LIMIT) -> int:
    """Past the limit, forget the rows brought back longest ago. Muted rows are never forgotten."""
    over = db.execute("SELECT COUNT(*) FROM xunzhi_memory WHERE muted = 0").fetchone()[0] - limit
    if over <= 0:
        return 0
    db.execute(
        """
        DELETE FROM xunzhi_memory WHERE rowid IN (
            SELECT rowid FROM xunzhi_memory WHERE muted = 0
            ORDER BY mentioned_at ASC, key ASC LIMIT ?
        )
        """,
        (over,),
    )
    return over


def mention(db: sqlite3.Connection, kind: str, key: str, paper_id: str, at: float | None = None):
    """Remember that this was brought back once more, now."""
    db.execute(
        """
        INSERT INTO xunzhi_memory (kind, key, paper_id, mentioned, mentioned_at)
        VALUES (?, ?, ?, 1, ?)
        ON CONFLICT(kind, key) DO UPDATE SET
            mentioned = xunzhi_memory.mentioned + 1, mentioned_at = excluded.mentioned_at
        """,
        (kind, key, paper_id, time.time() if at is None else at),
    )
    forget_beyond_limit(db)


def mute(db: sqlite3.Connection, kind: str, key: str, paper_id: str) -> None:
    """「不再提」: never bring this back again."""
    db.execute(
        """
        INSERT INTO xunzhi_memory (kind, key, paper_id, muted) VALUES (?, ?, ?, 1)
        ON CONFLICT(kind, key) DO UPDATE SET muted = 1
        """,
        (kind, key, paper_id),
    )
    forget_beyond_limit(db)


def clear(db: sqlite3.Connection) -> int:
    """「清空它的记性」: forget all of it, on this machine. No note or comment is touched."""
    return db.execute("DELETE FROM xunzhi_memory").rowcount
