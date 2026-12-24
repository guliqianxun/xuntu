"""Topic canvases (#51): a 2D canvas across papers, stored one row per canvas, frame, card and line.

A card is a pointer: a paper card keeps which paper and where it sits; title, authors and year are
read from the paper each time, and a card whose paper is not on this machine reads as
`missing_paper` (the canvas page draws a placeholder). Only `label`, the title when the card was
placed, is kept on the card, for that placeholder. A card may also point at one thing inside a
paper (#54: a claim, highlight, locked source, figure, problem or note): it keeps the paper and the
object's id, and what it says is read from there each time (`topic_objects.py`).

Writes go row by row: the canvas page sends the rows it changed and deleted, and each row takes
the server's time, so a card sent in from the reader while the canvas is open and the page's own
edits both stay. Bundles merge the same way, row by row (`migration/domains/topic_spaces.py`).
A row sent back with the `updated_at` it was read with is written only if it is still that row
here; one changed or deleted elsewhere since is left alone and reported (#71). A row sent back
exactly as it is here is not written, so it keeps its time.

A save changes the rows it names and no others. What one row says of another, a line of the cards
at its ends and a card of the frame it is in, may be of something that is not there: it is kept as
written and does not show (`SHOWN_LINES`), and holds again when that comes back, undone or in a
bundle. A read returns the hidden lines too: a page that did not have them would write them over
on an undo.

A page may number its saves (`save`, #80). The same number twice is written once, and a page that
heard no answer asks what became of it (`saves/settle`): `core/save_receipts.py`. A request without
a number leaves no trace of this and works as it did.

The `*_json` columns have to be a JSON object of finite numbers under 16 KB. Of a card's `attrs`,
its own values (`slices`) are checked, and of a frame's
`binding` its axes and lanes (#55); keys this version does not know are kept as they are.
The viewport is not stored: it is how one device looks at the canvas, not what is on it.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from contextlib import closing
from typing import Annotated, Any, Generic, Literal, Self, TypeVar

from fastapi import APIRouter, Depends, Query, Request
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from xuntu.core import save_receipts
from xuntu.core.errors import Conflict, Invalid, NotFound, TooLarge
from xuntu.core.schema_migrations import create_topic_spaces, loosen_canvas_lines
from xuntu.knowledge.topic_objects import (
    OBJECT_KINDS,
    paper_changes,
    read_objects,
    read_paper_values,
    read_papers,
)

#: The whiteboard's limits (apps/web/src/guide/object-canvas.ts); tests hold the two together.
MAX_ITEMS = 1000
MAX_EDGES = 2000
MAX_FRAMES = 200
MAX_ATTRS_BYTES = 16 * 1024
#: Nesting a JSON column may have. FastAPI's encoder recurses once per level and gives up near
#: 1000, which would make the canvas unreadable for good; real settings are a few levels deep.
MAX_ATTRS_DEPTH = 32
#: One write request, whole. A canvas at every limit with 500-character notes and 1 KB of attrs on
#: every card is about 3 MB sent at once (tests hold it under a fifth of this).
MAX_BODY_BYTES = 16 * 1024 * 1024
#: A card with no size stored, by kind, as the canvas page draws it (PAPER_CARD and NOTE_CARD in
#: apps/web/src/canvas/topic-canvas.ts; a test holds the two together).
#: Every card that points inside a paper (#54) is OBJECT_CARD.
CARD_SIZES = {
    "paper": (260, 124),
    "free": (272, 168),
    **{kind: (280, 176) for kind in OBJECT_KINDS},
}
#: Cards sent in are put on a grid (#81): this many to a row (a large batch is about as many rows as
#: columns), this far apart, and a new batch this far under what is there. On a 1440 px wide page
#: 「适应全部」 shows 40 papers at over 50 %, and 150 at over 30 %.
ROW_CARDS = 8
GAP = 24
BATCH_GAP = 40
#: Room a frame's head takes at its top, where a card sent into the frame does not go.
FRAME_HEAD = 48
#: The least room a card sent in keeps from anything else.
MIN_GAP = 16
#: The grid does not start from a box past this, and a card counts as no larger (the page itself
#: stops at 50 000): beyond it a float no longer holds the steps of the grid, or the sum is infinite.
FAR = 1e6
#: How far ahead of this machine's clock the newest row may be for a write to still go after it:
#: enough for a coarse clock or one put back a little, not for one that was fast (see `_now`).
PIN_AHEAD = 60 * 60


def create(db: sqlite3.Connection) -> None:
    """The tables as the migrations leave them; for an import that runs before those."""
    create_topic_spaces(db)
    loosen_canvas_lines(db)


# --- What a row may hold ----------------------------------------------------------------------


def _json_object(value: dict[str, Any]) -> dict[str, Any]:
    # Walked without recursing: too deep, or a whole number a browser would read as Infinity.
    level: list[tuple[Any, int]] = [(value, 1)]
    while level:
        node, depth = level.pop()
        if depth > MAX_ATTRS_DEPTH:
            raise ValueError(f"嵌套不能超过 {MAX_ATTRS_DEPTH} 层")
        if isinstance(node, int):
            try:
                float(node)
            except OverflowError as error:
                raise ValueError("数字超出范围") from error
        children = (
            node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
        )
        level.extend((child, depth + 1) for child in children)
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
    except (ValueError, RecursionError) as error:
        raise ValueError("只能是数字有限的 JSON 对象") from error
    if size > MAX_ATTRS_BYTES:
        raise ValueError(f"不能超过 {MAX_ATTRS_BYTES} 字节")
    return value


ROW_ID = r"^[A-Za-z0-9_-]{1,64}$"
RowId = Annotated[str, StringConstraints(pattern=ROW_ID)]
PaperId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,100}$")]
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Size = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]
Attrs = Annotated[dict[str, Any], AfterValidator(_json_object)]
Color = Literal["teal", "amber", "rose", "slate", "violet"]
Side = Literal["top", "right", "bottom", "left"]
#: A line's kind (#53). The seven the page builds in are kept by their English keys
#: ("supports", ..., "refutes", "leads_to"; apps/web/src/canvas/topic-canvas.ts); any other kind is
#: the reader's own words, kept as written. So no list here: short text without control characters.
MAX_KIND_CHARS = 20


def _edge_kind(value: str) -> str:
    # Control characters first, so a newline at either end is refused, not trimmed away.
    if any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("连线类型不能含控制字符或看不见的字符")
    value = value.strip()
    if not 1 <= len(value) <= MAX_KIND_CHARS:
        raise ValueError(f"连线类型要 1 到 {MAX_KIND_CHARS} 个字")
    return value


EdgeKind = Annotated[str, AfterValidator(_edge_kind)]
#: How many of the kinds readers wrote the picker is offered; one can always write another.
MAX_LISTED_KINDS = 50
BUILT_IN_KINDS = frozenset(
    {"supports", "illustrates", "limits", "compares", "questions", "refutes", "leads_to"}
)
Title = Annotated[str, Field(max_length=200)]
CardKind = Literal["paper", "free", "claim", "highlight", "anchor", "material", "problem", "note"]
#: The ids readers' objects have: a locked source's is `anchor:` and 64 hex digits, a figure's up to
#: 180 with `.` and `:`, a claim's or note's any string. Kept exactly as sent.
MAX_OBJECT_ID = 200


def _object_id(value: str) -> str:
    if not 1 <= len(value) <= MAX_OBJECT_ID or any(
        unicodedata.category(char).startswith("C") for char in value
    ):
        raise ValueError(
            f"文内对象的标识要 1 到 {MAX_OBJECT_ID} 个字，不能含控制字符或看不见的字符"
        )
    return value


ObjectId = Annotated[str, AfterValidator(_object_id)]


# --- Lens frames (#55): the keys of a card's `attrs` and a frame's `binding` this version knows --
#
# A card keeps its own values in `attrs.slices` ({axis: value}, the owner's choice of 2026-12-23:
# in the card's row, no table of their own). Only that key is checked; any other key, and any axis
# this version does not know, is kept as it is, so that a later version's cards still read, save
# and travel here.

YEAR_LIMIT = 100_000
MAX_SOURCES = 50
MAX_LANES = 50
MAX_LANE_CHARS = 40
SOURCE_KINDS = frozenset({"highlight", "anchor"})
FIELD_DIM = re.compile(r"field:([a-z][a-z0-9_]{0,39})")
FRAME_DIM = re.compile(r"frame:([A-Za-z0-9_-]{1,64})")
FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,39}")  # custom_fields.KEY_RE
OPTION_KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")  # custom_fields.OPTION_KEY_RE

OWN_VALUES = "卡片自己记的值要是一个对象，每根轴一个值"
YEARS = "年份要是正负十万以内的整数，起不能晚于止"
NUMBER = "数字要是有限的数"
LANE = "栏要是一个选项或这个框的一栏"
SOURCES = "出处要指向一条高亮或锁定出处，最多 50 条"
AXIS_NAME = "轴的名字不对"
AXIS = "轴的设置不对：数字轴要绑一个字段，起止要是数，起不能晚于止"
LANES = "栏名要 1 到 40 个字、不含控制字符、不重复，一个框最多 50 栏"


def _whole(value: Any) -> bool:
    return type(value) is int and abs(value) <= YEAR_LIMIT


def _finite(value: Any, limit: float = float(2**53)) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and abs(value) <= limit
        and math.isfinite(value)
    )


def _sources(value: dict[str, Any]) -> None:
    if "sources" not in value:
        return
    found = value["sources"]
    if not isinstance(found, list) or len(found) > MAX_SOURCES:
        raise ValueError(SOURCES)
    for source in found:
        if not (
            isinstance(source, dict)
            and source.get("kind") in SOURCE_KINDS
            and isinstance(source.get("paper_id"), str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", source["paper_id"])
            and isinstance(source.get("object_id"), str)
        ):
            raise ValueError(SOURCES)
        _object_id(source["object_id"])


def _own_value(dim: str, value: Any) -> None:
    """One axis of `attrs.slices`; an axis this version does not know is left as it is."""
    known = dim == "time" or dim.startswith(("field:", "frame:"))
    if not known:
        return
    if dim != "time" and not (FIELD_DIM.fullmatch(dim) or FRAME_DIM.fullmatch(dim)):
        raise ValueError(AXIS_NAME)
    if not isinstance(value, dict):
        raise ValueError(OWN_VALUES)
    if dim == "time":
        start: Any = value.get("from")
        end: Any = value.get("to")
        if not (_whole(start) and _whole(end) and start <= end):
            raise ValueError(YEARS)
    elif dim.startswith("frame:"):
        if not (isinstance(value.get("lane"), str) and re.fullmatch(ROW_ID, value["lane"])):
            raise ValueError(LANE)
    elif "number" in value:
        if not _finite(value["number"]):
            raise ValueError(NUMBER)
    elif not (isinstance(value.get("option"), str) and OPTION_KEY.fullmatch(value["option"])):
        raise ValueError(LANE)
    _sources(value)


def _card_attrs(attrs: dict[str, Any]) -> dict[str, Any]:
    slices = attrs.get("slices")
    if "slices" in attrs:
        if not isinstance(slices, dict):
            raise ValueError(OWN_VALUES)
        for dim, value in slices.items():
            _own_value(dim, value)
    return attrs


def _axis(axis: Any) -> None:
    """One of a frame's two axes; a kind this version does not know is left as it is."""
    if not isinstance(axis, dict) or axis.get("kind") not in ("time", "number", "lanes"):
        return
    kind = axis["kind"]
    field = axis.get("field")
    if kind == "number" and not (isinstance(field, str) and FIELD_KEY.fullmatch(field)):
        raise ValueError(AXIS)
    if (
        kind == "lanes"
        and field is not None
        and not (isinstance(field, str) and FIELD_KEY.fullmatch(field))
    ):
        raise ValueError(AXIS)
    if kind != "lanes":
        ends = [axis[end] for end in ("from", "to") if end in axis]
        fits = _whole if kind == "time" else _finite
        if not all(fits(end) for end in ends):
            raise ValueError(AXIS)
        if len(ends) == 2 and ends[0] > ends[1]:
            raise ValueError(AXIS)


def _binding(binding: dict[str, Any]) -> dict[str, Any]:
    for name in ("x", "y"):
        if name in binding:
            _axis(binding[name])
    if "lanes" in binding:
        lanes = binding["lanes"]
        if not isinstance(lanes, list) or len(lanes) > MAX_LANES:
            raise ValueError(LANES)
        ids: set[str] = set()
        labels: set[str] = set()
        for lane in lanes:
            label = lane.get("label") if isinstance(lane, dict) else None
            ident = lane.get("id") if isinstance(lane, dict) else None
            if not (
                isinstance(ident, str)
                and re.fullmatch(ROW_ID, ident)
                and ident not in ids
                and isinstance(label, str)
                and label.strip().casefold() not in labels
                and 1 <= len(label.strip()) <= MAX_LANE_CHARS
                and len(label) <= MAX_LANE_CHARS
                and not any(unicodedata.category(char).startswith("C") for char in label)
            ):
                raise ValueError(LANES)
            ids.add(ident)
            labels.add(label.strip().casefold())
    return binding


CardAttrs = Annotated[dict[str, Any], AfterValidator(_json_object), AfterValidator(_card_attrs)]
Binding = Annotated[dict[str, Any], AfterValidator(_json_object), AfterValidator(_binding)]


#: What a read returns on each row besides its content; a page may send the row back as it got it.
#: A model that declares one of these (`updated_at` on frames, cards and lines) takes it instead.
READ_ONLY = frozenset({"created_at", "updated_at", "ref"})


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_read_only(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {
                key: value
                for key, value in data.items()
                if key not in READ_ONLY or key in cls.model_fields
            }
        return data


class Known(_Row):
    """A frame, card or line by id, with the `updated_at` the page read it with, if it sent one.
    Never stored: the server's clock is the only one that writes `updated_at`."""

    id: RowId
    updated_at: Number | None = Field(default=None, exclude=True)


class Frame(Known):
    title: Title = ""
    x: Number
    y: Number
    width: Size
    height: Size
    color: Color | None = None
    binding: Binding = Field(default_factory=dict)


class Item(Known):
    kind: CardKind
    ref_paper_id: PaperId | None = None
    ref_object_id: ObjectId | None = None
    label: Annotated[str, Field(max_length=80)] = ""
    title: Title = ""
    body_markdown: Annotated[str, Field(max_length=20_000)] = ""
    x: Number
    y: Number
    width: Size | None = None
    height: Size | None = None
    color: Color | None = None
    frame_id: RowId | None = None
    attrs: CardAttrs = Field(default_factory=dict)

    @model_validator(mode="after")
    def _pointer_fits_kind(self) -> Item:
        if self.kind in OBJECT_KINDS:
            if not self.ref_paper_id or self.ref_object_id is None:
                raise ValueError("文内卡片要指向一篇文献里的一处")
            if self.title or self.body_markdown:
                raise ValueError("文内卡片不存原文，只记指向哪里")
            return self
        if self.ref_object_id is not None:
            raise ValueError("这种卡片不指向文内对象")
        if self.kind == "paper" and (not self.ref_paper_id or self.title or self.body_markdown):
            raise ValueError("文献卡只记指向哪篇文献")
        if self.kind == "free" and (self.ref_paper_id or self.label):
            raise ValueError("便签不指向文献")
        return self


class Edge(Known):
    from_item_id: RowId
    to_item_id: RowId
    from_side: Side | None = None
    to_side: Side | None = None
    kind: EdgeKind = "supports"
    label: Title = ""
    attrs: Attrs = Field(default_factory=dict)

    @model_validator(mode="after")
    def _two_ends(self) -> Edge:
        if self.from_item_id == self.to_item_id:
            raise ValueError("连线的两端不能是同一张卡")
        return self


class Space(_Row):
    id: PaperId
    title: Annotated[str, Field(min_length=1, max_length=200)]
    collection_id: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    attrs: Attrs = Field(default_factory=dict)


#: Table, its model, and the columns stored as JSON (model field -> column).
TABLES: dict[str, tuple[type[_Row], dict[str, str]]] = {
    "topic_spaces": (Space, {"attrs": "attrs_json"}),
    "topic_space_frames": (Frame, {"binding": "binding_json"}),
    "topic_space_items": (Item, {"attrs": "attrs_json"}),
    "topic_space_edges": (Edge, {"attrs": "attrs_json"}),
}
#: Per table: the limit's name, what a write past it says, and what an import past it says.
#: Whole sentences, so that the web app can find each in the server catalog to translate it.
LIMITS = {
    "topic_space_items": (
        "MAX_ITEMS",
        "这块画布最多 {0} 张卡，还能放 {1} 张",
        "专题画布「{0}」已满，另有 {1} 张卡没有导入",
    ),
    "topic_space_edges": (
        "MAX_EDGES",
        "这块画布最多 {0} 条线，还能连 {1} 条",
        "专题画布「{0}」已满，另有 {1} 条线没有导入",
    ),
    "topic_space_frames": (
        "MAX_FRAMES",
        "这块画布最多 {0} 个框，还能放 {1} 个",
        "专题画布「{0}」已满，另有 {1} 个框没有导入",
    ),
}


#: The lines that show: the cards at both ends are there. What counts lines counts these, and only
#: these leave in a bundle. In brackets, to stand where a table's name does.
SHOWN_LINES = (
    "(SELECT e.* FROM topic_space_edges e"
    " JOIN topic_space_items a ON a.space_id = e.space_id AND a.id = e.from_item_id"
    " JOIN topic_space_items b ON b.space_id = e.space_id AND b.id = e.to_item_id)"
)


def counted(table: str) -> str:
    """What to select from for the rows of `table` that a limit counts."""
    return SHOWN_LINES if table == "topic_space_edges" else table


def limit(table: str) -> int:
    """Read at call time, so a test can lower it."""
    return int(globals()[LIMITS[table][0]])


def to_columns(row: _Row) -> dict[str, Any]:
    """A validated row as the table stores it."""
    values = row.model_dump()
    for field, column in TABLES[_table_of(row)][1].items():
        values[column] = _dump(values.pop(field))
    return values


def _dump(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def from_columns(table: str, stored: dict[str, Any]) -> dict[str, Any]:
    """A stored row as the API shows it: JSON columns as objects, times kept."""
    shown = dict(stored)
    for field, column in TABLES[table][1].items():
        shown[field] = json.loads(shown.pop(column))
    shown.pop("space_id", None)
    return shown


def _table_of(row: _Row) -> str:
    return next(name for name, (model, _) in TABLES.items() if isinstance(row, model))


# --- Writing --------------------------------------------------------------------------------


def _upsert(db: sqlite3.Connection, table: str, values: dict[str, Any], now: float) -> None:
    """Insert, or replace every column but created_at; updated_at is the server's time."""
    values = {**values, "created_at": now, "updated_at": now}
    columns = list(values)
    keys = {"space_id", "id"} if table != "topic_spaces" else {"id"}
    update = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in keys | {"created_at"})
    db.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"
        f" ON CONFLICT({', '.join(sorted(keys))}) DO UPDATE SET {update}",
        list(values.values()),
    )


def _write_rows(
    db: sqlite3.Connection, table: str, space_id: str, rows: Iterable[dict[str, Any]], now: float
) -> None:
    """Upserts rows (as stored), leaving out those that would change nothing but their time."""
    here = {
        row["id"]: dict(row)
        for row in db.execute(f"SELECT * FROM {table} WHERE space_id = ?", (space_id,))
    }
    for values in rows:
        values = {"space_id": space_id, **values}
        stored = here.get(values["id"])
        if stored is None or any(stored[column] != value for column, value in values.items()):
            _upsert(db, table, values, now)


def _ids(db: sqlite3.Connection, table: str, space_id: str) -> set[str]:
    return {row[0] for row in db.execute(f"SELECT id FROM {table} WHERE space_id = ?", (space_id,))}


def _check_room(db: sqlite3.Connection, table: str, space_id: str, new_ids: Iterable[str]) -> None:
    """Refuses the whole batch when it would put this canvas past its limit, saying what is left,
    and naming the rows there is no room for: the first ones sent would fit."""
    have = _ids(db, counted(table), space_id)
    adding = [ident for ident in new_ids if ident not in have]
    room = max(limit(table) - len(have), 0)
    if len(adding) > room:
        message = LIMITS[table][1].format(limit(table), room)
        rows = [{"id": ident, "message": message} for ident in adding[room:]]
        raise Invalid(message, rows={table.removeprefix("topic_space_"): rows})


def _require_space(db: sqlite3.Connection, space_id: str) -> None:
    if not db.execute("SELECT 1 FROM topic_spaces WHERE id = ?", (space_id,)).fetchone():
        raise NotFound("专题画布不存在")


def _require_collection(db: sqlite3.Connection, collection_id: str | None) -> None:
    if (
        collection_id is not None
        and not db.execute("SELECT 1 FROM collections WHERE id = ?", (collection_id,)).fetchone()
    ):
        raise Invalid("分类不存在")


def create_space(
    db: sqlite3.Connection, title: str, collection_id: str | None, attrs: dict[str, Any]
) -> str:
    space = Space(id=uuid.uuid4().hex, title=title, collection_id=collection_id, attrs=attrs)
    _require_collection(db, collection_id)
    _upsert(db, "topic_spaces", to_columns(space), time.time())
    return space.id


RowT = TypeVar("RowT", bound=Known)


def _known(value: Any) -> Any:
    return {"id": value} if isinstance(value, str) else value


class Rows(_Row, Generic[RowT]):
    upsert: list[RowT] = Field(default_factory=list, max_length=MAX_EDGES)
    #: An id deletes as before; {"id", "updated_at"} only deletes the row the page read.
    delete: list[Annotated[Known, BeforeValidator(_known)]] = Field(
        default_factory=list, max_length=MAX_EDGES
    )

    @model_validator(mode="after")
    def _each_once(self) -> Self:
        # Also across the two lists: written and deleted at once, which one was meant is unknown.
        ids = [row.id for row in self.upsert] + [row.id for row in self.delete]
        if len(set(ids)) != len(ids):
            raise ValueError("同一批里有重复的 id")
        return self


class SaveRef(_Row):
    """One save of one open page: the page's own random id, and a number that only goes up."""

    page: RowId
    n: Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]


class Patch(_Row):
    save: SaveRef | None = None
    #: The title the page read. One that is neither this nor the new one was changed elsewhere.
    title_was: Annotated[str, Field(max_length=200)] | None = None
    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    attrs: Attrs | None = None
    frames: Rows[Frame] = Field(default_factory=Rows[Frame])
    items: Rows[Item] = Field(default_factory=Rows[Item])
    edges: Rows[Edge] = Field(default_factory=Rows[Edge])


Conflicts = dict[str, list[dict[str, str]]]


def _conflicts(
    db: sqlite3.Connection, table: str, space_id: str, rows: Rows[Any]
) -> dict[str, str]:
    """Rows sent with the `updated_at` they were read with that are no longer that row here:
    "changed" (written since) or "deleted". A row to delete that is gone already is what the page
    wanted, so it is no conflict."""
    here = dict(
        db.execute(f"SELECT id, updated_at FROM {table} WHERE space_id = ?", (space_id,)).fetchall()
    )
    gone = {row.id for row in rows.delete if row.id not in here}
    return {
        row.id: "changed" if row.id in here else "deleted"
        for row in [*rows.upsert, *rows.delete]
        if row.updated_at is not None and here.get(row.id) != row.updated_at and row.id not in gone
    }


def _scope(space_id: str) -> str:
    return f"topic_space:{space_id}"


def _now(db: sqlite3.Connection, space_id: str) -> float:
    """The time to write with: now, but after every row on this canvas that is less than
    PIN_AHEAD ahead of it. A clock that ticks coarsely (0.5–16 ms on Windows) or was put back a
    little would otherwise give two writes of a row the same time, and a page that read in between
    could not tell them apart. A row further ahead (written while the clock was fast, or from a
    bundle ahead of this one) does not drag later writes after it: another machine would leave them
    all out as dated ahead. Conflicts compare for inequality, so a write before such a row is fine."""
    now = time.time()
    newest = db.execute(
        "SELECT MAX(t) FROM ("
        " SELECT updated_at AS t FROM topic_spaces WHERE id = :s"
        " UNION ALL SELECT updated_at FROM topic_space_frames WHERE space_id = :s"
        " UNION ALL SELECT updated_at FROM topic_space_items WHERE space_id = :s"
        " UNION ALL SELECT updated_at FROM topic_space_edges WHERE space_id = :s)"
        " WHERE t < :cap",
        {"s": space_id, "cap": now + PIN_AHEAD},
    ).fetchone()[0]
    # And after every numbered save, also one that only deleted: one time names one save.
    saved = save_receipts.last_written(db, _scope(space_id), now + PIN_AHEAD)
    times = [t for t in (newest, saved) if t is not None]
    return max(now, math.nextafter(max(times), math.inf)) if times else now


def apply_patch(db: sqlite3.Connection, space_id: str, patch: Patch) -> tuple[float, Conflicts]:
    """Writes one page's changes inside the caller's transaction. Returns the time written with, and
    the rows (and the title) left out because they changed or went since the page read them."""
    _require_space(db, space_id)
    now = _now(db, space_id)
    title = patch.title
    title_conflict = False
    if title is not None and patch.title_was is not None:
        here = db.execute("SELECT title FROM topic_spaces WHERE id = ?", (space_id,)).fetchone()[0]
        title_conflict = here not in (patch.title_was, title)
        if title_conflict or here == title:
            title = None  # theirs stays, or it says so already
    parts: dict[str, tuple[str, Rows[Any]]] = {
        "frames": ("topic_space_frames", patch.frames),
        "items": ("topic_space_items", patch.items),
        "edges": ("topic_space_edges", patch.edges),
    }
    # Against the canvas as the page found it, before this save deletes or rewrites anything.
    conflicts = {key: _conflicts(db, table, space_id, rows) for key, (table, rows) in parts.items()}
    deletes = {
        key: [row.id for row in rows.delete if row.id not in conflicts[key]]
        for key, (_, rows) in parts.items()
    }
    frames = [f for f in patch.frames.upsert if f.id not in conflicts["frames"]]
    items = [i for i in patch.items.upsert if i.id not in conflicts["items"]]
    lines = [e for e in patch.edges.upsert if e.id not in conflicts["edges"]]

    if title is not None or patch.attrs is not None:
        db.execute(
            "UPDATE topic_spaces SET title = COALESCE(?, title), attrs_json = COALESCE(?, attrs_json),"
            " updated_at = ? WHERE id = ?",
            (
                title,
                None if patch.attrs is None else _dump(patch.attrs),
                now,
                space_id,
            ),
        )
    for key, (table, _) in parts.items():
        db.executemany(
            f"DELETE FROM {table} WHERE space_id = ? AND id = ?",
            [(space_id, ident) for ident in deletes[key]],
        )

    _check_room(db, "topic_space_frames", space_id, (f.id for f in frames))
    _write_rows(db, "topic_space_frames", space_id, map(to_columns, frames), now)
    _write_items(db, space_id, items, now)

    cards = _ids(db, "topic_space_items", space_id)
    shown = (e.id for e in lines if {e.from_item_id, e.to_item_id} <= cards)
    _check_room(db, "topic_space_edges", space_id, shown)
    _write_rows(db, "topic_space_edges", space_id, map(to_columns, lines), now)
    said: Conflicts = {
        key: [{"id": ident, "reason": reason} for ident, reason in found.items()]
        for key, found in conflicts.items()
    }
    if title_conflict:
        said["title"] = [{"id": "title", "reason": "changed"}]
    return now, said


def _answer(
    space: dict[str, Any], written_at: float | None, conflicts: Conflicts
) -> dict[str, Any]:
    return {**space, "conflicts": conflicts, "written_at": written_at}


def save(db: sqlite3.Connection, space_id: str, patch: Patch) -> dict[str, Any]:
    """One PATCH, inside the caller's transaction: the canvas as it leaves it, and what was left
    out. A numbered save that was taken before, or closed, is answered and not written."""
    _require_space(db, space_id)
    ref = patch.save
    if ref:
        last = save_receipts.find(db, _scope(space_id), ref.page)
        if last and last.n >= ref.n:
            return _said(db, space_id, ref, last)
    rows = db.total_changes
    written_at, conflicts = apply_patch(db, space_id, patch)
    if ref:
        changed = db.total_changes > rows  # counted before the receipt itself is a row written
        said = {"conflicts": conflicts}
        save_receipts.record(db, _scope(space_id), ref.page, ref.n, written_at, changed, said)
    return _answer(read_space(db, space_id), written_at, conflicts)


def settle(db: sqlite3.Connection, space_id: str, ref: SaveRef) -> dict[str, Any]:
    """What became of a save whose answer never came: the same answer, with the canvas as it is
    now, or `written_at` None, and then it will not be written any more either. Inside the
    caller's transaction."""
    _require_space(db, space_id)
    last = save_receipts.find(db, _scope(space_id), ref.page)
    if last is None or last.n < ref.n:
        save_receipts.close(db, _scope(space_id), ref.page, ref.n)
        last = save_receipts.Receipt(ref.n, None, {})
    return _said(db, space_id, ref, last)


def _said(
    db: sqlite3.Connection, space_id: str, ref: SaveRef, last: save_receipts.Receipt
) -> dict[str, Any]:
    if last.n > ref.n:
        # Only the latest is kept. "Not written" would be a guess, and the page would write again.
        raise Conflict("这个页面后来又保存过，说不清这一次的结果")
    none: Conflicts = {"frames": [], "items": [], "edges": []}
    return _answer(
        read_space(db, space_id),
        last.written_at,
        last.said.get("conflicts", none),
    )


def _write_items(db: sqlite3.Connection, space_id: str, items: list[Item], now: float) -> None:
    _check_room(db, "topic_space_items", space_id, (item.id for item in items))
    # A card on a paper placed without a label gets the paper's title, as a sent one does.
    refs = _paper_refs(db, {i.ref_paper_id for i in items if i.kind == "paper" or not i.label})
    pointer = {i.id: (i.kind, str(i.ref_paper_id), str(i.ref_object_id)) for i in items}
    objects = read_objects(db, (pointer[i.id] for i in items if i.kind in OBJECT_KINDS))
    rows = []
    for item in items:
        values = to_columns(item)
        if item.kind != "free" and not item.label and item.ref_paper_id in refs:
            values["label"] = refs[item.ref_paper_id]["title"][:80]
        ref = (
            objects[pointer[item.id]]
            if item.kind in OBJECT_KINDS
            else refs.get(item.ref_paper_id or "")
            if item.kind == "paper"
            else None
        )
        if ref and ref.get("now") and (attrs := _seen(item.attrs, ref["now"])) is not item.attrs:
            values["attrs_json"] = _dump(attrs)
        rows.append(values)
    _write_rows(db, "topic_space_items", space_id, rows, now)


def _seen(attrs: dict[str, Any], now: dict[str, str]) -> dict[str, Any]:
    """`attrs` with what the card's source is now for each part it has not seen (#56): the card
    sent in, or one from before #56 written again. What is there is kept as it is, whatever it is;
    the page compares only what it can (plan review C2). No room left: the card goes without."""
    seen = attrs.get("seen", {})
    if not isinstance(seen, dict) or not (
        missing := {p: d for p, d in now.items() if p not in seen}
    ):
        return attrs
    try:
        return _json_object({**attrs, "seen": {**seen, **missing}})
    except ValueError:
        return attrs


#: The kinds of card a canvas takes one of per thing it points at, when sent in. Cards on things
#: inside a paper are not among them: the owner chose (2026-12-22) that each send adds one, so the
#: same highlight can stand in two frames.
ONCE_EACH = frozenset({"paper"})


class SendItem(_Row):
    """A card sent in from elsewhere: no id, and no place unless the sender has one (both x and y;
    with only one of them it is put like a card without)."""

    kind: CardKind
    ref_paper_id: PaperId | None = None
    ref_object_id: ObjectId | None = None
    label: Annotated[str, Field(max_length=80)] | None = None
    title: Title = ""
    body_markdown: Annotated[str, Field(max_length=20_000)] = ""
    x: Number | None = None
    y: Number | None = None
    width: Size | None = None
    height: Size | None = None
    color: Color | None = None
    #: A frame on this canvas (#57 fills one); one that is not here refuses the batch.
    frame_id: RowId | None = None
    attrs: CardAttrs = Field(default_factory=dict)


class Send(_Row):
    items: list[SendItem] = Field(max_length=MAX_ITEMS)


Box = tuple[float, float, float, float]  # left, top, right, bottom


def _card_box(kind: str, x: float, y: float, width: float | None, height: float | None) -> Box:
    default = CARD_SIZES[kind]
    return (x, y, x + (width or default[0]), y + (height or default[1]))


def _near(box: Box) -> bool:
    return all(abs(edge) < FAR for edge in box)


def _clear(box: Box, boxes: Iterable[Box]) -> bool:
    """Whether a box keeps MIN_GAP from every other, across or down."""
    left, top, right, bottom = box
    return all(
        left >= r + MIN_GAP or right <= x - MIN_GAP or top >= b + MIN_GAP or bottom <= y - MIN_GAP
        for x, y, r, b in boxes
    )


def _places(
    db: sqlite3.Connection, space_id: str, placed: list[Item], cards: list[Item]
) -> list[tuple[float, float]]:
    """Where cards sent in without a place go (#81), clear of every card and frame there. Several
    are a grid under everything. One goes on along the row of the card on a paper put here last
    (the batch's last, for a batch), or starts the next row when that one is full, so cards sent
    one by one fill rows too; where something stands in the way it goes under everything as well."""
    if not cards:
        return []
    items = db.execute(
        "SELECT kind, x, y, width, height FROM topic_space_items WHERE space_id = ?"
        " ORDER BY created_at DESC, y DESC, x DESC",
        (space_id,),
    ).fetchall()
    frames = db.execute(
        "SELECT x, y, x + width, y + height FROM topic_space_frames WHERE space_id = ?", (space_id,)
    ).fetchall()
    papers = [box for row in items if row[0] != "free" and _near(box := _card_box(*row))]
    boxes = [
        *(_card_box(*row) for row in items),
        *((f[0], f[1], f[2], f[3]) for f in frames),
        *(_card_box(c.kind, c.x, c.y, c.width, c.height) for c in placed),
    ]
    sizes = [_card_box(card.kind, 0, 0, card.width, card.height)[2:] for card in cards]
    # One step for the whole batch, so that it is a grid whatever sizes are in it.
    width = min(FAR, max(w for w, _ in sizes))
    height = min(FAR, max(h for _, h in sizes))
    if len(cards) == 1 and papers:
        last = papers[0]
        row = [box for box in papers if box[1] == last[1]]
        left = min(box[0] for box in row)
        x, y = last[2] + GAP, last[1]
        if x + width > left + ROW_CARDS * (width + GAP):
            x, y = left, max(box[3] for box in row) + GAP
        if _clear((x, y, x + width, y + height), boxes):
            return [(x, y)]
    near = [box for box in boxes if _near(box)]
    left = min((box[0] for box in near), default=0.0)
    top = max((box[3] + BATCH_GAP for box in near), default=0.0)
    per_row = max(ROW_CARDS, math.ceil(math.sqrt(len(cards))))
    return [
        (left + (width + GAP) * (n % per_row), top + (height + GAP) * (n // per_row))
        for n in range(len(cards))
    ]


def _in_frames(db: sqlite3.Connection, space_id: str, cards: list[Item]) -> None:
    """Rows of cards from each frame's top left, kept inside it; where the rows run out they start
    again a little lower, so that a crowded frame piles them inside rather than spilling over."""
    boxes = {
        row[0]: row[1:]
        for row in db.execute(
            "SELECT id, x, y, width, height FROM topic_space_frames WHERE space_id = ?",
            (space_id,),
        )
    }
    count: dict[str, int] = {}
    for card in cards:
        x, y, width, height = boxes[str(card.frame_id)]
        w, h = _card_box(card.kind, 0, 0, card.width, card.height)[2:]
        per_row = max(1, int((width - GAP) // (w + GAP)))
        rows = max(1, int((height - FRAME_HEAD - GAP) // (h + GAP)))
        n = count.get(str(card.frame_id), 0)
        count[str(card.frame_id)] = n + 1
        lap, at = divmod(n, per_row * rows)
        step = min(GAP, MIN_GAP * lap)
        card.x = min(x + GAP + (w + GAP) * (at % per_row) + step, x + max(width - w, 0))
        card.y = min(y + FRAME_HEAD + (h + GAP) * (at // per_row) + step, y + max(height - h, 0))


def check_send(db: sqlite3.Connection, space_id: str, frame_id: str, count: int) -> None:
    """What `send_items` would refuse `count` new cards for, said before anything else is written
    (#57 writes highlights first): the canvas is gone, the frame is gone, there is no room."""
    _require_space(db, space_id)
    if frame_id not in _ids(db, "topic_space_frames", space_id):
        raise Invalid("目标框已经删掉了，没有放")
    _check_room(db, "topic_space_items", space_id, (uuid.uuid4().hex for _ in range(count)))


def send_items(
    db: sqlite3.Connection, space_id: str, sent: list[SendItem]
) -> tuple[list[str], list[str]]:
    """Adds cards inside the caller's transaction. A paper card for a paper already on this canvas
    is not added twice (ONCE_EACH); a card on something inside a paper is added each time it is
    sent. Returns (added ids, ids already there)."""
    _require_space(db, space_id)
    on_canvas = {
        (row["kind"], row["ref_paper_id"], row["ref_object_id"]): row["id"]
        for row in db.execute(
            "SELECT id, kind, ref_paper_id, ref_object_id FROM topic_space_items"
            " WHERE space_id = ? AND ref_paper_id IS NOT NULL ORDER BY created_at, id",
            (space_id,),
        )
    }
    frames = _ids(db, "topic_space_frames", space_id)
    added: list[Item] = []
    unplaced: list[Item] = []
    existing: list[str] = []
    for card in sent:
        if card.frame_id is not None and card.frame_id not in frames:
            raise Invalid("框不存在")
        if card.kind == "paper":
            if card.ref_paper_id is None:
                raise Invalid("文献卡要指向一篇文献")
            # Sent from here, so the paper is here; its title is the label when none is given.
            _paper_title(db, card.ref_paper_id)
        elif card.kind in OBJECT_KINDS and card.ref_paper_id is not None:
            _paper_title(db, card.ref_paper_id)
        ident = uuid.uuid4().hex[:16]
        try:
            item = Item(
                id=ident,
                **card.model_dump(exclude={"x", "y", "label"}),
                label=card.label or "",
                x=card.x if card.x is not None else 0.0,
                y=card.y if card.y is not None else 0.0,
            )
        except ValidationError as error:
            raise Invalid(_message(error)) from error
        # Checked like any other card first: one already here is still not a licence for junk.
        pointer = (card.kind, card.ref_paper_id, card.ref_object_id)
        once = card.kind in ONCE_EACH
        if once and pointer in on_canvas:
            existing.append(on_canvas[pointer])
            continue
        added.append(item)
        if card.x is None or card.y is None:
            unplaced.append(item)
        if once:
            on_canvas[pointer] = ident
    # What is sent in is there to point at: one already gone would be a placeholder from the start.
    pointers = [
        (i.kind, str(i.ref_paper_id), str(i.ref_object_id)) for i in added if i.kind in OBJECT_KINDS
    ]
    read = read_objects(db, pointers)
    if any(read[pointer]["state"] != "ok" for pointer in pointers):
        raise Invalid("要送入的那一处还没存下或已不在这篇文献里，没有送入")
    # Sent to a frame without a place (#57): inside that frame, as its members always are (#55).
    framed = [item for item in unplaced if item.frame_id is not None]
    unplaced = [item for item in unplaced if item.frame_id is None]
    _in_frames(db, space_id, framed)
    loose = {item.id for item in unplaced}
    placed = [item for item in added if item.id not in loose]
    for item, (x, y) in zip(unplaced, _places(db, space_id, placed, unplaced), strict=True):
        item.x, item.y = x, y
    _write_items(db, space_id, added, _now(db, space_id))
    return [item.id for item in added], existing


def _paper_title(db: sqlite3.Connection, paper_id: str) -> str:
    paper = read_papers(db, [paper_id]).get(paper_id)
    if paper is None:
        raise Invalid("文献不存在")
    return paper["title"] or ""


# --- Reading (never writes) -------------------------------------------------------------------


def _paper_refs(db: sqlite3.Connection, paper_ids: set[str | None]) -> dict[str, dict[str, Any]]:
    """Paper cards read through the same check as every other card (`topic_objects._paper`): a
    record that does not read leaves out what it cannot show; the card still says the paper is
    here, under the title it was placed with when its own does not read. With what the paper is
    now, for the card to compare with what it saw (#56)."""
    here = read_papers(db, {ident for ident in paper_ids if ident})
    changes = paper_changes(db, here)
    return {
        ident: {
            "state": "ok",
            "title": paper["title"] or "",
            "authors": paper["authors"],
            "year": paper["year"],
            "now": changes[ident]["now"],
            **({"verdict": changes[ident]["verdict"]} if changes[ident]["verdict"] else {}),
        }
        for ident, paper in here.items()
    }


def read_space(db: sqlite3.Connection, space_id: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT s.*, c.id AS filed_in FROM topic_spaces s"
        " LEFT JOIN collections c ON c.id = s.collection_id WHERE s.id = ?",
        (space_id,),
    ).fetchone()
    if row is None:
        raise NotFound("专题画布不存在")
    space = dict(row)
    # A category deleted since: the canvas is in none, until the category comes back.
    space["collection_id"] = space.pop("filed_in")
    shown = from_columns("topic_spaces", space)
    for key, table in (
        ("frames", "topic_space_frames"),
        ("items", "topic_space_items"),
        ("edges", "topic_space_edges"),
    ):
        shown[key] = [
            from_columns(table, dict(r))
            for r in db.execute(
                f"SELECT * FROM {table} WHERE space_id = ? ORDER BY created_at, id", (space_id,)
            )
        ]
    refs = _paper_refs(
        db,
        {i["ref_paper_id"] for i in shown["items"] if i["kind"] == "paper" and i["ref_paper_id"]},
    )
    objects = read_objects(db, (_pointer(i) for i in shown["items"] if i["kind"] in OBJECT_KINDS))
    # What the axes of a lens frame fall back on (#55): the paper's year and field values.
    values = read_paper_values(db, {i["ref_paper_id"] for i in shown["items"] if i["ref_paper_id"]})
    for item in shown["items"]:
        if item["kind"] in OBJECT_KINDS:
            item["ref"] = objects[_pointer(item)]
        elif item["ref_paper_id"]:
            item["ref"] = refs.get(item["ref_paper_id"], {"state": "missing_paper"})
        found = values.get(item["ref_paper_id"])  # deleted between the two reads: none
        if found is not None and item.get("ref", {}).get("state") in ("ok", "missing_object"):
            item["ref"] = {**item["ref"], "paper_values": found}
    return shown


def _pointer(item: dict[str, Any]) -> tuple[str, str, str]:
    return (item["kind"], item["ref_paper_id"], item["ref_object_id"])


def custom_edge_kinds(db: sqlite3.Connection) -> list[str]:
    """The kinds readers wrote themselves on any canvas, once each, latest used first. Read from
    the lines that show, so a kind none of them uses any more is gone from the list."""
    rows = db.execute(
        f"SELECT kind FROM {SHOWN_LINES} WHERE kind NOT IN (SELECT value FROM json_each(?))"
        " GROUP BY kind ORDER BY MAX(updated_at) DESC, kind LIMIT ?",
        (json.dumps(sorted(BUILT_IN_KINDS)), int(MAX_LISTED_KINDS)),
    )
    return [row[0] for row in rows]


def list_spaces(db: sqlite3.Connection, collection_id: str | None) -> list[dict[str, Any]]:
    rows = db.execute(
        """
        SELECT s.id, s.title, c.id AS collection_id,
            (SELECT COUNT(*) FROM topic_space_items i WHERE i.space_id = s.id) AS item_count,
            MAX(
                s.updated_at,
                COALESCE((SELECT MAX(updated_at) FROM topic_space_frames f WHERE f.space_id = s.id), s.updated_at),
                COALESCE((SELECT MAX(updated_at) FROM topic_space_items i WHERE i.space_id = s.id), s.updated_at),
                COALESCE((SELECT MAX(updated_at) FROM topic_space_edges e WHERE e.space_id = s.id), s.updated_at),
                -- A numbered save that only deleted leaves no row with its time.
                COALESCE((SELECT MAX(changed_at) FROM save_receipts r WHERE r.scope = 'topic_space:' || s.id), s.updated_at)
            ) AS updated_at
        FROM topic_spaces s LEFT JOIN collections c ON c.id = s.collection_id
        WHERE ? IS NULL OR c.id = ?
        ORDER BY updated_at DESC, s.id
        """,
        (collection_id, collection_id),
    )
    return [dict(row) for row in rows]


# --- Routes ---------------------------------------------------------------------------------


class NewSpace(_Row):
    title: Annotated[str, Field(min_length=1, max_length=200)]
    collection_id: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    attrs: Attrs = Field(default_factory=dict)


def _parse[M: BaseModel](model: type[M], body: Any) -> M:
    """Validated here rather than by FastAPI: its 422 repeats the input, and cannot write back an
    Infinity a sender put in its JSON."""
    try:
        return model.model_validate(body)
    except ValidationError as error:
        where = ".".join(str(part) for part in error.errors()[0]["loc"])
        rows = _rows_named(body, error)
        raise Invalid(
            f"画布内容不对（{where}）：{_message(error)}" if where else _message(error),
            **({"rows": rows} if rows else {}),
        ) from error


def _message(error: ValidationError) -> str:
    """The first thing wrong, as the web app can translate it."""
    return _sentence(error.errors(include_url=False, include_input=False)[0]["msg"])


def _sentence(message: str) -> str:
    """One of the sentences raised here without pydantic's "Value error, " before it (its own
    messages are English already)."""
    return message.removeprefix("Value error, ")


def _rows_named(body: Any, error: ValidationError) -> dict[str, list[dict[str, str]]]:
    """The rows of a save that are wrong, in the shape of `conflicts`: each once, with the first
    thing wrong with it, said as `detail` says it. The title counts as one. What belongs to no row
    with an id is left to `detail`."""
    named: dict[str, dict[str, str]] = {}
    for found in error.errors(include_url=False, include_input=False):
        table, *where = found["loc"] or ("",)
        ident: Any = None
        if table == "title":
            ident = "title"
        elif table in ("frames", "items", "edges") and len(where) > 1:
            part, at = where[:2]
            row = body[table][part][at] if isinstance(at, int) else None
            ident = row.get("id") if isinstance(row, dict) else row if part == "delete" else None
        if isinstance(ident, str) and re.fullmatch(ROW_ID, ident):
            named.setdefault(str(table), {}).setdefault(ident, _sentence(found["msg"]))
    return {
        table: [{"id": ident, "message": message} for ident, message in rows.items()]
        for table, rows in named.items()
    }


async def _json_body(request: Request) -> Any:
    """The request's JSON, read no further than MAX_BODY_BYTES: every row can be within its own
    limits and the whole still far more than a canvas page ever sends."""
    limit = MAX_BODY_BYTES
    too_large = TooLarge(f"一次提交不能超过 {limit // (1024 * 1024)} MB")
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > limit:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise too_large
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as error:
        raise Invalid("请求体不是 JSON") from error


def create_topic_spaces_router(connect: Callable[[], sqlite3.Connection]) -> APIRouter:
    router = APIRouter(prefix="/api/topic-spaces")

    @router.get("")
    def get_spaces(collection_id: str | None = Query(default=None, max_length=200)):
        with closing(connect()) as db:
            return {"items": list_spaces(db, collection_id)}

    @router.post("", status_code=201)
    def post_space(raw: Any = Depends(_json_body)):
        body = _parse(NewSpace, raw)
        with closing(connect()) as db:
            with db:
                space_id = create_space(db, body.title, body.collection_id, body.attrs)
                return read_space(db, space_id)

    # Before /{space_id}: a path, not a canvas.
    @router.get("/edge-kinds")
    def get_edge_kinds():
        with closing(connect()) as db:
            return {"kinds": custom_edge_kinds(db)}

    @router.get("/{space_id}")
    def get_space(space_id: str):
        with closing(connect()) as db:
            return read_space(db, space_id)

    @router.patch("/{space_id}")
    def patch_space(space_id: str, raw: Any = Depends(_json_body)):
        body = _parse(Patch, raw)
        with closing(connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                # In the same transaction: what this write left, not a later write's too.
                return save(db, space_id, body)

    @router.post("/{space_id}/saves/settle")
    def settle_save(space_id: str, raw: Any = Depends(_json_body)):
        ref = _parse(SaveRef, raw)
        with closing(connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                return settle(db, space_id, ref)

    @router.post("/{space_id}/items")
    def post_items(space_id: str, raw: Any = Depends(_json_body)):
        body = _parse(Send, raw)
        with closing(connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                added, existing = send_items(db, space_id, body.items)
                shown = read_space(db, space_id)
            return {**shown, "added": added, "existing": existing}

    @router.delete("/{space_id}")
    def delete_space(space_id: str):
        with closing(connect()) as db, db:
            if not db.execute("DELETE FROM topic_spaces WHERE id = ?", (space_id,)).rowcount:
                raise NotFound("专题画布不存在")
            save_receipts.forget(db, _scope(space_id))
        return {"deleted": space_id}

    return router
