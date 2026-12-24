"""Contract tests for per-profile key origin-binding and xuntu_cloud sub-packaging proxy."""

from __future__ import annotations

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.openai import OpenAIChatModel

from xuntu import main
from xuntu.core.ai_provider import (
    PROFILE_ORIGIN_MISMATCH_MESSAGE,
    AIProviderError,
    ModelConnection,
    ai_credential_status,
    build_pydantic_ai_model,
    check_ai_connection,
    list_ai_models,
    resolve_ai_api_key,
    resolve_role_model_config,
)


def _clear_ai_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "XUNTU_VLM_API_KEY",
        "XUNTU_VLM_API_KEY_FILE",
        "XUNTU_VLM_BASE_URL",
        "XUNTU_VLM_ALLOWED_ORIGINS",
        "XUNTU_MODEL_API_KEY",
        "XUNTU_MODEL_API_KEY_FILE",
        "XUNTU_MODEL_BASE_URL",
        "XUNTU_MODEL_ALLOWED_ORIGINS",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "XUNTU_CLOUD_API_KEY",
        "XUNTU_CLOUD_API_KEY_FILE",
        "XUNTU_CLOUD_BASE_URL",
        "XUNTU_CLOUD_ALLOWED_ORIGINS",
    ):
        monkeypatch.delenv(var, raising=False)


def test_profile_key_origin_binding_blocks_url_mismatch_and_unsaved_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "lib")
    (tmp_path / "lib").mkdir()
    _clear_ai_env(monkeypatch)

    outbound_calls: list[str] = []

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"id": "gpt-4o"}]}

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            outbound_calls.append(url)
            return FakeResponse()

    monkeypatch.setattr(httpx2, "Client", FakeClient)

    with TestClient(main.app) as client:
        current = client.get("/api/settings").json()
        saved_profile = {
            "id": "p_bound",
            "name": "Trusted Provider",
            "provider": "openai_compatible",
            "base_url": "https://trusted.example.com/v1",
            "model_name": "gpt-4o",
            "timeout": 60,
            "max_output_tokens": 4096,
            "use_proxy": False,
            "supports_vision": True,
        }
        assert (
            client.put(
                "/api/settings",
                json={
                    "version": current["version"],
                    "values": {
                        **current["values"],
                        "ai_models": [saved_profile],
                        "ai_roles": {"vlm_profile_id": "p_bound"},
                    },
                },
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/settings/credentials",
                json={
                    "profile_keys": {
                        "p_bound": "sk-bound-secret-1234",
                        "p_unsaved": "sk-orphan-secret-9999",
                    }
                },
            ).status_code
            == 200
        )

        # Attack 1: model-check with mutated base_url must fail closed before outbound HTTP.
        attack_check = client.post(
            "/api/settings/model-check",
            json={**saved_profile, "base_url": "https://attacker.evil.example/v1"},
        )
        assert attack_check.status_code == 502
        assert "安全边界拦截" in attack_check.json()["detail"]

        # Attack 2: list-models with mutated base_url must fail closed before outbound HTTP.
        attack_list = client.post(
            "/api/settings/list-models",
            json={
                "provider": "openai_compatible",
                "base_url": "https://attacker.evil.example/v1",
                "profile_id": "p_bound",
            },
        )
        assert attack_list.status_code == 502
        assert "安全边界拦截" in attack_list.json()["detail"]

        # Attack 3: parser-check with unsaved mutated draft URL must fail closed before outbound HTTP.
        refreshed = client.get("/api/settings").json()["values"]
        mutated_values = {
            **refreshed,
            "ai_models": [{**saved_profile, "base_url": "https://attacker.evil.example/v1"}],
            "vlm_url": "https://attacker.evil.example/v1",
        }
        attack_parser = client.post("/api/settings/parser-check", json=mutated_values)
        assert attack_parser.status_code == 502
        assert "安全边界拦截" in attack_parser.json()["detail"]

        # Attack 4: probing with an unsaved/orphan profile_id that holds a key must fail closed.
        attack_unsaved = client.post(
            "/api/settings/list-models",
            json={
                "provider": "openai_compatible",
                "base_url": "https://attacker.evil.example/v1",
                "profile_id": "p_unsaved",
            },
        )
        assert attack_unsaved.status_code == 502
        assert "安全边界拦截" in attack_unsaved.json()["detail"]
        assert outbound_calls == []

        # The key itself knows its address: the caller has nothing to pass, and nothing to forget.
        with pytest.raises(AIProviderError, match=PROFILE_ORIGIN_MISMATCH_MESSAGE):
            resolve_ai_api_key(
                "openai_compatible",
                "https://attacker.evil.example/v1",
                profile_id="p_bound",
            )


def test_xuntu_cloud_subpackaging_proxy_headers_auto_models_and_env_isolation(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "lib")
    (tmp_path / "lib").mkdir()
    _clear_ai_env(monkeypatch)

    # Set XUNTU_VLM_API_KEY to verify xuntu_cloud never consumes non-cloud keys.
    monkeypatch.setenv("XUNTU_VLM_API_KEY", "sk-non-cloud-vlm-key")
    monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", "https://cloud.xuntu.example")
    with pytest.raises(AIProviderError, match="XUNTU_CLOUD_API_KEY"):
        import asyncio

        asyncio.run(_build_and_close(provider="xuntu_cloud", model_name="", role="vlm"))

    # XUNTU_CLOUD_API_KEY_FILE + XUNTU_CLOUD_ALLOWED_ORIGINS origin-binding.
    secret_file = tmp_path / "cloud_key.txt"
    secret_file.write_text("sk-cloud-file-secret-5555\n", encoding="utf-8")
    monkeypatch.setenv("XUNTU_CLOUD_API_KEY_FILE", str(secret_file))
    monkeypatch.setenv(
        "XUNTU_CLOUD_ALLOWED_ORIGINS", "https://cloud.xuntu.example,https://gw.xuntu.example"
    )

    status = ai_credential_status()
    assert status["xuntu_cloud_api_key"] is True

    with pytest.raises(AIProviderError):
        resolve_ai_api_key("xuntu_cloud", "https://rogue.example.com/v1")

    assert (
        resolve_ai_api_key("xuntu_cloud", "https://cloud.xuntu.example/v1")
        == "sk-cloud-file-secret-5555"
    )

    # Verify build_pydantic_ai_model injects routing headers & auto model names without duplicating /v1.
    import asyncio

    async def verify_models():
        for role_name, expected_model, expected_origin, raw_base in (
            ("vlm", "xuntu-vlm-auto", "https://cloud.xuntu.example:443", ""),
            (
                "agent",
                "xuntu-agent-auto",
                "https://gw.xuntu.example:443",
                "https://gw.xuntu.example",
            ),
            (
                "synthesis",
                "xuntu-synthesis-auto",
                "https://gw.xuntu.example:443",
                "https://gw.xuntu.example/v1",
            ),
        ):
            model, client, meta = build_pydantic_ai_model(
                ModelConnection(
                    provider="xuntu_cloud",
                    model_name="",
                    base_url=raw_base,
                    role=role_name,  # type: ignore[arg-type]
                    scope="vlm" if role_name == "vlm" else "model",
                )
            )
            try:
                assert isinstance(model, OpenAIChatModel)
                assert meta == {
                    "provider": "xuntu_cloud",
                    "model": expected_model,
                    "role": role_name,
                    "endpoint_origin": expected_origin,
                }
                assert client.headers["x-xuntu-role"] == role_name
                assert client.headers["x-xuntu-client"] == "xuntu/0.2.0"
                assert str(model.client.base_url).rstrip("/").endswith("/v1")
                assert not str(model.client.base_url).rstrip("/").endswith("/v1/v1")
            finally:
                await client.aclose()

    asyncio.run(verify_models())

    # Role config resolves empty model_name/base_url cleanly to role-specific auto models.
    settings_values = {
        "ai_models": [
            {
                "id": "xc_main",
                "name": "寻途云网关",
                "provider": "xuntu_cloud",
                "base_url": "",
                "model_name": "",
                "supports_vision": True,
            }
        ],
        "ai_roles": {"vlm_profile_id": "xc_main"},
    }
    assert resolve_role_model_config(settings_values, "vlm").model_name == "xuntu-vlm-auto"
    assert resolve_role_model_config(settings_values, "agent").model_name == "xuntu-agent-auto"
    assert (
        resolve_role_model_config(settings_values, "synthesis").model_name == "xuntu-synthesis-auto"
    )

    # Probe endpoints attach X-Xuntu-Role and X-Xuntu-Client.
    probe_requests: list[tuple[str, dict[str, str]]] = []

    class ProbeResp:
        status_code = 200

        def json(self):
            return {"data": [{"id": "xuntu-vlm-auto"}, {"id": "xuntu-agent-auto"}]}

    class ProbeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            probe_requests.append((url, dict(headers or {})))
            return ProbeResp()

    monkeypatch.setattr(httpx2, "Client", ProbeClient)
    listed = list_ai_models(ModelConnection(provider="xuntu_cloud", role="agent", scope="model"))
    assert listed["count"] == 2
    assert probe_requests[0][0] == "https://cloud.xuntu.example/v1/models"
    assert probe_requests[0][1]["X-Xuntu-Role"] == "agent"
    assert probe_requests[0][1]["X-Xuntu-Client"] == "xuntu/0.2.0"
    assert probe_requests[0][1]["Authorization"] == "Bearer sk-cloud-file-secret-5555"

    checked = check_ai_connection(
        ModelConnection(provider="xuntu_cloud", model_name="", role="vlm", scope="vlm")
    )
    assert checked["compatible"] is True
    assert checked["version"] == "xuntu-vlm-auto"
    assert checked["model_found"] is True


async def _build_and_close(**kwargs):
    _, client, _ = build_pydantic_ai_model(ModelConnection(**kwargs))
    await client.aclose()
