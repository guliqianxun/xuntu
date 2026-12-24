"""Versioned SQLite schema migration ledger for Xuntu databases."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable

from xuntu.core import reading_events, reading_time, save_receipts, xunzhi_memory

LATEST_SCHEMA_VERSION: int = 11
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


# Custom fields (issue #20). Groups and fields are keyed by a stable `key`, so backups, share packs
# and peer sync never translate ids. Kept here (not in library/) because core may not import it.
CUSTOM_FIELDS_DDL = (
    "CREATE TABLE IF NOT EXISTS custom_fields_version "
    "(id INTEGER PRIMARY KEY, version INTEGER NOT NULL)",
    "INSERT OR IGNORE INTO custom_fields_version (id, version) VALUES (1, 0)",
    """CREATE TABLE IF NOT EXISTS field_groups (
        key TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        position INTEGER NOT NULL DEFAULT 0, collapsed_default INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS field_definitions (
        key TEXT PRIMARY KEY, label TEXT NOT NULL, group_key TEXT,
        value_type TEXT NOT NULL
            CHECK (value_type IN ('single_select', 'multi_select', 'text', 'number')),
        allow_custom_values INTEGER NOT NULL DEFAULT 0, options_json TEXT NOT NULL DEFAULT '[]',
        display_mode TEXT NOT NULL DEFAULT 'detail_only'
            CHECK (display_mode IN ('hidden', 'detail_only', 'row_meta', 'row_badge')),
        sortable INTEGER NOT NULL DEFAULT 0, filterable INTEGER NOT NULL DEFAULT 1,
        rule_mode TEXT NOT NULL DEFAULT 'manual'
            CHECK (rule_mode IN ('manual', 'lookup_with_override')),
        source_field TEXT NOT NULL DEFAULT 'venue',
        is_system INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL DEFAULT 0,
        archived INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS paper_field_values (
        paper_id TEXT NOT NULL, field_key TEXT NOT NULL, value_json TEXT NOT NULL,
        updated_at REAL NOT NULL, PRIMARY KEY (paper_id, field_key))""",
    "CREATE INDEX IF NOT EXISTS idx_paper_field_values_field ON paper_field_values(field_key)",
    """CREATE TABLE IF NOT EXISTS venue_aliases (
        alias_norm TEXT PRIMARY KEY, canonical_venue TEXT NOT NULL, issn TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'pack', 'import')),
        updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS field_lookup_rules (
        field_key TEXT NOT NULL,
        match_kind TEXT NOT NULL CHECK (match_kind IN ('issn', 'venue_norm')),
        match_key_norm TEXT NOT NULL, raw_pattern TEXT NOT NULL, target_value_json TEXT NOT NULL,
        updated_at REAL NOT NULL, PRIMARY KEY (field_key, match_kind, match_key_norm))""",
)
TAGS_FIELD_KEY = "tags"
MAX_TAGS = 300  # what the tags field accepts, so tags that came in can always be saved again
MAX_TAG_CHARS = 200


def clean_tags(raw: object, *, limit: bool = True) -> list[str]:
    """Tags as strings, control characters dropped, stripped, non-empty, first spelling kept.

    `limit`: keep the first MAX_TAGS, each cut to MAX_TAG_CHARS. An edit passes False so that
    validation can refuse what is too long instead of cutting it silently.
    """
    items = [raw] if isinstance(raw, str) else raw if isinstance(raw, list | tuple) else []
    cleaned = (
        "".join(ch for ch in str(item) if ord(ch) >= 32 and ord(ch) != 127).strip()
        for item in items
        if item is not None
    )
    if limit:
        cleaned = (tag[:MAX_TAG_CHARS].strip() for tag in cleaned)
    tags = list(dict.fromkeys(tag for tag in cleaned if tag))
    return tags[:MAX_TAGS] if limit else tags


def merge_paper_tags(
    db: sqlite3.Connection, paper_id: str, raw: object, stamp: float | None = None
) -> None:
    """UNION `raw` into the paper's system tags row (an explicit-clear row counts as []).

    `stamp`: when the tags were last edited. The migration passes the paper's own `updated_at`,
    so two machines upgrading the same library write identical rows and sync sees no change.
    """
    row = db.execute(
        "SELECT value_json FROM paper_field_values WHERE paper_id = ? AND field_key = ?",
        (paper_id, TAGS_FIELD_KEY),
    ).fetchone()
    current = json.loads(row[0]) if row is not None else None
    current = current if isinstance(current, list) else []
    union = clean_tags([*current, *clean_tags(raw)])
    # Nothing new: an explicit clear (null), a reset marker or an equal list stays as it is,
    # stamp included, so saving a paper never rewrites its tags row.
    if (row is None and not union) or (row is not None and union == current):
        return
    db.execute(
        "INSERT INTO paper_field_values (paper_id, field_key, value_json, updated_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(paper_id, field_key) DO UPDATE SET "
        "value_json = excluded.value_json, updated_at = excluded.updated_at",
        (paper_id, TAGS_FIELD_KEY, json.dumps(union, ensure_ascii=False), stamp or time.time()),
    )


def migrate_payload_tags(db: sqlite3.Connection) -> int:
    """Move every `payload.tags` into the system tags field; idempotent, keeps `updated_at`."""
    if not (_table_exists(db, "papers") and _table_exists(db, "paper_field_values")):
        return 0
    touched = 0
    rows = db.execute("SELECT id, payload FROM papers WHERE instr(payload, '\"tags\"') > 0")
    for paper_id, raw in rows.fetchall():
        payload = json.loads(raw)
        if not isinstance(payload, dict) or "tags" not in payload:
            continue
        stamp = payload.get("updated_at")
        stamp = float(stamp) if isinstance(stamp, int | float) and stamp > 0 else None
        merge_paper_tags(db, str(paper_id), payload.pop("tags"), stamp)
        db.execute(
            "UPDATE papers SET payload = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), paper_id),
        )
        touched += 1
    return touched


def _migrate_v4(db: sqlite3.Connection) -> None:
    """User-defined fields and venue lookup rules; paper tags become the system `tags` field."""
    for statement in CUSTOM_FIELDS_DDL:  # not executescript: that would commit mid-migration
        db.execute(statement)
    now = time.time()
    db.execute(
        "INSERT OR IGNORE INTO field_definitions (key, label, group_key, value_type, "
        "allow_custom_values, display_mode, sortable, filterable, rule_mode, is_system, "
        "position, created_at, updated_at) "
        "VALUES (?, '标签', NULL, 'multi_select', 1, 'row_badge', 0, 1, 'manual', 1, 0, ?, ?)",
        (TAGS_FIELD_KEY, now, now),
    )
    migrate_payload_tags(db)


def _migrate_v5(db: sqlite3.Connection) -> None:
    """Record reading as it happens (寻之's cart), starting from what the library already shows; and
    寻之's small memory of what it has brought back."""
    db.execute(reading_events.CREATE_TABLE)
    db.execute(reading_events.CREATE_INDEX)
    reading_events.backfill(db)
    db.execute(xunzhi_memory.CREATE_TABLE)


def _migrate_v6(db: sqlite3.Connection) -> None:
    """Opening a document counts as reading it: the table takes `open` rows, and what was already
    opened, highlighted or graded before that is recorded at its own time."""
    reading_events.allow_open(db)
    reading_events.backfill_opened_and_marked(db)


def _migrate_v7(db: sqlite3.Connection) -> None:
    """How long each document was read, per local day, counted from now on (nothing is guessed
    for the days before)."""
    reading_time.create(db)


# Topic canvases across papers (#51): canvases, frames, cards and lines, one row each. Read and
# written by xuntu.knowledge.topic_spaces.
TOPIC_SPACES_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS topic_spaces (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        collection_id TEXT,
        attrs_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_topic_spaces_collection ON topic_spaces(collection_id)",
    """
    CREATE TABLE IF NOT EXISTS topic_space_frames (
        space_id TEXT NOT NULL REFERENCES topic_spaces(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        x REAL NOT NULL,
        y REAL NOT NULL,
        width REAL NOT NULL,
        height REAL NOT NULL,
        color TEXT,
        binding_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (space_id, id)
    )
    """,
    # No foreign key on frame_id: SET NULL on a composite key would empty space_id too.
    """
    CREATE TABLE IF NOT EXISTS topic_space_items (
        space_id TEXT NOT NULL REFERENCES topic_spaces(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        kind TEXT NOT NULL,
        ref_paper_id TEXT,
        ref_object_id TEXT,
        label TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        body_markdown TEXT NOT NULL DEFAULT '',
        x REAL NOT NULL,
        y REAL NOT NULL,
        width REAL,
        height REAL,
        color TEXT,
        frame_id TEXT,
        attrs_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (space_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_topic_space_items_paper ON topic_space_items(ref_paper_id)",
    """
    CREATE TABLE IF NOT EXISTS topic_space_edges (
        space_id TEXT NOT NULL REFERENCES topic_spaces(id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        from_item_id TEXT NOT NULL,
        to_item_id TEXT NOT NULL,
        from_side TEXT,
        to_side TEXT,
        kind TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        attrs_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (space_id, id),
        FOREIGN KEY (space_id, from_item_id)
            REFERENCES topic_space_items(space_id, id) ON DELETE CASCADE,
        FOREIGN KEY (space_id, to_item_id)
            REFERENCES topic_space_items(space_id, id) ON DELETE CASCADE
    )
    """,
)


def create_topic_spaces(db: sqlite3.Connection) -> None:
    """One statement at a time: it runs inside the migration's transaction."""
    for statement in TOPIC_SPACES_SCHEMA:
        db.execute(statement)


def _migrate_v8(db: sqlite3.Connection) -> None:
    create_topic_spaces(db)


def _migrate_v9(db: sqlite3.Connection) -> None:
    """A place can be a block of a flowing document (EPUB, web page, Markdown…), not only a PDF
    page. Places already kept are PDF pages."""
    _migrate_v3(db)  # a library whose ledger has 3 without the table gets it now
    columns = _table_columns(db, "reading_positions")
    if "locator_kind" not in columns:
        db.execute(
            "ALTER TABLE reading_positions ADD COLUMN locator_kind TEXT NOT NULL DEFAULT 'pdf_page'"
        )
    if "block_id" not in columns:
        db.execute("ALTER TABLE reading_positions ADD COLUMN block_id TEXT NOT NULL DEFAULT ''")


def _migrate_v10(db: sqlite3.Connection) -> None:
    """What became of the saves open pages numbered, so that a page can ask (#80)."""
    db.execute(save_receipts.CREATE_TABLE)


def loosen_canvas_lines(db: sqlite3.Connection) -> None:
    """A line may point at a card that is not there (#80): deleting a card no longer deletes its
    lines, so that a save changes only the rows it names. They do not show until it is back."""
    pointed = {row[2] for row in db.execute("PRAGMA foreign_key_list(topic_space_edges)")}
    if "topic_space_items" not in pointed:
        return  # done already
    # SQLite cannot drop a foreign key, so the table is made again: all of it or nothing, whether or
    # not a transaction has begun, and whatever a stop of an earlier try may have left.
    new = "topic_space_edges_new"  # only until the rename: no table of the library's own
    db.execute("SAVEPOINT loosen_canvas_lines")
    db.execute(f"DROP TABLE IF EXISTS {new}")
    db.execute(
        f"""
        CREATE TABLE {new} (
            space_id TEXT NOT NULL REFERENCES topic_spaces(id) ON DELETE CASCADE,
            id TEXT NOT NULL,
            from_item_id TEXT NOT NULL,
            to_item_id TEXT NOT NULL,
            from_side TEXT,
            to_side TEXT,
            kind TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            attrs_json TEXT NOT NULL DEFAULT '{{}}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (space_id, id)
        )
        """
    )
    columns = (
        "space_id, id, from_item_id, to_item_id, from_side, to_side, kind, label, attrs_json,"
        " created_at, updated_at"
    )
    db.execute(f"INSERT INTO {new} ({columns}) SELECT {columns} FROM topic_space_edges")
    db.execute("DROP TABLE topic_space_edges")
    db.execute(f"ALTER TABLE {new} RENAME TO topic_space_edges")
    db.execute("RELEASE loosen_canvas_lines")


def _migrate_v11(db: sqlite3.Connection) -> None:
    loosen_canvas_lines(db)


MIGRATIONS: tuple[tuple[int, str, MigrationFn], ...] = (
    (1, "v1_baseline_ledger", _migrate_v1),
    (2, "v2_indexes_and_compatibility", _migrate_v2),
    (3, "v3_reading_positions", _migrate_v3),
    (4, "v4_custom_fields", _migrate_v4),
    (5, "v5_reading_events", _migrate_v5),
    (6, "v6_reading_events_open", _migrate_v6),
    (7, "v7_reading_time", _migrate_v7),
    (8, "v8_topic_spaces", _migrate_v8),
    (9, "v9_reading_position_blocks", _migrate_v9),
    (10, "v10_save_receipts", _migrate_v10),
    (11, "v11_loose_canvas_lines", _migrate_v11),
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
            int(row[0]): str(row[1])
            for row in db.execute("SELECT version, name FROM schema_migrations").fetchall()
        }
        # A number already used by another migration (two branches both claiming it) would
        # otherwise be skipped as done, and its tables never made. Refuse before running any.
        for version, name, _ in MIGRATIONS:
            if version in applied and applied[version] != name:
                raise RuntimeError(
                    f"数据库迁移第 {version} 号在库里记的是「{applied[version]}」，"
                    f"而这个版本的代码里是「{name}」：两个版本用了同一个编号，"
                    "为避免缺表，已停止启动。请联系开发者处理后再打开。"
                )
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
