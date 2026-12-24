"""Batch import tests: DOI (OA PDF & metadata stub), direct PDF URL, arXiv, SSRF, and collection filing."""

from __future__ import annotations

import io
import json
import socket
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.library import web_import_jobs
from xuntu.parsing import doi_lookup
from xuntu.parsing.web_snapshot import SSRFBlockedError, WebSnapshotError


def _make_pdf_bytes(marker: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=400)
    writer.add_metadata({"/Title": marker})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _wait_for_jobs(client: TestClient, job_ids: list[str], timeout_s: float = 10.0) -> dict[str, dict]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        jobs = {item["job_id"]: item for item in client.get("/api/web/import-jobs").json()["jobs"]}
        if all(
            jid in jobs and jobs[jid]["status"] in {"completed", "failed", "cancelled"}
            for jid in job_ids
        ):
            return {jid: jobs[jid] for jid in job_ids}
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for batch import jobs: {job_ids}")


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )


def test_parse_batch_import_line_formats(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_public_dns(monkeypatch)
    d1 = doi_lookup.parse_batch_import_line("1. 10.1038/s41586-023-06185-3.")
    assert d1["kind"] == "doi"
    assert d1["doi"] == "10.1038/s41586-023-06185-3"

    d2 = doi_lookup.parse_batch_import_line("doi: 10.1175/WAF-D-22-0123.1")
    assert d2["kind"] == "doi"
    assert d2["doi"] == "10.1175/WAF-D-22-0123.1"

    d3 = doi_lookup.parse_batch_import_line("https://dx.doi.org/10.1038/s41586-023-06185-3")
    assert d3["dedupe_key"] == d1["dedupe_key"]

    a1 = doi_lookup.parse_batch_import_line("- arXiv:2307.09288v2")
    assert a1["kind"] == "arxiv"
    assert a1["arxiv_id"] == "2307.09288v2"
    assert a1["dedupe_key"] == "arxiv:2307.09288"

    p1 = doi_lookup.parse_batch_import_line("https://example.org/files/paper.pdf")
    assert p1["kind"] == "pdf_url"

    with pytest.raises(SSRFBlockedError):
        doi_lookup.parse_batch_import_line("http://127.0.0.1:8080/internal.pdf")

    with pytest.raises(WebSnapshotError):
        doi_lookup.parse_batch_import_line("not a valid identifier")


def test_batch_import_doi_oa_pdf_stub_attach_direct_pdf_and_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_public_dns(monkeypatch)
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    oa_pdf = _make_pdf_bytes("OA Nowcasting Paper")
    direct_pdf = _make_pdf_bytes("Direct PDF Report")
    attach_pdf = _make_pdf_bytes("Paywalled Journal PDF Attached Later")

    def fake_fetch(url: str, **_kwargs):
        if "api.openalex.org/works/https://doi.org/10.1000%2Foa.1" in url:
            body = json.dumps(
                {
                    "display_name": "Deep Radar Nowcasting Open Access",
                    "publication_year": 2024,
                    "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
                    "primary_location": {"source": {"display_name": "Nature"}},
                    "best_oa_location": {"pdf_url": "https://oa.example.org/radar.pdf"},
                }
            ).encode("utf-8")
            return url, "application/json", body
        if url == "https://oa.example.org/radar.pdf":
            return url, "application/pdf", oa_pdf
        if "api.openalex.org/works/https://doi.org/10.1000%2Fpaywall.2" in url:
            body = json.dumps(
                {
                    "display_name": "Convective Scale Forecast Evaluation",
                    "publication_year": 2023,
                    "authorships": [{"author": {"display_name": "Carl Friedrich Gauss"}}],
                    "primary_location": {"source": {"display_name": "Weather and Forecasting"}},
                    "best_oa_location": {},
                    "open_access": {},
                }
            ).encode("utf-8")
            return url, "application/json", body
        if url == "https://papers.example.org/direct.pdf":
            return url, "application/pdf", direct_pdf
        raise WebSnapshotError(f"unexpected url {url}")

    monkeypatch.setattr(web_import_jobs, "fetch_safe_url", fake_fetch)
    monkeypatch.setattr(doi_lookup, "fetch_safe_url", fake_fetch)

    with TestClient(main.app) as client:
        org = client.post(
            "/api/collections",
            json={"base_version": 0, "name": "开题文献", "parent_id": None},
        )
        assert org.status_code == 201
        col_id = next(c["id"] for c in org.json()["collections"] if c["name"] == "开题文献")

        resp = client.post(
            "/api/web/import-batch",
            json={
                "collection_id": col_id,
                "items": [
                    "1. 10.1000/oa.1",
                    "https://doi.org/10.1000/oa.1",  # duplicate inside same batch
                    "doi:10.1000/paywall.2",
                    "https://papers.example.org/direct.pdf",
                    "http://127.0.0.1:9000/private.pdf",  # SSRF blocked
                    "random garbage line",
                ],
            },
        )
        assert resp.status_code == 202
        data = resp.json()
        assert data["skipped_duplicates"] == 1
        assert len(data["rejected"]) == 2
        assert len(data["queued"]) == 3

        done = _wait_for_jobs(client, [j["job_id"] for j in data["queued"]])
        assert all(j["status"] == "completed" for j in done.values()), done

        papers = {p["id"]: p for p in client.get("/api/papers").json()}
        assert len(papers) == 3

        oa_paper = next(p for p in papers.values() if p.get("doi") == "10.1000/oa.1")
        assert oa_paper["title"] == "Deep Radar Nowcasting Open Access"
        assert oa_paper["readable"] is True
        assert oa_paper["venue"] == "Nature"

        stub = next(p for p in papers.values() if p.get("doi") == "10.1000/paywall.2")
        assert stub["id"].startswith("doi-") and len(stub["id"]) == 24
        assert stub["title"] == "Convective Scale Forecast Evaluation"
        assert stub["readable"] is False
        assert stub["pdf_detached"] is True

        direct = next(
            p for p in papers.values() if p.get("origin_url") == "https://papers.example.org/direct.pdf"
        )
        assert direct["readable"] is True

        # Every imported item was automatically filed into 「开题文献」.
        org_after = client.get("/api/organization").json()
        pairs = {(m["paper_id"], m["collection_id"]) for m in org_after["memberships"]}
        for pid in (oa_paper["id"], stub["id"], direct["id"]):
            assert (pid, col_id) in pairs

        # Submitting an already-imported DOI again deduplicates cleanly instead of duplicating rows.
        dup_resp = client.post(
            "/api/web/import-batch",
            json={"collection_id": col_id, "items": ["10.1000/paywall.2"]},
        )
        assert dup_resp.status_code == 202
        dup_done = _wait_for_jobs(client, [j["job_id"] for j in dup_resp.json()["queued"]])
        assert next(iter(dup_done.values()))["paper"]["id"] == stub["id"]
        assert len(client.get("/api/papers").json()) == 3

        # Later attaching a local PDF to the DOI metadata stub binds it cleanly and makes it readable.
        attached = client.post(
            f"/api/migration/attach-pdf?filename=convective.pdf&paper_id={stub['id']}",
            headers={"Content-Type": "application/pdf"},
            content=attach_pdf,
        )
        assert attached.status_code == 200, attached.text
        att_data = attached.json()
        assert att_data["status"] == "restored"
        assert att_data["paper"]["id"] == stub["id"]
        assert att_data["paper"]["readable"] is True
        assert att_data["paper"].get("pdf_detached") is not True
        assert client.get(f"/api/papers/{stub['id']}/pdf").status_code == 200


def test_doi_crossref_fallback_when_openalex_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    def fake_fetch(url: str, **_kwargs):
        if "api.openalex.org" in url:
            raise WebSnapshotError("openalex timeout")
        if "api.crossref.org/works/10.5555%2Fcr.9" in url:
            body = json.dumps(
                {
                    "message": {
                        "title": ["Crossref Fallback Paper"],
                        "author": [{"given": "Grace", "family": "Hopper"}],
                        "issued": {"date-parts": [[2022, 6, 1]]},
                        "container-title": ["IEEE Transactions"],
                    }
                }
            ).encode("utf-8")
            return url, "application/json", body
        raise WebSnapshotError(f"unexpected url {url}")

    monkeypatch.setattr(web_import_jobs, "fetch_safe_url", fake_fetch)
    monkeypatch.setattr(doi_lookup, "fetch_safe_url", fake_fetch)

    with TestClient(main.app) as client:
        resp = client.post("/api/web/import-batch", json={"items": ["10.5555/cr.9"]})
        assert resp.status_code == 202
        done = _wait_for_jobs(client, [j["job_id"] for j in resp.json()["queued"]])
        job = next(iter(done.values()))
        assert job["status"] == "completed", job
        assert job["paper"]["title"] == "Crossref Fallback Paper"
        assert job["paper"]["year"] == "2022"
        assert job["paper"]["venue"] == "IEEE Transactions"
        assert job["paper"]["readable"] is False
