"""Tests for multi-paper chronological comparison matrix, grounded AI synthesis, PI Agent tool, and export."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pypdf import PdfWriter

from xuntu import main
from xuntu.core.settings import RuntimeSettings, SettingsStore
from xuntu.knowledge import multi_paper as mp
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.paper_store import PaperStore


def _setup_two_papers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)

    main.init_db()
    store = PaperStore(data, main.connect)

    p1_pdf = tmp_path / "older.pdf"
    p2_pdf = tmp_path / "newer.pdf"
    for idx, path in enumerate((p1_pdf, p2_pdf)):
        w = PdfWriter()
        for _ in range(5 + idx):
            w.add_blank_page(width=600 + idx * 10, height=800)
        w.write(path)

    older = store.import_snapshot(
        p1_pdf,
        {
            "title": "Diffusion Models for Precipitation Nowcasting",
            "authors": ["Alice Chen", "Bob Li"],
            "author": "Alice Chen; Bob Li",
            "year": "2023",
            "venue": "Nature",
            "doi": "10.1000/rain.2023",
            "citation_key": "chen2023diffusion",
            "abstract": "Conditional score-based diffusion improves 90-minute radar nowcasting.",
            "filename": "older.pdf",
        },
    )
    newer = store.import_snapshot(
        p2_pdf,
        {
            "title": "Physics-Informed Motion Guided Multi-Modal Diffusion",
            "authors": ["Carol Zhang"],
            "author": "Carol Zhang",
            "year": "2025",
            "venue": "NeurIPS",
            "doi": "10.1000/pimm.2025",
            "citation_key": "zhang2025physics",
            "abstract": "Advection-diffusion motion priors extend lead time to 3 hours.",
            "filename": "newer.pdf",
        },
    )

    wb = WorkbenchStore(connect=main.connect, data_root=lambda: data)
    wb.save_reading_guide(
        older,
        base_version=0,
        guide={
            "version": 1,
            "sourceSha256": older["sha256"],
            "example": False,
            "framework": {
                "problem": "强对流短临降水空间模糊",
                "gap": "确定性模型过度平滑",
                "approach": "条件扩散生成模型",
                "contribution": "提升雷达极端回波锐度",
            },
            "frameworkChecks": {
                "premises": {"text": "依赖高频雷达连续观测", "attribution": "paper"},
                "boundaries": {"text": "90 分钟后物理演化发散", "attribution": "paper"},
                "alternatives": {"text": "", "attribution": "question"},
                "tests": {"text": "", "attribution": "question"},
            },
            "frameworkComparisons": [],
            "argumentNotes": [],
            "inbox": [],
            "recall": "",
            "claims": [
                {
                    "id": "c-older",
                    "title": "条件扩散减轻模糊",
                    "statement": "在 60-90 分钟内保留极端回波峰值。",
                    "source": {
                        "page": 4,
                        "quote": "CSI-4 at 90 min outperforms deterministic UNet.",
                    },
                    "detail": "",
                    "question": "",
                    "formula": "",
                    "reflection": "",
                    "relations": [],
                }
            ],
            "sources": {},
        },
    )

    # Give newer paper an unparsed PDF highlight in pdf_annotations.json
    ann_dir = data / newer["id"] / "data"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "pdf_annotations.json").write_text(
        json.dumps(
            {
                "schema_version": "pdf-1.1",
                "source_sha256": newer["sha256"],
                "annotations": [
                    {
                        "id": "hl-newer-1",
                        "type": "highlight",
                        "text": "Joint advection-diffusion prior extends skillful forecast to 180 minutes.",
                        "comment": "物理先验突破 3 小时边界",
                        "position": {"pageIndex": 2, "rects": [[50.0, 500.0, 400.0, 530.0]]},
                    }
                ],
                "entities": [],
            }
        ),
        encoding="utf-8",
    )
    return data, older, newer


def test_deterministic_comparison_matrix_chronological_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data, older, newer = _setup_two_papers(tmp_path, monkeypatch)

    with closing(main.connect()) as db:
        with pytest.raises(mp.MultiPaperComparisonError, match="2 至 20 篇"):
            mp.build_comparison_matrix(db, data, [older["id"]])

        # Pass newer first -> result MUST be sorted chronologically (2023 before 2025).
        matrix = mp.build_comparison_matrix(
            db,
            data,
            [newer["id"], older["id"]],
            focus="物理先验对比",
        )
        assert [row["year"] for row in matrix["rows"]] == ["2023", "2025"]
        assert matrix["rows"][0]["citation_key"] == "chen2023diffusion"
        assert matrix["rows"][1]["citation_key"] == "zhang2025physics"
        assert "条件扩散" in matrix["rows"][0]["cells"]["approach"]["summary"]
        assert matrix["rows"][0]["cells"]["claims_evidence"]["evidence_refs"][0]["page"] == 4
        assert (
            "物理先验突破" in matrix["rows"][1]["cells"]["claims_evidence"]["summary"]
            or "180 minutes" in matrix["rows"][1]["cells"]["claims_evidence"]["summary"]
        )
        assert matrix["rows"][1]["cells"]["claims_evidence"]["evidence_refs"][0]["page"] == 3


def test_ai_synthesis_strips_invalid_or_cross_paper_evidence_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data, older, newer = _setup_two_papers(tmp_path, monkeypatch)

    with closing(main.connect()) as db:
        pool = mp._collect_verified_evidence_pool(db, data, [older, newer])
        older_ref = next(item["ref_id"] for item in pool if item["paper_id"] == older["id"])
        newer_ref = next(item["ref_id"] for item in pool if item["paper_id"] == newer["id"])

        fake_out = mp.SynthesizedComparisonOutput(
            custom_columns=[mp.SynthesizedColumnSpec(key="forecast_horizon", label="有效预报时效")],
            cells=[
                mp.SynthesizedCellItem(
                    paper_id=older["id"],
                    column_key="forecast_horizon",
                    summary="有效预报可达 90 分钟 [p.4]",
                    # Include a valid ref for older PLUS a cross-paper newer_ref and bogus 9999!
                    evidence_ref_ids=[older_ref, newer_ref, 9999],
                ),
                mp.SynthesizedCellItem(
                    paper_id=newer["id"],
                    column_key="forecast_horizon",
                    summary="有效预报延长至 180 分钟 [p.3]",
                    evidence_ref_ids=[newer_ref],
                ),
            ],
            synthesis_markdown="从 [chen2023diffusion] 到 [zhang2025physics] 将物理引导扩展至 3 小时。",
        )
        fake_model = FunctionModel(
            lambda messages, info: ModelResponse(parts=[TextPart(fake_out.model_dump_json())])
        )
        synthesized = mp.synthesize_comparison_matrix(
            db,
            data,
            {},
            [newer["id"], older["id"]],
            focus="有效时效演变",
            model_override=fake_model,
        )
        assert any(col["key"] == "forecast_horizon" for col in synthesized["columns"])
        older_cell = synthesized["rows"][0]["cells"]["forecast_horizon"]
        # Cross-paper ref_id and 9999 MUST be stripped; only older_ref remains!
        assert len(older_cell["evidence_refs"]) == 1
        assert older_cell["evidence_refs"][0]["paper_id"] == older["id"]


def test_comparison_http_crud_export_and_pi_agent_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data, older, newer = _setup_two_papers(tmp_path, monkeypatch)

    with TestClient(main.app) as client:
        created = client.post(
            "/api/comparisons",
            json={"paper_ids": [newer["id"], older["id"]], "title": "降水扩散方法演变"},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        cid = body["id"]
        assert body["paper_ids"] == [older["id"], newer["id"]]

        listed = client.get("/api/comparisons")
        assert listed.status_code == 200
        assert len(listed.json()["items"]) == 1

        fetched = client.get(f"/api/comparisons/{cid}")
        assert fetched.status_code == 200
        assert fetched.json()["title"] == "降水扩散方法演变"

        exported = client.get(f"/api/comparisons/{cid}/export")
        assert exported.status_code == 200
        md = exported.text
        assert "# 降水扩散方法演变" in md
        assert "@article{chen2023diffusion" in md
        assert "@inproceedings{zhang2025physics" in md

        # Exercise PI Agent `compare_local_papers` tool via FunctionModel
        agent_turns = {"n": 0}

        def scripted_agent(messages, info: AgentInfo):
            agent_turns["n"] += 1
            if agent_turns["n"] == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="compare_local_papers",
                            args={"paper_ids": [older["id"], newer["id"]], "focus": "预报时效"},
                            tool_call_id="cmp-1",
                        )
                    ]
                )
            return ModelResponse(
                parts=[TextPart("已完成跨文献对比：zhang2025physics 将预报窗口扩展至 3 小时。")]
            )

        # Configure a model profile so /api/agent/chat guard passes, while _model_override runs scripted_agent.
        cur = SettingsStore(main.connect).read()
        with closing(main.connect()) as db, db:
            updated_settings = RuntimeSettings(
                parser_mode="local_vlm",
                vlm_provider="openai_compatible",
                vlm_url="http://127.0.0.1:11434/v1",
                vlm_model="qwen2.5vl:7b",
            )
            db.execute(
                "UPDATE application_settings SET version = ?, value = ? WHERE id = 1",
                (cur["version"] + 1, updated_settings.model_dump_json()),
            )
        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(scripted_agent))

        chat = client.post(
            "/api/agent/chat",
            json={"message": "帮我对比这两篇降水扩散论文"},
        )
        assert chat.status_code == 200, chat.text
        msg = chat.json()["message"]
        assert any(t["tool_name"] == "compare_local_papers" for t in msg["trace"])
        cited_ids = {c["id"] for c in msg["cited_papers"]}
        assert cited_ids == {older["id"], newer["id"]}

        deleted = client.delete(f"/api/comparisons/{cid}")
        assert deleted.status_code == 200
        assert client.get(f"/api/comparisons/{cid}").status_code == 404
