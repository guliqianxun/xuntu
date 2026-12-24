"""The one place that reads and writes `papers.payload`, and checks it (#94).

Reading never fails because of one paper. A field that is not of the type `PaperRecord` says, or
holds a number JSON has no word for (NaN, Infinity), is left out of what is read and logged. It
stays stored until something writes that field: a newer version may have meant it. A record that is
no JSON object is left out whole. Writing refuses such values and names the paper, so that an import
can say which one it left out. A field `PaperRecord` does not list is kept through all of it.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any, cast

from pydantic import TypeAdapter, ValidationError
from pydantic_core import from_json

from xuntu.core.errors import Invalid
from xuntu.core.paper_types import PaperRecord

logger = logging.getLogger(__name__)
_RECORD = TypeAdapter(PaperRecord)


def load(db: sqlite3.Connection, ident: str) -> PaperRecord | None:
    return load_all(db, [ident]).get(ident)


def load_all(
    db: sqlite3.Connection, ids: Iterable[str] | None = None, *, page_sizes: bool = True
) -> dict[str, PaperRecord]:
    """Every paper by id, or those of `ids` that are here. A list that only shows them does without
    `page_sizes` (`pdf_info`), which take the longest to check. Do not save such a record."""
    papers = _stored(db, ids)
    for ident, record in papers.items():
        if not page_sizes:
            record.pop("pdf_info", None)
        for field in _wrong(record):
            if record.pop(field) is not None:
                _tell(ident, f"{field} does not read, left out")
    return cast(dict[str, PaperRecord], papers)


def save(db: sqlite3.Connection, paper: PaperRecord) -> None:
    """Write a paper, new or not, in the caller's transaction. Raises `Invalid`, see `check`."""
    check(paper)
    ident = paper["id"]
    before = _stored(db, [ident]).get(ident, {})
    unread = {field: before[field] for field in _wrong(before) if field not in paper}
    payload = json.dumps({**paper, **unread}, ensure_ascii=False)
    db.execute(
        "INSERT INTO papers (id, payload) VALUES (?, ?)"
        " ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
        (ident, payload.encode("utf-8", "replace").decode()),
    )


def check(paper: Mapping[str, Any]) -> PaperRecord:
    """`paper` as a record. Raises `Invalid`, naming it and the fields that would not read back. A
    null where the type has none is no value, except as its id."""
    ident = paper.get("id")
    wrong = [f for f in _wrong({**paper, "id": ident}) if f == "id" or paper[f] is not None]
    if wrong:
        fields = "、".join(wrong)
        title = "title" not in wrong and paper.get("title") or ident
        raise Invalid(f"文献「{title}」（{ident}）的字段 {fields} 的值无法识别，没有写入")
    return cast(PaperRecord, paper)


def _stored(db: sqlite3.Connection, ids: Iterable[str] | None) -> dict[str, dict[str, Any]]:
    """The records as stored, with the fields that do not read."""
    where, args = "", tuple[str, ...]()
    if ids is not None:
        where, args = " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(list(ids)),)
    found = {}
    # As bytes: text that is not UTF-8 would stop the cursor at that row.
    for ident, raw in db.execute(f"SELECT id, CAST(payload AS BLOB) FROM papers{where}", args):
        try:
            try:
                record = from_json(raw)
            except ValueError:  # not UTF-8, half an emoji (a ? instead), or nested past 200
                text = json.dumps(json.loads(raw.decode("utf-8", "replace")), ensure_ascii=False)
                record = json.loads(text.encode("utf-8", "replace"))
        except (ValueError, RecursionError):
            record = None
        if not isinstance(ident, str) or not isinstance(record, dict):
            _tell(ident, "it has no id or its record is no JSON object, left out")
            continue
        record["id"] = ident
        found[ident] = record
    return found


def _wrong(record: Mapping[str, Any]) -> list[str]:
    """The fields that do not read, a null where the type has none included."""
    wrong = set()
    if not _finite(record):
        wrong = {field for field, value in record.items() if not _finite(value)}
    try:
        _RECORD.validate_python(record, strict=True)
    except ValidationError as error:
        wrong |= {str(part["loc"][0]) for part in error.errors(include_url=False)}
    return [field for field in record if field in wrong]


def _finite(value: Any) -> bool:
    """Whether every number in it is one JSON has a word for: no NaN, no infinity (1e999)."""
    parts = [value]
    for part in parts:  # and what is added on the way
        if isinstance(part, float):
            if not math.isfinite(part):
                return False
        elif isinstance(part, dict):
            parts += part.values()
        elif isinstance(part, (list, tuple)):
            parts += part
    return True


@lru_cache(maxsize=4096)
def _tell(ident: str, what: str) -> None:
    """Once for each paper and field, not on every reading."""
    logger.warning("paper %s: %s", ident, what)
