import hashlib
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter

from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore
from xuntu.library.paper_store import PaperStore
from xuntu.parsing.local_vlm import LocalVlmError
from xuntu.parsing.parse_jobs import ParseJobs, ParseRequest


@pytest.fixture
def harness(tmp_path):
    def connect():
        return sqlite3.connect(tmp_path / "xuntu.sqlite3")

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="local_vlm",
                vlm_url="http://vlm.example/v1",
                vlm_model="qwen2.5vl:7b",
            ),
        )
        ParseJobs.initialize(db)
    settings = SettingsStore(connect)
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    snapshot = tmp_path / "fixture.pdf"
    writer.write(snapshot)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        snapshot, {"title": "Synthetic", "filename": "fixture.pdf"}
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    class State:
        runs = 0
        urls = []
        fail_once = False
        corrupt_structure = False

    state = State()

    class FakeVlm:
        def __init__(self, config):
            self.config = config
            state.urls.append(config["vlm_url"])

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
            state.runs += 1
            assert hashlib.sha256(pdf_path.read_bytes()).hexdigest() == paper["sha256"]
            if state.fail_once:
                raise LocalVlmError("temporary vlm error")
            structure = {
                "schema": "metrail-source@1",
                "source_sha256": paper["sha256"],
                "page_base": 0,
                "offset_unit": "unicode_codepoint",
                "coordinates": "pdf_points_top_left",
                "pages": [
                    {
                        "index": 0,
                        "width": 600,
                        "height": 800,
                        "tables": [],
                        "text_layers": [
                            {
                                "id": "layer",
                                "text": "fixture",
                                "units": [
                                    {
                                        "id": "unit",
                                        "kind": "word",
                                        "text": "fixture",
                                        "start": 0,
                                        "end": 7,
                                        "bbox": {"x0": 10, "y0": 10, "x1": 100, "y1": 30},
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
            structure["snapshot_id"] = hashlib.sha256(
                json.dumps(structure, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
            if state.corrupt_structure:
                structure["pages"][0]["text_layers"][0]["text"] = "tampered"
            return json.dumps({"id": "chunk", "page": 0, "text": "fixture"}).encode(), json.dumps(
                structure
            ).encode()

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=FakeVlm,
    )
    return jobs, state, paper, settings, tmp_path


def test_complete_parse_preserves_source_notes_and_snapshots_configuration(harness):
    jobs, state, paper, settings, root = harness
    directory = root / paper["id"]
    (directory / "notes.txt").write_text("untouched", encoding="utf-8")
    original = (directory / "source.pdf").read_bytes()
    jobs.request(paper["id"], ParseRequest())
    jobs.request(paper["id"], ParseRequest())
    current = settings.read()
    settings.save(
        SettingsChange(
            version=current["version"],
            values={**current["values"], "vlm_url": "http://new.example/v1"},
        )
    )
    jobs.step(jobs.read(paper["id"]))
    saved = jobs.get_paper(paper["id"])
    assert saved["state"] == "ready" and saved["block_count"] == 1
    assert saved["parse_provenance"]["source_sha256"] == paper["sha256"]
    assert state.runs == 1 and state.urls == ["http://vlm.example/v1"]
    assert (directory / "source.pdf").read_bytes() == original
    assert (directory / "notes.txt").read_text(encoding="utf-8") == "untouched"
    assert json.loads((directory / "document.json").read_text(encoding="utf-8"))[0]["page"] == 1
    assert jobs.request(paper["id"], ParseRequest())["state"] == "ready"


def test_failed_vlm_requires_explicit_retry(harness):
    jobs, state, paper, _, _ = harness
    state.fail_once = True
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))
    assert jobs.get_paper(paper["id"])["state"] == "error"
    with pytest.raises(HTTPException) as exc:
        jobs.request(paper["id"], ParseRequest())
    assert exc.value.status_code == 409
    state.fail_once = False
    jobs.request(paper["id"], ParseRequest(retry=True))
    jobs.step(jobs.read(paper["id"]))
    assert jobs.get_paper(paper["id"])["state"] == "ready"
    assert state.runs == 2


@pytest.mark.parametrize("state", [{}, {"state": None}, {"state": 5}])
def test_a_paper_whose_state_does_not_read_can_be_parsed(harness, state):
    jobs, _, paper, _, _ = harness
    stored = {key: value for key, value in paper.items() if key != "state"} | state
    with closing(jobs.connect()) as db, db:
        db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(stored), paper["id"]))
    assert jobs.request(paper["id"], ParseRequest())["state"] == "queued"
    jobs.step(jobs.read(paper["id"]))
    assert jobs.get_paper(paper["id"])["state"] == "ready"


def test_a_paper_deleted_while_its_parse_is_asked_for_is_not_found(harness):
    jobs, _, paper, _, _ = harness

    def deleted_after(ident):
        with closing(jobs.connect()) as db, db:
            db.execute("DELETE FROM papers WHERE id=?", (ident,))
        return paper

    jobs.get_paper = deleted_after
    with pytest.raises(HTTPException) as exc:
        jobs.request(paper["id"], ParseRequest())
    assert exc.value.status_code == 404


def test_mismatched_results_are_not_published(harness):
    jobs, state, paper, _, root = harness
    state.corrupt_structure = True
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))
    assert jobs.get_paper(paper["id"])["state"] == "error"
    assert not (root / paper["id"] / "document.json").exists()


def test_legacy_metrail_job_fails_gracefully_and_legacy_ready_artifacts_remain_readable(harness):
    jobs, _, paper, _, root = harness
    jobs.request(paper["id"], ParseRequest())
    legacy_job = jobs.read(paper["id"])
    legacy_job["provider"] = "metrail"
    jobs.step(legacy_job)
    failed = jobs.get_paper(paper["id"])
    assert failed["state"] == "error"
    assert "Metrail" in failed["error"]

    # Historical metrail-ready artifacts stay readable via parse-result router.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xuntu.parsing.parse_jobs import create_parse_router

    chunks = json.dumps({"id": "chunk", "page": 0, "text": "legacy fixture"}).encode()
    structure = {
        "schema": "metrail-source@1",
        "source_sha256": paper["sha256"],
        "page_base": 0,
        "offset_unit": "unicode_codepoint",
        "coordinates": "pdf_points_top_left",
        "pages": [
            {
                "index": 0,
                "width": 600,
                "height": 800,
                "tables": [],
                "text_layers": [
                    {
                        "id": "layer",
                        "text": "legacy fixture",
                        "units": [
                            {
                                "id": "unit",
                                "kind": "word",
                                "text": "legacy fixture",
                                "start": 0,
                                "end": 14,
                                "bbox": {"x0": 10, "y0": 10, "x1": 100, "y1": 30},
                            }
                        ],
                    }
                ],
            }
        ],
    }
    structure["snapshot_id"] = hashlib.sha256(
        json.dumps(structure, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    jobs._publish_artifacts(
        jobs.read(paper["id"]),
        jobs.get_paper(paper["id"]),
        chunks=chunks,
        raw_structure=json.dumps(structure).encode(),
        provider="metrail",
        service_url="https://legacy.metrail.example",
        backend="pdfplumber",
    )
    app = FastAPI()
    app.include_router(
        create_parse_router(
            jobs=jobs, get_paper=jobs.get_paper, public=lambda value: value, data_root=lambda: root
        )
    )
    with TestClient(app) as client:
        res = client.get(f"/api/papers/{paper['id']}/parse-result")
        assert res.status_code == 200
        assert res.json()["blocks"][0]["text"] == "legacy fixture"


def test_parse_result_rejects_changed_artifacts_and_source(harness):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xuntu.parsing.parse_jobs import create_parse_router

    jobs, _, paper, _, root = harness
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))
    app = FastAPI()
    app.include_router(
        create_parse_router(
            jobs=jobs, get_paper=jobs.get_paper, public=lambda value: value, data_root=lambda: root
        )
    )
    url = f"/api/papers/{paper['id']}/parse-result"
    artifact = root / paper["id"] / jobs.get_paper(paper["id"])["parse_artifact"]
    original = artifact.read_bytes()
    with TestClient(app) as client:
        assert client.get(url).json()["blocks"][0]["text"] == "fixture"
        assert client.get(url + "?format=jsonl").content == original
        assert client.get(url + "?format=structure").status_code == 200
        mats = client.get(url + "?format=materials")
        assert mats.status_code == 200
        assert "items" in mats.json()
        artifact.write_bytes(b"changed")
        assert client.get(url).status_code == 409
        assert client.get(url + "?format=materials").status_code == 409
        artifact.write_bytes(original)
        (root / paper["id"] / "source.pdf").write_bytes(b"changed")
        assert client.get(url + "?format=jsonl").status_code == 409


def test_local_vlm_job_end_to_end_and_force_reparse_and_cancel(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xuntu.parsing.parse_artifacts import load_verified_parse
    from xuntu.parsing.parse_jobs import create_parse_router
    from xuntu.parsing.source_builder import PageBlock, ParsedPage, build_canonical_artifacts

    def connect():
        return sqlite3.connect(tmp_path / "xuntu.sqlite3")

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="local_vlm",
                vlm_url="http://127.0.0.1:11434/v1",
                vlm_model="qwen2.5vl:7b",
            ),
        )
        ParseJobs.initialize(db)
    settings = SettingsStore(connect)
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    snapshot = tmp_path / "vlm.pdf"
    writer.write(snapshot)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        snapshot, {"title": "VLM Paper", "filename": "vlm.pdf"}
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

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
            if on_progress:
                on_progress(
                    {"phase": "vlm_parse", "backend": self.cfg["vlm_model"], "done": 1, "total": 1}
                )
            return build_canonical_artifacts(
                pages=[
                    ParsedPage(
                        index=0,
                        width=600.0,
                        height=800.0,
                        blocks=[
                            PageBlock(
                                text="VLM extracted line",
                                kind="paragraph",
                                bbox={"x0": 60.0, "y0": 80.0, "x1": 540.0, "y1": 120.0},
                            )
                        ],
                    )
                ],
                source_sha256=source_sha256,
                source_name=source_name,
                parser="local-vlm",
                config={"model": self.cfg["vlm_model"]},
                parser_metadata={"model": self.cfg["vlm_model"]},
                duration_ms=42,
            )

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
    assert ready["parse_provenance"]["protocol"] == "metrail-source@1"

    verified = load_verified_parse(tmp_path, ready)
    assert verified.blocks[0]["text"] == "VLM extracted line"

    from xuntu.reader.reader_machine_text import load_machine_text

    machine_layout = load_machine_text(tmp_path, ready, get_paper=get_paper)
    assert machine_layout["schema"] == "mineru-layout@1"
    assert machine_layout["pages"][0]["status"] == "supported"
    span = machine_layout["pages"][0]["spans"][0]
    assert span["text"] == "VLM extracted line"
    assert span["bbox"] == [60.0, 80.0, 540.0, 120.0]
    assert span["pdf_rect"] == [60.0, 680.0, 540.0, 720.0]

    app = FastAPI()
    app.include_router(
        create_parse_router(
            jobs=jobs, get_paper=get_paper, public=lambda v: v, data_root=lambda: tmp_path
        )
    )
    with TestClient(app) as client:
        assert (
            client.get(f"/api/papers/{paper['id']}/parse-result").json()["blocks"][0]["text"]
            == "VLM extracted line"
        )
        doc_resp = client.get(f"/api/papers/{paper['id']}/parse-result?format=document")
        assert doc_resp.status_code == 200
        assert doc_resp.json()["pages"][0]["blocks"][0]["text"] == "VLM extracted line"
        md_resp = client.get(f"/api/papers/{paper['id']}/parse-result?format=markdown")
        assert md_resp.status_code == 200
        assert "VLM extracted line" in md_resp.text
        # Force re-parse queues a new run, and cancelling restores the prior ready state cleanly.
        reparsed = client.post(f"/api/papers/{paper['id']}/parse", json={"force": True})
        assert reparsed.status_code == 202
        assert reparsed.json()["state"] == "queued"
        cancelled = client.post(f"/api/papers/{paper['id']}/parse/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == "ready"
        assert cancelled.json()["parser_provider"] == "local_vlm"


def test_cancel_vlm_restores_ready_and_clears_active_run(harness):
    jobs, _, paper, _, _ = harness
    jobs.request(paper["id"], ParseRequest())
    jobs.step(jobs.read(paper["id"]))
    assert jobs.get_paper(paper["id"])["state"] == "ready"
    jobs.request(paper["id"], ParseRequest(force=True))
    assert jobs.get_paper(paper["id"])["state"] == "queued"
    after = jobs.cancel(paper["id"])
    assert after["state"] == "ready"


def test_chunked_local_vlm_job_checkpoints_defers_503_and_survives_restart(tmp_path):
    import time

    from xuntu.parsing.local_vlm import ChunkParseResult, LocalVlmParser, save_checkpoint_page
    from xuntu.parsing.source_builder import PageBlock, ParsedPage

    def connect():
        return sqlite3.connect(tmp_path / "xuntu.sqlite3")

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="local_vlm",
                vlm_provider="google",
                vlm_model="gemini-2.5-flash",
            ),
        )
        ParseJobs.initialize(db)
    settings = SettingsStore(connect)
    writer = PdfWriter()
    for _ in range(5):
        writer.add_blank_page(width=600, height=800)
    snapshot = tmp_path / "chunked.pdf"
    writer.write(snapshot)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        snapshot, {"title": "Chunked Paper", "filename": "chunked.pdf"}
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    calls: list[list[int]] = []
    fail_page_zero_once = {"failed": False}

    class ChunkedFakeVlm(LocalVlmParser):
        def parse_pdf_chunk(
            self,
            pdf_path,
            pdf_info,
            page_indices,
            *,
            checkpoint_dir,
            already_done=0,
            chunk_index=1,
            total_chunks=1,
            resumed_count=0,
            max_attempts=4,
            concurrency=None,
            on_progress=None,
            is_cancelled=None,
            started=None,
        ):
            calls.append(list(page_indices))
            res = ChunkParseResult(
                metadata={"provider": "google", "model": self.connection.model_name}
            )
            for idx in page_indices:
                if idx == 0 and not fail_page_zero_once["failed"]:
                    fail_page_zero_once["failed"] = True
                    res.transient_failures[0] = "HTTP 503 UNAVAILABLE"
                    res.throttled = True
                    continue
                page = ParsedPage(
                    index=idx,
                    width=600.0,
                    height=800.0,
                    blocks=[PageBlock(text=f"Chunked page {idx + 1}")],
                )
                save_checkpoint_page(checkpoint_dir, page)
                res.newly_parsed.append(idx)
                res.completed_pages.append(idx)
            return res

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=ChunkedFakeVlm,
    )
    jobs.request(paper["id"], ParseRequest())

    # Tick 1: processes first chunk [0, 1, 2, 3]; page 0 hits 503 and is deferred, pages 1-3 checkpointed!
    jobs.step(jobs.read(paper["id"]))
    mid = get_paper(paper["id"])
    assert mid["state"] == "parsing"
    assert mid["parse_progress"]["done"] == 3
    assert mid["parse_progress"]["total"] == 5
    assert jobs.read(paper["id"])["vlm_deferred_pages"] == [0]

    # Simulate process restart with a fresh ParseJobs instance: auto-requeues and finishes from checkpoint!
    restarted = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        vlm_factory=ChunkedFakeVlm,
    )
    restarted.start()
    try:
        deadline = time.time() + 5.0
        while time.time() < deadline and get_paper(paper["id"])["state"] != "ready":
            time.sleep(0.05)
    finally:
        restarted.close()

    done = get_paper(paper["id"])
    assert done["state"] == "ready"
    assert done["block_count"] == 5
    assert calls == [[0, 1, 2, 3], [0, 4]]
    assert not (tmp_path / paper["id"] / ".vlm_checkpoint").exists()


def test_cloud_parse_artifacts_and_restart_recovery(tmp_path):
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xuntu.parsing.cloud_parse import CloudLookupResult
    from xuntu.parsing.parse_jobs import create_parse_router
    from xuntu.parsing.source_builder import PageBlock, ParsedPage, build_canonical_artifacts

    def connect():
        return sqlite3.connect(tmp_path / "xuntu.sqlite3")

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="cloud_hybrid",
                cloud_parse_url="http://127.0.0.1:9001",
            ),
        )
        ParseJobs.initialize(db)
    settings = SettingsStore(connect)
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    snapshot = tmp_path / "cloud.pdf"
    writer.write(snapshot)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        snapshot, {"title": "Cloud Paper", "filename": "cloud.pdf"}
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    class FakeCloud:
        base_url = "http://127.0.0.1:9001"

        def __init__(self, values):
            self.values = values

        def lookup_sha256(self, source_sha256, page_count):
            chunks, raw_struct = build_canonical_artifacts(
                pages=[
                    ParsedPage(
                        index=0,
                        width=600.0,
                        height=800.0,
                        blocks=[PageBlock(text="Cloud cached line")],
                    )
                ],
                source_sha256=source_sha256,
                source_name="cloud.pdf",
                parser="cloud-cache",
                config={"mode": "cloud_hybrid"},
                parser_metadata={"backend": "cloud_cache"},
                duration_ms=5,
            )
            return CloudLookupResult(
                hit=True,
                chunks=chunks,
                raw_structure=raw_struct,
                backend="cloud_cache",
                service_url=self.base_url,
            )

    jobs = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        cloud_factory=FakeCloud,
    )
    jobs.request(paper["id"], ParseRequest())
    # Simulate process interruption while parsing in cloud_hybrid mode.
    jobs.update(jobs.read(paper["id"]), state="parsing")
    restarted = ParseJobs(
        connect=connect,
        data_root=lambda: tmp_path,
        settings=settings,
        get_paper=get_paper,
        cloud_factory=FakeCloud,
    )
    restarted.start()
    try:
        deadline = time.time() + 5.0
        while time.time() < deadline and get_paper(paper["id"])["state"] != "ready":
            time.sleep(0.05)
    finally:
        restarted.close()

    ready = get_paper(paper["id"])
    assert ready["state"] == "ready"
    assert ready["parser_provider"] == "cloud_parse"

    app = FastAPI()
    app.include_router(
        create_parse_router(
            jobs=restarted,
            get_paper=get_paper,
            public=lambda v: v,
            data_root=lambda: tmp_path,
        )
    )
    with TestClient(app) as client:
        assert (
            client.get(f"/api/papers/{paper['id']}/parse-result").json()["blocks"][0]["text"]
            == "Cloud cached line"
        )
        assert (
            client.get(f"/api/papers/{paper['id']}/parse-result?format=document").json()["pages"][
                0
            ]["blocks"][0]["text"]
            == "Cloud cached line"
        )
        assert (
            "Cloud cached line"
            in client.get(f"/api/papers/{paper['id']}/parse-result?format=markdown").text
        )
