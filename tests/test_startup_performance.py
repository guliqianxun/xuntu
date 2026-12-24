"""Cold start: the service is ready before the library scan and without the AI SDKs (#48)."""

import os
import sqlite3
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.agent.registry import AgentSkillPack, PiAgentRegistry

HEAVY_SDKS = ("pydantic_ai", "openai", "google.genai")


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    library = tmp_path / "library"
    library.mkdir()
    for index in range(1500):
        (library / f"Author - 2024 - Paper {index:04d}.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", library)
    for key, value in (("CATALOG", {}), ("CATALOG_COLLECTIONS", []), ("LIBRARY_STATUS", {})):
        monkeypatch.setattr(main, key, value)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    return main.app


def test_service_is_ready_before_the_library_scan_finishes(isolated_app, monkeypatch):
    release, finished = threading.Event(), threading.Event()
    scan = main._refresh_library_catalog

    def slow_scan() -> None:
        release.wait(timeout=5)
        scan()
        finished.set()

    monkeypatch.setattr(main, "_refresh_library_catalog", slow_scan)
    with TestClient(isolated_app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/papers").status_code == 200
        assert not finished.is_set(), "startup waited for the library scan"
        release.set()
        listing = client.get("/api/library", params={"limit": 100}).json()
        assert listing["total"] == 1500
        assert listing["status"]["mode"] == "directory"


@pytest.mark.parametrize("error", [OSError("目录不可读"), sqlite3.OperationalError("库被锁住")])
def test_library_scan_failure_does_not_block_startup(isolated_app, monkeypatch, error):
    def broken_scan() -> None:
        raise error

    monkeypatch.setattr(main, "_refresh_library_catalog", broken_scan)
    with TestClient(isolated_app) as client:
        assert client.get("/api/health").status_code == 200
        listing = client.get("/api/library").json()
        assert listing["total"] == 0
        assert listing["status"]["error"] == str(error)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/organization", None),
        ("POST", "/api/organization/batch-memberships", {"paper_ids": [], "collection_ids": []}),
        ("GET", "/api/sync/collections", None),
        ("GET", "/api/agent/sessions", None),
        ("GET", "/api/bootstrap", None),
    ],
)
def test_organization_readers_wait_for_the_startup_zotero_sync(
    isolated_app, monkeypatch, method, path, body
):
    # The scan writes the Zotero sync and bumps the organization version; a client reading
    # the version before that would get a 409 on its next write.
    release = threading.Event()
    scan = main._refresh_library_catalog

    def slow_scan() -> None:
        release.wait(timeout=5)
        scan()

    monkeypatch.setattr(main, "_refresh_library_catalog", slow_scan)
    with TestClient(isolated_app) as client:
        answer: dict = {}
        reader = threading.Thread(
            target=lambda: answer.update(r=client.request(method, path, json=body))
        )
        reader.start()
        reader.join(timeout=0.5)
        assert reader.is_alive(), f"{path} answered before the startup scan finished"
        release.set()
        reader.join(timeout=10)
        assert answer["r"].status_code < 500


def test_a_scan_thread_that_never_starts_leaves_nothing_waiting(monkeypatch):
    def cannot_start(self) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", cannot_start)
        with pytest.raises(RuntimeError):
            main._start_library_scan()
    assert main.STARTUP_SYNC_DONE.is_set()


def test_startup_failure_still_waits_for_the_scan_before_releasing_the_data_lock(
    isolated_app, monkeypatch
):
    release, finished = threading.Event(), threading.Event()
    scan = main._refresh_library_catalog

    def slow_scan() -> None:
        release.wait(timeout=5)
        scan()
        finished.set()

    def broken_start() -> None:
        raise RuntimeError("worker failed to start")

    monkeypatch.setattr(main, "_refresh_library_catalog", slow_scan)
    monkeypatch.setattr(main.WEB_IMPORTER, "start", broken_start)
    threading.Timer(0.3, release.set).start()
    with pytest.raises(RuntimeError), TestClient(isolated_app):
        pass
    assert finished.is_set(), "the data lock was released while the scan was still running"


def _run(code: str, tmp_path) -> str:
    env = {
        **os.environ,
        "XUNTU_DATA": str(tmp_path / "data"),
        "XUNTU_LIBRARY": str(tmp_path / "library"),
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=True,
    )
    return result.stdout.strip()


def test_importing_the_app_does_not_load_the_ai_sdks(tmp_path):
    loaded = _run(
        f"import sys, xuntu.main; print(','.join(m for m in {HEAVY_SDKS!r} if m in sys.modules))",
        tmp_path,
    )
    assert loaded == ""


def test_agent_skill_packs_still_load_on_first_use(tmp_path):
    packs = _run(
        "import sys, xuntu.main as m; "
        "packs = [p['pack_id'] for p in m.PI_AGENT.registry.capabilities_payload()]; "
        "print(','.join(packs), 'pydantic_ai' in sys.modules)",
        tmp_path,
    )
    assert packs == (
        "library_core,literature_discovery,rss_subscriptions,pi_mentor,formula_rendering,topic_canvas"
        " True"
    )


def _pack(pack_id: str, action: str) -> AgentSkillPack:
    return AgentSkillPack(
        pack_id=pack_id,
        title=pack_id,
        description="",
        tool_names=(),
        action_types=(action,),
        register_tools=lambda agent: None,
        execute_proposal=lambda deps, proposal: None,
    )


def test_packs_registered_before_defaults_load_keep_their_order_and_overrides():
    loads: list[int] = []

    def defaults() -> list[AgentSkillPack]:
        loads.append(1)
        return [_pack("core", "a"), _pack("shared", "b")]

    registry = PiAgentRegistry(defaults=defaults)
    registry.register(_pack("pro", "c"))  # What the Pro add-on does at import time.
    registry.register(_pack("shared", "b2"))
    assert loads == []
    assert [pack.pack_id for pack in registry.packs()] == ["core", "shared", "pro"]
    assert registry.packs()[1].action_types == ("b2",)
    assert loads == [1]
