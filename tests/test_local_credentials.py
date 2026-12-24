"""Tests for local write-only API credential storage and resolution precedence."""

from __future__ import annotations

import json
import os

from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core import credentials
from xuntu.core.ai_provider import resolve_ai_api_key


def test_local_credentials_write_only_api_and_resolution(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "library"
    data_dir.mkdir()
    library_dir.mkdir()
    monkeypatch.setattr(main, "DATA", data_dir)
    monkeypatch.setattr(main, "LIBRARY", library_dir)
    for var in (
        "XUNTU_VLM_API_KEY",
        "XUNTU_VLM_API_KEY_FILE",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "XUNTU_MODEL_API_KEY",
        "XUNTU_MODEL_API_KEY_FILE",
    ):
        monkeypatch.delenv(var, raising=False)

    with TestClient(main.app) as client:
        # Initially empty
        init = client.get("/api/settings").json()
        assert init["credentials"]["vlm_api_key"] is False
        assert init["credential_masks"] == {}

        # Save VLM + Google keys via PUT /api/settings/credentials (deprecated parser_api_key is ignored)
        secret_vlm = "sk-test-1234567890abcd"
        secret_google = "AIzaSyTestKey9876543210"
        saved = client.put(
            "/api/settings/credentials",
            json={
                "vlm_api_key": secret_vlm,
                "google_api_key": secret_google,
                "parser_api_key": "ignored-legacy",
                "key_services": {
                    "vlm_api_key": {
                        "provider": "openai_compatible",
                        "base_url": "https://api.openai.com/v1",
                    },
                    "google_api_key": {"provider": "google"},
                },
            },
        )
        assert saved.status_code == 200
        body = saved.json()
        assert body["credentials"]["vlm_api_key"] is True
        assert body["credentials"]["google_api_key"] is True
        assert "parser_api_key" not in body["credentials"]
        # Never expose plaintext secrets in any response!
        raw_text = json.dumps(body)
        assert secret_vlm not in raw_text
        assert secret_google not in raw_text
        assert body["credential_masks"]["vlm_api_key"] == "sk-••••abcd"
        assert body["credential_masks"]["google_api_key"] == "AIz••••3210"

        # GET /api/settings also masks secrets cleanly
        after_get = client.get("/api/settings").json()
        assert secret_vlm not in json.dumps(after_get)
        assert after_get["credential_masks"]["vlm_api_key"] == "sk-••••abcd"

        # Runtime resolvers pick up locally stored keys
        assert resolve_ai_api_key("openai_compatible", "https://api.openai.com/v1") == secret_vlm
        assert (
            resolve_ai_api_key("google", "https://generativelanguage.googleapis.com")
            == secret_google
        )
        assert (
            resolve_ai_api_key("openai_compatible", "https://api.openai.com/v1", scope="model")
            == secret_vlm
        )

        if os.name == "nt":
            raw_disk_text = (data_dir / ".credentials.json").read_text(encoding="utf-8")
            assert secret_vlm not in raw_disk_text
            assert secret_google not in raw_disk_text
            raw_disk = json.loads(raw_disk_text)
            assert raw_disk["vlm_api_key"].startswith("dpapi:v1:")
            assert raw_disk["google_api_key"].startswith("dpapi:v1:")

        # Environment variables take precedence over local keys
        monkeypatch.setenv("XUNTU_VLM_API_KEY", "sk-env-override-9999")
        monkeypatch.setenv("XUNTU_VLM_BASE_URL", "https://api.openai.com/v1")
        assert (
            resolve_ai_api_key("openai_compatible", "https://api.openai.com/v1")
            == "sk-env-override-9999"
        )
        monkeypatch.delenv("XUNTU_VLM_API_KEY")

        # Reject invalid control characters / embedded whitespace
        bad = client.put(
            "/api/settings/credentials",
            json={"vlm_api_key": "sk-bad key with space"},
        )
        assert bad.status_code == 422
        too_long = "sk-" + "x" * 600
        bad = client.put("/api/settings/credentials", json={"vlm_api_key": too_long})
        assert bad.status_code == 422
        assert too_long not in bad.text

        # Clear keys cleanly
        cleared = client.put(
            "/api/settings/credentials",
            json={"vlm_api_key": "", "google_api_key": ""},
        )
        assert cleared.status_code == 200
        assert cleared.json()["credential_masks"] == {}
        assert not (data_dir / ".credentials.json").exists()


def test_profile_credentials_isolation_fallback_and_cleanup(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "library"
    data_dir.mkdir()
    library_dir.mkdir()
    monkeypatch.setattr(main, "DATA", data_dir)
    monkeypatch.setattr(main, "LIBRARY", library_dir)
    for var in (
        "XUNTU_VLM_API_KEY",
        "XUNTU_VLM_API_KEY_FILE",
        "XUNTU_MODEL_API_KEY",
        "XUNTU_MODEL_API_KEY_FILE",
    ):
        monkeypatch.delenv(var, raising=False)

    with TestClient(main.app) as client:
        secret_shared = "sk-shared-fallback-9999"
        secret_alpha = "sk-alpha-profile-1111"
        secret_beta = "sk-beta-profile-2222"

        def service(host: str) -> dict[str, str]:
            return {"provider": "openai_compatible", "base_url": f"https://{host}/v1"}

        saved = client.put(
            "/api/settings/credentials",
            json={
                "vlm_api_key": secret_shared,
                "profile_keys": {
                    "m_alpha": secret_alpha,
                    "m_beta": secret_beta,
                },
                "key_services": {"vlm_api_key": service("api.third.com")},
                "profile_key_services": {
                    "m_alpha": service("api.example.com"),
                    "m_beta": service("api.other.com"),
                },
            },
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        dumped = json.dumps(body)
        assert (
            secret_alpha not in dumped and secret_beta not in dumped and secret_shared not in dumped
        )
        assert body["profile_credential_masks"] == {
            "m_alpha": "sk-••••1111",
            "m_beta": "sk-••••2222",
        }

        assert (
            resolve_ai_api_key(
                "openai_compatible", "https://api.example.com/v1", profile_id="m_alpha"
            )
            == secret_alpha
        )
        assert (
            resolve_ai_api_key("openai_compatible", "https://api.other.com/v1", profile_id="m_beta")
            == secret_beta
        )
        # Unassigned profile inherits shared provider key cleanly
        assert (
            resolve_ai_api_key(
                "openai_compatible", "https://api.third.com/v1", profile_id="m_other"
            )
            == secret_shared
        )

        # Clearing shared key preserves per-profile keys
        after_clear_shared = client.put(
            "/api/settings/credentials", json={"vlm_api_key": ""}
        ).json()
        assert after_clear_shared["credential_masks"] == {}
        assert after_clear_shared["profile_credential_masks"]["m_alpha"] == "sk-••••1111"
        assert (data_dir / ".credentials.json").exists()

        # Clearing per-profile keys removes file once everything is empty
        final = client.put(
            "/api/settings/credentials",
            json={"profile_keys": {"m_alpha": "", "m_beta": ""}},
        ).json()
        assert final["profile_credential_masks"] == {}
        assert not (data_dir / ".credentials.json").exists()


def test_dpapi_at_rest_legacy_plaintext_upgrade_and_cloud_key(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cred_file = data_dir / ".credentials.json"

    legacy_vlm = "sk-legacy-plain-1234"
    legacy_prof = "sk-legacy-prof-5678"
    cloud_key = "xc-cloud-secret-9999"

    # Legacy plaintext JSON must be transparently readable.
    cred_file.write_text(
        json.dumps(
            {
                "vlm_api_key": legacy_vlm,
                "profile_keys": {"p1": legacy_prof},
            }
        ),
        encoding="utf-8",
    )
    assert credentials.read_local_credentials(data_dir) == {"vlm_api_key": legacy_vlm}
    assert credentials.get_local_credential("vlm_api_key", data_dir) == legacy_vlm
    assert credentials.read_profile_credentials(data_dir) == {"p1": legacy_prof}
    assert credentials.local_credential_masks(data_dir) == {"vlm_api_key": "sk-••••1234"}

    # Saving xuntu_cloud_api_key persists, masks, and upgrades legacy plaintext entries to DPAPI on Windows.
    saved = credentials.save_local_credentials({"xuntu_cloud_api_key": cloud_key}, data_dir)
    assert saved == {"vlm_api_key": legacy_vlm, "xuntu_cloud_api_key": cloud_key}
    assert credentials.get_local_credential("xuntu_cloud_api_key", data_dir) == cloud_key
    assert credentials.local_credential_masks(data_dir) == {
        "vlm_api_key": "sk-••••1234",
        "xuntu_cloud_api_key": "xc-••••9999",
    }
    assert credentials.local_profile_credential_masks(data_dir) == {"p1": "sk-••••5678"}

    disk_text = cred_file.read_text(encoding="utf-8")
    disk_json = json.loads(disk_text)
    if os.name == "nt":
        assert legacy_vlm not in disk_text
        assert legacy_prof not in disk_text
        assert cloud_key not in disk_text
        assert disk_json["vlm_api_key"].startswith("dpapi:v1:")
        assert disk_json["xuntu_cloud_api_key"].startswith("dpapi:v1:")
        assert disk_json["profile_keys"]["p1"].startswith("dpapi:v1:")
