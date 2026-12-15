"""Ordinary PDFs can be read and annotated without scientific-IE fixtures."""

import hashlib
from copy import deepcopy
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu.reader.paper_reader import create_paper_reader_router
from xuntu.reader.pdf_annotations import Entity
from xuntu.reader.reader_workspace import version_text_sources

ACTOR = {"id": "local", "kind": "human"}
BASE = "/api/papers/paper"


@pytest.fixture
def paper_reader(tmp_path):
    directory = tmp_path / "paper"
    directory.mkdir()
    pdf = directory / "source.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.add_blank_page(width=600, height=800)
    writer.write(pdf)
    paper = {
        "id": "paper",
        "title": "Ordinary paper",
        "state": "queued",
        "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "pdf_info": {"pages": [{"width": 600, "height": 800}] * 2},
    }
    sources = []
    root = {"path": tmp_path}

    def get_paper(ident):
        if ident != paper["id"]:
            raise HTTPException(404, "论文不存在")
        return deepcopy(paper)

    def evidence_sources(ident):
        assert ident == "paper" and paper["state"] == "ready"
        return deepcopy(sources)

    app = FastAPI()
    app.include_router(
        create_paper_reader_router(
            data_root=lambda: root["path"], get_paper=get_paper, evidence_sources=evidence_sources
        )
    )
    with TestClient(app) as client:
        yield client, paper, sources, directory, root


def note(ident, **updates):
    return {
        "id": ident,
        "revision_id": ident + "-1",
        "document_id": "paper",
        "kind": "context",
        "body": ident,
        **updates,
    }


def save_notes(client, notes, *, links=(), version=None, **extra):
    if version is None:
        version = client.get(BASE + "/knowledge").json()["version"]
    return client.put(
        BASE + "/knowledge",
        json={
            "base_version": version,
            "actor": ACTOR,
            "notes": notes,
            "links": list(links),
            **extra,
        },
    )


def save_highlight(client):
    payload = client.get(BASE + "/pdf-annotations").json()
    payload["document"]["annotations"] = [
        {
            "id": "native",
            "type": "highlight",
            "text": "Original quote",
            "color": "#ffd400",
            "sortIndex": "00000|00000|0",
            "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
        }
    ]
    payload["document"]["entities"] = [
        Entity(
            annotation_id="native", label="METHOD", status="reviewed", reviewer="local"
        ).model_dump()
    ]
    response = client.put(
        BASE + "/pdf-annotations",
        json={
            "revision": payload["revision"],
            "document": payload["document"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("state", ["queued", "parsing", "error"])
def test_notes_and_pdf_anchors_work_before_parsing(paper_reader, state):
    client, paper, _, directory, _ = paper_reader
    paper["state"] = state
    original_pdf = (directory / "source.pdf").read_bytes()
    assert client.get(BASE + "/pdf").content == original_pdf
    initial = client.get(BASE + "/pdf-annotations").json()
    assert initial["title"] == paper["title"]
    assert initial["document"]["source_sha256"] == paper["sha256"]
    free = save_notes(client, [note("free")])
    assert free.status_code == 200, free.text
    assert free.json()["sources"] == []
    saved = save_highlight(client)
    anchored = save_notes(
        client,
        [note("anchored")],
        native_anchor_ids={"anchored": ["native"]},
        pdf_revision=saved["revision"],
    )
    assert anchored.status_code == 200, anchored.text
    graph = anchored.json()
    anchor_id = graph["notes"]["anchored"]["anchor_ids"][0]
    assert graph["anchors"][anchor_id]["source_sha256"] == paper["sha256"]
    assert graph["notes"]["free"]["body"] == "free"
    assert (directory / "data/knowledge.sqlite3").is_file()
    assert (directory / "data/pdf_annotations.json").is_file()
    assert (directory / "source.pdf").read_bytes() == original_pdf
    assert not any(
        (directory / file).exists()
        for file in [
            "data/samples.json",
            "data/gold.json",
            "validate.py",
        ]
    )


def test_shared_revision_and_anchor_rules_apply_to_normal_papers(paper_reader):
    client, _, _, _, _ = paper_reader
    saved = save_highlight(client)
    original = save_notes(
        client,
        [note("evidence")],
        native_anchor_ids={"evidence": ["native"]},
        pdf_revision=saved["revision"],
    ).json()
    old_anchor_id = original["notes"]["evidence"]["anchor_ids"][0]
    changed = deepcopy(saved)
    changed["document"]["annotations"][0]["position"]["pageIndex"] = 1
    changed["document"]["annotations"][0]["text"] = "Updated quote"
    updated = client.put(BASE + "/pdf-annotations", json=changed)
    assert updated.status_code == 200, updated.text
    assert updated.json()["document"]["entities"][0]["status"] == "draft"
    assert client.put(BASE + "/pdf-annotations", json=saved).status_code == 409
    assert save_notes(client, [note("stale")], version=0).status_code == 409
    assert save_notes(client, [note("wrong", document_id="another")]).status_code == 422
    assert (
        save_notes(
            client,
            [note("late")],
            native_anchor_ids={"late": ["native"]},
            pdf_revision=saved["revision"],
        ).status_code
        == 409
    )
    graph = client.get(BASE + "/knowledge").json()
    assert graph["version"] == original["version"]
    assert graph["anchors"][old_anchor_id]["position"]["pageIndex"] == 0
    newer = save_notes(
        client,
        [note("new")],
        native_anchor_ids={"new": ["native"]},
        pdf_revision=updated.json()["revision"],
    ).json()
    assert newer["notes"]["new"]["anchor_ids"] != [old_anchor_id]


def test_parsed_sources_arrive_incrementally_without_replacing_saved_evidence(paper_reader):
    client, paper, sources, _, _ = paper_reader
    first = save_notes(client, [note("free")]).json()
    paper["state"] = "ready"
    sources.append(
        {"id": "block", "text": "Parsed quotation.", "page": 1, "kind": "text", "bbox": None}
    )
    available = client.get(BASE + "/knowledge").json()
    assert available["version"] == first["version"]
    source = available["sources"][0]
    assert source["source_id"] == "block"
    assert source["id"] != "block"
    quoted = note("quoted", citations=[{"block_id": source["id"], "quote": source["text"]}])
    saved = save_notes(client, [quoted]).json()
    # A later parser result can reuse its own block ID; fixed reader IDs cannot.
    sources[0]["text"] = "Reparsed quotation."
    sources.append(
        {"id": "additional", "text": "Another source.", "page": 2, "kind": "text", "bbox": None}
    )
    refreshed = client.get(BASE + "/knowledge").json()
    assert refreshed["version"] == saved["version"]
    assert refreshed["notes"] == saved["notes"]
    assert refreshed["revisions"] == saved["revisions"]
    by_id = {item["id"]: item for item in refreshed["sources"]}
    assert by_id[source["id"]] == source
    current = next(item for item in refreshed["sources"] if item["text"] == "Reparsed quotation.")
    assert current["id"] != source["id"]
    response = save_notes(
        client, [note("new", citations=[{"block_id": current["id"], "quote": current["text"]}])]
    )
    assert response.status_code == 200, response.text
    graph = client.get(BASE + "/knowledge").json()
    assert len(graph["sources"]) == 3
    assert graph["notes"]["quoted"] == saved["notes"]["quoted"]
    assert graph["notes"]["free"] == first["notes"]["free"]


def test_merges_share_existing_validation_history_and_undo(paper_reader):
    client, _, _, _, _ = paper_reader
    first, second = note("first"), note("second")
    state = save_notes(client, [first, second]).json()
    merged = note("merged", body="Merged explanation")

    def reference(record):
        return {"record_id": record["id"], "revision_id": record["revision_id"]}

    proposal = {
        "id": "merge",
        "inputs": [reference(first), reference(second)],
        "classification": "duplicate",
        "rationale": "Same claim and scope",
        "preview": merged,
        "preview_links": [
            {
                "id": "from-" + item["id"],
                "revision_id": "link-" + item["id"],
                "source": reference(item),
                "target": {**reference(merged), "kind": "note"},
                "relation": "part_of",
                "rationale": "Preserve original note",
            }
            for item in [first, second]
        ],
        "boundary_comparison": [{"name": "scope", "result": "equal", "rationale": "Checked both"}],
        "link_actions": [],
        "actor": ACTOR,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    preview = client.post(
        BASE + "/knowledge/merges", json={"base_version": state["version"], "proposal": proposal}
    )
    assert preview.status_code == 200, preview.text
    accepted = client.post(
        BASE + "/knowledge/merges/merge",
        json={
            "base_version": preview.json()["version"],
            "actor": ACTOR,
            "action": "accept",
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["notes"]["first"] == state["notes"]["first"]
    assert accepted.json()["outline"]["roots"] == ["merged"]
    undone = client.post(
        BASE + "/knowledge/merges/merge",
        json={
            "base_version": accepted.json()["version"],
            "actor": ACTOR,
            "action": "undo",
        },
    )
    assert undone.status_code == 200, undone.text
    assert undone.json()["notes"]["merged"]["status"] == "archived"
    assert undone.json()["outline"]["roots"] == ["first", "second"]


def test_pdf_identity_and_missing_papers_are_checked_before_storage(paper_reader):
    client, _, _, directory, _ = paper_reader
    assert client.get("/api/papers/missing/knowledge").status_code == 404
    original = (directory / "source.pdf").read_bytes()
    (directory / "source.pdf").write_bytes(original + b"modified")
    for suffix in ["/pdf", "/pdf-annotations", "/knowledge"]:
        assert client.get(BASE + suffix).status_code == 409
    assert not (directory / "data").exists()
    (directory / "source.pdf").write_bytes(original)
    assert save_notes(client, [note("recovered")]).status_code == 200


def test_data_root_is_resolved_at_request_time(paper_reader, tmp_path):
    client, _, _, directory, root = paper_reader
    saved = save_notes(client, [note("original")]).json()
    other_root = tmp_path / "another-root"
    (other_root / "paper").mkdir(parents=True)
    (other_root / "paper/source.pdf").write_bytes((directory / "source.pdf").read_bytes())
    root["path"] = other_root
    assert client.get(BASE + "/knowledge").json()["notes"] == {}
    assert save_notes(client, [note("other")]).status_code == 200
    root["path"] = tmp_path
    assert client.get(BASE + "/knowledge").json()["notes"] == saved["notes"]


def test_source_versions_include_parent_identity():
    sources = [
        {"id": "parent", "text": "Context", "page": 1, "kind": "text", "bbox": None},
        {
            "id": "child",
            "parent_id": "parent",
            "text": "Quote",
            "page": 1,
            "kind": "text",
            "bbox": None,
        },
    ]
    original = version_text_sources(sources, "0" * 64)
    assert original[1]["parent_id"] == original[0]["id"]
    sources[0]["text"] = "Changed context"
    updated = version_text_sources(sources, "0" * 64)
    assert updated[0]["id"] != original[0]["id"]
    assert updated[1]["id"] != original[1]["id"]
    assert updated[1]["parent_id"] == updated[0]["id"]
