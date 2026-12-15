"""Offline tests for Xuntu built-in PI Agent, discovery parsers, SSRF boundaries, and proposal safety."""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from xuntu import main
from xuntu.agent import tools_discovery
from xuntu.agent.pi_agent import PiAgentService
from xuntu.core.settings import SettingsStore
from xuntu.library import scholarly_sources
from xuntu.parsing.web_snapshot import SSRFBlockedError, validate_public_url

ARXIV_FIXTURE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2605.12345v2</id>
    <published>2026-05-12T12:00:00Z</published>
    <title>Recursive  Self-Improving   Vision Agents</title>
    <summary>We study recursive visual reasoning and structured synthesis across tasks.</summary>
    <author><name>Alice Zhang</name></author>
    <author><name>Bob Li</name></author>
    <arxiv:primary_category term="cs.CV"/>
    <link title="pdf" rel="related" href="http://arxiv.org/pdf/2605.12345v2" type="application/pdf"/>
  </entry>
</feed>
"""

OPENALEX_FIXTURE_JSON = {
    "results": [
        {
            "id": "https://openalex.org/W4390001122",
            "display_name": "Agentic Memory Graphs for Long-Horizon Science",
            "publication_year": 2026,
            "publication_date": "2026-04-03",
            "cited_by_count": 42,
            "doi": "https://doi.org/10.48550/arXiv.2604.00099",
            "ids": {"arxiv": "https://arxiv.org/abs/2604.00099"},
            "authorships": [
                {"author": {"display_name": "Carol Chen"}},
                {"author": {"display_name": "David Wang"}},
            ],
            "primary_location": {
                "landing_page_url": "https://arxiv.org/abs/2604.00099",
                "pdf_url": "https://arxiv.org/pdf/2604.00099",
                "source": {"display_name": "arXiv (Cornell University)"},
            },
            "open_access": {"oa_url": "https://arxiv.org/abs/2604.00099"},
            "abstract_inverted_index": {
                "Long-horizon": [0],
                "scientific": [1],
                "agents": [2],
                "benefit": [3],
                "from": [4],
                "verifiable": [5],
                "evidence": [6],
                "graphs.": [7],
            },
        }
    ]
}


def _setup_isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)
    return data


def test_discovery_parsers_and_ssrf_boundaries(monkeypatch: pytest.MonkeyPatch):
    arxiv_works = scholarly_sources.parse_arxiv_atom(ARXIV_FIXTURE_XML)
    assert len(arxiv_works) == 1
    work = arxiv_works[0]
    assert work["external_id"] == "2605.12345v2"
    assert work["title"] == "Recursive Self-Improving Vision Agents"
    assert work["authors"] == ["Alice Zhang", "Bob Li"]
    assert work["published"] == "2026-05-12"
    assert work["venue"] == "arXiv:cs.CV"
    assert work["landing_url"] == "https://arxiv.org/abs/2605.12345"
    assert work["html_url"] == "https://arxiv.org/html/2605.12345v2"
    assert work["pdf_url"] == "https://arxiv.org/pdf/2605.12345v2"

    abstract = scholarly_sources.reconstruct_openalex_abstract(
        {"Alpha": [0], "beta": [1], "bad": [-1, 50000], "gamma": [2]}
    )
    assert abstract == "Alpha beta gamma"

    oa_works = tools_discovery.parse_openalex_works(OPENALEX_FIXTURE_JSON)
    assert len(oa_works) == 1
    oa = oa_works[0]
    assert oa["external_id"] == "W4390001122"
    assert oa["cited_by_count"] == 42
    assert oa["html_url"] == "https://arxiv.org/html/2604.00099"
    assert (
        oa["abstract"] == "Long-horizon scientific agents benefit from verifiable evidence graphs."
    )

    # SSRF validation blocks loopback / metadata / file schemes synchronously.
    with pytest.raises(SSRFBlockedError):
        validate_public_url("http://127.0.0.1:8011/secret")
    with pytest.raises(SSRFBlockedError):
        validate_public_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValueError):
        validate_public_url("file:///etc/passwd")

    # Polite arXiv interval reservation spaces back-to-back calls >= 3.0s.
    monkeypatch.setattr(tools_discovery, "_LAST_ARXIV_SLOT", 0.0)
    first_delay = tools_discovery._reserve_arxiv_delay()
    second_delay = tools_discovery._reserve_arxiv_delay()
    assert first_delay == 0.0
    assert second_delay >= 2.9


def test_agent_capabilities_and_unconfigured_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        caps = client.get("/api/agent/capabilities")
        assert caps.status_code == 200, caps.text
        body = caps.json()
        assert body["configured"] is False
        # Built-in packs come first; an installed Pro add-on may append its own after them.
        assert [pack["pack_id"] for pack in body["packs"]][:5] == [
            "library_core",
            "literature_discovery",
            "rss_subscriptions",
            "pi_mentor",
            "formula_rendering",
        ]

        # Without a configured model, chat fails cleanly with 422 and leaves no orphan sessions.
        res = client.post("/api/agent/chat", json={"message": "搜一下本地库"})
        assert res.status_code == 422
        assert client.get("/api/agent/sessions").json() == []


def test_agent_multi_tool_chat_preview_before_confirm_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_isolated_app(tmp_path, monkeypatch)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    monkeypatch.setattr(tools_discovery, "_reserve_arxiv_delay", lambda: 0.0)

    def _fake_http_get(url: str) -> str:
        if "export.arxiv.org" in url:
            return ARXIV_FIXTURE_XML
        if "api.openalex.org" in url:
            return json.dumps(OPENALEX_FIXTURE_JSON)
        raise AssertionError(f"Unexpected external URL: {url}")

    monkeypatch.setattr(tools_discovery, "_http_get_text", _fake_http_get)

    submitted_urls: list[dict] = []

    def _fake_web_submit(*, url: str, title: str, archive_images: bool, replace_paper_id=None):
        validated = validate_public_url(url)
        job = {
            "job_id": f"job{len(submitted_urls) + 1}",
            "url": validated,
            "title": title,
            "archive_images": archive_images,
            "replace_paper_id": replace_paper_id,
            "status": "queued",
            "progress": "已加入队列（测试替身）",
            "paper": None,
            "error": None,
            "finished_at": None,
            "created_at": 1.0,
            "updated_at": 1.0,
        }
        submitted_urls.append(job)
        return job

    monkeypatch.setattr(main.WEB_IMPORTER, "submit", _fake_web_submit)

    with TestClient(main.app) as client:
        r1 = client.post(
            "/api/web/import-content",
            json={
                "format": "html",
                "title": "Vision Recursive Improvement Survey",
                "origin_url": "https://arxiv.org/html/2611.00001",
                "content": (
                    "<article><h1>Method Overview</h1>"
                    "<p>Recursive verification loops improve reliability across visual tasks.</p>"
                    "</article>"
                ),
            },
        )
        assert r1.status_code == 201, r1.text
        p1 = r1.json()

        r2 = client.post(
            "/api/web/import-content",
            json={
                "format": "markdown",
                "title": "Vision Recursive Appendix Notes",
                "content": "# Appendix\n\nAblation tables for recursive verification.",
            },
        )
        assert r2.status_code == 201, r2.text
        p2 = r2.json()

        state = {"turn": 0, "p1_id": p1["id"], "p2_id": p2["id"]}

        def scripted_model(messages, info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if state["turn"] == 0:
                if len(messages) == 1:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(tool_name="list_library_overview", args={}),
                            ToolCallPart(
                                tool_name="search_local_library",
                                args={"query": "recursive verification"},
                            ),
                        ]
                    )
                if len(tool_returns) == 2:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name="inspect_paper_detail",
                                args={"paper_id": state["p1_id"]},
                            ),
                            ToolCallPart(
                                tool_name="propose_create_collection",
                                args={
                                    "name": "Recursive Vision",
                                    "paper_ids_to_add": [state["p1_id"]],
                                },
                            ),
                            ToolCallPart(
                                tool_name="propose_attach_papers",
                                args={
                                    "target_parent_id": state["p1_id"],
                                    "child_paper_ids": [state["p2_id"]],
                                },
                            ),
                        ]
                    )
                state["turn"] = 1
                return ModelResponse(
                    parts=[TextPart(content="已在本地库命中目标论文，并生成分类与挂载建议。")]
                )

            if state["turn"] == 1:
                # Second conversation turn: arXiv + OpenAlex search + blocked SSRF attempt + valid URL import.
                if not any(getattr(p, "tool_name", None) == "search_arxiv" for p in tool_returns):
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name="search_arxiv",
                                args={"query": "recursive vision agents", "max_results": 3},
                            ),
                            ToolCallPart(
                                tool_name="search_openalex",
                                args={"query": "agentic memory graphs", "from_year": 2024},
                            ),
                        ]
                    )
                if not any(
                    getattr(p, "tool_name", None) == "propose_import_web_urls" for p in tool_returns
                ):
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name="propose_import_web_urls",
                                args={
                                    "items": [
                                        {
                                            "url": "http://127.0.0.1:8011/internal",
                                            "title": "Blocked Local URL",
                                        }
                                    ]
                                },
                            ),
                            ToolCallPart(
                                tool_name="propose_import_web_urls",
                                args={
                                    "items": [
                                        {
                                            "url": "https://arxiv.org/html/2605.12345v2",
                                            "title": "Recursive Self-Improving Vision Agents",
                                            "archive_images": True,
                                        }
                                    ]
                                },
                            ),
                        ]
                    )
                state["turn"] = 2
                return ModelResponse(
                    parts=[
                        TextPart(content="已检索 arXiv 与 OpenAlex，并为你准备好抓取入库确认卡片。")
                    ]
                )

            # Third turn: propose_organize_papers to move an item into an existing local collection.
            if not any(
                getattr(p, "tool_name", None) == "propose_organize_papers" for p in tool_returns
            ):
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="propose_organize_papers",
                            args={
                                "assignments": [
                                    {
                                        "paper_id": state["p2_id"],
                                        "collection_ids": [state["col_id"]],
                                    }
                                ],
                                "mode": "add",
                            },
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart(content="已生成分类整理建议。")])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(scripted_model))

        caps = client.get("/api/agent/capabilities").json()
        assert caps["configured"] is True

        # Turn 1: Retrieval + inspect + proposals (MUST NOT mutate SQLite yet).
        turn1 = client.post(
            "/api/agent/chat",
            json={"message": "找一下 recursive verification，并建议新建分类与合并"},
        )
        assert turn1.status_code == 200, turn1.text
        t1 = turn1.json()
        sid = t1["session"]["id"]
        msg1 = t1["message"]
        assert "已在本地库命中" in msg1["content"]
        assert {item["tool_name"] for item in msg1["trace"]} == {
            "list_library_overview",
            "search_local_library",
            "inspect_paper_detail",
            "propose_create_collection",
            "propose_attach_papers",
        }
        assert any(card["id"] == p1["id"] for card in msg1["cited_papers"])
        assert len(msg1["proposals"]) == 2
        assert all(prop["status"] == "pending" for prop in msg1["proposals"])

        # Preview isolation check: SQLite organization and hierarchy are untouched before confirm.
        org_before = client.get("/api/organization").json()
        assert org_before["collections"] == []
        papers_before = {item["id"]: item for item in client.get("/api/papers").json()}
        assert papers_before[p2["id"]].get("parent_paper_id") is None

        create_prop = next(p for p in msg1["proposals"] if p["action_type"] == "create_collection")
        attach_prop = next(p for p in msg1["proposals"] if p["action_type"] == "attach_papers")

        # Confirm collection creation + add paper.
        c_res = client.post(f"/api/agent/proposals/{create_prop['proposal_id']}/confirm")
        assert c_res.status_code == 200, c_res.text
        assert c_res.json()["organization_changed"] is True
        assert c_res.json()["proposal"]["status"] == "executed"

        org_after = client.get("/api/organization").json()
        assert len(org_after["collections"]) == 1
        col_id = org_after["collections"][0]["id"]
        state["col_id"] = col_id
        assert org_after["collections"][0]["name"] == "Recursive Vision"
        assert {"paper_id": p1["id"], "collection_id": col_id} in org_after["memberships"]

        # Re-confirming an executed proposal must fail with 409 Conflict.
        assert (
            client.post(f"/api/agent/proposals/{create_prop['proposal_id']}/confirm").status_code
            == 409
        )

        # Confirm Zotero-style attach proposal.
        a_res = client.post(f"/api/agent/proposals/{attach_prop['proposal_id']}/confirm")
        assert a_res.status_code == 200, a_res.text
        assert a_res.json()["papers_changed"] is True
        papers_after = {item["id"]: item for item in client.get("/api/papers").json()}
        assert papers_after[p2["id"]]["parent_paper_id"] == p1["id"]

        # Turn 2: External discovery + blocked SSRF trace + valid URL import proposal + confirm.
        turn2 = client.post(
            "/api/agent/chat",
            json={
                "session_id": sid,
                "message": "搜 arXiv 和 OpenAlex，准备抓取",
                "current_paper_id": p1["id"],
            },
        )
        assert turn2.status_code == 200, turn2.text
        msg2 = turn2.json()["message"]
        assert len(msg2["external_papers"]) == 2
        assert {item["source"] for item in msg2["external_papers"]} == {"arxiv", "openalex"}
        assert any(
            t["tool_name"] == "propose_import_web_urls" and t["status"] == "error"
            for t in msg2["trace"]
        )
        assert len(msg2["proposals"]) == 1
        import_prop = msg2["proposals"][0]
        assert import_prop["action_type"] == "import_web_urls"
        assert len(submitted_urls) == 0

        imp_confirm = client.post(f"/api/agent/proposals/{import_prop['proposal_id']}/confirm")
        assert imp_confirm.status_code == 200, imp_confirm.text
        assert len(submitted_urls) == 1
        assert submitted_urls[0]["url"] == "https://arxiv.org/html/2605.12345v2"

        # Turn 3: Organize papers proposal -> verify untouched before confirm -> confirm -> membership updated.
        turn3 = client.post(
            "/api/agent/chat",
            json={"session_id": sid, "message": "把副文献也放进 Recursive Vision 分类"},
        )
        assert turn3.status_code == 200, turn3.text
        org_prop = turn3.json()["message"]["proposals"][0]
        assert org_prop["action_type"] == "organize_papers"
        assert {"paper_id": p2["id"], "collection_id": col_id} not in client.get(
            "/api/organization"
        ).json()["memberships"]

        org_confirm = client.post(f"/api/agent/proposals/{org_prop['proposal_id']}/confirm")
        assert org_confirm.status_code == 200, org_confirm.text
        assert org_confirm.json()["organization_changed"] is True
        assert {"paper_id": p2["id"], "collection_id": col_id} in client.get(
            "/api/organization"
        ).json()["memberships"]

        # Verify hydrated session state preserves executed statuses across reload.
        hydrated = client.get(f"/api/agent/sessions/{sid}")
        assert hydrated.status_code == 200, hydrated.text
        msgs = hydrated.json()["messages"]
        assert len(msgs) == 6
        assert msgs[1]["proposals"][0]["status"] == "executed"
        assert msgs[3]["proposals"][0]["status"] == "executed"
        assert msgs[5]["proposals"][0]["status"] == "executed"

        # Create a proposal directly via service helper or verify dismiss rejects re-dismiss/confirm.
        prop_id_for_dismiss = (
            main.PI_AGENT._build_turn_deps(session_id=sid, with_proposal_writer=True)
            .create_proposal(
                action_type="create_collection",
                title="新建分类：Temporary",
                summary="测试取消",
                payload={"name": "Temporary", "parent_collection_id": None, "paper_ids_to_add": []},
            )
            .proposal_id
        )
        dis = client.post(f"/api/agent/proposals/{prop_id_for_dismiss}/dismiss")
        assert dis.status_code == 200, dis.text
        assert dis.json()["proposal"]["status"] == "dismissed"
        assert client.post(f"/api/agent/proposals/{prop_id_for_dismiss}/confirm").status_code == 409

        assert client.delete(f"/api/agent/sessions/{sid}").status_code == 204
        assert client.get(f"/api/agent/sessions/{sid}").status_code == 404


def test_agent_capabilities_resolve_saved_settings_and_multi_model_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        cur = client.get("/api/settings").json()
        # 1) Legacy VLM config in SQLite (regression test for SettingsStore.read()['values'] unwrapping)
        legacy_update = client.put(
            "/api/settings",
            json={
                "version": cur["version"],
                "values": {
                    **cur["values"],
                    "parser_mode": "local_vlm",
                    "vlm_provider": "google",
                    "vlm_model": "gemini-2.5-flash",
                },
            },
        )
        assert legacy_update.status_code == 200, legacy_update.text
        caps1 = client.get("/api/agent/capabilities").json()
        assert caps1["configured"] is True
        assert caps1["model_label"] == "google:gemini-2.5-flash"

        # 2) Multi-model pool with unbound agent_profile_id -> inherits bound VLM profile
        v2 = legacy_update.json()["version"]
        pool_update = client.put(
            "/api/settings",
            json={
                "version": v2,
                "values": {
                    **legacy_update.json()["values"],
                    "ai_models": [
                        {
                            "id": "m_vlm",
                            "name": "Gemini Vision",
                            "provider": "google",
                            "base_url": "",
                            "model_name": "gemini-2.5-flash",
                            "timeout": 180,
                            "max_output_tokens": 8192,
                            "use_proxy": True,
                            "supports_vision": True,
                        },
                        {
                            "id": "m_agent",
                            "name": "DeepSeek Helper",
                            "provider": "deepseek",
                            "base_url": "",
                            "model_name": "deepseek-chat",
                            "timeout": 120,
                            "max_output_tokens": 8192,
                            "use_proxy": False,
                            "supports_vision": False,
                        },
                    ],
                    "ai_roles": {
                        "vlm_profile_id": "m_vlm",
                        "agent_profile_id": None,
                        "synthesis_profile_id": None,
                    },
                },
            },
        )
        assert pool_update.status_code == 200, pool_update.text
        caps2 = client.get("/api/agent/capabilities").json()
        assert caps2["configured"] is True
        assert caps2["model_label"] == "google:gemini-2.5-flash"
        assert caps2["profile_id"] == "m_vlm"

        # 3) Explicit agent role binding switches PI Agent cleanly without touching VLM
        v3 = pool_update.json()["version"]
        bound_update = client.put(
            "/api/settings",
            json={
                "version": v3,
                "values": {
                    **pool_update.json()["values"],
                    "ai_roles": {
                        "vlm_profile_id": "m_vlm",
                        "agent_profile_id": "m_agent",
                        "synthesis_profile_id": "m_agent",
                    },
                },
            },
        )
        assert bound_update.status_code == 200, bound_update.text
        caps3 = client.get("/api/agent/capabilities").json()
        assert caps3["configured"] is True
        assert caps3["model_label"] == "deepseek:deepseek-chat"
        assert caps3["profile_id"] == "m_agent"
        assert caps3["profile_name"] == "DeepSeek Helper"
        assert bound_update.json()["values"]["vlm_model"] == "gemini-2.5-flash"

        # 4) Single API key profile without a fixed default model supports independent per-role models
        from xuntu.core.ai_provider import resolve_role_model_config

        v4 = bound_update.json()["version"]
        per_role_update = client.put(
            "/api/settings",
            json={
                "version": v4,
                "values": {
                    **bound_update.json()["values"],
                    "ai_models": [
                        {
                            "id": "m_single",
                            "name": "Gemini Key",
                            "provider": "google",
                            "base_url": "",
                            "model_name": "",
                            "timeout": 180,
                            "max_output_tokens": 8192,
                            "use_proxy": True,
                            "supports_vision": True,
                        },
                    ],
                    "ai_roles": {
                        "vlm_profile_id": "m_single",
                        "agent_profile_id": None,
                        "synthesis_profile_id": "m_single",
                        "vlm_model": "gemini-2.5-flash",
                        "agent_model": "gemini-2.5-pro",
                        "synthesis_model": None,
                    },
                },
            },
        )
        assert per_role_update.status_code == 200, per_role_update.text
        saved_vals = per_role_update.json()["values"]
        assert saved_vals["vlm_model"] == "gemini-2.5-flash"
        assert resolve_role_model_config(saved_vals, "vlm")["model_name"] == "gemini-2.5-flash"
        assert (
            resolve_role_model_config(saved_vals, "synthesis")["model_name"] == "gemini-2.5-flash"
        )

        caps4 = client.get("/api/agent/capabilities").json()
        assert caps4["configured"] is True
        assert caps4["model_label"] == "google:gemini-2.5-pro"
        assert caps4["profile_id"] == "m_single"
        assert caps4["profile_name"] == "Gemini Key · gemini-2.5-pro"


def test_agent_web_snapshot_search_detail_and_duplicate_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_isolated_app(tmp_path, monkeypatch)
    monkeypatch.setattr(tools_discovery, "_reserve_arxiv_delay", lambda: 0.0)
    monkeypatch.setattr(tools_discovery, "_http_get_text", lambda _url: ARXIV_FIXTURE_XML)

    with TestClient(main.app) as client:
        imp = client.post(
            "/api/web/import-content",
            json={
                "format": "html",
                "title": "Modular Systems Architecture",
                "origin_url": "https://arxiv.org/html/2605.12345v2",
                "content": (
                    "<article><h1>Evaluation</h1>"
                    "<p>We observe an orthogonal-calibration-signal under distribution shift.</p>"
                    "</article>"
                ),
            },
        )
        assert imp.status_code == 201, imp.text
        web_paper = imp.json()
        web_id = web_paper["id"]
        assert web_paper["media_kind"] == "web"

        def scripted_web_model(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(tool_name="list_library_overview", args={}),
                        ToolCallPart(
                            tool_name="search_local_library",
                            args={"query": "orthogonal-calibration-signal"},
                        ),
                        ToolCallPart(
                            tool_name="inspect_paper_detail",
                            args={"paper_id": web_id},
                        ),
                        ToolCallPart(
                            tool_name="search_arxiv",
                            args={"query": "recursive vision agents", "max_results": 3},
                        ),
                    ]
                )
            overview_ret = next(
                p.content for p in tool_returns if p.tool_name == "list_library_overview"
            )
            search_ret = next(
                p.content for p in tool_returns if p.tool_name == "search_local_library"
            )
            detail_ret = next(
                p.content for p in tool_returns if p.tool_name == "inspect_paper_detail"
            )
            assert overview_ret["stats"]["web_snapshots"] == 1
            assert overview_ret["papers"][0]["source_kind"] == "web"
            assert overview_ret["papers"][0]["source_url"] == "https://arxiv.org/html/2605.12345v2"
            assert search_ret["total_hits"] == 1
            assert search_ret["hits"][0]["paper_id"] == web_id
            assert search_ret["hits"][0]["source_kind"] == "web"
            assert search_ret["hits"][0]["block_id"]
            assert "web_paragraph" in search_ret["hits"][0]["match_reasons"]
            assert any(
                "orthogonal-calibration-signal" in blk["text"]
                for blk in detail_ret["blocks_preview"]
            )
            return ModelResponse(parts=[TextPart(content="已完成网页快照检索与查重。")])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(scripted_web_model))
        res = client.post("/api/agent/chat", json={"message": "检查网页正文检索"})
        assert res.status_code == 200, res.text
        msg = res.json()["message"]
        assert len(msg["cited_papers"]) == 1
        card = msg["cited_papers"][0]
        assert card["id"] == web_id
        assert card["source_kind"] == "web"
        assert card["source_url"] == "https://arxiv.org/html/2605.12345v2"
        assert card["block_id"]
        assert len(msg["external_papers"]) == 1
        ext = msg["external_papers"][0]
        assert ext["already_in_library"] is True
        assert ext["library_paper_id"] == web_id


def test_agent_chat_retries_transient_error_cleanly_and_is_atomic_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = _setup_isolated_app(tmp_path, monkeypatch)

    async def _fast_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("xuntu.core.ai_provider.asyncio.sleep", _fast_sleep)

    with TestClient(main.app) as client:
        attempts = 0

        def flaky_then_ok(messages, _info: AgentInfo):
            nonlocal attempts
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                attempts += 1
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="propose_create_collection",
                            args={"name": "Atomic Collection", "paper_ids_to_add": []},
                        )
                    ]
                )
            if attempts == 1:
                raise httpx2.RemoteProtocolError("Server disconnected mid-turn")
            return ModelResponse(parts=[TextPart(content="重试后成功生成建议。")])

        import httpx2

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(flaky_then_ok))
        res_ok = client.post("/api/agent/chat", json={"message": "先试着新建分类"})
        assert res_ok.status_code == 200, res_ok.text
        assert attempts == 2
        sid = res_ok.json()["session"]["id"]
        assert len(res_ok.json()["message"]["proposals"]) == 1
        assert len(res_ok.json()["message"]["trace"]) == 1

        # Verify SQLite has exactly 1 user + 1 assistant message and 1 proposal (zero retry duplicates).
        session_detail = client.get(f"/api/agent/sessions/{sid}").json()
        assert [m["role"] for m in session_detail["messages"]] == ["user", "assistant"]

        # Non-transient failure must not leave an orphan session, message, or proposal.
        def fatal_model(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="propose_create_collection",
                            args={"name": "Should Rollback", "paper_ids_to_add": []},
                        )
                    ]
                )
            raise RuntimeError("Invalid API key rejected")

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(fatal_model))

        # 1) New session fails -> 422 and no orphan session created
        fail_new = client.post("/api/agent/chat", json={"message": "这条应该失败"})
        assert fail_new.status_code == 422
        assert len(client.get("/api/agent/sessions").json()) == 1

        # 2) Existing session fails -> 422 and no orphan user message or proposal left behind
        fail_existing = client.post(
            "/api/agent/chat", json={"session_id": sid, "message": "追加一条失败消息"}
        )
        assert fail_existing.status_code == 422
        after_fail = client.get(f"/api/agent/sessions/{sid}").json()
        assert [m["role"] for m in after_fail["messages"]] == ["user", "assistant"]

        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            prop_count = db.execute("SELECT COUNT(*) FROM agent_proposals").fetchone()[0]
        assert prop_count == 1


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_type = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_type = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            frames.append((event_type, json.loads("\n".join(data_lines))))
    return frames


def test_agent_chat_stream_sse_events_and_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        # 1) True streaming FunctionModel with tool calls -> live trace, multi-chunk deltas, done + DB persistence.
        async def streaming_model(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                yield {
                    0: DeltaToolCall(name="list_library_overview", json_args="{}"),
                    1: DeltaToolCall(
                        name="propose_create_collection",
                        json_args=json.dumps({"name": "Streamed Topic", "paper_ids_to_add": []}),
                    ),
                }
                return
            yield "已在流式检索"
            await asyncio.sleep(0)
            yield "并生成建议。"

        monkeypatch.setattr(
            main.PI_AGENT, "_model_override", FunctionModel(stream_function=streaming_model)
        )

        with client.stream(
            "POST",
            "/api/agent/chat/stream",
            json={"message": "流式检索本地库并建议分类"},
        ) as stream_res:
            assert stream_res.status_code == 200
            assert stream_res.headers["content-type"].startswith("text/event-stream")
            assert stream_res.headers["cache-control"] == "no-cache"
            assert stream_res.headers["x-accel-buffering"] == "no"
            raw_sse = stream_res.read().decode("utf-8")

        frames = _parse_sse_frames(raw_sse)
        trace_events = [payload for kind, payload in frames if kind == "trace"]
        delta_events = [payload["delta"] for kind, payload in frames if kind == "delta"]
        done_events = [payload for kind, payload in frames if kind == "done"]

        assert {item["tool_name"] for item in trace_events} == {
            "list_library_overview",
            "propose_create_collection",
        }
        assert "".join(delta_events) == "已在流式检索并生成建议。"
        assert len(delta_events) >= 2
        assert len(done_events) == 1

        done_payload = done_events[0]
        sid = done_payload["session"]["id"]
        msg = done_payload["message"]
        assert msg["content"] == "已在流式检索并生成建议。"
        assert len(msg["proposals"]) == 1
        assert msg["proposals"][0]["status"] == "pending"

        hydrated = client.get(f"/api/agent/sessions/{sid}").json()
        assert [m["role"] for m in hydrated["messages"]] == ["user", "assistant"]
        assert hydrated["messages"][1]["content"] == "已在流式检索并生成建议。"
        assert len(hydrated["messages"][1]["proposals"]) == 1

        # Confirming proposal works identically to non-stream /api/agent/chat.
        prop_id = msg["proposals"][0]["proposal_id"]
        confirm_res = client.post(f"/api/agent/proposals/{prop_id}/confirm")
        assert confirm_res.status_code == 200
        assert confirm_res.json()["organization_changed"] is True

        # 2) Non-streaming FunctionModel fallback cleanly degrades to agent.run and emits delta + done.
        def non_streaming_model(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="list_library_overview", args={})]
                )
            return ModelResponse(parts=[TextPart(content="非流式回退成功完成。")])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(non_streaming_model))
        fallback_res = client.post(
            "/api/agent/chat/stream",
            json={"session_id": sid, "message": "非流式回退测试"},
        )
        assert fallback_res.status_code == 200
        fb_frames = _parse_sse_frames(fallback_res.text)
        assert [p["tool_name"] for k, p in fb_frames if k == "trace"] == ["list_library_overview"]
        assert "".join(p["delta"] for k, p in fb_frames if k == "delta") == "非流式回退成功完成。"
        fb_done = [p for k, p in fb_frames if k == "done"]
        assert len(fb_done) == 1
        assert fb_done[0]["message"]["content"] == "非流式回退成功完成。"

        # 3) Missing session returns 404 before streaming, and mid-stream failure emits event: error atomically.
        missing_res = client.post(
            "/api/agent/chat/stream",
            json={"session_id": "sess_does_not_exist", "message": "hello"},
        )
        assert missing_res.status_code == 404

        async def failing_stream(_messages, _info: AgentInfo):
            raise RuntimeError("Invalid API key rejected")
            yield "unreachable"

        monkeypatch.setattr(
            main.PI_AGENT, "_model_override", FunctionModel(stream_function=failing_stream)
        )
        err_res = client.post(
            "/api/agent/chat/stream",
            json={"session_id": sid, "message": "这条应该触发流式错误事件"},
        )
        assert err_res.status_code == 200
        err_frames = _parse_sse_frames(err_res.text)
        assert [k for k, _ in err_frames] == ["error"]
        assert "Invalid API key rejected" in err_frames[0][1]["detail"]
        assert len(client.get(f"/api/agent/sessions/{sid}").json()["messages"]) == 4


def test_pi_agent_service_deduplicates_schema_ddl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "agent_only.sqlite3"

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    settings = SettingsStore(connect)
    with closing(connect()) as db, db:
        SettingsStore.initialize(db, lambda: main.initial_runtime_settings())

    service = PiAgentService(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=lambda _pid: {},
        public=lambda paper: paper,
        model_override=FunctionModel(
            lambda _msgs, _info: ModelResponse(parts=[TextPart(content="ok")])
        ),
    )

    init_calls = 0
    orig_init = PiAgentService.initialize.__func__

    def counted_init(cls, db: sqlite3.Connection) -> None:
        nonlocal init_calls
        init_calls += 1
        orig_init(cls, db)

    monkeypatch.setattr(PiAgentService, "initialize", classmethod(counted_init))

    assert service.list_sessions() == []
    created = service.create_session("DDL De-duplication")
    assert service.get_session(created["id"])["session"]["id"] == created["id"]
    asyncio.run(service.chat(session_id=created["id"], message="hi"))
    assert len(service.list_sessions()) == 1
    service.delete_session(created["id"])

    assert init_calls == 1


def test_xunzhi_quota_exhausted_fails_fast_and_loop_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_isolated_app(tmp_path, monkeypatch)
    from xuntu.core.ai_provider import (
        describe_transient_error,
        is_non_retryable_quota_error,
        is_transient_ai_error,
    )

    daily_429 = RuntimeError(
        "status_code: 429, body: {'error': {'code': 429, "
        "'message': 'You exceeded your current quota, GenerateRequestsPerDayPerProjectPerModel-FreeTier, "
        "Please retry in 21h24m8s.', 'status': 'RESOURCE_EXHAUSTED', "
        "'details': [{'retryDelay': '77048s'}]}}"
    )
    assert is_non_retryable_quota_error(daily_429) is True
    assert is_transient_ai_error(daily_429) is False
    assert "日配额" in describe_transient_error(daily_429)

    with TestClient(main.app) as client:
        # 1) Daily free-tier 429 fails fast in 1 attempt (0 wasted retries) on both /chat and /chat/stream.
        calls = {"count": 0}

        def quota_failing_model(_messages, _info: AgentInfo):
            calls["count"] += 1
            raise daily_429

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(quota_failing_model))
        r_chat = client.post("/api/agent/chat", json={"message": "测试日配额耗尽"})
        assert r_chat.status_code == 422
        assert "日配额" in r_chat.json()["detail"]
        assert calls["count"] == 1

        # 2) Mid-turn transient 429 after a tool call must NOT restart the whole tool chain,
        # and MUST persist the interrupted turn + trace into session history so users can inspect it.
        mid_calls = {"count": 0}

        def mid_turn_429_model(messages, _info: AgentInfo):
            mid_calls["count"] += 1
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="list_library_overview", args={})]
                )
            raise RuntimeError("HTTP 429 Too Many Requests: rate limit exceeded")

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(mid_turn_429_model))
        r_mid = client.post("/api/agent/chat", json={"message": "测试工具后限流不重跑并保留历史"})
        assert r_mid.status_code == 200, r_mid.text
        mid_body = r_mid.json()
        assert mid_body["interrupted"] is True
        assert "429" in mid_body["error_detail"]
        assert len(mid_body["message"]["trace"]) == 1
        assert mid_body["message"]["proposals"] == []
        # Exactly 2 model calls: initial tool call + failed follow-up, NO outer retry loop!
        assert mid_calls["count"] == 2
        # Persisted in SQLite session history and queryable afterwards!
        saved_mid = client.get(f"/api/agent/sessions/{mid_body['session']['id']}").json()
        assert len(saved_mid["messages"]) == 2
        assert len(saved_mid["messages"][1]["trace"]) == 1

        # 3) Runaway infinite tool-calling loop is hard-stopped by UsageLimits and saved with trace in history.
        loop_calls = {"count": 0}

        def infinite_search_model(_messages, _info: AgentInfo):
            loop_calls["count"] += 1
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="search_local_library",
                        args={"query": f"self improvement attempt {loop_calls['count']}"},
                    )
                ]
            )

        monkeypatch.setattr(main.PI_AGENT, "_request_limit", 4)
        monkeypatch.setattr(main.PI_AGENT, "_tool_calls_limit", 4)
        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(infinite_search_model))
        r_loop = client.post("/api/agent/chat", json={"message": "无限循环测试"})
        assert r_loop.status_code == 200, r_loop.text
        loop_body = r_loop.json()
        assert loop_body["interrupted"] is True
        assert "上限" in loop_body["error_detail"]
        assert len(loop_body["message"]["trace"]) >= 1
        assert loop_calls["count"] <= 4
        saved_loop = client.get(f"/api/agent/sessions/{loop_body['session']['id']}").json()
        assert len(saved_loop["messages"]) == 2
        assert len(saved_loop["messages"][1]["trace"]) == len(loop_body["message"]["trace"])


def test_read_paper_sections_finds_later_blocks_and_unparsed_pdf_native_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        # Build a long web document where the evaluation section is well past the first 15 blocks.
        intro_blocks = "".join(
            f"<p>Introduction paragraph {i} about background.</p>" for i in range(20)
        )
        eval_html = (
            f"<article><h1>Self-Improving Memory</h1>{intro_blocks}"
            "<h2>Section 5: Memory Evaluation Benchmark</h2>"
            "<p>Our evaluation task tests long-horizon self-improvement memory with 3 strict ablations "
            "and leakage-free held-out splits.</p></article>"
        )
        res = client.post(
            "/api/web/import-content",
            json={
                "format": "html",
                "title": "Self-Improving Memory Paper",
                "origin_url": "https://example.org/sim-memory",
                "content": eval_html,
            },
        )
        assert res.status_code == 201, res.text
        paper_id = res.json()["id"]

        captured_tool_returns: list[dict] = []

        def deep_read_model(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="read_paper_sections",
                            args={
                                "paper_id": paper_id,
                                "query": "evaluation benchmark ablation leakage",
                            },
                        )
                    ]
                )
            captured_tool_returns.append(tool_returns[-1].content)
            return ModelResponse(parts=[TextPart(content="已定位到 Section 5 的实验评测细节。")])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(deep_read_model))
        chat_res = client.post(
            "/api/agent/chat",
            json={
                "message": "这篇论文的测试任务严谨吗？",
                "current_paper_id": paper_id,
            },
        )
        assert chat_res.status_code == 200, chat_res.text
        assert len(captured_tool_returns) == 1
        payload = captured_tool_returns[0]
        assert payload["text_source"] == "web_snapshot"
        assert payload["total_sections"] >= 22
        assert payload["matched_total"] >= 1
        assert any("leakage-free held-out splits" in sec["text"] for sec in payload["sections"])

        # Also verify direct helper fallback on an unparsed PDF using pypdf.
        from pypdf import PdfWriter

        from xuntu.agent.tools_library import _load_paper_sections_corpus

        pdf_dir = data / "unparsed_pdf_1"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with (pdf_dir / "source.pdf").open("wb") as fh:
            writer.write(fh)
        sections, source_kind, total_pages = _load_paper_sections_corpus(
            data, {"id": "unparsed_pdf_1", "media_kind": "pdf", "state": "uploaded"}
        )
        assert source_kind == "none"
        assert total_pages == 1
        assert sections == []
