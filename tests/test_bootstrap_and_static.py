"""#50: the library home's first state in one read, which library a page came from, and static
files compressed only for other machines."""

from __future__ import annotations

import gzip
import re
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path

import pytest
import starlette.middleware.gzip
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.library.paper_store import PaperStore

SERVED = re.compile(r'<head><meta name="xuntu-instance" content="([0-9a-f]*)">')


def _served(page) -> str:
    """The library a page names, from the meta tag the server puts first in its head."""
    match = SERVED.search(page.text)
    assert match, page.text[:200]
    return match.group(1)


def _library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "data") -> TestClient:
    (tmp_path / "library").mkdir(exist_ok=True)
    monkeypatch.setattr(main, "DATA", tmp_path / name)
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    main.init_db()
    return TestClient(main.app)


def _seed(tmp_path: Path, client: TestClient) -> dict:
    """A paper, a collection, a global and a paper's own macro, and a subscription."""
    pdf = tmp_path / "p.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(pdf)
    paper = PaperStore(main.DATA, main.connect).import_snapshot(
        pdf, {"title": "Radar Nowcasting", "filename": "p.pdf", "tags": ["Radar"]}
    )
    version = client.get("/api/organization").json()["version"]
    created = client.post("/api/collections", json={"base_version": version, "name": "气象"})
    assert created.status_code == 201, created.text
    for paper_id, name, definition in (
        ("", r"\R", r"\mathbb{R}"),
        (paper["id"], r"\E", r"\mathbb{E}"),
    ):
        saved = client.put(
            "/api/latex-macros", json={"paper_id": paper_id, "name": name, "definition": definition}
        )
        assert saved.status_code == 200, saved.text
    with closing(main.connect()) as db, db:
        db.execute(
            "INSERT INTO rss_feeds (id, title, feed_url, created_at, updated_at) "
            "VALUES ('f1', 'Radar feed', 'https://feeds.example.org/radar', 1, 1)"
        )
    return paper


def test_s1_bootstrap_is_the_first_screen_endpoints_in_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _library(tmp_path, monkeypatch)
    paper = _seed(tmp_path, client)

    real = main.connect
    opened: list[int] = []
    monkeypatch.setattr(main, "connect", lambda: opened.append(1) or real())
    response = client.get("/api/bootstrap")
    monkeypatch.setattr(main, "connect", real)
    assert response.status_code == 200, response.text
    assert len(opened) == 1, "the whole first screen is read on one SQLite connection"

    body = response.json()
    assert set(body) == {
        "instance_id",
        "papers",
        "organization",
        "custom_fields",
        "rss_summary",
        "latex_macros",
    }
    assert body["papers"] == client.get("/api/papers").json()
    assert body["organization"] == client.get("/api/organization").json()
    assert body["custom_fields"] == client.get("/api/custom-fields/schema").json()
    assert body["rss_summary"] == client.get("/api/rss/feeds").json()
    assert body["latex_macros"] == client.get("/api/latex-macros/effective").json()["macros"]
    # Not vacuous: each part holds what was seeded.
    assert [item["id"] for item in body["papers"]] == [paper["id"]]
    assert "气象" in [item["name"] for item in body["organization"]["collections"]]
    assert [feed["title"] for feed in body["rss_summary"]["feeds"]] == ["Radar feed"]
    assert body["latex_macros"] == {r"\R": r"\mathbb{R}"}, "a paper's own macros come with it"


def _dist(tmp_path: Path) -> tuple[Path, bytes]:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><html><head><title>xuntu</title></head><body></body></html>",
        encoding="utf-8",
    )
    script = ("export const vendor = '" + "katex " * 4000 + "';\n").encode()
    (dist / "assets" / "vendor.js").write_bytes(script)
    return dist, script


def test_s2_each_page_names_the_library_it_came_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _library(tmp_path, monkeypatch, "a")
    dist, _ = _dist(tmp_path)
    web = TestClient(main.static_web(dist))

    first = web.get("/")
    library_a = api.get("/api/bootstrap").json()["instance_id"]
    assert library_a and _served(first) == library_a
    assert "<title>xuntu</title>" in first.text, "the rest of the page is as built"
    # In the page, not a cookie: a cookie is shared by every port on the host.
    assert "set-cookie" not in first.headers
    # Never kept or revalidated into an older copy that names another library.
    assert first.headers["cache-control"] == "no-store"
    again = web.get(
        "/", headers={"If-None-Match": "*", "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}
    )
    assert again.status_code == 200 and _served(again) == library_a
    # The same data directory after a restart is the same library.
    main.init_db()
    assert _served(web.get("/")) == library_a
    # Another data directory is another library.
    api = _library(tmp_path, monkeypatch, "b")
    library_b = api.get("/api/bootstrap").json()["instance_id"]
    assert library_b != library_a
    assert _served(web.get("/")) == library_b
    # Scripts and styles are untouched, so they stay cacheable.
    script = web.get("/assets/vendor.js")
    assert "set-cookie" not in script.headers and "etag" in script.headers


def test_a_page_still_opens_when_the_library_cannot_name_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _library(tmp_path, monkeypatch)
    dist, _ = _dist(tmp_path)
    web = TestClient(main.static_web(dist))
    with closing(main.connect()) as db, db:
        db.execute("DELETE FROM library_instance")
    page = web.get("/")
    assert page.status_code == 200 and _served(page) == "", "no id: no kept list is shown"
    assert api.get("/api/bootstrap").json()["instance_id"] == ""

    def unreadable() -> sqlite3.Connection:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(main, "connect", unreadable)
    page = web.get("/")
    assert page.status_code == 200 and _served(page) == ""


def test_bootstrap_only_reads_so_a_writer_never_holds_up_the_first_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _library(tmp_path, monkeypatch)
    _seed(tmp_path, client)
    real = main.connect

    def impatient() -> sqlite3.Connection:
        db = real()
        db.execute("PRAGMA busy_timeout = 200")  # a write would wait for the lock, then fail
        return db

    monkeypatch.setattr(main, "connect", impatient)
    writer = sqlite3.connect(main.DATA / "xuntu.sqlite3")
    writer.execute("BEGIN IMMEDIATE")  # an import or a feed refresh in the middle of a write
    try:
        response = client.get("/api/bootstrap")
    finally:
        writer.rollback()
        writer.close()
    assert response.status_code == 200
    assert [feed["title"] for feed in response.json()["rss_summary"]["feeds"]] == ["Radar feed"]


def _compressions(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    made: list[int] = []
    real = zlib.compressobj

    def spy(*args, **kwargs):
        made.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(starlette.middleware.gzip.zlib, "compressobj", spy)
    return made


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_s3_loopback_gets_static_files_uncompressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    _library(tmp_path, monkeypatch)
    dist, script = _dist(tmp_path)
    made = _compressions(monkeypatch)
    web = TestClient(main.static_web(dist), client=(host, 50000))
    response = web.get("/assets/vendor.js", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert response.content == script
    assert made == [], "no gzip work for a loopback client"


@pytest.mark.parametrize("host", ["192.168.1.20", "10.0.0.7", "testclient"])
def test_s3_other_machines_still_get_gzip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    _library(tmp_path, monkeypatch)
    dist, script = _dist(tmp_path)
    made = _compressions(monkeypatch)
    web = TestClient(main.static_web(dist), client=(host, 50000))
    with web.stream("GET", "/assets/vendor.js", headers={"Accept-Encoding": "gzip"}) as response:
        raw = b"".join(response.iter_raw())
        assert response.headers["content-encoding"] == "gzip"
    assert len(raw) < len(script)
    assert gzip.decompress(raw) == script, "the bytes unpack to the file as built"
    assert made, "compressed by the middleware"
