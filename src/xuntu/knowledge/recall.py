"""寻之 brings back something the reader once wrote, word for word. No model, nothing generated.

What it may quote, and how each is told apart (all read live from where it lives):

- a note in 「笔记」 (`guide.inbox` of a non-example guide); not 寻之's drafts (`ai-inbox-`);
  notes imported from Zotero (`zotero_note_`) count, marked as Zotero's;
- a paper's 综合判断 (`material_overviews.recall`);
- a comment on a highlight (`highlights.comment`): not those of a model or a legacy pre-annotator
  (the entity's `annotator_id` is not `local`), not a 留 translation (a `gloss` reading event; and
  before those were marked, a purple highlight with no reading event at all), Zotero's own
  (`zotero-` ids) counted as Zotero's;
- what a 朱批 says (`paper_problems.note`), only where the reader marked it themselves (a reading
  event): an adopted 审读 candidate's note was written by the model;
- the reason given with a grade (`paper_verdicts.reason`).

Never the paper's own text, quoted passages, examples, or anything shorter than eight characters.
A passage is quoted only a week after it was written. Reading never writes; showing one does
(`xunzhi_memory`), through its own endpoint.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core import xunzhi_memory
from xuntu.core.errors import NotFound
from xuntu.core.reading_events import GLOSS_COLOR, is_readers_note, note_time
from xuntu.library.paper_hierarchy import table_exists

MIN_CHARS = 8
MIN_AGE_DAYS = 7
SHOWN = 12  # candidates sent at a time, for 「换一条」
# Seconds between a 朱批's creation and its reading event, both written by one request.
PROBLEM_RECORD_SLACK = 60
ZOTERO_NOTE = "zotero_note_"


@dataclass(frozen=True)
class Quote:
    key: str
    source: str  # note | synthesis | comment | problem | verdict
    zotero: bool
    paper_id: str
    text: str
    written_at: float
    page: int | None = None
    block: str | None = None


def _page(locator: dict[str, Any]) -> int | None:
    position = locator.get("position")
    if isinstance(position, dict) and isinstance(position.get("pageIndex"), int):
        return int(position["pageIndex"]) + 1
    return None


def collect(db: sqlite3.Connection) -> list[Quote]:
    """Everything the reader wrote that may be quoted, whatever its age or memory."""
    quotes: list[Quote] = []
    if table_exists(db, "material_overviews"):
        for paper_id, recall, guide_json, updated in db.execute(
            "SELECT material_id, recall, guide_json, updated_at FROM material_overviews"
            " WHERE COALESCE(example, 0) = 0"
        ):
            try:
                guide = json.loads(guide_json)
            except ValueError:
                continue
            if not isinstance(guide, dict) or guide.get("example") is True:
                continue
            if str(recall or "").strip():
                quotes.append(
                    Quote(f"synthesis:{paper_id}", "synthesis", False, paper_id, recall, updated)
                )
            for item in guide.get("inbox") or []:
                if not isinstance(item, dict):
                    continue
                ident = str(item.get("id") or "")
                zotero = ident.startswith(ZOTERO_NOTE)
                if not zotero and not is_readers_note(item):
                    continue  # 寻之's drafts, and empty ones
                body = str(item.get("body") or "")
                text = body if body.strip() else str(item.get("title") or "")
                source = item.get("source")
                page = source.get("page") if isinstance(source, dict) else None
                page = page if isinstance(page, int) else None
                quotes.append(
                    Quote(
                        f"note:{paper_id}:{ident}",
                        "note",
                        zotero,
                        paper_id,
                        text,
                        note_time(item, float(updated)),
                        page,
                    )
                )

    events: dict[tuple[str, str, str], float] = {}  # (kind, paper, object) -> when recorded
    if table_exists(db, "reading_events"):
        events = {
            (str(k), str(p), str(o)): float(t)
            for k, p, o, t in db.execute(
                "SELECT kind, paper_id, object_id, created_at FROM reading_events"
                " WHERE kind IN ('highlight', 'gloss')"
            )
        }
    if table_exists(db, "highlights") and table_exists(db, "material_snapshots"):
        for hid, paper_id, mark_type, color, comment, locator_json, updated in db.execute(
            """
            SELECT h.id, ms.material_id, h.mark_type, h.color, h.comment, h.locator_json,
                   h.updated_at
            FROM highlights h JOIN material_snapshots ms ON ms.id = h.snapshot_id
            WHERE trim(h.comment) != ''
            """
        ):
            try:
                locator = json.loads(locator_json)
            except ValueError:
                locator = {}
            zotero = str(hid).startswith("zotero-")
            entity = locator.get("entity") if isinstance(locator.get("entity"), dict) else {}
            if not zotero and entity and entity.get("annotator_id", "local") != "local":
                continue  # a model's or an older pre-annotator's
            if ("gloss", paper_id, hid) in events:
                continue
            recorded = ("highlight", paper_id, hid) in events
            if not zotero and not recorded and str(color).lower() == GLOSS_COLOR:
                continue  # maybe a 留 translation from before they were marked
            web = mark_type == "web_highlight"
            quotes.append(
                Quote(
                    f"comment:{paper_id}:{hid}",
                    "comment",
                    zotero,
                    paper_id,
                    comment,
                    float(updated),
                    None if web else _page(locator),
                    str(locator.get("blockId")) if web and locator.get("blockId") else None,
                )
            )
    if table_exists(db, "paper_problems"):
        for pid, paper_id, highlight_id, note, created in db.execute(
            "SELECT id, paper_id, highlight_id, note, created_at FROM paper_problems"
            " WHERE trim(note) != ''"
        ):
            # The reader's own 朱批 is recorded in the same request that makes it; one adopted from
            # 审读 (the model wrote it) is not, even on a highlight the reader once marked.
            marked = events.get(("highlight", paper_id, f"problem:{highlight_id}"))
            if marked is None or abs(float(created) - marked) > PROBLEM_RECORD_SLACK:
                continue
            quotes.append(
                Quote(f"problem:{paper_id}:{pid}", "problem", False, paper_id, note, created)
            )
    if table_exists(db, "paper_verdicts"):
        for paper_id, reason, updated in db.execute(
            "SELECT paper_id, reason, updated_at FROM paper_verdicts WHERE trim(reason) != ''"
        ):
            quotes.append(Quote(f"verdict:{paper_id}", "verdict", False, paper_id, reason, updated))
    return [quote for quote in quotes if len(quote.text.strip()) >= MIN_CHARS]


def _memory(db: sqlite3.Connection) -> dict[str, tuple[bool, int, float]]:
    if not table_exists(db, "xunzhi_memory"):
        return {}
    return {
        str(key): (bool(muted), int(mentioned), float(mentioned_at))
        for key, muted, mentioned, mentioned_at in db.execute(
            "SELECT key, muted, mentioned, mentioned_at FROM xunzhi_memory WHERE kind = ?",
            (xunzhi_memory.QUOTE,),
        )
    }


def _recent_categories(db: sqlite3.Connection) -> set[str]:
    """The reader's own categories of the document they read last."""
    if not (table_exists(db, "reading_events") and table_exists(db, "local_memberships")):
        return set()
    row = db.execute(
        "SELECT paper_id FROM reading_events WHERE kind != 'gloss' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return set()
    return {
        str(cid)
        for (cid,) in db.execute(
            "SELECT collection_id FROM local_memberships WHERE paper_id = ?", (row[0],)
        )
    }


def rank(
    quotes: list[Quote],
    memory: dict[str, tuple[bool, int, float]],
    categories_of: dict[str, set[str]],
    recent: set[str],
    *,
    today: date,
    tz: timezone,
    now: float,
) -> list[Quote]:
    """The order to bring them back in. What was brought back today comes first, so a day keeps one
    passage; then what was never brought back; then the rest, the one not seen for longest first.
    Within the last two, what was written in 寻途 comes before what came from Zotero, and after that
    the category being read now first. Ties go by the day's seed."""
    seed = today.isoformat()

    def order(quote: Quote) -> tuple[int, int, int, float, str]:
        _, mentioned, mentioned_at = memory.get(quote.key, (False, 0, 0.0))
        zotero = 1 if quote.zotero else 0  # what was written in 寻途 before Zotero's
        same = 0 if categories_of.get(quote.paper_id, set()) & recent else 1
        shuffle = hashlib.sha256(f"{seed}:{quote.key}".encode()).hexdigest()
        if mentioned and datetime.fromtimestamp(mentioned_at, tz).date() == today:
            return (0, 0, 0, -mentioned_at, shuffle)
        if not mentioned:
            return (1, zotero, same, 0.0, shuffle)
        return (2, zotero, same, mentioned_at, shuffle)

    eligible = [
        quote
        for quote in quotes
        if not memory.get(quote.key, (False, 0, 0.0))[0]
        and now - quote.written_at >= MIN_AGE_DAYS * 86400
    ]
    return sorted(eligible, key=order)


def recall(db: sqlite3.Connection, *, now: float, tz_offset_minutes: int, zotero: bool) -> dict:
    tz = timezone(timedelta(minutes=-tz_offset_minutes))
    today = datetime.fromtimestamp(now, tz).date()
    quotes = collect(db)
    memory = _memory(db)
    titles: dict[str, str] = {}
    for pid, payload in db.execute("SELECT id, payload FROM papers"):
        try:
            titles[str(pid)] = str(json.loads(payload).get("title") or pid)
        except ValueError:
            continue
    quotes = [quote for quote in quotes if quote.paper_id in titles]
    categories_of: dict[str, set[str]] = {}
    if table_exists(db, "local_memberships"):
        for pid, cid in db.execute("SELECT paper_id, collection_id FROM local_memberships"):
            categories_of.setdefault(str(pid), set()).add(str(cid))
    ranked = rank(
        [quote for quote in quotes if zotero or not quote.zotero],
        memory,
        categories_of,
        _recent_categories(db),
        today=today,
        tz=tz,
        now=now,
    )
    # What it can bring back now, whichever the Zotero switch: not muted, a week old.
    known = rank(quotes, memory, {}, set(), today=today, tz=tz, now=now)
    return {
        "quotes": [asdict(quote) | {"title": titles[quote.paper_id]} for quote in ranked[:SHOWN]],
        "counts": {
            "native": sum(1 for quote in known if not quote.zotero),
            "zotero": sum(1 for quote in known if quote.zotero),
        },
    }


class QuoteRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=3, max_length=400, pattern=r"^[a-z]+:")
    paper_id: str = Field(min_length=1, max_length=120)


def create_recall_router(*, connect: Callable[[], sqlite3.Connection]) -> APIRouter:
    router = APIRouter(prefix="/api/analytics/recall")

    def _known(db: sqlite3.Connection, ref: QuoteRef) -> None:
        if db.execute("SELECT 1 FROM papers WHERE id = ?", (ref.paper_id,)).fetchone() is None:
            raise NotFound("文献不存在")
        if not ref.key.split(":")[1:2] == [ref.paper_id]:
            raise NotFound("这句话不属于这篇文献")

    @router.get("")
    def get_recall(
        tz_offset: int = Query(default=0, ge=-840, le=720), zotero: bool = True
    ) -> dict[str, Any]:
        """Read only: what 寻之 may bring back now, in order, and how much it can."""
        with closing(connect()) as db:
            return recall(db, now=time.time(), tz_offset_minutes=tz_offset, zotero=zotero)

    @router.post("/mention", status_code=204)
    def post_mention(body: QuoteRef) -> None:
        with closing(connect()) as db, db:
            _known(db, body)
            xunzhi_memory.mention(db, xunzhi_memory.QUOTE, body.key, body.paper_id)

    @router.post("/mute", status_code=204)
    def post_mute(body: QuoteRef) -> None:
        with closing(connect()) as db, db:
            _known(db, body)
            xunzhi_memory.mute(db, xunzhi_memory.QUOTE, body.key, body.paper_id)

    @router.delete("", status_code=204)
    def clear() -> None:
        with closing(connect()) as db, db:
            xunzhi_memory.clear(db)

    return router
