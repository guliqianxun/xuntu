"""Tests for analytics center overview, library batch endpoints, and 「寻之」 rename compatibility."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.paper_store import PaperStore


def _make_blank_pdf(path: Path, pages: int = 3) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    writer.write(path)


def test_analytics_overview_and_batch_actions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)

    main.init_db()
    store = PaperStore(data, main.connect)

    pdf1 = tmp_path / "p1.pdf"
    pdf2 = tmp_path / "p2.pdf"
    pdf3 = tmp_path / "p3.pdf"
    _make_blank_pdf(pdf1, pages=4)
    _make_blank_pdf(pdf2, pages=3)
    _make_blank_pdf(pdf3, pages=2)

    p1 = store.import_snapshot(
        pdf1,
        {
            "title": "Diffusion Models for Radar Nowcasting",
            "authors": ["Alice Chen", "Bob Li"],
            "author": "Alice Chen; Bob Li",
            "year": "2024",
            "venue": "Nature",
            "doi": "10.1000/radar.2024",
            "citation_key": "chen2024diffusion",
            "tags": ["Diffusion", "Nowcasting"],
            "filename": "p1.pdf",
        },
    )
    p2 = store.import_snapshot(
        pdf2,
        {
            "title": "Unfiled Paper Without Identifier",
            "author": "Carol Zhang",
            "year": "2025",
            "venue": "NeurIPS",
            "tags": ["Diffusion"],
            "filename": "p2.pdf",
        },
    )
    p3 = store.import_snapshot(
        pdf3,
        {
            "title": "Missing PDF Recovery Candidate",
            "filename": "p3.pdf",
        },
    )
    # Mark p1 as ready and remove p3 local source.pdf to simulate missing PDF state
    with main.connect() as db, db:
        p1["state"] = "ready"
        PaperStore._save(db, p1)
    (data / p3["id"] / "source.pdf").unlink()

    wb = WorkbenchStore(connect=main.connect, data_root=lambda: data)
    wb.save_reading_guide(
        p1,
        base_version=0,
        guide={
            "version": 1,
            "sourceSha256": p1["sha256"],
            "example": False,
            "framework": {
                "problem": "Extreme precipitation attenuation",
                "gap": "Deterministic UNet blurs convective cells",
                "approach": "Conditional diffusion",
                "contribution": "Sharp convective forecasting",
            },
            "frameworkChecks": {
                "premises": {
                    "text": "Assumes dual-pol radar quality control",
                    "attribution": "paper",
                },
                "boundaries": {
                    "text": "Fails beyond 120 minutes lead time",
                    "attribution": "paper",
                },
                "alternatives": {"text": "", "attribution": "question"},
                "tests": {
                    "text": "Compare ensemble spread on typhoon landfall",
                    "attribution": "question",
                },
            },
            "frameworkComparisons": [],
            "argumentNotes": [
                {
                    "id": "an1",
                    "kind": "boundaries",
                    "attribution": "inference",
                    "text": "Sensitive to radar beam blockage",
                }
            ],
            "inbox": [
                {
                    "id": "ib1",
                    "kind": "term",
                    "attribution": "paper",
                    "title": "CSI-4",
                    "body": "Critical Success Index at 4 mm/h threshold",
                    "createdAt": 1000.0,
                },
                {
                    "id": "ib2",
                    "kind": "question",
                    "attribution": "question",
                    "title": "Runtime cost",
                    "body": "Can distilled sampling reach 10s latency?",
                    "createdAt": 1001.0,
                },
            ],
            "recall": "",
            "claims": [
                {
                    "id": "c1",
                    "title": "Ensemble sharpness",
                    "statement": "Retains convective peaks up to 90 min.",
                    "source": {"page": 2, "quote": "Diffusion retains peaks."},
                    "detail": "",
                    "question": "Does DDIM 8-step hurt calibration?",
                    "formula": "",
                    "reflection": "",
                    "relations": [],
                }
            ],
            "sources": {},
        },
    )

    with TestClient(main.app) as client:
        # 1) Create a local collection and batch-assign p1 via batch-memberships
        org0 = client.get("/api/organization").json()
        org1 = client.post(
            "/api/collections",
            json={"base_version": org0["version"], "name": "Weather", "parent_id": None},
        ).json()
        weather_cid = next(c["id"] for c in org1["collections"] if c["name"] == "Weather")

        org2 = client.post(
            "/api/organization/batch-memberships",
            json={
                "base_version": org1["version"],
                "paper_ids": [p1["id"], p2["id"]],
                "collection_ids": [weather_cid],
                "mode": "add",
            },
        )
        assert org2.status_code == 200, org2.text
        ver = org2.json()["version"]

        # Remove p2 from Weather so p2 & p3 remain unfiled
        org3 = client.post(
            "/api/organization/batch-memberships",
            json={
                "base_version": ver,
                "paper_ids": [p2["id"]],
                "collection_ids": [weather_cid],
                "mode": "remove",
            },
        )
        assert org3.status_code == 200, org3.text

        # Stale base_version is cleanly rejected with 409
        stale = client.post(
            "/api/organization/batch-memberships",
            json={
                "base_version": org1["version"],
                "paper_ids": [p2["id"]],
                "collection_ids": [weather_cid],
                "mode": "add",
            },
        )
        assert stale.status_code == 409

        # 2) Analytics overview aggregates totals, funnel, health, distributions, and insights
        ov = client.get("/api/analytics/overview")
        assert ov.status_code == 200, ov.text
        stats = ov.json()
        assert stats["totals"]["total_papers"] == 3
        assert stats["totals"]["top_level_papers"] == 3
        assert stats["funnel"]["imported"] == 3
        assert stats["funnel"]["parsed_ready"] == 1
        assert stats["funnel"]["synthesized"] == 1
        assert stats["health"]["unfiled_count"] == 2
        assert stats["health"]["missing_pdf_count"] == 1
        assert stats["health"]["incomplete_metadata_count"] == 2
        assert [row["year"] for row in stats["distributions"]["by_year"]] == ["2024", "2025"]
        assert stats["distributions"]["unknown_year_count"] == 1
        assert stats["distributions"]["top_tags"][0] == {"tag": "Diffusion", "count": 2}
        assert len(stats["insights"]["open_questions"]) >= 3
        assert len(stats["insights"]["boundaries_and_premises"]) >= 3
        assert stats["insights"]["key_terms"][0]["term"] == "CSI-4"

        # 3) Batch BibTeX returns clean combined entries
        bib_res = client.post(
            "/api/papers/batch/bibtex",
            json={"paper_ids": [p1["id"], p2["id"]]},
        )
        assert bib_res.status_code == 200, bib_res.text
        assert bib_res.json()["count"] == 2
        assert "@article{" in bib_res.json()["bibtex"] or "@misc{" in bib_res.json()["bibtex"]
        assert "chen2024diffusion" in bib_res.json()["bibtex"]

        # 4) Batch delete removes selected papers cleanly
        del_res = client.post(
            "/api/papers/batch/delete",
            json={"paper_ids": [p2["id"], p3["id"]], "cascade": True},
        )
        assert del_res.status_code == 200, del_res.text
        assert set(del_res.json()["deleted_ids"]) == {p2["id"], p3["id"]}
        remaining = client.get("/api/papers").json()
        assert [item["id"] for item in remaining] == [p1["id"]]

        # 5) Touch paper opened timestamp without disturbing sha256 or updated_at
        touch_res = client.post(f"/api/papers/{p1['id']}/touch")
        assert touch_res.status_code == 200, touch_res.text
        touched_ts = touch_res.json()["last_opened_at"]
        assert isinstance(touched_ts, float) and touched_ts > 0
        fetched_p1 = client.get(f"/api/papers/{p1['id']}").json()
        assert fetched_p1["last_opened_at"] == pytest.approx(touched_ts)
        assert fetched_p1["sha256"] == p1["sha256"]

        # 6) Assistant instructions identify as 「寻之」 while routes stay backward compatible
        assert "寻之" in main.PI_AGENT._build_instructions(None)
        assert client.get("/api/agent/capabilities").status_code == 200
