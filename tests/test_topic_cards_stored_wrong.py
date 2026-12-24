"""A canvas stays readable and savable whatever the data its cards point into says (#54).

A card reads its content from data other modules keep: a paper's record, a reading guide, a
highlight, a locked source, a figure entry, a critique mark. That data may be written wrong, by
other code or from a bundle. Whatever any one field of it holds, only the cards pointing at it may
change (a card on something inside a paper reads 「原处已不在」, a paper card loses what it cannot
show); every other card reads as before, and the canvas is read and saved with an answer a browser
can parse.

Each case writes one bad value into one stored field of a copy of one seeded library, then reads
and saves the canvas the way the routes do. A seeded random mix writes several at once.
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_migration_sync import _upload
from test_topic_spaces import (
    TEXTS,
    _claim,
    _guide,
    _highlight,
    _highlights,
    _inbox,
    _paper_with_everything,
    _send,
    _send_objects,
    _space,
)

from xuntu import main
from xuntu.knowledge import topic_objects, topic_spaces

DEEP = "[" * 5000 + "]" * 5000  # nested past what a JSON reader recurses into


class NotUtf8:
    """Text stored as bytes that are not UTF-8 (#93): SQLite keeps them in a TEXT column as they
    are, which no write of this program makes, but another tool or a damaged file can."""

    BYTES = b"a\xffb"

    def __repr__(self) -> str:
        return "NotUtf8"


NOT_UTF8 = NotUtf8()
#: (name, value). `None` as a JSON value is a null; for a column it is NULL.
BAD: list[tuple[str, Any]] = [
    ("nan", math.nan),
    ("inf", math.inf),
    ("-inf", -math.inf),
    ("huge-int", 10**400),
    ("big-int", 2**60),
    ("true", True),
    ("false", False),
    ("null", None),
    ("empty-text", ""),
    ("list", []),
    ("object", {}),
    ("object-with-nan", {"x": math.nan}),
    ("three-numbers", [1, 2, 3]),
    ("four-texts", ["a", "b", "c", "d"]),
    ("zero", 0),
    ("negative", -5),
    ("far-page", 10**12),
    ("long-text", "长" * 1_000_000),
    ("control-text", "\x00\x07​‮控制"),
    ("lone-surrogate", "\ud800"),
    ("deep", DEEP),
    ("bytes", b"\xff\xfe\x00"),
    ("not-utf8", NOT_UTF8),
]


def _set(target: Any, path: tuple, value: Any) -> Any:
    """`target` with the value at `path` replaced (made, when it is not there)."""
    if not path:
        return value
    head, *rest = path
    if isinstance(target, list) and isinstance(head, int):
        while len(target) <= head:
            target.append({})
        target[head] = _set(target[head], tuple(rest), value)
        return target
    if not isinstance(target, dict):
        target = {}
    target[head] = _set(target.get(head), tuple(rest), value)
    return target


def _json_text(value: Any) -> str:
    """JSON as SQLite keeps it: NaN and Infinity as written; DEEP and bytes have no JSON form."""
    if isinstance(value, bytes):
        raise TypeError("bytes are not JSON")
    marker = "\u0001DEEP\u0001"

    def swap(node: Any) -> Any:
        if node == DEEP:
            return marker
        if isinstance(node, dict):
            return {k: swap(v) for k, v in node.items()}
        if isinstance(node, list):
            return [swap(v) for v in node]
        return node

    return json.dumps(swap(value), allow_nan=True).replace(json.dumps(marker), DEEP)


Writer = Callable[[sqlite3.Connection, Any], None]


MARK = "\u0001NOT-UTF8\u0001"


def _in_json(table: str, column: str, where: str, args: tuple, path: tuple) -> Writer:
    def write(db: sqlite3.Connection, value: Any) -> None:
        (text,) = db.execute(f"SELECT {column} FROM {table} WHERE {where}", args).fetchone()
        if value is NOT_UTF8:
            # A string at `path`, its bytes not UTF-8, in JSON that is otherwise as it was.
            whole = _json_text(_set(json.loads(text), path, MARK)).encode()
            raw = whole.replace(json.dumps(MARK).encode(), b'"' + NotUtf8.BYTES + b'"')
            db.execute(f"UPDATE {table} SET {column} = CAST(? AS TEXT) WHERE {where}", (raw, *args))
            return
        whole = _set(json.loads(text), path, value)
        db.execute(f"UPDATE {table} SET {column} = ? WHERE {where}", (_json_text(whole), *args))

    return write


def _column(table: str, column: str, where: str, args: tuple) -> Writer:
    def write(db: sqlite3.Connection, value: Any) -> None:
        if value is NOT_UTF8:
            db.execute(
                f"UPDATE {table} SET {column} = CAST(? AS TEXT) WHERE {where}",
                (NotUtf8.BYTES, *args),
            )
            return
        if isinstance(value, dict | list):
            value = _json_text(value)
        db.execute(f"UPDATE {table} SET {column} = ? WHERE {where}", (value, *args))

    return write


class Library:
    """One seeded library, kept as a file; each case reads a copy of it in memory."""

    def __init__(self, data: Path, space: str, paper: str, other: str, objects: dict[str, str]):
        self.file = data / "xuntu.sqlite3"
        self.space, self.paper, self.other, self.objects = space, paper, other, objects

    def copy(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        with closing(sqlite3.connect(self.file)) as source:
            source.backup(db)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Library]:
    root = tmp_path_factory.mktemp("stored-wrong")
    (root / "library").mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main, "DATA", root / "data")
        patch.setattr(main, "LIBRARY", root / "library")
        patch.delenv("XUNTU_ZOTERO_DB", raising=False)
        with TestClient(main.app) as client:
            paper, objects = _paper_with_everything(client)
            # A claim and a note whose source names only a page and the highlight h2, as one made
            # from a highlight does: they go where h2 is (and so does the 朱批 on h2).
            borrowing = {"page": 1, "annotationId": "h2"}
            _guide(
                client,
                paper,
                [
                    _claim("c-1", TEXTS["claim_title"], TEXTS["claim"]),
                    {**_claim("c-hl", "借位置的论点", "合成论点"), "source": borrowing},
                ],
                [
                    _inbox("ai-inbox-1", TEXTS["note"]),
                    {**_inbox("n-hl", "借位置的笔记"), "source": borrowing},
                ],
            )
            # A seal, so that what a seal reads from can be stored wrong too (#56).
            stamped = client.put(f"/api/papers/{paper}/verdict", json={"verdict": "trash"})
            assert stamped.status_code == 200, stamped.text
            other = _upload(client, 640)
            client.patch(f"/api/papers/{other}/metadata", json={"title": "另一篇", "year": "2020"})
            _highlights(client, other, _highlight("o1", "另一篇的高亮"))
            space = _space(client)["id"]
            _send(client, space, {"kind": "paper", "ref_paper_id": paper})
            _send(client, space, {"kind": "paper", "ref_paper_id": other})
            _send_objects(client, space, paper, objects)
            _send_objects(client, space, paper, {"claim": "c-hl", "note": "n-hl"})
            _send(
                client, space, {"kind": "highlight", "ref_paper_id": other, "ref_object_id": "o1"}
            )
            _send(client, space, {"kind": "free", "title": "便签"})
        with closing(sqlite3.connect(root / "data" / "xuntu.sqlite3")) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        yield Library(root / "data", space, paper, other, objects)


def _fields(lib: Library) -> dict[str, tuple[Writer, set[str]]]:
    """Each stored field a card reads: how to write it, and the cards it may change (by kind;
    "paper" is the paper card, "*" every card on that paper)."""
    p, o = lib.paper, lib.objects
    hl = ("highlights", "id = ?", ("h1",))
    anchor = ("anchors", "id = ?", (o["anchor"],))
    guide = ("material_overviews", "material_id = ?", (p,))
    material = ("material_curation", "paper_id = ? AND item_id = ?", (p, o["material"]))
    problem = ("paper_problems", "id = ?", (o["problem"],))
    paper = ("papers", "id = ?", (p,))
    fields: dict[str, tuple[Writer, set[str]]] = {}
    for column in ("color", "quote", "comment", "mark_type", "locator_json"):
        fields[f"highlight.{column}"] = (_column(hl[0], column, hl[1], hl[2]), {"highlight"})
    for path in [
        ("position",),
        ("position", "pageIndex"),
        ("position", "rects"),
        ("position", "rects", 0),
        ("position", "rects", 0, 1),
        ("blockId",),
    ]:
        name = "highlight.locator." + ".".join(map(str, path))
        fields[name] = (_in_json(*hl[:1], "locator_json", hl[1], hl[2], path), {"highlight"})
    for column in ("quote", "anchor_kind", "locator_json"):
        fields[f"anchor.{column}"] = (_column(anchor[0], column, anchor[1], anchor[2]), {"anchor"})
    for path in [
        ("page",),
        ("position",),
        ("position", "pageIndex"),
        ("position", "rects", 0),
        ("webAnchor",),
        ("webAnchor", "blockId"),
    ]:
        name = "anchor.locator." + ".".join(map(str, path))
        fields[name] = (_in_json(anchor[0], "locator_json", anchor[1], anchor[2], path), {"anchor"})
    fields["guide"] = (_column(guide[0], "guide_json", guide[1], guide[2]), {"claim", "note"})
    for path in [
        ("claims",),
        ("claims", 0),
        ("claims", 0, "id"),
        ("claims", 0, "title"),
        ("claims", 0, "statement"),
        ("claims", 0, "source"),
        ("claims", 0, "source", "page"),
        ("claims", 0, "source", "position"),
        ("claims", 0, "source", "position", "rects"),
        ("claims", 0, "source", "webAnchor"),
        ("claims", 0, "source", "webAnchor", "blockId"),
        ("claims", 0, "source", "annotationId"),
        ("inbox",),
        ("inbox", 0),
        ("inbox", 0, "id"),
        ("inbox", 0, "kind"),
        ("inbox", 0, "title"),
        ("inbox", 0, "body"),
        ("inbox", 0, "source"),
        ("inbox", 0, "source", "page"),
    ]:
        name = "guide." + ".".join(map(str, path))
        fields[name] = (
            _in_json(guide[0], "guide_json", guide[1], guide[2], path),
            {"claim"} if path[0] == "claims" else {"note"},
        )
    fields["material.payload"] = (
        _column(material[0], "payload_json", material[1], material[2]),
        {"material"},
    )
    for key in ("kind", "label", "title", "excerpt", "page", "rect", "block_id", "tex"):
        fields[f"material.{key}"] = (
            _in_json(material[0], "payload_json", material[1], material[2], (key,)),
            {"material"},
        )
    fields["material.rect.0"] = (
        _in_json(material[0], "payload_json", material[1], material[2], ("rect", 0)),
        {"material"},
    )
    for column in ("kind", "severity", "note", "quote", "highlight_id"):
        fields[f"problem.{column}"] = (
            _column(problem[0], column, problem[1], problem[2]),
            {"problem"},
        )
    fields["paper.payload"] = (_column(paper[0], "payload", paper[1], paper[2]), {"*"})
    # What a card's source is now reads the paper's seal (#56).
    fields["verdict.verdict"] = (_column("paper_verdicts", "verdict", "paper_id = ?", (p,)), {"*"})
    fields["verdict.seal"] = (_column("verdict_grades", "seal", "key = ?", ("trash",)), {"*"})
    for path in [
        ("title",),
        ("authors",),
        ("authors", 0),
        ("year",),
        ("pdf_info",),
        ("pdf_info", "pages"),
        ("pdf_info", "pages", 0),
        ("pdf_info", "pages", 0, "height"),
    ]:
        name = "paper." + ".".join(map(str, path))
        fields[name] = (_in_json(paper[0], "payload", paper[1], paper[2], path), {"*"})
    return fields


def _strict(answer: Any) -> Any:
    """The answer as the routes send it (Starlette's JSONResponse), read back as a browser would."""

    def refuse(literal: str) -> Any:
        raise ValueError(f"not JSON for a browser: {literal}")

    text = json.dumps(answer, ensure_ascii=False, allow_nan=False).encode("utf-8")
    shown = json.loads(text, parse_constant=refuse)

    def numbers(node: Any) -> None:
        if isinstance(node, bool):
            return
        if isinstance(node, int) and abs(node) > 2**53:
            raise ValueError(f"a browser reads {node} as another number")
        for child in (
            node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
        ):
            numbers(child)

    numbers(shown)
    return shown


SAFE = 2**53


def _text(value: Any) -> bool:
    return isinstance(value, str)


def _number(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and abs(value) <= SAFE
    )


def _well_formed(item: dict) -> None:
    """What a card's `ref` may hold, whatever the data said."""
    if item["kind"] == "free":
        assert "ref" not in item
        return
    ref = dict(item["ref"])
    if ref["state"] != "missing_paper":
        # What a lens frame's axes fall back on (#55): a year, numbers and option keys only.
        values = ref.pop("paper_values")
        assert set(values) == {"year", "fields"}
        assert values["year"] is None or type(values["year"]) is int
        assert all(_number(v) or _text(v) for v in values["fields"].values())
    if ref["state"] == "missing_paper":
        assert ref == {"state": "missing_paper"}
        return
    if ref["state"] == "ok":  # what the source is now (#56): digests of the parts of its kind
        assert set(ref["now"]) <= {"seal", "marks", "self"}
        assert all(isinstance(d, str) and len(d) == 12 for d in ref["now"].values())
        assert "verdict" not in ref or _text(ref["verdict"])
    if item["kind"] == "paper":
        assert ref["state"] == "ok"
        assert set(ref) - {"verdict"} == {"state", "title", "authors", "year", "now"}
        assert _text(ref["title"]) and all(_text(a) for a in ref["authors"])
        assert ref["year"] is None or _text(ref["year"]) or _number(ref["year"])
        return
    assert ref["state"] in ("ok", "missing_object")
    assert _text(ref["paper_title"])
    assert ref["year"] is None or _text(ref["year"]) or _number(ref["year"])
    if ref["state"] == "missing_object":
        assert set(ref) == {"state", "paper_title", "year"}
        return
    assert set(ref) <= {
        "state",
        "paper_title",
        "year",
        "heading",
        "text",
        "comment",
        "tag",
        "color",
        "tex",
        "place",
        "region",
        "now",
        "verdict",
    }
    for key in ("heading", "text", "comment", "tag", "color", "tex"):
        assert key not in ref or _text(ref[key]), (key, ref)
    place = ref["place"]
    assert (
        place is None
        or (set(place) == {"block"} and _text(place["block"]) and place["block"])
        or (
            set(place) == {"page", "fraction"}
            and type(place["page"]) is int
            and 1 <= place["page"] <= 100_000
            and _number(place["fraction"])
            and 0 <= place["fraction"] <= 1
        )
    ), place
    if "region" in ref:
        region = ref["region"]
        assert set(region) == {"page", "rect"} and type(region["page"]) is int
        assert 1 <= region["page"] <= 100_000
        assert len(region["rect"]) == 4 and all(_number(v) for v in region["rect"])


def _read_and_save(lib: Library, db: sqlite3.Connection) -> dict:
    """Read the canvas, save a change to it and send cards in, as the routes do; every answer must
    be JSON. The cards sent are on the other paper and the paper itself, which are as they were."""
    shown = _strict(topic_spaces.read_space(db, lib.space))
    with db:
        patch = topic_spaces.Patch.model_validate(
            {"items": {"upsert": [{"id": "after", "kind": "free", "x": 0, "y": 0}]}}
        )
        saved = _strict(topic_spaces.save(db, lib.space, patch))
    assert any(item["id"] == "after" for item in saved["items"])
    with db:
        sent = [
            topic_spaces.SendItem(kind="highlight", ref_paper_id=lib.other, ref_object_id="o1"),
            topic_spaces.SendItem(kind="paper", ref_paper_id=lib.paper),
        ]
        added, existing = topic_spaces.send_items(db, lib.space, sent)
        _strict(topic_spaces.read_space(db, lib.space))
    assert len(added) == 1 and len(existing) == 1
    return shown


def _cards(shown: dict) -> dict[tuple[str, str | None], dict]:
    return {(i["kind"], i["ref_paper_id"], i["ref_object_id"]): i for i in shown["items"]}


@pytest.fixture(scope="module")
def baseline(library: Library) -> dict:
    with closing(library.copy()) as db:
        shown = _strict(topic_spaces.read_space(db, library.space))
    for item in shown["items"]:
        _well_formed(item)
        if item["kind"] != "free":
            assert item["ref"]["state"] == "ok", item
    return _cards(shown)


def _cases() -> list[tuple[str, str]]:
    # The fields are known only once the library is made; names are enough to choose them.
    names = [
        *(f"highlight.{c}" for c in ("color", "quote", "comment", "mark_type", "locator_json")),
        *(
            "highlight.locator." + p
            for p in (
                "position",
                "position.pageIndex",
                "position.rects",
                "position.rects.0",
                "position.rects.0.1",
                "blockId",
            )
        ),
        *(f"anchor.{c}" for c in ("quote", "anchor_kind", "locator_json")),
        *(
            "anchor.locator." + p
            for p in (
                "page",
                "position",
                "position.pageIndex",
                "position.rects.0",
                "webAnchor",
                "webAnchor.blockId",
            )
        ),
        "guide",
        *(
            "guide." + p
            for p in (
                "claims",
                "claims.0",
                "claims.0.id",
                "claims.0.title",
                "claims.0.statement",
                "claims.0.source",
                "claims.0.source.page",
                "claims.0.source.position",
                "claims.0.source.position.rects",
                "claims.0.source.webAnchor",
                "claims.0.source.webAnchor.blockId",
                "claims.0.source.annotationId",
                "inbox",
                "inbox.0",
                "inbox.0.id",
                "inbox.0.kind",
                "inbox.0.title",
                "inbox.0.body",
                "inbox.0.source",
                "inbox.0.source.page",
            )
        ),
        "material.payload",
        *(
            f"material.{k}"
            for k in (
                "kind",
                "label",
                "title",
                "excerpt",
                "page",
                "rect",
                "block_id",
                "tex",
                "rect.0",
            )
        ),
        *(f"problem.{c}" for c in ("kind", "severity", "note", "quote", "highlight_id")),
        "paper.payload",
        "verdict.verdict",
        "verdict.seal",
        *(
            "paper." + p
            for p in (
                "title",
                "authors",
                "authors.0",
                "year",
                "pdf_info",
                "pdf_info.pages",
                "pdf_info.pages.0",
                "pdf_info.pages.0.height",
            )
        ),
    ]
    return [(field, value) for field in names for value, _ in BAD]


VALUES = dict(BAD)
#: Cases that cannot be written at all (SQLite or JSON has no form for the value): counted, not run.
NOT_WRITABLE: list[str] = []


def _content(ref: dict) -> dict:
    return {key: value for key, value in ref.items() if key != "now"}


def _affected(lib: Library, which: set[str], item: dict) -> bool:
    if item["ref_paper_id"] != lib.paper:
        return False
    return "*" in which or item["kind"] in which


@pytest.mark.parametrize(("field", "value"), _cases(), ids=lambda part: str(part)[:40])
def test_one_field_holding_anything_changes_only_the_cards_on_it(
    library: Library, baseline: dict, field: str, value: str
) -> None:
    writer, which = _fields(library)[field]
    # `claims` and `inbox` share `material_overviews.guide_json`; when `deep` hits `json.loads`'s
    # recursion limit (CPython 3.12 on Windows), the whole column is unreadable, so both kinds drop.
    if value == "deep" and field.startswith("guide."):
        which = {"claim", "note"}
    with closing(library.copy()) as db:
        try:
            with db:
                writer(db, VALUES[value])
        except (TypeError, OverflowError, UnicodeEncodeError, sqlite3.Error) as error:
            NOT_WRITABLE.append(f"{field}={value}")
            pytest.skip(f"no stored form: {error!r}"[:120])
        shown = _read_and_save(library, db)
    for key, item in _cards(shown).items():
        _well_formed(item)
        if item["kind"] == "free":
            continue
        if key in baseline and not _affected(library, which, item):
            # What the source is now may change on this paper's cards: that is what it is for.
            assert _content(item["ref"]) == _content(baseline[key]["ref"]), (field, value, key)
            if item["ref_paper_id"] != library.paper:
                assert item["ref"] == baseline[key]["ref"], (field, value, key)
        elif key in baseline and item["kind"] == "paper":
            assert item["ref"]["state"] == "ok"  # the paper is here, whatever its record says
        if field.startswith("verdict.") and key in baseline:
            # A seal stored wrong is not the cards' sources gone: they read as they did.
            assert item["ref"]["state"] == baseline[key]["ref"]["state"], (field, value, key)


def test_many_fields_at_once_still_only_change_the_cards_on_them(
    library: Library, baseline: dict
) -> None:
    chance = random.Random(54)
    fields = _fields(library)
    names = sorted(fields)
    for _ in range(150):
        chosen = [
            (chance.choice(names), chance.choice(BAD)[0]) for _ in range(chance.randint(3, 6))
        ]
        with closing(library.copy()) as db:
            written = []
            for field, value in chosen:
                try:
                    with db:
                        fields[field][0](db, VALUES[value])
                    written.append((field, value))
                except (TypeError, ValueError, OverflowError, RecursionError, sqlite3.Error):
                    pass  # an earlier write left nothing to write into, or no stored form
            shown = _read_and_save(library, db)
        for key, item in _cards(shown).items():
            _well_formed(item)
            if item["kind"] != "free" and key in baseline and item["ref_paper_id"] != library.paper:
                assert item["ref"] == baseline[key]["ref"], (written, key)


@pytest.mark.parametrize(
    "field",
    [
        "highlight.locator.position.rects.0.1",
        "guide.inbox.0.kind",
        "material.kind",
        "problem.kind",
        "paper.year",
        "paper.title",
        "anchor.locator.page",
    ],
)
def test_the_routes_answer_too(
    library: Library, tmp_path: Path, field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same through HTTP: a page reads and saves the canvas, and sends a card in."""
    data = tmp_path / "data"
    data.mkdir()
    with closing(library.copy()) as db, closing(sqlite3.connect(data / "xuntu.sqlite3")) as out:
        try:
            with db:
                _fields(library)[field][0](db, math.nan)
        except sqlite3.IntegrityError:  # NaN is NULL to SQLite, and the column takes none
            with db:
                _fields(library)[field][0](db, math.inf)
        db.backup(out)
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as client:
        got = client.get(f"/api/topic-spaces/{library.space}")
        assert got.status_code == 200, got.text
        _strict(got.json())
        saved = client.patch(
            f"/api/topic-spaces/{library.space}",
            json={"items": {"upsert": [{"id": "after", "kind": "free", "x": 0, "y": 0}]}},
        )
        assert saved.status_code == 200, saved.text
        sent = client.post(
            f"/api/topic-spaces/{library.space}/items",
            json={"items": [{"kind": "paper", "ref_paper_id": library.paper}]},
        )
        assert sent.status_code in (200, 422), sent.text


BORROWED = [
    "locator_json",
    "position",
    "position.pageIndex",
    "position.rects",
    "position.rects.0",
    "position.rects.0.1",
    "blockId",
]


@pytest.mark.parametrize(
    ("field", "value"), [(f, v) for f in BORROWED for v, _ in BAD], ids=lambda part: str(part)[:40]
)
def test_a_highlight_stored_wrong_leaves_the_cards_that_borrow_its_place(
    library: Library, baseline: dict, field: str, value: str
) -> None:
    """Review round 3: a 朱批, and a claim or note whose source names only a highlight, go where that
    highlight is. Whatever its place holds, they stay readable: a place that does not pass is not
    borrowed (the claim and note keep the page their source names, the 朱批 has none)."""
    table, where, args = "highlights", "id = ?", ("h2",)
    path = tuple(int(p) if p.isdigit() else p for p in field.split("."))
    writer = (
        _column(table, "locator_json", where, args)
        if field == "locator_json"
        else _in_json(table, "locator_json", where, args, path)
    )
    with closing(library.copy()) as db:
        try:
            with db:
                writer(db, VALUES[value])
        except (TypeError, OverflowError, UnicodeEncodeError, sqlite3.Error) as error:
            pytest.skip(f"no stored form: {error!r}"[:120])
        shown = _read_and_save(library, db)
    cards = _cards(shown)
    for key in (
        ("problem", library.paper, library.objects["problem"]),
        ("claim", library.paper, "c-hl"),
        ("note", library.paper, "n-hl"),
    ):
        _well_formed(cards[key])
        assert cards[key]["ref"]["state"] == "ok", (field, value, key, cards[key]["ref"])
    for kind in ("claim", "note"):  # the highlight's place, or else the page their source names
        assert cards[(kind, library.paper, f"{kind[0]}-hl")]["ref"]["place"] is not None


NOT_UTF8_THROUGH_ROUTES = [
    # What the data review of !63 wrote, and the tables it did not try. A paper's record is in the
    # table above only: a server does not start on one that is not UTF-8 (`bootstrap_legacy_storage`
    # reads every record first), which is so on main too and is not the canvas's.
    ("highlight.quote", "highlight"),
    ("highlight.comment", "highlight"),
    ("problem.note", "problem"),
    ("guide", "claim"),
    ("guide.claims.0.title", "claim"),
    ("anchor.quote", "anchor"),
    ("anchor.locator_json", "anchor"),
    ("material.payload", "material"),
    ("material.label", "material"),
]


@pytest.mark.parametrize(("field", "kind"), NOT_UTF8_THROUGH_ROUTES)
def test_text_that_is_not_utf8_breaks_only_the_card_on_it_through_the_routes(
    library: Library, tmp_path: Path, field: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#93: bytes that are not UTF-8 in a TEXT column a card reads no longer make the whole canvas
    fail. The card on it reads 「原处已不在」 (a paper's record loses what it cannot show); the
    canvas is read, saved and sent into."""
    data = tmp_path / "data"
    data.mkdir()
    with closing(library.copy()) as db, closing(sqlite3.connect(data / "xuntu.sqlite3")) as out:
        with db:
            _fields(library)[field][0](db, NOT_UTF8)
        db.backup(out)
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as client:
        got = client.get(f"/api/topic-spaces/{library.space}")
        assert got.status_code == 200, got.text
        cards = _cards(_strict(got.json()))
        for item in cards.values():
            _well_formed(item)
        card = cards[(kind, library.paper, library.objects[kind])]
        assert card["ref"]["state"] == "missing_object", card["ref"]
        other = cards[("highlight", library.other, "o1")]
        assert other["ref"]["state"] == "ok"
        saved = client.patch(
            f"/api/topic-spaces/{library.space}",
            json={"items": {"upsert": [{"id": "after", "kind": "free", "x": 0, "y": 0}]}},
        )
        assert saved.status_code == 200, saved.text
        _strict(saved.json())
        sent = client.post(
            f"/api/topic-spaces/{library.space}/items",
            json={
                "items": [
                    {"kind": "paper", "ref_paper_id": library.paper},
                    {"kind": "highlight", "ref_paper_id": library.other, "ref_object_id": "o1"},
                ]
            },
        )
        assert sent.status_code == 200, sent.text
        _strict(sent.json())
        # The broken one itself is refused in words, not with a 500.
        ident = library.objects[kind]
        again = client.post(
            f"/api/topic-spaces/{library.space}/items",
            json={"items": [{"kind": kind, "ref_paper_id": library.paper, "ref_object_id": ident}]},
        )
        assert again.status_code == 422, again.text
        assert again.json()["detail"] == "要送入的那一处还没存下或已不在这篇文献里，没有送入"


def _one(lib: Library, write: Callable[[sqlite3.Connection], None]) -> dict:
    with closing(lib.copy()) as db:
        with db:
            write(db)
        return _cards(_read_and_save(lib, db))


def test_a_colour_that_is_not_a_hex_colour_is_not_sent(library: Library, baseline: dict) -> None:
    """Data review of !63, second item: what a card shows as a colour is a #hex colour or nothing
    of it goes out; a page would put it into a style."""
    cards = _one(
        library,
        lambda db: db.execute(
            "UPDATE highlights SET color = 'javascript:alert(1)' WHERE id = 'h1'"
        ),
    )
    assert cards[("highlight", library.paper, "h1")]["ref"]["state"] == "missing_object"
    assert (
        cards[("highlight", library.other, "o1")]["ref"]
        == baseline[("highlight", library.other, "o1")]["ref"]
    )


def test_a_block_id_too_long_to_send_is_not_cut_and_sent(library: Library) -> None:
    """A block id cut short would send the reader to another block, or none: the card reads
    「原处已不在」 instead."""

    def write(db: sqlite3.Connection) -> None:
        _in_json("highlights", "locator_json", "id = ?", ("h1",), ("blockId",))(db, "b" * 600)

    cards = _one(library, write)
    assert cards[("highlight", library.paper, "h1")]["ref"]["state"] == "missing_object"


def test_a_figure_entry_the_reader_took_back_is_not_a_card(library: Library) -> None:
    """Only the reader's own figures (`op = 'add'`) are cards: one changed to another op is not."""
    cards = _one(
        library,
        lambda db: db.execute(
            "UPDATE material_curation SET op = 'hide' WHERE paper_id = ? AND item_id = ?",
            (library.paper, library.objects["material"]),
        ),
    )
    material = cards[("material", library.paper, library.objects["material"])]
    assert material["ref"]["state"] == "missing_object"


def test_only_what_a_card_shows_goes_out() -> None:
    """The check on the way out is a list of what may go: a key not on it makes the card read as
    「原处已不在」, it does not go out beside the rest."""
    assert topic_objects._shown({"text": "合成", "extra": "x"}) is None
    # What the source is now, too, goes out only as the server writes it (#56).
    for now in ({"seal": "bad"}, {"seal": "a" * 12, "extra": "b" * 12}, ["a" * 12]):
        assert topic_objects._shown({"text": "合成", "now": now}) is None, now
    assert set(topic_objects._shown({"text": "合成", "color": "#ffd400"}) or {}) == {
        "text",
        "color",
        "place",
    }


def test_reading_leaves_the_connection_reading_text_as_it_did(library: Library) -> None:
    """#93: text is read leniently only while the cards read; the connection is given back as it
    was, also when the reading fails, since the same connection goes on to write."""
    with closing(library.copy()) as db:
        before = db.text_factory
        topic_spaces.read_space(db, library.space)
        assert db.text_factory is before
        with db:
            topic_spaces.send_items(
                db,
                library.space,
                [
                    topic_spaces.SendItem(
                        kind="highlight", ref_paper_id=library.other, ref_object_id="o1"
                    )
                ],
            )
        assert db.text_factory is before

        def fail(*_: Any) -> None:
            raise RuntimeError("合成的失败")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(topic_objects, "_problems", fail)
            with pytest.raises(RuntimeError):
                topic_spaces.read_space(db, library.space)
        assert db.text_factory is before
