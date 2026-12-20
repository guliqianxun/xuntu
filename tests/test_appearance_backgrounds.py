"""Bounded local wallpaper table: CRUD, dedup, limits, upload safety, and export boundaries."""

from __future__ import annotations

import base64
import io
import re
import struct
import zipfile
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.core import appearance_backgrounds

# 8x6 images encoded once with Pillow; the backend itself only uses the standard library.
JPEG_8X6 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsj"
    "HBYWICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgo"
    "KCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCAAGAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAA"
    "AAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk"
    "M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKT"
    "lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QA"
    "HwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdh"
    "cRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hp"
    "anN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk"
    "5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDj/wC0rX/oCaf/AN93H/x2iiivV9hHu/vf+Z4ftH5fcj//2Q=="
)
WEBP_LOSSY_8X6 = base64.b64decode(
    "UklGRk4AAABXRUJQVlA4IEIAAABwAgCdASoIAAYAAUAmJZgCdLoAyv+7AAYGs2wAAP7OBsfvLn/8AAx+VJ+yLBsex8"
    "+6DfMtcH5AxtYZ12V2+wLEAAA="
)
WEBP_LOSSLESS_8X6 = base64.b64decode("UklGRiQAAABXRUJQVlA4TBcAAAAvB0ABAA9wSeQzcd9Da/7jAfMf0f/YAQA=")


def _webp_extended(canvas: tuple[int, int], frame: bytes) -> bytes:
    """A still WebP whose VP8X header claims `canvas` around the given `VP8 ` chunk body."""
    vp8x = bytes([0, 0, 0, 0]) + (canvas[0] - 1).to_bytes(3, "little")
    vp8x += (canvas[1] - 1).to_bytes(3, "little")
    body = b"WEBP" + b"VP8X" + struct.pack("<I", 10) + vp8x
    body += b"VP8 " + struct.pack("<I", len(frame)) + frame + b"\0" * (len(frame) & 1)
    return b"RIFF" + struct.pack("<I", len(body)) + body


_VP8_FRAME = WEBP_LOSSY_8X6[20:]  # body of the lossy 8x6 fixture's `VP8 ` chunk
_VP8_ZERO = _VP8_FRAME[:6] + b"\0\0\0\0" + _VP8_FRAME[10:]

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>'
URL = "/api/appearance/backgrounds"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png(
    width: int = 4,
    height: int = 3,
    seed: int = 0,
    claim: tuple[int, int] | None = None,
    fields: tuple[int, int, int, int] = (8, 2, 0, 0),
    plte: bytes | None = None,
):
    """A real, decodable RGB PNG; `seed` changes the pixels so each call can be unique.
    `claim` writes other dimensions into the header than the pixels hold; `fields` is
    (bit depth, colour type, compression, filter method), with pixel data sized to match."""
    depth, color = fields[:2]
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    row_bytes = (width * channels * depth + 7) // 8
    row = bytes([0]) + bytes((seed + i) % 256 for i in range(row_bytes))
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", *(claim or (width, height)), *fields, 0)
    chunk = _chunk
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + (chunk(b"PLTE", plte) if plte is not None else b"")
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    with TestClient(main.app) as test_client:
        yield test_client


def _folder(tmp_path: Path) -> Path:
    return tmp_path / "data" / "appearance" / "backgrounds"


def _files(tmp_path: Path) -> list[str]:
    folder = _folder(tmp_path)
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _post(client: TestClient, body: bytes, mime: str = "image/png", filename: str = "wall.png"):
    return client.post(
        URL, params={"filename": filename}, headers={"Content-Type": mime}, content=body
    )


def test_upload_list_read_and_delete_round_trip(client: TestClient, tmp_path: Path) -> None:
    empty = client.get(URL).json()
    assert empty["items"] == []
    assert empty["max_count"] == 12
    assert empty["max_bytes"] == 40 * 1024 * 1024
    assert empty["max_file_bytes"] == 5 * 1024 * 1024
    assert empty["used_bytes"] == 0

    body = _png()
    created = _post(client, body, filename="窗外 的山.png")
    assert created.status_code == 201, created.text
    item = created.json()
    assert re.fullmatch(r"[0-9a-f]{32}", item["id"])
    assert item["mime_type"] == "image/png"
    assert (item["width"], item["height"]) == (4, 3)
    assert item["size_bytes"] == len(body)
    assert item["filename"] == "窗外 的山.png"
    assert item["url"] == f"{URL}/{item['id']}"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", item["created_at"])
    assert _files(tmp_path) == [f"{item['id']}.png"]

    listed = client.get(URL).json()
    assert [row["id"] for row in listed["items"]] == [item["id"]]
    assert listed["used_bytes"] == len(body)

    served = client.get(item["url"])
    assert served.status_code == 200
    assert served.content == body
    assert served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["cache-control"] == "public, max-age=31536000, immutable"

    gone = client.delete(item["url"])
    assert gone.status_code == 204
    assert client.get(URL).json()["items"] == []
    assert _files(tmp_path) == []
    assert client.get(item["url"]).status_code == 404
    assert client.delete(item["url"]).status_code == 204, "deleting twice stays a success"


def test_jpeg_and_webp_are_accepted_with_their_real_dimensions(client: TestClient) -> None:
    for body, mime, ext in (
        (JPEG_8X6, "image/jpeg", ".jpg"),
        (WEBP_LOSSY_8X6, "image/webp", ".webp"),
        (WEBP_LOSSLESS_8X6, "image/webp", ".webp"),
    ):
        response = _post(client, body, mime=mime, filename=f"x{ext}")
        assert response.status_code == 201, (mime, response.text)
        item = response.json()
        assert (item["width"], item["height"]) == (8, 6), mime
        assert item["mime_type"] == mime
        assert client.get(item["url"]).headers["content-type"] == mime


def test_same_bytes_reuse_the_stored_wallpaper(client: TestClient, tmp_path: Path) -> None:
    first = _post(client, _png(), filename="a.png")
    again = _post(client, _png(), filename="renamed.png")
    assert first.status_code == 201
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert len(client.get(URL).json()["items"]) == 1
    assert len(_files(tmp_path)) == 1


def test_thirteenth_wallpaper_is_refused_but_a_duplicate_still_resolves(
    client: TestClient, tmp_path: Path
) -> None:
    for seed in range(12):
        assert _post(client, _png(seed=seed)).status_code == 201
    over = _post(client, _png(seed=99))
    assert over.status_code == 409
    assert "12" in over.json()["detail"]
    assert len(_files(tmp_path)) == 12
    assert _post(client, _png(seed=3)).status_code == 200, "an existing wallpaper is no new entry"


def test_file_and_total_size_limits(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    too_big = b"\x89PNG\r\n\x1a\n" + b"\0" * (5 * 1024 * 1024)
    assert _post(client, too_big).status_code == 413
    assert _files(tmp_path) == []

    first = _png(seed=1)
    monkeypatch.setattr(appearance_backgrounds, "MAX_TOTAL_BYTES", len(first) + 10)
    assert _post(client, first).status_code == 201
    full = _post(client, _png(seed=2))
    assert full.status_code == 409
    assert len(_files(tmp_path)) == 1


@pytest.mark.parametrize(
    ("body", "mime"),
    [
        pytest.param(SVG, "image/svg+xml", id="svg-is-never-a-wallpaper"),
        pytest.param(SVG, "image/png", id="svg-wearing-a-png-name-and-type"),
        pytest.param(b"<html><script>alert(1)</script></html>", "image/png", id="forged-extension"),
        pytest.param(JPEG_8X6, "image/png", id="declared-type-differs-from-the-real-byte"),
        pytest.param(_png()[:40], "image/png", id="truncated"),
        pytest.param(_png()[:-6] + b"\0\0\0\0\0\0", "image/png", id="broken-iend-crc"),
        pytest.param(_png().replace(b"IDAT", b"IDAx"), "image/png", id="missing-image-data"),
        pytest.param(JPEG_8X6[:-2], "image/jpeg", id="no-end-of-image-marker"),
        pytest.param(JPEG_8X6[:300], "image/jpeg", id="cut-inside-the-headers"),
        pytest.param(WEBP_LOSSY_8X6[:-10], "image/webp", id="riff-size-disagrees-with-the-body"),
        pytest.param(b"", "image/png", id="empty"),
        pytest.param(
            _png(claim=(20000, 20000)), "image/png", id="decompression-bomb-by-its-header"
        ),
        pytest.param(_png(claim=(4, 9)), "image/png", id="pixel-data-shorter-than-the-header-says"),
        pytest.param(b"GIF89a" + b"\0" * 20, "image/gif", id="gif"),
        pytest.param(_png(fields=(8, 2, 1, 0)), "image/png", id="png-unknown-compression"),
        pytest.param(_png(fields=(8, 2, 0, 1)), "image/png", id="png-unknown-filter-method"),
        pytest.param(_png(fields=(1, 2, 0, 0)), "image/png", id="png-rgb-at-1-bit"),
        pytest.param(_png(fields=(16, 3, 0, 0)), "image/png", id="png-palette-at-16-bit"),
        pytest.param(
            JPEG_8X6[:2] + b"\xff\x00\x00\x04\x00\x00" + JPEG_8X6[2:],
            "image/jpeg",
            id="jpeg-marker-00",
        ),
        pytest.param(
            _webp_extended((100, 100), _VP8_FRAME), "image/webp", id="webp-canvas-vs-frame"
        ),
        pytest.param(_webp_extended((8, 6), _VP8_ZERO), "image/webp", id="webp-zero-frame"),
        pytest.param(_png(fields=(8, 3, 0, 0)), "image/png", id="png-palette-without-plte"),
        pytest.param(_png(fields=(8, 3, 0, 0), plte=b""), "image/png", id="png-empty-plte"),
        pytest.param(_png(fields=(8, 3, 0, 0), plte=b"\0" * 4), "image/png", id="png-plte-not-rgb"),
    ],
)
def test_unsafe_or_broken_uploads_are_refused_without_leftovers(
    client: TestClient, tmp_path: Path, body: bytes, mime: str
) -> None:
    response = _post(client, body, mime=mime)
    assert response.status_code in (400, 415), response.text
    assert _files(tmp_path) == []
    assert client.get(URL).json()["items"] == []


def test_path_traversal_names_stay_display_only(client: TestClient, tmp_path: Path) -> None:
    response = _post(client, _png(), filename="../../" + "x" * 200 + "\x07\\evil.png")
    assert response.status_code == 201
    name = response.json()["filename"]
    assert "/" not in name and "\\" not in name and "\x07" not in name
    assert len(name) <= 80
    assert _files(tmp_path) == [f"{response.json()['id']}.png"]
    assert not (tmp_path / "evil.png").exists()
    assert not (tmp_path / "data" / "evil.png").exists()
    for blank in (".   .", " ", "..", "\x00\x07"):
        assert appearance_backgrounds.display_name(blank) == "wallpaper", repr(blank)


def test_unknown_or_malformed_ids_are_not_found(client: TestClient) -> None:
    for ident in ("0" * 32, "not-a-uuid", "..", "xuntu.sqlite3"):
        assert client.get(f"{URL}/{ident}").status_code == 404
    assert client.delete(f"{URL}/not-a-uuid").status_code == 404


def test_reupload_restores_a_file_missing_on_disk(client: TestClient, tmp_path: Path) -> None:
    item = _post(client, _png()).json()
    (_folder(tmp_path) / f"{item['id']}.png").unlink()
    again = _post(client, _png())
    assert again.status_code == 200 and again.json()["id"] == item["id"]
    assert client.get(item["url"]).content == _png()


def test_failed_restore_leaves_no_partial_file(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _post(client, _png()).json()
    (_folder(tmp_path) / f"{item['id']}.png").unlink()

    def disk_full(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(appearance_backgrounds.os, "replace", disk_full)
    with pytest.raises(OSError):
        _post(client, _png())
    assert _files(tmp_path) == []


def test_valid_palette_png_is_accepted(client: TestClient) -> None:
    response = _post(client, _png(fields=(8, 3, 0, 0), plte=bytes(range(48))))
    assert response.status_code == 201, response.text


def test_valid_extended_webp_is_accepted(client: TestClient) -> None:
    response = _post(client, _webp_extended((8, 6), _VP8_FRAME), mime="image/webp")
    assert response.status_code == 201, response.text
    assert (response.json()["width"], response.json()["height"]) == (8, 6)


def test_missing_file_on_disk_is_handled(client: TestClient, tmp_path: Path) -> None:
    item = _post(client, _png()).json()
    (_folder(tmp_path) / f"{item['id']}.png").unlink()
    assert client.get(item["url"]).status_code == 404
    assert client.delete(item["url"]).status_code == 204
    assert client.get(URL).json()["items"] == []


def test_wallpapers_stay_out_of_migration_and_feedback_exports(client: TestClient) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    pdf = io.BytesIO()
    writer.write(pdf)
    paper = client.post(
        "/api/papers/upload?filename=p.pdf",
        headers={"Content-Type": "application/pdf"},
        content=pdf.getvalue(),
    ).json()
    item = _post(client, _png(), filename="secret-wallpaper.png").json()
    sha = client.get(URL).json()["items"][0]["sha256"]

    bundle = client.get("/api/migration/export", params={"scope": "full"})
    assert bundle.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        for name in archive.namelist():
            assert "appearance" not in name and item["id"] not in name, name
            data = archive.read(name)
            for marker in (sha.encode(), item["id"].encode(), b"secret-wallpaper", _png()):
                assert marker not in data, (name, marker[:20])

    for fmt in ("json", "markdown"):
        report = client.get("/api/usage/export", params={"format": fmt}).text
        assert sha not in report and item["id"] not in report and "secret-wallpaper" not in report

    assert client.delete(f"/api/papers/{paper['id']}").status_code in (200, 204)
    assert [row["id"] for row in client.get(URL).json()["items"]] == [item["id"]]
