import json
import uuid
from copy import deepcopy
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xuntu.knowledge import note_graph as graph


def ident():
    return uuid.uuid4().hex


ACTOR = {"id": "local", "kind": "human"}


def note(name, text=None):
    return {
        "id": name,
        "revision_id": ident(),
        "document_id": "paper",
        "kind": "context",
        "body": text or name,
    }


def ref(item):
    return {"record_id": item["id"], "revision_id": item["revision_id"]}


def link(source, target, relation="part_of"):
    return {
        "id": ident(),
        "revision_id": ident(),
        "source": ref(source),
        "target": dict(ref(target), kind="note"),
        "relation": relation,
        "rationale": "Explicitly associated by the reader",
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "paper"
    (path / "data/parsed").mkdir(parents=True)
    (path / "data/parsed/parse.json").write_text(
        json.dumps(
            {
                "source_sha256": "0" * 64,
                "blocks": [
                    {
                        "block_id": "b",
                        "markdown": "Supported quotation.",
                        "pdf_page": 1,
                        "kind": "text",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(graph, "folder", lambda _: path)
    app = FastAPI()
    app.include_router(graph.router)
    with TestClient(app) as client:
        yield client


URL = "/api/annotations/paper/knowledge"


def save(client, notes=(), links=(), status=200, version=None):
    if version is None:
        version = client.get(URL).json()["version"]
    response = client.put(
        URL,
        json={"base_version": version, "actor": ACTOR, "notes": list(notes), "links": list(links)},
    )
    assert response.status_code == status, response.text
    return response.json()


def test_shared_outline_cycles_and_dependency_history(client):
    a, b, shared = note("a"), note("b"), note("shared")
    first, second = link(shared, a), link(shared, b)
    state = save(client, [a, b, shared], [first, second])
    assert state["outline"]["roots"] == ["a", "b"]
    assert len(state["notes"]) == 3
    assert (
        state["outline"]["children"]["a"][0]["note_id"]
        == state["outline"]["children"]["b"][0]["note_id"]
    )
    save(client, links=[link(a, shared)], status=422)
    assert client.get(URL).json()["version"] == state["version"]
    warrant = link(a, first, "warrants") | {"role": "warrant"}
    warrant["target"]["kind"] = "link"
    save(client, links=[warrant], status=422)  # Cannot warrant an organizational link.
    support = link(shared, a, "supports")
    save(client, links=[support])
    warrant = link(b, support, "warrants") | {"role": "warrant"}
    warrant["target"]["kind"] = "link"
    state = save(client, links=[warrant])
    updated = shared | {"revision_id": ident(), "body": "Revised evidence"}
    changed = save(client, notes=[updated])
    assert all(link["review_state"] == "stale" for link in changed["links"].values())
    assert changed["revisions"][shared["revision_id"]]["payload"]["body"] == "shared"
    assert (
        changed["revisions"][updated["revision_id"]]["parent_revision_id"] == shared["revision_id"]
    )
    save(client, notes=[a | {"revision_id": ident()}], version=state["version"], status=409)
    save(client, links=[link(shared, a)], status=409)


def proposal(client, a, b):
    state = client.get(URL).json()
    preview = note("merged", "Combined claim, retaining both original notes")
    return {
        "base_version": state["version"],
        "proposal": {
            "id": ident(),
            "inputs": [ref(a), ref(b)],
            "classification": "duplicate",
            "rationale": "Same proposition and explicitly checked scope",
            "preview": preview,
            "preview_links": [link(a, preview), link(b, preview)],
            "boundary_comparison": [
                {
                    "name": "scope",
                    "result": "equal",
                    "rationale": "Compared the same scope in both notes",
                }
            ],
            "link_actions": [],
            "actor": ACTOR,
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def decision(client, proposal_id, action, version=None):
    return client.post(
        URL + "/merges/" + proposal_id,
        json={
            "actor": ACTOR,
            "action": action,
            "base_version": client.get(URL).json()["version"] if version is None else version,
        },
    )


def test_merge_preview_atomic_retry_undo_and_original_authorship(client):
    a, b = note("a"), note("b")
    save(client, [a, b])
    body = proposal(client, a, b)
    preview = client.post(URL + "/merges", json=body)
    assert preview.status_code == 200, preview.text
    assert "merged" not in preview.json()["notes"]
    again = client.post(URL + "/merges", json=body)
    assert again.json()["version"] == preview.json()["version"]
    key = body["proposal"]["id"]
    accepted = decision(client, key, "accept")
    assert accepted.status_code == 200, accepted.text
    state = accepted.json()
    assert state["notes"]["a"]["revision_id"] == a["revision_id"]
    assert state["revisions"][state["notes"]["merged"]["revision_id"]]["input_revision_ids"] == [
        a["revision_id"],
        b["revision_id"],
    ]
    assert state["outline"]["roots"] == ["merged"]
    assert decision(client, key, "accept", version=0).json()["version"] == state["version"]
    undone = decision(client, key, "undo")
    assert undone.status_code == 200, undone.text
    assert undone.json()["notes"]["merged"]["status"] == "archived"
    assert undone.json()["outline"]["roots"] == ["a", "b"]
    assert decision(client, key, "undo", version=0).json()["version"] == undone.json()["version"]


def test_merge_conflicts_and_validation_roll_back(client):
    a, b = note("a"), note("b")
    save(client, [a, b])
    body = proposal(client, a, b)
    bad = deepcopy(body)
    bad["proposal"]["boundary_comparison"][0]["result"] = "unknown"
    assert client.post(URL + "/merges", json=bad).status_code == 422
    assert not client.get(URL).json()["merges"]
    assert client.post(URL + "/merges", json=body).status_code == 200
    save(client, [a | {"revision_id": ident(), "body": "Different claim"}])
    assert decision(client, body["proposal"]["id"], "accept").status_code == 409
    assert "merged" not in client.get(URL).json()["notes"]
    assert decision(client, body["proposal"]["id"], "reject").status_code == 200
    save(
        client, [note("bad") | {"citations": [{"block_id": "b", "quote": "Invented"}]}], status=422
    )
    assert "bad" not in client.get(URL).json()["notes"]


def test_merge_cannot_overwrite_links_or_undo_later_work(client):
    a, b = note("a"), note("b")
    original_link = link(a, b, "supports")
    save(client, [a, b], [original_link])
    body = proposal(client, a, b)
    body["proposal"]["link_actions"] = [{"link": ref(original_link), "action": "retain"}]
    bad = deepcopy(body)
    bad["proposal"]["preview_links"][0]["id"] = original_link["id"]
    assert client.post(URL + "/merges", json=bad).status_code == 409
    assert client.post(URL + "/merges", json=body).status_code == 200
    assert decision(client, body["proposal"]["id"], "accept").status_code == 200
    state = client.get(URL).json()
    save(client, [state["notes"]["merged"] | {"revision_id": ident(), "body": "Later human edit"}])
    assert decision(client, body["proposal"]["id"], "undo").status_code == 409
    assert client.get(URL).json()["notes"]["merged"]["body"] == "Later human edit"


def test_merge_preserves_linked_boundaries(client):
    a, b, boundary = note("a"), note("b"), note("scope") | {"kind": "boundary"}
    first = link(boundary, a, "qualifies")
    save(client, [a, b, boundary], [first])
    body = proposal(client, a, b)
    body["proposal"]["link_actions"] = [{"link": ref(first), "action": "retain"}]
    assert client.post(URL + "/merges", json=body).status_code == 422
    second = link(boundary, b, "qualifies")
    save(client, links=[second])
    body = proposal(client, a, b)
    body["proposal"]["link_actions"] = [
        {"link": ref(link), "action": "retain"} for link in [first, second]
    ]
    # Even matching boundaries must be carried explicitly, not inherited from children.
    assert client.post(URL + "/merges", json=body).status_code == 422
    body["proposal"]["preview_links"].append(
        link(boundary, body["proposal"]["preview"], "qualifies")
    )
    assert client.post(URL + "/merges", json=body).status_code == 200
    accepted = decision(client, body["proposal"]["id"], "accept")
    assert accepted.status_code == 200, accepted.text
    assert any(
        link["relation"] == "qualifies" and link["target"]["record_id"] == "merged"
        for link in accepted.json()["links"].values()
    )
