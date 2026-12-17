"""Versioned SQLite schema migration ledger for Xuntu databases."""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable

LATEST_SCHEMA_VERSION: int = 3
MigrationFn = Callable[[sqlite3.Connection], None]

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_identifier(name: str) -> str:
    if not _IDENT_RE.fullmatch(name):
        raise ValueError(f"Invalid SQLite identifier: {name!r}")
    return name


def _read_user_version(db: sqlite3.Connection) -> int:
    row = db.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def _table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _table_columns(db: sqlite3.Connection, table_name: str) -> set[str]:
    ident = _validate_identifier(table_name)
    rows = db.execute(f'PRAGMA table_info("{ident}")').fetchall()
    return {str(row[1]) for row in rows}


def _has_columns(db: sqlite3.Connection, table_name: str, columns: tuple[str, ...]) -> bool:
    if not _table_exists(db, table_name):
        return False
    return set(columns).issubset(_table_columns(db, table_name))


def _ensure_index(
    db: sqlite3.Connection,
    index_name: str,
    table_name: str,
    required_columns: tuple[str, ...],
    index_expr: str | None = None,
) -> None:
    if not _has_columns(db, table_name, required_columns):
        return
    idx = _validate_identifier(index_name)
    tbl = _validate_identifier(table_name)
    expr = index_expr or ", ".join(_validate_identifier(col) for col in required_columns)
    db.execute(f'CREATE INDEX IF NOT EXISTS "{idx}" ON "{tbl}"({expr})')


def _migrate_v1(db: sqlite3.Connection) -> None:
    """Ensure baseline ledger state and organization lookup indexes."""
    if _has_columns(db, "organization_version", ("id", "version")):
        db.execute("INSERT OR IGNORE INTO organization_version (id, version) VALUES (1, 0)")

    _ensure_index(db, "idx_collections_parent", "collections", ("parent_id",))
    _ensure_index(db, "idx_collections_source", "collections", ("source", "source_id"))
    _ensure_index(db, "idx_local_memberships_collection", "local_memberships", ("collection_id",))
    _ensure_index(db, "idx_zotero_memberships_collection", "zotero_memberships", ("collection_id",))


def _migrate_v2(db: sqlite3.Connection) -> None:
    """Add idempotent performance/lookup indexes across optional domain tables."""
    _ensure_index(
        db,
        "idx_paper_zotero_sources_lookup",
        "paper_zotero_sources",
        ("source_id", "attachment_id"),
    )
    _ensure_index(db, "idx_claims_material_sort", "claims", ("material_id", "sort_order"))
    _ensure_index(db, "idx_argument_items_claim", "argument_items", ("material_id", "claim_id"))
    _ensure_index(
        db, "idx_atomic_units_material_state", "atomic_units", ("material_id", "review_state")
    )
    _ensure_index(db, "idx_canvas_layouts_material", "canvas_layouts", ("material_id",))
    _ensure_index(db, "idx_evidence_links_anchor", "evidence_links", ("anchor_id",))
    _ensure_index(
        db, "idx_agent_proposals_session_status", "agent_proposals", ("session_id", "status")
    )
    _ensure_index(db, "idx_rss_entries_saved_paper", "rss_entries", ("saved_paper_id",))
    _ensure_index(db, "idx_rss_entries_followup", "rss_entries", ("follow_up_at",))
    _ensure_index(
        db,
        "idx_rss_entries_starred_pub",
        "rss_entries",
        ("is_starred", "published_ts"),
        "is_starred, published_ts DESC",
    )


def _migrate_v3(db: sqlite3.Connection) -> None:
    """Keep where the reader left off in each PDF with the library, not only in one browser."""
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_positions (
            paper_id TEXT NOT NULL,
            source_sha256 TEXT NOT NULL,
            page_index INTEGER NOT NULL,
            fraction REAL NOT NULL,
            zoom REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (paper_id, source_sha256)
        )
        """
    )


MIGRATIONS: tuple[tuple[int, str, MigrationFn], ...] = (
    (1, "v1_baseline_ledger", _migrate_v1),
    (2, "v2_indexes_and_compatibility", _migrate_v2),
    (3, "v3_reading_positions", _migrate_v3),
)


def run_schema_migrations(db: sqlite3.Connection) -> int:
    """Run ordered, idempotent SQLite schema migrations up to LATEST_SCHEMA_VERSION."""
    current = _read_user_version(db)
    if current > LATEST_SCHEMA_VERSION:
        raise RuntimeError(
            f"当前数据库版本 ({current}) 高于应用支持版本 ({LATEST_SCHEMA_VERSION})，请升级 xuntu 后再打开"
        )

    def _apply() -> None:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at REAL NOT NULL
            )
            """
        )
        applied = {
            int(row[0]) for row in db.execute("SELECT version FROM schema_migrations").fetchall()
        }
        for version, name, migrate_fn in MIGRATIONS:
            if version > current or version not in applied:
                migrate_fn(db)
                db.execute(
                    "INSERT OR REPLACE INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, name, time.time()),
                )
        if current < LATEST_SCHEMA_VERSION:
            db.execute(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION}")

    if db.in_transaction:
        _apply()
    else:
        with db:
            _apply()
    return LATEST_SCHEMA_VERSION
