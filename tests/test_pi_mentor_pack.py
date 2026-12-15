"""Offline unit and integration tests for Workstream 3: 「寻之 · PI 导师精读」 skill pack."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from xuntu import main
from xuntu.agent.pi_agent import _BASE_INSTRUCTIONS, build_default_registry
from xuntu.agent.tools_pi_mentor import PI_MENTOR_PACK


def _setup_isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)
    return data


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_multipage_text_pdf(pages_lines: list[list[str]]) -> bytes:
    """Create a valid deterministic multi-page PDF with extractable Helvetica text and vector boxes."""
    parts: list[bytes] = [b"%PDF-1.4\n"]
    offsets: list[int] = []

    def add_obj(body: bytes) -> int:
        offsets.append(sum(len(p) for p in parts))
        idx = len(offsets)
        parts.append(f"{idx} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
        return idx

    n_pages = len(pages_lines)
    font_obj_id = 3 + n_pages
    first_content_id = font_obj_id + 1
    kids_refs = " ".join(f"{3 + i} 0 R" for i in range(n_pages))

    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")  # 1
    add_obj(f"<< /Type /Pages /Kids [{kids_refs}] /Count {n_pages} >>".encode("ascii"))  # 2

    for i in range(n_pages):
        content_id = first_content_id + i
        add_obj(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_obj_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )

    add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    for lines in pages_lines:
        ops = ["0.5 w", "72 420 240 160 re S", "BT", "/F1 11 Tf", "72 720 Td"]
        for idx, line in enumerate(lines):
            if idx > 0:
                ops.append("0 -22 Td")
            ops.append(f"({_pdf_escape(line)}) Tj")
        ops.append("ET")
        stream_bytes = ("\n".join(ops) + "\n").encode("latin-1")
        add_obj(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream"
        )

    xref_pos = sum(len(p) for p in parts)
    parts.append(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        parts.append(f"{off:010d} 00000 n \n".encode("ascii"))
    parts.append(
        f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return b"".join(parts)


def _upload_pdf(client: TestClient, filename: str, pages_lines: list[list[str]]) -> dict[str, Any]:
    pdf_bytes = _build_multipage_text_pdf(pages_lines)
    res = client.post(
        f"/api/papers/upload?filename={filename}",
        content=pdf_bytes,
        headers={"Content-Type": "application/pdf"},
    )
    assert res.status_code == 202, res.text
    return res.json()


def test_pi_mentor_pack_registration_and_branding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_isolated_app(tmp_path, monkeypatch)

    registry = build_default_registry()
    pack_by_id = {p.pack_id: p for p in registry.packs()}
    assert "pi_mentor" in pack_by_id
    pack = pack_by_id["pi_mentor"]
    assert pack is PI_MENTOR_PACK
    assert pack.title == "PI 导师精读与审稿"
    assert pack.tool_names == (
        "audit_paper_rigor",
        "compare_papers_methodology",
        "propose_build_object_canvas",
    )
    assert pack.action_types == ("build_object_canvas",)

    assert "「寻之」" in _BASE_INSTRUCTIONS
    assert "audit_paper_rigor" in _BASE_INSTRUCTIONS
    assert "propose_build_object_canvas" in _BASE_INSTRUCTIONS
    assert "LaTeX" in _BASE_INSTRUCTIONS

    with TestClient(main.app) as client:
        caps = client.get("/api/agent/capabilities")
        assert caps.status_code == 200
        mentor_cap = next(p for p in caps.json()["packs"] if p["pack_id"] == "pi_mentor")
        assert mentor_cap["tool_names"] == [
            "audit_paper_rigor",
            "compare_papers_methodology",
            "propose_build_object_canvas",
        ]
        assert mentor_cap["action_types"] == ["build_object_canvas"]


def test_audit_paper_rigor_on_unparsed_pdf_and_parsed_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        paper = _upload_pdf(
            client,
            "self_improving_memory.pdf",
            [
                [
                    "Self-Improving Episodic Memory for Long-Horizon Agents",
                    "Abstract: We propose a hierarchical self-improvement memory module.",
                ],
                [
                    "Section 4 Experimental Setup and Benchmark Tasks",
                    "We evaluate on 500 long-horizon episodes with strict held-out test splits",
                    "to prevent data leakage, measuring Pass@1 accuracy across 12 turns.",
                    "Figure 2: Self-improvement memory write-and-prune architecture.",
                ],
                [
                    "Section 5 Baselines, Ablations, and Limitations",
                    "Table 1: Ablation study showing w/o memory pruning drops accuracy by 12.4%.",
                    "Baseline comparison against ReAct and Reflexion under identical token budgets.",
                    "Limitation: All experiments use a single random seed without variance error bars.",
                ],
            ],
        )
        pid = paper["id"]

        # Add a user highlight/comment on page 3 and a custom boxed figure on page 2.
        initial_ann = client.get(f"/api/papers/{pid}/pdf-annotations").json()
        ann_save = client.put(
            f"/api/papers/{pid}/pdf-annotations",
            json={
                "revision": initial_ann["revision"],
                "document": {
                    **initial_ann["document"],
                    "annotations": [
                        {
                            "id": "ann-seed-risk",
                            "type": "highlight",
                            "sortIndex": "00002|00001",
                            "color": "#ffd400",
                            "text": "single random seed without variance error bars",
                            "comment": "审稿重点：单 seed 可能高估 12.4% 的消融增益",
                            "position": {
                                "pageIndex": 2,
                                "rects": [[72.0, 620.0, 380.0, 640.0]],
                            },
                        }
                    ],
                    "entities": [
                        {
                            "annotation_id": "ann-seed-risk",
                            "target_id": "ann-seed-risk",
                        }
                    ],
                },
            },
        )
        assert ann_save.status_code == 200, ann_save.text

        custom_fig = client.post(
            f"/api/papers/{pid}/materials-curation",
            json={
                "id": "custom-fig-2",
                "kind": "figure",
                "label": "Figure 2",
                "title": "Self-improvement memory write-and-prune architecture",
                "page": 2,
                "rect": [72.0, 420.0, 312.0, 580.0],
            },
        )
        assert custom_fig.status_code == 201, custom_fig.text

        captured_dossiers: list[dict[str, Any]] = []

        def rigor_model(messages, _info: AgentInfo):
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
                            tool_name="audit_paper_rigor",
                            args={
                                "paper_id": pid,
                                "focus_question": "self-improvement memory 测试任务严谨吗？",
                            },
                        )
                    ]
                )
            captured_dossiers.append(tool_returns[-1].content)
            return ModelResponse(
                parts=[
                    TextPart(
                        content=(
                            "### 寻之 · PI 导师审稿研判\n\n"
                            "| 审稿维度 | 原文实证依据 [p.X] | PI 审稿研判 |\n"
                            "| --- | --- | --- |\n"
                            "| 测试隔离 | 500 episodes, held-out splits [p.2] | 防泄漏协议明确，但未说明分布外泛化 |\n"
                            "| 统计显著性 | single random seed [p.3] | 缺乏多 seed 方差控制 |"
                        )
                    )
                ]
            )

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(rigor_model))

        # 1) Unparsed PDF audit (uses pypdf native fallback in a single tool call).
        res_unparsed = client.post(
            "/api/agent/chat",
            json={
                "message": "这篇论文的 self-improvement memory 测试任务严谨吗？",
                "current_paper_id": pid,
            },
        )
        assert res_unparsed.status_code == 200, res_unparsed.text
        msg = res_unparsed.json()["message"]
        assert len(msg["trace"]) == 1
        assert msg["trace"][0]["tool_name"] == "audit_paper_rigor"
        assert msg["trace"][0]["label"] == "PI 导师级实验严谨性核查"
        assert len(msg["cited_papers"]) == 1
        assert msg["cited_papers"][0]["id"] == pid
        assert msg["cited_papers"][0]["page"] in {2, 3}

        dossier = captured_dossiers[-1]
        assert dossier["rigor_signals"]["text_source"] == "pdf_native"
        assert dossier["rigor_signals"]["total_pages"] == 3
        assert dossier["rigor_signals"]["mentions_split_or_leakage_control"] is True
        assert dossier["rigor_signals"]["mentions_seed_or_variance"] is True
        assert any(
            item["page"] == 2 and "held-out" in item["excerpt"]
            for item in dossier["setup_and_tasks"]
        )
        assert any(
            item["page"] == 3 and "12.4%" in item["excerpt"]
            for item in dossier["baselines_and_ablations"]
        )
        assert any(
            item["page"] == 3 and "single random seed" in item["excerpt"]
            for item in dossier["limitations_and_threats"]
        )
        assert len(dossier["reader_annotations"]) == 1
        assert dossier["reader_annotations"][0]["page"] == 3
        assert "单 seed" in dossier["reader_annotations"][0]["comment"]
        assert (
            "审稿维度 | 原文实证依据 [p.X] | PI 审稿研判"
            in dossier["pi_review_rubric"]["required_markdown_table"]
        )

        fig2 = next(m for m in dossier["visual_materials"] if m["material_id"] == "custom-fig-2")
        assert fig2["page"] == 2
        assert fig2["crop_url"].startswith(f"/api/papers/{pid}/pdf-crop?")
        # Verify the generated local crop URL actually renders a real PNG from the backend!
        crop_resp = client.get(fig2["crop_url"])
        assert crop_resp.status_code == 200
        assert crop_resp.headers["content-type"] == "image/png"

        # 2) Parsed PDF blocks audit (`document.json` present with normalized top-left bboxes).
        parsed_blocks = [
            {
                "id": "blk-setup-1",
                "type": "text",
                "page": 2,
                "text": "Benchmark setup: 1,200 multi-turn episodes on SWE-Memory with strict train/test split.",
            },
            {
                "id": "blk-tbl-1",
                "type": "table",
                "page": 3,
                "label": "Table 2",
                "caption": "Table 2: Full ablation across memory compression ratios.",
                "text": "Full: 68.2% | w/o Episodic Graph: 54.1% (-14.1%)",
                "bbox": [0.1, 0.25, 0.85, 0.55],
            },
            {
                "id": "blk-eq-1",
                "type": "equation",
                "page": 2,
                "latex": r"\mathcal{L}_{mem} = \mathbb{E}[\|z_t - \hat{z}_t\|_2^2]",
                "bbox": [0.15, 0.6, 0.75, 0.68],
            },
            {
                "id": "blk-lim-1",
                "type": "text",
                "page": 3,
                "text": "Limitations: High retrieval latency when episodic graph exceeds 50k nodes.",
            },
        ]
        (data / pid / "document.json").write_text(
            json.dumps(parsed_blocks, ensure_ascii=False), encoding="utf-8"
        )

        res_parsed = client.post(
            "/api/agent/chat",
            json={"message": "再核查解析后的消融表与公式", "current_paper_id": pid},
        )
        assert res_parsed.status_code == 200, res_parsed.text
        parsed_dossier = captured_dossiers[-1]
        assert parsed_dossier["rigor_signals"]["text_source"] == "parsed_blocks"
        assert any("SWE-Memory" in s["excerpt"] for s in parsed_dossier["setup_and_tasks"])
        assert any("-14.1%" in s["excerpt"] for s in parsed_dossier["baselines_and_ablations"])
        tbl2 = next(
            m for m in parsed_dossier["visual_materials"] if m["material_id"] == "blk-tbl-1"
        )
        assert tbl2["kind"] == "table"
        assert tbl2["page"] == 3
        assert tbl2["crop_url"].startswith(f"/api/papers/{pid}/pdf-crop?")


def test_compare_papers_methodology_and_validation_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        pdf_early = _upload_pdf(
            client,
            "reflexion_2023.pdf",
            [
                [
                    "Verbal Reinforcement Memory (2023)",
                    "Method: Appends verbal failure reflections into a sliding prompt buffer.",
                ],
                [
                    "Evaluation benchmark: AlfWorld 134 tasks; accuracy reaches 74.0%.",
                    "Limitation: Context window overflows after 5 trials.",
                ],
            ],
        )
        web_late = client.post(
            "/api/web/import-content",
            json={
                "format": "html",
                "title": "Structured Graph Memory Agents",
                "origin_url": "https://example.org/graph-memory-2025",
                "content": (
                    "<article><h1>Structured Graph Memory</h1>"
                    "<p>Method: Compresses trajectories into typed entity-relation subgraphs.</p>"
                    "<table><caption>Table 1: AlfWorld &amp; WebArena comparison</caption>"
                    "<tr><th>Method</th><th>AlfWorld</th></tr>"
                    "<tr><td>GraphMem</td><td>88.5%</td></tr></table>"
                    "<p>Limitation: Requires schema extraction LLM calls at every episode boundary.</p>"
                    "</article>"
                ),
            },
        ).json()

        # Assign explicit years in SQLite paper payloads to verify chronological ordering.
        with closing(sqlite3.connect(tmp_path / "data" / "xuntu.sqlite3")) as db, db:
            for pid, yr in ((pdf_early["id"], 2023), (web_late["id"], 2025)):
                row = db.execute("SELECT payload FROM papers WHERE id = ?", (pid,)).fetchone()
                payload = json.loads(row[0])
                payload["year"] = yr
                db.execute(
                    "UPDATE papers SET payload = ? WHERE id = ?",
                    (json.dumps(payload, ensure_ascii=False), pid),
                )

        captured_returns: list[dict[str, Any]] = []

        def compare_model(messages, _info: AgentInfo):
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
                            tool_name="compare_papers_methodology",
                            args={"paper_ids": [pdf_early["id"]]},
                        ),
                        ToolCallPart(
                            tool_name="compare_papers_methodology",
                            args={
                                "paper_ids": [web_late["id"], pdf_early["id"]],
                                "focus_dimension": "memory compression vs context overflow",
                            },
                        ),
                    ]
                )
            captured_returns.extend(p.content for p in tool_returns)
            return ModelResponse(parts=[TextPart(content="已完成两代记忆架构的方法演进对比。")])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(compare_model))
        res = client.post("/api/agent/chat", json={"message": "对比这两篇记忆论文的方法演进"})
        assert res.status_code == 200, res.text
        msg = res.json()["message"]

        assert len(captured_returns) == 2
        assert "error" in captured_returns[0]
        comp = captured_returns[1]
        assert comp["paper_count"] == 2
        # Sorted chronologically: 2023 first, 2025 second.
        assert [p["paper_id"] for p in comp["chronological_papers"]] == [
            pdf_early["id"],
            web_late["id"],
        ]
        assert comp["chronological_papers"][0]["text_source"] == "pdf_native"
        assert comp["chronological_papers"][1]["text_source"] == "web_snapshot"
        assert len(comp["chronological_papers"][1]["detected_tables"]) == 1
        assert "gap_questions" in comp["research_gap_synthesis_prompts"]

        cited_ids = {c["id"] for c in msg["cited_papers"]}
        assert cited_ids == {pdf_early["id"], web_late["id"]}


def test_propose_build_object_canvas_preview_confirm_merge_and_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _setup_isolated_app(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        paper = _upload_pdf(
            client,
            "canvas_target.pdf",
            [
                ["Page 1: Problem formulation and core objective."],
                ["Page 2: Figure 1 System Overview and main theorem."],
                ["Page 3: Ablation results and boundary assumptions."],
            ],
        )
        pid = paper["id"]

        # Register a real custom material on page 2 so material nodes auto-enrich crop imageSrc.
        c_res = client.post(
            f"/api/papers/{pid}/materials-curation",
            json={
                "id": "fig-sys-1",
                "kind": "figure",
                "label": "Figure 1",
                "title": "System Overview",
                "page": 2,
                "rect": [80.0, 410.0, 320.0, 590.0],
            },
        )
        assert c_res.status_code == 201, c_res.text

        turn_state = {"step": 0}

        def canvas_model(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if turn_state["step"] == 0:
                if not tool_returns:
                    return ModelResponse(
                        parts=[
                            # 1) Out-of-range page (p.9 on 3-page PDF) must be rejected cleanly.
                            ToolCallPart(
                                tool_name="propose_build_object_canvas",
                                args={
                                    "paper_id": pid,
                                    "proposal_title": "越界页码测试",
                                    "nodes": [
                                        {
                                            "id": "bad_node",
                                            "kind": "note",
                                            "title": "Out of range",
                                            "markdown": "Invalid page",
                                            "page": 9,
                                        }
                                    ],
                                    "edges": [],
                                },
                            ),
                            # 2) Valid initial proposal with omitted x/y & auto crop enrichment.
                            ToolCallPart(
                                tool_name="propose_build_object_canvas",
                                args={
                                    "paper_id": pid,
                                    "proposal_title": "构建《系统概览与消融边界》白板",
                                    "mode": "merge",
                                    "nodes": [
                                        {
                                            "id": "mat_fig1",
                                            "kind": "material",
                                            "title": "Figure 1: System Overview",
                                            "markdown": "双阶段记忆检索与裁剪流程",
                                            "page": 2,
                                            "quote": "Figure 1 System Overview",
                                            "material_kind": "figure",
                                            "color": "violet",
                                        },
                                        {
                                            "id": "note_core",
                                            "kind": "note",
                                            "title": "核心方法主张",
                                            "markdown": "通过子图裁剪降低复杂度 $O(N \\log N)$",
                                            "page": 1,
                                            "quote": "Problem formulation and core objective.",
                                            "color": "teal",
                                        },
                                        {
                                            "id": "note_limit",
                                            "kind": "note",
                                            "title": "外推边界隐患",
                                            "markdown": "高并发写冲突下是否存在一致性退化？",
                                            "page": 3,
                                            "quote": "Ablation results and boundary assumptions.",
                                            "color": "amber",
                                        },
                                    ],
                                    "edges": [
                                        {
                                            "from_id": "mat_fig1",
                                            "to_id": "note_core",
                                            "kind": "illustrates",
                                            "label": "架构图解",
                                        },
                                        {
                                            "from_id": "note_limit",
                                            "to_id": "note_core",
                                            "kind": "limits",
                                            "label": "适用前提",
                                        },
                                    ],
                                },
                            ),
                        ]
                    )
                turn_state["step"] = 1
                return ModelResponse(parts=[TextPart(content="已生成初始白板关系图提案，请确认。")])

            if turn_state["step"] == 1:
                if not tool_returns:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name="propose_build_object_canvas",
                                args={
                                    "paper_id": pid,
                                    "proposal_title": "增量补充审稿追问节点",
                                    "mode": "merge",
                                    "nodes": [
                                        {
                                            "id": "note_followup",
                                            "kind": "note",
                                            "title": "补充消融追问",
                                            "markdown": "如果去掉重排模块性能下降多少？",
                                            "page": 3,
                                            "color": "rose",
                                        }
                                    ],
                                    "edges": [
                                        {
                                            "from_id": "note_followup",
                                            "to_id": "note_core",
                                            "kind": "questions",
                                            "label": "追问消融",
                                        }
                                    ],
                                },
                            )
                        ]
                    )
                turn_state["step"] = 2
                return ModelResponse(parts=[TextPart(content="已生成增量合并白板提案。")])

            if not tool_returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="propose_build_object_canvas",
                            args={
                                "paper_id": pid,
                                "proposal_title": "精简重排白板",
                                "mode": "replace",
                                "nodes": [
                                    {
                                        "id": "clean_1",
                                        "kind": "note",
                                        "title": "精简总结卡片",
                                        "markdown": "最终结论归纳",
                                        "page": 1,
                                        "x": 120.0,
                                        "y": 90.0,
                                    }
                                ],
                                "edges": [],
                            },
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart(content="已生成覆盖重建白板提案。")])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(canvas_model))

        # Step 1: Preview proposal -> verify error trace on out-of-range page + pending valid proposal.
        r1 = client.post(
            "/api/agent/chat",
            json={
                "message": "帮我把这篇论文的笔记和 Figure 1 整理成白板关系图",
                "current_paper_id": pid,
            },
        )
        assert r1.status_code == 200, r1.text
        sid = r1.json()["session"]["id"]
        msg1 = r1.json()["message"]
        assert any(
            t["tool_name"] == "propose_build_object_canvas" and t["status"] == "error"
            for t in msg1["trace"]
        )
        assert len(msg1["proposals"]) == 1
        prop1 = msg1["proposals"][0]
        assert prop1["action_type"] == "build_object_canvas"
        assert prop1["status"] == "pending"

        # Preview isolation: material_overviews MUST NOT exist before explicit confirmation!
        guide_before = client.get(f"/api/papers/{pid}/reading-guide").json()
        assert guide_before["exists"] is False

        # Inspect auto-computed columns & enriched crop imageSrc in proposal payload.
        nodes_by_id = {n["id"]: n for n in prop1["payload"]["nodes"]}
        assert nodes_by_id["mat_fig1"]["x"] == 40.0
        assert nodes_by_id["note_core"]["x"] == 380.0
        assert nodes_by_id["note_limit"]["x"] == 720.0
        assert nodes_by_id["mat_fig1"]["materialKind"] == "figure"
        assert nodes_by_id["mat_fig1"]["imageSrc"].startswith(f"/api/papers/{pid}/pdf-crop?")
        assert nodes_by_id["mat_fig1"]["source"] == {
            "page": 2,
            "quote": "Figure 1 System Overview",
            "kind": "figure",
        }

        # Confirm proposal 1 -> persists valid ReadingGuide + ObjectCanvasState in material_overviews.
        c1 = client.post(f"/api/agent/proposals/{prop1['proposal_id']}/confirm")
        assert c1.status_code == 200, c1.text
        c1_body = c1.json()
        assert c1_body["papers_changed"] is False
        assert c1_body["proposal"]["status"] == "executed"
        assert c1_body["proposal"]["result"]["paper_id"] == pid
        assert c1_body["proposal"]["result"]["node_count"] == 3
        assert c1_body["proposal"]["result"]["edge_count"] == 2

        guide_after_1 = client.get(f"/api/papers/{pid}/reading-guide").json()
        assert guide_after_1["exists"] is True
        assert guide_after_1["version"] == 1
        g1 = guide_after_1["guide"]
        assert g1["version"] == 1
        assert g1["example"] is False
        assert g1["framework"] == {"problem": "", "gap": "", "approach": "", "contribution": ""}
        canvas1 = g1["objectCanvas"]
        assert canvas1["version"] == 1
        assert len(canvas1["nodes"]) == 3
        assert len(canvas1["edges"]) == 2
        assert {e["fromNode"] for e in canvas1["edges"]} == {"mat_fig1", "note_limit"}
        assert all(e["toNode"] == "note_core" for e in canvas1["edges"])

        # Step 2: Merge onto existing canvas (also links new node to existing `note_core`).
        r2 = client.post(
            "/api/agent/chat",
            json={
                "session_id": sid,
                "message": "再补充一个消融追问卡片合并到白板",
                "current_paper_id": pid,
            },
        )
        assert r2.status_code == 200, r2.text
        prop2 = r2.json()["message"]["proposals"][0]
        c2 = client.post(f"/api/agent/proposals/{prop2['proposal_id']}/confirm")
        assert c2.status_code == 200, c2.text
        assert c2.json()["proposal"]["result"]["node_count"] == 4
        assert c2.json()["proposal"]["result"]["edge_count"] == 3

        guide_after_2 = client.get(f"/api/papers/{pid}/reading-guide").json()
        assert guide_after_2["version"] == 2
        canvas2 = guide_after_2["guide"]["objectCanvas"]
        assert len(canvas2["nodes"]) == 4
        followup_node = next(n for n in canvas2["nodes"] if n["id"] == "note_followup")
        limit_node = next(n for n in canvas2["nodes"] if n["id"] == "note_limit")
        assert followup_node["x"] == 720.0
        assert followup_node["y"] > limit_node["y"]

        # Step 3: Replace mode cleanly replaces objectCanvas while preserving material_overviews row.
        r3 = client.post(
            "/api/agent/chat",
            json={"session_id": sid, "message": "用精简卡片替换整个白板", "current_paper_id": pid},
        )
        assert r3.status_code == 200, r3.text
        prop3 = r3.json()["message"]["proposals"][0]
        c3 = client.post(f"/api/agent/proposals/{prop3['proposal_id']}/confirm")
        assert c3.status_code == 200, c3.text
        assert c3.json()["proposal"]["result"]["node_count"] == 1
        assert c3.json()["proposal"]["result"]["edge_count"] == 0

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            ov = db.execute(
                "SELECT version, guide_json FROM material_overviews WHERE material_id = ?",
                (pid,),
            ).fetchone()
        assert ov is not None
        assert int(ov[0]) == 3
        saved_canvas = json.loads(ov[1])["objectCanvas"]
        assert [n["id"] for n in saved_canvas["nodes"]] == ["clean_1"]
        assert saved_canvas["edges"] == []
