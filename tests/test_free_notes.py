"""Free notes from the old per-paper store end up among the reading guide's notes, once."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.knowledge import free_notes
from xuntu.reader.pdf_annotations import Entity


def _paper_with_notes(client: TestClient, path: Path) -> str:
    """An uploaded PDF with one highlight, a question about it, and a thought about nothing in it."""
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.add_blank_page(width=600, height=800)
    writer.write(path)
    ident = client.post(
        "/api/papers/upload?filename=paper.pdf",
        headers={"Content-Type": "application/pdf"},
        content=path.read_bytes(),
    ).json()["id"]
    base = f"/api/papers/{ident}"
    annotations = client.get(base + "/pdf-annotations").json()
    annotations["document"]["annotations"] = [
        {
            "id": "native",
            "type": "highlight",
            "text": "Original quote",
            "color": "#ffd400",
            "sortIndex": "00001|00000|0",
            "position": {"pageIndex": 1, "rects": [[10, 10, 50, 30]]},
        }
    ]
    annotations["document"]["entities"] = [
        Entity(annotation_id="native", label="METHOD").model_dump()
    ]
    saved = client.put(
        base + "/pdf-annotations",
        json={"revision": annotations["revision"], "document": annotations["document"]},
    ).json()
    common = {"document_id": ident, "entity_ids": [], "anchor_ids": []}
    response = client.put(
        base + "/knowledge",
        json={
            "base_version": 0,
            "actor": {"id": "local", "kind": "human"},
            "notes": [
                {**common, "id": "q", "revision_id": "q1", "kind": "question", "body": "Why?"},
                {
                    **common,
                    "id": "t",
                    "revision_id": "t1",
                    "kind": "context",
                    "body": "Oracle\nSolves every task",
                    "sample": {
                        "kind": "term",
                        "entity_type": "Concept",
                        "reason": "It bounds the score",
                    },
                },
            ],
            "native_anchor_ids": {"q": ["native"]},
            "pdf_revision": saved["revision"],
        },
    )
    assert response.status_code == 200, response.text
    return ident


def test_free_notes_are_carried_over_once_and_their_originals_archived(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    with TestClient(main.app) as client:
        ident = _paper_with_notes(client, tmp_path / "paper.pdf")
        base = f"/api/papers/{ident}"
        assert client.get(base + "/reading-guide").json()["guide"] is None

        main.carry_notes()
        envelope = client.get(base + "/reading-guide").json()
        question, term = sorted(envelope["guide"]["inbox"], key=lambda item: item["id"])
        assert (question["kind"], question["body"]) == ("question", "Why?")
        assert question["source"]["page"] == 2
        assert question["source"]["quote"] == "Original quote"
        assert (term["kind"], term["title"]) == ("term", "Oracle")
        assert term["body"] == "Oracle\nSolves every task\n理由：It bounds the score"
        assert "source" not in term
        # Upkeep is not an edit: merging two copies of a library keeps the one edited last.
        assert envelope["updated_at"] == max(question["createdAt"], term["createdAt"])

        # The originals are archived with their history, and only the carried notes are found.
        graph = client.get(base + "/knowledge").json()
        assert {note["status"] for note in graph["notes"].values()} == {"archived"}
        assert {"q1", "t1"} < set(graph["revisions"])
        with closing(main.connect()) as db:
            rows = db.execute("SELECT id FROM atomic_units WHERE review_state != 'archived'")
            assert {row["id"] for row in rows} == {"inbox:note-q", "inbox:note-t"}

        # A note deleted afterwards does not come back with the next start.
        envelope["guide"]["inbox"] = [term]
        saved = client.put(
            base + "/reading-guide",
            json={"base_version": envelope["version"], "guide": envelope["guide"]},
        )
        assert saved.status_code == 200, saved.text
        main.carry_notes()
        guide = client.get(base + "/reading-guide").json()["guide"]
        assert [item["id"] for item in guide["inbox"]] == ["note-t"]


def test_a_paper_that_cannot_take_its_notes_keeps_them(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    with TestClient(main.app) as client:
        ident = _paper_with_notes(client, tmp_path / "paper.pdf")
        monkeypatch.setattr(free_notes, "_as_guide_note", lambda *_: {"id": "broken"})
        main.carry_notes()
        assert client.get(f"/api/papers/{ident}/reading-guide").json()["guide"] is None
        graph = client.get(f"/api/papers/{ident}/knowledge").json()
        assert {note["status"] for note in graph["notes"].values()} == {"draft"}


def test_a_carried_excerpt_is_one_the_reader_can_open() -> None:
    """The browser refuses a whole guide over one rectangle without an area."""
    area, line = [10, 10, 50, 30], [10, 10, 50, 10]
    assert free_notes._drawable({"pageIndex": 0, "rects": [area, line]}, 2) is None
    assert free_notes._drawable({"pageIndex": 0, "rects": []}, 2) is None
    assert free_notes._drawable({"pageIndex": 9, "rects": [area]}, 2) is None
    kept = free_notes._drawable({"pageIndex": 0, "rects": [area], "nextPageRects": []}, 2)
    assert kept == {"pageIndex": 0, "rects": [area]}

    machine = {"source_sha256": "a" * 64, "layout_sha256": "b" * 64}
    note = {
        "id": "n",
        "revision_id": "r",
        "kind": "context",
        "body": "Read it",
        "anchor_ids": ["x"],
        "qualifiers": [{"name": "范围", "value": None, "reason": "只测了英文"}],
        "sample": {"uncertainties": "样本太小"},
    }
    state = {
        "revisions": {"r": {"created_at": "2026-12-01T00:00:00Z"}},
        "anchors": {
            "x": {
                "type": "highlight",
                "text": "Recognised words",
                "position": {"pageIndex": 1, "rects": [line]},
                "xuntu_text_source": machine,
            }
        },
    }
    carried = free_notes._as_guide_note(state, note, page_count=2)
    assert carried["body"] == "Read it\n存疑：样本太小\n范围：只测了英文"
    assert carried["source"] == {
        "page": 2,
        "quote": "Recognised words",
        "kind": "text",
        "origin": "annotation",
        "machineText": machine,
    }


def test_a_note_changed_on_an_older_installation_comes_in_beside_the_carried_one() -> None:
    kept = [{"id": "note-q", "body": "Why?"}, {"id": "note-t", "body": "Oracle"}]
    fresh = [{"id": "note-q", "body": "Why? Because."}, {"id": "note-t", "body": "Oracle"}]
    live = [{"revision_id": "q2"}, {"revision_id": "t1"}]
    added = free_notes._not_yet_kept(fresh, live, kept)
    assert added == [{"id": "note-q-q2", "body": "Why? Because."}]
    assert free_notes._not_yet_kept(fresh, live, [*added, *kept]) == []
