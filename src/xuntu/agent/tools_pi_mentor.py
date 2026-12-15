"""Built-in 「寻之 · PI 导师精读」 skill pack for rigor critique, methodology synthesis, and Object-Canvas proposals."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote as url_quote
from urllib.parse import urlencode

from fastapi import HTTPException
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    ProposalExecutionResult,
)
from xuntu.agent.tools_library import (
    _load_library_state,
    _load_paper_sections_corpus,
    _proposal_error,
    _to_cited_card,
)
from xuntu.core.paper_types import is_web_paper
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.search_index import (
    load_pdf_blocks_safe,
    score_text,
    snippet_for_terms,
    tokenize_query,
)
from xuntu.library.zotero_library import build_citation_key
from xuntu.parsing.arxiv_companion import load_or_build_companion_materials
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.web_snapshot import WebSnapshotError, load_verified_web_snapshot

CanvasNodeKind = Literal["note", "material", "group"]
CanvasMaterialKind = Literal["figure", "table", "equation"]
CanvasColor = Literal["teal", "amber", "rose", "slate", "violet"]
CanvasEdgeKind = Literal[
    "supports",
    "illustrates",
    "limits",
    "compares",
    "questions",
    "leads_to",
]

_ASSET_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(?:png|jpg|webp|gif)$")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_FIG_CAPTION_LINE_RE = re.compile(
    r"(?:^|\n)\s*((?:续\s*图|图|Figure|Fig\.?)\s*\d+[A-Za-z]?(?:\.\d+)?)\s*[:.：—–-]\s*([^\n]{3,220})",
    re.IGNORECASE,
)
_TBL_CAPTION_LINE_RE = re.compile(
    r"(?:^|\n)\s*((?:续\s*表|表|Table|Tab\.?)\s*\d+[A-Za-z]?(?:\.\d+)?)\s*[:.：—–-]\s*([^\n]{3,220})",
    re.IGNORECASE,
)
_MATERIAL_NUM_RE = re.compile(
    r"(?:figure|fig\.?|table|tab\.?|equation|eq\.?|式|图|表)\s*\(?(\d+[a-z]?(?:\.\d+)?)\)?",
    re.IGNORECASE,
)

_SETUP_SIGNALS: tuple[str, ...] = (
    "benchmark",
    "dataset",
    "evaluation",
    "protocol",
    "metric",
    "accuracy",
    "pass@",
    "f1",
    "split",
    "held-out",
    "train",
    "test",
    "episode",
    "turn",
    "horizon",
    "task",
    "setup",
    "implementation",
    "hyperparameter",
    "实验设置",
    "数据集",
    "基准",
    "测试任务",
    "评测",
    "指标",
    "划分",
    "轮次",
)

_ABLATION_SIGNALS: tuple[str, ...] = (
    "ablation",
    "baseline",
    "w/o",
    "without",
    "variant",
    "outperform",
    "compare",
    "comparison",
    "improvement",
    "delta",
    "sota",
    "state-of-the-art",
    "table",
    "消融",
    "基线",
    "对比",
    "去除",
    "变体",
    "提升",
)

_LIMITATION_SIGNALS: tuple[str, ...] = (
    "limitation",
    "threat",
    "validity",
    "assumption",
    "boundary",
    "failure",
    "fail",
    "error",
    "bottleneck",
    "overhead",
    "latency",
    "cost",
    "leakage",
    "contamination",
    "variance",
    "seed",
    "future work",
    "scope",
    "局限",
    "边界",
    "前提",
    "假设",
    "失效",
    "隐患",
    "泄漏",
    "开销",
    "方差",
    "随机种子",
)

_METHOD_SIGNALS: tuple[str, ...] = (
    "method",
    "approach",
    "architecture",
    "framework",
    "algorithm",
    "objective",
    "loss",
    "formulation",
    "pipeline",
    "module",
    "memory",
    "agent",
    "方法",
    "架构",
    "机制",
    "模型",
    "算法",
    "目标函数",
    "模块",
)

_CAVEAT_NODE_CUES: tuple[str, ...] = (
    "limitation",
    "caveat",
    "threat",
    "risk",
    "question",
    "missing",
    "leakage",
    "bias",
    "局限",
    "隐患",
    "质疑",
    "问题",
    "边界",
    "缺失",
    "漏洞",
    "风险",
    "?",
    "？",
)

PI_REVIEW_RUBRIC = {
    "role": "寻之 · PI 导师精读审稿规程",
    "required_markdown_table": "审稿维度 | 原文实证依据 [p.X] | PI 审稿研判",
    "dimensions": [
        "1. 测试任务与评测协议（数据集规模、任务复杂度、训练/测试隔离与防泄漏设计）",
        "2. 基线公平性与消融完备度（对照基线强度、关键模块 w/o 消融幅度、超参/算力预算对齐）",
        "3. 统计显著性与可复现信号（多次随机种子均值±方差、误差棒、关键图表/公式闭环）",
        "4. 前提假设与外推失效边界（作者明示局限 vs 未受控混淆变量/真实场景泛化隐患）",
    ],
    "epistemic_separation": (
        "必须严格区分【原文明示事实（须附 [p.X] / [Table N] / [Figure N] 锚点）】"
        "与【PI 审稿外推隐患 / 原文未报告的缺失对照】，严禁编造任何未出现在证据档案中的数值、页码或实验结论。"
    ),
}


class ProposedCanvasNode(BaseModel):
    """Node specification for Xuntu's confirmable Object-Canvas whiteboard proposal."""

    id: str = Field(
        min_length=1,
        max_length=120,
        description="Unique node identifier within the canvas proposal",
    )
    kind: CanvasNodeKind = Field(description="Canvas card kind: 'note', 'material', or 'group'")
    title: str = Field(min_length=1, max_length=240, description="Concise card title")
    markdown: str = Field(
        default="",
        max_length=4000,
        description="Structured Markdown content (supports bullet points and $LaTeX$)",
    )
    page: int | None = Field(
        default=None,
        description="1-based source page number in the paper (must be within 1..page_count)",
    )
    quote: str = Field(
        default="",
        max_length=1000,
        description="Verbatim quote, caption, or table excerpt grounded in the paper",
    )
    material_kind: CanvasMaterialKind | None = Field(
        default=None,
        description="When kind='material', specify 'figure', 'table', or 'equation'",
    )
    color: CanvasColor = Field(
        default="teal",
        description="Visual card color accent ('teal', 'amber', 'rose', 'slate', 'violet')",
    )
    x: float | None = Field(
        default=None,
        description="Optional horizontal canvas position; auto-arranged in columns if omitted",
    )
    y: float | None = Field(
        default=None,
        description="Optional vertical canvas position; auto-arranged without overlap if omitted",
    )


class ProposedCanvasEdge(BaseModel):
    """Directed semantic relation between two Object-Canvas nodes."""

    from_id: str = Field(min_length=1, max_length=120, description="Source node ID")
    to_id: str = Field(min_length=1, max_length=120, description="Target node ID")
    kind: CanvasEdgeKind = Field(
        default="supports",
        description="Relation kind: 'supports', 'illustrates', 'limits', 'compares', 'questions', or 'leads_to'",
    )
    label: str = Field(default="", max_length=200, description="Concise edge annotation")


def _sanitize_id(raw: str, prefix: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", raw.strip()).strip("_")
    return cleaned[:110] or prefix


def _coerce_material_kind(raw: Any) -> CanvasMaterialKind:
    val = str(raw or "").strip().lower()
    if val == "table":
        return "table"
    if val == "equation":
        return "equation"
    return "figure"


def _safe_citation_key(paper: dict[str, Any]) -> str:
    explicit = str(paper.get("citation_key") or "").strip()
    if explicit:
        return explicit
    authors = [str(a).strip() for a in (paper.get("authors") or []) if str(a).strip()]
    if not authors and paper.get("author"):
        authors = [a.strip() for a in str(paper["author"]).split(";") if a.strip()]
    year_val = paper.get("year")
    year_str = str(year_val).strip() if year_val is not None else None
    title_str = str(paper.get("title") or "").strip() or None
    return (
        build_citation_key(authors, year_str, title_str)
        or f"paper_{str(paper.get('id') or '')[:8]}"
    )


def _resolve_pdf_page_count(data_root: Path, paper: dict[str, Any]) -> int:
    pages_meta = paper.get("pdf_info", {}).get("pages") or []
    explicit = int(paper.get("page_count") or len(pages_meta) or 0)
    if explicit > 0:
        return explicit
    if is_web_paper(paper):
        return 1
    pdf_path = data_root / str(paper.get("id") or "") / "source.pdf"
    if pdf_path.is_file():
        try:
            return len(PdfReader(str(pdf_path)).pages)
        except (OSError, ValueError, PdfReadError):
            return 0
    return 0


def _page_dimensions(paper: dict[str, Any], page_num: int) -> tuple[float, float]:
    pages_meta = paper.get("pdf_info", {}).get("pages") or []
    idx = max(0, page_num - 1)
    meta = pages_meta[idx] if idx < len(pages_meta) and isinstance(pages_meta[idx], dict) else {}
    pw = float(meta.get("width") or 612.0)
    ph = float(meta.get("height") or 792.0)
    return (pw if pw > 0 else 612.0), (ph if ph > 0 else 792.0)


def _bbox_to_bottomleft_rect(
    bbox: Any,
    page_width: float,
    page_height: float,
) -> list[float] | None:
    """Convert normalized [0..1] top-left or absolute top-left PDF bbox into bottom-left [x0, y0, x1, y1]."""
    if bbox is None:
        return None
    x0: float
    y0: float
    x1: float
    y1: float
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            x0, y0, x1, y1 = [float(v) for v in bbox]
        except (TypeError, ValueError):
            return None
    elif isinstance(bbox, dict):
        try:
            x0 = float(bbox["x0"])
            y0 = float(bbox["y0"])
            x1 = float(bbox["x1"])
            y1 = float(bbox["y1"])
        except (KeyError, TypeError, ValueError):
            return None
    else:
        return None

    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        return None
    if x1 <= x0 or y1 <= y0:
        return None

    is_normalized = x0 >= 0.0 and y0 >= 0.0 and x1 <= 1.001 and y1 <= 1.001
    px0 = x0 * page_width if is_normalized else x0
    px1 = x1 * page_width if is_normalized else x1
    py_top = y0 * page_height if is_normalized else y0
    py_bottom = y1 * page_height if is_normalized else y1

    bl_x0 = round(max(0.0, min(page_width, px0)), 2)
    bl_x1 = round(max(0.0, min(page_width, px1)), 2)
    bl_y0 = round(max(0.0, min(page_height, page_height - py_bottom)), 2)
    bl_y1 = round(max(0.0, min(page_height, page_height - py_top)), 2)
    if bl_x1 <= bl_x0 or bl_y1 <= bl_y0:
        return None
    return [bl_x0, bl_y0, bl_x1, bl_y1]


def _valid_bottomleft_rect(rect: Any) -> list[float] | None:
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    try:
        vals = [round(float(v), 2) for v in rect]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    if vals[2] <= vals[0] or vals[3] <= vals[1] or vals[0] < 0 or vals[1] < 0:
        return None
    return vals


def _build_pdf_crop_url(
    paper_id: str,
    page: int,
    rect: list[float],
    *,
    scale: float = 3.0,
) -> str:
    query = urlencode(
        {
            "page": page,
            "x0": rect[0],
            "y0": rect[1],
            "x1": rect[2],
            "y1": rect[3],
            "scale": scale,
        }
    )
    return f"/api/papers/{url_quote(paper_id, safe='')}/pdf-crop?{query}"


def _extract_visual_materials(
    db: sqlite3.Connection,
    data_root: Path,
    paper: dict[str, Any],
    corpus: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Collect verified figures, tables, and equations with real crop URLs when geometry exists."""
    paper_id = str(paper["id"])
    materials: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    hidden_ids: set[str] = set()
    overrides: dict[str, dict[str, Any]] = {}
    custom_rows: list[tuple[str, dict[str, Any]]] = []
    if table_exists(db, "material_curation"):
        for row in db.execute(
            "SELECT item_id, op, payload_json FROM material_curation WHERE paper_id = ? ORDER BY updated_at ASC",
            (paper_id,),
        ).fetchall():
            item_id = str(row["item_id"])
            op = str(row["op"])
            if op == "hide":
                hidden_ids.add(item_id)
                continue
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            if op == "override":
                overrides[item_id] = payload
            elif op in {"add", "custom"}:
                custom_rows.append((item_id, payload))

    def _append_material(
        *,
        material_id: str,
        kind: CanvasMaterialKind,
        label: str,
        title: str,
        page: int | None,
        rect: list[float] | None = None,
        crop_url: str | None = None,
        block_id: str | None = None,
    ) -> None:
        if not material_id or material_id in hidden_ids or material_id in seen_ids:
            return
        ovr = overrides.get(material_id)
        if ovr:
            if isinstance(ovr.get("label"), str) and ovr["label"].strip():
                label = ovr["label"].strip()
            if isinstance(ovr.get("title"), str) and ovr["title"].strip():
                title = ovr["title"].strip()
            if isinstance(ovr.get("page"), int) and ovr["page"] >= 1:
                page = int(ovr["page"])
            ovr_rect = _valid_bottomleft_rect(ovr.get("rect"))
            if ovr_rect is not None:
                rect = ovr_rect

        resolved_crop = crop_url
        if (
            resolved_crop is None
            and rect is not None
            and page is not None
            and not is_web_paper(paper)
        ):
            scale = 3.5 if kind == "equation" else 3.0
            resolved_crop = _build_pdf_crop_url(paper_id, page, rect, scale=scale)

        seen_ids.add(material_id)
        entry: dict[str, Any] = {
            "material_id": material_id,
            "kind": kind,
            "label": label.strip() or kind.capitalize(),
            "title": " ".join(title.split())[:240],
            "page": page,
            "crop_url": resolved_crop,
        }
        if block_id:
            entry["block_id"] = block_id
        if rect is not None:
            entry["rect"] = rect
        materials.append(entry)

    # 1. User-curated custom regions (always carry exact bottom-left rects when boxed by user).
    for item_id, payload in custom_rows:
        kind = _coerce_material_kind(payload.get("kind"))
        page_val = payload.get("page")
        page = int(page_val) if isinstance(page_val, int) and page_val >= 1 else 1
        rect = _valid_bottomleft_rect(payload.get("rect"))
        title = str(payload.get("title") or payload.get("tex") or payload.get("excerpt") or "")
        _append_material(
            material_id=item_id,
            kind=kind,
            label=str(payload.get("label") or f"自定义{kind}"),
            title=title,
            page=page,
            rect=rect,
            block_id=str(payload.get("block_id")) if payload.get("block_id") else None,
        )

    # 2. Web snapshot figures, tables, and display equations.
    if is_web_paper(paper):
        try:
            snap = load_verified_web_snapshot(data_root, paper)
            fig_idx = tbl_idx = eq_idx = 0
            for blk in snap.get("blocks") or []:
                if not isinstance(blk, dict):
                    continue
                bkind = blk.get("kind")
                bid = str(blk.get("block_id") or blk.get("id") or "")
                if bkind == "figure":
                    fig_idx += 1
                    asset_name = str(blk.get("asset_filename") or "")
                    crop = (
                        f"/api/papers/{url_quote(paper_id, safe='')}/assets/{asset_name}"
                        if _ASSET_NAME_RE.fullmatch(asset_name)
                        else None
                    )
                    caption = str(blk.get("caption") or blk.get("alt") or f"Figure {fig_idx}")
                    _append_material(
                        material_id=bid or f"web-fig-{fig_idx}",
                        kind="figure",
                        label=f"Figure {fig_idx}",
                        title=caption,
                        page=1,
                        crop_url=crop,
                        block_id=bid or None,
                    )
                elif bkind == "table":
                    tbl_idx += 1
                    headers = [str(h) for h in (blk.get("headers") or []) if str(h).strip()]
                    caption = str(blk.get("caption") or "").strip() or (
                        " | ".join(headers[:5]) if headers else f"Table {tbl_idx}"
                    )
                    _append_material(
                        material_id=bid or f"web-tbl-{tbl_idx}",
                        kind="table",
                        label=f"Table {tbl_idx}",
                        title=caption,
                        page=1,
                        block_id=bid or None,
                    )
                elif bkind == "math_block":
                    eq_idx += 1
                    tex = str(blk.get("tex") or "").strip()
                    _append_material(
                        material_id=bid or f"web-eq-{eq_idx}",
                        kind="equation",
                        label=f"Equation ({eq_idx})",
                        title=tex,
                        page=1,
                        block_id=bid or None,
                    )
        except (WebSnapshotError, OSError, ValueError):
            pass
        return materials[:60]

    # 3. Canonical parsed PDF structure & blocks.
    structured_pages_by_kind: set[tuple[str, int]] = set()
    if paper.get("state") == "ready" and paper.get("parser_provider") in CANONICAL_PROVIDERS:
        try:
            verified = load_verified_parse(data_root, paper)
            fig_idx = tbl_idx = eq_idx = 0
            for page_obj in verified.structure.get("pages") or []:
                if not isinstance(page_obj, dict):
                    continue
                page_num = int(page_obj.get("index", 0)) + 1
                default_pw, default_ph = _page_dimensions(paper, page_num)
                pw = float(page_obj.get("width") or default_pw)
                ph = float(page_obj.get("height") or default_ph)
                for fig in page_obj.get("figures") or []:
                    if not isinstance(fig, dict):
                        continue
                    fig_idx += 1
                    structured_pages_by_kind.add(("figure", page_num))
                    rect = _bbox_to_bottomleft_rect(fig.get("bbox"), pw, ph)
                    caption = str(fig.get("caption") or fig.get("label") or f"Figure {fig_idx}")
                    label = str(fig.get("label") or f"Figure {fig_idx}")
                    mid = str(fig.get("id") or f"p{page_num}-fig-{fig_idx}")
                    _append_material(
                        material_id=mid,
                        kind="figure",
                        label=label,
                        title=caption,
                        page=page_num,
                        rect=rect,
                        block_id=mid,
                    )
                for tbl in page_obj.get("tables") or []:
                    if not isinstance(tbl, dict):
                        continue
                    tbl_idx += 1
                    structured_pages_by_kind.add(("table", page_num))
                    rect = _bbox_to_bottomleft_rect(tbl.get("bbox"), pw, ph)
                    rows = tbl.get("rows") or []
                    row_preview = ""
                    if isinstance(rows, list) and rows:
                        first_row = rows[0] if isinstance(rows[0], list) else []
                        row_preview = " | ".join(str(c) for c in first_row[:5])
                    caption = str(tbl.get("caption") or row_preview or f"Table {tbl_idx}")
                    label = str(tbl.get("label") or f"Table {tbl_idx}")
                    mid = str(tbl.get("id") or f"p{page_num}-tbl-{tbl_idx}")
                    _append_material(
                        material_id=mid,
                        kind="table",
                        label=label,
                        title=caption,
                        page=page_num,
                        rect=rect,
                        block_id=mid,
                    )
                for eq in page_obj.get("equations") or []:
                    if not isinstance(eq, dict):
                        continue
                    eq_idx += 1
                    structured_pages_by_kind.add(("equation", page_num))
                    rect = _bbox_to_bottomleft_rect(eq.get("bbox"), pw, ph)
                    tex = str(eq.get("latex") or eq.get("text") or f"Equation ({eq_idx})")
                    mid = str(eq.get("id") or f"p{page_num}-eq-{eq_idx}")
                    _append_material(
                        material_id=mid,
                        kind="equation",
                        label=f"Equation ({eq_idx})",
                        title=tex,
                        page=page_num,
                        rect=rect,
                        block_id=mid,
                    )
        except ValueError:
            pass

    # 4. Fallback / supplement from parsed blocks (e.g. document.json or block-level equations/tables).
    blk_counts = {"figure": 0, "table": 0, "equation": 0}
    for blk in load_pdf_blocks_safe(data_root, paper):
        raw_kind = str(blk.get("kind") or blk.get("type") or "").lower()
        block_kind = str(blk.get("block_kind") or "").lower()
        if raw_kind in {"figure", "image"} or block_kind == "figure":
            mkind: CanvasMaterialKind = "figure"
        elif raw_kind == "table" or block_kind == "table":
            mkind = "table"
        elif raw_kind in {"equation", "formula", "math"} or block_kind in {
            "equation",
            "formula",
            "math",
        }:
            mkind = "equation"
        else:
            continue
        page_num = int(blk.get("page") or 1)
        if (mkind, page_num) in structured_pages_by_kind:
            continue
        blk_counts[mkind] += 1
        pw, ph = _page_dimensions(paper, page_num)
        rect = _valid_bottomleft_rect(blk.get("rect")) or _bbox_to_bottomleft_rect(
            blk.get("bbox"), pw, ph
        )
        text = str(
            blk.get("caption")
            or blk.get("title")
            or blk.get("latex")
            or blk.get("text")
            or blk.get("markdown")
            or ""
        ).strip()
        bid = str(blk.get("id") or f"p{page_num}-{mkind}-{blk_counts[mkind]}")
        default_label = (
            f"Figure {blk_counts[mkind]}"
            if mkind == "figure"
            else f"Table {blk_counts[mkind]}"
            if mkind == "table"
            else f"Equation ({blk_counts[mkind]})"
        )
        _append_material(
            material_id=bid,
            kind=mkind,
            label=str(blk.get("label") or default_label),
            title=text or default_label,
            page=page_num,
            rect=rect,
            block_id=bid,
        )

    # 5. Companion HTML materials if available.
    companion_meta = paper.get("companion_html")
    if isinstance(companion_meta, dict) and companion_meta.get("status") == "ready":
        try:
            for c_item in load_or_build_companion_materials(data_root, paper):
                ckind = _coerce_material_kind(c_item.get("kind"))
                cpage = int(c_item.get("page") or 1)
                pw, ph = _page_dimensions(paper, cpage)
                crect = _bbox_to_bottomleft_rect(c_item.get("bbox"), pw, ph)
                _append_material(
                    material_id=str(c_item.get("id") or f"comp-{len(materials) + 1}"),
                    kind=ckind,
                    label=str(c_item.get("label") or ckind.capitalize()),
                    title=str(c_item.get("caption") or c_item.get("text") or ""),
                    page=cpage,
                    rect=crect,
                )
        except (OSError, ValueError, KeyError):
            pass

    # 6. Native PDF text caption scan when unparsed PDF has no structured visual items yet.
    if not materials and corpus:
        for sec in corpus:
            sec_page = sec.get("page") if isinstance(sec.get("page"), int) else None
            raw_txt = str(sec.get("text") or "")
            for fig_m in _FIG_CAPTION_LINE_RE.finditer(raw_txt):
                lbl = " ".join(fig_m.group(1).split())
                cap = " ".join(fig_m.group(2).split())
                _append_material(
                    material_id=f"native-fig-p{sec_page or 1}-{len(materials) + 1}",
                    kind="figure",
                    label=lbl,
                    title=f"{lbl}: {cap}",
                    page=sec_page,
                    rect=None,
                    block_id=str(sec.get("id") or ""),
                )
            for tbl_m in _TBL_CAPTION_LINE_RE.finditer(raw_txt):
                lbl = " ".join(tbl_m.group(1).split())
                cap = " ".join(tbl_m.group(2).split())
                _append_material(
                    material_id=f"native-tbl-p{sec_page or 1}-{len(materials) + 1}",
                    kind="table",
                    label=lbl,
                    title=f"{lbl}: {cap}",
                    page=sec_page,
                    rect=None,
                    block_id=str(sec.get("id") or ""),
                )

    return materials[:60]


def _load_reader_annotations(
    db: sqlite3.Connection,
    data_root: Path,
    paper: dict[str, Any],
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Load user highlights and margin notes from SQLite or pdf_annotations.json."""
    paper_id = str(paper["id"])
    annotations: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if table_exists(db, "highlights") and table_exists(db, "material_snapshots"):
        rows = db.execute(
            """
            SELECT h.id, h.mark_type, h.color, h.quote, h.comment, h.locator_json
            FROM highlights h
            JOIN material_snapshots ms ON ms.id = h.snapshot_id
            WHERE ms.material_id = ?
            ORDER BY h.updated_at DESC
            LIMIT ?
            """,
            (paper_id, limit),
        ).fetchall()
        for row in rows:
            ann_id = str(row["id"])
            quote = str(row["quote"] or "").strip()
            comment = str(row["comment"] or "").strip()
            if not quote and not comment:
                continue
            page: int | None = None
            block_id: str | None = None
            try:
                locator = json.loads(row["locator_json"] or "{}")
                if isinstance(locator, dict):
                    pos = locator.get("position")
                    if isinstance(pos, dict) and isinstance(pos.get("pageIndex"), int):
                        page = int(pos["pageIndex"]) + 1
                    elif isinstance(locator.get("blockId"), str):
                        block_id = locator["blockId"]
                        page = 1
            except ValueError:
                pass
            seen_ids.add(ann_id)
            annotations.append(
                {
                    "id": ann_id,
                    "page": page,
                    "block_id": block_id,
                    "quote": quote[:400],
                    "comment": comment[:400],
                    "color": str(row["color"] or ""),
                    "mark_type": str(row["mark_type"] or "highlight"),
                }
            )

    if len(annotations) < limit and not is_web_paper(paper):
        ann_file = data_root / paper_id / "data" / "pdf_annotations.json"
        if ann_file.is_file():
            try:
                raw = json.loads(ann_file.read_text(encoding="utf-8"))
                doc = raw.get("document") if isinstance(raw.get("document"), dict) else raw
                raw_list = doc.get("annotations") if isinstance(doc, dict) else []
                if isinstance(raw_list, list):
                    for item in raw_list:
                        if not isinstance(item, dict) or item.get("deleted_at"):
                            continue
                        ann_id = str(item.get("id") or "")
                        if not ann_id or ann_id in seen_ids:
                            continue
                        quote = str(item.get("text") or "").strip()
                        comment = str(item.get("comment") or "").strip()
                        if not quote and not comment:
                            continue
                        pos = item.get("position")
                        page = (
                            int(pos["pageIndex"]) + 1
                            if isinstance(pos, dict) and isinstance(pos.get("pageIndex"), int)
                            else None
                        )
                        seen_ids.add(ann_id)
                        annotations.append(
                            {
                                "id": ann_id,
                                "page": page,
                                "block_id": None,
                                "quote": quote[:400],
                                "comment": comment[:400],
                                "color": str(item.get("color") or ""),
                                "mark_type": str(item.get("type") or "highlight"),
                            }
                        )
                        if len(annotations) >= limit:
                            break
            except (OSError, ValueError):
                pass

    return annotations


def _window_corpus_units(corpus: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split oversized native PDF pages into overlapping windows while preserving exact page & block_id."""
    units: list[dict[str, Any]] = []
    for sec in corpus:
        text = str(sec.get("text") or "").strip()
        if not text:
            continue
        if len(text) <= 850:
            units.append(sec)
            continue
        step = 650
        window = 800
        part_idx = 0
        for start in range(0, len(text), step):
            chunk = text[start : start + window].strip()
            if not chunk:
                continue
            part_idx += 1
            units.append(
                {
                    "id": str(sec.get("id") or "sec"),
                    "window_key": f"{sec.get('id')}#{part_idx}",
                    "type": str(sec.get("type") or "block"),
                    "page": sec.get("page"),
                    "text": chunk,
                }
            )
            if start + window >= len(text):
                break
    return units


def _score_bucket(
    units: list[dict[str, Any]],
    signals: tuple[str, ...],
    focus_terms: list[str],
    *,
    limit: int = 6,
    prefer_tables: bool = False,
) -> list[dict[str, Any]]:
    scored: list[tuple[int, int, list[str], dict[str, Any]]] = []
    full_focus = focus_terms[0] if focus_terms else ""
    for idx, unit in enumerate(units):
        text = unit["text"]
        lowered = text.lower()
        matched = [sig for sig in signals if sig in lowered]
        score = sum(5 if len(sig) >= 5 else 3 for sig in matched)
        if prefer_tables and "table" in str(unit.get("type") or "").lower():
            score += 8
            if "table" not in matched:
                matched.append("table_block")
        if score > 0 and focus_terms:
            score += score_text(text, full_focus, focus_terms)
        if score > 0:
            scored.append((score, idx, matched[:6], unit))

    scored.sort(key=lambda item: (-item[0], item[1]))
    results: list[dict[str, Any]] = []
    seen_excerpts: set[tuple[int | None, str]] = set()
    for sc, _idx, matched, unit in scored:
        raw_text = unit["text"]
        terms_for_snip = [*focus_terms[1:4], *matched[:4]] if focus_terms else matched[:5]
        excerpt = (
            snippet_for_terms(raw_text, terms_for_snip, max_len=520)
            if len(raw_text) > 520 and terms_for_snip
            else raw_text[:520]
        )
        dedupe_key = (unit.get("page"), excerpt[:140])
        if dedupe_key in seen_excerpts:
            continue
        seen_excerpts.add(dedupe_key)
        results.append(
            {
                "block_id": unit["id"],
                "page": unit.get("page"),
                "type": unit["type"],
                "score": sc,
                "matched_signals": matched,
                "excerpt": excerpt,
            }
        )
        if len(results) >= limit:
            break
    return results


def _extract_material_number(text: str) -> tuple[str | None, str | None]:
    """Extract (kind_hint, number_token) such as ('figure', '2') or ('table', '1') from a label/title."""
    lowered = text.lower()
    kind_hint: str | None = None
    if any(tok in lowered for tok in ("figure", "fig.", "fig ", "图")):
        kind_hint = "figure"
    elif any(tok in lowered for tok in ("table", "tab.", "tab ", "表")):
        kind_hint = "table"
    elif any(tok in lowered for tok in ("equation", "eq.", "eq ", "式", "公式")):
        kind_hint = "equation"
    m = _MATERIAL_NUM_RE.search(text)
    return kind_hint, (m.group(1).lower() if m else None)


def _match_visual_material_for_node(
    node: ProposedCanvasNode,
    effective_kind: CanvasMaterialKind,
    visual_materials: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Match a proposed material node against verified local visual materials with real crop URLs."""
    candidates = [m for m in visual_materials if m.get("crop_url")]
    if not candidates:
        return None

    _hint, target_num = _extract_material_number(f"{node.title} {node.quote}")
    node_id_lower = node.id.strip().lower()

    # 1. Exact material_id match (if on same page when node.page is specified).
    for mat in candidates:
        if str(mat.get("material_id") or "").lower() == node_id_lower:
            if node.page is None or mat.get("page") == node.page:
                return mat

    # 2. Match by explicit figure/table/equation number on the matching page (or globally if node.page omitted).
    if target_num:
        for mat in candidates:
            if mat.get("kind") != effective_kind:
                continue
            if node.page is not None and mat.get("page") != node.page:
                continue
            _, mat_num = _extract_material_number(f"{mat.get('label', '')} {mat.get('title', '')}")
            if mat_num == target_num:
                return mat

    # 3. Same page + same kind fallback when a real cropped material exists on that exact page.
    if node.page is not None:
        same_page_kind = [
            m for m in candidates if m.get("page") == node.page and m.get("kind") == effective_kind
        ]
        if len(same_page_kind) == 1:
            return same_page_kind[0]
        if same_page_kind:
            title_terms = tokenize_query(f"{node.title} {node.quote}")
            full_q = title_terms[0] if title_terms else ""
            best = max(
                same_page_kind,
                key=lambda m: score_text(
                    f"{m.get('label', '')} {m.get('title', '')}", full_q, title_terms
                ),
            )
            return best

    return None


def _is_caveat_note(node: ProposedCanvasNode, edges: list[ProposedCanvasEdge]) -> bool:
    if node.color in {"amber", "rose"}:
        return True
    combined = f"{node.title} {node.markdown}".lower()
    if any(cue in combined for cue in _CAVEAT_NODE_CUES):
        return True
    for edge in edges:
        if edge.from_id == node.id and edge.kind in {"limits", "questions"}:
            return True
        if edge.to_id == node.id and edge.kind == "questions":
            return True
    return False


def _register_pi_mentor_tools(agent: Agent[AgentTurnDeps, str]) -> None:
    @agent.tool
    def audit_paper_rigor(
        ctx: RunContext[AgentTurnDeps],
        paper_id: str,
        focus_question: str = "",
    ) -> dict[str, Any]:
        """Extract a complete single-shot PI peer-review evidence dossier (setup/tasks, baselines/ablations, visual materials, limitations/threats, and reader annotations) for a local paper."""
        try:
            paper = ctx.deps.get_paper(paper_id)
        except (HTTPException, KeyError) as exc:
            ctx.deps.record_trace(
                tool_name="audit_paper_rigor",
                label="PI 导师级实验严谨性核查",
                status="error",
                summary=f"未找到文献 {paper_id}",
            )
            return {"error": f"文献不存在: {paper_id}", "detail": str(exc)}

        data_root = ctx.deps.data_root()
        corpus, text_source, total_pages = _load_paper_sections_corpus(data_root, paper)
        if total_pages is None:
            resolved_pages = _resolve_pdf_page_count(data_root, paper)
            total_pages = resolved_pages or None

        with closing(ctx.deps.connect()) as db:
            _papers, _org, _col_by_id, paper_col_names, _paper_col_ids = _load_library_state(db)
            col_names = paper_col_names.get(paper_id, [])
            reader_annotations = _load_reader_annotations(db, data_root, paper, limit=20)
            visual_materials = _extract_visual_materials(db, data_root, paper, corpus=corpus)

        units = _window_corpus_units(corpus)
        focus_terms = tokenize_query(focus_question)

        setup_and_tasks = _score_bucket(units, _SETUP_SIGNALS, focus_terms, limit=6)
        baselines_and_ablations = _score_bucket(
            units, _ABLATION_SIGNALS, focus_terms, limit=6, prefer_tables=True
        )
        limitations_and_threats = _score_bucket(units, _LIMITATION_SIGNALS, focus_terms, limit=6)

        focus_matches: list[dict[str, Any]] = []
        if focus_terms:
            full_focus = focus_terms[0]
            scored_focus = [
                (score_text(u["text"], full_focus, focus_terms), idx, u)
                for idx, u in enumerate(units)
            ]
            scored_focus = [item for item in scored_focus if item[0] > 0]
            scored_focus.sort(key=lambda row: (-row[0], row[1]))
            for sc, _idx, u in scored_focus[:5]:
                focus_matches.append(
                    {
                        "block_id": u["id"],
                        "page": u.get("page"),
                        "type": u["type"],
                        "score": sc,
                        "excerpt": snippet_for_terms(u["text"], focus_terms, max_len=520),
                    }
                )

        # Fallback lead excerpts if a short note/abstract lacks standard experimental keywords.
        lead_excerpts = [
            {
                "block_id": u["id"],
                "page": u.get("page"),
                "type": u["type"],
                "excerpt": u["text"][:450],
            }
            for u in units[:3]
        ]

        full_lower = "\n".join(u["text"].lower() for u in units)
        rigor_signals = {
            "text_source": text_source,
            "total_pages": total_pages,
            "total_sections_scanned": len(corpus),
            "has_setup_evidence": bool(setup_and_tasks),
            "has_ablation_or_baseline_evidence": bool(baselines_and_ablations),
            "has_explicit_limitations": bool(limitations_and_threats),
            "mentions_seed_or_variance": any(
                kw in full_lower
                for kw in (
                    "seed",
                    "std",
                    "standard deviation",
                    "confidence interval",
                    "error bar",
                    "方差",
                    "随机种子",
                    "标准差",
                )
            ),
            "mentions_split_or_leakage_control": any(
                kw in full_lower
                for kw in (
                    "held-out",
                    "hold-out",
                    "leakage",
                    "contamination",
                    "disjoint",
                    "test split",
                    "防泄漏",
                    "划分",
                )
            ),
            "detected_figures": sum(1 for m in visual_materials if m["kind"] == "figure"),
            "detected_tables": sum(1 for m in visual_materials if m["kind"] == "table"),
            "detected_equations": sum(1 for m in visual_materials if m["kind"] == "equation"),
            "reader_annotation_count": len(reader_annotations),
        }

        primary_anchor = (
            (setup_and_tasks[0] if setup_and_tasks else None)
            or (baselines_and_ablations[0] if baselines_and_ablations else None)
            or (limitations_and_threats[0] if limitations_and_threats else None)
            or (focus_matches[0] if focus_matches else None)
            or (lead_excerpts[0] if lead_excerpts else None)
        )
        cite_snippet = (
            str(primary_anchor["excerpt"])[:200]
            if primary_anchor
            else (str(paper.get("abstract") or "")[:200] or None)
        )
        cite_page = (
            primary_anchor.get("page")
            if primary_anchor and isinstance(primary_anchor.get("page"), int)
            else (1 if cite_snippet and not is_web_paper(paper) else None)
        )
        cite_block = (
            str(primary_anchor["block_id"])
            if primary_anchor and isinstance(primary_anchor.get("block_id"), str)
            else None
        )
        card = _to_cited_card(
            ctx.deps.public,
            paper,
            col_names,
            snippet=cite_snippet,
            page=cite_page,
            block_id=cite_block,
        )
        ctx.deps.cite_paper(card)

        ctx.deps.record_trace(
            tool_name="audit_paper_rigor",
            label="PI 导师级实验严谨性核查",
            summary=(
                f"已完成《{card.title}》全篇审稿取证（设置 {len(setup_and_tasks)} 处 / "
                f"基线消融 {len(baselines_and_ablations)} 处 / 局限 {len(limitations_and_threats)} 处 / "
                f"图表公式 {len(visual_materials)} 项，来源：{text_source}）"
            ),
            detail={
                "paper_id": paper_id,
                "focus_question": focus_question,
                "text_source": text_source,
                "setup_count": len(setup_and_tasks),
                "ablation_count": len(baselines_and_ablations),
                "limitation_count": len(limitations_and_threats),
                "visual_material_count": len(visual_materials),
            },
        )

        pub = ctx.deps.public(paper)
        return {
            "paper": {
                "id": paper_id,
                "title": card.title,
                "authors": pub.get("authors") or [],
                "year": pub.get("year"),
                "venue": pub.get("venue"),
                "citation_key": _safe_citation_key(paper),
                "abstract": str(paper.get("abstract") or ""),
            },
            "focus_question": focus_question,
            "rigor_signals": rigor_signals,
            "focus_matches": focus_matches,
            "setup_and_tasks": setup_and_tasks,
            "baselines_and_ablations": baselines_and_ablations,
            "visual_materials": visual_materials,
            "limitations_and_threats": limitations_and_threats,
            "reader_annotations": reader_annotations,
            "lead_excerpts": lead_excerpts
            if not (setup_and_tasks or baselines_and_ablations)
            else [],
            "pi_review_rubric": PI_REVIEW_RUBRIC,
        }

    @agent.tool
    def compare_papers_methodology(
        ctx: RunContext[AgentTurnDeps],
        paper_ids: list[str],
        focus_dimension: str = "",
    ) -> dict[str, Any]:
        """Compare 2 to 6 local papers across experimental setup, methodology, quantitative tables, and limitations to synthesize methodological lineage and research gaps."""
        unique_ids = list(dict.fromkeys(pid.strip() for pid in paper_ids if pid and pid.strip()))
        if len(unique_ids) < 2 or len(unique_ids) > 6:
            msg = "多文献方法对比需要传入 2 至 6 个有效的本地 paper_id"
            ctx.deps.record_trace(
                tool_name="compare_papers_methodology",
                label="多文献方法演进与审稿对比",
                status="error",
                summary=msg,
            )
            return {"error": msg}

        loaded_papers: list[dict[str, Any]] = []
        for pid in unique_ids:
            try:
                loaded_papers.append(ctx.deps.get_paper(pid))
            except (HTTPException, KeyError) as exc:
                msg = f"文献不存在: {pid}"
                ctx.deps.record_trace(
                    tool_name="compare_papers_methodology",
                    label="多文献方法演进与审稿对比",
                    status="error",
                    summary=msg,
                )
                return {"error": msg, "detail": str(exc)}

        loaded_papers.sort(
            key=lambda p: (
                str(p.get("year") or "9999"),
                str(p.get("title") or p.get("filename") or "").casefold(),
                str(p["id"]),
            )
        )

        data_root = ctx.deps.data_root()
        focus_terms = tokenize_query(focus_dimension)
        comparison_slices: list[dict[str, Any]] = []

        with closing(ctx.deps.connect()) as db:
            _papers, _org, _col_by_id, paper_col_names, _paper_col_ids = _load_library_state(db)
            has_overviews = table_exists(db, "material_overviews")

            for paper in loaded_papers:
                pid = str(paper["id"])
                corpus, text_source, total_pages = _load_paper_sections_corpus(data_root, paper)
                if total_pages is None:
                    total_pages = _resolve_pdf_page_count(data_root, paper) or None
                units = _window_corpus_units(corpus)
                visuals = _extract_visual_materials(db, data_root, paper, corpus=corpus)
                annotations = _load_reader_annotations(db, data_root, paper, limit=6)

                saved_framework: dict[str, str] = {}
                if has_overviews:
                    ov_row = db.execute(
                        "SELECT guide_json, example FROM material_overviews WHERE material_id = ?",
                        (pid,),
                    ).fetchone()
                    if ov_row is not None and int(ov_row["example"] or 0) == 0:
                        try:
                            g_obj = json.loads(ov_row["guide_json"])
                            if isinstance(g_obj, dict) and isinstance(g_obj.get("framework"), dict):
                                saved_framework = {
                                    k: str(g_obj["framework"].get(k) or "")
                                    for k in ("problem", "gap", "approach", "contribution")
                                }
                        except ValueError:
                            pass

                method_slices = _score_bucket(units, _METHOD_SIGNALS, focus_terms, limit=3)
                setup_slices = _score_bucket(units, _SETUP_SIGNALS, focus_terms, limit=3)
                quant_slices = _score_bucket(
                    units, _ABLATION_SIGNALS, focus_terms, limit=3, prefer_tables=True
                )
                limit_slices = _score_bucket(units, _LIMITATION_SIGNALS, focus_terms, limit=2)
                tables = [m for m in visuals if m["kind"] == "table"][:8]

                best_hit = (
                    (quant_slices[0] if quant_slices else None)
                    or (setup_slices[0] if setup_slices else None)
                    or (method_slices[0] if method_slices else None)
                    or (units[0] if units else None)
                )
                snip = (
                    str(best_hit.get("excerpt") or best_hit.get("text") or "")[:200]
                    if best_hit
                    else (str(paper.get("abstract") or "")[:200] or None)
                )
                cite_page = (
                    best_hit.get("page")
                    if best_hit and isinstance(best_hit.get("page"), int)
                    else None
                )
                cite_block = (
                    str(best_hit.get("block_id") or best_hit.get("id") or "") if best_hit else None
                ) or None

                card = _to_cited_card(
                    ctx.deps.public,
                    paper,
                    paper_col_names.get(pid, []),
                    snippet=snip,
                    page=cite_page,
                    block_id=cite_block,
                )
                ctx.deps.cite_paper(card)

                comparison_slices.append(
                    {
                        "paper_id": pid,
                        "title": card.title,
                        "authors": paper.get("authors") or [],
                        "year": paper.get("year"),
                        "venue": paper.get("venue"),
                        "citation_key": _safe_citation_key(paper),
                        "text_source": text_source,
                        "total_pages": total_pages,
                        "abstract": str(paper.get("abstract") or "")[:600],
                        "saved_framework": saved_framework,
                        "methodology": method_slices,
                        "setup_and_protocols": setup_slices,
                        "quantitative_comparisons": quant_slices,
                        "detected_tables": tables,
                        "limitations": limit_slices,
                        "reader_annotations": annotations,
                    }
                )

        ctx.deps.record_trace(
            tool_name="compare_papers_methodology",
            label="多文献方法演进与审稿对比",
            summary=f"已提取 {len(comparison_slices)} 篇文献的方法机制、实验口径与定量表格切片",
            detail={
                "paper_ids": [item["paper_id"] for item in comparison_slices],
                "focus_dimension": focus_dimension,
            },
        )

        return {
            "paper_count": len(comparison_slices),
            "focus_dimension": focus_dimension,
            "chronological_papers": comparison_slices,
            "research_gap_synthesis_prompts": {
                "recommended_table_columns": [
                    "文献 [citation_key]",
                    "核心机制与表示假设",
                    "评测基准与对照口径 [p.X]",
                    "关键定量收益 / 消融锚点",
                    "失效边界与未受控盲区",
                ],
                "gap_questions": [
                    "各篇文献的评测任务与指标口径是否真正可比（是否存在数据集规模、交互轮次或算力预算错位）？",
                    "后继方法解决了前序工作的哪一个具体瓶颈，又引入了什么新的前提假设或额外开销？",
                    "综合所有文献的 limitations 与缺失对照，当前最有价值的下一步 Research Gap 是什么？",
                ],
                "zero_fabrication_rule": (
                    "仅引用 chronological_papers 中实际提取到的原文片段、页码与表格；"
                    "若某篇文献未报告某项指标或为未解析摘要，请在表格中明确标注「原文未报告 / 待核查正文」。"
                ),
            },
        }

    @agent.tool
    def propose_build_object_canvas(
        ctx: RunContext[AgentTurnDeps],
        paper_id: str,
        proposal_title: str,
        nodes: list[ProposedCanvasNode],
        edges: list[ProposedCanvasEdge],
        mode: Literal["merge", "replace"] = "merge",
    ) -> dict[str, Any]:
        """Propose generating or merging a source-anchored Object-Canvas whiteboard graph (notes, cropped figures/tables/equations, and typed edges) for explicit user confirmation."""
        try:
            try:
                paper = ctx.deps.get_paper(paper_id)
            except (HTTPException, KeyError) as exc:
                raise ValueError(f"文献不存在: {paper_id}") from exc

            if not nodes or len(nodes) > 80:
                raise ValueError("单次白板提案需包含 1 至 80 个节点")
            if len(edges) > 160:
                raise ValueError("单次白板提案连线数量不能超过 160 条")

            data_root = ctx.deps.data_root()
            web_paper = is_web_paper(paper)
            known_page_count = _resolve_pdf_page_count(data_root, paper)

            with closing(ctx.deps.connect()) as db:
                _papers, _org, _col_by_id, paper_col_names, _paper_col_ids = _load_library_state(db)
                col_names = paper_col_names.get(paper_id, [])
                visual_materials = _extract_visual_materials(db, data_root, paper)

                existing_canvas_ids: set[str] = set()
                existing_col_max_y: dict[int, float] = {}
                if mode == "merge" and table_exists(db, "material_overviews"):
                    ov_row = db.execute(
                        "SELECT guide_json, source_sha256 FROM material_overviews WHERE material_id = ?",
                        (paper_id,),
                    ).fetchone()
                    if ov_row is not None and ov_row["source_sha256"] == paper.get("sha256"):
                        try:
                            existing_guide = json.loads(ov_row["guide_json"])
                            existing_canvas = (
                                existing_guide.get("objectCanvas")
                                if isinstance(existing_guide, dict)
                                else None
                            )
                            if isinstance(existing_canvas, dict):
                                for ex_node in existing_canvas.get("nodes") or []:
                                    if not isinstance(ex_node, dict):
                                        continue
                                    if isinstance(ex_node.get("id"), str):
                                        existing_canvas_ids.add(ex_node["id"])
                                    ex_x = ex_node.get("x")
                                    ex_y = ex_node.get("y")
                                    if isinstance(ex_x, (int, float)) and isinstance(
                                        ex_y, (int, float)
                                    ):
                                        col_band = 0 if ex_x < 220 else (1 if ex_x < 560 else 2)
                                        existing_col_max_y[col_band] = max(
                                            existing_col_max_y.get(col_band, 0.0),
                                            float(ex_y) + 220.0,
                                        )
                        except ValueError:
                            pass

            seen_node_ids: set[str] = set()
            id_map: dict[str, str] = {}
            for raw_node in nodes:
                clean_id = _sanitize_id(raw_node.id, f"node_{len(seen_node_ids) + 1}")
                if clean_id in seen_node_ids:
                    raise ValueError(f"白板节点 ID 重复: {raw_node.id}")
                seen_node_ids.add(clean_id)
                id_map[raw_node.id] = clean_id

            valid_endpoint_ids = seen_node_ids | existing_canvas_ids

            # Column cursors: col 0 (x=40) materials, col 1 (x=380) core notes/groups, col 2 (x=720) caveats/questions.
            col_x = {0: 40.0, 1: 380.0, 2: 720.0}
            col_next_y = {col: max(60.0, existing_col_max_y.get(col, 60.0)) for col in (0, 1, 2)}

            built_nodes: list[dict[str, Any]] = []
            enriched_crop_count = 0
            lead_cite_page: int | None = None
            lead_cite_quote: str | None = None

            for raw_node in nodes:
                clean_id = id_map[raw_node.id]
                clean_title = " ".join(raw_node.title.strip().split())
                if not clean_title:
                    raise ValueError(f"节点 {clean_id} 标题不能为空")

                node_page = raw_node.page
                if node_page is not None:
                    if node_page < 1:
                        raise ValueError(
                            f"节点「{clean_title}」页码无效 (p.{node_page})，页码必须 >= 1"
                        )
                    if web_paper:
                        node_page = 1
                    elif known_page_count >= 1 and node_page > known_page_count:
                        raise ValueError(
                            f"节点「{clean_title}」页码 p.{node_page} 超出文献总页数 (1..{known_page_count})，禁止编造越界页码"
                        )

                eff_material_kind: CanvasMaterialKind | None = raw_node.material_kind
                image_src: str | None = None
                if raw_node.kind == "material":
                    if eff_material_kind is None:
                        inferred_kind, _ = _extract_material_number(
                            f"{clean_title} {raw_node.quote}"
                        )
                        resolved_mat_kind = _coerce_material_kind(inferred_kind)
                    else:
                        resolved_mat_kind = eff_material_kind
                    eff_material_kind = resolved_mat_kind
                    matched_mat = _match_visual_material_for_node(
                        raw_node, resolved_mat_kind, visual_materials
                    )
                    if matched_mat is not None:
                        image_src = str(matched_mat["crop_url"])
                        enriched_crop_count += 1
                        if node_page is None and isinstance(matched_mat.get("page"), int):
                            mat_page = int(matched_mat["page"])
                            if known_page_count < 1 or 1 <= mat_page <= known_page_count:
                                node_page = mat_page

                if raw_node.kind == "material":
                    col_idx = 0
                elif raw_node.kind == "note" and _is_caveat_note(raw_node, edges):
                    col_idx = 2
                else:
                    col_idx = 1

                if raw_node.x is not None and math.isfinite(float(raw_node.x)):
                    pos_x = round(max(-2000.0, min(6000.0, float(raw_node.x))), 1)
                else:
                    pos_x = col_x[col_idx]

                if raw_node.y is not None and math.isfinite(float(raw_node.y)):
                    pos_y = round(max(-2000.0, min(8000.0, float(raw_node.y))), 1)
                else:
                    pos_y = round(col_next_y[col_idx], 1)
                    md_lines = max(1, len(raw_node.markdown.strip().splitlines()))
                    est_height = 240.0 if image_src else (170.0 + min(5, md_lines) * 22.0)
                    col_next_y[col_idx] += est_height

                clean_quote = " ".join(raw_node.quote.strip().split())[:600]
                node_dict: dict[str, Any] = {
                    "id": clean_id,
                    "kind": raw_node.kind,
                    "x": pos_x,
                    "y": pos_y,
                    "title": clean_title,
                    "markdown": raw_node.markdown.strip(),
                    "color": raw_node.color,
                }
                if eff_material_kind is not None:
                    node_dict["materialKind"] = eff_material_kind
                if image_src is not None:
                    node_dict["imageSrc"] = image_src
                if node_page is not None:
                    src_kind = (
                        eff_material_kind
                        if raw_node.kind == "material" and eff_material_kind is not None
                        else "text"
                    )
                    node_dict["source"] = {
                        "page": node_page,
                        "quote": clean_quote or clean_title,
                        "kind": src_kind,
                    }
                    if lead_cite_page is None:
                        lead_cite_page = node_page
                        lead_cite_quote = clean_quote or clean_title

                built_nodes.append(node_dict)

            built_edges: list[dict[str, Any]] = []
            seen_edge_keys: set[tuple[str, str, str]] = set()
            for idx, raw_edge in enumerate(edges, start=1):
                from_id = id_map.get(raw_edge.from_id) or (
                    raw_edge.from_id if raw_edge.from_id in valid_endpoint_ids else None
                )
                to_id = id_map.get(raw_edge.to_id) or (
                    raw_edge.to_id if raw_edge.to_id in valid_endpoint_ids else None
                )
                if from_id is None or to_id is None:
                    raise ValueError(f"连线端点不存在: {raw_edge.from_id} -> {raw_edge.to_id}")
                if from_id == to_id:
                    raise ValueError(f"不支持指向节点自身的自环连线: {from_id}")
                edge_key = (from_id, to_id, raw_edge.kind)
                if edge_key in seen_edge_keys:
                    continue
                seen_edge_keys.add(edge_key)
                built_edges.append(
                    {
                        "id": _sanitize_id(f"edge_{idx}_{from_id}_{to_id}", f"edge_{idx}"),
                        "fromNode": from_id,
                        "toNode": to_id,
                        "kind": raw_edge.kind,
                        "label": " ".join(raw_edge.label.strip().split())[:200],
                    }
                )
        except ValueError as exc:
            return _proposal_error(
                ctx, "propose_build_object_canvas", "生成无限白板关系图提案", exc
            )

        paper_title = str(paper.get("title") or paper.get("filename") or paper_id)
        clean_prop_title = (
            " ".join(proposal_title.strip().split())[:160] or f"构建《{paper_title}》精读白板关系图"
        )
        mode_label = "增量合并至" if mode == "merge" else "覆盖重建"
        crop_note = (
            f"（已自动挂载 {enriched_crop_count} 张原稿图表裁切图）" if enriched_crop_count else ""
        )
        summary = (
            f"将 {len(built_nodes)} 个卡片节点与 {len(built_edges)} 条论证连线"
            f"{mode_label}《{paper_title}》无限白板{crop_note}"
        )

        card = _to_cited_card(
            ctx.deps.public,
            paper,
            col_names,
            snippet=(lead_cite_quote or clean_prop_title)[:200],
            page=lead_cite_page,
        )
        ctx.deps.cite_paper(card)

        proposal = ctx.deps.create_proposal(
            action_type="build_object_canvas",
            title=clean_prop_title,
            summary=summary,
            payload={
                "paper_id": paper_id,
                "paper_title": paper_title,
                "mode": mode,
                "nodes": built_nodes,
                "edges": built_edges,
                "enriched_crop_count": enriched_crop_count,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_build_object_canvas",
            label="生成无限白板关系图提案",
            summary=summary,
            detail={
                "proposal_id": proposal.proposal_id,
                "paper_id": paper_id,
                "mode": mode,
                "node_count": len(built_nodes),
                "edge_count": len(built_edges),
                "enriched_crop_count": enriched_crop_count,
            },
        )
        return proposal.model_dump()


def _merge_canvas_state(
    existing_canvas: Any,
    incoming_nodes: list[dict[str, Any]],
    incoming_edges: list[dict[str, Any]],
    *,
    mode: Literal["merge", "replace"],
) -> dict[str, Any]:
    if mode == "replace" or not isinstance(existing_canvas, dict):
        valid_ids = {str(n["id"]) for n in incoming_nodes if isinstance(n.get("id"), str)}
        clean_edges = [
            e
            for e in incoming_edges
            if e.get("fromNode") in valid_ids
            and e.get("toNode") in valid_ids
            and e.get("fromNode") != e.get("toNode")
        ]
        return {
            "version": 1,
            "nodes": incoming_nodes,
            "edges": clean_edges,
        }

    merged_nodes_by_id: dict[str, dict[str, Any]] = {}
    ordered_ids: list[str] = []
    for raw_n in existing_canvas.get("nodes") or []:
        if not isinstance(raw_n, dict) or not isinstance(raw_n.get("id"), str):
            continue
        nid = raw_n["id"]
        if nid not in merged_nodes_by_id:
            ordered_ids.append(nid)
        merged_nodes_by_id[nid] = dict(raw_n)

    for inc_n in incoming_nodes:
        nid = str(inc_n["id"])
        if nid not in merged_nodes_by_id:
            ordered_ids.append(nid)
        merged_nodes_by_id[nid] = dict(inc_n)

    final_nodes = [merged_nodes_by_id[nid] for nid in ordered_ids]
    valid_ids = set(ordered_ids)

    final_edges: list[dict[str, Any]] = []
    seen_triples: set[tuple[str, str, str]] = set()
    used_edge_ids: set[str] = set()

    for raw_e in [*(existing_canvas.get("edges") or []), *incoming_edges]:
        if not isinstance(raw_e, dict):
            continue
        from_node = str(raw_e.get("fromNode") or "")
        to_node = str(raw_e.get("toNode") or "")
        kind = str(raw_e.get("kind") or "supports")
        if (
            not from_node
            or not to_node
            or from_node == to_node
            or from_node not in valid_ids
            or to_node not in valid_ids
        ):
            continue
        triple = (from_node, to_node, kind)
        if triple in seen_triples:
            continue
        seen_triples.add(triple)
        raw_eid = str(raw_e.get("id") or f"edge_{len(final_edges) + 1}_{from_node}_{to_node}")
        eid = raw_eid
        suffix = 2
        while eid in used_edge_ids:
            eid = f"{raw_eid}_{suffix}"
            suffix += 1
        used_edge_ids.add(eid)
        final_edges.append(
            {
                "id": eid,
                "fromNode": from_node,
                "toNode": to_node,
                "kind": kind,
                "label": str(raw_e.get("label") or ""),
            }
        )

    merged_result: dict[str, Any] = {
        "version": 1,
        "nodes": final_nodes,
        "edges": final_edges,
    }
    if isinstance(existing_canvas.get("viewport"), dict):
        merged_result["viewport"] = dict(existing_canvas["viewport"])
    return merged_result


def execute_pi_mentor_proposal(
    deps: AgentTurnDeps,
    proposal: ActionProposal,
) -> ProposalExecutionResult:
    """Execute a confirmed pi_mentor ActionProposal (`build_object_canvas`)."""
    if proposal.action_type != "build_object_canvas":
        raise ValueError(f"不支持的 PI 导师操作建议类型: {proposal.action_type}")

    payload = proposal.payload
    paper_id = str(payload.get("paper_id") or "").strip()
    if not paper_id:
        raise ValueError("白板操作建议缺少有效的 paper_id")

    raw_mode = str(payload.get("mode") or "merge")
    mode: Literal["merge", "replace"] = "replace" if raw_mode == "replace" else "merge"
    incoming_nodes = [dict(n) for n in (payload.get("nodes") or []) if isinstance(n, dict)]
    incoming_edges = [dict(e) for e in (payload.get("edges") or []) if isinstance(e, dict)]

    paper: dict[str, Any] | None = None
    try:
        candidate = deps.get_paper(paper_id)
        if isinstance(candidate, dict) and candidate.get("id") == paper_id:
            paper = candidate
    except (HTTPException, KeyError):
        paper = None

    data_root = deps.data_root()
    now = time.time()

    with closing(deps.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        WorkbenchStore.initialize(db)

        if paper is None:
            if table_exists(db, "papers"):
                prow = db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()
                if prow is not None:
                    paper = json.loads(prow["payload"])
            if paper is None:
                raise HTTPException(404, f"文献不存在: {paper_id}")

        digest = str(paper.get("sha256") or "")
        if not digest:
            raise ValueError(f"文献 {paper_id} 缺少原文 SHA-256 校验摘要，无法写入阅读指南")

        max_page = max(1, _resolve_pdf_page_count(data_root, paper))
        for node in incoming_nodes:
            src = node.get("source")
            if isinstance(src, dict) and isinstance(src.get("page"), int):
                clamped_page = max(1, min(int(src["page"]), max_page))
                node["source"] = {**src, "page": clamped_page}

        existing = db.execute(
            "SELECT source_sha256, version, guide_json FROM material_overviews WHERE material_id = ?",
            (paper_id,),
        ).fetchone()

        current_version = int(existing["version"]) if existing is not None else 0
        guide: dict[str, Any] | None = None
        if existing is not None and existing["source_sha256"] == digest:
            try:
                loaded = json.loads(existing["guide_json"])
                if isinstance(loaded, dict) and loaded.get("version") == 1:
                    guide = loaded
                    guide["example"] = False
            except ValueError:
                guide = None

        if guide is None:
            guide = {
                "version": 1,
                "sourceSha256": digest,
                "example": False,
                "framework": {
                    "problem": "",
                    "gap": "",
                    "approach": "",
                    "contribution": "",
                },
                "recall": "",
                "claims": [],
            }

        canvas_state = _merge_canvas_state(
            guide.get("objectCanvas"),
            incoming_nodes,
            incoming_edges,
            mode=mode,
        )
        guide["objectCanvas"] = canvas_state
        next_version = current_version + 1

        WorkbenchStore.save_validated_guide_in_tx(
            db,
            paper=paper,
            guide=guide,
            version=next_version,
            updated_at=now,
            page_count=max_page,
        )

    updated_proposal = proposal.model_copy(
        update={
            "status": "executed",
            "result": {
                "paper_id": paper_id,
                "mode": mode,
                "guide_version": next_version,
                "node_count": len(canvas_state["nodes"]),
                "edge_count": len(canvas_state["edges"]),
            },
        }
    )
    return ProposalExecutionResult(proposal=updated_proposal, papers_changed=False)


PI_MENTOR_PACK = AgentSkillPack(
    pack_id="pi_mentor",
    title="PI 导师精读与审稿",
    description="实验严谨性审稿质询、多文献方法演进对比，以及一键提炼「笔记×图表素材」生成无限白板关系图提案",
    tool_names=(
        "audit_paper_rigor",
        "compare_papers_methodology",
        "propose_build_object_canvas",
    ),
    action_types=("build_object_canvas",),
    register_tools=_register_pi_mentor_tools,
    execute_proposal=execute_pi_mentor_proposal,
)
