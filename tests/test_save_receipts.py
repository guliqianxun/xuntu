"""A page can number its saves of a canvas and ask what became of one (#80).

A save whose answer never came may have been written or not. The page asks (`saves/settle`)
instead of guessing from the content; a save that has not come by then is closed, so that it
changes nothing if it comes after all. A request without `save` works as it always did: that is
`test_topic_spaces.py`, which knows nothing of any of this.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_migration_sync import HOME, LAPTOP, Machines, _export, _import, machines  # noqa: F401
from test_topic_spaces import (  # noqa: F401
    TOPIC_TABLES,
    _by_id,
    _edge,
    _note,
    _patch,
    _read,
    _rows,
    _small_canvas,
    _space,
    client,
)

from xuntu import main
from xuntu.core import save_receipts, schema_migrations
from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.knowledge import topic_spaces
from xuntu.migration.tables import TABLES

NO_CONFLICTS: dict[str, list] = {"frames": [], "items": [], "edges": []}


def _ref(n: int, page: str = "page-a") -> dict[str, Any]:
    return {"page": page, "n": n}


def _settle(
    client: TestClient,  # noqa: F811
    space: str,
    n: int,
    page: str = "page-a",
    status: int = 200,
) -> dict:
    got = client.post(f"/api/topic-spaces/{space}/saves/settle", json=_ref(n, page))
    assert got.status_code == status, got.text
    return got.json()


def _stored() -> dict[str, list[dict]]:
    """What the four canvas tables hold, times included."""
    return {table: _rows(table) for table in TOPIC_TABLES}


def _receipts() -> list[dict]:
    with closing(main.connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM save_receipts ORDER BY seq")]


# --- A save is written once -----------------------------------------------------------------


def test_the_same_save_twice_is_written_once_and_answered_as_the_first_time(
    client: TestClient,  # noqa: F811
) -> None:
    space = _small_canvas(client)
    page = _by_id(_read(client, space)["items"])
    _patch(client, space, items={"upsert": [_note("c2", x=7)]})  # elsewhere
    save = {
        "save": _ref(1),
        "items": {
            "upsert": [{**page["c1"], "title": "这一页"}, {**page["c2"], "title": "旧的一版"}]
        },
        "edges": {"upsert": [_edge("e9", "c1", "c3")]},
    }
    first = _patch(client, space, **save)
    assert first["conflicts"]["items"] == [{"id": "c2", "reason": "changed"}]
    assert "e9" in _by_id(first["edges"])
    assert first["written_at"] == _by_id(first["items"])["c1"]["updated_at"]

    # Changed elsewhere in between: the second answer shows the canvas as it is now.
    _patch(client, space, items={"upsert": [{**_note("c1"), "title": "别处后来改的"}]})
    before = _stored()
    again = _patch(client, space, **save)
    assert _stored() == before, "nothing is written, no time moves"
    assert _by_id(again["items"])["c1"]["title"] == "别处后来改的"
    for key in ("conflicts", "written_at"):
        assert again[key] == first[key], key


def test_a_save_that_comes_after_a_later_one_changes_nothing(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client)["id"]
    _patch(client, space, save=_ref(1), items={"upsert": [_note("n9")]})
    _patch(client, space, save=_ref(2), items={"upsert": [_note("n1", x=2)]})
    before = _stored()
    late = _patch(
        client, space, 409, save=_ref(1), items={"upsert": [_note("n1", x=1), _note("n0")]}
    )
    assert _stored() == before
    # As when it is asked about: whether it was written once is no longer known.
    assert late["detail"] == "这个页面后来又保存过，说不清这一次的结果"
    assert _settle(client, space, 2)["written_at"] is not None, "and the later one is still known"


def test_a_number_means_something_only_for_one_page_and_one_canvas(
    client: TestClient,  # noqa: F811
) -> None:
    one, other = _space(client)["id"], _space(client)["id"]
    _patch(client, one, save=_ref(1), items={"upsert": [_note("n1")]})
    for space, page in ((other, "page-a"), (one, "page-b")):
        assert _patch(client, space, save=_ref(1, page), items={"upsert": [_note("n2")]})[
            "written_at"
        ]
        assert "n2" in _by_id(_read(client, space)["items"])
    assert _settle(client, one, 1)["written_at"] != _settle(client, other, 1)["written_at"]


def test_a_refused_save_was_not_written_and_its_number_is_still_good(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client)["id"]
    before = _stored()
    _patch(client, space, 422, save=_ref(1), items={"upsert": [_note("n1"), {"id": "n2"}]})
    assert (_stored(), _receipts()) == (before, [])
    assert _patch(client, space, save=_ref(1), items={"upsert": [_note("n1")]})["written_at"]


def test_the_receipt_and_the_rows_are_written_together_or_not_at_all(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = _space(client)["id"]
    before = _stored()

    def fails(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(save_receipts, "record", fails)
    with pytest.raises(RuntimeError, match="the disk is full"):
        _patch(client, space, save=_ref(1), items={"upsert": [_note("n1")]})
    assert (_stored(), _receipts()) == (before, [])


@pytest.mark.parametrize("second", ["the same save", "the question"])
def test_two_requests_at_once_for_one_number_make_one_save(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    second: str,
) -> None:
    """The number is looked up and the save written under one lock. The first request waits, once it
    has looked, for the second to look as well: with the lock it waits in vain."""
    space = _space(client)["id"]
    looked = threading.Barrier(2, timeout=0.7)
    find = save_receipts.find

    def look(*args: Any) -> Any:
        found = find(*args)
        if found is None:
            try:
                looked.wait()
            except threading.BrokenBarrierError:
                pass
        return found

    monkeypatch.setattr(save_receipts, "find", look)
    path = f"/api/topic-spaces/{space}"
    body = {"save": _ref(1), "items": {"upsert": [_note("n1", x=1)]}}

    def save() -> Any:
        return client.patch(path, json=body)

    def ask() -> Any:
        return client.post(f"{path}/saves/settle", json=_ref(1))

    with ThreadPoolExecutor(2) as pool:
        answers = [
            running.result()
            for running in [
                pool.submit(save),
                pool.submit(ask if second == "the question" else save),
            ]
        ]
    assert [answer.status_code for answer in answers] == [200, 200]
    written = {answer.json()["written_at"] for answer in answers}
    assert len(written) == 1, "both are told the same"
    # Written, and then the receipt says when; or closed by the question, and then nothing is.
    [receipt] = _receipts()
    items = _read(client, space)["items"]
    if receipt["closed"]:
        assert (second, written, items) == ("the question", {None}, [])
    else:
        assert written == {receipt["written_at"]} == {item["updated_at"] for item in items}


# --- Asking what became of one ----------------------------------------------------------------


def test_asking_about_a_save_that_was_written_gives_its_answer(
    client: TestClient,  # noqa: F811
) -> None:
    space = _small_canvas(client)
    page = _by_id(_read(client, space)["items"])
    _patch(client, space, items={"upsert": [_note("c2", x=7)]})  # elsewhere
    saved = _patch(client, space, save=_ref(1), items={"upsert": [{**page["c2"], "title": "旧"}]})
    before = _stored()
    for _ in range(2):  # the answer to the question can be lost too
        assert _settle(client, space, 1) == saved
    assert _stored() == before


def test_a_save_asked_about_before_it_came_is_not_written_when_it_does(
    client: TestClient,  # noqa: F811
) -> None:
    space = _small_canvas(client)
    before = _stored()
    asked = _settle(client, space, 1)
    assert asked["written_at"] is None
    assert asked["conflicts"] == NO_CONFLICTS
    assert {key: asked[key] for key in _read(client, space)} == _read(client, space)

    late = _patch(client, space, save=_ref(1), title="晚到", items={"delete": ["c1"]})
    assert late["written_at"] is None
    assert _stored() == before
    assert _settle(client, space, 1)["written_at"] is None, "asked again: still not written"
    assert _patch(client, space, save=_ref(2), title="下一次")["title"] == "下一次"


def test_asking_about_an_earlier_save_than_the_last_is_refused_not_guessed(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client)["id"]
    for n in (1, 2):
        _patch(client, space, save=_ref(n), items={"upsert": [_note("n1", x=n)]})
    before = _receipts()
    refused = _settle(client, space, 1, status=409)
    assert refused["detail"] == "这个页面后来又保存过，说不清这一次的结果"
    assert _receipts() == before


def test_two_pages_that_share_a_name_are_not_told_a_save_was_never_written(
    client: TestClient,  # noqa: F811
) -> None:
    """A page copied with its name (a duplicated tab): the other one has saved since. The first
    hears that nobody can say, and has to read the canvas again; "not written" would have it send
    its rows once more, over whatever came after."""
    space = _space(client)["id"]
    _patch(client, space, save=_ref(1), items={"upsert": [_note("n1", title="这一页写的")]})
    _patch(client, space, save=_ref(2), items={"upsert": [_note("n1", title="另一页后写的")]})
    before = _stored()
    assert "written_at" not in _settle(client, space, 1, status=409)
    assert _stored() == before


def test_asking_about_a_canvas_that_is_gone(client: TestClient) -> None:  # noqa: F811
    assert _settle(client, "nowhere", 1, status=404)["detail"] == "专题画布不存在"
    assert _receipts() == []


@pytest.mark.parametrize(
    "ref",
    [
        {"page": "page-a"},
        {"n": 1},
        {"page": "page-a", "n": 0},
        {"page": "page-a", "n": 2**63},  # more than SQLite holds
        {"page": "page-a", "n": 1.5},
        {"page": "page-a", "n": True},
        {"page": "", "n": 1},
        {"page": "a b", "n": 1},
        {"page": "p" * 65, "n": 1},
        {"page": "page-a", "n": 1, "then": 2},
    ],
)
def test_a_reference_that_cannot_be_right_is_refused(client: TestClient, ref: dict) -> None:  # noqa: F811
    space = _small_canvas(client)
    before = _stored()
    _patch(client, space, 422, save=ref, title="不该写")
    asked = client.post(f"/api/topic-spaces/{space}/saves/settle", json=ref)
    assert asked.status_code == 422, asked.text
    assert (_stored(), _receipts()) == (before, [])


@pytest.mark.parametrize("before", ["refused", "never came", "comes late"])
def test_a_number_above_one_from_a_page_with_no_receipt_is_a_save_like_any(
    client: TestClient,  # noqa: F811
    before: str,
) -> None:
    """Number 1 was refused, or is still on its way as the page closes and sends 2."""
    space = _space(client)["id"]
    first = {"save": _ref(1), "items": {"upsert": [_note("n1", x=1), _note("undone")]}}
    if before == "refused":
        _patch(client, space, 422, save=_ref(1), items={"upsert": [{"id": "n1"}]})
    second = _patch(client, space, save=_ref(2), items={"upsert": [_note("n1", x=2)]})
    assert second["written_at"] is not None
    if before == "comes late":
        _patch(client, space, 409, **first)
    assert [(i["id"], i["x"]) for i in _read(client, space)["items"]] == [("n1", 2)]
    assert _patch(client, space, save=_ref(3), title="接着")["title"] == "接着"


def test_asking_for_a_number_above_one_with_no_receipt_closes_it_and_those_before(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client)["id"]
    before = _stored()
    for _ in range(2):
        assert _settle(client, space, 2)["written_at"] is None
    _patch(client, space, 409, save=_ref(1), items={"upsert": [_note("n1")]})
    assert _patch(client, space, save=_ref(2), title="晚到")["written_at"] is None
    assert _stored() == before


def test_a_canvas_that_is_gone_is_said_to_be_gone(client: TestClient) -> None:  # noqa: F811
    space = _space(client)["id"]
    _patch(client, space, save=_ref(1), items={"upsert": [_note("n1")]})
    client.delete(f"/api/topic-spaces/{space}")
    assert _patch(client, space, 404, save=_ref(2), title="新的")["detail"] == "专题画布不存在"
    _settle(client, space, 2, status=404)


# --- One time for one save --------------------------------------------------------------------


def test_no_two_saves_of_a_canvas_have_the_same_time_even_when_they_only_delete(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = _small_canvas(client)
    now = time.time() + 5
    monkeypatch.setattr(topic_spaces, "time", SimpleNamespace(time=lambda: now))  # stands still
    times = [
        _patch(client, space, save=_ref(n), **{table: {"delete": [row]}})["written_at"]
        for n, (table, row) in enumerate([("edges", "e12"), ("items", "c2"), ("items", "c1")], 1)
    ]
    assert times == sorted(set(times)), times
    written = _patch(client, space, items={"upsert": [_note("n1")]})
    assert _by_id(written["items"])["n1"]["updated_at"] > times[-1]


def test_a_save_made_while_the_clock_was_fast_does_not_drag_later_ones_ahead(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = _small_canvas(client)
    now = time.time() + 5
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(topic_spaces, "time", clock)
    near = _patch(client, space, save=_ref(1, "near"), edges={"delete": ["e12"]})["written_at"]
    clock.time = lambda: now + 2 * topic_spaces.PIN_AHEAD
    far = _patch(client, space, save=_ref(1, "fast"), items={"delete": ["c1"]})["written_at"]
    clock.time = lambda: now
    after = _patch(client, space, save=_ref(1, "right"), items={"delete": ["c2"]})["written_at"]
    assert far > now + topic_spaces.PIN_AHEAD
    assert near < after < now + 1, "after the near one, not after the one far ahead"


def test_closing_a_number_keeps_when_the_page_last_saved(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    space = _small_canvas(client)
    now = time.time() + 5
    monkeypatch.setattr(topic_spaces, "time", SimpleNamespace(time=lambda: now))
    first = _patch(client, space, save=_ref(1), items={"delete": ["c1"]})["written_at"]
    listed = _listed(client, space)
    assert _settle(client, space, 2)["written_at"] is None
    assert _listed(client, space) == listed, "the list does not go back"
    second = _patch(client, space, save=_ref(1, "page-b"), items={"delete": ["c2"]})["written_at"]
    assert second > first
    [closed, _] = _receipts()
    assert (closed["n"], closed["closed"], closed["written_at"]) == (2, 1, first)


# --- The title --------------------------------------------------------------------------------


def test_a_title_changed_elsewhere_since_it_was_read_is_left_and_said(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client, "原题")["id"]
    _patch(client, space, title="别处改的")
    saved = _patch(
        client, space, title="这边改的", title_was="原题", items={"upsert": [_note("n1")]}
    )
    assert saved["title"] == "别处改的"
    assert saved["conflicts"] == {**NO_CONFLICTS, "title": [{"id": "title", "reason": "changed"}]}
    assert "n1" in _by_id(saved["items"]), "the rest of the save is written"


@pytest.mark.parametrize("here", ["原题", "两边一样"])
def test_a_title_nobody_else_changed_or_changed_to_the_same_is_no_conflict(
    client: TestClient,  # noqa: F811
    here: str,
) -> None:
    space = _space(client, "原题")["id"]
    _patch(client, space, title=here)
    saved = _patch(client, space, title="两边一样", title_was="原题")
    assert (saved["title"], saved["conflicts"]) == ("两边一样", NO_CONFLICTS)


def test_a_title_conflict_leaves_the_canvas_its_own_time_and_still_writes_its_settings(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client, "原题")["id"]
    _patch(client, space, title="别处改的")
    at = _read(client, space)["updated_at"]
    assert _patch(client, space, title="这边", title_was="原题")["updated_at"] == at
    both = _patch(client, space, title="这边", title_was="原题", attrs={"k": 1})
    assert (both["title"], both["attrs"]) == ("别处改的", {"k": 1})


# --- What a refusal points at -----------------------------------------------------------------


def test_a_refusal_names_every_row_that_is_wrong_and_writes_none(
    client: TestClient,  # noqa: F811
) -> None:
    space = _small_canvas(client)
    before = _stored()
    refused = _patch(
        client,
        space,
        422,
        items={"upsert": [_note("n1"), _note("n2", x="far"), _note("n3", x="far", width=0)]},
        edges={"upsert": [_edge("e1", "c1", "c2", kind="因​果"), _edge("e2", "c1", "c1")]},
    )
    assert _stored() == before
    assert {table: [row["id"] for row in rows] for table, rows in refused["rows"].items()} == {
        "items": ["n2", "n3"],  # once each, however many things are wrong with it
        "edges": ["e1", "e2"],
    }
    said = {row["id"]: row["message"] for row in refused["rows"]["edges"]}
    assert said == {
        "e1": "连线类型不能含控制字符或看不见的字符",
        "e2": "连线的两端不能是同一张卡",
    }
    assert refused["detail"].startswith("画布内容不对（items.upsert.1.x）：")
    # Each says what `detail` would say of it alone: the first thing wrong.
    alone = _patch(client, space, 422, items={"upsert": [_note("n3", x="far", width=0)]})
    assert (
        alone["detail"]
        == f"画布内容不对（items.upsert.0.x）：{refused['rows']['items'][1]['message']}"
    )


def test_a_title_that_is_refused_is_named_like_a_title_in_conflict(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client)["id"]
    refused = _patch(client, space, 422, title="", items={"upsert": [_note("n1", width=-1)]})
    assert {table: [row["id"] for row in rows] for table, rows in refused["rows"].items()} == {
        "title": ["title"],
        "items": ["n1"],
    }
    assert refused["detail"].endswith(refused["rows"]["title"][0]["message"])


@pytest.mark.parametrize(
    "body",
    [
        {"attrs": {"far": 10**400}},  # the canvas's settings, which are no row
        {"items": {"upsert": [{"kind": "free", "x": 0, "y": 0}]}},  # a row without an id
        {"items": {"upsert": ["n1", 3]}},  # not even an object
        {"items": {"upsert": [_note("n1"), _note("n1")]}},  # the batch, not one row
        {"frames": 3},
        [],
    ],
)
def test_a_refusal_with_no_row_to_name_names_none(client: TestClient, body: Any) -> None:  # noqa: F811
    space = _space(client)["id"]
    refused = client.patch(
        f"/api/topic-spaces/{space}",
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert refused.status_code == 422, refused.text
    assert "rows" not in refused.json()


@pytest.mark.parametrize(
    ("limit", "table", "rows"),
    [
        ("MAX_ITEMS", "items", [_note(i) for i in ("a", "b", "c", "d")]),
        (
            "MAX_FRAMES",
            "frames",
            [{"id": i, "x": 0, "y": 0, "width": 9, "height": 9} for i in ("a", "b", "c", "d")],
        ),
        ("MAX_EDGES", "edges", [_edge(i, "c1", "c2") for i in ("a", "b", "c", "d")]),
    ],
)
def test_without_room_only_the_rows_too_many_are_named(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    table: str,
    rows: list[dict],
) -> None:
    space = _small_canvas(client)
    here = _read(client, space)[table]
    monkeypatch.setattr(topic_spaces, limit, len(here) + 2)
    before = _stored()
    # One of them is there already: it takes no room.
    known = {**here[0], "color": None} if table != "edges" else here[0]
    refused = _patch(client, space, 422, **{table: {"upsert": [known, *rows]}})
    assert _stored() == before
    assert refused["rows"] == {
        table: [{"id": row, "message": refused["detail"]} for row in ("c", "d")]
    }
    left = _patch(client, space, **{table: {"upsert": [known, *rows[:2]]}})
    assert {"a", "b"} <= set(_by_id(left[table])), "the others fit"


# --- The list ---------------------------------------------------------------------------------


def _listed(client: TestClient, space: str) -> float:  # noqa: F811
    return _by_id(client.get("/api/topic-spaces").json()["items"])[space]["updated_at"]


@pytest.mark.parametrize(("table", "row"), [("edges", "e12"), ("frames", "f1"), ("items", "c3")])
def test_the_list_shows_that_something_was_deleted(
    client: TestClient,  # noqa: F811
    table: str,
    row: str,
) -> None:
    space = _small_canvas(client)
    before = _listed(client, space)
    saved = _patch(client, space, save=_ref(1), **{table: {"delete": [row]}})
    assert _listed(client, space) == saved["written_at"] > before
    assert _read(client, space)["updated_at"] == saved["updated_at"], "the canvas's own time stays"


def test_the_list_does_not_move_for_a_save_that_never_came_or_for_another_canvas(
    client: TestClient,  # noqa: F811
) -> None:
    space, other = _small_canvas(client), _small_canvas(client)
    before = _listed(client, space)
    _settle(client, space, 1)
    _patch(client, other, save=_ref(1), edges={"delete": ["e12"]})
    assert _listed(client, space) == before


def test_a_save_that_changes_nothing_does_not_move_the_list(client: TestClient) -> None:  # noqa: F811
    space = _small_canvas(client)
    _patch(client, space, save=_ref(1), edges={"delete": ["e12"]})
    listed, stored = _listed(client, space), _stored()
    card = _by_id(_read(client, space)["items"])["c2"]
    title = _read(client, space)["title"]
    nothing = [
        {},
        {"items": {"upsert": [card]}},
        {"items": {"upsert": [{**card, "updated_at": 5.0, "title": "旧"}]}},
        {"items": {"delete": ["gone-already"]}, "frames": {"delete": ["nor-this"]}},
        {"title": "这边", "title_was": "那边"},
        {"title": title, "title_was": "两边改成了一样的"},
    ]
    for n, body in enumerate(nothing, start=2):
        assert _patch(client, space, save=_ref(n), **body)["written_at"], "taken all the same"
        assert _stored() == stored, body
        assert _listed(client, space) == listed, body
    # The time of the last save goes on, and that is another time.
    [receipt] = _receipts()
    assert receipt["changed_at"] == listed < receipt["written_at"]


def test_a_deletion_in_the_list_does_not_decide_what_an_import_keeps(
    machines: Machines,  # noqa: F811
) -> None:
    """#80 S16: the canvas's own time, by which a bundle merges, is not the list's."""
    with machines.on(HOME) as home:
        space = _small_canvas(home)
        bundle = _export(home)
    with machines.on(LAPTOP) as laptop:
        _import(laptop, bundle)
        _patch(laptop, space, title="乙改的标题")
        bundle = _export(laptop)
    with machines.on(HOME) as home:
        deleted = _patch(home, space, save=_ref(1), edges={"delete": ["e12"]})["written_at"]
        _import(home, bundle)
        assert _read(home, space)["title"] == "乙改的标题"
        assert _listed(home, space) >= deleted
        assert [row["page"] for row in _receipts()] == ["page-a"], "none came with the bundle"


# --- Keeping them ------------------------------------------------------------------------------


def test_only_the_latest_receipts_are_kept_by_order_of_writing_not_by_the_clock(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(save_receipts, "KEEP", 3)
    space = _space(client)["id"]
    clock = SimpleNamespace(time=lambda: 4e9)  # far ahead for the first one, then back
    monkeypatch.setattr(topic_spaces, "time", clock)
    _patch(client, space, save=_ref(1, "fast"), items={"upsert": [_note("n2")]})
    clock.time = time.time
    _settle(client, space, 1, "waiting")
    # One page saving over and over takes one place, however often.
    for n in range(1, 9):
        _patch(client, space, save=_ref(n, "busy"), items={"upsert": [_note("n1", x=n)]})
    assert [row["page"] for row in _receipts()] == ["fast", "waiting", "busy"]
    # The first written goes, though its time is the latest and another has none at all.
    _patch(client, space, save=_ref(1, "last"), items={"upsert": [_note("n3")]})
    assert [row["page"] for row in _receipts()] == ["waiting", "busy", "last"]
    # One that saves again is the newest: a page still in use is not the next to go.
    _patch(client, space, save=_ref(2, "waiting"), items={"upsert": [_note("n4")]})
    _patch(client, space, save=_ref(1, "more"), items={"upsert": [_note("n5")]})
    assert [row["page"] for row in _receipts()] == ["last", "waiting", "more"]


def test_ten_thousand_are_kept() -> None:
    assert save_receipts.KEEP == 10_000


def test_a_canvas_deleted_takes_its_receipts_and_no_others(
    client: TestClient,  # noqa: F811
) -> None:
    gone, stays = _space(client)["id"], _space(client)["id"]
    for space in (gone, stays):
        _patch(client, space, save=_ref(1), items={"upsert": [_note("n1")]})
    assert client.delete(f"/api/topic-spaces/{gone}").status_code == 200
    assert len(_receipts()) == 1
    assert _settle(client, stays, 1)["written_at"]
    _patch(client, gone, 404, save=_ref(2), title="回不来")
    assert len(_receipts()) == 1


def test_what_a_later_version_adds_to_an_outcome_is_left_and_not_passed_on(
    client: TestClient,  # noqa: F811
) -> None:
    space = _space(client)["id"]
    saved = _patch(client, space, save=_ref(1), items={"upsert": [_note("n1")]})
    with closing(main.connect()) as db, db:
        outcome = json.loads(db.execute("SELECT outcome_json FROM save_receipts").fetchone()[0])
        outcome["later"] = {"n1": 1.5}
        db.execute("UPDATE save_receipts SET outcome_json = ?", (json.dumps(outcome),))
    assert _settle(client, space, 1) == saved
    assert json.loads(_receipts()[0]["outcome_json"])["later"] == {"n1": 1.5}


# --- A request that knows nothing of this -------------------------------------------------------


def test_a_save_without_a_number_leaves_no_receipt_and_moves_no_listed_time(
    client: TestClient,  # noqa: F811
) -> None:
    space = _small_canvas(client)
    before = _listed(client, space)
    saved = _patch(client, space, edges={"delete": ["e12"]})
    assert (_receipts(), _listed(client, space)) == ([], before)
    assert math.isfinite(saved["written_at"])


# --- The table ----------------------------------------------------------------------------------


def test_a_library_from_before_the_receipts_gets_the_table_once_and_keeps_what_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = next(
        version for version, name, _ in schema_migrations.MIGRATIONS if name == "v10_save_receipts"
    )
    before = tuple(m for m in schema_migrations.MIGRATIONS if m[0] < number)
    with closing(sqlite3.connect(tmp_path / "before.sqlite3")) as db:
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", before)
        monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", number - 1)
        assert run_schema_migrations(db) == number - 1
        db.execute(
            "INSERT INTO topic_spaces (id, title, created_at, updated_at) VALUES ('s', '海雾', 1, 2)"
        )
        db.commit()

        def everything() -> dict[str, list[tuple]]:
            names = [
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
                )
            ]
            return {
                name: db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall() for name in names
            }

        old = everything()
        assert "save_receipts" not in old
        monkeypatch.undo()

        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        new = everything()
        assert new.pop("save_receipts") == []
        ledger = new.pop("schema_migrations")
        assert ledger[: len(before)] == old.pop("schema_migrations"), "none is run again"
        assert new == old
        save_receipts.record(db, "topic_space:s", "page-a", 1, 3.0, True, {"conflicts": {}})
        db.commit()
        kept = everything()
        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        assert everything() == kept, "running again changes nothing"


def test_the_receipts_stay_on_this_machine() -> None:
    policy = TABLES["save_receipts"]
    assert (policy.in_migration_bundle, policy.in_peer_sync) == (False, False)
    assert policy.note
