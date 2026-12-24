"""The workbench's tables, and a paper's row among its materials.

Every layer that stores a paper writes that row, so it sits at the bottom. What the other tables
hold is the business of `knowledge/workbench_store.py`.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from xuntu.core.paper_types import PaperRecord

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS materials (
    id TEXT PRIMARY KEY,
    media_kind TEXT NOT NULL CHECK(media_kind IN ('pdf', 'web')),
    active_snapshot_id TEXT,
    title TEXT NOT NULL,
    origin_url TEXT,
    visibility_policy TEXT NOT NULL DEFAULT 'default'
        CHECK(visibility_policy IN ('default', 'local_only')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS material_snapshots (
    id TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    metadata_json TEXT NOT NULL,
    supersedes_id TEXT,
    captured_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_material_snapshots_material
    ON material_snapshots(material_id, source_sha256);

CREATE TABLE IF NOT EXISTS highlights (
    id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES material_snapshots(id) ON DELETE CASCADE,
    mark_type TEXT NOT NULL,
    color TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    locator_json TEXT NOT NULL,
    sort_index TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (snapshot_id, id)
);

CREATE TABLE IF NOT EXISTS anchors (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES material_snapshots(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    anchor_kind TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    locator_json TEXT NOT NULL,
    pinned_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anchors_snapshot ON anchors(snapshot_id);

CREATE TABLE IF NOT EXISTS evidence_links (
    id TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    owner_type TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    field_key TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL CHECK(state IN ('draft', 'confirmed')),
    highlight_id TEXT,
    anchor_id TEXT REFERENCES anchors(id),
    locator_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_links_material
    ON evidence_links(material_id, owner_type, owner_id);

CREATE TABLE IF NOT EXISTS atomic_units (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    unit_kind TEXT NOT NULL,
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('reported', 'inferred', 'question')),
    review_state TEXT NOT NULL CHECK(review_state IN ('draft', 'confirmed', 'archived')),
    title TEXT NOT NULL DEFAULT '',
    body_json TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS claims (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    detail_markdown TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS argument_items (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    claim_id TEXT,
    parent_item_id TEXT,
    role TEXT NOT NULL,
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('reported', 'inferred', 'question')),
    review_state TEXT NOT NULL CHECK(review_state IN ('draft', 'confirmed')),
    summary TEXT NOT NULL,
    detail_body TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS comparisons (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    claim_id TEXT,
    sort_order INTEGER NOT NULL,
    dimension TEXT NOT NULL,
    baseline TEXT NOT NULL,
    proposal TEXT NOT NULL,
    conditions TEXT NOT NULL,
    judgement TEXT NOT NULL,
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('reported', 'inferred', 'question')),
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS relations (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    scope_kind TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    source_ref_json TEXT NOT NULL,
    target_ref_json TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    review_state TEXT NOT NULL CHECK(review_state IN ('draft', 'confirmed')),
    explanation TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, scope_id, id)
);

CREATE TABLE IF NOT EXISTS canvas_layouts (
    scope_key TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    viewport_json TEXT NOT NULL DEFAULT '{}',
    collapsed_ids_json TEXT NOT NULL DEFAULT '[]',
    node_positions_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS material_overviews (
    material_id TEXT PRIMARY KEY REFERENCES materials(id) ON DELETE CASCADE,
    snapshot_id TEXT NOT NULL REFERENCES material_snapshots(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    example INTEGER NOT NULL DEFAULT 0,
    framework_json TEXT NOT NULL,
    recall TEXT NOT NULL DEFAULT '',
    guide_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def snapshot_id_for(material_id: str, source_sha256: str) -> str:
    return f"snap:{material_id}:{source_sha256[:16]}"


def initialize(db: sqlite3.Connection) -> None:
    db.executescript(SCHEMA_SQL)
    cols = {str(row[1]) for row in db.execute("PRAGMA table_info(canvas_layouts)").fetchall()}
    if "updated_at" not in cols:
        db.execute("ALTER TABLE canvas_layouts ADD COLUMN updated_at REAL NOT NULL DEFAULT 0")


def ensure_material_from_paper(db: sqlite3.Connection, paper: PaperRecord) -> str:
    ident = paper["id"]
    digest = paper["sha256"]
    snap_id = snapshot_id_for(ident, digest)
    now = time.time()
    created = float(paper.get("created_at") or now)
    updated = float(paper.get("updated_at") or now)
    title = str(paper.get("title") or ident)
    media_kind = "web" if paper.get("media_kind") == "web" else "pdf"
    origin_url = paper.get("origin_url") or None
    byte_size = int(paper.get("bytes") or 0)
    metadata_json = _json_text(paper.get("pdf_info") or {})

    db.execute(
        """
        INSERT INTO materials (
            id, media_kind, active_snapshot_id, title, origin_url,
            visibility_policy, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'default', ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            active_snapshot_id = excluded.active_snapshot_id,
            title = excluded.title,
            origin_url = COALESCE(excluded.origin_url, materials.origin_url),
            updated_at = excluded.updated_at
        """,
        (ident, media_kind, snap_id, title, origin_url, created, updated),
    )
    db.execute(
        """
        INSERT INTO material_snapshots (
            id, material_id, source_sha256, byte_size, metadata_json, supersedes_id, captured_at
        ) VALUES (?, ?, ?, ?, ?, NULL, ?)
        ON CONFLICT(id) DO UPDATE SET
            byte_size = excluded.byte_size,
            metadata_json = excluded.metadata_json
        """,
        (snap_id, ident, digest, byte_size, metadata_json, created),
    )
    return snap_id
