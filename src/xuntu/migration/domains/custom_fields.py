"""Custom fields: groups, field definitions, venue aliases, lookup rules and paper values.

The setup travels whole, like the verdict grades; values only with their papers. A paper's tags
also go into its record, for older versions that read them from there, so this runs after papers.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from xuntu.core.schema_migrations import TAGS_FIELD_KEY, clean_tags, migrate_payload_tags
from xuntu.library import custom_fields as cf
from xuntu.migration.common import Export, Merge, fetch_dicts

TABLES = (
    "field_groups",
    "field_definitions",
    "venue_aliases",
    "field_lookup_rules",
    "paper_field_values",
)

# A broken row in a bundle is skipped: it is no reason to refuse the rest of it.
_SKIPPED_ROW = (
    KeyError,
    TypeError,
    ValueError,
    OverflowError,  # a number SQLite or float() cannot hold
    RecursionError,  # JSON nested too deep to decode
    ValidationError,
    HTTPException,
    sqlite3.IntegrityError,
)


def ensure(db: sqlite3.Connection) -> None:
    """Nothing to do: the field tables come with run_schema_migrations (version 4)."""


def export(db: sqlite3.Connection, export: Export) -> None:
    field_values = [
        row
        for row in fetch_dicts(db, "paper_field_values", "paper_id, field_key")
        if row["paper_id"] in export.exported
    ]
    # An older xuntu reads tags from the record and keeps a newer record whole, so it would drop
    # them without this copy. An importer that has the field table ignores the copy.
    payloads = {row["id"]: row["payload"] for row in export.tables["papers"]}
    for row in field_values:
        if row["field_key"] == TAGS_FIELD_KEY:
            tags = json.loads(row["value_json"])
            if isinstance(tags, list):
                payloads[row["paper_id"]]["tags"] = tags
    # The field setup travels whole, like the verdict grades; values only with their papers.
    export.tables["field_groups"] = fetch_dicts(db, "field_groups", "position, key")
    export.tables["field_definitions"] = fetch_dicts(db, "field_definitions", "position, key")
    export.tables["venue_aliases"] = fetch_dicts(db, "venue_aliases", "alias_norm")
    export.tables["field_lookup_rules"] = fetch_dicts(
        db, "field_lookup_rules", "field_key, match_kind, match_key_norm"
    )
    export.tables["paper_field_values"] = field_values


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    merge.summary["custom_fields_updated"] = merge_custom_fields(
        db,
        tables=merge.tables,
        valid_paper_ids=merge.paper_ids,
        warnings=merge.warnings,
        rule_conflicts=merge.rule_conflicts,
    )
    if "paper_field_values" not in merge.tables:
        # Bundles written before custom fields carry tags inside the paper records.
        migrate_payload_tags(db)


def merge_custom_fields(
    db: sqlite3.Connection,
    *,
    tables: dict[str, Any],
    valid_paper_ids: set[str],
    warnings: list[str],
    rule_conflicts: list[dict[str, Any]],
) -> int:
    """Field setup defined here wins, but takes the options it lacks; a value goes by its later
    edit; a rule table that differs from a non-empty one here stays as it is here, and goes to
    `rule_conflicts` row by row with their whole table, for the panel to offer 换成对方的 (through
    the rules API). Rows the API would refuse are left out, as is what is over a limit.
    A row taken is stored as it was sent, then named by the options here like the rows already
    here (canonicalize_open_values), so both copies end the same. Returns the rows it changed."""

    def rows(name: str) -> list[dict[str, Any]]:
        return [row for row in tables.get(name) or [] if isinstance(row, dict)]

    setup_before = db.total_changes
    group_by_name = {
        str(name).casefold(): key for key, name in db.execute("SELECT key, name FROM field_groups")
    }
    groups = set(group_by_name.values())
    joins: dict[str, str] = {}  # their group named like one here: its fields go into ours
    groups_left_out = 0
    for row in rows("field_groups"):
        try:
            key, name = str(row["key"]), cf.clean_label(str(row["name"]))
            if key in groups or not cf.KEY_RE.fullmatch(key):
                continue
            if name.casefold() in group_by_name:
                joins[key] = group_by_name[name.casefold()]
                continue
            description = cf._clean_description(str(row.get("description") or ""))
            position = int(row.get("position") or 0)
            if len(description) > 500 or not 0 <= position <= cf.MAX_POSITION:  # as GroupCreate
                continue
            if len(groups) >= cf.MAX_GROUPS:
                groups_left_out += 1
                continue
            db.execute(
                "INSERT INTO field_groups (key, name, description, position, collapsed_default, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    name,
                    description,
                    position,
                    int(bool(row.get("collapsed_default"))),
                    float(row["created_at"]),
                    float(row["updated_at"]),
                ),
            )
        except _SKIPPED_ROW:
            continue
        groups.add(key)
        group_by_name[name.casefold()] = key
    if groups_left_out:
        warnings.append(f"已达分组上限（{cf.MAX_GROUPS} 个），另有 {groups_left_out} 个分组未导入")

    local = {field["key"]: field for field in cf.schema_payload(db)["fields"]}
    seen: set[str] = set()
    clashing: set[str] = set()  # same key, another type here: their values and rules mean nothing
    custom = sum(not field["is_system"] for field in local.values())
    fields_left_out = 0
    in_row = db.execute(
        "SELECT COUNT(*) FROM field_definitions WHERE archived = 0 AND display_mode IN (?, ?)",
        cf.ROW_MODES,
    ).fetchone()[0]
    # The tags field first: how it is shown decides what is left of the row budget.
    for row in sorted(rows("field_definitions"), key=lambda row: row.get("key") != TAGS_FIELD_KEY):
        try:
            key = str(row["key"])
            if key in seen:
                continue
            seen.add(key)
            here = local.get(key)
            if key == TAGS_FIELD_KEY:
                in_row = _adopt_tags_display(db, row, here, in_row, groups, joins)
                continue
            if here is not None:
                if here["value_type"] != row["value_type"]:
                    clashing.add(key)
                    warnings.append(
                        f"字段「{here['label']}」类型与本地不同，已跳过它的值和映射规则"
                    )
                elif here["value_type"] in cf.SELECT_TYPES:
                    _add_missing_options(db, here, json.loads(row["options_json"]))
                continue
            if row.get("is_system") or not cf.KEY_RE.fullmatch(key):
                continue
            options = cf.clean_options(
                cf.OptionIn.model_validate(option) for option in json.loads(row["options_json"])
            )
            label = cf.clean_label(str(row["label"]))
            value_type, position = str(row["value_type"]), int(row.get("position") or 0)
            if (
                (options and value_type not in cf.SELECT_TYPES)
                or (row.get("sortable") and value_type not in cf.SORTABLE_TYPES)
                or str(row.get("source_field") or "venue") != "venue"
                or not 0 <= position <= cf.MAX_POSITION
            ):
                continue  # what the field API refuses
            if custom >= cf.MAX_FIELDS:
                fields_left_out += 1
                continue
            group = joins.get(row.get("group_key") or "", row.get("group_key"))
            archived = bool(row.get("archived"))
            display = str(row["display_mode"])
            if display in cf.ROW_MODES and not archived and in_row >= cf.MAX_ROW_FIELDS:
                display = "detail_only"  # the row budget here is already spent
            db.execute(
                f"INSERT INTO field_definitions ({cf.FIELD_COLUMNS}, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
                (
                    key,
                    label,
                    group if group in groups else None,
                    value_type,
                    int(bool(row.get("allow_custom_values"))),
                    json.dumps(options, ensure_ascii=False),
                    display,
                    int(bool(row.get("sortable"))),
                    int(bool(row.get("filterable", True))),
                    str(row["rule_mode"]),
                    "venue",
                    position,
                    int(archived),
                    float(row["created_at"]),
                    float(row["updated_at"]),
                ),
            )
        except _SKIPPED_ROW:
            continue
        custom += 1
        in_row += display in cf.ROW_MODES and not archived
    if fields_left_out:
        warnings.append(
            f"已达字段上限（{cf.MAX_FIELDS} 个，含已归档），"
            f"另有 {fields_left_out} 个字段及其值和映射规则未导入"
        )

    alias_count = db.execute("SELECT COUNT(*) FROM venue_aliases").fetchone()[0]
    aliases_left_out = 0
    for row in rows("venue_aliases"):
        try:
            cleaned, _ = cf.clean_aliases(
                [
                    (
                        0,
                        str(row["alias_norm"]),
                        str(row["canonical_venue"]),
                        str(row.get("issn") or ""),
                    )
                ]
            )
            if not cleaned:
                continue
            if alias_count >= cf.MAX_ALIASES:
                exists = "SELECT 1 FROM venue_aliases WHERE alias_norm = ?"
                aliases_left_out += db.execute(exists, (cleaned[0][0],)).fetchone() is None
                continue
            alias_count += db.execute(
                "INSERT OR IGNORE INTO venue_aliases "
                "(alias_norm, canonical_venue, issn, source, updated_at) VALUES (?, ?, ?, ?, ?)",
                (*cleaned[0], str(row.get("source") or "import"), float(row["updated_at"])),
            ).rowcount
        except _SKIPPED_ROW:
            continue
    if aliases_left_out:
        warnings.append(
            f"已达期刊别名上限（{cf.MAX_ALIASES} 条），另有 {aliases_left_out} 条别名未导入"
        )

    fields = {field["key"]: field for field in cf.schema_payload(db)["fields"]}
    for field in fields.values():  # options may have come in: what is here names them first
        cf.canonicalize_open_values(db, field)
    theirs: dict[str, dict[tuple[str, str], tuple[str, str, Any, float]]] = {}
    for row in rows("field_lookup_rules"):
        try:
            field = fields[str(row["field_key"])]
            if field["key"] in clashing or field["rule_mode"] != "lookup_with_override":
                continue
            kind, pattern = str(row["match_kind"]), str(row["raw_pattern"]).strip()
            # Keyed again from the pattern, as the API keys it: a key as stored could be anything.
            norm = cf.normalize_issn(pattern) if kind == "issn" else cf.normalize_venue(pattern)
            value = cf.validate_value(field, json.loads(str(row["target_value_json"])))
            # Stored in the form this side writes it (option labels as keys…), so two machines
            # holding the same definition hold the same bytes.
            raw = json.dumps(value, ensure_ascii=False)
            if (
                value is None
                or value == []  # parse_rules: 缺少值; their table must stay one the API takes
                or kind not in ("issn", "venue_norm")
                or not norm
                or len(pattern) > 300
            ):
                continue
            theirs.setdefault(field["key"], {})[(kind, norm)] = (
                pattern,
                raw,
                value,
                float(row["updated_at"]),
            )
        except _SKIPPED_ROW:
            continue
    for field_key, table in theirs.items():
        ours = cf._rule_table(db, field_key)
        if len(table) > cf.MAX_RULES:  # the rules API could not take it either
            warnings.append(
                f"字段「{fields[field_key]['label']}」的映射规则超过 {cf.MAX_RULES} 条，未导入"
            )
        elif not ours:
            db.executemany(
                "INSERT INTO field_lookup_rules (field_key, match_kind, match_key_norm, "
                "raw_pattern, target_value_json, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (field_key, kind, norm, pattern, raw, at)
                    for (kind, norm), (pattern, raw, _, at) in table.items()
                ],
            )
        elif cf._values_only(ours) != {probe: value for probe, (_, _, value, _) in table.items()}:
            incoming = {probe: (pattern, value) for probe, (pattern, _, value, _) in table.items()}
            rule_conflicts.append(
                {
                    "field_key": field_key,
                    "field_label": fields[field_key]["label"],  # not `label`: that is translated
                    "local_count": len(ours),
                    "incoming_count": len(incoming),
                    **cf._rule_diff(ours, incoming),
                    "rules": [
                        {"match_kind": kind, "pattern": pattern, "value": value}
                        for (kind, _), (pattern, value) in sorted(incoming.items())
                    ],
                }
            )
    bumped = db.total_changes > setup_before
    if bumped:
        cf.bump_version(db)

    unfit: Counter[str] = Counter()
    for row in rows("paper_field_values"):
        try:
            field = fields[str(row["field_key"])]
            if row["paper_id"] not in valid_paper_ids or field["key"] in clashing:
                continue
            stored = str(row["value_json"])
            if not cf.is_reset_marker(stored):  # a reset is a row like any other: newer wins
                decoded = json.loads(stored)
                try:
                    if field["key"] == TAGS_FIELD_KEY and isinstance(decoded, list):
                        value = clean_tags(decoded)  # what came in is cut to fit, not refused
                    else:
                        value = cf.validate_value(field, decoded)
                except HTTPException:
                    unfit[field["key"]] += 1
                    continue
                # The form this side writes (labels as option keys…): with the same definition
                # both machines then hold the same bytes; an option only one side has yet is
                # taken over by canonicalize_open_values once its definition arrives.
                stored = json.dumps(value, ensure_ascii=False)
            db.execute(
                "INSERT INTO paper_field_values (paper_id, field_key, value_json, updated_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(paper_id, field_key) DO UPDATE SET "
                "value_json = excluded.value_json, updated_at = excluded.updated_at "
                "WHERE excluded.updated_at > paper_field_values.updated_at",
                (row["paper_id"], field["key"], stored, float(row["updated_at"])),
            )
        except _SKIPPED_ROW:
            continue
    for field in fields.values():
        cf.canonicalize_open_values(db, field)
    for key, count in unfit.items():
        label = cf.TAGS_LABEL if key == TAGS_FIELD_KEY else fields[key]["label"]
        warnings.append(f"字段「{label}」有 {count} 个值与本地定义不符，已跳过")
    return db.total_changes - setup_before - bumped  # the version row is no row they sent


def _adopt_tags_display(
    db: sqlite3.Connection,
    row: dict[str, Any],
    here: dict[str, Any] | None,
    in_row: int,
    groups: set[str],
    joins: dict[str, str],
) -> int:
    """The tags field as they show it, while it was never edited here. The row count after."""
    stamps = db.execute(
        "SELECT created_at, updated_at FROM field_definitions WHERE key = ?", (TAGS_FIELD_KEY,)
    ).fetchone()
    if here is None or stamps is None or stamps[0] != stamps[1]:
        return in_row
    others = in_row - (here["display_mode"] in cf.ROW_MODES)
    display = str(row["display_mode"])
    if display in cf.ROW_MODES and others >= cf.MAX_ROW_FIELDS:
        display = "detail_only"
    group = joins.get(row.get("group_key") or "", row.get("group_key"))
    shown = (
        display,
        bool(row.get("filterable", True)),
        min(max(int(row.get("position") or 0), 0), cf.MAX_POSITION),
        group if group in groups else None,
    )
    if shown != (here["display_mode"], here["filterable"], here["position"], here["group_key"]):
        # Not stamped as an edit: until someone edits it here, it follows what comes in.
        db.execute(
            "UPDATE field_definitions SET display_mode = ?, filterable = ?, position = ?, "
            "group_key = ? WHERE key = ?",
            (*shown, TAGS_FIELD_KEY),
        )
    return others + (display in cf.ROW_MODES)


def _add_missing_options(db: sqlite3.Connection, here: dict[str, Any], raw: Any) -> None:
    """Their options this field lacks, appended; the ones it has stay exactly as they are."""
    keys = {option["key"] for option in here["options"]}
    labels = {option["label"].casefold() for option in here["options"]}
    order = max((option["order"] for option in here["options"]), default=-1)
    added: list[dict[str, Any]] = []
    for option in cf.clean_options(cf.OptionIn.model_validate(item) for item in raw):
        if option["key"] in keys or option["label"].casefold() in labels:
            continue
        if len(here["options"]) + len(added) >= cf.MAX_OPTIONS:
            break
        order += 1
        added.append({**option, "order": order})
        labels.add(option["label"].casefold())
    if added:
        db.execute(
            "UPDATE field_definitions SET options_json = ? WHERE key = ?",
            (json.dumps([*here["options"], *added], ensure_ascii=False), here["key"]),
        )
