"""Isolated unit tests for ReadingGuide objectCanvas validation and SQLite persistence."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.knowledge.workbench_store import WorkbenchStore, validate_reading_guide


def _pdf_bytes(pages: int = 4) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _base_guide(sha256: str) -> dict:
    return {
        "version": 1,
        "sourceSha256": sha256,
        "example": False,
        "framework": {
            "problem": "Long-horizon precipitation skill degrades.",
            "gap": "Purely data-driven models violate conservation.",
            "approach": "Couple advection transport with stochastic residual.",
            "contribution": "Unified multi-modal physical transport.",
        },
        "recall": "Advection handles coherent motion; diffusion captures residual.",
        "claims": [],
        "objectCanvas": {
            "version": 1,
            "viewport": {"panX": -420.5, "panY": -180.25, "zoom": 0.85},
            "nodes": [
                {
                    "id": "group-arch",
                    "kind": "group",
                    "x": -860.0,
                    "y": -540.0,
                    "width": 720.0,
                    "height": 480.0,
                    "title": "Architecture & Equations",
                    "markdown": "",
                    "color": "slate",
                },
                {
                    "id": "mat-fig-1",
                    "kind": "material",
                    "x": -800.0,
                    "y": -460.0,
                    "width": 320.0,
                    "height": 240.0,
                    "title": "图 1: System pipeline",
                    "markdown": "Dual-branch velocity solver.",
                    "color": "teal",
                    "materialId": "pdf-scan-2-figure-0",
                    "materialKind": "figure",
                    "imageSrc": "/api/papers/paper-demo/pdf-crop?page=2&x0=40&y0=300&x1=540&y1=680&scale=1.4",
                    "source": {
                        "page": 2,
                        "quote": "Figure 1: System pipeline",
                        "position": {"pageIndex": 1, "rects": [[40, 300, 540, 680]]},
                        "kind": "figure",
                        "origin": "selection",
                    },
                },
                {
                    "id": "note-obs-1",
                    "kind": "note",
                    "x": -380.0,
                    "y": -420.0,
                    "width": 280.0,
                    "height": 180.0,
                    "title": "Boundary condition note",
                    "markdown": "When $\\nabla \\cdot v \\neq 0$, source term $S$ absorbs initiation.",
                    "color": "amber",
                    "source": {
                        "page": 3,
                        "quote": "source term absorbs convective initiation",
                        "position": {"pageIndex": 2, "rects": [[55, 180, 310, 198]]},
                        "kind": "text",
                        "origin": "annotation",
                        "annotationId": "hl-boundary",
                    },
                },
            ],
            "edges": [
                {
                    "id": "edge-fig-supports-note",
                    "fromNode": "mat-fig-1",
                    "toNode": "note-obs-1",
                    "fromSide": "right",
                    "toSide": "left",
                    "kind": "illustrates",
                    "label": "模块对应",
                }
            ],
        },
    }


def test_validate_object_canvas_negative_coords_and_material_nodes() -> None:
    sha = "a" * 64
    guide = _base_guide(sha)
    validated = validate_reading_guide(guide, source_sha256=sha, page_count=4)
    assert validated["objectCanvas"]["viewport"]["panX"] == -420.5
    assert validated["objectCanvas"]["nodes"][0]["x"] == -860.0
    assert validated["objectCanvas"]["nodes"][1]["y"] == -460.0

    # Extreme boundary coordinates [-50000, 50000] and viewport [-100000, 100000] are accepted
    boundary = copy.deepcopy(guide)
    boundary["objectCanvas"]["nodes"][0]["x"] = -50000
    boundary["objectCanvas"]["nodes"][0]["y"] = 50000
    boundary["objectCanvas"]["viewport"] = {"panX": -100000, "panY": 100000, "zoom": 0.15}
    assert validate_reading_guide(boundary, source_sha256=sha, page_count=4) is boundary


@pytest.mark.parametrize(
    "bad_src",
    [
        "https://evil.example/steal.png",
        "http://127.0.0.1:8000/api/papers/x/pdf-crop",
        "http://169.254.169.254/latest/meta-data/",
        "//evil.example/api/papers/x",
        "javascript:alert(1)",
        "data:image/png;base64,iVBORw0KGgo=",
        "/static/logo.png",
        "/api/../secrets.json",
        "/api/papers\\..\\secret",
        "/api/papers/x\n/bad",
    ],
)
def test_validate_object_canvas_rejects_external_or_unsafe_image_src(bad_src: str) -> None:
    sha = "b" * 64
    guide = _base_guide(sha)
    guide["objectCanvas"]["nodes"][1]["imageSrc"] = bad_src
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(guide, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422


def test_validate_object_canvas_accepts_empty_image_src() -> None:
    sha = "b" * 64
    guide = _base_guide(sha)
    guide["objectCanvas"]["nodes"][1]["imageSrc"] = ""
    validated = validate_reading_guide(guide, source_sha256=sha, page_count=4)
    assert validated["objectCanvas"]["nodes"][1]["imageSrc"] == ""


def test_validate_object_canvas_rejects_bad_edges_coords_and_types() -> None:
    sha = "c" * 64
    base = _base_guide(sha)

    # Self-loop edge rejected
    self_loop = copy.deepcopy(base)
    self_loop["objectCanvas"]["edges"][0]["toNode"] = "mat-fig-1"
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(self_loop, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Missing target node rejected
    missing_node = copy.deepcopy(base)
    missing_node["objectCanvas"]["edges"][0]["toNode"] = "non-existent"
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(missing_node, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Invalid edge kind rejected
    bad_edge_kind = copy.deepcopy(base)
    bad_edge_kind["objectCanvas"]["edges"][0]["kind"] = "unknown_kind"
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(bad_edge_kind, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Out-of-bounds x coordinate rejected
    out_of_bounds = copy.deepcopy(base)
    out_of_bounds["objectCanvas"]["nodes"][0]["x"] = -50001
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(out_of_bounds, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Boolean disguised as int rejected
    bool_coord = copy.deepcopy(base)
    bool_coord["objectCanvas"]["nodes"][0]["x"] = True
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(bool_coord, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Out-of-bounds zoom rejected
    bad_zoom = copy.deepcopy(base)
    bad_zoom["objectCanvas"]["viewport"]["zoom"] = 5.0
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(bad_zoom, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Duplicate node ID rejected
    dup_node = copy.deepcopy(base)
    dup_node["objectCanvas"]["nodes"].append(copy.deepcopy(dup_node["objectCanvas"]["nodes"][0]))
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(dup_node, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422

    # Invalid source page on canvas node rejected
    bad_page = copy.deepcopy(base)
    bad_page["objectCanvas"]["nodes"][1]["source"]["page"] = 99
    with pytest.raises(HTTPException) as exc:
        validate_reading_guide(bad_page, source_sha256=sha, page_count=4)
    assert exc.value.status_code == 422


def test_save_and_get_reading_guide_persists_object_canvas_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    raw_pdf = _pdf_bytes(4)
    sha256 = hashlib.sha256(raw_pdf).hexdigest()

    with TestClient(main.app) as client:
        uploaded = client.post(
            "/api/papers/upload?filename=canvas-paper.pdf",
            content=raw_pdf,
            headers={"content-type": "application/pdf"},
        )
        assert uploaded.status_code == 202, uploaded.text
        paper_id = uploaded.json()["id"]

        guide = _base_guide(sha256)
        saved = client.put(
            f"/api/papers/{paper_id}/reading-guide",
            json={"base_version": 0, "guide": guide},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 1
        assert saved.json()["guide"]["objectCanvas"] == guide["objectCanvas"]

        fetched = client.get(f"/api/papers/{paper_id}/reading-guide")
        assert fetched.status_code == 200
        assert fetched.json()["guide"]["objectCanvas"] == guide["objectCanvas"]

        # Verify canvas_layouts row in xuntu.sqlite3
        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM canvas_layouts WHERE scope_key = ?",
                (f"object-canvas:{paper_id}",),
            ).fetchone()
            assert row is not None
            assert row["material_id"] == paper_id
            assert row["version"] == 1
            assert json.loads(row["viewport_json"]) == {
                "panX": -420.5,
                "panY": -180.25,
                "zoom": 0.85,
            }
            assert json.loads(row["collapsed_ids_json"]) == []
            positions = json.loads(row["node_positions_json"])
            assert positions == {
                "group-arch": {"x": -860.0, "y": -540.0},
                "mat-fig-1": {"x": -800.0, "y": -460.0},
                "note-obs-1": {"x": -380.0, "y": -420.0},
            }
            assert float(row["updated_at"]) > 0

        # Update node position and verify upsert updates version & coordinates
        updated_guide = copy.deepcopy(guide)
        updated_guide["objectCanvas"]["nodes"][2]["x"] = 125.0
        updated_guide["objectCanvas"]["nodes"][2]["y"] = -95.5
        res2 = client.put(
            f"/api/papers/{paper_id}/reading-guide",
            json={"base_version": 1, "guide": updated_guide},
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["version"] == 2

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            row2 = db.execute(
                "SELECT version, node_positions_json, updated_at FROM canvas_layouts WHERE scope_key = ?",
                (f"object-canvas:{paper_id}",),
            ).fetchone()
            assert row2 is not None
            assert row2["version"] == 2
            assert json.loads(row2["node_positions_json"])["note-obs-1"] == {
                "x": 125.0,
                "y": -95.5,
            }


def test_initialize_adds_updated_at_to_legacy_canvas_layouts_table(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_canvas.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(
            """
            CREATE TABLE canvas_layouts (
                scope_key TEXT PRIMARY KEY,
                material_id TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                viewport_json TEXT NOT NULL DEFAULT '{}',
                collapsed_ids_json TEXT NOT NULL DEFAULT '[]',
                node_positions_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        WorkbenchStore.initialize(db)
        cols = {str(r[1]) for r in db.execute("PRAGMA table_info(canvas_layouts)").fetchall()}
        assert "updated_at" in cols
