"""What a card on a topic canvas reads as: the paper or the thing inside a paper it points at (#54).

A card keeps only what it points at: (kind, paper, object id). Each read looks the object up in its
own table, one query per kind for the whole canvas, and never writes:

- paper: `papers` (title, authors, year, page heights);
- claim, note: the paper's reading guide (`material_overviews.guide_json`, `claims[]`, `inbox[]`);
- highlight: `highlights`, in any copy of the paper (as the critique panel looks them up);
- anchor: `anchors`, which are never changed or deleted;
- material: the reader's own figure entries (`material_curation`, `op = 'add'`). Figures found by
  parsing or by the browser have no id that lasts, so the reader keeps them as their own first;
- problem: `paper_problems`; where it goes is where its highlight is, while that is there.

All of that is kept by other modules, and may be written wrong, by other code or from a bundle;
what it says the canvas does not decide. So it is checked in one place, on the way out (the
owner's choice, 2026-12-22): whatever goes wrong building one card, and whatever one card's content
holds that is not text or a number a browser reads as written (`_shown`), makes that card alone
read as 「原处已不在」 (`missing_object`); a paper's record that does not read leaves its cards
without what it cannot show (`_paper`). Every other card reads as before, and the canvas is read
and saved. A paper not here reads as `missing_paper`. Long text is cut to what a card shows.

That holds for stored text whose bytes are not UTF-8 too (#93): while the cards read, the
connection reads such bytes as lone surrogates (`_lenient`), which `_text` refuses, instead of
failing on the row and on every row after it.

What a card's source is now goes with it too (#56), as a few short digests (`now`), one for each
kind of change that shows on the card (`PARTS`): the paper's verdict seal, the 朱批 on the
highlight it cites (on the whole paper, for a paper card) and its own words. A card keeps the ones
it saw in its row (`attrs.seen`); the page compares them. Digests are of the stored values, not of
what a card is cut to, and of nothing a machine makes for itself, so a bundle moves them unchanged.
To count other fields one day, give the part a new name: a part only one side has is not compared.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from xuntu.core import paper_records
from xuntu.core.paper_types import PaperRecord
from xuntu.library.custom_fields import load_projection_inputs, resolve_paper_fields
from xuntu.library.paper_critique import grade_map

#: The kinds of card that point at one thing inside a paper.
OBJECT_KINDS = ("claim", "highlight", "anchor", "material", "problem", "note")
#: What of each text a card is given; the whole of it is at the source.
TEXTS = {
    "heading": 200,
    "text": 600,
    "comment": 600,
    "tag": 40,
    "color": 40,
    "tex": 4000,
    "verdict": 8,
}
#: The parts of what a card points at whose change it shows (#56), by kind of card: whatever the
#: data holds, so that one put on (a first 朱批) is a change and not a part that was not there.
PARTS: dict[str, tuple[str, ...]] = {
    "paper": ("seal", "marks"),
    "highlight": ("seal", "marks", "self"),
    "anchor": ("seal", "marks"),
    "claim": ("seal", "marks", "self"),
    "note": ("seal", "marks", "self"),
    "material": ("seal", "self"),
    "problem": ("seal", "self"),
}
DIGEST = re.compile(r"[0-9a-f]{12}")
TITLE_CHARS = 1000
AUTHOR_CHARS = 200
#: A PDF page's height when the paper does not say (US Letter, in points).
PAGE_HEIGHT = 792.0
MAX_PAGE = 100_000
#: Past this a browser reads a whole number as another one.
SAFE_INT = 2**53
COLOR = re.compile(r"#[0-9A-Fa-f]{3,8}")

Pointer = tuple[str, str, str]
Content = dict[str, Any]


# --- What may leave ---------------------------------------------------------------------------


def _text(value: Any, chars: int) -> str | None:
    """Text a browser reads as written, cut to `chars`; None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        value.encode("utf-8")  # a lone surrogate cannot be sent
    except UnicodeEncodeError:
        return None
    return value if len(value) <= chars else value[: chars - 1] + "…"


def _number(value: Any) -> bool:
    # The size first: a whole number past what a float holds cannot even be asked if it is finite.
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and abs(value) <= SAFE_INT
        and math.isfinite(value)
    )


def _page(value: Any) -> bool:
    return type(value) is int and 1 <= value <= MAX_PAGE


def _place_shown(place: Any) -> dict[str, Any] | None:
    if isinstance(place, dict) and set(place) == {"block"}:
        block = _text(place["block"], 500)
        return {"block": block} if block and block == place["block"] else None
    if isinstance(place, dict) and set(place) == {"page", "fraction"}:
        page, fraction = place["page"], place["fraction"]
        if _page(page) and _number(fraction) and 0 <= fraction <= 1:
            return {"page": page, "fraction": round(float(fraction), 4)}
    return None


def _region_shown(region: Any) -> dict[str, Any] | None:
    if isinstance(region, dict) and set(region) == {"page", "rect"} and _page(region["page"]):
        rect = region["rect"]
        if isinstance(rect, list) and len(rect) == 4 and all(_number(v) for v in rect):
            return {"page": region["page"], "rect": rect}
    return None


def _now_shown(now: Any) -> bool:
    return (
        isinstance(now, dict)
        and set(now) <= {"seal", "marks", "self"}
        and all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in now.values())
    )


def _shown(content: Content) -> Content | None:
    """The one check on the way out: what a card on a thing inside a paper may give the page. Any
    part that is not what it should be, and the whole card is None (「原处已不在」); nothing half."""
    shown: Content = {"place": None}
    for key, value in content.items():
        if key in TEXTS:
            if value is None or value == "":
                continue  # not there; a card does without it
            text = _text(value, TEXTS[key])
            if text is None or (key == "color" and not COLOR.fullmatch(text)):
                return None
            shown[key] = text
        elif key == "place":
            place = None if value is None else _place_shown(value)
            if value is not None and place is None:
                return None
            shown["place"] = place
        elif key == "region":
            if (region := _region_shown(value)) is None:
                return None
            shown["region"] = region
        elif key == "now":
            if not _now_shown(value):
                return None
            shown["now"] = value
        else:
            return None  # nothing else is a card's
    return shown


def _papers(db: sqlite3.Connection, ids: Iterable[str]) -> dict[str, PaperRecord]:
    """The papers here, among `ids`. One whose record does not read is still here, and is empty."""
    rows = db.execute(
        "SELECT id FROM papers WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(set(ids))),),
    )
    here = [row[0] for row in rows]
    papers = paper_records.load_all(db, here)
    return {ident: papers.get(ident, {"id": ident}) for ident in here}


def _paper(paper: PaperRecord) -> dict[str, Any]:
    """A paper's record as cards show it: without a part that does not read, for the card to do
    without (a paper card falls back on the title it was placed under)."""
    authors = paper.get("authors") or []
    year = paper.get("year")
    pages = paper.get("pdf_info", {}).get("pages")
    return {
        "title": _text(paper.get("title"), TITLE_CHARS),
        "authors": [_text(a, AUTHOR_CHARS) for a in authors] if len(authors) <= 500 else [],
        "year": _text(year, 40)
        if isinstance(year, str)
        else year
        if year is not None and abs(year) <= 100_000
        else None,
        "heights": [_height(p) for p in pages] if isinstance(pages, list) else [],
    }


def _height(page: Any) -> float:
    height = page.get("height") if isinstance(page, dict) else None
    return float(height) if _number(height) and height > 0 else PAGE_HEIGHT


# --- Reading where things are kept -------------------------------------------------------------


def _surrogates(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


@contextmanager
def _lenient(db: sqlite3.Connection) -> Iterator[None]:
    """Text read meanwhile that is not UTF-8 comes as lone surrogates, not as an error that stops
    the cursor. Only for reading: the connection is given back as it was, since it goes on to write
    in the same transaction."""
    was = db.text_factory
    db.text_factory = _surrogates
    try:
        yield
    finally:
        db.text_factory = was


def _has(db: sqlite3.Connection, table: str) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
    )


def _object(text: Any) -> dict[str, Any] | None:
    """A stored JSON object, or None when it does not read as one."""
    try:
        value = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _id(entry: dict[str, Any]) -> str | None:
    ident = entry.get("id")
    return ident if isinstance(ident, str) else None


def _each[Row](rows: Iterable[Row], build: Callable[[Row], None]) -> None:
    """`build` for each row; a row it cannot build is left out, so its card alone reads as
    「原处已不在」, whatever the row holds."""
    for row in rows:
        try:
            build(row)
        except Exception:  # noqa: BLE001, S112 - one stored row, never the whole canvas
            continue


def _box(rect: Any) -> bool:
    return (
        isinstance(rect, list)
        and len(rect) == 4
        and all(isinstance(v, int | float) and not isinstance(v, bool) for v in rect)
    )


def _place(heights: list[float], page: Any, rects: Any, block: Any) -> dict[str, Any] | None:
    """Where the reader goes: a web block, or a PDF page with the top of the first box near the top
    of the screen (PDF boxes count up from the bottom of the page)."""
    if isinstance(block, str) and block:
        return {"block": block}
    if type(page) is not int or page < 1:
        return None
    fraction = 0.0
    rect = rects[0] if isinstance(rects, list) and rects else None
    if _box(rect):
        height = heights[page - 1] if page <= len(heights) else PAGE_HEIGHT
        top = max(float(rect[1]), float(rect[3]))
        fraction = max(0.0, min(0.92, (height - top - 16) / max(height, 1.0)))
    return {"page": page, "fraction": fraction}


def _position_place(heights: list[float], position: Any, block: Any) -> dict[str, Any] | None:
    if not isinstance(position, dict):
        return _place(heights, None, None, block)
    index = position.get("pageIndex")
    page = index + 1 if type(index) is int else None
    return _place(heights, page, position.get("rects"), block)


def _source_place(heights: list[float], source: Any) -> dict[str, Any] | None:
    """A reading guide's source: a web anchor, a PDF position, or only a page."""
    if not isinstance(source, dict):
        return None
    web = source.get("webAnchor")
    block = web.get("blockId") if isinstance(web, dict) else None
    if block or source.get("position"):
        return _position_place(heights, source.get("position"), block)
    return _place(heights, source.get("page"), None, None)


def _region(position: Any) -> dict[str, Any] | None:
    """A box on a PDF page, for a card to show the crop of."""
    if not isinstance(position, dict) or type(position.get("pageIndex")) is not int:
        return None
    rects = position.get("rects")
    if not isinstance(rects, list) or not rects:
        return None
    return {"page": position["pageIndex"] + 1, "rect": rects[0]}


def _digest(*value: Any) -> str:
    """12 hex digits of stored values, whatever they are (JSON escapes a lone surrogate)."""
    text = json.dumps(value, sort_keys=True, default=repr)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _stable(source: Any) -> Any:
    """What of a reading guide's source a change counts in: where it points, not its coordinates."""
    if not isinstance(source, dict):
        return source
    web = source.get("webAnchor")
    return [
        source.get("page"),
        source.get("quote"),
        web.get("blockId") if isinstance(web, dict) else None,
        source.get("annotationId"),
    ]


def _critique(db: sqlite3.Connection, papers: set[str]) -> dict[str, dict[str, Any]]:
    """Each paper's verdict seal, and its 朱批 by highlight and all of them, in id order."""
    found: dict[str, dict[str, Any]] = {
        paper: {"seal": "", "verdict": None, "marks": {}, "all": []} for paper in papers
    }
    wanted = json.dumps(sorted(papers))
    if papers and _has(db, "paper_verdicts"):
        known = grade_map(db) if _has(db, "verdict_grades") else {}
        for paper, key in db.execute(
            "SELECT paper_id, verdict FROM paper_verdicts"
            " WHERE paper_id IN (SELECT value FROM json_each(?))",
            (wanted,),
        ):
            # A key no grade has reads 「？」, as in paper_critique._resolve; a seal that is not
            # text a card shows is not shown, and leaves the cards on the paper as they are.
            grade = known.get(key) if isinstance(key, str) else None
            seal = grade["seal"] if grade else "？"
            found[paper].update(seal=key, verdict=_text(seal, TEXTS["verdict"]))
    if papers and _has(db, "paper_problems"):
        for paper, ident, highlight, kind, severity, note in db.execute(
            "SELECT paper_id, id, highlight_id, kind, severity, note FROM paper_problems"
            " WHERE paper_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (wanted,),
        ):
            mark = (ident, kind, severity, note)
            found[paper]["all"].append(mark)
            found[paper]["marks"].setdefault(highlight, []).append(mark)
    return found


def _seal(paper: str, critique: dict[str, Any]) -> str:
    return _digest("seal", paper, critique["seal"])


def paper_changes(db: sqlite3.Connection, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """What a paper card's paper is now (#56): its seal and all its 朱批, and the seal it shows."""
    with _lenient(db):
        critique = _critique(db, set(ids))
    return {
        paper: {
            "now": {"seal": _seal(paper, c), "marks": _digest("marks-paper", paper, c["all"])},
            "verdict": c["verdict"],
        }
        for paper, c in critique.items()
    }


def read_papers(db: sqlite3.Connection, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The papers here, among `ids`, as cards show them (`_paper`)."""
    with _lenient(db):
        return {ident: _paper(paper) for ident, paper in _papers(db, ids).items()}


#: The field kinds an axis can be bound to (#55): one value, a number or one of its options.
AXIS_FIELD_TYPES = ("number", "single_select")


def _year(value: Any) -> int | None:
    """A year an axis can place: a whole number, written as one or as digits alone."""
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d{1,6}\s*", value):
        value = int(value)
    return value if type(value) is int and abs(value) <= 100_000 else None


def _field_value(field: dict[str, Any], value: Any) -> bool:
    if field["value_type"] == "number":
        return _number(value)
    if not isinstance(value, str):
        return False
    options = field.get("options")
    keys = (
        {o["key"] for o in options if isinstance(o, dict) and isinstance(o.get("key"), str)}
        if isinstance(options, list)
        else ()
    )
    return _text(value, 40) == value and value in keys


def read_paper_values(db: sqlite3.Connection, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    with _lenient(db):
        return _read_paper_values(db, ids)


def _read_paper_values(db: sqlite3.Connection, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """For a lens frame's axes (#55): each paper's year and its number and single-select field
    values, as the library shows them (a lookup rule's included). Checked here, on the way out:
    what is not a year, a number or one of the field's options is no value, and the card goes to
    its frame's tray; one paper whose values do not read has none, and the others still do."""
    papers = _papers(db, ids)
    try:
        inputs = load_projection_inputs(db, list(papers))
    except Exception:  # noqa: BLE001 - the fields' own tables do not read: no field values
        inputs = None
    fields = {
        field["key"]: field
        for field in (inputs[0] if inputs else [])
        if not field.get("archived")
        and field.get("value_type") in AXIS_FIELD_TYPES
        and isinstance(field.get("key"), str)
        and _text(field.get("key"), 40) == field.get("key")  # a key that is not UTF-8 is none
    }
    projected: dict[str, dict[str, Any]] = {}
    if inputs and fields:
        try:  # all at once; when one paper's values do not read, each on its own
            projected = resolve_paper_fields(list(papers.values()), *inputs)
        except Exception:  # noqa: BLE001
            for ident, paper in papers.items():
                try:
                    projected.update(resolve_paper_fields([paper], *inputs))
                except Exception:  # noqa: BLE001 - this paper's values do not read
                    projected[ident] = {}
    found: dict[str, dict[str, Any]] = {}
    for ident, paper in papers.items():
        try:
            values = {
                key: entry["value"]
                for key, entry in projected.get(ident, {}).items()
                if key in fields
                and isinstance(entry, dict)
                and _field_value(fields[key], entry.get("value"))
            }
        except Exception:  # noqa: BLE001 - this paper's values do not read
            values = {}
        found[ident] = {"year": _year(paper.get("year")), "fields": values}
    return found


def _pairs(wanted: set[tuple[str, str]]) -> str:
    return json.dumps([list(p) for p in sorted(wanted)])


def _highlights(
    db: sqlite3.Connection, wanted: set[tuple[str, str]], heights: dict[str, list[float]]
) -> dict[tuple[str, str], Content]:
    found: dict[tuple[str, str], Content] = {}
    if not wanted or not _has(db, "highlights"):
        return found
    # The copy on screen last, so that it is the one kept when there are two.
    rows = db.execute(
        """
        SELECT ms.material_id, h.id, h.mark_type, h.color, h.quote, h.comment, h.locator_json
        FROM json_each(?) w
        JOIN material_snapshots ms ON ms.material_id = json_extract(w.value, '$[0]')
        JOIN highlights h ON h.snapshot_id = ms.id AND h.id = json_extract(w.value, '$[1]')
        LEFT JOIN materials m ON m.id = ms.material_id
        ORDER BY ms.id = m.active_snapshot_id
        """,
        (_pairs(wanted),),
    )

    def build(row: Any) -> None:
        paper, ident, mark, color, quote, comment, locator_json = row
        locator = _object(locator_json)
        if locator is None:
            return
        position = locator.get("position")
        content: Content = {
            "text": quote,
            "comment": comment,
            "color": color,
            "place": _position_place(heights.get(paper, []), position, locator.get("blockId")),
            "self": _digest("self", "highlight", paper, ident, quote, comment),
        }
        if (mark == "region" or not quote) and (region := _region(position)):
            content["region"] = region
        found[(paper, ident)] = content

    _each(rows, build)
    return found


def _anchors(
    db: sqlite3.Connection, wanted: set[tuple[str, str]], heights: dict[str, list[float]]
) -> dict[tuple[str, str], Content]:
    found: dict[tuple[str, str], Content] = {}
    if not wanted or not _has(db, "anchors"):
        return found
    rows = db.execute(
        """
        SELECT ms.material_id, a.id, a.anchor_kind, a.quote, a.locator_json
        FROM json_each(?) w
        JOIN anchors a ON a.id = json_extract(w.value, '$[1]')
        JOIN material_snapshots ms ON ms.id = a.snapshot_id
            AND ms.material_id = json_extract(w.value, '$[0]')
        """,
        (_pairs(wanted),),
    )

    def build(row: Any) -> None:
        paper, ident, kind, quote, locator_json = row
        locator = _object(locator_json)
        if locator is None:
            return
        web = locator.get("webAnchor")
        block = web.get("blockId") if isinstance(web, dict) else None
        position = locator.get("position")
        here = heights.get(paper, [])
        content: Content = {
            "text": quote,
            "place": _position_place(here, position, block)
            if position or block
            else _place(here, locator.get("page"), None, None),
            # The highlight it was locked from, when it says.
            "cites": locator.get("native_annotation_id") or locator.get("annotationId"),
        }
        if (kind == "pdf_region" or not quote) and (region := _region(position)):
            content["region"] = region
        found[(paper, ident)] = content

    _each(rows, build)
    return found


def _source(heights: list[float], source: Any) -> Content:
    """A source's place, and, when it names only a page and the highlight it came from (as a claim
    made from a highlight does), that highlight: its place is the better one, while it is there."""
    content: Content = {
        "place": _source_place(heights, source),
        "cites": source.get("annotationId") if isinstance(source, dict) else None,
    }
    if (
        isinstance(source, dict)
        and isinstance(source.get("annotationId"), str)
        and not source.get("position")
        and not source.get("webAnchor")
    ):
        content["highlight"] = source["annotationId"]
    return content


def _guides(
    db: sqlite3.Connection, wanted: dict[str, set[tuple[str, str]]], heights: dict[str, list[float]]
) -> dict[Pointer, Content]:
    found: dict[Pointer, Content] = {}
    papers = {paper for pairs in wanted.values() for paper, _ in pairs}
    if not papers or not _has(db, "material_overviews"):
        return found

    def build(row: Any) -> None:
        paper, guide_json = row
        guide = _object(guide_json)
        if guide is None:
            return
        here = heights.get(paper, [])

        def claim(entry: Any) -> None:
            if isinstance(entry, dict) and (paper, _id(entry)) in wanted["claim"]:
                source = entry.get("source")
                found[("claim", paper, entry["id"])] = {
                    "heading": entry.get("title"),
                    "text": entry.get("statement"),
                    **_source(here, source),
                    "self": _digest(
                        "self",
                        "claim",
                        paper,
                        entry["id"],
                        entry.get("title"),
                        entry.get("statement"),
                        _stable(source),
                    ),
                }

        def note(entry: Any) -> None:
            if isinstance(entry, dict) and (paper, _id(entry)) in wanted["note"]:
                source = entry.get("source")
                found[("note", paper, entry["id"])] = {
                    "tag": entry.get("kind"),
                    "heading": entry.get("title"),
                    "text": entry.get("body"),
                    **_source(here, source),
                    "self": _digest(
                        "self",
                        "note",
                        paper,
                        entry["id"],
                        entry.get("kind"),
                        entry.get("title"),
                        entry.get("body"),
                        _stable(source),
                    ),
                }

        _each(_list(guide.get("claims")), claim)
        _each(_list(guide.get("inbox")), note)

    _each(
        db.execute(
            "SELECT material_id, guide_json FROM material_overviews"
            " WHERE material_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(papers)),),
        ),
        build,
    )
    return found


def _materials(
    db: sqlite3.Connection, wanted: set[tuple[str, str]], heights: dict[str, list[float]]
) -> dict[tuple[str, str], Content]:
    found: dict[tuple[str, str], Content] = {}
    if not wanted or not _has(db, "material_curation"):
        return found
    rows = db.execute(
        """
        SELECT c.paper_id, c.item_id, c.payload_json FROM json_each(?) w
        JOIN material_curation c ON c.paper_id = json_extract(w.value, '$[0]')
            AND c.item_id = json_extract(w.value, '$[1]') AND c.op = 'add'
        """,
        (_pairs(wanted),),
    )

    def build(row: Any) -> None:
        paper, ident, payload_json = row
        item = _object(payload_json)
        if item is None:
            return
        rect, page = item.get("rect"), item.get("page")
        content: Content = {
            "tag": item.get("kind"),
            "heading": item.get("label"),
            "text": item.get("title") or item.get("excerpt"),
            "tex": item.get("tex"),
            "place": _place(
                heights.get(paper, []), page, [rect] if rect else None, item.get("block_id")
            ),
            "self": _digest(
                "self",
                "material",
                paper,
                ident,
                *(item.get(k) for k in ("kind", "label", "title", "excerpt", "tex", "page")),
                item.get("block_id"),
            ),
        }
        if rect is not None:
            content["region"] = {"page": page, "rect": rect}
        found[(paper, ident)] = content

    _each(rows, build)
    return found


def _problems(
    db: sqlite3.Connection, wanted: set[tuple[str, str]]
) -> dict[tuple[str, str], Content]:
    found: dict[tuple[str, str], Content] = {}
    if not wanted or not _has(db, "paper_problems"):
        return found
    rows = db.execute(
        """
        SELECT p.paper_id, p.id, p.highlight_id, p.kind, p.severity, p.note, p.quote
        FROM json_each(?) w
        JOIN paper_problems p ON p.paper_id = json_extract(w.value, '$[0]')
            AND p.id = json_extract(w.value, '$[1]')
        """,
        (_pairs(wanted),),
    )

    def build(row: Any) -> None:
        paper, ident, highlight, kind, severity, note, quote = row
        found[(paper, ident)] = {
            "tag": severity,
            "heading": kind,
            "comment": note,
            "text": quote,
            "highlight": highlight,
            "self": _digest("self", "problem", paper, ident, kind, severity, note, highlight),
        }

    _each(rows, build)
    return found


def _borrowed(highlight: Content | None) -> dict[str, Any] | None:
    """The place of the highlight another card goes to, if it passes the check on the way out
    (review round 3): one that does not is not borrowed, so that it breaks only the highlight's own
    card, not the 朱批, claim or note that go where it is."""
    try:
        return _place_shown(highlight["place"]) if highlight and highlight["place"] else None
    except Exception:  # noqa: BLE001 - not borrowed, whatever it is
        return None


def _with_now(pointer: Pointer, content: Content, critique: dict[str, Any]) -> Content:
    """A card's content with what its source is now (`PARTS`) and the seal it shows, for `_shown`."""
    kind, paper, ident = pointer
    marks = critique[paper]
    now = {"seal": _seal(paper, marks)}
    if "marks" in PARTS[kind]:
        cited = ident if kind == "highlight" else content.get("cites")
        cited = cited if isinstance(cited, str) else ""
        now["marks"] = _digest(
            "marks", paper, cited, marks["marks"].get(cited, []) if cited else []
        )
    if "self" in PARTS[kind]:
        now["self"] = content["self"]
    shown = {key: value for key, value in content.items() if key not in ("self", "cites")}
    return {**shown, "now": now, **({"verdict": marks["verdict"]} if marks["verdict"] else {})}


def read_objects(db: sqlite3.Connection, pointers: Iterable[Pointer]) -> dict[Pointer, Content]:
    """What each (kind, paper, object id) reads as now. Writes nothing."""
    with _lenient(db):
        return _read_objects(db, pointers)


def _read_objects(db: sqlite3.Connection, pointers: Iterable[Pointer]) -> dict[Pointer, Content]:
    wanted: dict[str, set[tuple[str, str]]] = {kind: set() for kind in OBJECT_KINDS}
    for kind, paper, ident in pointers:
        wanted[kind].add((paper, ident))
    every = {pointer for kind, pairs in wanted.items() for pointer in ((kind, *p) for p in pairs)}
    if not every:
        return {}
    papers = read_papers(db, {paper for _, paper, _ in every})
    heights = {ident: paper["heights"] for ident, paper in papers.items()}

    found: dict[Pointer, Content] = {}
    problems = _problems(db, wanted["problem"])
    guides = _guides(db, {"claim": wanted["claim"], "note": wanted["note"]}, heights)
    # A problem goes where its highlight is, and so does a claim or note whose source names only
    # one: looked up with the highlights on the canvas.
    named = [(paper, p.pop("highlight")) for (paper, _), p in problems.items()]
    lit = wanted["highlight"] | {
        (paper, ident)
        for paper, ident in [
            *named,
            *((paper, g["highlight"]) for (_, paper, _), g in guides.items() if "highlight" in g),
        ]
        if isinstance(ident, str)
    }
    highlights = _highlights(db, lit, heights)
    for ((paper, ident), problem), (_, mark) in zip(problems.items(), named, strict=True):
        place = _borrowed(highlights.get((paper, mark)) if isinstance(mark, str) else None)
        found[("problem", paper, ident)] = {**problem, "place": place}
    for (kind, paper, ident), shown in guides.items():
        place = _borrowed(highlights.get((paper, shown.pop("highlight", None))))
        found[(kind, paper, ident)] = {**shown, "place": place} if place else shown
    for kind, table in (
        ("highlight", highlights),
        ("anchor", _anchors(db, wanted["anchor"], heights)),
        ("material", _materials(db, wanted["material"], heights)),
    ):
        for pair in wanted[kind]:
            if pair in table:
                found[(kind, *pair)] = table[pair]

    critique = _critique(db, set(papers))
    result: dict[Pointer, Content] = {}
    for pointer in every:
        paper = papers.get(pointer[1])
        if paper is None:
            result[pointer] = {"state": "missing_paper"}
            continue
        facts = {"paper_title": paper["title"] or "", "year": paper["year"]}
        content = found.get(pointer)
        shown = None if content is None else _shown(_with_now(pointer, content, critique))
        result[pointer] = (
            {"state": "missing_object", **facts}
            if shown is None
            else {"state": "ok", **facts, **shown}
        )
    return result
