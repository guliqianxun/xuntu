"""Contract & security tests for SHA-256 cloud lookup parsing and local_vlm fallback."""

from __future__ import annotations

import json
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx2
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.paper_store import PaperStore
from xuntu.parsing.cloud_parse import CloudParseClient, CloudParseError
from xuntu.parsing.parse_artifacts import load_verified_parse
from xuntu.parsing.parse_jobs import ParseJobs, ParseRequest
from xuntu.parsing.source_builder import PageBlock, ParsedPage, build_canonical_artifacts


def _sample_artifacts(source_sha256: str, text: str = "Cloud hit block") -> tuple[bytes, bytes]:
    return build_canonical_artifacts(
        pages=[
            ParsedPage(
                index=0,
                width=600.0,
                height=800.0,
                blocks=[
                    PageBlock(
                        text=text,
                        kind="paragraph",
                        bbox={"x0": 40.0, "y0": 60.0, "x1": 500.0, "y1": 100.0},
                    )
                ],
            )
        ],
        source_sha256=source_sha256,
        source_name="paper.pdf",
        parser="cloud-cache",
        config={"mode": "cloud"},
        parser_metadata={"backend": "cloud_cache"},
        duration_ms=12,
    )


def _setup_harness(
    tmp_path: Path,
    *,
    parser_mode: str = "cloud_hybrid",
    cloud_parse_url: str = "https://cloud.xuntu.example",
    cloud_upload_on_miss: bool = False,
    with_vlm: bool = True,
    with_materials_table: bool = False,
):
    def connect():
        return sqlite3.connect(tmp_path / "xuntu.sqlite3")

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        if with_materials_table:
            WorkbenchStore.initialize(db)
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode=parser_mode,  # type: ignore[arg-type]
                cloud_parse_url=cloud_parse_url,
                cloud_upload_on_miss=cloud_upload_on_miss,
                vlm_url="http://127.0.0.1:11434/v1" if with_vlm else "",
                vlm_model="qwen2.5vl:7b" if with_vlm else "",
            ),
        )
        ParseJobs.initialize(db)
    settings = SettingsStore(connect)
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    snapshot = tmp_path / "sample.pdf"
    writer.write(snapshot)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        snapshot, {"title": "Cloud Test", "filename": "sample.pdf"}
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    class State:
        vlm_runs = 0

    state = State()

    class FakeVlm:
        def __init__(self, cfg):
            self.cfg = cfg

        def parse_pdf(
            self,
            pdf_path,
            pdf_info,
            source_sha256,
            *,
            source_name="paper.pdf",
            on_progress=None,
            is_cancelled=None,
        ):
            state.vlm_runs += 1
            return build_canonical_artifacts(
                pages=[
                    ParsedPage(
                        index=0,
                        width=600.0,
                        height=800.0,
                        blocks=[PageBlock(text="Fallback VLM block")],
                    )
                ],
                source_sha256=source_sha256,
                source_name=source_name,
                parser="local-vlm",
                config={"model": self.cfg.get("vlm_model", "qwen2.5vl:7b")},
                parser_metadata={"model": self.cfg.get("vlm_model", "qwen2.5vl:7b")},
                duration_ms=20,
            )

    return connect, settings, paper, get_paper, state, FakeVlm


def test_cloud_hybrid_sha256_hit_skips_vlm_and_publishes_verified_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    monkeypatch.setenv("XUNTU_CLOUD_API_KEY", "sk-cloud-hit-key")
    monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", "https://cloud.xuntu.example")

    connect, settings, paper, get_paper, state, FakeVlm = _setup_harness(
        tmp_path, parser_mode="cloud_hybrid"
    )
    chunks_bytes, structure_bytes = _sample_artifacts(paper["sha256"], "Cloud hit verified")
    calls: list[tuple[str, str, dict]] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.content = json.dumps(payload).encode("utf-8")

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, content=None, headers=None):
            calls.append(("POST", url, dict(headers or {})))
            assert content is None
            assert json == {
                "source_sha256": paper["sha256"],
                "protocol": "metrail-source@1",
                "page_count": 1,
            }
            return FakeResp(
                200,
                {
                    "status": "hit",
                    "backend": "cloud_cache_v1",
                    "chunks_jsonl": chunks_bytes.decode("utf-8"),
                    "structure": globals_json_loads(structure_bytes),
                },
            )

    monkeypatch.setattr(httpx2, "Client", FakeClient)

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=FakeVlm,
    )
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))

    ready = get_paper(paper["id"])
    assert ready["state"] == "ready"
    assert ready["parser_provider"] == "cloud_parse"
    assert ready["parse_provenance"]["provider"] == "cloud_parse"
    assert ready["parse_provenance"]["backend"] == "cloud_cache_v1"
    assert state.vlm_runs == 0
    assert len(calls) == 1
    assert calls[0][1] == "https://cloud.xuntu.example/v1/parse/lookup"
    assert calls[0][2]["X-Xuntu-Role"] == "cloud_parse"
    assert calls[0][2]["Authorization"] == "Bearer sk-cloud-hit-key"

    verified = load_verified_parse(tmp_path, ready)
    assert verified.blocks[0]["text"] == "Cloud hit verified"


def globals_json_loads(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))


def test_untrusted_cloud_payload_falls_back_in_hybrid_and_fails_in_cloud_only(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    monkeypatch.setenv("XUNTU_CLOUD_API_KEY", "sk-cloud-test")
    monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", "https://cloud.xuntu.example")

    connect, settings, paper, get_paper, state, FakeVlm = _setup_harness(
        tmp_path, parser_mode="cloud_hybrid"
    )
    chunks_bytes, structure_bytes = _sample_artifacts(paper["sha256"])
    tampered_structure = json.loads(structure_bytes.decode("utf-8"))
    tampered_structure["source_sha256"] = "0" * 64  # Mismatched source hash!

    class TamperedResp:
        status_code = 200
        content = b"{}"

        def json(self):
            return {
                "status": "hit",
                "chunks_jsonl": chunks_bytes.decode("utf-8"),
                "structure": tampered_structure,
            }

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            return TamperedResp()

    monkeypatch.setattr(httpx2, "Client", FakeClient)

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=FakeVlm,
    )
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))

    ready = get_paper(paper["id"])
    assert ready["state"] == "ready"
    assert ready["parser_provider"] == "local_vlm"
    assert state.vlm_runs == 1
    assert load_verified_parse(tmp_path, ready).blocks[0]["text"] == "Fallback VLM block"

    # In cloud_only mode, tampered cloud cache must error and NOT publish document.json.
    (tmp_path / paper["id"] / "document.json").unlink()
    cur = settings.read()
    settings.save(
        SettingsChange(
            version=cur["version"],
            values={**cur["values"], "parser_mode": "cloud_only"},
        )
    )
    jobs.request(paper["id"], ParseRequest(force=True, mode="cloud_only"))
    jobs.step(jobs.read(paper["id"]))
    errored = get_paper(paper["id"])
    assert errored["state"] == "error"
    assert not (tmp_path / paper["id"] / "document.json").exists()


def test_local_only_paper_never_contacts_cloud(tmp_path, monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    connect, settings, paper, get_paper, state, FakeVlm = _setup_harness(
        tmp_path, parser_mode="cloud_hybrid", with_materials_table=True
    )

    cloud_calls: list[str] = []

    class TrackingClient:
        def __init__(self, **kwargs):
            cloud_calls.append("init")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            cloud_calls.append(url)
            raise AssertionError("local_only must never call cloud")

    monkeypatch.setattr(httpx2, "Client", TrackingClient)

    # Mark paper as local_only via SQLite materials table (matching WorkbenchStore schema).
    with closing(connect()) as db, db:
        db.execute(
            "UPDATE materials SET visibility_policy='local_only' WHERE id=?",
            (paper["id"],),
        )

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=FakeVlm,
    )

    # cloud_only is blocked at request time.
    with pytest.raises(HTTPException) as blocked:
        jobs.request(paper["id"], ParseRequest(mode="cloud_only"))
    assert blocked.value.status_code == 409
    assert "local_only" in blocked.value.detail

    # cloud_hybrid runs local_vlm fallback directly with zero cloud calls.
    jobs.request(paper["id"], ParseRequest(mode="cloud_hybrid"))
    jobs.step(jobs.read(paper["id"]))
    assert cloud_calls == []
    assert state.vlm_runs == 1
    assert get_paper(paper["id"])["parser_provider"] == "local_vlm"

    # Also test paper-level visibility_policy == "local_only" in direct _step_cloud_parse guard.
    with closing(connect()) as db, db:
        db.execute("DELETE FROM materials")
        stored = get_paper(paper["id"])
        stored["visibility_policy"] = "local_only"
        db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(stored), paper["id"]))

    jobs.request(paper["id"], ParseRequest(force=True, mode="cloud_hybrid"))
    job_payload = jobs.read(paper["id"])
    job_payload["provider"] = "cloud_only"
    jobs.step(job_payload)
    assert get_paper(paper["id"])["state"] == "error"
    assert "local_only" in get_paper(paper["id"])["error"]
    assert cloud_calls == []


def test_cloud_only_miss_uploads_and_polls_until_ready_and_hybrid_miss_falls_back(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    monkeypatch.setenv("XUNTU_CLOUD_API_KEY", "sk-cloud-upload")
    monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", "https://cloud.xuntu.example")

    connect, settings, paper, get_paper, state, FakeVlm = _setup_harness(
        tmp_path, parser_mode="cloud_hybrid", cloud_upload_on_miss=False
    )
    chunks_bytes, structure_bytes = _sample_artifacts(paper["sha256"], "Cloud polled result")
    req_log: list[tuple[str, str]] = []
    poll_count = {"n": 0}

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.content = json.dumps(payload).encode("utf-8")

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, content=None, headers=None):
            req_log.append(("POST", url))
            if url.endswith("/v1/parse/lookup"):
                return FakeResp(200, {"status": "miss"})
            if url.endswith("/v1/parse/jobs"):
                assert isinstance(content, (bytes, bytearray))
                assert headers["Content-Type"] == "application/pdf"
                assert headers["X-Source-Sha256"] == paper["sha256"]
                return FakeResp(202, {"job_id": "job_abc123", "status": "queued"})
            raise AssertionError(f"Unexpected POST {url}")

        def get(self, url, headers=None):
            req_log.append(("GET", url))
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                return FakeResp(
                    200,
                    {"status": "parsing", "progress": {"phase": "layout", "done": 1, "total": 1}},
                )
            return FakeResp(
                200,
                {
                    "status": "ready",
                    "backend": "cloud_gpu_v1",
                    "chunks_jsonl": chunks_bytes.decode("utf-8"),
                    "structure": globals_json_loads(structure_bytes),
                },
            )

    monkeypatch.setattr(httpx2, "Client", FakeClient)

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=FakeVlm,
    )

    # 1. cloud_hybrid miss with cloud_upload_on_miss=False falls back to local_vlm without uploading.
    jobs.request(paper["id"], ParseRequest(mode="cloud_hybrid"))
    jobs.step(jobs.read(paper["id"]))
    assert req_log == [("POST", "https://cloud.xuntu.example/v1/parse/lookup")]
    assert state.vlm_runs == 1
    assert get_paper(paper["id"])["parser_provider"] == "local_vlm"

    # 2. cloud_only miss submits PDF and polls until ready.
    req_log.clear()
    jobs.request(paper["id"], ParseRequest(force=True, mode="cloud_only"))
    job = jobs.read(paper["id"])
    job["settings"]["cloud_poll_interval"] = 0.05
    jobs.step(job)
    assert req_log == [
        ("POST", "https://cloud.xuntu.example/v1/parse/lookup"),
        ("POST", "https://cloud.xuntu.example/v1/parse/jobs"),
        ("GET", "https://cloud.xuntu.example/v1/parse/jobs/job_abc123"),
        ("GET", "https://cloud.xuntu.example/v1/parse/jobs/job_abc123"),
    ]
    ready = get_paper(paper["id"])
    assert ready["state"] == "ready"
    assert ready["parser_provider"] == "cloud_parse"
    assert ready["parse_provenance"]["backend"] == "cloud_gpu_v1"
    assert load_verified_parse(tmp_path, ready).blocks[0]["text"] == "Cloud polled result"


def test_cloud_parse_ssrf_blocks_private_and_metadata_ips(tmp_path, monkeypatch):
    for blocked in ("http://169.254.169.254/latest", "http://10.0.0.12:8080"):
        with pytest.raises(CloudParseError, match="安全边界拦截"):
            CloudParseClient({"cloud_parse_url": blocked})

    # Verify /api/settings/parser-check works cleanly for cloud_hybrid & cloud_only.
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "lib")
    (tmp_path / "lib").mkdir()
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    class HealthResp:
        status_code = 200

        def json(self):
            return {"version": "metrail-source@1"}

    class HealthClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            return HealthResp()

    monkeypatch.setattr(httpx2, "Client", HealthClient)

    with TestClient(main.app) as client:
        current = client.get("/api/settings").json()["values"]
        res = client.post(
            "/api/settings/parser-check",
            json={
                **current,
                "parser_mode": "cloud_hybrid",
                "cloud_parse_url": "https://cloud.xuntu.example",
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["mode"] == "cloud_hybrid"
        assert res.json()["ok"] is True
        assert res.json()["vlm_fallback_ok"] is False
