"""Regression tests for native PDF visual grounding and single-source table deduplication."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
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
from xuntu.parsing.parse_jobs import ParseJobs, ParseRequest, create_parse_router
from xuntu.parsing.pdf_figure_extractor import extract_pdf_visuals
from xuntu.parsing.source_builder import (
    PageBlock,
    PageFigure,
    PageTable,
    ParsedPage,
    build_canonical_artifacts,
)


def _write_synthetic_visual_pdf(path: Path) -> None:
    """Create a 600x800 PDF with a Form figure touching its caption, a 3-rule table, and a 1-rule footnote."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)

    # Built-in Type1 Helvetica font so PDFium textpage reads captions deterministically.
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font_dict)

    # Form XObject figure occupying [60, 650, 280, 740] in bottom-left PDF space -> top-left y=60..150.
    form_stream = DecodedStreamObject()
    form_stream.set_data(b"0.2 0.4 0.7 rg 60 650 220 90 re f\n")
    form_stream[NameObject("/Type")] = NameObject("/XObject")
    form_stream[NameObject("/Subtype")] = NameObject("/Form")
    form_stream[NameObject("/BBox")] = ArrayObject(
        [NumberObject(0), NumberObject(0), NumberObject(600), NumberObject(800)]
    )
    form_ref = writer._add_object(form_stream)

    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            NameObject("/XObject"): DictionaryObject({NameObject("/Fm1"): form_ref}),
        }
    )

    # Figure 1 caption baseline sits at y=639 (top~648 in bottom-left -> top_y=152 in top-left).
    # Table 1 caption at y=585 (top_y~206); Table horizontal rules span full width [80..520] at y=560, 540, 440
    # -> top-left y=240..360.
    # Single footnote rule at bottom y=90 (must be ignored by table extractor).
    stream_cmds = (
        b"q /Fm1 Do Q\n"
        b"BT /F1 9 Tf 60 639 Td (Figure 1: Sample visual block.) Tj ET\n"
        b"BT /F1 9 Tf 60 585 Td (Table 1: Full-width benchmark comparison.) Tj ET\n"
        b"q 0 0 0 RG 0.8 w "
        b"80 560 m 520 560 l S "
        b"80 540 m 520 540 l S "
        b"80 440 m 520 440 l S "
        b"60 90 m 260 90 l S Q\n"
        b"BT /F1 9 Tf 90 546 Td (Model) Tj 480 546 Td (Score) Tj ET\n"
        b"BT /F1 9 Tf 90 450 Td (Ours) Tj 480 450 Td (0.99) Tj ET\n"
        b"BT /F1 9 Tf 60 390 Td (Table 1 presents strong gains across metrics.) Tj ET\n"
    )
    content_obj = DecodedStreamObject()
    content_obj.set_data(stream_cmds)
    page[NameObject("/Contents")] = writer._add_object(content_obj)
    writer.write(path)


def test_pdf_visual_grounding_clamps_caption_bleed_and_grounds_tables(tmp_path: Path):
    pdf_path = tmp_path / "visuals.pdf"
    _write_synthetic_visual_pdf(pdf_path)

    visuals = extract_pdf_visuals(pdf_path)
    figs = visuals["figures"].get(0) or []
    tbls = visuals["tables"].get(0) or []

    assert len(figs) == 1
    assert figs[0]["label"] == "Figure 1"
    # Figure bbox must clamp cleanly before caption_y0 without bleeding into "Figure 1:" text.
    assert figs[0]["bbox"]["y1"] < figs[0]["caption_y0"]

    # Table extractor captures the 3-rule table [80..520] and ignores the 1-rule footnote separator.
    assert len(tbls) == 1
    assert tbls[0]["label"] == "Table 1"
    assert tbls[0]["bbox"]["x0"] <= 82.0
    assert tbls[0]["bbox"]["x1"] >= 518.0
    assert 235.0 <= tbls[0]["bbox"]["y0"] <= 245.0
    assert 358.0 <= tbls[0]["bbox"]["y1"] <= 365.0


def test_materials_and_document_routes_deduplicate_and_ground_tables(tmp_path: Path):
    pdf_path = tmp_path / "paper.pdf"
    _write_synthetic_visual_pdf(pdf_path)

    def connect():
        return sqlite3.connect(tmp_path / "xuntu.sqlite3")

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="local_vlm",
                vlm_url="http://127.0.0.1:11434/v1",
                vlm_model="test-vlm",
            ),
        )
        ParseJobs.initialize(db)

    settings = SettingsStore(connect)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        pdf_path, {"title": "Visual Grounding Paper", "filename": "paper.pdf"}
    )

    def get_paper(ident: str):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    class BrokenBboxVlm:
        def __init__(self, _cfg):
            pass

        def parse_pdf(
            self,
            src_pdf_path,
            pdf_info,
            source_sha256,
            *,
            source_name="paper.pdf",
            on_progress=None,
            is_cancelled=None,
        ):
            # Simulate a half-width VLM table bbox; caption lives in chunk + text block.
            return build_canonical_artifacts(
                pages=[
                    ParsedPage(
                        index=0,
                        width=600.0,
                        height=800.0,
                        blocks=[
                            PageBlock(kind="caption", text="Figure 1: Sample visual block."),
                            PageBlock(
                                kind="paragraph",
                                text="Table 1 presents strong gains across metrics.",
                            ),
                        ],
                        tables=[
                            PageTable(
                                caption="Table 1: Full-width benchmark comparison.",
                                rows=[["Model", "Score"], ["Ours", "0.99"]],
                                bbox={"x0": 80.0, "y0": 240.0, "x1": 290.0, "y1": 360.0},
                            )
                        ],
                        figures=[PageFigure(caption="Figure 1: Sample visual block.")],
                    )
                ],
                source_sha256=source_sha256,
                source_name=source_name,
                parser="pydantic-ai:test",
                config={},
                parser_metadata={"provider": "test", "model": "test-vlm"},
                duration_ms=10,
            )

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=BrokenBboxVlm,
    )
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))

    app = FastAPI()
    app.include_router(
        create_parse_router(
            jobs=jobs, get_paper=get_paper, public=lambda v: v, data_root=lambda: tmp_path
        )
    )

    with TestClient(app) as client:
        mats_res = client.get(f"/api/papers/{paper['id']}/parse-result?format=materials")
        assert mats_res.status_code == 200, mats_res.text
        items = mats_res.json()["items"]
        tables = [it for it in items if it["kind"] == "table"]
        figures = [it for it in items if it["kind"] == "figure"]

        # Exactly one table (no duplicate from chunks.jsonl) and full-width grounded bbox.
        assert len(tables) == 1
        assert tables[0]["caption"] == "Table 1: Full-width benchmark comparison."
        assert tables[0]["rows"] == [["Model", "Score"], ["Ours", "0.99"]]
        assert tables[0]["bbox"]["x1"] >= 518.0

        visuals = extract_pdf_visuals(tmp_path / paper["id"] / "source.pdf")
        assert len(figures) == 1
        assert figures[0]["bbox"]["y1"] < visuals["figures"][0][0]["caption_y0"]

        # Document route keeps prose "Table 1 presents..." while preserving grounded table + caption.
        doc_res = client.get(f"/api/papers/{paper['id']}/parse-result?format=document")
        assert doc_res.status_code == 200, doc_res.text
        page0 = doc_res.json()["pages"][0]
        assert len(page0["tables"]) == 1
        assert page0["tables"][0]["bbox"]["x1"] >= 518.0
        assert any("Table 1 presents strong gains" in b["text"] for b in page0["blocks"])
