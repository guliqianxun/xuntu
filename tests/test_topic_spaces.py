"""Topic canvases (#51): stored row by row, cards point at papers, saved one row at a time.

Only the backend: the canvas page is #53. Every test runs on its own data under tmp_path.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from test_migration_sync import _collection, _upload

from xuntu import main
from xuntu.core import schema_migrations
from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.knowledge import topic_spaces
from xuntu.migration.common import Merge
from xuntu.migration.domains import topic_spaces as canvas_domain

WEB_SRC = Path(__file__).resolve().parents[1] / "apps" / "web" / "src"
TOPIC_TABLES = ("topic_spaces", "topic_space_frames", "topic_space_items", "topic_space_edges")


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as test_client:
        yield test_client


def _space(client: TestClient, title: str = "海雾", **extra: object) -> dict:
    made = client.post("/api/topic-spaces", json={"title": title, **extra})
    assert made.status_code == 201, made.text
    return made.json()


def _patch(client: TestClient, space_id: str, status: int = 200, **body: object) -> dict:
    # Sent as text: the client would refuse to write Infinity, which a page or a peer might.
    done = client.patch(
        f"/api/topic-spaces/{space_id}",
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert done.status_code == status, done.text
    return done.json()


def _note(ident: str, x: float = 0, **extra: object) -> dict:
    return {"id": ident, "kind": "free", "x": x, "y": 0, "title": ident, **extra}


def _paper_card(ident: str, paper_id: str, **extra: object) -> dict:
    return {"id": ident, "kind": "paper", "ref_paper_id": paper_id, "x": 0, "y": 0, **extra}


def _edge(ident: str, start: str, end: str, **extra: object) -> dict:
    return {"id": ident, "from_item_id": start, "to_item_id": end, "kind": "supports", **extra}


def _nested(depth: int) -> dict:
    """A JSON object `depth` levels deep."""
    value: dict = {}
    for _ in range(depth - 1):
        value = {"a": value}
    return value


def _by_id(rows: list[dict]) -> dict[str, dict]:
    return {row["id"]: row for row in rows}


def _rows(table: str) -> list[dict]:
    with closing(main.connect()) as db:
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]


# --- S1 -------------------------------------------------------------------------------------


def test_a_canvas_is_made_written_row_by_row_read_back_and_deleted(client: TestClient) -> None:
    fog = _collection(client, "海雾")
    space = _space(client, collection_id=fog)
    assert space["collection_id"] == fog
    assert (space["frames"], space["items"], space["edges"]) == ([], [], [])

    _patch(
        client,
        space["id"],
        title="海雾机理",
        attrs={"terms": ["黄渤海"]},
        frames={
            "upsert": [
                {
                    "id": "f1",
                    "title": "起源",
                    "x": 0,
                    "y": 0,
                    "width": 400,
                    "height": 300,
                    "color": "teal",
                    "binding": {"later": [1, 2]},
                }
            ]
        },
        items={
            "upsert": [
                _note("n1", body_markdown="**雾**", frame_id="f1", attrs={"nudge": {"dx": 3}}),
                _note("n2", x=500, width=200, height=120, color="amber"),
            ]
        },
        edges={
            "upsert": [_edge("e1", "n1", "n2", from_side="right", to_side="left", attrs={"w": 2.5})]
        },
    )
    again = client.get(f"/api/topic-spaces/{space['id']}").json()
    assert again["title"] == "海雾机理"
    assert again["attrs"] == {"terms": ["黄渤海"]}
    assert all(row["updated_at"] > 0 for key in ("frames", "items", "edges") for row in again[key])
    frame = again["frames"][0]
    assert (frame["title"], frame["width"], frame["color"], frame["binding"]) == (
        "起源",
        400,
        "teal",
        {"later": [1, 2]},
    )
    items = _by_id(again["items"])
    assert items["n1"]["frame_id"] == "f1"
    assert items["n1"]["body_markdown"] == "**雾**"
    assert items["n1"]["attrs"] == {"nudge": {"dx": 3}}
    assert "ref" not in items["n1"]
    assert (items["n2"]["width"], items["n2"]["color"], items["n2"]["frame_id"]) == (
        200,
        "amber",
        None,
    )
    edge = again["edges"][0]
    assert (edge["from_side"], edge["to_side"], edge["kind"], edge["attrs"]) == (
        "right",
        "left",
        "supports",
        {"w": 2.5},
    )

    listed = client.get("/api/topic-spaces").json()["items"]
    assert [(s["id"], s["title"], s["collection_id"], s["item_count"]) for s in listed] == [
        (space["id"], "海雾机理", fog, 2)
    ]
    assert client.get("/api/topic-spaces", params={"collection_id": "elsewhere"}).json() == {
        "items": []
    }

    assert client.delete(f"/api/topic-spaces/{space['id']}").status_code == 200
    assert client.get(f"/api/topic-spaces/{space['id']}").status_code == 404
    for table in TOPIC_TABLES:
        assert _rows(table) == [], table


@pytest.mark.parametrize(
    "body",
    [
        {"items": {"upsert": [_note("n1", kind="note")]}},
        {"items": {"upsert": [_note("n1", x=float("inf"))]}},
        {"items": {"upsert": [_note("n1", x=True)]}},
        {"items": {"upsert": [_note("bad id")]}},
        {"items": {"upsert": [_note("n1", label="x")]}},
        {"items": {"upsert": [_note("n1", ref_object_id="h1")]}},
        {"items": {"upsert": [_note("n1", attrs=[1])]}},
        {"items": {"upsert": [_note("n1", attrs={"big": "x" * 17_000})]}},
        # Small but deep enough that reading it back would fail for good.
        {"items": {"upsert": [_note("n1", attrs=_nested(1500))]}},
        {
            "frames": {
                "upsert": [
                    {"id": "f", "x": 0, "y": 0, "width": 1, "height": 1, "binding": _nested(33)}
                ]
            }
        },
        {"items": {"upsert": [_note("n1", body_markdown="x" * 20_001)]}},
        {"items": {"upsert": [_note("n1", color="pink")]}},
        {"items": {"upsert": [_paper_card("c1", "p1", label="x" * 81)]}},
        {"items": {"upsert": [{"id": "c1", "kind": "paper", "x": 0, "y": 0}]}},
        {"frames": {"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 0, "height": 1}]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n1")]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="")]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="   ")]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="长" * 21)]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="因\n果")]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="因\u0000果")]}},
        # Not trimmed away either (review of !47, round 1).
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="\n因果")]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", kind="因果\t")]}},
        {"edges": {"upsert": [_edge("e1", "n1", "n2", from_side="middle")]}},
        {"title": ""},
        # #71 S9: the same row twice in one batch is a mistake, not "the later one wins".
        {"items": {"upsert": [_note("n1"), _note("n1", x=5)]}},
        {"items": {"upsert": [], "delete": ["n2", {"id": "n2"}]}},
        {"items": {"upsert": [], "delete": [{"id": "n2", "updated_at": float("inf")}]}},
        # Review round 1: in both lists, which one the page meant cannot be told.
        {"items": {"upsert": [_note("n2", x=9)], "delete": ["n2"]}},
        {
            "frames": {
                "upsert": [{"id": "f1", "x": 0, "y": 0, "width": 1, "height": 1}],
                "delete": ["f1"],
            }
        },
        # #71 S10: a browser would read this whole number as Infinity.
        {"items": {"upsert": [_note("n1", attrs={"n": 10**400})]}},
        {"attrs": {"n": [-(10**400)]}},
    ],
)
def test_content_that_cannot_be_right_is_refused_whole_and_nothing_changes(
    client: TestClient, body: dict
) -> None:
    space = _space(client)
    _patch(client, space["id"], items={"upsert": [_note("n1"), _note("n2")]})
    before = client.get(f"/api/topic-spaces/{space['id']}").json()
    # Valid rows in the same batch do not go in either.
    body.setdefault("items", {"upsert": []})["upsert"].append(_note("n3"))
    _patch(client, space["id"], status=422, **body)
    assert client.get(f"/api/topic-spaces/{space['id']}").json() == before


def test_a_paper_card_sent_in_without_its_paper_says_so(client: TestClient) -> None:
    space = _space(client)
    url = f"/api/topic-spaces/{space['id']}/items"
    unnamed = client.post(url, json={"items": [{"kind": "paper"}]})
    assert unnamed.status_code == 422 and unnamed.json()["detail"] == "文献卡要指向一篇文献"
    absent = client.post(url, json={"items": [{"kind": "paper", "ref_paper_id": "nope"}]})
    assert absent.status_code == 422 and absent.json()["detail"] == "文献不存在"
    paper = _upload(client, 500)
    placed = client.post(url, json={"items": [{"kind": "paper", "ref_paper_id": paper}]})
    assert placed.status_code == 200
    # Already on the canvas is no reason to let through what no card may hold.
    junk = client.post(
        url, json={"items": [{"kind": "paper", "ref_paper_id": paper, "title": "x"}]}
    )
    assert junk.status_code == 422


def test_a_canvas_names_a_real_category_and_unknown_ones_are_not_found(client: TestClient) -> None:
    assert (
        client.post("/api/topic-spaces", json={"title": "t", "collection_id": "nope"}).status_code
        == 422
    )
    assert client.get("/api/topic-spaces/nope").status_code == 404
    assert client.patch("/api/topic-spaces/nope", json={}).status_code == 404
    assert client.delete("/api/topic-spaces/nope").status_code == 404
    assert client.post("/api/topic-spaces/nope/items", json={"items": []}).status_code == 404


def test_a_deleted_category_leaves_its_canvas_unfiled(client: TestClient) -> None:
    fog = _collection(client, "海雾")
    space = _space(client, collection_id=fog)
    version = client.get("/api/organization").json()["version"]
    gone = client.delete(f"/api/collections/{fog}", params={"base_version": version})
    assert gone.status_code == 200, gone.text
    assert client.get(f"/api/topic-spaces/{space['id']}").json()["collection_id"] is None
    assert client.get("/api/topic-spaces").json()["items"][0]["collection_id"] is None
    listed = client.get("/api/topic-spaces", params={"collection_id": fog}).json()
    assert listed == {"items": []}, "filed in no category, so not under the deleted one"


# --- S2 S3 ----------------------------------------------------------------------------------


def _retitle(paper_id: str, title: str) -> None:
    with closing(main.connect()) as db, db:
        payload = json.loads(
            db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()[0]
        )
        payload.update(title=title, authors=["A. Author"], year="MCMXCIX")
        db.execute("UPDATE papers SET payload = ? WHERE id = ?", (json.dumps(payload), paper_id))


def test_a_paper_card_holds_a_pointer_and_reads_the_paper_as_it_is_now(
    client: TestClient,
) -> None:
    paper = _upload(client, 500)
    space = _space(client)
    _retitle(paper, "Old title")
    sent = client.post(
        f"/api/topic-spaces/{space['id']}/items",
        json={"items": [{"kind": "paper", "ref_paper_id": paper}]},
    )
    assert sent.status_code == 200, sent.text
    card = sent.json()["items"][0]
    assert card["label"] == "Old title", "the label is the title when it was placed"

    _retitle(paper, "New title")
    card = client.get(f"/api/topic-spaces/{space['id']}").json()["items"][0]
    assert {k: v for k, v in card["ref"].items() if k != "now"} == {
        "state": "ok",
        "title": "New title",
        "authors": ["A. Author"],
        "year": "MCMXCIX",
        # For a lens frame's time axis (#55): no year it can place, so none.
        "paper_values": {"year": None, "fields": {}},
    }
    (row,) = _rows("topic_space_items")
    assert row["label"] == "Old title"
    stored = json.dumps({k: v for k, v in row.items() if k != "label"}, ensure_ascii=False)
    for copied in ("Old title", "New title", "A. Author", "MCMXCIX"):
        assert copied not in stored


def test_a_card_whose_paper_is_gone_stays_with_its_place_and_lines(client: TestClient) -> None:
    paper = _upload(client, 500)
    space = _space(client)
    _patch(
        client,
        space["id"],
        items={"upsert": [_paper_card("c1", paper, label="L", x=40), _note("n1")]},
        edges={"upsert": [_edge("e1", "c1", "n1")]},
    )
    assert client.delete(f"/api/papers/{paper}").status_code == 200
    canvas = client.get(f"/api/topic-spaces/{space['id']}")
    assert canvas.status_code == 200
    card = _by_id(canvas.json()["items"])["c1"]
    assert card["ref"] == {"state": "missing_paper"}
    assert (card["x"], card["label"]) == (40, "L")
    assert [e["id"] for e in canvas.json()["edges"]] == ["e1"]


# --- S4 S5 ----------------------------------------------------------------------------------


def test_a_card_sent_in_while_the_canvas_is_open_and_the_pages_own_edits_both_stay(
    client: TestClient,
) -> None:
    paper = _upload(client, 500)
    space = _space(client)
    _patch(client, space["id"], items={"upsert": [_note("n1"), _note("n2")]})
    open_page = client.get(f"/api/topic-spaces/{space['id']}").json()

    sent = client.post(
        f"/api/topic-spaces/{space['id']}/items",
        json={"items": [{"kind": "paper", "ref_paper_id": paper}]},
    )
    assert sent.status_code == 200, sent.text
    moved = {**_by_id(open_page["items"])["n1"], "x": 900}
    saved = _patch(
        client,
        space["id"],
        items={"upsert": [moved]},
        edges={"upsert": [_edge("e1", "n1", "n2")]},
    )
    items = _by_id(saved["items"])
    assert set(items) == {"n1", "n2", *sent.json()["added"]}
    assert items["n1"]["x"] == 900
    assert [e["id"] for e in saved["edges"]] == ["e1"]

    # Sending the same paper again does not put a second card on this canvas.
    again = client.post(
        f"/api/topic-spaces/{space['id']}/items",
        json={"items": [{"kind": "paper", "ref_paper_id": paper}]},
    ).json()
    assert again["added"] == [] and again["existing"] == sent.json()["added"]
    assert len(again["items"]) == 3
    # Only a card with a pointer is the same card twice; notes are each their own.
    notes = client.post(
        f"/api/topic-spaces/{space['id']}/items",
        json={"items": [{"kind": "free", "title": "a"}, {"kind": "free", "title": "a"}]},
    ).json()
    assert len(notes["added"]) == 2 and notes["existing"] == []


def test_only_the_rows_written_get_a_new_time_and_there_is_no_viewport_to_store(
    client: TestClient,
) -> None:
    space = _space(client)
    _patch(
        client,
        space["id"],
        frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 10, "height": 10}]},
        items={"upsert": [_note("n1"), _note("n2")]},
        edges={"upsert": [_edge("e1", "n1", "n2")]},
    )
    before = {table: _rows(table) for table in TOPIC_TABLES}
    _patch(client, space["id"], items={"upsert": [_note("n1", x=77)]})
    after = {table: _rows(table) for table in TOPIC_TABLES}
    for table in TOPIC_TABLES:
        if table != "topic_space_items":
            assert after[table] == before[table], table
    n1_before, n2_before = before["topic_space_items"]
    n1_after, n2_after = after["topic_space_items"]
    assert n2_after == n2_before
    assert n1_after["updated_at"] > n1_before["updated_at"]
    assert n1_after["created_at"] == n1_before["created_at"]
    columns = {
        column
        for table in TOPIC_TABLES
        for column in (row[1] for row in main.connect().execute(f"PRAGMA table_info({table})"))
    }
    assert not {c for c in columns if "viewport" in c or c in {"pan_x", "pan_y", "zoom"}}
    assert _patch(client, space["id"], status=422, viewport={"zoom": 2})


# --- S6 -------------------------------------------------------------------------------------


def test_deleting_a_frame_or_a_card_takes_only_that_and_the_canvas_takes_all(
    client: TestClient,
) -> None:
    space = _space(client)
    _patch(
        client,
        space["id"],
        frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 10, "height": 10}]},
        items={
            "upsert": [_note("n1", x=5, frame_id="f1"), _note("n2", frame_id="f1"), _note("n3")]
        },
        edges={"upsert": [_edge("e12", "n1", "n2"), _edge("e23", "n2", "n3")]},
    )
    before = _rows("topic_space_items")
    lines = _rows("topic_space_edges")

    after = _patch(client, space["id"], frames={"delete": ["f1"]})
    assert after["frames"] == []
    assert _rows("topic_space_items") == before, "members stay where they were, as they were"

    after = _patch(client, space["id"], items={"delete": ["n2"]})
    assert set(_by_id(after["items"])) == {"n1", "n3"}
    assert _rows("topic_space_edges") == lines, "its lines are kept, and do not show (#80)"

    client.delete(f"/api/topic-spaces/{space['id']}")
    for table in TOPIC_TABLES:
        assert _rows(table) == [], table


def test_a_line_or_card_pointing_at_something_just_deleted_elsewhere_is_kept(
    client: TestClient,
) -> None:
    space = _space(client)
    _patch(
        client,
        space["id"],
        frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 10, "height": 10}]},
        items={"upsert": [_note("n1"), _note("n2")]},
    )
    # Another page deletes n2 and the frame; this one has not seen that yet.
    _patch(client, space["id"], items={"delete": ["n2"]}, frames={"delete": ["f1"]})
    saved = _patch(
        client,
        space["id"],
        items={"upsert": [_note("n1", frame_id="f1"), _note("n4")]},
        edges={"upsert": [_edge("e1", "n1", "n2"), _edge("e2", "n1", "n4")]},
    )
    assert {e["id"] for e in saved["edges"]} == {"e1", "e2"}
    assert _by_id(saved["items"])["n1"]["frame_id"] == "f1"


# --- S11 ------------------------------------------------------------------------------------


def test_a_batch_that_would_pass_a_limit_is_refused_whole_and_says_what_is_left(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(topic_spaces, "MAX_ITEMS", 3)
    monkeypatch.setattr(topic_spaces, "MAX_EDGES", 1)
    monkeypatch.setattr(topic_spaces, "MAX_FRAMES", 1)
    papers = [_upload(client, width) for width in (500, 510)]
    space = _space(client)
    _patch(client, space["id"], items={"upsert": [_note("n1"), _note("n2")]})

    refused = client.post(
        f"/api/topic-spaces/{space['id']}/items",
        json={"items": [{"kind": "paper", "ref_paper_id": pid} for pid in papers]},
    )
    assert refused.status_code == 422
    assert "还能放 1 张" in refused.json()["detail"]
    refused = client.patch(
        f"/api/topic-spaces/{space['id']}",
        json={"items": {"upsert": [_note("n3"), _note("n4")]}},
    )
    assert refused.status_code == 422 and "还能放 1 张" in refused.json()["detail"]
    assert len(_rows("topic_space_items")) == 2

    # Rewriting rows that are already there is not adding.
    _patch(client, space["id"], items={"upsert": [_note("n1", x=1), _note("n2", x=2), _note("n3")]})
    refused = client.patch(
        f"/api/topic-spaces/{space['id']}",
        json={"edges": {"upsert": [_edge("e1", "n1", "n2"), _edge("e2", "n2", "n3")]}},
    )
    assert refused.status_code == 422 and "还能连 1 条" in refused.json()["detail"]
    # A line that will not show (its card is gone) does not use up the room.
    kept = _patch(
        client,
        space["id"],
        edges={"upsert": [_edge("e1", "n1", "n2"), _edge("e-gone", "n1", "gone")]},
    )
    assert {e["id"] for e in kept["edges"]} == {"e1", "e-gone"}
    refused = client.patch(
        f"/api/topic-spaces/{space['id']}",
        json={
            "frames": {
                "upsert": [{"id": f, "x": 0, "y": 0, "width": 1, "height": 1} for f in ("f1", "f2")]
            }
        },
    )
    assert refused.status_code == 422 and "还能放 1 个" in refused.json()["detail"]
    assert {e["id"] for e in _rows("topic_space_edges")} == {"e1", "e-gone"}
    assert _rows("topic_space_frames") == []


def test_a_deep_but_reasonable_json_column_is_kept(client: TestClient) -> None:
    space = _space(client)
    deep = _nested(topic_spaces.MAX_ATTRS_DEPTH)
    _patch(client, space["id"], attrs=deep, items={"upsert": [_note("n1", attrs=deep)]})
    canvas = client.get(f"/api/topic-spaces/{space['id']}").json()
    assert canvas["attrs"] == deep and canvas["items"][0]["attrs"] == deep


def test_a_line_kind_is_the_readers_own_short_text(client: TestClient) -> None:
    # #53: the seven built in keep their English keys; any other kind is stored as written.
    space = _space(client)
    canvas = _patch(
        client,
        space["id"],
        items={"upsert": [_note("a"), _note("b", 300), _note("c", 600)]},
        edges={
            "upsert": [
                _edge("e1", "a", "b", kind="refutes"),
                _edge("e2", "b", "c", kind="  因果链  "),
                _edge("e3", "a", "c", kind="长" * 20),
            ]
        },
    )
    kinds = {edge["id"]: edge["kind"] for edge in canvas["edges"]}
    assert kinds == {"e1": "refutes", "e2": "因果链", "e3": "长" * 20}


def test_at_most_fifty_written_kinds_are_listed_latest_first(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(topic_spaces, "MAX_LISTED_KINDS", 3)
    space = _space(client)["id"]
    cards = [_note(f"c{i}", i * 300) for i in range(6)]
    for i in range(5):
        _patch(
            client,
            space,
            items={"upsert": cards if i == 0 else []},
            edges={"upsert": [_edge(f"e{i}", f"c{i}", f"c{i + 1}", kind=f"类型{i}")]},
        )
    assert client.get("/api/topic-spaces/edge-kinds").json()["kinds"] == ["类型4", "类型3", "类型2"]


def test_the_kinds_readers_wrote_are_listed_once_while_some_line_uses_them(
    client: TestClient,
) -> None:
    first, second = _space(client, "一")["id"], _space(client, "二")["id"]
    cards = {"upsert": [_note("a"), _note("b", 300)]}
    _patch(client, first, items=cards, edges={"upsert": [_edge("e1", "a", "b", kind="因果链")]})
    _patch(
        client,
        second,
        items=cards,
        edges={
            "upsert": [
                _edge("e1", "a", "b", kind="因果链"),
                _edge("e2", "b", "a", kind="佐证"),
                _edge("e3", "a", "b", kind="supports"),
            ]
        },
    )
    listed = client.get("/api/topic-spaces/edge-kinds")
    assert listed.status_code == 200, listed.text
    assert sorted(listed.json()["kinds"]) == ["佐证", "因果链"]
    _patch(client, second, edges={"delete": ["e2"]})
    assert client.get("/api/topic-spaces/edge-kinds").json()["kinds"] == ["因果链"]


def test_the_canvas_limits_are_the_whiteboards() -> None:
    found = {}
    for path in WEB_SRC.rglob("*.ts"):
        for name, value in re.findall(
            r"export const (CANVAS_MAX_NODES|CANVAS_MAX_EDGES)\s*=\s*([\d_]+)",
            path.read_text(encoding="utf-8"),
        ):
            found.setdefault(name, set()).add(int(value.replace("_", "")))
    assert found == {
        "CANVAS_MAX_NODES": {topic_spaces.MAX_ITEMS},
        "CANVAS_MAX_EDGES": {topic_spaces.MAX_EDGES},
    }


# --- S13 ------------------------------------------------------------------------------------


def test_reading_canvases_writes_nothing(client: TestClient) -> None:
    paper = _upload(client, 500)
    space = _space(client)
    _patch(client, space["id"], items={"upsert": [_paper_card("c1", paper), _note("n1")]})
    with closing(main.connect()) as watcher:
        # data_version moves when another connection commits; the library runs in WAL mode, so
        # the main file alone could look unchanged after a write.
        assert watcher.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        before = watcher.execute("PRAGMA data_version").fetchone()[0]
        assert client.get("/api/topic-spaces").status_code == 200
        assert client.get(f"/api/topic-spaces/{space['id']}").status_code == 200
        assert watcher.execute("PRAGMA data_version").fetchone()[0] == before
        _patch(client, space["id"], items={"upsert": [_note("n1", x=1)]})
        assert watcher.execute("PRAGMA data_version").fetchone()[0] != before, "it does notice"


# --- S14 ------------------------------------------------------------------------------------


def test_a_library_at_7_takes_8_and_gets_the_canvas_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    up_to_seven = tuple(m for m in schema_migrations.MIGRATIONS if m[0] <= 7)
    with closing(sqlite3.connect(tmp_path / "v7.sqlite3")) as db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", up_to_seven)
        monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", 7)
        assert run_schema_migrations(db) == 7
        assert not set(TOPIC_TABLES) & {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        seven = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()

        monkeypatch.undo()
        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        assert ledger[:7] == seven
        assert ledger[7][:2] == (8, "v8_topic_spaces")
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        assert set(TOPIC_TABLES) <= names
        assert {"idx_topic_spaces_collection", "idx_topic_space_items_paper"} <= names
        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        assert (
            db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
            == ledger
        )


# --- #71: rows sent back with the time they were read at ----------------------------------------


def _read(client: TestClient, space_id: str) -> dict:
    got = client.get(f"/api/topic-spaces/{space_id}")
    assert got.status_code == 200, got.text
    return got.json()


def _as_sent(canvas: dict) -> dict:
    """Every row of a canvas as a page would send it back: exactly as it was read."""
    return {key: {"upsert": canvas[key]} for key in ("frames", "items", "edges")}


def _small_canvas(client: TestClient) -> str:
    space = _space(client)["id"]
    _patch(
        client,
        space,
        frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 50, "height": 50}]},
        items={"upsert": [_note("c1", x=222, frame_id="f1"), _note("c2"), _note("c3")]},
        edges={"upsert": [_edge("e12", "c1", "c2"), _edge("e23", "c2", "c3")]},
    )
    return space


def test_rows_sent_back_as_read_do_not_undo_a_change_made_elsewhere(client: TestClient) -> None:
    space = _small_canvas(client)
    page = _read(client, space)
    _patch(client, space, items={"upsert": [_note("c1", x=999, frame_id="f1")]})  # elsewhere

    sent = _as_sent(page)
    sent["items"]["upsert"] = [
        {**row, "title": "改过"} if row["id"] == "c2" else row for row in sent["items"]["upsert"]
    ]
    saved = _patch(client, space, **sent)
    items = _by_id(saved["items"])
    assert items["c1"]["x"] == 999, "the move made elsewhere stays"
    assert items["c2"]["title"] == "改过", "the page's own change goes in"
    assert saved["conflicts"] == {
        "frames": [],
        "items": [{"id": "c1", "reason": "changed"}],
        "edges": [],
    }
    # A row sent back just as it is here is not written, so it keeps its time.
    for key in ("frames", "items", "edges"):
        before = {row["id"]: row["updated_at"] for row in page[key]}
        for row in saved[key]:
            if row["id"] not in {"c1", "c2"}:
                assert row["updated_at"] == before[row["id"]], (key, row["id"])
    assert items["c2"]["updated_at"] > _by_id(page["items"])["c2"]["updated_at"]


def test_rows_deleted_elsewhere_do_not_come_back_half_way(client: TestClient) -> None:
    space = _small_canvas(client)
    page = _read(client, space)
    _patch(client, space, items={"delete": ["c1"]}, frames={"delete": ["f1"]})  # elsewhere

    saved = _patch(client, space, **_as_sent(page))
    assert saved["frames"] == []
    assert set(_by_id(saved["items"])) == {"c2", "c3"}
    assert saved["edges"] == page["edges"], "nobody deleted the line; it does not show"
    assert saved["conflicts"] == {
        "frames": [{"id": "f1", "reason": "deleted"}],
        "items": [{"id": "c1", "reason": "deleted"}],
        "edges": [],
    }


def test_a_delete_with_the_time_read_leaves_a_row_changed_elsewhere(client: TestClient) -> None:
    space = _small_canvas(client)
    page = _by_id(_read(client, space)["items"])
    _patch(client, space, items={"upsert": [_note("c1", x=5, title="别处")]})  # elsewhere

    saved = _patch(
        client,
        space,
        items={"delete": [{"id": "c1", "updated_at": page["c1"]["updated_at"]}, "c3"]},
    )
    items = _by_id(saved["items"])
    assert items["c1"]["title"] == "别处" and "c3" not in items
    assert saved["conflicts"]["items"] == [{"id": "c1", "reason": "changed"}]
    # With the time it was read at and nothing changed since, the delete goes through.
    saved = _patch(
        client,
        space,
        items={"delete": [{"id": "c1", "updated_at": items["c1"]["updated_at"]}]},
    )
    assert "c1" not in _by_id(saved["items"]) and saved["conflicts"]["items"] == []


def test_rows_without_the_time_read_still_go_the_way_they_did(client: TestClient) -> None:
    space = _small_canvas(client)
    _patch(client, space, items={"delete": ["c1"]})  # elsewhere
    saved = _patch(
        client,
        space,
        items={"upsert": [_note("c1", x=1), _note("c2", x=2)], "delete": ["c3"]},
    )
    items = _by_id(saved["items"])
    assert (items["c1"]["x"], items["c2"]["x"]) == (1, 2), "later wins; gone is put back"
    assert "c3" not in items
    assert saved["conflicts"] == {"frames": [], "items": [], "edges": []}


def test_deleting_a_frame_and_moving_its_card_in_one_save_is_no_conflict(
    client: TestClient,
) -> None:
    space = _small_canvas(client)
    card = _by_id(_read(client, space)["items"])["c1"]
    saved = _patch(
        client,
        space,
        frames={"delete": ["f1"]},
        items={"upsert": [{**card, "x": 7, "frame_id": None}]},
    )
    moved = _by_id(saved["items"])["c1"]
    assert (moved["x"], moved["frame_id"]) == (7, None)
    assert saved["conflicts"] == {"frames": [], "items": [], "edges": []}


# --- #71: labels, sending into a frame -----------------------------------------------------------


def test_a_paper_card_placed_by_patch_gets_the_title_as_its_label(client: TestClient) -> None:
    paper = _upload(client, 500)
    _retitle(paper, "T" * 90)
    space = _space(client)["id"]
    saved = _patch(
        client,
        space,
        items={"upsert": [_paper_card("here", paper), _paper_card("away", "not-here")]},
    )
    items = _by_id(saved["items"])
    assert items["here"]["label"] == "T" * 80
    assert items["away"]["label"] == ""


def test_cards_can_be_sent_into_a_frame_at_a_size(client: TestClient) -> None:
    space = _space(client)["id"]
    _patch(
        client, space, frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 9, "height": 9}]}
    )
    url = f"/api/topic-spaces/{space}/items"
    sent = client.post(
        url,
        json={
            "items": [{"kind": "free", "title": "a", "frame_id": "f1", "width": 300, "height": 80}]
        },
    )
    assert sent.status_code == 200, sent.text
    (card,) = sent.json()["items"]
    assert (card["frame_id"], card["width"], card["height"]) == ("f1", 300, 80)

    before = _read(client, space)
    for bad in ({"frame_id": "nope"}, {"width": 0}, {"height": float("inf")}):
        refused = client.post(
            url,
            content=json.dumps(
                {"items": [{"kind": "free", "title": "b"}, {"kind": "free", **bad}]}
            ),
            headers={"Content-Type": "application/json"},
        )
        assert refused.status_code == 422, bad
    assert _read(client, space) == before


# --- #71: how big a request may be -------------------------------------------------------------


def _full_normal_canvas() -> dict:
    """A canvas at every limit, every card a 500-character note with 1 KB of attrs."""
    attrs = {"k": "x" * 1000}
    return {
        "frames": {
            "upsert": [
                {"id": f"f{i}", "title": "框" * 20, "x": i, "y": i, "width": 300, "height": 200}
                for i in range(topic_spaces.MAX_FRAMES)
            ]
        },
        "items": {
            "upsert": [
                _note(f"n{i}", x=i, body_markdown="雾" * 500, frame_id=f"f{i % 200}", attrs=attrs)
                for i in range(topic_spaces.MAX_ITEMS)
            ]
        },
        "edges": {
            "upsert": [
                _edge(f"e{i}", f"n{i % 1000}", f"n{(i + 1 + i // 1000) % 1000}", label="线" * 10)
                for i in range(topic_spaces.MAX_EDGES)
            ]
        },
    }


def test_a_full_normal_canvas_is_far_under_the_request_limit(client: TestClient) -> None:
    body = json.dumps(_full_normal_canvas(), ensure_ascii=False).encode()
    assert len(body) * 5 <= topic_spaces.MAX_BODY_BYTES
    space = _space(client)["id"]
    saved = client.patch(
        f"/api/topic-spaces/{space}", content=body, headers={"Content-Type": "application/json"}
    )
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["items"]) == topic_spaces.MAX_ITEMS


def test_a_request_over_the_limit_is_refused_and_writes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _space(client)["id"]
    before = _read(client, space)
    limit = 64 * 1024
    monkeypatch.setattr(topic_spaces, "MAX_BODY_BYTES", limit)
    big = json.dumps({"items": {"upsert": [_note("n1", body_markdown="x" * limit)]}}).encode()
    sends = {
        ("post", "/api/topic-spaces"): json.dumps({"title": "t", "attrs": {"k": "x" * limit}}),
        ("patch", f"/api/topic-spaces/{space}"): big.decode(),
        ("post", f"/api/topic-spaces/{space}/items"): json.dumps(
            {"items": [{"kind": "free", "body_markdown": "x" * limit}]}
        ),
    }
    for (method, url), text in sends.items():
        data = text.encode()
        declared = client.request(
            method, url, content=data, headers={"Content-Type": "application/json"}
        )
        assert declared.status_code == 413, (url, declared.text)
        # Sent in pieces with no length given up front.
        chunked = client.request(
            method,
            url,
            content=(data[i : i + 4096] for i in range(0, len(data), 4096)),
            headers={"Content-Type": "application/json"},
        )
        assert chunked.status_code == 413, (url, chunked.text)
    assert _read(client, space) == before
    assert [s["id"] for s in client.get("/api/topic-spaces").json()["items"]] == [space]


def test_a_length_header_that_is_not_ascii_digits_is_no_server_error() -> None:
    # Review round 1: "\xb2".isdigit() is true, but int("\xb2") fails. The test client does not
    # pass such a header on, so the body reader gets a request as the server would hand it over.
    async def receive() -> dict:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    request = Request({"type": "http", "headers": [(b"content-length", b"\xb2")]}, receive)
    assert asyncio.run(topic_spaces._json_body(request)) == {}


# --- #71, after the independent review ------------------------------------------------------------


def test_writes_get_strictly_later_times_even_on_a_coarse_or_late_clock(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    space = _small_canvas(client)
    before = _read(client, space)
    newest = max(row["updated_at"] for key in ("frames", "items", "edges") for row in before[key])
    # A clock that stands still, and is a little behind what is already there (put back ten
    # minutes): writes still go after the newest row.
    monkeypatch.setattr(topic_spaces, "time", SimpleNamespace(time=lambda: newest - 600))

    _patch(client, space, items={"upsert": [_note("c2", x=1)]})  # elsewhere
    page = _read(client, space)
    _patch(client, space, items={"upsert": [_note("c2", x=2)]})  # elsewhere, the same tick
    mine = {**_by_id(page["items"])["c2"], "title": "这一页"}
    saved = _patch(client, space, items={"upsert": [mine]})
    assert saved["conflicts"]["items"] == [{"id": "c2", "reason": "changed"}]
    assert _by_id(saved["items"])["c2"]["x"] == 2, "the second write elsewhere is not undone"

    times = [_by_id(page["items"])["c2"]["updated_at"], _by_id(saved["items"])["c2"]["updated_at"]]
    assert newest < times[0] < times[1]
    sent = client.post(
        f"/api/topic-spaces/{space}/items", json={"items": [{"kind": "free", "title": "s"}]}
    ).json()
    card = _by_id(sent["items"])[sent["added"][0]]
    assert card["updated_at"] > times[1]


def _later_rows(client: TestClient, space: str) -> list[dict]:
    """Two writes made now: a card moved by PATCH and one sent in, as the table stores them."""
    _patch(client, space, items={"upsert": [_note("c2", x=5)]})
    sent = client.post(
        f"/api/topic-spaces/{space}/items", json={"items": [{"kind": "free", "title": "s"}]}
    ).json()
    rows = _by_id(_rows("topic_space_items"))
    return [rows["c2"], rows[sent["added"][0]]]


def test_a_row_from_a_clock_that_was_fast_does_not_drag_later_writes_ahead(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Independent review round 2, scenario A: the clock was two days fast for one write, then
    # put right. Only that write is ahead; another machine still takes everything after it.
    space = _small_canvas(client)
    now = time.time()
    clock = SimpleNamespace(time=lambda: now + 2 * 86400)
    monkeypatch.setattr(topic_spaces, "time", clock)
    _patch(client, space, items={"upsert": [_note("fast")]})
    clock.time = lambda: now
    later = _later_rows(client, space)
    assert canvas_domain._ahead(_by_id(_rows("topic_space_items"))["fast"])
    for row in later:
        assert now <= row["updated_at"] < now + 60, row["id"]
        assert not canvas_domain._ahead(row), row["id"]


def test_a_bundle_row_ahead_within_the_margin_does_not_drag_later_writes_ahead(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Scenario B: a bundle 23 hours ahead comes in (within the day allowed); what is written here
    # afterwards still goes to a third machine two hours behind this one.
    space = _small_canvas(client)
    ahead = time.time() + 23 * 3600
    row = {**_rows("topic_space_items")[0], "id": "far", "created_at": ahead, "updated_at": ahead}
    merge = Merge({"topic_space_items": [row]}, Path("."), False, [], {}, [], [])
    with closing(main.connect()) as db, db:
        canvas_domain.merge(db, merge)
    assert merge.warnings == [] and "far" in _by_id(_rows("topic_space_items"))

    later = _later_rows(client, space)
    behind = time.time() - 2 * 3600
    monkeypatch.setattr(canvas_domain, "time", SimpleNamespace(time=lambda: behind))
    for written in later:
        assert written["updated_at"] < time.time() + 60, written["id"]
        assert not canvas_domain._ahead(written), written["id"]


def test_deleting_a_row_already_deleted_elsewhere_is_no_conflict(client: TestClient) -> None:
    space = _small_canvas(client)
    page = _by_id(_read(client, space)["items"])
    _patch(client, space, items={"delete": ["c3"]})  # elsewhere
    saved = _patch(
        client,
        space,
        items={"delete": [{"id": "c3", "updated_at": page["c3"]["updated_at"]}]},
    )
    assert "c3" not in _by_id(saved["items"])
    assert saved["conflicts"] == {"frames": [], "items": [], "edges": []}


def test_the_canvas_sent_back_is_read_inside_the_writes_own_transaction(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read after the commit, another write could slip in between and the page would take its
    # times with its own content.
    inside: list[bool] = []
    read = topic_spaces.read_space

    def watched(db: sqlite3.Connection, space_id: str) -> dict:
        inside.append(db.in_transaction)
        return read(db, space_id)

    monkeypatch.setattr(topic_spaces, "read_space", watched)
    space = _space(client)["id"]
    _patch(client, space, items={"upsert": [_note("n1")]})
    sent = client.post(f"/api/topic-spaces/{space}/items", json={"items": [{"kind": "free"}]})
    assert sent.status_code == 200
    assert inside == [True, True, True]


# --- #81: where cards sent in are put --------------------------------------------------------------


def _send(client: TestClient, space_id: str, *cards: dict) -> list[dict]:
    """Sends cards in and returns the added ones, in the order they were sent."""
    sent = client.post(f"/api/topic-spaces/{space_id}/items", json={"items": list(cards)})
    assert sent.status_code == 200, sent.text
    items = _by_id(sent.json()["items"])
    return [items[ident] for ident in sent.json()["added"]]


def _send_papers(client: TestClient, space_id: str, papers: list[str]) -> list[dict]:
    return _send(client, space_id, *({"kind": "paper", "ref_paper_id": p} for p in papers))


def _box(row: dict) -> tuple[float, float, float, float]:
    """Left, top, right, bottom, as the page draws the row (`apps/web/src/canvas/topic-canvas.ts`)."""
    width, height = topic_spaces.CARD_SIZES[row["kind"]] if "kind" in row else (0, 0)
    return (
        row["x"],
        row["y"],
        row["x"] + (row["width"] or width),
        row["y"] + (row["height"] or height),
    )


def _apart(rows: list[dict], there: list[dict] | None = None) -> None:
    """The rows at least 16 apart from each other and from what was there, across or down."""
    boxes = [_box(row) for row in rows]
    for i, a in enumerate(boxes):
        for b in [*boxes[i + 1 :], *map(_box, there or [])]:
            across = max(a[0] - b[2], b[0] - a[2])
            down = max(a[1] - b[3], b[1] - a[3])
            assert max(across, down) >= 16, (a, b)


def _bottom(rows: list[dict]) -> float:
    return max(_box(row)[3] for row in rows)


def test_papers_sent_at_once_are_a_grid_with_room_between(client: TestClient) -> None:
    papers = [_upload(client, 400 + n) for n in range(40)]
    added = _send_papers(client, _space(client)["id"], papers)
    assert len(added) == 40
    _apart(added)
    rows, columns = {card["y"] for card in added}, {card["x"] for card in added}
    assert len(rows) > 1 and len(columns) > 1
    # What 「适应全部」 has to show at 40 % on a 1440 px wide page.
    boxes = [_box(card) for card in added]
    assert max(b[2] for b in boxes) - min(b[0] for b in boxes) <= 1200 / 0.4
    assert _bottom(added) - min(b[1] for b in boxes) <= 560 / 0.4


def test_a_batch_goes_below_what_is_there_frames_and_unsized_cards_too(client: TestClient) -> None:
    papers = [_upload(client, 400 + n) for n in range(6)]
    space = _space(client)["id"]
    canvas = _patch(
        client,
        space,
        frames={"upsert": [{"id": "f", "x": -300, "y": 0, "width": 900, "height": 700}]},
        items={
            "upsert": [
                _note("n", 40, y=60),
                _paper_card("p", papers[0], x=100, y=300, width=200, height=90),
            ]
        },
    )
    there = [*canvas["frames"], *canvas["items"]]
    added = _send_papers(client, space, papers[1:])
    assert len(added) == 5
    assert min(card["y"] for card in added) > 700
    _apart(added, there)

    # A note without a size is as tall as the page draws it.
    space = _space(client)["id"]
    canvas = _patch(client, space, items={"upsert": [_note("n", 0)]})
    added = _send_papers(client, space, papers[:2])
    _apart(added, canvas["items"])


def test_papers_sent_one_by_one_go_on_along_the_row_then_start_the_next(client: TestClient) -> None:
    papers = [_upload(client, 400 + n) for n in range(24)]
    space = _space(client)["id"]
    added = [_send_papers(client, space, [paper])[0] for paper in papers]
    _apart(added)
    places = [(card["y"], card["x"]) for card in added]
    assert places == sorted(places), "each one after the last, a full row starts the next"
    rows: dict[float, int] = {}
    for y, _ in places:
        rows[y] = rows.get(y, 0) + 1
    assert rows[places[0][0]] > 1 and len(rows) > 1
    assert len(set(list(rows.values())[:-1])) == 1, "every row but the last is full"

    # One more after a batch goes on in the batch's last row.
    space = _space(client)["id"]
    batch = _send_papers(client, space, papers[:3])
    (one,) = _send_papers(client, space, papers[3:4])
    assert one["y"] == batch[-1]["y"] and one["x"] > batch[-1]["x"]


def test_one_paper_does_not_land_on_what_stands_after_the_last_one(client: TestClient) -> None:
    papers = [_upload(client, 400 + n) for n in range(4)]
    space = _space(client)["id"]
    (first,) = _send_papers(client, space, papers[:1])
    # Right where the next one would go: a frame. The one after that: the last sent was moved into it.
    canvas = _patch(
        client,
        space,
        frames={"upsert": [{"id": "f", "x": 270, "y": -50, "width": 400, "height": 300}]},
    )
    (second,) = _send_papers(client, space, papers[1:2])
    _apart([second], [*canvas["frames"], first])
    canvas = _patch(
        client,
        space,
        items={"upsert": [{**second, "x": 300.5, "y": 20.25, "frame_id": "f"}]},
    )
    (third,) = _send_papers(client, space, papers[2:3])
    others = [*canvas["frames"], *(i for i in canvas["items"] if i["id"] != second["id"])]
    _apart([third], others)
    assert _box(third)[1] >= 250 or _box(third)[0] >= 670


def test_cards_that_say_where_they_go_are_kept_clear_of_too(client: TestClient) -> None:
    papers = [_upload(client, 400 + n) for n in range(3)]
    space = _space(client)["id"]
    added = _send(
        client,
        space,
        {"kind": "paper", "ref_paper_id": papers[0]},
        {"kind": "paper", "ref_paper_id": papers[1], "x": 10, "y": 10},
        {"kind": "free", "title": "n", "width": 700, "height": 300},
        {"kind": "paper", "ref_paper_id": papers[2]},
    )
    assert (added[1]["x"], added[1]["y"]) == (10, 10)
    _apart(added)


def test_cards_at_the_edge_of_what_a_number_holds_do_not_stop_a_send(client: TestClient) -> None:
    paper = _upload(client, 400)
    space = _space(client)["id"]
    _patch(client, space, items={"upsert": [_note("far", 1.7e308, y=1.7e308, height=1.7e308)]})
    (card,) = _send_papers(client, space, [paper])
    assert abs(card["x"]) < 1e6 and abs(card["y"]) < 1e6


def test_a_card_as_large_as_a_number_holds_leaves_the_canvas_readable(client: TestClient) -> None:
    space = _space(client)["id"]
    huge = [{"kind": "free", "title": "n", "width": 1e308, "height": 1e308} for _ in range(12)]
    added = _send(client, space, *huge)
    assert all(abs(card["x"]) < 1e9 and abs(card["y"]) < 1e9 for card in added)
    assert len(_read(client, space)["items"]) == 12


def test_a_card_with_half_a_place_is_put_with_the_rest(client: TestClient) -> None:
    space = _space(client)["id"]
    _apart(_send(client, space, {"kind": "free", "x": 100}, {"kind": "free"}, {"kind": "free"}))


def test_the_next_paper_keeps_clear_of_a_card_across_the_far_line(client: TestClient) -> None:
    papers = [_upload(client, 400 + n) for n in range(2)]
    space = _space(client)["id"]
    far = topic_spaces.FAR
    canvas = _patch(
        client,
        space,
        items={
            "upsert": [_paper_card("last", papers[0], x=far - 400), _note("across", x=far - 100)]
        },
    )
    _apart(_send_papers(client, space, papers[1:]), canvas["items"])


def test_the_card_sizes_are_the_canvas_pages() -> None:
    source = (WEB_SRC / "canvas" / "topic-canvas.ts").read_text(encoding="utf-8")
    found = {
        name: (int(width), int(height))
        for name, width, height in re.findall(
            r"export const (PAPER_CARD|NOTE_CARD|OBJECT_CARD) = \{ width: (\d+), height: (\d+) \}",
            source,
        )
    }
    assert found == {
        "PAPER_CARD": topic_spaces.CARD_SIZES["paper"],
        "NOTE_CARD": topic_spaces.CARD_SIZES["free"],
        "OBJECT_CARD": topic_spaces.CARD_SIZES["claim"],
    }
    # #54: every card that points inside a paper is drawn the same size.
    assert {topic_spaces.CARD_SIZES[kind] for kind in OBJECT_KINDS} == {found["OBJECT_CARD"]}


# --- #54: cards that point at one thing inside a paper -------------------------------------------

OBJECT_KINDS = ("claim", "highlight", "anchor", "material", "problem", "note")
WEB_PAGE = """<html><body><article><h1>合成网页 🌊 Web page</h1>
<p>观测日志的整理成本主要在人工核对，Logs are checked by hand、手作業で確認する。</p>
<figure><img src="https://example.invalid/fig.png" alt="合成示意"><figcaption>图 1 合成示意</figcaption></figure>
</article></body></html>"""


def _guide(client: TestClient, paper_id: str, claims: list[dict], inbox: list[dict]) -> None:
    url = f"/api/papers/{paper_id}/reading-guide"
    sha = client.get(f"/api/papers/{paper_id}").json()["sha256"]
    saved = client.put(
        url,
        json={
            "base_version": client.get(url).json()["version"],
            "guide": {
                "version": 1,
                "example": False,
                "sourceSha256": sha,
                "framework": {"problem": "", "gap": "", "approach": "", "contribution": ""},
                "recall": "",
                "claims": claims,
                "inbox": inbox,
            },
        },
    )
    assert saved.status_code == 200, saved.text


def _claim(ident: str, title: str, statement: str) -> dict:
    return {
        "id": ident,
        "title": title,
        "statement": statement,
        "source": {"page": 1, "position": {"pageIndex": 0, "rects": [[72, 600, 300, 620]]}},
        "detail": "",
        "question": "",
        "formula": "",
        "reflection": "",
        "relations": [],
    }


def _inbox(ident: str, body: str) -> dict:
    return {
        "id": ident,
        "kind": "observation",
        "title": "合成笔记",
        "body": body,
        "attribution": "inference",
        "createdAt": 1766000000,
        "source": {"page": 1},
    }


def _highlights(client: TestClient, paper_id: str, *highlights: dict) -> None:
    """The document's highlights are these, and only these."""
    url = f"/api/papers/{paper_id}/pdf-annotations"
    current = client.get(url).json()
    document = current["document"]
    document["annotations"] = list(highlights)
    document["entities"] = [
        {
            "annotation_id": h["id"],
            "annotator_id": "local",
            "decision": "active",
            "status": "draft",
            "reviewer": "",
        }
        for h in highlights
    ]
    saved = client.put(url, json={"revision": current["revision"], "document": document})
    assert saved.status_code == 200, saved.text


def _highlight(ident: str, text: str, comment: str = "", top: float = 445) -> dict:
    return {
        "id": ident,
        "type": "highlight",
        "color": "#ffd400",
        "text": text,
        "comment": comment,
        "sortIndex": "00000|00100|0",
        "position": {"pageIndex": 0, "rects": [[72, top - 25, 280, top]]},
    }


TEXTS = {
    "claim": "合成论点：夜间的低云误判率高于白天 🌙",
    "claim_title": "夜间误判更多",
    "highlight": "合成高亮：低云在夜间更容易被误判，nighttime の誤判",
    "highlight_comment": "这一句是测试写的批注",
    "problem_quote": "合成高亮：样本只来自一个季节",
    "problem_note": "只用了一个季节的样本",
    "anchor": "合成锁定：观测站一共十二个",
    "note": "合成笔记：换一个季节再验证一次，Check another season、別の季節で",
    "material": "合成示意图：卫星与站点的位置",
}


def _paper_with_everything(
    client: TestClient, width: int = 595, title: str = "合成文献甲"
) -> tuple[str, dict[str, str]]:
    """A PDF with one of each kind in it; returns the paper and the object id of each kind."""
    paper = _upload(client, width)
    client.patch(f"/api/papers/{paper}/metadata", json={"title": title, "year": "2019"})
    _highlights(
        client,
        paper,
        _highlight("h1", TEXTS["highlight"], TEXTS["highlight_comment"]),
        _highlight("h2", TEXTS["problem_quote"], top=300),
    )
    problem = client.post(
        f"/api/papers/{paper}/problems",
        json={"highlight_id": "h2", "kind": "method", "note": TEXTS["problem_note"]},
    )
    assert problem.status_code == 201, problem.text
    pinned = client.post(
        f"/api/papers/{paper}/anchors/pin",
        json={
            "source": {
                "page": 1,
                "quote": TEXTS["anchor"],
                "kind": "text",
                "origin": "selection",
                "position": {"pageIndex": 0, "rects": [[72, 200, 280, 220]]},
            }
        },
    )
    assert pinned.status_code == 200, pinned.text
    figure = client.post(
        f"/api/papers/{paper}/materials-curation",
        json={
            "kind": "figure",
            "label": "图 1",
            "title": TEXTS["material"],
            "page": 1,
            "rect": [40, 120, 280, 320],
        },
    )
    assert figure.status_code == 201, figure.text
    _guide(
        client,
        paper,
        [_claim("c-1", TEXTS["claim_title"], TEXTS["claim"])],
        [_inbox("ai-inbox-1", TEXTS["note"])],
    )
    return paper, {
        "claim": "c-1",
        "highlight": "h1",
        "anchor": pinned.json()["anchor_id"],
        "material": figure.json()["id"],
        "problem": problem.json()["problems"][0]["id"],
        "note": "ai-inbox-1",
    }


def _send_objects(client: TestClient, space: str, paper: str, objects: dict[str, str]) -> dict:
    """Sends one card of each kind; returns the cards by kind."""
    sent = _send(
        client,
        space,
        *(
            {"kind": kind, "ref_paper_id": paper, "ref_object_id": objects[kind]}
            for kind in objects
        ),
    )
    return {card["kind"]: card for card in sent}


def _read_cards(client: TestClient, space: str) -> dict[str, dict]:
    items = client.get(f"/api/topic-spaces/{space}").json()["items"]
    return {item["kind"]: item for item in items}


def test_each_kind_of_object_card_reads_what_it_points_at_and_where_to_go(
    client: TestClient,
) -> None:
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    cards = _send_objects(client, space, paper, objects)
    assert set(cards) == set(OBJECT_KINDS)
    for card in cards.values():
        ref = card["ref"]
        assert ref["state"] == "ok", (card["kind"], ref)
        assert (ref["paper_title"], ref["year"]) == ("合成文献甲", "2019")
        assert card["label"] == "合成文献甲"  # for a placeholder, should the paper go
        assert ref["place"]["page"] == 1 and 0 <= ref["place"]["fraction"] <= 0.92
    assert cards["claim"]["ref"]["heading"] == TEXTS["claim_title"]
    assert cards["claim"]["ref"]["text"] == TEXTS["claim"]
    assert cards["highlight"]["ref"]["text"] == TEXTS["highlight"]
    assert cards["highlight"]["ref"]["comment"] == TEXTS["highlight_comment"]
    assert cards["highlight"]["ref"]["color"] == "#ffd400"
    assert cards["anchor"]["ref"]["text"] == TEXTS["anchor"]
    assert cards["material"]["ref"]["heading"] == "图 1"
    assert cards["material"]["ref"]["text"] == TEXTS["material"]
    assert cards["material"]["ref"]["tag"] == "figure"
    assert cards["material"]["ref"]["region"] == {"page": 1, "rect": [40, 120, 280, 320]}
    assert cards["problem"]["ref"]["tag"] == "wrong"
    assert cards["problem"]["ref"]["heading"] == "method"
    assert cards["problem"]["ref"]["comment"] == TEXTS["problem_note"]
    assert cards["problem"]["ref"]["text"] == TEXTS["problem_quote"]
    assert cards["note"]["ref"]["tag"] == "observation"
    assert cards["note"]["ref"]["text"] == TEXTS["note"]
    # Higher on the page is a smaller fraction: the highlight is under the claim's source.
    assert (
        cards["claim"]["ref"]["place"]["fraction"] < cards["highlight"]["ref"]["place"]["fraction"]
    )


def test_a_web_page_s_objects_go_back_to_their_block(client: TestClient) -> None:
    paper = client.post(
        "/api/web/import-content", json={"content": WEB_PAGE, "format": "html", "title": "合成网页"}
    ).json()["id"]
    blocks = client.get(f"/api/papers/{paper}/web-snapshot").json()["blocks"]
    para = next(b for b in blocks if b["kind"] == "paragraph")
    quote = "整理成本"
    start = para["text"].index(quote)
    saved = client.put(
        f"/api/papers/{paper}/web-highlights",
        json={
            "base_version": 0,
            "highlights": [
                {
                    "id": "wh-1",
                    "blockId": para["block_id"],
                    "start": start,
                    "end": start + len(quote),
                    "quote": quote,
                    "comment": "",
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    space = _space(client)["id"]
    [card] = _send(
        client, space, {"kind": "highlight", "ref_paper_id": paper, "ref_object_id": "wh-1"}
    )
    assert card["ref"]["text"] == quote
    assert card["ref"]["place"] == {"block": para["block_id"]}


def test_an_object_card_keeps_only_its_pointer_and_follows_the_source(client: TestClient) -> None:
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    _send_objects(client, space, paper, objects)
    # Nothing the paper says is in any column of the card rows: only the title, for a placeholder.
    stored = json.dumps(_rows("topic_space_items"), ensure_ascii=False)
    for text in TEXTS.values():
        assert text not in stored, text

    _highlights(
        client,
        paper,
        _highlight("h1", TEXTS["highlight"], "改过的批注"),
        _highlight("h2", TEXTS["problem_quote"], top=300),
    )
    _guide(
        client,
        paper,
        [_claim("c-1", "改过的标题", TEXTS["claim"])],
        [_inbox("ai-inbox-1", "改过的笔记")],
    )
    client.patch(f"/api/papers/{paper}/problems/{objects['problem']}", json={"note": "改过的评语"})
    client.put(
        f"/api/papers/{paper}/materials-curation/{objects['material']}",
        json={"title": "改过的题注"},
    )
    cards = _read_cards(client, space)
    assert cards["highlight"]["ref"]["comment"] == "改过的批注"
    assert cards["claim"]["ref"]["heading"] == "改过的标题"
    assert cards["note"]["ref"]["text"] == "改过的笔记"
    assert cards["problem"]["ref"]["comment"] == "改过的评语"
    assert cards["material"]["ref"]["text"] == "改过的题注"


def test_a_locked_source_card_stays_as_it_was_locked(client: TestClient) -> None:
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    _send_objects(client, space, paper, {"anchor": objects["anchor"]})
    _highlights(client, paper)  # every highlight gone
    assert _read_cards(client, space)["anchor"]["ref"]["text"] == TEXTS["anchor"]


def test_an_object_gone_from_its_paper_reads_as_not_there_and_comes_back(
    client: TestClient,
) -> None:
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    cards = _send_objects(client, space, paper, objects)
    _patch(
        client,
        space,
        edges={"upsert": [_edge("e1", cards["claim"]["id"], cards["highlight"]["id"])]},
    )
    client.delete(f"/api/papers/{paper}/problems/{objects['problem']}")
    client.delete(f"/api/papers/{paper}/materials-curation/{objects['material']}")
    _highlights(client, paper)
    _guide(client, paper, [], [])
    with closing(main.connect()) as db:
        before = db.total_changes
        shown = topic_spaces.read_space(db, space)
        assert db.total_changes == before  # reading writes nothing
    by_kind = {item["kind"]: item for item in shown["items"]}
    for kind in ("claim", "highlight", "material", "problem", "note"):
        assert by_kind[kind]["ref"] == {
            "state": "missing_object",
            "paper_title": "合成文献甲",
            "year": "2019",
            "paper_values": {"year": 2019, "fields": {}},
        }, kind
    assert by_kind["anchor"]["ref"]["state"] == "ok"  # a locked source is never deleted
    assert [edge["id"] for edge in shown["edges"]] == ["e1"]  # the line stays

    _guide(client, paper, [_claim("c-1", TEXTS["claim_title"], TEXTS["claim"])], [])
    assert _read_cards(client, space)["claim"]["ref"]["state"] == "ok"


def test_an_object_card_whose_paper_is_not_here_is_a_placeholder_without_its_words(
    client: TestClient,
) -> None:
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    _send_objects(client, space, paper, objects)
    assert client.delete(f"/api/papers/{paper}").status_code == 200
    for card in _read_cards(client, space).values():
        assert card["ref"] == {"state": "missing_paper"}
        assert card["label"] == "合成文献甲"


def test_each_send_of_an_object_is_a_new_card_and_both_follow_it(client: TestClient) -> None:
    """The owner's choice (2026-12-22): the same highlight may stand twice on a canvas, in two
    frames; a paper card is still one per paper."""
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    card = {"kind": "highlight", "ref_paper_id": paper, "ref_object_id": objects["highlight"]}
    _send(client, space, card)
    again = client.post(f"/api/topic-spaces/{space}/items", json={"items": [card, card]}).json()
    assert len(again["added"]) == 2 and again["existing"] == []
    assert len(again["items"]) == 3
    assert {item["ref"]["text"] for item in again["items"]} == {TEXTS["highlight"]}
    _highlights(client, paper)
    states = [i["ref"]["state"] for i in client.get(f"/api/topic-spaces/{space}").json()["items"]]
    assert states == ["missing_object"] * 3
    papers = client.post(
        f"/api/topic-spaces/{space}/items",
        json={"items": [{"kind": "paper", "ref_paper_id": paper}] * 2},
    ).json()
    assert len(papers["added"]) == 1 and len(papers["existing"]) == 1


def test_an_object_that_is_not_there_is_not_sent(client: TestClient) -> None:
    paper, _ = _paper_with_everything(client)
    space = _space(client)["id"]
    sent = client.post(
        f"/api/topic-spaces/{space}/items",
        json={"items": [{"kind": "claim", "ref_paper_id": paper, "ref_object_id": "nope"}]},
    )
    assert sent.status_code == 422
    assert sent.json()["detail"] == "要送入的那一处还没存下或已不在这篇文献里，没有送入"
    assert _rows("topic_space_items") == []


@pytest.mark.parametrize(
    ("card", "said"),
    [
        ({"ref_object_id": None}, "文内卡片要指向一篇文献里的一处"),
        ({"ref_paper_id": None}, "文内卡片要指向一篇文献里的一处"),
        ({"title": "原话"}, "文内卡片不存原文，只记指向哪里"),
        ({"body_markdown": "原话"}, "文内卡片不存原文，只记指向哪里"),
        (
            {"ref_object_id": "x" * 201},
            "文内对象的标识要 1 到 200 个字，不能含控制字符或看不见的字符",
        ),
        ({"ref_object_id": "a​b"}, "文内对象的标识要 1 到 200 个字，不能含控制字符或看不见的字符"),
        ({"ref_object_id": "a\nb"}, "文内对象的标识要 1 到 200 个字，不能含控制字符或看不见的字符"),
        ({"ref_object_id": ""}, "文内对象的标识要 1 到 200 个字，不能含控制字符或看不见的字符"),
    ],
)
def test_an_object_card_that_is_not_a_pointer_is_refused_whole_and_said_why(
    client: TestClient, card: dict, said: str
) -> None:
    space = _space(client)["id"]
    row = {
        "id": "k1",
        "kind": "claim",
        "ref_paper_id": "p1",
        "ref_object_id": "c-1",
        "x": 0,
        "y": 0,
    }
    refused = _patch(client, space, 422, items={"upsert": [{**row, **card}, _note("n1")]})
    assert refused["rows"]["items"] == [{"id": "k1", "message": said}]
    assert _rows("topic_space_items") == []  # the whole save, as any refused row


def test_any_object_id_a_reader_can_have_fits_as_it_is(client: TestClient) -> None:
    space = _space(client)["id"]
    odd = [
        "anchor:" + "a" * 64,
        "custom-figure.v2:p3",
        "note-论点 一-rev7",
        "🌊" * 200,
    ]
    _patch(
        client,
        space,
        items={
            "upsert": [
                {
                    "id": f"k{n}",
                    "kind": "note",
                    "ref_paper_id": "p1",
                    "ref_object_id": ident,
                    "x": 0,
                    "y": 0,
                }
                for n, ident in enumerate(odd)
            ]
        },
    )
    assert [row["ref_object_id"] for row in _rows("topic_space_items")] == odd


def test_paper_and_note_cards_still_point_at_nothing_inside(client: TestClient) -> None:
    space = _space(client)["id"]
    refused = _patch(client, space, 422, items={"upsert": [_note("n1", ref_object_id="c-1")]})
    assert refused["rows"]["items"] == [{"id": "n1", "message": "这种卡片不指向文内对象"}]


def test_a_claim_or_note_that_names_its_highlight_goes_where_the_highlight_is(
    client: TestClient,
) -> None:
    """A source written as a page and the highlight it came from (as 「新建论点」 writes it) goes to
    the highlight's place on that page, not to the top of the page."""
    paper, objects = _paper_with_everything(client)
    claim = _claim("c-2", "从高亮来的论点", "合成论点")
    claim["source"] = {"page": 1, "annotationId": "h1"}
    note = {**_inbox("n-2", "从高亮来的笔记"), "source": {"page": 1, "annotationId": "h1"}}
    _guide(client, paper, [claim], [note])
    space = _space(client)["id"]
    cards = _send_objects(
        client, space, paper, {"claim": "c-2", "note": "n-2", "highlight": objects["highlight"]}
    )
    place = cards["highlight"]["ref"]["place"]
    assert place["fraction"] > 0
    assert cards["claim"]["ref"]["place"] == place
    assert cards["note"]["ref"]["place"] == place


def test_a_source_stored_wrong_makes_its_card_not_there_not_the_canvas_unreadable(
    client: TestClient,
) -> None:
    """What the cards point into was written by other code, or came in a bundle: a reading guide,
    a highlight's place or a figure entry that does not read leaves those cards 「原处已不在」."""
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    _send_objects(client, space, paper, objects)
    with closing(main.connect()) as db, db:
        db.execute(
            "UPDATE material_overviews SET guide_json = '{not json' WHERE material_id = ?", (paper,)
        )
        db.execute("UPDATE highlights SET locator_json = '[1, 2' WHERE id = 'h1'")
        db.execute(
            "UPDATE material_curation SET payload_json = '\"just a string\"' WHERE item_id = ?",
            (objects["material"],),
        )
    shown = client.get(f"/api/topic-spaces/{space}")
    assert shown.status_code == 200, shown.text
    states = {item["kind"]: item["ref"]["state"] for item in shown.json()["items"]}
    assert states["claim"] == states["note"] == states["highlight"] == "missing_object"
    assert states["material"] == "missing_object"
    assert states["anchor"] == states["problem"] == "ok"


def test_numbers_that_are_not_finite_in_a_source_leave_the_canvas_readable(
    client: TestClient,
) -> None:
    """Review round 1: NaN or Infinity in a stored box (SQLite JSON lets them in through a bundle)
    must not reach the answer, which a browser could not read."""
    paper, objects = _paper_with_everything(client)
    space = _space(client)["id"]
    _send_objects(client, space, paper, objects)
    with closing(main.connect()) as db, db:
        db.execute(
            "UPDATE highlights SET locator_json = ? WHERE id = 'h1'",
            ('{"position": {"pageIndex": 0, "rects": [[NaN, 1, 2, Infinity]]}}',),
        )
        db.execute(
            "UPDATE material_curation SET payload_json = ? WHERE item_id = ?",
            (
                '{"kind": "figure", "label": "图 1", "page": 1, "rect": [0, NaN, 1, 2]}',
                objects["material"],
            ),
        )
    shown = client.get(f"/api/topic-spaces/{space}")
    assert shown.status_code == 200, shown.text
    items = {item["kind"]: item for item in shown.json()["items"]}
    # Nothing half (the owner's choice, 2026-12-22): a box that is not four finite numbers makes
    # the figure card 「原处已不在」; the highlight's box only decides how far down the page it is.
    assert items["material"]["ref"]["state"] == "missing_object"
    assert items["highlight"]["ref"]["place"] == {"page": 1, "fraction": 0.0}
    saved = client.patch(
        f"/api/topic-spaces/{space}", json={"items": {"upsert": [_note("n-after")]}}
    )
    assert saved.status_code == 200, saved.text


def test_a_named_highlight_with_no_place_leaves_the_page_of_the_source(client: TestClient) -> None:
    paper, objects = _paper_with_everything(client)
    claim = _claim("c-3", "页还在", "合成论点")
    claim["source"] = {"page": 1, "annotationId": "h1"}
    _guide(client, paper, [claim], [])
    with closing(main.connect()) as db, db:
        db.execute("UPDATE highlights SET locator_json = '{}' WHERE id = 'h1'")
    space = _space(client)["id"]
    cards = _send_objects(client, space, paper, {"claim": "c-3"})
    assert cards["claim"]["ref"]["place"] == {"page": 1, "fraction": 0.0}


# --- #56: what a card saw, and what its source is now ------------------------------------------

#: The parts each kind of card has, whatever the data says (#56, plan review C3).
PARTS = {
    "paper": {"seal", "marks"},
    "highlight": {"seal", "marks", "self"},
    "anchor": {"seal", "marks"},
    "claim": {"seal", "marks", "self"},
    "note": {"seal", "marks", "self"},
    "material": {"seal", "self"},
    "problem": {"seal", "self"},
}
DIGEST = re.compile(r"[0-9a-f]{12}")


def _changes_canvas(client: TestClient) -> tuple[str, str, str, dict[str, str]]:
    """A paper with one of each kind, plus what cites h1 (which has no 朱批 yet): a claim and a note
    whose source names it, and a source locked from it; and another paper with a highlight. The
    canvas holds a card on each, and a paper card for both papers."""
    paper, objects = _paper_with_everything(client)
    citing = {"page": 1, "annotationId": "h1", "quote": TEXTS["highlight"]}
    _guide(
        client,
        paper,
        [
            _claim("c-1", TEXTS["claim_title"], TEXTS["claim"]),
            {**_claim("c-h1", "引 h1 的论点", "合成论点"), "source": citing},
        ],
        [_inbox("ai-inbox-1", TEXTS["note"]), {**_inbox("n-h1", "引 h1 的笔记"), "source": citing}],
    )
    pinned = client.post(
        f"/api/papers/{paper}/anchors/pin",
        json={
            "source": {
                "page": 1,
                "quote": TEXTS["highlight"],
                "kind": "text",
                "origin": "annotation",
                "annotationId": "h1",
                "position": {"pageIndex": 0, "rects": [[72, 420, 280, 445]]},
            }
        },
    )
    assert pinned.status_code == 200, pinned.text
    other = _upload(client, 640)
    _highlights(client, other, _highlight("o1", "另一篇的高亮"))
    space = _space(client)["id"]
    _send(client, space, {"kind": "paper", "ref_paper_id": paper})
    _send(client, space, {"kind": "paper", "ref_paper_id": other})
    _send_objects(client, space, paper, objects)
    _send(
        client,
        space,
        {"kind": "claim", "ref_paper_id": paper, "ref_object_id": "c-h1"},
        {"kind": "note", "ref_paper_id": paper, "ref_object_id": "n-h1"},
        {"kind": "anchor", "ref_paper_id": paper, "ref_object_id": pinned.json()["anchor_id"]},
        {"kind": "highlight", "ref_paper_id": other, "ref_object_id": "o1"},
    )
    return space, paper, other, {**objects, "anchor-h1": pinned.json()["anchor_id"]}


def _now(client: TestClient, space: str) -> dict[tuple[str, str, str | None], dict]:
    items = client.get(f"/api/topic-spaces/{space}").json()["items"]
    return {
        (i["kind"], i["ref_paper_id"], i["ref_object_id"]): i for i in items if i["kind"] != "free"
    }


def _changed(before: dict, after: dict) -> dict[tuple, set[str]]:
    """The cards whose source changed, and in which parts."""
    out = {}
    for key, card in after.items():
        was, now = before[key]["ref"]["now"], card["ref"]["now"]
        parts = {part for part in now if now[part] != was[part]}
        if parts:
            out[key] = parts
    return out


def test_every_card_has_the_parts_of_its_kind_and_is_sent_in_having_seen_them(
    client: TestClient,
) -> None:
    space, paper, _, _ = _changes_canvas(client)
    for (kind, _, _), card in _now(client, space).items():
        now = card["ref"]["now"]
        assert set(now) == PARTS[kind], kind
        assert all(DIGEST.fullmatch(value) for value in now.values()), now
        assert card["attrs"]["seen"] == now, kind  # sent in: seen as it is


def test_a_doubtful_mark_on_a_highlight_shows_on_every_card_on_that_highlight(
    client: TestClient,
) -> None:
    """S1: h1 has no 朱批 yet. A 「疑」 on it changes the paper card's and the 朱批 part of every
    card citing h1 (the highlight, the claim and the note whose source names it, the source locked
    from it), and nothing else."""
    space, paper, other, objects = _changes_canvas(client)
    before = _now(client, space)
    marked = client.post(
        f"/api/papers/{paper}/problems",
        json={"highlight_id": "h1", "severity": "doubtful", "note": "合成：存疑"},
    )
    assert marked.status_code == 201, marked.text
    changed = _changed(before, _now(client, space))
    assert changed == {
        ("paper", paper, None): {"marks"},
        ("highlight", paper, "h1"): {"marks"},
        ("claim", paper, "c-h1"): {"marks"},
        ("note", paper, "n-h1"): {"marks"},
        ("anchor", paper, objects["anchor-h1"]): {"marks"},
    }
    after = _now(client, space)
    cited = {after[key]["ref"]["now"]["marks"] for key in changed if key[0] != "paper"}
    assert len(cited) == 1  # the same change, so 「知道了」 on one can put away all four
    assert after[("anchor", paper, objects["anchor-h1"])]["ref"]["text"] == TEXTS["highlight"]
    # Editing and deleting that 朱批 change the same parts again.
    problem = next(p for p in marked.json()["problems"] if p["highlight_id"] == "h1")["id"]
    edited = client.patch(f"/api/papers/{paper}/problems/{problem}", json={"note": "合成：改过"})
    assert edited.status_code == 200, edited.text
    assert set(_changed(after, _now(client, space))) == set(changed)
    gone = _now(client, space)
    assert client.delete(f"/api/papers/{paper}/problems/{problem}").status_code == 200
    assert set(_changed(gone, _now(client, space))) == set(changed)
    assert not any(key[1] == other for key in changed)


def test_a_verdict_seal_shows_on_every_card_on_the_paper_however_it_changes(
    client: TestClient,
) -> None:
    """S2: put on, changed, taken off: each shows on the paper card and every card on that paper,
    and the seal it has now goes with the card."""
    space, paper, other, _ = _changes_canvas(client)
    on_paper = {key for key in _now(client, space) if key[1] == paper}
    for verdict, seal in (("trash", "废"), ("good", "佳"), (None, None)):
        before = _now(client, space)
        put = client.put(f"/api/papers/{paper}/verdict", json={"verdict": verdict})
        assert put.status_code == 200, put.text
        after = _now(client, space)
        assert _changed(before, after) == {key: {"seal"} for key in on_paper}, verdict
        assert all(after[key]["ref"].get("verdict") == seal for key in on_paper), verdict
    # The same seal on two papers is not the same change.
    client.put(f"/api/papers/{paper}/verdict", json={"verdict": "trash"})
    client.put(f"/api/papers/{other}/verdict", json={"verdict": "trash"})
    cards = _now(client, space)
    assert (
        cards[("paper", paper, None)]["ref"]["now"]["seal"]
        != cards[("paper", other, None)]["ref"]["now"]["seal"]
    )


def test_a_source_changed_where_it_counts_shows_and_elsewhere_does_not(client: TestClient) -> None:
    """S5–S7: what counts is the words and where a source points, not its colour or coordinates,
    nor what of a claim the card does not show."""
    space, paper, _, objects = _changes_canvas(client)

    def changed_after(change) -> dict:
        before = _now(client, space)
        change()
        return _changed(before, _now(client, space))

    long = "长" * 700
    assert changed_after(
        lambda: _highlights(
            client,
            paper,
            {**_highlight("h1", long, TEXTS["highlight_comment"]), "color": "#ff0000"},
            _highlight("h2", TEXTS["problem_quote"], top=300),
        )
    ) == {("highlight", paper, "h1"): {"self"}}
    # Only the 650th character, past what a card shows: still a change.
    assert changed_after(
        lambda: _highlights(
            client,
            paper,
            {**_highlight("h1", long[:649] + "短" + long[650:], TEXTS["highlight_comment"])},
            _highlight("h2", TEXTS["problem_quote"], top=300),
        )
    ) == {("highlight", paper, "h1"): {"self"}}
    # Colour and coordinates only: no change.
    assert (
        changed_after(
            lambda: _highlights(
                client,
                paper,
                {
                    **_highlight("h1", long[:649] + "短" + long[650:], TEXTS["highlight_comment"]),
                    "color": "#2ea8e5",
                    "position": {"pageIndex": 0, "rects": [[70, 410, 290, 446]]},
                },
                _highlight("h2", TEXTS["problem_quote"], top=300),
            )
        )
        == {}
    )
    citing = {"page": 1, "annotationId": "h1", "quote": TEXTS["highlight"]}
    claim = {**_claim("c-h1", "引 h1 的论点", "合成论点"), "source": citing}
    note = {**_inbox("n-h1", "引 h1 的笔记"), "source": citing}
    others = (
        [_claim("c-1", TEXTS["claim_title"], TEXTS["claim"])],
        [_inbox("ai-inbox-1", TEXTS["note"])],
    )

    def guide(claim: dict, note: dict) -> None:
        _guide(client, paper, [*others[0], claim], [*others[1], note])

    # A claim's detail and reflection, a note's attribution, and coordinates in a source: no change.
    assert (
        changed_after(
            lambda: guide(
                {
                    **claim,
                    "detail": "合成细节",
                    "reflection": "合成反思",
                    "source": {**citing, "position": {"pageIndex": 0, "rects": [[1, 2, 3, 4]]}},
                },
                {**note, "attribution": "paper"},
            )
        )
        == {}
    )
    assert changed_after(lambda: guide({**claim, "title": "改了标题"}, note)) == {
        ("claim", paper, "c-h1"): {"self"}
    }
    assert changed_after(
        lambda: guide(
            {**claim, "title": "改了标题"}, {**note, "source": {**citing, "quote": "改过的原话"}}
        )
    ) == {("note", paper, "n-h1"): {"self"}}

    def figure(**change: object) -> None:
        with closing(main.connect()) as db, db:
            (text,) = db.execute(
                "SELECT payload_json FROM material_curation WHERE item_id = ?",
                (objects["material"],),
            ).fetchone()
            db.execute(
                "UPDATE material_curation SET payload_json = ? WHERE item_id = ?",
                (json.dumps({**json.loads(text), **change}), objects["material"]),
            )

    # A figure's caption counts; its box does not (the crop on the card follows it anyway).
    assert changed_after(lambda: figure(rect=[41, 121, 281, 321])) == {}
    assert changed_after(lambda: figure(label="图 2")) == {
        ("material", paper, objects["material"]): {"self"}
    }
    # A 朱批's own note changes its card and, through h2, the paper card's 朱批 part.
    problem = objects["problem"]
    assert changed_after(
        lambda: client.patch(f"/api/papers/{paper}/problems/{problem}", json={"note": "合成：改过"})
    ) == {("problem", paper, problem): {"self"}, ("paper", paper, None): {"marks"}}


def test_a_card_from_before_has_nothing_to_compare_and_learns_its_source_when_written(
    client: TestClient,
) -> None:
    """S10 / K07: a card sent in before #56 has no `seen`. Reading leaves it so and writes nothing;
    the next save of the card writes what its source is then."""
    space, paper, _, _ = _changes_canvas(client)
    with closing(main.connect()) as db, db:
        db.execute("UPDATE topic_space_items SET attrs_json = '{}' WHERE space_id = ?", (space,))
    with closing(main.connect()) as watcher:
        before = watcher.execute("PRAGMA data_version").fetchone()[0]
        cards = _now(client, space)
        assert watcher.execute("PRAGMA data_version").fetchone()[0] == before
    card = cards[("highlight", paper, "h1")]
    assert "seen" not in card["attrs"]
    moved = {k: v for k, v in card.items() if k not in ("created_at", "ref")}
    saved = _patch(client, space, items={"upsert": [{**moved, "x": card["x"] + 5}]})
    written = next(i for i in saved["items"] if i["id"] == card["id"])
    assert written["attrs"]["seen"] == written["ref"]["now"]
    untouched = next(i for i in saved["items"] if i["id"] == cards[("claim", paper, "c-1")]["id"])
    assert "seen" not in untouched["attrs"]


def test_what_a_card_saw_is_kept_as_written_whatever_it_holds(client: TestClient) -> None:
    """S14 / plan review C2: the server does not check `seen`. Parts it does not know, and parts
    not shaped as it writes them, are kept; only a part the card lacks is filled in."""
    space, paper, _, _ = _changes_canvas(client)
    card = _now(client, space)[("highlight", paper, "h1")]
    row = {k: v for k, v in card.items() if k not in ("created_at", "ref")}
    seen = {"seal": "not-a-digest", "crop2": "abc", "marks": card["ref"]["now"]["marks"]}
    saved = _patch(client, space, items={"upsert": [{**row, "attrs": {"seen": seen, "x": 1}}]})
    written = next(i for i in saved["items"] if i["id"] == card["id"])
    assert written["attrs"] == {"seen": {**seen, "self": card["ref"]["now"]["self"]}, "x": 1}
    for odd in ([1, 2], "seen", None):
        saved = _patch(client, space, items={"upsert": [{**written, "attrs": {"seen": odd}}]})
        written = next(i for i in saved["items"] if i["id"] == card["id"])
        assert written["attrs"] == {"seen": odd}
        written = {k: v for k, v in written.items() if k not in ("created_at", "ref")}


def test_a_seal_s_reason_is_not_a_change_and_an_unknown_key_reads_as_unknown(
    client: TestClient,
) -> None:
    """Review round 1: only the seal counts, not the words of the verdict. A key no grade has (a
    grade deleted since) reads 「？」, as the critique panel shows it, not as a seal taken off."""
    space, paper, _, _ = _changes_canvas(client)
    client.put(f"/api/papers/{paper}/verdict", json={"verdict": "trash"})
    before = _now(client, space)
    client.put(f"/api/papers/{paper}/verdict", json={"reason": "合成：只改理由"})
    assert _changed(before, _now(client, space)) == {}
    with closing(main.connect()) as db, db:
        db.execute("UPDATE paper_verdicts SET verdict = 'gone-grade' WHERE paper_id = ?", (paper,))
    after = _now(client, space)
    on_paper = {key for key in after if key[1] == paper}
    assert _changed(before, after) == {key: {"seal"} for key in on_paper}
    assert {after[key]["ref"].get("verdict") for key in on_paper} == {"？"}


def test_a_card_with_no_room_left_in_its_attrs_is_saved_without_what_it_saw(
    client: TestClient,
) -> None:
    """Review round 1: filling in what a card saw never makes a card too large to save: one whose
    attrs are near the limit is saved as it was sent."""
    space, paper, _, _ = _changes_canvas(client)
    card = _now(client, space)[("highlight", paper, "h1")]
    row = {k: v for k, v in card.items() if k not in ("created_at", "ref")}
    full = {"filler": "x" * (topic_spaces.MAX_ATTRS_BYTES - 40)}
    saved = _patch(client, space, items={"upsert": [{**row, "attrs": full}]})
    assert next(i for i in saved["items"] if i["id"] == card["id"])["attrs"] == full
