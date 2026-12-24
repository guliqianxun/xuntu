"""Tests for Zotero-style paper hierarchy, cascading delete, assets-tree, and URL dedup."""

from __future__ import annotations

import json
import socket
import sqlite3
import time
from contextlib import closing

from fastapi.testclient import TestClient

from xuntu import main


def _setup_isolated_app(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    return data


def test_attach_detach_assets_tree_and_cascade_delete(tmp_path, monkeypatch):
    data = _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        # Import two HTML articles to act as parent + child attachment.
        r1 = client.post(
            "/api/web/import-content",
            json={
                "format": "html",
                "title": "Main Paper HTML",
                "origin_url": "https://arxiv.org/html/2611.41879",
                "content": (
                    "<article><h1>Main Paper</h1><p>Body text.</p>"
                    "<table><thead><tr><th>A</th><th>B</th></tr></thead>"
                    "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
                    "<p>$$E = mc^2$$</p></article>"
                ),
            },
        )
        assert r1.status_code == 201, r1.text
        p1 = r1.json()

        r2 = client.post(
            "/api/web/import-content",
            json={
                "format": "markdown",
                "title": "Reading Notes Appendix",
                "content": "# Appendix\n\nExtra details for the main paper.",
            },
        )
        assert r2.status_code == 201, r2.text
        p2 = r2.json()

        # Put child in a local collection so we verify membership inheritance on attach.
        col = client.post(
            "/api/collections",
            json={"base_version": 0, "name": "Agents", "parent_id": None},
        )
        assert col.status_code == 201, col.text
        org = col.json()
        col_id = org["collections"][0]["id"]
        put_mem = client.put(
            f"/api/papers/{p2['id']}/collections",
            json={"base_version": org["version"], "collection_ids": [col_id]},
        )
        assert put_mem.status_code == 200, put_mem.text

        # Self-attach must be rejected.
        bad = client.post(f"/api/papers/{p1['id']}/attach", json={"target_parent_id": p1["id"]})
        assert bad.status_code == 422

        # Attach p2 under p1.
        attached = client.post(
            f"/api/papers/{p2['id']}/attach", json={"target_parent_id": p1["id"]}
        )
        assert attached.status_code == 200, attached.text
        assert attached.json()["parent_paper_id"] == p1["id"]
        assert attached.json()["paper"]["parent_paper_id"] == p1["id"]

        # Parent inherited the collection membership.
        org_after = client.get("/api/organization").json()
        assert any(
            m["paper_id"] == p1["id"] and m["collection_id"] == col_id
            for m in org_after["memberships"]
        )

        # Assets tree includes primary table & math_block plus attached child.
        tree = client.get(f"/api/papers/{p1['id']}/assets-tree")
        assert tree.status_code == 200, tree.text
        body = tree.json()
        assert body["primary"]["counts"]["tables"] == 1
        assert body["primary"]["counts"]["equations"] == 1
        assert len(body["attachments"]) == 1
        assert body["attachments"][0]["paper"]["id"] == p2["id"]

        # Detach p2 back to top-level.
        detached = client.post(f"/api/papers/{p2['id']}/detach")
        assert detached.status_code == 200
        assert detached.json()["parent_paper_id"] is None

        # Re-attach and test delete with cascade=False promotes p2.
        client.post(f"/api/papers/{p2['id']}/attach", json={"target_parent_id": p1["id"]})
        del_parent = client.delete(f"/api/papers/{p1['id']}?cascade=false")
        assert del_parent.status_code == 200, del_parent.text
        assert del_parent.json()["deleted_ids"] == [p1["id"]]
        assert del_parent.json()["promoted_parent_id"] == p2["id"]
        assert not (data / p1["id"]).exists()
        assert (data / p2["id"]).exists()

        # Verify p2 is now top-level, then delete p2 cleanly.
        p2_after = client.get(f"/api/papers/{p2['id']}").json()
        assert p2_after["parent_paper_id"] is None
        del_p2 = client.delete(f"/api/papers/{p2['id']}?cascade=true")
        assert del_p2.status_code == 200
        assert not (data / p2["id"]).exists()

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            assert db.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM materials").fetchone()[0] == 0


def test_exact_url_duplicate_check_and_replace_on_import(tmp_path, monkeypatch):
    data = _setup_isolated_app(tmp_path, monkeypatch)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    version = {"n": 1}

    def _fake_fetch(url, **kwargs):
        html = (
            f"<html><head><title>Paper v{version['n']}</title></head>"
            f"<body><article><h1>Paper v{version['n']}</h1>"
            f"<p>Snapshot revision {version['n']}.</p></article></body></html>"
        ).encode("utf-8")
        return url, "text/html; charset=utf-8", html

    monkeypatch.setattr("xuntu.library.web_import_jobs.fetch_safe_url", _fake_fetch)

    with TestClient(main.app) as client:
        # First import.
        j1 = client.post(
            "/api/web/import-url",
            json={"url": "https://arxiv.org/html/2611.41879", "archive_images": False},
        ).json()
        for _ in range(80):
            cur = client.get(f"/api/web/import-jobs/{j1['job_id']}").json()
            if cur["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert cur["status"] == "completed"
        old_id = cur["paper"]["id"]

        # Exact-URL duplicate check matches even with trailing slash / fragment / uppercase host.
        dup = client.get(
            "/api/web/check-duplicate",
            params={"url": "https://ARXIV.ORG/html/2611.41879/#section1"},
        )
        assert dup.status_code == 200, dup.text
        assert len(dup.json()["duplicates"]) == 1
        assert dup.json()["duplicates"][0]["id"] == old_id

        # Re-import updated version with replace_paper_id=old_id -> replaces cleanly without duplicates.
        version["n"] = 2
        j2 = client.post(
            "/api/web/import-url",
            json={
                "url": "https://arxiv.org/html/2611.41879",
                "archive_images": False,
                "replace_paper_id": old_id,
            },
        ).json()
        for _ in range(80):
            cur2 = client.get(f"/api/web/import-jobs/{j2['job_id']}").json()
            if cur2["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert cur2["status"] == "completed", cur2
        new_id = cur2["paper"]["id"]
        assert new_id != old_id
        assert not (data / old_id).exists()
        assert (data / new_id / "web_snapshot.json").is_file()

        listed = client.get("/api/papers").json()
        assert len(listed) == 1
        assert listed[0]["id"] == new_id
        assert listed[0]["title"] == "Paper v2"
        snap = json.loads((data / new_id / "web_snapshot.json").read_text(encoding="utf-8"))
        assert snap["title"] == "Paper v2"

        # Job lifecycle: finished jobs expose finished_at and can be removed / cleared cleanly.
        assert cur2["finished_at"] is not None
        rm = client.delete(f"/api/web/import-jobs/{j1['job_id']}")
        assert rm.status_code == 200
        remaining_ids = [j["job_id"] for j in client.get("/api/web/import-jobs").json()["jobs"]]
        assert j1["job_id"] not in remaining_ids
        assert j2["job_id"] in remaining_ids

        cleared = client.delete("/api/web/import-jobs")
        assert cleared.status_code == 200
        assert cleared.json()["cleared"] >= 1
        assert client.get("/api/web/import-jobs").json()["jobs"] == []
