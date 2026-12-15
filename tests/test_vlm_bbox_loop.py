"""Regression tests for VLM bbox orientation repair, CJK/continued grounding, and bounded verify loop."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai import BinaryContent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from xuntu.core.settings import RuntimeSettings, SettingsStore
from xuntu.library.paper_store import PaperStore
from xuntu.parsing.local_vlm import LocalVlmCancelled, LocalVlmParser, normalize_vlm_page_payload
from xuntu.parsing.pdf_figure_extractor import extract_pdf_visuals
from xuntu.parsing.source_builder import PageBlock, PageFigure, PageTable, ParsedPage
from xuntu.parsing.vlm_bbox_loop import (
    bottomleft_list_to_topleft,
    refine_material_bbox_loop,
    render_verification_screenshots,
    repair_transposed_parsed_page,
    repair_transposed_structure_page,
    snap_bbox_to_pdf_anchors,
    topleft_to_bottomleft_list,
)
from xuntu.reader.figure_editor import _sanitize_upstream_error, create_figure_editor_router


def _write_two_figure_and_segmented_table_pdf(path: Path) -> None:
    """Create a 600x800 PDF with stacked Form figures (including Fig. Cont.), prose decoys, and a segmented table."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)

    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font_dict)

    # Top Form occupying bottom-left [60, 480, 540, 720] -> top-left y=80..320.
    top_form = DecodedStreamObject()
    top_form.set_data(b"0.1 0.5 0.3 rg 60 480 480 240 re f\n")
    top_form[NameObject("/Type")] = NameObject("/XObject")
    top_form[NameObject("/Subtype")] = NameObject("/Form")
    top_form[NameObject("/BBox")] = ArrayObject(
        [NumberObject(0), NumberObject(0), NumberObject(600), NumberObject(800)]
    )
    top_ref = writer._add_object(top_form)

    # Bottom Form occupying bottom-left [60, 180, 540, 390] -> top-left y=410..620.
    bot_form = DecodedStreamObject()
    bot_form.set_data(b"0.2 0.3 0.7 rg 60 180 480 210 re f\n")
    bot_form[NameObject("/Type")] = NameObject("/XObject")
    bot_form[NameObject("/Subtype")] = NameObject("/Form")
    bot_form[NameObject("/BBox")] = ArrayObject(
        [NumberObject(0), NumberObject(0), NumberObject(600), NumberObject(800)]
    )
    bot_ref = writer._add_object(bot_form)

    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            NameObject("/XObject"): DictionaryObject(
                {NameObject("/Fm1"): top_ref, NameObject("/Fm2"): bot_ref}
            ),
        }
    )

    # Top-left y positions:
    # - Fm1 visual: y=80..320 (bottom-left 480..720)
    # - "Fig. 6 Continued": baseline PDF y=462 -> top-left y ~ 330..340
    # - Fm2 visual: y=410..620 (bottom-left 180..390)
    # - "Figure 7: Stacked comparison." : baseline PDF y=160 -> top-left y ~ 632..642
    # - "Fig. 7 shows strong improvements." (inline prose decoy): baseline PDF y=130 -> top-left y ~ 662
    stream_cmds = (
        b"q /Fm1 Do Q\n"
        b"BT /F1 9 Tf 250 462 Td (Fig. 6 Continued) Tj ET\n"
        b"q /Fm2 Do Q\n"
        b"BT /F1 9 Tf 180 160 Td (Figure 7: Stacked comparison across runs.) Tj ET\n"
        b"BT /F1 9 Tf 70 130 Td (Fig. 7 shows strong improvements across all runs.) Tj ET\n"
    )
    content_obj = DecodedStreamObject()
    content_obj.set_data(stream_cmds)
    page[NameObject("/Contents")] = writer._add_object(content_obj)

    # Second page: segmented two-column three-line table WITHOUT colon in caption.
    page2 = writer.add_blank_page(width=600, height=800)
    page2[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    cmds2 = (
        b"BT /F1 9 Tf 180 695 Td (Table 2  Model configuration details) Tj ET\n"
        b"q 0 0 0 RG 0.8 w "
        b"70 675 m 200 675 l S "
        b"220 675 m 520 675 l S "
        b"70 658 m 200 658 l S "
        b"220 658 m 520 658 l S "
        b"70 550 m 200 550 l S "
        b"220 550 m 520 550 l S Q\n"
        b"BT /F1 9 Tf 80 663 Td (Parameter) Tj 240 663 Td (Value) Tj ET\n"
        b"BT /F1 9 Tf 80 570 Td (Layers) Tj 240 570 Td (6) Tj ET\n"
    )
    c2 = DecodedStreamObject()
    c2.set_data(cmds2)
    page2[NameObject("/Contents")] = writer._add_object(c2)

    writer.write(path)


def test_repair_transposed_bboxes_fixes_parse_and_structure_artifacts():
    pw, ph = 600.0, 800.0
    # Simulated Gemini [ymin, xmin, ymax, xmax] normalized 0..1000 payload:
    # Horizontal caption at y=800..820, x=120..880 became [800, 120, 820, 880] -> interpreted as x0=480..492, y0=96..704 (vertical strip!)
    payload = {
        "blocks": [
            {"kind": "heading", "text": "296 Journal Title 2023", "bbox_1000": [50, 120, 75, 880]},
            {
                "kind": "caption",
                "text": "Figure 7 TS time series across rainfall rates.",
                "bbox_1000": [800, 120, 825, 880],
            },
            {
                "kind": "paragraph",
                "text": "Wide abstract summary text line here.",
                "bbox_1000": [120, 100, 150, 900],
            },
        ],
        "tables": [],
        "figures": [
            {"caption": "Figure 7", "bbox_1000": [490, 120, 790, 880]},
        ],
    }

    parsed = normalize_vlm_page_payload(payload, page_index=0, width=pw, height=ph)
    fig_box = parsed.figures[0].bbox
    assert fig_box is not None
    # Repaired figure must span horizontally [120..880] -> [72..528], y=[490..790] -> [392..632]
    assert fig_box["x1"] - fig_box["x0"] > 400.0
    assert fig_box["x0"] <= 75.0 and fig_box["x1"] >= 520.0
    assert 388.0 <= fig_box["y0"] <= 396.0
    assert 628.0 <= fig_box["y1"] <= 636.0

    # Also verify runtime repair of an already-saved transposed structure.json page dict.
    raw_transposed_page = {
        "index": 10,
        "width": pw,
        "height": ph,
        "text_layers": [
            {
                "id": "p010-vlm",
                "text": "296 Heading\nFigure 8 Caption line spanning full width",
                "units": [
                    {
                        "id": "u1",
                        "block_kind": "heading",
                        "start": 0,
                        "end": 11,
                        "bbox": {"x0": 30.0, "y0": 96.0, "x1": 45.0, "y1": 704.0},
                    },
                    {
                        "id": "u2",
                        "block_kind": "caption",
                        "start": 12,
                        "end": 51,
                        "bbox": {"x0": 286.0, "y0": 100.0, "x1": 294.0, "y1": 700.0},
                    },
                ],
            }
        ],
        "figures": [
            {"id": "p010-fig-0", "bbox": {"x0": 60.0, "y0": 96.0, "x1": 260.0, "y1": 704.0}}
        ],
        "tables": [],
    }
    repaired_dict = repair_transposed_structure_page(raw_transposed_page)
    r_fig = repaired_dict["figures"][0]["bbox"]
    assert r_fig["x1"] - r_fig["x0"] > 400.0
    assert r_fig["y0"] < 90.0

    # Clean normal page must remain untouched.
    clean_page = ParsedPage(
        index=0,
        width=pw,
        height=ph,
        blocks=[
            PageBlock(
                kind="heading",
                text="1 Introduction Overview",
                bbox={"x0": 72.0, "y0": 60.0, "x1": 528.0, "y1": 84.0},
            )
        ],
        figures=[
            PageFigure(caption="Fig 1", bbox={"x0": 72.0, "y0": 100.0, "x1": 528.0, "y1": 340.0})
        ],
        tables=[
            PageTable(rows=[["a", "b"]], bbox={"x0": 72.0, "y0": 400.0, "x1": 528.0, "y1": 500.0})
        ],
    )
    assert repair_transposed_parsed_page(clean_page) is clean_page


def test_continued_figures_prose_guard_and_segmented_table_extraction(tmp_path: Path):
    pdf_path = tmp_path / "continued_and_segmented.pdf"
    _write_two_figure_and_segmented_table_pdf(pdf_path)

    visuals = extract_pdf_visuals(pdf_path)
    p1_figs = visuals["figures"].get(0) or []
    assert len(p1_figs) == 2
    assert p1_figs[0]["id"] == "p1-fig-6-cont"
    assert p1_figs[0]["label"] == "Figure 6 (Cont.)"
    assert p1_figs[0]["bbox"]["y1"] < p1_figs[0]["caption_y0"]

    assert p1_figs[1]["id"] == "p1-fig-7"
    assert p1_figs[1]["label"] == "Figure 7"
    # Second figure stays below first caption and cleanly above its own caption.
    assert p1_figs[1]["bbox"]["y0"] > p1_figs[0]["caption_y0"] + 5.0
    assert p1_figs[1]["bbox"]["y1"] < p1_figs[1]["caption_y0"]

    # Table 2 spans stitched segments [70..520] and does not swallow "Parameter Value" header text into caption.
    p2_tbls = visuals["tables"].get(1) or []
    assert len(p2_tbls) == 1
    assert p2_tbls[0]["label"] == "Table 2"
    assert p2_tbls[0]["bbox"]["x0"] <= 72.0
    assert p2_tbls[0]["bbox"]["x1"] >= 518.0
    assert "Parameter" not in p2_tbls[0]["caption"]


def test_bounded_refine_material_bbox_loop_enforces_max_rounds_and_snaps(tmp_path: Path):
    pdf_path = tmp_path / "loop_test.pdf"
    _write_two_figure_and_segmented_table_pdf(pdf_path)

    seen_calls: list[int] = []

    def fake_verifier(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        images = []
        for part in messages[-1].parts:
            content = getattr(part, "content", None)
            if isinstance(content, list):
                images.extend(it for it in content if isinstance(it, BinaryContent))
        assert len(images) == 2  # full-page red overlay + zoomed candidate crop PNG
        seen_calls.append(len(images))
        if len(seen_calls) == 1:
            return ModelResponse(
                parts=[
                    TextPart(
                        content=json.dumps(
                            {
                                "verdict": "refine",
                                "bbox_1000": [95, 95, 910, 405],
                                "label": "Figure 6 (Cont.)",
                                "reason": "Expanded clipped left/right panels.",
                            }
                        )
                    )
                ]
            )
        return ModelResponse(
            parts=[
                TextPart(
                    content=json.dumps(
                        {
                            "verdict": "accept",
                            "bbox_1000": [95, 95, 910, 405],
                            "label": "Figure 6 (Cont.)",
                            "reason": "All panels verified.",
                        }
                    )
                )
            ]
        )

    # Case A: with native Form anchor present, Step 0 snaps immediately and Round 1 converges early (<= max_rounds).
    res = asyncio.run(
        refine_material_bbox_loop(
            pdf_path=pdf_path,
            page_index=0,
            kind="figure",
            seed_bbox={"x0": 200.0, "y0": 100.0, "x1": 340.0, "y1": 310.0},
            label="Figure 6 (Cont.)",
            max_rounds=2,
            model_override=FunctionModel(fake_verifier),
        )
    )
    assert res["method"] == "vlm_verify_loop"
    assert res["iterations"] == 1
    assert len(seen_calls) == 1
    assert res["bbox"]["x0"] <= 62.0
    assert res["bbox"]["x1"] >= 538.0
    assert res["bbox"]["y1"] < 332.0

    # Case B: scanned/blank-vector PDF (no native Form anchor) executes 2-round visual refinement & stops.
    blank_pdf = tmp_path / "blank_scanned.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(blank_pdf)
    two_round_calls: list[int] = []

    def two_round_verifier(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        two_round_calls.append(1)
        if len(two_round_calls) == 1:
            return ModelResponse(
                parts=[
                    TextPart(
                        content=json.dumps(
                            {
                                "verdict": "refine",
                                "bbox_1000": [100, 100, 900, 420],
                                "label": "图 1",
                                "reason": "First pass expanded width.",
                            }
                        )
                    )
                ]
            )
        return ModelResponse(
            parts=[
                TextPart(
                    content=json.dumps(
                        {
                            "verdict": "accept",
                            "bbox_1000": [100, 100, 900, 460],
                            "label": "图 1",
                            "reason": "Verified complete.",
                        }
                    )
                )
            ]
        )

    res2 = asyncio.run(
        refine_material_bbox_loop(
            pdf_path=blank_pdf,
            page_index=0,
            kind="figure",
            seed_bbox={"x0": 200.0, "y0": 100.0, "x1": 340.0, "y1": 310.0},
            label="图 1",
            max_rounds=2,
            model_override=FunctionModel(two_round_verifier),
        )
    )
    assert res2["method"] == "vlm_verify_loop"
    assert res2["iterations"] == 2
    assert len(two_round_calls) == 2
    assert res2["bbox"]["x0"] <= 62.0 and res2["bbox"]["x1"] >= 538.0
    assert res2["bbox"]["y1"] >= 360.0

    # Without any VLM configured, gracefully falls back to PDF native anchor with 0 LLM calls.
    no_vlm = asyncio.run(
        refine_material_bbox_loop(
            pdf_path=pdf_path,
            page_index=0,
            kind="figure",
            seed_bbox={"x0": 200.0, "y0": 100.0, "x1": 340.0, "y1": 310.0},
            label="Figure 6 (Cont.)",
            settings_values={},
        )
    )
    assert no_vlm["method"] == "pdf_anchor"
    assert no_vlm["iterations"] == 0
    assert no_vlm["bbox"]["x0"] <= 62.0 and no_vlm["bbox"]["x1"] >= 538.0


def test_refine_bbox_route_persists_override_and_roundtrips_coords(tmp_path: Path):
    pdf_path = tmp_path / "route_test.pdf"
    _write_two_figure_and_segmented_table_pdf(pdf_path)

    def connect():
        conn = sqlite3.connect(tmp_path / "xuntu.sqlite3")
        conn.row_factory = sqlite3.Row
        return conn

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(db, RuntimeSettings())

    settings = SettingsStore(connect)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        pdf_path, {"title": "Refine Endpoint Paper", "filename": "route_test.pdf"}
    )

    def get_paper(ident: str):
        with closing(connect()) as db:
            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            assert row is not None
            return json.loads(row[0])

    # Verify top-left <-> bottom-left round-trip.
    bl = topleft_to_bottomleft_list({"x0": 60.0, "y0": 80.0, "x1": 540.0, "y1": 320.0}, 800.0)
    assert bl == [60.0, 480.0, 540.0, 720.0]
    tl = bottomleft_list_to_topleft(bl, 600.0, 800.0)
    assert tl == {"x0": 60.0, "y0": 80.0, "x1": 540.0, "y1": 320.0}

    async def fake_refiner(**kwargs):
        assert kwargs["page_index"] == 0
        return {
            "bbox": {"x0": 58.0, "y0": 78.0, "x1": 542.0, "y1": 322.0},
            "label": "续图 6",
            "title": "续图 6 完整区域",
            "method": "vlm_verify_loop",
            "iterations": 2,
            "reason": "Verified full multi-panel width.",
            "page_width": 600.0,
            "page_height": 800.0,
        }

    app = FastAPI()
    app.include_router(
        create_figure_editor_router(
            data_root=lambda: tmp_path,
            connect=connect,
            get_paper=get_paper,
            settings=settings,
            bbox_refiner=fake_refiner,
        )
    )
    with TestClient(app) as client:
        res = client.post(
            f"/api/papers/{paper['id']}/materials-curation/p1-fig-6-cont/refine-bbox",
            json={
                "page": 1,
                "rect": [200.0, 480.0, 340.0, 710.0],
                "kind": "figure",
                "label": "图 1",
                "title": "",
                "max_rounds": 2,
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["rect"] == [58.0, 478.0, 542.0, 722.0]
        assert body["label"] == "续图 6"
        assert body["iterations"] == 2

        cur_res = client.get(f"/api/papers/{paper['id']}/materials-curation")
        assert cur_res.status_code == 200
        ov = cur_res.json()["overrides"]["p1-fig-6-cont"]
        assert ov["rect"] == [58.0, 478.0, 542.0, 722.0]
        assert ov["label"] == "续图 6"


def test_equation_does_not_snap_to_table_clusters_and_small_crop_hi_res(tmp_path: Path):
    pdf_path = tmp_path / "eq_table_guard.pdf"
    _write_two_figure_and_segmented_table_pdf(pdf_path)

    eq_seed = {"x0": 90.0, "y0": 110.0, "x1": 240.0, "y1": 160.0}
    page_anchors = {
        "width": 600.0,
        "height": 800.0,
        "figures": [],
        "tables": [
            {
                "number": "2",
                "label": "Table 2",
                "caption": "Table 2 details",
                "bbox": {"x0": 70.0, "y0": 100.0, "x1": 520.0, "y1": 260.0},
            }
        ],
        "graphic_clusters": [],
        "table_clusters": [(70.0, 100.0, 520.0, 260.0)],
        "fig_captions": [],
        "tbl_captions": [],
    }
    snapped_eq, did_snap = snap_bbox_to_pdf_anchors(eq_seed, page_anchors, kind="equation")
    assert did_snap is False
    assert snapped_eq == eq_seed

    res_eq = asyncio.run(
        refine_material_bbox_loop(
            pdf_path=pdf_path,
            page_index=1,
            kind="equation",
            seed_bbox=eq_seed,
            label="Eq (1)",
            settings_values={},
        )
    )
    assert res_eq["method"] == "snap_only"
    assert res_eq["bbox"] == eq_seed

    overlay_png, crop_png = render_verification_screenshots(pdf_path, 1, eq_seed)
    assert overlay_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert crop_png.startswith(b"\x89PNG\r\n\x1a\n")


def test_local_vlm_refine_propagates_cancellation_and_error_redacts_secrets(tmp_path: Path):
    import pytest
    from pydantic_ai.models.test import TestModel

    pdf_path = tmp_path / "cancel_guard.pdf"
    _write_two_figure_and_segmented_table_pdf(pdf_path)
    parser = LocalVlmParser(
        {
            "vlm_provider": "openai_compatible",
            "vlm_model": "test-vlm",
            "vlm_url": "http://127.0.0.1:1234/v1",
        },
        model_override=TestModel(custom_output_text='{"verdict":"accept"}'),
    )
    bad_page = ParsedPage(
        index=0,
        width=600.0,
        height=800.0,
        figures=[
            PageFigure(caption="Fig 7", bbox={"x0": 200.0, "y0": 200.0, "x1": 215.0, "y1": 212.0})
        ],
    )
    with pytest.raises(LocalVlmCancelled):
        asyncio.run(
            parser._refine_suspicious_page_visuals(
                model=TestModel(custom_output_text='{"verdict":"accept"}'),
                pdf_path=pdf_path,
                page_idx=0,
                parsed_page=bad_page,
                page_anchors={},
                is_cancelled=lambda: True,
            )
        )

    msg = _sanitize_upstream_error(
        RuntimeError("401 Bearer sk-secret1234567890abcd api_key=my_real_secret_token failed")
    )
    assert "sk-secret1234567890abcd" not in msg
    assert "my_real_secret_token" not in msg
    assert "[REDACTED]" in msg
