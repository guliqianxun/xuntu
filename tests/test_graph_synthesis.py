import hashlib
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pypdf import PdfWriter

from xuntu.core.settings import RuntimeSettings, SettingsStore
from xuntu.knowledge.graph_synthesis import (
    GraphSynthesisError,
    SynthesizedClaim,
    SynthesizedFramework,
    SynthesizedGraphOutput,
    SynthesizedInboxItem,
    SynthesizedNote,
    SynthesizedRelation,
    load_synthesis_sources,
    merge_synthesis_into_guide,
    synthesize_reading_guide,
)
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.paper_store import PaperStore
from xuntu.parsing.source_builder import PageBlock, ParsedPage, build_canonical_artifacts
from xuntu.reader.paper_reader import create_paper_reader_router


def _setup_parsed_pdf(tmp_path):
    def connect():
        db = sqlite3.connect(tmp_path / "xuntu.sqlite3")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="local_vlm",
                vlm_provider="openai_compatible",
                vlm_url="http://127.0.0.1:11434/v1",
                vlm_model="qwen2.5vl:7b",
            ),
        )
        WorkbenchStore.initialize(db)

    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    pdf_path = tmp_path / "paper.pdf"
    writer.write(pdf_path)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        pdf_path, {"title": "Physics Paper", "filename": "paper.pdf"}
    )

    chunks, raw_structure = build_canonical_artifacts(
        pages=[
            ParsedPage(
                index=0,
                width=600.0,
                height=800.0,
                blocks=[
                    PageBlock(
                        text="We propose PiMMNet using the advection-diffusion equation.",
                        kind="paragraph",
                        bbox={"x0": 60.0, "y0": 80.0, "x1": 540.0, "y1": 160.0},
                    ),
                    PageBlock(
                        text=r"\frac{\partial x}{\partial t} = -(v \cdot \nabla)x + s",
                        kind="equation",
                        bbox={"x0": 120.0, "y0": 400.0, "x1": 480.0, "y1": 460.0},
                    ),
                ],
            )
        ],
        source_sha256=paper["sha256"],
        source_name="paper.pdf",
        parser="pydantic-ai:test",
        config={},
        parser_metadata={},
        duration_ms=10,
    )
    structure = json.loads(raw_structure)
    chunk_sha = hashlib.sha256(chunks).hexdigest()
    struct_sha = hashlib.sha256(raw_structure).hexdigest()
    chunk_name = f"metrail-{chunk_sha}.jsonl"
    struct_name = f"structure-{structure['snapshot_id']}.json"
    pdir = tmp_path / paper["id"]
    (pdir / chunk_name).write_bytes(chunks)
    (pdir / struct_name).write_bytes(raw_structure)

    paper.update(
        state="ready",
        parser_provider="local_vlm",
        parse_artifact=chunk_name,
        structure_snapshot=structure["snapshot_id"],
        parse_provenance={
            "protocol": "metrail-source@1",
            "provider": "local_vlm",
            "source_sha256": paper["sha256"],
            "artifact_sha256": chunk_sha,
            "structure_sha256": struct_sha,
            "structure_file": struct_name,
        },
    )
    with closing(connect()) as db, db:
        db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), paper["id"]))

    return (
        connect,
        paper,
        SettingsStore(connect),
        WorkbenchStore(connect=connect, data_root=lambda: tmp_path),
    )


def test_load_synthesis_sources_flips_top_left_bbox_to_pdf_bottom_left(tmp_path):
    _, paper, _, _ = _setup_parsed_pdf(tmp_path)
    units = load_synthesis_sources(tmp_path, paper)
    assert len(units) == 2
    # y0=80, y1=160 on height=800 -> bottom-left y_bottom=640, y_top=720
    pos = units[0].reading_source["position"]
    assert pos["pageIndex"] == 0
    assert pos["rects"] == [[60.0, 640.0, 540.0, 720.0]]
    assert units[1].kind == "equation"


def test_synthesize_reading_guide_preserves_existing_human_notes_and_persists(
    tmp_path, monkeypatch
):
    connect, paper, settings, workbench = _setup_parsed_pdf(tmp_path)

    fake_payload = {
        "framework": {
            "problem": "延长短临降水预报时效",
            "gap": "现有方法存在跨模态演化异步",
            "approach": "物理约束速度场 + 运动引导扩散",
            "contribution": "提升 3 小时多模态降水预测精度",
        },
        "claims": [
            {
                "title": "物理约束统一多模态速度场",
                "statement": "利用对流-扩散方程对齐雷达与卫星观测演化。",
                "detail": "将确定性平流与随机源项解耦。",
                "formula": r"\frac{\partial x}{\partial t} = -(v \cdot \nabla)x + s",
                "question": "极端强对流下源项误差如何界定？",
                "source_index": 0,
                "relations": [
                    {
                        "kind": "defines",
                        "title": "对流-扩散控制方程",
                        "explanation": "定义平流速度场与源项分解形式。",
                        "source_index": 1,
                    }
                ],
                "notes": [
                    {
                        "kind": "premises",
                        "text": "前提是雷达与卫星回波共享同一底层大气平流场。",
                        "attribution": "paper",
                        "source_index": 0,
                    }
                ],
            }
        ],
        "inbox": [
            {
                "kind": "term",
                "title": "Advection-Diffusion Equation",
                "body": "流体守恒量输运基础物理方程。",
                "attribution": "paper",
                "source_index": 1,
            }
        ],
    }

    fake_model = FunctionModel(
        lambda messages, info: ModelResponse(
            parts=[TextPart(json.dumps(fake_payload, ensure_ascii=False))]
        )
    )

    merged, stats = synthesize_reading_guide(
        data_root=tmp_path,
        paper=paper,
        settings=settings.read()["values"],
        existing_guide=None,
        model_override=fake_model,
    )
    assert stats["claims_added"] == 1
    assert stats["relations_added"] == 1
    assert stats["notes_added"] == 1
    assert stats["inbox_added"] == 1

    saved = workbench.save_reading_guide(paper, base_version=0, guide=merged)
    assert saved["version"] == 1
    assert saved["guide"]["framework"]["problem"] == "延长短临降水预报时效"
    assert saved["guide"]["claims"][0]["source"]["position"]["rects"] == [
        [60.0, 640.0, 540.0, 720.0]
    ]

    # Non-destructive merge: human edits to framework.problem must NEVER be overwritten.
    human_guide = json.loads(json.dumps(saved["guide"]))
    human_guide["framework"]["problem"] = "我的手写研究问题"
    second_out = SynthesizedGraphOutput(
        framework=SynthesizedFramework(problem="AI想覆盖的问题", contribution="新贡献"),
        claims=[
            SynthesizedClaim(
                title="物理约束统一多模态速度场",  # duplicate title -> skipped
                statement="重复论点",
                source_index=0,
            ),
            SynthesizedClaim(
                title="第二个新论点",
                statement="补充论点",
                source_index=1,
                relations=[
                    SynthesizedRelation(
                        kind="supports", title="支持依据", explanation="来自方程", source_index=1
                    )
                ],
                notes=[SynthesizedNote(kind="tests", text="需要消融检验", attribution="question")],
            ),
        ],
        inbox=[SynthesizedInboxItem(kind="question", title="开放问题", body="待验证")],
    )
    units = load_synthesis_sources(tmp_path, paper)
    merged2, stats2 = merge_synthesis_into_guide(
        existing_guide=human_guide,
        source_sha256=paper["sha256"],
        units=units,
        synthesis=second_out,
    )
    assert merged2["framework"]["problem"] == "我的手写研究问题"
    assert len(merged2["claims"]) == 2
    assert stats2["claims_added"] == 1

    # Also test HTTP endpoint POST /api/papers/{id}/ai-synthesize
    import xuntu.knowledge.graph_synthesis as gs

    original_fn = gs.synthesize_reading_guide
    monkeypatch.setattr(
        gs,
        "synthesize_reading_guide",
        lambda **kwargs: original_fn(**kwargs, model_override=fake_model),
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    app = FastAPI()
    app.include_router(
        create_paper_reader_router(
            data_root=lambda: tmp_path,
            get_paper=get_paper,
            evidence_sources=lambda _: [],
            workbench=workbench,
            settings=settings,
        )
    )
    with TestClient(app) as client:
        # Running same synthesis again is idempotent (duplicate titles skipped, version unchanged).
        resp = client.post(f"/api/papers/{paper['id']}/ai-synthesize")
        assert resp.status_code == 200
        body = resp.json()
        assert body["version"] == 1
        assert body["stats"]["claims_added"] == 0
        assert body["stats"]["source_units"] == 2

        # Synthesizing a new claim appends cleanly and increments version to 2.
        second_model = FunctionModel(
            lambda messages, info: ModelResponse(parts=[TextPart(second_out.model_dump_json())])
        )
        monkeypatch.setattr(
            gs,
            "synthesize_reading_guide",
            lambda **kwargs: original_fn(**kwargs, model_override=second_model),
        )
        resp2 = client.post(f"/api/papers/{paper['id']}/ai-synthesize")
        assert resp2.status_code == 200
        body2 = resp2.json()
        assert body2["version"] == 2
        assert body2["stats"]["claims_added"] == 1
        assert len(body2["guide"]["claims"]) == 2


def test_load_synthesis_sources_rejects_unparsed_pdf(tmp_path):
    _, paper, _, _ = _setup_parsed_pdf(tmp_path)
    paper["state"] = "imported"
    with pytest.raises(GraphSynthesisError, match="先完成论文解析"):
        load_synthesis_sources(tmp_path, paper)


def test_synthesize_unparsed_pdf_uses_highlight_anchors(tmp_path):
    connect, paper, settings, workbench = _setup_parsed_pdf(tmp_path)
    paper["state"] = "imported"
    with closing(connect()) as db, db:
        db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), paper["id"]))

    ann_dir = tmp_path / paper["id"] / "data"
    ann_dir.mkdir(parents=True, exist_ok=True)
    hl_pos = {"pageIndex": 0, "rects": [[72.0, 610.0, 420.0, 635.0]]}
    ann_doc = {
        "schema_version": "pdf-1.1",
        "configuration": {
            "annotators": [
                {"id": "local", "name": "本地标注", "kind": "human", "model_version": ""}
            ],
            "current_annotator": "local",
            "system": "entity",
        },
        "source_sha256": paper["sha256"],
        "annotations": [
            {
                "id": "ann-hl-1",
                "type": "highlight",
                "text": "Joint latent evolution reduces multi-modal phase lag.",
                "comment": "核心机制高亮",
                "position": hl_pos,
            }
        ],
        "entities": [],
    }
    (ann_dir / "pdf_annotations.json").write_text(json.dumps(ann_doc), encoding="utf-8")

    units = load_synthesis_sources(tmp_path, paper, mode="auto")
    assert len(units) == 1
    assert units[0].reading_source["origin"] == "annotation"
    assert units[0].reading_source["annotationId"] == "ann-hl-1"
    assert units[0].reading_source["position"] == hl_pos

    fake_out = SynthesizedGraphOutput(
        framework=SynthesizedFramework(
            problem="多模态降水预测时序失配",
            gap="独立分支忽略耦合物理场",
            approach="共享潜空间联合演化",
            contribution="缩小跨模态相位滞后",
        ),
        claims=[
            SynthesizedClaim(
                title="共享潜空间降低相位滞后",
                statement="读者高亮指出联合潜空间演化可减轻跨模态相位滞后。",
                source_index=0,
                relations=[
                    SynthesizedRelation(
                        kind="supports",
                        title="机制高亮摘录",
                        explanation="来自第 1 页读者高亮批注。",
                        source_index=0,
                    )
                ],
                notes=[],
            )
        ],
        inbox=[],
    )
    fake_model = FunctionModel(
        lambda messages, info: ModelResponse(parts=[TextPart(fake_out.model_dump_json())])
    )
    merged, stats = synthesize_reading_guide(
        data_root=tmp_path,
        paper=paper,
        settings=settings.read()["values"],
        existing_guide=None,
        mode="highlights_only",
        model_override=fake_model,
    )
    assert stats["source_mode"] == "highlights_only"
    assert stats["highlight_units"] == 1
    assert stats["claims_added"] == 1
    assert merged["claims"][0]["source"]["origin"] == "annotation"
    assert merged["claims"][0]["source"]["annotationId"] == "ann-hl-1"
    assert merged["claims"][0]["source"]["position"] == hl_pos

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    app = FastAPI()
    app.include_router(
        create_paper_reader_router(
            data_root=lambda: tmp_path,
            get_paper=get_paper,
            evidence_sources=lambda _: [],
            workbench=workbench,
            settings=settings,
        )
    )
    with TestClient(app) as client:
        # Remove highlights file -> highlights_only rejects cleanly with 422.
        (ann_dir / "pdf_annotations.json").unlink()
        resp = client.post(
            f"/api/papers/{paper['id']}/ai-synthesize",
            json={"mode": "highlights_only"},
        )
        assert resp.status_code == 422
        assert "尚无高亮" in resp.json()["detail"]
