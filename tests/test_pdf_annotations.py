import copy
import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu.reader import annotations, pdf_annotations


def test_pdf_roundtrip_conflicts_and_source_protection(tmp_path, monkeypatch):
    project = tmp_path / "exp001_simvp"
    (project / "data").mkdir(parents=True)
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    pdf = tmp_path / "paper.pdf"
    writer.write(pdf)
    original = pdf.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    (project / "data/samples.json").write_text(
        json.dumps(
            {
                "source": {
                    "local_pdf_path": str(pdf),
                    "pdf_sha256": digest,
                    "pdf_page_count": 1,
                    "title": "test",
                }
            }
        ),
        encoding="utf-8",
    )
    (project / "data/gold.json").write_text("{}", encoding="utf-8")
    (project / "validate.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(annotations, "ROOT", tmp_path)
    monkeypatch.setattr(pdf_annotations, "LIBRARY", tmp_path)
    app = FastAPI()
    app.include_router(pdf_annotations.router)
    client = TestClient(app)
    url = "/api/annotations/exp001_simvp/pdf-annotations"
    initial = client.get(url).json()
    doc = initial["document"]
    doc["annotations"] = [
        {
            "id": "one",
            "type": "highlight",
            "text": "SimVP",
            "comment": "",
            "color": "#ffd400",
            "sortIndex": "00000|00000|0",
            "position": {"pageIndex": 0, "rects": [[10, 10, 40, 30]]},
        }
    ]
    doc["entities"] = [
        pdf_annotations.Entity(annotation_id="one", label="METHOD", notes="中文😀").model_dump()
    ]
    payload = {"revision": initial["revision"], "document": doc}
    saved = client.put(url, json=payload)
    assert saved.status_code == 200, saved.text
    assert client.get(url).json()["document"]["entities"][0]["notes"] == "中文😀"
    assert client.put(url, json=payload).status_code == 409
    payload["revision"] = saved.json()["revision"]
    before = (project / "data/pdf_annotations.json").read_bytes()
    for kind in (
        "source",
        "page",
        "rect",
        "label",
        "reference",
        "review",
        "duplicate",
        "color",
        "tags",
        "cross_page",
    ):
        bad = copy.deepcopy(payload)
        d = bad["document"]
        if kind == "source":
            d["source_sha256"] = "0" * 64
        if kind == "page":
            d["annotations"][0]["position"]["pageIndex"] = 3
        if kind == "rect":
            d["annotations"][0]["position"]["rects"] = [[20, 10, 0, 5]]
        if kind == "label":
            d["entities"][0]["label"] = "UNKNOWN"
        if kind == "reference":
            d["entities"][0]["annotation_id"] = "missing"
        if kind == "review":
            d["entities"][0].update(status="reviewed", question="?", resolution="", reviewer="me")
        if kind == "color":
            d["annotations"][0]["color"] = "bad"
        if kind == "tags":
            d["annotations"][0]["tags"] = [None]
        if kind == "cross_page":
            d["annotations"][0]["position"]["nextPageRects"] = [[1, 1, 2, 2]]
        if kind == "duplicate":
            d["annotations"].append(copy.deepcopy(d["annotations"][0]))
        assert client.put(url, json=bad).status_code == 422, kind
        assert (project / "data/pdf_annotations.json").read_bytes() == before
    payload["document"]["entities"][0].update(
        status="reviewed", reviewer="me", question="?", resolution="核对通过"
    )
    reviewed = client.put(url, json=payload)
    assert reviewed.status_code == 200
    assert next((project / "data/revisions").glob("pdf-*.json")).read_bytes() == before
    assert pdf.read_bytes() == original
    assert (project / "data/gold.json").read_text(encoding="utf-8") == "{}"
    assert client.get(url.replace("pdf-annotations", "pdf")).content == original
    pdf.write_bytes(original + b"changed")
    assert client.get(url).status_code == 409
