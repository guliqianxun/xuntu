"""Shared Pydantic AI model factory with origin-bound credentials and proxy control.

Used by VLM PDF parsing and downstream AI workflows (knowledge graph synthesis,
etc.) so provider adapters (OpenAI-compatible, Google Gemini, DeepSeek) are
maintained by pydantic-ai rather than custom HTTP wrappers.
"""

from __future__ import annotations

import asyncio
import os
import random
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

import httpx2
from google.genai.types import HttpRetryOptions
from openai import AsyncOpenAI
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.deepseek import DeepSeekProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.openai import OpenAIProvider

AIProviderKind = Literal["openai_compatible", "google", "deepseek", "xuntu_cloud"]
AIRole = Literal["vlm", "agent", "synthesis"]

DEFAULT_GOOGLE_ORIGIN = "https://generativelanguage.googleapis.com"
DEFAULT_DEEPSEEK_ORIGIN = "https://api.deepseek.com"
DEFAULT_XUNTU_CLOUD_ORIGIN = "https://api.xuntu.io"
XUNTU_CLIENT_VERSION = "xuntu/0.2.0"
PROFILE_ORIGIN_MISMATCH_MESSAGE = "安全边界拦截：已保存的模型密钥仅允许发送到该配置已保存的服务源；修改地址后请先保存配置或重新填写密钥"


def default_origin_for_provider(provider: str) -> str:
    if provider == "google":
        return DEFAULT_GOOGLE_ORIGIN
    if provider == "deepseek":
        return DEFAULT_DEEPSEEK_ORIGIN
    if provider == "xuntu_cloud":
        return os.getenv("XUNTU_CLOUD_BASE_URL", "").strip() or DEFAULT_XUNTU_CLOUD_ORIGIN
    return ""


def _xuntu_cloud_gateway_url(cleaned_url: str = "") -> str:
    raw = cleaned_url.strip().rstrip("/") or os.getenv("XUNTU_CLOUD_BASE_URL", "").strip().rstrip(
        "/"
    )
    if not raw:
        return f"{DEFAULT_XUNTU_CLOUD_ORIGIN}/v1"
    effective = _normalize_openai_base(raw)
    if urlsplit(effective).path in {"", "/"}:
        effective = f"{effective}/v1"
    return effective


class AIProviderError(ValueError):
    pass


def endpoint_origin(
    url: str, *, error_cls: type[Exception] = AIProviderError, message: str = "AI 服务地址源无效"
) -> tuple[str, str, int]:
    value = url.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise error_cls(message) from error
    scheme = parsed.scheme.lower()
    if (
        scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise error_cls(message)
    resolved_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, parsed.hostname.lower(), resolved_port)


def read_secret_file(env_name: str, *, error_cls: type[Exception] = AIProviderError) -> str:
    filename = os.getenv(env_name, "").strip()
    if not filename:
        return ""
    try:
        with Path(filename).expanduser().open("rb") as source:
            raw = source.read(16385)
        if len(raw) > 16384:
            raise ValueError("oversized credential")
        return raw.decode().strip()
    except (OSError, UnicodeError, ValueError) as error:
        raise error_cls(f"无法读取 {env_name}") from error


def validate_bound_secret(
    key: str,
    target_url: str | None,
    *,
    allowed_raw: str = "",
    base_raw: str = "",
    error_cls: type[Exception] = AIProviderError,
    invalid_message: str = "AI 凭据格式无效",
    origin_message: str = "AI 服务地址源无效",
    mismatch_message: str = "环境配置的 AI 凭据仅允许发送到启动时绑定的模型服务源",
) -> str:
    if any(ord(char) < 32 or ord(char) > 126 for char in key):
        raise error_cls(invalid_message)
    if key and target_url is not None:
        bound_origins: set[tuple[str, str, int]] | None = None
        if allowed_raw:
            bound_origins = {
                endpoint_origin(entry, error_cls=error_cls, message=origin_message)
                for entry in allowed_raw.split(",")
                if entry.strip()
            }
        elif base_raw:
            bound_origins = {endpoint_origin(base_raw, error_cls=error_cls, message=origin_message)}
        if (
            bound_origins is not None
            and endpoint_origin(target_url, error_cls=error_cls, message=origin_message)
            not in bound_origins
        ):
            raise error_cls(mismatch_message)
    return key


def resolve_ai_api_key(
    provider: AIProviderKind,
    target_url: str | None = None,
    *,
    scope: Literal["vlm", "model"] = "vlm",
    profile_id: str | None = None,
    bound_profile_origin: str | None = None,
) -> str:
    """Resolve API key from per-profile key, server environment (origin-bound), or local provider credentials."""
    from xuntu.core.credentials import (
        get_local_credential,
        get_profile_credential,
    )

    if profile_id:
        profile_key = get_profile_credential(profile_id)
        if profile_key:
            return validate_bound_secret(
                profile_key,
                target_url,
                base_raw=bound_profile_origin or "",
                mismatch_message=PROFILE_ORIGIN_MISMATCH_MESSAGE,
            )

    key = ""
    allowed_raw = ""
    base_raw = ""

    if provider == "xuntu_cloud":
        if (
            os.getenv("XUNTU_CLOUD_API_KEY", "").strip()
            or os.getenv("XUNTU_CLOUD_API_KEY_FILE", "").strip()
        ):
            key = os.getenv("XUNTU_CLOUD_API_KEY", "").strip() or read_secret_file(
                "XUNTU_CLOUD_API_KEY_FILE"
            )
            allowed_raw = os.getenv("XUNTU_CLOUD_ALLOWED_ORIGINS", "").strip()
            base_raw = os.getenv("XUNTU_CLOUD_BASE_URL", "").strip() or DEFAULT_XUNTU_CLOUD_ORIGIN
        else:
            key = get_local_credential("xuntu_cloud_api_key")
        return validate_bound_secret(key, target_url, allowed_raw=allowed_raw, base_raw=base_raw)

    if scope == "vlm" and (
        os.getenv("XUNTU_VLM_API_KEY", "").strip()
        or os.getenv("XUNTU_VLM_API_KEY_FILE", "").strip()
    ):
        key = os.getenv("XUNTU_VLM_API_KEY", "").strip() or read_secret_file(
            "XUNTU_VLM_API_KEY_FILE"
        )
        allowed_raw = os.getenv("XUNTU_VLM_ALLOWED_ORIGINS", "").strip()
        base_raw = os.getenv("XUNTU_VLM_BASE_URL", "").strip()
    elif provider == "google" and (
        os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
    ):
        key = os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
        allowed_raw = os.getenv("XUNTU_VLM_ALLOWED_ORIGINS", "").strip()
        base_raw = os.getenv("XUNTU_VLM_BASE_URL", "").strip() or DEFAULT_GOOGLE_ORIGIN
    elif provider == "deepseek" and os.getenv("DEEPSEEK_API_KEY", "").strip():
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        allowed_raw = os.getenv("XUNTU_VLM_ALLOWED_ORIGINS", "").strip()
        base_raw = os.getenv("XUNTU_VLM_BASE_URL", "").strip() or DEFAULT_DEEPSEEK_ORIGIN
    elif (
        os.getenv("XUNTU_MODEL_API_KEY", "").strip()
        or os.getenv("XUNTU_MODEL_API_KEY_FILE", "").strip()
    ):
        key = os.getenv("XUNTU_MODEL_API_KEY", "").strip() or read_secret_file(
            "XUNTU_MODEL_API_KEY_FILE"
        )
        allowed_raw = os.getenv("XUNTU_MODEL_ALLOWED_ORIGINS", "").strip()
        base_raw = os.getenv("XUNTU_MODEL_BASE_URL", "").strip()
    else:
        # Local desktop credentials saved in <data_root>/.credentials.json (0o600).
        if provider == "google":
            key = (
                get_local_credential("google_api_key")
                or get_local_credential("vlm_api_key")
                or get_local_credential("model_api_key")
            )
        elif provider == "deepseek":
            key = (
                get_local_credential("deepseek_api_key")
                or get_local_credential("vlm_api_key")
                or get_local_credential("model_api_key")
            )
        elif scope == "vlm":
            key = get_local_credential("vlm_api_key") or get_local_credential("model_api_key")
        else:
            key = get_local_credential("model_api_key") or get_local_credential("vlm_api_key")

    return validate_bound_secret(key, target_url, allowed_raw=allowed_raw, base_raw=base_raw)


def ai_credential_status() -> dict[str, bool]:
    from xuntu.core.credentials import read_local_credentials

    local = read_local_credentials()
    model_configured = bool(
        os.getenv("XUNTU_MODEL_API_KEY", "").strip()
        or os.getenv("XUNTU_MODEL_API_KEY_FILE", "").strip()
        or local.get("model_api_key")
    )
    google_configured = bool(
        os.getenv("GEMINI_API_KEY", "").strip()
        or os.getenv("GOOGLE_API_KEY", "").strip()
        or local.get("google_api_key")
    )
    deepseek_configured = bool(
        os.getenv("DEEPSEEK_API_KEY", "").strip() or local.get("deepseek_api_key")
    )
    xuntu_cloud_configured = bool(
        os.getenv("XUNTU_CLOUD_API_KEY", "").strip()
        or os.getenv("XUNTU_CLOUD_API_KEY_FILE", "").strip()
        or local.get("xuntu_cloud_api_key")
    )
    vlm_configured = (
        bool(
            os.getenv("XUNTU_VLM_API_KEY", "").strip()
            or os.getenv("XUNTU_VLM_API_KEY_FILE", "").strip()
            or local.get("vlm_api_key")
        )
        or model_configured
        or google_configured
        or deepseek_configured
    )
    return {
        "vlm_api_key": vlm_configured,
        "google_api_key": google_configured,
        "deepseek_api_key": deepseek_configured,
        "model_api_key": model_configured,
        "xuntu_cloud_api_key": xuntu_cloud_configured,
    }


def ai_api_key_configured(provider: AIProviderKind | None = None) -> bool:
    from xuntu.core.credentials import get_local_credential

    status = ai_credential_status()
    if provider == "xuntu_cloud":
        return status["xuntu_cloud_api_key"]
    has_vlm_direct = bool(
        os.getenv("XUNTU_VLM_API_KEY", "").strip()
        or os.getenv("XUNTU_VLM_API_KEY_FILE", "").strip()
        or get_local_credential("vlm_api_key")
    )
    if provider == "google":
        return status["google_api_key"] or status["model_api_key"] or has_vlm_direct
    if provider == "deepseek":
        return status["deepseek_api_key"] or status["model_api_key"] or has_vlm_direct
    return status["vlm_api_key"]


def _normalize_openai_base(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")]
    return cleaned


def _resolve_xuntu_cloud_routing(
    model_name: str,
    *,
    scope: Literal["vlm", "model"],
    role: AIRole | None,
) -> tuple[str, str]:
    raw_name = model_name.strip()
    inferred_role: str | None = role
    if inferred_role is None and raw_name in {
        "xuntu-vlm-auto",
        "xuntu-agent-auto",
        "xuntu-synthesis-auto",
    }:
        inferred_role = raw_name.split("-")[1]
    routing_role = inferred_role or scope
    effective_name = (
        f"xuntu-{routing_role}-auto" if (not raw_name or raw_name == "auto") else raw_name
    )
    return routing_role, effective_name


def build_pydantic_ai_model(
    *,
    provider: AIProviderKind,
    model_name: str,
    base_url: str = "",
    timeout: int = 180,
    use_proxy: bool = False,
    scope: Literal["vlm", "model"] = "vlm",
    profile_id: str | None = None,
    role: AIRole | None = None,
    bound_profile_origin: str | None = None,
    keepalive_expiry: float = 10.0,
) -> tuple[Model, httpx2.AsyncClient, dict[str, Any]]:
    """Construct a Pydantic AI model and its bounded httpx2.AsyncClient.

    `keepalive_expiry`: how long an idle connection is kept; raise it for a client that is reused.
    """
    name = model_name.strip()
    if not name and provider != "xuntu_cloud":
        raise AIProviderError("请先在设置中填写模型名称")
    cleaned_url = base_url.strip().rstrip("/")

    if provider == "xuntu_cloud":
        routing_role, effective_name = _resolve_xuntu_cloud_routing(name, scope=scope, role=role)
        effective_url = _xuntu_cloud_gateway_url(cleaned_url)
        scheme, host, port = endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "xuntu_cloud",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        if not key:
            raise AIProviderError(
                "使用 Xuntu 云网关模型分包代理时，请在设置中保存寻途云密钥或配置服务端环境变量 XUNTU_CLOUD_API_KEY"
            )
        gateway_headers = {
            "X-Xuntu-Role": routing_role,
            "X-Xuntu-Client": XUNTU_CLIENT_VERSION,
        }
        http_client = httpx2.AsyncClient(
            timeout=httpx2.Timeout(float(timeout), connect=15.0),
            trust_env=use_proxy,
            follow_redirects=False,
            headers=gateway_headers,
            limits=httpx2.Limits(max_keepalive_connections=4, keepalive_expiry=keepalive_expiry),
        )
        xc_client = AsyncOpenAI(
            base_url=effective_url,
            api_key=key,
            default_headers=gateway_headers,
            http_client=http_client,
            max_retries=0,
        )
        xc_provider = OpenAIProvider(openai_client=xc_client)
        return (
            OpenAIChatModel(effective_name, provider=xc_provider),
            http_client,
            {
                "provider": "xuntu_cloud",
                "model": effective_name,
                "role": routing_role,
                "endpoint_origin": f"{scheme}://{host}:{port}",
            },
        )

    if provider == "google":
        effective_url = cleaned_url or DEFAULT_GOOGLE_ORIGIN
        scheme, host, port = endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "google",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        if not key:
            raise AIProviderError(
                "使用 Google Gemini 原生接入时，请在设置中保存密钥或配置服务端环境变量 GEMINI_API_KEY"
            )
        http_client = httpx2.AsyncClient(
            timeout=httpx2.Timeout(float(timeout), connect=15.0),
            trust_env=use_proxy,
            follow_redirects=False,
            limits=httpx2.Limits(max_keepalive_connections=4, keepalive_expiry=keepalive_expiry),
        )
        google_provider = GoogleProvider(
            api_key=key,
            base_url=cleaned_url or None,
            http_client=http_client,
            retry_options=HttpRetryOptions(attempts=1),
        )
        return (
            GoogleModel(name, provider=google_provider),
            http_client,
            {
                "provider": "google",
                "model": name,
                "endpoint_origin": f"{scheme}://{host}:{port}",
            },
        )

    if provider == "deepseek":
        effective_url = (
            _normalize_openai_base(cleaned_url) if cleaned_url else DEFAULT_DEEPSEEK_ORIGIN
        )
        scheme, host, port = endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "deepseek",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        if not key:
            raise AIProviderError(
                "使用 DeepSeek 原生接入时，请在设置中保存密钥或配置服务端环境变量 DEEPSEEK_API_KEY"
            )
        http_client = httpx2.AsyncClient(
            timeout=httpx2.Timeout(float(timeout), connect=15.0),
            trust_env=use_proxy,
            follow_redirects=False,
            limits=httpx2.Limits(max_keepalive_connections=4, keepalive_expiry=keepalive_expiry),
        )
        ds_client = AsyncOpenAI(
            base_url=effective_url,
            api_key=key,
            http_client=http_client,
            max_retries=0,
        )
        ds_provider = DeepSeekProvider(openai_client=ds_client)
        return (
            OpenAIChatModel(name, provider=ds_provider),
            http_client,
            {
                "provider": "deepseek",
                "model": name,
                "endpoint_origin": f"{scheme}://{host}:{port}",
            },
        )

    # Default: openai_compatible (Ollama, LM Studio, vLLM, OpenAI, OpenRouter, Gemini OpenAI endpoint)
    if not cleaned_url:
        raise AIProviderError("请先在设置中填写 OpenAI 兼容服务地址")
    effective_url = _normalize_openai_base(cleaned_url)
    scheme, host, port = endpoint_origin(effective_url)
    key = resolve_ai_api_key(
        "openai_compatible",
        effective_url,
        scope=scope,
        profile_id=profile_id,
        bound_profile_origin=bound_profile_origin,
    )
    http_client = httpx2.AsyncClient(
        timeout=httpx2.Timeout(float(timeout), connect=15.0),
        trust_env=use_proxy,
        follow_redirects=False,
        limits=httpx2.Limits(max_keepalive_connections=4, keepalive_expiry=keepalive_expiry),
    )
    oai_client = AsyncOpenAI(
        base_url=effective_url,
        api_key=key or "not-required",
        http_client=http_client,
        max_retries=0,
    )
    oai_provider = OpenAIProvider(openai_client=oai_client)
    return (
        OpenAIChatModel(name, provider=oai_provider),
        http_client,
        {
            "provider": "openai_compatible",
            "model": name,
            "endpoint_origin": f"{scheme}://{host}:{port}",
        },
    )


def _is_profile_complete(profile: dict[str, Any], model_override: str = "") -> bool:
    provider = profile.get("provider") or "openai_compatible"
    if provider == "xuntu_cloud":
        return True
    model_name = (model_override or str(profile.get("model_name") or "")).strip()
    base_url = str(profile.get("base_url") or "").strip()
    return bool(model_name and (provider != "openai_compatible" or base_url))


def _config_from_profile(
    profile: dict[str, Any], role: AIRole, model_override: str = ""
) -> dict[str, Any]:
    provider: AIProviderKind = profile.get("provider") or "openai_compatible"
    role_model = model_override.strip()
    default_model = str(profile.get("model_name") or "").strip()
    model_name = role_model or default_model
    base_url = str(profile.get("base_url") or "").strip().rstrip("/")
    raw_profile_name = str(profile.get("name") or "").strip()
    if provider == "xuntu_cloud" and (not model_name or model_name == "auto"):
        model_name = f"xuntu-{role}-auto"
    elif not model_name:
        raise AIProviderError(
            f"模型「{raw_profile_name or '未命名'}」未填写模型名称，请先在「设置 → 模型与助手」选择或填写"
        )
    if provider == "openai_compatible" and not base_url:
        raise AIProviderError(
            f"模型「{raw_profile_name or '未命名'}」未填写 OpenAI 兼容服务地址，请先在「设置 → 模型与助手」完善"
        )
    if (
        role_model
        and raw_profile_name
        and raw_profile_name != default_model
        and role_model != raw_profile_name
    ):
        display_name = f"{raw_profile_name} · {role_model}"
    else:
        display_name = raw_profile_name if (not role_model and raw_profile_name) else model_name
    return {
        "profile_id": str(profile.get("id") or "") or None,
        "profile_name": display_name,
        "provider": provider,
        "base_url": base_url,
        "model_name": model_name,
        "role": role,
        "timeout": int(profile.get("timeout", 180)),
        "max_output_tokens": int(profile.get("max_output_tokens", 8192)),
        "use_proxy": bool(profile.get("use_proxy", False)),
        "scope": "vlm"
        if (role == "vlm" or bool(profile.get("supports_vision", True)))
        else "model",
    }


def resolve_role_model_config(settings_values: dict[str, Any], role: AIRole) -> dict[str, Any]:
    """Single source of truth resolving VLM, PI Agent, or graph-synthesis model settings."""
    if (
        isinstance(settings_values.get("values"), dict)
        and "vlm_provider" not in settings_values
        and "ai_models" not in settings_values
    ):
        settings_values = settings_values["values"]

    raw_models = settings_values.get("ai_models")
    if isinstance(raw_models, list) and raw_models:
        by_id = {
            str(item["id"]): item
            for item in raw_models
            if isinstance(item, dict) and item.get("id")
        }
        roles = settings_values.get("ai_roles") or {}
        if not isinstance(roles, dict):
            roles = {}
        bound_id = roles.get(f"{role}_profile_id")
        role_model = str(roles.get(f"{role}_model") or "").strip()
        if bound_id:
            chosen = by_id.get(str(bound_id))
            if chosen is None:
                raise AIProviderError("当前角色绑定的模型已移除，请在「设置 → 模型与助手」重新选择")
            if (
                not role_model
                and role != "vlm"
                and not str(chosen.get("model_name") or "").strip()
                and bound_id == roles.get("vlm_profile_id")
            ):
                role_model = str(roles.get("vlm_model") or "").strip()
            return _config_from_profile(chosen, role, model_override=role_model)

        if role in ("agent", "synthesis"):
            vlm_id = roles.get("vlm_profile_id")
            vlm_role_model = str(roles.get("vlm_model") or "").strip()
            inherited_model = role_model or vlm_role_model
            if (
                vlm_id
                and str(vlm_id) in by_id
                and _is_profile_complete(by_id[str(vlm_id)], model_override=inherited_model)
            ):
                return _config_from_profile(
                    by_id[str(vlm_id)], role, model_override=inherited_model
                )
            for item in raw_models:
                if isinstance(item, dict) and _is_profile_complete(item, model_override=role_model):
                    return _config_from_profile(item, role, model_override=role_model)
            raise AIProviderError("请先在右上角「设置 → 模型与助手」添加并完善模型配置")

        raise AIProviderError("请先在「设置 → 模型与助手」为 PDF 视觉解析指定模型")

    # Legacy fallback when ai_models has not been populated yet.
    if role in ("agent", "synthesis"):
        model_url = str(settings_values.get("model_url") or "").strip()
        model_name = str(settings_values.get("model_name") or "").strip()
        if model_url and model_name:
            return {
                "profile_id": None,
                "profile_name": model_name,
                "provider": "openai_compatible",
                "base_url": model_url.rstrip("/"),
                "model_name": model_name,
                "timeout": int(settings_values.get("model_timeout", 120)),
                "max_output_tokens": int(settings_values.get("model_max_output_tokens", 8192)),
                "use_proxy": bool(settings_values.get("vlm_use_proxy", False)),
                "scope": "model",
            }
        vlm_provider: AIProviderKind = settings_values.get("vlm_provider") or "openai_compatible"
        vlm_model = str(settings_values.get("vlm_model") or "").strip()
        vlm_url = str(settings_values.get("vlm_url") or "").strip().rstrip("/")
        if vlm_provider == "xuntu_cloud":
            effective_model = (
                f"xuntu-{role}-auto" if (not vlm_model or vlm_model == "auto") else vlm_model
            )
            return {
                "profile_id": None,
                "profile_name": effective_model,
                "provider": "xuntu_cloud",
                "base_url": vlm_url,
                "model_name": effective_model,
                "role": role,
                "timeout": int(settings_values.get("vlm_timeout", 180)),
                "max_output_tokens": int(settings_values.get("vlm_max_output_tokens", 8192)),
                "use_proxy": bool(settings_values.get("vlm_use_proxy", False)),
                "scope": "vlm",
            }
        if vlm_model and (vlm_provider != "openai_compatible" or vlm_url):
            return {
                "profile_id": None,
                "profile_name": vlm_model,
                "provider": vlm_provider,
                "base_url": vlm_url,
                "model_name": vlm_model,
                "timeout": int(settings_values.get("vlm_timeout", 180)),
                "max_output_tokens": int(settings_values.get("vlm_max_output_tokens", 8192)),
                "use_proxy": bool(settings_values.get("vlm_use_proxy", False)),
                "scope": "vlm",
            }
        raise AIProviderError("请先在右上角「设置 → 模型与助手」配置模型后再使用此功能")

    vlm_provider = settings_values.get("vlm_provider") or "openai_compatible"
    vlm_model = str(settings_values.get("vlm_model") or "").strip()
    vlm_url = str(settings_values.get("vlm_url") or "").strip().rstrip("/")
    if vlm_provider == "xuntu_cloud":
        effective_model = (
            f"xuntu-{role}-auto" if (not vlm_model or vlm_model == "auto") else vlm_model
        )
        return {
            "profile_id": None,
            "profile_name": effective_model,
            "provider": "xuntu_cloud",
            "base_url": vlm_url,
            "model_name": effective_model,
            "role": role,
            "timeout": int(settings_values.get("vlm_timeout", 180)),
            "max_output_tokens": int(settings_values.get("vlm_max_output_tokens", 8192)),
            "use_proxy": bool(settings_values.get("vlm_use_proxy", False)),
            "scope": "vlm",
        }
    if not vlm_model:
        raise AIProviderError("请先在设置中填写视觉模型名称")
    if vlm_provider == "openai_compatible" and not vlm_url:
        raise AIProviderError("请先在设置中填写 OpenAI 兼容 VLM 服务地址")
    return {
        "profile_id": None,
        "profile_name": vlm_model,
        "provider": vlm_provider,
        "base_url": vlm_url,
        "model_name": vlm_model,
        "timeout": int(settings_values.get("vlm_timeout", 180)),
        "max_output_tokens": int(settings_values.get("vlm_max_output_tokens", 8192)),
        "use_proxy": bool(settings_values.get("vlm_use_proxy", False)),
        "scope": "vlm",
    }


_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_OVERLOAD_STATUS_CODES = frozenset({429, 503})
_STATUS_CODE_RE = re.compile(r"(?:status_code|http)\s*[:=]?\s*(\d{3})\b", re.IGNORECASE)


def _extract_http_status_code(error: Exception) -> int | None:
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(error, "response", None)
    if response is not None:
        resp_status = getattr(response, "status_code", None)
        if isinstance(resp_status, int):
            return resp_status
    match = _STATUS_CODE_RE.search(str(error))
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return None
    return None


_RETRY_DELAY_SECONDS_RE = re.compile(
    r"""(?ix)
    (?:retrydelay['"\s:=]+)(\d+(?:\.\d+)?)\s*s
    |
    (?:retry\s+in\s+)(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?
    """
)
_NON_RETRYABLE_QUOTA_MARKERS = (
    "perday",
    "per_day",
    "requests_per_day",
    "requestsperday",
    "daily limit",
    "free_tier",
    "freetier",
    "insufficient_quota",
    "credit balance",
    "plan and billing",
    "exceeded your current quota",
    "billing details",
)


def _extract_retry_delay_seconds(error: Exception) -> float | None:
    msg = str(error)
    for match in _RETRY_DELAY_SECONDS_RE.finditer(msg):
        if match.group(1):
            try:
                return float(match.group(1))
            except ValueError:
                continue
        hours = float(match.group(2) or 0)
        minutes = float(match.group(3) or 0)
        seconds = float(match.group(4) or 0)
        total = hours * 3600.0 + minutes * 60.0 + seconds
        if total > 0:
            return total
    return None


def is_non_retryable_quota_error(error: Exception) -> bool:
    """Detect daily/free-tier/billing quota exhaustion that cannot recover via short backoff."""
    msg = str(error).lower()
    if any(marker in msg for marker in _NON_RETRYABLE_QUOTA_MARKERS):
        return True
    status = _extract_http_status_code(error)
    if status == 429 or "resource_exhausted" in msg or "quota exceeded" in msg:
        delay = _extract_retry_delay_seconds(error)
        if delay is not None and delay > 60.0:
            return True
    return False


def is_rate_limit_or_overload_error(error: Exception) -> bool:
    """Detect upstream 429/503 rate-limit or high-demand spikes."""
    if is_non_retryable_quota_error(error):
        return False
    status = _extract_http_status_code(error)
    if status in _OVERLOAD_STATUS_CODES:
        return True
    msg = str(error).lower()
    return any(
        needle in msg
        for needle in (
            "resource_exhausted",
            "rate limit",
            "too many requests",
            "high demand",
            "overloaded",
            "unavailable",
            "temporarily unavailable",
            "service unavailable",
            "quota exceeded",
        )
    )


def _is_transient_transport_error(error: Exception) -> bool:
    """Detect proxy/network mid-flight disconnects safe to retry cleanly."""
    if isinstance(error, (httpx2.HTTPError, ConnectionError, TimeoutError)):
        return True
    msg = str(error).lower()
    return any(
        needle in msg
        for needle in (
            "server disconnected",
            "remoteprotocolerror",
            "peer closed connection",
            "connection reset",
            "eof occurred in violation of protocol",
            "broken pipe",
            "incomplete chunked read",
            "read timed out",
            "connect timeout",
            "timed out",
        )
    )


def is_transient_ai_error(error: Exception) -> bool:
    """Detect transport resets, 5xx spikes, and 429/503 overload responses safe to retry."""
    if is_non_retryable_quota_error(error):
        return False
    if _is_transient_transport_error(error) or is_rate_limit_or_overload_error(error):
        return True
    status = _extract_http_status_code(error)
    if status in _RETRYABLE_STATUS_CODES:
        return True
    msg = str(error).lower()
    return any(
        needle in msg
        for needle in (
            "deadline exceeded",
            "bad gateway",
            "gateway timeout",
            "internal server error",
            "internal error encountered",
        )
    )


def describe_transient_error(error: Exception) -> str:
    """Return a concise user-facing Chinese reason for a transient or quota failure."""
    if is_non_retryable_quota_error(error):
        return "模型日配额或账户额度已用尽（HTTP 429，已停止重试）"
    status = _extract_http_status_code(error)
    if status == 503 or "high demand" in str(error).lower() or "unavailable" in str(error).lower():
        return "服务端高负载（HTTP 503）"
    if (
        status == 429
        or "resource_exhausted" in str(error).lower()
        or "rate limit" in str(error).lower()
    ):
        return "接口限流（HTTP 429）"
    if status in {500, 502, 504, 408}:
        return f"服务端临时错误（HTTP {status}）"
    if _is_transient_transport_error(error):
        return "网络连接中断或超时"
    return "接口临时不可用"


def _is_stream_unsupported_error(error: Exception) -> bool:
    msg = str(error).lower()
    return (
        "stream_function" in msg
        or "streamed requests" in msg
        or "does not support stream" in msg
        or "output validation failed during streaming" in msg
        or ("retries are not supported" in msg and "run_stream" in msg)
    )


async def _sleep_cancellable(
    seconds: float,
    *,
    is_cancelled: Callable[[], bool] | None = None,
    on_cancel_error: Callable[[], Exception] | None = None,
) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0.0:
        if is_cancelled and is_cancelled():
            raise (on_cancel_error() if on_cancel_error else asyncio.CancelledError())
        step = min(0.25, remaining)
        await asyncio.sleep(step)
        remaining -= step


async def run_agent_with_retry_result(
    agent: Any,
    prompt: Any,
    *,
    deps: Any = None,
    deps_factory: Callable[[], Any] | None = None,
    message_history: Any = None,
    usage_limits: Any = None,
    allow_stream: bool = True,
    max_attempts: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 16.0,
    is_cancelled: Callable[[], bool] | None = None,
    on_cancel_error: Callable[[], Exception] | None = None,
    should_retry: Callable[[Any, Exception], bool] | None = None,
    on_retry: Callable[[int, int, float, Exception], None] | None = None,
) -> tuple[Any, Any]:
    """Execute a Pydantic AI agent with retry/backoff, returning `(output, final_deps)`."""
    last_error: Exception | None = None
    stream_allowed = bool(allow_stream)
    saw_transport_disconnect = False
    attempts = max(1, int(max_attempts))
    for attempt in range(1, attempts + 1):
        if is_cancelled and is_cancelled():
            raise (on_cancel_error() if on_cancel_error else asyncio.CancelledError())
        attempt_deps = deps_factory() if deps_factory is not None else deps
        run_kwargs: dict[str, Any] = {}
        if attempt_deps is not None:
            run_kwargs["deps"] = attempt_deps
        if message_history is not None:
            run_kwargs["message_history"] = message_history
        if usage_limits is not None:
            run_kwargs["usage_limits"] = usage_limits
        # Keep SSE streaming across 429/503 retries; only fall back to non-stream on the last
        # attempt if earlier failures were transport/proxy disconnects.
        use_stream = stream_allowed and not (
            saw_transport_disconnect and attempts > 1 and attempt == attempts
        )
        try:
            if use_stream:
                async with agent.run_stream(prompt, **run_kwargs) as streamed:
                    return await streamed.get_output(), attempt_deps
            result = await agent.run(prompt, **run_kwargs)
            return result.output, attempt_deps
        except Exception as error:
            if is_cancelled and is_cancelled():
                raise (
                    on_cancel_error() if on_cancel_error else asyncio.CancelledError()
                ) from error
            if use_stream and _is_stream_unsupported_error(error):
                stream_allowed = False
                result = await agent.run(prompt, **run_kwargs)
                return result.output, attempt_deps
            if _is_transient_transport_error(error):
                saw_transport_disconnect = True
            last_error = error
            if (
                attempt >= attempts
                or not is_transient_ai_error(error)
                or (should_retry is not None and not should_retry(attempt_deps, error))
            ):
                raise
            raw_delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            delay = round(raw_delay * random.uniform(0.85, 1.15), 2)
            if on_retry is not None:
                on_retry(attempt + 1, attempts, delay, error)
            await _sleep_cancellable(
                delay,
                is_cancelled=is_cancelled,
                on_cancel_error=on_cancel_error,
            )
    assert last_error is not None
    raise last_error


async def run_agent_with_stream_retry(
    agent: Any,
    prompt: Any,
    *,
    deps: Any = None,
    deps_factory: Callable[[], Any] | None = None,
    message_history: Any = None,
    allow_stream: bool = True,
    max_attempts: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 16.0,
    is_cancelled: Callable[[], bool] | None = None,
    on_cancel_error: Callable[[], Exception] | None = None,
    on_retry: Callable[[int, int, float, Exception], None] | None = None,
) -> Any:
    """Execute a Pydantic AI agent over SSE streaming to avoid proxy idle disconnects,
    retrying transient transport resets and 429/5xx overload spikes with cancel-aware
    exponential backoff, falling back to non-streaming when needed.
    """
    output, _ = await run_agent_with_retry_result(
        agent,
        prompt,
        deps=deps,
        deps_factory=deps_factory,
        message_history=message_history,
        allow_stream=allow_stream,
        max_attempts=max_attempts,
        base_delay=base_delay,
        max_delay=max_delay,
        is_cancelled=is_cancelled,
        on_cancel_error=on_cancel_error,
        on_retry=on_retry,
    )
    return output


def _resolve_probe_target(
    *,
    provider: AIProviderKind,
    base_url: str,
    scope: Literal["vlm", "model"],
    profile_id: str | None,
    role: AIRole | None = None,
    bound_profile_origin: str | None = None,
) -> tuple[str, dict[str, str], str]:
    cleaned_url = base_url.strip().rstrip("/")
    headers: dict[str, str] = {"Accept": "application/json"}
    if provider == "xuntu_cloud":
        effective_url = _xuntu_cloud_gateway_url(cleaned_url)
        endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "xuntu_cloud",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        if not key:
            raise AIProviderError(
                "使用 Xuntu 云网关模型分包代理时，请在设置中保存寻途云密钥或配置服务端环境变量 XUNTU_CLOUD_API_KEY"
            )
        probe_url = effective_url + "/models"
        headers["Authorization"] = f"Bearer {key}"
        headers["X-Xuntu-Role"] = role or scope
        headers["X-Xuntu-Client"] = XUNTU_CLIENT_VERSION
        service_label = "Xuntu Cloud Gateway (Pydantic AI)"
    elif provider == "google":
        effective_url = cleaned_url or DEFAULT_GOOGLE_ORIGIN
        endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "google",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        if not key:
            raise AIProviderError(
                "使用 Google Gemini 原生接入时，请在设置中保存密钥或配置服务端环境变量 GEMINI_API_KEY"
            )
        probe_url = (
            effective_url + "/models"
            if effective_url.endswith("/v1beta") or effective_url.endswith("/v1")
            else effective_url + "/v1beta/models"
        )
        headers["x-goog-api-key"] = key
        service_label = "Google Gemini (Pydantic AI)"
    elif provider == "deepseek":
        effective_url = (
            _normalize_openai_base(cleaned_url) if cleaned_url else DEFAULT_DEEPSEEK_ORIGIN
        )
        endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "deepseek",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        if not key:
            raise AIProviderError(
                "使用 DeepSeek 原生接入时，请在设置中保存密钥或配置服务端环境变量 DEEPSEEK_API_KEY"
            )
        probe_url = effective_url + "/models"
        headers["Authorization"] = f"Bearer {key}"
        service_label = "DeepSeek (Pydantic AI)"
    else:
        if not cleaned_url:
            raise AIProviderError("请先在设置中填写 OpenAI 兼容服务地址")
        effective_url = _normalize_openai_base(cleaned_url)
        endpoint_origin(effective_url)
        key = resolve_ai_api_key(
            "openai_compatible",
            effective_url,
            scope=scope,
            profile_id=profile_id,
            bound_profile_origin=bound_profile_origin,
        )
        probe_url = effective_url + "/models"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        service_label = (
            "OpenAI-compatible VLM (Pydantic AI)"
            if scope == "vlm"
            else "OpenAI-compatible LLM (Pydantic AI)"
        )
    return probe_url, headers, service_label


def _extract_models_from_payload(payload: dict[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    selectable: list[dict[str, str]] = []
    all_ids: list[str] = []

    if isinstance(payload.get("data"), list):
        for entry in payload["data"]:
            if not isinstance(entry, dict):
                continue
            mid = entry.get("id")
            if isinstance(mid, str) and mid.strip():
                cleaned = mid.strip()
                all_ids.append(cleaned)
                selectable.append({"id": cleaned, "label": cleaned})
        return selectable, all_ids

    if isinstance(payload.get("models"), list):
        raw_entries = [entry for entry in payload["models"] if isinstance(entry, dict)]
        has_methods_info = any(
            isinstance(entry.get("supportedGenerationMethods"), list) for entry in raw_entries
        )
        fallback_entries: list[dict[str, str]] = []
        for entry in raw_entries:
            raw_name = entry.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            raw_clean = raw_name.strip()
            short_id = raw_clean.removeprefix("models/")
            all_ids.extend((raw_clean, short_id))
            display = entry.get("displayName")
            label = display.strip() if isinstance(display, str) and display.strip() else short_id
            item = {"id": short_id, "label": label}
            fallback_entries.append(item)
            methods = entry.get("supportedGenerationMethods")
            if not has_methods_info or (isinstance(methods, list) and "generateContent" in methods):
                selectable.append(item)
        if not selectable and fallback_entries:
            selectable = fallback_entries
        return selectable, all_ids

    return selectable, all_ids


def list_ai_models(
    *,
    provider: AIProviderKind,
    base_url: str = "",
    timeout: int = 20,
    use_proxy: bool = False,
    scope: Literal["vlm", "model"] = "vlm",
    profile_id: str | None = None,
    role: AIRole | None = None,
    bound_profile_origin: str | None = None,
) -> dict[str, Any]:
    """Query provider /models endpoint dynamically using saved or env API key."""
    probe_url, headers, service_label = _resolve_probe_target(
        provider=provider,
        base_url=base_url,
        scope=scope,
        profile_id=profile_id,
        role=role,
        bound_profile_origin=bound_profile_origin,
    )

    selectable_by_id: dict[str, dict[str, str]] = {}
    all_ids: list[str] = []
    try:
        with httpx2.Client(
            timeout=httpx2.Timeout(float(min(timeout, 25)), connect=10.0),
            trust_env=use_proxy,
            follow_redirects=False,
        ) as client:
            next_url: str | None = probe_url
            for _page in range(3):
                if not next_url:
                    break
                response = client.get(next_url, headers=headers)
                if response.status_code in (401, 403):
                    raise AIProviderError(
                        f"AI 服务鉴权失败（HTTP {response.status_code}），请检查 API Key 或访问权限"
                    )
                if response.status_code >= 400:
                    raise AIProviderError(f"AI 服务返回 HTTP {response.status_code}")
                payload = response.json()
                if not isinstance(payload, dict):
                    break
                page_models, page_all = _extract_models_from_payload(payload)
                all_ids.extend(page_all)
                for item in page_models:
                    selectable_by_id.setdefault(item["id"], item)
                token = payload.get("nextPageToken") if provider == "google" else None
                if isinstance(token, str) and token.strip():
                    next_url = f"{probe_url}?{urlencode({'pageToken': token.strip()})}"
                else:
                    next_url = None
    except AIProviderError:
        raise
    except httpx2.HTTPError as error:
        raise AIProviderError(
            "无法连接到 AI 服务，请检查地址、端口、代理设置及推理服务状态"
        ) from error
    except ValueError as error:
        raise AIProviderError("AI 服务 /models 接口未返回有效 JSON") from error

    models = list(selectable_by_id.values())
    return {
        "provider": provider,
        "service": service_label,
        "models": models,
        "all_ids": all_ids,
        "count": len(models),
    }


def check_ai_connection(
    *,
    provider: AIProviderKind,
    model_name: str,
    base_url: str = "",
    timeout: int = 20,
    use_proxy: bool = False,
    scope: Literal["vlm", "model"] = "vlm",
    profile_id: str | None = None,
    role: AIRole | None = None,
    bound_profile_origin: str | None = None,
) -> dict[str, Any]:
    """Probe provider /models endpoint without executing inference."""
    name = model_name.strip()
    if provider == "xuntu_cloud" and (not name or name == "auto"):
        _, name = _resolve_xuntu_cloud_routing(name, scope=scope, role=role)
    elif not name:
        raise AIProviderError("请先在设置中填写模型名称")

    listed = list_ai_models(
        provider=provider,
        base_url=base_url,
        timeout=timeout,
        use_proxy=use_proxy,
        scope=scope,
        profile_id=profile_id,
        role=role,
        bound_profile_origin=bound_profile_origin,
    )
    all_ids = listed["all_ids"]
    normalized_ids = {mid.removeprefix("models/") for mid in all_ids} | set(all_ids)
    normalized_target = name.removeprefix("models/")
    found = (name in normalized_ids or normalized_target in normalized_ids) if all_ids else None

    if found is True:
        msg = (
            f"连接正常，已发现模型 {name}；产物遵循 metrail-source@1 标准协议"
            if scope == "vlm"
            else f"连接正常，已发现模型 {name}"
        )
    elif found is False:
        sample = ", ".join(m["id"] for m in listed["models"][:5])
        msg = f"接口可访问，但模型列表中未找到 {name}（可用示例：{sample}）"
    else:
        msg = (
            f"接口可访问；目标模型 {name}，产物遵循 metrail-source@1 标准协议"
            if scope == "vlm"
            else f"接口可访问；目标模型 {name}"
        )

    return {
        "compatible": True,
        "mode": "local_vlm",
        "provider": provider,
        "service": listed["service"],
        "version": name,
        "model_found": found,
        "models": listed["models"],
        "message": msg,
    }
