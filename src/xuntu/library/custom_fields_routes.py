"""HTTP routes for custom fields, their request bodies, and planning a share pack against the
local tables.

Split out of `custom_fields` as they were (#37): the tables, rules, validation and read-time
projection stay there. The routes still call some of its underscored helpers; naming those
public is the next step of the split. Limits are read through `cf` when a request runs, as
before the split, so patching `custom_fields.MAX_*` still takes effect; the bounds on the
request models are fixed when this module is imported, as they always were.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from xuntu.core.schema_migrations import TAGS_FIELD_KEY
from xuntu.library import custom_fields as cf
from xuntu.library.custom_fields import (
    MAX_ALIASES,
    MAX_BATCH,
    MAX_FIELDS,
    MAX_GROUPS,
    MAX_OPTIONS,
    MAX_POSITION,
    MAX_RULES,
    MAX_UPLOAD_BYTES,
    PACK_SCHEMA,
    ROW_MODES,
    SELECT_TYPES,
    SORTABLE_TYPES,
    SYSTEM_EDITABLE,
    VERSION_CONFLICT,
    AliasRow,
    DisplayMode,
    OptionIn,
    Probe,
    RuleIn,
    RuleMode,
    ValueType,
    _alias_csv_rows,
    _aliases,
    _bad,
    _check_field,
    _check_option_uses,
    _clean_description,
    _fields,
    _groups,
    _has_control,
    _insert_rules,
    _key,
    _lookup_field,
    _probes,
    _reset_values,
    _row_fields,
    _rule_count,
    _rule_diff,
    _rule_hit,
    _rule_table,
    _save_field,
    _values_only,
    _venue_label,
    _write_value,
    bump_version,
    canonical_open_value,
    canonicalize_open_values,
    clean_aliases,
    clean_label,
    clean_options,
    current_version,
    load_projection_inputs,
    normalize_issns,
    normalize_venue,
    paper_tags,
    parse_rules,
    project_papers,
    resolve_paper_fields,
    schema_payload,
    validate_value,
)

M = TypeVar("M", bound=BaseModel)
T = TypeVar("T")


# --- request models -------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GroupCreate(_Strict):
    base_version: int = Field(ge=0)
    key: str | None = Field(default=None, max_length=40)
    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=500)
    position: int | None = Field(default=None, ge=0, le=MAX_POSITION)
    collapsed_default: bool = False


class GroupUpdate(_Strict):
    base_version: int = Field(ge=0)
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    position: int | None = Field(default=None, ge=0, le=MAX_POSITION)
    collapsed_default: bool | None = None


class FieldCreate(_Strict):
    base_version: int = Field(ge=0)
    key: str | None = Field(default=None, max_length=40)
    label: str = Field(max_length=200)
    group_key: str | None = Field(default=None, max_length=40)
    value_type: ValueType
    allow_custom_values: bool = False
    options: list[OptionIn] = Field(default_factory=list, max_length=MAX_OPTIONS)
    display_mode: DisplayMode = "detail_only"
    sortable: bool = False
    filterable: bool = True
    rule_mode: RuleMode = "manual"
    position: int | None = Field(default=None, ge=0, le=MAX_POSITION)


class FieldUpdate(_Strict):
    base_version: int = Field(ge=0)
    label: str | None = Field(default=None, max_length=200)
    group_key: str | None = Field(default=None, max_length=40)
    allow_custom_values: bool | None = None
    options: list[OptionIn] | None = Field(default=None, max_length=MAX_OPTIONS)
    display_mode: DisplayMode | None = None
    sortable: bool | None = None
    filterable: bool | None = None
    rule_mode: RuleMode | None = None
    position: int | None = Field(default=None, ge=0, le=MAX_POSITION)
    archived: bool | None = None


class PaperFieldsBody(_Strict):
    values: dict[str, Any] = Field(default_factory=dict, max_length=MAX_FIELDS + 1)
    reset: list[str] = Field(default_factory=list, max_length=MAX_FIELDS + 1)


class BatchFieldsBody(_Strict):
    paper_ids: list[str] = Field(min_length=1, max_length=MAX_BATCH)
    field_key: str = Field(max_length=40)
    mode: Literal["set", "clear", "reset", "add", "remove"]
    value: Any = None


class AliasIn(_Strict):
    alias: str = Field(max_length=300)
    canonical_venue: str = Field(max_length=300)
    issn: str = Field(default="", max_length=40)


class AliasesBody(_Strict):
    """Either `aliases` or `csv` (header alias, canonical_venue, issn)."""

    base_version: int = Field(ge=0)
    aliases: list[AliasIn] | None = Field(default=None, max_length=MAX_ALIASES)
    csv: str | None = Field(default=None, max_length=MAX_UPLOAD_BYTES)
    source: Literal["manual", "import"] = "manual"


class RulesPreviewBody(_Strict):
    mode: Literal["replace", "upsert", "delete"] = "replace"
    rules: list[RuleIn] | None = Field(default=None, max_length=MAX_RULES)
    csv: str | None = None


class RulesBody(RulesPreviewBody):
    base_version: int = Field(ge=0)


class PackMetaIn(_Strict):
    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)
    author: str = Field(default="", max_length=200)
    pack_version: str = Field(default="", max_length=40)
    license_note: str = Field(default="", max_length=2000)


class PackMeta(PackMetaIn):
    exported_at: str | None = Field(default=None, max_length=40)
    includes_rules: bool = False


def _clean_meta(meta: PackMetaIn) -> dict[str, Any]:
    """Pack meta as an export writes it: the name like any name, the rest without control chars."""

    def line(text: str) -> str:
        if _has_control(text):
            raise _bad("分享包信息不能包含控制字符")
        return text.strip()

    cleaned: dict[str, Any] = {
        "name": clean_label(meta.name),
        "description": _clean_description(meta.description),
        "author": line(meta.author),
        "pack_version": line(meta.pack_version),
        "license_note": _clean_description(meta.license_note),
    }
    if isinstance(meta, PackMeta):
        cleaned["exported_at"] = None if meta.exported_at is None else line(meta.exported_at)
        cleaned["includes_rules"] = meta.includes_rules
    return cleaned


class PackGroup(_Strict):
    key: str = Field(max_length=40)
    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=500)
    position: int = Field(default=0, ge=0, le=MAX_POSITION)
    collapsed_default: bool = False


class PackField(_Strict):
    key: str = Field(max_length=40)
    label: str = Field(max_length=200)
    group_key: str | None = Field(default=None, max_length=40)
    value_type: ValueType
    allow_custom_values: bool = False
    display_mode: DisplayMode = "detail_only"
    sortable: bool = False
    filterable: bool = True
    rule_mode: RuleMode = "manual"
    source_field: Literal["venue"] = "venue"
    options: list[OptionIn] = Field(default_factory=list, max_length=MAX_OPTIONS)


class PackAlias(_Strict):
    alias: str = Field(max_length=300)
    canonical_venue: str = Field(max_length=300)
    issn: str = Field(default="", max_length=40)


class PackRule(RuleIn):
    field_key: str = Field(max_length=40)


class FieldPack(_Strict):
    schema_: str = Field(alias="schema")
    meta: PackMeta
    groups: list[PackGroup] = Field(default_factory=list, max_length=MAX_GROUPS)
    fields: list[PackField] = Field(default_factory=list, max_length=MAX_FIELDS)
    venue_aliases: list[PackAlias] = Field(default_factory=list, max_length=MAX_ALIASES)
    lookup_rules: list[PackRule] = Field(default_factory=list)


class PackExportBody(_Strict):
    group_keys: list[str] = Field(default_factory=list, max_length=MAX_GROUPS)
    field_keys: list[str] | None = Field(default=None, max_length=MAX_FIELDS + 1)
    include_aliases: bool = False
    include_rules: bool = False
    meta: PackMetaIn


class PackImportBody(_Strict):
    base_version: int = Field(ge=0)
    pack: FieldPack
    rule_resolution: dict[str, Literal["keep_local", "use_incoming"]] = Field(default_factory=dict)


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > cf.MAX_UPLOAD_BYTES:
            raise _bad("文件超过 10 MB 上限")
    return bytes(body)


def _parse(model: type[M], data: Any) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(part) for part in error["loc"])
        raise _bad(f"内容格式不正确：{where}（{error['msg']}）") from None


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):  # RecursionError: nested deeper than Python can follow
        raise _bad("不是有效的 JSON") from None


def _check_pack_schema(pack: Any) -> None:
    if not isinstance(pack, dict) or pack.get("schema") != PACK_SCHEMA:
        raise _bad("不是寻途字段分享包")


# --- share packs ----------------------------------------------------------------------------


def _plan_pack(db: sqlite3.Connection, pack: FieldPack) -> dict[str, Any]:
    """The cleaned pack against the local tables; problems go to `errors` instead of raising."""
    errors: list[str] = []

    def guard(fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return fn(*args)
        except HTTPException as exc:
            errors.append(str(exc.detail))
            return None

    meta = guard(_clean_meta, pack.meta)
    local_groups = {group["key"]: group for group in _groups(db)}
    local_fields = {field["key"]: field for field in _fields(db)}
    groups: list[dict[str, Any]] = []
    for group in pack.groups:
        key, name = guard(_key, group.key, "g"), guard(clean_label, group.name)
        if key is None or name is None:
            continue
        if any(g["key"] == key or g["name"].casefold() == name.casefold() for g in groups):
            errors.append(f"分享包中有重复的分组「{name}」")
            continue
        if any(
            g["name"].casefold() == name.casefold() and g["key"] != key
            for g in local_groups.values()
        ):
            errors.append(f"分组「{name}」与本地另一个分组重名")
        groups.append(
            {
                "key": key,
                "name": name,
                "description": guard(_clean_description, group.description) or "",
                "position": group.position,
                "collapsed_default": group.collapsed_default,
            }
        )
    group_keys = set(local_groups) | {group["key"] for group in groups}
    fields: list[dict[str, Any]] = []
    for item in pack.fields:
        if item.key == TAGS_FIELD_KEY:
            errors.append("分享包不能包含系统字段「文献标签」")
            continue
        key, label = guard(_key, item.key, "f"), guard(clean_label, item.label)
        options = guard(clean_options, item.options)
        if key is None or label is None or options is None:
            continue
        if any(f["key"] == key for f in fields):
            errors.append(f"分享包中有重复的字段「{key}」")
            continue
        if item.group_key and item.group_key not in group_keys:
            errors.append(f"字段「{label}」所在的分组不在分享包中")
        field = {
            "key": key,
            "label": label,
            "group_key": item.group_key,
            "value_type": item.value_type,
            "allow_custom_values": item.allow_custom_values,
            "options": options if item.value_type in SELECT_TYPES else [],
            "display_mode": item.display_mode,
            "sortable": item.sortable and item.value_type in SORTABLE_TYPES,
            "filterable": item.filterable,
            "rule_mode": item.rule_mode,
            "source_field": "venue",
            "is_system": False,
            "position": 0,
            "archived": False,
            "changes": [],
        }
        local = local_fields.get(key)
        if local is not None:
            if local["value_type"] != item.value_type:
                errors.append(f"字段「{label}」类型与本地不同，无法合并")
                continue
            local_options = {option["key"]: option for option in local["options"]}
            merged = dict(local_options)
            for option in field["options"]:
                before = local_options.get(option["key"])
                if before is None:
                    field["changes"].append(f"新增选项「{option['label']}」")
                elif before["label"] != option["label"]:
                    field["changes"].append(f"选项「{before['label']}」改名为「{option['label']}」")
                merged[option["key"]] = option
            folded = [option["label"].casefold() for option in merged.values()]
            if len(set(folded)) != len(folded) or len(merged) > cf.MAX_OPTIONS:
                errors.append(f"字段「{label}」合并后的选项重名或超过 {cf.MAX_OPTIONS} 个")
            field["merged_options"] = sorted(merged.values(), key=lambda option: option["order"])
        fields.append(field)
    by_key = {field["key"]: field for field in fields}
    incoming_rules: dict[str, list[PackRule]] = {}
    for rule in pack.lookup_rules:
        if rule.field_key not in by_key:
            errors.append(f"映射规则引用的字段「{rule.field_key}」不在分享包中")
            continue
        incoming_rules.setdefault(rule.field_key, []).append(rule)
    rules: dict[str, dict[Probe, tuple[str, Any]]] = {}
    for key, items in incoming_rules.items():
        field, local = by_key[key], local_fields.get(key)
        label = field["label"]
        # The rules land in the merged field: a local field keeps its rule mode and vocabulary.
        target = field if local is None else {**local, "options": field["merged_options"]}
        if target["rule_mode"] != "lookup_with_override":
            errors.append(f"字段「{label}」不是「期刊映射」字段，不能带映射规则")
            continue
        parsed, invalid = parse_rules(target, items, None)
        errors += [f"字段「{label}」第 {i['line']} 条规则：{i['reason']}" for i in invalid]
        if len(parsed) > cf.MAX_RULES:
            errors.append(f"字段「{label}」的映射规则超过 {cf.MAX_RULES} 条")
        rules[key] = parsed
    cleaned_aliases, alias_errors = clean_aliases(
        (line, alias.alias, alias.canonical_venue, alias.issn)
        for line, alias in enumerate(pack.venue_aliases, start=1)
    )
    errors += alias_errors
    local_aliases = {row[0] for row in db.execute("SELECT alias_norm FROM venue_aliases")}
    if len(local_aliases | {alias[0] for alias in cleaned_aliases}) > cf.MAX_ALIASES:
        errors.append(f"期刊别名最多 {cf.MAX_ALIASES} 条")
    return {
        "meta": meta,
        "groups": groups,
        "fields": fields,
        "rules": rules,
        "aliases": {alias[0]: alias for alias in cleaned_aliases},
        "errors": errors[:50],
        "local_groups": local_groups,
        "local_fields": local_fields,
    }


# --- router ---------------------------------------------------------------------------------


def create_custom_fields_router(
    *,
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], dict[str, Any]],
) -> APIRouter:
    router = APIRouter(prefix="/api")

    def mutate(base_version: int, apply: Callable[[sqlite3.Connection], T]) -> T:
        """One schema change: checked against `base_version`, version bumped, all or nothing."""
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if base_version != current_version(db):
                raise HTTPException(409, VERSION_CONFLICT)
            bump_version(db)
            return apply(db)

    @router.get("/custom-fields/schema")
    def get_schema() -> dict[str, Any]:
        with closing(connect()) as db:
            return schema_payload(db)

    # groups

    def unique_group_name(db: sqlite3.Connection, name: str, key: str) -> None:
        for group in _groups(db):
            if group["key"] != key and group["name"].casefold() == name.casefold():
                raise HTTPException(409, f"已有名为「{name}」的分组")

    @router.post("/field-groups", status_code=201)
    def create_group(body: GroupCreate) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            key, name = _key(body.key, "g"), clean_label(body.name)
            groups = _groups(db)
            if any(group["key"] == key for group in groups):
                raise HTTPException(409, f"分组标识「{key}」已存在")
            unique_group_name(db, name, key)
            if len(groups) >= cf.MAX_GROUPS:
                raise _bad(f"最多只能建 {cf.MAX_GROUPS} 个分组")
            position = body.position
            if position is None:
                position = min(max((group["position"] for group in groups), default=-1) + 1, cf.MAX_POSITION)
            now = time.time()
            db.execute(
                "INSERT INTO field_groups VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    name,
                    _clean_description(body.description),
                    position,
                    int(body.collapsed_default),
                    now,
                    now,
                ),
            )
            return schema_payload(db)

        return mutate(body.base_version, apply)

    @router.put("/field-groups/{key}")
    def update_group(key: str, body: GroupUpdate) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            group = next((g for g in _groups(db) if g["key"] == key), None)
            if group is None:
                raise HTTPException(404, "分组不存在")
            if body.name is not None:
                group["name"] = clean_label(body.name)
                unique_group_name(db, group["name"], key)
            if body.description is not None:
                group["description"] = _clean_description(body.description)
            if body.position is not None:
                group["position"] = body.position
            if body.collapsed_default is not None:
                group["collapsed_default"] = body.collapsed_default
            db.execute(
                "UPDATE field_groups SET name = ?, description = ?, position = ?, "
                "collapsed_default = ?, updated_at = ? WHERE key = ?",
                (
                    group["name"],
                    group["description"],
                    group["position"],
                    int(group["collapsed_default"]),
                    time.time(),
                    key,
                ),
            )
            return schema_payload(db)

        return mutate(body.base_version, apply)

    @router.delete("/field-groups/{key}")
    def delete_group(key: str, base_version: int = Query(ge=0)) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            if db.execute("DELETE FROM field_groups WHERE key = ?", (key,)).rowcount == 0:
                raise HTTPException(404, "分组不存在")
            db.execute("UPDATE field_definitions SET group_key = NULL WHERE group_key = ?", (key,))
            return schema_payload(db)

        return mutate(base_version, apply)

    # fields

    @router.post("/fields", status_code=201)
    def create_field(body: FieldCreate) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            key = _key(body.key, "f")
            fields = _fields(db)
            if any(field["key"] == key for field in fields):
                raise HTTPException(409, f"字段标识「{key}」已存在")
            if sum(not field["is_system"] for field in fields) >= cf.MAX_FIELDS:
                raise _bad(f"最多只能建 {cf.MAX_FIELDS} 个字段（含已归档）")
            position = body.position
            if position is None:
                position = min(max((field["position"] for field in fields), default=-1) + 1, cf.MAX_POSITION)
            field = {
                "key": key,
                "label": clean_label(body.label),
                "group_key": body.group_key or None,
                "value_type": body.value_type,
                "allow_custom_values": body.allow_custom_values,
                "options": clean_options(body.options),
                "display_mode": body.display_mode,
                "sortable": body.sortable,
                "filterable": body.filterable,
                "rule_mode": body.rule_mode,
                "source_field": "venue",
                "is_system": False,
                "position": position,
                "archived": False,
            }
            _check_field(db, field, fields)
            _save_field(db, field)
            return schema_payload(db)

        return mutate(body.base_version, apply)

    @router.put("/fields/{key}")
    def update_field(key: str, body: FieldUpdate) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            fields = _fields(db)
            current = next((field for field in fields if field["key"] == key), None)
            if current is None:
                raise HTTPException(404, "字段不存在")
            changes = {
                name: value
                for name, value in body.model_dump(exclude_unset=True).items()
                if name != "base_version" and (value is not None or name == "group_key")
            }
            if "label" in changes:
                changes["label"] = clean_label(changes["label"])
            if body.options is not None:
                changes["options"] = clean_options(body.options)
            if "group_key" in changes:
                changes["group_key"] = changes["group_key"] or None
            if current["is_system"] and any(
                current[name] != value
                for name, value in changes.items()
                if name not in SYSTEM_EDITABLE
            ):
                raise _bad("系统字段「文献标签」只能调整显示方式与位置")
            field = {**current, **changes}
            _check_field(db, field, fields)
            if field["rule_mode"] == "manual":  # rules no field reads would still block options
                db.execute("DELETE FROM field_lookup_rules WHERE field_key = ?", (key,))
            # With the vocabulary still open, so closing it in the same edit sees option keys.
            canonicalize_open_values(db, {**current, "options": field["options"]})
            _check_option_uses(db, current, field)
            _save_field(db, field)
            return schema_payload(db)

        return mutate(body.base_version, apply)

    @router.delete("/fields/{key}")
    def delete_field(key: str, base_version: int = Query(ge=0)) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            row = db.execute("SELECT is_system FROM field_definitions WHERE key = ?", (key,))
            found = row.fetchone()
            if found is None:
                raise HTTPException(404, "字段不存在")
            if found[0]:
                raise HTTPException(409, "系统字段「文献标签」不能删除")
            db.execute("DELETE FROM field_definitions WHERE key = ?", (key,))
            db.execute("DELETE FROM paper_field_values WHERE field_key = ?", (key,))
            db.execute("DELETE FROM field_lookup_rules WHERE field_key = ?", (key,))
            return schema_payload(db)

        return mutate(base_version, apply)

    # paper values (no base_version: they do not change the schema)

    def active_fields(db: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        return {field["key"]: field for field in _fields(db) if not field["archived"]}

    def known(fields: dict[str, dict[str, Any]], key: str) -> dict[str, Any]:
        if key not in fields:
            raise _bad(f"字段「{key}」不存在或已归档")
        return fields[key]

    @router.put("/papers/{ident}/fields")
    def save_paper_fields(ident: str, body: PaperFieldsBody) -> dict[str, Any]:
        paper = get_paper(ident)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            fields = active_fields(db)
            for key in body.reset:
                known(fields, key)
            for key, value in body.values.items():
                _write_value(db, ident, key, validate_value(known(fields, key), value))
            _reset_values(db, [(ident, key) for key in body.reset])
            projection = project_papers(db, [paper])[ident]
        return {"paper_id": ident, "custom_fields": projection, "tags": paper_tags(projection)}

    @router.post("/papers/batch/fields")
    def batch_fields(body: BatchFieldsBody) -> dict[str, int]:
        ids = list(dict.fromkeys(body.paper_ids))
        if body.mode == "set" and body.value is None:  # 清空 is its own mode
            raise _bad("请提供要设置的值")
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            field = known(active_fields(db), body.field_key)
            if body.mode in ("add", "remove") and field["value_type"] != "multi_select":
                raise _bad("只有多选字段可以批量添加或移除")
            rows = db.execute(
                "SELECT id, payload FROM papers WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(ids),),
            )
            papers = {str(row[0]): json.loads(row[1]) for row in rows}
            if missing := [pid for pid in ids if pid not in papers]:
                raise HTTPException(404, f"论文不存在：{missing[0]}")
            if body.mode == "reset":
                return {"updated": _reset_values(db, [(pid, body.field_key) for pid in ids])}
            if body.mode in ("set", "clear"):
                value = None if body.mode == "clear" else validate_value(field, body.value)
                for pid in ids:
                    _write_value(db, pid, body.field_key, value)
                return {"updated": len(ids)}
            items = validate_value(field, body.value)
            if not items:
                raise _bad("请选择要添加或移除的值")
            projection = project_papers(db, papers.values())
            updated = 0
            for pid in ids:
                base = (projection[pid].get(body.field_key) or {}).get("value") or []
                after = (
                    list(dict.fromkeys([*base, *items]))
                    if body.mode == "add"
                    else [item for item in base if item not in items]
                )
                if body.mode == "add":  # what add makes is held to the field's limits, like an edit
                    after = validate_value(field, after)
                if after != base:
                    _write_value(db, pid, body.field_key, after)
                    updated += 1
            return {"updated": updated}

    # venue aliases

    def alias_result(db: sqlite3.Connection) -> dict[str, int]:
        count = int(db.execute("SELECT COUNT(*) FROM venue_aliases").fetchone()[0])
        return {"count": count, "version": current_version(db)}

    @router.get("/venue-aliases")
    def list_aliases() -> dict[str, Any]:
        with closing(connect()) as db:
            rows = db.execute(
                "SELECT alias_norm, canonical_venue, issn, source, updated_at FROM venue_aliases "
                "ORDER BY alias_norm"
            )
            keys = ("alias_norm", "canonical_venue", "issn", "source", "updated_at")
            return {"aliases": [dict(zip(keys, row, strict=True)) for row in rows]}

    def save_aliases(body: AliasesBody) -> dict[str, int]:
        if (body.aliases is None) == (body.csv is None):
            raise _bad("请提供别名列表或 CSV 其中一种")
        rows: Iterable[AliasRow] = (
            _alias_csv_rows(body.csv)
            if body.csv is not None
            else (
                (line, alias.alias, alias.canonical_venue, alias.issn)
                for line, alias in enumerate(body.aliases or [], start=1)
            )
        )
        cleaned, invalid = clean_aliases(rows)
        if invalid:
            raise _bad(f"别名表中有 {len(invalid)} 行无效：{'；'.join(invalid[:5])}")

        def apply(db: sqlite3.Connection) -> dict[str, int]:
            now = time.time()
            db.executemany(
                "INSERT INTO venue_aliases VALUES (?, ?, ?, ?, ?) ON CONFLICT(alias_norm) DO UPDATE "
                "SET canonical_venue = excluded.canonical_venue, issn = excluded.issn, "
                "source = excluded.source, updated_at = excluded.updated_at",
                [(norm, canonical, issn, body.source, now) for norm, canonical, issn in cleaned],
            )
            result = alias_result(db)
            if result["count"] > cf.MAX_ALIASES:
                raise _bad(f"期刊别名最多 {cf.MAX_ALIASES} 条")
            return result

        return mutate(body.base_version, apply)

    @router.put("/venue-aliases")
    async def put_aliases(request: Request) -> dict[str, int]:
        body = _parse(AliasesBody, _json(await _read_body(request)))
        return await run_in_threadpool(save_aliases, body)

    @router.delete("/venue-aliases")
    def delete_alias(
        alias: str = Query(min_length=1, max_length=300), base_version: int = Query(ge=0)
    ) -> dict[str, int]:
        def apply(db: sqlite3.Connection) -> dict[str, int]:
            deleted = db.execute(
                "DELETE FROM venue_aliases WHERE alias_norm IN (?, ?)",
                (alias, normalize_venue(alias)),
            )
            if deleted.rowcount == 0:
                raise HTTPException(404, "别名不存在")
            return alias_result(db)

        return mutate(base_version, apply)

    # lookup rules

    @router.get("/fields/{key}/lookup-rules")
    def list_rules(key: str) -> dict[str, Any]:
        with closing(connect()) as db:
            if not db.execute("SELECT 1 FROM field_definitions WHERE key = ?", (key,)).fetchone():
                raise HTTPException(404, "字段不存在")
            table = _rule_table(db, key)
        rules = [
            {"match_kind": kind, "match_key_norm": norm, "pattern": pattern, "value": value}
            for (kind, norm), (pattern, value) in sorted(table.items())
        ]
        return {"field_key": key, "rules": rules, "count": len(rules)}

    def save_rules(key: str, body: RulesBody) -> dict[str, int]:
        def apply(db: sqlite3.Connection) -> dict[str, int]:
            field = _lookup_field(db, key)
            parsed, invalid = parse_rules(
                field, body.rules, body.csv, need_value=body.mode != "delete"
            )
            if invalid:
                lines = "；".join(f"第 {i['line']} 行：{i['reason']}" for i in invalid[:5])
                raise _bad(f"规则表中有 {len(invalid)} 行无效：{lines}")
            if body.mode == "replace":
                db.execute("DELETE FROM field_lookup_rules WHERE field_key = ?", (key,))
            if body.mode == "delete":
                db.executemany(
                    "DELETE FROM field_lookup_rules WHERE field_key = ? AND match_kind = ? "
                    "AND match_key_norm = ?",
                    [(key, kind, norm) for kind, norm in parsed],
                )
            else:
                _insert_rules(db, key, parsed)
            count = _rule_count(db, key)
            if count > cf.MAX_RULES:
                raise _bad(f"一个字段最多 {cf.MAX_RULES} 条映射规则")
            return {"count": count, "version": current_version(db)}

        return mutate(body.base_version, apply)

    @router.put("/fields/{key}/lookup-rules")
    async def put_rules(key: str, request: Request) -> dict[str, int]:
        body = _parse(RulesBody, _json(await _read_body(request)))
        return await run_in_threadpool(save_rules, key, body)

    def preview_rules(key: str, body: RulesPreviewBody) -> dict[str, Any]:
        with closing(connect()) as db:
            field = _lookup_field(db, key)
            _, aliases, rules, manual_rows = load_projection_inputs(db)
            papers = [json.loads(row[0]) for row in db.execute("SELECT payload FROM papers")]
        current = rules.get(key, {})
        invalid: list[dict[str, Any]] = []
        candidate = current
        if body.rules is not None or body.csv is not None:
            parsed, invalid = parse_rules(
                field, body.rules, body.csv, need_value=body.mode != "delete"
            )
            incoming = _values_only(parsed)
            if body.mode == "replace":
                candidate = incoming
            elif body.mode == "upsert":
                candidate = {**current, **incoming}
            else:
                candidate = {probe: v for probe, v in current.items() if probe not in incoming}
        manual = {paper_id for paper_id, field_key in manual_rows if field_key == key}
        counts = Counter[str]()
        unmatched: dict[str, dict[str, Any]] = {}
        cache: dict[str, list[tuple[Probe, str]]] = {}
        for paper in papers:
            probes = _probes(paper, aliases, cache)
            new = _rule_hit(probes, candidate)
            if str(paper.get("id")) in manual:
                counts["manual_skipped"] += new is not None
                continue
            old = _rule_hit(probes, current)
            if new is not None:
                counts["matched"] += 1
                counts["unchanged" if old is not None and old[0] == new[0] else "changed"] += 1
                continue
            counts["changed"] += old is not None
            venue = paper.get("venue") if isinstance(paper.get("venue"), str) else ""
            issns = normalize_issns(paper.get("issn"))
            norm = normalize_venue(venue)
            if not norm and not issns:
                continue
            # A venue that normalises to nothing ("2024") cannot be an alias: list it nameless.
            entry = unmatched.setdefault(
                norm, {"venue": _venue_label(venue) if norm else "", "count": 0, "issn": []}
            )
            entry["count"] += 1
            entry["issn"] = list(dict.fromkeys([*entry["issn"], *issns]))
        return {
            "total_papers": len(papers),
            "matched": counts["matched"],
            "changed": counts["changed"],
            "unchanged": counts["unchanged"],
            "manual_skipped": counts["manual_skipped"],
            "unmatched": sorted(unmatched.values(), key=lambda e: (-e["count"], e["venue"]))[:200],
            "invalid": invalid[:cf.MAX_LINES],
            "rule_count": len(candidate),
        }

    @router.post("/fields/{key}/lookup-rules/preview")
    async def post_rules_preview(key: str, request: Request) -> dict[str, Any]:
        body = _parse(RulesPreviewBody, _json(await _read_body(request)))
        return await run_in_threadpool(preview_rules, key, body)

    # share packs

    @router.post("/custom-fields/pack/export")
    def export_pack(body: PackExportBody) -> dict[str, Any]:
        meta = body.meta
        with closing(connect()) as db:
            groups = {group["key"]: group for group in _groups(db)}
            if unknown := [key for key in body.group_keys if key not in groups]:
                raise _bad(f"分组不存在：{unknown[0]}")
            wanted, explicit = set(body.group_keys), set(body.field_keys or [])
            fields = [
                field
                for field in _fields(db)
                if not field["is_system"]
                and (
                    field["key"] in explicit
                    or (not field["archived"] and field["group_key"] in wanted)
                )
            ]
            exported_groups = wanted | {
                field["group_key"] for field in fields if field["group_key"]
            }
            aliases = _aliases(db) if body.include_aliases else {}
            rules = (
                {f["key"]: _rule_table(db, f["key"]) for f in fields} if body.include_rules else {}
            )
        field_keys = (
            "key",
            "label",
            "group_key",
            "value_type",
            "allow_custom_values",
            "display_mode",
            "sortable",
            "filterable",
            "rule_mode",
            "source_field",
            "options",
        )
        return {
            "schema": PACK_SCHEMA,
            "meta": {
                **_clean_meta(meta),
                "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "includes_rules": body.include_rules,
            },
            "groups": [group for key, group in groups.items() if key in exported_groups],
            "fields": [{name: field[name] for name in field_keys} for field in fields],
            "venue_aliases": [
                {"alias": norm, "canonical_venue": alias["canonical_venue"], "issn": alias["issn"]}
                for norm, alias in sorted(aliases.items())
            ],
            "lookup_rules": [
                {"field_key": key, "match_kind": kind, "pattern": pattern, "value": value}
                for key, table in rules.items()
                for (kind, _), (pattern, value) in sorted(table.items())
            ],
        }

    def preview_pack(pack: FieldPack) -> dict[str, Any]:
        with closing(connect()) as db:
            plan = _plan_pack(db, pack)
            local_aliases = _aliases(db)
            local_rules = {key: _rule_table(db, key) for key in plan["rules"]}
            for field in plan["fields"]:
                local = plan["local_fields"].get(field["key"])
                if field["key"] not in local_rules or local is None:
                    continue
                if field["merged_options"] != local["options"]:
                    # The import names what was typed before the option by its key first.
                    merged = {**local, "options": field["merged_options"]}
                    local_rules[field["key"]] = {
                        probe: (pattern, canonical_open_value(merged, value))
                        for probe, (pattern, value) in local_rules[field["key"]].items()
                    }
            _, _, all_rules, manual_rows = load_projection_inputs(db)
            papers = [json.loads(row[0]) for row in db.execute("SELECT payload FROM papers")]
        local_groups, local_fields = plan["local_groups"], plan["local_fields"]
        groups = []
        for group in plan["groups"]:
            local = local_groups.get(group["key"])
            entry = {"op": "+", "key": group["key"], "name": group["name"]}
            if local is not None:
                # Import keeps a local group as it is (name included), so nothing changes.
                entry["op"] = "="
                entry["local_name"] = local["name"]
            groups.append(entry)
        fields = [
            {
                "op": "+" if field["key"] not in local_fields else "~" if field["changes"] else "=",
                "key": field["key"],
                "label": field["label"],
                "changes": field["changes"],
            }
            for field in plan["fields"]
        ]
        alias_counts = Counter[str]()
        alias_lines: list[dict[str, Any]] = []
        for norm, canonical, issn in plan["aliases"].values():
            local_alias = local_aliases.get(norm)
            if local_alias is None:
                kind, line = "add", {"op": "+", "alias": norm, "canonical_venue": canonical}
            elif (local_alias["canonical_venue"], local_alias["issn"]) == (canonical, issn):
                alias_counts["same"] += 1
                continue
            else:
                kind = "differ"
                line = {
                    "op": "~",
                    "alias": norm,
                    "canonical_venue": canonical,
                    "local_canonical_venue": local_alias["canonical_venue"],
                }
            alias_counts[kind] += 1
            if len(alias_lines) < cf.MAX_LINES:
                alias_lines.append(line)
        rules = []
        for key, incoming in plan["rules"].items():
            diff = _rule_diff(local_rules[key], incoming)
            changed = diff["add"] + diff["change"] + diff["remove"]
            rules.append(
                {
                    "field_key": key,
                    "label": next(f["label"] for f in plan["fields"] if f["key"] == key),
                    "local_count": len(local_rules[key]),
                    "incoming_count": len(incoming),
                    "conflict": bool(local_rules[key]) and changed > 0,
                    **diff,
                }
            )
        after_aliases = {
            **{norm: {"canonical_venue": c, "issn": i} for norm, c, i in plan["aliases"].values()},
            **local_aliases,
        }
        estimated = {}
        for field in plan["fields"]:
            effective = local_fields.get(field["key"], field)
            if effective["rule_mode"] != "lookup_with_override":
                continue
            key = field["key"]
            table = (
                _values_only(plan["rules"][key]) if key in plan["rules"] else all_rules.get(key, {})
            )
            projected = resolve_paper_fields(
                papers, [effective], after_aliases, {key: table}, manual_rows
            )
            # Rule hits only, as the rule preview counts 命中: a manual value is no match.
            estimated[key] = sum(
                1 for values in projected.values() if values.get(key, {}).get("source") == "rule"
            )
        return {
            "meta": plan["meta"] or pack.meta.model_dump(),  # as sent when it has errors
            "groups": groups,
            "fields": fields,
            "aliases": {
                "add": alias_counts["add"],
                "same": alias_counts["same"],
                "differ": alias_counts["differ"],
                "lines": alias_lines,
            },
            "rules": rules,
            "estimated_matches": estimated,
            "errors": plan["errors"],
        }

    @router.post("/custom-fields/pack/preview")
    async def post_pack_preview(request: Request) -> dict[str, Any]:
        data = _json(await _read_body(request))
        _check_pack_schema(data)
        return await run_in_threadpool(preview_pack, _parse(FieldPack, data))

    def import_pack(body: PackImportBody) -> dict[str, Any]:
        def apply(db: sqlite3.Connection) -> dict[str, Any]:
            plan = _plan_pack(db, body.pack)
            if plan["errors"]:
                raise _bad("；".join(plan["errors"][:5]))
            local_groups, local_fields = plan["local_groups"], plan["local_fields"]
            new_groups = [g for g in plan["groups"] if g["key"] not in local_groups]
            if len(local_groups) + len(new_groups) > cf.MAX_GROUPS:
                raise _bad(f"最多只能建 {cf.MAX_GROUPS} 个分组")
            now = time.time()
            top = max((g["position"] for g in local_groups.values()), default=-1)
            for offset, group in enumerate(new_groups):
                db.execute(
                    "INSERT INTO field_groups VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        group["key"],
                        group["name"],
                        group["description"],
                        min(top + 1 + offset, cf.MAX_POSITION),
                        int(group["collapsed_default"]),
                        now,
                        now,
                    ),
                )
            fields_now = list(local_fields.values())
            new_fields = [f for f in plan["fields"] if f["key"] not in local_fields]
            if sum(not f["is_system"] for f in fields_now) + len(new_fields) > cf.MAX_FIELDS:
                raise _bad(f"最多只能建 {cf.MAX_FIELDS} 个字段（含已归档）")
            top = max((f["position"] for f in fields_now), default=-1)
            position = min(top + 1, cf.MAX_POSITION)
            updated = 0
            for field in plan["fields"]:
                local = local_fields.get(field["key"])
                if local is None:
                    field = {**field, "position": position}
                    position = min(position + 1, cf.MAX_POSITION)
                    if (
                        field["display_mode"] in ROW_MODES
                        and _row_fields(fields_now) >= cf.MAX_ROW_FIELDS
                    ):
                        field["display_mode"] = "detail_only"
                    _save_field(db, field)
                    fields_now.append(field)
                elif field["merged_options"] != local["options"]:
                    _save_field(db, {**local, "options": field["merged_options"]})
                    canonicalize_open_values(db, {**local, "options": field["merged_options"]})
                    updated += 1
            aliases_added = 0
            for norm, canonical, issn in plan["aliases"].values():
                aliases_added += db.execute(
                    "INSERT OR IGNORE INTO venue_aliases VALUES (?, ?, ?, 'pack', ?)",
                    (norm, canonical, issn, now),
                ).rowcount
            outcome: dict[str, str] = {}
            for key, incoming in plan["rules"].items():
                local_table = _rule_table(db, key)
                if not local_table:
                    outcome[key] = "added"
                elif _values_only(local_table) == _values_only(incoming):
                    outcome[key] = "unchanged"
                    continue
                elif body.rule_resolution.get(key) == "use_incoming":
                    db.execute("DELETE FROM field_lookup_rules WHERE field_key = ?", (key,))
                    outcome[key] = "replaced"
                else:
                    outcome[key] = "kept"
                    continue
                _insert_rules(db, key, incoming)
            return {
                "version": current_version(db),
                "groups_added": len(new_groups),
                "fields_added": len(new_fields),
                "fields_updated": updated,
                "aliases_added": aliases_added,
                "rules": outcome,
            }

        return mutate(body.base_version, apply)

    @router.post("/custom-fields/pack/import")
    async def post_pack_import(request: Request) -> dict[str, Any]:
        data = _json(await _read_body(request))
        _check_pack_schema(data.get("pack") if isinstance(data, dict) else None)
        return await run_in_threadpool(import_pack, _parse(PackImportBody, data))

    return router
