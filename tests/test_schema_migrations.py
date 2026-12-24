"""Isolated tests for formal SQLite schema versioning and idempotent migrations."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from xuntu.core import reading_events, schema_migrations
from xuntu.core.schema_migrations import LATEST_SCHEMA_VERSION, run_schema_migrations

#: Every migration there is, as the ledger names it: which ones ran is what the tests below say, not
#: how many there are.
ALL = [(version, name) for version, name, _ in schema_migrations.MIGRATIONS]
NUMBERS = [version for version, _ in ALL]


def _index_names(db: sqlite3.Connection) -> set[str]:
    rows = db.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    return {str(row[0]) for row in rows}


def test_fresh_db_migrates_to_latest_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0

        version = run_schema_migrations(db)
        assert version == LATEST_SCHEMA_VERSION
        assert db.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION

        rows_first = db.execute(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [(r[0], r[1]) for r in rows_first] == ALL
        # Numbers already in use keep their names (docs/architecture.md「兼容性契约」).
        assert ALL[:11] == [
            (1, "v1_baseline_ledger"),
            (2, "v2_indexes_and_compatibility"),
            (3, "v3_reading_positions"),
            (4, "v4_custom_fields"),
            (5, "v5_reading_events"),
            (6, "v6_reading_events_open"),
            (7, "v7_reading_time"),
            (8, "v8_topic_spaces"),
            (9, "v9_reading_position_blocks"),
            (10, "v10_save_receipts"),
            (11, "v11_loose_canvas_lines"),
        ]
        assert all(isinstance(r[2], float) and r[2] > 0 for r in rows_first)

        # Second run must be a no-op with identical timestamps.
        second_version = run_schema_migrations(db)
        assert second_version == LATEST_SCHEMA_VERSION
        rows_second = db.execute(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert rows_second == rows_first


def test_legacy_unversioned_db_upgrades_cleanly_to_latest(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(
            """
            CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE organization_version (id INTEGER PRIMARY KEY, version INTEGER);
            CREATE TABLE collections (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT,
                source TEXT NOT NULL, source_id TEXT
            );
            CREATE TABLE local_memberships (
                paper_id TEXT NOT NULL, collection_id TEXT NOT NULL,
                PRIMARY KEY (paper_id, collection_id)
            );
            CREATE TABLE zotero_memberships (
                source_id TEXT NOT NULL, attachment_id TEXT NOT NULL, collection_id TEXT NOT NULL,
                PRIMARY KEY (source_id, attachment_id, collection_id)
            );
            CREATE TABLE paper_zotero_sources (
                paper_id TEXT NOT NULL, source_id TEXT NOT NULL, attachment_id TEXT NOT NULL,
                PRIMARY KEY (paper_id, source_id, attachment_id)
            );
            CREATE TABLE materials (id TEXT PRIMARY KEY, media_kind TEXT NOT NULL, title TEXT NOT NULL);
            CREATE TABLE claims (
                id TEXT NOT NULL, material_id TEXT NOT NULL, sort_order INTEGER NOT NULL,
                PRIMARY KEY (material_id, id)
            );
            CREATE TABLE argument_items (
                id TEXT NOT NULL, material_id TEXT NOT NULL, claim_id TEXT,
                PRIMARY KEY (material_id, id)
            );
            CREATE TABLE atomic_units (
                id TEXT NOT NULL, material_id TEXT NOT NULL, review_state TEXT NOT NULL,
                PRIMARY KEY (material_id, id)
            );
            CREATE TABLE canvas_layouts (scope_key TEXT PRIMARY KEY, material_id TEXT NOT NULL);
            CREATE TABLE evidence_links (id TEXT PRIMARY KEY, anchor_id TEXT);
            CREATE TABLE agent_sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL);
            CREATE TABLE agent_proposals (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE rss_feeds (id TEXT PRIMARY KEY, title TEXT NOT NULL);
            CREATE TABLE rss_entries (
                id TEXT PRIMARY KEY, feed_id TEXT NOT NULL, is_starred INTEGER NOT NULL DEFAULT 0,
                published_ts REAL NOT NULL DEFAULT 0, saved_paper_id TEXT, follow_up_at REAL
            );
            INSERT INTO papers VALUES ('p1', '{"id": "p1", "title": "Legacy Paper"}');
            INSERT INTO collections VALUES ('c1', 'Legacy Col', NULL, 'local', NULL);
            INSERT INTO local_memberships VALUES ('p1', 'c1');
            """
        )
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0

        version = run_schema_migrations(db)
        assert version == LATEST_SCHEMA_VERSION
        assert db.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION

        applied = [
            int(row["version"])
            for row in db.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        ]
        assert applied == NUMBERS

        # Existing rows and organization ledger remain intact.
        assert (
            db.execute("SELECT version FROM organization_version WHERE id = 1").fetchone()[0] == 0
        )
        assert db.execute("SELECT payload FROM papers WHERE id = 'p1'").fetchone()[0] == (
            '{"id": "p1", "title": "Legacy Paper"}'
        )

        indexes = _index_names(db)
        expected_indexes = {
            "idx_collections_parent",
            "idx_collections_source",
            "idx_local_memberships_collection",
            "idx_zotero_memberships_collection",
            "idx_paper_zotero_sources_lookup",
            "idx_claims_material_sort",
            "idx_argument_items_claim",
            "idx_atomic_units_material_state",
            "idx_canvas_layouts_material",
            "idx_evidence_links_anchor",
            "idx_agent_proposals_session_status",
            "idx_rss_entries_saved_paper",
            "idx_rss_entries_followup",
            "idx_rss_entries_starred_pub",
        }
        assert expected_indexes.issubset(indexes)


def test_library_already_at_v2_gains_reading_positions_and_keeps_its_rows(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "v2.sqlite3")) as db:
        db.executescript(
            """
            CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            INSERT INTO papers VALUES ('p1', '{"id": "p1"}');
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL
            );
            INSERT INTO schema_migrations VALUES
                (1, 'v1_baseline_ledger', 11.0), (2, 'v2_indexes_and_compatibility', 12.0);
            PRAGMA user_version = 2;
            """
        )
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, applied_at FROM schema_migrations").fetchall()
        assert ledger[:2] == [(1, 11.0), (2, 12.0)], "earlier migrations are not run again"
        assert [row[0] for row in ledger] == NUMBERS
        assert db.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM reading_positions").fetchone()[0] == 0


def test_v3_library_gains_reading_events_with_what_it_already_shows(tmp_path: Path) -> None:
    """Locked sources, 综合判断 and the reader's own notes are recorded at their own times, once;
    highlights, examples, 寻之 drafts and Zotero notes are not."""
    guide = {
        "example": False,
        "inbox": [
            {"id": "own", "title": "mine", "body": "", "createdAt": 1_700_000_000_000},
            {"id": "note-legacy", "title": "", "body": "carried", "createdAt": 1_600_000_000},
            {"id": "ai-inbox-1", "title": "draft", "body": "", "createdAt": 1_700_000_000},
            {"id": "zotero_note_K", "title": "imported", "body": "", "createdAt": 1_700_000_000},
            {"id": "blank", "title": " ", "body": "", "createdAt": 1_700_000_000},
        ],
    }
    example = {"example": True, "inbox": [{"id": "x", "title": "demo", "createdAt": 1.0}]}
    with closing(sqlite3.connect(tmp_path / "v3.sqlite3")) as db:
        db.executescript(
            """
            CREATE TABLE material_snapshots (id TEXT PRIMARY KEY, material_id TEXT NOT NULL);
            CREATE TABLE anchors (id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL, pinned_at REAL);
            CREATE TABLE highlights (id TEXT, snapshot_id TEXT, updated_at REAL);
            CREATE TABLE material_overviews (
                material_id TEXT PRIMARY KEY, example INTEGER NOT NULL DEFAULT 0,
                recall TEXT NOT NULL DEFAULT '', guide_json TEXT NOT NULL, updated_at REAL NOT NULL
            );
            INSERT INTO material_snapshots VALUES ('s1', 'p1');
            INSERT INTO anchors VALUES ('a1', 's1', 100.0), ('a2', 's1', 200.0);
            INSERT INTO highlights VALUES ('h1', 's1', 50.0);
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL
            );
            INSERT INTO schema_migrations VALUES
                (1, 'v1_baseline_ledger', 11.0), (2, 'v2_indexes_and_compatibility', 12.0),
                (3, 'v3_reading_positions', 13.0);
            PRAGMA user_version = 3;
            """
        )
        db.execute(
            "INSERT INTO material_overviews VALUES ('p1', 0, ' 贡献与边界 ', ?, 300.0)",
            (json.dumps(guide),),
        )
        db.execute(
            "INSERT INTO material_overviews VALUES ('p2', 1, '示例', ?, 400.0)",
            (json.dumps(example),),
        )
        db.commit()
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        # From 3, the later migrations run in order: custom fields, reading events, opening. This
        # older highlights table lacks columns version 6 reads: that part is skipped, not fatal.
        assert [row[0] for row in db.execute("SELECT version FROM schema_migrations")] == NUMBERS
        assert CUSTOM_FIELD_TABLES <= _tables(db)
        rows = db.execute(
            "SELECT kind, paper_id, object_id, created_at FROM reading_events ORDER BY created_at"
        ).fetchall()
        assert rows == [
            ("anchor", "p1", "a1", 100.0),
            ("anchor", "p1", "a2", 200.0),
            ("synthesis", "p1", "p1", 300.0),
            ("note", "p1", "note-legacy", 1_600_000_000.0),
            ("note", "p1", "own", 1_700_000_000.0),
        ]
        # Run again, as on a library whose ledger lost the row: nothing is recorded twice.
        db.execute("DELETE FROM schema_migrations WHERE version = 5")
        db.commit()
        run_schema_migrations(db)
        assert db.execute("SELECT COUNT(*) FROM reading_events").fetchone()[0] == 5


def test_a_number_taken_by_another_migration_stops_before_running_anything(
    tmp_path: Path,
) -> None:
    """Two branches both claiming 5: refuse to start, rather than skip ours as done."""
    with closing(sqlite3.connect(tmp_path / "clash.sqlite3")) as db:
        db.executescript(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL
            );
            INSERT INTO schema_migrations VALUES
                (1, 'v1_baseline_ledger', 11.0), (2, 'v2_indexes_and_compatibility', 12.0),
                (3, 'v3_reading_positions', 13.0), (5, 'v5_custom_fields', 15.0);
            PRAGMA user_version = 5;
            """
        )
        with pytest.raises(RuntimeError, match="第 5 号.*v5_custom_fields.*v5_reading_events"):
            run_schema_migrations(db)
        tables = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert tables == {"schema_migrations"}, "nothing was run"
        assert db.execute("SELECT version, name FROM schema_migrations").fetchall()[-1] == (
            5,
            "v5_custom_fields",
        )


CUSTOM_FIELD_TABLES = {
    "custom_fields_version",
    "field_groups",
    "field_definitions",
    "paper_field_values",
    "venue_aliases",
    "field_lookup_rules",
}


def _tables(db: sqlite3.Connection) -> set[str]:
    return {
        str(row[0]) for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def test_custom_fields_merged_after_reading_events_was_applied_still_run_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A library that took 5 (reading events) before 4 (custom fields) existed in its code: 4 runs,
    5 does not run again, the library stays at 5, and the name check still holds for both."""
    without_four = tuple(m for m in schema_migrations.MIGRATIONS if m[0] != 4)
    with closing(sqlite3.connect(tmp_path / "gap.sqlite3")) as db:
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", without_four)
        run_schema_migrations(db)
        before = dict(db.execute("SELECT version, applied_at FROM schema_migrations").fetchall())
        assert sorted(before) == [version for version in NUMBERS if version != 4]
        assert not CUSTOM_FIELD_TABLES & _tables(db)

        monkeypatch.undo()  # the real migrations, 4 included
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        after = dict(db.execute("SELECT version, applied_at FROM schema_migrations").fetchall())
        assert sorted(after) == NUMBERS
        assert after[5] == before[5], "5 was not run again"
        assert CUSTOM_FIELD_TABLES <= _tables(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert dict(db.execute("SELECT version, applied_at FROM schema_migrations")) == after

        # The ledger now names 4; code calling 4 something else is refused, as any clash is.
        renamed = tuple(
            (4, "v4_something_else", fn) if version == 4 else (version, name, fn)
            for version, name, fn in schema_migrations.MIGRATIONS
        )
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", renamed)
        with pytest.raises(RuntimeError, match="第 4 号.*v4_custom_fields.*v4_something_else"):
            run_schema_migrations(db)


def test_a_library_at_4_runs_5_to_7_and_keeps_its_custom_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main's 4 first, then this branch's 5, 6 and 7."""
    only_to_four = tuple(m for m in schema_migrations.MIGRATIONS if m[0] <= 4)
    with closing(sqlite3.connect(tmp_path / "v4.sqlite3")) as db:
        db.executescript(
            """
            CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            INSERT INTO papers VALUES ('p1', '{"id": "p1", "tags": ["fog"], "updated_at": 5.0}');
            """
        )
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", only_to_four)
        monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", 4)
        assert run_schema_migrations(db) == 4
        db.execute(
            "INSERT INTO field_groups (key, name, position, created_at, updated_at)"
            " VALUES ('g', '分区', 1, 2.0, 2.0)"
        )
        db.commit()
        kept = {
            table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in sorted(CUSTOM_FIELD_TABLES | {"papers"})
        }
        four = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()

        monkeypatch.undo()
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        assert ledger[:4] == four, "1 to 4 are not run again"
        assert [row[:2] for row in ledger[4:]] == ALL[4:]
        assert {"reading_events", "xunzhi_memory"} <= _tables(db)
        for table, rows in kept.items():
            assert db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() == rows, table
        assert db.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION


def test_matching_names_run_as_before(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "same.sqlite3")) as db:
        run_schema_migrations(db)
        before = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert (
            db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
            == before
        )


def test_fresh_db_without_papers_gets_the_custom_field_tables(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "bare.sqlite3")) as db:
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        tables = {
            str(row[0]) for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "custom_fields_version",
            "field_groups",
            "field_definitions",
            "paper_field_values",
            "venue_aliases",
            "field_lookup_rules",
        } <= tables
        assert "papers" not in tables
        assert db.execute("SELECT version FROM custom_fields_version").fetchall() == [(0,)]
        assert db.execute(
            "SELECT key, label, value_type, is_system, display_mode FROM field_definitions"
        ).fetchall() == [("tags", "标签", "multi_select", 1, "row_badge")]
        assert "idx_paper_field_values_field" in _index_names(db)


def test_library_at_v3_moves_payload_tags_into_field_values(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "v3.sqlite3")) as db:
        db.executescript(
            """
            CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            INSERT INTO papers VALUES ('p1', '{"id": "p1", "tags": ["a", " a", "b"]}');
            INSERT INTO papers VALUES ('p2', '{"id": "p2"}');
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL
            );
            INSERT INTO schema_migrations VALUES (1, 'v1_baseline_ledger', 11.0),
                (2, 'v2_indexes_and_compatibility', 12.0), (3, 'v3_reading_positions', 13.0);
            PRAGMA user_version = 3;
            """
        )
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, applied_at FROM schema_migrations").fetchall()
        assert ledger[:3] == [(1, 11.0), (2, 12.0), (3, 13.0)]
        assert db.execute(
            "SELECT paper_id, field_key, value_json FROM paper_field_values"
        ).fetchall() == [("p1", "tags", '["a", "b"]')]
        assert (
            db.execute("SELECT payload FROM papers WHERE id = 'p1'").fetchone()[0] == '{"id": "p1"}'
        )
        assert (
            db.execute("SELECT payload FROM papers WHERE id = 'p2'").fetchone()[0] == '{"id": "p2"}'
        )


def test_migrated_tags_fit_the_limits_of_the_tags_field(tmp_path: Path) -> None:
    """At most 300 tags of 1–200 characters, so a migrated list can be saved again as it is."""
    tags = [f"t{i}" for i in range(350)]
    tags[0] = "x" * 250
    with closing(sqlite3.connect(tmp_path / "v3.sqlite3")) as db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("INSERT INTO papers VALUES ('p1', ?)", (json.dumps({"id": "p1", "tags": tags}),))
        db.execute("PRAGMA user_version = 3")
        db.commit()
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        stored = json.loads(db.execute("SELECT value_json FROM paper_field_values").fetchone()[0])
        assert stored == ["x" * 200, *tags[1:300]]


def test_future_schema_version_rejected_with_runtime_error(tmp_path: Path) -> None:
    db_path = tmp_path / "future.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA user_version = 999")
        with pytest.raises(RuntimeError, match="高于应用支持版本"):
            run_schema_migrations(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 999
        has_ledger = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        assert has_ledger is None


# --- Version 6: opening a document is reading ----------------------------------------------

V5_READING_EVENTS = """
CREATE TABLE reading_events (
    kind TEXT NOT NULL CHECK(
        kind IN ('highlight', 'note', 'anchor', 'synthesis', 'grade', 'gloss')
    ),
    paper_id TEXT NOT NULL,
    object_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (kind, paper_id, object_id)
)
"""
DAY = 1_765_000_000.0  # early December 2025


def _library_at_5(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """A library as version 5 left it, reading_events with its older CHECK, and what it holds."""
    up_to_five = tuple(m for m in schema_migrations.MIGRATIONS if m[0] <= 5)
    monkeypatch.setattr(schema_migrations, "MIGRATIONS", up_to_five)
    monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", 5)
    assert run_schema_migrations(db) == 5
    monkeypatch.undo()
    db.execute("DROP TABLE reading_events")
    db.execute(V5_READING_EVENTS)
    db.execute("INSERT INTO reading_events VALUES ('note', 'p1', 'n1', ?)", (DAY - 50,))
    db.commit()
    return db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()


def _seed(db: sqlite3.Connection) -> None:
    """Papers, highlights of every origin and grades, as the app's tables hold them."""
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE material_snapshots (id TEXT PRIMARY KEY, material_id TEXT NOT NULL);
        CREATE TABLE highlights (
            id TEXT NOT NULL, snapshot_id TEXT NOT NULL, mark_type TEXT NOT NULL,
            color TEXT NOT NULL, comment TEXT NOT NULL DEFAULT '', locator_json TEXT NOT NULL,
            updated_at REAL NOT NULL, PRIMARY KEY (snapshot_id, id)
        );
        CREATE TABLE paper_verdicts (
            paper_id TEXT PRIMARY KEY, verdict TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL
        );
        INSERT INTO material_snapshots VALUES ('s1', 'p1'), ('s2', 'p2'), ('sx', 'gone');
        """
    )
    papers = {
        "p1": {"id": "p1", "last_opened_at": DAY},
        "p2": {"id": "p2", "last_opened_at": (DAY + 86400) * 1000},  # an older writer's ms
        "p3": {"id": "p3"},  # never opened
    }
    for pid, payload in papers.items():
        db.execute("INSERT INTO papers VALUES (?, ?)", (pid, json.dumps(payload)))
    own = json.dumps({"position": {"pageIndex": 0}})
    mine = json.dumps({"entity": {"annotator_id": "local"}})
    model = json.dumps({"entity": {"annotator_id": "model-1"}})
    db.executemany(
        "INSERT INTO highlights VALUES (?, ?, 'highlight', ?, '', ?, ?)",
        [
            ("h-own", "s1", "#ffd400", own, DAY + 10),
            ("h-mine", "s2", "#ffd400", mine, DAY + 20),
            ("zotero-K1", "s1", "#ffd400", own, DAY + 30),  # imported from Zotero
            ("h-model", "s1", "#ffd400", model, DAY + 40),  # a model's
            ("h-purple", "s1", "#A28AE5", own, DAY + 50),  # maybe a 留 from before marks
            ("h-kept", "s1", "#ffd400", own, DAY + 60),  # marked 留 below
            ("h-gone", "sx", "#ffd400", own, DAY + 70),  # its document was deleted
        ],
    )
    db.execute("INSERT INTO reading_events VALUES ('gloss', 'p1', 'h-kept', ?)", (DAY + 60,))
    db.executemany(
        "INSERT INTO paper_verdicts VALUES (?, 'good', '', ?)", [("p2", DAY + 99), ("gone", DAY)]
    )
    db.commit()


def test_a_library_at_5_runs_6_and_7_and_makes_room_for_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way the instance in use goes: 1 to 5 are not run again; the table keeps its rows and
    takes `open` from now on."""
    with closing(sqlite3.connect(tmp_path / "v5.sqlite3")) as db:
        five = _library_at_5(db, monkeypatch)
        _seed(db)
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        assert ledger[:5] == five
        assert [row[:2] for row in ledger[5:]] == ALL[5:]
        assert db.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
        assert ("note", "p1", "n1", DAY - 50) in db.execute("SELECT * FROM reading_events")
        db.execute("INSERT INTO reading_events VALUES ('open', 'p3', '2026-12-19', 1.0)")
        assert "idx_reading_events_created" in _index_names(db)


def test_version_6_records_what_was_opened_highlighted_and_graded_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each at its own time; the reader's own highlights only (not Zotero's, a model's, a purple
    maybe-留, a kept 留 or a deleted document's); grades of documents still there."""
    with closing(sqlite3.connect(tmp_path / "v5.sqlite3")) as db:
        _library_at_5(db, monkeypatch)
        _seed(db)
        run_schema_migrations(db)
        added = db.execute(
            "SELECT kind, paper_id, object_id, created_at FROM reading_events"
            " WHERE kind IN ('open', 'highlight', 'grade') ORDER BY kind, object_id"
        ).fetchall()
        assert added == [
            ("grade", "p2", "p2", DAY + 99),
            ("highlight", "p2", "h-mine", DAY + 20),
            ("highlight", "p1", "h-own", DAY + 10),
            ("open", "p1", reading_events.local_date(DAY), DAY),
            ("open", "p2", reading_events.local_date(DAY + 86400), DAY + 86400),
        ]
        everything = db.execute("SELECT * FROM reading_events ORDER BY 1, 2, 3").fetchall()
        assert reading_events.backfill_opened_and_marked(db) == {
            "open": 0,
            "highlight": 0,
            "grade": 0,
        }
        db.execute("DELETE FROM schema_migrations WHERE version = 6")
        db.commit()
        run_schema_migrations(db)
        assert db.execute("SELECT * FROM reading_events ORDER BY 1, 2, 3").fetchall() == everything


def test_version_6_never_keeps_the_library_from_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old library's rows are not always what today's code writes: empty, malformed or future
    times, payloads that are not objects, tables of an older shape. Such rows are skipped; and
    if the backfill fails anyway it is undone, alone, and the library still opens at 6."""
    with closing(sqlite3.connect(tmp_path / "odd.sqlite3")) as db:
        _library_at_5(db, monkeypatch)
        db.executescript(
            """
            CREATE TABLE papers (id TEXT, payload TEXT);
            CREATE TABLE material_snapshots (id TEXT, material_id TEXT);
            CREATE TABLE highlights (id TEXT, snapshot_id TEXT, color TEXT, locator_json TEXT,
                                     updated_at REAL);
            CREATE TABLE paper_verdicts (paper_id TEXT, updated_at REAL);
            INSERT INTO material_snapshots VALUES ('s1', 'p1');
            """
        )
        db.executemany(
            "INSERT INTO papers VALUES (?, ?)",
            [
                ("p1", json.dumps({"last_opened_at": None})),
                ("p2", json.dumps({"last_opened_at": "yesterday"})),
                ("p3", json.dumps({"last_opened_at": 9e12})),  # far in the future
                ("p4", json.dumps({"last_opened_at": float("nan")})),
                ("p5", json.dumps(["not", "an", "object"])),
                ("p6", "{not json"),
                ("p7", None),
                (None, json.dumps({"last_opened_at": DAY})),
                ("p8", json.dumps({"last_opened_at": True})),
            ],
        )
        db.executemany(
            "INSERT INTO highlights VALUES (?, 's1', ?, ?, ?)",
            [
                ("h1", "#ffd400", "{}", None),
                ("h2", "#ffd400", "{}", "noon"),
                ("h3", None, None, DAY),
                ("h4", "#ffd400", "[1]", DAY),
                ("h5", "#ffd400", "{broken", DAY),
                (None, "#ffd400", "{}", DAY),
            ],
        )
        db.executemany(
            "INSERT INTO paper_verdicts VALUES (?, ?)", [("p1", None), (None, DAY), ("p1", "x")]
        )
        db.commit()
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert db.execute(
            "SELECT kind, paper_id, object_id FROM reading_events ORDER BY 1"
        ).fetchall() == [("note", "p1", "n1")], "nothing trustworthy to record"

    # A table of an older shape: the parts that cannot read it are skipped, the rest recorded.
    with closing(sqlite3.connect(tmp_path / "shape.sqlite3")) as db:
        _library_at_5(db, monkeypatch)
        db.executescript(
            """
            CREATE TABLE papers (id TEXT, payload TEXT);
            CREATE TABLE highlights (id TEXT, updated_at REAL);
            CREATE TABLE paper_verdicts (paper_id TEXT);
            """
        )
        db.execute("INSERT INTO papers VALUES ('p1', ?)", (json.dumps({"last_opened_at": DAY}),))
        db.commit()
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        kinds = [row[0] for row in db.execute("SELECT kind FROM reading_events ORDER BY 1")]
        assert kinds == ["note", "open"]

    # Anything else going wrong: the backfill is undone, the upgrade itself still completes.
    with closing(sqlite3.connect(tmp_path / "fails.sqlite3")) as db:
        _library_at_5(db, monkeypatch)
        _seed(db)
        calls = []

        def flaky(*args: object, **kwargs: object) -> int:
            calls.append(args)
            if len(calls) > 1:
                raise RuntimeError("something unforeseen")
            return real_record(*args, **kwargs)  # type: ignore[arg-type]

        real_record = reading_events.record
        monkeypatch.setattr(reading_events, "record", flaky)
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        monkeypatch.undo()
        assert len(calls) == 2, "one row was written before the failure"
        assert [row[0] for row in db.execute("SELECT kind FROM reading_events ORDER BY 1")] == [
            "gloss",
            "note",
        ], "and it was undone with the rest of the backfill"
        assert (
            db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            == LATEST_SCHEMA_VERSION
        )
        db.execute("INSERT INTO reading_events VALUES ('open', 'p1', '2026-12-19', 1.0)")


def test_version_5_never_keeps_the_library_from_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-edited backup can bring a guide whose `inbox` is not a list, or times that are not
    numbers: those rows are skipped and the good ones recorded. Anything else going wrong undoes
    the backfill alone; the upgrade still completes."""
    schema = """
        CREATE TABLE material_snapshots (id TEXT PRIMARY KEY, material_id TEXT NOT NULL);
        CREATE TABLE anchors (id TEXT PRIMARY KEY, snapshot_id TEXT, pinned_at REAL);
        CREATE TABLE material_overviews (
            material_id TEXT PRIMARY KEY, example INTEGER, recall TEXT, guide_json TEXT,
            updated_at REAL
        );
        INSERT INTO material_snapshots VALUES ('s1', 'p1');
        INSERT INTO anchors VALUES ('a-ok', 's1', 100.0), ('a-null', 's1', NULL);
        PRAGMA user_version = 3;
    """
    good = {"inbox": [{"id": "n1", "title": "mine", "createdAt": 200.0}]}
    rows = [
        ("p1", "", json.dumps(good), 300.0),
        ("p2", "判断", json.dumps({"inbox": 3}), 300.0),  # inbox is not a list
        ("p3", "判断", json.dumps({"inbox": [{"id": "x", "title": "t"}]}), None),  # no time
        ("p4", "判断", json.dumps({"inbox": "notes"}), "noon"),
        ("p5", "判断", None, 300.0),  # no guide at all
    ]

    def library(name: str) -> sqlite3.Connection:
        db = sqlite3.connect(tmp_path / name)
        db.executescript(schema)
        db.executemany("INSERT INTO material_overviews VALUES (?, 0, ?, ?, ?)", rows)
        db.commit()
        return db

    with closing(library("odd.sqlite3")) as db:
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert db.execute(
            "SELECT kind, paper_id, object_id FROM reading_events ORDER BY kind"
        ).fetchall() == [("anchor", "p1", "a-ok"), ("note", "p1", "n1")]

    with closing(library("fails.sqlite3")) as db:
        calls = []
        real_record = reading_events.record

        def flaky(*args: object, **kwargs: object) -> int:
            calls.append(args)
            if len(calls) == 2:
                raise RuntimeError("something unforeseen")
            return real_record(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(reading_events, "record", flaky)
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        monkeypatch.undo()
        assert db.execute("SELECT COUNT(*) FROM reading_events").fetchone()[0] == 0, (
            "the anchor written before the failure was undone with the rest"
        )
        assert [row[0] for row in db.execute("SELECT version FROM schema_migrations")] == NUMBERS


# --- Version 7: reading time ----------------------------------------------------------------


def test_a_library_at_6_runs_only_7_and_keeps_what_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(sqlite3.connect(tmp_path / "v6.sqlite3")) as db:
        up_to_six = tuple(m for m in schema_migrations.MIGRATIONS if m[0] <= 6)
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", up_to_six)
        monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", 6)
        assert run_schema_migrations(db) == 6
        monkeypatch.undo()
        db.execute("INSERT INTO reading_events VALUES ('open', 'p1', '2026-12-18', ?)", (DAY,))
        db.commit()
        six = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        events = db.execute("SELECT * FROM reading_events").fetchall()

        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        assert ledger[:6] == six, "1 to 6 are not run again"
        assert [row[:2] for row in ledger[6:]] == ALL[6:]
        assert db.execute("SELECT * FROM reading_events").fetchall() == events
        assert db.execute("SELECT COUNT(*) FROM reading_time").fetchone()[0] == 0, "no guesses"
        origin, started = db.execute(
            "SELECT origin, started_at FROM reading_time_origin"
        ).fetchone()
        assert len(origin) == 32 and started > DAY
        assert db.execute("SELECT COUNT(*) FROM reading_time_origin").fetchone()[0] == 1
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert db.execute("SELECT origin FROM reading_time_origin").fetchall() == [(origin,)]


# --- Version 9: places in flowing documents -------------------------------------------------


def test_a_library_at_8_runs_only_9_and_its_places_stay_pdf_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(sqlite3.connect(tmp_path / "v8.sqlite3")) as db:
        up_to_eight = tuple(m for m in schema_migrations.MIGRATIONS if m[0] <= 8)
        monkeypatch.setattr(schema_migrations, "MIGRATIONS", up_to_eight)
        monkeypatch.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", 8)
        assert run_schema_migrations(db) == 8
        monkeypatch.undo()
        db.execute(
            "INSERT INTO reading_positions VALUES ('p1', ?, 3, 0.25, 1.25, 100.0)", ("a" * 64,)
        )
        db.commit()
        eight = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()

        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        ledger = db.execute("SELECT version, name, applied_at FROM schema_migrations").fetchall()
        assert ledger[:8] == eight, "1 to 8 are not run again"
        assert [row[:2] for row in ledger[8:]] == ALL[8:]
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute("SELECT * FROM reading_positions")]
        assert rows == [
            {
                "paper_id": "p1",
                "source_sha256": "a" * 64,
                "page_index": 3,
                "fraction": 0.25,
                "zoom": 1.25,
                "updated_at": 100.0,
                "locator_kind": "pdf_page",
                "block_id": "",
            }
        ]
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION, "running again changes nothing"
        assert [dict(row) for row in db.execute("SELECT * FROM reading_positions")] == rows
