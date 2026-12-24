"""Topic canvases in bundles and peer pulls (#51).

Each row merges on its own, as highlights do: missing here is added, newer in the bundle
replaces, newer here stays. Nothing is ever deleted by a merge, so what one machine deleted comes
back from the other's bundle; S7 pins that. A pulled category brings its own canvases whole, cards
on papers left behind included.
"""

from __future__ import annotations

import json
from contextlib import closing
from typing import Any

from fastapi.testclient import TestClient
from test_migration_compat import _unzip, _zip
from test_migration_sync import (
    HOME,
    LAPTOP,
    Machines,
    _collection,
    _export,
    _file,
    _import,
    _tables,
    _upload,
    machines,  # noqa: F401  (fixture)
)
from test_peer_sync import _pull, peer  # noqa: F401  (fixture)
from test_topic_spaces import (
    OBJECT_KINDS,
    TEXTS,
    TOPIC_TABLES,
    _by_id,
    _edge,
    _nested,
    _note,
    _paper_card,
    _paper_with_everything,
)

from xuntu import main
from xuntu.migration_sync import keep_only


def _space(client: TestClient, title: str, collection_id: str | None = None) -> str:
    made = client.post("/api/topic-spaces", json={"title": title, "collection_id": collection_id})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def _patch(client: TestClient, space_id: str, **body: Any) -> dict:
    done = client.patch(f"/api/topic-spaces/{space_id}", json=body)
    assert done.status_code == 200, done.text
    return done.json()


def _canvas(client: TestClient, space_id: str) -> dict:
    got = client.get(f"/api/topic-spaces/{space_id}")
    assert got.status_code == 200, got.text
    return got.json()


def _all_rows() -> dict[str, list[dict]]:
    with closing(main.connect()) as db:
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY space_id, id")]
            if table != "topic_spaces"
            else [dict(row) for row in db.execute("SELECT * FROM topic_spaces ORDER BY id")]
            for table in TOPIC_TABLES
        }


def _full_canvas(client: TestClient, paper: str) -> str:
    space = _space(client, "全")
    _patch(
        client,
        space,
        attrs={"terms": {"黄渤海": [119, 38]}},
        frames={
            "upsert": [
                {
                    "id": "f1",
                    "title": "框",
                    "x": 1.5,
                    "y": -2,
                    "width": 300,
                    "height": 200,
                    "color": "rose",
                    "binding": {"x": {"kind": "time"}},
                }
            ]
        },
        items={
            "upsert": [
                _paper_card("c1", paper, label="Label", frame_id="f1", width=220, height=90),
                _note(
                    "n1",
                    body_markdown="正文",
                    color="violet",
                    attrs={
                        "slices": {"time": {"from": 1998, "to": 1998}},
                    },
                ),
            ]
        },
        edges={
            "upsert": [
                _edge("e1", "c1", "n1", label="因为", to_side="top", attrs={"k": 1}),
                # A kind the reader wrote travels as written (#53).
                _edge("e2", "n1", "c1", kind="因果链"),
            ]
        },
    )
    return space


# --- S9 -------------------------------------------------------------------------------------


def test_a_whole_library_bundle_brings_every_column_of_every_canvas_row(
    machines: Machines,  # noqa: F811
) -> None:
    with machines.on(HOME) as home:
        paper = _upload(home, 500)
        _full_canvas(home, paper)
        rows = _all_rows()
        bundle = _export(home)
    assert all(rows[table] for table in TOPIC_TABLES)

    with machines.on(LAPTOP) as laptop:
        summary = _import(laptop, bundle)
        assert summary["warnings"] == []
        assert _all_rows() == rows


def test_rows_merge_one_by_one_added_replaced_or_kept(machines: Machines) -> None:  # noqa: F811
    with machines.on(HOME) as home:
        space = _space(home, "s")
        _patch(home, space, items={"upsert": [_note("n1"), _note("n2"), _note("n3")]})
        first = _export(home)
    with machines.on(LAPTOP) as laptop:
        _import(laptop, first)
        _patch(laptop, space, items={"upsert": [_note("n2", x=222)]})  # newer on the laptop
    with machines.on(HOME) as home:
        _patch(
            home,
            space,
            title="home's title",
            items={"upsert": [_note("n1", x=111), _note("n4")]},
            edges={"upsert": [_edge("e1", "n1", "n4")]},
        )
        bundle = _export(home)
    with machines.on(LAPTOP) as laptop:
        _patch(laptop, space, items={"upsert": [_note("n3", x=333)]})  # newer than the bundle
        _import(laptop, bundle)
        canvas = _canvas(laptop, space)
        items = _by_id(canvas["items"])
        assert canvas["title"] == "home's title"
        assert items["n1"]["x"] == 111, "newer in the bundle: replaced"
        assert items["n2"]["x"] == 222, "newer here: kept"
        assert items["n3"]["x"] == 333, "newer here: kept"
        assert "n4" in items, "missing here: added"
        assert [e["id"] for e in canvas["edges"]] == ["e1"]


# --- S7: pinned, known and accepted -----------------------------------------------------------


def test_known_and_accepted_what_was_deleted_here_comes_back_from_an_older_bundle(
    machines: Machines,  # noqa: F811
) -> None:
    """Merging never deletes (see migration_sync). The owner chose row-by-row tables knowing this
    (2026-12-20): a deleted card, line, frame or whole canvas comes back with a bundle that still
    has it. A frame's members are in it again: nothing had been written on them (#80)."""
    with machines.on(HOME) as home:
        kept = _space(home, "kept")
        _patch(
            home,
            kept,
            frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 9, "height": 9}]},
            items={"upsert": [_note("n1", frame_id="f1"), _note("n2"), _note("n3")]},
            edges={"upsert": [_edge("e12", "n1", "n2"), _edge("e13", "n1", "n3")]},
        )
        dropped = _space(home, "dropped")
        _patch(home, dropped, items={"upsert": [_note("m1")]})
        bundle = _export(home)

        _patch(home, kept, frames={"delete": ["f1"]}, items={"delete": ["n2"]})
        _patch(home, kept, edges={"delete": ["e13"]})
        assert home.delete(f"/api/topic-spaces/{dropped}").status_code == 200

        _import(home, bundle)
        canvas = _canvas(home, kept)
        assert [f["id"] for f in canvas["frames"]] == ["f1"]
        assert set(_by_id(canvas["items"])) == {"n1", "n2", "n3"}
        assert {e["id"] for e in canvas["edges"]} == {"e12", "e13"}
        assert _by_id(canvas["items"])["n1"]["frame_id"] == "f1"
        assert [i["id"] for i in _canvas(home, dropped)["items"]] == ["m1"]


# --- S8 -------------------------------------------------------------------------------------


def _three_canvases(home: TestClient) -> tuple[str, str, str, str, str, str]:
    fog, other = _collection(home, "海雾"), _collection(home, "别的")
    in_fog, in_other = _upload(home, 500, fog), _upload(home, 510, other)
    fog_space = _space(home, "海雾画布", fog)
    _patch(
        home,
        fog_space,
        items={
            "upsert": [
                _paper_card("c-fog", in_fog, label="Fog paper"),
                _paper_card("c-other", in_other, label="Other paper", x=300),
            ]
        },
        edges={"upsert": [_edge("e1", "c-fog", "c-other")]},
    )
    other_space, loose_space = _space(home, "别的画布", other), _space(home, "没分类")
    return fog, in_fog, in_other, fog_space, other_space, loose_space


def test_a_partial_bundle_takes_the_picked_categorys_canvases_whole(
    machines: Machines,  # noqa: F811
) -> None:
    with machines.on(HOME) as home:
        fog, in_fog, in_other, fog_space, other_space, loose_space = _three_canvases(home)
        partial = _export(home, collection_id=fog)
        whole = _tables(_export(home))
        _upload(home, 530)
        unfiled = _tables(_export(home, unfiled=True))
    tables = _tables(partial)
    assert [row["id"] for row in tables["topic_spaces"]] == [fog_space]
    cards = _by_id(tables["topic_space_items"])
    assert cards["c-other"]["ref_paper_id"] == in_other
    assert cards["c-other"]["label"] == "Other paper", "the placeholder can say which paper"
    assert cards["c-fog"]["label"] == "Fog paper"
    assert [row["id"] for row in tables["topic_space_edges"]] == ["e1"]
    assert {row["id"] for row in whole["topic_spaces"]} == {fog_space, other_space, loose_space}
    assert unfiled["topic_spaces"] == []

    with machines.on(LAPTOP) as laptop:
        assert _import(laptop, partial)["warnings"] == []
        canvas = _canvas(laptop, fog_space)
        items = _by_id(canvas["items"])
        assert items["c-fog"]["ref"]["state"] == "ok"
        assert items["c-other"]["ref"] == {"state": "missing_paper"}
        assert (items["c-other"]["x"], items["c-other"]["label"]) == (300, "Other paper")
        assert [e["id"] for e in canvas["edges"]] == ["e1"]
        assert [s["id"] for s in laptop.get("/api/topic-spaces").json()["items"]] == [fog_space]


def test_a_peer_pulling_a_category_gets_its_canvases(
    machines: Machines,  # noqa: F811
    peer,  # noqa: F811
) -> None:
    with machines.on(HOME) as home:
        fog, _, _, fog_space, _, _ = _three_canvases(home)
    with machines.on(LAPTOP):
        pass
    _pull(machines, LAPTOP, fog)
    with machines.on(LAPTOP) as laptop:
        listed = [s["id"] for s in laptop.get("/api/topic-spaces").json()["items"]]
        assert listed == [fog_space]
        items = _by_id(_canvas(laptop, fog_space)["items"])
        assert items["c-other"]["ref"] == {"state": "missing_paper"}
        assert items["c-fog"]["ref"]["state"] == "ok"


def test_a_pulled_category_keeps_canvas_rows_and_drops_the_rest() -> None:
    tables: dict[str, list[dict]] = {
        "material_snapshots": [],
        "topic_spaces": [
            {"id": "s1", "collection_id": "c1"},
            {"id": "s2", "collection_id": "c2"},
            {"id": "s3", "collection_id": None},
        ],
        "topic_space_frames": [{"space_id": "s1", "id": "f"}, {"space_id": "s2", "id": "f"}],
        "topic_space_items": [
            {"space_id": "s1", "id": "a", "ref_paper_id": "p", "label": "P"},
            {"space_id": "s1", "id": "b", "ref_paper_id": "q", "label": "Q"},
            {"space_id": "s1", "id": "n", "ref_paper_id": None, "label": ""},
            {"space_id": "s3", "id": "a", "ref_paper_id": "p", "label": "P"},
        ],
        "topic_space_edges": [{"space_id": "s1", "id": "e"}, {"space_id": "s2", "id": "e"}],
    }
    keep_only(tables, {"p"}, {"c1"})
    assert [r["id"] for r in tables["topic_spaces"]] == ["s1"]
    assert [r["space_id"] for r in tables["topic_space_frames"]] == ["s1"]
    assert [r["space_id"] for r in tables["topic_space_edges"]] == ["s1"]
    assert [(r["id"], r["label"]) for r in tables["topic_space_items"]] == [
        ("a", "P"),
        ("b", "Q"),
        ("n", ""),
    ]


# --- S10 ------------------------------------------------------------------------------------


def test_rows_that_cannot_be_right_are_skipped_with_a_warning_and_the_rest_comes_in(
    machines: Machines,  # noqa: F811
) -> None:
    with machines.on(HOME) as home:
        space = _space(home, "s")
        _patch(
            home,
            space,
            frames={"upsert": [{"id": "f1", "x": 0, "y": 0, "width": 9, "height": 9}]},
            items={"upsert": [_note("n1"), _note("n2", frame_id="f1")]},
            edges={"upsert": [_edge("e1", "n1", "n2")]},
        )
        manifest, tables, files = _unzip(_export(home))
    item = tables["topic_space_items"][0]
    frame = tables["topic_space_frames"][0]
    edge = tables["topic_space_edges"][0]
    tables["topic_spaces"].append({**tables["topic_spaces"][0], "id": "bad space"})
    tables["topic_space_frames"].append({**frame, "id": "f-nan", "x": float("nan")})
    tables["topic_space_items"] += [
        {**item, "id": "kind", "kind": "claim"},
        {**item, "id": "orphan", "space_id": "nowhere"},
        {**item, "id": "attrs", "attrs_json": "[1]"},
        {**item, "id": "deep", "attrs_json": json.dumps(_nested(2200))},
        {**item, "id": "bool", "updated_at": True},
        {**item, "id": "lost-frame", "frame_id": "gone"},
    ]
    tables["topic_space_edges"] += [
        {**edge, "id": "dangling", "to_item_id": "nobody"},
        {**edge, "id": "self", "to_item_id": edge["from_item_id"]},
        {**edge, "id": "long-kind", "kind": "长" * 21},
    ]
    bundle = _zip(manifest, tables, files)

    with machines.on(LAPTOP) as laptop:
        summary = _import(laptop, bundle)
        assert summary["warnings"] == ["专题画布：有 10 行读不出来，没有导入"]
        canvas = _canvas(laptop, space)
        assert [f["id"] for f in canvas["frames"]] == ["f1"]
        items = _by_id(canvas["items"])
        assert set(items) == {"n1", "n2", "lost-frame"}
        assert items["lost-frame"]["frame_id"] == "gone", "as it is on the other machine"
        assert [e["id"] for e in canvas["edges"]] == ["e1"]
        assert [s["id"] for s in laptop.get("/api/topic-spaces").json()["items"]] == [space]


def test_rows_past_a_limit_are_skipped_with_a_warning(
    machines: Machines,  # noqa: F811
    monkeypatch,
) -> None:
    from xuntu.knowledge import topic_spaces

    with machines.on(HOME) as home:
        space = _space(home, "满")
        _patch(home, space, items={"upsert": [_note("a"), _note("b")]})
        bundle = _export(home)
    with machines.on(LAPTOP) as laptop:
        _import(laptop, bundle)
        _patch(laptop, space, items={"upsert": [_note("c")]})
    with machines.on(HOME) as home:
        _patch(home, space, items={"upsert": [_note("d"), _note("e")]})
        bundle = _export(home)
    monkeypatch.setattr(topic_spaces, "MAX_ITEMS", 4)
    with machines.on(LAPTOP) as laptop:
        summary = _import(laptop, bundle)
        assert summary["warnings"] == ["专题画布「满」已满，另有 1 张卡没有导入"]
        assert len(_canvas(laptop, space)["items"]) == 4


# --- #71 S8 S10 ---------------------------------------------------------------------------------


def test_rows_dated_far_in_the_future_or_holding_huge_numbers_are_skipped(
    machines: Machines,  # noqa: F811
) -> None:
    import time

    with machines.on(HOME) as home:
        space = _space(home, "s")
        _patch(home, space, items={"upsert": [_note("n1")]})
        manifest, tables, files = _unzip(_export(home))
    item = tables["topic_space_items"][0]
    soon = time.time() + 3600  # a clock an hour fast is still a clock
    later = time.time() + 2 * 86400
    tables["topic_space_items"] += [
        {**item, "id": "forever", "updated_at": 1e300},
        {**item, "id": "two-days", "updated_at": later},
        {**item, "id": "made-later", "created_at": later},
        {**item, "id": "huge", "attrs_json": '{"n": 1' + "0" * 400 + "}"},
        {**item, "id": "an-hour", "updated_at": soon},
    ]
    tables["topic_spaces"].append({**tables["topic_spaces"][0], "id": "s2", "updated_at": 1e300})
    bundle = _zip(manifest, tables, files)

    with machines.on(LAPTOP) as laptop:
        summary = _import(laptop, bundle)
        # The rows dated ahead are told apart, so the reader knows to look at the clocks.
        assert summary["warnings"] == [
            "专题画布：有 1 行读不出来，没有导入",
            "专题画布：有 4 行的时间比本机时钟晚一天以上，没有导入，请检查两台机器的时钟是否准确",
        ]
        assert set(_by_id(_canvas(laptop, space)["items"])) == {"n1", "an-hour"}
        assert [s["id"] for s in laptop.get("/api/topic-spaces").json()["items"]] == [space]


# --- #54: cards that point inside a paper -------------------------------------------------------

POINTER = ("kind", "ref_paper_id", "ref_object_id", "label")


def _object_cards(client: TestClient, space: str, paper: str, objects: dict[str, str]) -> None:
    sent = client.post(
        f"/api/topic-spaces/{space}/items",
        json={
            "items": [
                {"kind": kind, "ref_paper_id": paper, "ref_object_id": ident}
                for kind, ident in objects.items()
            ]
        },
    )
    assert sent.status_code == 200, sent.text


def test_object_cards_go_and_come_back_pointer_for_pointer(machines: Machines) -> None:  # noqa: F811
    with machines.on(HOME) as home:
        fog = _collection(home, "雾")
        here, objects = _paper_with_everything(home, 600, "包里的文献")
        away, others = _paper_with_everything(home, 610, "包外的文献")
        _file(home, here, fog)
        space = _space(home, "雾的画布", fog)
        _object_cards(home, space, here, objects)
        _object_cards(home, space, away, others)
        sent = {
            (row["kind"], row["ref_object_id"]): tuple(row[c] for c in POINTER)
            for row in _all_rows()["topic_space_items"]
        }
        whole, partial = _export(home), _export(home, collection_id=fog)

    with machines.on(LAPTOP) as laptop:
        assert _import(laptop, whole)["warnings"] == []
        came = {
            (row["kind"], row["ref_object_id"]): tuple(row[c] for c in POINTER)
            for row in _all_rows()["topic_space_items"]
        }
        assert came == sent
        cards = _canvas(laptop, space)["items"]
        assert {c["ref"]["state"] for c in cards} == {"ok"}

    with machines.on("partial") as other:
        assert _import(other, partial)["warnings"] == []
        cards = _canvas(other, space)["items"]
        mine = [c for c in cards if c["ref_paper_id"] == here]
        theirs = [c for c in cards if c["ref_paper_id"] == away]
        assert sorted(c["kind"] for c in mine) == sorted(OBJECT_KINDS)
        assert {c["ref"]["state"] for c in mine} == {"ok"}
        # Outside the bundle: a placeholder with the paper's title, and none of its words.
        assert sorted(c["kind"] for c in theirs) == sorted(OBJECT_KINDS)
        assert all(c["ref"] == {"state": "missing_paper"} for c in theirs)
        assert {c["label"] for c in theirs} == {"包外的文献"}
        shown = json.dumps(theirs, ensure_ascii=False)
        assert not any(text in shown for text in TEXTS.values())


def _lit(card: dict) -> set[str]:
    """The parts a page shows as changed (#56): both sides have them, as 12 hex digits, and differ."""
    seen, now = card["attrs"].get("seen"), card["ref"].get("now", {})
    if not isinstance(seen, dict):
        return set()
    return {
        part
        for part, value in now.items()
        if isinstance(seen.get(part), str)
        and len(seen[part]) == 12
        and all(c in "0123456789abcdef" for c in seen[part])
        and seen[part] != value
    }


def _row(card: dict, **change: Any) -> dict:
    return {**{k: v for k, v in card.items() if k not in ("created_at", "ref")}, **change}


def test_what_cards_saw_goes_with_them_and_nothing_shows_as_changed(
    machines: Machines,  # noqa: F811
) -> None:
    """#56 S8: a canvas and its papers go to another machine, whole or by category, and no card
    shows its source as changed there."""
    with machines.on(HOME) as home:
        fog = _collection(home, "雾")
        here, objects = _paper_with_everything(home, 600, "包里的文献")
        _file(home, here, fog)
        space = _space(home, "雾的画布", fog)
        _object_cards(home, space, here, objects)
        home.post(
            f"/api/topic-spaces/{space}/items",
            json={"items": [{"kind": "paper", "ref_paper_id": here}]},
        )
        home.put(f"/api/papers/{here}/verdict", json={"verdict": "trash"})
        sent = _canvas(home, space)["items"]
        whole, partial = _export(home), _export(home, collection_id=fog)
    assert all(_lit(card) == {"seal"} for card in sent)  # seen when sent, before the seal
    for name, bundle in (("whole", whole), ("partial", partial)):
        with machines.on(name) as there:
            _import(there, bundle)
            cards = {c["id"]: c for c in _canvas(there, space)["items"]}
            for card in sent:
                assert cards[card["id"]]["attrs"] == card["attrs"], name
                assert cards[card["id"]]["ref"]["now"] == card["ref"]["now"], name


def test_put_away_on_one_machine_is_a_change_of_the_card_when_two_merge(
    machines: Machines,  # noqa: F811
) -> None:
    """#56 S9 / G20 (the coordinator's choice): 「知道了」 is a save of the card's row like any
    other, so the newer row wins a merge. The home machine puts three changed cards away; the
    laptop moved the first before that, the second after, and left the third."""
    with machines.on(HOME) as home:
        paper, objects = _paper_with_everything(home, 600, "两台")
        space = _space(home, "两台的画布")
        three = [
            {"kind": "highlight", "ref_paper_id": paper, "ref_object_id": objects["highlight"]}
            for _ in range(3)
        ]
        home.post(f"/api/topic-spaces/{space}/items", json={"items": three})
        home.put(f"/api/papers/{paper}/verdict", json={"verdict": "trash"})
        first = _export(home)
    with machines.on(LAPTOP) as laptop:
        _import(laptop, first)
        early, late, left = _canvas(laptop, space)["items"]
        _patch(laptop, space, items={"upsert": [_row(early, x=early["x"] + 30)]})
    with machines.on(HOME) as home:
        cards = {c["id"]: c for c in _canvas(home, space)["items"]}
        assert all(_lit(card) == {"seal"} for card in cards.values())
        _patch(
            home,
            space,
            items={
                "upsert": [
                    _row(card, attrs={**card["attrs"], "seen": card["ref"]["now"]})
                    for card in cards.values()
                ]
            },
        )
        assert not any(_lit(card) for card in _canvas(home, space)["items"])
        put_away = _export(home)
    with machines.on(LAPTOP) as laptop:
        _patch(laptop, space, items={"upsert": [_row(late, x=late["x"] + 30)]})
        _import(laptop, put_away)
        moved = _export(laptop)
        on_laptop = {c["id"]: c for c in _canvas(laptop, space)["items"]}
    with machines.on(HOME) as home:
        _import(home, moved)
        on_home = {c["id"]: c for c in _canvas(home, space)["items"]}
    for cards in (on_laptop, on_home):
        # Moved before: the put-away row is newer and wins; the move is gone.
        assert not _lit(cards[early["id"]]) and cards[early["id"]]["x"] == early["x"]
        # Moved after: the laptop's row is newer and wins; it shows as changed again.
        assert _lit(cards[late["id"]]) == {"seal"} and cards[late["id"]]["x"] == late["x"] + 30
        # Not moved: put away on both.
        assert not _lit(cards[left["id"]])
