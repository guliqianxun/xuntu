"""What became of the saves an open page numbered (#80): one row per page and thing it saves.

A page that hears no answer to a save cannot tell whether it was written. It names every save, by
its own random id and a number that only goes up, and the server notes in the write's own
transaction which one it took, when, and what it had to say. The page then asks. A save that has
not come by the time it is asked about is closed: it changes nothing if it comes after all.

Only a page's latest save is kept, since a page has one save out at a time. A row means something
only on the machine that took the saves, so they are in no bundle and no sync.

The columns, and why there are two times:

- `seq`: the order rows were written in, the only thing cleaning goes by. The clock can be wrong by
  years.
- `n`: the latest number written or closed; `closed`: it was closed, so not written.
- `written_at`: when this page last really wrote. Every later save of the same thing gets a later
  time, so that one time names one save. Closing a number leaves it: the save before was written
  all the same.
- `changed_at`: when this page last changed anything. The list of canvases goes by it, to show that
  something was deleted. It is not `written_at`: a save that met only conflicts was taken, and has
  its time, but nothing was changed.
- `outcome_json`: what was said of `n`; {} when it was closed. A caller may keep more in it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, NamedTuple

#: Pages remembered, all things together. A row is needed no longer than its page is open.
KEEP = 10_000

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS save_receipts (
    seq INTEGER PRIMARY KEY,
    scope TEXT NOT NULL,
    page TEXT NOT NULL,
    n INTEGER NOT NULL,
    closed INTEGER NOT NULL DEFAULT 0,
    written_at REAL,
    changed_at REAL,
    outcome_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (scope, page)
)
"""


class Receipt(NamedTuple):
    n: int
    #: When `n` was written; None when it was closed.
    written_at: float | None
    said: dict[str, Any]


def find(db: sqlite3.Connection, scope: str, page: str) -> Receipt | None:
    """The latest save of this page that was written or closed. None: none was, or its row is gone,
    which is taken for the same (cleaned away, or the thing deleted and imported again: rare)."""
    row = db.execute(
        "SELECT n, closed, written_at, outcome_json FROM save_receipts"
        " WHERE scope = ? AND page = ?",
        (scope, page),
    ).fetchone()
    if row is None:
        return None
    return Receipt(int(row[0]), None if row[1] else float(row[2]), json.loads(row[3]))


def record(
    db: sqlite3.Connection,
    scope: str,
    page: str,
    n: int,
    written_at: float,
    changed: bool,
    said: dict[str, Any],
) -> None:
    """Save `n` was taken, in the caller's transaction. `changed`: something is not as it was."""
    _put(db, scope, page, n, 0, written_at, written_at if changed else None, said)


def close(db: sqlite3.Connection, scope: str, page: str, n: int) -> None:
    """Save `n` has not come, and will not be taken any more."""
    _put(db, scope, page, n, 1, None, None, {})


def _put(
    db: sqlite3.Connection,
    scope: str,
    page: str,
    n: int,
    closed: int,
    written_at: float | None,
    changed_at: float | None,
    said: dict[str, Any],
) -> None:
    """In place of the page's row, as the newest. A time that is not given stays as it was."""
    db.execute(
        "INSERT OR REPLACE INTO save_receipts"
        " (scope, page, n, closed, written_at, changed_at, outcome_json)"
        " SELECT :scope, :page, :n, :closed, COALESCE(:written_at, MAX(written_at)),"
        " COALESCE(:changed_at, MAX(changed_at)), :said"
        " FROM save_receipts WHERE scope = :scope AND page = :page",
        {
            "scope": scope,
            "page": page,
            "n": n,
            "closed": closed,
            "written_at": written_at,
            "changed_at": changed_at,
            "said": json.dumps(said, ensure_ascii=False),
        },
    )
    db.execute(
        "DELETE FROM save_receipts WHERE seq <= ("
        "SELECT seq FROM save_receipts ORDER BY seq DESC LIMIT 1 OFFSET ?)",
        (KEEP,),
    )


def last_written(db: sqlite3.Connection, scope: str, before: float) -> float | None:
    """The time of the latest save of this thing, leaving out times from `before` on."""
    row = db.execute(
        "SELECT MAX(written_at) FROM save_receipts WHERE scope = ? AND written_at < ?",
        (scope, before),
    ).fetchone()
    return None if row[0] is None else float(row[0])


def forget(db: sqlite3.Connection, scope: str) -> None:
    """The thing is gone, and what was said of its saves with it."""
    db.execute("DELETE FROM save_receipts WHERE scope = ?", (scope,))
