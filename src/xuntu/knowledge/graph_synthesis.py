"""Pydantic AI knowledge graph synthesis grounded in metrail-source@1 or web-snapshot@1."""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelSettings, PromptedOutput
from pydantic_ai.models import Model

from xuntu.core.ai_provider import (
    AIProviderError,
    build_pydantic_ai_model,
    resolve_role_model_config,
)
from xuntu.core.locale import answer_in_locale
from xuntu.knowledge.workbench_store import snapshot_id_for
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    block_searchable_text,
    load_verified_web_snapshot,
)

MAX_SYNTHESIS_UNITS = 80
MAX_UNIT_CHARS = 900

SYNTHESIS_SYSTEM_PROMPT = (
    "You are a rigorous scientific research assistant building a source-anchored reading graph.\n"
    "Given numbered verified source units from a paper or technical article, synthesize:\n"
    "1. `framework`: concise Chinese summary of `problem`, `gap`, `approach`, `contribution`.\n"
    "2. `claims`: 2 to 4 key claims. Each claim MUST cite a valid `source_index` from the provided units,\n"
    "   and include 2 to 4 `relations` (supporting evidence, figures, equations, definitions, or limits)\n"
    "   plus 1 to 2 `notes` (premises, boundaries, alternatives, or tests).\n"
    "3. `inbox`: 3 to 6 concise L0 atomic items (key terms, quantitative observations, open questions).\n"
    "Strict grounding rules:\n"
    "- Units prefixed with `[读者高亮]` or `[读者批注]` represent the reader's explicit focus; prioritize anchoring claims and relations to them.\n"
    "- Every `source_index` MUST be an exact integer index present in the provided source units.\n"
    "- Never invent metrics, equations, or claims not supported by the provided units.\n"
    "- Write titles, statements, and explanations in clear, concise Chinese (keeping technical terms and LaTeX formulas accurate).\n"
    "- Return one valid JSON object matching the required schema."
)


class SynthesizedFramework(BaseModel):
    problem: str = ""
    gap: str = ""
    approach: str = ""
    contribution: str = ""


class SynthesizedRelation(BaseModel):
    kind: Literal[
        "supports",
        "illustrates",
        "defines",
        "context",
        "limits",
        "premise",
        "compares",
        "alternative",
        "tests",
    ] = "supports"
    title: str
    explanation: str
    source_index: int


class SynthesizedNote(BaseModel):
    kind: Literal["reason", "premises", "boundaries", "alternatives", "tests"] = "reason"
    text: str
    attribution: Literal["paper", "inference", "question"] = "paper"
    source_index: int | None = None


class SynthesizedClaim(BaseModel):
    title: str
    statement: str
    detail: str = ""
    formula: str = ""
    question: str = ""
    source_index: int
    relations: list[SynthesizedRelation] = Field(default_factory=list)
    notes: list[SynthesizedNote] = Field(default_factory=list)


class SynthesizedInboxItem(BaseModel):
    kind: Literal["term", "observation", "question", "snippet"] = "term"
    title: str
    body: str
    attribution: Literal["paper", "inference", "question"] = "paper"
    source_index: int | None = None


class SynthesizedGraphOutput(BaseModel):
    framework: SynthesizedFramework = Field(default_factory=SynthesizedFramework)
    claims: list[SynthesizedClaim] = Field(default_factory=list)
    inbox: list[SynthesizedInboxItem] = Field(default_factory=list)


@dataclass(frozen=True)
class IndexedSourceUnit:
    index: int
    unit_id: str
    page: int
    kind: Literal["text", "figure", "table", "equation", "page"]
    text: str
    reading_source: dict[str, Any]


class GraphSynthesisError(ValueError):
    pass


def _norm_bbox_to_pdf_position(
    bbox: list[float] | None, page_index: int, page_width: float, page_height: float
) -> dict[str, Any] | None:
    """Convert normalized top-left [nx0, ny0, nx1, ny1] into PDF.js bottom-left PdfPosition."""
    if not bbox or len(bbox) != 4:
        return None
    nx0, ny0, nx1, ny1 = [float(v) for v in bbox]
    if not (0.0 <= nx0 < nx1 <= 1.0 and 0.0 <= ny0 < ny1 <= 1.0):
        return None
    x0 = round(nx0 * page_width, 2)
    x1 = round(nx1 * page_width, 2)
    y_bottom = round((1.0 - ny1) * page_height, 2)
    y_top = round((1.0 - ny0) * page_height, 2)
    if x0 >= x1 or y_bottom >= y_top:
        return None
    return {
        "pageIndex": page_index,
        "rects": [[x0, y_bottom, x1, y_top]],
    }


def _map_block_kind(
    raw_kind: str, text: str
) -> Literal["text", "figure", "table", "equation", "page"]:
    if raw_kind == "figure":
        return "figure"
    if raw_kind == "table":
        return "table"
    if raw_kind == "equation" or ("\\frac" in text and "\\partial" in text):
        return "equation"
    return "text"


def _reindex_units(
    units: list[IndexedSourceUnit], limit: int = MAX_SYNTHESIS_UNITS
) -> list[IndexedSourceUnit]:
    limited = units[:limit]
    return [replace(unit, index=idx) for idx, unit in enumerate(limited)]


def load_highlight_synthesis_sources(
    data_root: Path, paper: dict[str, Any]
) -> list[IndexedSourceUnit]:
    """Load user PDF annotations or web highlights into IndexedSourceUnit objects with exact anchors."""
    paper_id = str(paper.get("id") or "")
    if not paper_id:
        return []
    media_kind = paper.get("media_kind", "pdf")

    if media_kind == "web":
        db_path = data_root / "xuntu.sqlite3"
        sha = str(paper.get("sha256") or "")
        if not db_path.is_file() or not sha:
            return []
        snap_id = snapshot_id_for(paper_id, sha)
        try:
            with closing(sqlite3.connect(db_path, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='highlights'"
                ).fetchone()
                if not exists:
                    return []
                rows = db.execute(
                    """
                    SELECT id, quote, comment, locator_json
                    FROM highlights
                    WHERE snapshot_id = ? AND mark_type = 'web_highlight'
                    ORDER BY sort_index ASC, updated_at ASC, id ASC
                    """,
                    (snap_id,),
                ).fetchall()
        except sqlite3.Error:
            return []
        units: list[IndexedSourceUnit] = []
        for row in rows:
            quote = str(row["quote"] or "").strip()
            comment = str(row["comment"] or "").strip()
            if not quote and not comment:
                continue
            try:
                locator = json.loads(row["locator_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(locator, dict) or not isinstance(locator.get("blockId"), str):
                continue
            web_anchor: dict[str, Any] = {
                "blockId": locator["blockId"],
                "start": int(locator.get("start") or 0),
                "end": int(locator.get("end") or len(quote)),
            }
            if locator.get("lineRange") is not None:
                web_anchor["lineRange"] = locator["lineRange"]
            if locator.get("selector") is not None:
                web_anchor["selector"] = locator["selector"]
            trimmed_quote = (quote or comment)[:320]
            text_parts = [f"[读者高亮] {quote}"] if quote else []
            if comment and comment != quote:
                text_parts.append(f"[读者批注] {comment}")
            units.append(
                IndexedSourceUnit(
                    index=len(units),
                    unit_id=f"hl-{row['id']}",
                    page=1,
                    kind="text",
                    text="\n".join(text_parts)[:MAX_UNIT_CHARS],
                    reading_source={
                        "page": 1,
                        "quote": trimmed_quote,
                        "kind": "text",
                        "origin": "annotation",
                        "annotationId": str(row["id"]),
                        "evidenceState": "draft",
                        "webAnchor": web_anchor,
                    },
                )
            )
            if len(units) >= MAX_SYNTHESIS_UNITS:
                break
        return units

    ann_file = data_root / paper_id / "data" / "pdf_annotations.json"
    if not ann_file.is_file():
        return []
    try:
        raw = json.loads(ann_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    doc = raw.get("document") if isinstance(raw.get("document"), dict) else raw
    annotations = doc.get("annotations") if isinstance(doc, dict) else None
    if not isinstance(annotations, list):
        return []

    collected: list[tuple[int, int, IndexedSourceUnit]] = []
    for order, ann in enumerate(annotations):
        if not isinstance(ann, dict) or ann.get("deleted_at"):
            continue
        ann_type = ann.get("type")
        if ann_type not in {"highlight", "underline", "area", "image"}:
            continue
        pos = ann.get("position")
        if not isinstance(pos, dict) or not isinstance(pos.get("pageIndex"), int):
            continue
        page_idx = int(pos["pageIndex"])
        if page_idx < 0:
            continue
        raw_text = str(ann.get("text") or "").strip()
        comment = str(ann.get("comment") or "").strip()
        quote = (raw_text or comment)[:360]
        if not quote:
            continue
        ann_id = str(ann.get("id") or f"ann-{order}")
        page_num = page_idx + 1
        kind: Literal["text", "figure", "table", "equation", "page"] = (
            "figure" if ann_type in {"area", "image"} else "text"
        )
        reading_source: dict[str, Any] = {
            "page": page_num,
            "quote": quote,
            "kind": kind,
            "origin": "annotation",
            "annotationId": ann_id,
            "evidenceState": "draft",
            "position": copy.deepcopy(pos),
        }
        if isinstance(ann.get("xuntu_text_source"), dict):
            reading_source["machineText"] = copy.deepcopy(ann["xuntu_text_source"])
        text_parts = [f"[读者高亮] {raw_text}"] if raw_text else []
        if comment and comment != raw_text:
            text_parts.append(f"[读者批注] {comment}")
        collected.append(
            (
                page_idx,
                order,
                IndexedSourceUnit(
                    index=0,
                    unit_id=ann_id,
                    page=page_num,
                    kind=kind,
                    text="\n".join(text_parts)[:MAX_UNIT_CHARS],
                    reading_source=reading_source,
                ),
            )
        )

    collected.sort(key=lambda item: (item[0], item[1]))
    return _reindex_units([item[2] for item in collected])


def load_synthesis_sources(
    data_root: Path,
    paper: dict[str, Any],
    *,
    mode: Literal["auto", "highlights_only"] = "auto",
    max_units: int = MAX_SYNTHESIS_UNITS,
) -> list[IndexedSourceUnit]:
    """Load verified source units from highlights, metrail-source@1 (PDF), or web-snapshot@1 (Web)."""
    highlight_units = load_highlight_synthesis_sources(data_root, paper)
    if mode == "highlights_only":
        if not highlight_units:
            raise GraphSynthesisError("当前文献尚无高亮或批注，请先划选重点后再整理框架")
        return _reindex_units(highlight_units)

    media_kind = paper.get("media_kind", "pdf")
    if media_kind == "web":
        try:
            snapshot = load_verified_web_snapshot(data_root, paper)
        except WebSnapshotError as error:
            if highlight_units:
                return _reindex_units(highlight_units)
            raise GraphSynthesisError(str(error)) from error
        kind_map: dict[str, Literal["text", "figure", "table", "equation", "page"]] = {
            "math_block": "equation",
            "table": "table",
            "figure": "figure",
        }
        units: list[IndexedSourceUnit] = []
        for block in snapshot.get("blocks") or []:
            block_id = block.get("block_id")
            if not isinstance(block_id, str) or not block_id:
                continue
            text = block_searchable_text(block).strip()
            if not text:
                continue
            kind = kind_map.get(str(block.get("kind") or "paragraph"), "text")
            quote = text[:320]
            reading_source: dict[str, Any] = {
                "page": 1,
                "quote": quote,
                "kind": kind,
                "origin": "selection",
                "evidenceState": "draft",
                "webAnchor": {
                    "blockId": block_id,
                    "start": 0,
                    "end": len(quote),
                    "selector": {"prefix": "", "exact": quote[:120], "suffix": ""},
                },
            }
            units.append(
                IndexedSourceUnit(
                    index=len(units),
                    unit_id=block_id,
                    page=1,
                    kind=kind,
                    text=text[:MAX_UNIT_CHARS],
                    reading_source=reading_source,
                )
            )
            if len(units) >= max_units:
                break
        combined = highlight_units + units
        if not combined:
            raise GraphSynthesisError("文档快照没有可用于梳理的正文内容")
        return _reindex_units(combined, max_units)

    # PDF path: allow unparsed PDFs when user/Zotero highlights already exist; otherwise require VLM parse.
    if paper.get("state") != "ready" or paper.get("parser_provider") not in CANONICAL_PROVIDERS:
        if highlight_units:
            return _reindex_units(highlight_units)
        raise GraphSynthesisError("请先完成论文解析（VLM 视觉解析），再使用 AI 梳理知识图谱")
    try:
        verified = load_verified_parse(data_root, paper)
    except ValueError as error:
        if highlight_units:
            return _reindex_units(highlight_units)
        raise GraphSynthesisError(str(error)) from error

    page_metas = paper.get("pdf_info", {}).get("pages") or []
    units = []
    for block in verified.blocks:
        text = (block.get("text") or "").strip()
        if not text:
            continue
        page_num = int(block["page"])  # 1-based from normalize()
        page_idx = page_num - 1
        page_meta = page_metas[page_idx] if 0 <= page_idx < len(page_metas) else None
        position = None
        if page_meta is not None:
            position = _norm_bbox_to_pdf_position(
                block.get("bbox"),
                page_idx,
                float(page_meta["width"]),
                float(page_meta["height"]),
            )
        kind = _map_block_kind(str(block.get("kind") or "text"), text)
        reading_source = {
            "page": page_num,
            "quote": text[:360],
            "kind": kind,
            "origin": "selection",
            "evidenceState": "draft",
            **({"position": position} if position else {}),
        }
        units.append(
            IndexedSourceUnit(
                index=len(units),
                unit_id=str(block["id"]),
                page=page_num,
                kind=kind,
                text=text[:MAX_UNIT_CHARS],
                reading_source=reading_source,
            )
        )
        if len(units) >= max_units:
            break
    combined = highlight_units + units
    if not combined:
        raise GraphSynthesisError("解析结果中没有可用于梳理的文本单元")
    return _reindex_units(combined, max_units)


def _resolve_synthesis_model_config(settings: dict[str, Any]) -> dict[str, Any]:
    """Resolve synthesis model config via shared role resolution."""
    try:
        resolved = resolve_role_model_config(settings, "synthesis")
    except AIProviderError as error:
        raise GraphSynthesisError(str(error)) from error
    return {
        **resolved,
        "max_output_tokens": max(int(resolved.get("max_output_tokens", 4096)), 4096),
    }


def blank_guide(source_sha256: str) -> dict[str, Any]:
    return {
        "version": 1,
        "sourceSha256": source_sha256,
        "example": False,
        "framework": {"problem": "", "gap": "", "approach": "", "contribution": ""},
        "frameworkChecks": {
            "premises": {"text": "", "attribution": "question"},
            "boundaries": {"text": "", "attribution": "question"},
            "alternatives": {"text": "", "attribution": "question"},
            "tests": {"text": "", "attribution": "question"},
        },
        "frameworkComparisons": [],
        "argumentNotes": [],
        "inbox": [],
        "recall": "",
        "claims": [],
        "sources": {},
    }


def merge_synthesis_into_guide(
    *,
    existing_guide: dict[str, Any] | None,
    source_sha256: str,
    units: list[IndexedSourceUnit],
    synthesis: SynthesizedGraphOutput,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Merge AI synthesis non-destructively into a ReadingGuide with verified source anchors."""
    if not units:
        raise GraphSynthesisError("缺少可用的原文单元")
    by_idx = {u.index: u for u in units}
    fallback_unit = units[0]

    def pick_source(idx: int | None) -> dict[str, Any]:
        unit = by_idx.get(idx) if idx is not None else None
        chosen = unit or fallback_unit
        return copy.deepcopy(chosen.reading_source)

    if existing_guide is None or existing_guide.get("example") is True:
        guide = blank_guide(source_sha256)
    else:
        guide = copy.deepcopy(existing_guide)
        guide["example"] = False
        guide.setdefault(
            "framework", {"problem": "", "gap": "", "approach": "", "contribution": ""}
        )
        guide.setdefault("argumentNotes", [])
        guide.setdefault("inbox", [])
        guide.setdefault("claims", [])
        guide.setdefault("sources", {})

    # Fill only blank framework fields so existing human notes are never overwritten.
    fw_in = synthesis.framework.model_dump()
    for key in ("problem", "gap", "approach", "contribution"):
        if not (guide["framework"].get(key) or "").strip() and (fw_in.get(key) or "").strip():
            guide["framework"][key] = fw_in[key].strip()

    existing_claim_titles = {c.get("title", "").strip() for c in guide["claims"]}
    existing_inbox_titles = {i.get("title", "").strip() for i in guide["inbox"]}
    now_ms = int(time.time() * 1000)

    claims_added = 0
    relations_added = 0
    notes_added = 0
    inbox_added = 0

    for sc in synthesis.claims:
        title = sc.title.strip()
        statement = sc.statement.strip()
        if not title or not statement or title in existing_claim_titles:
            continue
        claim_id = f"ai-claim-{uuid.uuid4().hex[:10]}"
        claim_source = pick_source(sc.source_index)
        relations: list[dict[str, Any]] = []
        for sr in sc.relations:
            r_title = sr.title.strip()
            r_expl = sr.explanation.strip()
            if not r_title:
                continue
            rel_id = f"ai-rel-{uuid.uuid4().hex[:10]}"
            rel_source = pick_source(sr.source_index)
            relations.append(
                {
                    "id": rel_id,
                    "kind": sr.kind,
                    "title": r_title,
                    "explanation": r_expl or r_title,
                    "source": rel_source,
                    "origin": "reader",
                }
            )
            guide["sources"][f"relation:{claim_id}:{rel_id}"] = [rel_source]
            relations_added += 1

        claim_obj: dict[str, Any] = {
            "id": claim_id,
            "title": title,
            "statement": statement,
            "source": claim_source,
            "detail": sc.detail.strip(),
            "question": sc.question.strip(),
            "formula": sc.formula.strip(),
            "reflection": "",
            "relations": relations,
        }
        guide["claims"].append(claim_obj)
        guide["sources"][f"claim:{claim_id}:statement"] = [claim_source]
        existing_claim_titles.add(title)
        claims_added += 1

        for sn in sc.notes:
            n_text = sn.text.strip()
            if not n_text:
                continue
            note_id = f"ai-note-{uuid.uuid4().hex[:10]}"
            guide["argumentNotes"].append(
                {
                    "id": note_id,
                    "claimId": claim_id,
                    "kind": sn.kind,
                    "text": n_text,
                    "attribution": sn.attribution,
                }
            )
            if sn.source_index is not None and sn.source_index in by_idx:
                guide["sources"][f"argument-note:{note_id}"] = [pick_source(sn.source_index)]
            notes_added += 1

    for si in synthesis.inbox:
        i_title = si.title.strip()
        i_body = si.body.strip()
        if (not i_title and not i_body) or (i_title and i_title in existing_inbox_titles):
            continue
        item: dict[str, Any] = {
            "id": f"ai-inbox-{uuid.uuid4().hex[:10]}",
            "kind": si.kind,
            "title": i_title,
            "body": i_body,
            "attribution": si.attribution,
            "createdAt": now_ms,
        }
        if si.source_index is not None and si.source_index in by_idx:
            item["source"] = pick_source(si.source_index)
        guide["inbox"].append(item)
        if i_title:
            existing_inbox_titles.add(i_title)
        inbox_added += 1

    if not guide["claims"] and units:
        raise GraphSynthesisError("模型未返回任何有效论点，未修改当前图谱")

    stats = {
        "claims_added": claims_added,
        "relations_added": relations_added,
        "notes_added": notes_added,
        "inbox_added": inbox_added,
    }
    return guide, stats


async def _run_synthesis_agent(
    *,
    paper_title: str,
    units: list[IndexedSourceUnit],
    model_cfg: dict[str, Any],
    model_override: Model | None = None,
) -> tuple[SynthesizedGraphOutput, dict[str, Any]]:
    http_client = None
    if model_override is not None:
        model = model_override
        meta = {"provider": model_cfg["provider"], "model": model_cfg["model_name"]}
    else:
        try:
            model, http_client, meta = build_pydantic_ai_model(
                provider=model_cfg["provider"],
                model_name=model_cfg["model_name"],
                base_url=model_cfg["base_url"],
                timeout=model_cfg["timeout"],
                use_proxy=model_cfg["use_proxy"],
                scope=model_cfg["scope"],
                role="synthesis",
                profile_id=model_cfg.get("profile_id"),
            )
        except AIProviderError as error:
            raise GraphSynthesisError(str(error)) from error

    agent = Agent(
        model=model,
        output_type=PromptedOutput(SynthesizedGraphOutput),
        instructions=answer_in_locale(SYNTHESIS_SYSTEM_PROMPT),
        model_settings=ModelSettings(
            max_tokens=model_cfg["max_output_tokens"],
            temperature=0.1,
        ),
        retries=1,
    )
    compact_units = [
        {"index": u.index, "page": u.page, "kind": u.kind, "text": u.text} for u in units
    ]
    prompt = (
        f"Material Title: {paper_title}\n"
        f"Verified Source Units ({len(compact_units)}):\n"
        + json.dumps(compact_units, ensure_ascii=False)
    )
    try:
        result = await agent.run(prompt)
        return result.output, meta
    except Exception as error:
        raise GraphSynthesisError(f"AI 图谱梳理失败：{error}") from error
    finally:
        if http_client is not None:
            await http_client.aclose()


def synthesize_reading_guide(
    *,
    data_root: Path,
    paper: dict[str, Any],
    settings: dict[str, Any],
    existing_guide: dict[str, Any] | None,
    mode: Literal["auto", "highlights_only"] = "auto",
    model_override: Model | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run Pydantic AI synthesis and return (merged_guide, stats)."""
    units = load_synthesis_sources(data_root, paper, mode=mode)
    model_cfg = (
        {
            "provider": "openai_compatible",
            "base_url": "override",
            "model_name": "override",
            "timeout": 60,
            "max_output_tokens": 4096,
            "use_proxy": False,
            "scope": "vlm",
        }
        if model_override is not None
        else _resolve_synthesis_model_config(settings)
    )
    output, meta = asyncio.run(
        _run_synthesis_agent(
            paper_title=str(paper.get("title") or paper.get("filename") or paper["id"]),
            units=units,
            model_cfg=model_cfg,
            model_override=model_override,
        )
    )
    merged, stats = merge_synthesis_into_guide(
        existing_guide=existing_guide,
        source_sha256=paper["sha256"],
        units=units,
        synthesis=output,
    )
    return merged, {
        **stats,
        "provider": meta.get("provider"),
        "model": meta.get("model"),
        "source_units": len(units),
        "source_mode": mode,
        "highlight_units": sum(1 for u in units if u.reading_source.get("origin") == "annotation"),
    }
