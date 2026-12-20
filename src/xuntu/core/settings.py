"""Versioned runtime settings, seeded once from the deployment environment."""

import json
import math
from contextlib import closing
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from xuntu.parsing.format_plugins import (
    all_format_plugin_ids,
    default_enabled_format_plugin_ids,
    list_format_plugins,
)


def _validate_http_service_url(value: str) -> str:
    value = value.strip().rstrip("/")
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and not any(c.isspace() or ord(c) < 32 for c in value)
        )
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("请填写不含账号、查询参数或片段的 HTTP(S) 服务地址")
    return value


def _validate_clean_identifier(value: str) -> str:
    value = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("名称或用户标识不能包含控制字符")
    return value


class AiModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=80)
    provider: Literal["openai_compatible", "google", "deepseek", "xuntu_cloud"] = (
        "openai_compatible"
    )
    base_url: str = Field(default="", max_length=2048)
    model_name: str = Field(default="", max_length=200)
    timeout: int = Field(default=180, ge=10, le=600)
    max_output_tokens: int = Field(default=8192, ge=256, le=32768)
    use_proxy: bool = False
    supports_vision: bool = True

    @field_validator("base_url")
    @classmethod
    def url(cls, value):
        return _validate_http_service_url(value)

    @field_validator("name", "model_name")
    @classmethod
    def clean_label(cls, value, info):
        cleaned = _validate_clean_identifier(value)
        if info.field_name == "name" and not cleaned:
            raise ValueError("请填写模型配置显示名称")
        return cleaned


class AiRoleBindings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vlm_profile_id: str | None = Field(default=None, max_length=64)
    agent_profile_id: str | None = Field(default=None, max_length=64)
    synthesis_profile_id: str | None = Field(default=None, max_length=64)
    vlm_model: str | None = Field(default=None, max_length=200)
    agent_model: str | None = Field(default=None, max_length=200)
    synthesis_model: str | None = Field(default=None, max_length=200)

    @field_validator(
        "vlm_profile_id",
        "agent_profile_id",
        "synthesis_profile_id",
        "vlm_model",
        "agent_model",
        "synthesis_model",
        mode="before",
    )
    @classmethod
    def empty_to_none(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = _validate_clean_identifier(value)
            return cleaned or None
        return value


class ModelListRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["openai_compatible", "google", "deepseek", "xuntu_cloud"] = (
        "openai_compatible"
    )
    base_url: str = Field(default="", max_length=2048)
    timeout: int = Field(default=25, ge=5, le=60)
    use_proxy: bool = False
    profile_id: str | None = Field(default=None, max_length=64)

    @field_validator("base_url")
    @classmethod
    def url(cls, value):
        return _validate_http_service_url(value)

    @field_validator("profile_id", mode="before")
    @classmethod
    def normalize_profile_id(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value


_DEPRECATED_METRAIL_FIELDS = frozenset(
    {
        "parser_url",
        "parser_user",
        "parser_use_proxy",
        "parser_backend",
        "parser_ocr",
        "table_backend",
        "figure_backend",
        "request_timeout",
        "poll_interval",
        "job_timeout",
    }
)


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    library_path: str = Field(default="", max_length=4096)
    zotero_database: str = Field(default="", max_length=4096)
    parser_mode: Literal["local_vlm", "cloud_hybrid", "cloud_only"] = "local_vlm"
    cloud_parse_url: str = Field(default="", max_length=2048)
    cloud_upload_on_miss: bool = False
    vlm_provider: Literal["openai_compatible", "google", "deepseek", "xuntu_cloud"] = (
        "openai_compatible"
    )
    vlm_url: str = Field(default="", max_length=2048)
    vlm_model: str = Field(default="", max_length=200)
    vlm_timeout: int = Field(default=180, ge=15, le=600)
    vlm_max_output_tokens: int = Field(default=8192, ge=256, le=32768)
    vlm_render_scale: float = Field(default=2.0, ge=1.0, le=3.0)
    vlm_response_format: Literal["json_schema", "json_object", "none"] = "json_object"
    vlm_use_proxy: bool = False
    model_url: str = Field(default="", max_length=2048)
    model_name: str = Field(default="", max_length=200)
    model_timeout: int = Field(default=120, ge=10, le=600)
    model_max_input_chars: int = Field(default=120000, ge=1000, le=500000)
    model_max_output_tokens: int = Field(default=8192, ge=256, le=32768)
    model_response_format: Literal["json_schema", "json_object"] = "json_schema"
    model_enable_thinking: StrictBool | None = None
    ai_models: list[AiModelProfile] = Field(default_factory=list, max_length=16)
    ai_roles: AiRoleBindings = Field(default_factory=AiRoleBindings)
    enabled_format_plugins: list[str] = Field(default_factory=default_enabled_format_plugin_ids)
    # The user's own RSSHub instance (may be on the LAN): only `rsshub://<route>` feeds reach it.
    rsshub_base_url: str = Field(default="", max_length=2048)

    @model_validator(mode="before")
    @classmethod
    def _strip_deprecated_metrail(cls, data):
        if not isinstance(data, dict):
            return data
        cleaned = {k: v for k, v in data.items() if k not in _DEPRECATED_METRAIL_FIELDS}
        if cleaned.get("parser_mode") == "metrail":
            cleaned["parser_mode"] = "local_vlm"
        return cleaned

    @model_validator(mode="after")
    def sync_and_validate_ai_models(self):
        by_id: dict[str, AiModelProfile] = {}
        for profile in self.ai_models:
            if profile.id in by_id:
                raise ValueError(f"模型配置 ID 重复：{profile.id}")
            by_id[profile.id] = profile
        for role_attr in ("vlm_profile_id", "agent_profile_id", "synthesis_profile_id"):
            assigned = getattr(self.ai_roles, role_attr)
            if assigned is not None and assigned not in by_id:
                raise ValueError(f"角色绑定的模型不存在：{assigned}")
        if self.ai_models:
            vlm_id = self.ai_roles.vlm_profile_id
            if vlm_id and vlm_id in by_id:
                vlm = by_id[vlm_id]
                self.vlm_provider = vlm.provider
                self.vlm_url = vlm.base_url
                self.vlm_model = self.ai_roles.vlm_model or vlm.model_name
                self.vlm_timeout = max(15, vlm.timeout)
                self.vlm_max_output_tokens = vlm.max_output_tokens
                self.vlm_use_proxy = vlm.use_proxy
            else:
                self.vlm_model = ""
                self.vlm_url = ""
        return self

    @field_validator("enabled_format_plugins")
    @classmethod
    def format_plugins_valid(cls, value):
        known = set(all_format_plugin_ids())
        cleaned: list[str] = []
        for item in value:
            if not isinstance(item, str) or item not in known:
                raise ValueError(f"未知的文档格式插件：{item}")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("library_path", "zotero_database")
    @classmethod
    def path(cls, value):
        value = value.strip()
        if not value:
            return ""
        if any(ord(c) < 32 for c in value) or not Path(value).expanduser().is_absolute():
            raise ValueError("请填写服务器上的绝对路径，或留空")
        return str(Path(value).expanduser().resolve())

    @field_validator("vlm_url", "model_url", "cloud_parse_url", "rsshub_base_url")
    @classmethod
    def url(cls, value):
        return _validate_http_service_url(value)

    @field_validator("model_name", "vlm_model")
    @classmethod
    def model_identifier(cls, value):
        return _validate_clean_identifier(value)

    @field_validator("vlm_render_scale")
    @classmethod
    def finite_scale(cls, value):
        if not math.isfinite(value):
            raise ValueError("渲染倍率必须为有效数字")
        return round(float(value), 2)


class SettingsChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    values: RuntimeSettings


class CredentialsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vlm_api_key: str | None = Field(default=None, max_length=512)
    google_api_key: str | None = Field(default=None, max_length=512)
    deepseek_api_key: str | None = Field(default=None, max_length=512)
    model_api_key: str | None = Field(default=None, max_length=512)
    xuntu_cloud_api_key: str | None = Field(default=None, max_length=512)
    openalex_api_key: str | None = Field(default=None, max_length=512)
    profile_keys: dict[str, str] | None = None

    @model_validator(mode="before")
    @classmethod
    def _ignore_deprecated_keys(cls, data):
        if isinstance(data, dict) and "parser_api_key" in data:
            return {k: v for k, v in data.items() if k != "parser_api_key"}
        return data


class SettingsStore:
    def __init__(self, connect):
        self.connect = connect

    @staticmethod
    def initialize(db, defaults):
        db.execute(
            "CREATE TABLE IF NOT EXISTS application_settings "
            "(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, value TEXT NOT NULL)"
        )
        if db.execute("SELECT 1 FROM application_settings WHERE id=1").fetchone():
            return
        defaults = defaults() if callable(defaults) else defaults
        db.execute(
            "INSERT OR IGNORE INTO application_settings VALUES (1,1,?)",
            (defaults.model_dump_json(),),
        )

    def read(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT version,value FROM application_settings WHERE id=1").fetchone()
        return {
            "version": row[0],
            "values": RuntimeSettings.model_validate_json(row[1]).model_dump(),
        }

    def save(self, change: SettingsChange):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT version,value FROM application_settings WHERE id=1").fetchone()
            if row[0] != change.version:
                raise HTTPException(409, "设置已在其他窗口更新，请重新载入后再保存")
            old = json.loads(row[1])
            values = change.values.model_dump()
            for key, is_file in (("library_path", False), ("zotero_database", True)):
                if values[key] and values[key] != old[key]:
                    path = Path(values[key])
                    if not (path.is_file() if is_file else path.is_dir()):
                        raise HTTPException(
                            422, "Zotero 数据库不存在" if is_file else "服务器文献库目录不存在"
                        )
            db.execute(
                "UPDATE application_settings SET version=version+1,value=? WHERE id=1",
                (change.values.model_dump_json(),),
            )
        return {"version": change.version + 1, "values": values}


def _credential_status() -> dict[str, bool]:
    from xuntu.core.ai_provider import ai_credential_status

    return dict(ai_credential_status())


def _resolve_saved_profile_binding(
    store: SettingsStore, raw_profile_id: str | None
) -> tuple[str | None, str | None]:
    from xuntu.core.ai_provider import (
        PROFILE_ORIGIN_MISMATCH_MESSAGE,
        AIProviderError,
        default_origin_for_provider,
    )
    from xuntu.core.credentials import get_profile_credential

    if not raw_profile_id:
        return None, None
    saved_models = store.read().get("values", {}).get("ai_models") or []
    saved = next(
        (
            item
            for item in saved_models
            if isinstance(item, dict) and str(item.get("id") or "") == raw_profile_id
        ),
        None,
    )
    has_stored_key = bool(get_profile_credential(raw_profile_id))
    if saved is None:
        if has_stored_key:
            raise AIProviderError(PROFILE_ORIGIN_MISMATCH_MESSAGE)
        return None, None
    saved_provider = str(saved.get("provider") or "openai_compatible")
    saved_base_url = str(saved.get("base_url") or "").strip().rstrip("/")
    if saved_provider == "openai_compatible" and not saved_base_url:
        if has_stored_key:
            raise AIProviderError(PROFILE_ORIGIN_MISMATCH_MESSAGE)
        return None, None
    saved_origin = saved_base_url or default_origin_for_provider(saved_provider)
    return raw_profile_id, saved_origin


def _verify_draft_profiles_origin_binding(store: SettingsStore, values: dict[str, object]) -> None:
    from xuntu.core.ai_provider import (
        PROFILE_ORIGIN_MISMATCH_MESSAGE,
        default_origin_for_provider,
        validate_bound_secret,
    )
    from xuntu.core.credentials import get_profile_credential

    raw_models = values.get("ai_models")
    if not isinstance(raw_models, list):
        return
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid:
            continue
        profile_key = get_profile_credential(pid)
        if not profile_key:
            continue
        _, saved_origin = _resolve_saved_profile_binding(store, pid)
        draft_provider = str(item.get("provider") or "openai_compatible")
        draft_base = str(item.get("base_url") or "").strip().rstrip("/")
        target_origin = draft_base or default_origin_for_provider(draft_provider)
        if not target_origin or not saved_origin:
            raise HTTPException(502, PROFILE_ORIGIN_MISMATCH_MESSAGE)
        validate_bound_secret(
            profile_key,
            target_origin,
            base_raw=saved_origin,
            mismatch_message=PROFILE_ORIGIN_MISMATCH_MESSAGE,
        )


def create_settings_router(*, store, data_root, library_lock, on_library_changed):
    from xuntu.core.credentials import (
        local_credential_masks,
        local_profile_credential_masks,
        save_local_credentials,
    )

    router = APIRouter(prefix="/api/settings")

    @router.get("")
    def settings():
        current = store.read()
        root = data_root()
        return {
            **current,
            "credentials": _credential_status(),
            "credential_masks": local_credential_masks(root),
            "profile_credential_masks": local_profile_credential_masks(root),
            "format_plugins": list_format_plugins(current["values"]["enabled_format_plugins"]),
            "data_path": str(root),
            "storage": "xuntu.sqlite3",
        }

    @router.put("")
    def save(body: SettingsChange):
        with library_lock:
            before = store.read()["values"]
            result = store.save(body)
            changed = any(
                before[k] != result["values"][k] for k in ("library_path", "zotero_database")
            )
            warning = on_library_changed() if changed else None
        root = data_root()
        return {
            **result,
            "credentials": _credential_status(),
            "credential_masks": local_credential_masks(root),
            "profile_credential_masks": local_profile_credential_masks(root),
            "format_plugins": list_format_plugins(result["values"]["enabled_format_plugins"]),
            "data_path": str(root),
            "storage": "xuntu.sqlite3",
            "warning": warning,
        }

    @router.put("/credentials")
    def update_credentials(body: CredentialsUpdate):
        root = data_root()
        try:
            top_updates = body.model_dump(exclude_unset=True, exclude={"profile_keys"})
            save_local_credentials(top_updates, root, profile_keys=body.profile_keys)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {
            "credentials": _credential_status(),
            "credential_masks": local_credential_masks(root),
            "profile_credential_masks": local_profile_credential_masks(root),
        }

    @router.post("/parser-check")
    def check(body: RuntimeSettings):
        from xuntu.core.ai_provider import AIProviderError
        from xuntu.parsing.cloud_parse import CloudParseClient, CloudParseError
        from xuntu.parsing.local_vlm import LocalVlmError, LocalVlmParser

        values = body.model_dump()
        try:
            _verify_draft_profiles_origin_binding(store, values)
        except AIProviderError as error:
            raise HTTPException(502, str(error)) from error

        if body.parser_mode == "cloud_only":
            try:
                return CloudParseClient(values).check_connection()
            except (CloudParseError, AIProviderError) as error:
                raise HTTPException(502, str(error)) from error

        if body.parser_mode == "cloud_hybrid":
            try:
                cloud_res = CloudParseClient(values).check_connection()
            except (CloudParseError, AIProviderError) as error:
                raise HTTPException(502, str(error)) from error
            vlm_res: dict[str, object] | None = None
            try:
                vlm_res = LocalVlmParser(values).check()
            except LocalVlmError:
                vlm_res = None
            suffix = (
                f"回退 VLM 已就绪（{vlm_res.get('version', '')}）"
                if vlm_res
                else "未配置本机 VLM 回退"
            )
            return {
                **cloud_res,
                "mode": "cloud_hybrid",
                "vlm_fallback": vlm_res,
                "vlm_fallback_ok": bool(vlm_res),
                "message": f"{cloud_res['message']}；{suffix}",
            }

        try:
            return LocalVlmParser(values).check()
        except LocalVlmError as error:
            raise HTTPException(502, str(error)) from error

    @router.post("/model-check")
    def check_model(body: AiModelProfile):
        from xuntu.core.ai_provider import AIProviderError, check_ai_connection

        try:
            resolved_pid, bound_origin = _resolve_saved_profile_binding(store, body.id)
            return check_ai_connection(
                provider=body.provider,
                model_name=body.model_name,
                base_url=body.base_url,
                timeout=min(body.timeout, 25),
                use_proxy=body.use_proxy,
                scope="vlm" if body.supports_vision else "model",
                profile_id=resolved_pid,
                bound_profile_origin=bound_origin,
            )
        except AIProviderError as error:
            raise HTTPException(502, str(error)) from error

    @router.post("/list-models")
    def list_models(body: ModelListRequest):
        from xuntu.core.ai_provider import AIProviderError, list_ai_models

        try:
            resolved_pid, bound_origin = _resolve_saved_profile_binding(store, body.profile_id)
            listed = list_ai_models(
                provider=body.provider,
                base_url=body.base_url,
                timeout=body.timeout,
                use_proxy=body.use_proxy,
                profile_id=resolved_pid,
                bound_profile_origin=bound_origin,
            )
        except AIProviderError as error:
            raise HTTPException(502, str(error)) from error
        return {
            "provider": listed["provider"],
            "service": listed["service"],
            "models": listed["models"],
            "count": listed["count"],
        }

    return router
