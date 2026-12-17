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
