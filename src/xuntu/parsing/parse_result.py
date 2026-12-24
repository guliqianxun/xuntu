"""What a finished parse shows: the document page by page, the same as Markdown, and its list of materials."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from xuntu.core.paper_types import PaperRecord
from xuntu.core.source_pdf import source_pdf_path
from xuntu.parsing.arxiv_companion import merge_canonical_and_companion_materials
from xuntu.parsing.parse_artifacts import VerifiedParse, load_verified_parse
from xuntu.parsing.pdf_figure_extractor import extract_pdf_visuals, parse_caption_label
from xuntu.parsing.vlm_bbox_loop import RectTuple, repair_transposed_structure_page

# "figures" and "tables" the PDF itself draws, by 0-based page
Visuals = dict[str, dict[int, list[dict[str, Any]]]]

_DISPLAY_MATH_WRAPPERS_RE = re.compile(
    r"^(?:\$\$[\s\S]+\$\$|\\\[[\s\S]+\\\]|\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}[\s\S]+\\end\{(?:equation|align|gather|multline|eqnarray)\*?\})$"
)
_TRAILING_EQ_TAG_RE = re.compile(r"(?:\\qquad|\\quad|\s)+\(\d+(?:\.\d+)?\)\s*$")
_LATEX_CMD_RE = re.compile(r"\\[a-zA-Z]{2,}")
_PROSE_WORD_RE = re.compile(r"\b[a-zA-Z]{4,}\b")


def _looks_like_standalone_equation(text: str) -> bool:
    """Detect pure display-math text blocks when an upstream parser omits block_kind."""
    cleaned = text.strip()
    if len(cleaned) < 5 or len(cleaned) > 1200:
        return False
    if _DISPLAY_MATH_WRAPPERS_RE.match(cleaned):
        return True
    if _TRAILING_EQ_TAG_RE.search(cleaned) and ("=" in cleaned or _LATEX_CMD_RE.search(cleaned)):
        prose_words = [w for w in _PROSE_WORD_RE.findall(cleaned) if not w.startswith("frac")]
        if len(prose_words) <= 10:
            return True
    return False


_SUBSECTION_HEADING_RE = re.compile(r"^\d+\.\d+(?:\.\d+)*\b")
_MAJOR_HEADING_RE = re.compile(
    r"^(?:\d+\s+[A-Z]|Abstract\b|Introduction\b|Related\s+Work|Conclusion|Acknowledgements?|References\b|Appendix\b|摘要|引言|参考文献)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _reflow_academic_text(text: str, kind: str) -> str:
    if kind in {"equation", "code", "author"}:
        return text.strip()
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "").strip()
    if not cleaned:
        return ""
    paragraphs = re.split(r"\n{2,}", cleaned)
    out: list[str] = []
    for para in paragraphs:
        p = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", para)
        p = re.sub(r"([\u4e00-\u9fff])\n([\u4e00-\u9fff])", r"\1\2", p)
        p = re.sub(r"\s*\n\s*", " ", p)
        p = re.sub(r"[ \t]{2,}", " ", p).strip()
        if p:
            out.append(p)
    return "\n\n".join(out)


def _is_author_block(text: str, page_num: int, order_idx: int) -> bool:
    if page_num != 1 or order_idx > 14:
        return False
    stripped = text.strip()
    if len(stripped) > 260:
        return False
    if _EMAIL_RE.search(stripped):
        return True
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if 2 <= len(lines) <= 5 and all(len(ln) <= 65 for ln in lines):
        joined_low = stripped.lower()
        if any(
            kw in joined_low
            for kw in (
                "university",
                "institute",
                "laboratory",
                "lab",
                "department",
                "school of",
                "college",
                "academy",
                "center",
                "centre",
                "china",
                "usa",
                "uk",
                "germany",
                "japan",
                "france",
                "canada",
                "大学",
                "学院",
                "研究所",
                "实验室",
            )
        ):
            return True
    return False


def _y_order(bbox: Any) -> float:
    """How far down the page a box starts; what has none comes last."""
    return float(bbox.get("y0", 9999.0)) if isinstance(bbox, dict) else 9999.0


def _index_captions_by_number(texts: list[str], *, kind: str = "figure") -> dict[str, str]:
    by_num: dict[str, str] = {}
    for raw in texts:
        reflowed = _reflow_academic_text(raw, "caption")
        if not reflowed:
            continue
        parsed = parse_caption_label(reflowed, kind=kind)
        if parsed:
            num = parsed[0]
            if len(reflowed) > len(by_num.get(num, "")):
                by_num[num] = reflowed
    return by_num


def _extract_chunk_table_caption(chunk_text: str, metadata: dict | None = None) -> str:
    if isinstance(metadata, dict):
        cap = str(metadata.get("caption") or "").strip()
        if cap:
            return cap
    first_para = chunk_text.strip().split("\n\n", 1)[0].strip()
    if first_para and not first_para.lstrip().startswith("|"):
        return first_para
    return ""


def _resolve_page_figures(
    page_idx: int,
    page_obj: dict,
    pdf_figures_by_page: dict[int, list[dict]],
    vlm_caption_texts: list[str],
) -> list[dict]:
    """Prefer pixel-exact PDF native figure crops; enrich captions from VLM when cleaner."""
    fig_cap_inputs = list(vlm_caption_texts) + [
        str(fig.get("caption") or "")
        for fig in (page_obj.get("figures") or [])
        if isinstance(fig, dict)
    ]
    vlm_cap_by_num = _index_captions_by_number(fig_cap_inputs, kind="figure")

    native_figs = pdf_figures_by_page.get(page_idx) or []
    if native_figs:
        resolved: list[dict] = []
        for item in native_figs:
            num = str(item.get("number") or "").lower()
            native_cap = str(item.get("caption") or "").strip()
            vlm_cap = vlm_cap_by_num.get(num, "")
            # Prefer bilingual or longer clean caption without discarding bilingual English subtitle.
            caption = (
                vlm_cap
                if (len(vlm_cap) > len(native_cap) + 12 and "\n" not in native_cap)
                else (native_cap or vlm_cap)
            )
            resolved.append(
                {
                    "id": item["id"],
                    "label": item.get("label") or f"Figure {item.get('number', '')}".strip(),
                    "caption": caption,
                    "bbox": item.get("bbox"),
                    "y_order": float(item.get("bbox", {}).get("y0", 0.0)),
                }
            )
        return resolved

    # Fallback for scanned/image-only PDFs where native figure primitives do not exist:
    # pair VLM figures with caption blocks instead of fabricating "图 1 / 图 2" per page.
    fallback: list[dict] = []
    page_num = page_idx + 1
    unused_caps = [
        _reflow_academic_text(c, "caption")
        for c in vlm_caption_texts
        if parse_caption_label(c, kind="figure") is not None
    ]
    for f_idx, fig in enumerate(page_obj.get("figures") or []):
        if not isinstance(fig, dict):
            continue
        caption = _reflow_academic_text(str(fig.get("caption") or ""), "caption")
        bbox = fig.get("bbox")
        if not caption and not bbox:
            continue
        parsed_cap = parse_caption_label(caption, kind="figure") if caption else None
        if not parsed_cap and unused_caps:
            adopted = unused_caps.pop(0)
            caption = adopted
            parsed_cap = parse_caption_label(adopted, kind="figure")
        elif parsed_cap:
            unused_caps = [
                c
                for c in unused_caps
                if (parse_caption_label(c, kind="figure") or ("", ""))[0] != parsed_cap[0]
            ]
        label = parsed_cap[1] if parsed_cap else f"图 {f_idx + 1}"
        fallback.append(
            {
                "id": str(fig.get("id") or f"p{page_num}-f{f_idx + 1}"),
                "label": label,
                "caption": caption,
                "bbox": bbox,
                "y_order": _y_order(bbox),
            }
        )
    return fallback


def _resolve_page_tables(
    page_idx: int,
    page_obj: dict,
    pdf_tables_by_page: dict[int, list[dict]],
    vlm_caption_texts: list[str],
    chunk_table_captions: list[str],
) -> list[dict]:
    """Pair canonical VLM table grids with pixel-exact native PDF rule geometry and captions."""
    native_tbls = pdf_tables_by_page.get(page_idx) or []
    tbl_cap_inputs = (
        list(vlm_caption_texts)
        + list(chunk_table_captions)
        + [str(t.get("caption") or "") for t in native_tbls]
        + [
            str(tbl.get("caption") or "")
            for tbl in (page_obj.get("tables") or [])
            if isinstance(tbl, dict)
        ]
    )
    cap_by_num = _index_captions_by_number(tbl_cap_inputs, kind="table")

    native_by_num: dict[str, int] = {}
    for n_idx, item in enumerate(native_tbls):
        num = str(item.get("number") or "").lower()
        if num and num not in native_by_num:
            native_by_num[num] = n_idx

    used_native: set[int] = set()
    resolved: list[dict] = []
    page_num = page_idx + 1

    for t_idx, tbl in enumerate(page_obj.get("tables") or []):
        if not isinstance(tbl, dict):
            continue
        rows = [
            ["" if cell is None else str(cell) for cell in row]
            for row in (tbl.get("rows") or [])
            if isinstance(row, list)
        ]
        if not rows:
            continue

        chunk_cap = chunk_table_captions[t_idx] if t_idx < len(chunk_table_captions) else ""
        explicit_cap = _reflow_academic_text(str(tbl.get("caption") or chunk_cap or ""), "caption")
        parsed_explicit = parse_caption_label(explicit_cap, kind="table") if explicit_cap else None
        explicit_num = parsed_explicit[0] if parsed_explicit else ""

        matched_idx: int | None = None
        if (
            explicit_num
            and explicit_num in native_by_num
            and native_by_num[explicit_num] not in used_native
        ):
            matched_idx = native_by_num[explicit_num]
        else:
            for n_idx in range(len(native_tbls)):
                if n_idx not in used_native:
                    matched_idx = n_idx
                    break

        native_item: dict | None = None
        if matched_idx is not None:
            used_native.add(matched_idx)
            native_item = native_tbls[matched_idx]

        native_num = str(native_item.get("number") or "").lower() if native_item else ""
        resolved_num = explicit_num or native_num
        caption = (
            cap_by_num.get(resolved_num)
            or explicit_cap
            or (str(native_item.get("caption") or "").strip() if native_item else "")
        )
        bbox = (native_item.get("bbox") if native_item else None) or tbl.get("bbox")
        resolved.append(
            {
                "id": str(
                    tbl.get("id")
                    or (native_item["id"] if native_item else f"p{page_num}-t{t_idx + 1}")
                ),
                "caption": caption,
                "rows": rows,
                "bbox": bbox,
                "y_order": _y_order(bbox),
            }
        )

    # Surface any native PDF table detected on the page even if VLM missed its grid.
    for n_idx, item in enumerate(native_tbls):
        if n_idx in used_native:
            continue
        bbox = item.get("bbox")
        resolved.append(
            {
                "id": item["id"],
                "caption": cap_by_num.get(str(item.get("number") or "").lower())
                or str(item.get("caption") or "").strip(),
                "rows": [],
                "bbox": bbox,
                "y_order": _y_order(bbox),
            }
        )

    resolved.sort(key=lambda entry: entry["y_order"])
    return resolved


def read_finished_parse(data_root: Path, paper: PaperRecord) -> tuple[VerifiedParse, Visuals]:
    """What both views below are made from. ValueError: the parse cannot be verified."""
    verified = load_verified_parse(data_root, paper)
    try:
        return verified, extract_pdf_visuals(source_pdf_path(data_root, paper["id"]))
    except Exception:  # without the PDF's own drawings the parse is still shown
        return verified, {"figures": {}, "tables": {}}


def _page_size(paper: PaperRecord, page_idx: int, page_obj: dict) -> tuple[float, float]:
    metas = paper.get("pdf_info", {}).get("pages") or []
    meta = metas[page_idx] if 0 <= page_idx < len(metas) else {}
    return (
        float(page_obj.get("width") or meta.get("width") or 612.0),
        float(page_obj.get("height") or meta.get("height") or 792.0),
    )


def _pages(verified: VerifiedParse, visuals: Visuals) -> Iterator[tuple[int, dict]]:
    """Each parsed page and its 0-based index, boxes with swapped axes put right."""
    for page_obj in verified.structure.get("pages") or []:
        page_idx = int(page_obj.get("index", 0))
        anchors: list[RectTuple] = [
            (float(box["x0"]), float(box["y0"]), float(box["x1"]), float(box["y1"]))
            for item in (
                *visuals["figures"].get(page_idx, []),
                *visuals["tables"].get(page_idx, []),
            )
            if isinstance(box := item.get("bbox"), dict)
        ]
        yield page_idx, repair_transposed_structure_page(page_obj, anchor_boxes=anchors or None)


def document_pages(
    paper: PaperRecord, verified: VerifiedParse, visuals: Visuals
) -> list[dict[str, Any]]:
    """The document page by page: text blocks in reading order, tables and figures."""
    # Recover semantic block_kind (heading/equation/caption/list_item/...) from chunks.jsonl
    # so already-parsed papers whose structure.json units only stored kind="ocr_block"
    # render with full academic hierarchy immediately without re-parsing.
    kind_by_page_text: dict[tuple[int, str], str] = {}
    chunk_id_by_page_text: dict[tuple[int, str], str] = {}
    chunk_tbl_caps_by_page: dict[int, list[str]] = {}
    for blk in verified.blocks:
        raw_kind = str(blk.get("kind") or "").lower().strip()
        bk = str(blk.get("block_kind") or "").lower().strip()
        txt = str(blk.get("text") or "").strip()
        pg = int(blk.get("page") or 1)
        bid = str(blk.get("id") or "").strip()
        if raw_kind == "table" and txt:
            chunk_tbl_caps_by_page.setdefault(max(0, pg - 1), []).append(
                _extract_chunk_table_caption(txt)
            )
        if bk and txt:
            kind_by_page_text[(pg, txt)] = bk
        if bid and txt:
            chunk_id_by_page_text[(pg, txt)] = bid

    pages: list[dict[str, Any]] = []
    for page_idx, page_obj in _pages(verified, visuals):
        page_num = page_idx + 1
        width, height = _page_size(paper, page_idx, page_obj)
        units, captions = _page_units(page_obj, page_num, kind_by_page_text)
        figures = _resolve_page_figures(page_idx, page_obj, visuals["figures"], captions)
        tables = _resolve_page_tables(
            page_idx,
            page_obj,
            visuals["tables"],
            captions,
            chunk_tbl_caps_by_page.get(page_idx, []),
        )
        pages.append(
            {
                "index": page_idx,
                "page": page_num,
                "width": width,
                "height": height,
                "blocks": _page_blocks(units, page_num, figures, tables, chunk_id_by_page_text),
                "tables": tables,
                "figures": figures,
            }
        )
    pages.sort(key=lambda page: page["index"])
    return pages


def _page_units(
    page_obj: dict, page_num: int, kind_by_page_text: dict[tuple[int, str], str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """The pieces of text on a page with their kinds, and those that are captions."""
    raw_units: list[dict[str, Any]] = []
    caption_texts: list[str] = []
    for layer in page_obj.get("text_layers") or []:
        if not isinstance(layer, dict):
            continue
        layer_text = layer.get("text")
        if not isinstance(layer_text, str):
            continue
        for u_idx, unit in enumerate(layer.get("units") or []):
            if not isinstance(unit, dict):
                continue
            start = unit.get("start")
            end = unit.get("end")
            if (
                not isinstance(start, int)
                or not isinstance(end, int)
                or not (0 <= start < end <= len(layer_text))
            ):
                continue
            raw_text = layer_text[start:end].strip()
            if not raw_text:
                continue
            raw_kind = str(
                unit.get("block_kind")
                or kind_by_page_text.get((page_num, raw_text))
                or unit.get("kind")
                or "paragraph"
            ).lower()
            if raw_kind in {"ocr_block", "text"}:
                raw_kind = "paragraph"
            if raw_kind == "paragraph" and _looks_like_standalone_equation(raw_text):
                raw_kind = "equation"
            if (
                raw_kind == "caption"
                or parse_caption_label(raw_text, kind="figure") is not None
                or parse_caption_label(raw_text, kind="table") is not None
            ):
                caption_texts.append(raw_text)
            raw_units.append(
                {
                    "id": str(unit.get("id") or f"p{page_num}-b{u_idx + 1}"),
                    "raw_kind": raw_kind,
                    "raw_text": raw_text,
                    "bbox": unit.get("bbox"),
                    "order": len(raw_units),
                }
            )
    return raw_units, caption_texts


def _page_blocks(
    raw_units: list[dict[str, Any]],
    page_num: int,
    figures: list[dict],
    tables: list[dict],
    chunk_id_by_page_text: dict[tuple[int, str], str],
) -> list[dict[str, Any]]:
    """The page's text as it is shown, without the captions its figures and tables already carry."""
    carried = {
        (kind, label[0])
        for kind, entries in (("figure", figures), ("table", tables))
        for entry in entries
        if (label := parse_caption_label(entry.get("caption") or "", kind=kind))
    }
    blocks: list[dict[str, Any]] = []
    seen_title = False
    for entry in raw_units:
        kind = entry["raw_kind"]
        raw_text = entry["raw_text"]
        if (kind == "caption" or ":" in raw_text[:20] or "." in raw_text[:20]) and any(
            (label := parse_caption_label(raw_text, kind=of)) and (of, label[0]) in carried
            for of in ("figure", "table")
        ):
            continue
        if kind == "paragraph" and _is_author_block(raw_text, page_num, entry["order"]):
            kind = "author"
        text = _reflow_academic_text(raw_text, kind)
        if not text:
            continue
        heading_level: int | None = None
        if kind == "heading":
            if page_num == 1 and not seen_title and entry["order"] <= 2:
                heading_level = 1
                seen_title = True
            elif _SUBSECTION_HEADING_RE.match(text):
                heading_level = 3
            elif _MAJOR_HEADING_RE.match(text):
                heading_level = 2
            else:
                heading_level = 2 if len(text) < 60 else 3
        blocks.append(
            {
                "id": entry["id"],
                "override_id": chunk_id_by_page_text.get((page_num, raw_text)) or entry["id"],
                "kind": kind,
                "heading_level": heading_level,
                "text": text,
                "bbox": entry["bbox"],
                "y_order": _y_order(entry["bbox"]),
            }
        )
    return blocks


def document_markdown(title: str, pages: list[dict[str, Any]]) -> str:
    lines: list[str] = [f"# {title}", ""]
    for page in pages:
        lines += [f"<!-- Page {page['page']} -->", ""]
        for blk in page["blocks"]:
            lines += [_block_markdown(blk), ""]
        for tbl in page["tables"]:
            if tbl["caption"]:
                lines += [f"**{tbl['caption']}**", ""]
            lines += _table_markdown(tbl["rows"])
        for fig in page["figures"]:
            if fig["caption"]:
                lines += [f"> [图] {fig['caption']}", ""]
    return "\n".join(lines)


def _block_markdown(blk: dict[str, Any]) -> str:
    kind, text = blk["kind"], blk["text"]
    if kind == "heading":
        return f"{'#' * blk['heading_level']} {text}"
    if kind == "equation":
        stripped = text.strip()
        if stripped.startswith("$$") and stripped.endswith("$$"):
            return stripped
        return f"$$\n{stripped.strip('$')}\n$$"
    if kind == "list_item":
        return text if text.startswith(("-", "*", "•")) else f"- {text}"
    if kind == "code":
        return f"```\n{text}\n```"
    if kind in {"caption", "footnote"}:
        return f"> {text}"
    return text


def _table_markdown(rows: list[list[str]]) -> list[str]:
    ncols = max((len(r) for r in rows), default=0)
    if not ncols:
        return []
    lines = [
        "| "
        + " | ".join(c.replace("\n", " ").replace("|", "\\|") for c in r + [""] * (ncols - len(r)))
        + " |"
        for r in rows
    ]
    return [lines[0], "| " + " | ".join(["---"] * ncols) + " |", *lines[1:], ""]


def material_items(
    paper: PaperRecord, verified: VerifiedParse, visuals: Visuals, companion: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Figures, tables and equations in reading order, joined with those of the HTML companion."""
    captions_by_page: dict[int, list[str]] = {}
    chunk_tbl_caps_by_page: dict[int, list[str]] = {}
    for blk in verified.blocks:
        raw_kind = str(blk.get("kind") or "").lower().strip()
        txt = str(blk.get("text") or "").strip()
        pg_idx = max(0, int(blk.get("page") or 1) - 1)
        if raw_kind == "table" and txt:
            chunk_tbl_caps_by_page.setdefault(pg_idx, []).append(_extract_chunk_table_caption(txt))
        elif txt and (
            str(blk.get("block_kind") or "").lower() == "caption"
            or parse_caption_label(txt, kind="figure") is not None
            or parse_caption_label(txt, kind="table") is not None
        ):
            captions_by_page.setdefault(pg_idx, []).append(txt)

    items: list[dict[str, Any]] = []
    seen_keys: set[tuple] = set()
    structured_pages_by_kind: set[tuple[str, int]] = set()
    key: tuple
    for page_idx, page_obj in _pages(verified, visuals):
        page_num = page_idx + 1
        width, height = _page_size(paper, page_idx, page_obj)
        captions = captions_by_page.get(page_idx, [])
        figures = _resolve_page_figures(page_idx, page_obj, visuals["figures"], captions)
        for idx, fig in enumerate(figures):
            caption = str(fig.get("caption") or "").strip()
            key = ("figure", page_num, caption[:80] or str(fig.get("id")))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            structured_pages_by_kind.add(("figure", page_num))
            items.append(
                {
                    "id": str(fig.get("id") or f"p{page_num}-fig-{idx + 1}"),
                    "kind": "figure",
                    "label": str(fig.get("label") or "").strip(),
                    "page": page_num,
                    "page_width": width,
                    "page_height": height,
                    "bbox": fig.get("bbox"),
                    "caption": caption,
                    "text": caption or str(fig.get("label") or f"Figure {idx + 1}"),
                }
            )
        tables = _resolve_page_tables(
            page_idx,
            page_obj,
            visuals["tables"],
            captions,
            chunk_tbl_caps_by_page.get(page_idx, []),
        )
        for idx, tbl in enumerate(tables):
            caption = str(tbl.get("caption") or "").strip()
            clean_rows = tbl.get("rows") or []
            key = ("table", page_num, caption[:80] or str(tbl.get("id")), len(clean_rows))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            structured_pages_by_kind.add(("table", page_num))
            items.append(
                {
                    "id": str(tbl.get("id") or f"p{page_num}-tbl-{idx + 1}"),
                    "kind": "table",
                    "page": page_num,
                    "page_width": width,
                    "page_height": height,
                    "bbox": tbl.get("bbox"),
                    "caption": caption,
                    "rows": clean_rows[:60],
                    "total_rows": len(clean_rows),
                    "text": caption or "\n".join(" | ".join(r) for r in clean_rows[:6]),
                }
            )
    for block in verified.blocks:
        raw_kind = str(block.get("kind") or "").lower()
        block_kind = str(block.get("block_kind") or "").lower()
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        if raw_kind in {"equation", "formula", "math"} or block_kind in {
            "equation",
            "formula",
            "math",
        }:
            kind = "equation"
        elif raw_kind in {"figure", "table"}:
            kind = raw_kind
        elif raw_kind == "text" and _looks_like_standalone_equation(text):
            kind = "equation"
        else:
            continue
        page_num = int(block.get("page") or 1)
        # Canonical structure.json / native PDF geometry is the single source of truth
        # for figures and tables when present on that page; only fall back to raw chunks
        # if no structured entry exists for that (kind, page).
        if kind in {"figure", "table"} and (kind, page_num) in structured_pages_by_kind:
            continue
        width, height = _page_size(paper, max(0, page_num - 1), {})
        key = (kind, page_num, text[:80])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        items.append(
            {
                "id": str(block.get("id") or f"p{page_num}-{kind}-{len(items) + 1}"),
                "kind": kind,
                "page": page_num,
                "page_width": width,
                "page_height": height,
                "bbox": block.get("bbox"),
                "caption": text if kind != "equation" else "",
                "text": text[:2000],
            }
        )
    if companion:
        items = merge_canonical_and_companion_materials(items, companion)
    items.sort(key=lambda item: (item["page"], _y_order(item.get("bbox")), item["id"]))
    return items
