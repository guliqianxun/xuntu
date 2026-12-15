"""Deterministic pixel-exact PDF figure and table extractor using pypdfium2.

Grounds figure bounding boxes directly against native XObject Form / Image / Path
primitives (with rendered ink-projection fallback when clipped or rasterized) and
table bounding boxes against native horizontal rule clusters + enclosed text geometry,
paired with horizontal baseline-reconstructed bilingual/continued caption anchors.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xuntu.parsing.source_builder import PDFIUM_LOCK

_STOP_CAPTION_RE = re.compile(
    r"^(?:续\s*图|续\s*表|Figure|Fig\s*\.?|Table|Tab\s*\.?|图|表|\d+(?:\.\d+)*\s+[A-Z]|Abstract\b|Introduction\b|References\b)",
    re.IGNORECASE,
)

# Inline body prose starting with "图 5 显示..." or "Table 1 presents..." must not be misread as captions.
# Note: Chinese words are \w in Python regex so Chinese verbs must NOT require trailing \b.
_INLINE_PROSE_AFTER_LABEL_RE = re.compile(
    r"^(?:续\s*[图表]|图|表|Figure|Fig\s*\.?|Table|Tab\s*\.?)\s*\d+[A-Za-z]?(?:\.\d+)?(?:\s*[a-zA-Z])?\s*"
    r"(?:[:.：\uFF1A])?\s*"
    r"(?:(?:表明|可见|显示|给出|对比|说明|展示|证明|可知|总结|列出|反映|中|和|与|及|均|分别|对应|是|为|把|将|从|[）)】，,。；;])|"
    r"(?:shows?|illustrates?|presents?|demonstrates?|depicts?|summarizes?|lists?|compares?|displays?|reports?|provides?)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _ElementSpec:
    kind: str
    caption_re: re.Pattern[str]
    zh_prefix: str
    zh_cont_prefix: str
    en_prefix: str
    prefer_above: bool
    id_tag: str


_FIGURE_SPEC = _ElementSpec(
    kind="figure",
    caption_re=re.compile(
        r"^(续\s*图|图|Figure|Fig\s*\.?)\s*(\d+[A-Za-z]?(?:\.\d+)?)\s*(?:(Continued|\(cont\.?\))|([:.：\uFF1A])(?:\s+|$)|(?=\s+\S)|\s*$)",
        re.IGNORECASE,
    ),
    zh_prefix="图",
    zh_cont_prefix="续图",
    en_prefix="Figure",
    prefer_above=True,
    id_tag="fig",
)

_TABLE_SPEC = _ElementSpec(
    kind="table",
    caption_re=re.compile(
        r"^(续\s*表|表|Table|Tab\s*\.?)\s*(\d+[A-Za-z]?(?:\.\d+)?)\s*(?:(Continued|\(cont\.?\))|([:.：\uFF1A])(?:\s+|$)|(?=\s+\S)|\s*$)",
        re.IGNORECASE,
    ),
    zh_prefix="表",
    zh_cont_prefix="续表",
    en_prefix="Table",
    prefer_above=False,
    id_tag="tbl",
)

_Rect = tuple[float, float, float, float]
_TextLine = tuple[float, float, float, float, str]


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def _clean_caption_text(lines: list[str]) -> str:
    joined = ""
    for raw in lines:
        part = raw.replace("\x02", "-").replace("\u00ad", "").replace("\xa0", " ").strip()
        if not part:
            continue
        if not joined:
            joined = part
        elif (
            joined.endswith("-") and len(joined) >= 2 and joined[-2].isalpha() and part[0].islower()
        ):
            joined = joined[:-1] + part
        else:
            joined = joined + " " + part
    joined = re.sub(r"\b(Fig|Tab)\s+\.", r"\1.", joined, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", joined).strip()


def _reconstruct_text_lines(tp: Any, page_w: float, page_h: float) -> list[_TextLine]:
    """Reconstruct horizontal lines from PDFium text rects without CJK/digit scrambling.

    CJK ideographs often report slightly higher top coordinates than ASCII digits on the
    same baseline. Clustering by vertical interval overlap first and sorting tokens strictly
    by x0 prevents digits ("6", "9", "2021") from floating to the end of Chinese lines.
    """
    raw_fragments: list[_TextLine] = []
    for ri in range(tp.count_rects()):
        left, bottom, right, top = tp.get_rect(ri)
        txt = tp.get_text_bounded(left, bottom, right, top)
        txt = txt.replace("\xa0", " ").strip()
        if not txt:
            continue
        lx0 = max(0.0, min(float(left), page_w))
        lx1 = max(0.0, min(float(right), page_w))
        ly0 = max(0.0, min(page_h - float(top), page_h))
        ly1 = max(0.0, min(page_h - float(bottom), page_h))
        if lx0 < lx1 and ly0 < ly1:
            raw_fragments.append((lx0, ly0, lx1, ly1, txt))

    if not raw_fragments:
        return []

    raw_fragments.sort(key=lambda item: ((item[1] + item[3]) * 0.5, item[0]))
    bands: list[list[_TextLine]] = []
    for frag in raw_fragments:
        fx0, fy0, fx1, fy1, _ = frag
        f_cy = (fy0 + fy1) * 0.5
        f_h = max(fy1 - fy0, 1.0)
        placed = False
        for band in reversed(bands[-8:]):
            b_y0 = min(item[1] for item in band)
            b_y1 = max(item[3] for item in band)
            b_cy = sum((item[1] + item[3]) * 0.5 for item in band) / len(band)
            b_h = max(b_y1 - b_y0, 1.0)
            y_overlap = min(fy1, b_y1) - max(fy0, b_y0)
            if y_overlap > 0.0 and abs(f_cy - b_cy) <= max(f_h, b_h) * 0.55:
                band.append(frag)
                placed = True
                break
        if not placed:
            bands.append([frag])

    lines: list[_TextLine] = []
    for band in bands:
        band.sort(key=lambda item: item[0])
        cur: list[Any] | None = None
        for lx0, ly0, lx1, ly1, txt in band:
            if cur is None:
                cur = [lx0, ly0, lx1, ly1, txt]
                continue
            gap = lx0 - float(cur[2])
            # Split across two-column gutters (>= 18pt) while keeping quad caption tabs (~12pt) intact.
            if gap <= 18.0:
                prev_txt = str(cur[4])
                tight_cjk_or_digit = gap < 1.8 and (
                    _is_cjk_char(prev_txt[-1])
                    or _is_cjk_char(txt[0])
                    or (prev_txt[-1].isdigit() and txt[0].isdigit())
                )
                sep = (
                    ""
                    if (
                        tight_cjk_or_digit
                        or (gap < 2.2 and txt in {".", ",", ":", "：", "）", ")"})
                    )
                    else " "
                )
                cur[0] = min(float(cur[0]), lx0)
                cur[1] = min(float(cur[1]), ly0)
                cur[2] = max(float(cur[2]), lx1)
                cur[3] = max(float(cur[3]), ly1)
                cur[4] = f"{prev_txt}{sep}{txt}".strip()
            else:
                lines.append(
                    (float(cur[0]), float(cur[1]), float(cur[2]), float(cur[3]), str(cur[4]))
                )
                cur = [lx0, ly0, lx1, ly1, txt]
        if cur is not None:
            lines.append((float(cur[0]), float(cur[1]), float(cur[2]), float(cur[3]), str(cur[4])))

    lines.sort(key=lambda item: (item[1], item[0]))
    return lines


def _horiz_overlap_ratio(a: _Rect, b: _Rect) -> float:
    left = max(a[0], b[0])
    right = min(a[2], b[2])
    if right <= left:
        return 0.0
    min_w = min(a[2] - a[0], b[2] - b[0])
    return (right - left) / max(min_w, 1.0)


def _caption_between(a: _Rect, b: _Rect, barrier_rects: Iterable[_Rect]) -> bool:
    top_y = min(a[3], b[3])
    bot_y = max(a[1], b[1])
    if bot_y <= top_y + 1.0:
        return False
    span_x = (min(a[0], b[0]), top_y, max(a[2], b[2]), bot_y)
    for cx0, cy0, cx1, cy1 in barrier_rects:
        cy_mid = (cy0 + cy1) * 0.5
        if top_y <= cy_mid <= bot_y and _horiz_overlap_ratio(span_x, (cx0, cy0, cx1, cy1)) >= 0.25:
            return True
    return False


def _merge_graphic_boxes(
    boxes: list[_Rect],
    gap: float = 12.0,
    barrier_rects: list[_Rect] | None = None,
) -> list[_Rect]:
    """Cluster overlapping or adjacent sub-graphics (multi-panel plots) without crossing barriers."""
    merged = list(boxes)
    barriers = barrier_rects or []
    changed = True
    while changed:
        changed = False
        out: list[_Rect] = []
        used = [False] * len(merged)
        for i, a in enumerate(merged):
            if used[i]:
                continue
            ax0, ay0, ax1, ay1 = a
            for j in range(i + 1, len(merged)):
                if used[j]:
                    continue
                bx0, by0, bx1, by1 = merged[j]
                if ax0 - gap <= bx1 and bx0 - gap <= ax1 and ay0 - gap <= by1 and by0 - gap <= ay1:
                    if barriers and _caption_between(
                        (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1), barriers
                    ):
                        continue
                    ax0 = min(ax0, bx0)
                    ay0 = min(ay0, by0)
                    ax1 = max(ax1, bx1)
                    ay1 = max(ay1, by1)
                    used[j] = True
                    changed = True
            used[i] = True
            out.append((ax0, ay0, ax1, ay1))
        merged = out
    return merged


def _rects_overlap(a: _Rect, b: _Rect, margin: float = 0.5) -> bool:
    return (
        a[0] <= b[2] + margin
        and b[0] <= a[2] + margin
        and a[1] <= b[3] + margin
        and b[1] <= a[3] + margin
    )


def _merge_horizontal_rule_rows(
    rules: list[_Rect],
    page_w: float,
    tbl_caption_rects: list[_Rect],
) -> list[_Rect]:
    """Stitch column-segmented horizontal table rules (e.g. Founder/LaTeX three-line tables)."""
    if not rules:
        return []
    ordered = sorted(rules, key=lambda r: ((r[1] + r[3]) * 0.5, r[0]))
    merged_rows: list[_Rect] = []
    col_mid = page_w * 0.5
    has_centered_cap = any(
        cap[0] < col_mid - 20.0 and cap[2] > col_mid + 20.0 for cap in tbl_caption_rects
    )
    for rx0, ry0, rx1, ry1 in ordered:
        r_cy = (ry0 + ry1) * 0.5
        placed = False
        for i, (mx0, my0, mx1, my1) in enumerate(merged_rows):
            m_cy = (my0 + my1) * 0.5
            if abs(r_cy - m_cy) > 3.5:
                continue
            gap_x = max(rx0 - mx1, mx0 - rx1, 0.0)
            if gap_x > 46.0:
                continue
            crosses_gutter = mx1 <= col_mid + 8.0 and rx0 >= col_mid - 8.0
            if crosses_gutter and gap_x > 16.0 and not has_centered_cap:
                continue
            merged_rows[i] = (min(mx0, rx0), min(my0, ry0), max(mx1, rx1), max(my1, ry1))
            placed = True
            break
        if not placed:
            merged_rows.append((rx0, ry0, rx1, ry1))
    return merged_rows


def _cluster_table_rules(
    rules: list[_Rect],
    text_lines: list[_TextLine],
    table_caption_rects: list[_Rect],
    page_w: float,
    page_h: float,
) -> list[_Rect]:
    """Cluster native PDF horizontal rules into verified table bounding boxes."""
    if not rules:
        return []
    stitched = _merge_horizontal_rule_rows(rules, page_w, table_caption_rects)
    ordered = sorted(stitched, key=lambda r: (r[1], r[0]))
    clusters: list[list[_Rect]] = []
    for rule in ordered:
        rx0, ry0, rx1, ry1 = rule
        placed = False
        for cluster in clusters:
            cx0 = min(r[0] for r in cluster)
            cy0 = min(r[1] for r in cluster)
            cx1 = max(r[2] for r in cluster)
            cy1 = max(r[3] for r in cluster)
            v_gap = ry0 - cy1
            if v_gap > 260.0:
                continue
            overlap = _horiz_overlap_ratio((cx0, cy0, cx1, cy1), rule)
            if overlap < 0.55:
                continue
            same_outer_span = abs(cx0 - rx0) <= 10.0 and abs(cx1 - rx1) <= 10.0
            if v_gap > 55.0 and not same_outer_span:
                continue
            if _caption_between((cx0, cy0, cx1, cy1), rule, table_caption_rects):
                continue
            cluster.append(rule)
            placed = True
            break
        if not placed:
            clusters.append([rule])

    boxes: list[_Rect] = []
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        tx0 = min(r[0] for r in cluster)
        ty0 = min(r[1] for r in cluster)
        tx1 = max(r[2] for r in cluster)
        ty1 = max(r[3] for r in cluster)
        if (ty1 - ty0) < 16.0 or (tx1 - tx0) < 50.0:
            continue
        # Expand tightly around any text glyphs inside the table's rule span.
        ex0, ey0, ex1, ey1 = tx0, ty0, tx1, ty1
        for lx0, ly0, lx1, ly1, _ in text_lines:
            if ly0 >= ty0 - 3.0 and ly1 <= ty1 + 3.0 and lx1 >= tx0 - 12.0 and lx0 <= tx1 + 12.0:
                ex0 = min(ex0, lx0)
                ex1 = max(ex1, lx1)
                ey0 = min(ey0, ly0)
                ey1 = max(ey1, ly1)
        boxes.append((max(0.0, ex0), max(0.0, ey0), min(page_w, ex1), min(page_h, ey1)))
    return boxes


def _is_likely_prose_paragraph_line(line: _TextLine, page_w: float) -> bool:
    """Identify dense prose body lines that act as vertical barriers between stacked figures."""
    lx0, _ly0, lx1, _ly1, txt = line
    if _FIGURE_SPEC.caption_re.match(txt) or _TABLE_SPEC.caption_re.match(txt):
        if not _INLINE_PROSE_AFTER_LABEL_RE.match(txt):
            return False
    bw = lx1 - lx0
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", txt))
    word_count = len(re.findall(r"\b[a-zA-Z]{3,}\b", txt))
    # Ignore short axis/subplot labels like "2021-07-06 16:00 UTC" or "Precipitation (mm/h)".
    if cjk_count < 9 and word_count < 5:
        return False
    return bw >= page_w * 0.28


def _parse_caption_line(txt: str, spec: _ElementSpec) -> dict[str, Any] | None:
    """Parse caption prefix, number, continued flag, and guard against inline prose mentions."""
    normalized = re.sub(r"\b(Fig|Tab)\s+\.", r"\1.", txt.strip(), flags=re.IGNORECASE)
    m = spec.caption_re.match(normalized)
    if not m:
        return None
    # Collapse spaces between CJK glyphs before checking inline prose verbs (e.g. "可 见" -> "可见").
    compact_cjk = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", normalized)
    if _INLINE_PROSE_AFTER_LABEL_RE.match(normalized) or _INLINE_PROSE_AFTER_LABEL_RE.match(
        compact_cjk
    ):
        return None
    # Reject inline sub-figure references without a caption separator (e.g. "图 4 f 可见..." or "Fig. 4f shows").
    if re.match(
        r"^(?:图|表|Figure|Fig\s*\.?|Table|Tab\s*\.?)\s*\d+\s*[a-zA-Z]\b\s*(?!Continued\b)",
        normalized,
        re.IGNORECASE,
    ):
        return None
    prefix = re.sub(r"\s+", "", m.group(1))
    base_num = m.group(2)
    cont_token = m.group(3)
    tail_text = normalized[m.end() :].strip()
    if re.match(r"^Continued\b", tail_text, re.IGNORECASE):
        cont_token = "Continued"
    is_cont = prefix.startswith("续") or bool(cont_token)
    is_zh = prefix.startswith(("续", spec.zh_prefix))
    number = f"{base_num.lower()}-cont" if is_cont else base_num.lower()
    if is_cont:
        label = (
            f"{spec.zh_cont_prefix} {base_num}" if is_zh else f"{spec.en_prefix} {base_num} (Cont.)"
        )
    else:
        label = f"{spec.zh_prefix} {base_num}" if is_zh else f"{spec.en_prefix} {base_num}"
    return {
        "base_number": base_num,
        "number": number,
        "label": label,
        "is_zh": is_zh,
        "is_cont": is_cont,
        "text": normalized,
    }


def parse_caption_label(txt: str, *, kind: str = "figure") -> tuple[str, str] | None:
    """Parse canonical caption number key (e.g. '6-cont') and display label (e.g. '续图 6')."""
    spec = _FIGURE_SPEC if kind == "figure" else _TABLE_SPEC
    first_line = (txt.strip().splitlines() or [""])[0].strip()
    if not first_line:
        return None
    parsed = _parse_caption_line(first_line, spec)
    if not parsed:
        return None
    return str(parsed["number"]), str(parsed["label"])


def _extract_captions(
    text_lines: list[_TextLine],
    page_w: float,
    spec: _ElementSpec,
    horizontal_rules: list[_Rect] | None = None,
) -> list[dict[str, Any]]:
    """Group wrapped and stacked bilingual caption lines (e.g. 图 7 + Fig. 7) cleanly."""
    rules = horizontal_rules or []
    raw_captions: list[dict[str, Any]] = []
    for li, line in enumerate(text_lines):
        lx0, ly0, lx1, ly1, ltxt = line
        parsed = _parse_caption_line(ltxt, spec)
        if not parsed:
            continue
        cap_lines = [parsed["text"]]
        cap_x0, cap_y0, cap_x1, cap_y1 = lx0, ly0, lx1, ly1
        line_h = max(ly1 - ly0, 7.0)
        col_mid = page_w * 0.5
        in_left_col = cap_x1 < col_mid + 18.0
        in_right_col = cap_x0 > col_mid - 18.0

        candidates = sorted(
            (other for oi, other in enumerate(text_lines) if oi != li and other[1] >= cap_y0 - 2.0),
            key=lambda item: (item[1], item[0]),
        )
        for ox0, oy0, ox1, oy1, otxt in candidates:
            if len(cap_lines) >= 6:
                break
            gap_y = oy0 - cap_y1
            if gap_y < -2.0:
                continue
            if gap_y > max(line_h * 1.15, 9.5):
                break
            if (oy1 - oy0) > line_h * 1.25:
                break
            if cap_lines[-1].rstrip().endswith((".", "。")) and (
                gap_y > line_h * 0.55 or (otxt and otxt[0].islower())
            ):
                break
            if in_left_col and ox0 > col_mid + 8.0:
                continue
            if in_right_col and ox1 < col_mid - 8.0:
                continue
            # Never swallow table column headers or text across a horizontal table rule.
            if rules and _caption_between(
                (cap_x0, cap_y0, cap_x1, cap_y1), (ox0, oy0, ox1, oy1), rules
            ):
                break
            norm_other = re.sub(r"\b(Fig|Tab)\s+\.", r"\1.", otxt.strip(), flags=re.IGNORECASE)
            if _STOP_CAPTION_RE.match(norm_other) and (
                _parse_caption_line(norm_other, _FIGURE_SPEC)
                or _parse_caption_line(norm_other, _TABLE_SPEC)
                or re.match(
                    r"^(?:\d+(?:\.\d+)*\s+[A-Z]|Abstract|Introduction|References)", norm_other, re.I
                )
            ):
                break
            if ox0 > cap_x1 + 36.0 or ox1 < cap_x0 - 36.0:
                continue
            cap_lines.append(norm_other)
            cap_x0 = min(cap_x0, ox0)
            cap_x1 = max(cap_x1, ox1)
            cap_y1 = max(cap_y1, oy1)

        raw_captions.append(
            {
                "number": parsed["number"],
                "base_number": parsed["base_number"],
                "label": parsed["label"],
                "is_zh": parsed["is_zh"],
                "is_cont": parsed["is_cont"],
                "caption": _clean_caption_text(cap_lines),
                "rect": (cap_x0, cap_y0, cap_x1, cap_y1),
            }
        )

    # Merge stacked bilingual pairs (e.g., "图 7 ..." followed within <= 24pt by "Fig. 7 ...")
    # so Chinese and English captions act as a single barrier and never compete for the graphic box.
    merged_captions: list[dict[str, Any]] = []
    skip_indices: set[int] = set()
    for i, cap in enumerate(raw_captions):
        if i in skip_indices:
            continue
        cx0, cy0, cx1, cy1 = cap["rect"]
        caption_parts = [cap["caption"]]
        label = cap["label"]
        for j in range(i + 1, len(raw_captions)):
            if j in skip_indices:
                continue
            nxt = raw_captions[j]
            if nxt["number"] != cap["number"]:
                continue
            nx0, ny0, nx1, ny1 = nxt["rect"]
            v_gap = ny0 - cy1
            if -4.0 <= v_gap <= 24.0 and not (
                rules and _caption_between((cx0, cy0, cx1, cy1), (nx0, ny0, nx1, ny1), rules)
            ):
                skip_indices.add(j)
                cx0 = min(cx0, nx0)
                cy0 = min(cy0, ny0)
                cx1 = max(cx1, nx1)
                cy1 = max(cy1, ny1)
                caption_parts.append(nxt["caption"])
                if not cap["is_zh"] and nxt["is_zh"]:
                    label = nxt["label"]
                break
        merged_captions.append(
            {
                "number": cap["number"],
                "base_number": cap["base_number"],
                "label": label,
                "caption": "\n".join(part for part in caption_parts if part),
                "rect": (cx0, cy0, cx1, cy1),
            }
        )

    return merged_captions


def _render_ink_fallback_box(
    page: Any,
    corridor: _Rect,
    page_w: float,
    page_h: float,
    cached_bmp: dict[str, Any],
) -> _Rect | None:
    """Measure tight non-white ink bounding box inside a barrier-bounded corridor."""
    if "buf" not in cached_bmp:
        bitmap = page.render(scale=1.0, rev_byteorder=True)
        try:
            cached_bmp["buf"] = bytes(bitmap.buffer)
            cached_bmp["iw"] = int(bitmap.width)
            cached_bmp["ih"] = int(bitmap.height)
            cached_bmp["stride"] = int(bitmap.stride)
            cached_bmp["ch"] = int(bitmap.n_channels)
        finally:
            bitmap.close()

    buf: bytes = cached_bmp["buf"]
    iw: int = cached_bmp["iw"]
    ih: int = cached_bmp["ih"]
    stride: int = cached_bmp["stride"]
    ch: int = cached_bmp["ch"]
    if iw <= 0 or ih <= 0 or ch < 3:
        return None

    sx = iw / max(page_w, 1.0)
    sy = ih / max(page_h, 1.0)
    px0 = max(0, min(iw - 1, int(math.floor(corridor[0] * sx))))
    py0 = max(0, min(ih - 1, int(math.floor(corridor[1] * sy))))
    px1 = max(px0 + 1, min(iw, int(math.ceil(corridor[2] * sx))))
    py1 = max(py0 + 1, min(ih, int(math.ceil(corridor[3] * sy))))
    if px1 - px0 < 24 or py1 - py0 < 20:
        return None

    minx, miny, maxx, maxy = px1, py1, px0, py0
    ink_pixels = 0
    for y in range(py0, py1):
        row = buf[y * stride : y * stride + iw * ch]
        for x in range(px0, px1):
            off = x * ch
            if row[off] < 245 or row[off + 1] < 245 or row[off + 2] < 245:
                ink_pixels += 1
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    if ink_pixels < 60 or maxx <= minx or maxy <= miny:
        return None

    rx0 = max(0.0, minx / sx)
    ry0 = max(0.0, miny / sy)
    rx1 = min(page_w, (maxx + 1) / sx)
    ry1 = min(page_h, (maxy + 1) / sy)
    if (rx1 - rx0) < 32.0 or (ry1 - ry0) < 24.0:
        return None
    return (rx0, ry0, rx1, ry1)


def _match_captions_to_regions(
    captions: list[dict[str, Any]],
    regions: list[_Rect],
    page: Any | None,
    all_caption_rects: list[_Rect],
    prose_rects: list[_Rect],
    text_lines: list[_TextLine],
    page_idx: int,
    page_w: float,
    page_h: float,
    spec: _ElementSpec,
    cached_bmp: dict[str, Any],
) -> list[dict[str, Any]]:
    """Pair captions with native visual boxes cleanly, falling back to corridor ink bounds."""
    matched: list[dict[str, Any]] = []
    pad = 3.0
    col_mid = page_w * 0.5
    header_floor = min(56.0, page_h * 0.08)
    footer_ceil = max(page_h - 52.0, page_h * 0.92)

    # Globally score all (caption, region) pairs first so tight above-caption matches
    # (e.g. 图 3 -> Form below 图 2) are claimed before loose opposite-direction matches.
    scored_pairs: list[tuple[float, int, int]] = []
    for ci, cap in enumerate(captions):
        cx0, cy0, cx1, cy1 = cap["rect"]
        expanded_cap = (max(0.0, cx0 - 48.0), cy0, min(page_w, cx1 + 48.0), cy1)
        for ri, rbox in enumerate(regions):
            gx0, gy0, gx1, gy1 = rbox
            if _horiz_overlap_ratio(rbox, expanded_cap) < 0.30:
                continue
            above_gap = cy0 - gy1
            below_gap = gy0 - cy1
            if spec.prefer_above:
                if -14.0 <= above_gap <= 95.0:
                    score = max(0.0, above_gap)
                elif -10.0 <= below_gap <= 55.0:
                    # Single-column figure captions should not loosely match full-width panels below them.
                    cap_in_single_col = cx1 < col_mid + 18.0 or cx0 > col_mid - 18.0
                    if cap_in_single_col and (gx1 - gx0) > page_w * 0.62:
                        continue
                    score = 120.0 + max(0.0, below_gap)
                else:
                    continue
            else:
                if -14.0 <= below_gap <= 95.0:
                    score = max(0.0, below_gap)
                elif -10.0 <= above_gap <= 55.0:
                    score = 120.0 + max(0.0, above_gap)
                else:
                    continue
            scored_pairs.append((score, ci, ri))

    scored_pairs.sort(key=lambda item: item[0])
    used_caps: set[int] = set()
    used_regions: set[int] = set()
    assigned_region: dict[int, _Rect] = {}
    for _score, ci, ri in scored_pairs:
        if ci in used_caps or ri in used_regions:
            continue
        used_caps.add(ci)
        used_regions.add(ri)
        assigned_region[ci] = regions[ri]

    for ci, cap in enumerate(captions):
        cx0, cy0, cx1, cy1 = cap["rect"]
        chosen_box: _Rect | None = assigned_region.get(ci)
        if chosen_box is None and spec.kind == "figure" and page is not None:
            # Determine column corridor strictly above this caption (bounded by barriers) for
            # clipped GIS Form XObjects, ungrouped vector figures, or scanned pages.
            in_left_col = cx1 < col_mid + 18.0
            in_right_col = cx0 > col_mid - 18.0
            if in_left_col and not in_right_col:
                col_x0, col_x1 = 18.0, col_mid - 4.0
            elif in_right_col and not in_left_col:
                col_x0, col_x1 = col_mid + 4.0, page_w - 18.0
            else:
                col_x0, col_x1 = 18.0, page_w - 18.0

            barriers = [
                r
                for r in (all_caption_rects + prose_rects)
                if not _rects_overlap(r, (cx0, cy0, cx1, cy1))
            ]
            corridor_top = header_floor
            for bx0, _by0, bx1, by1 in barriers:
                if (
                    by1 < cy0 - 8.0
                    and _horiz_overlap_ratio((col_x0, 0.0, col_x1, 1.0), (bx0, 0.0, bx1, 1.0))
                    >= 0.25
                ):
                    corridor_top = max(corridor_top, by1 + 2.0)
            corridor_bot = min(footer_ceil, cy0 - 2.0)
            if corridor_bot - corridor_top >= 36.0:
                chosen_box = _render_ink_fallback_box(
                    page,
                    (col_x0, corridor_top, col_x1, corridor_bot),
                    page_w,
                    page_h,
                    cached_bmp,
                )

        if chosen_box is None:
            continue

        gx0, gy0, gx1, gy1 = chosen_box
        bx0 = max(0.0, gx0 - pad)
        by0 = max(0.0, gy0 - pad)
        bx1 = min(page_w, gx1 + pad)
        by1 = min(page_h, gy1 + pad)

        # Gently include short standalone axis/legend text labels touching within 14pt outside graphic edges.
        if spec.kind == "figure":
            for lx0, ly0, lx1, ly1, ltxt in text_lines:
                if len(ltxt) > 36 or (ly1 - ly0) > 12.5:
                    continue
                if ly0 < header_floor or ly1 > footer_ceil:
                    continue
                line_rect = (lx0, ly0, lx1, ly1)
                if any(
                    _rects_overlap(line_rect, r, margin=1.5)
                    for r in all_caption_rects + prose_rects
                ):
                    continue
                near_h = bx0 - 14.0 <= lx1 and lx0 <= bx1 + 14.0
                near_v = by0 - 10.0 <= ly1 and ly0 <= by1 + 10.0
                if near_h and near_v:
                    if gy1 <= cy0 + 4.0 and ly1 > cy0 - 1.5:
                        continue
                    bx0 = min(bx0, max(0.0, lx0 - 2.0))
                    by0 = min(by0, max(0.0, ly0 - 2.0))
                    bx1 = max(bx1, min(page_w, lx1 + 2.0))
                    by1 = max(by1, min(page_h, ly1 + 2.0))

        # Clamp strictly outside any overlapping caption barriers (both own caption & adjacent captions).
        for rx0, ry0, rx1, ry1 in all_caption_rects:
            if _horiz_overlap_ratio((bx0, by0, bx1, by1), (rx0, ry0, rx1, ry1)) < 0.25:
                continue
            r_mid = (ry0 + ry1) * 0.5
            g_mid = (gy0 + gy1) * 0.5
            if r_mid >= g_mid and ry0 <= by1 + 2.0:
                by1 = min(by1, max(by0 + 16.0, ry0 - 1.5))
            elif r_mid < g_mid and ry1 >= by0 - 2.0:
                by0 = max(by0, min(by1 - 16.0, ry1 + 1.5))

        if (bx1 - bx0) < 20.0 or (by1 - by0) < 16.0:
            continue

        matched.append(
            {
                "id": f"p{page_idx + 1}-{spec.id_tag}-{cap['number']}",
                "number": cap["number"],
                "base_number": cap.get("base_number") or cap["number"],
                "label": cap["label"],
                "caption": cap["caption"],
                "bbox": {
                    "x0": round(bx0, 2),
                    "y0": round(by0, 2),
                    "x1": round(bx1, 2),
                    "y1": round(by1, 2),
                },
                "caption_y0": round(cy0, 2),
                "page_width": page_w,
                "page_height": page_h,
            }
        )

    matched.sort(key=lambda item: (round(item["bbox"]["y0"] / 40.0), item["bbox"]["x0"]))
    return matched


def _analyze_loaded_page(page: Any, page_idx: int) -> dict[str, Any]:
    """Extract lines, captions, graphic/rule clusters, and paired visuals for one open PDFium page."""
    from pypdfium2 import raw as pdfium_c

    w, h = page.get_size()
    w = max(float(w), 1.0)
    h = max(float(h), 1.0)

    # 1) Native Form / Image figure primitives (top-level composite graphics in page space).
    raw_gfx: list[_Rect] = []
    for obj in page.get_objects(
        filter=[pdfium_c.FPDF_PAGEOBJ_FORM, pdfium_c.FPDF_PAGEOBJ_IMAGE],
        max_depth=1,
    ):
        try:
            left, bottom, right, top = obj.get_bounds()
        except Exception:
            continue
        raw_w = float(right) - float(left)
        raw_h = float(top) - float(bottom)
        if not all(math.isfinite(v) for v in (left, bottom, right, top)):
            continue
        # Reject unclipped oversized GIS/background Forms before clamping.
        if raw_w > w * 0.98 and raw_h > h * 0.92:
            continue
        x0 = max(0.0, min(float(left), w))
        x1 = max(0.0, min(float(right), w))
        y0 = max(0.0, min(h - float(top), h))
        y1 = max(0.0, min(h - float(bottom), h))
        bw, bh = x1 - x0, y1 - y0
        if bw < 28.0 or bh < 20.0:
            continue
        aspect = bw / max(bh, 1.0)
        if aspect > 18.0 or aspect < (1.0 / 18.0):
            continue
        raw_gfx.append((x0, y0, x1, y1))

    # 2) Native path primitives (horizontal table rules + non-trivial graphic vector shapes).
    raw_rules: list[_Rect] = []
    raw_vector_gfx: list[_Rect] = []
    header_floor = min(56.0, h * 0.08)
    footer_ceil = max(h - 52.0, h * 0.92)
    for obj in page.get_objects(
        filter=[pdfium_c.FPDF_PAGEOBJ_PATH],
        max_depth=3,
    ):
        try:
            left, bottom, right, top = obj.get_bounds()
        except Exception:
            continue
        if not all(math.isfinite(v) for v in (left, bottom, right, top)):
            continue
        x0 = max(0.0, min(float(left), w))
        x1 = max(0.0, min(float(right), w))
        y0 = max(0.0, min(h - float(top), h))
        y1 = max(0.0, min(h - float(bottom), h))
        bw, bh = x1 - x0, y1 - y0
        if 50.0 <= bw <= w * 0.94 and 0.0 <= bh <= 5.0:
            raw_rules.append((x0, y0, x1, y1))
        elif (
            (bw >= 12.0 and bh >= 12.0)
            and not (bw > w * 0.94 and bh > h * 0.88)
            and y0 >= header_floor
            and y1 <= footer_ceil
        ):
            raw_vector_gfx.append((x0, y0, x1, y1))

    # 3) Horizontal baseline-reconstructed text lines in top-left PDF coordinates.
    tp = page.get_textpage()
    try:
        text_lines = _reconstruct_text_lines(tp, w, h)
    finally:
        tp.close()

    fig_captions = _extract_captions(text_lines, w, _FIGURE_SPEC)
    tbl_captions = _extract_captions(text_lines, w, _TABLE_SPEC, horizontal_rules=raw_rules)
    all_caption_rects = [cap["rect"] for cap in fig_captions + tbl_captions]
    prose_rects = [
        (ln[0], ln[1], ln[2], ln[3]) for ln in text_lines if _is_likely_prose_paragraph_line(ln, w)
    ]

    # Cluster Form/Image graphics first; keep candidate vector-path clusters separate from
    # already-complete Form/Image composites so adjacent decorations never inflate a Form bounds.
    fig_boxes = _merge_graphic_boxes(
        raw_gfx, gap=12.0, barrier_rects=all_caption_rects + prose_rects
    )
    if raw_vector_gfx and len(fig_captions) > len(fig_boxes):
        clean_vectors = [
            vbox
            for vbox in raw_vector_gfx
            if not any(
                vbox[1] < cap_r[1] - 4.0
                and vbox[3] > cap_r[3] + 4.0
                and _horiz_overlap_ratio(vbox, cap_r) >= 0.25
                for cap_r in all_caption_rects
            )
            and not any(_rects_overlap(vbox, fbox, margin=12.0) for fbox in fig_boxes)
        ]
        vec_clusters = [
            box
            for box in _merge_graphic_boxes(
                clean_vectors, gap=14.0, barrier_rects=all_caption_rects + prose_rects
            )
            if (box[2] - box[0]) >= 45.0
            and (box[3] - box[1]) >= 32.0
            and not any(_rects_overlap(box, fbox, margin=4.0) for fbox in fig_boxes)
        ]
        fig_boxes = fig_boxes + vec_clusters

    tbl_boxes = _cluster_table_rules(
        raw_rules,
        text_lines,
        [cap["rect"] for cap in tbl_captions],
        w,
        h,
    )

    cached_bmp: dict[str, Any] = {}
    page_figs = _match_captions_to_regions(
        fig_captions,
        fig_boxes,
        page,
        all_caption_rects,
        prose_rects,
        text_lines,
        page_idx,
        w,
        h,
        _FIGURE_SPEC,
        cached_bmp,
    )
    page_tbls = _match_captions_to_regions(
        tbl_captions,
        tbl_boxes,
        None,
        all_caption_rects,
        prose_rects,
        text_lines,
        page_idx,
        w,
        h,
        _TABLE_SPEC,
        cached_bmp,
    )
    return {
        "page_index": page_idx,
        "width": w,
        "height": h,
        "figures": page_figs,
        "tables": page_tbls,
        "fig_captions": fig_captions,
        "tbl_captions": tbl_captions,
        "graphic_clusters": fig_boxes,
        "table_clusters": tbl_boxes,
        "text_lines": text_lines,
    }


def extract_pdf_page_anchors(pdf_path: Path, page_index: int) -> dict[str, Any]:
    """Extract deterministic native visual anchors, captions, and text lines for one 0-based page."""
    if not pdf_path.is_file() or page_index < 0:
        return {
            "page_index": page_index,
            "width": 612.0,
            "height": 792.0,
            "figures": [],
            "tables": [],
            "fig_captions": [],
            "tbl_captions": [],
            "graphic_clusters": [],
            "table_clusters": [],
            "text_lines": [],
        }
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            if page_index >= len(doc):
                return {
                    "page_index": page_index,
                    "width": 612.0,
                    "height": 792.0,
                    "figures": [],
                    "tables": [],
                    "fig_captions": [],
                    "tbl_captions": [],
                    "graphic_clusters": [],
                    "table_clusters": [],
                    "text_lines": [],
                }
            page = doc[page_index]
            try:
                return _analyze_loaded_page(page, page_index)
            finally:
                page.close()
        finally:
            doc.close()


def extract_pdf_visuals(pdf_path: Path) -> dict[str, dict[int, list[dict[str, Any]]]]:
    """Extract verified top-left PDF-point figure and table boxes per 0-based page index."""
    empty: dict[str, dict[int, list[dict[str, Any]]]] = {"figures": {}, "tables": {}}
    if not pdf_path.is_file():
        return empty
    import pypdfium2 as pdfium

    figures_by_page: dict[int, list[dict[str, Any]]] = {}
    tables_by_page: dict[int, list[dict[str, Any]]] = {}

    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            for page_idx in range(len(doc)):
                page = doc[page_idx]
                try:
                    analyzed = _analyze_loaded_page(page, page_idx)
                    if analyzed["figures"]:
                        figures_by_page[page_idx] = analyzed["figures"]
                    if analyzed["tables"]:
                        tables_by_page[page_idx] = analyzed["tables"]
                finally:
                    page.close()
        finally:
            doc.close()

    return {"figures": figures_by_page, "tables": tables_by_page}


def extract_pdf_figures(pdf_path: Path) -> dict[int, list[dict[str, Any]]]:
    """Extract verified top-left PDF-point figure boxes and captions per 0-based page index."""
    return extract_pdf_visuals(pdf_path)["figures"]


def extract_pdf_tables(pdf_path: Path) -> dict[int, list[dict[str, Any]]]:
    """Extract verified top-left PDF-point table boxes and captions per 0-based page index."""
    return extract_pdf_visuals(pdf_path)["tables"]
