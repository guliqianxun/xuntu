"""User-defined paper fields: groups, typed fields, venue lookup rules and share packs (issue #20).

A value that a rule gives is never stored: `resolve_paper_fields` projects it at read time, so an
edited rule or alias shows at once. Only manual edits live in `paper_field_values`, an explicit
clear as JSON `null` and 「恢复自动匹配」 as RESET_VALUE_JSON (read as no row, but stamped, so a
backup or peer merge keeps the reset). Groups and fields are keyed by a stable `key`, so backups,
share packs and peer sync need no id translation. Paper tags are the system field `tags`.
"""

from __future__ import annotations

import csv
import html
import io
import json
import math
import re
import secrets
import sqlite3
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.schema_migrations import (
    MAX_TAG_CHARS,
    MAX_TAGS,
    TAGS_FIELD_KEY,
    clean_tags,
    merge_paper_tags,
)
from xuntu.core.schema_migrations import migrate_payload_tags as migrate_payload_tags

MAX_FIELDS = 50
MAX_GROUPS = 15
MAX_ROW_FIELDS = 2
MAX_RULES = 50_000
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_BATCH = 200
MAX_OPTIONS = 200
MAX_ALIASES = 50_000
MAX_LINES = 500
MAX_POSITION = 100_000
MAX_ITEMS, MAX_ITEM_CHARS = 50, 80  # multi_select fields other than tags
RESET_VALUE_JSON = '{"reset": true}'  # 恢复自动匹配: no value, newer than the one it replaced
TAGS_LABEL = "文献标签"  # the system field in messages, as the UI names it
LIMITS = {
    "max_fields": MAX_FIELDS,
    "max_groups": MAX_GROUPS,
    "max_row_fields": MAX_ROW_FIELDS,
    "max_rules": MAX_RULES,
    "max_upload_bytes": MAX_UPLOAD_BYTES,
    "max_batch": MAX_BATCH,
}
PACK_SCHEMA = "xuntu-field-pack@1"
VERSION_CONFLICT = "字段配置已在其他操作中更新，请刷新后重试"
ROW_MODES = ("row_meta", "row_badge")
SELECT_TYPES = ("single_select", "multi_select")
SORTABLE_TYPES = ("single_select", "number")
SYSTEM_EDITABLE = {"display_mode", "filterable", "position", "group_key"}
TAGS_DEFINITION: dict[str, Any] = {
    "key": TAGS_FIELD_KEY,
    "label": TAGS_LABEL,
    "value_type": "multi_select",
    "allow_custom_values": True,
    "options": [],
}
FIELD_COLUMNS = (
    "key, label, group_key, value_type, allow_custom_values, options_json, display_mode, "
    "sortable, filterable, rule_mode, source_field, is_system, position, archived"
)
HEADER_ROLES = {
    "issn": "issn",
    "eissn": "issn",
    "venue": "venue",
    "刊名": "venue",
    "期刊": "venue",
    "value": "value",
    "分区": "value",
}
ALIAS_HEADER_ROLES = {
    "alias": "alias",
    "别名": "alias",
    "canonical_venue": "canonical_venue",
    "标准刊名": "canonical_venue",
    "刊名": "canonical_venue",
    "issn": "issn",
}

KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
OPTION_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
ISSN_RE = re.compile(r"\d{7}[\dX]")
ISSN_SPLIT = re.compile(r"[,;/\s]+")
YEAR_RE = re.compile(r"(?:19|20)\d\d")
NOT_ALNUM = re.compile(r"[\W_]+")  # \w is isalnum() plus "_"
DASHES = str.maketrans(dict.fromkeys("‐‑‒–—―−", "-"))

ValueType = Literal["single_select", "multi_select", "text", "number"]
DisplayMode = Literal["hidden", "detail_only", "row_meta", "row_badge"]
RuleMode = Literal["manual", "lookup_with_override"]
Tone = Literal["neutral", "accent", "ok", "warn", "danger", "info", "purple"]
MatchKind = Literal["issn", "venue_norm"]
Probe = tuple[str, str]
Projection = dict[str, dict[str, dict[str, Any]]]


# --- normalisation --------------------------------------------------------------------------


def normalize_issn(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    kept = "".join(ch for ch in unicodedata.normalize("NFKC", raw) if ch in "0123456789Xx")
    kept = kept.upper()
    return kept if ISSN_RE.fullmatch(kept) else None


def normalize_issns(value: object) -> list[str]:
    items = [value] if isinstance(value, str) else value if isinstance(value, list | tuple) else []
    parts = (part for item in items if isinstance(item, str) for part in ISSN_SPLIT.split(item))
    return list(dict.fromkeys(issn for part in parts if (issn := normalize_issn(part))))


def normalize_venue(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = unicodedata.normalize("NFKC", html.unescape(html.unescape(raw)))
    text = text.translate(DASHES).casefold().replace("&", " and ")
    words = NOT_ALNUM.sub(" ", text).split()
    if words[:1] == ["the"]:
        words = words[1:]
    for _ in range(2):
        if words and YEAR_RE.fullmatch(words[-1]):
            words.pop()
    return " ".join(words)


# --- validation -----------------------------------------------------------------------------


def _bad(detail: str) -> HTTPException:
    return HTTPException(422, detail)


def _has_control(text: str, allowed: str = "") -> bool:
    # DEL counts too: clean_tags drops it, so a value that kept it would differ between machines.
    return any((ord(ch) < 32 or ord(ch) == 127) and ch not in allowed for ch in text)


def clean_label(value: str, *, limit: int = 60) -> str:
    text = value.strip()
    if not 1 <= len(text) <= limit:
        raise _bad(f"名称需为 1–{limit} 个字符")
    if _has_control(text) or "<" in text or ">" in text:
        raise _bad(f"名称「{text}」不能包含控制字符或尖括号")
    return text


def _clean_description(value: str) -> str:
    text = value.strip()
    if _has_control(text, "\t\n"):
        raise _bad("说明不能包含控制字符")
    return text


def _key(requested: str | None, prefix: str) -> str:
    key = (requested or "").strip() or f"{prefix}_{secrets.token_hex(4)}"
    if not KEY_RE.fullmatch(key):
        raise _bad(f"标识「{key}」需以小写字母开头，只含小写字母、数字和下划线，最长 40 个字符")
    return key


def _option_key(field: dict[str, Any], text: str) -> str | None:
    """The key of the option `text` names (its key or its label, any case), else None."""
    options = field.get("options") or []
    folded = text.casefold()
    if any(option["key"] == folded for option in options):
        return folded
    return next((o["key"] for o in options if o["label"].casefold() == folded), None)


def is_reset_marker(raw_json: str) -> bool:
    """A stored 「恢复自动匹配」: read as no manual row; merged by updated_at like any other row."""
    return raw_json == RESET_VALUE_JSON


def validate_value(field: dict[str, Any], value: Any) -> Any:
    """The value to store for `field`, or 422. `None` is an explicit clear."""
    if value is None:
        return None
    kind = field["value_type"]
    is_tags = field.get("key") == TAGS_FIELD_KEY
    label = TAGS_LABEL if is_tags else field.get("label") or field.get("key")
    if kind == "text":
        if not isinstance(value, str):
            raise _bad(f"字段「{label}」需要填写文字")
        text = value.strip()
        if not text:
            raise _bad("请填写内容或选择清空")
        if len(text) > 2000 or _has_control(text, "\t\n"):
            raise _bad(f"字段「{label}」的内容超过 2000 字或含有控制字符")
        return text
    if kind == "number":
        number = value
        if isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                number = None
        if (
            isinstance(number, bool)
            or not isinstance(number, int | float)
            or (isinstance(number, float) and not math.isfinite(number))
        ):
            raise _bad(f"字段「{label}」需要填写数字")
        return number
    if kind == "single_select":
        key = _option_key(field, value.strip()) if isinstance(value, str) else None
        if key is None:
            raise _bad(f"「{value}」不是字段「{label}」的选项")
        return key
    most, chars = (MAX_TAGS, MAX_TAG_CHARS) if is_tags else (MAX_ITEMS, MAX_ITEM_CHARS)
    if not isinstance(value, list) or len(value) > most:
        raise _bad(f"字段「{label}」需要不超过 {most} 项的列表")
    items: list[str] = []
    for item in value:
        text = item.strip() if isinstance(item, str) else ""
        if not 1 <= len(text) <= chars or _has_control(text):
            raise _bad(f"字段「{label}」的每一项需为 1–{chars} 个字符")
        key = _option_key(field, text)  # an open vocabulary still stores a named option by key
        if key is None and not field.get("allow_custom_values"):
            raise _bad(f"「{text}」不是字段「{label}」的选项")
        items.append(key or text)
    return list(dict.fromkeys(items))


def canonical_open_value(field: dict[str, Any], value: Any) -> Any:
    """`value` as validate_value stores it now in an open multi-select with options: an item
    naming an option by its key. Anything else (clears, reset markers, other fields) as it is."""
    if not (
        field["value_type"] == "multi_select" and field["allow_custom_values"] and field["options"]
    ):
        return value
    if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
        return value
    return list(dict.fromkeys(_option_key(field, item) or item for item in value))


def canonicalize_open_values(db: sqlite3.Connection, field: dict[str, Any]) -> None:
    """Rewrite what an open multi-select stored before an option existed (canonical_open_value).
    Stamps are left alone, so two machines that rewrite one row still hold the same row."""
    if not (field["value_type"] == "multi_select" and field["allow_custom_values"]):
        return
    if not field["options"]:
        return
    for table, column in (
        ("paper_field_values", "value_json"),
        ("field_lookup_rules", "target_value_json"),
    ):
        query = f"SELECT DISTINCT {column} FROM {table} WHERE field_key = ?"
        rewrites = []
        for (raw,) in db.execute(query, (field["key"],)).fetchall():
            value = json.loads(raw)
            items = canonical_open_value(field, value)
            if items != value:
                rewrites.append((json.dumps(items, ensure_ascii=False), field["key"], raw))
        db.executemany(
            f"UPDATE {table} SET {column} = ? WHERE field_key = ? AND {column} = ?", rewrites
        )


class OptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(default="", max_length=40)
    label: str = Field(max_length=200)
    order: int | None = None
    tone: Tone = "neutral"


def clean_options(options: Iterable[OptionIn]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    keys: set[str] = set()
    labels: set[str] = set()
    for index, option in enumerate(options):
        label = clean_label(option.label)
        key = option.key.strip() or f"o_{secrets.token_hex(3)}"
        if not OPTION_KEY_RE.fullmatch(key):
            raise _bad(f"选项标识「{key}」格式不正确")
        if key in keys or label.casefold() in labels:
            raise _bad(f"选项「{label}」重复")
        keys.add(key)
        labels.add(label.casefold())
        order = index if option.order is None else option.order
        cleaned.append({"key": key, "label": label, "order": order, "tone": option.tone})
    if len(cleaned) > MAX_OPTIONS:
        raise _bad(f"一个字段最多 {MAX_OPTIONS} 个选项")
    return sorted(cleaned, key=lambda option: option["order"])


# --- reading the tables ---------------------------------------------------------------------


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    row = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    return row.fetchone() is not None


def _field(row: Any) -> dict[str, Any]:
    return {
        "key": row[0],
        "label": row[1],
        "group_key": row[2],
        "value_type": row[3],
        "allow_custom_values": bool(row[4]),
        "options": json.loads(row[5]),
        "display_mode": row[6],
        "sortable": bool(row[7]),
        "filterable": bool(row[8]),
        "rule_mode": row[9],
        "source_field": row[10],
        "is_system": bool(row[11]),
        "position": row[12],
        "archived": bool(row[13]),
    }


def _fields(db: sqlite3.Connection) -> list[dict[str, Any]]:
    query = f"SELECT {FIELD_COLUMNS} FROM field_definitions ORDER BY position, key"
    return [_field(row) for row in db.execute(query)]


def _groups(db: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT key, name, description, position, collapsed_default FROM field_groups "
        "ORDER BY position, key"
    )
    return [
        {
            "key": row[0],
            "name": row[1],
            "description": row[2],
            "position": row[3],
            "collapsed_default": bool(row[4]),
        }
        for row in rows
    ]


def _rule_table(db: sqlite3.Connection, field_key: str) -> dict[Probe, tuple[str, Any]]:
    rows = db.execute(
        "SELECT match_kind, match_key_norm, raw_pattern, target_value_json FROM field_lookup_rules "
        "WHERE field_key = ?",
        (field_key,),
    )
    return {(row[0], row[1]): (row[2], json.loads(row[3])) for row in rows}


def _aliases(db: sqlite3.Connection) -> dict[str, dict[str, str]]:
    rows = db.execute("SELECT alias_norm, canonical_venue, issn FROM venue_aliases")
    return {row[0]: {"canonical_venue": row[1], "issn": row[2]} for row in rows}


def current_version(db: sqlite3.Connection) -> int:
    if not _has_table(db, "custom_fields_version"):
        return 0
    row = db.execute("SELECT version FROM custom_fields_version WHERE id = 1").fetchone()
    return int(row[0]) if row else 0


def bump_version(db: sqlite3.Connection) -> None:
    if _has_table(db, "custom_fields_version"):
        db.execute("UPDATE custom_fields_version SET version = version + 1 WHERE id = 1")


def schema_payload(db: sqlite3.Connection) -> dict[str, Any]:
    def counts(query: str, *args: str) -> dict[str, int]:
        return {row[0]: int(row[1]) for row in db.execute(query, args)}

    values = counts(
        "SELECT field_key, COUNT(*) FROM paper_field_values "
        "WHERE value_json NOT IN (?, '[]', 'null') GROUP BY field_key",  # papers holding a value
        RESET_VALUE_JSON,
    )
    rules = counts("SELECT field_key, COUNT(*) FROM field_lookup_rules GROUP BY field_key")
    return {
        "version": current_version(db),
        "groups": _groups(db),
        "fields": [
            {
                **field,
                "rule_count": rules.get(field["key"], 0),
                "value_count": values.get(field["key"], 0),
            }
            for field in _fields(db)
        ],
        "alias_count": db.execute("SELECT COUNT(*) FROM venue_aliases").fetchone()[0],
        "limits": LIMITS,
    }


# --- read-time projection -------------------------------------------------------------------


def _probes(
    paper: dict[str, Any],
    aliases: dict[str, dict[str, str]],
    cache: dict[str, list[tuple[Probe, str]]],
) -> list[tuple[Probe, str]]:
    """Lookup keys for a paper in priority order: its ISSNs, its venue, then its venue's alias."""
    raw = paper.get("venue")
    venue_raw = raw if isinstance(raw, str) else ""
    venue_part = cache.get(venue_raw)
    if venue_part is None:
        venue_part = []
        venue = normalize_venue(venue_raw)
        if venue:
            venue_part.append((("venue_norm", venue), "venue_exact"))
            alias = aliases.get(venue)
            if alias:
                if alias_issn := normalize_issn(alias.get("issn") or ""):
                    venue_part.append((("issn", alias_issn), "venue_alias"))
                if alias_venue := normalize_venue(alias.get("canonical_venue")):
                    venue_part.append((("venue_norm", alias_venue), "venue_alias"))
        cache[venue_raw] = venue_part
    issns = paper.get("issn")
    if not issns:
        return venue_part
    return [(("issn", issn), "issn") for issn in normalize_issns(issns)] + venue_part


def _rule_hit(probes: list[tuple[Probe, str]], table: dict[Probe, Any]) -> tuple[Any, str] | None:
    for probe, matched_by in probes:
        if probe in table:
            return table[probe], matched_by
    return None


def resolve_paper_fields(
    papers: Iterable[dict[str, Any]],
    definitions: list[dict[str, Any]],
    aliases: dict[str, dict[str, str]],
    rules: dict[str, dict[Probe, Any]],
    manual_rows: dict[tuple[str, str], str],
) -> Projection:
    """paper_id → field_key → {value, source, matched_by?} for every non-archived field that has one."""
    active = [field for field in definitions if not field.get("archived")]
    active_keys = {field["key"] for field in active}
    lookups = [
        (field["key"], rules[field["key"]])
        for field in active
        if field.get("rule_mode") == "lookup_with_override" and rules.get(field["key"])
    ]
    manual: dict[str, dict[str, str]] = {}
    for (paper_id, field_key), raw in manual_rows.items():
        if field_key in active_keys and not is_reset_marker(raw):
            manual.setdefault(paper_id, {})[field_key] = raw
    cache: dict[str, list[tuple[Probe, str]]] = {}
    out: Projection = {}
    for paper in papers:
        paper_id = str(paper.get("id"))
        result: dict[str, dict[str, Any]] = {
            field_key: {"value": None, "source": "manual_clear"}
            if raw == "null"
            else {"value": json.loads(raw), "source": "manual"}
            for field_key, raw in manual.get(paper_id, {}).items()
        }
        if lookups:
            probes = _probes(paper, aliases, cache)
            for field_key, table in lookups:
                if field_key not in result and (hit := _rule_hit(probes, table)):
                    result[field_key] = {"value": hit[0], "source": "rule", "matched_by": hit[1]}
        out[paper_id] = result
    return out


def load_projection_inputs(
    db: sqlite3.Connection, paper_ids: Iterable[str] | None = None
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, str]],
    dict[str, dict[Probe, Any]],
    dict[tuple[str, str], str],
]:
    """Definitions, aliases, rules and manual rows (resets left out); all empty without the tables."""
    if not _has_table(db, "field_definitions"):
        return [], {}, {}, {}
    # A table holds few distinct values (一区…四区), so each is decoded once, not once per rule.
    # ponytail: still reads every rule per request; cache by custom_fields_version if that drags.
    rules: dict[str, dict[Probe, Any]] = {}
    values: dict[str, Any] = {}
    last_key: str | None = None
    table: dict[Probe, Any] = {}
    for field_key, kind, norm, raw in db.execute(
        "SELECT field_key, match_kind, match_key_norm, target_value_json FROM field_lookup_rules"
    ):
        if field_key != last_key:
            last_key = field_key
            existing = rules.get(field_key)
            if existing is None:
                existing = rules[field_key] = {}
            table = existing
        try:
            decoded = values[raw]
        except KeyError:
            decoded = values[raw] = json.loads(raw)
        table[(kind, norm)] = decoded
    query = "SELECT paper_id, field_key, value_json FROM paper_field_values WHERE value_json != ?"
    if paper_ids is None:
        manual_rows = db.execute(query, (RESET_VALUE_JSON,))
    else:
        ids = json.dumps(list(paper_ids))
        manual_rows = db.execute(
            f"{query} AND paper_id IN (SELECT value FROM json_each(?))", (RESET_VALUE_JSON, ids)
        )
    manual = {(row[0], row[1]): row[2] for row in manual_rows}
    return _fields(db), _aliases(db), rules, manual


def project_papers(db: sqlite3.Connection, papers: Iterable[dict[str, Any]]) -> Projection:
    listed = list(papers)
    inputs = load_projection_inputs(db, [str(paper.get("id")) for paper in listed])
    return resolve_paper_fields(listed, *inputs)


def _venue_label(venue: str) -> str:
    """A venue as shown: entities decoded (twice, as normalize_venue does), spaces collapsed."""
    return " ".join(html.unescape(html.unescape(venue)).split())


def venue_groups(
    papers: Iterable[dict[str, Any]], aliases: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    """paper_id → {venue_key, venue_label, venue_text}: an aliased venue groups under its
    standard name (venue_label); venue_text is the venue as written, entities decoded."""
    cache: dict[str, dict[str, str]] = {}
    out: dict[str, dict[str, str]] = {}
    for paper in papers:
        raw = paper.get("venue")
        venue = raw if isinstance(raw, str) else ""
        if venue not in cache:
            norm = normalize_venue(venue)
            alias = aliases.get(norm) if norm else None
            # Unaliased: the venue as written, minus HTML entities and stray whitespace.
            canonical = (
                alias["canonical_venue"] if alias else _venue_label(venue)
            )
            key = normalize_venue(canonical) if alias else norm
            cache[venue] = {
                "venue_key": key,
                "venue_label": canonical,
                "venue_text": _venue_label(venue),
            }
        out[str(paper.get("id"))] = cache[venue]
    return out


def paper_extras(db: sqlite3.Connection, papers: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """paper_id → what every paper response carries next to the payload: the projected fields,
    `tags` from the system field (for older clients) and the venue group (aliases folded)."""
    rows = list(papers)
    definitions, aliases, rules, manual = load_projection_inputs(
        db, [str(paper.get("id")) for paper in rows]
    )
    projection = resolve_paper_fields(rows, definitions, aliases, rules, manual)
    venues = venue_groups(rows, aliases)
    return {
        paper_id: {"custom_fields": fields, "tags": paper_tags(fields), **venues[paper_id]}
        for paper_id, fields in projection.items()
    }


def field_display_text(definition: dict[str, Any], value: Any) -> str:
    if value is None:
        return ""
    labels = {option["key"]: option["label"] for option in definition.get("options") or []}
    if isinstance(value, list):
        return " ".join(labels.get(str(item), str(item)) for item in value)
    if definition.get("value_type") == "single_select":
        return labels.get(str(value), str(value))
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def search_text(projection: dict[str, dict[str, Any]], definitions: list[dict[str, Any]]) -> str:
    """Display text of every projected value, in definition order (stable for fingerprints).
    A hidden field is not searched: it stays out of every view, the library search box too."""
    parts = (
        field_display_text(field, projection[field["key"]].get("value"))
        for field in definitions
        if field["key"] in projection and field.get("display_mode") != "hidden"
    )
    return " ".join(part for part in parts if part)


def paper_tags(projection: dict[str, dict[str, Any]]) -> list[str]:
    value = (projection.get(TAGS_FIELD_KEY) or {}).get("value")
    return list(value) if isinstance(value, list) else []


# --- paper values ---------------------------------------------------------------------------


def _write_value(db: sqlite3.Connection, paper_id: str, field_key: str, value: Any) -> None:
    db.execute(
        "INSERT INTO paper_field_values (paper_id, field_key, value_json, updated_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(paper_id, field_key) DO UPDATE SET "
        "value_json = excluded.value_json, updated_at = excluded.updated_at",
        (paper_id, field_key, json.dumps(value, ensure_ascii=False), time.time()),
    )


def absorb_paper_tags(db: sqlite3.Connection, paper: dict[str, Any]) -> None:
    """Pop `tags` from a payload about to be saved and UNION them into the system field."""
    if "tags" in paper and _has_table(db, "paper_field_values"):
        merge_paper_tags(db, str(paper["id"]), paper.pop("tags"))


def set_paper_tags(db: sqlite3.Connection, paper_id: str, tags: Iterable[str]) -> list[str]:
    """Replace a paper's tags (422 on invalid ones); [] is stored, so an older copy cannot win."""
    cleaned: list[str] = validate_value(TAGS_DEFINITION, clean_tags(list(tags), limit=False))
    _write_value(db, paper_id, TAGS_FIELD_KEY, cleaned)
    return cleaned


def _reset_values(db: sqlite3.Connection, pairs: Iterable[tuple[str, str]]) -> int:
    """「恢复自动匹配」 for (paper_id, field_key): a stamped marker, not a delete. Rows changed."""
    now = time.time()
    return db.executemany(
        "UPDATE paper_field_values SET value_json = ?, updated_at = ? "
        "WHERE paper_id = ? AND field_key = ? AND value_json != ?",
        [(RESET_VALUE_JSON, now, paper_id, key, RESET_VALUE_JSON) for paper_id, key in pairs],
    ).rowcount


# --- lookup rules ---------------------------------------------------------------------------


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match_kind: MatchKind
    pattern: str = Field(max_length=300)
    value: Any = None


def _cell_value(field: dict[str, Any], text: str | None) -> Any:
    if not text:
        return None
    if field["value_type"] == "multi_select":
        return [part.strip() for part in text.split(";") if part.strip()]
    return text


def parse_rules(
    field: dict[str, Any],
    rules: Iterable[RuleIn] | None,
    csv_text: str | None,
    *,
    need_value: bool = True,
) -> tuple[dict[Probe, tuple[str, Any]], list[dict[str, Any]]]:
    """Normalised rules `{(kind, key): (pattern, value)}` and the invalid lines with reasons.

    Two lines that give one ISSN or venue different values are a conflict, never last-one-wins.
    """
    parsed: dict[Probe, tuple[str, Any]] = {}
    first_line: dict[Probe, int] = {}
    invalid: list[dict[str, Any]] = []

    def take(line: int, cells: list[tuple[str, str]], value: Any) -> None:
        try:
            if need_value:
                if value is None or value == []:
                    raise _bad("缺少值")
                value = validate_value(field, value)
            found: list[tuple[Probe, tuple[str, Any]]] = []
            for kind, pattern in cells:
                key = normalize_issn(pattern) if kind == "issn" else normalize_venue(pattern)
                if not key:
                    raise _bad(
                        f"ISSN「{pattern}」格式不正确"
                        if kind == "issn"
                        else f"刊名「{pattern}」无效"
                    )
                if need_value and (kind, key) in parsed and parsed[(kind, key)][1] != value:
                    raise _bad(f"与第 {first_line[(kind, key)]} 行冲突")
                found.append(((kind, key), (pattern.strip(), value)))
            if not found:
                raise _bad("缺少 ISSN 或刊名")
        except HTTPException as exc:
            invalid.append({"line": line, "reason": str(exc.detail)})
            return
        for probe, rule in found:
            parsed[probe] = rule
            first_line.setdefault(probe, line)

    for line, rule in enumerate(rules or [], start=1):
        take(line, [(rule.match_kind, rule.pattern)], rule.value)
    if csv_text is None:
        return parsed, invalid
    reader = csv.reader(io.StringIO(csv_text.lstrip("﻿")))
    try:
        roles = [HEADER_ROLES.get(cell.strip().casefold()) for cell in next(reader, [])]
        if need_value and "value" not in roles:
            invalid.append({"line": 1, "reason": "表头缺少 value（或「分区」）列"})
            return parsed, invalid
        start = reader.line_num + 1  # the physical line a record starts on: a quoted cell
        for row in reader:  # may span several, and line_num is where the record ends
            line, start = start, reader.line_num + 1
            if not any(cell.strip() for cell in row):
                continue
            cells: list[tuple[str, str]] = []
            value: str | None = None
            for role, cell in zip(roles, row, strict=False):
                if role == "value":
                    value = cell.strip()
                elif role and cell.strip():
                    cells.append(("issn" if role == "issn" else "venue_norm", cell))
            take(line, cells, _cell_value(field, value))
    except csv.Error:
        invalid.append({"line": reader.line_num, "reason": "CSV 格式错误"})
    return parsed, invalid


# --- field checks ---------------------------------------------------------------------------


def _row_fields(fields: Iterable[dict[str, Any]], skip: str = "") -> int:
    return sum(
        1
        for field in fields
        if field["key"] != skip and not field["archived"] and field["display_mode"] in ROW_MODES
    )


def _check_field(
    db: sqlite3.Connection, field: dict[str, Any], fields: list[dict[str, Any]]
) -> None:
    group_key = field["group_key"]
    if (
        group_key
        and not db.execute("SELECT 1 FROM field_groups WHERE key = ?", (group_key,)).fetchone()
    ):
        raise _bad("分组不存在")
    if field["options"] and field["value_type"] not in SELECT_TYPES:
        raise _bad("只有单选、多选字段可以设置选项")
    if field["sortable"] and field["value_type"] not in SORTABLE_TYPES:
        raise _bad("只有单选和数字字段可以排序")
    in_row = not field["archived"] and field["display_mode"] in ROW_MODES
    if in_row and _row_fields(fields, skip=field["key"]) >= MAX_ROW_FIELDS:
        raise _bad("行内最多显示 2 个字段（含「文献标签」），请先把其他字段改为仅在详情中显示")


def _save_field(db: sqlite3.Connection, field: dict[str, Any]) -> None:
    now = time.time()
    db.execute(
        f"INSERT INTO field_definitions ({FIELD_COLUMNS}, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
        "label = excluded.label, group_key = excluded.group_key, "
        "allow_custom_values = excluded.allow_custom_values, options_json = excluded.options_json, "
        "display_mode = excluded.display_mode, sortable = excluded.sortable, "
        "filterable = excluded.filterable, rule_mode = excluded.rule_mode, "
        "position = excluded.position, archived = excluded.archived, "
        "updated_at = excluded.updated_at",
        (
            field["key"],
            field["label"],
            field["group_key"],
            field["value_type"],
            int(field["allow_custom_values"]),
            json.dumps(field["options"], ensure_ascii=False),
            field["display_mode"],
            int(field["sortable"]),
            int(field["filterable"]),
            field["rule_mode"],
            field["source_field"],
            int(field["is_system"]),
            field["position"],
            int(field["archived"]),
            now,
            now,
        ),
    )


def _check_option_uses(
    db: sqlite3.Connection, before: dict[str, Any], after: dict[str, Any]
) -> None:
    """409 while values or rules still use an option being removed, or hold a value that is no
    option of a multi-select that stops taking custom values (it could be neither saved nor
    removed again)."""
    kept = {option["key"] for option in after["options"]}
    removed = {o["key"]: o["label"] for o in before["options"] if o["key"] not in kept}
    closing_vocabulary = (
        after["value_type"] == "multi_select"
        and before["allow_custom_values"]
        and not after["allow_custom_values"]
    )
    if not removed and not closing_vocabulary:
        return
    uses: Counter[str] = Counter()
    strays: list[str] = []
    for query in (
        "SELECT value_json FROM paper_field_values WHERE field_key = ?",
        "SELECT target_value_json FROM field_lookup_rules WHERE field_key = ?",
    ):
        for row in db.execute(query, (before["key"],)):
            value = json.loads(row[0])  # a reset marker is a dict: neither an option nor a stray
            listed = value if isinstance(value, list) else [value]
            items = [item for item in listed if isinstance(item, str)]
            uses.update(item for item in items if item in removed)
            if closing_vocabulary and (outside := [item for item in items if item not in kept]):
                strays.append(outside[0])
    for key, label in removed.items():
        if uses[key]:
            raise HTTPException(
                409, f"还有 {uses[key]} 篇文献或规则使用选项「{label}」，请先改掉再删除"
            )
    if strays:
        raise HTTPException(
            409,
            f"还有 {len(strays)} 篇文献或规则使用不在选项中的值（如「{strays[0]}」），"
            "请先改掉再关闭自定义值",
        )


def _lookup_field(db: sqlite3.Connection, key: str) -> dict[str, Any]:
    field = next((f for f in _fields(db) if f["key"] == key), None)
    if field is None:
        raise HTTPException(404, "字段不存在")
    if field["rule_mode"] != "lookup_with_override":
        raise _bad("只有「期刊映射」字段可以设置映射规则")
    return field


AliasRow = tuple[int, str, str, str]  # line, alias, canonical venue, ISSN


def clean_aliases(rows: Iterable[AliasRow]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(alias_norm, canonical_venue, issn) per good row, and 「第 N 行：原因」 per bad one."""
    cleaned: dict[str, tuple[str, str, str]] = {}
    first_line: dict[str, int] = {}
    invalid: list[str] = []
    for line, alias, canonical, issn in rows:
        try:
            norm = normalize_venue(alias)
            if not norm:
                raise _bad("别名为空")
            if len(alias) > 300:
                raise _bad("别名超过 300 个字符")
            venue = clean_label(canonical, limit=300)
            issn_norm = normalize_issn(issn) or ""
            if issn.strip() and not issn_norm:
                raise _bad(f"ISSN「{issn}」格式不正确")
            if norm in cleaned and cleaned[norm] != (norm, venue, issn_norm):
                raise _bad(f"与第 {first_line[norm]} 行冲突")
        except HTTPException as exc:
            invalid.append(f"第 {line} 行：{exc.detail}")
            continue
        first_line.setdefault(norm, line)
        cleaned[norm] = (norm, venue, issn_norm)
    return list(cleaned.values()), invalid


def _alias_csv_rows(text: str) -> Iterable[AliasRow]:
    """Rows of an alias CSV (UTF-8, header required), numbered by the line each one starts on."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    try:
        roles = [ALIAS_HEADER_ROLES.get(cell.strip().casefold()) for cell in next(reader, [])]
        if not {"alias", "canonical_venue"} <= set(roles):
            raise _bad("表头缺少 alias 和 canonical_venue（或「别名」「标准刊名」）列")
        start = reader.line_num + 1
        for row in reader:
            line, start = start, reader.line_num + 1
            if any(cell.strip() for cell in row):
                cells = {role: cell for role, cell in zip(roles, row, strict=False) if role}
                yield (
                    line,
                    cells.get("alias", ""),
                    cells.get("canonical_venue", ""),
                    cells.get("issn", ""),
                )
    except csv.Error:
        raise _bad("CSV 格式错误") from None


def _insert_rules(
    db: sqlite3.Connection, field_key: str, table: dict[Probe, tuple[str, Any]]
) -> None:
    now = time.time()
    db.executemany(
        "INSERT INTO field_lookup_rules VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(field_key, match_kind, match_key_norm) DO UPDATE SET "
        "raw_pattern = excluded.raw_pattern, target_value_json = excluded.target_value_json, "
        "updated_at = excluded.updated_at",
        [
            (field_key, kind, key, pattern, json.dumps(value, ensure_ascii=False), now)
            for (kind, key), (pattern, value) in table.items()
        ],
    )


def _rule_count(db: sqlite3.Connection, field_key: str) -> int:
    query = "SELECT COUNT(*) FROM field_lookup_rules WHERE field_key = ?"
    return int(db.execute(query, (field_key,)).fetchone()[0])


def _values_only(table: dict[Probe, tuple[str, Any]]) -> dict[Probe, Any]:
    return {probe: value for probe, (_, value) in table.items()}


def _rule_diff(
    local: dict[Probe, tuple[str, Any]], incoming: dict[Probe, tuple[str, Any]]
) -> dict[str, Any]:
    lines: list[dict[str, Any]] = []
    counts = {"+": 0, "~": 0, "-": 0}

    def line(op: str, probe: Probe, pattern: str, value: Any, **extra: Any) -> None:
        counts[op] += 1
        if len(lines) < MAX_LINES:
            lines.append(
                {"op": op, "match_kind": probe[0], "pattern": pattern, "value": value, **extra}
            )

    for probe, (pattern, value) in incoming.items():
        if probe not in local:
            line("+", probe, pattern, value)
        elif local[probe][1] != value:
            line("~", probe, pattern, value, local_value=local[probe][1])
    for probe, (pattern, value) in local.items():
        if probe not in incoming:
            line("-", probe, pattern, value)
    return {"add": counts["+"], "change": counts["~"], "remove": counts["-"], "lines": lines}
