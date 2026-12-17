"""Chronological multi-paper comparison matrix, grounded AI synthesis, and Markdown+BibTeX export."""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, ModelSettings, PromptedOutput
from pydantic_ai.models import Model

from xuntu.core.ai_provider import (
    AIProviderError,
    build_pydantic_ai_model,
    resolve_role_model_config,
)
from xuntu.core.locale import answer_in_locale, tr
from xuntu.knowledge.graph_synthesis import load_highlight_synthesis_sources
from xuntu.library.metadata_extractor import format_paper_bibtex
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.search_index import _block_text_and_page, load_pdf_blocks_safe
from xuntu.library.zotero_library import build_citation_key
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    block_searchable_text,
    load_verified_web_snapshot,
)

COMPARISON_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS comparison_matrices (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    paper_ids_json TEXT NOT NULL,
    focus_question TEXT NOT NULL DEFAULT '',
    columns_json TEXT NOT NULL,
    rows_json TEXT NOT NULL,
    synthesis_markdown TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_comparison_matrices_updated
    ON comparison_matrices(updated_at DESC);
"""

BASE_COLUMNS: tuple[dict[str, Any], ...] = (
    {"key": "problem_gap", "label": "研究问题与切入空白", "is_custom": False},
    {"key": "approach", "label": "核心方法与路线", "is_custom": False},
    {"key": "claims_evidence", "label": "关键论点与原文证据", "is_custom": False},
    {"key": "limitations", "label": "前提假设与边界局限", "is_custom": False},
)

MULTI_PAPER_PROMPT = (
    "You are a scholarly synthesis assistant comparing multiple research papers side-by-side.\n"
    "You will receive chronologically ordered papers and a numbered list of verified evidence units (`ref_id`).\n"
    "Produce:\n"
    "1. `custom_columns`: 1 to 3 custom comparison dimensions tailored to the `focus` question (concise Chinese `label` and ASCII snake_case `key`).\n"
    "2. `cells`: comparison summaries per `paper_id` and `column_key` (covering base columns and your custom columns) written concisely in Chinese.\n"
    "3. `synthesis_markdown`: concise Chinese cross-paper comparative synthesis discussing methodological lineage, agreements, conflicts, and open gaps.\n"
    "Strict provenance rules:\n"
    "- Every entry in `evidence_ref_ids` MUST be an exact integer `ref_id` belonging to THAT SAME `paper_id`.\n"
    "- Cite papers in `synthesis_markdown` using `[citation_key, p.X]` or `\\cite{citation_key}`.\n"
    "- Never invent metrics, page numbers, or findings not present in the verified units."
)


class MultiPaperComparisonError(ValueError):
    pass


class SynthesizedColumnSpec(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=60)


class SynthesizedCellItem(BaseModel):
    paper_id: str
    column_key: str
    summary: str = ""
    evidence_ref_ids: list[int] = Field(default_factory=list)


class SynthesizedComparisonOutput(BaseModel):
    custom_columns: list[SynthesizedColumnSpec] = Field(default_factory=list)
    cells: list[SynthesizedCellItem] = Field(default_factory=list)
    synthesis_markdown: str = ""


class CreateComparisonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paper_ids: list[str] = Field(min_length=2, max_length=20)
    title: str = Field(default="", max_length=160)
    focus: str = Field(default="", max_length=600)
    use_ai: bool = False


def ensure_comparison_schema(db: sqlite3.Connection) -> None:
    db.executescript(COMPARISON_SCHEMA_SQL)


def _paper_citation_key(paper: dict[str, Any]) -> str:
    authors = list(paper.get("authors") or [])
    if not authors and paper.get("author"):
        authors = [a.strip() for a in str(paper["author"]).split(";") if a.strip()]
    return (
        str(paper.get("citation_key") or "").strip()
        or build_citation_key(authors, paper.get("year"), paper.get("title"))
        or f"paper_{str(paper.get('id') or '')[:8]}"
    )


def _load_paper_guide(db: sqlite3.Connection, paper_id: str) -> dict[str, Any] | None:
    if not table_exists(db, "material_overviews"):
        return None
    row = db.execute(
        "SELECT guide_json, example FROM material_overviews WHERE material_id = ?",
        (paper_id,),
    ).fetchone()
    if row is None or int(row["example"] or 0) == 1:
        return None
    try:
        parsed = json.loads(row["guide_json"])
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


def _ref_from_source(paper_id: str, citation_key: str, src: Any) -> dict[str, Any] | None:
    if not isinstance(src, dict):
        return None
    quote = str(src.get("quote") or "").strip()
    page = src.get("page")
    if not quote or not isinstance(page, int) or page < 1:
        return None
    return {
        "paper_id": paper_id,
        "citation_key": citation_key,
        "page": page,
        "quote": quote[:220],
    }


def _dedupe_refs(refs: list[dict[str, Any]], limit: int = 4) -> list[dict[str, Any]]:
    seen: set[tuple[int, str]] = set()
    out: list[dict[str, Any]] = []
    for ref in refs:
        key = (int(ref["page"]), str(ref["quote"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
        if len(out) >= limit:
            break
    return out


def _load_sorted_papers(db: sqlite3.Connection, paper_ids: list[str]) -> list[dict[str, Any]]:
    unique_ids = list(dict.fromkeys(str(pid).strip() for pid in paper_ids if str(pid).strip()))
    if len(unique_ids) < 2 or len(unique_ids) > 20:
        raise MultiPaperComparisonError("请选择 2 至 20 篇文献进行跨篇对比")
    if not table_exists(db, "papers"):
        raise MultiPaperComparisonError("文献库尚未初始化")
    loaded: list[dict[str, Any]] = []
    for pid in unique_ids:
        row = db.execute("SELECT payload FROM papers WHERE id = ?", (pid,)).fetchone()
        if row is None:
            raise MultiPaperComparisonError(f"文献不存在: {pid}")
        loaded.append(json.loads(row["payload"]))
    loaded.sort(
        key=lambda p: (
            str(p.get("year") or "9999"),
            str(p.get("title") or p.get("filename") or "").casefold(),
            str(p["id"]),
        )
    )
    return loaded


def _build_paper_row(
    db: sqlite3.Connection,
    data_root: Path,
    paper: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, list[Any]]:
    pid = str(paper["id"])
    ck = _paper_citation_key(paper)
    guide = _load_paper_guide(db, pid)
    highlights = load_highlight_synthesis_sources(data_root, paper)
    sources_map = (guide.get("sources") or {}) if isinstance(guide, dict) else {}
    framework = (guide.get("framework") or {}) if isinstance(guide, dict) else {}

    # 1. problem_gap
    problem = str(framework.get("problem") or "").strip()
    gap = str(framework.get("gap") or "").strip()
    pg_parts = [p for p in (problem, tr("切入缺口：{0}", gap) if gap else "") if p]
    pg_refs: list[dict[str, Any]] = []
    for fk in ("framework:problem", "framework:gap"):
        for src in sources_map.get(fk) or []:
            ref = _ref_from_source(pid, ck, src)
            if ref:
                pg_refs.append(ref)
    if not pg_parts and paper.get("abstract"):
        abstract = str(paper["abstract"]).strip()
        pg_parts.append(abstract[:260] + ("…" if len(abstract) > 260 else ""))
        pg_refs.append({"paper_id": pid, "citation_key": ck, "page": 1, "quote": abstract[:200]})
    problem_gap_cell = {
        "summary": "\n".join(pg_parts) or tr("暂未填写研究问题（可在阅读侧栏或高亮后生成）"),
        "evidence_refs": _dedupe_refs(pg_refs),
    }

    # 2. approach
    approach = str(framework.get("approach") or "").strip()
    contribution = str(framework.get("contribution") or "").strip()
    recall = str((guide or {}).get("recall") or "").strip()
    app_parts = [
        p for p in (approach, tr("核心贡献：{0}", contribution) if contribution else "") if p
    ]
    if not app_parts and recall:
        app_parts.append(recall)
    app_refs: list[dict[str, Any]] = []
    for fk in ("framework:approach", "framework:contribution", "recall"):
        for src in sources_map.get(fk) or []:
            ref = _ref_from_source(pid, ck, src)
            if ref:
                app_refs.append(ref)
    approach_cell = {
        "summary": "\n".join(app_parts) or tr("暂未记录核心方法（可通过高亮或 AI 梳理补充）"),
        "evidence_refs": _dedupe_refs(app_refs),
    }

    # 3. claims_evidence
    claims = (guide.get("claims") or []) if isinstance(guide, dict) else []
    claim_lines: list[str] = []
    claim_refs: list[dict[str, Any]] = []
    for item in claims[:4]:
        if not isinstance(item, dict):
            continue
        c_title = str(item.get("title") or "").strip()
        c_stmt = str(item.get("statement") or "").strip()
        line = f"{c_title}：{c_stmt}" if c_title and c_stmt else (c_title or c_stmt)
        if line:
            claim_lines.append(f"· {line[:180]}")
        ref = _ref_from_source(pid, ck, item.get("source"))
        if ref:
            claim_refs.append(ref)
        for rel in item.get("relations") or []:
            if isinstance(rel, dict):
                r_ref = _ref_from_source(pid, ck, rel.get("source"))
                if r_ref:
                    claim_refs.append(r_ref)
    if not claim_lines and highlights:
        for unit in highlights[:4]:
            quote = str(unit.reading_source.get("quote") or "").strip()
            if quote:
                claim_lines.append(tr("· [高亮 p.{0}] {1}", unit.page, quote[:140]))
                claim_refs.append(
                    {"paper_id": pid, "citation_key": ck, "page": unit.page, "quote": quote[:220]}
                )
    claims_cell = {
        "summary": "\n".join(claim_lines) or tr("暂无已梳理的论点或高亮摘录"),
        "evidence_refs": _dedupe_refs(claim_refs, limit=5),
    }

    # 4. limitations
    lim_lines: list[str] = []
    lim_refs: list[dict[str, Any]] = []
    checks = (guide.get("frameworkChecks") or {}) if isinstance(guide, dict) else {}
    for chk_key, chk_label in (
        ("premises", tr("前提")),
        ("boundaries", tr("边界")),
        ("alternatives", tr("替代解释")),
        ("tests", tr("待检验")),
    ):
        chk = checks.get(chk_key)
        if isinstance(chk, dict) and str(chk.get("text") or "").strip():
            lim_lines.append(f"[{chk_label}] {str(chk['text']).strip()[:140]}")
        for src in sources_map.get(f"frameworkChecks:{chk_key}") or []:
            ref = _ref_from_source(pid, ck, src)
            if ref:
                lim_refs.append(ref)
    notes = (guide.get("argumentNotes") or []) if isinstance(guide, dict) else []
    for note in notes:
        if not isinstance(note, dict):
            continue
        if note.get("kind") in {"premises", "boundaries", "alternatives", "tests"}:
            txt = str(note.get("text") or "").strip()
            if txt:
                lim_lines.append(f"· {txt[:150]}")
            for src in sources_map.get(f"argument-note:{note.get('id')}") or []:
                ref = _ref_from_source(pid, ck, src)
                if ref:
                    lim_refs.append(ref)
            if len(lim_lines) >= 4:
                break
    limitations_cell = {
        "summary": "\n".join(lim_lines[:4]) or tr("暂无前提或失效边界记录"),
        "evidence_refs": _dedupe_refs(lim_refs),
    }

    row = {
        "paper_id": pid,
        "title": str(paper.get("title") or paper.get("filename") or pid),
        "authors": list(paper.get("authors") or []),
        "author": str(paper.get("author") or ""),
        "year": paper.get("year"),
        "venue": paper.get("venue"),
        "citation_key": ck,
        "doi": paper.get("doi"),
        "media_kind": paper.get("media_kind", "pdf"),
        "cells": {
            "problem_gap": problem_gap_cell,
            "approach": approach_cell,
            "claims_evidence": claims_cell,
            "limitations": limitations_cell,
        },
    }
    return row, guide, highlights


def build_comparison_matrix(
    db: sqlite3.Connection,
    data_root: Path,
    paper_ids: list[str],
    *,
    title: str = "",
    focus: str = "",
) -> dict[str, Any]:
    """Deterministically build a chronological, provenance-backed comparison matrix for 2..20 papers."""
    sorted_papers = _load_sorted_papers(db, paper_ids)
    rows: list[dict[str, Any]] = []
    for paper in sorted_papers:
        row, _, _ = _build_paper_row(db, data_root, paper)
        rows.append(row)

    years = [str(r["year"]) for r in rows if r.get("year")]
    span = (
        f" ({min(years)}–{max(years)})"
        if len(set(years)) >= 2
        else (f" ({years[0]})" if years else "")
    )
    resolved_title = title.strip() or tr("跨文献对比 · {0} 篇{1}", len(rows), span)
    summary_lines = [
        tr("共对比 **{0}** 篇文献（按年份升序排列）：", len(rows))
        + " → ".join(f"[{r['citation_key']}]" for r in rows)
    ]
    if focus.strip():
        summary_lines.append(tr("对比关注点：{0}", focus.strip()))

    now = time.time()
    return {
        "id": f"cmp-{uuid.uuid4().hex[:12]}",
        "title": resolved_title,
        "focus_question": focus.strip(),
        "paper_ids": [r["paper_id"] for r in rows],
        "columns": [dict(col) for col in BASE_COLUMNS],
        "rows": rows,
        "synthesis_markdown": "\n\n".join(summary_lines),
        "use_ai": False,
        "provider": None,
        "model": None,
        "created_at": now,
        "updated_at": now,
    }


def _collect_verified_evidence_pool(
    db: sqlite3.Connection,
    data_root: Path,
    papers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    pool: list[dict[str, Any]] = []
    for paper in papers:
        pid = str(paper["id"])
        ck = _paper_citation_key(paper)
        per_paper_seen: set[tuple[int, str]] = set()
        per_paper_count = 0

        def add_unit(page: int, quote: str, source_tag: str) -> None:
            nonlocal per_paper_count
            if per_paper_count >= 10:
                return
            clean = " ".join(quote.split()).strip()
            if not clean:
                return
            short = clean[:320]
            sig = (page, short[:120])
            if sig in per_paper_seen:
                return
            per_paper_seen.add(sig)
            pool.append(
                {
                    "ref_id": len(pool),
                    "paper_id": pid,
                    "citation_key": ck,
                    "page": max(1, int(page)),
                    "quote": short,
                    "source_tag": source_tag,
                }
            )
            per_paper_count += 1

        guide = _load_paper_guide(db, pid)
        if isinstance(guide, dict):
            for claim in guide.get("claims") or []:
                if not isinstance(claim, dict):
                    continue
                src = claim.get("source")
                if isinstance(src, dict) and src.get("quote"):
                    add_unit(
                        int(src.get("page") or 1),
                        str(src["quote"]),
                        f"claim:{claim.get('title', '')}",
                    )
                for rel in claim.get("relations") or []:
                    if (
                        isinstance(rel, dict)
                        and isinstance(rel.get("source"), dict)
                        and rel["source"].get("quote")
                    ):
                        add_unit(
                            int(rel["source"].get("page") or 1),
                            str(rel["source"]["quote"]),
                            f"relation:{rel.get('title', '')}",
                        )

        for unit in load_highlight_synthesis_sources(data_root, paper):
            add_unit(unit.page, str(unit.reading_source.get("quote") or unit.text), "highlight")

        if paper.get("abstract"):
            add_unit(1, str(paper["abstract"]), "abstract")

        if per_paper_count < 8:
            if paper.get("media_kind") == "web":
                try:
                    snap = load_verified_web_snapshot(data_root, paper)
                    for block in snap.get("blocks") or []:
                        if isinstance(block, dict):
                            txt = block_searchable_text(block)
                            if txt:
                                add_unit(1, txt, "web_block")
                except (WebSnapshotError, OSError, ValueError):
                    pass
            else:
                for block in load_pdf_blocks_safe(data_root, paper):
                    txt, page, _ = _block_text_and_page(block)
                    if txt:
                        add_unit(page or 1, txt, "pdf_block")

    return pool


async def _run_comparison_agent(
    *,
    matrix_title: str,
    focus: str,
    rows: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    model_cfg: dict[str, Any],
    model_override: Model | None = None,
) -> tuple[SynthesizedComparisonOutput, dict[str, Any]]:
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
                timeout=min(int(model_cfg.get("timeout", 120)), 180),
                use_proxy=bool(model_cfg.get("use_proxy", False)),
                scope=model_cfg["scope"],
                role="synthesis",
                profile_id=model_cfg.get("profile_id"),
            )
        except AIProviderError as error:
            raise MultiPaperComparisonError(str(error)) from error

    agent = Agent(
        model=model,
        output_type=PromptedOutput(SynthesizedComparisonOutput),
        instructions=answer_in_locale(MULTI_PAPER_PROMPT),
        model_settings=ModelSettings(
            max_tokens=max(int(model_cfg.get("max_output_tokens", 4096)), 4096),
            temperature=0.1,
        ),
        retries=1,
    )
    payload = {
        "title": matrix_title,
        "focus": focus,
        "base_columns": [dict(c) for c in BASE_COLUMNS],
        "papers": [
            {
                "paper_id": r["paper_id"],
                "citation_key": r["citation_key"],
                "title": r["title"],
                "year": r.get("year"),
                "venue": r.get("venue"),
            }
            for r in rows
        ],
        "evidence_pool": [
            {
                "ref_id": item["ref_id"],
                "paper_id": item["paper_id"],
                "citation_key": item["citation_key"],
                "page": item["page"],
                "quote": item["quote"],
            }
            for item in pool
        ],
    }
    try:
        result = await agent.run(json.dumps(payload, ensure_ascii=False))
        return result.output, meta
    except Exception as error:
        raise MultiPaperComparisonError(f"AI 跨篇对比分析失败：{error}") from error
    finally:
        if http_client is not None:
            await http_client.aclose()


def synthesize_comparison_matrix(
    db: sqlite3.Connection,
    data_root: Path,
    settings: dict[str, Any],
    paper_ids: list[str],
    *,
    title: str = "",
    focus: str = "",
    model_override: Model | None = None,
) -> dict[str, Any]:
    """Run AI cross-paper comparison with strict per-paper evidence_ref provenance filtering."""
    sorted_papers = _load_sorted_papers(db, paper_ids)
    base = build_comparison_matrix(db, data_root, paper_ids, title=title, focus=focus)
    pool = _collect_verified_evidence_pool(db, data_root, sorted_papers)

    if model_override is not None:
        model_cfg: dict[str, Any] = {
            "provider": "openai_compatible",
            "base_url": "override",
            "model_name": "override",
            "timeout": 60,
            "max_output_tokens": 4096,
            "use_proxy": False,
            "scope": "model",
        }
    else:
        try:
            model_cfg = resolve_role_model_config(settings, "synthesis")
        except AIProviderError as error:
            raise MultiPaperComparisonError(str(error)) from error

    ai_out, meta = asyncio.run(
        _run_comparison_agent(
            matrix_title=base["title"],
            focus=focus,
            rows=base["rows"],
            pool=pool,
            model_cfg=model_cfg,
            model_override=model_override,
        )
    )

    columns = [dict(c) for c in BASE_COLUMNS]
    existing_keys = {c["key"] for c in columns}
    custom_keys: set[str] = set()
    for spec in ai_out.custom_columns[:3]:
        ck = spec.key.strip().replace(" ", "_")[:40]
        label = spec.label.strip()[:60]
        if ck and label and ck not in existing_keys:
            columns.append({"key": ck, "label": label, "is_custom": True})
            existing_keys.add(ck)
            custom_keys.add(ck)

    pool_by_id = {item["ref_id"]: item for item in pool}
    rows_by_pid = {row["paper_id"]: copy.deepcopy(row) for row in base["rows"]}

    for cell in ai_out.cells:
        pid = cell.paper_id.strip()
        col_key = cell.column_key.strip()
        if pid not in rows_by_pid or col_key not in existing_keys:
            continue
        summary = cell.summary.strip()
        if not summary:
            continue
        valid_refs: list[dict[str, Any]] = []
        for ref_id in cell.evidence_ref_ids:
            unit = pool_by_id.get(ref_id)
            if unit is not None and unit["paper_id"] == pid:
                valid_refs.append(
                    {
                        "paper_id": pid,
                        "citation_key": unit["citation_key"],
                        "page": unit["page"],
                        "quote": unit["quote"],
                    }
                )
        prior_refs = rows_by_pid[pid]["cells"].get(col_key, {}).get("evidence_refs", [])
        rows_by_pid[pid]["cells"][col_key] = {
            "summary": summary,
            "evidence_refs": _dedupe_refs(valid_refs) if valid_refs else prior_refs,
        }

    # Ensure every custom column exists on every row even if AI omitted one cell.
    for row in rows_by_pid.values():
        for ck in custom_keys:
            row["cells"].setdefault(ck, {"summary": "—", "evidence_refs": []})

    ordered_rows = [rows_by_pid[row["paper_id"]] for row in base["rows"]]
    base["columns"] = columns
    base["rows"] = ordered_rows
    if ai_out.synthesis_markdown.strip():
        base["synthesis_markdown"] = ai_out.synthesis_markdown.strip()
    base["use_ai"] = True
    base["provider"] = meta.get("provider")
    base["model"] = meta.get("model")
    base["updated_at"] = time.time()
    return base


def _row_to_matrix(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "paper_ids": json.loads(row["paper_ids_json"]),
        "focus_question": row["focus_question"],
        "columns": json.loads(row["columns_json"]),
        "rows": json.loads(row["rows_json"]),
        "synthesis_markdown": row["synthesis_markdown"],
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def save_comparison_matrix(db: sqlite3.Connection, matrix: dict[str, Any]) -> dict[str, Any]:
    ensure_comparison_schema(db)
    now = time.time()
    created_at = float(matrix.get("created_at") or now)
    db.execute(
        """
        INSERT OR REPLACE INTO comparison_matrices (
            id, title, paper_ids_json, focus_question,
            columns_json, rows_json, synthesis_markdown, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            matrix["id"],
            matrix["title"],
            json.dumps(matrix["paper_ids"], ensure_ascii=False),
            matrix.get("focus_question") or "",
            json.dumps(matrix["columns"], ensure_ascii=False),
            json.dumps(matrix["rows"], ensure_ascii=False),
            matrix.get("synthesis_markdown") or "",
            created_at,
            now,
        ),
    )
    saved = copy.deepcopy(matrix)
    saved["created_at"] = created_at
    saved["updated_at"] = now
    return saved


def list_comparison_matrices(db: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_comparison_schema(db)
    rows = db.execute(
        "SELECT * FROM comparison_matrices ORDER BY updated_at DESC, created_at DESC"
    ).fetchall()
    return [_row_to_matrix(row) for row in rows]


def get_comparison_matrix(db: sqlite3.Connection, matrix_id: str) -> dict[str, Any] | None:
    ensure_comparison_schema(db)
    row = db.execute("SELECT * FROM comparison_matrices WHERE id = ?", (matrix_id,)).fetchone()
    return _row_to_matrix(row) if row is not None else None


def delete_comparison_matrix(db: sqlite3.Connection, matrix_id: str) -> bool:
    ensure_comparison_schema(db)
    cursor = db.execute("DELETE FROM comparison_matrices WHERE id = ?", (matrix_id,))
    return cursor.rowcount > 0


def _md_escape_cell(text: str) -> str:
    return " ".join(text.replace("|", "\\|").splitlines()).strip()


def export_comparison_markdown_bundle(
    matrix: dict[str, Any], papers_by_id: dict[str, dict[str, Any]]
) -> str:
    """Export comparison matrix table, prose synthesis, and BibTeX bibliography entries."""
    lines: list[str] = [f"# {matrix.get('title') or tr('跨文献对比矩阵')}", ""]
    if matrix.get("focus_question"):
        lines.append(tr("**研究关注点**：{0}", matrix["focus_question"]))
        lines.append("")

    columns = matrix.get("columns") or []
    headers = [tr("文献 / 年份"), *[tr(str(col.get("label") or col.get("key"))) for col in columns]]
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join("---" for _ in headers) + " |")

    for row in matrix.get("rows") or []:
        ck = row.get("citation_key") or row.get("paper_id")
        yr = row.get("year") or "n.d."
        first_col = _md_escape_cell(f"**{row.get('title') or ck}** ({yr}) `[{ck}]`")
        cells = row.get("cells") or {}
        row_cells = [first_col]
        for col in columns:
            cell = cells.get(col["key"]) or {}
            summary = str(cell.get("summary") or "—")
            refs = cell.get("evidence_refs") or []
            ref_tag = ""
            if refs:
                pages = ", ".join(dict.fromkeys(f"p.{r['page']}" for r in refs if r.get("page")))
                if pages:
                    ref_tag = f" *({pages})*"
            row_cells.append(_md_escape_cell(f"{summary}{ref_tag}"))
        lines.append("| " + " | ".join(row_cells) + " |")

    lines.append("")
    if matrix.get("synthesis_markdown"):
        lines.append(tr("## 跨文献综合对比"))
        lines.append("")
        lines.append(str(matrix["synthesis_markdown"]).strip())
        lines.append("")

    lines.append(tr("## BibTeX 参考文献"))
    lines.append("")
    lines.append("```bibtex")
    bib_entries: list[str] = []
    for row in matrix.get("rows") or []:
        paper = papers_by_id.get(row["paper_id"])
        if paper is not None:
            bib_entries.append(format_paper_bibtex(paper).strip())
        else:
            fallback_paper = {
                "id": row["paper_id"],
                "title": row.get("title"),
                "authors": row.get("authors") or [],
                "year": row.get("year"),
                "venue": row.get("venue"),
                "citation_key": row.get("citation_key"),
                "doi": row.get("doi"),
            }
            bib_entries.append(format_paper_bibtex(fallback_paper).strip())
    lines.append("\n\n".join(bib_entries))
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def create_comparison_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    settings: Any,
) -> APIRouter:
    router = APIRouter(prefix="/api/comparisons")

    @router.get("")
    def list_comparisons():
        with closing(connect()) as db:
            return {"items": list_comparison_matrices(db)}

    @router.post("", status_code=201)
    def create_comparison(body: CreateComparisonBody):
        try:
            with closing(connect()) as db:
                ensure_comparison_schema(db)
                if body.use_ai:
                    matrix = synthesize_comparison_matrix(
                        db,
                        data_root(),
                        settings.read()["values"],
                        body.paper_ids,
                        title=body.title,
                        focus=body.focus,
                    )
                else:
                    matrix = build_comparison_matrix(
                        db,
                        data_root(),
                        body.paper_ids,
                        title=body.title,
                        focus=body.focus,
                    )
                with db:
                    saved = save_comparison_matrix(db, matrix)
                return saved
        except MultiPaperComparisonError as error:
            raise HTTPException(422, str(error)) from error

    @router.get("/{matrix_id}")
    def get_comparison(matrix_id: str):
        with closing(connect()) as db:
            item = get_comparison_matrix(db, matrix_id)
        if item is None:
            raise HTTPException(404, "对比矩阵不存在")
        return item

    @router.delete("/{matrix_id}")
    def delete_comparison(matrix_id: str):
        with closing(connect()) as db, db:
            removed = delete_comparison_matrix(db, matrix_id)
        if not removed:
            raise HTTPException(404, "对比矩阵不存在")
        return {"deleted": matrix_id}

    @router.get("/{matrix_id}/export")
    def export_comparison(matrix_id: str):
        with closing(connect()) as db:
            item = get_comparison_matrix(db, matrix_id)
            if item is None:
                raise HTTPException(404, "对比矩阵不存在")
            papers_by_id: dict[str, dict[str, Any]] = {}
            if table_exists(db, "papers"):
                for row in db.execute("SELECT id, payload FROM papers"):
                    papers_by_id[row["id"]] = json.loads(row["payload"])
        bundle = export_comparison_markdown_bundle(item, papers_by_id)
        return Response(
            content=bundle,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="comparison-{matrix_id}.md"'},
        )

    return router
