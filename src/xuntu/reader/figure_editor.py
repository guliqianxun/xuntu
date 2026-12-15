"""High-resolution PDF region cropping and non-destructive vector image annotation storage.

Security & immutability boundaries:
- Never mutates source.pdf or archived image files; all crops, rotations, and
  vector shapes (boxes, ellipses, arrows, callout badges, text notes, masks)
  are persisted as normalized JSON overlays in SQLite (`image_annotations`).
- PDF cropping verifies source PDF identity via `open_verified_pdf` before
  rendering and caps output dimensions to prevent memory exhaustion.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, BinaryContent, ModelSettings

from xuntu.core.ai_provider import (
    AIProviderError,
    AIProviderKind,
    build_pydantic_ai_model,
    resolve_role_model_config,
    run_agent_with_stream_retry,
)
from xuntu.library.paper_store import open_verified_pdf, source_pdf_path
from xuntu.parsing.pdf_vector_crop import (
    render_pdf_region_crop_pdf,
    render_pdf_region_crop_svg,
)
from xuntu.parsing.source_builder import (
    encode_png,
    pack_bitmap_region_rgb,
    render_pdf_page_bitmap,
)
from xuntu.parsing.vlm_bbox_loop import (
    bottomleft_list_to_topleft,
    refine_material_bbox_loop,
    topleft_to_bottomleft_list,
)

MAX_CROP_RENDER_EDGE_PX = 2400
TARGET_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,180}$")

FORMULA_OCR_SYSTEM_PROMPT = (
    "You are an expert mathematical formula OCR engine.\n"
    "Transcribe the exact mathematical equation or expression shown in the image into clean, "
    "complete KaTeX-compatible LaTeX.\n"
    "Rules:\n"
    "- Preserve every numerator, denominator, fraction bar, subscript, superscript, integral/sum limit, "
    "accent (hat/bar/tilde/vec), matrix, and piecewise case accurately.\n"
    "- Exclude trailing right-margin equation numbers such as (1), (2), (3.1).\n"
    "- Return ONLY the raw LaTeX expression with NO surrounding $$, \\[ \\], markdown code fences, or prose."
)

IMAGE_ANNOTATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS image_annotations (
    paper_id TEXT NOT NULL,
    target_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (paper_id, target_key)
);
CREATE TABLE IF NOT EXISTS formula_overrides (
    paper_id TEXT NOT NULL,
    target_key TEXT NOT NULL,
    tex TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    updated_at REAL NOT NULL,
    PRIMARY KEY (paper_id, target_key)
);
CREATE TABLE IF NOT EXISTS material_curation (
    paper_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    op TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (paper_id, item_id)
);
CREATE TABLE IF NOT EXISTS pdf_ink_strokes (
    paper_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


class NormalizedCrop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    w: float = Field(gt=0.0, le=1.0)
    h: float = Field(gt=0.0, le=1.0)


class VectorShape(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    kind: Literal["rect", "ellipse", "arrow", "badge", "text", "mask"]
    color: str = Field(default="#e53935", pattern=r"^#[0-9a-fA-F]{6}$")
    strokeWidth: float = Field(default=3.0, ge=1.0, le=16.0)
    x: float | None = Field(default=None, ge=0.0, le=1.0)
    y: float | None = Field(default=None, ge=0.0, le=1.0)
    w: float | None = Field(default=None, ge=0.0, le=1.0)
    h: float | None = Field(default=None, ge=0.0, le=1.0)
    x1: float | None = Field(default=None, ge=0.0, le=1.0)
    y1: float | None = Field(default=None, ge=0.0, le=1.0)
    x2: float | None = Field(default=None, ge=0.0, le=1.0)
    y2: float | None = Field(default=None, ge=0.0, le=1.0)
    number: int | None = Field(default=None, ge=1, le=99)
    text: str = Field(default="", max_length=240)
    fontSize: float = Field(default=16.0, ge=10.0, le=48.0)


class ImageAnnotationOverlay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rotation: Literal[0, 90, 180, 270] = 0
    crop: NormalizedCrop | None = None
    shapes: list[VectorShape] = Field(default_factory=list, max_length=200)


class PdfInkStroke(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    page: int = Field(ge=0, le=2000)
    tool: Literal["pen", "highlighter"] = "pen"
    color: str = Field(default="#dc2626", pattern=r"^#[0-9a-fA-F]{6}$")
    width: float = Field(default=3.0, ge=0.5, le=40.0)
    opacity: float = Field(default=1.0, ge=0.05, le=1.0)
    points: list[tuple[float, float]] = Field(min_length=1, max_length=4000)


class PdfInkStrokesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strokes: list[PdfInkStroke] = Field(default_factory=list, max_length=1500)


class FormulaOverridePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tex: str = Field(default="", max_length=4000)
    source: Literal["manual", "vlm_api"] = "manual"


class FormulaOcrRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(..., ge=1)
    rect: list[float] = Field(..., min_length=4, max_length=4)
    scale: float = Field(default=3.5, ge=1.5, le=4.0)
    hint_text: str = Field(default="", max_length=800)


class CustomMaterialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, max_length=120)
    kind: Literal["figure", "table", "equation"]
    label: str = Field(..., min_length=1, max_length=80)
    title: str = Field(default="", max_length=600)
    page: int = Field(default=1, ge=1)
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)
    block_id: str | None = Field(default=None, max_length=120)
    tex: str = Field(default="", max_length=4000)
    excerpt: str = Field(default="", max_length=1000)


class MaterialRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str | None = Field(default=None, max_length=180)


class MaterialOverridePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str | None = Field(default=None, min_length=1, max_length=80)
    title: str | None = Field(default=None, max_length=600)
    page: int | None = Field(default=None, ge=1)
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)


class MaterialRefineBboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(..., ge=1)
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)
    kind: Literal["figure", "table", "equation"] = "figure"
    label: str = Field(default="", max_length=80)
    title: str = Field(default="", max_length=600)
    max_rounds: int = Field(default=2, ge=1, le=3)


_REDACT_ERROR_RE = re.compile(
    r"(?:Bearer\s+\S+|sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{10,}|(?:api[-_]?key|token|secret|password)\s*[=:]\s*[^\s,;'\"]+)",
    re.IGNORECASE,
)


def _sanitize_upstream_error(error: Exception) -> str:
    """Redact credential-like substrings from upstream exceptions before returning 502 details."""
    raw = re.sub(r"\s+", " ", str(error or "")).strip()
    if not raw:
        return "上游视觉模型服务暂时不可用"
    redacted = _REDACT_ERROR_RE.sub("[REDACTED]", raw)
    return redacted[:200] + ("…" if len(redacted) > 200 else "")


def clean_recognized_latex(raw: str) -> str:
    """Strip markdown code fences and outer display-math delimiters from VLM formula output."""
    text = raw.strip()
    if not text:
        return ""
    fenced = re.search(r"```(?:latex|tex|math)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if text.startswith("$$") and text.endswith("$$") and len(text) > 4:
        text = text[2:-2].strip()
    elif text.startswith(r"\[") and text.endswith(r"\]") and len(text) > 4:
        text = text[2:-2].strip()
    elif text.startswith("$") and text.endswith("$") and text.count("$") == 2 and len(text) > 2:
        text = text[1:-1].strip()
    return text.strip()


async def recognize_formula_from_png(
    png_bytes: bytes,
    *,
    settings_values: dict[str, Any],
    hint_text: str = "",
    model_override: Any = None,
) -> dict[str, str]:
    """Recognize KaTeX-ready LaTeX from a high-resolution formula crop using configured VLM API."""
    provider: AIProviderKind = settings_values.get("vlm_provider") or "openai_compatible"
    model_name = str(settings_values.get("vlm_model") or "").strip()

    http_client = None
    if model_override is not None:
        model = model_override
        meta = {"provider": provider, "model": model_name or "override"}
    else:
        try:
            resolved = resolve_role_model_config(settings_values, "vlm")
        except AIProviderError as error:
            msg = str(error)
            if "VLM" not in msg:
                msg = f"尚未配置 VLM 视觉模型：{msg}"
            raise AIProviderError(msg) from error
        model, http_client, meta = build_pydantic_ai_model(
            provider=resolved["provider"],
            model_name=resolved["model_name"],
            base_url=resolved["base_url"],
            timeout=min(max(int(resolved["timeout"]), 15), 120),
            use_proxy=bool(resolved["use_proxy"]),
            scope="vlm",
            role="vlm",
            profile_id=resolved.get("profile_id"),
        )

    try:
        agent = Agent(
            model,
            instructions=FORMULA_OCR_SYSTEM_PROMPT,
            model_settings=ModelSettings(temperature=0.0, max_tokens=1024),
            retries=1,
        )
        prompt_text = (
            "Transcribe the exact mathematical formula in this image as raw KaTeX-compatible LaTeX."
        )
        if hint_text.strip():
            prompt_text += (
                "\nNoisy PDF text layer hint (may be truncated or missing fractions—trust the image): "
                + hint_text.strip()[:400]
            )
        output = await run_agent_with_stream_retry(
            agent,
            [prompt_text, BinaryContent(data=png_bytes, media_type="image/png")],
            max_attempts=3,
        )
        tex = clean_recognized_latex(str(output or ""))
        if not tex:
            raise AIProviderError("视觉模型未返回有效的 LaTeX 公式内容，请调整裁切框或手动编辑。")
        return {
            "tex": tex,
            "provider": str(meta.get("provider") or provider),
            "model": str(meta.get("model") or model_name),
        }
    finally:
        if http_client is not None:
            await http_client.aclose()


def _ensure_table(db: sqlite3.Connection) -> None:
    db.executescript(IMAGE_ANNOTATIONS_SCHEMA)


def render_pdf_region_crop_png(
    pdf_path: Path,
    *,
    page: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    scale: float = 3.0,
) -> bytes:
    """Render one verified PDF page and slice bottom-left PDF rect [x0, y0, x1, y1] as PNG."""
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁切区域无效（宽高必须大于 0）")

    eff_scale = max(1.0, min(4.0, float(scale)))
    raw_buf, img_w, img_h, stride, channels, page_w, page_h = render_pdf_page_bitmap(
        pdf_path,
        page - 1,
        scale=eff_scale,
        max_edge_px=MAX_CROP_RENDER_EDGE_PX,
    )

    # Convert PDF bottom-left coordinates [x0, y0, x1, y1] to top-left pixel coordinates.
    nx0 = max(0.0, min(1.0, x0 / page_w))
    nx1 = max(0.0, min(1.0, x1 / page_w))
    ny_top = max(0.0, min(1.0, (page_h - y1) / page_h))
    ny_bottom = max(0.0, min(1.0, (page_h - y0) / page_h))

    px0 = max(0, min(img_w - 1, int(round(nx0 * img_w))))
    px1 = max(px0 + 1, min(img_w, int(round(nx1 * img_w))))
    py0 = max(0, min(img_h - 1, int(round(ny_top * img_h))))
    py1 = max(py0 + 1, min(img_h, int(round(ny_bottom * img_h))))

    packed, out_channels = pack_bitmap_region_rgb(
        raw_buf, stride=stride, channels=channels, px0=px0, py0=py0, px1=px1, py1=py1
    )
    return encode_png(packed, px1 - px0, py1 - py0, channels=out_channels)


def create_figure_editor_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], dict[str, Any]],
    settings: Any = None,
    formula_ocr_runner: Callable[..., Any] | None = None,
    bbox_refiner: Callable[..., Any] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.get("/pdf-crop")
    def crop_pdf_region(
        ident: str,
        page: int = Query(..., ge=1),
        x0: float = Query(...),
        y0: float = Query(...),
        x1: float = Query(...),
        y1: float = Query(...),
        scale: float = Query(default=3.0, ge=1.0, le=4.0),
        format: Literal["png", "svg", "pdf"] = Query(default="png"),
        download: bool = Query(default=False),
    ):
        paper = get_paper(ident)
        if paper.get("media_kind", "pdf") != "pdf":
            raise HTTPException(404, "仅 PDF 文献支持区域裁切")
        try:
            with open_verified_pdf(data_root(), paper):
                pass
            pdf_path = source_pdf_path(data_root(), paper["id"])
            headers = {"Cache-Control": "private, max-age=300"}
            if format == "pdf":
                content = render_pdf_region_crop_pdf(
                    pdf_path, page=page, x0=x0, y0=y0, x1=x1, y1=y1
                )
                media_type = "application/pdf"
                ext = "pdf"
            elif format == "svg":
                content, vector_mode = render_pdf_region_crop_svg(
                    pdf_path,
                    page=page,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    fallback_png_fn=lambda: render_pdf_region_crop_png(
                        pdf_path,
                        page=page,
                        x0=x0,
                        y0=y0,
                        x1=x1,
                        y1=y1,
                        scale=max(scale, 3.0),
                    ),
                )
                media_type = "image/svg+xml; charset=utf-8"
                headers["X-Xuntu-Vector-Mode"] = vector_mode
                ext = "svg"
            else:
                content = render_pdf_region_crop_png(
                    pdf_path,
                    page=page,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    scale=scale,
                )
                media_type = "image/png"
                ext = "png"
            if download:
                headers["Content-Disposition"] = f'attachment; filename="{ident}-p{page}-fig.{ext}"'
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            raise HTTPException(409, "PDF 文件无法核验或读取") from error
        return Response(
            content=content,
            media_type=media_type,
            headers=headers,
        )

    @router.get("/image-annotations")
    def list_image_annotations(
        ident: str,
        target: str | None = Query(default=None),
    ):
        get_paper(ident)
        with closing(connect()) as db:
            _ensure_table(db)
            if target is not None:
                if not TARGET_KEY_RE.fullmatch(target):
                    raise HTTPException(422, "图片标注标识无效")
                row = db.execute(
                    "SELECT payload_json, updated_at FROM image_annotations WHERE paper_id = ? AND target_key = ?",
                    (ident, target),
                ).fetchone()
                if row is None:
                    return {
                        "target": target,
                        "overlay": ImageAnnotationOverlay().model_dump(),
                        "updated_at": None,
                    }
                return {
                    "target": target,
                    "overlay": json.loads(row["payload_json"]),
                    "updated_at": row["updated_at"],
                }
            rows = db.execute(
                "SELECT target_key, payload_json, updated_at FROM image_annotations WHERE paper_id = ? ORDER BY updated_at DESC",
                (ident,),
            ).fetchall()
            return {
                "items": {
                    row["target_key"]: {
                        "overlay": json.loads(row["payload_json"]),
                        "updated_at": row["updated_at"],
                    }
                    for row in rows
                }
            }

    @router.put("/image-annotations")
    def save_image_annotation(
        ident: str,
        body: ImageAnnotationOverlay,
        target: str = Query(..., min_length=1, max_length=180),
    ):
        get_paper(ident)
        if not TARGET_KEY_RE.fullmatch(target):
            raise HTTPException(422, "图片标注标识无效")
        if body.crop is not None and (
            body.crop.x + body.crop.w > 1.001 or body.crop.y + body.crop.h > 1.001
        ):
            raise HTTPException(422, "裁剪区域超出图片范围")
        payload = body.model_dump()
        now = time.time()
        with closing(connect()) as db, db:
            _ensure_table(db)
            if payload["rotation"] == 0 and payload["crop"] is None and not payload["shapes"]:
                db.execute(
                    "DELETE FROM image_annotations WHERE paper_id = ? AND target_key = ?",
                    (ident, target),
                )
            else:
                db.execute(
                    """
                    INSERT INTO image_annotations (paper_id, target_key, payload_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(paper_id, target_key)
                    DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at
                    """,
                    (ident, target, json.dumps(payload, ensure_ascii=False), now),
                )
        return {"target": target, "overlay": payload, "updated_at": now}

    @router.get("/formula-overrides")
    def list_formula_overrides(ident: str):
        get_paper(ident)
        with closing(connect()) as db:
            _ensure_table(db)
            rows = db.execute(
                "SELECT target_key, tex, source, updated_at FROM formula_overrides WHERE paper_id = ? ORDER BY updated_at DESC",
                (ident,),
            ).fetchall()
            return {
                "items": {
                    row["target_key"]: {
                        "tex": row["tex"],
                        "source": row["source"],
                        "updated_at": row["updated_at"],
                    }
                    for row in rows
                }
            }

    @router.put("/formula-overrides")
    def save_formula_override(
        ident: str,
        body: FormulaOverridePayload,
        target: str = Query(..., min_length=1, max_length=180),
    ):
        get_paper(ident)
        if not TARGET_KEY_RE.fullmatch(target):
            raise HTTPException(422, "公式标识无效")
        cleaned = body.tex.strip()
        now = time.time()
        with closing(connect()) as db, db:
            _ensure_table(db)
            if not cleaned:
                db.execute(
                    "DELETE FROM formula_overrides WHERE paper_id = ? AND target_key = ?",
                    (ident, target),
                )
                return {"target": target, "tex": "", "source": body.source, "updated_at": None}
            db.execute(
                """
                INSERT INTO formula_overrides (paper_id, target_key, tex, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(paper_id, target_key)
                DO UPDATE SET tex = excluded.tex, source = excluded.source, updated_at = excluded.updated_at
                """,
                (ident, target, cleaned, body.source, now),
            )
        return {"target": target, "tex": cleaned, "source": body.source, "updated_at": now}

    @router.post("/formula-ocr")
    async def ocr_formula_region(ident: str, body: FormulaOcrRequest):
        paper = get_paper(ident)
        if paper.get("media_kind", "pdf") != "pdf":
            raise HTTPException(409, "仅 PDF 文献支持从原稿截图调用 API 识别公式")
        x0, y0, x1, y1 = [float(v) for v in body.rect]
        try:
            with open_verified_pdf(data_root(), paper):
                pass
            pdf_path = source_pdf_path(data_root(), paper["id"])
            png_bytes = await asyncio.to_thread(
                render_pdf_region_crop_png,
                pdf_path,
                page=body.page,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                scale=body.scale,
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            raise HTTPException(409, "PDF 文件无法核验或读取") from error

        settings_values = settings.read().get("values", {}) if settings is not None else {}
        runner = formula_ocr_runner or recognize_formula_from_png
        try:
            result = await runner(
                png_bytes,
                settings_values=settings_values,
                hint_text=body.hint_text,
            )
        except AIProviderError as error:
            raise HTTPException(409, str(error)) from error
        except Exception as error:
            raise HTTPException(
                502, f"视觉模型识别失败：{_sanitize_upstream_error(error)}"
            ) from error
        return result

    @router.get("/materials-curation")
    def get_materials_curation(ident: str):
        get_paper(ident)
        with closing(connect()) as db:
            _ensure_table(db)
            rows = db.execute(
                "SELECT item_id, op, payload_json, updated_at FROM material_curation WHERE paper_id = ? ORDER BY updated_at ASC",
                (ident,),
            ).fetchall()
        added: list[dict[str, Any]] = []
        hidden: list[str] = []
        overrides: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["op"] == "add":
                payload = json.loads(row["payload_json"])
                payload["id"] = row["item_id"]
                payload["updated_at"] = row["updated_at"]
                added.append(payload)
            elif row["op"] == "hide":
                hidden.append(row["item_id"])
            elif row["op"] == "override":
                payload = json.loads(row["payload_json"])
                payload["updated_at"] = row["updated_at"]
                overrides[row["item_id"]] = payload
        return {"added": added, "hidden": hidden, "overrides": overrides}

    @router.put("/materials-curation/{item_id}")
    def patch_material_curation(ident: str, item_id: str, body: MaterialOverridePatch):
        get_paper(ident)
        if not TARGET_KEY_RE.fullmatch(item_id):
            raise HTTPException(422, "原材标识无效")
        if body.rect is not None:
            x0, y0, x1, y1 = [float(v) for v in body.rect]
            if x1 <= x0 or y1 <= y0:
                raise HTTPException(422, "框选区域坐标无效")
        patch = {k: v for k, v in body.model_dump(exclude_none=True).items()}
        if "label" in patch:
            patch["label"] = str(patch["label"]).strip()
        if "title" in patch:
            patch["title"] = str(patch["title"]).strip()
        now = time.time()
        with closing(connect()) as db, db:
            _ensure_table(db)
            existing = db.execute(
                "SELECT op, payload_json FROM material_curation WHERE paper_id = ? AND item_id = ?",
                (ident, item_id),
            ).fetchone()
            if existing is not None and existing["op"] == "add":
                merged = {**json.loads(existing["payload_json"]), **patch}
                db.execute(
                    "UPDATE material_curation SET payload_json = ?, updated_at = ? WHERE paper_id = ? AND item_id = ?",
                    (json.dumps(merged, ensure_ascii=False), now, ident, item_id),
                )
                return {"item_id": item_id, "op": "add", "patch": merged, "updated_at": now}
            prev = (
                json.loads(existing["payload_json"])
                if existing is not None and existing["op"] == "override"
                else {}
            )
            merged = {**prev, **patch}
            db.execute(
                """
                INSERT INTO material_curation (paper_id, item_id, op, payload_json, updated_at)
                VALUES (?, ?, 'override', ?, ?)
                ON CONFLICT(paper_id, item_id)
                DO UPDATE SET op = 'override', payload_json = excluded.payload_json, updated_at = excluded.updated_at
                """,
                (ident, item_id, json.dumps(merged, ensure_ascii=False), now),
            )
        return {"item_id": item_id, "op": "override", "patch": merged, "updated_at": now}

    @router.post("/materials-curation/{item_id}/refine-bbox")
    async def refine_material_bbox(ident: str, item_id: str, body: MaterialRefineBboxRequest):
        paper = get_paper(ident)
        if not TARGET_KEY_RE.fullmatch(item_id):
            raise HTTPException(422, "原材标识无效")
        if paper.get("media_kind", "pdf") != "pdf":
            raise HTTPException(409, "仅 PDF 文献支持图表自动视觉校准")
        page_count = int(
            paper.get("page_count") or len(paper.get("pdf_info", {}).get("pages") or []) or 1
        )
        if body.page < 1 or body.page > max(page_count, 1):
            raise HTTPException(422, "页码超出当前 PDF 范围")
        page_idx = body.page - 1
        pages_meta = paper.get("pdf_info", {}).get("pages") or []
        p_meta = pages_meta[page_idx] if 0 <= page_idx < len(pages_meta) else {}
        pw = float(p_meta.get("width") or 612.0)
        ph = float(p_meta.get("height") or 792.0)
        seed_bbox = bottomleft_list_to_topleft(body.rect, pw, ph) if body.rect is not None else None

        try:
            with open_verified_pdf(data_root(), paper):
                pass
            pdf_path = source_pdf_path(data_root(), paper["id"])
        except (OSError, ValueError) as error:
            raise HTTPException(409, "PDF 文件无法核验或读取") from error

        settings_values = settings.read().get("values", {}) if settings is not None else {}
        runner = bbox_refiner or refine_material_bbox_loop
        try:
            refined = await runner(
                pdf_path=pdf_path,
                page_index=page_idx,
                kind=body.kind,
                seed_bbox=seed_bbox,
                label=body.label,
                title=body.title,
                settings_values=settings_values,
                max_rounds=body.max_rounds,
            )
        except AIProviderError as error:
            raise HTTPException(409, str(error)) from error
        except Exception as error:
            raise HTTPException(
                502, f"图表视觉校准失败：{_sanitize_upstream_error(error)}"
            ) from error

        eff_ph = float(refined.get("page_height") or ph)
        refined_bbox = refined.get("bbox")
        if not isinstance(refined_bbox, dict):
            raise HTTPException(502, "视觉校准未返回有效坐标区域")
        refined_rect = topleft_to_bottomleft_list(refined_bbox, eff_ph)

        refined_label = str(refined.get("label") or body.label or "").strip()
        refined_title = str(refined.get("title") or body.title or "").strip()
        patch: dict[str, Any] = {"page": body.page, "rect": refined_rect}
        if refined_label and (not body.label.strip() or refined_label != body.label.strip()):
            patch["label"] = refined_label[:80]
        if refined_title and (
            not body.title.strip() or len(refined_title) > len(body.title.strip()) + 4
        ):
            patch["title"] = refined_title[:600]

        now = time.time()
        with closing(connect()) as db, db:
            _ensure_table(db)
            existing = db.execute(
                "SELECT op, payload_json FROM material_curation WHERE paper_id = ? AND item_id = ?",
                (ident, item_id),
            ).fetchone()
            if existing is not None and existing["op"] == "add":
                merged = {**json.loads(existing["payload_json"]), **patch}
                db.execute(
                    "UPDATE material_curation SET payload_json = ?, updated_at = ? WHERE paper_id = ? AND item_id = ?",
                    (json.dumps(merged, ensure_ascii=False), now, ident, item_id),
                )
            else:
                prev = (
                    json.loads(existing["payload_json"])
                    if existing is not None and existing["op"] == "override"
                    else {}
                )
                merged = {**prev, **patch}
                db.execute(
                    """
                    INSERT INTO material_curation (paper_id, item_id, op, payload_json, updated_at)
                    VALUES (?, ?, 'override', ?, ?)
                    ON CONFLICT(paper_id, item_id)
                    DO UPDATE SET op = 'override', payload_json = excluded.payload_json, updated_at = excluded.updated_at
                    """,
                    (ident, item_id, json.dumps(merged, ensure_ascii=False), now),
                )

        return {
            "item_id": item_id,
            "page": body.page,
            "rect": refined_rect,
            "label": patch.get("label") or body.label,
            "title": patch.get("title") or body.title,
            "method": str(refined.get("method") or "pdf_anchor"),
            "iterations": int(refined.get("iterations") or 0),
            "reason": str(refined.get("reason") or ""),
            "updated_at": now,
        }

    @router.post("/materials-curation", status_code=201)
    def add_custom_material(ident: str, body: CustomMaterialCreate):
        get_paper(ident)

        item_id = (body.id or f"custom-{body.kind}-{uuid.uuid4().hex[:10]}").strip()
        if not TARGET_KEY_RE.fullmatch(item_id):
            raise HTTPException(422, "原材标识无效")
        if body.rect is not None:
            x0, y0, x1, y1 = [float(v) for v in body.rect]
            if x1 <= x0 or y1 <= y0:
                raise HTTPException(422, "框选区域坐标无效")
        payload = body.model_dump(exclude={"id"})
        payload["label"] = payload["label"].strip()
        payload["title"] = payload["title"].strip()
        payload["tex"] = payload["tex"].strip()
        payload["excerpt"] = payload["excerpt"].strip()
        now = time.time()
        with closing(connect()) as db, db:
            _ensure_table(db)
            db.execute(
                """
                INSERT INTO material_curation (paper_id, item_id, op, payload_json, updated_at)
                VALUES (?, ?, 'add', ?, ?)
                ON CONFLICT(paper_id, item_id)
                DO UPDATE SET op = 'add', payload_json = excluded.payload_json, updated_at = excluded.updated_at
                """,
                (ident, item_id, json.dumps(payload, ensure_ascii=False), now),
            )
        return {"id": item_id, **payload, "updated_at": now}

    @router.delete("/materials-curation/{item_id}")
    def remove_or_hide_material(ident: str, item_id: str):
        get_paper(ident)
        if not TARGET_KEY_RE.fullmatch(item_id):
            raise HTTPException(422, "原材标识无效")
        now = time.time()
        with closing(connect()) as db, db:
            _ensure_table(db)
            existing = db.execute(
                "SELECT op FROM material_curation WHERE paper_id = ? AND item_id = ?",
                (ident, item_id),
            ).fetchone()
            if existing is not None and existing["op"] == "add":
                db.execute(
                    "DELETE FROM material_curation WHERE paper_id = ? AND item_id = ?",
                    (ident, item_id),
                )
                return {"item_id": item_id, "action": "deleted"}
            db.execute(
                """
                INSERT INTO material_curation (paper_id, item_id, op, payload_json, updated_at)
                VALUES (?, ?, 'hide', '{}', ?)
                ON CONFLICT(paper_id, item_id)
                DO UPDATE SET op = 'hide', payload_json = '{}', updated_at = excluded.updated_at
                """,
                (ident, item_id, now),
            )
        return {"item_id": item_id, "action": "hidden"}

    @router.post("/materials-curation/restore")
    def restore_hidden_materials(ident: str, body: MaterialRestoreRequest | None = None):
        get_paper(ident)
        item_id = body.item_id if body else None
        if item_id is not None and not TARGET_KEY_RE.fullmatch(item_id):
            raise HTTPException(422, "原材标识无效")
        with closing(connect()) as db, db:
            _ensure_table(db)
            if item_id:
                db.execute(
                    "DELETE FROM material_curation WHERE paper_id = ? AND item_id = ? AND op = 'hide'",
                    (ident, item_id),
                )
            else:
                db.execute(
                    "DELETE FROM material_curation WHERE paper_id = ? AND op = 'hide'",
                    (ident,),
                )
        return {"restored": item_id or "all"}

    @router.get("/ink-strokes")
    def get_ink_strokes(ident: str):
        paper = get_paper(ident)
        paper_id = paper["id"]
        with closing(connect()) as db:
            _ensure_table(db)
            row = db.execute(
                "SELECT payload_json, updated_at FROM pdf_ink_strokes WHERE paper_id = ?",
                (paper_id,),
            ).fetchone()
        if row is None:
            return {"strokes": [], "updated_at": None}
        return {
            "strokes": json.loads(row["payload_json"]),
            "updated_at": row["updated_at"],
        }

    @router.put("/ink-strokes")
    def put_ink_strokes(ident: str, body: PdfInkStrokesUpdate):
        paper = get_paper(ident)
        paper_id = paper["id"]
        cleaned: list[dict[str, Any]] = []
        for s in body.strokes:
            width = float(s.width)
            opacity = float(s.opacity)
            if not (math.isfinite(width) and math.isfinite(opacity)):
                raise HTTPException(422, "画笔参数包含非法数值")
            pts: list[list[float]] = []
            for raw_x, raw_y in s.points:
                fx = float(raw_x)
                fy = float(raw_y)
                if not (math.isfinite(fx) and math.isfinite(fy)):
                    raise HTTPException(422, "笔迹坐标包含非法数值")
                pts.append([round(max(0.0, min(1.0, fx)), 4), round(max(0.0, min(1.0, fy)), 4)])
            cleaned.append(
                {
                    "id": s.id,
                    "page": s.page,
                    "tool": s.tool,
                    "color": s.color,
                    "width": round(width, 2),
                    "opacity": round(opacity, 2),
                    "points": pts,
                }
            )
        now = time.time()
        encoded = json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
        with closing(connect()) as db, db:
            _ensure_table(db)
            db.execute(
                """
                INSERT INTO pdf_ink_strokes (paper_id, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(paper_id)
                DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at
                """,
                (paper_id, encoded, now),
            )
        return {"strokes": cleaned, "updated_at": now}

    return router
