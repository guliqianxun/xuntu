"""An exchange with 「寻之」 kept on a document: copied, outliving its session, never evidence."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from xuntu import main


def _import(client: TestClient, title: str) -> str:
    html = f"<html><body><article><h1>{title}</h1><p>{title} body text.</p></article></body></html>"
    paper = client.post(
        "/api/web/import-content", json={"content": html, "format": "html", "title": title}
    )
    assert paper.status_code == 201, paper.text
    return paper.json()["id"]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()
    with TestClient(main.app) as test_client:
        yield test_client


def _ask(client: TestClient, monkeypatch: pytest.MonkeyPatch, model, message: str, **body) -> dict:
    monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(model))
    reply = client.post("/api/agent/chat", json={"message": message, **body})
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_a_kept_exchange_is_copied_and_outlives_its_session(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper, other = _import(client, "Checklist"), _import(client, "Elsewhere")
    # Before 「寻之」 was ever used there is nothing to keep, and that is not a crash.
    url = f"/api/papers/{paper}/conversations"
    assert client.get(url).json() == []
    assert client.post(url, json={"message_id": "nope"}).status_code == 404

    def plain(_messages, _info: AgentInfo):
        return ModelResponse(parts=[TextPart(content="它是一份清单 [p.4]。")])

    first = _ask(client, monkeypatch, plain, "先问点别的")
    second = _ask(
        client, monkeypatch, plain, "这篇没有科学见解？", session_id=first["session"]["id"]
    )
    message_id = second["message"]["id"]

    kept = client.post(url, json={"message_id": message_id})
    assert kept.status_code == 201, kept.text
    (item,) = kept.json()
    # The question is the one this answer replied to, not the session's first.
    assert item["question"] == "这篇没有科学见解？"
    assert item["answer"] == "它是一份清单 [p.4]。"
    assert item["pages_here"] is True
    assert client.post(url, json={"message_id": message_id}).json() == [item], "kept once"
    # A question is not an answer, and the other document has nothing.
    session = client.get(f"/api/agent/sessions/{first['session']['id']}").json()
    asked = next(m["id"] for m in session["messages"] if m["role"] == "user")
    assert client.post(url, json={"message_id": asked}).status_code == 404
    assert client.get(f"/api/papers/{other}/conversations").json() == []

    assert client.delete(f"/api/agent/sessions/{first['session']['id']}").status_code == 204
    assert client.get(url).json() == [item]

    # Removing is scoped to the document; deleting the document takes its exchanges along.
    client.delete(f"/api/papers/{other}/conversations/{item['id']}")
    assert client.get(url).json() == [item]
    assert client.delete(f"/api/papers/{paper}").status_code in {200, 204}
    with closing(main.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM paper_conversations").fetchone()[0] == 0


def _highlight(client: TestClient, paper: str, *ids: str) -> None:
    """Saves exactly these highlights on the document's paragraph."""
    block = next(
        b
        for b in client.get(f"/api/papers/{paper}/web-snapshot").json()["blocks"]
        if b["kind"] == "paragraph"
    )
    url = f"/api/papers/{paper}/web-highlights"
    saved = client.put(
        url,
        json={
            "base_version": client.get(url).json()["version"],
            "highlights": [
                {
                    "id": highlight_id,
                    "blockId": block["block_id"],
                    "start": 0,
                    "end": 5,
                    "quote": block["text"][:5],
                }
                for highlight_id in ids
            ],
        },
    )
    assert saved.status_code == 200, saved.text


def test_a_kept_exchange_is_free_until_linked_to_highlights(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper, other = _import(client, "Checklist"), _import(client, "Elsewhere")
    _highlight(client, paper, "h1", "h2")
    _highlight(client, other, "elsewhere")

    def plain(_messages, _info: AgentInfo):
        return ModelResponse(parts=[TextPart(content="答")])

    reply = _ask(client, monkeypatch, plain, "问")
    url = f"/api/papers/{paper}/conversations"
    (item,) = client.post(url, json={"message_id": reply["message"]["id"]}).json()
    assert item["links"] == []
    links = f"{url}/{item['id']}/links"

    client.post(links, json={"highlight_id": "h1"})
    (linked,) = client.post(links, json={"highlight_id": "h2"}).json()
    assert [(x["highlight_id"], x["quote"], x["anchored"]) for x in linked["links"]] == [
        ("h1", "Check", True),
        ("h2", "Check", True),
    ]
    assert linked["links"][0]["location"].startswith("段落 ")
    assert client.post(links, json={"highlight_id": "h2"}).json() == [linked], "linked once"

    # Only this document's saved highlights, and only onto its own exchanges.
    assert client.post(links, json={"highlight_id": "elsewhere"}).status_code == 409
    stray = f"/api/papers/{other}/conversations/{item['id']}/links"
    assert client.post(stray, json={"highlight_id": "elsewhere"}).status_code == 404

    # A deleted highlight leaves its quote; unlinking the last one makes the exchange free again.
    _highlight(client, paper, "h2")
    (after,) = client.get(url).json()
    assert [(x["highlight_id"], x["anchored"]) for x in after["links"]] == [
        ("h1", False),
        ("h2", True),
    ]
    client.delete(links, params={"highlight_id": "h1"})
    assert client.delete(links, params={"highlight_id": "h2"}).json() == [item]

    # Taking the exchange off takes its links along: kept again, it starts free.
    client.post(links, json={"highlight_id": "h2"})
    client.delete(f"{url}/{item['id']}")
    with closing(main.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM paper_conversation_links").fetchone()[0] == 0


def test_a_kept_answer_never_comes_back_as_evidence_and_foreign_pages_are_not_followed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper, other = _import(client, "Checklist"), _import(client, "Elsewhere")
    returned: list[object] = []

    def search(query: str):
        def model(messages, _info: AgentInfo):
            for part in messages[-1].parts:
                if part.part_kind == "tool-return":
                    returned.append(part.content)
                    return ModelResponse(parts=[TextPart(content="独有词 zyxwv [p.2]")])
            call = ToolCallPart(tool_name="search_local_library", args={"query": query})
            return ModelResponse(parts=[call])

        return model

    reply = _ask(client, monkeypatch, search("body text"), "比一比")
    assert {card["id"] for card in reply["message"]["cited_papers"]} == {paper, other}
    (item,) = client.post(
        f"/api/papers/{paper}/conversations", json={"message_id": reply["message"]["id"]}
    ).json()
    assert item["pages_here"] is False, "[p.2] could be a page of the other document"

    _ask(client, monkeypatch, search("zyxwv"), "再找")
    found = json.loads(returned[-1]) if isinstance(returned[-1], str) else returned[-1]
    assert found["hits"] == []
    client.delete(f"/api/papers/{paper}/conversations/{item['id']}")
    assert client.get(f"/api/papers/{paper}/conversations").json() == []
