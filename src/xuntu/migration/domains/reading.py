"""What the reader put on a paper and how far they read: formula and figure overlays, ink, LaTeX
macros, verdicts and problem marks (with the grades they use), the reader's review checks, the 寻之
answers kept on a paper, the reading place, reading events and reading time.

Rows travel with their paper. Global LaTeX macros (paper_id "") and the grade definitions belong
to no paper and always come along; a grade already defined here keeps its local form. So do the
review checks (#39): they replace the four seeded here while those are untouched; checks edited
here stay, and only the reader's own checks missing here are added (an untouched preset is not
theirs, so one deleted here does not come back).
"""

from __future__ import annotations

import sqlite3

from pydantic import ValidationError

from xuntu.core import paper_records, reading_time
from xuntu.core.reading_events import EVENT_KINDS, record
from xuntu.knowledge.critique_review import DEFAULT_CHECKS, MAX_CHECKS, CheckBody
from xuntu.knowledge.critique_review import ensure_tables as ensure_review_tables
from xuntu.library.paper_conversations import ensure_tables as ensure_conversation_tables
from xuntu.library.paper_critique import KIND_LABELS as CRITIQUE_KIND_LABELS
from xuntu.library.paper_critique import ensure_tables as ensure_critique_tables
from xuntu.library.paper_critique import grade_map as critique_grade_map
from xuntu.migration.common import Export, Merge, MigrationError, fetch_dicts
from xuntu.reader.figure_editor import IMAGE_ANNOTATIONS_SCHEMA
from xuntu.reader.latex_macros import ensure_table as ensure_latex_macros_table
from xuntu.reader.reading_positions import ReadingPosition, locator_kind_of, save_position

TABLES = (
    "formula_overrides",
    "verdict_grades",
    "review_checks",
    "paper_verdicts",
    "paper_problems",
    "paper_conversations",
    "paper_conversation_links",
    "latex_macros",
    "image_annotations",
    "material_curation",
    "pdf_ink_strokes",
    "reading_positions",
    "reading_events",
    "reading_time",
)


def ensure(db: sqlite3.Connection) -> None:
    db.executescript(IMAGE_ANNOTATIONS_SCHEMA)
    ensure_latex_macros_table(db)
    ensure_critique_tables(db)
    ensure_review_tables(db)  # seeds the four preset checks into a library that has none
    ensure_conversation_tables(db)
    # reading_positions, reading_events and reading_time come with run_schema_migrations.


def export(db: sqlite3.Connection, export: Export) -> None:
    exported_paper_ids = export.exported
    export.tables.update(
        {
            "formula_overrides": fetch_dicts(db, "formula_overrides", "paper_id, target_key"),
            "verdict_grades": fetch_dicts(db, "verdict_grades", "position, key"),
            "review_checks": fetch_dicts(db, "review_checks", "position, key"),
            "paper_verdicts": [
                row
                for row in fetch_dicts(db, "paper_verdicts", "paper_id")
                if row["paper_id"] in exported_paper_ids
            ],
            "paper_problems": [
                row
                for row in fetch_dicts(db, "paper_problems", "paper_id, created_at")
                if row["paper_id"] in exported_paper_ids
            ],
            # With the annotations, not with the chat history: the reader put these on the document.
            "paper_conversations": [
                row
                for row in fetch_dicts(db, "paper_conversations", "paper_id, asked_at, id")
                if row["paper_id"] in exported_paper_ids
            ],
            "paper_conversation_links": [
                row
                for row in fetch_dicts(
                    db, "paper_conversation_links", "conversation_id, created_at"
                )
                if row["paper_id"] in exported_paper_ids
            ],
            "latex_macros": [
                row
                for row in fetch_dicts(db, "latex_macros", "paper_id, name")
                if row["paper_id"] == "" or row["paper_id"] in exported_paper_ids
            ],
            "image_annotations": fetch_dicts(db, "image_annotations", "paper_id, target_key"),
            "material_curation": fetch_dicts(db, "material_curation", "paper_id, item_id"),
            "pdf_ink_strokes": fetch_dicts(db, "pdf_ink_strokes", "paper_id"),
            "reading_positions": [
                row
                for row in fetch_dicts(db, "reading_positions", "paper_id, source_sha256")
                if row["paper_id"] in exported_paper_ids
            ],
            # Absent before schema 5. They travel with their paper, like the reading position.
            "reading_events": [
                row
                for row in fetch_dicts(db, "reading_events", "paper_id, kind, object_id")
                if row["paper_id"] in exported_paper_ids
            ],
            # Absent before schema 7. Every library's count travels; which library this is does not.
            "reading_time": [
                row
                for row in fetch_dicts(db, "reading_time", "paper_id, day, origin")
                if row["paper_id"] in exported_paper_ids
            ],
        }
    )


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    tables, valid_paper_ids = merge.tables, merge.paper_ids
    for row in tables.get("formula_overrides") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO formula_overrides(paper_id, target_key, tex, source, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, target_key) DO UPDATE SET
                tex = excluded.tex,
                source = excluded.source,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > formula_overrides.updated_at
            """,
            (
                row["paper_id"],
                row["target_key"],
                row["tex"],
                row.get("source", "manual"),
                float(row["updated_at"]),
            ),
        )

    # Grades travel with the verdicts that use them, and line up after the ones defined here; one
    # already defined here keeps its local form.
    after_local = db.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM verdict_grades"
    ).fetchone()[0]
    for row in tables.get("verdict_grades") or []:
        if isinstance(row, dict):
            db.execute(
                "INSERT OR IGNORE INTO verdict_grades"
                "(key, seal, label, negative, reference_only, position) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(row["key"]),
                    str(row["seal"]),
                    str(row["label"]),
                    int(bool(row["negative"])),
                    int(bool(row.get("reference_only"))),  # absent from older bundles
                    after_local + int(row.get("position", 0)),
                ),
            )
    _merge_review_checks(db, tables.get("review_checks") or [], merge.warnings)

    known_grades = critique_grade_map(db)
    for row in tables.get("paper_verdicts") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        if row["verdict"] not in known_grades:
            raise MigrationError(f"迁移包含未知的判定等级：{row['verdict']}", 422)
        db.execute(
            """
            INSERT INTO paper_verdicts(paper_id, verdict, reason, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET
                verdict = excluded.verdict,
                reason = excluded.reason,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > paper_verdicts.updated_at
            """,
            (row["paper_id"], row["verdict"], row.get("reason", ""), float(row["updated_at"])),
        )

    for row in tables.get("paper_problems") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        if row["kind"] and row["kind"] not in CRITIQUE_KIND_LABELS:
            raise MigrationError(f"迁移包含未知的朱批类型：{row['kind']}", 422)
        db.execute(
            """
            INSERT INTO paper_problems(id, paper_id, highlight_id, kind, severity, note, quote,
                location, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                kind = excluded.kind,
                severity = excluded.severity,
                note = excluded.note,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > paper_problems.updated_at
            """,
            (
                row["id"],
                row["paper_id"],
                row["highlight_id"],
                row["kind"],
                row["severity"],
                row.get("note", ""),
                row.get("quote", ""),
                row.get("location", ""),
                float(row["created_at"]),
                float(row["updated_at"]),
            ),
        )

    for row in tables.get("paper_conversations") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT OR IGNORE INTO paper_conversations(id, paper_id, message_id, question, answer,
                model_label, pages_here, asked_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["paper_id"],
                row["message_id"],
                row["question"],
                row["answer"],
                row.get("model_label", ""),
                int(bool(row.get("pages_here"))),
                float(row["asked_at"]),
                float(row["created_at"]),
            ),
        )
    for row in tables.get("paper_conversation_links") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        # The same answer kept on both machines stays as the local one, under its own id.
        db.execute(
            """
            INSERT OR IGNORE INTO paper_conversation_links(conversation_id, highlight_id, paper_id,
                quote, location, created_at)
            SELECT ?, ?, ?, ?, ?, ?
            WHERE EXISTS (SELECT 1 FROM paper_conversations WHERE id = ? AND paper_id = ?)
            """,
            (
                row["conversation_id"],
                row["highlight_id"],
                row["paper_id"],
                row.get("quote", ""),
                row.get("location", ""),
                float(row["created_at"]),
                row["conversation_id"],
                row["paper_id"],
            ),
        )

    # Global macros (paper_id "") belong to no paper and always come along.
    for row in tables.get("latex_macros") or []:
        if not isinstance(row, dict) or (
            row.get("paper_id") != "" and row.get("paper_id") not in valid_paper_ids
        ):
            continue
        db.execute(
            """
            INSERT INTO latex_macros(paper_id, name, definition, source, evidence, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, name) DO UPDATE SET
                definition = excluded.definition,
                source = excluded.source,
                evidence = excluded.evidence,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > latex_macros.updated_at
            """,
            (
                row["paper_id"],
                row["name"],
                row["definition"],
                row.get("source", "manual"),
                row.get("evidence", ""),
                float(row["updated_at"]),
            ),
        )

    # Absent from older bundles.
    for row in tables.get("reading_positions") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        try:
            position = ReadingPosition.model_validate(
                {key: value for key, value in row.items() if key in ReadingPosition.model_fields}
            )
        except ValidationError:
            continue  # Losing a place is no reason to refuse the rest of the bundle.
        # A page in a web document's hash, or a block in a PDF's, would replace the right kind of
        # place. A hash this library does not know for the paper is kept as before.
        paper = paper_records.load(db, row["paper_id"])
        kind = locator_kind_of(paper, position.source_sha256) if paper else None
        if kind not in (None, position.locator_kind):
            continue
        save_position(db, row["paper_id"], position)

    # Absent from older bundles. Kept as recorded: an event already here keeps its own time.
    for row in tables.get("reading_events") or []:
        if (
            not isinstance(row, dict)
            or row.get("paper_id") not in valid_paper_ids
            or row.get("kind") not in EVENT_KINDS
            or not isinstance(row.get("object_id"), str)
            or not row["object_id"]
            or not isinstance(row.get("created_at"), (int, float))
            or isinstance(row.get("created_at"), bool)
        ):
            continue
        record(db, row["kind"], row["paper_id"], [row["object_id"]], at=float(row["created_at"]))

    # Absent from older bundles. The same library's count of the same day: the larger one.
    for row in tables.get("reading_time") or []:
        if isinstance(row, dict) and row.get("paper_id") in valid_paper_ids:
            reading_time.merge(db, row)

    for row in tables.get("image_annotations") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO image_annotations(paper_id, target_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(paper_id, target_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > image_annotations.updated_at
            """,
            (
                row["paper_id"],
                row["target_key"],
                row["payload_json"],
                float(row["updated_at"]),
            ),
        )

    for row in tables.get("material_curation") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO material_curation(paper_id, item_id, op, payload_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, item_id) DO UPDATE SET
                op = excluded.op,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > material_curation.updated_at
            """,
            (
                row["paper_id"],
                row["item_id"],
                row["op"],
                row["payload_json"],
                float(row["updated_at"]),
            ),
        )

    for row in tables.get("pdf_ink_strokes") or []:
        if not isinstance(row, dict) or row.get("paper_id") not in valid_paper_ids:
            continue
        db.execute(
            """
            INSERT INTO pdf_ink_strokes(paper_id, payload_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            WHERE excluded.updated_at > pdf_ink_strokes.updated_at
            """,
            (row["paper_id"], row["payload_json"], float(row["updated_at"])),
        )


def _merge_review_checks(db: sqlite3.Connection, rows: list[object], warnings: list[str]) -> None:
    """The bundle's checks replace the presets while those are untouched here; otherwise checks
    here stay and the reader's own missing here are added after them, never more than the editor
    can save."""
    incoming: dict[str, CheckBody] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            check = CheckBody.model_validate({k: row.get(k) for k in ("key", "label", "look_for")})
        except ValidationError:
            continue  # one unreadable check is no reason to refuse the rest of the bundle
        if check.key:
            incoming.setdefault(check.key, check)
    if not incoming:
        return  # absent from older bundles
    here = [
        tuple(row)
        for row in db.execute("SELECT key, label, look_for FROM review_checks ORDER BY position")
    ]
    if here == list(DEFAULT_CHECKS):
        db.execute("DELETE FROM review_checks")
        here, adding = [], list(incoming.values())
    else:
        taken = {key for key, _, _ in here}
        adding = [
            check
            for key, check in incoming.items()
            if key not in taken and (key, check.label, check.look_for) not in DEFAULT_CHECKS
        ]
    room = max(MAX_CHECKS - len(here), 0)
    if len(adding) > room:
        warnings.append(f"已达审读标签上限（{MAX_CHECKS} 个），另有 {len(adding) - room} 个未导入")
        adding = adding[:room]
    after = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM review_checks").fetchone()[0]
    db.executemany(
        "INSERT INTO review_checks(key, label, look_for, position) VALUES (?, ?, ?, ?)",
        [(c.key, c.label, c.look_for, after + n) for n, c in enumerate(adding)],
    )
