"""Where the reader left off: the later place wins, in the API and across migration bundles."""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.core.usage_stats import route_feature


def _on(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> TestClient:
    """A client for one installation's own data under `root`."""
    library = root / name / "library"
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA", root / name / "data")
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    return TestClient(main.app)


def _upload(client: TestClient, pages: int = 6) -> dict[str, Any]:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    out = io.BytesIO()
    writer.write(out)
    return client.post(
        "/api/papers/upload?filename=p.pdf",
        headers={"Content-Type": "application/pdf"},
        content=out.getvalue(),
    ).json()


def _put(client: TestClient, paper: dict[str, Any], page: int, at: float, **change: Any):
    body = {
        "source_sha256": paper["sha256"],
        "page_index": page,
        "fraction": 0.25,
        "zoom": 1.25,
        "updated_at": at,
        **change,
    }
    return client.put(f"/api/papers/{paper['id']}/reading-position", json=body)


def _get(client: TestClient, paper: dict[str, Any]) -> dict[str, Any] | None:
    found = client.get(
        f"/api/papers/{paper['id']}/reading-position", params={"source_sha256": paper["sha256"]}
    )
    assert found.status_code == 200, found.text
    return found.json()


def _page(client: TestClient, paper: dict[str, Any]) -> int:
    place = _get(client, paper)
    assert place is not None
    return place["page_index"]


def test_the_later_place_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _upload(client)
        assert _get(client, paper) is None
        # From a browser that kept places without a time: taken while there is nothing else.
        assert _put(client, paper, 1, 0).status_code == 204
        assert _page(client, paper) == 1
        _put(client, paper, 3, 2000.5)
        assert _get(client, paper) == {
            "source_sha256": paper["sha256"],
            "page_index": 3,
            "fraction": 0.25,
            "zoom": 1.25,
            "updated_at": 2000.5,
            "locator_kind": "pdf_page",
            "block_id": "",
        }
        _put(client, paper, 2, 1000)
        _put(client, paper, 1, 0)
        assert _page(client, paper) == 3, "an earlier or undated place never replaces it"

        # A clock that is a day ahead does not lock the place until tomorrow.
        _put(client, paper, 4, time.time() + 86400)
        time.sleep(0.02)
        _put(client, paper, 5, time.time())
        assert _page(client, paper) == 5

        client.delete(f"/api/papers/{paper['id']}")
        with main.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM reading_positions").fetchone()[0] == 0


def test_places_that_cannot_be_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _upload(client)
        assert _put(client, paper, 6, 1).status_code == 422
        assert _put(client, paper, -1, 1).status_code == 422
        assert _put(client, paper, 1, 1, fraction=1.5).status_code == 422
        assert _put(client, paper, 1, 1, source_sha256="b" * 64).status_code == 409
        assert _put(client, {**paper, "id": "missing"}, 1, 1).status_code == 404
        crossed = client.put(
            f"/api/papers/{paper['id']}/reading-position",
            headers={"Origin": "https://elsewhere.example"},
            json={},
        )
        assert crossed.status_code == 403
        assert _get(client, paper) is None


def _book(client: TestClient) -> dict[str, Any]:
    """A flowing document (Markdown here; EPUB, web pages, LaTeX and DOCX are stored the same way)."""
    made = client.post(
        "/api/web/import-content",
        json={"content": "# 书\n\n第一段。\n\n第二段。\n\n第三段。", "format": "markdown"},
    )
    assert made.status_code == 201, made.text
    return made.json()


def _put_block(client: TestClient, paper: dict[str, Any], block: str, at: float, **change: Any):
    return _put(client, paper, 0, at, **{"locator_kind": "web_block", "block_id": block, **change})


def test_a_flowing_document_keeps_its_block_and_the_later_one_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        book = _book(client)
        assert _get(client, book) is None
        assert _put_block(client, book, "b-0002", 2000, fraction=0.4).status_code == 204
        assert _get(client, book) == {
            "source_sha256": book["sha256"],
            "page_index": 0,
            "fraction": 0.4,
            "zoom": 1.25,
            "updated_at": 2000,
            "locator_kind": "web_block",
            "block_id": "b-0002",
        }
        _put_block(client, book, "b-0000", 1000)
        assert (_get(client, book) or {})["block_id"] == "b-0002", "an earlier place is not kept"
        _put_block(client, book, "b-0003", 3000)
        assert (_get(client, book) or {})["block_id"] == "b-0003"


def test_block_places_that_cannot_be_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        book = _book(client)
        pdf = _upload(client)
        for block, change in [
            ("", {}),
            ("b 1", {}),
            ("<b>", {}),
            ("b" * 121, {}),
            ("b-0001", {"page_index": 1}),
            ("b-0001", {"fraction": 1.5}),
            ("b-0001", {"zoom": 11}),
            ("b-0001", {"locator_kind": "chapter"}),
        ]:
            assert _put_block(client, book, block, 1, **change).status_code == 422, (block, change)
        assert _put(client, pdf, 1, 1, block_id="b-0001").status_code == 422, "a page has no block"
        assert _put_block(client, book, "b-0001", 1, source_sha256="b" * 64).status_code == 409
        assert _put_block(client, pdf, "b-0001", 1).status_code == 409, "a PDF has no blocks"
        assert _get(client, book) is None
        assert _get(client, pdf) is None


def test_a_page_never_replaces_a_block_in_a_flowing_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A web document has one page and its own hash, so a page 0 would pass the PDF checks."""
    with _on(tmp_path, monkeypatch, "one") as client:
        book = _book(client)
        _put_block(client, book, "b-0002", 1000)
        assert _put(client, book, 0, 2000).status_code == 409, "a page is no place in a book"
        assert (_get(client, book) or {})["block_id"] == "b-0002"


def test_a_pdf_and_its_web_version_keep_their_own_places(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    companion = hashlib.sha256(b"companion html").hexdigest()
    with _on(tmp_path, monkeypatch, "one") as client:
        pdf = _upload(client)
        with main.connect() as db:
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (pdf["id"],)).fetchone()
            payload = json.loads(row[0])
            payload["companion_html"] = {"status": "ready", "sha256": companion}
            db.execute(
                "UPDATE papers SET payload = ? WHERE id = ?", (json.dumps(payload), pdf["id"])
            )
        html = {**pdf, "sha256": companion}
        assert _put(client, pdf, 3, 1000).status_code == 204
        assert _put_block(client, html, "b-0007", 2000, fraction=0.5).status_code == 204
        assert _put(client, html, 1, 3000).status_code == 409, "the web version has no pages"
        assert _page(client, pdf) == 3
        assert (_get(client, html) or {})["block_id"] == "b-0007"
        assert (_get(client, pdf) or {})["block_id"] == ""


def test_scrolling_is_not_counted_as_using_a_feature() -> None:
    assert route_feature("PUT", "/api/papers/{ident}/reading-position") is None
    assert route_feature("PUT", "/api/papers/{ident}/pdf-annotations") is not None


def _export(client: TestClient) -> bytes:
    return client.get("/api/migration/export", params={"scope": "full"}).content


def _import(client: TestClient, bundle: bytes) -> None:
    done = client.post(
        "/api/migration/import", headers={"Content-Type": "application/zip"}, content=bundle
    )
    assert done.status_code == 200, done.text


def _with_places(bundle: bytes, places: list[Any] | None) -> bytes:
    """The bundle with these places, or (None) as a version that did not know them wrote it."""
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    tables = json.loads(files["db/tables.json"])
    del tables["reading_positions"]
    if places is not None:
        tables["reading_positions"] = places
    files["db/tables.json"] = json.dumps(tables).encode()
    manifest = json.loads(files["manifest.json"])
    for item in manifest["files"]:
        if item["path"] == "db/tables.json":
            item["sha256"] = hashlib.sha256(files["db/tables.json"]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return out.getvalue()


def test_places_travel_in_a_bundle_and_the_later_one_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "home") as home:
        paper = _upload(home)
        _put(home, paper, 3, 2000)
        first = _export(home)
        place = _get(home, paper)
    with _on(tmp_path, monkeypatch, "laptop") as laptop:
        _import(laptop, first)
        assert _get(laptop, paper) == place
        _put(laptop, paper, 5, 3000)
        _import(laptop, first)
        assert _page(laptop, paper) == 5, "an older place in a bundle does not replace ours"
        back = _export(laptop)
    with _on(tmp_path, monkeypatch, "home") as home:
        _import(home, back)
        assert _page(home, paper) == 5


def test_block_places_travel_in_a_bundle_and_the_later_one_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "home") as home:
        book = _book(home)
        _put_block(home, book, "b-0002", 2000, fraction=0.3)
        first = _export(home)
        place = _get(home, book)
    with _on(tmp_path, monkeypatch, "laptop") as laptop:
        _import(laptop, first)
        assert _get(laptop, book) == place
        _put_block(laptop, book, "b-0003", 3000)
        _import(laptop, first)
        assert (_get(laptop, book) or {})["block_id"] == "b-0003"
        back = _export(laptop)
    with _on(tmp_path, monkeypatch, "home") as home:
        _import(home, back)
        assert (_get(home, book) or {})["block_id"] == "b-0003"
        broken = [{**(place or {}), "paper_id": book["id"], "block_id": "<x>", "updated_at": 4000}]
        _import(home, _with_places(back, broken))
        assert (_get(home, book) or {})["block_id"] == "b-0003", "a broken block is skipped"
        # Rows of the wrong kind for what their hash is in this library are skipped too.
        pdf = _upload(home)
        _put(home, pdf, 2, 1000)
        page_in_book = {**(place or {}), "paper_id": book["id"], "updated_at": 5000}
        page_in_book.update(locator_kind="pdf_page", block_id="")
        block_in_pdf = {**(place or {}), "paper_id": pdf["id"], "updated_at": 5000}
        block_in_pdf.update(source_sha256=pdf["sha256"])
        _import(home, _with_places(_export(home), [page_in_book, block_in_pdf]))
        assert (_get(home, book) or {})["block_id"] == "b-0003"
        assert (_get(home, pdf) or {})["page_index"] == 2


def test_bundles_without_places_or_with_broken_ones_still_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "home") as home:
        paper = _upload(home)
        _put(home, paper, 3, 2000)
        bundle = _export(home)
        place = {**(_get(home, paper) or {}), "paper_id": paper["id"]}
    with _on(tmp_path, monkeypatch, "old") as old:
        _import(old, _with_places(bundle, None))
        assert old.get(f"/api/papers/{paper['id']}").status_code == 200
        assert _get(old, paper) is None
        _put(old, paper, 2, 1000)
        _import(old, _with_places(bundle, None))
        assert _page(old, paper) == 2
        broken = [{**place, "page_index": -4}, {**place, "fraction": "x"}, "x", {"paper_id": "x"}]
        _import(old, _with_places(bundle, broken))
        assert _page(old, paper) == 2
        # A column added by a later version is left out, not a reason to lose the place.
        _import(old, _with_places(bundle, [{**place, "later_column": 1}]))
        assert _page(old, paper) == 3
        # Written before places could be blocks: no kind and no block, so a PDF page.
        before_blocks = {k: v for k, v in place.items() if k not in ("locator_kind", "block_id")}
        _import(old, _with_places(bundle, [{**before_blocks, "page_index": 4, "updated_at": 2500}]))
        assert _get(old, paper) == {
            **{k: v for k, v in place.items() if k != "paper_id"},
            "page_index": 4,
            "updated_at": 2500,
        }
