"""Multi-format Object Canvas & Rich Illustrated Report Exporter.

Exports a paper's Object Canvas (or a zero-friction synthesized board from saved
reading guides, highlights, and region/material boxes) into:
1. Obsidian JSON Canvas 1.0 (`.canvas`) and ZIP bundle (`.canvas` + `.md` + `assets/*.png`)
2. Pure-stdlib Office Open XML Word report (`.docx` with inline `wp:inline` / `a:blip` PNGs)
3. Self-contained print-friendly HTML5 report (`.html` with inline base64 PNGs & SVG diagram)

Security & provenance invariants:
- Never follows symlinks outside `data_root` or `paper_dir`.
- Verifies PDF SHA-256 (`open_verified_pdf`) or web snapshot SHA-256 (`load_verified_web_snapshot`).
- Strictly escapes all paper/user strings in HTML, SVG, OOXML, and YAML outputs (zero XSS/XXE).
- Every quote, locator, and cropped figure traces directly to verified local paper data.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import math
import re
import sqlite3
import struct
import zipfile
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape as sax_escape

from xuntu.core.locale import language_tag, tr
from xuntu.knowledge.workbench_store import WorkbenchStore, snapshot_id_for
from xuntu.library.paper_store import SourceIntegrityError, open_verified_pdf
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.source_builder import (
    encode_png,
    pack_bitmap_region_rgb,
    render_pdf_page_bitmap,
)
from xuntu.parsing.vlm_bbox_loop import topleft_to_bottomleft_list
from xuntu.parsing.web_snapshot import (
    ALLOWED_IMAGE_TYPES,
    MAX_IMAGE_BYTES,
    WebSnapshotError,
    block_searchable_text,
    load_verified_web_snapshot,
)
from xuntu.reader import pdf_annotations
from xuntu.reader.annotations import LOCK
from xuntu.reader.figure_editor import MAX_CROP_RENDER_EDGE_PX, render_pdf_region_crop_png

CanvasSide = Literal["top", "right", "bottom", "left"]
VALID_SIDES: frozenset[str] = frozenset({"top", "right", "bottom", "left"})
PAPER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
ASSET_NAME_RE = re.compile(r"^([0-9a-f]{64})\.(png|jpg|webp|gif)$")
HEX6_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
HEX3_COLOR_RE = re.compile(r"^#([0-9a-fA-F])([0-9a-fA-F])([0-9a-fA-F])$")
WINDOWS_RESERVED_STEMS = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
# Illegal XML 1.0 characters (excluding \t, \n, \r).
ILLEGAL_XML_CHARS_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

RELATION_LABELS: dict[str, str] = {
    "supports": "支持论点",
    "illustrates": "解释方法",
    "defines": "定义组成",
    "context": "提供背景",
    "limits": "限定结论",
    "premise": "成立前提",
    "compares": "比较论点",
    "alternative": "替代解释",
    "tests": "检验论点",
    "leads_to": "统领论点",
    "evidence": "原文证据",
}
ARGUMENT_NOTE_LABELS: dict[str, str] = {
    "reason": "论证依据",
    "premises": "成立前提",
    "boundaries": "适用边界",
    "alternatives": "替代解释",
    "tests": "待做检验",
}
ARGUMENT_NOTE_RELATIONS: dict[str, str] = {
    "reason": "supports",
    "premises": "premise",
    "boundaries": "limits",
    "alternatives": "alternative",
    "tests": "tests",
}
INBOX_KIND_LABELS: dict[str, str] = {
    "term": "术语 / 概念",
    "observation": "观察 / 数值",
    "question": "疑问 / 假设",
    "snippet": "原文摘记",
}
FRAMEWORK_LABELS: tuple[tuple[str, str], ...] = (
    ("problem", "研究问题"),
    ("gap", "现有缺口"),
    ("approach", "核心思路"),
    ("contribution", "主要贡献"),
)
CHECK_LABELS: tuple[tuple[str, str], ...] = (
    ("premises", "关键前提"),
    ("boundaries", "失效边界"),
    ("alternatives", "替代解释"),
    ("tests", "待做检验"),
)
PRESET_COLOR_HEX: dict[str, str] = {
    "1": "#ef4444",
    "2": "#f97316",
    "3": "#eab308",
    "4": "#22c55e",
    "5": "#06b6d4",
    "6": "#a855f7",
}
NAMED_CANVAS_COLORS: dict[str, str] = {
    "red": "1",
    "orange": "2",
    "amber": "2",
    "yellow": "3",
    "green": "4",
    "emerald": "4",
    "cyan": "5",
    "teal": "5",
    "purple": "6",
    "violet": "6",
    "blue": "#3b82f6",
    "indigo": "#6366f1",
    "slate": "#64748b",
    "gray": "#64748b",
}
EXT_TO_MIME: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}


class CanvasExportError(ValueError):
    """Raised when paper storage or snapshot verification fails during canvas export."""


class SymlinkEscapeError(CanvasExportError):
    """Raised when a symlink or path-escape attempt is detected inside `data_root`."""


@dataclass(frozen=True)
class ExportAsset:
    asset_id: str
    zip_rel_path: str
    docx_media_name: str
    mime_type: str
    ext: str
    data: bytes
    width_px: int
    height_px: int


@dataclass
class ExportNode:
    id: str
    kind: Literal["note", "material", "group"]
    x: int
    y: int
    width: int
    height: int
    title: str
    markdown: str = ""
    color: str | None = None
    material_kind: str | None = None
    tex: str = ""
    page: int | None = None
    quote: str = ""
    locator_label: str = ""
    asset: ExportAsset | None = None


@dataclass(frozen=True)
class ExportEdge:
    id: str
    from_node: str
    to_node: str
    from_side: CanvasSide | None = None
    to_side: CanvasSide | None = None
    kind: str = ""
    label: str = ""


@dataclass
class CanvasExportBundle:
    paper_id: str
    title: str
    authors: list[str]
    year: str
    sha256: str
    media_kind: Literal["pdf", "web"]
    origin_url: str = ""
    doi: str = ""
    arxiv_id: str = ""
    synthesized_fallback: bool = False
    nodes: list[ExportNode] = field(default_factory=list)
    edges: list[ExportEdge] = field(default_factory=list)
    assets: list[ExportAsset] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Path, Filename, and Escaping Safety Helpers
# ---------------------------------------------------------------------------


def _safe_subpath(root: Path, *parts: str) -> Path:
    """Resolve `root / parts` while rejecting symlinks on every path component."""
    if root.is_symlink():
        raise SymlinkEscapeError("数据根目录不允许使用符号链接")
    resolved_root = root.resolve()
    current = resolved_root
    for raw_part in parts:
        part = str(raw_part).strip()
        if not part or part in {".", ".."} or "/" in part or "\\" in part:
            raise SymlinkEscapeError("非法的子路径组件")
        current = current / part
        if current.is_symlink():
            raise SymlinkEscapeError("安全边界拦截：禁止跟随符号链接读取文件")
    resolved = current.resolve()
    if resolved != resolved_root and not resolved.is_relative_to(resolved_root):
        raise SymlinkEscapeError("安全边界拦截：路径越出允许的数据目录")
    return resolved


def _verified_paper_dir(data_root: Path, paper_id: str) -> Path:
    if not PAPER_ID_RE.fullmatch(paper_id):
        raise CanvasExportError("非法的文献标识")
    return _safe_subpath(data_root, paper_id)


def sanitize_export_filename(title: str, fallback: str = "paper") -> str:
    """Sanitize a human title into a cross-platform safe archive/attachment stem."""
    cleaned_chars = "".join(ch if ord(ch) >= 32 else " " for ch in str(title or ""))
    cleaned = re.sub(r'[<>:"/\\|?*]+', "-", cleaned_chars)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip(" .-_")
    if not cleaned or cleaned in {".", ".."} or cleaned.upper() in WINDOWS_RESERVED_STEMS:
        safe_fb = re.sub(r"[^A-Za-z0-9_-]+", "-", str(fallback or "paper")).strip("-")
        return safe_fb[:60] or "paper"
    return cleaned


def build_rfc5987_content_disposition(stem: str, ident: str, extension: str) -> str:
    """Return an ASCII-safe + RFC 5987 UTF-8 `Content-Disposition` header value."""
    ext = re.sub(r"[^A-Za-z0-9]+", "", extension.lstrip(".")).lower() or "bin"
    safe_utf8_stem = sanitize_export_filename(stem, fallback=ident)
    utf8_filename = f"{safe_utf8_stem}.{ext}"
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", safe_utf8_stem).strip(".-_")[:60]
    if not ascii_stem or ascii_stem.upper() in WINDOWS_RESERVED_STEMS:
        ascii_stem = re.sub(r"[^A-Za-z0-9_-]+", "-", ident).strip("-")[:48] or "paper"
    ascii_filename = f"{ascii_stem}.{ext}"
    encoded = quote(utf8_filename, safe="")
    return f"attachment; filename=\"{ascii_filename}\"; filename*=UTF-8''{encoded}"


def _xml_safe_text(value: Any) -> str:
    if value is None:
        return ""
    raw = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return ILLEGAL_XML_CHARS_RE.sub("", raw)


def _xml_escape(value: Any) -> str:
    return sax_escape(_xml_safe_text(value), {'"': "&quot;", "'": "&apos;"})


def _html_escape(value: Any) -> str:
    return html.escape(_xml_safe_text(value), quote=True)


def _yaml_quote(value: Any) -> str:
    escaped = (
        _xml_safe_text(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()
    )
    return f'"{escaped}"'


def _normalize_canvas_color(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val:
        return None
    if val in PRESET_COLOR_HEX:
        return val
    if HEX6_COLOR_RE.fullmatch(val):
        return val.lower()
    m3 = HEX3_COLOR_RE.fullmatch(val)
    if m3:
        r, g, b = m3.groups()
        return f"#{r}{r}{g}{g}{b}{b}".lower()
    mapped = NAMED_CANVAS_COLORS.get(val.lower())
    return mapped


def _css_hex_for_color(canvas_color: str | None, default: str = "#475569") -> str:
    if not canvas_color:
        return default
    if canvas_color in PRESET_COLOR_HEX:
        return PRESET_COLOR_HEX[canvas_color]
    if HEX6_COLOR_RE.fullmatch(canvas_color):
        return canvas_color.lower()
    return default


def _image_dimensions(data: bytes) -> tuple[int, int]:
    """Parse pixel width and height from PNG, GIF, JPEG, or WebP headers without Pillow."""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return int(w), int(h)
    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        if w > 0 and h > 0:
            return int(w), int(h)
    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return max(1, w), max(1, h)
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx = 2
        size = len(data)
        while idx + 9 < size:
            if data[idx] != 0xFF:
                idx += 1
                continue
            marker = data[idx + 1]
            if marker == 0xFF:
                idx += 1
                continue
            if marker in {
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            }:
                h, w = struct.unpack(">HH", data[idx + 5 : idx + 9])
                if w > 0 and h > 0:
                    return int(w), int(h)
                break
            if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
                idx += 2
                continue
            seg_len = struct.unpack(">H", data[idx + 2 : idx + 4])[0]
            if seg_len < 2:
                break
            idx += 2 + seg_len
    return 480, 320


# ---------------------------------------------------------------------------
# 1. Cropped Figure & Verified Web Asset Renderer Helpers
# ---------------------------------------------------------------------------


def render_pdf_crop_png(
    pdf_path: Path,
    page: int,
    rect: Sequence[float] | Mapping[str, float],
    *,
    scale: float = 3.0,
    origin: Literal["auto", "bottom_left", "top_left"] = "auto",
) -> bytes:
    """Render a 1-based PDF page region (`rect`) into crisp in-memory PNG bytes.

    Coordinate conventions match `src/xuntu/reader/figure_editor.py` 100%:
    - Bottom-left PDF-point rects `[x0, y0, x1, y1]` (e.g. `PdfPosition.rects` and
      `/pdf-crop` params) slice via `render_pdf_region_crop_png`.
    - Normalized `[0..1]` rects `[nx0, ny0, nx1, ny1]` (top-left by default, or
      `origin="bottom_left"`) and top-left `{"x0", "y0", "x1", "y1"}` dicts are
      projected accurately onto the rendered page bitmap.
    """
    if pdf_path.is_symlink():
        raise SymlinkEscapeError("安全边界拦截：PDF 原文不能为符号链接")
    if not pdf_path.is_file():
        raise CanvasExportError("PDF 原文文件不存在")
    if type(page) is not int or page < 1:
        raise ValueError("PDF 页码必须为大于等于 1 的整数")

    is_mapping = False
    if isinstance(rect, Mapping):
        is_mapping = True
        try:
            x0 = float(rect["x0"])
            y0 = float(rect["y0"])
            x1 = float(rect["x1"])
            y1 = float(rect["y1"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("裁切区域字典缺少有效坐标") from exc
    elif isinstance(rect, Sequence) and not isinstance(rect, (str, bytes)) and len(rect) == 4:
        try:
            x0, y0, x1, y1 = (float(v) for v in rect)
        except (TypeError, ValueError) as exc:
            raise ValueError("裁切区域坐标必须为 4 个数值") from exc
    else:
        raise ValueError("裁切区域格式无效，应为 [x0, y0, x1, y1]")

    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise ValueError("裁切区域包含非有限数值")
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁切区域无效（宽高必须大于 0）")

    is_normalized = (
        0.0 <= x0 < x1 <= 1.001 and 0.0 <= y0 < y1 <= 1.001 and (x1 <= 1.001 and y1 <= 1.001)
    )
    resolved_origin: Literal["bottom_left", "top_left"]
    if origin == "auto":
        if is_mapping or is_normalized:
            resolved_origin = "top_left"
        else:
            resolved_origin = "bottom_left"
    else:
        resolved_origin = origin

    # Fast exact path matching `figure_editor.render_pdf_region_crop_png` for PDF-point rects.
    if resolved_origin == "bottom_left" and not is_normalized:
        return render_pdf_region_crop_png(
            pdf_path,
            page=page,
            x0=x0,
            y0=y0,
            x1=x1,
            y1=y1,
            scale=scale,
        )

    eff_scale = max(1.0, min(4.0, float(scale)))
    raw_buf, img_w, img_h, stride, channels, page_w, page_h = render_pdf_page_bitmap(
        pdf_path,
        page - 1,
        scale=eff_scale,
        max_edge_px=MAX_CROP_RENDER_EDGE_PX,
    )

    if is_normalized:
        nx0 = max(0.0, min(1.0, x0))
        nx1 = max(0.0, min(1.0, x1))
        if resolved_origin == "top_left":
            ny_top = max(0.0, min(1.0, y0))
            ny_bottom = max(0.0, min(1.0, y1))
        else:
            ny_top = max(0.0, min(1.0, 1.0 - y1))
            ny_bottom = max(0.0, min(1.0, 1.0 - y0))
    else:
        nx0 = max(0.0, min(1.0, x0 / page_w))
        nx1 = max(0.0, min(1.0, x1 / page_w))
        ny_top = max(0.0, min(1.0, y0 / page_h))
        ny_bottom = max(0.0, min(1.0, y1 / page_h))

    px0 = max(0, min(img_w - 1, int(round(nx0 * img_w))))
    px1 = max(px0 + 1, min(img_w, int(round(nx1 * img_w))))
    py0 = max(0, min(img_h - 1, int(round(ny_top * img_h))))
    py1 = max(py0 + 1, min(img_h, int(round(ny_bottom * img_h))))

    packed, out_channels = pack_bitmap_region_rgb(
        raw_buf, stride=stride, channels=channels, px0=px0, py0=py0, px1=px1, py1=py1
    )
    return encode_png(packed, px1 - px0, py1 - py0, channels=out_channels)


def load_verified_web_asset_bytes(
    data_root: Path,
    paper: Mapping[str, Any],
    asset_ref: str,
    *,
    snapshot: Mapping[str, Any] | None = None,
) -> tuple[bytes, str, str]:
    """Read and SHA-256 verify a local archived web-snapshot image asset.

    Returns `(raw_bytes, mime_type, ext)` without ever following symlinks or
    accessing files outside `data_root / paper_id / assets`.
    """
    paper_id = str(paper.get("id") or "")
    paper_dir = _verified_paper_dir(data_root, paper_id)
    verified_snap = snapshot or load_verified_web_snapshot(data_root, dict(paper))

    cleaned_ref = unquote(str(asset_ref or "").strip())
    parsed_path = urlsplit(cleaned_ref).path or cleaned_ref
    prefix = f"/api/papers/{paper_id}/assets/"
    if parsed_path.startswith(prefix):
        asset_name = parsed_path[len(prefix) :]
    elif parsed_path.startswith("assets/"):
        asset_name = parsed_path[len("assets/") :]
    elif "/" not in parsed_path and "\\" not in parsed_path and "\\" not in cleaned_ref:
        asset_name = parsed_path
    else:
        raise CanvasExportError("拒绝读取非当前文献名下的网页图片资源")

    match = ASSET_NAME_RE.fullmatch(asset_name)
    if not match:
        raise CanvasExportError("网页图片资源文件名格式无效")
    expected_sha, ext = match.group(1), match.group(2)

    referenced_files = {
        str(block.get("asset_filename") or "")
        for block in (verified_snap.get("blocks") or [])
        if isinstance(block, Mapping) and block.get("kind") == "figure"
    }
    if asset_name not in referenced_files:
        raise CanvasExportError("请求的图片资源未在已核验的网页快照中声明")

    asset_path = _safe_subpath(paper_dir, "assets", asset_name)
    if not asset_path.is_file():
        raise CanvasExportError("本地网页快照图片文件不存在")
    size = asset_path.stat().st_size
    if size <= 0 or size > MAX_IMAGE_BYTES:
        raise CanvasExportError("本地网页快照图片体积异常")
    data = asset_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise CanvasExportError("网页快照图片内容校验和与记录不一致")
    mime_type = EXT_TO_MIME.get(ext, "image/png")
    if mime_type not in ALLOWED_IMAGE_TYPES and ext != "png":
        raise CanvasExportError("不支持的网页图片类型")
    return data, mime_type, ext


# ---------------------------------------------------------------------------
# 2. Bundle Loading & Zero-Friction Fallback Board Synthesis
# ---------------------------------------------------------------------------


def _table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        is not None
    )


def _paper_authors(paper: Mapping[str, Any]) -> list[str]:
    raw_authors = paper.get("authors")
    if isinstance(raw_authors, list):
        cleaned = [str(a).strip() for a in raw_authors if str(a).strip()]
        if cleaned:
            return cleaned
    raw_author = str(paper.get("author") or "").strip()
    if raw_author:
        return [part.strip() for part in re.split(r"[;；]+", raw_author) if part.strip()]
    return []


def _format_source_locator(
    source: Mapping[str, Any] | None, media_kind: str
) -> tuple[int | None, str]:
    if not isinstance(source, Mapping):
        return None, ""
    web_anchor = source.get("webAnchor")
    if isinstance(web_anchor, Mapping) and isinstance(web_anchor.get("blockId"), str):
        bid = web_anchor["blockId"]
        line_range = web_anchor.get("lineRange")
        if isinstance(line_range, list) and len(line_range) == 2:
            return 1, f"{bid} L{line_range[0]}–{line_range[1]}"
        return 1, bid
    raw_page = source.get("page")
    if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page >= 1:
        return raw_page, tr("全文") if media_kind == "web" else f"p.{raw_page}"
    pos = source.get("position")
    if isinstance(pos, Mapping) and isinstance(pos.get("pageIndex"), int):
        p = int(pos["pageIndex"]) + 1
        if p >= 1:
            return p, f"p.{p}"
    return None, ""


def _union_position_rect(position: Any) -> tuple[int, list[float]] | None:
    if not isinstance(position, Mapping):
        return None
    page_idx = position.get("pageIndex")
    rects = position.get("rects")
    if type(page_idx) is not int or page_idx < 0 or not isinstance(rects, list) or not rects:
        return None
    xs0: list[float] = []
    ys0: list[float] = []
    xs1: list[float] = []
    ys1: list[float] = []
    for r in rects:
        if not isinstance(r, list | tuple) or len(r) != 4:
            continue
        try:
            rx0, ry0, rx1, ry1 = (float(v) for v in r)
        except (TypeError, ValueError):
            continue
        if all(math.isfinite(v) for v in (rx0, ry0, rx1, ry1)) and rx1 > rx0 and ry1 > ry0:
            xs0.append(rx0)
            ys0.append(ry0)
            xs1.append(rx1)
            ys1.append(ry1)
    if not xs0:
        return None
    return page_idx + 1, [min(xs0), min(ys0), max(xs1), max(ys1)]


def _parse_pdf_crop_url(paper_id: str, image_src: str) -> tuple[int, list[float], float] | None:
    if not image_src:
        return None
    parsed = urlsplit(image_src.strip())
    path = unquote(parsed.path)
    expected_suffix = f"/papers/{paper_id}/pdf-crop"
    if not (path == f"/api{expected_suffix}" or path == expected_suffix):
        return None
    qs = parse_qs(parsed.query)
    try:
        page = int(qs["page"][0])
        x0 = float(qs["x0"][0])
        y0 = float(qs["y0"][0])
        x1 = float(qs["x1"][0])
        y1 = float(qs["y1"][0])
        scale = float(qs.get("scale", ["3.0"])[0])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if page < 1 or not all(math.isfinite(v) for v in (x0, y0, x1, y1, scale)):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return page, [x0, y0, x1, y1], max(1.5, min(4.0, scale))


def _load_curation_and_data_materials(
    paper_dir: Path,
    paper: Mapping[str, Any],
    workbench: WorkbenchStore,
    data_root: Path,
) -> list[dict[str, Any]]:
    """Collect custom & parsed material boxes from SQLite `material_curation`, `paper_dir/data`, and parse artifacts."""
    paper_id = str(paper.get("id") or "")
    added: list[dict[str, Any]] = []
    hidden: set[str] = set()
    overrides: dict[str, dict[str, Any]] = {}
    formula_tex: dict[str, str] = {}

    try:
        with closing(workbench.connect()) as db:
            if _table_exists(db, "material_curation"):
                rows = db.execute(
                    "SELECT item_id, op, payload_json FROM material_curation WHERE paper_id = ? ORDER BY updated_at ASC",
                    (paper_id,),
                ).fetchall()
                for row in rows:
                    item_id = str(row[0])
                    op = str(row[1])
                    try:
                        payload = json.loads(row[2])
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if op == "add":
                        added.append({"id": item_id, **payload, "from_custom": True})
                    elif op == "hide":
                        hidden.add(item_id)
                    elif op == "override":
                        overrides[item_id] = payload
            if _table_exists(db, "formula_overrides"):
                f_rows = db.execute(
                    "SELECT target_key, tex FROM formula_overrides WHERE paper_id = ?",
                    (paper_id,),
                ).fetchall()
                for f_row in f_rows:
                    formula_tex[str(f_row[0])] = str(f_row[1] or "").strip()
    except sqlite3.Error:
        pass

    # Check optional custom/parsed material box JSON files inside `paper_dir / "data"`.
    data_subdir = paper_dir / "data"
    if data_subdir.exists():
        safe_data_dir = _safe_subpath(paper_dir, "data")
        if safe_data_dir.is_dir():
            for candidate_name in (
                "custom_materials.json",
                "materials.json",
                "material_boxes.json",
            ):
                cand = safe_data_dir / candidate_name
                if not cand.exists():
                    continue
                safe_cand = _safe_subpath(safe_data_dir, candidate_name)
                if not safe_cand.is_file():
                    continue
                try:
                    raw_obj = json.loads(safe_cand.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                entries: list[Any] = []
                if isinstance(raw_obj, list):
                    entries = raw_obj
                elif isinstance(raw_obj, dict):
                    for key in ("items", "added", "materials"):
                        if isinstance(raw_obj.get(key), list):
                            entries.extend(raw_obj[key])
                for idx, entry in enumerate(entries):
                    if isinstance(entry, dict):
                        eid = str(entry.get("id") or f"data-mat-{idx + 1}")
                        if eid not in hidden:
                            added.append({"id": eid, **entry})

    # Include verified VLM/canonical parsed figures & tables if available.
    if (
        paper.get("media_kind", "pdf") != "web"
        and paper.get("state") == "ready"
        and paper.get("parser_provider") in CANONICAL_PROVIDERS
    ):
        try:
            verified = load_verified_parse(data_root, dict(paper))
            page_metas = paper.get("pdf_info", {}).get("pages") or []
            for page_obj in verified.structure.get("pages") or []:
                page_idx = int(page_obj.get("index", 0))
                page_num = page_idx + 1
                meta = page_metas[page_idx] if 0 <= page_idx < len(page_metas) else {}
                ph = float(page_obj.get("height") or meta.get("height") or 792.0)
                for f_idx, fig in enumerate(page_obj.get("figures") or []):
                    if not isinstance(fig, dict):
                        continue
                    fid = str(fig.get("id") or f"p{page_num}-fig-{f_idx + 1}")
                    if fid in hidden:
                        continue
                    bbox = fig.get("bbox")
                    rect = topleft_to_bottomleft_list(bbox, ph) if isinstance(bbox, dict) else None
                    added.append(
                        {
                            "id": fid,
                            "kind": "figure",
                            "label": str(fig.get("label") or tr("图 {0}", f_idx + 1)),
                            "title": str(fig.get("caption") or ""),
                            "page": page_num,
                            "rect": rect,
                        }
                    )
                for t_idx, tbl in enumerate(page_obj.get("tables") or []):
                    if not isinstance(tbl, dict):
                        continue
                    tid = str(tbl.get("id") or f"p{page_num}-tbl-{t_idx + 1}")
                    if tid in hidden:
                        continue
                    bbox = tbl.get("bbox")
                    rect = topleft_to_bottomleft_list(bbox, ph) if isinstance(bbox, dict) else None
                    added.append(
                        {
                            "id": tid,
                            "kind": "table",
                            "label": str(tbl.get("label") or tr("表 {0}", t_idx + 1)),
                            "title": str(tbl.get("caption") or ""),
                            "page": page_num,
                            "rect": rect,
                        }
                    )
        except (ValueError, OSError, KeyError, TypeError):
            pass

    deduped: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in added:
        iid = str(item.get("id") or "")
        if not iid or iid in hidden or iid in seen_ids:
            continue
        seen_ids.add(iid)
        merged = dict(item)
        if iid in overrides:
            merged.update(overrides[iid])
        if iid in formula_tex and formula_tex[iid]:
            merged["tex"] = formula_tex[iid]
        deduped.append(merged)
    return deduped


def _load_pdf_annotations_readonly(
    paper_dir: Path, paper: Mapping[str, Any], page_count: int
) -> dict[str, Any]:
    data_dir = paper_dir / "data"
    if data_dir.exists():
        safe_data = _safe_subpath(paper_dir, "data")
        ann_path = safe_data / "pdf_annotations.json"
        if ann_path.exists():
            _safe_subpath(safe_data, "pdf_annotations.json")
    info = {
        "pdf_sha256": str(paper["sha256"]),
        "pdf_page_count": max(1, page_count),
        "title": str(paper.get("title") or paper.get("id") or ""),
    }
    with LOCK:
        doc, _, _ = pdf_annotations.read(paper_dir, info)
    return doc


def _load_web_highlights_readonly(
    workbench: WorkbenchStore, paper_id: str, sha256: str
) -> list[dict[str, Any]]:
    snap_id = snapshot_id_for(paper_id, sha256)
    out: list[dict[str, Any]] = []
    try:
        with closing(workbench.connect()) as db:
            if not _table_exists(db, "highlights"):
                return []
            rows = db.execute(
                """
                SELECT id, color, quote, comment, locator_json
                FROM highlights
                WHERE snapshot_id = ? AND mark_type = 'web_highlight'
                ORDER BY sort_index ASC, updated_at ASC, id ASC
                """,
                (snap_id,),
            ).fetchall()
            for row in rows:
                try:
                    locator = json.loads(row[4])
                except (TypeError, ValueError):
                    locator = {}
                out.append(
                    {
                        "id": str(row[0]),
                        "color": str(row[1] or "#ffd400"),
                        "quote": str(row[2] or ""),
                        "comment": str(row[3] or ""),
                        "webAnchor": locator if isinstance(locator, dict) else {},
                    }
                )
    except sqlite3.Error:
        return []
    return out


class _AssetRegistry:
    """Deduplicates and numbers exported PNG/image crops sequentially (`mat-01`, `image1`)."""

    def __init__(self) -> None:
        self._by_hash: dict[str, ExportAsset] = {}
        self.assets: list[ExportAsset] = []

    def register(
        self, data: bytes, *, mime_type: str = "image/png", ext: str = "png"
    ) -> ExportAsset:
        digest = hashlib.sha256(data).hexdigest()
        existing = self._by_hash.get(digest)
        if existing is not None:
            return existing
        idx = len(self.assets) + 1
        clean_ext = ext.lower().lstrip(".") or "png"
        w_px, h_px = _image_dimensions(data)
        asset = ExportAsset(
            asset_id=f"mat-{idx:02d}",
            zip_rel_path=f"assets/mat-{idx:02d}.{clean_ext}",
            docx_media_name=f"image{idx}.{clean_ext}",
            mime_type=mime_type,
            ext=clean_ext,
            data=data,
            width_px=w_px,
            height_px=h_px,
        )
        self._by_hash[digest] = asset
        self.assets.append(asset)
        return asset


def _coerce_canvas_side(raw: Any, default: CanvasSide) -> CanvasSide:
    if raw == "top":
        return "top"
    if raw == "right":
        return "right"
    if raw == "bottom":
        return "bottom"
    if raw == "left":
        return "left"
    return default


def _infer_edge_sides(from_node: ExportNode, to_node: ExportNode) -> tuple[CanvasSide, CanvasSide]:
    fcx = from_node.x + from_node.width * 0.5
    fcy = from_node.y + from_node.height * 0.5
    tcx = to_node.x + to_node.width * 0.5
    tcy = to_node.y + to_node.height * 0.5
    dx = tcx - fcx
    dy = tcy - fcy
    if abs(dx) >= abs(dy):
        return ("right", "left") if dx >= 0 else ("left", "right")
    return ("bottom", "top") if dy >= 0 else ("top", "bottom")


def _resolve_material_asset(
    *,
    raw_node: Mapping[str, Any],
    media_kind: Literal["pdf", "web"],
    data_root: Path,
    paper: Mapping[str, Any],
    pdf_path: Path | None,
    web_snapshot: Mapping[str, Any] | None,
    curation_by_id: Mapping[str, dict[str, Any]],
    registry: _AssetRegistry,
) -> ExportAsset | None:
    paper_id = str(paper.get("id") or "")
    image_src = str(raw_node.get("imageSrc") or "").strip()
    source = raw_node.get("source") if isinstance(raw_node.get("source"), Mapping) else None

    if media_kind == "pdf" and pdf_path is not None:
        # 1. Explicit `/pdf-crop?...` URL on current paper
        parsed_crop = _parse_pdf_crop_url(paper_id, image_src)
        if parsed_crop is not None:
            c_page, c_rect, c_scale = parsed_crop
            try:
                png = render_pdf_crop_png(
                    pdf_path, c_page, c_rect, scale=max(c_scale, 3.0), origin="bottom_left"
                )
                return registry.register(png)
            except (ValueError, CanvasExportError):
                pass

        # 2. Direct `rect` or `cropRect` on the node
        direct_rect = raw_node.get("rect") or raw_node.get("cropRect")
        if direct_rect is not None:
            raw_page = raw_node.get("page") or (source.get("page") if source else None) or 1
            if isinstance(raw_page, int) and raw_page >= 1:
                try:
                    png = render_pdf_crop_png(pdf_path, raw_page, direct_rect, scale=3.0)
                    return registry.register(png)
                except (ValueError, CanvasExportError):
                    pass

        # 3. `source.position.rects` on PDF
        if source is not None and source.get("position") is not None:
            unioned = _union_position_rect(source.get("position"))
            if unioned is not None:
                u_page, u_rect = unioned
                try:
                    png = render_pdf_crop_png(
                        pdf_path, u_page, u_rect, scale=3.0, origin="bottom_left"
                    )
                    return registry.register(png)
                except (ValueError, CanvasExportError):
                    pass

        # 4. Lookup matching curated/parsed material ID
        lookup_id = str(raw_node.get("materialId") or raw_node.get("id") or "")
        curated = curation_by_id.get(lookup_id)
        if curated is not None and curated.get("rect") is not None:
            c_page = int(curated.get("page") or 1)
            try:
                png = render_pdf_crop_png(pdf_path, c_page, curated["rect"], scale=3.0)
                return registry.register(png)
            except (ValueError, CanvasExportError):
                pass

        # 5. Companion HTML image asset on PDF paper (if companion_html exists)
        if image_src and f"/papers/{paper_id}/assets/" in image_src:
            try:
                raw_bytes, mime, ext = load_verified_web_asset_bytes(
                    data_root, paper, image_src, snapshot=web_snapshot
                )
                return registry.register(raw_bytes, mime_type=mime, ext=ext)
            except SymlinkEscapeError:
                raise
            except (WebSnapshotError, CanvasExportError):
                pass
        return None

    # Web snapshot article path
    if web_snapshot is not None:
        if image_src and not image_src.lower().startswith(("http://", "https://", "data:")):
            try:
                raw_bytes, mime, ext = load_verified_web_asset_bytes(
                    data_root, paper, image_src, snapshot=web_snapshot
                )
                return registry.register(raw_bytes, mime_type=mime, ext=ext)
            except SymlinkEscapeError:
                raise
            except (WebSnapshotError, CanvasExportError):
                pass
        web_anchor = source.get("webAnchor") if source else None
        block_id = (
            str(web_anchor.get("blockId") or "")
            if isinstance(web_anchor, Mapping)
            else str(raw_node.get("blockId") or "")
        )
        if block_id:
            for blk in web_snapshot.get("blocks") or []:
                if isinstance(blk, Mapping) and blk.get("block_id") == block_id:
                    asset_filename = str(blk.get("asset_filename") or "").strip()
                    if asset_filename:
                        try:
                            raw_bytes, mime, ext = load_verified_web_asset_bytes(
                                data_root, paper, asset_filename, snapshot=web_snapshot
                            )
                            return registry.register(raw_bytes, mime_type=mime, ext=ext)
                        except SymlinkEscapeError:
                            raise
                        except (WebSnapshotError, CanvasExportError):
                            pass
                    break
    return None


def _build_nodes_and_edges_from_object_canvas(
    object_canvas: Mapping[str, Any],
    *,
    media_kind: Literal["pdf", "web"],
    data_root: Path,
    paper: Mapping[str, Any],
    pdf_path: Path | None,
    web_snapshot: Mapping[str, Any] | None,
    curation_by_id: Mapping[str, dict[str, Any]],
    registry: _AssetRegistry,
) -> tuple[list[ExportNode], list[ExportEdge]]:
    raw_nodes = object_canvas.get("nodes")
    raw_edges = object_canvas.get("edges")
    nodes: list[ExportNode] = []
    seen_node_ids: set[str] = set()

    if isinstance(raw_nodes, list):
        for idx, item in enumerate(raw_nodes):
            if not isinstance(item, Mapping):
                continue
            raw_id = str(item.get("id") or f"node-{idx + 1}").strip()
            if not raw_id or raw_id in seen_node_ids:
                continue
            seen_node_ids.add(raw_id)

            raw_kind = str(item.get("kind") or "note").strip().lower()
            kind: Literal["note", "material", "group"]
            if raw_kind == "material":
                kind = "material"
            elif raw_kind == "group":
                kind = "group"
            else:
                kind = "note"

            try:
                fx = float(item.get("x", 0))
                fy = float(item.get("y", 0))
            except (TypeError, ValueError):
                fx, fy = 0.0, 0.0
            x = int(round(fx)) if math.isfinite(fx) else 0
            y = int(round(fy)) if math.isfinite(fy) else 0

            default_w = 680 if kind == "group" else (360 if kind == "material" else 320)
            default_h = 440 if kind == "group" else (320 if kind == "material" else 220)
            try:
                fw = float(item["width"]) if item.get("width") is not None else float(default_w)
                fh = float(item["height"]) if item.get("height") is not None else float(default_h)
            except (TypeError, ValueError):
                fw, fh = float(default_w), float(default_h)
            width = max(120, int(round(fw))) if math.isfinite(fw) else default_w
            height = max(80, int(round(fh))) if math.isfinite(fh) else default_h

            title = _xml_safe_text(item.get("title") or "").strip()
            markdown = _xml_safe_text(item.get("markdown") or item.get("body") or "").strip()
            tex = _xml_safe_text(item.get("tex") or "").strip()
            mat_kind = (
                str(item.get("materialKind")).strip()
                if isinstance(item.get("materialKind"), str) and item.get("materialKind")
                else None
            )
            source = item.get("source") if isinstance(item.get("source"), Mapping) else None
            page, locator_label = _format_source_locator(source, media_kind)
            if page is None and isinstance(item.get("page"), int) and int(item["page"]) >= 1:
                page = int(item["page"])
                locator_label = tr("全文") if media_kind == "web" else f"p.{page}"
            quote_text = _xml_safe_text(source.get("quote") or "").strip() if source else ""

            asset: ExportAsset | None = None
            if kind == "material":
                asset = _resolve_material_asset(
                    raw_node=item,
                    media_kind=media_kind,
                    data_root=data_root,
                    paper=paper,
                    pdf_path=pdf_path,
                    web_snapshot=web_snapshot,
                    curation_by_id=curation_by_id,
                    registry=registry,
                )

            nodes.append(
                ExportNode(
                    id=raw_id,
                    kind=kind,
                    x=x,
                    y=y,
                    width=width,
                    height=height,
                    title=title or (tr("分组") if kind == "group" else raw_id),
                    markdown=markdown,
                    color=_normalize_canvas_color(item.get("color")),
                    material_kind=mat_kind,
                    tex=tex,
                    page=page,
                    quote=quote_text,
                    locator_label=locator_label,
                    asset=asset,
                )
            )

    by_id = {n.id: n for n in nodes}
    edges: list[ExportEdge] = []
    seen_edge_ids: set[str] = set()
    if isinstance(raw_edges, list):
        for idx, raw_e in enumerate(raw_edges):
            if not isinstance(raw_e, Mapping):
                continue
            eid = str(raw_e.get("id") or f"edge-{idx + 1}").strip()
            from_id = str(raw_e.get("fromNode") or raw_e.get("from") or "").strip()
            to_id = str(raw_e.get("toNode") or raw_e.get("to") or "").strip()
            if not eid or eid in seen_edge_ids or from_id not in by_id or to_id not in by_id:
                continue
            seen_edge_ids.add(eid)
            inferred_from, inferred_to = _infer_edge_sides(by_id[from_id], by_id[to_id])
            from_side = _coerce_canvas_side(raw_e.get("fromSide"), inferred_from)
            to_side = _coerce_canvas_side(raw_e.get("toSide"), inferred_to)
            e_kind = _xml_safe_text(raw_e.get("kind") or "").strip()
            raw_label = _xml_safe_text(raw_e.get("label") or "").strip()
            label = raw_label or tr(RELATION_LABELS.get(e_kind, e_kind))
            edges.append(
                ExportEdge(
                    id=eid,
                    from_node=from_id,
                    to_node=to_id,
                    from_side=from_side,
                    to_side=to_side,
                    kind=e_kind,
                    label=label,
                )
            )

    return nodes, edges


def _note_group(
    raw_notes: Any, *, media_kind: str, x: int, y: int, on_board: frozenset[str] = frozenset()
) -> tuple[list[ExportNode], int]:
    """The reader's notes as one group of cards, and the height it takes; those on the board are left out."""
    notes = [
        item
        for item in (raw_notes if isinstance(raw_notes, list) else [])
        if isinstance(item, Mapping) and f"note:{item.get('id')}" not in on_board
    ]
    if not notes:
        return [], 0
    cols = min(3, len(notes))
    rows = (len(notes) + cols - 1) // cols
    nodes = [
        ExportNode(
            id="synth-group-inbox",
            kind="group",
            x=x,
            y=y,
            width=cols * 380 + 40,
            height=rows * 220 + 70,
            title=tr("笔记（术语 / 观察 / 疑问）"),
        )
    ]
    for index, item in enumerate(notes):
        source = item.get("source") if isinstance(item.get("source"), Mapping) else None
        page, locator = _format_source_locator(source, media_kind)
        kind = tr(INBOX_KIND_LABELS.get(str(item.get("kind") or ""), tr("原子记录")))
        title = _xml_safe_text(item.get("title") or "").strip()
        nodes.append(
            ExportNode(
                id=f"synth-inbox-{item.get('id') or f'inbox-{index + 1}'}",
                kind="note",
                x=x + 20 + (index % 3) * 380,
                y=y + 50 + (index // 3) * 220,
                width=350,
                height=190,
                title=f"[{kind}] {title}" if title else kind,
                markdown=_xml_safe_text(item.get("body") or "").strip(),
                color="3",
                page=page,
                quote=_xml_safe_text(source.get("quote") or "").strip() if source else "",
                locator_label=locator,
            )
        )
    return nodes, rows * 220 + 110


def _synthesize_fallback_board(
    *,
    paper: Mapping[str, Any],
    media_kind: Literal["pdf", "web"],
    guide: Mapping[str, Any] | None,
    annotations_doc: Mapping[str, Any] | None,
    web_highlights: list[dict[str, Any]],
    web_snapshot: Mapping[str, Any] | None,
    curated_materials: list[dict[str, Any]],
    data_root: Path,
    pdf_path: Path | None,
    registry: _AssetRegistry,
) -> tuple[list[ExportNode], list[ExportEdge]]:
    """Synthesize a clean read-only Object Canvas board when `objectCanvas` is absent or empty."""
    nodes: list[ExportNode] = []
    edges: list[ExportEdge] = []
    used_annotation_ids: set[str] = set()
    curation_by_id = {str(m.get("id")): m for m in curated_materials if m.get("id")}

    def add_edge(eid: str, src_id: str, dst_id: str, kind: str, label: str = "") -> None:
        by_id = {n.id: n for n in nodes}
        if src_id not in by_id or dst_id not in by_id or src_id == dst_id:
            return
        fs, ts = _infer_edge_sides(by_id[src_id], by_id[dst_id])
        edges.append(
            ExportEdge(
                id=eid,
                from_node=src_id,
                to_node=dst_id,
                from_side=fs,
                to_side=ts,
                kind=kind,
                label=label or tr(RELATION_LABELS.get(kind, kind)),
            )
        )

    cursor_y = 0
    root_hub_id: str | None = None

    # 1. Reading Guide: Framework + Recall + Checks
    if isinstance(guide, Mapping) and not guide.get("example", False):
        fw = guide.get("framework")
        recall = _xml_safe_text(guide.get("recall") or "").strip()
        checks = guide.get("frameworkChecks")
        fw_lines: list[str] = []
        if isinstance(fw, Mapping):
            for key, label in FRAMEWORK_LABELS:
                val = _xml_safe_text(fw.get(key) or "").strip()
                if val:
                    fw_lines.append(f"- **{tr(label)}**：{val}")
        if recall:
            fw_lines.append(tr("\n**综合判断**：{0}", recall))
        if isinstance(checks, Mapping):
            for c_key, c_label in CHECK_LABELS:
                entry = checks.get(c_key)
                if isinstance(entry, Mapping):
                    c_txt = _xml_safe_text(entry.get("text") or "").strip()
                    if c_txt:
                        fw_lines.append(f"- **{tr(c_label)}**：{c_txt}")

        if fw_lines:
            root_hub_id = "synth-framework"
            nodes.append(
                ExportNode(
                    id=root_hub_id,
                    kind="note",
                    x=440,
                    y=cursor_y,
                    width=440,
                    height=260,
                    title=tr("研究框架与核心概括"),
                    markdown="\n".join(fw_lines),
                    color="5",
                    page=1,
                    locator_label=tr("全文") if media_kind == "web" else "p.1",
                )
            )
            cursor_y += 330

        # 2. Claims + Evidence Relations + Argument Notes + Comparisons
        raw_claims = guide.get("claims")
        claims: list[Any] = raw_claims if isinstance(raw_claims, list) else []
        raw_arg_notes = guide.get("argumentNotes")
        arg_notes: list[Any] = raw_arg_notes if isinstance(raw_arg_notes, list) else []
        raw_comparisons = guide.get("frameworkComparisons")
        comparisons: list[Any] = raw_comparisons if isinstance(raw_comparisons, list) else []

        for c_idx, claim in enumerate(claims):
            if not isinstance(claim, Mapping):
                continue
            cid = str(claim.get("id") or f"claim-{c_idx + 1}")
            claim_node_id = f"synth-claim-{cid}"
            c_src = claim.get("source") if isinstance(claim.get("source"), Mapping) else None
            if c_src and isinstance(c_src.get("annotationId"), str):
                used_annotation_ids.add(c_src["annotationId"])
            c_page, c_loc = _format_source_locator(c_src, media_kind)
            c_quote = _xml_safe_text(c_src.get("quote") or "").strip() if c_src else ""

            c_parts: list[str] = []
            for field_key, prefix in (
                ("statement", ""),
                ("detail", tr("**展开细节**：")),
                ("question", tr("**待检验问题**：")),
                ("reflection", tr("**反思备注**：")),
            ):
                f_val = _xml_safe_text(claim.get(field_key) or "").strip()
                if f_val:
                    c_parts.append(f"{prefix}{f_val}" if prefix else f_val)
            c_formula = _xml_safe_text(claim.get("formula") or "").strip()

            claim_y = cursor_y
            nodes.append(
                ExportNode(
                    id=claim_node_id,
                    kind="note",
                    x=460,
                    y=claim_y,
                    width=400,
                    height=250,
                    title=_xml_safe_text(
                        claim.get("title") or tr("核心论点 {0}", c_idx + 1)
                    ).strip(),
                    markdown="\n\n".join(c_parts),
                    color="4",
                    tex=c_formula,
                    page=c_page,
                    quote=c_quote,
                    locator_label=c_loc,
                )
            )
            if root_hub_id is not None:
                add_edge(f"edge-fw-{cid}", root_hub_id, claim_node_id, "leads_to", tr("统领论点"))

            # Supporting relations on the left column
            raw_relations = claim.get("relations")
            relations: list[Any] = raw_relations if isinstance(raw_relations, list) else []
            left_y = claim_y
            for r_idx, rel in enumerate(relations):
                if not isinstance(rel, Mapping) or rel.get("detached") is True:
                    continue
                rid = str(rel.get("id") or f"rel-{r_idx + 1}")
                rel_node_id = f"synth-rel-{cid}-{rid}"
                r_src = rel.get("source") if isinstance(rel.get("source"), Mapping) else None
                if r_src and isinstance(r_src.get("annotationId"), str):
                    used_annotation_ids.add(r_src["annotationId"])
                r_page, r_loc = _format_source_locator(r_src, media_kind)
                r_quote = _xml_safe_text(r_src.get("quote") or "").strip() if r_src else ""
                r_src_kind = str(r_src.get("kind") or "text") if r_src else "text"

                is_mat = r_src_kind in {"figure", "table", "equation"}
                asset: ExportAsset | None = None
                if is_mat:
                    asset = _resolve_material_asset(
                        raw_node={"id": rid, "source": r_src},
                        media_kind=media_kind,
                        data_root=data_root,
                        paper=paper,
                        pdf_path=pdf_path,
                        web_snapshot=web_snapshot,
                        curation_by_id=curation_by_id,
                        registry=registry,
                    )
                r_title = _xml_safe_text(rel.get("title") or tr("证据 {0}", r_idx + 1)).strip()
                r_expl = _xml_safe_text(rel.get("explanation") or "").strip()
                nodes.append(
                    ExportNode(
                        id=rel_node_id,
                        kind="material" if (is_mat or asset is not None) else "note",
                        x=20,
                        y=left_y,
                        width=370,
                        height=300 if asset is not None else 210,
                        title=r_title,
                        markdown=r_expl,
                        color="3" if asset is not None else "2",
                        material_kind=r_src_kind if is_mat else None,
                        page=r_page,
                        quote=r_quote,
                        locator_label=r_loc,
                        asset=asset,
                    )
                )
                r_kind = str(rel.get("kind") or "supports")
                add_edge(
                    f"edge-rel-{cid}-{rid}",
                    rel_node_id,
                    claim_node_id,
                    r_kind,
                    tr(RELATION_LABELS.get(r_kind, r_kind)),
                )
                left_y += 330 if asset is not None else 240

            # Argument notes & comparisons for this claim on the right column
            right_y = claim_y
            for n_idx, anote in enumerate(arg_notes):
                if not isinstance(anote, Mapping) or anote.get("claimId") != cid:
                    continue
                nid = str(anote.get("id") or f"anote-{n_idx + 1}")
                anote_id = f"synth-anote-{nid}"
                n_kind = str(anote.get("kind") or "reason")
                n_label = tr(ARGUMENT_NOTE_LABELS.get(n_kind, tr("补充笔记")))
                nodes.append(
                    ExportNode(
                        id=anote_id,
                        kind="note",
                        x=930,
                        y=right_y,
                        width=340,
                        height=190,
                        title=f"{n_label}（{claim.get('title') or cid}）",
                        markdown=_xml_safe_text(anote.get("text") or "").strip(),
                        color="6" if n_kind in {"boundaries", "alternatives"} else "2",
                    )
                )
                rel_k = ARGUMENT_NOTE_RELATIONS.get(n_kind, "supports")
                add_edge(f"edge-anote-{nid}", anote_id, claim_node_id, rel_k, n_label)
                right_y += 220

            for comp_idx, comp in enumerate(comparisons):
                if not isinstance(comp, Mapping) or comp.get("claimId") != cid:
                    continue
                dim = _xml_safe_text(comp.get("dimension") or "").strip()
                if not dim:
                    continue
                comp_id = f"synth-comp-{comp.get('id') or comp_idx}"
                comp_md = "\n".join(
                    f"- **{lbl}**：{_xml_safe_text(comp.get(k) or '').strip()}"
                    for k, lbl in (
                        ("baseline", tr("对照方法")),
                        ("proposal", tr("本文方案")),
                        ("conditions", tr("可比条件")),
                        ("judgement", tr("比较结论")),
                    )
                    if _xml_safe_text(comp.get(k) or "").strip()
                )
                nodes.append(
                    ExportNode(
                        id=comp_id,
                        kind="note",
                        x=930,
                        y=right_y,
                        width=340,
                        height=220,
                        title=tr("对比：{0}", dim),
                        markdown=comp_md,
                        color="5",
                    )
                )
                add_edge(
                    f"edge-comp-{comp_idx}", comp_id, claim_node_id, "compares", tr("比较论点")
                )
                right_y += 250

            cursor_y = max(claim_y + 290, left_y + 40, right_y + 40)

        # Unassigned argument notes
        unassigned_notes = [
            n
            for n in arg_notes
            if isinstance(n, Mapping)
            and not n.get("claimId")
            and _xml_safe_text(n.get("text") or "").strip()
        ]
        if unassigned_notes:
            for u_idx, unote in enumerate(unassigned_notes):
                nid = str(unote.get("id") or f"unote-{u_idx + 1}")
                n_kind = str(unote.get("kind") or "reason")
                n_label = tr(ARGUMENT_NOTE_LABELS.get(n_kind, tr("研读批注")))
                unote_node_id = f"synth-unote-{nid}"
                nodes.append(
                    ExportNode(
                        id=unote_node_id,
                        kind="note",
                        x=460 + (u_idx % 2) * 380,
                        y=cursor_y + (u_idx // 2) * 220,
                        width=350,
                        height=190,
                        title=n_label,
                        markdown=_xml_safe_text(unote.get("text") or "").strip(),
                        color="6",
                    )
                )
                if root_hub_id is not None:
                    add_edge(f"edge-unote-{nid}", unote_node_id, root_hub_id, "limits", n_label)
            cursor_y += ((len(unassigned_notes) + 1) // 2) * 220 + 40

        raw_inbox = guide.get("inbox")
        note_nodes, height = _note_group(raw_inbox, media_kind=media_kind, x=0, y=cursor_y)
        nodes.extend(note_nodes)
        cursor_y += height
        for item in raw_inbox if isinstance(raw_inbox, list) else []:
            source = item.get("source") if isinstance(item, Mapping) else None
            if isinstance(source, Mapping) and isinstance(source.get("annotationId"), str):
                used_annotation_ids.add(source["annotationId"])

    # Ensure we have a central overview hub if no ReadingGuide framework existed yet
    if root_hub_id is None:
        root_hub_id = "synth-paper-overview"
        authors_str = "、".join(_paper_authors(paper)) or tr("未记录作者")
        year_str = str(paper.get("year") or tr("未知年份"))
        meta_lines = [
            tr("- **作者**：{0}", authors_str),
            tr("- **年份**：{0}", year_str),
            tr("- **原文指纹**：`{0}…`", str(paper.get("sha256") or "")[:16]),
        ]
        if paper.get("abstract"):
            meta_lines.append(f"\n{_xml_safe_text(paper['abstract']).strip()[:400]}")
        nodes.append(
            ExportNode(
                id=root_hub_id,
                kind="note",
                x=440,
                y=cursor_y,
                width=440,
                height=220,
                title=_xml_safe_text(
                    paper.get("title") or paper.get("id") or tr("文献概览")
                ).strip(),
                markdown="\n".join(meta_lines),
                color="5",
                page=1,
                locator_label=tr("全文") if media_kind == "web" else "p.1",
            )
        )
        cursor_y += 280

    # 3. Collect unreferenced PDF highlights & PDF region/image annotations
    material_cards: list[ExportNode] = []
    highlight_cards: list[ExportNode] = []

    if media_kind == "pdf" and isinstance(annotations_doc, Mapping):
        entities_by_ann: dict[str, Mapping[str, Any]] = {}
        for ent in annotations_doc.get("entities") or []:
            if isinstance(ent, Mapping) and isinstance(ent.get("annotation_id"), str):
                entities_by_ann[ent["annotation_id"]] = ent

        for a_idx, ann in enumerate(annotations_doc.get("annotations") or []):
            if not isinstance(ann, Mapping) or ann.get("_hidden") or ann.get("deleted_at"):
                continue
            ann_id = str(ann.get("id") or f"ann-{a_idx + 1}")
            if ann_id in used_annotation_ids:
                continue
            ent = entities_by_ann.get(ann_id)
            if ent is not None and ent.get("decision") == "excluded":
                continue

            ann_type = str(ann.get("type") or "highlight")
            pos = ann.get("position") if isinstance(ann.get("position"), Mapping) else None
            unioned = _union_position_rect(pos)
            page_num = (
                unioned[0]
                if unioned is not None
                else (
                    int(pos["pageIndex"]) + 1
                    if pos and isinstance(pos.get("pageIndex"), int)
                    else 1
                )
            )
            loc_label = f"p.{page_num}"
            raw_text = _xml_safe_text(ann.get("text") or "").strip()
            comment = _xml_safe_text(ann.get("comment") or "").strip()

            if ann_type in {"image", "area"} and unioned is not None:
                asset = None
                if pdf_path is not None:
                    try:
                        png = render_pdf_crop_png(
                            pdf_path, unioned[0], unioned[1], scale=3.0, origin="bottom_left"
                        )
                        asset = registry.register(png)
                    except (ValueError, CanvasExportError):
                        asset = None
                title = comment or raw_text or tr("框选图表区域 ({0})", loc_label)
                md = raw_text if (comment and raw_text and raw_text != comment) else ""
                material_cards.append(
                    ExportNode(
                        id=f"synth-ann-mat-{ann_id}",
                        kind="material",
                        x=0,
                        y=0,
                        width=360,
                        height=310,
                        title=title[:120],
                        markdown=md,
                        color=_normalize_canvas_color(ann.get("color")) or "3",
                        material_kind="figure",
                        page=page_num,
                        locator_label=loc_label,
                        asset=asset,
                    )
                )
            elif ann_type in {"highlight", "underline", "note", "text"} and (raw_text or comment):
                ent_label = str(ent.get("label") or "").strip() if ent else ""
                ent_notes = _xml_safe_text(ent.get("notes") or "").strip() if ent else ""
                badge_prefix = f"[{ent_label}] " if ent_label else ""
                md_parts = [p for p in (comment, ent_notes) if p]
                highlight_cards.append(
                    ExportNode(
                        id=f"synth-ann-hl-{ann_id}",
                        kind="note",
                        x=0,
                        y=0,
                        width=350,
                        height=210,
                        title=tr("{0}原文摘录 ({1})", badge_prefix, loc_label),
                        markdown="\n\n".join(md_parts),
                        color=_normalize_canvas_color(ann.get("color")) or "2",
                        page=page_num,
                        quote=raw_text,
                        locator_label=loc_label,
                    )
                )

    # Web highlights & web figure/equation blocks
    if media_kind == "web":
        for h_idx, hl in enumerate(web_highlights):
            hid = str(hl.get("id") or f"whl-{h_idx + 1}")
            if hid in used_annotation_ids:
                continue
            raw_wa = hl.get("webAnchor")
            w_anchor: Mapping[str, Any] = raw_wa if isinstance(raw_wa, Mapping) else {}
            bid = str(w_anchor.get("blockId") or f"b-{h_idx + 1:04d}")
            highlight_cards.append(
                ExportNode(
                    id=f"synth-whl-{hid}",
                    kind="note",
                    x=0,
                    y=0,
                    width=350,
                    height=210,
                    title=tr("网页高亮 ({0})", bid),
                    markdown=_xml_safe_text(hl.get("comment") or "").strip(),
                    color=_normalize_canvas_color(hl.get("color")) or "2",
                    page=1,
                    quote=_xml_safe_text(hl.get("quote") or "").strip(),
                    locator_label=bid,
                )
            )
        if web_snapshot is not None:
            for b_idx, blk in enumerate(web_snapshot.get("blocks") or []):
                if not isinstance(blk, Mapping):
                    continue
                b_kind = blk.get("kind")
                bid = str(blk.get("block_id") or f"b-{b_idx + 1:04d}")
                if b_kind == "figure" and len(material_cards) < 12:
                    asset = None
                    asset_filename = str(blk.get("asset_filename") or "").strip()
                    if asset_filename:
                        try:
                            raw_b, mime, ext = load_verified_web_asset_bytes(
                                data_root, paper, asset_filename, snapshot=web_snapshot
                            )
                            asset = registry.register(raw_b, mime_type=mime, ext=ext)
                        except SymlinkEscapeError:
                            raise
                        except (WebSnapshotError, CanvasExportError):
                            asset = None
                    cap = _xml_safe_text(
                        blk.get("caption") or blk.get("alt") or tr("插图 {0}", bid)
                    ).strip()
                    material_cards.append(
                        ExportNode(
                            id=f"synth-web-fig-{bid}",
                            kind="material",
                            x=0,
                            y=0,
                            width=360,
                            height=300 if asset else 200,
                            title=cap[:100] or tr("插图 ({0})", bid),
                            markdown=cap if len(cap) > 100 else "",
                            color="3",
                            material_kind="figure",
                            page=1,
                            locator_label=bid,
                            asset=asset,
                        )
                    )
                elif b_kind == "math_block" and len(material_cards) < 12:
                    tex = _xml_safe_text(blk.get("tex") or "").strip()
                    if tex:
                        material_cards.append(
                            ExportNode(
                                id=f"synth-web-eq-{bid}",
                                kind="material",
                                x=0,
                                y=0,
                                width=360,
                                height=200,
                                title=tr("公式 ({0})", bid),
                                color="3",
                                material_kind="equation",
                                tex=tex,
                                page=1,
                                locator_label=bid,
                            )
                        )
                elif b_kind == "table" and len(material_cards) < 12:
                    tbl_txt = _xml_safe_text(block_searchable_text(dict(blk))).strip()
                    if tbl_txt:
                        cap = _xml_safe_text(blk.get("caption") or tr("表格 ({0})", bid)).strip()
                        material_cards.append(
                            ExportNode(
                                id=f"synth-web-tbl-{bid}",
                                kind="material",
                                x=0,
                                y=0,
                                width=360,
                                height=220,
                                title=cap[:100],
                                markdown=tbl_txt[:600],
                                color="3",
                                material_kind="table",
                                page=1,
                                locator_label=bid,
                            )
                        )

    # 4. Curated / custom / parsed material boxes (capped cleanly to avoid unbounded page renders)
    for m_idx, mat in enumerate(curated_materials[:12]):
        mid = str(mat.get("id") or f"mat-{m_idx + 1}")
        mkind = str(mat.get("kind") or "figure")
        m_page = max(1, int(mat.get("page") or 1))
        m_rect = mat.get("rect") or mat.get("bbox")
        asset = None
        if media_kind == "pdf" and pdf_path is not None and m_rect is not None:
            try:
                png = render_pdf_crop_png(pdf_path, m_page, m_rect, scale=3.0)
                asset = registry.register(png)
            except (ValueError, CanvasExportError):
                asset = None
        label = _xml_safe_text(mat.get("label") or "").strip()
        m_title = _xml_safe_text(mat.get("title") or mat.get("caption") or "").strip()
        display_title = (
            f"{label}：{m_title}".strip("：") if (label or m_title) else tr("图表 {0}", m_idx + 1)
        )
        m_tex = _xml_safe_text(mat.get("tex") or "").strip()
        m_excerpt = _xml_safe_text(mat.get("excerpt") or "").strip()
        material_cards.append(
            ExportNode(
                id=f"synth-curation-{mid}",
                kind="material",
                x=0,
                y=0,
                width=360,
                height=310 if asset else 210,
                title=display_title[:120],
                markdown=m_excerpt,
                color="3",
                material_kind=mkind,
                tex=m_tex,
                page=m_page,
                locator_label=f"p.{m_page}",
                asset=asset,
            )
        )

    # Lay out material_cards in a clean group
    if material_cards:
        cols = min(3, len(material_cards))
        rows_cnt = (len(material_cards) + cols - 1) // cols
        nodes.append(
            ExportNode(
                id="synth-group-materials",
                kind="group",
                x=0,
                y=cursor_y,
                width=cols * 390 + 40,
                height=rows_cnt * 340 + 70,
                title=tr("图表与原材对象"),
            )
        )
        for idx, card in enumerate(material_cards):
            card.x = 20 + (idx % 3) * 390
            card.y = cursor_y + 50 + (idx // 3) * 340
            nodes.append(card)
            add_edge(
                f"edge-mat-{idx + 1}",
                card.id,
                root_hub_id,
                "illustrates",
                tr("图表证据 ({0})", card.locator_label) if card.locator_label else tr("图表证据"),
            )
        cursor_y += rows_cnt * 340 + 110

    # Lay out highlight_cards in a clean group
    if highlight_cards:
        cols = min(3, len(highlight_cards))
        rows_cnt = (len(highlight_cards) + cols - 1) // cols
        nodes.append(
            ExportNode(
                id="synth-group-highlights",
                kind="group",
                x=0,
                y=cursor_y,
                width=cols * 380 + 40,
                height=rows_cnt * 240 + 70,
                title=tr("原文高亮与批注摘录"),
            )
        )
        for idx, card in enumerate(highlight_cards):
            card.x = 20 + (idx % 3) * 380
            card.y = cursor_y + 50 + (idx // 3) * 240
            nodes.append(card)
            add_edge(
                f"edge-hl-{idx + 1}",
                card.id,
                root_hub_id,
                "supports",
                tr("原文摘录 ({0})", card.locator_label) if card.locator_label else tr("原文摘录"),
            )

    return nodes, edges


def build_canvas_export_bundle(
    data_root: Path,
    paper: Mapping[str, Any],
    workbench: WorkbenchStore,
) -> CanvasExportBundle:
    """Verify paper storage and construct the complete `CanvasExportBundle`."""
    paper_id = str(paper.get("id") or "")
    paper_dir = _verified_paper_dir(data_root, paper_id)
    media_kind: Literal["pdf", "web"] = "web" if paper.get("media_kind") == "web" else "pdf"
    sha256 = str(paper.get("sha256") or "")

    pdf_path: Path | None = None
    web_snapshot: dict[str, Any] | None = None
    annotations_doc: dict[str, Any] | None = None
    web_highlights: list[dict[str, Any]] = []

    if media_kind == "web":
        try:
            web_snapshot = load_verified_web_snapshot(data_root, dict(paper))
        except WebSnapshotError as exc:
            raise CanvasExportError(str(exc)) from exc
        web_highlights = _load_web_highlights_readonly(workbench, paper_id, sha256)
    else:
        candidate_pdf = _safe_subpath(paper_dir, "source.pdf")
        try:
            with open_verified_pdf(data_root, dict(paper)):
                pass
        except SourceIntegrityError as exc:
            raise CanvasExportError(str(exc)) from exc
        pdf_path = candidate_pdf
        pages_meta = paper.get("pdf_info", {}).get("pages") or []
        page_count = int(paper.get("page_count") or len(pages_meta) or 1)
        annotations_doc = _load_pdf_annotations_readonly(paper_dir, paper, page_count)
        if (
            isinstance(paper.get("companion_html"), Mapping)
            and (paper_dir / "web_snapshot.json").exists()
        ):
            try:
                _safe_subpath(paper_dir, "web_snapshot.json")
                web_snapshot = load_verified_web_snapshot(data_root, dict(paper))
            except SymlinkEscapeError:
                raise
            except (WebSnapshotError, CanvasExportError):
                web_snapshot = None

    guide_envelope = workbench.get_reading_guide(dict(paper))
    guide = guide_envelope.get("guide") if isinstance(guide_envelope, Mapping) else None
    curated_materials = _load_curation_and_data_materials(paper_dir, paper, workbench, data_root)
    curation_by_id = {str(m.get("id")): m for m in curated_materials if m.get("id")}

    registry = _AssetRegistry()
    object_canvas = guide.get("objectCanvas") if isinstance(guide, Mapping) else None
    has_explicit_canvas = (
        isinstance(object_canvas, Mapping)
        and isinstance(object_canvas.get("nodes"), list)
        and len(object_canvas["nodes"]) > 0
    )

    if has_explicit_canvas and isinstance(object_canvas, Mapping):
        nodes, edges = _build_nodes_and_edges_from_object_canvas(
            object_canvas,
            media_kind=media_kind,
            data_root=data_root,
            paper=paper,
            pdf_path=pdf_path,
            web_snapshot=web_snapshot,
            curation_by_id=curation_by_id,
            registry=registry,
        )
        # Notes are written beside the board, and only some are put on it. The rest go below it.
        if nodes and isinstance(guide, Mapping):
            note_nodes, _ = _note_group(
                guide.get("inbox"),
                media_kind=media_kind,
                x=min(node.x for node in nodes),
                y=max(node.y + node.height for node in nodes) + 80,
                on_board=frozenset(node.id for node in nodes),
            )
            nodes.extend(note_nodes)
        synthesized_fallback = False
    else:
        nodes, edges = [], []
        synthesized_fallback = True

    if not nodes:
        nodes, edges = _synthesize_fallback_board(
            paper=paper,
            media_kind=media_kind,
            guide=guide if isinstance(guide, Mapping) else None,
            annotations_doc=annotations_doc,
            web_highlights=web_highlights,
            web_snapshot=web_snapshot,
            curated_materials=curated_materials,
            data_root=data_root,
            pdf_path=pdf_path,
            registry=registry,
        )
        synthesized_fallback = True

    origin_url = str(paper.get("origin_url") or paper.get("source_url") or "").strip()
    return CanvasExportBundle(
        paper_id=paper_id,
        title=_xml_safe_text(paper.get("title") or paper_id).strip() or paper_id,
        authors=_paper_authors(paper),
        year=str(paper.get("year") or "").strip(),
        sha256=sha256,
        media_kind=media_kind,
        origin_url=origin_url,
        doi=_xml_safe_text(paper.get("doi") or "").strip(),
        arxiv_id=_xml_safe_text(paper.get("arxiv_id") or "").strip(),
        synthesized_fallback=synthesized_fallback,
        nodes=nodes,
        edges=edges,
        assets=list(registry.assets),
    )


# ---------------------------------------------------------------------------
# 3. Obsidian JSON Canvas 1.0 (`.canvas`) & ZIP Bundle Exporter
# ---------------------------------------------------------------------------


def _format_obsidian_card_markdown(node: ExportNode) -> str:
    parts: list[str] = []
    if node.asset is not None:
        parts.append(f"![[{node.asset.zip_rel_path}]]")

    loc_suffix = f" ({node.locator_label})" if node.locator_label else ""
    if node.kind == "material":
        parts.append(f"**{node.title}**{loc_suffix}")
    else:
        parts.append(f"### {node.title}{loc_suffix}")

    if node.tex:
        parts.append(f"$$\n{node.tex}\n$$")
    if node.quote and node.quote not in node.markdown:
        quoted = "\n".join(f"> {line}" for line in node.quote.splitlines() if line.strip())
        if quoted:
            parts.append(quoted)
    if node.markdown:
        parts.append(node.markdown)
    return "\n\n".join(p for p in parts if p).strip()


def export_obsidian_canvas_json(bundle: CanvasExportBundle | Mapping[str, Any]) -> str:
    """Serialize a `CanvasExportBundle` (or raw canvas mapping) to JSON Canvas 1.0."""
    if isinstance(bundle, CanvasExportBundle):
        # Put group nodes first so Obsidian renders groups underneath cards.
        ordered_nodes = [
            *[n for n in bundle.nodes if n.kind == "group"],
            *[n for n in bundle.nodes if n.kind != "group"],
        ]
        canvas_nodes: list[dict[str, Any]] = []
        for node in ordered_nodes:
            if node.kind == "group":
                entry: dict[str, Any] = {
                    "id": node.id,
                    "type": "group",
                    "label": node.title,
                    "x": int(node.x),
                    "y": int(node.y),
                    "width": int(node.width),
                    "height": int(node.height),
                }
            else:
                entry = {
                    "id": node.id,
                    "type": "text",
                    "text": _format_obsidian_card_markdown(node),
                    "x": int(node.x),
                    "y": int(node.y),
                    "width": int(node.width),
                    "height": int(node.height),
                }
            if node.color:
                entry["color"] = node.color
            canvas_nodes.append(entry)

        canvas_edges: list[dict[str, Any]] = []
        for edge in bundle.edges:
            e_entry: dict[str, Any] = {
                "id": edge.id,
                "fromNode": edge.from_node,
                "toNode": edge.to_node,
            }
            if edge.from_side in VALID_SIDES:
                e_entry["fromSide"] = edge.from_side
            if edge.to_side in VALID_SIDES:
                e_entry["toSide"] = edge.to_side
            if edge.label:
                e_entry["label"] = edge.label
            canvas_edges.append(e_entry)

        return json.dumps(
            {"nodes": canvas_nodes, "edges": canvas_edges},
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )

    # Support dict bundle input cleanly for standalone callers.
    registry = _AssetRegistry()
    nodes, edges = _build_nodes_and_edges_from_object_canvas(
        bundle,
        media_kind="pdf",
        data_root=Path("."),
        paper={"id": "paper", "sha256": "0" * 64},
        pdf_path=None,
        web_snapshot=None,
        curation_by_id={},
        registry=registry,
    )
    temp_bundle = CanvasExportBundle(
        paper_id=str(bundle.get("paper_id") or "paper"),
        title=str(bundle.get("title") or "Canvas"),
        authors=[],
        year="",
        sha256=str(bundle.get("sha256") or ""),
        media_kind="pdf",
        nodes=nodes,
        edges=edges,
        assets=[],
    )
    return export_obsidian_canvas_json(temp_bundle)


def _render_obsidian_markdown(bundle: CanvasExportBundle) -> str:
    lines: list[str] = ["---"]
    lines.append(f"title: {_yaml_quote(bundle.title)}")
    lines.append(f"paper_id: {_yaml_quote(bundle.paper_id)}")
    lines.append(f"source_sha256: {_yaml_quote(bundle.sha256)}")
    if bundle.year:
        lines.append(f"year: {_yaml_quote(bundle.year)}")
    if bundle.authors:
        lines.append("authors:")
        for author in bundle.authors:
            lines.append(f"  - {_yaml_quote(author)}")
    if bundle.doi:
        lines.append(f"doi: {_yaml_quote(bundle.doi)}")
    if bundle.arxiv_id:
        lines.append(f"arxiv_id: {_yaml_quote(bundle.arxiv_id)}")
    if bundle.origin_url:
        lines.append(f"origin_url: {_yaml_quote(bundle.origin_url)}")
    lines.append('exported_by: "Xuntu (寻途)"')
    lines.append("---")
    lines.append("")
    lines.append(f"# {bundle.title}")
    lines.append("")

    meta_bits = [
        tr("**作者**：{0}", "、".join(bundle.authors) if bundle.authors else tr("未记录")),
        tr("**年份**：{0}", bundle.year or tr("未知")),
        f"**SHA-256**：`{bundle.sha256}`",
    ]
    lines.append(" · ".join(meta_bits))
    lines.append("")

    lines.append(tr("## 1. 核心笔记与图表对象"))
    lines.append("")
    content_nodes = [n for n in bundle.nodes if n.kind != "group"]
    if not content_nodes:
        lines.append(tr("_暂无笔记或图表对象。_"))
        lines.append("")
    else:
        for idx, node in enumerate(content_nodes, start=1):
            badge = tr("图表/原材") if node.kind == "material" else tr("研读笔记")
            loc = f" `{node.locator_label}`" if node.locator_label else ""
            lines.append(f"### {idx}. [{badge}] {node.title}{loc}")
            lines.append("")
            if node.asset is not None:
                lines.append(f"![[{node.asset.zip_rel_path}]]")
                lines.append("")
            if node.tex:
                lines.append("$$")
                lines.append(node.tex)
                lines.append("$$")
                lines.append("")
            if node.quote and node.quote not in node.markdown:
                for qline in node.quote.splitlines():
                    if qline.strip():
                        lines.append(f"> {qline.strip()}")
                lines.append("")
            if node.markdown:
                lines.append(node.markdown)
                lines.append("")

    lines.append(tr("## 2. 对象关联脉络"))
    lines.append("")
    by_id = {n.id: n for n in bundle.nodes}
    if not bundle.edges:
        lines.append(tr("_暂无显式对象连线。_"))
    else:
        lines.append(tr("| 起点对象 | 关系 | 终点对象 |"))
        lines.append("| --- | --- | --- |")
        for edge in bundle.edges:
            src_title = (
                by_id[edge.from_node].title if edge.from_node in by_id else edge.from_node
            ).replace("|", "\\|")
            dst_title = (
                by_id[edge.to_node].title if edge.to_node in by_id else edge.to_node
            ).replace("|", "\\|")
            rel_txt = (
                edge.label or tr(RELATION_LABELS.get(edge.kind, edge.kind)) or tr("关联")
            ).replace("|", "\\|")
            lines.append(f"| {src_title} | {rel_txt} | {dst_title} |")
    lines.append("")
    return "\n".join(lines)


def export_obsidian_canvas_zip(
    data_root: Path,
    paper: Mapping[str, Any],
    workbench: WorkbenchStore,
) -> bytes:
    """Export Obsidian `.canvas` + companion `.md` + `assets/*.png` into an in-memory ZIP."""
    bundle = build_canvas_export_bundle(data_root, paper, workbench)
    stem = sanitize_export_filename(bundle.title, fallback=bundle.paper_id)
    canvas_json = export_obsidian_canvas_json(bundle)
    note_md = _render_obsidian_markdown(bundle)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{stem}.canvas", canvas_json.encode("utf-8"))
        zf.writestr(tr("{0} - 研读笔记.md", stem), note_md.encode("utf-8"))
        for asset in bundle.assets:
            zf.writestr(asset.zip_rel_path, asset.data)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 4. Pure-Stdlib Office Open XML Word Report (`.docx`) Exporter
# ---------------------------------------------------------------------------

DOCX_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei" w:cs="Calibri"/>
        <w:sz w:val="21"/>
        <w:szCs w:val="21"/>
        <w:color w:val="1E293B"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr>
        <w:spacing w:after="120" w:line="300" w:lineRule="auto"/>
      </w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="60" w:after="140"/></w:pPr>
    <w:rPr>
      <w:b/>
      <w:sz w:val="36"/>
      <w:szCs w:val="36"/>
      <w:color w:val="0F172A"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:keepNext/>
      <w:spacing w:before="280" w:after="140"/>
      <w:pBdr><w:bottom w:val="single" w:sz="6" w:space="4" w:color="CBD5E1"/></w:pBdr>
    </w:pPr>
    <w:rPr>
      <w:b/>
      <w:sz w:val="28"/>
      <w:szCs w:val="28"/>
      <w:color w:val="0F172A"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:keepNext/>
      <w:spacing w:before="200" w:after="80"/>
    </w:pPr>
    <w:rPr>
      <w:b/>
      <w:sz w:val="24"/>
      <w:szCs w:val="24"/>
      <w:color w:val="1D4ED8"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Quote">
    <w:name w:val="Quote"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:ind w:left="360" w:right="240"/>
      <w:pBdr><w:left w:val="single" w:sz="12" w:space="8" w:color="94A3B8"/></w:pBdr>
    </w:pPr>
    <w:rPr>
      <w:i/>
      <w:color w:val="475569"/>
    </w:rPr>
  </w:style>
</w:styles>
"""


def _docx_paragraph(
    text: str,
    *,
    style: str | None = None,
    bold_prefix: str = "",
    muted: bool = False,
) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{_xml_escape(style)}"/></w:pPr>' if style else ""
    runs: list[str] = []
    if bold_prefix:
        runs.append(
            f'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{_xml_escape(bold_prefix)}</w:t></w:r>'
        )
    if text or not runs:
        rpr = '<w:rPr><w:color w:val="64748B"/><w:sz w:val="19"/></w:rPr>' if muted else ""
        runs.append(f'<w:r>{rpr}<w:t xml:space="preserve">{_xml_escape(text)}</w:t></w:r>')
    return f"<w:p>{ppr}{''.join(runs)}</w:p>"


def _docx_inline_image_paragraph(
    asset: ExportAsset, rel_id: str, doc_pr_id: int, alt_text: str
) -> str:
    # 1 px at 96 DPI = 9525 EMU; cap to printable A4/Letter text width (5.8 in = 5_303_520 EMU).
    max_cx = 5_303_520
    max_cy = 5_600_000
    raw_cx = max(95_250, int(asset.width_px) * 9525)
    raw_cy = max(95_250, int(asset.height_px) * 9525)
    ratio = min(1.0, max_cx / raw_cx, max_cy / raw_cy)
    cx = max(95_250, int(round(raw_cx * ratio)))
    cy = max(95_250, int(round(raw_cy * ratio)))
    safe_name = _xml_escape(asset.docx_media_name)
    safe_descr = _xml_escape(alt_text[:200] or asset.docx_media_name)
    return (
        "<w:p>"
        '<w:pPr><w:jc w:val="center"/><w:spacing w:before="80" w:after="120"/></w:pPr>'
        "<w:r><w:drawing>"
        f'<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:docPr id="{doc_pr_id}" name="{safe_name}" descr="{safe_descr}"/>'
        '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        "<a:graphic>"
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        "<pic:pic>"
        f'<pic:nvPicPr><pic:cNvPr id="{doc_pr_id}" name="{safe_name}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{_xml_escape(rel_id)}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        "</pic:pic>"
        "</a:graphicData>"
        "</a:graphic>"
        "</wp:inline>"
        "</w:drawing></w:r>"
        "</w:p>"
    )


def _docx_relations_table(bundle: CanvasExportBundle) -> str:
    by_id = {n.id: n for n in bundle.nodes}

    def cell_xml(text: str, *, header: bool = False, width_dxa: int = 3000) -> str:
        shd = '<w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/>' if header else ""
        rpr = "<w:rPr><w:b/></w:rPr>" if header else ""
        return (
            "<w:tc>"
            f'<w:tcPr><w:tcW w:w="{width_dxa}" w:type="dxa"/>{shd}</w:tcPr>'
            f'<w:p><w:r>{rpr}<w:t xml:space="preserve">{_xml_escape(text)}</w:t></w:r></w:p>'
            "</w:tc>"
        )

    rows_xml: list[str] = [
        "<w:tr>"
        + cell_xml(tr("起点对象"), header=True, width_dxa=3400)
        + cell_xml(tr("关系"), header=True, width_dxa=2200)
        + cell_xml(tr("终点对象"), header=True, width_dxa=3400)
        + "</w:tr>"
    ]
    if not bundle.edges:
        rows_xml.append(
            "<w:tr>"
            + cell_xml(tr("（暂无显式连线）"), width_dxa=3400)
            + cell_xml("—", width_dxa=2200)
            + cell_xml("—", width_dxa=3400)
            + "</w:tr>"
        )
    else:
        for edge in bundle.edges:
            src_node = by_id.get(edge.from_node)
            dst_node = by_id.get(edge.to_node)
            src_txt = (
                f"{src_node.title} [{src_node.locator_label}]"
                if (src_node and src_node.locator_label)
                else (src_node.title if src_node else edge.from_node)
            )
            dst_txt = (
                f"{dst_node.title} [{dst_node.locator_label}]"
                if (dst_node and dst_node.locator_label)
                else (dst_node.title if dst_node else edge.to_node)
            )
            rel_txt = edge.label or tr(RELATION_LABELS.get(edge.kind, edge.kind)) or tr("关联")
            rows_xml.append(
                "<w:tr>"
                + cell_xml(src_txt, width_dxa=3400)
                + cell_xml(rel_txt, width_dxa=2200)
                + cell_xml(dst_txt, width_dxa=3400)
                + "</w:tr>"
            )

    return (
        "<w:tbl>"
        "<w:tblPr>"
        '<w:tblW w:w="9000" w:type="dxa"/>'
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="6" w:space="0" w:color="CBD5E1"/>'
        '<w:left w:val="single" w:sz="6" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="CBD5E1"/>'
        '<w:right w:val="single" w:sz="6" w:space="0" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        "</w:tblBorders>"
        "</w:tblPr>"
        '<w:tblGrid><w:gridCol w:w="3400"/><w:gridCol w:w="2200"/><w:gridCol w:w="3400"/></w:tblGrid>'
        + "".join(rows_xml)
        + "</w:tbl>"
    )


def export_rich_docx_report(
    data_root: Path,
    paper: Mapping[str, Any],
    workbench: WorkbenchStore,
) -> bytes:
    """Build a pure-stdlib Office Open XML `.docx` report with inline cropped PNGs."""
    bundle = build_canvas_export_bundle(data_root, paper, workbench)

    asset_rel_ids: dict[str, str] = {}
    rels_entries: list[str] = [
        '<Relationship Id="rIdStyles" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
    ]
    used_exts: set[str] = {"png"}
    for idx, asset in enumerate(bundle.assets, start=1):
        rid = f"rIdImg{idx}"
        asset_rel_ids[asset.asset_id] = rid
        used_exts.add(asset.ext)
        rels_entries.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="media/{_xml_escape(asset.docx_media_name)}"/>'
        )

    body_parts: list[str] = []
    body_parts.append(_docx_paragraph(bundle.title, style="Title"))
    authors_str = "、".join(bundle.authors) if bundle.authors else tr("未记录作者")
    body_parts.append(
        _docx_paragraph(
            tr(
                "作者：{0}  |  年份：{1}  |  文献 ID：{2}",
                authors_str,
                bundle.year or tr("未知"),
                bundle.paper_id,
            ),
            muted=True,
        )
    )
    body_parts.append(_docx_paragraph(tr("原文 SHA-256：{0}", bundle.sha256), muted=True))
    if bundle.origin_url:
        body_parts.append(_docx_paragraph(tr("来源链接：{0}", bundle.origin_url), muted=True))

    # Section 1
    body_parts.append(_docx_paragraph(tr("1. 核心笔记与图表对象"), style="Heading1"))
    content_nodes = [n for n in bundle.nodes if n.kind != "group"]
    doc_pr_counter = 1
    if not content_nodes:
        body_parts.append(_docx_paragraph(tr("暂无已记录的笔记或图表对象。")))
    else:
        for idx, node in enumerate(content_nodes, start=1):
            kind_tag = tr("图表对象") if node.kind == "material" else tr("核心笔记")
            loc_tag = f" [{node.locator_label}]" if node.locator_label else ""
            body_parts.append(
                _docx_paragraph(f"{idx}. [{kind_tag}] {node.title}{loc_tag}", style="Heading2")
            )
            if node.asset is not None and node.asset.asset_id in asset_rel_ids:
                body_parts.append(
                    _docx_inline_image_paragraph(
                        node.asset,
                        asset_rel_ids[node.asset.asset_id],
                        doc_pr_counter,
                        f"{node.title}{loc_tag}",
                    )
                )
                doc_pr_counter += 1
            if node.tex:
                body_parts.append(_docx_paragraph(node.tex, bold_prefix=tr("公式：")))
            if node.quote and node.quote not in node.markdown:
                quote_loc = f"（{node.locator_label}）" if node.locator_label else ""
                body_parts.append(_docx_paragraph(f"{node.quote}{quote_loc}", style="Quote"))
            if node.markdown:
                for para in node.markdown.split("\n"):
                    stripped = para.strip()
                    if stripped:
                        body_parts.append(_docx_paragraph(stripped))

    # Section 2
    body_parts.append(_docx_paragraph(tr("2. 对象关联脉络表"), style="Heading1"))
    body_parts.append(_docx_relations_table(bundle))
    body_parts.append(
        "<w:sectPr>"
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="720" w:footer="720" w:gutter="0"/>'
        "</w:sectPr>"
    )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        "<w:document "
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        "<w:body>" + "".join(body_parts) + "</w:body></w:document>"
    )

    ext_defaults = "".join(
        f'<Default Extension="{_xml_escape(ext)}" ContentType="{_xml_escape(EXT_TO_MIME.get(ext, "image/png"))}"/>'
        for ext in sorted(used_exts)
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + ext_defaults
        + '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels_entries)
        + "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels_xml.encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
        zf.writestr("word/styles.xml", DOCX_STYLES_XML.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", doc_rels_xml.encode("utf-8"))
        for asset in bundle.assets:
            zf.writestr(f"word/media/{asset.docx_media_name}", asset.data)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 5. Standalone Print-Friendly HTML5 Report Exporter
# ---------------------------------------------------------------------------


def _side_anchor_point(node: ExportNode, side: CanvasSide | None) -> tuple[float, float]:
    if side == "top":
        return float(node.x) + node.width * 0.5, float(node.y)
    if side == "bottom":
        return float(node.x) + node.width * 0.5, float(node.y + node.height)
    if side == "left":
        return float(node.x), float(node.y) + node.height * 0.5
    return float(node.x + node.width), float(node.y) + node.height * 0.5


def _render_svg_overview(bundle: CanvasExportBundle, data_uris: Mapping[str, str]) -> str:
    if not bundle.nodes:
        return ""
    pad = 48
    min_x = min(n.x for n in bundle.nodes) - pad
    min_y = min(n.y for n in bundle.nodes) - pad
    max_x = max(n.x + n.width for n in bundle.nodes) + pad
    max_y = max(n.y + n.height for n in bundle.nodes) + pad
    vb_w = max(320, max_x - min_x)
    vb_h = max(220, max_y - min_y)

    by_id = {n.id: n for n in bundle.nodes}
    svg_parts: list[str] = [
        f'<svg class="canvas-overview-svg" viewBox="{min_x} {min_y} {vb_w} {vb_h}" '
        f'xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{tr("对象白板脉络总览")}">',
        "<defs>"
        '<marker id="xuntu-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/>'
        "</marker>"
        "</defs>",
    ]

    # Groups first
    for group in (n for n in bundle.nodes if n.kind == "group"):
        accent = _css_hex_for_color(group.color, "#94a3b8")
        svg_parts.append(
            f'<g class="svg-group">'
            f'<rect x="{group.x}" y="{group.y}" width="{group.width}" height="{group.height}" '
            f'rx="14" fill="#f8fafc" stroke="{accent}" stroke-width="1.5" stroke-dasharray="6 4"/>'
            f'<text x="{group.x + 16}" y="{group.y + 28}" fill="#334155" '
            f'font-size="15" font-weight="600">{_html_escape(group.title[:48])}</text>'
            "</g>"
        )

    # Edges
    for edge in bundle.edges:
        src = by_id.get(edge.from_node)
        dst = by_id.get(edge.to_node)
        if src is None or dst is None:
            continue
        x1, y1 = _side_anchor_point(src, edge.from_side)
        x2, y2 = _side_anchor_point(dst, edge.to_side)
        mx = (x1 + x2) * 0.5
        my = (y1 + y2) * 0.5
        svg_parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            'stroke="#64748b" stroke-width="2" marker-end="url(#xuntu-arrow)"/>'
        )
        lbl = edge.label or tr(RELATION_LABELS.get(edge.kind, edge.kind))
        if lbl:
            short_lbl = lbl[:22]
            pill_w = max(56, len(short_lbl) * 14 + 16)
            svg_parts.append(
                f'<rect x="{mx - pill_w * 0.5:.1f}" y="{my - 12:.1f}" '
                f'width="{pill_w}" height="22" rx="11" fill="#ffffff" stroke="#cbd5e1" stroke-width="1"/>'
                f'<text x="{mx:.1f}" y="{my + 3:.1f}" text-anchor="middle" '
                f'fill="#334155" font-size="12">{_html_escape(short_lbl)}</text>'
            )

    # Cards
    for node in (n for n in bundle.nodes if n.kind != "group"):
        accent = _css_hex_for_color(node.color, "#0284c7" if node.kind == "material" else "#2563eb")
        title_line = node.title[:34] + ("…" if len(node.title) > 34 else "")
        loc_badge = f"[{node.locator_label}] " if node.locator_label else ""
        snippet_src = node.markdown or node.quote or node.tex
        snippet = snippet_src.replace("\n", " ").strip()[:44]
        if len(snippet_src.strip()) > 44:
            snippet += "…"

        card_inner: list[str] = [
            f'<rect x="{node.x}" y="{node.y}" width="{node.width}" height="{node.height}" '
            'rx="10" fill="#ffffff" stroke="#cbd5e1" stroke-width="1.5"/>',
            f'<rect x="{node.x}" y="{node.y}" width="{node.width}" height="6" rx="3" fill="{accent}"/>',
            f'<text x="{node.x + 14}" y="{node.y + 28}" fill="#0f172a" '
            f'font-size="14" font-weight="600">{_html_escape(loc_badge + title_line)}</text>',
        ]
        if node.asset is not None and node.asset.asset_id in data_uris:
            img_y = node.y + 40
            img_h = max(60, node.height - 76)
            img_w = max(80, node.width - 28)
            card_inner.append(
                f'<image href="{data_uris[node.asset.asset_id]}" '
                f'x="{node.x + 14}" y="{img_y}" width="{img_w}" height="{img_h}" '
                'preserveAspectRatio="xMidYMid meet"/>'
            )
            if snippet:
                card_inner.append(
                    f'<text x="{node.x + 14}" y="{node.y + node.height - 12}" '
                    f'fill="#64748b" font-size="12">{_html_escape(snippet)}</text>'
                )
        elif snippet:
            card_inner.append(
                f'<text x="{node.x + 14}" y="{node.y + 54}" '
                f'fill="#475569" font-size="12.5">{_html_escape(snippet)}</text>'
            )
        svg_parts.append('<g class="svg-node">' + "".join(card_inner) + "</g>")

    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def _render_safe_markdown_html(markdown_text: str) -> str:
    """Render plain paragraphs/lists/quotes into strictly HTML-escaped markup (zero raw HTML)."""
    if not markdown_text.strip():
        return ""
    blocks: list[str] = []
    list_buf: list[str] = []

    def flush_list() -> None:
        if list_buf:
            items_html = "".join(f"<li>{item}</li>" for item in list_buf)
            blocks.append(f"<ul>{items_html}</ul>")
            list_buf.clear()

    for raw_line in markdown_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            flush_list()
            continue
        if stripped.startswith(("- ", "* ")):
            list_buf.append(_html_escape(stripped[2:].strip()))
            continue
        flush_list()
        if stripped.startswith(">"):
            blocks.append(f"<blockquote>{_html_escape(stripped.lstrip('> ').strip())}</blockquote>")
        else:
            blocks.append(f"<p>{_html_escape(stripped)}</p>")
    flush_list()
    return "\n".join(blocks)


def export_standalone_html_report(
    data_root: Path,
    paper: Mapping[str, Any],
    workbench: WorkbenchStore,
) -> str:
    """Export a self-contained, print-friendly (`@media print`) HTML5 report."""
    bundle = build_canvas_export_bundle(data_root, paper, workbench)
    data_uris: dict[str, str] = {
        asset.asset_id: f"data:{asset.mime_type};base64,{base64.b64encode(asset.data).decode('ascii')}"
        for asset in bundle.assets
    }
    svg_diagram = _render_svg_overview(bundle, data_uris)
    by_id = {n.id: n for n in bundle.nodes}

    cards_html: list[str] = []
    for idx, node in enumerate((n for n in bundle.nodes if n.kind != "group"), start=1):
        accent = _css_hex_for_color(node.color, "#0284c7" if node.kind == "material" else "#2563eb")
        kind_badge = tr("图表 / 原材") if node.kind == "material" else tr("核心笔记")
        loc_html = (
            f'<span class="locator-badge">{_html_escape(node.locator_label)}</span>'
            if node.locator_label
            else ""
        )
        figure_html = ""
        if node.asset is not None and node.asset.asset_id in data_uris:
            figure_html = (
                '<figure class="crop-figure">'
                f'<img src="{data_uris[node.asset.asset_id]}" '
                f'alt="{_html_escape(node.title)}" loading="lazy"/>'
                "</figure>"
            )
        tex_html = (
            f'<pre class="formula-box"><code>{_html_escape(node.tex)}</code></pre>'
            if node.tex
            else ""
        )
        quote_html = (
            f'<blockquote class="source-quote">{_html_escape(node.quote)}</blockquote>'
            if (node.quote and node.quote not in node.markdown)
            else ""
        )
        body_html = _render_safe_markdown_html(node.markdown)
        cards_html.append(
            f'<article class="report-card" style="border-top: 4px solid {accent};">'
            '<header class="card-header">'
            f'<span class="kind-pill">{kind_badge}</span>'
            f"<h3>{idx}. {_html_escape(node.title)}</h3>"
            f"{loc_html}"
            "</header>"
            f"{figure_html}{tex_html}{quote_html}{body_html}"
            "</article>"
        )

    rel_rows_html: list[str] = []
    for edge in bundle.edges:
        src = by_id.get(edge.from_node)
        dst = by_id.get(edge.to_node)
        src_txt = src.title if src else edge.from_node
        dst_txt = dst.title if dst else edge.to_node
        rel_txt = edge.label or tr(RELATION_LABELS.get(edge.kind, edge.kind)) or tr("关联")
        rel_rows_html.append(
            "<tr>"
            f"<td>{_html_escape(src_txt)}</td>"
            f'<td><span class="rel-badge">{_html_escape(rel_txt)}</span></td>'
            f"<td>{_html_escape(dst_txt)}</td>"
            "</tr>"
        )
    if not rel_rows_html:
        rel_rows_html.append(
            f'<tr><td colspan="3" class="muted-cell">{tr("暂无显式对象连线")}</td></tr>'
        )

    authors_str = "、".join(bundle.authors) if bundle.authors else tr("未记录作者")
    safe_url_html = ""
    if bundle.origin_url.lower().startswith(("http://", "https://")):
        esc_url = _html_escape(bundle.origin_url)
        safe_url_html = f' · <span>{tr("来源：")}<a href="{esc_url}" rel="noopener noreferrer">{esc_url}</a></span>'

    return f"""<!DOCTYPE html>
<html lang="{language_tag()}">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>{_html_escape(bundle.title)} — {tr("寻途图文研读报告")}</title>
  <style>
    :root {{
      color-scheme: light;
      --ink: #0f172a;
      --muted: #475569;
      --line: #cbd5e1;
      --surface: #ffffff;
      --bg: #f8fafc;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 32px 20px 56px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      color: var(--ink);
      background: var(--bg);
      line-height: 1.65;
    }}
    .report-shell {{
      max-width: 980px;
      margin: 0 auto;
    }}
    .report-header {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 24px 28px;
      margin-bottom: 24px;
    }}
    .report-header h1 {{
      margin: 0 0 10px;
      font-size: 1.65rem;
      line-height: 1.35;
    }}
    .meta-line {{
      margin: 4px 0;
      font-size: 0.9rem;
      color: var(--muted);
      word-break: break-all;
    }}
    .report-section {{
      margin-top: 28px;
    }}
    .report-section h2 {{
      font-size: 1.2rem;
      border-bottom: 2px solid var(--line);
      padding-bottom: 8px;
      margin-bottom: 16px;
    }}
    .svg-frame {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 12px;
      overflow-x: auto;
    }}
    .canvas-overview-svg {{
      width: 100%;
      height: auto;
      max-height: 560px;
      display: block;
    }}
    .cards-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(420px, 1fr));
      gap: 16px;
    }}
    .report-card {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 16px 20px;
    }}
    .card-header {{
      display: flex;
      align-items: baseline;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 10px;
    }}
    .card-header h3 {{
      margin: 0;
      font-size: 1.05rem;
      flex: 1 1 auto;
    }}
    .kind-pill, .locator-badge, .rel-badge {{
      font-size: 0.78rem;
      padding: 2px 8px;
      border-radius: 999px;
      background: #f1f5f9;
      border: 1px solid var(--line);
      color: var(--muted);
      white-space: nowrap;
    }}
    .crop-figure {{
      margin: 10px 0 12px;
      text-align: center;
      background: #f8fafc;
      border: 1px solid #e2e8f0;
      border-radius: 8px;
      padding: 8px;
    }}
    .crop-figure img {{
      max-width: 100%;
      max-height: 360px;
      height: auto;
      display: inline-block;
    }}
    .source-quote {{
      margin: 8px 0;
      padding: 8px 12px;
      border-left: 3px solid #94a3b8;
      background: #f8fafc;
      color: var(--muted);
      font-size: 0.92rem;
    }}
    .formula-box {{
      margin: 8px 0;
      padding: 10px 12px;
      background: #f1f5f9;
      border-radius: 8px;
      overflow-x: auto;
      font-size: 0.88rem;
    }}
    .relations-table {{
      width: 100%;
      border-collapse: collapse;
      background: var(--surface);
      border: 1px solid var(--line);
    }}
    .relations-table th, .relations-table td {{
      border: 1px solid var(--line);
      padding: 10px 12px;
      text-align: left;
      font-size: 0.92rem;
    }}
    .relations-table th {{
      background: #f1f5f9;
    }}
    .muted-cell {{
      color: var(--muted);
      text-align: center;
    }}
    @media print {{
      @page {{ margin: 14mm; }}
      body {{
        background: #ffffff;
        padding: 0;
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }}
      .report-shell {{ max-width: none; }}
      .cards-grid {{ display: block; }}
      .report-card, .crop-figure, .relations-table tr {{
        break-inside: avoid;
        page-break-inside: avoid;
        margin-bottom: 12px;
      }}
      .svg-frame {{
        break-inside: avoid;
        page-break-inside: avoid;
      }}
    }}
  </style>
</head>
<body>
  <main class="report-shell">
    <header class="report-header">
      <h1>{_html_escape(bundle.title)}</h1>
      <p class="meta-line">
        <span>{tr("作者：{0}", _html_escape(authors_str))}</span> ·
        <span>{tr("年份：{0}", _html_escape(bundle.year or tr("未知")))}</span> ·
        <span>{tr("文献标识：")}<code>{_html_escape(bundle.paper_id)}</code></span>{safe_url_html}
      </p>
      <p class="meta-line">{tr("原文 SHA-256：{0}", "")}<code>{_html_escape(bundle.sha256)}</code></p>
    </header>

    <section class="report-section">
      <h2>{tr("对象白板脉络总览")}</h2>
      <div class="svg-frame">
        {svg_diagram}
      </div>
    </section>

    <section class="report-section">
      <h2>{tr("1. 核心笔记与图表对象")}</h2>
      <div class="cards-grid">
        {"".join(cards_html)}
      </div>
    </section>

    <section class="report-section">
      <h2>{tr("2. 对象关联脉络表")}</h2>
      <table class="relations-table">
        <thead>
          <tr><th>{tr("起点对象")}</th><th>{tr("关系")}</th><th>{tr("终点对象")}</th></tr>
        </thead>
        <tbody>
          {"".join(rel_rows_html)}
        </tbody>
      </table>
    </section>
  </main>
</body>
</html>
"""
