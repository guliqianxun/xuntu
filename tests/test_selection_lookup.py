"""查 · 本地: occurrences in this document, in the library and in the reader's own notes."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xuntu import main


def _import_web(client: TestClient, title: str, body: str) -> str:
    resp = client.post(
        "/api/web/import-content",
        json={
            "format": "html",
            "title": title,
            "origin_url": f"https://example.org/{title.replace(' ', '-').lower()}",
            "content": f"<article><h1>{title}</h1>{body}</article>",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_lookup_finds_the_term_here_in_the_library_and_in_kept_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = tmp_path / "data"
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    with TestClient(main.app) as client:
        here_id = _import_web(
            client,
            "Search Engine Bench",
            "<p>The benchmark is built upon the Harbor framework.</p>"
            "<p>Each task is packaged for evaluation.</p>"
            "<p>Tasks run in containers orchestrated by   Harbor\nframework tooling.</p>",
        )
        other_id = _import_web(
            client, "Terminal Tasks", "<p>We release tasks in the Harbor framework format.</p>"
        )
        unrelated_id = _import_web(client, "Cooking Notes", "<p>Boil the water first.</p>")

        # A note the reader kept earlier, on the other document.
        blocks = client.get(f"/api/papers/{other_id}/web-snapshot").json()["blocks"]
        block = next(b for b in blocks if "Harbor" in str(b.get("text") or ""))
        start = block["text"].index("Harbor framework")
        saved = client.put(
            f"/api/papers/{other_id}/web-highlights",
            json={
                "base_version": 0,
                "highlights": [
                    {
                        "id": "hl-harbor",
                        "blockId": block["block_id"],
                        "start": start,
                        "end": start + len("Harbor framework"),
                        "quote": "Harbor framework",
                        "color": "#a28ae5",
                        "comment": "Harbor：Terminal-Bench 团队做的评测框架",
                    }
                ],
            },
        )
        assert saved.status_code == 200, saved.text

        resp = client.post(
            f"/api/papers/{here_id}/lookup-selection", json={"term": "harbor  Framework"}
        )
        assert resp.status_code == 200, resp.text
        found = resp.json()

        # Case and whitespace do not matter; the count is every passage of this document.
        assert found["here_indexed"] is True
        assert found["here_count"] == 2
        assert all("Harbor" in hit["snippet"] and hit["block_id"] for hit in found["here"])
        # Other documents that mention it, never this one and never one that does not.
        assert [item["paper_id"] for item in found["library"]] == [other_id]
        assert unrelated_id not in str(found["library"])
        assert found["library"][0]["title"] == "Terminal Tasks"
        # The earlier note comes back with where it was written.
        assert [(k["paper_id"], k["highlight_id"], k["here"]) for k in found["kept"]] == [
            (other_id, "hl-harbor", False)
        ]
        assert found["kept"][0]["comment"].startswith("Harbor：")
        assert found["kept"][0]["block_id"] == block["block_id"]

        # A term that occurs nowhere: empty, not an error.
        nowhere = client.post(
            f"/api/papers/{here_id}/lookup-selection", json={"term": "zeolite"}
        ).json()
        assert (nowhere["here_count"], nowhere["library"], nowhere["kept"]) == (0, [], [])

        assert (
            client.post("/api/papers/missing/lookup-selection", json={"term": "x"}).status_code
            == 404
        )
