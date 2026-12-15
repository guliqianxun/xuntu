"""Pydantic AI powered VLM parser emitting canonical metrail-source@1 + chunks.jsonl."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field
from pydantic_ai import Agent, BinaryContent, ModelSettings, NativeOutput
from pydantic_ai.models import Model

from xuntu.core.ai_provider import (
    AIProviderError,
    AIProviderKind,
    ai_api_key_configured,
    build_pydantic_ai_model,
    check_ai_connection,
    describe_transient_error,
    is_rate_limit_or_overload_error,
    is_transient_ai_error,
    resolve_ai_api_key,
    resolve_role_model_config,
    run_agent_with_stream_retry,
)
from xuntu.parsing.pdf_figure_extractor import extract_pdf_page_anchors
from xuntu.parsing.source_builder import (
    PageBlock,
    PageFigure,
    PageTable,
    ParsedPage,
    bbox_from_norm1000,
    build_canonical_artifacts,
    render_pdf_page_png,
    sanitize_bbox,
)
from xuntu.parsing.vlm_bbox_loop import (
    RectTuple,
    assess_material_bbox_quality,
    refine_material_bbox_loop,
    repair_transposed_parsed_page,
    snap_bbox_to_pdf_anchors,
)

logger = logging.getLogger(__name__)

DEFAULT_VLM_CHUNK_SIZE = 4

VLM_SYSTEM_PROMPT = (
    "You are an accurate academic PDF page parser producing structured layout observations.\n"
    "Transcribe all readable content from the page image in natural reading order without inventing text.\n"
    "Rules:\n"
    "- Put prose, headings, equations (LaTeX), list items, footnotes, and captions in `blocks`, where each item is "
    '`{"kind": "heading"|"paragraph"|"list_item"|"equation"|"caption"|"footnote"|"code", "text": "...", "bbox_1000": [x0,y0,x1,y1]|null}`.\n'
    '- Put structured tables in `tables` as `{"caption": "..."|null, "rows": [["cell", ...]], "bbox_1000": [x0,y0,x1,y1]|null}`.\n'
    '- Put figures/charts in `figures` as `{"caption": "..."|null, "bbox_1000": [x0,y0,x1,y1]|null}`.\n'
    "- Optional `bbox_1000` MUST be `[x0, y0, x1, y1]` = `[left, top, right, bottom]` (X-first, NOT `[ymin, xmin, ymax, xmax]`) on a 0..1000 top-left normalized page grid; omit or use null if unsure.\n"
    "- On dense bibliography/reference pages, group consecutive reference entries into a few compact `paragraph` blocks (omit `bbox_1000` if dense) instead of dozens of tiny objects so the JSON never truncates.\n"
    "- Properly escape backslashes in LaTeX strings inside JSON (e.g. `\\\\frac`, `\\\\alpha`).\n"
    "- Return ONLY one compact, valid JSON object with keys `blocks`, `tables`, `figures` and no extra prose."
)


class VlmBlock(BaseModel):
    kind: str = "paragraph"
    text: str
    bbox_1000: list[float] | None = None


class VlmTable(BaseModel):
    caption: str | None = None
    rows: list[list[str | None]] = Field(default_factory=list)
    bbox_1000: list[float] | None = None


class VlmFigure(BaseModel):
    caption: str | None = None
    bbox_1000: list[float] | None = None


class VlmPageOutput(BaseModel):
    blocks: list[VlmBlock] = Field(default_factory=list)
    tables: list[VlmTable] = Field(default_factory=list)
    figures: list[VlmFigure] = Field(default_factory=list)


class LocalVlmError(ValueError):
    pass


class LocalVlmCancelled(LocalVlmError):
    pass


def _invalid_constant(_):
    raise ValueError("JSON numbers must be finite")


def vlm_api_key(
    target_url: str | None = None, *, provider: AIProviderKind = "openai_compatible"
) -> str:
    try:
        return resolve_ai_api_key(provider, target_url, scope="vlm")
    except AIProviderError as error:
        raise LocalVlmError(str(error)) from error


def vlm_api_key_configured(provider: AIProviderKind | None = None) -> bool:
    return ai_api_key_configured(provider)


_INVALID_JSON_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrt]|u[0-9a-fA-F]{4})')
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _repair_json_candidate(candidate: str) -> str:
    repaired = _INVALID_JSON_ESCAPE_RE.sub(r"\\\\", candidate)
    repaired = _TRAILING_COMMA_RE.sub(r"\1", repaired)
    return repaired


def _salvage_truncated_json(candidate: str) -> dict[str, Any] | None:
    """Recover completed items from a VLM JSON object truncated by max_output_tokens."""
    start = candidate.find("{")
    if start == -1:
        return None
    text = _repair_json_candidate(candidate[start:])
    if not any(key in text for key in ('"blocks"', '"tables"', '"figures"')):
        return None

    stack: list[str] = []
    in_string = False
    escaped = False
    checkpoints: list[tuple[int, list[str]]] = []

    for pos, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append(ch)
        elif ch == "}" and stack and stack[-1] == "{":
            stack.pop()
            # Record every completed object inside a top-level list (depth 2: root '{' -> list '[').
            if len(stack) == 2 and stack == ["{", "["]:
                checkpoints.append((pos + 1, list(stack)))
            elif len(stack) == 0:
                checkpoints.append((pos + 1, []))
        elif ch == "]" and stack and stack[-1] == "[":
            stack.pop()
            if len(stack) == 1 and stack == ["{"]:
                checkpoints.append((pos + 1, list(stack)))

    for cut, open_stack in reversed(checkpoints):
        closing = "".join("}" if opener == "{" else "]" for opener in reversed(open_stack))
        fragment = _TRAILING_COMMA_RE.sub(r"\1", text[:cut].rstrip().rstrip(",")) + closing
        try:
            parsed = json.loads(fragment, strict=False, parse_constant=_invalid_constant)
            if isinstance(parsed, dict) and any(
                isinstance(parsed.get(k), list) and len(parsed[k]) > 0
                for k in ("blocks", "tables", "figures")
            ):
                return parsed
        except ValueError:
            continue
    return None


def extract_json_object(text: str, *, allow_truncated_salvage: bool = False) -> dict[str, Any]:
    """Extract a single JSON object from raw or markdown-fenced VLM output."""
    stripped = text.strip()
    if not stripped:
        raise LocalVlmError("VLM 返回了空内容")
    candidates = [stripped]
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL | re.IGNORECASE)
    if fenced:
        candidates.insert(0, fenced.group(1).strip())
    elif stripped.startswith("```"):
        # Handle markdown fence opened without closing ``` (truncated response).
        no_open = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        no_close = re.sub(r"\s*```$", "", no_open).strip()
        if no_close:
            candidates.insert(0, no_close)
    brace_start = stripped.find("{")
    brace_end = stripped.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        candidates.append(stripped[brace_start : brace_end + 1])

    for candidate in candidates:
        for variant in (candidate, _repair_json_candidate(candidate)):
            try:
                parsed = json.loads(variant, strict=False, parse_constant=_invalid_constant)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue

    if allow_truncated_salvage:
        for candidate in candidates:
            salvaged = _salvage_truncated_json(candidate)
            if salvaged is not None:
                return salvaged

    raise LocalVlmError("VLM 未返回有效的 JSON 结构对象")


def normalize_vlm_page_payload(
    payload: dict[str, Any] | VlmPageOutput,
    *,
    page_index: int,
    width: float,
    height: float,
    anchor_boxes: list[RectTuple] | None = None,
) -> ParsedPage:
    """Convert raw VLM JSON or VlmPageOutput into validated ParsedPage without fabricating geometry."""
    if isinstance(payload, VlmPageOutput):
        data = payload.model_dump()
    else:
        data = payload

    valid_kinds = {"heading", "paragraph", "list_item", "equation", "caption", "footnote", "code"}
    blocks: list[PageBlock] = []
    raw_blocks = data.get("blocks")
    if isinstance(raw_blocks, list):
        for item in raw_blocks:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            kind = item.get("kind") if isinstance(item.get("kind"), str) else "paragraph"
            if kind not in valid_kinds:
                kind = "paragraph"
            bbox = bbox_from_norm1000(item.get("bbox_1000"), width, height)
            blocks.append(PageBlock(text=text.strip(), kind=kind, bbox=bbox))

    tables: list[PageTable] = []
    raw_tables = data.get("tables")
    if isinstance(raw_tables, list):
        for item in raw_tables:
            if not isinstance(item, dict):
                continue
            raw_rows = item.get("rows")
            if not isinstance(raw_rows, list):
                continue
            rows: list[list[str | None]] = []
            for row in raw_rows:
                if not isinstance(row, list):
                    continue
                cleaned = [None if cell is None else str(cell).strip() for cell in row]
                if any(cell for cell in cleaned):
                    rows.append(cleaned)
            if not rows:
                continue
            caption = item.get("caption")
            caption_str = caption.strip() if isinstance(caption, str) and caption.strip() else None
            bbox = bbox_from_norm1000(item.get("bbox_1000"), width, height)
            tables.append(PageTable(rows=rows, bbox=bbox, caption=caption_str))

    figures: list[PageFigure] = []
    raw_figures = data.get("figures")
    if isinstance(raw_figures, list):
        for item in raw_figures:
            if not isinstance(item, dict):
                continue
            caption = item.get("caption")
            caption_str = caption.strip() if isinstance(caption, str) and caption.strip() else None
            bbox = bbox_from_norm1000(item.get("bbox_1000"), width, height)
            if caption_str or bbox:
                figures.append(PageFigure(caption=caption_str, bbox=bbox))

    parsed = ParsedPage(
        index=page_index,
        width=width,
        height=height,
        blocks=blocks,
        tables=tables,
        figures=figures,
    )
    return repair_transposed_parsed_page(parsed, anchor_boxes=anchor_boxes)


def serialize_parsed_page(page: ParsedPage) -> dict[str, Any]:
    return {
        "index": page.index,
        "width": page.width,
        "height": page.height,
        "blocks": [{"kind": b.kind, "text": b.text, "bbox": b.bbox} for b in page.blocks],
        "tables": [{"caption": t.caption, "rows": t.rows, "bbox": t.bbox} for t in page.tables],
        "figures": [{"caption": f.caption, "bbox": f.bbox} for f in page.figures],
    }


def deserialize_parsed_page(
    data: dict[str, Any], *, page_index: int, width: float, height: float
) -> ParsedPage:
    if not isinstance(data, dict) or data.get("index") != page_index:
        raise ValueError("Checkpoint page index mismatch")
    valid_kinds = {"heading", "paragraph", "list_item", "equation", "caption", "footnote", "code"}
    blocks: list[PageBlock] = []
    for item in data.get("blocks") or []:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        kind = item.get("kind") if isinstance(item.get("kind"), str) else "paragraph"
        if kind not in valid_kinds:
            kind = "paragraph"
        blocks.append(
            PageBlock(
                text=text.strip(),
                kind=kind,
                bbox=sanitize_bbox(item.get("bbox"), width, height),
            )
        )
    tables: list[PageTable] = []
    for item in data.get("tables") or []:
        if not isinstance(item, dict) or not isinstance(item.get("rows"), list):
            continue
        rows = [
            [None if cell is None else str(cell).strip() for cell in row]
            for row in item["rows"]
            if isinstance(row, list)
        ]
        rows = [r for r in rows if any(cell for cell in r)]
        if not rows:
            continue
        caption = item.get("caption")
        caption_str = caption.strip() if isinstance(caption, str) and caption.strip() else None
        tables.append(
            PageTable(
                rows=rows,
                bbox=sanitize_bbox(item.get("bbox"), width, height),
                caption=caption_str,
            )
        )
    figures: list[PageFigure] = []
    for item in data.get("figures") or []:
        if not isinstance(item, dict):
            continue
        caption = item.get("caption")
        caption_str = caption.strip() if isinstance(caption, str) and caption.strip() else None
        bbox = sanitize_bbox(item.get("bbox"), width, height)
        if caption_str or bbox:
            figures.append(PageFigure(caption=caption_str, bbox=bbox))
    parsed = ParsedPage(
        index=page_index,
        width=width,
        height=height,
        blocks=blocks,
        tables=tables,
        figures=figures,
    )
    return repair_transposed_parsed_page(parsed)


def checkpoint_page_path(checkpoint_dir: Path, page_index: int) -> Path:
    return checkpoint_dir / f"page_{page_index:04d}.json"


def save_checkpoint_page(checkpoint_dir: Path, page: ParsedPage) -> None:
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    target = checkpoint_page_path(checkpoint_dir, page.index)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    payload = json.dumps(serialize_parsed_page(page), ensure_ascii=False).encode("utf-8")
    try:
        tmp.write_bytes(payload)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def load_checkpoint_pages(
    checkpoint_dir: Path, page_infos: list[dict[str, Any]]
) -> dict[int, ParsedPage]:
    loaded: dict[int, ParsedPage] = {}
    if not checkpoint_dir.is_dir():
        return loaded
    for idx, page_meta in enumerate(page_infos):
        path = checkpoint_page_path(checkpoint_dir, idx)
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            loaded[idx] = deserialize_parsed_page(
                raw,
                page_index=idx,
                width=float(page_meta["width"]),
                height=float(page_meta["height"]),
            )
        except Exception:
            logger.warning("discarding unreadable checkpoint for page %s", idx, exc_info=True)
            continue
    return loaded


def clear_checkpoint_dir(checkpoint_dir: Path) -> None:
    shutil.rmtree(checkpoint_dir, ignore_errors=True)


@dataclass
class ChunkParseResult:
    completed_pages: list[int] = field(default_factory=list)
    newly_parsed: list[int] = field(default_factory=list)
    transient_failures: dict[int, str] = field(default_factory=dict)
    fatal_error: str | None = None
    throttled: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class LocalVlmParser:
    """Unified VLM parser backed by Pydantic AI (OpenAI-compatible / Google Gemini / DeepSeek)."""

    def __init__(self, settings: dict[str, Any], *, model_override: Model | None = None):
        self.settings = settings
        try:
            resolved = resolve_role_model_config(settings, "vlm")
        except AIProviderError as error:
            raise LocalVlmError(str(error)) from error
        self.profile_id: str | None = resolved.get("profile_id")
        self.provider: AIProviderKind = resolved["provider"]
        self.base = resolved["base_url"]
        self.model_name = resolved["model_name"]
        # Honor paper-parsing-specific overrides if explicitly customized in 服务设置.
        self.timeout = int(settings.get("vlm_timeout", resolved["timeout"]) or resolved["timeout"])
        raw_max_out = settings.get("vlm_max_output_tokens")
        self.max_output_tokens = (
            int(resolved["max_output_tokens"]) if raw_max_out is None else int(raw_max_out)
        )
        self.render_scale = float(settings.get("vlm_render_scale", 2.0))
        self.response_format = settings.get("vlm_response_format", "json_object")
        self.use_proxy = bool(resolved["use_proxy"])
        self.verify_suspicious_crops = bool(settings.get("vlm_verify_crops", True))
        self._model_override = model_override

    def _default_concurrency(self) -> int:
        if self._model_override is not None:
            return 1
        if self.provider in {"google", "deepseek"}:
            return 2
        if self.base:
            host = (urlsplit(self.base).hostname or "").lower()
            if host in {"127.0.0.1", "localhost", "::1"}:
                return 1
        return 2

    def check(self) -> dict[str, Any]:
        """Verify provider connectivity without running inference."""
        try:
            return check_ai_connection(
                provider=self.provider,
                model_name=self.model_name,
                base_url=self.base,
                timeout=min(self.timeout, 25),
                use_proxy=self.use_proxy,
                scope="vlm",
                profile_id=self.profile_id,
            )
        except AIProviderError as error:
            raise LocalVlmError(str(error)) from error

    def _build_agent(
        self,
        model: Model,
        *,
        force_text: bool = False,
        max_tokens_override: int | None = None,
    ) -> Agent[None, Any]:
        model_settings = ModelSettings(
            max_tokens=max_tokens_override
            if max_tokens_override is not None
            else self.max_output_tokens,
            temperature=0.0,
        )
        # Stream raw text for json_object/none (and fallback) so pydantic-ai does not abort
        # streaming with "Output validation failed during streaming, and retries are not
        # supported in run_stream()" on minor LaTeX/bbox quirks; extract_json_object +
        # normalize_vlm_page_payload validate and repair tolerantly afterward.
        if not force_text and self.response_format == "json_schema":
            output_spec: Any = NativeOutput(VlmPageOutput, strict=True)
        else:
            output_spec = str
        return Agent(
            model=model,
            output_type=output_spec,
            instructions=VLM_SYSTEM_PROMPT,
            model_settings=model_settings,
            retries=1,
        )

    async def _parse_single_page(
        self,
        model: Model,
        agent: Agent[None, Any],
        pdf_path: Path,
        page_idx: int,
        page_meta: dict[str, Any],
        total_pages: int,
        *,
        max_attempts: int,
        is_cancelled: Callable[[], bool] | None,
        on_retry: Callable[[int, int, int, float, Exception], None] | None,
    ) -> ParsedPage:
        if is_cancelled and is_cancelled():
            raise LocalVlmCancelled("解析任务已取消")
        png_bytes, _, _ = await asyncio.to_thread(
            render_pdf_page_png, pdf_path, page_idx, scale=self.render_scale
        )
        page_anchors: dict[str, Any] = {}
        try:
            page_anchors = await asyncio.to_thread(extract_pdf_page_anchors, pdf_path, page_idx)
        except Exception:
            page_anchors = {}
        anchor_boxes: list[RectTuple] = [
            *(page_anchors.get("graphic_clusters") or []),
            *(page_anchors.get("table_clusters") or []),
            *((ln[0], ln[1], ln[2], ln[3]) for ln in (page_anchors.get("text_lines") or [])[:40]),
        ]
        if is_cancelled and is_cancelled():
            raise LocalVlmCancelled("解析任务已取消")
        base_prompt_text = (
            f"Parse PDF page {page_idx + 1} of {total_pages}. "
            "Return ONLY one valid JSON object with keys: blocks, tables, figures."
        )
        last_parse_error: Exception | None = None
        first_raw_text: str | None = None
        for parse_try in range(2):
            if parse_try == 0:
                active_agent = agent
                prompt_text = base_prompt_text
            else:
                # Dense pages (e.g. 2-column bibliography/references) commonly hit 4096 output
                # tokens and truncate mid-JSON. Expand the token budget and request compact grouping.
                expanded_tokens = min(32768, max(self.max_output_tokens * 2, 16384))
                active_agent = self._build_agent(
                    model, force_text=True, max_tokens_override=expanded_tokens
                )
                prompt_text = (
                    base_prompt_text + " Your previous response was truncated or invalid JSON. "
                    "Group consecutive bibliography/list lines into a few compact paragraph blocks, "
                    "omit bbox_1000, escape backslashes, and output ONLY one complete valid JSON object."
                )
            prompt = [
                prompt_text,
                BinaryContent(data=png_bytes, media_type="image/png"),
            ]
            output = await run_agent_with_stream_retry(
                active_agent,
                prompt,
                max_attempts=max_attempts,
                is_cancelled=is_cancelled,
                on_cancel_error=lambda: LocalVlmCancelled("解析任务已取消"),
                on_retry=(
                    (
                        lambda next_try, limit, delay, err: on_retry(
                            page_idx, next_try, limit, delay, err
                        )
                    )
                    if on_retry is not None
                    else None
                ),
            )
            if parse_try == 0 and isinstance(output, str):
                first_raw_text = output
            try:
                if isinstance(output, str):
                    raw_payload: dict[str, Any] | VlmPageOutput = extract_json_object(
                        output, allow_truncated_salvage=(parse_try > 0)
                    )
                elif isinstance(output, VlmPageOutput):
                    raw_payload = output
                else:
                    raise LocalVlmError(f"VLM 第 {page_idx + 1} 页返回了意外的结果类型")
                parsed_page = normalize_vlm_page_payload(
                    raw_payload,
                    page_index=page_idx,
                    width=float(page_meta["width"]),
                    height=float(page_meta["height"]),
                    anchor_boxes=anchor_boxes or None,
                )
                return await self._refine_suspicious_page_visuals(
                    model=model,
                    pdf_path=pdf_path,
                    page_idx=page_idx,
                    parsed_page=parsed_page,
                    page_anchors=page_anchors,
                    is_cancelled=is_cancelled,
                )
            except LocalVlmError as err:
                last_parse_error = err
                if parse_try == 0:
                    continue
                # Last-resort salvage from first attempt if second attempt also failed.
                if first_raw_text:
                    try:
                        salvaged = extract_json_object(first_raw_text, allow_truncated_salvage=True)
                        return normalize_vlm_page_payload(
                            salvaged,
                            page_index=page_idx,
                            width=float(page_meta["width"]),
                            height=float(page_meta["height"]),
                            anchor_boxes=anchor_boxes or None,
                        )
                    except LocalVlmError:
                        pass
                raise
        assert last_parse_error is not None
        raise last_parse_error

    async def _refine_suspicious_page_visuals(
        self,
        *,
        model: Model,
        pdf_path: Path,
        page_idx: int,
        parsed_page: ParsedPage,
        page_anchors: dict[str, Any],
        is_cancelled: Callable[[], bool] | None = None,
    ) -> ParsedPage:
        """Snap visual boxes to native PDF anchors and run bounded crop-verification on flagged boxes."""
        if not parsed_page.figures and not parsed_page.tables:
            return parsed_page
        pw = parsed_page.width
        ph = parsed_page.height
        fig_caps = [
            c["rect"]
            for c in (page_anchors.get("fig_captions") or [])
            if isinstance(c, dict) and isinstance(c.get("rect"), tuple)
        ]
        tbl_caps = [
            c["rect"]
            for c in (page_anchors.get("tbl_captions") or [])
            if isinstance(c, dict) and isinstance(c.get("rect"), tuple)
        ]
        fig_clusters: list[RectTuple] = list(page_anchors.get("graphic_clusters") or [])
        tbl_clusters: list[RectTuple] = list(page_anchors.get("table_clusters") or [])
        refine_budget = 2

        refined_figures: list[PageFigure] = []
        for fig in parsed_page.figures:
            if is_cancelled and is_cancelled():
                raise LocalVlmCancelled("解析任务已取消")
            cur_box = fig.bbox
            cur_cap = fig.caption
            if cur_box is not None:
                snapped, _ = snap_bbox_to_pdf_anchors(cur_box, page_anchors, kind="figure")
                cur_box = snapped or cur_box
                bad, _ = assess_material_bbox_quality(
                    cur_box,
                    kind="figure",
                    page_w=pw,
                    page_h=ph,
                    caption_rects=fig_caps,
                    anchor_boxes=fig_clusters,
                )
                if bad and self.verify_suspicious_crops and refine_budget > 0:
                    refine_budget -= 1
                    try:
                        res = await refine_material_bbox_loop(
                            pdf_path=pdf_path,
                            page_index=page_idx,
                            kind="figure",
                            seed_bbox=cur_box,
                            label="",
                            title=cur_cap or "",
                            max_rounds=1,
                            model_override=model,
                            is_cancelled=is_cancelled,
                            on_cancel_error=lambda: LocalVlmCancelled("解析任务已取消"),
                        )
                        if isinstance(res.get("bbox"), dict):
                            cur_box = res["bbox"]
                        if (
                            not cur_cap
                            and isinstance(res.get("title"), str)
                            and res["title"].strip()
                        ):
                            cur_cap = res["title"].strip()
                    except (LocalVlmCancelled, asyncio.CancelledError):
                        raise
                    except Exception:
                        logger.warning(
                            "VLM figure refinement failed on page %s; keeping original box",
                            page_idx,
                            exc_info=True,
                        )
            refined_figures.append(PageFigure(caption=cur_cap, bbox=cur_box))

        refined_tables: list[PageTable] = []
        for tbl in parsed_page.tables:
            if is_cancelled and is_cancelled():
                raise LocalVlmCancelled("解析任务已取消")
            cur_box = tbl.bbox
            cur_cap = tbl.caption
            if cur_box is not None:
                snapped, _ = snap_bbox_to_pdf_anchors(cur_box, page_anchors, kind="table")
                cur_box = snapped or cur_box
                bad, _ = assess_material_bbox_quality(
                    cur_box,
                    kind="table",
                    page_w=pw,
                    page_h=ph,
                    caption_rects=tbl_caps,
                    anchor_boxes=tbl_clusters,
                )
                if bad and self.verify_suspicious_crops and refine_budget > 0:
                    refine_budget -= 1
                    try:
                        res = await refine_material_bbox_loop(
                            pdf_path=pdf_path,
                            page_index=page_idx,
                            kind="table",
                            seed_bbox=cur_box,
                            label="",
                            title=cur_cap or "",
                            max_rounds=1,
                            model_override=model,
                            is_cancelled=is_cancelled,
                            on_cancel_error=lambda: LocalVlmCancelled("解析任务已取消"),
                        )
                        if isinstance(res.get("bbox"), dict):
                            cur_box = res["bbox"]
                    except (LocalVlmCancelled, asyncio.CancelledError):
                        raise
                    except Exception:
                        logger.warning(
                            "VLM table refinement failed on page %s; keeping original box",
                            page_idx,
                            exc_info=True,
                        )
            refined_tables.append(PageTable(rows=tbl.rows, caption=cur_cap, bbox=cur_box))

        return ParsedPage(
            index=parsed_page.index,
            width=parsed_page.width,
            height=parsed_page.height,
            blocks=parsed_page.blocks,
            tables=refined_tables,
            figures=refined_figures,
        )

    async def _parse_chunk_async(
        self,
        pdf_path: Path,
        page_infos: list[dict[str, Any]],
        page_indices: list[int],
        *,
        checkpoint_dir: Path | None,
        already_done: int,
        chunk_index: int,
        total_chunks: int,
        resumed_count: int,
        max_attempts: int,
        concurrency: int | None,
        on_progress: Callable[[dict[str, Any]], None] | None,
        is_cancelled: Callable[[], bool] | None,
        started: float,
    ) -> tuple[ChunkParseResult, dict[int, ParsedPage]]:
        http_client = None
        if self._model_override is not None:
            model = self._model_override
            metadata = {
                "provider": self.provider,
                "model": self.model_name,
                "endpoint_origin": self.base or "override",
            }
        else:
            try:
                model, http_client, metadata = build_pydantic_ai_model(
                    provider=self.provider,
                    model_name=self.model_name,
                    base_url=self.base,
                    timeout=self.timeout,
                    use_proxy=self.use_proxy,
                    scope="vlm",
                    role="vlm",
                    profile_id=self.profile_id,
                )
            except AIProviderError as error:
                raise LocalVlmError(str(error)) from error

        agent = self._build_agent(model)
        total = len(page_infos)
        done_count = already_done
        result = ChunkParseResult(metadata=metadata)
        parsed_map: dict[int, ParsedPage] = {}
        active_concurrency = max(
            1, concurrency if concurrency is not None else self._default_concurrency()
        )
        consecutive_overload = 0

        def emit(phase: str = "vlm_parse", detail: str | None = None) -> None:
            if not on_progress:
                return
            payload: dict[str, Any] = {
                "phase": phase,
                "backend": f"{self.provider}:{self.model_name}",
                "done": done_count,
                "total": total,
                "chunk": chunk_index,
                "total_chunks": total_chunks,
                "elapsed_s": int(time.monotonic() - started),
            }
            if resumed_count > 0:
                payload["resumed"] = resumed_count
            if detail:
                payload["detail"] = detail
            on_progress(payload)

        def handle_retry(
            page_idx: int, next_try: int, limit: int, delay: float, err: Exception
        ) -> None:
            reason = describe_transient_error(err)
            emit(
                phase="vlm_retry",
                detail=f"第 {page_idx + 1} 页遇到{reason}，{max(1, round(delay))}s 后自动重试 ({next_try}/{limit})…",
            )

        emit(
            phase="vlm_parse",
            detail=(
                f"已从断点恢复 {resumed_count} 页，正在解析第 {chunk_index}/{total_chunks} 块"
                if resumed_count > 0 and done_count == resumed_count
                else None
            ),
        )

        try:
            cursor = 0
            while cursor < len(page_indices):
                if is_cancelled and is_cancelled():
                    raise LocalVlmCancelled("解析任务已取消")
                batch_width = 1 if result.throttled else active_concurrency
                batch = page_indices[cursor : cursor + batch_width]
                cursor += len(batch)

                async def run_one(idx: int) -> tuple[int, ParsedPage | None, Exception | None]:
                    try:
                        page = await self._parse_single_page(
                            model,
                            agent,
                            pdf_path,
                            idx,
                            page_infos[idx],
                            total,
                            max_attempts=max_attempts,
                            is_cancelled=is_cancelled,
                            on_retry=handle_retry,
                        )
                        return idx, page, None
                    except Exception as exc:  # noqa: BLE001
                        return idx, None, exc

                outcomes = await asyncio.gather(*(run_one(idx) for idx in batch))
                for idx, page, error in outcomes:
                    if isinstance(error, LocalVlmCancelled):
                        raise error
                    if page is not None:
                        consecutive_overload = 0
                        parsed_map[idx] = page
                        if checkpoint_dir is not None:
                            save_checkpoint_page(checkpoint_dir, page)
                        result.newly_parsed.append(idx)
                        result.completed_pages.append(idx)
                        done_count += 1
                        emit(phase="vlm_parse")
                        continue
                    assert error is not None
                    if is_transient_ai_error(error):
                        reason = describe_transient_error(error)
                        result.transient_failures[idx] = (
                            f"第 {idx + 1} 页遇到{reason}（{self.provider}:{self.model_name}）：{error}"
                        )
                        if is_rate_limit_or_overload_error(error):
                            result.throttled = True
                            consecutive_overload += 1
                        emit(
                            phase="vlm_retry",
                            detail=f"第 {idx + 1} 页暂时受限（{reason}），已保存已完成页面，稍后自动续跑",
                        )
                    else:
                        result.fatal_error = f"VLM 解析第 {idx + 1} 页失败（{self.provider}:{self.model_name}）：{error}"
                        break

                if result.fatal_error is not None:
                    break
                # Circuit-break this chunk after consecutive overload spikes so the scheduler
                # can cool down cleanly without wasting quota or blocking other jobs.
                if consecutive_overload >= 2:
                    break
        finally:
            if http_client is not None:
                await http_client.aclose()

        return result, parsed_map

    def parse_pdf_chunk(
        self,
        pdf_path: Path,
        pdf_info: dict[str, Any],
        page_indices: list[int],
        *,
        checkpoint_dir: Path,
        already_done: int = 0,
        chunk_index: int = 1,
        total_chunks: int = 1,
        resumed_count: int = 0,
        max_attempts: int = 4,
        concurrency: int | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        started: float | None = None,
    ) -> ChunkParseResult:
        """Parse one chunk of pages, saving each completed page atomically to checkpoint_dir."""
        page_infos = pdf_info.get("pages") or []
        if not page_infos:
            raise LocalVlmError("PDF 不包含有效页面")
        t0 = started if started is not None else time.monotonic()
        chunk_result, _ = asyncio.run(
            self._parse_chunk_async(
                pdf_path,
                page_infos,
                page_indices,
                checkpoint_dir=checkpoint_dir,
                already_done=already_done,
                chunk_index=chunk_index,
                total_chunks=total_chunks,
                resumed_count=resumed_count,
                max_attempts=max_attempts,
                concurrency=concurrency,
                on_progress=on_progress,
                is_cancelled=is_cancelled,
                started=t0,
            )
        )
        return chunk_result

    def build_artifacts_from_pages(
        self,
        parsed_pages: list[ParsedPage],
        *,
        source_sha256: str,
        source_name: str,
        metadata: dict[str, Any],
        duration_ms: int,
    ) -> tuple[bytes, bytes]:
        if not any(p.blocks or p.tables for p in parsed_pages):
            raise LocalVlmError("VLM 未能从 PDF 中提取到任何文本或表格内容")
        return build_canonical_artifacts(
            pages=parsed_pages,
            source_sha256=source_sha256,
            source_name=source_name,
            parser=f"pydantic-ai:{self.provider}",
            config={
                "provider": self.provider,
                "model": self.model_name,
                "render_scale": self.render_scale,
                "response_format": self.response_format,
            },
            parser_metadata={
                **metadata,
                "render_scale": self.render_scale,
            },
            duration_ms=duration_ms,
        )

    def build_artifacts_from_checkpoint(
        self,
        checkpoint_dir: Path,
        pdf_info: dict[str, Any],
        source_sha256: str,
        *,
        source_name: str = "paper.pdf",
        metadata: dict[str, Any] | None = None,
        duration_ms: int = 0,
    ) -> tuple[bytes, bytes]:
        page_infos = pdf_info.get("pages") or []
        loaded = load_checkpoint_pages(checkpoint_dir, page_infos)
        missing = [idx + 1 for idx in range(len(page_infos)) if idx not in loaded]
        if missing:
            raise LocalVlmError(
                f"断点数据缺少第 {', '.join(str(p) for p in missing[:5])} 页，无法组装"
            )
        ordered = [loaded[idx] for idx in range(len(page_infos))]
        return self.build_artifacts_from_pages(
            ordered,
            source_sha256=source_sha256,
            source_name=source_name,
            metadata=metadata
            or {
                "provider": self.provider,
                "model": self.model_name,
                "endpoint_origin": self.base or "pydantic-ai",
            },
            duration_ms=duration_ms,
        )

    def parse_pdf(
        self,
        pdf_path: Path,
        pdf_info: dict[str, Any],
        source_sha256: str,
        *,
        source_name: str = "paper.pdf",
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        checkpoint_dir: Path | None = None,
        chunk_size: int = DEFAULT_VLM_CHUNK_SIZE,
    ) -> tuple[bytes, bytes]:
        """Parse every page of pdf_path via chunked Pydantic AI calls and emit canonical artifacts."""
        started = time.monotonic()
        page_infos = pdf_info.get("pages") or []
        if not page_infos:
            raise LocalVlmError("PDF 不包含有效页面")

        existing = load_checkpoint_pages(checkpoint_dir, page_infos) if checkpoint_dir else {}
        pending = [idx for idx in range(len(page_infos)) if idx not in existing]
        size = max(1, int(chunk_size))
        total_chunks = max(1, (len(page_infos) + size - 1) // size)
        resumed = len(existing)
        parsed_map: dict[int, ParsedPage] = dict(existing)
        metadata: dict[str, Any] = {
            "provider": self.provider,
            "model": self.model_name,
            "endpoint_origin": self.base or "pydantic-ai",
        }

        for chunk_no, start in enumerate(range(0, len(pending), size), start=1):
            batch = pending[start : start + size]
            chunk_result, chunk_pages = asyncio.run(
                self._parse_chunk_async(
                    pdf_path,
                    page_infos,
                    batch,
                    checkpoint_dir=checkpoint_dir,
                    already_done=len(parsed_map),
                    chunk_index=min(total_chunks, (len(parsed_map) // size) + 1),
                    total_chunks=total_chunks,
                    resumed_count=resumed,
                    max_attempts=4,
                    concurrency=None,
                    on_progress=on_progress,
                    is_cancelled=is_cancelled,
                    started=started,
                )
            )
            metadata = chunk_result.metadata or metadata
            parsed_map.update(chunk_pages)
            if chunk_result.fatal_error:
                raise LocalVlmError(chunk_result.fatal_error)
            if chunk_result.transient_failures:
                first_msg = next(iter(chunk_result.transient_failures.values()))
                raise LocalVlmError(first_msg)

        ordered = [parsed_map[idx] for idx in range(len(page_infos))]
        duration_ms = round((time.monotonic() - started) * 1000)
        return self.build_artifacts_from_pages(
            ordered,
            source_sha256=source_sha256,
            source_name=source_name,
            metadata=metadata,
            duration_ms=duration_ms,
        )
