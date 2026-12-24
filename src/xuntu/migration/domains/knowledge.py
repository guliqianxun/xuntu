"""The workbench: materials and their snapshots, highlights, pinned anchors, reading guides and
what they are made of (claims, arguments, comparisons, relations, evidence), canvas layouts; and
the comparison matrices the reader built across papers (#39).

Merged in foreign-key order. A guide kept here keeps its own claims and evidence; when both sides
changed one since their last exchange, the one not kept is saved beside the paper as a conflict.
A matrix spans papers: it comes in only when every one of them is here, the newer one winning.
"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from xuntu.knowledge.multi_paper import STORED_COLUMNS, STORED_ROWS, ensure_comparison_schema
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.migration.common import PAPER_ID_RE, Export, Merge, fetch_dicts
from xuntu.migration_sync import Conflict, both_changed

TABLES = (
    "materials",
    "material_snapshots",
    "highlights",
    "anchors",
    "evidence_links",
    "atomic_units",
    "material_overviews",
    "claims",
    "argument_items",
    "comparisons",
    "relations",
    "canvas_layouts",
    "comparison_matrices",
)


def ensure(db: sqlite3.Connection) -> None:
    WorkbenchStore.initialize(db)
    ensure_comparison_schema(db)


def export(db: sqlite3.Connection, export: Export) -> None:
    export.tables.update(
        {
            "materials": fetch_dicts(db, "materials", "id"),
            "material_snapshots": fetch_dicts(db, "material_snapshots", "id"),
            "highlights": fetch_dicts(db, "highlights", "snapshot_id, id"),
            "anchors": fetch_dicts(db, "anchors", "id"),
            "evidence_links": fetch_dicts(db, "evidence_links", "id"),
            "atomic_units": fetch_dicts(db, "atomic_units", "material_id, id"),
            "material_overviews": fetch_dicts(db, "material_overviews", "material_id"),
            "claims": fetch_dicts(db, "claims", "material_id, sort_order, id"),
            "argument_items": fetch_dicts(db, "argument_items", "material_id, id"),
            "comparisons": fetch_dicts(db, "comparisons", "material_id, sort_order, id"),
            "relations": fetch_dicts(db, "relations", "material_id, scope_id, id"),
            "canvas_layouts": fetch_dicts(db, "canvas_layouts", "scope_key"),
            "comparison_matrices": fetch_dicts(db, "comparison_matrices", "created_at, id"),
        }
    )


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    tables, bases, conflicts, summary = merge.tables, merge.bases, merge.conflicts, merge.summary
    updated_highlight_ids_by_paper = merge.updated_highlight_ids
    newer_here_ids_by_paper = merge.newer_here_highlight_ids
    changed_web_snapshots: set[str] = set()

    for row in tables.get("materials") or []:
        mid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(mid, str) or mid not in merge.paper_ids:
            continue
        cur = db.execute("SELECT updated_at FROM materials WHERE id = ?", (mid,)).fetchone()
        if cur is None:
            db.execute(
                """
                INSERT INTO materials(
                    id, media_kind, active_snapshot_id, title, origin_url,
                    visibility_policy, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    row["media_kind"],
                    row.get("active_snapshot_id"),
                    row["title"],
                    row.get("origin_url"),
                    row.get("visibility_policy", "default"),
                    float(row["created_at"]),
                    float(row["updated_at"]),
                ),
            )
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            db.execute(
                """
                UPDATE materials
                SET active_snapshot_id = ?, title = ?, origin_url = ?, visibility_policy = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    row.get("active_snapshot_id"),
                    row["title"],
                    row.get("origin_url"),
                    row.get("visibility_policy", "default"),
                    float(row["updated_at"]),
                    mid,
                ),
            )

    valid_materials = {row["id"] for row in db.execute("SELECT id FROM materials")}
    for row in tables.get("material_snapshots") or []:
        if isinstance(row, dict) and row.get("material_id") in valid_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO material_snapshots(
                    id, material_id, source_sha256, byte_size, metadata_json, supersedes_id, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row["source_sha256"],
                    int(row["byte_size"]),
                    row["metadata_json"],
                    row.get("supersedes_id"),
                    float(row["captured_at"]),
                ),
            )

    snap_rows = db.execute("SELECT id, material_id FROM material_snapshots").fetchall()
    valid_snapshots = {str(row["id"]) for row in snap_rows}
    snapshot_to_material = {str(row["id"]): str(row["material_id"]) for row in snap_rows}
    for row in tables.get("highlights") or []:
        if not isinstance(row, dict) or row.get("snapshot_id") not in valid_snapshots:
            continue
        cur = db.execute(
            "SELECT updated_at FROM highlights WHERE snapshot_id = ? AND id = ?",
            (row["snapshot_id"], row["id"]),
        ).fetchone()
        if cur is None:
            db.execute(
                """
                INSERT INTO highlights(
                    id, snapshot_id, mark_type, color, quote, comment, locator_json, sort_index, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["snapshot_id"],
                    row["mark_type"],
                    row["color"],
                    row.get("quote", ""),
                    row.get("comment", ""),
                    row["locator_json"],
                    row.get("sort_index", ""),
                    float(row["updated_at"]),
                ),
            )
            summary["highlights_merged"] += 1
            if row["mark_type"] == "web_highlight":
                changed_web_snapshots.add(str(row["snapshot_id"]))
            mat_id = snapshot_to_material.get(str(row["snapshot_id"]))
            if mat_id:
                updated_highlight_ids_by_paper.setdefault(mat_id, set()).add(str(row["id"]))
        elif float(row["updated_at"]) < float(cur["updated_at"]):
            mat_id = snapshot_to_material.get(str(row["snapshot_id"]))
            if mat_id:
                newer_here_ids_by_paper.setdefault(mat_id, set()).add(str(row["id"]))
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            if row["mark_type"] == "web_highlight":
                changed_web_snapshots.add(str(row["snapshot_id"]))
            db.execute(
                """
                UPDATE highlights
                SET mark_type = ?, color = ?, quote = ?, comment = ?, locator_json = ?, sort_index = ?, updated_at = ?
                WHERE snapshot_id = ? AND id = ?
                """,
                (
                    row["mark_type"],
                    row["color"],
                    row.get("quote", ""),
                    row.get("comment", ""),
                    row["locator_json"],
                    row.get("sort_index", ""),
                    float(row["updated_at"]),
                    row["snapshot_id"],
                    row["id"],
                ),
            )
            summary["highlights_merged"] += 1
            mat_id = snapshot_to_material.get(str(row["snapshot_id"]))
            if mat_id:
                updated_highlight_ids_by_paper.setdefault(mat_id, set()).add(str(row["id"]))

    for row in tables.get("anchors") or []:
        if isinstance(row, dict) and row.get("snapshot_id") in valid_snapshots:
            db.execute(
                """
                INSERT OR IGNORE INTO anchors(
                    id, snapshot_id, source_sha256, anchor_kind, quote, locator_json, pinned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["snapshot_id"],
                    row["source_sha256"],
                    row["anchor_kind"],
                    row.get("quote", ""),
                    row["locator_json"],
                    float(row["pinned_at"]),
                ),
            )

    valid_anchors = {row["id"] for row in db.execute("SELECT id FROM anchors")}

    for row in tables.get("atomic_units") or []:
        if not isinstance(row, dict) or row.get("material_id") not in valid_materials:
            continue
        cur = db.execute(
            "SELECT updated_at FROM atomic_units WHERE material_id = ? AND id = ?",
            (row["material_id"], row["id"]),
        ).fetchone()
        if cur is None:
            db.execute(
                """
                INSERT INTO atomic_units(
                    id, material_id, unit_kind, epistemic_status, review_state, title, body_json, revision_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row["unit_kind"],
                    row["epistemic_status"],
                    row["review_state"],
                    row.get("title", ""),
                    row["body_json"],
                    row["revision_id"],
                    float(row["updated_at"]),
                ),
            )
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            db.execute(
                """
                UPDATE atomic_units
                SET unit_kind = ?, epistemic_status = ?, review_state = ?, title = ?, body_json = ?, revision_id = ?, updated_at = ?
                WHERE material_id = ? AND id = ?
                """,
                (
                    row["unit_kind"],
                    row["epistemic_status"],
                    row["review_state"],
                    row.get("title", ""),
                    row["body_json"],
                    row["revision_id"],
                    float(row["updated_at"]),
                    row["material_id"],
                    row["id"],
                ),
            )

    replaced_overview_materials: set[str] = set()
    kept_overview_materials: set[str] = set()
    for row in tables.get("material_overviews") or []:
        if (
            not isinstance(row, dict)
            or row.get("material_id") not in valid_materials
            or row.get("snapshot_id") not in valid_snapshots
        ):
            continue
        mid = row["material_id"]
        cur = db.execute(
            "SELECT version, updated_at, example, guide_json FROM material_overviews"
            " WHERE material_id = ?",
            (mid,),
        ).fetchone()
        if cur is not None:
            theirs_newer = float(row["updated_at"]) > float(cur["updated_at"])
            if not theirs_newer:
                kept_overview_materials.add(mid)
            base = bases.get(mid)
            lost = cur if theirs_newer else row
            if (
                base is not None
                and both_changed(
                    base.guide_updated_at, float(cur["updated_at"]), float(row["updated_at"])
                )
                and cur["guide_json"] != row["guide_json"]
                and not lost["example"]
            ):
                stamp = int(float(lost["updated_at"]) * 1000)
                conflicts.append(Conflict(mid, "guide", stamp, lost["guide_json"]))
        if cur is None:
            db.execute(
                """
                INSERT INTO material_overviews(
                    material_id, snapshot_id, source_sha256, version, example, framework_json, recall, guide_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    row["snapshot_id"],
                    row["source_sha256"],
                    int(row.get("version") or 1),
                    int(row.get("example") or 0),
                    row["framework_json"],
                    row.get("recall", ""),
                    row["guide_json"],
                    float(row["updated_at"]),
                ),
            )
            replaced_overview_materials.add(mid)
            summary["guides_merged"] += 1
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            next_version = max(int(cur["version"]), int(row.get("version") or 1)) + 1
            db.execute(
                """
                UPDATE material_overviews
                SET snapshot_id = ?, source_sha256 = ?, version = ?, example = ?, framework_json = ?, recall = ?, guide_json = ?, updated_at = ?
                WHERE material_id = ?
                """,
                (
                    row["snapshot_id"],
                    row["source_sha256"],
                    next_version,
                    int(row.get("example") or 0),
                    row["framework_json"],
                    row.get("recall", ""),
                    row["guide_json"],
                    float(row["updated_at"]),
                    mid,
                ),
            )
            replaced_overview_materials.add(mid)
            summary["guides_merged"] += 1

    for mid in replaced_overview_materials:
        db.execute(
            "DELETE FROM evidence_links WHERE material_id = ? AND owner_type != 'atomic_unit'",
            (mid,),
        )
        for tbl in ("claims", "argument_items", "comparisons", "relations"):
            db.execute(f"DELETE FROM {tbl} WHERE material_id = ?", (mid,))

    # The rows below spell out a guide. Where the one here was kept, theirs would only bring back
    # what it no longer says.
    guide_materials = valid_materials - kept_overview_materials

    for row in tables.get("evidence_links") or []:
        if not isinstance(row, dict) or row.get("material_id") not in (
            valid_materials if row.get("owner_type") == "atomic_unit" else guide_materials
        ):
            continue
        anchor_id = row.get("anchor_id")
        if anchor_id is not None and anchor_id not in valid_anchors:
            anchor_id = None
        db.execute(
            """
            INSERT OR IGNORE INTO evidence_links(
                id, material_id, owner_type, owner_id, field_key, state, highlight_id, anchor_id, locator_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["material_id"],
                row["owner_type"],
                row["owner_id"],
                row.get("field_key", ""),
                row["state"],
                row.get("highlight_id"),
                anchor_id,
                row["locator_json"],
            ),
        )

    for row in tables.get("claims") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO claims(
                    id, material_id, sort_order, title, summary, detail_markdown, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    int(row["sort_order"]),
                    row["title"],
                    row["summary"],
                    row["detail_markdown"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("argument_items") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO argument_items(
                    id, material_id, claim_id, parent_item_id, role, epistemic_status,
                    review_state, summary, detail_body, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row.get("claim_id"),
                    row.get("parent_item_id"),
                    row["role"],
                    row["epistemic_status"],
                    row["review_state"],
                    row["summary"],
                    row["detail_body"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("comparisons") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO comparisons(
                    id, material_id, claim_id, sort_order, dimension, baseline, proposal,
                    conditions, judgement, epistemic_status, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row.get("claim_id"),
                    int(row["sort_order"]),
                    row["dimension"],
                    row["baseline"],
                    row["proposal"],
                    row["conditions"],
                    row["judgement"],
                    row["epistemic_status"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("relations") or []:
        if isinstance(row, dict) and row.get("material_id") in guide_materials:
            db.execute(
                """
                INSERT OR IGNORE INTO relations(
                    id, material_id, scope_kind, scope_id, source_ref_json, target_ref_json,
                    relation_type, review_state, explanation, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["material_id"],
                    row["scope_kind"],
                    row["scope_id"],
                    row["source_ref_json"],
                    row["target_ref_json"],
                    row["relation_type"],
                    row["review_state"],
                    row["explanation"],
                    row["revision_id"],
                ),
            )

    for row in tables.get("canvas_layouts") or []:
        if not isinstance(row, dict) or row.get("material_id") not in valid_materials:
            continue
        cur = db.execute(
            "SELECT version, updated_at FROM canvas_layouts WHERE scope_key = ?",
            (row["scope_key"],),
        ).fetchone()
        incoming_version = int(row.get("version") or 1)
        if cur is None:
            db.execute(
                """
                INSERT INTO canvas_layouts(
                    scope_key, material_id, version, viewport_json, collapsed_ids_json,
                    node_positions_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["scope_key"],
                    row["material_id"],
                    incoming_version,
                    row.get("viewport_json", "{}"),
                    row.get("collapsed_ids_json", "[]"),
                    row.get("node_positions_json", "{}"),
                    float(row.get("updated_at") or 0.0),
                ),
            )
        # The later save wins; layouts that never stamp a time (web highlights) go by version.
        # The version only ever rises here, so a page open on the old layout is told it changed.
        elif (float(row.get("updated_at") or 0.0), incoming_version) > (
            float(cur["updated_at"] or 0.0),
            int(cur["version"]),
        ):
            db.execute(
                """
                UPDATE canvas_layouts
                SET version = ?, viewport_json = ?, collapsed_ids_json = ?, node_positions_json = ?,
                    updated_at = ?
                WHERE scope_key = ?
                """,
                (
                    max(incoming_version, int(cur["version"]) + 1),
                    row.get("viewport_json", "{}"),
                    row.get("collapsed_ids_json", "[]"),
                    row.get("node_positions_json", "{}"),
                    float(row.get("updated_at") or 0.0),
                    row["scope_key"],
                ),
            )

    # A page left open before the import holds the old list of web highlights and would save it
    # over the merged one; a new version makes the server refuse that.
    for snapshot_id in changed_web_snapshots:
        db.execute(
            """
            INSERT INTO canvas_layouts(
                scope_key, material_id, version, viewport_json, collapsed_ids_json,
                node_positions_json
            ) VALUES (?, ?, 1, '{}', '[]', '{}')
            ON CONFLICT(scope_key) DO UPDATE SET version = version + 1
            """,
            (f"web-highlights:{snapshot_id}", snapshot_to_material[snapshot_id]),
        )

    for row in tables.get("comparison_matrices") or []:
        matrix = _matrix(row, merge.paper_ids)
        if matrix is not None:
            db.execute(
                """
                INSERT INTO comparison_matrices(
                    id, title, paper_ids_json, focus_question, columns_json, rows_json,
                    synthesis_markdown, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    paper_ids_json = excluded.paper_ids_json,
                    focus_question = excluded.focus_question,
                    columns_json = excluded.columns_json,
                    rows_json = excluded.rows_json,
                    synthesis_markdown = excluded.synthesis_markdown,
                    updated_at = excluded.updated_at
                WHERE excluded.updated_at > comparison_matrices.updated_at
                """,
                matrix,
            )


def _finite_json(text: Any) -> Any:
    """JSON whose numbers are all finite: the API cannot send NaN or Infinity back."""

    def refuse(literal: str) -> float:
        raise ValueError(literal)

    def finite(literal: str) -> float:
        value = float(literal)
        return value if math.isfinite(value) else refuse(literal)

    return json.loads(text, parse_constant=refuse, parse_float=finite)


def _matrix(row: Any, paper_ids: set[str]) -> tuple[Any, ...] | None:
    """A bundle's matrix as stored here, or None when one of its papers is not here or it would
    not read back: the reader lists every matrix in one response, and opens and exports each."""
    if not isinstance(row, dict):
        return None
    try:
        papers = _finite_json(row["paper_ids_json"])
        STORED_COLUMNS.validate_python(_finite_json(row["columns_json"]))
        rows = STORED_ROWS.validate_python(_finite_json(row["rows_json"]))
        times = row["created_at"], row["updated_at"]
        created_at, updated_at = (float(t) for t in times)
    # A pydantic ValidationError is a ValueError.
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None
    texts = (
        row.get("id"),
        row.get("title"),
        row.get("focus_question", ""),
        row.get("synthesis_markdown", ""),
    )
    if not (
        all(isinstance(text, str) for text in texts)
        and PAPER_ID_RE.fullmatch(row["id"])  # it names a download, so the same safe characters
        and not any(isinstance(t, bool) for t in times)
        and math.isfinite(created_at)
        and math.isfinite(updated_at)
        and isinstance(papers, list)
        and papers
        and all(isinstance(pid, str) and pid in paper_ids for pid in papers)
        and all(matrix_row.paper_id in papers for matrix_row in rows)  # export looks each one up
    ):
        return None
    return (
        row["id"],
        row["title"],
        row["paper_ids_json"],
        row.get("focus_question", ""),
        row["columns_json"],
        row["rows_json"],
        row.get("synthesis_markdown", ""),
        created_at,
        updated_at,
    )
