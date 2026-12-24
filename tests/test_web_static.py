"""The bundled web app: stable URLs revalidate, Vite's hashed assets may be cached."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xuntu import main


def test_stable_urls_revalidate_and_hashed_assets_do_not(tmp_path, monkeypatch):
    # #32: theme-boot.js left index.html for the desktop CSP. Its URL never
    # changes, so a cached copy would outlive an app upgrade unless it revalidates.
    # A page names its library (#50), so it is never stored at all: stricter still.
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (tmp_path / "theme-boot.js").write_text("void 0;", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_text("void 0;", encoding="utf-8")
    app = FastAPI()
    app.mount("/", main.NoCacheStaticFiles(directory=tmp_path, html=True))
    client = TestClient(app)

    for url, policy in (
        ("/", "no-store"),
        ("/index.html", "no-store"),
        ("/theme-boot.js", "no-cache"),
    ):
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.headers["cache-control"] == policy, url
    hashed = client.get("/assets/index-abc123.js")
    assert hashed.status_code == 200
    assert "cache-control" not in hashed.headers
