"""Deterministically generate crisp RGBA PNG, Windows .ico, and macOS .icns icons via stdlib."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = _clamp((x - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


def _sd_round_rect(
    px: float, py: float, cx: float, cy: float, hw: float, hh: float, r: float
) -> float:
    qx = abs(px - cx) - hw + r
    qy = abs(py - cy) - hh + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = _clamp((pax * bax + pay * bay) / denom) if denom > 0 else 0.0
    return math.hypot(pax - bax * h, pay - bay * h)


def _blend(
    dst: tuple[float, float, float, float], src_rgb: tuple[int, int, int], alpha: float
) -> tuple[float, float, float, float]:
    sa = _clamp(alpha)
    if sa <= 0.0:
        return dst
    dr, dg, db, da = dst
    sr, sg, sb = src_rgb[0] / 255.0, src_rgb[1] / 255.0, src_rgb[2] / 255.0
    out_a = sa + da * (1.0 - sa)
    if out_a <= 1e-6:
        return (0.0, 0.0, 0.0, 0.0)
    out_r = (sr * sa + dr * da * (1.0 - sa)) / out_a
    out_g = (sg * sa + dg * da * (1.0 - sa)) / out_a
    out_b = (sb * sa + db * da * (1.0 - sa)) / out_a
    return (out_r, out_g, out_b, out_a)


def _cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (
            mt * mt * mt * p0[0]
            + 3.0 * mt * mt * t * p1[0]
            + 3.0 * mt * t * t * p2[0]
            + t * t * t * p3[0]
        )
        y = (
            mt * mt * mt * p0[1]
            + 3.0 * mt * mt * t * p1[1]
            + 3.0 * mt * t * t * p2[1]
            + t * t * t * p3[1]
        )
        pts.append((x, y))
    return pts


def _sd_polygon(px: float, py: float, verts: list[tuple[float, float]]) -> float:
    d = (px - verts[0][0]) ** 2 + (py - verts[0][1]) ** 2
    s = 1.0
    n = len(verts)
    for i in range(n):
        j = (i - 1) % n
        vx, vy = verts[i]
        wx, wy = verts[j]
        ex, ey = wx - vx, wy - vy
        wxp, wyp = px - vx, py - vy
        denom = ex * ex + ey * ey
        h = _clamp((wxp * ex + wyp * ey) / denom) if denom > 0 else 0.0
        bx, by = wxp - ex * h, wyp - ey * h
        d = min(d, bx * bx + by * by)
        c1 = py >= vy
        c2 = py < wy
        c3 = ex * wyp > ey * wxp
        if (c1 and c2 and c3) or ((not c1) and (not c2) and (not c3)):
            s = -s
    return s * math.sqrt(d)


def _build_star_trail_geometry() -> tuple[
    list[tuple[float, float, float, float]],
    list[tuple[float, float]],
]:
    c1 = _cubic_bezier(
        (9.2 / 32.0, 23.2 / 32.0),
        (9.2 / 32.0, 17.5 / 32.0),
        (18.8 / 32.0, 18.8 / 32.0),
        (17.8 / 32.0, 13.8 / 32.0),
        16,
    )
    c2 = _cubic_bezier(
        (17.8 / 32.0, 13.8 / 32.0),
        (17.2 / 32.0, 10.8 / 32.0),
        (13.8 / 32.0, 10.5 / 32.0),
        (19.6 / 32.0, 8.4 / 32.0),
        14,
    )
    pts = c1 + c2[1:]
    segs = [(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(len(pts) - 1)]
    star_verts = [
        (22.2 / 32.0, 4.8 / 32.0),
        (23.35 / 32.0, 7.45 / 32.0),
        (26.0 / 32.0, 8.6 / 32.0),
        (23.35 / 32.0, 9.75 / 32.0),
        (22.2 / 32.0, 12.4 / 32.0),
        (21.05 / 32.0, 9.75 / 32.0),
        (18.4 / 32.0, 8.6 / 32.0),
        (21.05 / 32.0, 7.45 / 32.0),
    ]
    return segs, star_verts


_TRAIL_SEGS, _STAR_VERTS = _build_star_trail_geometry()


def render_icon_rgba(size: int) -> bytes:
    """Render an anti-aliased Xuntu Star-Trail ('星途') icon."""
    buf = bytearray(size * size * 4)
    aa = 1.15 / size
    origin_x, origin_y, origin_r = 9.2 / 32.0, 23.2 / 32.0, 2.0 / 32.0
    trail_half_w = (2.35 / 2.0) / 32.0

    for y in range(size):
        ny = (y + 0.5) / size
        for x in range(size):
            nx = (x + 0.5) / size
            pix: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)

            # Rounded emerald seal background (2..30 on 32 grid, rx=8)
            d_bg = _sd_round_rect(nx, ny, 0.5, 0.5, 14.0 / 32.0, 14.0 / 32.0, 8.0 / 32.0)
            bg_alpha = 1.0 - _smoothstep(-aa, aa, d_bg)
            if bg_alpha > 0.0:
                grad = _clamp(nx * 0.3 + ny * 0.7)
                r = int(25 * (1.0 - grad) + 20 * grad)
                g = int(115 * (1.0 - grad) + 98 * grad)
                b = int(94 * (1.0 - grad) + 80 * grad)
                pix = _blend(pix, (r, g, b), bg_alpha)

                # Winding S-curve trail + origin dot (merged white ink layer)
                white_alpha = 0.0
                d_origin = math.hypot(nx - origin_x, ny - origin_y) - origin_r
                if d_origin < aa:
                    white_alpha = max(white_alpha, 1.0 - _smoothstep(-aa, aa, d_origin))

                if 0.20 <= nx <= 0.70 and 0.18 <= ny <= 0.82:
                    d_trail = (
                        min(_sd_segment(nx, ny, ax, ay, bx, by) for ax, ay, bx, by in _TRAIL_SEGS)
                        - trail_half_w
                    )
                    if d_trail < aa:
                        white_alpha = max(white_alpha, 1.0 - _smoothstep(-aa, aa, d_trail))

                if white_alpha > 0.0:
                    pix = _blend(pix, (255, 255, 255), white_alpha * bg_alpha)

                # Warm-gold 4-point North Star (#ffd97d)
                if 0.52 <= nx <= 0.86 and 0.10 <= ny <= 0.44:
                    d_star = _sd_polygon(nx, ny, _STAR_VERTS)
                    if d_star < aa:
                        star_alpha = (1.0 - _smoothstep(-aa, aa, d_star)) * bg_alpha
                        pix = _blend(pix, (255, 217, 125), star_alpha)

            offset = (y * size + x) * 4
            buf[offset] = int(round(_clamp(pix[0]) * 255))
            buf[offset + 1] = int(round(_clamp(pix[1]) * 255))
            buf[offset + 2] = int(round(_clamp(pix[2]) * 255))
            buf[offset + 3] = int(round(_clamp(pix[3]) * 255))
    return bytes(buf)


def encode_png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # Filter type 0 (None)
        raw.extend(rgba[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def encode_ico(sizes: list[int], png_map: dict[int, bytes]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(sizes))
    entries = bytearray()
    payload = bytearray()
    offset = 6 + 16 * len(sizes)
    for s in sizes:
        png = png_map[s]
        dim = 0 if s >= 256 else s
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    return header + bytes(entries) + bytes(payload)


def encode_icns(png_map: dict[int, bytes]) -> bytes:
    """Encode modern PNG-backed Apple ICNS (128 / 256 / 512 px) using stdlib only."""
    chunks = bytearray()
    for size, ostype in ((128, b"ic07"), (256, b"ic08"), (512, b"ic09")):
        png = png_map[size]
        chunks.extend(ostype)
        chunks.extend(struct.pack(">I", 8 + len(png)))
        chunks.extend(png)
    return b"icns" + struct.pack(">I", 8 + len(chunks)) + bytes(chunks)


def generate_icons(icons_dir: Path) -> None:
    icons_dir.mkdir(parents=True, exist_ok=True)
    needed_sizes = [16, 32, 48, 128, 256, 512]
    png_map = {size: encode_png(size, size, render_icon_rgba(size)) for size in needed_sizes}
    for size in needed_sizes:
        (icons_dir / f"{size}x{size}.png").write_bytes(png_map[size])
    (icons_dir / "icon.png").write_bytes(png_map[512])
    (icons_dir / "icon.ico").write_bytes(encode_ico([16, 32, 48, 256], png_map))
    (icons_dir / "icon.icns").write_bytes(encode_icns(png_map))


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "build" / "icons"
    generate_icons(target)
    print(f"Generated desktop icons in {target}")
