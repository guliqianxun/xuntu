"""Canonical arXiv PDF-first resolution, co-located HTML alignment, and shared materials."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from xuntu.core.paper_types import PaperRecord
from xuntu.core.source_pdf import source_pdf_path
from xuntu.parsing.pdf_figure_extractor import (
    _reconstruct_text_lines,
    extract_pdf_visuals,
    parse_caption_label,
)
from xuntu.parsing.source_builder import PDFIUM_LOCK
from xuntu.parsing.web_snapshot import WebSnapshotError, load_verified_web_snapshot

_CACHE_SCHEMA = 1
_ASSET_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(?:png|jpg|webp|gif)$")
_ARXIV_URL_ID_RE = re.compile(
    r"arxiv\.org/(?:abs|html|pdf)/((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)(?:\.pdf)?",
    re.IGNORECASE,
)
_ARXIV_BARE_ID_RE = re.compile(
    r"^(?:arXiv\s*[:=]\s*)?((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)$",
    re.IGNORECASE,
)
_ROMAN_NUMERALS = {
    "I": 1,
    "II": 2,
    "III": 3,
    "IV": 4,
    "V": 5,
    "VI": 6,
    "VII": 7,
    "VIII": 8,
    "IX": 9,
    "X": 10,
    "XI": 11,
    "XII": 12,
    "XIII": 13,
    "XIV": 14,
    "XV": 15,
    "XVI": 16,
    "XVII": 17,
    "XVIII": 18,
    "XIX": 19,
    "XX": 20,
}
_CAPTION_PREFIX_RE = re.compile(
    r"^(续\s*[图表]|图|表|Figure|Fig\.?|Table|Tab\.?)\s*"
    r"(\d+[a-zA-Z]?(?:\.\d+)?|[IVXL]+(?:\.\d+)?)\s*"
    r"(?:(Continued|\(cont\.?\))|[:.：\uFF1A—–-])?\s*(.*)$",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"\\tag\*?\{([^{}]{1,24})\}")
_TRAILING_EQ_PARENS_RE = re.compile(r"(?:^|\s)\((\d+(?:\.\d+)?|[A-Za-z]\.\d+)\)\s*$")
_LABEL_EQ_PARENS_RE = re.compile(r"\((\d+(?:\.\d+)?|[A-Za-z]\.\d+)\)")
_MATH_SYMBOL_RE = re.compile(r"[=≈≤≥≠≡∑∫∂∇∈∉→←↔±×÷∞·<>∥‖√∝∀∃^_]")
_HEADING_PREFIX_RE = re.compile(r"^(?:\d+(?:\.\d+)*|[A-Z])\s+")


def extract_arxiv_id_from_url_or_text(raw: str | None) -> str | None:
    """Extract canonical arXiv identifier (with optional vN) from a URL or arXiv token."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    m_url = _ARXIV_URL_ID_RE.search(cleaned)
    if m_url:
        return m_url.group(1)
    m_bare = _ARXIV_BARE_ID_RE.fullmatch(cleaned)
    if m_bare:
        return m_bare.group(1)
    return None


def strip_arxiv_version(arxiv_id: str) -> str:
    """Return versionless arXiv identifier (`2601.12345v2` -> `2601.12345`)."""
    return re.sub(r"v\d+$", "", arxiv_id.strip(), flags=re.IGNORECASE)


def canonical_arxiv_urls(arxiv_id: str) -> dict[str, str]:
    """Return canonical abs, pdf, and html URLs for a validated arXiv identifier."""
    clean = arxiv_id.strip()
    base = strip_arxiv_version(clean)
    return {
        "arxiv_id": clean,
        "base_id": base,
        "abs_url": f"https://arxiv.org/abs/{clean}",
        "pdf_url": f"https://arxiv.org/pdf/{clean}",
        "html_url": f"https://arxiv.org/html/{clean}",
    }


def paper_arxiv_id(paper: PaperRecord) -> str | None:
    """Resolve an arXiv ID from a stored paper payload if available."""
    raw_aid = paper.get("arxiv_id")
    if isinstance(raw_aid, str):
        extracted = extract_arxiv_id_from_url_or_text(raw_aid)
        if extracted:
            return extracted
    companion = paper.get("companion_html")
    comp_url = companion.get("url") if isinstance(companion, dict) else None
    for candidate in (paper.get("origin_url"), paper.get("source_url"), comp_url):
        if isinstance(candidate, str):
            extracted = extract_arxiv_id_from_url_or_text(candidate)
            if extracted:
                return extracted
    return None


def _normalize_number_token(raw_num: str) -> str:
    token = raw_num.strip()
    upper = token.upper()
    if upper in _ROMAN_NUMERALS:
        return str(_ROMAN_NUMERALS[upper])
    return token.lower()


def extract_latex_tag(tex: str) -> str | None:
    """Extract equation tag from `\\tag{...}` or trailing `(n)`."""
    if not tex:
        return None
    m = _TAG_RE.search(tex)
    if m:
        tag = m.group(1).strip().strip("()")
        if tag:
            return tag
    trailing = _TRAILING_EQ_PARENS_RE.search(tex.strip())
    if trailing:
        candidate = trailing.group(1)
        if not (candidate.isdigit() and int(candidate) >= 1900):
            return candidate
    return None


def normalize_material_key(
    kind: str,
    label: str = "",
    fallback_text: str = "",
) -> tuple[str, str] | None:
    """Compute a canonical cross-modal deduplication key `(kind, normalized_num)`."""
    norm_kind = kind.strip().lower()
    if norm_kind in {"figure", "table"}:
        for text in (label, fallback_text):
            cleaned = (text or "").strip()
            if not cleaned:
                continue
            parsed = parse_caption_label(cleaned, kind=norm_kind)
            if parsed is not None:
                return norm_kind, parsed[0].lower()
            m = _CAPTION_PREFIX_RE.match(cleaned)
            if m:
                prefix = re.sub(r"\s+", "", m.group(1)).lower()
                is_cont = prefix.startswith("续") or bool(m.group(3))
                num = _normalize_number_token(m.group(2))
                return norm_kind, f"{num}-cont" if is_cont else num
        return None

    if norm_kind == "equation":
        for text in (label, fallback_text):
            if not text:
                continue
            tag = extract_latex_tag(text)
            if tag:
                return "equation", tag.lower()
            m_lbl = _LABEL_EQ_PARENS_RE.search(text)
            if m_lbl:
                cand = m_lbl.group(1)
                if not (cand.isdigit() and int(cand) >= 1900):
                    return "equation", cand.lower()
        return None

    return None


def _detect_label_and_caption(kind: str, text: str, fallback_idx: int) -> tuple[str, str]:
    trimmed = text.strip()
    if kind in {"figure", "table"}:
        default_prefix = "图" if kind == "figure" else "表"
        parsed = parse_caption_label(trimmed, kind=kind)
        if parsed is not None:
            return parsed[1], trimmed
        m = _CAPTION_PREFIX_RE.match(trimmed)
        if m:
            prefix = re.sub(r"\s+", "", m.group(1))
            num = _normalize_number_token(m.group(2))
            is_cont = prefix.startswith("续") or bool(m.group(3))
            label = f"续{default_prefix} {num}" if is_cont else f"{default_prefix} {num}"
            return label, trimmed
        return f"{default_prefix} {fallback_idx}", trimmed or f"{default_prefix} {fallback_idx}"

    tag = extract_latex_tag(trimmed)
    if tag:
        return f"式 ({tag})", trimmed
    return f"式 {fallback_idx}", trimmed


def _is_meaningful_math_block(tex: str) -> bool:
    stripped = tex.strip()
    if not stripped:
        return False
    if extract_latex_tag(stripped) is not None:
        return True
    if len(stripped) >= 10:
        return True
    return any(tok in stripped for tok in ("=", "\\frac", "\\sum", "\\int", "\\prod", "\\mathbb"))


def _norm_match_text(text: str) -> str:
    lowered = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text.lower())
    return " ".join(lowered.split())


def _scan_pdf_anchors(pdf_path: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "page_metas": [],
        "lines_by_page": {},
        "fig_by_key": {},
        "tbl_by_key": {},
        "cap_line_by_key": {},
        "eq_by_num": {},
    }
    if not pdf_path.is_file():
        return empty

    visuals = extract_pdf_visuals(pdf_path)
    fig_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    tbl_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    cap_line_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    eq_by_num: dict[str, dict[str, Any]] = {}
    page_metas: list[tuple[float, float]] = []
    lines_by_page: dict[int, list[tuple[float, float, float, float, str]]] = {}

    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            for page_idx in range(len(doc)):
                page_num = page_idx + 1
                page = doc[page_idx]
                try:
                    w, h = float(page.get_width()), float(page.get_height())
                    page_metas.append((w, h))
                    tp = page.get_textpage()
                    try:
                        lines = _reconstruct_text_lines(tp, w, h)
                    finally:
                        tp.close()
                finally:
                    page.close()

                lines_by_page[page_num] = lines
                for fig in visuals.get("figures", {}).get(page_idx, []):
                    key = normalize_material_key(
                        "figure",
                        str(fig.get("label") or ""),
                        str(fig.get("caption") or ""),
                    )
                    if key and key not in fig_by_key:
                        fig_by_key[key] = {
                            "page": page_num,
                            "page_width": w,
                            "page_height": h,
                            "bbox": fig.get("bbox"),
                            "caption": str(fig.get("caption") or ""),
                        }

                for tbl in visuals.get("tables", {}).get(page_idx, []):
                    key = normalize_material_key(
                        "table",
                        str(tbl.get("label") or ""),
                        str(tbl.get("caption") or ""),
                    )
                    if key and key not in tbl_by_key:
                        tbl_by_key[key] = {
                            "page": page_num,
                            "page_width": w,
                            "page_height": h,
                            "bbox": tbl.get("bbox"),
                            "caption": str(tbl.get("caption") or ""),
                        }

                for lx0, ly0, lx1, ly1, ltxt in lines:
                    for cap_kind in ("figure", "table"):
                        cap_parsed = parse_caption_label(ltxt, kind=cap_kind)
                        if cap_parsed is not None:
                            ck = (cap_kind, cap_parsed[0].lower())
                            if ck not in cap_line_by_key:
                                cap_line_by_key[ck] = {
                                    "page": page_num,
                                    "page_width": w,
                                    "page_height": h,
                                    "bbox": {
                                        "x0": round(lx0, 2),
                                        "y0": round(ly0, 2),
                                        "x1": round(lx1, 2),
                                        "y1": round(ly1, 2),
                                    },
                                }
                    eq_match = _TRAILING_EQ_PARENS_RE.search(ltxt.strip())
                    if eq_match:
                        eq_num = eq_match.group(1)
                        if eq_num.isdigit() and int(eq_num) >= 1900:
                            continue
                        eq_key = eq_num.lower()
                        if eq_key in eq_by_num:
                            continue
                        body = ltxt[: eq_match.start()].strip()
                        has_math = bool(_MATH_SYMBOL_RE.search(body)) or lx0 > w * 0.42
                        if has_math:
                            col_mid = w * 0.5
                            if lx1 < col_mid + 12.0:
                                bx0, bx1 = max(24.0, w * 0.06), max(w * 0.48, lx1 + 6.0)
                            elif lx0 > col_mid - 12.0:
                                bx0, bx1 = min(w * 0.52, lx0 - 6.0), min(w - 24.0, w * 0.94)
                            else:
                                bx0, bx1 = max(24.0, lx0 - 12.0), min(w - 24.0, lx1 + 8.0)
                            eq_by_num[eq_key] = {
                                "page": page_num,
                                "page_width": w,
                                "page_height": h,
                                "bbox": {
                                    "x0": round(bx0, 2),
                                    "y0": round(max(0.0, ly0 - 14.0), 2),
                                    "x1": round(bx1, 2),
                                    "y1": round(min(h, ly1 + 14.0), 2),
                                },
                            }
        finally:
            doc.close()

    return {
        "page_metas": page_metas,
        "lines_by_page": lines_by_page,
        "fig_by_key": fig_by_key,
        "tbl_by_key": tbl_by_key,
        "cap_line_by_key": cap_line_by_key,
        "eq_by_num": eq_by_num,
    }


def _find_heading_page(
    heading_text: str,
    lines_by_page: Mapping[int, list[tuple[float, float, float, float, str]]],
    min_page: int,
) -> int | None:
    clean = _HEADING_PREFIX_RE.sub("", _norm_match_text(heading_text)).strip()
    if len(clean) < 5:
        return None
    snippet = clean[:36]
    for page_num in sorted(p for p in lines_by_page if p >= min_page):
        for _, _, _, _, line_txt in lines_by_page[page_num]:
            norm_line = _HEADING_PREFIX_RE.sub("", _norm_match_text(line_txt)).strip()
            if snippet and (snippet in norm_line or (len(norm_line) >= 6 and norm_line in clean)):
                return page_num
    return None


def _find_best_text_page(
    query_text: str,
    lines_by_page: Mapping[int, list[tuple[float, float, float, float, str]]],
    lo_page: int,
    hi_page: int,
) -> int | None:
    tokens = [tok for tok in _norm_match_text(query_text).split() if len(tok) >= 4][:8]
    if not tokens:
        return None
    best_page: int | None = None
    best_hits = 0
    for page_num in range(lo_page, hi_page + 1):
        lines = lines_by_page.get(page_num) or []
        page_blob = " ".join(_norm_match_text(ln[4]) for ln in lines)
        hits = sum(1 for tok in tokens if tok in page_blob)
        if hits > best_hits:
            best_hits = hits
            best_page = page_num
    return best_page if best_hits >= max(2, len(tokens) // 2) else None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _companion_cache_path(data_root: Path, paper_id: str) -> Path:
    return data_root.resolve() / paper_id / ".companion_materials_cache.json"


def clear_companion_materials_cache(data_root: Path, paper_id: str) -> None:
    """Remove cached alignment results when the companion HTML snapshot updates."""
    _companion_cache_path(data_root, paper_id).unlink(missing_ok=True)


def load_or_build_companion_materials(
    data_root: Path,
    paper: PaperRecord,
) -> list[dict[str, Any]]:
    """Extract & align figures, tables, and LaTeX equations from co-located HTML onto source.pdf."""
    companion = paper.get("companion_html")
    if not isinstance(companion, dict) or companion.get("status") != "ready":
        return []
    ident = str(paper.get("id") or "").strip()
    if not ident:
        return []
    try:
        snapshot = load_verified_web_snapshot(data_root, paper)
    except WebSnapshotError:
        return []

    pdf_path = source_pdf_path(data_root, ident)
    pdf_present = pdf_path.is_file()
    pdf_sha = str(paper.get("sha256") or "")
    html_sha = str(snapshot.get("source_sha256") or "")
    cache_path = _companion_cache_path(data_root, ident)

    if cache_path.is_file() and not cache_path.is_symlink():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("schema") == _CACHE_SCHEMA
                and cached.get("pdf_sha256") == pdf_sha
                and cached.get("html_sha256") == html_sha
                and cached.get("pdf_present") == pdf_present
                and isinstance(cached.get("items"), list)
            ):
                return cached["items"]
        except (OSError, ValueError):
            pass

    anchors = _scan_pdf_anchors(pdf_path) if pdf_present else _scan_pdf_anchors(Path("__missing__"))
    page_metas: list[tuple[float, float]] = anchors["page_metas"]
    total_pages = max(1, len(page_metas) or int(paper.get("page_count") or 1))
    lines_by_page = anchors["lines_by_page"]
    assets_dir = (data_root.resolve() / ident / "assets").resolve()

    def _page_size(page_num: int) -> tuple[float, float]:
        if 1 <= page_num <= len(page_metas):
            return page_metas[page_num - 1]
        return (612.0, 792.0)

    blocks = snapshot.get("blocks") or []
    anchored_pages: dict[int, int] = {}
    last_heading_page = 1
    counts = {"figure": 0, "table": 0, "equation": 0}
    staged: list[tuple[int, dict[str, Any]]] = []

    for b_idx, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        b_kind = block.get("kind")
        block_id = str(block.get("block_id") or f"b-{b_idx + 1:04d}")
        if b_kind == "heading" and lines_by_page:
            h_page = _find_heading_page(
                str(block.get("text") or ""), lines_by_page, last_heading_page
            )
            if h_page is not None:
                last_heading_page = h_page
                anchored_pages[b_idx] = h_page
            continue

        if b_kind == "figure":
            counts["figure"] += 1
            caption = str(block.get("caption") or block.get("alt") or "").strip()
            label, clean_caption = _detect_label_and_caption("figure", caption, counts["figure"])
            key = normalize_material_key("figure", label, clean_caption)
            match = anchors["fig_by_key"].get(key) if key else None
            cap_fallback = anchors["cap_line_by_key"].get(key) if key else None

            page_num: int | None = None
            bbox: dict[str, Any] | None = None
            pw, ph = _page_size(1)
            anchored = False
            if match is not None:
                page_num = int(match["page"])
                pw = float(match["page_width"])
                ph = float(match["page_height"])
                bbox = match.get("bbox")
                anchored = True
            elif cap_fallback is not None:
                page_num = int(cap_fallback["page"])
                pw = float(cap_fallback["page_width"])
                ph = float(cap_fallback["page_height"])
                bbox = cap_fallback.get("bbox")
                anchored = True

            asset_name = str(block.get("asset_filename") or "").strip()
            image_url: str | None = None
            if (
                asset_name
                and _ASSET_NAME_RE.fullmatch(asset_name)
                and (assets_dir / asset_name).is_file()
            ):
                image_url = f"/api/papers/{ident}/assets/{asset_name}"

            if page_num is not None:
                anchored_pages[b_idx] = page_num
            item: dict[str, Any] = {
                "id": block_id,
                "kind": "figure",
                "label": label,
                "page": page_num or 1,
                "page_width": pw,
                "page_height": ph,
                "bbox": bbox,
                "caption": clean_caption,
                "text": clean_caption or label,
                "companion_block_id": block_id,
                "source_origin": "companion_html",
                "shared_from_html": True,
                "page_anchored": anchored,
            }
            if image_url:
                item["image_url"] = image_url
            staged.append((b_idx, item))

        elif b_kind == "table":
            counts["table"] += 1
            headers = [str(cell) for cell in (block.get("headers") or [])]
            body_rows = [[str(cell) for cell in row] for row in (block.get("rows") or [])]
            if not headers and not body_rows:
                continue
            caption = str(block.get("caption") or "").strip()
            fallback_cap = caption or (
                f"{' · '.join(headers[:4])}（{len(body_rows)} 行）"
                if headers
                else f"表格 {counts['table']}（{len(body_rows)} 行）"
            )
            label, clean_caption = _detect_label_and_caption("table", fallback_cap, counts["table"])
            key = normalize_material_key("table", label, clean_caption)
            match = anchors["tbl_by_key"].get(key) if key else None
            cap_fallback = anchors["cap_line_by_key"].get(key) if key else None

            page_num = None
            bbox = None
            pw, ph = _page_size(1)
            anchored = False
            if match is not None:
                page_num = int(match["page"])
                pw = float(match["page_width"])
                ph = float(match["page_height"])
                bbox = match.get("bbox")
                anchored = True
            elif cap_fallback is not None:
                page_num = int(cap_fallback["page"])
                pw = float(cap_fallback["page_width"])
                ph = float(cap_fallback["page_height"])
                bbox = cap_fallback.get("bbox")
                anchored = True

            combined_rows = ([headers] + body_rows) if headers else body_rows
            if page_num is not None:
                anchored_pages[b_idx] = page_num
            staged.append(
                (
                    b_idx,
                    {
                        "id": block_id,
                        "kind": "table",
                        "label": label,
                        "page": page_num or 1,
                        "page_width": pw,
                        "page_height": ph,
                        "bbox": bbox,
                        "caption": clean_caption,
                        "rows": combined_rows[:60],
                        "total_rows": len(combined_rows),
                        "text": clean_caption
                        or "\n".join(" | ".join(r) for r in combined_rows[:6]),
                        "companion_block_id": block_id,
                        "source_origin": "companion_html",
                        "shared_from_html": True,
                        "page_anchored": anchored,
                    },
                )
            )

        elif b_kind == "math_block":
            tex = str(block.get("tex") or "").strip()
            if not _is_meaningful_math_block(tex):
                continue
            counts["equation"] += 1
            label, _ = _detect_label_and_caption("equation", tex, counts["equation"])
            eq_tag = extract_latex_tag(tex)
            match = anchors["eq_by_num"].get(eq_tag.lower()) if eq_tag else None
            page_num = None
            bbox = None
            pw, ph = _page_size(1)
            anchored = False
            if match is not None:
                page_num = int(match["page"])
                pw = float(match["page_width"])
                ph = float(match["page_height"])
                bbox = match.get("bbox")
                anchored = True
                anchored_pages[b_idx] = page_num
            staged.append(
                (
                    b_idx,
                    {
                        "id": block_id,
                        "kind": "equation",
                        "label": label,
                        "page": page_num or 1,
                        "page_width": pw,
                        "page_height": ph,
                        "bbox": bbox,
                        "caption": "",
                        "text": tex[:2000],
                        "companion_block_id": block_id,
                        "source_origin": "companion_html",
                        "shared_from_html": True,
                        "page_anchored": anchored,
                    },
                )
            )

    # Interpolate monotonic page estimates for unanchored items between anchored headings/elements.
    sorted_anchor_indices = sorted(anchored_pages.keys())
    out_items: list[dict[str, Any]] = []
    for b_idx, item in staged:
        if not item.get("page_anchored") and lines_by_page:
            lo_page = 1
            hi_page = total_pages
            for a_idx in sorted_anchor_indices:
                if a_idx < b_idx:
                    lo_page = max(lo_page, anchored_pages[a_idx])
                elif a_idx > b_idx:
                    hi_page = min(hi_page, anchored_pages[a_idx])
                    break
            hi_page = max(lo_page, hi_page)
            narrowed = _find_best_text_page(
                item.get("caption") or item.get("text") or "", lines_by_page, lo_page, hi_page
            )
            est_page = narrowed if narrowed is not None else lo_page
            pw, ph = _page_size(est_page)
            item["page"] = est_page
            item["page_width"] = pw
            item["page_height"] = ph
            if narrowed is not None:
                item["page_anchored"] = True
        out_items.append(item)

    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(
            cache_path,
            {
                "schema": _CACHE_SCHEMA,
                "pdf_sha256": pdf_sha,
                "html_sha256": html_sha,
                "pdf_present": pdf_present,
                "items": out_items,
            },
        )
    except OSError:
        pass
    return out_items


def merge_canonical_and_companion_materials(
    vlm_items: list[dict[str, Any]],
    companion_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fuse MinerU/VLM PDF materials with structured companion arXiv HTML figures, tables, and formulas."""
    merged = [dict(item) for item in vlm_items]
    by_key: dict[tuple[str, str], int] = {}
    for idx, item in enumerate(merged):
        key = normalize_material_key(
            str(item.get("kind") or ""),
            str(item.get("label") or ""),
            str(item.get("caption") or item.get("text") or ""),
        )
        if key and key not in by_key:
            by_key[key] = idx

    for c_item in companion_items:
        kind = str(c_item.get("kind") or "")
        key = normalize_material_key(
            kind,
            str(c_item.get("label") or ""),
            str(c_item.get("caption") or c_item.get("text") or ""),
        )
        target_idx = by_key.get(key) if key else None
        if target_idx is not None:
            v_item = merged[target_idx]
            v_item["companion_block_id"] = c_item.get("companion_block_id")
            v_item["shared_from_html"] = True
            if not v_item.get("bbox") and c_item.get("bbox"):
                v_item["bbox"] = c_item["bbox"]
                v_item["page"] = c_item["page"]
                v_item["page_width"] = c_item["page_width"]
                v_item["page_height"] = c_item["page_height"]
            if kind == "table":
                c_rows = c_item.get("rows") or []
                v_rows = v_item.get("rows") or []
                if len(c_rows) >= len(v_rows) and c_rows:
                    v_item["rows"] = c_rows
                    v_item["total_rows"] = c_item.get("total_rows") or len(c_rows)
                if c_item.get("caption") and len(str(c_item["caption"])) > len(
                    str(v_item.get("caption") or "")
                ):
                    v_item["caption"] = c_item["caption"]
                    v_item["text"] = c_item["caption"]
            elif kind == "equation":
                c_tex = str(c_item.get("text") or "").strip()
                if c_tex and "ltx_ERROR" not in c_tex:
                    v_item["text"] = c_tex
                    if c_item.get("label") and not v_item.get("label"):
                        v_item["label"] = c_item["label"]
            elif kind == "figure":
                if c_item.get("image_url"):
                    v_item["companion_image_url"] = c_item["image_url"]
                    if not v_item.get("bbox"):
                        v_item["image_url"] = c_item["image_url"]
                if c_item.get("caption") and len(str(c_item["caption"])) > len(
                    str(v_item.get("caption") or "")
                ):
                    v_item["caption"] = c_item["caption"]
                    v_item["text"] = c_item["caption"]
            continue

        # Append HTML figures, tables, and numbered equations omitted by VLM parsing.
        if (
            kind in {"figure", "table"}
            or extract_latex_tag(str(c_item.get("text") or "")) is not None
        ):
            if key:
                by_key[key] = len(merged)
            merged.append(dict(c_item))

    merged.sort(
        key=lambda item: (
            int(item.get("page") or 1),
            float((item.get("bbox") or {}).get("y0", 9999.0))
            if isinstance(item.get("bbox"), dict)
            else 9999.0,
            str(item.get("id") or ""),
        )
    )
    return merged


def asset_file_hash(path: Path) -> str:
    """Return SHA-256 hex digest for a companion asset file."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
