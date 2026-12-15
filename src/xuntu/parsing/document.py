"""Normalize parser exports without claiming absent evidence coordinates."""

import hashlib
import json
import math
import re
from pathlib import Path

from pypdf import PdfReader


def inspect_pdf(path: Path) -> dict:
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError("文件不是有效的 PDF")
    pdf = PdfReader(path)
    if pdf.is_encrypted:
        raise ValueError("暂不支持加密 PDF")
    if not 1 <= len(pdf.pages) <= 400:
        raise ValueError("展示版支持 1–400 页的 PDF")
    return {
        "pages": [
            {
                "width": float(p.mediabox.width),
                "height": float(p.mediabox.height),
                "rotation": p.rotation,
            }
            for p in pdf.pages
        ]
    }


def normalize(raw: str, info: dict) -> list[dict]:
    blocks, seen = [], set()
    for line in raw.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        ident, page = item.get("id"), item.get("page")
        if not isinstance(ident, str) or not ident or ident in seen:
            raise ValueError("解析产物包含重复或无效的块 ID")
        if (
            not isinstance(page, int)
            or isinstance(page, bool)
            or not 0 <= page < len(info["pages"])
        ):
            raise ValueError("解析产物页码超出原文范围")
        text = item.get("text", "")
        if not isinstance(text, str):
            raise ValueError("解析产物文本字段无效")
        seen.add(ident)
        size = info["pages"][page]
        bbox = item.get("bbox")
        region = None
        # metrail uses top-left PDF points. Rotated pages stay page-level until mapped.
        if isinstance(bbox, dict) and size["rotation"] % 360 == 0:
            try:
                x0, y0, x1, y1 = [float(bbox[k]) for k in ("x0", "y0", "x1", "y1")]
                if 0 <= x0 < x1 <= size["width"] and 0 <= y0 < y1 <= size["height"]:
                    region = [
                        x0 / size["width"],
                        y0 / size["height"],
                        x1 / size["width"],
                        y1 / size["height"],
                    ]
            except (KeyError, TypeError, ValueError):
                pass
        asset = item.get("image_path")
        if asset and (
            not isinstance(asset, str)
            or not re.fullmatch(r"[\w./-]+", asset)
            or ".." in asset.split("/")
        ):
            asset = None
        metadata = item.get("metadata")
        block_kind = (
            metadata.get("block_kind")
            if isinstance(metadata, dict) and isinstance(metadata.get("block_kind"), str)
            else None
        )
        blocks.append(
            {
                "id": ident,
                "page": page + 1,
                "kind": item.get("kind", "text"),
                **({"block_kind": block_kind} if block_kind else {}),
                "text": text,
                "bbox": region,
                "location": "region" if region else "page",
                "image": asset,
            }
        )
    if not blocks:
        raise ValueError("服务没有返回可用文档块")
    return blocks


def normalize_structure(payload: dict, info: dict, source_sha256: str) -> list[dict]:
    """Validate a source snapshot before it can anchor any field-level evidence."""
    if payload.get("schema") == "mineru-source@1":
        # MinerU's ZIP limits reuse paper_store, which imports inspect_pdf here.
        # Lazy dispatch keeps that dependency from becoming an import cycle.
        from xuntu.parsing.mineru_source import normalize_source_snapshot

        return normalize_source_snapshot(payload, info, source_sha256)
    if (
        payload.get("schema") != "metrail-source@1"
        or payload.get("source_sha256") != source_sha256
        or payload.get("page_base") != 0
        or payload.get("offset_unit") != "unicode_codepoint"
        or payload.get("coordinates") != "pdf_points_top_left"
    ):
        raise ValueError("来源快照的版本、文件哈希或坐标约定不匹配")
    snapshot = payload.get("snapshot_id")
    content = {k: v for k, v in payload.items() if k not in ("snapshot_id", "run")}
    if (
        snapshot
        != hashlib.sha256(
            json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
    ):
        raise ValueError("来源快照内容与哈希不匹配")
    sources, seen, pages = [], set(), set()
    for page in payload["pages"]:
        index = page["index"]
        if type(index) is not int or not 0 <= index < len(info["pages"]) or index in pages:
            raise ValueError("来源快照页码无效或重复")
        pages.add(index)
        width, height = page["width"], page["height"]
        if any(
            type(v) not in (float, int) or not math.isfinite(v) or v <= 0 for v in (width, height)
        ):
            raise ValueError("来源页面尺寸无效")
        expected = info["pages"][index]

        def region(box):
            if box is None:
                return None
            coords = [box[k] for k in ("x0", "y0", "x1", "y1")]
            if any(type(v) not in (float, int) or not math.isfinite(v) for v in coords):
                raise ValueError("来源区域坐标无效")
            x0, y0, x1, y1 = coords
            # Some parsers produce boxes outside the page; retain text with page-level location.
            if (
                expected["rotation"] % 360
                or abs(width - expected["width"]) > 1
                or abs(height - expected["height"]) > 1
                or not 0 <= x0 < x1 <= width
                or not 0 <= y0 < y1 <= height
            ):
                return None
            return [x0 / width, y0 / height, x1 / width, y1 / height]

        def add(ident, text, kind, box=None, **extra):
            if (
                not isinstance(ident, str)
                or not ident
                or ident in seen
                or not isinstance(text, str)
            ):
                raise ValueError("来源单元 ID 或文本无效")
            seen.add(ident)
            bbox = region(box)
            result = {
                "id": f"src:{snapshot}:{ident}",
                "page": index + 1,
                "kind": kind,
                "text": text,
                "bbox": bbox,
                "location": "region" if bbox else "page",
                "image": None,
                "snapshot_id": snapshot,
                **extra,
            }
            sources.append(result)
            return result

        for layer in page["text_layers"]:
            parent = add(layer["id"], layer["text"], "source_text")
            parent["spans"] = []
            last_end = 0
            for unit in layer["units"]:
                start, end = unit["start"], unit["end"]
                if (
                    type(start) is not int
                    or type(end) is not int
                    or not last_end <= start <= end <= len(layer["text"])
                    or layer["text"][start:end] != unit["text"]
                ):
                    raise ValueError("来源单元字符范围与文本不一致")
                last_end = end
                child = add(
                    unit["id"], unit["text"], unit["kind"], unit.get("bbox"), parent_id=parent["id"]
                )
                parent["spans"].append({"start": start, "end": end, "bbox": child["bbox"]})
        for table in page["tables"]:
            parent_id = table["id"]
            add(
                parent_id,
                json.dumps(table["rows"], ensure_ascii=False),
                "source_table",
                table.get("bbox"),
            )
            for cell in table["cells"]:
                row, col = cell["row"], cell["column"]
                if (
                    type(row) is not int
                    or type(col) is not int
                    or row < 0
                    or col < 0
                    or row >= len(table["rows"])
                    or col >= len(table["rows"][row])
                    or table["rows"][row][col] != cell["text"]
                ):
                    raise ValueError("单元格与原始网格不一致")
                add(
                    cell["id"],
                    cell["text"] or "",
                    "table_cell",
                    cell.get("bbox"),
                    parent_id=f"src:{snapshot}:{parent_id}",
                    row=row,
                    column=col,
                )
    if not sources:
        raise ValueError("来源快照没有可引用的文本单元")
    return sources
