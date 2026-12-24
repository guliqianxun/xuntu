"""Tests for high-res PDF region cropping and non-destructive image annotation overlays."""

from __future__ import annotations

import struct

from fastapi.testclient import TestClient

from xuntu import main


def _minimal_pdf_bytes() -> bytes:
    """Create a valid 1-page 200x300 PDF in memory."""
    parts: list[bytes] = [b"%PDF-1.4\n"]
    offsets: list[int] = []

    def add_obj(body: bytes) -> int:
        offsets.append(sum(len(p) for p in parts))
        idx = len(offsets)
        parts.append(f"{idx} 0 obj\n".encode() + body + b"\nendobj\n")
        return idx

    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add_obj(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 300] >>")

    xref_pos = sum(len(p) for p in parts)
    parts.append(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        parts.append(f"{off:010d} 00000 n \n".encode())
    parts.append(
        f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return b"".join(parts)


def test_pdf_region_crop_and_non_destructive_image_annotations(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    with TestClient(main.app) as client:
        uploaded = client.post(
            "/api/papers/upload?filename=diagram.pdf&parse=false",
            content=_minimal_pdf_bytes(),
            headers={"Content-Type": "application/pdf"},
        )
        assert uploaded.status_code in (200, 201, 202), uploaded.text
        paper = uploaded.json()
        pid = paper["id"]

        # 1. Crop a valid region on page 1 -> crisp PNG
        crop = client.get(f"/api/papers/{pid}/pdf-crop?page=1&x0=20&y0=50&x1=180&y1=250&scale=2")
        assert crop.status_code == 200, crop.text
        assert crop.headers["content-type"] == "image/png"
        assert crop.content.startswith(b"\x89PNG\r\n\x1a\n")
        ihdr_w, ihdr_h = struct.unpack(">II", crop.content[16:24])
        assert ihdr_w > 100 and ihdr_h > 100

        # Invalid rect or page -> 422
        assert (
            client.get(f"/api/papers/{pid}/pdf-crop?page=1&x0=100&y0=50&x1=80&y1=250").status_code
            == 422
        )
        assert (
            client.get(f"/api/papers/{pid}/pdf-crop?page=5&x0=10&y0=10&x1=80&y1=80").status_code
            == 422
        )

        # 2. Persist non-destructive vector image annotations in SQLite
        target = "ann:box-001"
        empty = client.get(f"/api/papers/{pid}/image-annotations?target={target}")
        assert empty.status_code == 200
        assert empty.json()["overlay"] == {"rotation": 0, "crop": None, "shapes": []}

        overlay_payload = {
            "rotation": 90,
            "crop": {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8},
            "shapes": [
                {
                    "id": "s1",
                    "kind": "rect",
                    "color": "#e53935",
                    "strokeWidth": 3,
                    "x": 0.2,
                    "y": 0.2,
                    "w": 0.4,
                    "h": 0.3,
                },
                {
                    "id": "s2",
                    "kind": "badge",
                    "color": "#1e88e5",
                    "strokeWidth": 3,
                    "x": 0.25,
                    "y": 0.25,
                    "number": 1,
                },
                {
                    "id": "s3",
                    "kind": "text",
                    "color": "#2e7d32",
                    "strokeWidth": 3,
                    "x": 0.3,
                    "y": 0.4,
                    "text": "Cross-modal alignment",
                    "fontSize": 16,
                },
            ],
        }
        saved = client.put(
            f"/api/papers/{pid}/image-annotations?target={target}",
            json=overlay_payload,
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["overlay"]["rotation"] == 90
        assert len(saved.json()["overlay"]["shapes"]) == 3

        reloaded = client.get(f"/api/papers/{pid}/image-annotations?target={target}").json()
        assert reloaded["overlay"]["shapes"][1]["number"] == 1
        assert reloaded["overlay"]["shapes"][2]["text"] == "Cross-modal alignment"

        listed = client.get(f"/api/papers/{pid}/image-annotations").json()
        assert target in listed["items"]

        # Out-of-bounds crop rejected with 422
        bad_crop = client.put(
            f"/api/papers/{pid}/image-annotations?target={target}",
            json={"rotation": 0, "crop": {"x": 0.8, "y": 0.1, "w": 0.5, "h": 0.5}, "shapes": []},
        )
        assert bad_crop.status_code == 422

        # Clearing overlay removes the stored row cleanly
        cleared = client.put(
            f"/api/papers/{pid}/image-annotations?target={target}",
            json={"rotation": 0, "crop": None, "shapes": []},
        )
        assert cleared.status_code == 200
        assert target not in client.get(f"/api/papers/{pid}/image-annotations").json()["items"]


def test_concurrent_pdfium_crop_is_thread_safe(tmp_path):
    """Verify PDFium C-library rendering is safely serialized across concurrent worker threads."""
    from concurrent.futures import ThreadPoolExecutor

    from xuntu.reader.figure_editor import render_pdf_region_crop_png

    pdf_path = tmp_path / "concurrent.pdf"
    pdf_path.write_bytes(_minimal_pdf_bytes())

    def _crop(i: int) -> bytes:
        return render_pdf_region_crop_png(
            pdf_path, page=1, x0=10 + i, y0=20, x1=180, y1=260, scale=2.0
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_crop, range(12)))
    assert len(results) == 12
    assert all(buf.startswith(b"\x89PNG\r\n\x1a\n") for buf in results)


def test_parse_document_preserves_equation_block_kind_and_detector():
    """Verify VLM metadata.block_kind='equation' survives normalize() and standalone LaTeX detection works."""
    import json

    from xuntu.parsing.document import normalize
    from xuntu.parsing.parse_result import _looks_like_standalone_equation

    info = {"pages": [{"width": 612.0, "height": 792.0, "rotation": 0}]}
    raw = "\n".join(
        [
            json.dumps(
                {
                    "id": "p000_t0",
                    "page": 0,
                    "kind": "text",
                    "text": r"\frac{\partial x}{\partial t} = -(\mathbf{v} \cdot \nabla)x + s, \qquad (2)",
                    "bbox": {"x0": 400, "y0": 690, "x1": 560, "y1": 715},
                    "metadata": {"block_kind": "equation", "parser": "local-vlm"},
                }
            ),
            json.dumps(
                {
                    "id": "p000_t1",
                    "page": 0,
                    "kind": "text",
                    "text": "Precipitation nowcasting plays a pivotal role in urban planning (2025).",
                    "bbox": {"x0": 50, "y0": 100, "x1": 295, "y1": 140},
                    "metadata": {"block_kind": "paragraph", "parser": "local-vlm"},
                }
            ),
        ]
    )
    blocks = normalize(raw, info)
    assert blocks[0]["block_kind"] == "equation"
    assert blocks[0]["page"] == 1
    assert blocks[0]["bbox"] is not None
    assert _looks_like_standalone_equation(blocks[0]["text"]) is True
    assert _looks_like_standalone_equation(blocks[1]["text"]) is False
    assert _looks_like_standalone_equation(r"$$E = mc^2$$") is True


def test_formula_overrides_crud_and_ocr_validation(tmp_path, monkeypatch):
    """Verify non-destructive formula overrides persistence and VLM formula OCR endpoint."""
    from xuntu.reader.figure_editor import clean_recognized_latex

    assert clean_recognized_latex("```latex\n$$\\frac{a}{b}$$\n```") == r"\frac{a}{b}"
    assert clean_recognized_latex(r"\[ x^2 + y^2 = z^2 \]") == "x^2 + y^2 = z^2"

    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    main.DATA.mkdir(parents=True, exist_ok=True)
    main.LIBRARY.mkdir(parents=True, exist_ok=True)
    with TestClient(main.app) as client:
        pdf_bytes = _minimal_pdf_bytes()
        upload = client.post(
            "/api/papers/upload?filename=eq-paper.pdf&parse=false",
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
        assert upload.status_code in (200, 201, 202)
        pid = upload.json()["id"]

        # Empty by default
        init = client.get(f"/api/papers/{pid}/formula-overrides")
        assert init.status_code == 200
        assert init.json()["items"] == {}

        # Save manual override
        target = "eq:pdf-scan-1-equation-2"
        saved = client.put(
            f"/api/papers/{pid}/formula-overrides?target={target}",
            json={
                "tex": r"\frac{\partial x}{\partial t} = -(\mathbf{v}\cdot\nabla)x + s",
                "source": "manual",
            },
        )
        assert saved.status_code == 200
        assert saved.json()["source"] == "manual"

        listed = client.get(f"/api/papers/{pid}/formula-overrides")
        assert listed.status_code == 200
        assert listed.json()["items"][target]["tex"].startswith(r"\frac{\partial x}")

        # Update with VLM API source
        updated = client.put(
            f"/api/papers/{pid}/formula-overrides?target={target}",
            json={"tex": r"x^{1:K} = \mathcal{P}_\theta(x^{-L:0}, y^{-L:0})", "source": "vlm_api"},
        )
        assert updated.status_code == 200
        assert updated.json()["source"] == "vlm_api"

        # Restore default via blank tex
        cleared = client.put(
            f"/api/papers/{pid}/formula-overrides?target={target}",
            json={"tex": "   ", "source": "manual"},
        )
        assert cleared.status_code == 200
        assert target not in client.get(f"/api/papers/{pid}/formula-overrides").json()["items"]

        # Reject invalid target key
        bad = client.put(
            f"/api/papers/{pid}/formula-overrides?target=../escape",
            json={"tex": "E=mc^2", "source": "manual"},
        )
        assert bad.status_code == 422

        # OCR without configured VLM returns clear 409 guidance (not 500)
        no_vlm = client.post(
            f"/api/papers/{pid}/formula-ocr",
            json={"page": 1, "rect": [20, 40, 220, 120], "scale": 3.0},
        )
        assert no_vlm.status_code == 409
        assert "VLM" in no_vlm.json()["detail"]

        # Verify source PDF remains untouched after all operations
        assert (main.DATA / pid / "source.pdf").read_bytes() == pdf_bytes


def test_recognize_formula_from_png_via_pydantic_ai_agent():
    """Verify recognize_formula_from_png executes Pydantic AI Agent with BinaryContent and cleans LaTeX."""
    import asyncio

    from pydantic_ai.models.test import TestModel

    from xuntu.reader.figure_editor import recognize_formula_from_png

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    model = TestModel(custom_output_text="```latex\n$$\\frac{\\partial x}{\\partial t} = s$$\n```")
    result = asyncio.run(
        recognize_formula_from_png(
            fake_png,
            settings_values={"vlm_provider": "openai_compatible", "vlm_model": "test-vlm"},
            hint_text="∂t = s",
            model_override=model,
        )
    )
    assert result["tex"] == r"\frac{\partial x}{\partial t} = s"
    assert result["model"] == "test-vlm"


def test_materials_curation_add_delete_hide_and_restore(tmp_path, monkeypatch):
    """Verify manual add, custom delete, auto-detected hide, and restore endpoints."""
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    main.DATA.mkdir(parents=True, exist_ok=True)
    main.LIBRARY.mkdir(parents=True, exist_ok=True)
    with TestClient(main.app) as client:
        pdf_bytes = _minimal_pdf_bytes()
        upload = client.post(
            "/api/papers/upload?filename=curate.pdf&parse=false",
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
        assert upload.status_code in (200, 201, 202)
        pid = upload.json()["id"]

        # 1. Empty initial curation
        init = client.get(f"/api/papers/{pid}/materials-curation")
        assert init.status_code == 200
        assert init.json() == {"added": [], "hidden": [], "overrides": {}}

        # 2. Add a custom PDF-boxed figure and a manual equation
        added_fig = client.post(
            f"/api/papers/{pid}/materials-curation",
            json={
                "kind": "figure",
                "label": "图 8",
                "title": "第 1 页手动框选插图",
                "page": 1,
                "rect": [40, 120, 280, 320],
            },
        )
        assert added_fig.status_code == 201
        fig_id = added_fig.json()["id"]

        added_eq = client.post(
            f"/api/papers/{pid}/materials-curation",
            json={
                "kind": "equation",
                "label": "式 (11)",
                "title": "E = mc^2",
                "page": 1,
                "tex": "E = mc^2",
            },
        )
        assert added_eq.status_code == 201
        eq_id = added_eq.json()["id"]

        # Invalid inverted rect rejected
        bad_rect = client.post(
            f"/api/papers/{pid}/materials-curation",
            json={"kind": "figure", "label": "图 9", "page": 1, "rect": [200, 100, 100, 50]},
        )
        assert bad_rect.status_code == 422

        # 3. Deleting a custom item permanently deletes it
        del_custom = client.delete(f"/api/papers/{pid}/materials-curation/{fig_id}")
        assert del_custom.status_code == 200
        assert del_custom.json()["action"] == "deleted"

        # 4. Deleting an auto-detected item records a non-destructive 'hide'
        hide_auto = client.delete(f"/api/papers/{pid}/materials-curation/pdf-scan-1-figure-0")
        assert hide_auto.status_code == 200
        assert hide_auto.json()["action"] == "hidden"

        cur = client.get(f"/api/papers/{pid}/materials-curation").json()
        assert [item["id"] for item in cur["added"]] == [eq_id]
        assert cur["hidden"] == ["pdf-scan-1-figure-0"]

        # 5. Restore brings hidden auto-detected items back cleanly
        restored = client.post(f"/api/papers/{pid}/materials-curation/restore", json={})
        assert restored.status_code == 200
        cur_after = client.get(f"/api/papers/{pid}/materials-curation").json()
        assert cur_after["hidden"] == []
        assert [item["id"] for item in cur_after["added"]] == [eq_id]

        # 6. Re-box / rename override on an auto-detected item persists cleanly
        patched = client.put(
            f"/api/papers/{pid}/materials-curation/pdf-scan-6-figure-2",
            json={
                "page": 1,
                "rect": [30, 620, 290, 720],
                "label": "图 5",
                "title": "Satellite frames",
            },
        )
        assert patched.status_code == 200
        cur_patched = client.get(f"/api/papers/{pid}/materials-curation").json()
        assert cur_patched["overrides"]["pdf-scan-6-figure-2"]["rect"] == [30, 620, 290, 720]
        assert cur_patched["overrides"]["pdf-scan-6-figure-2"]["title"] == "Satellite frames"

        # 7. Vector PDF & SVG figure crop endpoints return valid PDF and SVG documents
        svg_resp = client.get(
            f"/api/papers/{pid}/pdf-crop?page=1&x0=20&y0=20&x1=200&y1=200&format=svg&download=1"
        )
        assert svg_resp.status_code == 200
        assert "image/svg+xml" in svg_resp.headers["content-type"]
        assert b"<svg" in svg_resp.content
        assert "attachment;" in svg_resp.headers.get("content-disposition", "")

        pdf_resp = client.get(
            f"/api/papers/{pid}/pdf-crop?page=1&x0=20&y0=20&x1=200&y1=200&format=pdf&download=1"
        )
        assert pdf_resp.status_code == 200
        assert "application/pdf" in pdf_resp.headers["content-type"]
        assert pdf_resp.content.startswith(b"%PDF-")

        # 8. Persistent PDF ink strokes (pen + highlighter) round-trip cleanly
        init_ink = client.get(f"/api/papers/{pid}/ink-strokes")
        assert init_ink.status_code == 200
        assert init_ink.json()["strokes"] == []

        saved_ink = client.put(
            f"/api/papers/{pid}/ink-strokes",
            json={
                "strokes": [
                    {
                        "id": "ink-1",
                        "page": 1,
                        "tool": "pen",
                        "color": "#dc2626",
                        "width": 2.8,
                        "opacity": 1.0,
                        "points": [[0.1, 0.2], [0.3, 0.25], [0.5, 0.3]],
                    },
                    {
                        "id": "ink-2",
                        "page": 1,
                        "tool": "highlighter",
                        "color": "#facc15",
                        "width": 16.0,
                        "opacity": 0.36,
                        "points": [[0.2, 0.4], [0.6, 0.4]],
                    },
                ]
            },
        )
        assert saved_ink.status_code == 200
        assert len(saved_ink.json()["strokes"]) == 2
        reloaded_ink = client.get(f"/api/papers/{pid}/ink-strokes")
        assert reloaded_ink.status_code == 200
        assert [s["id"] for s in reloaded_ink.json()["strokes"]] == ["ink-1", "ink-2"]
