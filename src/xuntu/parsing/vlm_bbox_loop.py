"""VLM bbox orientation repair, deterministic PDF anchor snap, and bounded crop verification loop."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, BinaryContent, ModelSettings

from xuntu.core.ai_provider import (
    AIProviderError,
    build_pydantic_ai_model,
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
    encode_png,
    pack_bitmap_region_rgb,
    render_pdf_page_bitmap,
    sanitize_bbox,
)

RectDict = dict[str, float]
RectTuple = tuple[float, float, float, float]

MAX_VERIFY_EDGE_PX = 1600
MAX_CROP_VERIFY_EDGE_PX = 1400

VLM_BBOX_REFINE_PROMPT = (
    "You are verifying an academic PDF figure/table/equation bounding box.\n"
    "You receive TWO images:\n"
    "1) Full PDF page image with the current candidate box drawn in RED (along with thin quadrant guide marks).\n"
    "2) Cropped region inside/around the candidate box so you can inspect sub-panels, axes, legends, and text.\n"
    "Checklist:\n"
    "- ALL sub-panels (e.g. a, b, c, d, e, f), axis titles/ticks, legends, and colorbars belonging to the target element MUST be completely enclosed inside the box.\n"
    "- Caption text (e.g. '图 7 ...' / 'Fig. 7 ...' / '续图 6'), neighboring distinct figures, and surrounding body prose MUST be excluded cleanly outside the box.\n"
    "Return ONLY one compact JSON object:\n"
    '{"verdict": "accept"|"refine", "bbox_1000": [x0, y0, x1, y1], "label": "optional exact label like 续图 6 or 图 7", "caption": "optional caption", "reason": "brief explanation"}\n'
    "CRITICAL: bbox_1000 MUST be [x0, y0, x1, y1] = [left, top, right, bottom] (X-first, NOT [ymin, xmin, ymax, xmax]) on 0..1000 normalized full-page grid."
)


def to_rect_tuple(box: RectDict | None) -> RectTuple | None:
    if not isinstance(box, dict):
        return None
    try:
        vals = (float(box["x0"]), float(box["y0"]), float(box["x1"]), float(box["y1"]))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals) or vals[2] <= vals[0] or vals[3] <= vals[1]:
        return None
    return vals


def topleft_to_bottomleft_list(bbox: RectDict, page_h: float) -> list[float]:
    """Convert top-left PDF points dict `{x0,y0,x1,y1}` to frontend bottom-left `[x0,y0,x1,y1]`."""
    x0 = round(float(bbox["x0"]), 2)
    x1 = round(float(bbox["x1"]), 2)
    y0_bl = round(max(0.0, page_h - float(bbox["y1"])), 2)
    y1_bl = round(min(page_h, page_h - float(bbox["y0"])), 2)
    return [x0, y0_bl, x1, max(y0_bl + 1.0, y1_bl)]


def bottomleft_list_to_topleft(
    rect: list[float] | tuple[float, ...] | None,
    page_w: float,
    page_h: float,
) -> RectDict | None:
    """Convert bottom-left `[x0,y0,x1,y1]` PDF points to validated top-left PDF points dict."""
    if not isinstance(rect, list | tuple) or len(rect) != 4:
        return None
    try:
        x0, y0_bl, x1, y1_bl = [float(v) for v in rect]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x0, y0_bl, x1, y1_bl)):
        return None
    return sanitize_bbox(
        {
            "x0": max(0.0, min(x0, x1)),
            "y0": max(0.0, page_h - max(y0_bl, y1_bl)),
            "x1": min(page_w, max(x0, x1)),
            "y1": min(page_h, page_h - min(y0_bl, y1_bl)),
        },
        page_w,
        page_h,
    )


def bbox_iou(a: RectDict | None, b: RectDict | None) -> float:
    ta = to_rect_tuple(a)
    tb = to_rect_tuple(b)
    if ta is None or tb is None:
        return 0.0
    ix0 = max(ta[0], tb[0])
    iy0 = max(ta[1], tb[1])
    ix1 = min(ta[2], tb[2])
    iy1 = min(ta[3], tb[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = (ta[2] - ta[0]) * (ta[3] - ta[1])
    area_b = (tb[2] - tb[0]) * (tb[3] - tb[1])
    union = area_a + area_b - inter
    return inter / max(union, 1e-6)


def bbox_containment(inner: RectDict | None, outer: RectDict | None) -> float:
    ti = to_rect_tuple(inner)
    to = to_rect_tuple(outer)
    if ti is None or to is None:
        return 0.0
    ix0 = max(ti[0], to[0])
    iy0 = max(ti[1], to[1])
    ix1 = min(ti[2], to[2])
    iy1 = min(ti[3], to[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_inner = (ti[2] - ti[0]) * (ti[3] - ti[1])
    return inter / max(area_inner, 1e-6)


def transpose_bbox_coords(bbox: RectDict | None, width: float, height: float) -> RectDict | None:
    """Undo normalized `[ymin, xmin, ymax, xmax]` transposition back into `[x0, y0, x1, y1]`."""
    t = to_rect_tuple(bbox)
    if t is None or width <= 0.0 or height <= 0.0:
        return None
    nx0 = t[0] / width
    ny0 = t[1] / height
    nx1 = t[2] / width
    ny1 = t[3] / height
    return sanitize_bbox(
        {
            "x0": max(0.0, min(width, ny0 * width)),
            "y0": max(0.0, min(height, nx0 * height)),
            "x1": max(0.0, min(width, ny1 * width)),
            "y1": max(0.0, min(height, nx1 * height)),
        },
        width,
        height,
    )


def _norm_anchor_match_score(
    boxes: list[RectDict],
    anchors: list[RectTuple],
) -> float:
    if not boxes or not anchors:
        return 0.0
    total = 0.0
    for box in boxes:
        anchor_dicts = [{"x0": a[0], "y0": a[1], "x1": a[2], "y1": a[3]} for a in anchors]
        best = max((bbox_iou(box, ad) for ad in anchor_dicts), default=0.0)
        total += best
    return total / len(boxes)


def is_page_bboxes_transposed(
    *,
    width: float,
    height: float,
    text_items: list[tuple[str, str, RectDict | None]],
    visual_boxes: list[RectDict],
    anchor_boxes: list[RectTuple] | None = None,
) -> bool:
    """Detect whether a VLM emitted `[ymin, xmin, ymax, xmax]` across this page."""
    if width <= 0.0 or height <= 0.0:
        return False

    vertical_strips = 0
    extreme_single_strips = 0
    normal_horiz = 0

    for kind, text, box in text_items:
        t = to_rect_tuple(box)
        if t is None:
            continue
        nw = (t[2] - t[0]) / width
        nh = (t[3] - t[1]) / height
        if nw <= 0.0 or nh <= 0.0:
            continue
        cleaned = text.strip()
        line_cnt = max(1, len(cleaned.splitlines()))
        check_horizontal = kind in {"heading", "caption", "equation"} or (
            line_cnt <= 2 and len(cleaned) >= 12
        )
        if not check_horizontal:
            continue
        if nh > 2.2 * nw and nw < 0.25:
            vertical_strips += 1
            if nw < 0.05 and nh > 0.30 and kind in {"caption", "heading"}:
                extreme_single_strips += 1
        elif nw > 1.5 * nh:
            normal_horiz += 1

    if vertical_strips >= 2 and vertical_strips > normal_horiz:
        return True
    if extreme_single_strips >= 1 and normal_horiz == 0:
        return True

    if anchor_boxes and visual_boxes:
        orig_score = _norm_anchor_match_score(visual_boxes, anchor_boxes)
        swapped_boxes = [
            sb for b in visual_boxes if (sb := transpose_bbox_coords(b, width, height)) is not None
        ]
        swap_score = _norm_anchor_match_score(swapped_boxes, anchor_boxes)
        if swap_score >= orig_score + 0.20 and swap_score >= 0.30:
            return True

    return False


def repair_transposed_parsed_page(
    page: ParsedPage,
    *,
    anchor_boxes: list[RectTuple] | None = None,
) -> ParsedPage:
    """Fix `[ymin, xmin, ymax, xmax]` transposed bounding boxes on a ParsedPage if detected."""
    text_items = [(b.kind, b.text, b.bbox) for b in page.blocks]
    visual_boxes = [
        b for b in [*(f.bbox for f in page.figures), *(t.bbox for t in page.tables)] if b
    ]
    if not is_page_bboxes_transposed(
        width=page.width,
        height=page.height,
        text_items=text_items,
        visual_boxes=visual_boxes,
        anchor_boxes=anchor_boxes,
    ):
        return page

    return ParsedPage(
        index=page.index,
        width=page.width,
        height=page.height,
        blocks=[
            PageBlock(
                text=b.text,
                kind=b.kind,
                bbox=transpose_bbox_coords(b.bbox, page.width, page.height) if b.bbox else None,
            )
            for b in page.blocks
        ],
        tables=[
            PageTable(
                rows=t.rows,
                caption=t.caption,
                bbox=transpose_bbox_coords(t.bbox, page.width, page.height) if t.bbox else None,
            )
            for t in page.tables
        ],
        figures=[
            PageFigure(
                caption=f.caption,
                bbox=transpose_bbox_coords(f.bbox, page.width, page.height) if f.bbox else None,
            )
            for f in page.figures
        ],
    )


def repair_transposed_structure_page(
    page_obj: dict[str, Any],
    *,
    anchor_boxes: list[RectTuple] | None = None,
) -> dict[str, Any]:
    """Repair transposed bboxes in an existing serialized `structure-*.json` page dict at read time."""
    pw = float(page_obj.get("width") or 612.0)
    ph = float(page_obj.get("height") or 792.0)
    text_items: list[tuple[str, str, RectDict | None]] = []
    for layer in page_obj.get("text_layers") or []:
        if not isinstance(layer, dict):
            continue
        layer_text = layer.get("text")
        if not isinstance(layer_text, str):
            continue
        for unit in layer.get("units") or []:
            if not isinstance(unit, dict):
                continue
            start, end = unit.get("start"), unit.get("end")
            if (
                isinstance(start, int)
                and isinstance(end, int)
                and 0 <= start < end <= len(layer_text)
            ):
                kind = str(unit.get("block_kind") or unit.get("kind") or "paragraph").lower()
                text_items.append((kind, layer_text[start:end], unit.get("bbox")))

    visual_boxes: list[RectDict] = [
        item["bbox"]
        for item in (*(page_obj.get("figures") or []), *(page_obj.get("tables") or []))
        if isinstance(item, dict) and isinstance(item.get("bbox"), dict)
    ]

    if not is_page_bboxes_transposed(
        width=pw,
        height=ph,
        text_items=text_items,
        visual_boxes=visual_boxes,
        anchor_boxes=anchor_boxes,
    ):
        return page_obj

    repaired_layers: list[dict[str, Any]] = []
    for layer in page_obj.get("text_layers") or []:
        if not isinstance(layer, dict):
            continue
        repaired_units = []
        for unit in layer.get("units") or []:
            if not isinstance(unit, dict):
                continue
            bbox = unit.get("bbox")
            repaired_units.append(
                {
                    **unit,
                    "bbox": transpose_bbox_coords(bbox, pw, ph) if isinstance(bbox, dict) else bbox,
                }
            )
        repaired_layers.append({**layer, "units": repaired_units})

    repaired_figs = [
        {
            **fig,
            "bbox": (
                transpose_bbox_coords(fig["bbox"], pw, ph)
                if isinstance(fig.get("bbox"), dict)
                else fig.get("bbox")
            ),
        }
        for fig in (page_obj.get("figures") or [])
        if isinstance(fig, dict)
    ]
    repaired_tbls = [
        {
            **tbl,
            "bbox": (
                transpose_bbox_coords(tbl["bbox"], pw, ph)
                if isinstance(tbl.get("bbox"), dict)
                else tbl.get("bbox")
            ),
        }
        for tbl in (page_obj.get("tables") or [])
        if isinstance(tbl, dict)
    ]
    return {
        **page_obj,
        "text_layers": repaired_layers,
        "figures": repaired_figs,
        "tables": repaired_tbls,
    }


def assess_material_bbox_quality(
    bbox: RectDict | None,
    *,
    kind: str,
    page_w: float,
    page_h: float,
    caption_rects: list[RectTuple] | None = None,
    anchor_boxes: list[RectTuple] | None = None,
) -> tuple[bool, list[str]]:
    """Return `(is_suspicious, reasons)` for one extracted figure/table bbox."""
    t = to_rect_tuple(bbox)
    if t is None:
        return True, ["missing"]
    x0, y0, x1, y1 = t
    bw = x1 - x0
    bh = y1 - y0
    reasons: list[str] = []
    if bw < 36.0 or bh < 22.0:
        reasons.append("too_small")
    aspect = bw / max(bh, 1.0)
    if kind in {"figure", "table"} and (aspect < 0.25 or aspect > 6.5):
        reasons.append("aspect_extreme")
    for cx0, cy0, cx1, cy1 in caption_rects or []:
        c_mid = (cy0 + cy1) * 0.5
        horiz = max(0.0, min(x1, cx1) - max(x0, cx0)) / max(min(bw, cx1 - cx0), 1.0)
        if horiz >= 0.35 and y0 < cy0 - 6.0 and y1 > cy1 + 6.0 and y0 < c_mid < y1:
            reasons.append("crosses_caption")
            break
    if anchor_boxes and bbox is not None:
        anchor_dicts = [{"x0": a[0], "y0": a[1], "x1": a[2], "y1": a[3]} for a in anchor_boxes]
        best_iou = max((bbox_iou(bbox, ad) for ad in anchor_dicts), default=0.0)
        if best_iou < 0.38:
            reasons.append("anchor_mismatch")
    return bool(reasons), reasons


def snap_bbox_to_pdf_anchors(
    bbox: RectDict | None,
    page_anchors: dict[str, Any],
    *,
    kind: str,
) -> tuple[RectDict | None, bool]:
    """Snap a candidate bbox cleanly to deterministic PDF graphic/table clusters without crossing captions."""
    pw = float(page_anchors.get("width") or 612.0)
    ph = float(page_anchors.get("height") or 792.0)
    if kind == "figure":
        matched_list = page_anchors.get("figures") or []
        clusters: list[RectTuple] = list(page_anchors.get("graphic_clusters") or [])
    elif kind == "table":
        matched_list = page_anchors.get("tables") or []
        clusters = list(page_anchors.get("table_clusters") or [])
    else:
        matched_list = []
        clusters = []
    for item in matched_list:
        ib = to_rect_tuple(item.get("bbox"))
        if ib is not None:
            clusters.append(ib)

    all_caps: list[RectTuple] = [
        cap["rect"]
        for cap in (
            *(page_anchors.get("fig_captions") or []),
            *(page_anchors.get("tbl_captions") or []),
        )
        if isinstance(cap, dict) and isinstance(cap.get("rect"), tuple)
    ]

    if bbox is None:
        return None, False

    best_cluster: RectDict | None = None
    best_score = 0.0
    for c in clusters:
        cd = {"x0": c[0], "y0": c[1], "x1": c[2], "y1": c[3]}
        iou = bbox_iou(bbox, cd)
        contain = max(bbox_containment(bbox, cd), bbox_containment(cd, bbox))
        score = max(iou, contain * 0.85)
        if score > best_score:
            best_score = score
            best_cluster = cd

    snapped = False
    out = dict(bbox)
    if best_cluster is not None and best_score >= 0.38:
        out = {
            "x0": min(out["x0"], best_cluster["x0"])
            if abs(out["x0"] - best_cluster["x0"]) <= 36.0
            else best_cluster["x0"],
            "y0": min(out["y0"], best_cluster["y0"])
            if abs(out["y0"] - best_cluster["y0"]) <= 36.0
            else best_cluster["y0"],
            "x1": max(out["x1"], best_cluster["x1"])
            if abs(out["x1"] - best_cluster["x1"]) <= 36.0
            else best_cluster["x1"],
            "y1": max(out["y1"], best_cluster["y1"])
            if abs(out["y1"] - best_cluster["y1"]) <= 36.0
            else best_cluster["y1"],
        }
        if kind != "equation" and bbox_iou(bbox, best_cluster) < 0.65:
            out = dict(best_cluster)
        snapped = bbox_iou(bbox, out) < 0.995

    # Ensure box edges never swallow any caption text sitting at top/bottom edge.
    g_mid = (out["y0"] + out["y1"]) * 0.5
    bw = max(out["x1"] - out["x0"], 1.0)
    for cx0, cy0, cx1, cy1 in all_caps:
        horiz = max(0.0, min(out["x1"], cx1) - max(out["x0"], cx0)) / max(min(bw, cx1 - cx0), 1.0)
        if horiz < 0.25:
            continue
        c_mid = (cy0 + cy1) * 0.5
        if c_mid >= g_mid and cy0 < out["y1"] + 1.0 and cy0 - 2.0 > out["y0"] + 20.0:
            out["y1"] = min(out["y1"], cy0 - 2.0)
            snapped = True
        elif c_mid < g_mid and cy1 > out["y0"] - 1.0 and cy1 + 2.0 < out["y1"] - 20.0:
            out["y0"] = max(out["y0"], cy1 + 2.0)
            snapped = True

    validated = sanitize_bbox(out, pw, ph)
    return (validated or bbox), snapped


def _draw_rect_outline_rgb(
    buf: bytearray,
    *,
    width: int,
    height: int,
    channels: int,
    px0: int,
    py0: int,
    px1: int,
    py1: int,
    thickness: int = 3,
    rgb: tuple[int, int, int] = (220, 38, 38),
) -> None:
    """Paint a crisp rectangle outline onto a packed RGB buffer in pure Python (no Pillow)."""
    if channels < 3 or px1 <= px0 or py1 <= py0:
        return
    r_val, g_val, b_val = rgb
    for t in range(max(1, thickness)):
        top_y = max(0, min(height - 1, py0 + t))
        bot_y = max(0, min(height - 1, py1 - 1 - t))
        left_x = max(0, min(width - 1, px0 + t))
        right_x = max(0, min(width - 1, px1 - 1 - t))
        for x in range(max(0, px0), min(width, px1)):
            for y in (top_y, bot_y):
                off = (y * width + x) * channels
                buf[off] = r_val
                buf[off + 1] = g_val
                buf[off + 2] = b_val
        for y in range(max(0, py0), min(height, py1)):
            for x in (left_x, right_x):
                off = (y * width + x) * channels
                buf[off] = r_val
                buf[off + 1] = g_val
                buf[off + 2] = b_val


def render_verification_screenshots(
    pdf_path: Path,
    page_index: int,
    candidate_bbox: RectDict,
) -> tuple[bytes, bytes]:
    """Render `(full_page_with_red_candidate_png, zoomed_crop_with_context_png)` synchronously."""
    raw_buf, img_w, img_h, stride, channels, pw, ph = render_pdf_page_bitmap(
        pdf_path, page_index, scale=2.0, max_edge_px=MAX_VERIFY_EDGE_PX
    )
    packed_full, out_channels = pack_bitmap_region_rgb(
        raw_buf, stride=stride, channels=channels, px0=0, py0=0, px1=img_w, py1=img_h
    )
    overlay_buf = bytearray(packed_full)

    px0 = max(0, min(img_w - 2, int(round((candidate_bbox["x0"] / max(pw, 1.0)) * img_w))))
    py0 = max(0, min(img_h - 2, int(round((candidate_bbox["y0"] / max(ph, 1.0)) * img_h))))
    px1 = max(px0 + 2, min(img_w, int(round((candidate_bbox["x1"] / max(pw, 1.0)) * img_w))))
    py1 = max(py0 + 2, min(img_h, int(round((candidate_bbox["y1"] / max(ph, 1.0)) * img_h))))

    _draw_rect_outline_rgb(
        overlay_buf,
        width=img_w,
        height=img_h,
        channels=out_channels,
        px0=px0,
        py0=py0,
        px1=px1,
        py1=py1,
        thickness=3,
    )
    full_overlay_png = encode_png(bytes(overlay_buf), img_w, img_h, channels=out_channels)

    # Render a higher-resolution zoomed crop with context padding when the candidate box
    # is small on the 2x overview so axis ticks and legends stay crisp for VLM verification.
    pad_px = 14
    if max(px1 - px0, py1 - py0) < 480:
        hi_buf, hi_w, hi_h, hi_stride, hi_ch, _, _ = render_pdf_page_bitmap(
            pdf_path, page_index, scale=3.0, max_edge_px=2400
        )
        hx0 = max(0, min(hi_w - 2, int(round((candidate_bbox["x0"] / max(pw, 1.0)) * hi_w))))
        hy0 = max(0, min(hi_h - 2, int(round((candidate_bbox["y0"] / max(ph, 1.0)) * hi_h))))
        hx1 = max(hx0 + 2, min(hi_w, int(round((candidate_bbox["x1"] / max(pw, 1.0)) * hi_w))))
        hy1 = max(hy0 + 2, min(hi_h, int(round((candidate_bbox["y1"] / max(ph, 1.0)) * hi_h))))
        cx0 = max(0, hx0 - pad_px)
        cy0 = max(0, hy0 - pad_px)
        cx1 = min(hi_w, hx1 + pad_px, cx0 + MAX_CROP_VERIFY_EDGE_PX)
        cy1 = min(hi_h, hy1 + pad_px, cy0 + MAX_CROP_VERIFY_EDGE_PX)
        crop_packed, crop_channels = pack_bitmap_region_rgb(
            hi_buf, stride=hi_stride, channels=hi_ch, px0=cx0, py0=cy0, px1=cx1, py1=cy1
        )
    else:
        cx0 = max(0, px0 - pad_px)
        cy0 = max(0, py0 - pad_px)
        cx1 = min(img_w, px1 + pad_px)
        cy1 = min(img_h, py1 + pad_px)
        crop_packed, crop_channels = pack_bitmap_region_rgb(
            raw_buf, stride=stride, channels=channels, px0=cx0, py0=cy0, px1=cx1, py1=cy1
        )
    crop_png = encode_png(crop_packed, max(1, cx1 - cx0), max(1, cy1 - cy0), channels=crop_channels)
    return full_overlay_png, crop_png


def _match_anchor_for_item(
    anchors: dict[str, Any],
    *,
    kind: str,
    label: str,
    seed_bbox: RectDict | None,
) -> dict[str, Any] | None:
    """Find the best matching deterministic anchor item on the page by label number or geometry."""
    if kind == "figure":
        candidates: list[dict[str, Any]] = list(anchors.get("figures") or [])
    elif kind == "table":
        candidates = list(anchors.get("tables") or [])
    else:
        candidates = []
    if not candidates:
        return None
    norm_label = label.strip().lower()
    num_m = re.search(r"(\d+[a-z]?)", norm_label)
    want_num = num_m.group(1).lower() if num_m else ""
    want_cont = "续" in norm_label or "cont" in norm_label
    if want_num:
        target_key = f"{want_num}-cont" if want_cont else want_num
        for cand in candidates:
            if str(cand.get("number") or "").lower() == target_key:
                return cand
        for cand in candidates:
            if str(cand.get("base_number") or "").lower() == want_num and (
                not want_cont or "cont" in str(cand.get("number") or "").lower()
            ):
                return cand
    if seed_bbox is not None:
        best: dict[str, Any] | None = None
        best_score = 0.0
        for cand in candidates:
            score = max(
                bbox_iou(seed_bbox, cand.get("bbox")),
                bbox_containment(seed_bbox, cand.get("bbox")) * 0.85,
            )
            if score > best_score:
                best_score = score
                best = cand
        if best is not None and best_score >= 0.20:
            return best
    if len(candidates) == 1 and kind != "equation":
        return candidates[0]
    return None


def _parse_verify_json(raw_text: str) -> dict[str, Any] | None:
    stripped = raw_text.strip()
    if not stripped:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL | re.IGNORECASE)
    cand = fenced.group(1).strip() if fenced else stripped
    start = cand.find("{")
    end = cand.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cand[start : end + 1], strict=False)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def refine_material_bbox_loop(
    *,
    pdf_path: Path,
    page_index: int,
    kind: str,
    seed_bbox: RectDict | None = None,
    label: str = "",
    title: str = "",
    settings_values: dict[str, Any] | None = None,
    max_rounds: int = 2,
    model_override: Any = None,
    is_cancelled: Callable[[], bool] | None = None,
    on_cancel_error: Callable[[], Exception] | None = None,
) -> dict[str, Any]:
    """Bounded tool-grounded + VLM crop-screenshot verification loop (`<= max_rounds` VLM calls).

    Step 0 runs deterministic PDF native anchor grounding (`extract_pdf_page_anchors`).
    If a VLM is configured (or `model_override` provided), executes at most `max_rounds`
    crop-screenshot verification rounds passing both the red-boxed full page and crop PNG.
    Gracefully falls back to deterministic PDF anchor snapping if VLM is unconfigured.
    """
    if is_cancelled and is_cancelled():
        raise (on_cancel_error() if on_cancel_error else asyncio.CancelledError())

    try:
        anchors = await asyncio.to_thread(extract_pdf_page_anchors, pdf_path, page_index)
    except Exception:
        anchors = {}
    pw = float(anchors.get("width") or 612.0)
    ph = float(anchors.get("height") or 792.0)
    all_cap_rects: list[RectTuple] = [
        c["rect"]
        for c in (*(anchors.get("fig_captions") or []), *(anchors.get("tbl_captions") or []))
        if isinstance(c, dict) and isinstance(c.get("rect"), tuple)
    ]

    matched_anchor = _match_anchor_for_item(anchors, kind=kind, label=label, seed_bbox=seed_bbox)
    anchor_bbox = to_rect_tuple(matched_anchor.get("bbox")) if matched_anchor else None
    anchor_dict = (
        {"x0": anchor_bbox[0], "y0": anchor_bbox[1], "x1": anchor_bbox[2], "y1": anchor_bbox[3]}
        if anchor_bbox
        else None
    )

    clean_seed = sanitize_bbox(seed_bbox, pw, ph) if seed_bbox else None
    candidate = anchor_dict or clean_seed
    best_label = str(matched_anchor.get("label") or "").strip() if matched_anchor else ""
    best_title = str(matched_anchor.get("caption") or "").strip() if matched_anchor else ""
    if candidate is not None and clean_seed is not None and anchor_dict is not None:
        # Check if seed was transposed or obviously worse than deterministic anchor
        suspicious_seed, _ = assess_material_bbox_quality(
            clean_seed,
            kind=kind,
            page_w=pw,
            page_h=ph,
            caption_rects=all_cap_rects,
            anchor_boxes=[anchor_bbox] if anchor_bbox else None,
        )
        if not suspicious_seed and bbox_iou(clean_seed, anchor_dict) >= 0.45:
            snapped, _ = snap_bbox_to_pdf_anchors(clean_seed, anchors, kind=kind)
            candidate = snapped or anchor_dict
        else:
            candidate = anchor_dict
    elif candidate is not None:
        snapped, _ = snap_bbox_to_pdf_anchors(candidate, anchors, kind=kind)
        candidate = snapped or candidate

    if candidate is None:
        # Safe center default only when neither seed nor anchor exists so VLM has a starter box to refine.
        candidate = {
            "x0": round(pw * 0.1, 2),
            "y0": round(ph * 0.15, 2),
            "x1": round(pw * 0.9, 2),
            "y1": round(ph * 0.65, 2),
        }

    cfg = settings_values or {}
    model = model_override
    http_client = None
    iterations = 0
    reason = ""
    try:
        if model is None:
            try:
                resolved = resolve_role_model_config(cfg, "vlm")
                model, http_client, _ = build_pydantic_ai_model(
                    provider=resolved["provider"],
                    model_name=resolved["model_name"],
                    base_url=resolved["base_url"],
                    timeout=min(max(int(resolved["timeout"]), 15), 90),
                    use_proxy=bool(resolved["use_proxy"]),
                    scope="vlm",
                    role="vlm",
                    profile_id=resolved.get("profile_id"),
                )
            except AIProviderError:
                model = None

        if model is None:
            return {
                "bbox": candidate,
                "label": best_label or label,
                "title": best_title or title,
                "method": "pdf_anchor" if matched_anchor else "snap_only",
                "iterations": 0,
                "reason": "使用 PDF 原生图元与题注锚点精准对齐"
                if matched_anchor
                else "已完成局部边界贴合",
                "page_width": pw,
                "page_height": ph,
            }

        bounded_rounds = max(1, min(int(max_rounds), 3))
        anchor_hint = ""
        if matched_anchor and anchor_dict:
            anchor_hint = (
                f"\nDeterministic PDF native graphic/table anchor for '{matched_anchor.get('label')}': "
                f"bbox_1000={[round(anchor_dict['x0'] * 1000 / pw), round(anchor_dict['y0'] * 1000 / ph), round(anchor_dict['x1'] * 1000 / pw), round(anchor_dict['y1'] * 1000 / ph)]}."
            )

        agent = Agent(
            model,
            instructions=VLM_BBOX_REFINE_PROMPT,
            model_settings=ModelSettings(temperature=0.0, max_tokens=512),
            retries=1,
        )
        for round_idx in range(1, bounded_rounds + 1):
            if is_cancelled and is_cancelled():
                raise (on_cancel_error() if on_cancel_error else asyncio.CancelledError())
            iterations = round_idx
            overlay_png, crop_png = await asyncio.to_thread(
                render_verification_screenshots, pdf_path, page_index, candidate
            )
            cur_1000 = [
                round((candidate["x0"] / max(pw, 1.0)) * 1000),
                round((candidate["y0"] / max(ph, 1.0)) * 1000),
                round((candidate["x1"] / max(pw, 1.0)) * 1000),
                round((candidate["y1"] / max(ph, 1.0)) * 1000),
            ]
            prompt_text = (
                f"Verify bounding box (round {round_idx}/{bounded_rounds}) for {kind} "
                f"'{best_label or label}' on page {page_index + 1}.\n"
                f"Current candidate bbox_1000 = {cur_1000}."
                f"{anchor_hint}\n"
                "Image 1 shows the full page with the RED candidate rectangle. "
                "Image 2 shows the tight crop inside/around that candidate rectangle.\n"
                "If complete and clean, return verdict='accept'; otherwise return verdict='refine' with corrected bbox_1000."
            )
            raw_out = await run_agent_with_stream_retry(
                agent,
                [
                    prompt_text,
                    BinaryContent(data=overlay_png, media_type="image/png"),
                    BinaryContent(data=crop_png, media_type="image/png"),
                ],
                max_attempts=2,
                is_cancelled=is_cancelled,
                on_cancel_error=on_cancel_error,
            )
            parsed = _parse_verify_json(str(raw_out or ""))
            if not parsed:
                break
            reason = str(parsed.get("reason") or reason).strip()
            if isinstance(parsed.get("label"), str) and parsed["label"].strip():
                best_label = parsed["label"].strip()
            if isinstance(parsed.get("caption"), str) and parsed["caption"].strip():
                best_title = parsed["caption"].strip()

            raw_bbox = bbox_from_norm1000(parsed.get("bbox_1000"), pw, ph)
            verdict = str(parsed.get("verdict") or "").strip().lower()
            if raw_bbox is None:
                if verdict == "accept":
                    break
                continue

            # Guard against single-box [ymin, xmin, ymax, xmax] swap on VLM refinement output.
            raw_t = to_rect_tuple(raw_bbox)
            if raw_t is not None and anchor_dict is not None:
                swapped = transpose_bbox_coords(raw_bbox, pw, ph)
                if (
                    swapped
                    and bbox_iou(swapped, anchor_dict) > bbox_iou(raw_bbox, anchor_dict) + 0.25
                ):
                    raw_bbox = swapped
            elif raw_t is not None and kind in {"figure", "table"}:
                bw_r, bh_r = raw_t[2] - raw_t[0], raw_t[3] - raw_t[1]
                if bw_r / max(bh_r, 1.0) < 0.25:
                    swapped = transpose_bbox_coords(raw_bbox, pw, ph)
                    if swapped:
                        raw_bbox = swapped

            snapped_next, _ = snap_bbox_to_pdf_anchors(raw_bbox, anchors, kind=kind)
            next_bbox = snapped_next or raw_bbox
            converged = bbox_iou(candidate, next_bbox) >= 0.93
            candidate = next_bbox
            if verdict == "accept" or converged:
                break
    finally:
        if http_client is not None:
            await http_client.aclose()

    return {
        "bbox": candidate,
        "label": best_label or label,
        "title": best_title or title,
        "method": "vlm_verify_loop" if iterations > 0 else "pdf_anchor",
        "iterations": iterations,
        "reason": reason or "已完成截屏视觉校验与 PDF 锚点贴合",
        "page_width": pw,
        "page_height": ph,
    }
