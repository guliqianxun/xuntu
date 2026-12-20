"""「足迹」: the cart 寻之 pulls, loaded with the documents the reader has read. Read-only, from
`reading_events` (what was recorded, and when) and the reader's own categories.

No points and no levels: what shows growth is how many books are on the cart. A document is on
the cart once anything about it was recorded; how deep it was read decides its spine. What is
recorded and what is not is decided where it is written (`xuntu.core.reading_events`).
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from xuntu.core.reading_time import DAY_SECONDS
from xuntu.library.paper_hierarchy import table_exists

# All the thresholds live here.
CART_SIZES = ((0, "small"), (6, "large"), (30, "library"))  # (from this many books, cart)
ROAD_WEEKS = 12  # the road behind the cart: this week and the eleven before it
RESTING_DAYS = 7
KINDS = ("open", "highlight", "note", "anchor", "synthesis", "grade")


def cart_for(books: int) -> str:
    size = CART_SIZES[0][1]
    for start, name in CART_SIZES:
        if books >= start:
            size = name
    return size


def depth_of(counts: dict[str, int]) -> str:
    """How far a document was read: 读过 (opened, highlighted or graded only), 记过 (a note of
    the reader's own or a locked source), or 写了综合判断."""
    if counts.get("synthesis"):
        return "synthesized"
    if counts.get("note") or counts.get("anchor"):
        return "noted"
    return "read"


def local_day(ts: float, tz: timezone) -> date:
    return datetime.fromtimestamp(ts, tz).date()


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


@dataclass(frozen=True)
class Event:
    kind: str
    paper_id: str
    ts: float


@dataclass(frozen=True)
class Shelf:
    """One of the reader's own categories, as the sidebar's tree has it: where it sits, the
    documents filed directly in it (its books are listed only there) and, as the sidebar counts,
    how many documents it holds with its subcategories."""

    id: str
    parent_id: str | None
    name: str
    path: str
    paper_ids: frozenset[str]
    total: int


@dataclass
class Library:
    events: list[Event]
    titles: dict[str, str]
    parents: dict[str, str]  # child document -> the document it is attached to
    shelves: list[Shelf]
    unfiled: frozenset[str]  # top-level documents filed in none of the reader's categories
    # Seconds read (`reading_time`), by document and the reader's local day, every machine's
    # count added; and when this library began counting, None before schema 7.
    seconds: dict[tuple[str, str], int] = field(default_factory=dict)
    timed_from: float | None = None


def read_library(db: sqlite3.Connection) -> Library:
    events: list[Event] = []
    if table_exists(db, "reading_events"):
        events = [
            Event(str(row[0]), str(row[1]), float(row[2]))
            for row in db.execute("SELECT kind, paper_id, created_at FROM reading_events")
            if str(row[0]) in KINDS
        ]
    seconds: dict[tuple[str, str], int] = defaultdict(int)
    timed_from: float | None = None
    if table_exists(db, "reading_time") and table_exists(db, "reading_time_origin"):
        for pid, day, count in db.execute("SELECT paper_id, day, seconds FROM reading_time"):
            seconds[str(pid), str(day)] += int(count)
        row = db.execute("SELECT started_at FROM reading_time_origin WHERE id = 1").fetchone()
        timed_from = float(row[0]) if row else None
    titles: dict[str, str] = {}
    parents: dict[str, str] = {}
    for row in db.execute("SELECT id, payload FROM papers"):
        try:
            paper = json.loads(row[1])
        except ValueError:
            continue
        pid = str(row[0])
        titles[pid] = str(paper.get("title") or pid)
        parent = paper.get("parent_paper_id")
        if isinstance(parent, str) and parent and parent != pid:
            parents[pid] = parent
    parents = {child: parent for child, parent in parents.items() if parent in titles}

    # The categories of 「我的分类」: local ones, with the path the sidebar shows.
    shelves: list[Shelf] = []
    filed: set[str] = set()
    if table_exists(db, "collections") and table_exists(db, "local_memberships"):
        rows = db.execute(
            "SELECT id, name, parent_id FROM collections WHERE source = 'local'"
        ).fetchall()
        by_id = {str(r[0]): (str(r[1]), r[2]) for r in rows}
        members: dict[str, set[str]] = defaultdict(set)
        for pid, cid in db.execute("SELECT paper_id, collection_id FROM local_memberships"):
            if str(cid) in by_id and str(pid) in titles:
                members[str(cid)].add(str(pid))
                filed.add(str(pid))

        def lineage(cid: str) -> list[str]:
            """The category and its ancestors, nearest first."""
            chain: list[str] = []
            while cid in by_id and cid not in chain:
                chain.append(cid)
                parent = by_id[cid][1]
                cid = str(parent) if parent else ""
            return chain

        held: dict[str, set[str]] = defaultdict(set)  # with subcategories, as the sidebar counts
        for cid, pids in members.items():
            for ancestor in lineage(cid):
                held[ancestor] |= pids

        def parent_of(cid: str) -> str | None:
            parent = by_id[cid][1]
            return str(parent) if parent and str(parent) in by_id else None

        def path(cid: str) -> str:
            return " / ".join(by_id[ident][0] for ident in reversed(lineage(cid)))

        shelves = [
            Shelf(
                cid,
                parent_of(cid),
                by_id[cid][0],
                path(cid),
                frozenset(members.get(cid, set())),
                len(held.get(cid, set())),
            )
            for cid in sorted(by_id, key=lambda ident: (path(ident), ident))
        ]
    # As the sidebar's 「未加入我的分类」: top-level documents, none of their attachments filed.
    family_filed = {parents.get(pid, pid) for pid in filed}
    unfiled = frozenset(pid for pid in titles if pid not in parents and pid not in family_filed)
    return Library(events, titles, parents, shelves, unfiled, dict(seconds), timed_from)


def build_footprints(lib: Library, *, now: float, tz_offset_minutes: int) -> dict[str, Any]:
    tz = timezone(timedelta(minutes=-tz_offset_minutes))
    today = local_day(now, tz)
    this_monday = week_start(today)
    events = [item for item in lib.events if item.paper_id in lib.titles]
    read_days = {local_day(item.ts, tz) for item in events}
    # Seconds by day and by book; a document's day never more than a day, however many machines.
    day_seconds: dict[str, int] = defaultdict(int)
    book_seconds: dict[str, int] = defaultdict(int)
    for (pid, day_text), count in lib.seconds.items():
        if pid in lib.titles and count > 0:
            count = min(count, DAY_SECONDS)
            day_seconds[day_text] += count
            book_seconds[pid] += count
    # Counting began the day this library was upgraded, or earlier on a machine synced from.
    timed_days = [day_text for day_text in day_seconds]
    if lib.timed_from is not None:
        timed_days.append(local_day(lib.timed_from, tz).isoformat())
    timed_since = min(timed_days) if timed_days else None

    # The books: one per document with anything recorded, most recently read first.
    counts: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(KINDS, 0))
    first: dict[str, float] = {}
    last: dict[str, float] = {}
    days: dict[str, set[date]] = defaultdict(set)  # the local days anything was recorded
    for item in events:
        counts[item.paper_id][item.kind] += 1
        first[item.paper_id] = min(first.get(item.paper_id, item.ts), item.ts)
        last[item.paper_id] = max(last.get(item.paper_id, item.ts), item.ts)
        days[item.paper_id].add(local_day(item.ts, tz))
    books: list[dict[str, Any]] = [
        {
            "id": pid,
            "title": lib.titles[pid],
            "first_at": first[pid],
            "last_at": last[pid],
            "counts": counts[pid],
            "days": len(days[pid]),
            "depth": depth_of(counts[pid]),
            "seconds": book_seconds.get(pid, 0),
        }
        for pid in sorted(counts, key=lambda ident: last[ident], reverse=True)
    ]

    # The shelves: each category with the books filed directly in it; a book in two categories
    # is on both, and never again on their parents.
    # An attachment sits wherever the document it belongs to sits.
    def shelf_ids(paper_ids: frozenset[str]) -> list[str]:
        return [
            book["id"]
            for book in books
            if book["id"] in paper_ids or lib.parents.get(book["id"]) in paper_ids
        ]

    shelves = [
        {
            "id": shelf.id,
            "parent_id": shelf.parent_id,
            "name": shelf.name,
            "path": shelf.path,
            "total": shelf.total,
            "books": shelf_ids(shelf.paper_ids),
        }
        for shelf in lib.shelves
    ]
    shelves.append(
        {
            "id": None,
            "parent_id": None,
            "name": "未归类",
            "path": "未归类",
            "total": len(lib.unfiled),
            "books": shelf_ids(lib.unfiled),
        }
    )

    # The road: each day of the last twelve weeks, Monday first.
    start = this_monday - timedelta(weeks=ROAD_WEEKS - 1)
    road_days = [start + timedelta(days=offset) for offset in range(ROAD_WEEKS * 7)]

    # By week, newest first, for the 「按时间」 view.
    per_week: dict[date, dict[str, dict[str, Any]]] = defaultdict(dict)
    week_days: dict[tuple[date, str], set[date]] = defaultdict(set)
    for item in sorted(events, key=lambda ev: ev.ts, reverse=True):
        day = local_day(item.ts, tz)
        monday = week_start(day)
        if not start <= monday <= this_monday:
            continue
        entry = per_week[monday].setdefault(
            item.paper_id,
            {
                "id": item.paper_id,
                "title": lib.titles[item.paper_id],
                "counts": dict.fromkeys(KINDS, 0),
                "days": 0,
            },
        )
        entry["counts"][item.kind] += 1
        week_days[monday, item.paper_id].add(day)
        entry["days"] = len(week_days[monday, item.paper_id])

    def week_read_days(monday: date) -> int:
        return sum(1 for offset in range(7) if monday + timedelta(days=offset) in read_days)

    weeks = [
        {
            "start": (monday := this_monday - timedelta(weeks=back)).isoformat(),
            "end": (monday + timedelta(days=6)).isoformat(),
            "read_days": week_read_days(monday),
            "papers": list(per_week.get(monday, {}).values()),
        }
        for back in range(ROAD_WEEKS)
    ]

    depths = {
        name: sum(1 for book in books if book["depth"] == name)
        for name in ("read", "noted", "synthesized")
    }
    return {
        "today": today.isoformat(),
        "cart": {"size": cart_for(len(books)), "books": len(books), "depths": depths},
        "books": books,
        "shelves": shelves,
        "road": {
            "days": [
                {
                    "date": day.isoformat(),
                    "read": day in read_days,
                    "seconds": day_seconds.get(day.isoformat(), 0),
                }
                for day in road_days
            ],
            "read_days": sum(1 for day in road_days if day in read_days),
        },
        "this_week": {
            "read_days": week_read_days(this_monday),
            "seconds": sum(
                day_seconds.get((this_monday + timedelta(days=offset)).isoformat(), 0)
                for offset in range(7)
            ),
        },
        "timed_since": timed_since,
        "weeks": weeks,
        "resting": not any(
            today - timedelta(days=offset) in read_days for offset in range(RESTING_DAYS)
        ),
    }
