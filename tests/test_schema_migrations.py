"""Isolated tests for formal SQLite schema versioning and idempotent migrations."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from xuntu.core.schema_migrations import LATEST_SCHEMA_VERSION, run_schema_migrations


def _index_names(db: sqlite3.Connection) -> set[str]:
    rows = db.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    return {str(row[0]) for row in rows}


def test_fresh_db_migrates_to_latest_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0

        version = run_schema_migrations(db)
        assert version == LATEST_SCHEMA_VERSION == 3
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3

        rows_first = db.execute(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [(r[0], r[1]) for r in rows_first] == [
            (1, "v1_baseline_ledger"),
            (2, "v2_indexes_and_compatibility"),
            (3, "v3_reading_positions"),
        ]
        assert all(isinstance(r[2], float) and r[2] > 0 for r in rows_first)

        # Second run must be a no-op with identical timestamps.
        second_version = run_schema_migrations(db)
        assert second_version == 3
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
        assert version == 3
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3

        applied = [
            int(row["version"])
            for row in db.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        ]
        assert applied == [1, 2, 3]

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
        assert run_schema_migrations(db) == 3
        ledger = db.execute("SELECT version, applied_at FROM schema_migrations").fetchall()
        assert ledger[:2] == [(1, 11.0), (2, 12.0)], "earlier migrations are not run again"
        assert [row[0] for row in ledger] == [1, 2, 3]
        assert db.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM reading_positions").fetchone()[0] == 0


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
