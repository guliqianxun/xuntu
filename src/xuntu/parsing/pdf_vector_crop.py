"""Native vector PDF & SVG figure extraction for PDF regions.

- `render_pdf_region_crop_pdf`: 100% lossless vector PDF crop via pypdf (mediabox/cropbox).
- `render_pdf_region_crop_svg`: extracts native PDF vector paths (Bezier curves, fills,
  strokes), vector text labels, and hybrid embedded raster images via pypdfium2 into a
  standalone SVG document, with crisp HiDPI raster-in-SVG fallback for pure-scan pages.
"""

from __future__ import annotations

import base64
import ctypes
import html
import io
import math
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

from xuntu.parsing.source_builder import PDFIUM_LOCK, encode_png, pack_bitmap_region_rgb

_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def render_pdf_region_crop_pdf(
    pdf_path: Path,
    *,
    page: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> bytes:
    """Crop one PDF page to bottom-left rect [x0, y0, x1, y1] as a lossless vector PDF."""
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁切区域无效（宽高必须大于 0）")
    reader = PdfReader(str(pdf_path))
    idx = page - 1
    if not 0 <= idx < len(reader.pages):
        raise ValueError(f"页码超出范围：{page}")
    src_page = reader.pages[idx]
    pw = float(src_page.mediabox.width)
    ph = float(src_page.mediabox.height)
    cx0 = max(0.0, min(float(x0), pw))
    cy0 = max(0.0, min(float(y0), ph))
    cx1 = max(cx0 + 1.0, min(float(x1), pw))
    cy1 = max(cy0 + 1.0, min(float(y1), ph))

    writer = PdfWriter()
    out_page = writer.add_page(src_page)
    box = RectangleObject((cx0, cy0, cx1, cy1))
    out_page.mediabox = box
    out_page.cropbox = box
    out_page.trimbox = box
    out_page.artbox = box
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _mul_mat(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_pt(
    m: tuple[float, float, float, float, float, float], x: float, y: float
) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _rgba_to_svg(r: int, g: int, b: int, a: int) -> tuple[str, float]:
    return f"#{r:02x}{g:02x}{b:02x}", round(max(0.0, min(1.0, a / 255.0)), 3)


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") or "0"


def render_pdf_region_crop_svg(
    pdf_path: Path,
    *,
    page: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    fallback_png_fn=None,
) -> tuple[bytes, str]:
    """Extract PDF vector paths, text, and embedded images in [x0, y0, x1, y1] as SVG.

    Returns `(svg_bytes, vector_mode)` where `vector_mode` is one of:
    `'native-svg'`, `'hybrid-svg'`, or `'raster-fallback'`.
    """
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁切区域无效（宽高必须大于 0）")

    import pypdfium2 as pdfium
    from pypdfium2 import raw as c

    def get_mat(obj) -> tuple[float, float, float, float, float, float]:
        mat = c.FS_MATRIX()
        if c.FPDFPageObj_GetMatrix(obj, mat):
            return (
                float(mat.a),
                float(mat.b),
                float(mat.c),
                float(mat.d),
                float(mat.e),
                float(mat.f),
            )
        return _IDENTITY

    elements: list[str] = []
    path_count = 0
    img_count = 0
    text_count = 0

    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            idx = page - 1
            if not 0 <= idx < len(doc):
                raise ValueError(f"页码超出范围：{page}")
            pdf_page = doc[idx]
            try:
                pw, ph = pdf_page.get_size()
                pw, ph = max(float(pw), 1.0), max(float(ph), 1.0)
                rx0 = max(0.0, min(float(x0), pw))
                ry0 = max(0.0, min(float(y0), ph))
                rx1 = max(rx0 + 1.0, min(float(x1), pw))
                ry1 = max(ry0 + 1.0, min(float(y1), ph))
                crop_w = rx1 - rx0
                crop_h = ry1 - ry0

                tp = pdf_page.get_textpage()
                try:

                    def to_svg(px: float, py: float) -> tuple[float, float]:
                        return (px - rx0, ry1 - py)

                    def walk(
                        obj, parent_m: tuple[float, float, float, float, float, float], depth: int
                    ) -> None:
                        nonlocal path_count, img_count, text_count
                        if depth > 6 or len(elements) > 8000:
                            return
                        obj_type = c.FPDFPageObj_GetType(obj)
                        if obj_type == c.FPDF_PAGEOBJ_FORM:
                            fm = _mul_mat(parent_m, get_mat(obj))
                            count = c.FPDFFormObj_CountObjects(obj)
                            for fi in range(count):
                                child = c.FPDFFormObj_GetObject(obj, fi)
                                if child:
                                    walk(child, fm, depth + 1)
                            return

                        bl, bb, br, bt = c.c_float(), c.c_float(), c.c_float(), c.c_float()
                        if not c.FPDFPageObj_GetBounds(obj, bl, bb, br, bt):
                            return
                        corners = [
                            _apply_pt(parent_m, cx, cy)
                            for cx in (bl.value, br.value)
                            for cy in (bb.value, bt.value)
                        ]
                        ox0 = min(p[0] for p in corners)
                        ox1 = max(p[0] for p in corners)
                        oy0 = min(p[1] for p in corners)
                        oy1 = max(p[1] for p in corners)
                        if ox1 < rx0 - 1.0 or ox0 > rx1 + 1.0 or oy1 < ry0 - 1.0 or oy0 > ry1 + 1.0:
                            return

                        if obj_type == c.FPDF_PAGEOBJ_PATH:
                            seg_count = c.FPDFPath_CountSegments(obj)
                            if seg_count <= 0:
                                return
                            fm_c, sm_c = c.c_int(), c.c_int()
                            if not c.FPDFPath_GetDrawMode(obj, fm_c, sm_c):
                                return
                            fill_mode, do_stroke = fm_c.value, bool(sm_c.value)
                            if fill_mode == 0 and not do_stroke:
                                return
                            # Skip giant full-page white background boxes.
                            if (ox1 - ox0) > pw * 0.92 and (oy1 - oy0) > ph * 0.88:
                                return
                            path_m = _mul_mat(parent_m, get_mat(obj))
                            cmds: list[str] = []
                            bez_pts: list[tuple[float, float]] = []
                            for si in range(seg_count):
                                seg = c.FPDFPath_GetPathSegment(obj, si)
                                if not seg:
                                    continue
                                sx, sy = c.c_float(), c.c_float()
                                if not c.FPDFPathSegment_GetPoint(seg, sx, sy):
                                    continue
                                px, py = _apply_pt(path_m, sx.value, sy.value)
                                vx, vy = to_svg(px, py)
                                stype = c.FPDFPathSegment_GetType(seg)
                                if stype == c.FPDF_SEGMENT_MOVETO:
                                    bez_pts.clear()
                                    cmds.append(f"M{_fmt(vx)} {_fmt(vy)}")
                                elif stype == c.FPDF_SEGMENT_LINETO:
                                    bez_pts.clear()
                                    cmds.append(f"L{_fmt(vx)} {_fmt(vy)}")
                                elif stype == c.FPDF_SEGMENT_BEZIERTO:
                                    bez_pts.append((vx, vy))
                                    if len(bez_pts) == 3:
                                        (x_a, y_a), (x_b, y_b), (x_c, y_c) = bez_pts
                                        cmds.append(
                                            f"C{_fmt(x_a)} {_fmt(y_a)} {_fmt(x_b)} {_fmt(y_b)} {_fmt(x_c)} {_fmt(y_c)}"
                                        )
                                        bez_pts.clear()
                                if c.FPDFPathSegment_GetClose(seg):
                                    cmds.append("Z")
                            if not cmds:
                                return

                            attrs = [f'd="{" ".join(cmds)}"']
                            if fill_mode != 0:
                                fr, fg, fb, fa = c.c_uint(), c.c_uint(), c.c_uint(), c.c_uint()
                                c.FPDFPageObj_GetFillColor(obj, fr, fg, fb, fa)
                                fcol, fop = _rgba_to_svg(fr.value, fg.value, fb.value, fa.value)
                                attrs.append(f'fill="{fcol}"')
                                if fop < 1.0:
                                    attrs.append(f'fill-opacity="{fop}"')
                                if fill_mode == 1:
                                    attrs.append('fill-rule="evenodd"')
                            else:
                                attrs.append('fill="none"')

                            if do_stroke:
                                sr, sg, sb, sa = c.c_uint(), c.c_uint(), c.c_uint(), c.c_uint()
                                c.FPDFPageObj_GetStrokeColor(obj, sr, sg, sb, sa)
                                scol, sop = _rgba_to_svg(sr.value, sg.value, sb.value, sa.value)
                                sw = c.c_float()
                                c.FPDFPageObj_GetStrokeWidth(obj, sw)
                                scale_f = math.hypot(path_m[0], path_m[1]) or 1.0
                                eff_sw = max(0.25, float(sw.value or 1.0) * scale_f)
                                attrs.append(f'stroke="{scol}"')
                                attrs.append(f'stroke-width="{_fmt(eff_sw)}"')
                                attrs.append('stroke-linecap="round" stroke-linejoin="round"')
                                if sop < 1.0:
                                    attrs.append(f'stroke-opacity="{sop}"')
                            else:
                                attrs.append('stroke="none"')

                            elements.append(f"<path {' '.join(attrs)}/>")
                            path_count += 1
                            return

                        if obj_type == c.FPDF_PAGEOBJ_IMAGE:
                            bmp = c.FPDFImageObj_GetRenderedBitmap(doc.raw, pdf_page.raw, obj)
                            if not bmp:
                                bmp = c.FPDFImageObj_GetBitmap(obj)
                            if not bmp:
                                return
                            try:
                                bw = int(c.FPDFBitmap_GetWidth(bmp))
                                bh = int(c.FPDFBitmap_GetHeight(bmp))
                                stride = int(c.FPDFBitmap_GetStride(bmp))
                                fmt = int(c.FPDFBitmap_GetFormat(bmp))
                                buf_ptr = c.FPDFBitmap_GetBuffer(bmp)
                                if bw <= 0 or bh <= 0 or not buf_ptr:
                                    return
                                raw_bytes = ctypes.string_at(buf_ptr, stride * bh)
                                if fmt == c.FPDFBitmap_BGRx or fmt == c.FPDFBitmap_BGRA:
                                    # BGRA -> RGB/RGBA swap
                                    rgb = bytearray(bw * bh * 3)
                                    for row in range(bh):
                                        base_in = row * stride
                                        base_out = row * bw * 3
                                        row_slice = raw_bytes[base_in : base_in + bw * 4]
                                        rgb[base_out + 0 : base_out + bw * 3 : 3] = row_slice[2::4]
                                        rgb[base_out + 1 : base_out + bw * 3 : 3] = row_slice[1::4]
                                        rgb[base_out + 2 : base_out + bw * 3 : 3] = row_slice[0::4]
                                    png = encode_png(bytes(rgb), bw, bh, channels=3)
                                elif fmt == c.FPDFBitmap_BGR:
                                    rgb = bytearray(bw * bh * 3)
                                    for row in range(bh):
                                        base_in = row * stride
                                        base_out = row * bw * 3
                                        row_slice = raw_bytes[base_in : base_in + bw * 3]
                                        rgb[base_out + 0 : base_out + bw * 3 : 3] = row_slice[2::3]
                                        rgb[base_out + 1 : base_out + bw * 3 : 3] = row_slice[1::3]
                                        rgb[base_out + 2 : base_out + bw * 3 : 3] = row_slice[0::3]
                                    png = encode_png(bytes(rgb), bw, bh, channels=3)
                                elif fmt == c.FPDFBitmap_Gray:
                                    packed, ch = pack_bitmap_region_rgb(
                                        raw_bytes,
                                        stride=stride,
                                        channels=1,
                                        px0=0,
                                        py0=0,
                                        px1=bw,
                                        py1=bh,
                                    )
                                    png = encode_png(packed, bw, bh, channels=ch)
                                else:
                                    return
                            finally:
                                c.FPDFBitmap_Destroy(bmp)
                            ix, iy = to_svg(ox0, oy1)
                            iw, ih = max(0.5, ox1 - ox0), max(0.5, oy1 - oy0)
                            b64 = base64.b64encode(png).decode("ascii")
                            elements.append(
                                f'<image x="{_fmt(ix)}" y="{_fmt(iy)}" width="{_fmt(iw)}" height="{_fmt(ih)}" '
                                f'preserveAspectRatio="none" href="data:image/png;base64,{b64}"/>'
                            )
                            img_count += 1
                            return

                        if obj_type == c.FPDF_PAGEOBJ_TEXT:
                            n = c.FPDFTextObj_GetText(obj, tp.raw, None, 0)
                            if n <= 2:
                                return
                            buf = (c.FPDF_WCHAR * (n // 2 + 1))()
                            c.FPDFTextObj_GetText(obj, tp.raw, buf, n)
                            txt = ctypes.string_at(buf, max(0, n - 2)).decode(
                                "utf-16-le", errors="ignore"
                            )
                            if not txt.strip():
                                return
                            sz = c.c_float()
                            c.FPDFTextObj_GetFontSize(obj, sz)
                            tm = _mul_mat(parent_m, get_mat(obj))
                            scale_y = math.hypot(tm[2], tm[3]) or 1.0
                            font_size = max(3.5, float(sz.value or 8.0) * scale_y)
                            tr, tg, tb, ta = c.c_uint(), c.c_uint(), c.c_uint(), c.c_uint()
                            c.FPDFPageObj_GetFillColor(obj, tr, tg, tb, ta)
                            tcol, top = _rgba_to_svg(tr.value, tg.value, tb.value, ta.value)
                            tx, ty = to_svg(tm[4], tm[5])
                            angle = math.degrees(math.atan2(-tm[1], tm[0]))
                            rot_attr = (
                                f' transform="rotate({_fmt(angle)} {_fmt(tx)} {_fmt(ty)})"'
                                if abs(angle) > 1.0
                                else ""
                            )
                            op_attr = f' fill-opacity="{top}"' if top < 1.0 else ""
                            escaped = html.escape(txt.strip())
                            elements.append(
                                f'<text x="{_fmt(tx)}" y="{_fmt(ty)}" font-size="{_fmt(font_size)}" '
                                f'font-family="Helvetica, Arial, Noto Sans, sans-serif" '
                                f'fill="{tcol}"{op_attr}{rot_attr}>{escaped}</text>'
                            )
                            text_count += 1

                    total_objs = c.FPDFPage_CountObjects(pdf_page.raw)
                    for i in range(total_objs):
                        root_obj = c.FPDFPage_GetObject(pdf_page.raw, i)
                        if root_obj:
                            walk(root_obj, _IDENTITY, 0)
                finally:
                    tp.close()
            finally:
                pdf_page.close()
        finally:
            doc.close()

    # If the region has no vector paths at all (pure scanned raster), wrap a crisp HiDPI PNG inside SVG.
    if path_count == 0 and fallback_png_fn is not None:
        png = fallback_png_fn()
        b64 = base64.b64encode(png).decode("ascii")
        svg = (
            f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(crop_w)} {_fmt(crop_h)}" '
            f'width="{_fmt(crop_w)}" height="{_fmt(crop_h)}">\n'
            f'  <image x="0" y="0" width="{_fmt(crop_w)}" height="{_fmt(crop_h)}" '
            f'href="data:image/png;base64,{b64}"/>\n'
            f"</svg>\n"
        )
        return svg.encode("utf-8"), "raster-fallback"

    mode = "native-svg" if img_count == 0 else "hybrid-svg"
    body = "\n  ".join(elements)
    svg = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(crop_w)} {_fmt(crop_h)}" '
        f'width="{_fmt(crop_w)}" height="{_fmt(crop_h)}" data-xuntu-vector="{mode}">\n'
        f'  <rect x="0" y="0" width="{_fmt(crop_w)}" height="{_fmt(crop_h)}" fill="#ffffff"/>\n'
        f"  <g>\n  {body}\n  </g>\n"
        f"</svg>\n"
    )
    return svg.encode("utf-8"), mode
