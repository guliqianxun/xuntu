"""Lens frames (#55): a frame bound to axes, and the values a card keeps for itself.

A card's own values sit in its row, `attrs.slices` (the owner's choice of 2026-12-23: no table of
their own). Only that key is checked; any
other key of `attrs` is kept as it is. A frame's axes are in its `binding`. A paper card and a
card on a thing inside a paper read, besides, the paper's year and its field values, for the axes
to fall back on. Every test runs on its own data under tmp_path.
"""

from __future__ import annotations

import json
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_migration_sync import _upload

from xuntu import main
from xuntu.migration.common import Merge
from xuntu.migration.domains import topic_spaces as canvas_domain


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as test_client:
        yield test_client


def _space(client: TestClient) -> str:
    made = client.post("/api/topic-spaces", json={"title": "透镜"})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def _patch(client: TestClient, space_id: str, status: int = 200, **body: object) -> dict:
    done = client.patch(
        f"/api/topic-spaces/{space_id}",
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert done.status_code == status, done.text
    return done.json()


def _note(ident: str, **extra: object) -> dict:
    return {"id": ident, "kind": "free", "x": 0, "y": 0, **extra}


def _frame(ident: str, **extra: object) -> dict:
    return {"id": ident, "x": 0, "y": 0, "width": 600, "height": 400, **extra}


def _items(client: TestClient, space_id: str) -> dict[str, dict]:
    read = client.get(f"/api/topic-spaces/{space_id}").json()
    return {item["id"]: item for item in read["items"]}


GOOD_SLICES = {
    "time": {"from": 1998, "to": 1998},
    "field:score": {"number": 4.5},
    "field:zone": {"option": "q1"},
    "frame:f1": {"lane": "l1"},
}


# --- S13: the keys this version knows are checked, the rest kept as they are ------------------


def test_own_values_are_kept_in_the_card_row(client: TestClient) -> None:
    space = _space(client)
    attrs = {"slices": GOOD_SLICES}
    _patch(client, space, items={"upsert": [_note("n1", attrs=attrs)]})
    assert _items(client, space)["n1"]["attrs"] == attrs


@pytest.mark.parametrize(
    "slices",
    [
        [1998],
        {"time": 1998},
        {"time": {"from": 1998.5, "to": 1998.5}},
        {"time": {"from": "1998", "to": "1998"}},
        {"time": {"from": 2001, "to": 1998}},
        {"time": {"from": 1998}},
        {"time": {"from": True, "to": True}},
        {"time": {"from": 10**6, "to": 10**6}},
        {"field:score": {"number": "4"}},
        {"field:score": {"number": 2**60}},
        {"field:zone": {"option": 3}},
        {"field:zone": {"option": ""}},
        {"frame:f1": {"lane": "有 空 格"}},
        {"time": {"from": 1998, "to": 1998, "sources": [{"kind": "highlight"}]}},
        {
            "time": {
                "from": 1998,
                "to": 1998,
                "sources": [{"kind": "x", "paper_id": "p", "object_id": "o"}],
            }
        },
        {"time": {"from": 1998, "to": 1998, "sources": "h1"}},
        {"field:": {"number": 1}},
        {"field:有字": {"number": 1}},
        {"frame:../x": {"lane": "l1"}},
    ],
)
def test_a_wrong_own_value_is_refused_in_a_sentence(client: TestClient, slices: object) -> None:
    space = _space(client)
    refused = _patch(
        client, space, status=422, items={"upsert": [_note("n1", attrs={"slices": slices})]}
    )
    assert refused["detail"] and "slices" not in refused["detail"].split("：")[-1]
    assert refused["rows"]["items"][0]["id"] == "n1"
    assert _items(client, space) == {}


def test_keys_and_axes_this_version_does_not_know_are_kept(client: TestClient) -> None:
    space = _space(client)
    attrs = {
        "slices": {
            "time": {"from": 1990, "to": 1999, "precision": "fuzzy_named", "name": "1990年代"},
            "place": {"bbox": [119, 37, 122, 40], "name": "黄渤海"},
        },
        "seen": {"seal": "1:ab12cd34ef56", "marks": "1:ab12cd34ef56"},
        "later": {"why": "以后的版本写的一段文字"},
        "nudges": {"f1": [1, 2]},
    }
    _patch(client, space, items={"upsert": [_note("n1", attrs=attrs)]})
    assert _items(client, space)["n1"]["attrs"] == attrs


def test_sending_a_card_in_checks_the_same_keys(client: TestClient) -> None:
    space = _space(client)
    paper = _upload(client, 401)
    url = f"/api/topic-spaces/{space}/items"
    bad = {"kind": "paper", "ref_paper_id": paper, "attrs": {"slices": {"time": 1998}}}
    assert client.post(url, json={"items": [bad]}).status_code == 422
    good = {"kind": "paper", "ref_paper_id": paper, "attrs": {"slices": GOOD_SLICES}}
    assert client.post(url, json={"items": [good]}).status_code == 200


# --- A frame's axes ---------------------------------------------------------------------------


def test_a_frame_keeps_its_axes_and_its_own_lanes(client: TestClient) -> None:
    space = _space(client)
    binding = {
        "base": "axes",
        "x": {"kind": "time", "from": 1980, "to": 2020},
        "y": {"kind": "lanes"},
        "lanes": [{"id": "l1", "label": "船测"}, {"id": "l2", "label": "岸基廓线"}],
    }
    _patch(client, space, frames={"upsert": [_frame("f1", binding=binding)]})
    read = client.get(f"/api/topic-spaces/{space}").json()
    assert read["frames"][0]["binding"] == binding


@pytest.mark.parametrize(
    "binding",
    [
        {"base": "axes", "x": {"kind": "number"}},
        {"base": "axes", "x": {"kind": "number", "field": "有字"}},
        {"base": "axes", "x": {"kind": "time", "from": "1980"}},
        {"base": "axes", "x": {"kind": "time", "from": 2020, "to": 1980}},
        {"base": "axes", "lanes": [{"id": "l1", "label": ""}]},
        {"base": "axes", "lanes": [{"id": "l1", "label": "长" * 41}]},
        {"base": "axes", "lanes": [{"id": "l1", "label": "a\nb"}]},
        {"base": "axes", "lanes": [{"id": "l1", "label": "甲"}, {"id": "l1", "label": "乙"}]},
        {"base": "axes", "lanes": [{"id": "l1", "label": "船测"}, {"id": "l2", "label": " 船测 "}]},
        {"base": "axes", "lanes": [{"id": f"l{i}", "label": str(i)} for i in range(51)]},
        {"base": "axes", "lanes": "船测"},
    ],
)
def test_a_wrong_binding_is_refused(client: TestClient, binding: object) -> None:
    space = _space(client)
    _patch(client, space, status=422, frames={"upsert": [_frame("f1", binding=binding)]})


def test_a_base_or_an_axis_this_version_does_not_know_is_kept(client: TestClient) -> None:
    space = _space(client)
    binding = {"base": "geo", "view": {"lon": 120}, "x": {"kind": "observed_time"}}
    _patch(client, space, frames={"upsert": [_frame("f1", binding=binding)]})
    read = client.get(f"/api/topic-spaces/{space}").json()
    assert read["frames"][0]["binding"] == binding


# --- What a card reads of its paper, for the axes to fall back on -----------------------------


def _field(db, key: str, value_type: str, options: list[str] = ()) -> None:  # type: ignore[no-untyped-def]
    now = time.time()
    db.execute(
        "INSERT INTO field_definitions (key, label, value_type, options_json, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            key,
            key,
            value_type,
            json.dumps(
                [
                    {"key": o, "label": o, "order": i, "tone": "neutral"}
                    for i, o in enumerate(options)
                ]
            ),
            now,
            now,
        ),
    )


def _value(db, paper_id: str, key: str, raw: str) -> None:  # type: ignore[no-untyped-def]
    db.execute(
        "INSERT OR REPLACE INTO paper_field_values (paper_id, field_key, value_json, updated_at)"
        " VALUES (?, ?, ?, ?)",
        (paper_id, key, raw, time.time()),
    )


def _year(db, paper_id: str, year: object) -> None:  # type: ignore[no-untyped-def]
    db.execute(
        "UPDATE papers SET payload = json_set(payload, '$.year', json(?)) WHERE id = ?",
        (json.dumps(year), paper_id),
    )


def test_cards_read_their_papers_year_and_field_values(client: TestClient) -> None:
    space = _space(client)
    one, two = _upload(client, 402), _upload(client, 403)
    with closing(main.connect()) as db, db:
        _field(db, "score", "number")
        _field(db, "zone", "single_select", ["q1", "q2"])
        _field(db, "note", "text")
        _year(db, one, "1998")
        _year(db, two, "c. 2003?")
        _value(db, one, "score", "4.5")
        _value(db, one, "zone", '"q2"')
        _value(db, one, "note", '"一段文字"')
        _value(db, two, "score", '"不是数"')
        _value(db, two, "zone", '"q9"')
    _patch(
        client,
        space,
        items={
            "upsert": [
                {"id": "a", "kind": "paper", "ref_paper_id": one, "x": 0, "y": 0},
                {"id": "b", "kind": "paper", "ref_paper_id": two, "x": 0, "y": 0},
            ]
        },
    )
    items = _items(client, space)
    assert items["a"]["ref"]["paper_values"] == {
        "year": 1998,
        "fields": {"score": 4.5, "zone": "q2"},
    }
    # What is not a year, a number or one of the field's options is no value: an axis puts the card
    # in its tray, rather than somewhere it does not belong.
    assert items["b"]["ref"]["paper_values"] == {"year": None, "fields": {}}


def test_a_field_value_stored_wrong_leaves_the_canvas_readable(client: TestClient) -> None:
    space = _space(client)
    paper = _upload(client, 404)
    with closing(main.connect()) as db, db:
        _field(db, "score", "number")
        _value(db, paper, "score", "{not json")
        _year(db, paper, 2001)
    _patch(
        client,
        space,
        items={"upsert": [{"id": "a", "kind": "paper", "ref_paper_id": paper, "x": 0, "y": 0}]},
    )
    read = client.get(f"/api/topic-spaces/{space}")
    assert read.status_code == 200
    assert read.json()["items"][0]["ref"]["paper_values"] == {"year": 2001, "fields": {}}


def test_reading_the_values_writes_nothing(client: TestClient) -> None:
    space = _space(client)
    paper = _upload(client, 405)
    with closing(main.connect()) as db, db:
        _field(db, "score", "number")
        _value(db, paper, "score", "3")
    _patch(
        client,
        space,
        items={"upsert": [{"id": "a", "kind": "paper", "ref_paper_id": paper, "x": 0, "y": 0}]},
    )
    with closing(main.connect()) as db:
        before = db.execute("PRAGMA data_version").fetchone()[0]
        for _ in range(3):
            assert client.get(f"/api/topic-spaces/{space}").status_code == 200
        assert db.execute("PRAGMA data_version").fetchone()[0] == before


# --- S10: bundles merge a card whole --------------------------------------------------------


def _bundle_row(client: TestClient, space: str, ident: str) -> dict:
    with closing(main.connect()) as db:
        db.row_factory = None
        cursor = db.execute(
            "SELECT * FROM topic_space_items WHERE space_id = ? AND id = ?", (space, ident)
        )
        names = [c[0] for c in cursor.description]
        return dict(zip(names, cursor.fetchone(), strict=True))


def _merge(rows: dict[str, list[dict]]) -> list[str]:
    merge = Merge(rows, Path("."), False, [], {}, [], [])
    with closing(main.connect()) as db, db:
        canvas_domain.merge(db, merge)
    return merge.warnings


def test_a_value_cleared_here_does_not_come_back_with_an_older_bundle(client: TestClient) -> None:
    space = _space(client)
    _patch(client, space, items={"upsert": [_note("n1", attrs={"slices": GOOD_SLICES})]})
    older = _bundle_row(client, space, "n1")
    items = _items(client, space)
    cleared = {**items["n1"], "attrs": {}}
    _patch(client, space, items={"upsert": [cleared]})
    _merge({"topic_space_items": [older]})
    assert _items(client, space)["n1"]["attrs"] == {}


def test_a_newer_card_from_a_bundle_wins_whole(client: TestClient) -> None:
    space = _space(client)
    _patch(client, space, items={"upsert": [_note("n1")]})
    theirs = _bundle_row(client, space, "n1")
    theirs.update(
        attrs_json=json.dumps({"slices": {"time": {"from": 1990, "to": 1990}}}),
        updated_at=theirs["updated_at"] + 10,
    )
    here = {**_items(client, space)["n1"], "x": 300}
    _patch(client, space, items={"upsert": [here]})
    _merge({"topic_space_items": [theirs]})
    card = _items(client, space)["n1"]
    assert card["attrs"] == {"slices": {"time": {"from": 1990, "to": 1990}}}
    assert card["x"] == 0  # the moving here was older: the card is theirs, whole


def test_a_bundle_row_with_wrong_own_values_is_left_out_and_counted(client: TestClient) -> None:
    space = _space(client)
    _patch(client, space, items={"upsert": [_note("n1")]})
    good = _bundle_row(client, space, "n1")
    bad = {**good, "id": "n2", "attrs_json": json.dumps({"slices": {"time": 1998}})}
    kept = {**good, "id": "n3", "attrs_json": json.dumps({"slices": GOOD_SLICES})}
    warnings = _merge({"topic_space_items": [bad, kept]})
    items = _items(client, space)
    assert "n2" not in items and items["n3"]["attrs"] == {"slices": GOOD_SLICES}
    assert any("1 行读不出来" in w for w in warnings)


@pytest.mark.parametrize(
    ("field_type", "options", "raw", "archived"),
    [
        ("number", [], "NaN", False),
        ("number", [], "Infinity", False),
        ("number", [], str(2**60), False),
        ("number", [], "true", False),
        ("number", [], "[1]", False),
        ("single_select", ["q1"], "1", False),
        ("single_select", ["q1"], '["q1"]', False),
        ("single_select", "not a list", '"q1"', False),
        # An option's key that is not text, or none at all (a value cleared to null).
        ("single_select", '[{"key": ["q1"], "label": "x"}]', '"q1"', False),
        ("single_select", '[{"label": "no key"}]', "null", False),
        ("number", [], "3", True),
    ],
)
def test_a_field_stored_wrong_gives_no_value_and_no_error(
    client: TestClient, field_type: str, options: object, raw: str, archived: bool
) -> None:
    space = _space(client)
    paper = _upload(client, 406)
    with closing(main.connect()) as db, db:
        _field(db, "f", field_type, options if isinstance(options, list) else [])
        if not isinstance(options, list):
            db.execute("UPDATE field_definitions SET options_json = ? WHERE key = 'f'", (options,))
        db.execute("UPDATE field_definitions SET archived = ? WHERE key = 'f'", (int(archived),))
        _value(db, paper, "f", raw)
    _patch(
        client,
        space,
        items={"upsert": [{"id": "a", "kind": "paper", "ref_paper_id": paper, "x": 0, "y": 0}]},
    )
    read = client.get(f"/api/topic-spaces/{space}")
    assert read.status_code == 200
    assert read.json()["items"][0]["ref"]["paper_values"]["fields"] == {}


@pytest.mark.parametrize("column", ["value", "options", "payload", "key"])
def test_bytes_that_are_not_utf8_leave_the_canvas_readable(client: TestClient, column: str) -> None:
    """As for the cards' own text (#93): one bad value is no value, and the canvas still reads."""
    space = _space(client)
    paper = _upload(client, 407)
    card = {"id": "a", "kind": "paper", "ref_paper_id": paper, "x": 0, "y": 0}
    _patch(client, space, items={"upsert": [card]})
    with closing(main.connect()) as db, db:
        _field(db, "zone", "single_select", ["q1"])
        _value(db, paper, "zone", '"q1"')
        _year(db, paper, "1998")
        broken = {
            "value": "UPDATE paper_field_values SET value_json = CAST(X'22FF22' AS TEXT)",
            "options": "UPDATE field_definitions SET options_json ="
            " CAST(X'5B7B226B6579223A22FF227D5D' AS TEXT)",
            "payload": "UPDATE papers SET payload = CAST(X'7B2279656172223A2231393938FF227D' AS TEXT)",
            # A field's own key not UTF-8 (both where it is defined and where its value is).
            "key": "UPDATE field_definitions SET key = CAST(X'7A6FFF' AS TEXT) WHERE key = 'zone';"
            " UPDATE paper_field_values SET field_key = CAST(X'7A6FFF' AS TEXT)"
            " WHERE field_key = 'zone'",
        }
        db.executescript(broken[column]) if column == "key" else db.execute(broken[column])
    read = client.get(f"/api/topic-spaces/{space}")
    assert read.status_code == 200, read.text
    values = read.json()["items"][0]["ref"]["paper_values"]
    if column == "payload":  # the record does not read: no year; its field value is its own row
        assert values == {"year": None, "fields": {"zone": "q1"}}
    else:
        assert values == {"year": 1998, "fields": {}}
