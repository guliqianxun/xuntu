"""A line and the frame a card is in may point at what is not there (#80).

A save writes the rows it names and no others: deleting a card leaves its lines, deleting a frame
leaves its cards, and a row is taken whether what it points at is there or not. Such a line is
kept and does not show; when its card comes back (undone, or in a bundle) so does the line.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_migration_sync import (  # noqa: F401
    HOME,
    LAPTOP,
    Machines,
    _export,
    _import,
    _tables,
    machines,
)
from test_topic_spaces import (  # noqa: F401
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
from xuntu.core import schema_migrations
from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.knowledge import topic_spaces

EDGES = "topic_space_edges"


def _frame(ident: str, **extra: Any) -> dict:
    return {"id": ident, "x": 0, "y": 0, "width": 9, "height": 9, **extra}


def _ids(rows: list[dict]) -> list[str]:
    return sorted(row["id"] for row in rows)


# --- A save writes what it names --------------------------------------------------------------


def test_deleting_a_card_or_a_frame_touches_no_other_row(client: TestClient) -> None:  # noqa: F811
    space = _small_canvas(client)
    before = _read(client, space)
    after = _patch(client, space, frames={"delete": ["f1"]}, items={"delete": ["c2"]})
    assert after["frames"] == [] and _ids(after["items"]) == ["c1", "c3"]
    assert after["edges"] == before["edges"], "both lines hang on c2; neither is written"
    was = _by_id(before["items"])
    assert after["items"] == [was["c1"], was["c3"]], "c1 still says f1, with its time"


def test_a_card_that_comes_back_has_its_line_as_others_left_it(client: TestClient) -> None:  # noqa: F811
    space = _small_canvas(client)
    page = _by_id(_read(client, space)["items"])
    _patch(client, space, items={"delete": ["c1"]})
    line = _by_id(_read(client, space)["edges"])["e12"]
    _patch(client, space, edges={"upsert": [{**line, "label": "别处改的"}]})
    back = _patch(client, space, items={"upsert": [page["c1"] | {"updated_at": None}]})
    assert _by_id(back["edges"])["e12"]["label"] == "别处改的"
    assert _by_id(back["items"])["c1"]["frame_id"] == "f1"


def test_a_word_written_in_a_card_survives_its_frame_being_deleted_elsewhere(
    client: TestClient,  # noqa: F811
) -> None:
    space = _small_canvas(client)
    card = _by_id(_read(client, space)["items"])["c1"]
    _patch(client, space, frames={"delete": ["f1"]})  # elsewhere
    saved = _patch(client, space, items={"upsert": [{**card, "body_markdown": "我写的"}]})
    assert saved["conflicts"]["items"] == []
    assert _by_id(saved["items"])["c1"]["body_markdown"] == "我写的"


def test_a_row_is_taken_though_what_it_points_at_is_not_there(client: TestClient) -> None:  # noqa: F811
    space = _space(client)["id"]
    saved = _patch(
        client,
        space,
        items={"upsert": [_note("a", frame_id="gone")]},
        edges={"upsert": [_edge("e", "a", "gone")]},
    )
    assert _by_id(saved["items"])["a"]["frame_id"] == "gone"
    assert _ids(saved["edges"]) == ["e"], "read back, so that the page has it when the card returns"
    assert saved["conflicts"] == {"frames": [], "items": [], "edges": []}
    assert "skipped_edges" not in saved, "none is left out any more"


def test_deleting_the_canvas_leaves_no_line_behind(client: TestClient) -> None:  # noqa: F811
    space = _small_canvas(client)
    _patch(client, space, items={"delete": ["c1", "c2", "c3"]})
    assert len(_rows(EDGES)) == 2
    client.delete(f"/api/topic-spaces/{space}")
    assert _rows(EDGES) == []


# --- What counts lines counts those that show ---------------------------------------------------


def test_everything_that_counts_or_carries_lines_goes_by_those_that_show(
    machines: Machines,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The limit on saving, the limit on importing, bundles and the list of kinds. The canvas as
    read is the one that has them all: a page needs the hidden ones for an undo."""
    monkeypatch.setattr(topic_spaces, "MAX_EDGES", 3)
    with machines.on(HOME) as home:
        space = _space(home)["id"]
        cards = {"upsert": [_note(ident) for ident in "abcd"]}
        _patch(
            home,
            space,
            items=cards,
            edges={
                "upsert": [
                    _edge("shown", "c", "d", kind="看得见"),
                    _edge("hidden", "a", "b", kind="看不见"),
                    _edge("half", "a", "c", kind="看不见"),
                ]
            },
        )
        whole = _export(home)
        _patch(home, space, items={"delete": ["a"]})
        assert _ids(_read(home, space)["edges"]) == ["half", "hidden", "shown"]
        assert home.get("/api/topic-spaces/edge-kinds").json()["kinds"] == ["看得见"]
        assert _ids(_tables(_export(home))[EDGES]) == ["shown"]
        # One shows and the limit is three: two more fit, and one that will not show takes no room.
        _patch(
            home,
            space,
            edges={"upsert": [_edge("m1", "b", "c"), _edge("off", "b", "gone")]},
        )
        refused = _patch(
            home,
            space,
            status=422,
            edges={"upsert": [_edge("m2", "b", "d"), _edge("m3", "d", "b")]},
        )
        assert "还能连 1 条" in refused["detail"]
        assert refused["rows"] == {"edges": [{"id": "m3", "message": refused["detail"]}]}

    with machines.on(LAPTOP) as laptop:
        _import(laptop, whole)
        _patch(laptop, space, items={"delete": ["a"]})
    with machines.on(HOME) as home:
        _patch(home, space, edges={"delete": ["shown", "m1"]})
        _patch(home, space, edges={"upsert": [_edge("n1", "b", "c"), _edge("n2", "b", "d")]})
        bundle = _export(home)
    with machines.on(LAPTOP) as laptop:
        # Three rows here and one of them shows: both that come still fit.
        assert _import(laptop, bundle)["warnings"] == []
        assert {"n1", "n2", "shown"} <= set(_ids(_read(laptop, space)["edges"]))
        _patch(laptop, space, edges={"delete": ["n2"]})
        _patch(laptop, space, edges={"upsert": [_edge("last", "d", "c")]})
        assert _import(laptop, bundle)["warnings"] == ["专题画布「海雾」已满，另有 1 条线没有导入"]


def test_a_card_of_the_same_id_on_another_canvas_does_not_make_a_line_show(
    client: TestClient,  # noqa: F811
) -> None:
    first, second = _small_canvas(client), _small_canvas(client)
    _patch(client, first, edges={"upsert": [_edge("own", "c1", "c3", kind="只在这块")]})
    for ident in ("c1", "c3"):
        _patch(client, first, items={"delete": [ident]})
        assert client.get("/api/topic-spaces/edge-kinds").json()["kinds"] == []
        _patch(client, first, items={"upsert": [_note(ident)]})
        assert client.get("/api/topic-spaces/edge-kinds").json()["kinds"] == ["只在这块"]
    assert len(_read(client, second)["items"]) == 3


def test_a_card_that_brings_its_lines_back_past_the_limit_is_not_refused(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(topic_spaces, "MAX_EDGES", 2)
    space = _small_canvas(client)
    _patch(client, space, items={"delete": ["c1"]})
    _patch(client, space, edges={"upsert": [_edge("new", "c3", "c2")]})
    back = _patch(client, space, items={"upsert": [_note("c1")]})
    assert len(back["edges"]) == 3
    # Rows already there can still be written; one more cannot.
    line = _by_id(back["edges"])["new"]
    _patch(client, space, edges={"upsert": [{**line, "label": "改"}]})
    refused = _patch(client, space, status=422, edges={"upsert": [_edge("more", "c1", "c3")]})
    assert "还能连 0 条" in refused["detail"]


def test_a_card_that_comes_in_a_bundle_finds_its_line_and_its_frame(
    machines: Machines,  # noqa: F811
) -> None:
    with machines.on(HOME) as home:
        space = _small_canvas(home)
        bundle = _export(home)
        _patch(home, space, items={"delete": ["c2"]}, frames={"delete": ["f1"]})
        assert _import(home, bundle)["warnings"] == []
        canvas = _read(home, space)
    assert _ids(canvas["edges"]) == ["e12", "e23"]
    assert _ids(canvas["items"]) == ["c1", "c2", "c3"]
    assert _by_id(canvas["items"])["c1"]["frame_id"] == _by_id(canvas["frames"])["f1"]["id"]


def test_a_frame_that_comes_back_has_its_card_on_both_machines(
    machines: Machines,  # noqa: F811
) -> None:
    """A card keeps the frame it says it is in where that frame is not: emptied on the way, with its
    time unchanged, no later bundle would ever put it right."""
    with machines.on(HOME) as home:
        space = _small_canvas(home)
        older = _export(home)
        _patch(home, space, frames={"delete": ["f1"]})
        newer = _export(home)
    for machine, bundles in ((HOME, [older]), (LAPTOP, [newer, older])):
        with machines.on(machine) as here:
            for bundle in bundles:
                assert _import(here, bundle)["warnings"] == []
                assert _by_id(_read(here, space)["items"])["c1"]["frame_id"] == "f1"
            assert _ids(_read(here, space)["frames"]) == ["f1"]


# --- Migration 11 -----------------------------------------------------------------------------


def _stop_at(monkeypatch: pytest.MonkeyPatch, version: int) -> None:
    kept = tuple(m for m in schema_migrations.MIGRATIONS if m[0] <= version)
    monkeypatch.setattr(schema_migrations, "MIGRATIONS", kept)
    monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", version)


def _fill(db: sqlite3.Connection) -> None:
    db.execute("INSERT INTO topic_spaces VALUES ('s', '海雾', NULL, '{}', 1, 2)")
    for ident in "abc":
        db.execute(
            "INSERT INTO topic_space_items (space_id, id, kind, x, y, created_at, updated_at)"
            " VALUES ('s', ?, 'free', 0, 0, 1, 2)",
            (ident,),
        )
    db.executemany(
        "INSERT INTO topic_space_edges VALUES ('s', ?, ?, ?, 'top', NULL, '因果', ?, ?, 3, 4.5)",
        [("e1", "a", "b", "字", '{"k":1}'), ("e2", "b", "c", "", "{}")],
    )
    db.commit()


def _everything(db: sqlite3.Connection) -> dict[str, list[tuple]]:
    tables = [
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if row[0] not in ("schema_migrations", "save_receipts")
    ]
    return {name: db.execute(f"SELECT * FROM {name} ORDER BY 1, 2").fetchall() for name in tables}


def _points_at(db: sqlite3.Connection) -> set[str]:
    return {row[2] for row in db.execute(f"PRAGMA foreign_key_list({EDGES})")}


class Stopped(Exception):
    """The program ended here."""


class Stopping(sqlite3.Connection):
    """Ends the program right after the statement that starts with `after`."""

    after: str | None = None

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:  # type: ignore[override]
        done = super().execute(sql, *args)
        if self.after and " ".join(sql.split()).startswith(self.after):
            raise Stopped(sql)
        return done


def _open(path: Path, isolation: str | None = "") -> Stopping:
    db = sqlite3.connect(path, factory=Stopping, isolation_level=isolation)
    db.execute("PRAGMA foreign_keys = ON")
    return db


@pytest.mark.parametrize("isolation", ["", None], ids=["as the program opens it", "autocommit"])
@pytest.mark.parametrize("since", [9, 10])
@pytest.mark.parametrize(
    "stopped",
    [
        None,
        "CREATE TABLE topic_space_edges_new",
        "INSERT INTO topic_space_edges_new",
        "DROP TABLE topic_space_edges",
    ],
)
def test_the_lines_come_through_however_often_it_is_stopped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    since: int,
    stopped: str | None,
    isolation: str | None,
) -> None:
    path = tmp_path / "library.sqlite3"
    with closing(_open(path)) as db:
        _stop_at(monkeypatch, since)
        run_schema_migrations(db)
        monkeypatch.undo()
        _fill(db)
        before = _everything(db)
        assert "topic_space_items" in _points_at(db)
    if stopped:
        for _ in range(2):
            with closing(_open(path, isolation)) as db:
                db.after = stopped
                with pytest.raises(Stopped):
                    run_schema_migrations(db)
            with closing(_open(path)) as db:
                assert db.execute(f"SELECT COUNT(*) FROM {EDGES}").fetchone() == (2,)
    with closing(_open(path, isolation)) as db:
        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        assert _everything(db) == before, "row for row, and no table left over"
        assert _points_at(db) == {"topic_spaces"}
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.execute("DELETE FROM topic_space_items WHERE id = 'b'")
        assert db.execute(f"SELECT COUNT(*) FROM {EDGES}").fetchone() == (2,)
        db.commit()
        kept = _everything(db)
        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        assert _everything(db) == kept, "running again changes nothing"


def test_a_table_left_by_an_earlier_try_does_not_stop_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_open(tmp_path / "library.sqlite3")) as db:
        _stop_at(monkeypatch, 10)
        run_schema_migrations(db)
        monkeypatch.undo()
        _fill(db)
        before = _everything(db)
        db.execute(f"CREATE TABLE {EDGES}_new (id TEXT)")
        db.execute(f"INSERT INTO {EDGES}_new VALUES ('half')")
        db.commit()
        assert run_schema_migrations(db) == schema_migrations.LATEST_SCHEMA_VERSION
        assert _everything(db) == before


def test_tables_made_ahead_of_an_import_are_as_the_library_has_them(client: TestClient) -> None:  # noqa: F811
    with closing(sqlite3.connect(":memory:")) as db:
        topic_spaces.create(db)
        assert _points_at(db) == {"topic_spaces"}
        ahead = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (EDGES,)).fetchone()
        db.row_factory = None
    with closing(main.connect()) as db:
        here = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (EDGES,)).fetchone()
        assert tuple(here) == ahead
        # And on a library that has them already nothing is made again.
        version = db.execute("PRAGMA schema_version").fetchone()[0]
        topic_spaces.create(db)
        assert db.execute("PRAGMA schema_version").fetchone()[0] == version
