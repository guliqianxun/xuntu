"""Save verified machine excerpts without trusting client-provided receipts."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import HTTPException
from test_reader_machine_text import retained  # noqa: F401

from xuntu.knowledge import note_graph
from xuntu.reader import machine_text_verification as verification
from xuntu.reader.pdf_annotations import Entity, Save, load_workspace, save_workspace
from xuntu.reader.reader_machine_text import load_machine_text
from xuntu.reader.reader_workspace import experiment_workspace, paper_workspace


@pytest.fixture
def library(retained):  # noqa: F811 - reuse the real PDF/ZIP pytest fixture
    retained.paper["title"] = "Machine text fixture"
    return retained


def workspace(state):
    return paper_workspace(
        "paper",
        data_root=state.data,
        get_paper=lambda _: deepcopy(state.paper),
        evidence_sources=lambda _: [],
    )


def annotation(state, ident="machine"):
    layout = load_machine_text(state.data, state.paper)
    span = layout["pages"][0]["spans"][0]
    return {
        "id": ident,
        "type": "highlight",
        "text": span["text"],
        "color": "#ffd400",
        "comment": "",
        "sortIndex": "00000|00000|0",
        "position": {"pageIndex": 0, "rects": [span["pdf_rect"]]},
        "xuntu_text_source": {
            "kind": "mineru_layout",
            **{
                key: layout[key]
                for key in ("source_sha256", "archive_sha256", "layout_member", "layout_sha256")
            },
            "precision": "layout_span",
            "offset_unit": "unicode_codepoint",
            "segments": [
                {
                    "span_id": span["id"],
                    "json_pointer": span["provenance"]["json_pointer"],
                    "start": 0,
                    "end": len(span["text"]),
                }
            ],
        },
    }


def payload(state, annotations=None):
    value = load_workspace(workspace(state))
    value.pop("title", None)
    if annotations is not None:
        value["document"]["annotations"] = deepcopy(annotations)
        value["document"]["entities"] = [
            Entity(annotation_id=a["id"]).model_dump() for a in annotations
        ]
    return value


def save(state, value, context=None):
    return save_workspace(context or workspace(state), Save.model_validate(value))


def receipt_files(state):
    return list((state.directory / "data/machine-text-verifications").glob("*.json"))


def test_first_save_uses_real_layout_and_publishes_self_contained_receipt(library):
    entry = annotation(library)
    saved = save(library, payload(library, [entry]))
    files = receipt_files(library)
    assert len(files) == 1
    record = json.loads(files[0].read_bytes())
    assert record == verification.verification_record("paper", library.paper["sha256"], entry)
    assert files[0].name == verification.verification_filename(record)
    assert verification.validate_verification_record(record) == record
    assert saved["document"]["annotations"] == [entry]
    assert saved["document"]["entities"][0]["status"] == "draft"


def test_all_new_machine_annotations_share_one_trusted_layout_read(library):
    values = payload(library, [annotation(library, "first"), annotation(library, "second")])
    context = workspace(library)
    calls = []

    def read():
        calls.append(True)
        return context.read_machine_text()

    save(library, values, replace(context, read_machine_text=read))
    assert len(calls) == 1 and len(receipt_files(library)) == 2


def test_mixed_source_batch_saves_together_and_rejects_invalid_last_part(library):
    machine = annotation(library)
    native = {**deepcopy(machine), "id": "native-before", "text": "Native excerpt"}
    native.pop("xuntu_text_source")
    after = {**deepcopy(native), "id": "native-after"}
    entries = [native, machine, after]
    saved = save(library, payload(library, entries))
    assert saved["document"]["annotations"] == entries
    before = (library.directory / "data/pdf_annotations.json").read_bytes()
    receipts = {path.name: path.read_bytes() for path in receipt_files(library)}

    additions = [deepcopy(native), annotation(library, "valid-new"), annotation(library, "bad")]
    additions[0]["id"] = "new-native"
    additions[-1]["text"] += " fabricated"
    with pytest.raises(HTTPException) as error:
        save(library, payload(library, entries + additions))
    assert error.value.status_code == 422
    assert (library.directory / "data/pdf_annotations.json").read_bytes() == before
    assert {path.name: path.read_bytes() for path in receipt_files(library)} == receipts


def test_reparse_does_not_block_decoration_native_additions_or_deletion(library):
    saved = save(library, payload(library, [annotation(library)]))
    original = deepcopy(saved["document"]["annotations"][0])
    library.paper["state"] = "error"  # the current parser no longer offers that layout
    library.archive.unlink()
    changed = deepcopy(saved)
    changed["document"]["annotations"][0].update(color="#ff6666", comment="人工解释")
    native = {**deepcopy(original), "id": "native", "text": "Native quote"}
    native.pop("xuntu_text_source")
    changed["document"]["annotations"].append(native)
    changed["document"]["entities"].append(Entity(annotation_id="native").model_dump())
    edited = save(library, changed)
    assert (
        edited["document"]["annotations"][0]["xuntu_text_source"] == original["xuntu_text_source"]
    )
    assert len(receipt_files(library)) == 1
    edited["document"]["annotations"] = [native]
    edited["document"]["entities"] = [Entity(annotation_id="native").model_dump()]
    assert save(library, edited)["document"]["annotations"] == [native]


@pytest.mark.parametrize(
    "mutation", ["quote", "rect", "offset", "boolean_offset", "remove", "null", "archive"]
)
def test_saved_identity_changes_cannot_reuse_a_receipt(library, mutation):
    saved = save(library, payload(library, [annotation(library)]))
    before = (library.directory / "data/pdf_annotations.json").read_bytes()
    changed = deepcopy(saved)
    entry = changed["document"]["annotations"][0]
    if mutation == "quote":
        entry["text"] += " fabricated"
    elif mutation == "rect":
        entry["position"]["rects"][0][0] += 1
    elif mutation in ("offset", "boolean_offset"):
        entry["xuntu_text_source"]["segments"][0]["start"] = 1 if mutation == "offset" else False
    elif mutation == "remove":
        entry.pop("xuntu_text_source")
    elif mutation == "null":
        entry["xuntu_text_source"] = None
    else:
        entry["xuntu_text_source"]["archive_sha256"] = "0" * 64
    with pytest.raises(HTTPException) as error:
        save(library, changed)
    assert error.value.status_code == 422
    assert (library.directory / "data/pdf_annotations.json").read_bytes() == before
    assert len(receipt_files(library)) == 1


def test_valid_changed_excerpt_is_reverified_and_review_is_downgraded(library):
    value = payload(library, [annotation(library)])
    value["document"]["entities"][0].update(label="METHOD", status="reviewed", reviewer="person")
    saved = save(library, value)
    changed = deepcopy(saved)
    entry = changed["document"]["annotations"][0]
    entry["text"] = entry["text"][1:]
    entry["xuntu_text_source"]["segments"][0]["start"] = 1
    updated = save(library, changed)
    assert updated["document"]["entities"][0]["status"] == "draft"
    assert updated["document"]["entities"][0]["reviewer"] == ""
    assert len(receipt_files(library)) == 2


def test_deleted_id_reuse_and_reverting_changed_identity_require_new_validation(library):
    saved = save(library, payload(library, [annotation(library)]))
    original = deepcopy(saved["document"]["annotations"][0])
    changed = deepcopy(saved)
    changed["document"]["annotations"][0]["text"] = original["text"][1:]
    changed["document"]["annotations"][0]["xuntu_text_source"]["segments"][0]["start"] = 1
    changed = save(library, changed)
    library.paper["state"] = "error"
    changed["document"]["annotations"] = [original]
    with pytest.raises(HTTPException) as error:
        save(library, changed)
    assert error.value.status_code == 409
    changed["document"]["annotations"] = []
    changed["document"]["entities"] = []
    deleted = save(library, changed)
    deleted["document"]["annotations"] = [original]
    deleted["document"]["entities"] = [Entity(annotation_id=original["id"]).model_dump()]
    with pytest.raises(HTTPException) as error:
        save(library, deleted)
    assert error.value.status_code == 409


def test_legacy_client_metadata_is_not_a_server_verification(library):
    value = payload(library, [annotation(library)])
    value["document"]["annotations"][0]["xuntu_machine_verification"] = {"verified": True}
    (library.directory / "data").mkdir(exist_ok=True)
    (library.directory / "data/pdf_annotations.json").write_text(
        json.dumps(value["document"]), encoding="utf-8"
    )
    library.paper["state"] = "error"
    value = payload(library)
    value["document"]["annotations"][0]["comment"] = "must not silently trust old metadata"
    with pytest.raises(HTTPException) as error:
        save(library, value)
    assert error.value.status_code == 409 and receipt_files(library) == []
    library.paper["state"] = "ready"
    save(library, value)
    assert len(receipt_files(library)) == 1


def test_experiment_entry_rejects_machine_sources_even_with_a_receipt(library):
    saved = save(library, payload(library, [annotation(library)]))
    info = {"pdf_sha256": library.paper["sha256"], "pdf_page_count": 1, "title": "experiment"}
    context = experiment_workspace(library.directory, lambda _: (info, library.pdf))
    with pytest.raises(HTTPException) as error:
        save(library, saved, context)
    assert error.value.status_code == 422
    saved["document"]["annotations"] = []
    saved["document"]["entities"] = []
    assert save(library, saved, context)["document"]["annotations"] == []


def test_cas_and_oversized_payload_publish_no_receipts(library):
    value = payload(library, [annotation(library)])
    value["revision"] = "0" * 64
    with pytest.raises(HTTPException) as error:
        save(library, value)
    assert error.value.status_code == 409 and not receipt_files(library)
    value = payload(library, [annotation(library)])
    value["document"]["annotations"][0]["comment"] = "x" * 5_000_001
    with pytest.raises(HTTPException) as error:
        save(library, value)
    assert error.value.status_code == 422 and not receipt_files(library)


def test_failed_annotation_publication_leaves_only_a_safe_orphan_receipt(library, monkeypatch):
    value = payload(library, [annotation(library)])
    replace_path = Path.replace

    def fail(path, target):
        if Path(target).name == "pdf_annotations.json":
            raise OSError("simulated publication failure")
        return replace_path(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail)
        with pytest.raises(OSError, match="publication failure"):
            save(library, value)
    assert len(receipt_files(library)) == 1
    assert not (library.directory / "data/pdf_annotations.json").exists()
    library.paper["state"] = "error"
    with pytest.raises(HTTPException) as error:
        save(library, value)
    assert error.value.status_code == 409


def test_receipt_corruption_and_source_pdf_change_do_not_pass_saved_identity(library):
    saved = save(library, payload(library, [annotation(library)]))
    receipt_files(library)[0].write_bytes(b"{}")
    with pytest.raises(HTTPException) as error:
        save(library, saved)
    assert error.value.status_code == 409
    context = workspace(library)
    library.pdf.write_bytes(library.pdf.read_bytes() + b"changed after workspace construction")
    with pytest.raises(HTTPException) as error:
        save(library, saved, context)
    assert error.value.status_code == 409 and "PDF 已改变" in error.value.detail


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", "other"),
        ("source_sha256", "0" * 64),
        ("excerpt_sha256", "0" * 64),
        ("annotation_id", ""),
        ("extra", True),
    ],
)
def test_receipt_schema_and_hash_binding_are_strict(library, field, value):
    record = verification.verification_record("paper", library.paper["sha256"], annotation(library))
    record[field] = value
    with pytest.raises(ValueError):
        verification.validate_verification_record(record)


def note_request(version=0, *, anchor_ids=(), native_ids=(), revision="note-1"):
    return note_graph.Change.model_validate(
        {
            "base_version": version,
            "actor": {"id": "local", "kind": "human"},
            "notes": [
                {
                    "id": "note",
                    "revision_id": revision,
                    "document_id": "paper",
                    "kind": "context",
                    "body": "Explanation",
                    "anchor_ids": list(anchor_ids),
                }
            ],
            "native_anchor_ids": {"note": list(native_ids)},
        }
    )


def test_new_note_anchor_cannot_bypass_missing_machine_verification(library):
    value = payload(library, [annotation(library)])
    (library.directory / "data").mkdir(exist_ok=True)
    (library.directory / "data/pdf_annotations.json").write_text(
        json.dumps(value["document"]), encoding="utf-8"
    )
    library.paper["state"] = "error"
    context = workspace(library)
    before = note_graph.load_workspace(context)
    with pytest.raises(HTTPException) as error:
        note_graph.save_workspace(context, note_request(native_ids=["machine"]))
    assert error.value.status_code == 409
    assert note_graph.load_workspace(context) == before
    assert receipt_files(library) == []
    library.paper["state"] = "ready"
    created = note_graph.save_workspace(workspace(library), note_request(native_ids=["machine"]))
    assert len(receipt_files(library)) == 1
    anchor_id = created["notes"]["note"]["anchor_ids"][0]
    assert (
        created["anchors"][anchor_id]["xuntu_text_source"]
        == value["document"]["annotations"][0]["xuntu_text_source"]
    )


def test_verified_old_machine_can_be_pinned_and_existing_anchor_survives_missing_receipt(library):
    saved = save(library, payload(library, [annotation(library)]))
    library.paper["state"] = "error"
    library.archive.unlink()
    created = note_graph.save_workspace(workspace(library), note_request(native_ids=["machine"]))
    anchor_id = created["notes"]["note"]["anchor_ids"][0]
    receipt_files(library)[0].unlink()
    # This edits an already fixed note; it neither creates a new native anchor
    # nor upgrades an unverified current annotation to a trusted source.
    updated = note_graph.save_workspace(
        workspace(library),
        note_request(created["version"], anchor_ids=[anchor_id], revision="note-2"),
    )
    assert updated["anchors"] == created["anchors"]
    assert updated["notes"]["note"]["anchor_ids"] == [anchor_id]
    assert saved["document"]["annotations"][0]["text"] == updated["anchors"][anchor_id]["text"]


def test_unverified_machine_note_anchor_is_rejected_through_experiment_workspace(library):
    value = payload(library, [annotation(library)])
    (library.directory / "data").mkdir(exist_ok=True)
    (library.directory / "data/pdf_annotations.json").write_text(
        json.dumps(value["document"]), encoding="utf-8"
    )
    info = {"pdf_sha256": library.paper["sha256"], "pdf_page_count": 1, "title": "experiment"}
    context = experiment_workspace(library.directory, lambda _: (info, library.pdf))
    before = note_graph.load_workspace(context)
    with pytest.raises(HTTPException) as error:
        note_graph.save_workspace(context, note_request(native_ids=["machine"]))
    assert error.value.status_code == 422
    assert note_graph.load_workspace(context) == before
    assert receipt_files(library) == []
