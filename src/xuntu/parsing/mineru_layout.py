"""Decode the verified MinerU 3.4.4 middle/layout JSON as optional machine text.

This is separate from canonical content-list sources. Locations describe a whole
span, never individual characters or verified OCR. The caller must verify that
the supplied bytes belong to the named archive and that page geometry comes from
the PDF whose SHA-256 is supplied. This pure module cannot prove file membership.

Only the observed 3.4.4 contract is supported. Versioned upstream reference:
https://github.com/opendatalab/MinerU/blob/mineru-3.4.5-released/docs/en/reference/output_files.md
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass

MAX_LAYOUT_BYTES = 32 * 1024 * 1024
MAX_PAGES = 400
MAX_BLOCKS = 50_000
MAX_LINES = 100_000
MAX_SPANS = 200_000
MAX_TEXT_CHARACTERS = 5_000_000
MAX_SPAN_CHARACTERS = 100_000
MAX_JSON_NODES = 1_000_000
MAX_JSON_DEPTH = 64
MAX_BLOCK_DEPTH = 8
SPAN_TYPES = frozenset({"text", "image", "chart", "table", "inline_equation", "interline_equation"})


class MinerULayoutError(ValueError):
    """Layout bytes or supplied geometry do not satisfy the supported contract."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise MinerULayoutError(message)


def _number(value: object, description: str) -> float:
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    _require(valid, f"MinerU layout {description} 必须是有限数值")
    return float(value)


def _rectangle(value: object, description: str) -> list[float]:
    _require(isinstance(value, list) and len(value) == 4, f"MinerU layout {description} 矩形无效")
    rectangle = [_number(item, description) for item in value]
    _require(
        rectangle[0] < rectangle[2] and rectangle[1] < rectangle[3],
        f"MinerU layout {description} 必须具有正面积",
    )
    return rectangle


def _sha(value: str, description: str) -> str:
    _require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
        f"MinerU layout {description} SHA-256 无效",
    )
    return value


def _member(value: str) -> str:
    _require(
        isinstance(value, str)
        and 0 < len(value) <= 1024
        and value.endswith(".json")
        and "\\" not in value
        and ":" not in value
        and not any(ord(char) < 32 for char in value)
        and all(part not in {"", ".", ".."} for part in value.split("/")),
        "MinerU layout 成员路径无效",
    )
    return value


def _decode(raw: bytes) -> dict:
    _require(
        isinstance(raw, bytes) and 0 < len(raw) <= MAX_LAYOUT_BYTES,
        "MinerU layout 字节为空或超过大小限制",
    )

    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "MinerU layout JSON 字段重复")
            result[key] = value
        return result

    def invalid_constant(_):
        raise MinerULayoutError("MinerU layout JSON 不允许非有限数值")

    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid_constant
        )
    except (ValueError, UnicodeError, RecursionError) as error:
        if isinstance(error, MinerULayoutError):
            raise
        raise MinerULayoutError("MinerU layout 不是有效 UTF-8 JSON") from error
    _require(isinstance(value, dict), "MinerU layout 顶层必须是对象")
    pending = [(value, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        _require(
            count <= MAX_JSON_NODES and depth <= MAX_JSON_DEPTH, "MinerU layout JSON 结构超过限制"
        )
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, float):
            _number(item, "JSON 数值")
        elif isinstance(item, str):
            _require(
                not any(0xD800 <= ord(char) <= 0xDFFF for char in item),
                "MinerU layout JSON 包含无效 Unicode 字符",
            )
    return value


def _geometry(page: dict, layout_size: list[float]) -> tuple[float, float, str | None]:
    _require(isinstance(page, dict), "原 PDF 页信息无效")
    width = _number(page.get("width"), "PDF width")
    height = _number(page.get("height"), "PDF height")
    _require(
        width > 0 and height > 0 and type(page.get("rotation")) is int, "原 PDF 尺寸或旋转信息无效"
    )
    if not all(key in page for key in ("media_box", "crop_box", "user_unit")):
        return width, height, "missing_pdf_geometry"
    media = _rectangle(page["media_box"], "PDF MediaBox")
    crop = _rectangle(page["crop_box"], "PDF CropBox")
    unit = _number(page["user_unit"], "PDF UserUnit")
    _require(unit > 0, "原 PDF UserUnit 必须大于零")
    if page["rotation"] != 0:
        return width, height, "rotated_pdf_page"
    if unit != 1:
        return width, height, "unsupported_pdf_user_unit"
    if media != [0, 0, width, height]:
        return width, height, "unsupported_pdf_media_box"
    if crop != media:
        return width, height, "cropped_pdf_page"
    if layout_size != [width, height]:
        return width, height, "layout_page_size_mismatch"
    return width, height, None


@dataclass
class _Budget:
    blocks: int = 0
    lines: int = 0
    spans: int = 0
    characters: int = 0

    def add(self, field: str, limit: int, count: int = 1) -> None:
        value = getattr(self, field) + count
        _require(value <= limit, "MinerU layout 条目或文字数量超过限制")
        setattr(self, field, value)


def _list(value: object, description: str) -> list:
    _require(isinstance(value, list), f"MinerU layout {description} 必须是数组")
    return value


def _page_spans(
    page: dict, pointer: str, width: float, height: float, budget: _Budget, provenance: dict
) -> tuple[list[dict], str | None, int, int]:
    spans, unsupported = [], None
    ignored = blank = 0

    def angle(node):
        nonlocal unsupported
        if "angle" in node:
            value = _number(node["angle"], "angle")
            if value != 0:
                unsupported = unsupported or "rotated_layout_content"

    def block(node, path, depth):
        nonlocal unsupported, ignored, blank
        budget.add("blocks", MAX_BLOCKS)
        _require(
            depth <= MAX_BLOCK_DEPTH and isinstance(node, dict),
            "MinerU layout 块结构无效或嵌套过深",
        )
        _require(
            isinstance(node.get("type"), str) and 0 < len(node["type"]) <= 100,
            "MinerU layout 块类型无效",
        )
        _rectangle(node.get("bbox"), "block bbox")
        angle(node)
        children = _list(node.get("blocks", []), "blocks")
        lines = _list(node.get("lines", []), "lines")
        _require(not (children and lines), "MinerU layout 块同时包含子块与文字行")
        for index, child in enumerate(children):
            block(child, f"{path}/blocks/{index}", depth + 1)
        for line_index, line in enumerate(lines):
            budget.add("lines", MAX_LINES)
            _require(isinstance(line, dict), "MinerU layout 行结构无效")
            _rectangle(line.get("bbox"), "line bbox")
            angle(line)
            for span_index, span in enumerate(_list(line.get("spans"), "spans")):
                budget.add("spans", MAX_SPANS)
                _require(
                    isinstance(span, dict)
                    and isinstance(span.get("type"), str)
                    and span["type"] in SPAN_TYPES,
                    "MinerU layout span 类型无效或不支持",
                )
                bbox = _rectangle(span.get("bbox"), "span bbox")
                angle(span)
                score = span.get("score")
                if score is not None:
                    score = _number(score, "score")
                    _require(0 <= score <= 1, "MinerU layout 原始 score 超出范围")
                if span["type"] != "text":
                    ignored += 1
                    continue
                text = span.get("content")
                _require(
                    isinstance(text, str) and len(text) <= MAX_SPAN_CHARACTERS,
                    "MinerU layout 文字 span 内容无效或过长",
                )
                budget.add("characters", MAX_TEXT_CHARACTERS, len(text))
                if not text.strip():
                    blank += 1
                    continue
                x0, y0, x1, y1 = bbox
                if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                    unsupported = unsupported or "text_span_outside_page"
                source = {
                    **provenance,
                    "json_pointer": f"{path}/lines/{line_index}/spans/{span_index}",
                    "span_type": "text",
                    "raw_score": score,
                }
                identity = json.dumps(source, sort_keys=True, ensure_ascii=False).encode("utf-8")
                spans.append(
                    {
                        "id": "mineru-layout:" + hashlib.sha256(identity).hexdigest(),
                        "kind": "machine_text",
                        "text": text,
                        "bbox": bbox,
                        "pdf_rect": [x0, height - y1, x1, height - y0],
                        "location_precision": "layout_span",
                        "provenance": source,
                    }
                )

    for index, node in enumerate(_list(page.get("para_blocks"), "para_blocks")):
        block(node, f"{pointer}/para_blocks/{index}", 0)
    return spans, unsupported, ignored, blank


def parse_layout(
    layout: bytes, pdf_info: dict, *, member: str, archive_sha256: str, source_sha256: str
) -> dict:
    """Return supported pages' machine spans without filesystem or network access.

    Existing width/height/rotation-only PDF metadata is insufficient: each page
    also needs media_box, crop_box and user_unit read from the verified PDF.
    Unsupported pages expose no overlay spans. Text is neither corrected nor
    joined; visual/table/formula spans never become invented selectable text.
    """
    member = _member(member)
    archive_sha256 = _sha(archive_sha256, "archive")
    source_sha256 = _sha(source_sha256, "source")
    value = _decode(layout)
    _require(value.get("_version_name") == "3.4.4", "MinerU layout 仅支持已核对的 3.4.4 合同")
    _require(
        isinstance(value.get("_backend"), str)
        and value["_backend"] in {"hybrid", "pipeline", "vlm"},
        "MinerU layout backend 不支持",
    )
    _require(
        "_ocr_enable" not in value or type(value["_ocr_enable"]) is bool,
        "MinerU layout OCR 开关信息无效",
    )
    original_pages = pdf_info.get("pages") if isinstance(pdf_info, dict) else None
    _require(
        isinstance(original_pages, list) and 1 <= len(original_pages) <= MAX_PAGES,
        "原 PDF 页列表无效或超出限制",
    )
    pages = _list(value.get("pdf_info"), "pdf_info")
    _require(len(pages) == len(original_pages), "MinerU layout 页数与原 PDF 不匹配")
    layout_sha = hashlib.sha256(layout).hexdigest()
    provenance = {
        "source_sha256": source_sha256,
        "archive_sha256": archive_sha256,
        "layout_member": member,
        "layout_sha256": layout_sha,
    }
    result, seen, budget = [], set(), _Budget()
    for ordinal, page in enumerate(pages):
        _require(isinstance(page, dict), "MinerU layout 页面结构无效")
        index = page.get("page_idx")
        _require(
            type(index) is int and 0 <= index < len(pages) and index not in seen,
            "MinerU layout 页索引无效或重复",
        )
        seen.add(index)
        size = _list(page.get("page_size"), "page_size")
        _require(len(size) == 2, "MinerU layout 页面尺寸无效")
        size = [_number(item, "page_size") for item in size]
        _require(all(item > 0 for item in size), "MinerU layout 页面尺寸必须大于零")
        width, height, reason = _geometry(original_pages[index], size)
        spans, span_reason, ignored, blank = _page_spans(
            page, f"/pdf_info/{ordinal}", size[0], size[1], budget, provenance
        )
        reason = reason or span_reason
        result.append(
            {
                "page_index": index,
                "width": width,
                "height": height,
                "layout_size": size,
                "status": "unsupported" if reason else "supported",
                "reason": reason,
                "spans": [] if reason else spans,
                "text_span_count": len(spans),
                "ignored_non_text_spans": ignored,
                "blank_text_spans": blank,
            }
        )
    return {
        "schema": "mineru-layout@1",
        "provider": "mineru",
        "origin": "machine",
        **provenance,
        "mineru_version": value["_version_name"],
        "backend": value["_backend"],
        "ocr_enabled": value.get("_ocr_enable"),
        "content_scope": "para_blocks_only",
        "coordinates": {"bbox": "layout_points_top_left", "pdf_rect": "pdf_user_space_bottom_left"},
        "location_precision": "layout_span",
        "score_semantics": "uninterpreted_provider_score_not_correctness_confidence",
        "pages": sorted(result, key=lambda page: page["page_index"]),
        "span_count": sum(len(page["spans"]) for page in result),
    }
