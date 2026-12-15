import json
import sqlite3
from contextlib import closing

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore


@pytest.fixture
def store(tmp_path):
    def connect():
        return sqlite3.connect(tmp_path / "test.sqlite")

    result = SettingsStore(connect)
    with closing(connect()) as db, db:
        result.initialize(db, RuntimeSettings(library_path=str(tmp_path)))
    return result


def test_settings_persist_and_environment_only_seeds_once(store, tmp_path):
    first = store.read()
    changed = {
        **first["values"],
        "vlm_url": "http://vlm.example:8010/v1/",
        "vlm_model": "qwen2.5vl:7b",
    }
    saved = store.save(SettingsChange(version=first["version"], values=changed))
    assert saved["values"]["vlm_url"] == "http://vlm.example:8010/v1"
    with closing(store.connect()) as db, db:
        store.initialize(db, RuntimeSettings(vlm_url="http://different.example/v1"))
    assert SettingsStore(store.connect).read() == saved
    with pytest.raises(HTTPException) as conflict:
        store.save(SettingsChange(version=first["version"], values=changed))
    assert conflict.value.status_code == 409
    invalid = {**saved["values"], "library_path": str(tmp_path / "missing")}
    with pytest.raises(HTTPException):
        store.save(SettingsChange(version=saved["version"], values=invalid))
    assert store.read() == saved


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/test",
        "http://user:pass@host",
        "http://host?token=x",
        "http://host/#x",
        "http://host:bad",
        "http://ho st",
    ],
)
def test_vlm_url_rejects_non_service_targets(url):
    with pytest.raises(ValidationError):
        RuntimeSettings(vlm_url=url)


def test_empty_library_disables_scan_and_timeouts_are_bounded(store):
    previous = store.read()
    value = store.save(
        SettingsChange(
            version=previous["version"], values={**previous["values"], "library_path": ""}
        )
    )
    assert value["values"]["library_path"] == ""
    with pytest.raises(ValidationError):
        RuntimeSettings(vlm_timeout=0)
    with pytest.raises(ValidationError):
        RuntimeSettings(vlm_render_scale=5.0)


def test_deprecated_metrail_settings_migrate_cleanly():
    migrated = RuntimeSettings.model_validate(
        {
            "parser_mode": "metrail",
            "parser_url": "http://legacy-metrail.example",
            "parser_user": "alice",
            "parser_ocr": False,
            "vlm_model": "gemini-2.5-flash",
            "vlm_provider": "google",
        }
    )
    assert migrated.parser_mode == "local_vlm"
    assert migrated.vlm_model == "gemini-2.5-flash"
    assert "parser_url" not in migrated.model_dump()


def test_runtime_paths_refresh_catalog_preserve_imports_and_survive_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from pypdf import PdfWriter

    from xuntu import main

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(old / "first.pdf")
    writer.write(new / "second.pdf")
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", old)
    for key, value in (("CATALOG", {}), ("CATALOG_COLLECTIONS", []), ("LIBRARY_STATUS", {})):
        monkeypatch.setattr(main, key, value)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.delenv("XUNTU_VLM_BASE_URL", raising=False)
    with TestClient(main.app) as client:
        first = client.get("/api/settings").json()
        entry = client.get("/api/library").json()["items"][0]
        paper = client.post("/api/papers", json={"library_id": entry["id"]}).json()
        before = client.get(f"/api/papers/{paper['id']}").json()
        changed = {**first["values"], "library_path": str(new), "vlm_url": "http://vlm.example/v1"}
        saved = client.put("/api/settings", json={"version": first["version"], "values": changed})
        assert saved.status_code == 200
        saved = saved.json()
        assert client.get("/api/library").json()["items"][0]["filename"] == "second.pdf"
        assert client.get(f"/api/papers/{paper['id']}").json() == before
        assert (
            client.put(
                "/api/settings", json={"version": first["version"], "values": changed}
            ).status_code
            == 409
        )
        assert client.get("/api/app-info").json()["paths"]["library"] == str(new)
    # Persistent settings win even if an obsolete environment value is invalid.
    monkeypatch.setenv("XUNTU_VLM_BASE_URL", "not-an-http-service")
    with TestClient(main.app) as client:
        assert client.get("/api/settings").json()["values"] == saved["values"]
        disabled = {**saved["values"], "library_path": ""}
        assert (
            client.put(
                "/api/settings", json={"version": saved["version"], "values": disabled}
            ).status_code
            == 200
        )
        assert client.get("/api/library").json()["total"] == 0
        assert client.get("/api/app-info").json()["paths"]["library"] == ""
        assert client.get(f"/api/papers/{paper['id']}").json() == before


def test_initial_settings_accept_legacy_relative_database_path(tmp_path, monkeypatch):
    from xuntu import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XUNTU_ZOTERO_DB", "relative/zotero.sqlite")
    assert main.initial_runtime_settings().zotero_database == str(
        tmp_path / "relative/zotero.sqlite"
    )


def test_unified_parser_settings_and_credential_status(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from xuntu import main

    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "lib")
    (tmp_path / "lib").mkdir()
    monkeypatch.setenv("XUNTU_VLM_API_KEY", "secret-should-not-leak")
    monkeypatch.setenv("XUNTU_VLM_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("XUNTU_VLM_MODEL", "qwen2.5vl:7b")

    with TestClient(main.app) as client:
        resp = client.get("/api/settings").json()
        assert resp["values"]["parser_mode"] == "local_vlm"
        assert resp["values"]["vlm_url"] == "http://127.0.0.1:11434/v1"
        assert resp["values"]["vlm_model"] == "qwen2.5vl:7b"
        assert resp["credentials"]["vlm_api_key"] is True
        assert "parser_api_key" not in resp["credentials"]
        assert "secret-should-not-leak" not in json.dumps(resp)


def test_ai_models_and_roles_validation_and_vlm_sync():
    # Binding VLM profile mirrors legacy vlm_* fields cleanly
    settings = RuntimeSettings(
        parser_mode="local_vlm",
        ai_models=[
            {
                "id": "m1",
                "name": "Vision Model",
                "provider": "google",
                "base_url": "",
                "model_name": "gemini-2.5-flash",
                "timeout": 150,
                "max_output_tokens": 16384,
                "use_proxy": True,
                "supports_vision": True,
            },
            {
                "id": "m2",
                "name": "Helper Model",
                "provider": "deepseek",
                "base_url": "",
                "model_name": "deepseek-chat",
                "timeout": 90,
                "max_output_tokens": 8192,
                "use_proxy": False,
                "supports_vision": False,
            },
        ],
        ai_roles={
            "vlm_profile_id": "m1",
            "agent_profile_id": "m2",
            "synthesis_profile_id": None,
        },
    )
    assert settings.vlm_provider == "google"
    assert settings.vlm_model == "gemini-2.5-flash"
    assert settings.vlm_timeout == 150
    assert settings.vlm_max_output_tokens == 16384
    assert settings.vlm_use_proxy is True

    # Duplicate profile IDs rejected
    with pytest.raises(ValidationError):
        RuntimeSettings(
            ai_models=[
                {"id": "dup", "name": "A", "provider": "google", "model_name": "gemini-2.5-flash"},
                {"id": "dup", "name": "B", "provider": "deepseek", "model_name": "deepseek-chat"},
            ]
        )

    # Dangling role assignment rejected
    with pytest.raises(ValidationError):
        RuntimeSettings(
            ai_models=[
                {"id": "m1", "name": "A", "provider": "google", "model_name": "gemini-2.5-flash"},
            ],
            ai_roles={"agent_profile_id": "missing"},
        )


def test_model_check_endpoint_uses_profile_credentials(tmp_path, monkeypatch):
    import httpx2
    from fastapi.testclient import TestClient

    from xuntu import main

    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "lib")
    (tmp_path / "lib").mkdir()
    monkeypatch.delenv("XUNTU_VLM_API_KEY", raising=False)
    monkeypatch.delenv("XUNTU_VLM_API_KEY_FILE", raising=False)

    captured_headers: list[dict[str, str]] = []

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"id": "deepseek-chat"}]}

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            captured_headers.append(dict(headers or {}))
            return FakeResponse()

    monkeypatch.setattr(httpx2, "Client", FakeClient)

    with TestClient(main.app) as client:
        current = client.get("/api/settings").json()
        profile_payload = {
            "id": "m_ds",
            "name": "DeepSeek Chat",
            "provider": "openai_compatible",
            "base_url": "https://api.deepseek.com/v1",
            "model_name": "deepseek-chat",
            "timeout": 60,
            "max_output_tokens": 8192,
            "use_proxy": False,
            "supports_vision": False,
        }
        saved_settings = client.put(
            "/api/settings",
            json={
                "version": current["version"],
                "values": {
                    **current["values"],
                    "ai_models": [profile_payload],
                },
            },
        )
        assert saved_settings.status_code == 200, saved_settings.text

        client.put(
            "/api/settings/credentials",
            json={"profile_keys": {"m_ds": "sk-profile-secret-8888"}},
        )
        res = client.post(
            "/api/settings/model-check",
            json=profile_payload,
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["compatible"] is True
        assert body["model_found"] is True
        assert "metrail-source@1" not in body["message"]
        assert captured_headers[0]["Authorization"] == "Bearer sk-profile-secret-8888"

        # Dynamic model listing works with just the key/endpoint and no fixed model_name
        listed = client.post(
            "/api/settings/list-models",
            json={
                "provider": "openai_compatible",
                "base_url": "https://api.deepseek.com/v1",
                "use_proxy": False,
                "profile_id": "m_ds",
            },
        )
        assert listed.status_code == 200, listed.text
        listed_body = listed.json()
        assert listed_body["count"] == 1
        assert listed_body["models"] == [{"id": "deepseek-chat", "label": "deepseek-chat"}]
        assert captured_headers[1]["Authorization"] == "Bearer sk-profile-secret-8888"


def test_cloud_parse_and_xuntu_cloud_profile_settings_validation():
    cloud_settings = RuntimeSettings(
        parser_mode="cloud_hybrid",
        cloud_parse_url="https://parse.xuntu.example/v1/",
        cloud_upload_on_miss=True,
        ai_models=[
            {
                "id": "xc1",
                "name": "寻途云网关",
                "provider": "xuntu_cloud",
                "base_url": "",
                "model_name": "",
                "supports_vision": True,
            }
        ],
        ai_roles={"vlm_profile_id": "xc1", "agent_profile_id": "xc1"},
    )
    assert cloud_settings.parser_mode == "cloud_hybrid"
    assert cloud_settings.cloud_parse_url == "https://parse.xuntu.example/v1"
    assert cloud_settings.cloud_upload_on_miss is True
    assert cloud_settings.vlm_provider == "xuntu_cloud"
    assert cloud_settings.vlm_model == ""

    cloud_only = RuntimeSettings(parser_mode="cloud_only")
    assert cloud_only.parser_mode == "cloud_only"

    with pytest.raises(ValidationError):
        RuntimeSettings(cloud_parse_url="http://user:pass@cloud.example")
