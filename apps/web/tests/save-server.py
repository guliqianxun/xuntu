"""The real saving of a canvas, a line of JSON for each request (`save-server.mjs` starts it).

Everything is in memory; nothing is read from or written to a data directory.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from typing import Any

from xuntu.core import save_receipts
from xuntu.core.errors import DomainError
from xuntu.knowledge import topic_spaces

db = sqlite3.connect(":memory:", isolation_level=None)
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys = ON")
db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT)")
db.execute("CREATE TABLE collections (id TEXT PRIMARY KEY)")
topic_spaces.create(db)
db.execute(save_receipts.CREATE_TABLE)


def put(space: dict[str, Any], limits: dict[str, int]) -> dict[str, Any]:
    """A canvas under the id it comes with; its rows get new times."""
    for table, name in (("frames", "FRAMES"), ("items", "ITEMS"), ("edges", "EDGES")):
        setattr(topic_spaces, f"MAX_{name}", limits.get(table, 1_000_000))
    ident = topic_spaces.create_space(db, space["title"], None, {})
    db.execute("UPDATE topic_spaces SET id = ? WHERE id = ?", (space["id"], ident))
    rows = {table: {"upsert": space.get(table, [])} for table in ("frames", "items", "edges")}
    topic_spaces.save(db, space["id"], topic_spaces._parse(topic_spaces.Patch, rows))
    return {}


def answer(method: str, path: str, body: Any) -> Any:
    _, _, space, more = (*path.split("/", 3), "", "")[:4]
    if not space:
        return {"items": topic_spaces.list_spaces(db, None)}
    if method == "PATCH":
        return topic_spaces.save(db, space, topic_spaces._parse(topic_spaces.Patch, body))
    if more == "saves/settle":
        return topic_spaces.settle(db, space, topic_spaces._parse(topic_spaces.SaveRef, body))
    if method == "DELETE":
        db.execute("DELETE FROM topic_spaces WHERE id = ?", (space,))
        return {"deleted": space}
    return topic_spaces.read_space(db, space)


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    for line in sys.stdin:
        method, path, body = json.loads(line)
        db.execute("BEGIN IMMEDIATE")
        try:
            done = put(path, body) if method == "put" else answer(method, path, body)
            db.execute("COMMIT")
            out = {"status": 200, "body": done}
        except DomainError as error:
            db.execute("ROLLBACK")
            out = {"status": error.status, "body": {"detail": str(error), **error.more}}
        print(json.dumps(out, ensure_ascii=False), flush=True)


main()
