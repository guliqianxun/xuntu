"""#103: what replacing a web article deletes of the reader's, told before it is replaced."""

from __future__ import annotations

import json
import socket
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.knowledge.graph_synthesis import blank_guide

URL = "https://blog.example.org/post"
NOTHING = {
    "highlights": 0,
    "comments": 0,
    "ink": 0,
    "problems": 0,
    "verdict": 0,
    "conversations": 0,
    "figure_edits": 0,
    "guide": 0,
}


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """A web page whose words follow `site["revision"]`."""
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    revision = {"revision": 1}

    def fetch(url: str, **_kwargs: Any) -> tuple[str, str, bytes]:
        page = (
            "<article><h1>Synthetic page</h1><p>The same words in every revision.</p>"
            f"<p>Revision {revision['revision']}.</p></article>"
        )
        return url, "text/html; charset=utf-8", page.encode()

    monkeypatch.setattr("xuntu.library.web_import_jobs.fetch_safe_url", fetch)
    return revision


def _import(client: TestClient, **body: Any) -> str:
    job = client.post("/api/web/import-url", json={"url": URL, "archive_images": False, **body})
    assert job.status_code == 202, job.text
    deadline = time.time() + 10
    while time.time() < deadline:
        done = client.get(f"/api/web/import-jobs/{job.json()['job_id']}").json()
        if done["status"] in {"completed", "failed"}:
            assert done["status"] == "completed", done
            return done["paper"]["id"]
        time.sleep(0.02)
    raise AssertionError("the import did not finish")


def _duplicate(client: TestClient) -> dict[str, Any]:
    found = client.get("/api/web/check-duplicate", params={"url": URL})
    assert found.status_code == 200, found.text
    return found.json()["duplicates"][0]


def _mark_up(client: TestClient, ident: str) -> None:
    """Three highlights, two with a comment and one with blanks for one; a critique, a verdict, a
    conversation, a formula, a figure mark and two macros; two strokes of the pen; a guide."""
    block = client.get(f"/api/papers/{ident}/web-snapshot").json()["blocks"][1]
    saved = client.put(
        f"/api/papers/{ident}/web-highlights",
        json={
            "base_version": 0,
            "highlights": [
                {
                    "id": f"h{i}",
                    "blockId": block["block_id"],
                    "start": i,
                    "end": i + 3,
                    "quote": block["text"][i : i + 3],
                    "comment": comment,
                }
                for i, comment in enumerate(["one", "two", "  \n"])
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    for method, path, body in (
        ("POST", "problems", {"highlight_id": "h0", "severity": "wrong"}),
        ("PUT", "verdict", {"verdict": "good"}),
    ):
        answer = client.request(method, f"/api/papers/{ident}/{path}", json=body)
        assert answer.status_code < 300, answer.text
    macro = {"paper_id": ident, "name": "\\vv", "definition": "\\mathbf{v}"}
    assert client.put("/api/latex-macros", json=macro).status_code == 200
    guide = blank_guide(client.get(f"/api/papers/{ident}").json()["sha256"]) | {"recall": "mine"}
    put = client.put(f"/api/papers/{ident}/reading-guide", json={"base_version": 0, "guide": guide})
    assert put.status_code == 200, put.text
    client.get(f"/api/papers/{ident}/image-annotations")  # its tables are made on first use
    drawn = client.put(
        f"/api/papers/{ident}/ink-strokes",
        json={"strokes": [{"id": s, "page": 1, "points": [[0.1, 0.1]]} for s in ("s1", "s2")]},
    )
    assert drawn.status_code == 200, drawn.text
    with closing(main.connect()) as db, db:
        db.execute(
            "INSERT INTO paper_conversations (id, paper_id, message_id, question, answer,"
            " asked_at, created_at) VALUES ('c1', ?, 'm1', 'q', 'a', 1, 1)",
            (ident,),
        )
        db.execute("INSERT INTO formula_overrides VALUES (?, 'eq1', 'x', 'manual', 1)", (ident,))
        db.execute("INSERT INTO image_annotations VALUES (?, 'fig1', '{}', 1)", (ident,))
        # Put forward by 寻之 and confirmed by the reader; importing the page does not find it again.
        db.execute("INSERT INTO latex_macros VALUES (?, ?, 'x', 'guess', '', 1)", (ident, "\\auto"))


def _left(ident: str) -> dict[str, int]:
    """Rows of the paper in the tables behind each count, read without the code under test."""
    queries = {
        "highlights": "highlights h JOIN material_snapshots s ON s.id = h.snapshot_id"
        " WHERE s.material_id = ?",
        "problems": "paper_problems WHERE paper_id = ?",
        "verdict": "paper_verdicts WHERE paper_id = ?",
        "conversations": "paper_conversations WHERE paper_id = ?",
        "formulas": "formula_overrides WHERE paper_id = ?",
        "figure_marks": "image_annotations WHERE paper_id = ?",
        "macros": "latex_macros WHERE paper_id = ?",
        "ink": "pdf_ink_strokes WHERE paper_id = ?",
        "guide": "material_overviews WHERE material_id = ?",
    }
    with closing(sqlite3.connect(main.DATA / "xuntu.sqlite3")) as db:
        return {
            name: db.execute(f"SELECT COUNT(*) FROM {rest}", (ident,)).fetchone()[0]
            for name, rest in queries.items()
        }


ALL_THERE = {
    "highlights": 3,
    "problems": 1,
    "verdict": 1,
    "conversations": 1,
    "formulas": 1,
    "figure_marks": 1,
    "macros": 2,
    "ink": 1,
    "guide": 1,
}


def test_the_counts_are_what_replacing_then_deletes(site: dict[str, int]) -> None:
    with TestClient(main.app) as client:
        old = _import(client)
        assert _duplicate(client)["overwrite_loss"] == NOTHING
        _mark_up(client, old)
        assert _duplicate(client)["overwrite_loss"] == {
            "highlights": 3,
            "comments": 2,
            "ink": 2,
            "problems": 1,
            "verdict": 1,
            "conversations": 1,
            "figure_edits": 4,
            "guide": 1,
        }
        assert _left(old) == ALL_THERE

        site["revision"] = 2
        new = _import(client, replace_paper_id=old)
        assert new != old
        assert _left(old) == dict.fromkeys(ALL_THERE, 0)
        assert [paper["id"] for paper in client.get("/api/papers").json()] == [new]


def test_keeping_both_loses_nothing(site: dict[str, int]) -> None:
    with TestClient(main.app) as client:
        old = _import(client)
        _mark_up(client, old)
        site["revision"] = 2
        new = _import(client)
        assert {paper["id"] for paper in client.get("/api/papers").json()} == {old, new}
        assert old != new
        assert _left(old) == ALL_THERE


@pytest.mark.parametrize("replace", [True, False])
def test_a_page_that_did_not_change_stays_the_one_article(
    site: dict[str, int], replace: bool
) -> None:
    with TestClient(main.app) as client:
        old = _import(client)
        _mark_up(client, old)
        assert _import(client, **({"replace_paper_id": old} if replace else {})) == old
        assert len(client.get("/api/papers").json()) == 1
        assert _left(old) == ALL_THERE


def test_a_pdf_is_not_replaced_so_nothing_is_counted(site: dict[str, int]) -> None:
    """An arXiv address also finds the paper's PDF: replacing leaves a PDF alone."""
    with TestClient(main.app) as client:
        ident = "a" * 24
        paper = {
            "id": ident,
            "title": "Synthetic",
            "media_kind": "pdf",
            "sha256": "0" * 64,
            "arxiv_id": "2601.10000v1",
        }
        with closing(main.connect()) as db, db:
            db.execute("INSERT INTO papers VALUES (?, ?)", (ident, json.dumps(paper)))
            db.execute("INSERT INTO paper_verdicts VALUES (?, 'good', '', 1)", (ident,))
        found = client.get(
            "/api/web/check-duplicate", params={"url": "https://arxiv.org/abs/2601.10000v1"}
        ).json()["duplicates"]
        assert [item["id"] for item in found] == [ident]
        assert found[0]["overwrite_loss"] == NOTHING
