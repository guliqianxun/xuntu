"""Regression coverage for mutable highlights and immutable note evidence."""

import hashlib
import json
from copy import deepcopy

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter
from test_reader_machine_text import retained  # noqa: F401

from xuntu.knowledge import note_graph
from xuntu.reader import pdf_annotations

ACTOR = {"id": "local", "kind": "human"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    path = tmp_path / "paper"
    (path / "data").mkdir(parents=True)
    pdf = tmp_path / "source.pdf"
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=600, height=800)
    writer.write(pdf)
    source = {
        "local_pdf_path": str(pdf),
        "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "pdf_page_count": 2,
        "title": "Anchor fixture",
    }
    (path / "data/samples.json").write_text(json.dumps({"source": source}), encoding="utf-8")
    monkeypatch.setattr(pdf_annotations, "LIBRARY", tmp_path)
    monkeypatch.setattr(pdf_annotations, "folder", lambda _: path)
    monkeypatch.setattr(note_graph, "folder", lambda _: path)
    initial = pdf_annotations.load("paper")
    initial["document"]["annotations"] = [
        {
            "id": "native",
            "type": "highlight",
            "text": "Original quotation",
            "color": "#ffd400",
            "sortIndex": "00000|00000|0",
            "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
        }
    ]
    initial["document"]["entities"] = [
        pdf_annotations.Entity(
            annotation_id="native", label="METHOD", status="reviewed", reviewer="local"
        ).model_dump()
    ]
    save_pdf(initial)
    return path


def save_pdf(payload):
    return pdf_annotations.save(
        "paper", pdf_annotations.Save(revision=payload["revision"], document=payload["document"])
    )


def make_note(ident, anchors=()):
    return {
        "id": ident,
        "revision_id": ident + "-1",
        "document_id": "paper",
        "kind": "observation",
        "body": ident,
        "anchor_ids": list(anchors),
    }


def save_notes(notes, links=(), native_anchor_ids=None):
    state = note_graph.load("paper")
    return note_graph.save(
        "paper",
        note_graph.Change(
            base_version=state["version"],
            actor=ACTOR,
            notes=notes,
            links=list(links),
            native_anchor_ids=native_anchor_ids or {},
        ),
    )


@pytest.mark.parametrize("field", ["text", "position", "type", "label", "decision", "notes"])
def test_changed_native_content_requires_a_new_review(project, field):
    payload = pdf_annotations.load("paper")
    original = deepcopy(payload["document"])
    annotation = payload["document"]["annotations"][0]
    entity = payload["document"]["entities"][0]
    if field == "text":
        annotation["text"] = "Different quotation"
    elif field == "position":
        annotation["position"]["pageIndex"] = 1
    elif field == "type":
        annotation["type"] = "underline"
    elif field == "label":
        entity["label"] = "TASK"
    elif field == "decision":
        entity["decision"] = "excluded"
    else:
        entity["notes"] = "Different interpretation"
    saved = save_pdf(payload)
    assert saved["document"]["entities"][0]["status"] == "draft"
    assert saved["document"]["entities"][0]["reviewer"] == ""
    assert any(
        json.loads(file.read_text(encoding="utf-8")) == original
        for file in (project / "data/revisions").glob("pdf-*.json")
    )
    saved["document"]["entities"][0].update(status="reviewed", reviewer="new-reviewer")
    assert save_pdf(saved)["document"]["entities"][0]["status"] == "reviewed"


def test_source_identity_change_requires_review_independently_of_transport_validation(project):
    previous = pdf_annotations.load("paper")["document"]
    document = pdf_annotations.Document.model_validate(deepcopy(previous))
    document.annotations[0]["xuntu_text_source"] = {
        "kind": "mineru_layout",
        "layout_sha256": "a" * 64,
    }
    # The pure review rule covers provenance changes. This incomplete source is
    # deliberately not submitted through the now-strict annotation write API.
    pdf_annotations.downgrade_changed_reviews(previous, document)
    assert document.entities[0].status == "draft"
    assert document.entities[0].reviewer == ""
    assert previous["entities"][0]["status"] == "reviewed"


def test_decoration_preserves_review_and_fixed_anchor(project):
    state = save_notes([make_note("evidence", ["native"])])
    anchor_id = state["notes"]["evidence"]["anchor_ids"][0]
    payload = pdf_annotations.load("paper")
    payload["document"]["annotations"][0].update(
        color="#aaaaaa", tags=[{"name": "reading"}], sortIndex="00001|00000|0"
    )
    assert save_pdf(payload)["document"]["entities"][0]["status"] == "reviewed"
    latest = save_notes([make_note("second")], native_anchor_ids={"second": ["native"]})
    assert latest["notes"]["second"]["anchor_ids"] == [anchor_id]
    assert latest["anchors"][anchor_id] == state["anchors"][anchor_id]


def test_changed_or_deleted_highlight_does_not_move_pinned_evidence(project):
    evidence, claim = make_note("evidence", ["native"]), make_note("claim")
    support = {
        "id": "support",
        "revision_id": "support-1",
        "source": {"record_id": "evidence", "revision_id": "evidence-1"},
        "target": {"record_id": "claim", "revision_id": "claim-1", "kind": "note"},
        "relation": "supports",
        "rationale": "Reviewed original evidence",
        "review_state": "accepted",
        "reviewed_by": ACTOR,
    }
    original = save_notes([evidence, claim], [support])
    old_id = original["notes"]["evidence"]["anchor_ids"][0]
    payload = pdf_annotations.load("paper")
    payload["document"]["annotations"][0]["text"] = "New quotation"
    payload["document"]["annotations"][0]["position"]["pageIndex"] = 1
    saved_pdf = save_pdf(payload)
    assert note_graph.load("paper") == original
    state = save_notes([make_note("new-evidence")], native_anchor_ids={"new-evidence": ["native"]})
    new_id = state["notes"]["new-evidence"]["anchor_ids"][0]
    assert new_id != old_id
    assert state["anchors"][old_id]["text"] == "Original quotation"
    assert state["anchors"][old_id]["position"]["pageIndex"] == 0
    assert state["anchors"][new_id]["position"]["pageIndex"] == 1
    assert state["anchors"][old_id]["source_sha256"] == saved_pdf["document"]["source_sha256"]
    assert state["links"]["support"]["review_state"] == "accepted"
    saved_pdf["document"].update(annotations=[], entities=[])
    save_pdf(saved_pdf)
    assert note_graph.load("paper") == state
    edited = {
        **state["notes"]["new-evidence"],
        "revision_id": "new-evidence-2",
        "body": "Reworded note",
    }
    after = save_notes([edited])
    assert after["notes"]["new-evidence"]["anchor_ids"] == [new_id]
    assert after["anchors"] == state["anchors"]


def test_legacy_anchor_stays_readable_and_new_native_attachment_is_unambiguous(project):
    native = pdf_annotations.load("paper")["document"]["annotations"][0]
    legacy = make_note("legacy", ["native"])

    def seed_legacy(state):
        state["anchors"]["native"] = native
        note_graph.append(
            state, note_graph.Note(**legacy), "note", note_graph.Actor(**ACTOR), "Legacy import"
        )

    note_graph.transaction(project, seed_legacy)
    payload = pdf_annotations.load("paper")
    payload["document"]["annotations"][0]["text"] = "Changed quotation"
    save_pdf(payload)
    edited = {**legacy, "revision_id": "legacy-2", "body": "Edited legacy note"}
    state = save_notes([edited])
    assert state["anchors"]["native"] == native
    assert state["notes"]["legacy"]["anchor_ids"] == ["native"]
    with pytest.raises(HTTPException) as error:
        save_notes([make_note("ambiguous", ["native"])])
    assert error.value.status_code == 409
    state = save_notes([make_note("current")], native_anchor_ids={"current": ["native"]})
    assert state["notes"]["current"]["anchor_ids"] != ["native"]
    # Merges intentionally carry historical evidence, even with old ID keys.
    preview = note_graph.Note(**make_note("merged", ["native"]))
    note_graph.attach_sources(project, state, [preview], preserve_legacy_anchors=True)
    assert preview.anchor_ids == ["native"]


def test_another_windows_highlight_edit_cannot_change_a_pending_attachment(project):
    payload = pdf_annotations.load("paper")
    stale_revision = payload["revision"]
    payload["document"]["annotations"][0]["text"] = "Other window edit"
    save_pdf(payload)
    with pytest.raises(HTTPException) as error:
        note_graph.save(
            "paper",
            note_graph.Change(
                base_version=0,
                actor=ACTOR,
                notes=[make_note("evidence")],
                native_anchor_ids={"evidence": ["native"]},
                pdf_revision=stale_revision,
            ),
        )
    assert error.value.status_code == 409
    assert not note_graph.load("paper")["notes"]


@pytest.mark.parametrize("corruption", ["pdf", "annotations", "parsed"])
def test_new_anchor_rejects_mismatched_source_versions(project, corruption):
    if corruption == "pdf":
        pdf = project.parent / "source.pdf"
        pdf.write_bytes(pdf.read_bytes() + b"changed")
    elif corruption == "annotations":
        file = project / "data/pdf_annotations.json"
        document = json.loads(file.read_text(encoding="utf-8"))
        document["source_sha256"] = "0" * 64
        file.write_text(json.dumps(document), encoding="utf-8")
    else:
        parsed = project / "data/parsed"
        parsed.mkdir()
        (parsed / "parse.json").write_text(
            json.dumps({"source_sha256": "0" * 64, "blocks": []}), encoding="utf-8"
        )
    with pytest.raises(HTTPException) as error:
        save_notes([make_note("evidence")], native_anchor_ids={"evidence": ["native"]})
    assert error.value.status_code == 409
    assert not note_graph.load("paper")["notes"]


def test_machine_source_versions_change_identity_without_changing_legacy_ids():
    from xuntu.reader.pdf_anchor_policy import pin_annotation

    original = {
        "id": "native",
        "type": "highlight",
        "text": "Same quote",
        "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
    }
    legacy = {
        "type": original["type"],
        "text": original["text"],
        "position": original["position"],
        "native_annotation_id": "native",
        "source_sha256": "a" * 64,
    }
    expected = (
        "pdf-anchor:"
        + hashlib.sha256(
            json.dumps(
                legacy, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
    )
    assert pin_annotation(original, "a" * 64)[0] == expected
    machine = {
        **deepcopy(original),
        "xuntu_text_source": {
            "kind": "mineru_layout",
            "layout_sha256": "b" * 64,
            "segments": [{"span_id": "line1", "start": 0, "end": 10}],
            "precision": "layout_span",
        },
    }
    first_id, frozen = pin_annotation(machine, "a" * 64)
    assert first_id != expected
    machine["xuntu_text_source"]["layout_sha256"] = "c" * 64
    assert pin_annotation(machine, "a" * 64)[0] != first_id
    assert frozen["xuntu_text_source"]["layout_sha256"] == "b" * 64
    redecorated = {**frozen, "color": "#00ff00", "comment": "My explanation"}
    assert pin_annotation(redecorated, "a" * 64)[0] == first_id


def test_machine_source_change_keeps_existing_note_evidence(retained):  # noqa: F811
    from test_machine_text_annotations import annotation, payload, save, workspace
    from test_reader_machine_text import archive, layout, retain

    retained.paper["title"] = "Verified machine source"
    saved = save(retained, payload(retained, [annotation(retained)]))
    original = note_graph.save_workspace(
        workspace(retained),
        note_graph.Change(
            base_version=0,
            actor=ACTOR,
            notes=[make_note("first")],
            native_anchor_ids={"first": ["machine"]},
        ),
    )
    old_id = original["notes"]["first"]["anchor_ids"][0]
    new_layout = layout()
    new_layout["_effort"] = "medium"  # a different real archive, with the same displayed words
    retain(retained, archive([("result/layout.json", json.dumps(new_layout).encode())]))
    saved["document"]["annotations"] = [annotation(retained)]
    save(retained, saved)
    latest = note_graph.save_workspace(
        workspace(retained),
        note_graph.Change(
            base_version=original["version"],
            actor=ACTOR,
            notes=[make_note("second")],
            native_anchor_ids={"second": ["machine"]},
        ),
    )
    assert latest["notes"]["second"]["anchor_ids"][0] != old_id
    assert latest["anchors"][old_id] == original["anchors"][old_id]
