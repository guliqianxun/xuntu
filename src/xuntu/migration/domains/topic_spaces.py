"""Topic canvases (#51): the canvases, their frames, cards and lines.

Each row merges on its own, as a highlight does: missing here is added, newer in the bundle
replaces, newer here (or as new) stays. Nothing is deleted by a merge, so a canvas, frame, card or
line deleted here comes back with a bundle that still has it; the owner chose row-by-row tables
knowing this (2026-12-20).

A row that does not read back (wrong type, unknown kind, a number that is not finite, a canvas or
card it hangs on that is not here) is left out and counted in one warning; a row dated more than a
day ahead of this machine's clock is left out and counted in another, which names the clocks. A
card whose frame is not here comes in as it is, so that both machines have it in the frame when that
comes back. A line that does not show, a card at one of its ends being deleted, is not in a bundle
and takes no room here. A canvas already at its limit takes no more rows from the bundle, so it can
still be saved from the canvas page.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import Counter
from typing import Any

from pydantic import ValidationError

from xuntu.knowledge import topic_spaces as canvas
from xuntu.migration.common import Export, Merge, fetch_dicts

TABLES = tuple(canvas.TABLES)  # canvases first: the other rows hang on them
#: How far ahead of this machine's clock a row's time may be. Two clocks some hours apart still
#: merge; a row dated years ahead would win every merge after it and head every list.
FUTURE_SLACK = 24 * 60 * 60


def ensure(db: sqlite3.Connection) -> None:
    canvas.create(db)


def export(db: sqlite3.Connection, export: Export) -> None:
    for table in TABLES:
        export.tables[table] = fetch_dicts(
            db, table, "id" if table == "topic_spaces" else "space_id, id"
        )
    # A line that does not show stays here: the other side could not read it (`_merge_row`).
    if export.tables["topic_space_edges"]:
        shown = db.execute(f"SELECT * FROM {canvas.SHOWN_LINES} ORDER BY space_id, id")
        export.tables["topic_space_edges"] = [dict(row) for row in shown]


def _finite_json(text: Any) -> Any:
    def refuse(literal: str) -> float:
        raise ValueError(literal)

    def finite(literal: str) -> float:
        value = float(literal)
        return value if math.isfinite(value) else refuse(literal)

    if not isinstance(text, str):
        raise ValueError("not JSON text")
    return json.loads(text, parse_constant=refuse, parse_float=finite)


def _read(table: str, raw: Any) -> dict[str, Any] | None:
    """A bundle's row as this version would store it, or None when it cannot be right."""
    model, json_columns = canvas.TABLES[table]
    if not isinstance(raw, dict):
        return None
    try:
        times = raw["created_at"], raw["updated_at"]
        if any(isinstance(t, bool) or not isinstance(t, int | float) for t in times):
            return None
        if not all(math.isfinite(t) for t in times):
            return None
        fields = {
            name: _finite_json(raw[json_columns[name]]) if name in json_columns else raw[name]
            for name in model.model_fields
            if (json_columns.get(name) or name) in raw
        }
        row = canvas.to_columns(model.model_validate(fields))
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError, ValidationError):
        return None
    if table != "topic_spaces":
        if not isinstance(raw.get("space_id"), str):
            return None
        row["space_id"] = raw["space_id"]
    return {**row, "created_at": float(times[0]), "updated_at": float(times[1])}


def _ahead(raw: Any) -> bool:
    """A row dated more than FUTURE_SLACK ahead of this machine's clock: told apart from rows that
    do not read, because the cure is a clock, not the bundle."""
    if not isinstance(raw, dict):
        return False
    latest = time.time() + FUTURE_SLACK
    return any(
        not isinstance(t, bool)
        and (isinstance(t, int) or (isinstance(t, float) and math.isfinite(t)))
        and t > latest
        for t in (raw.get("created_at"), raw.get("updated_at"))
    )


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    unreadable = ahead = 0
    full: Counter[tuple[str, str]] = Counter()
    spaces = {row[0] for row in db.execute("SELECT id FROM topic_spaces")}
    for table in TABLES:
        for raw in merge.tables.get(table) or []:
            if _ahead(raw):
                ahead += 1
                continue
            row = _read(table, raw)
            if row is None or (table != "topic_spaces" and row["space_id"] not in spaces):
                unreadable += 1
                continue
            outcome = _merge_row(db, table, row)
            if outcome == "unreadable":
                unreadable += 1
            elif outcome == "full":
                full[(table, row["space_id"])] += 1
            elif table == "topic_spaces":
                spaces.add(row["id"])
    if unreadable:
        merge.warnings.append(f"专题画布：有 {unreadable} 行读不出来，没有导入")
    if ahead:
        merge.warnings.append(
            f"专题画布：有 {ahead} 行的时间比本机时钟晚一天以上，没有导入，请检查两台机器的时钟是否准确"
        )
    for (table, space_id), count in sorted(full.items()):
        title = db.execute("SELECT title FROM topic_spaces WHERE id = ?", (space_id,)).fetchone()
        merge.warnings.append(canvas.LIMITS[table][2].format(title[0], count))


def _merge_row(db: sqlite3.Connection, table: str, row: dict[str, Any]) -> str:
    key = (
        {"id": row["id"]}
        if table == "topic_spaces"
        else {"space_id": row["space_id"], "id": row["id"]}
    )
    where = " AND ".join(f"{column} = ?" for column in key)
    here = db.execute(f"SELECT * FROM {table} WHERE {where}", list(key.values())).fetchone()
    if table != "topic_spaces":
        space_id = row["space_id"]
        if table == "topic_space_edges":
            ends = db.execute(
                "SELECT COUNT(*) FROM topic_space_items WHERE space_id = ? AND id IN (?, ?)",
                (space_id, row["from_item_id"], row["to_item_id"]),
            ).fetchone()[0]
            if ends != 2:
                return "unreadable"
        if here is None:
            # All of them first: which lines show is slow to ask for every row of a full canvas.
            counts = (
                db.execute(
                    f"SELECT COUNT(*) FROM {source} WHERE space_id = ?", (space_id,)
                ).fetchone()[0]
                for source in (table, canvas.counted(table))
            )
            if all(count >= canvas.limit(table) for count in counts):
                return "full"
    if here is not None:
        if row["updated_at"] <= here["updated_at"]:
            return "kept"
        row["created_at"] = here["created_at"]
    columns = list(row)
    db.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"
        if here is None
        else f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in columns)} WHERE {where}",
        list(row.values()) if here is None else [*row.values(), *key.values()],
    )
    return "merged"
