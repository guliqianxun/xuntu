"""Tests for Workstream 4: Multi-format Object Canvas & Rich Illustrated Report Exporter."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import struct
import xml.etree.ElementTree as ET
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.knowledge.canvas_export import (
    CanvasExportError,
    build_canvas_export_bundle,
    export_obsidian_canvas_json,
    export_obsidian_canvas_zip,
    export_rich_docx_report,
    export_standalone_html_report,
    load_verified_web_asset_bytes,
    render_pdf_crop_png,
    sanitize_export_filename,
)
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.parsing.source_builder import encode_png
from xuntu.parsing.web_snapshot import build_web_snapshot
from xuntu.reader.figure_editor import IMAGE_ANNOTATIONS_SCHEMA, render_pdf_region_crop_png
from xuntu.reader.paper_reader import create_paper_reader_router
from xuntu.reader.pdf_annotations import Entity


def _write_two_page_colored_pdf(pdf_path: Path) -> None:
    """Create a deterministic 2-page PDF (600x800) with a bright red figure block on page 1."""
    writer = PdfWriter()
    page1 = writer.add_blank_page(width=600, height=800)
    # Draw red rectangle at bottom-left x=100, y=500, w=200, h=150 -> [100, 500, 300, 650]
    stream = DecodedStreamObject()
    stream.set_data(b"q 0.9 0.1 0.1 rg 100 500 200 150 re f Q\n")
    stream_ref = writer._add_object(stream)
    page1[NameObject("/Contents")] = stream_ref

    page2 = writer.add_blank_page(width=600, height=800)
    stream2 = DecodedStreamObject()
    stream2.set_data(b"q 0.1 0.4 0.85 rg 80 260 240 180 re f Q\n")
    page2[NameObject("/Contents")] = writer._add_object(stream2)

    with pdf_path.open("wb") as out:
        writer.write(out)


def _png_size(png_bytes: bytes) -> tuple[int, int]:
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert png_bytes[12:16] == b"IHDR"
    w, h = struct.unpack(">II", png_bytes[16:24])
    return int(w), int(h)


@pytest.fixture
def pdf_env(tmp_path: Path):
    paper_id = "paper_ws4"
    paper_dir = tmp_path / paper_id
    paper_dir.mkdir(parents=True)
    pdf_path = paper_dir / "source.pdf"
    _write_two_page_colored_pdf(pdf_path)
    sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    paper: dict[str, Any] = {
        "id": paper_id,
        "media_kind": "pdf",
        "title": "寻途架构与证据锚定: A Study <2026>/Test?",
        "authors": ["张三", "Ada Lovelace"],
        "year": 2026,
        "doi": "10.1000/xuntu.2026",
        "origin_url": "https://example.org/papers/xuntu-2026",
        "state": "imported",
        "sha256": sha256,
        "bytes": pdf_path.stat().st_size,
        "page_count": 2,
        "pdf_info": {"pages": [{"width": 600, "height": 800}, {"width": 600, "height": 800}]},
    }

    db_path = tmp_path / "xuntu.sqlite3"

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute(
            "INSERT INTO papers (id, payload) VALUES (?, ?)",
            (paper_id, json.dumps(paper, ensure_ascii=False)),
        )
        WorkbenchStore.initialize(db)
        db.executescript(IMAGE_ANNOTATIONS_SCHEMA)
        run_schema_migrations(db)  # As the app does on start: reading_events lives there.

    workbench = WorkbenchStore(connect=connect, data_root=lambda: tmp_path)

    def get_paper(ident: str) -> dict[str, Any]:
        if ident != paper["id"]:
            raise HTTPException(404, "论文不存在")
        return deepcopy(paper)

    app = FastAPI()
    app.include_router(
        create_paper_reader_router(
            data_root=lambda: tmp_path,
            get_paper=get_paper,
            evidence_sources=lambda _: [],
            workbench=workbench,
        )
    )
    with TestClient(app) as client:
        yield tmp_path, paper, workbench, connect, client


def test_pdf_crop_renderer_matches_figure_editor_and_normalized_coords(pdf_env):
    tmp_path, paper, _, _, _ = pdf_env
    pdf_path = tmp_path / paper["id"] / "source.pdf"

    # 1. Bottom-left PDF-point rect matches `figure_editor.render_pdf_region_crop_png` byte-for-byte
    expected_png = render_pdf_region_crop_png(
        pdf_path, page=1, x0=100, y0=500, x1=300, y1=650, scale=2.5
    )
    actual_png = render_pdf_crop_png(pdf_path, 1, [100, 500, 300, 650], scale=2.5)
    assert actual_png == expected_png
    w, h = _png_size(actual_png)
    assert w > 100 and h > 80

    # 2. Normalized top-left [0..1] rect for the exact same red box ([100/600, 150/800, 300/600, 300/800])
    norm_png = render_pdf_crop_png(
        pdf_path, 1, [100.0 / 600.0, 150.0 / 800.0, 300.0 / 600.0, 300.0 / 800.0], scale=2.5
    )
    nw, nh = _png_size(norm_png)
    assert abs(nw - w) <= 1 and abs(nh - h) <= 1

    # 3. Top-left dict bbox {"x0", "y0", "x1", "y1"}
    dict_png = render_pdf_crop_png(
        pdf_path, 1, {"x0": 100.0, "y0": 150.0, "x1": 300.0, "y1": 300.0}, scale=2.5
    )
    assert dict_png == expected_png


def test_explicit_object_canvas_exports_zip_docx_html_and_routes(pdf_env):
    tmp_path, paper, workbench, _, client = pdf_env
    pid = paper["id"]
    sha = paper["sha256"]

    guide_with_canvas: dict[str, Any] = {
        "version": 1,
        "sourceSha256": sha,
        "example": False,
        "framework": {
            "problem": "如何消除无锚点幻觉",
            "gap": "传统导出丢失原文区域截图与关联",
            "approach": "对象白板 + 精确 PDF 区域裁剪",
            "contribution": "支持 Obsidian / Word / HTML 一键图文导出",
        },
        "recall": "所有结论均回指真实页码与裁剪框。",
        "claims": [],
        "objectCanvas": {
            "version": 1,
            "nodes": [
                {
                    "id": "grp-1",
                    "kind": "group",
                    "x": 0,
                    "y": 0,
                    "width": 920,
                    "height": 460,
                    "title": "核心方法与实验证据",
                    "markdown": "",
                },
                {
                    "id": "mat-fig1",
                    "kind": "material",
                    "x": 40,
                    "y": 60,
                    "width": 360,
                    "height": 320,
                    "title": "Figure 1: 系统整体架构",
                    "markdown": "展示双栏选区到固化锚点的完整流水线。",
                    "color": "3",
                    "materialKind": "figure",
                    "imageSrc": f"/api/papers/{pid}/pdf-crop?page=1&x0=100&y0=500&x1=300&y1=650&scale=3",
                    "source": {
                        "page": 1,
                        "quote": "Figure 1 architecture overview",
                        "position": {"pageIndex": 0, "rects": [[100, 500, 300, 650]]},
                    },
                },
                {
                    "id": "mat-tbl2",
                    "kind": "material",
                    "x": 40,
                    "y": 420,
                    "width": 360,
                    "height": 300,
                    "title": "Table 2: 消融实验结果",
                    "markdown": "无 imageSrc 时自动从 source.position 裁剪。",
                    "materialKind": "table",
                    "tex": r"\mathcal{L}_{total} = \mathcal{L}_{anchor} + \lambda \mathcal{L}_{align}",
                    "source": {
                        "page": 2,
                        "quote": "Table 2 ablation study",
                        "position": {"pageIndex": 1, "rects": [[80, 260, 320, 440]]},
                    },
                },
                {
                    "id": "note-claim1",
                    "kind": "note",
                    "x": 480,
                    "y": 120,
                    "width": 380,
                    "height": 240,
                    "title": "主论点：零幻觉证据闭环\x02",
                    "markdown": '- 定量提升显著\n- 恶意标签测试：<script>alert("xss")</script> & "</svg><img src=x onerror=alert(1)>',
                    "color": "#2563eb",
                    "source": {
                        "page": 1,
                        "quote": "Every claim traces back to SHA-256 verified spans.",
                    },
                },
            ],
            "edges": [
                {
                    "id": "edge-1",
                    "fromNode": "mat-fig1",
                    "toNode": "note-claim1",
                    "fromSide": "right",
                    "toSide": "left",
                    "kind": "illustrates",
                    "label": "架构支撑 <script>",
                },
                {
                    "id": "edge-2",
                    "fromNode": "mat-tbl2",
                    "toNode": "note-claim1",
                    "kind": "supports",
                    "label": "",
                },
            ],
        },
    }
    workbench.save_reading_guide(paper, base_version=0, guide=guide_with_canvas)

    # --- 1. JSON Canvas 1.0 schema verification ---
    bundle = build_canvas_export_bundle(tmp_path, paper, workbench)
    assert bundle.synthesized_fallback is False
    assert len(bundle.assets) == 2

    canvas_obj = json.loads(export_obsidian_canvas_json(bundle))
    assert set(canvas_obj.keys()) == {"nodes", "edges"}
    nodes_by_id = {n["id"]: n for n in canvas_obj["nodes"]}
    assert set(nodes_by_id.keys()) == {"grp-1", "mat-fig1", "mat-tbl2", "note-claim1"}
    assert nodes_by_id["grp-1"]["type"] == "group"
    assert nodes_by_id["grp-1"]["label"] == "核心方法与实验证据"
    assert nodes_by_id["mat-fig1"]["type"] == "text"
    assert "![[assets/mat-01.png]]" in nodes_by_id["mat-fig1"]["text"]
    assert "(p.1)" in nodes_by_id["mat-fig1"]["text"]
    assert "![[assets/mat-02.png]]" in nodes_by_id["mat-tbl2"]["text"]
    assert "(p.2)" in nodes_by_id["mat-tbl2"]["text"]
    for c_node in canvas_obj["nodes"]:
        assert all(isinstance(c_node[k], int) for k in ("x", "y", "width", "height"))

    # Dict bundle input to `export_obsidian_canvas_json` also works directly
    raw_dict_json = json.loads(
        export_obsidian_canvas_json(
            {
                "nodes": [
                    {
                        "id": "n1",
                        "kind": "note",
                        "x": 10.4,
                        "y": -20.2,
                        "title": "Standalone",
                        "markdown": "Body",
                    }
                ],
                "edges": [],
            }
        )
    )
    assert raw_dict_json["nodes"][0]["id"] == "n1"
    assert raw_dict_json["nodes"][0]["x"] == 10
    assert raw_dict_json["nodes"][0]["y"] == -20

    edges_by_id = {e["id"]: e for e in canvas_obj["edges"]}
    assert edges_by_id["edge-1"]["fromNode"] == "mat-fig1"
    assert edges_by_id["edge-1"]["toNode"] == "note-claim1"
    assert edges_by_id["edge-1"]["fromSide"] == "right"
    assert edges_by_id["edge-1"]["toSide"] == "left"
    assert edges_by_id["edge-2"]["label"] == "支持论点"

    # --- 2. Obsidian ZIP archive verification ---
    zip_bytes = export_obsidian_canvas_zip(tmp_path, paper, workbench)
    safe_stem = sanitize_export_filename(paper["title"], fallback=pid)
    assert (
        "/" not in safe_stem
        and "\\" not in safe_stem
        and "<" not in safe_stem
        and "?" not in safe_stem
    )
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert f"{safe_stem}.canvas" in names
        assert f"{safe_stem} - 研读笔记.md" in names
        assert "assets/mat-01.png" in names
        assert "assets/mat-02.png" in names
        _png_size(zf.read("assets/mat-01.png"))
        _png_size(zf.read("assets/mat-02.png"))
        md_content = zf.read(f"{safe_stem} - 研读笔记.md").decode("utf-8")
        assert f'source_sha256: "{sha}"' in md_content
        assert "![[assets/mat-01.png]]" in md_content
        assert "对象关联脉络" in md_content

    # --- 3. Word .docx OOXML + embedded media verification ---
    docx_bytes = export_rich_docx_report(tmp_path, paper, workbench)
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as dzf:
        dnames = set(dzf.namelist())
        for required in (
            "[Content_Types].xml",
            "_rels/.rels",
            "word/document.xml",
            "word/styles.xml",
            "word/_rels/document.xml.rels",
            "word/media/image1.png",
            "word/media/image2.png",
        ):
            assert required in dnames, f"Missing {required} in .docx"

        # Every .xml and .rels entry MUST parse cleanly with ElementTree.fromstring (zero illegal chars / malformed XML)
        for name in dnames:
            if name.endswith((".xml", ".rels")):
                ET.fromstring(dzf.read(name))

        _png_size(dzf.read("word/media/image1.png"))
        doc_xml = dzf.read("word/document.xml").decode("utf-8")
        assert "1. 核心笔记与图表对象" in doc_xml
        assert "2. 对象关联脉络表" in doc_xml
        assert "wp:inline" in doc_xml
        assert "a:blip" in doc_xml
        assert "rIdImg1" in doc_xml
        assert "[p.1]" in doc_xml
        assert "[p.2]" in doc_xml
        assert sha in doc_xml
        assert "<script>" not in doc_xml
        assert "&lt;script&gt;" in doc_xml

    # --- 4. Standalone HTML5 + XSS escaping verification ---
    html_str = export_standalone_html_report(tmp_path, paper, workbench)
    assert html_str.startswith("<!DOCTYPE html>")
    assert "@media print" in html_str
    assert "<svg" in html_str and 'class="canvas-overview-svg"' in html_str
    assert "data:image/png;base64," in html_str
    assert "1. 核心笔记与图表对象" in html_str
    assert "2. 对象关联脉络表" in html_str
    assert '<script>alert("xss")</script>' not in html_str
    assert "<img src=x onerror=alert(1)>" not in html_str
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_str

    # --- 5. FastAPI `/api/papers/{id}/canvas-export` endpoint verification ---
    r_zip = client.get(f"/api/papers/{pid}/canvas-export?format=obsidian_zip")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    cd_zip = r_zip.headers["content-disposition"]
    assert "attachment;" in cd_zip and "filename*=UTF-8''" in cd_zip
    encoded_part = cd_zip.split("filename*=UTF-8''", 1)[1]
    assert unquote(encoded_part).endswith(".zip")
    assert "寻途架构与证据锚定" in unquote(encoded_part)

    r_json = client.get(f"/api/papers/{pid}/canvas-export?format=canvas_json")
    assert r_json.status_code == 200
    assert r_json.headers["content-type"].startswith("application/json")
    assert len(r_json.json()["nodes"]) == 4

    r_docx = client.get(f"/api/papers/{pid}/canvas-export?format=docx")
    assert r_docx.status_code == 200
    assert (
        r_docx.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert unquote(r_docx.headers["content-disposition"].split("filename*=UTF-8''", 1)[1]).endswith(
        ".docx"
    )

    r_html = client.get(f"/api/papers/{pid}/canvas-export?format=html")
    assert r_html.status_code == 200
    assert "text/html" in r_html.headers["content-type"]
    assert "data:image/png;base64," in r_html.text


def test_zero_friction_fallback_from_annotations_curation_and_guide(pdf_env):
    tmp_path, paper, workbench, connect, client = pdf_env
    pid = paper["id"]

    # Save 1 text highlight + 1 region ("image") annotation via pdf-annotations API (no objectCanvas!)
    initial = client.get(f"/api/papers/{pid}/pdf-annotations").json()
    initial["document"]["annotations"] = [
        {
            "id": "hl-method",
            "type": "highlight",
            "text": "Key baseline finding on page 1",
            "comment": "方法核心假设",
            "color": "#ffd400",
            "sortIndex": "00000|00100|0",
            "position": {"pageIndex": 0, "rects": [[72, 420, 280, 445]]},
        },
        {
            "id": "reg-fig1",
            "type": "image",
            "text": "",
            "comment": "读者手绘框选图 1",
            "color": "#2ea8e5",
            "sortIndex": "00000|00200|0",
            "position": {"pageIndex": 0, "rects": [[100, 500, 300, 650]]},
        },
    ]
    initial["document"]["entities"] = [
        Entity(
            annotation_id="hl-method",
            label="METHOD",
            notes="需进一步核对泛化边界",
            status="reviewed",
            reviewer="local",
        ).model_dump()
    ]
    put_res = client.put(
        f"/api/papers/{pid}/pdf-annotations",
        json={"revision": initial["revision"], "document": initial["document"]},
    )
    assert put_res.status_code == 200, put_res.text

    # Add a custom material box on page 2 in SQLite `material_curation`
    with connect() as db:
        db.execute(
            """
            INSERT INTO material_curation (paper_id, item_id, op, payload_json, updated_at)
            VALUES (?, 'custom-tbl-1', 'add', ?, 1700000000.0)
            """,
            (
                pid,
                json.dumps(
                    {
                        "kind": "table",
                        "label": "表 1",
                        "title": "数据集统计",
                        "page": 2,
                        "rect": [80, 260, 320, 440],
                        "tex": "",
                        "excerpt": "包含 1,200 篇基准文献。",
                    },
                    ensure_ascii=False,
                ),
            ),
        )

    # Export WITHOUT any saved ReadingGuide at all -> Fallback synthesizes rich board + 2 PNG crops!
    bundle_no_guide = build_canvas_export_bundle(tmp_path, paper, workbench)
    assert bundle_no_guide.synthesized_fallback is True
    assert len(bundle_no_guide.assets) == 2
    assert any("读者手绘框选图 1" in n.title for n in bundle_no_guide.nodes)
    assert any("表 1" in n.title for n in bundle_no_guide.nodes)
    assert any("Key baseline finding" in n.quote for n in bundle_no_guide.nodes)
    assert len(bundle_no_guide.edges) >= 3

    docx_fallback = export_rich_docx_report(tmp_path, paper, workbench)
    with zipfile.ZipFile(io.BytesIO(docx_fallback), "r") as dzf:
        assert "word/media/image1.png" in dzf.namelist()
        assert "word/media/image2.png" in dzf.namelist()
        for name in dzf.namelist():
            if name.endswith((".xml", ".rels")):
                ET.fromstring(dzf.read(name))

    # Now save a ReadingGuide with framework + claims + inbox + argumentNotes (still NO objectCanvas!)
    guide_no_canvas = {
        "version": 1,
        "sourceSha256": paper["sha256"],
        "example": False,
        "framework": {
            "problem": "长文档阅读容易迷失细节",
            "gap": "缺少结构化证据图",
            "approach": "三层渐进整理",
            "contribution": "可验证本地精读工作流",
        },
        "recall": "从框架到证据再到细节。",
        "claims": [
            {
                "id": "c1",
                "title": "分层精读降低认知负荷",
                "statement": "先抓研究问题再锚定图表证据。",
                "detail": "配合原文定位器快速回溯。",
                "question": "跨学科长文是否同样适用？",
                "formula": "E = mc^2",
                "reflection": "适合精读阶段。",
                "source": {
                    "page": 1,
                    "quote": "Hierarchical reading improves recall.",
                    "position": {"pageIndex": 0, "rects": [[72, 300, 260, 320]]},
                },
                "relations": [
                    {
                        "id": "r1",
                        "kind": "illustrates",
                        "title": "图 1 流程示意",
                        "explanation": "直观展示分层流转",
                        "origin": "reader",
                        "source": {
                            "page": 1,
                            "kind": "figure",
                            "quote": "",
                            "position": {"pageIndex": 0, "rects": [[100, 500, 300, 650]]},
                        },
                    }
                ],
            }
        ],
        "argumentNotes": [
            {
                "id": "an1",
                "claimId": "c1",
                "kind": "boundaries",
                "text": "扫描版 PDF 需先完成 OCR 或区域框选。",
                "attribution": "inference",
            }
        ],
        "inbox": [
            {
                "id": "in1",
                "kind": "term",
                "title": "Confirmed Anchor",
                "body": "基于原文 SHA-256 的不可变定位锚点。",
                "attribution": "paper",
                "createdAt": 1700000100.0,
                "source": {"page": 1, "quote": "Confirmed Anchor"},
            }
        ],
    }
    workbench.save_reading_guide(paper, base_version=0, guide=guide_no_canvas)

    bundle_with_guide = build_canvas_export_bundle(tmp_path, paper, workbench)
    assert bundle_with_guide.synthesized_fallback is True
    titles = [n.title for n in bundle_with_guide.nodes]
    assert "研究框架与核心概括" in titles
    assert "分层精读降低认知负荷" in titles
    assert any("Confirmed Anchor" in t for t in titles)
    assert len(bundle_with_guide.assets) >= 2

    # With something on the board, the notes beside it are exported too, and one on it only once.
    on_board, beside = guide_no_canvas["inbox"][0], {**guide_no_canvas["inbox"][0], "id": "in2"}
    card = {"kind": "note", "x": 10, "y": 900, "width": 300, "height": 200, "markdown": ""}
    guide_with_board = {
        **guide_no_canvas,
        "inbox": [on_board, {**beside, "title": "写在对象流里"}],
        "objectCanvas": {
            "version": 1,
            "nodes": [
                {**card, "id": "drawn", "title": "画在白板上"},
                {**card, "id": "note:in1", "title": "Confirmed Anchor"},
            ],
            "edges": [],
        },
    }
    workbench.save_reading_guide(paper, base_version=1, guide=guide_with_board)
    with_board = build_canvas_export_bundle(tmp_path, paper, workbench)
    assert with_board.synthesized_fallback is False
    shown = [node.title for node in with_board.nodes if node.kind == "note"]
    assert shown[:2] == ["画在白板上", "Confirmed Anchor"]
    assert len(shown) == 3 and shown[2].endswith("写在对象流里")
    assert min(node.y for node in with_board.nodes[2:]) > 1100, "below the board, not over it"


def test_web_snapshot_export_and_asset_integrity_boundaries(tmp_path: Path):
    png_bytes = encode_png(bytes([20, 120, 220] * (16 * 12)), 16, 12, channels=3)
    asset_sha = hashlib.sha256(png_bytes).hexdigest()
    asset_filename = f"{asset_sha}.png"

    snapshot = build_web_snapshot(
        [
            {"kind": "heading", "level": 1, "text": "Web Snapshot Research Note"},
            {"kind": "paragraph", "text": "Verified web paragraph with immutable block hash."},
            {
                "kind": "figure",
                "src": "https://example.com/fig1.png",
                "alt": "Web Fig 1",
                "caption": "Figure 1: Web archived diagram",
                "asset_sha256": asset_sha,
                "asset_filename": asset_filename,
            },
            {"kind": "math_block", "tex": r"\sum_{i=1}^n x_i = 1"},
        ],
        title="Web Snapshot Research Note",
        origin_url="https://example.com/post",
    )
    sha = snapshot["source_sha256"]
    paper_id = f"web-{sha[:20]}"
    paper_dir = tmp_path / paper_id
    (paper_dir / "assets").mkdir(parents=True)
    (paper_dir / "assets" / asset_filename).write_bytes(png_bytes)
    (paper_dir / "web_snapshot.json").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
    )

    web_paper = {
        "id": paper_id,
        "media_kind": "web",
        "title": "Web Snapshot Research Note",
        "authors": ["Grace Hopper"],
        "year": "2026",
        "origin_url": "https://example.com/post",
        "sha256": sha,
        "page_count": 1,
    }

    db_path = tmp_path / "xuntu.sqlite3"

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(db_path)
        db.row_factory = sqlite3.Row
        return db

    with connect() as db:
        WorkbenchStore.initialize(db)
        snap_id = WorkbenchStore.ensure_material_from_paper(db, web_paper)
        db.execute(
            """
            INSERT INTO highlights (id, snapshot_id, mark_type, color, quote, comment, locator_json, sort_index, updated_at)
            VALUES ('whl-1', ?, 'web_highlight', '#ffd400', 'immutable block hash', '关键网页摘录', ?, 'b-0002:000028', 1700000000.0)
            """,
            (snap_id, json.dumps({"blockId": "b-0002", "start": 28, "end": 48})),
        )

    wb = WorkbenchStore(connect=connect, data_root=lambda: tmp_path)

    # Verified export includes local web PNG asset in ZIP, DOCX, and HTML
    zip_data = export_obsidian_canvas_zip(tmp_path, web_paper, wb)
    with zipfile.ZipFile(io.BytesIO(zip_data), "r") as zf:
        assert "assets/mat-01.png" in zf.namelist()
        assert zf.read("assets/mat-01.png") == png_bytes

    docx_data = export_rich_docx_report(tmp_path, web_paper, wb)
    with zipfile.ZipFile(io.BytesIO(docx_data), "r") as dzf:
        assert "word/media/image1.png" in dzf.namelist()
        assert dzf.read("word/media/image1.png") == png_bytes

    html_out = export_standalone_html_report(tmp_path, web_paper, wb)
    assert "data:image/png;base64," in html_out
    assert "immutable block hash" in html_out

    # Cross-paper or path-traversal asset references MUST be rejected
    with pytest.raises(CanvasExportError):
        load_verified_web_asset_bytes(
            tmp_path,
            web_paper,
            f"/api/papers/other_paper/assets/{asset_filename}",
            snapshot=snapshot,
        )
    with pytest.raises(CanvasExportError):
        load_verified_web_asset_bytes(tmp_path, web_paper, "../secret.png", snapshot=snapshot)

    # Unreferenced asset file in `assets/` MUST be rejected (Zero Fabrication)
    rogue_sha = hashlib.sha256(b"rogue").hexdigest()
    (paper_dir / "assets" / f"{rogue_sha}.png").write_bytes(b"rogue")
    with pytest.raises(CanvasExportError):
        load_verified_web_asset_bytes(tmp_path, web_paper, f"{rogue_sha}.png", snapshot=snapshot)


def test_tampered_pdf_and_symlink_escape_rejected(
    pdf_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root_dir, paper, workbench, _, client = pdf_env
    pid = paper["id"]

    # Verify custom_materials.json inside `paper_dir / "data"` is loaded when regular file
    data_dir = root_dir / pid / "data"
    data_dir.mkdir(exist_ok=True)
    custom_file = data_dir / "custom_materials.json"
    custom_file.write_text(
        json.dumps(
            [
                {
                    "id": "file-fig-1",
                    "kind": "figure",
                    "label": "图 A1",
                    "page": 1,
                    "rect": [100, 500, 300, 650],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    bundle_ok = build_canvas_export_bundle(root_dir, paper, workbench)
    assert any("图 A1" in n.title for n in bundle_ok.nodes)
    assert len(bundle_ok.assets) == 1
    custom_file.unlink()

    # Symlink guard check (real symlink if OS permits, plus deterministic monkeypatch for Windows)
    outside = tmp_path.parent / f"outside-{pid}.txt"
    outside.write_text("secret", encoding="utf-8")
    link_target = data_dir / "custom_materials.json"
    created_symlink = False
    try:
        link_target.symlink_to(outside)
        created_symlink = True
    except OSError:
        created_symlink = False

    if created_symlink:
        try:
            with pytest.raises(CanvasExportError):
                build_canvas_export_bundle(root_dir, paper, workbench)
            assert client.get(f"/api/papers/{pid}/canvas-export?format=html").status_code == 409
        finally:
            link_target.unlink(missing_ok=True)
            outside.unlink(missing_ok=True)
    else:
        outside.unlink(missing_ok=True)
        link_target.write_text("[]", encoding="utf-8")
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: True if self.name == "custom_materials.json" else orig_is_symlink(self),
        )
        with pytest.raises(CanvasExportError):
            build_canvas_export_bundle(root_dir, paper, workbench)
        assert client.get(f"/api/papers/{pid}/canvas-export?format=html").status_code == 409
        monkeypatch.undo()
        link_target.unlink(missing_ok=True)

    # Corrupting source.pdf bytes must fail SHA-256 verification with 409
    pdf_file = root_dir / pid / "source.pdf"
    pdf_file.write_bytes(pdf_file.read_bytes() + b"\n%tampered")
    with pytest.raises(CanvasExportError):
        export_obsidian_canvas_zip(root_dir, paper, workbench)
    assert client.get(f"/api/papers/{pid}/canvas-export?format=obsidian_zip").status_code == 409
