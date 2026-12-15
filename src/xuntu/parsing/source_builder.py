"""Canonical PDF rendering and metrail-source@1 + chunks.jsonl artifact builder.

Produces lossless source snapshots and RAG chunks matching the exact protocol
defined by metrail (`metrail-source@1` + `chunks.jsonl`) so downstream
verification, evidence anchoring, and extraction treat local VLM and hosted
metrail outputs identically.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
import threading
import zlib
from contextlib import suppress
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

MAX_RENDER_EDGE_PX = 1600
# PDFium's C runtime is not thread-safe across concurrent document/render calls.
PDFIUM_LOCK = threading.Lock()
_PDFIUM_LOCK = PDFIUM_LOCK


@dataclass(frozen=True)
class PageBlock:
    text: str
    kind: str = "paragraph"
    bbox: dict[str, float] | None = None


@dataclass(frozen=True)
class PageTable:
    rows: list[list[str | None]]
    bbox: dict[str, float] | None = None
    caption: str | None = None


@dataclass(frozen=True)
class PageFigure:
    caption: str | None = None
    bbox: dict[str, float] | None = None


@dataclass(frozen=True)
class ParsedPage:
    index: int
    width: float
    height: float
    blocks: list[PageBlock] = field(default_factory=list)
    tables: list[PageTable] = field(default_factory=list)
    figures: list[PageFigure] = field(default_factory=list)


def encode_png(rgb_rows: bytes, width: int, height: int, *, channels: int = 3) -> bytes:
    """Encode packed 8-bit RGB/RGBA scanlines into a valid PNG without Pillow."""
    if width <= 0 or height <= 0:
        raise ValueError("Invalid image dimensions")
    if channels == 3:
        color_type = 2  # Truecolour RGB
    elif channels == 4:
        color_type = 6  # Truecolour with alpha
    elif channels == 1:
        color_type = 0  # Grayscale
    else:
        raise ValueError(f"Unsupported channel count: {channels}")
    row_bytes = width * channels
    if len(rgb_rows) != row_bytes * height:
        raise ValueError("Pixel buffer size does not match dimensions")

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = bytearray((row_bytes + 1) * height)
    for y in range(height):
        src_start = y * row_bytes
        dst_start = y * (row_bytes + 1)
        raw[dst_start] = 0  # Filter type 0 (None)
        raw[dst_start + 1 : dst_start + 1 + row_bytes] = rgb_rows[src_start : src_start + row_bytes]

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def render_pdf_page_bitmap(
    pdf_path: Path,
    page_index: int,
    *,
    scale: float = 2.0,
    max_edge_px: int = MAX_RENDER_EDGE_PX,
) -> tuple[bytes, int, int, int, int, float, float]:
    """Render one 0-based PDF page via pypdfium2.

    Returns `(raw_buf, img_w, img_h, stride, channels, page_w_pt, page_h_pt)`.
    """
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            if not 0 <= page_index < len(doc):
                raise ValueError(f"Page index out of range: {page_index}")
            page = doc[page_index]
            try:
                page_w, page_h = page.get_size()
                page_w = max(float(page_w), 1.0)
                page_h = max(float(page_h), 1.0)
                effective_scale = float(scale)
                longest = max(page_w, page_h)
                if longest * effective_scale > max_edge_px:
                    effective_scale = max(0.5, max_edge_px / longest)
                bitmap = page.render(scale=effective_scale, rev_byteorder=True)
                try:
                    return (
                        bytes(bitmap.buffer),
                        int(bitmap.width),
                        int(bitmap.height),
                        int(bitmap.stride),
                        int(bitmap.n_channels),
                        page_w,
                        page_h,
                    )
                finally:
                    bitmap.close()
            finally:
                page.close()
        finally:
            doc.close()


def pack_bitmap_region_rgb(
    raw_buf: bytes,
    *,
    stride: int,
    channels: int,
    px0: int,
    py0: int,
    px1: int,
    py1: int,
) -> tuple[bytes, int]:
    """Slice a pixel rectangle `[px0, py0, px1, py1]` into packed RGB or Gray bytes (C-speed slices)."""
    crop_w = px1 - px0
    crop_h = py1 - py0
    if channels not in (1, 3, 4):
        raise ValueError(f"Unsupported channel count: {channels}")

    row_src_bytes = crop_w * channels
    if px0 == 0 and stride == row_src_bytes and py0 == 0:
        packed_src = raw_buf[: row_src_bytes * crop_h]
    else:
        packed_src = b"".join(
            raw_buf[(py0 + row) * stride + px0 * channels : (py0 + row) * stride + px1 * channels]
            for row in range(crop_h)
        )

    if channels == 4:
        rgb = bytearray(crop_w * crop_h * 3)
        rgb[0::3] = packed_src[0::4]
        rgb[1::3] = packed_src[1::4]
        rgb[2::3] = packed_src[2::4]
        return bytes(rgb), 3
    return packed_src, channels


def render_pdf_page_png(
    pdf_path: Path,
    page_index: int,
    *,
    scale: float = 2.0,
    max_edge_px: int = MAX_RENDER_EDGE_PX,
) -> tuple[bytes, int, int]:
    """Render one 0-based PDF page to PNG bytes using pypdfium2."""
    raw_buf, width, height, stride, channels, _, _ = render_pdf_page_bitmap(
        pdf_path, page_index, scale=scale, max_edge_px=max_edge_px
    )
    packed, out_channels = pack_bitmap_region_rgb(
        raw_buf, stride=stride, channels=channels, px0=0, py0=0, px1=width, py1=height
    )
    return encode_png(packed, width, height, channels=out_channels), width, height


def sanitize_bbox(box: Any, width: float, height: float) -> dict[str, float] | None:
    """Return a valid top-left PDF-point bbox dict or None if invalid/out-of-range."""
    if not isinstance(box, dict):
        return None
    try:
        x0 = float(box["x0"])
        y0 = float(box["y0"])
        x1 = float(box["x1"])
        y1 = float(box["y1"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        return None
    if not (0.0 <= x0 < x1 <= width and 0.0 <= y0 < y1 <= height):
        return None
    return {
        "x0": round(x0, 2),
        "y0": round(y0, 2),
        "x1": round(x1, 2),
        "y1": round(y1, 2),
    }


def bbox_from_norm1000(coords: Any, width: float, height: float) -> dict[str, float] | None:
    """Convert a [x0, y0, x1, y1] 0..1000 normalized box into top-left PDF points."""
    if not isinstance(coords, list) or len(coords) != 4:
        return None
    try:
        vals = [float(v) for v in coords]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    x0, y0, x1, y1 = vals
    if not (0.0 <= x0 < x1 <= 1000.0 and 0.0 <= y0 < y1 <= 1000.0):
        return None
    return sanitize_bbox(
        {
            "x0": (x0 / 1000.0) * width,
            "y0": (y0 / 1000.0) * height,
            "x1": (x1 / 1000.0) * width,
            "y1": (y1 / 1000.0) * height,
        },
        width,
        height,
    )


def table_to_markdown(rows: list[list[str | None]]) -> str:
    """Render a grid of cells as GFM markdown matching metrail's table chunk format."""
    if not rows:
        return ""
    ncols = max((len(r) for r in rows), default=0)
    if ncols == 0:
        return ""

    def fmt_row(row: list[str | None]) -> str:
        padded = list(row) + [""] * (ncols - len(row))
        cells = [(c or "").replace("\n", " ").replace("|", "\\|").strip() for c in padded]
        return "| " + " | ".join(cells) + " |"

    header = fmt_row(rows[0])
    sep = "| " + " | ".join("---" for _ in range(ncols)) + " |"
    body = [fmt_row(r) for r in rows[1:]]
    return "\n".join([header, sep, *body])


def _producer_code_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parent
    hashes: dict[str, str] = {}
    for name in (
        "source_builder.py",
        "local_vlm.py",
        "document.py",
        "pdf_figure_extractor.py",
        "vlm_bbox_loop.py",
    ):
        path = root / name
        if path.is_file():
            hashes[f"parsing/{name}"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def _package_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for pkg in ("xuntu", "pypdfium2", "pypdf"):
        with suppress(PackageNotFoundError):
            versions[pkg] = version(pkg)
    return versions


def build_canonical_artifacts(
    *,
    pages: list[ParsedPage],
    source_sha256: str,
    source_name: str,
    parser: str,
    config: dict[str, Any],
    parser_metadata: dict[str, Any],
    duration_ms: int,
    reading_order: str = "vlm_page_order",
) -> tuple[bytes, bytes]:
    """Build canonical (chunks.jsonl bytes, metrail-source@1 structure.json bytes)."""
    structure_pages: list[dict[str, Any]] = []
    chunk_lines: list[str] = []

    for page in pages:
        prefix = f"p{page.index:03d}"
        text_layers: list[dict[str, Any]] = []
        clean_blocks = [b for b in page.blocks if b.text.strip()]
        if clean_blocks:
            layer_id = f"{prefix}-vlm"
            layer_text = ""
            units: list[dict[str, Any]] = []
            for idx, block in enumerate(clean_blocks):
                if idx:
                    layer_text += "\n"
                start = len(layer_text)
                layer_text += block.text
                bbox = sanitize_bbox(block.bbox, page.width, page.height)
                units.append(
                    {
                        "id": f"{layer_id}-{idx}",
                        "kind": "ocr_block",
                        "block_kind": block.kind,
                        "text": block.text,
                        "start": start,
                        "end": len(layer_text),
                        "order": idx,
                        "bbox": bbox,
                    }
                )
                chunk_lines.append(
                    json.dumps(
                        {
                            "id": f"{prefix}_t{idx}",
                            "source": source_name,
                            "page": page.index,
                            "kind": "text",
                            "text": block.text,
                            "image_path": None,
                            "bbox": bbox,
                            "metadata": {"block_kind": block.kind, "parser": parser},
                        },
                        ensure_ascii=False,
                    )
                )
            text_layers.append({"id": layer_id, "text": layer_text, "units": units})

        tables_out: list[dict[str, Any]] = []
        for t_idx, table in enumerate(page.tables):
            rows = [
                [cell if (cell is None or isinstance(cell, str)) else str(cell) for cell in row]
                for row in table.rows
                if isinstance(row, list)
            ]
            if not rows:
                continue
            ident = f"{prefix}-table-{t_idx}"
            bbox = sanitize_bbox(table.bbox, page.width, page.height)
            cells = []
            for r_idx, row in enumerate(rows):
                for c_idx, val in enumerate(row):
                    cells.append(
                        {
                            "id": f"{ident}-r{r_idx}-c{c_idx}",
                            "row": r_idx,
                            "column": c_idx,
                            "text": val,
                            "bbox": None,
                        }
                    )
            tables_out.append(
                {
                    "id": ident,
                    "bbox": bbox,
                    "caption": table.caption.strip()
                    if isinstance(table.caption, str) and table.caption.strip()
                    else None,
                    "rows": rows,
                    "cells": cells,
                    "interpretation": "unreviewed",
                    "header_roles": None,
                    "caption_id": None,
                }
            )
            md = table_to_markdown(rows)
            if table.caption:
                md = f"{table.caption.strip()}\n\n{md}" if md else table.caption.strip()
            if md:
                chunk_lines.append(
                    json.dumps(
                        {
                            "id": f"{prefix}_tbl{t_idx}",
                            "source": source_name,
                            "page": page.index,
                            "kind": "table",
                            "text": md,
                            "image_path": None,
                            "bbox": bbox,
                            "metadata": {
                                "parser": parser,
                                **({"caption": table.caption.strip()} if table.caption else {}),
                            },
                        },
                        ensure_ascii=False,
                    )
                )

        figures_out: list[dict[str, Any]] = []
        for f_idx, figure in enumerate(page.figures):
            ident = f"{prefix}-figure-{f_idx}"
            bbox = sanitize_bbox(figure.bbox, page.width, page.height)
            caption = (
                figure.caption.strip()
                if isinstance(figure.caption, str) and figure.caption.strip()
                else None
            )
            figures_out.append(
                {
                    "id": ident,
                    "bbox": bbox,
                    "caption": caption,
                    "caption_id": None,
                }
            )
            if caption:
                chunk_lines.append(
                    json.dumps(
                        {
                            "id": f"{prefix}_fig{f_idx}",
                            "source": source_name,
                            "page": page.index,
                            "kind": "figure",
                            "text": caption,
                            "image_path": None,
                            "bbox": bbox,
                            "metadata": {"parser": parser},
                        },
                        ensure_ascii=False,
                    )
                )

        structure_pages.append(
            {
                "index": page.index,
                "width": float(page.width),
                "height": float(page.height),
                "text_layers": text_layers,
                "tables": tables_out,
                "figures": figures_out,
            }
        )

    payload: dict[str, Any] = {
        "schema": "metrail-source@1",
        "source_sha256": source_sha256,
        "source_name": source_name,
        "parser": parser,
        "versions": _package_versions(),
        "parser_metadata": parser_metadata,
        "config": config,
        "page_base": 0,
        "offset_unit": "unicode_codepoint",
        "coordinates": "pdf_points_top_left",
        "reading_order": reading_order,
        "producer_code_sha256": _producer_code_hashes(),
        "pages": structure_pages,
    }
    encoded_for_hash = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    payload["snapshot_id"] = hashlib.sha256(encoded_for_hash).hexdigest()
    payload["run"] = {"duration_ms": max(0, int(duration_ms))}

    chunks_bytes = ("\n".join(chunk_lines) + ("\n" if chunk_lines else "")).encode("utf-8")
    structure_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return chunks_bytes, structure_bytes
