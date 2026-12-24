"""审读: a model reads the document against the reader's own checks and proposes 朱批 to rule on.

The checks are the reader's (`review_checks`: a tag and a line saying what to look for), seeded
with four that are standard in argument evaluation and editable from the reader. The model only
points: each candidate names one check and one unit of the verified source. Quote and place are
copied from that unit on the server, never taken from the model, so a candidate always shows
text that is in the document. Nothing here is a judgement yet. A candidate becomes a 朱批 only
when the reader adopts it (onto a highlight their reader saved), and it is kept out of
`paper_critique`, so 「寻之」 never repeats a machine's guess as the reader's opinion.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.ai_provider import (
    READY_MADE,
    AIProviderError,
    ModelConnection,
    build_pydantic_ai_model,
    resolve_role_model_config,
)
from xuntu.core.locale import answer_in_locale
from xuntu.core.paper_types import PaperRecord
from xuntu.knowledge.graph_synthesis import (
    GraphSynthesisError,
    IndexedSourceUnit,
    load_synthesis_sources,
)
from xuntu.library.paper_critique import mark_problem

if TYPE_CHECKING:  # pydantic-ai loads on the first model call, not at startup.
    from pydantic_ai.models import Model

REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_checks (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    look_for TEXT NOT NULL,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_review_suggestions (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    label TEXT NOT NULL,
    reason TEXT NOT NULL,
    quote TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    source_json TEXT NOT NULL,
    position INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_review_suggestions_paper ON paper_review_suggestions (paper_id);
"""

# What a new library starts with: clarity (the gateway standard in Paul & Elder's intellectual
# standards) and the three criteria informal logic uses for any argument (Johnson & Blair:
# acceptability, relevance, sufficiency). The reader renames, rewrites or replaces them.
# An import takes a bundle's checks over these only while a library still has them exactly, in
# this order (migration/domains/reading.py): rewording one makes older libraries count as edited,
# which keeps their checks and only adds the other side's own.
DEFAULT_CHECKS = (
    ("clarity", "清晰", "用词、步骤或指代没有解释清楚，读者得猜它的意思。"),
    ("acceptability", "可信", "拿来当理由的说法本身没有依据，或和文中别处对不上。"),
    ("relevance", "相关", "给出的理由或例子，和它要支持的结论关系不大。"),
    ("sufficiency", "充分", "理由是相关的，但撑不起这么强或这么宽的结论。"),
)

MAX_CHECKS = 10  # what the editor saves, and what an import adds up to
MAX_FINDINGS = 8
# ponytail: one pass over the first REVIEW_CHAR_BUDGET characters; review in windows when
# documents longer than that matter (the stats say how many units were read).
REVIEW_CHAR_BUDGET = 120_000
_ALL_UNITS = 2000

REVIEW_INSTRUCTIONS = (
    "You read a document for a reader who asks: if I were its author, what would I change?\n"
    "You get numbered source units of the document and the reader's own list of checks. Report "
    "the places where a passage itself shows one of the checks.\n"
    "Rules:\n"
    "- Report only what a passage shows. Silence about a topic is not a finding unless a "
    "specific passage makes a claim that depends on it.\n"
    "- `check` is one of the given keys. `source_index` is the index of one given unit.\n"
    "- `quote` is copied character for character from that unit: the one sentence or clause "
    "that shows the problem, at most 200 characters.\n"
    "- `reason`: one short sentence in plain Chinese, the way a fellow reader would put it: a "
    "question or a gentle suggestion about this passage. No jargon, no lecturing, no scores, no "
    "verdict on the whole document.\n"
    f"- At most {MAX_FINDINGS} findings, the best-grounded first. Few solid findings beat "
    "coverage; return an empty list when nothing clearly qualifies.\n"
    "Return one JSON object matching the schema."
)


class ReviewError(ValueError):
    pass


class Finding(BaseModel):
    check: str
    source_index: int
    quote: str = ""
    reason: str = ""


class ReviewOutput(BaseModel):
    findings: list[Finding] = Field(default_factory=list)


class CheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: str = Field(default="", max_length=40)  # "" = a new check
    label: str = Field(min_length=1, max_length=12)
    look_for: str = Field(default="", max_length=200)


class ChecksBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checks: list[CheckBody] = Field(min_length=1, max_length=MAX_CHECKS)


class AdoptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    highlight_id: str = Field(min_length=1, max_length=128)


def ensure_tables(db: sqlite3.Connection) -> None:
    db.executescript(REVIEW_SCHEMA)
    if db.execute("SELECT 1 FROM review_checks LIMIT 1").fetchone() is None:
        db.executemany(
            "INSERT INTO review_checks VALUES (?, ?, ?, ?)",
            [(*check, position) for position, check in enumerate(DEFAULT_CHECKS)],
        )


def checks(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """The reader's checks, in their order."""
    return [
        {"key": row[0], "label": row[1], "look_for": row[2]}
        for row in db.execute("SELECT key, label, look_for FROM review_checks ORDER BY position")
    ]


def candidates(db: sqlite3.Connection, paper_id: str) -> list[dict[str, Any]]:
    """The proposals still waiting for the reader's ruling, in reading order."""
    return [
        {
            "id": row["id"],
            "label": row["label"],
            "reason": row["reason"],
            "quote": row["quote"],
            "location": row["location"],
            "source": json.loads(row["source_json"]),
        }
        for row in db.execute(
            "SELECT * FROM paper_review_suggestions WHERE paper_id = ? ORDER BY position, id",
            (paper_id,),
        ).fetchall()
    ]


def document_units(data_root: Path, paper: PaperRecord) -> list[IndexedSourceUnit]:
    """The document's own blocks in reading order, without the reader's highlights."""
    try:
        loaded = load_synthesis_sources(data_root, paper, max_units=_ALL_UNITS)
    except GraphSynthesisError as error:
        raise ReviewError(str(error)) from error
    own = [unit for unit in loaded if unit.reading_source.get("origin") != "annotation"]
    if not own:
        raise ReviewError("这篇文档还没有可审读的正文：PDF 请先完成解析")
    return [replace(unit, index=index) for index, unit in enumerate(own)]


def _within_budget(units: list[IndexedSourceUnit]) -> list[IndexedSourceUnit]:
    used = 0
    for count, unit in enumerate(units):
        used += len(unit.text)
        if used > REVIEW_CHAR_BUDGET:
            return units[: max(count, 1)]
    return units


def _locate(text: str, quote: str) -> tuple[int, int] | None:
    """Where the model's quote sits in the unit, tolerating reflowed whitespace."""
    words = quote.split()
    if not words:
        return None
    found = re.search(r"\s+".join(re.escape(word) for word in words), text)
    return (found.start(), found.end()) if found else None


def candidates_from(
    labels: dict[str, str], units: list[IndexedSourceUnit], output: ReviewOutput
) -> list[dict[str, Any]]:
    """Keep the findings that name a real check and a real unit; quote from the unit itself."""
    kept: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for finding in output.findings:
        reason = finding.reason.strip()
        key = (finding.source_index, finding.check)
        if (
            finding.check not in labels
            or not 0 <= finding.source_index < len(units)
            or not reason
            or key in seen
        ):
            continue
        seen.add(key)
        unit = units[finding.source_index]
        source = copy.deepcopy(unit.reading_source)
        span = _locate(unit.text, finding.quote)
        if span:
            # The passage the model pointed at, as the document has it.
            quote = unit.text[span[0] : span[1]][:320]
            source["quote"] = quote
            anchor = source.get("webAnchor")
            if isinstance(anchor, dict):
                anchor.update(
                    start=span[0],
                    end=span[0] + len(quote),
                    selector={"prefix": "", "exact": quote[:120], "suffix": ""},
                )
        else:
            # Not found verbatim: fall back to the head of the unit rather than trust the model.
            quote = str(source.get("quote") or unit.text[:320])
        anchor = source.get("webAnchor")
        location = (
            f"段落 {anchor['blockId']}"
            if isinstance(anchor, dict) and anchor.get("blockId")
            else f"p.{unit.page}"
        )
        kept.append(
            {
                "label": labels[finding.check],
                "reason": reason[:300],
                "quote": quote,
                "location": location,
                "source": source,
                "order": unit.index,
            }
        )
        if len(kept) >= MAX_FINDINGS:
            break
    return sorted(kept, key=lambda item: item["order"])


async def _run_review_agent(
    *,
    title: str,
    checks: list[dict[str, Any]],
    units: list[IndexedSourceUnit],
    model_cfg: ModelConnection,
    model_override: Model | None,
) -> tuple[ReviewOutput, dict[str, Any]]:
    from pydantic_ai import Agent, ModelSettings, PromptedOutput

    http_client = None
    if model_override is not None:
        model: Model = model_override
        meta: dict[str, Any] = {"provider": "override", "model": "override"}
    else:
        try:
            model, http_client, meta = build_pydantic_ai_model(model_cfg)
        except AIProviderError as error:
            raise ReviewError(str(error)) from error
    agent = Agent(
        model=model,
        output_type=PromptedOutput(ReviewOutput),
        instructions=answer_in_locale(REVIEW_INSTRUCTIONS),
        model_settings=ModelSettings(
            max_tokens=max(model_cfg.max_output_tokens, 4096),
            temperature=0.1,
        ),
        retries=1,
    )
    prompt = json.dumps(
        {
            "document_title": title,
            # A check the reader left undescribed is looked for by its name alone.
            "checks": [
                {"key": check["key"], "look_for": check["look_for"] or check["label"]}
                for check in checks
            ],
            "units": [
                {"index": unit.index, "page": unit.page, "kind": unit.kind, "text": unit.text}
                for unit in units
            ],
        },
        ensure_ascii=False,
    )
    try:
        result = await agent.run(prompt)
        return result.output, meta
    except Exception as error:
        raise ReviewError(f"审读失败：{error}") from error
    finally:
        if http_client is not None:
            await http_client.aclose()


def review_document(
    *,
    data_root: Path,
    paper: PaperRecord,
    checks: list[dict[str, Any]],
    settings: dict[str, Any],
    model_override: Model | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read the document against the checks: (candidates in reading order, stats)."""
    all_units = document_units(data_root, paper)
    units = _within_budget(all_units)
    model_cfg = READY_MADE
    if model_override is None:
        try:
            model_cfg = resolve_role_model_config(settings, "synthesis")
        except AIProviderError as error:
            raise ReviewError(str(error)) from error
    output, meta = asyncio.run(
        _run_review_agent(
            title=str(paper.get("title") or paper.get("filename") or paper["id"]),
            checks=checks,
            units=units,
            model_cfg=model_cfg,
            model_override=model_override,
        )
    )
    found = candidates_from({check["key"]: check["label"] for check in checks}, units, output)
    return found, {
        "model": meta.get("model"),
        "units_read": len(units),
        "units_total": len(all_units),
        "found": len(found),
        "dropped": len(output.findings) - len(found),
    }


_GONE = "这条候选已不存在（可能已在别处处理），已刷新"


def create_review_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
    settings: Any,
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}/review")

    @router.get("")
    def get_review(ident: str):
        get_paper(ident)
        with closing(connect()) as db:
            return {"candidates": candidates(db, ident)}

    @router.post("")
    def run_review(ident: str):
        """A fresh pass replaces every candidate still waiting on this document."""
        paper = get_paper(ident)
        with closing(connect()) as db:
            current = checks(db)
        try:
            found, stats = review_document(
                data_root=data_root(),
                paper=paper,
                checks=current,
                settings=settings.read()["values"],
            )
        except ReviewError as error:
            raise HTTPException(422, str(error)) from error
        now = time.time()
        with closing(connect()) as db, db:
            db.execute("DELETE FROM paper_review_suggestions WHERE paper_id = ?", (ident,))
            db.executemany(
                "INSERT INTO paper_review_suggestions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        uuid.uuid4().hex,
                        ident,
                        item["label"],
                        item["reason"],
                        item["quote"],
                        item["location"],
                        json.dumps(item["source"], ensure_ascii=False),
                        item["order"],
                        now,
                    )
                    for item in found
                ],
            )
            return {"candidates": candidates(db, ident), "stats": stats}

    @router.delete("/{candidate_id}")
    def dismiss(ident: str, candidate_id: str):
        get_paper(ident)
        with closing(connect()) as db, db:
            deleted = db.execute(
                "DELETE FROM paper_review_suggestions WHERE id = ? AND paper_id = ?",
                (candidate_id, ident),
            )
            if deleted.rowcount == 0:
                raise HTTPException(404, _GONE)
            return {"candidates": candidates(db, ident)}

    @router.post("/{candidate_id}/adopt")
    def adopt(ident: str, candidate_id: str, body: AdoptBody):
        """The reader agrees: the candidate becomes a ？ 朱批 on the highlight their reader saved."""
        get_paper(ident)
        with closing(connect()) as db, db:
            row = db.execute(
                "SELECT reason FROM paper_review_suggestions WHERE id = ? AND paper_id = ?",
                (candidate_id, ident),
            ).fetchone()
            if row is None:
                raise HTTPException(404, _GONE)
            # ？ not ✗: the machine pointed, the reader has only agreed it is worth a mark.
            mark_problem(db, ident, body.highlight_id, severity="doubtful", note=row["reason"])
            db.execute("DELETE FROM paper_review_suggestions WHERE id = ?", (candidate_id,))
            return {"candidates": candidates(db, ident)}

    checks_router = APIRouter(prefix="/api/review-checks")

    @checks_router.get("")
    def get_checks():
        with closing(connect()) as db:
            return checks(db)

    @checks_router.put("")
    def put_checks(body: ChecksBody):
        """Replaces the reader's checks. Candidates already waiting keep the tag they were given."""
        rows = [
            (check.key or uuid.uuid4().hex[:8], check.label, check.look_for, position)
            for position, check in enumerate(body.checks)
        ]
        if len({row[0] for row in rows}) != len(rows):
            raise HTTPException(422, "审读标签重复，请刷新后重试")
        with closing(connect()) as db, db:
            db.execute("DELETE FROM review_checks")
            db.executemany("INSERT INTO review_checks VALUES (?, ?, ?, ?)", rows)
            return checks(db)

    root = APIRouter()
    root.include_router(router)
    root.include_router(checks_router)
    return root
