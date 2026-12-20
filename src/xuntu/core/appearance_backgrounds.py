"""A small, bounded wallpaper table shared by every browser that opens this installation.

Files live at `<data>/appearance/backgrounds/<id>.<ext>`: the id is random and the extension
comes from the bytes, so an uploaded name never reaches the filesystem. Wallpapers are personal
decoration, not library content: migration bundles and usage reports do not read this table.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import struct
import threading
import uuid
import zlib
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

MAX_COUNT = 12
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024
# The settings page sends at most 2560 px; this only bounds the work of checking a crafted file.
MAX_SIDE = 8192
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
ID_RE = re.compile(r"^[0-9a-f]{32}$")
URL_PREFIX = "/api/appearance/backgrounds"
CACHE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "public, max-age=31536000, immutable",
}

COLUMNS = "id, sha256, filename, mime_type, size_bytes, width, height, created_at"


class InvalidImage(ValueError):
    """The bytes are not a complete PNG, JPEG or WebP picture."""


def ensure_table(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS appearance_backgrounds (
            id TEXT PRIMARY KEY,
            sha256 TEXT UNIQUE NOT NULL,
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )


def _side(width: int, height: int) -> tuple[int, int]:
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise InvalidImage("图片尺寸无效或超过 8192 像素")
    return width, height


# Bit depths the PNG specification allows for each colour type.
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}

_ADAM7 = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


def _png_raw_length(width: int, height: int, bits_per_pixel: int, interlaced: bool) -> int:
    """Bytes of filtered scanlines the IDAT stream must inflate to."""
    passes = _ADAM7 if interlaced else ((0, 0, 1, 1),)
    total = 0
    for x0, y0, dx, dy in passes:
        cols, rows = (width - x0 + dx - 1) // dx, (height - y0 + dy - 1) // dy
        if cols > 0 and rows > 0:
            total += rows * (1 + (cols * bits_per_pixel + 7) // 8)
    return total


def _png_size(data: bytes) -> tuple[int, int]:
    """Walk every chunk (CRC checked) and inflate all pixel data to its exact expected length."""
    pos, size, ended, color, palette = 8, None, False, 0, False
    inflater, produced, expected = zlib.decompressobj(), 0, 0
    while pos + 12 <= len(data) and not ended:
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        end = pos + 12 + length
        body = data[pos + 8 : end - 4]
        if (
            end > len(data)
            or zlib.crc32(kind + body) != struct.unpack(">I", data[end - 4 : end])[0]
        ):
            raise InvalidImage("PNG 数据块损坏")
        if size is None:
            if kind != b"IHDR" or length != 13:
                raise InvalidImage("PNG 缺少文件头")
            width, height, depth, color, compression, method, interlace = struct.unpack(
                ">IIBBBBB", body
            )
            size = _side(width, height)
            if depth not in _PNG_DEPTHS.get(color, ()) or (compression, method) != (0, 0):
                raise InvalidImage("PNG 文件头无效")
            if interlace > 1:
                raise InvalidImage("PNG 文件头无效")
            expected = _png_raw_length(width, height, _PNG_CHANNELS[color] * depth, interlace == 1)
        elif kind == b"PLTE":
            if not (0 < length <= 768 and length % 3 == 0):
                raise InvalidImage("PNG 调色板无效")
            palette = True
        elif kind == b"IDAT":
            if color == 3 and not palette:
                raise InvalidImage("PNG 缺少调色板")
            chunk = body
            while chunk:
                produced += len(inflater.decompress(chunk, 1 << 16))
                if produced > expected:
                    raise InvalidImage("PNG 像素数据与尺寸不符")
                chunk = inflater.unconsumed_tail
        ended = kind == b"IEND"
        pos = end
    if size is None or not ended or not inflater.eof:
        raise InvalidImage("PNG 文件不完整")
    if produced != expected:
        raise InvalidImage("PNG 像素数据与尺寸不符")
    return size


_JPEG_FRAMES = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _jpeg_size(data: bytes) -> tuple[int, int]:
    """Walk the marker segments and entropy-coded scans up to the end-of-image marker."""
    pos, size, scanned = 2, None, False
    while pos + 2 <= len(data):
        if data[pos] != 0xFF:
            raise InvalidImage("JPEG 标记损坏")
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker == 0xD9:
            if size is None or not scanned:
                raise InvalidImage("JPEG 缺少图像数据")
            return size
        if 0xD0 <= marker <= 0xD7 or marker in (0x01, 0xD8):
            pos += 2
            continue
        if marker == 0x00:
            raise InvalidImage("JPEG 标记损坏")
        if pos + 4 > len(data):
            break
        length = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        if length < 2 or pos + 2 + length > len(data):
            break
        if marker in _JPEG_FRAMES:
            if length < 8:
                raise InvalidImage("JPEG 文件头无效")
            height, width = struct.unpack(">HH", data[pos + 5 : pos + 9])
            size = _side(width, height)
        pos += 2 + length
        if marker == 0xDA:  # scan data runs to the next marker that is not stuffing or restart
            scanned = True
            while True:
                pos = data.find(b"\xff", pos)
                if pos < 0 or pos + 1 >= len(data):
                    raise InvalidImage("JPEG 文件不完整")
                follower = data[pos + 1]
                if follower == 0 or 0xD0 <= follower <= 0xD7:
                    pos += 2
                elif follower == 0xFF:
                    pos += 1
                else:
                    break
    raise InvalidImage("JPEG 文件不完整")


def _webp_size(data: bytes) -> tuple[int, int]:
    """Check the RIFF container chunk by chunk and read the frame size of a still image.

    ponytail: no VP8 bitstream decoding in the standard library; the container, chunk sizes and
    frame header are checked. Add a real decoder if a damaged lossy body ever matters here."""
    if struct.unpack("<I", data[4:8])[0] + 8 != len(data):
        raise InvalidImage("WebP 文件长度不符")
    pos, size, has_frame = 12, None, False
    while pos < len(data):
        if pos + 8 > len(data):
            raise InvalidImage("WebP 数据块损坏")
        kind = data[pos : pos + 4]
        length = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        body = data[pos + 8 : pos + 8 + length]
        if len(body) != length:
            raise InvalidImage("WebP 数据块损坏")
        if kind == b"ANIM":
            raise InvalidImage("不支持动态 WebP")
        if kind == b"VP8 " and length >= 10 and body[3:6] == b"\x9d\x01\x2a":
            frame = (
                struct.unpack("<H", body[6:8])[0] & 0x3FFF,
                struct.unpack("<H", body[8:10])[0] & 0x3FFF,
            )
            has_frame = True
        elif kind == b"VP8L" and length >= 5 and body[0] == 0x2F:
            bits = struct.unpack("<I", body[1:5])[0]
            frame = ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            has_frame = True
        elif kind == b"VP8X" and pos == 12 and length >= 10:
            frame = (
                int.from_bytes(body[4:7], "little") + 1,
                int.from_bytes(body[7:10], "little") + 1,
            )
        elif kind in (b"VP8 ", b"VP8L", b"VP8X"):
            raise InvalidImage("WebP 帧头无效")
        else:
            frame = None
        if frame is not None:
            frame = _side(*frame)
            if size is None:
                size = frame
            elif frame != size:  # a still image's frame fills the VP8X canvas exactly
                raise InvalidImage("WebP 画布与帧尺寸不符")
        pos += 8 + length + (length & 1)
    if size is None or not has_frame:
        raise InvalidImage("WebP 缺少图像数据")
    return size


def inspect_image(data: bytes) -> tuple[str, int, int]:
    """`(mime type, width, height)` read from the bytes themselves, never from a name."""
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return ("image/png", *_png_size(data))
        if data.startswith(b"\xff\xd8\xff"):
            return ("image/jpeg", *_jpeg_size(data))
        if len(data) >= 20 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ("image/webp", *_webp_size(data))
    except (struct.error, zlib.error) as error:
        raise InvalidImage("图片文件已损坏") from error
    raise InvalidImage("只支持 PNG、JPEG 或 WebP 图片")


def display_name(raw: str) -> str:
    """A name to show: no folders, no control characters, at most 80 characters."""
    name = re.split(r"[\\/]", raw)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip(" .") or "wallpaper"
    if len(name) > 80:
        stem, dot, ext = name.rpartition(".")
        ext = f".{ext}" if dot and 0 < len(ext) <= 8 else ""
        name = (stem if ext else name)[: 80 - len(ext)] + ext
    return name


def _write_file(target: Path, data: bytes) -> None:
    """Write next to the target, then rename: never a half-written wallpaper or a stray part."""
    partial = target.with_name(f"{target.stem}.part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(data)
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _public(row: sqlite3.Row) -> dict[str, Any]:
    item = {key: row[key] for key in row.keys()}
    item["url"] = f"{URL_PREFIX}/{row['id']}"
    return item


def create_appearance_router(
    *, connect: Callable[[], sqlite3.Connection], data_root: Callable[[], Path]
) -> APIRouter:
    router = APIRouter(prefix=URL_PREFIX, tags=["appearance"])
    # One installation, a handful of uploads: a single lock keeps the limits exact.
    lock = threading.Lock()

    def folder() -> Path:
        return data_root() / "appearance" / "backgrounds"

    @router.get("")
    def list_backgrounds() -> dict[str, Any]:
        with closing(connect()) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                f"SELECT {COLUMNS} FROM appearance_backgrounds ORDER BY created_at, rowid"
            ).fetchall()
        return {
            "items": [_public(row) for row in rows],
            "max_count": MAX_COUNT,
            "max_bytes": MAX_TOTAL_BYTES,
            "max_file_bytes": MAX_FILE_BYTES,
            "used_bytes": sum(int(row["size_bytes"]) for row in rows),
        }

    def store(data: bytes, mime: str, width: int, height: int, name: str) -> tuple[int, dict]:
        sha = hashlib.sha256(data).hexdigest()
        with lock, closing(connect()) as db:
            db.row_factory = sqlite3.Row
            found = db.execute(
                f"SELECT {COLUMNS} FROM appearance_backgrounds WHERE sha256 = ?", (sha,)
            ).fetchone()
            if found is not None:
                target = folder() / f"{found['id']}{EXTENSIONS[found['mime_type']]}"
                if not target.is_file():  # the row outlived its file: same bytes, put it back
                    _write_file(target, data)
                return 200, _public(found)
            count, used = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM appearance_backgrounds"
            ).fetchone()
            if count >= MAX_COUNT:
                raise HTTPException(409, "壁纸库最多保留 12 张，请先移除旧壁纸")
            if used + len(data) > MAX_TOTAL_BYTES:
                raise HTTPException(409, "壁纸库总容量已达 40 MB，请先移除旧壁纸")
            ident = uuid.uuid4().hex
            target = folder() / f"{ident}{EXTENSIONS[mime]}"
            created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            try:
                with db:
                    db.execute(
                        f"INSERT INTO appearance_backgrounds ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?)",
                        (ident, sha, name, mime, len(data), width, height, created),
                    )
                    _write_file(target, data)
            except BaseException:
                target.unlink(missing_ok=True)  # written, but the row did not commit
                raise
            row = db.execute(
                f"SELECT {COLUMNS} FROM appearance_backgrounds WHERE id = ?", (ident,)
            ).fetchone()
            return 201, _public(row)

    @router.post("", status_code=201)
    async def upload_background(
        request: Request,
        response: Response,
        filename: str = Query("wallpaper", max_length=255),
    ) -> dict[str, Any]:
        declared = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if declared not in EXTENSIONS:
            raise HTTPException(415, "只支持 PNG、JPEG 或 WebP 壁纸")
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > MAX_FILE_BYTES:
            raise HTTPException(413, "单张壁纸不能超过 5 MB")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_FILE_BYTES:
                raise HTTPException(413, "单张壁纸不能超过 5 MB")
        try:
            # Inflating a large PNG takes tens of milliseconds: keep it off the event loop.
            mime, width, height = await run_in_threadpool(inspect_image, bytes(data))
        except InvalidImage as error:
            raise HTTPException(400, "壁纸文件无效或已损坏") from error
        if mime != declared:
            raise HTTPException(400, "文件内容与声明的图片类型不符")
        status, item = await run_in_threadpool(
            store, bytes(data), mime, width, height, display_name(filename)
        )
        response.status_code = status
        return item

    @router.get("/{asset_id}")
    def read_background(asset_id: str) -> FileResponse:
        if not ID_RE.fullmatch(asset_id):
            raise HTTPException(404, "壁纸不存在")
        with closing(connect()) as db:
            row = db.execute(
                "SELECT mime_type FROM appearance_backgrounds WHERE id = ?", (asset_id,)
            ).fetchone()
        mime = row[0] if row is not None else ""
        path = folder() / f"{asset_id}{EXTENSIONS.get(mime, '.missing')}"
        if mime not in EXTENSIONS or not path.is_file():
            raise HTTPException(404, "壁纸不存在")
        return FileResponse(path, media_type=mime, headers=CACHE_HEADERS)

    @router.delete("/{asset_id}", status_code=204)
    def delete_background(asset_id: str) -> Response:
        if not ID_RE.fullmatch(asset_id):
            raise HTTPException(404, "壁纸不存在")
        with lock, closing(connect()) as db, db:
            row = db.execute(
                "SELECT mime_type FROM appearance_backgrounds WHERE id = ?", (asset_id,)
            ).fetchone()
            db.execute("DELETE FROM appearance_backgrounds WHERE id = ?", (asset_id,))
        if row is not None:
            (folder() / f"{asset_id}{EXTENSIONS.get(row[0], '')}").unlink(missing_ok=True)
        return Response(status_code=204)

    return router
