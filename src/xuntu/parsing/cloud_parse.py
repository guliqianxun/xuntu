"""Client-side protocol for cloud SHA-256 hash-lookup & metrail-source@1 parsing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from xuntu.core.ai_provider import (
    DEFAULT_XUNTU_CLOUD_ORIGIN,
    XUNTU_CLIENT_VERSION,
    AIProviderError,
    default_origin_for_provider,
    endpoint_origin,
    resolve_ai_api_key,
)
from xuntu.parsing.web_snapshot import WebSnapshotError, validate_public_url

MAX_RESULT_BYTES = 32 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class CloudParseError(RuntimeError):
    """Raised when cloud SHA-256 lookup, submission, polling, or validation fails."""


class CloudParseCancelled(CloudParseError):
    """Raised when a cloud parse job is cancelled while polling."""


@dataclass(frozen=True)
class CloudLookupResult:
    hit: bool
    chunks: bytes = b""
    raw_structure: bytes = b""
    backend: str = "cloud_cache"
    service_url: str = ""


def _decode_artifacts_payload(payload: dict[str, Any]) -> tuple[bytes, bytes, str]:
    raw_chunks = payload.get("chunks_jsonl")
    if not isinstance(raw_chunks, str) or not raw_chunks.strip():
        raise CloudParseError("云端解析返回缺少有效的 chunks_jsonl 文本")
    raw_structure_obj = payload.get("structure")
    if isinstance(raw_structure_obj, dict):
        structure_text = json.dumps(raw_structure_obj, ensure_ascii=False)
    elif isinstance(raw_structure_obj, str) and raw_structure_obj.strip():
        structure_text = raw_structure_obj
    else:
        raise CloudParseError("云端解析返回缺少有效的 structure 数据")
    chunks_bytes = raw_chunks.encode("utf-8")
    structure_bytes = structure_text.encode("utf-8")
    if (
        len(chunks_bytes) > MAX_RESULT_BYTES
        or len(structure_bytes) > MAX_RESULT_BYTES
        or len(chunks_bytes) + len(structure_bytes) > MAX_RESULT_BYTES
    ):
        raise CloudParseError("云端解析返回产物超过 32 MB 大小限制")
    raw_backend = payload.get("backend")
    backend = (
        raw_backend.strip()
        if isinstance(raw_backend, str) and raw_backend.strip()
        else "cloud_cache"
    )
    return chunks_bytes, structure_bytes, backend


def _check_response_size(response: Any) -> None:
    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > MAX_RESULT_BYTES:
        raise CloudParseError("云端解析响应体积超过 32 MB 限制")


class CloudParseClient:
    """Bounded HTTP client for Xuntu Cloud SHA-256 hash-lookup & PDF parsing."""

    def __init__(self, settings_values: dict[str, Any]) -> None:
        if (
            isinstance(settings_values.get("values"), dict)
            and "cloud_parse_url" not in settings_values
            and "parser_mode" not in settings_values
        ):
            settings_values = settings_values["values"]

        raw_url = (
            str(settings_values.get("cloud_parse_url") or "").strip()
            or os.getenv("XUNTU_CLOUD_BASE_URL", "").strip()
            or DEFAULT_XUNTU_CLOUD_ORIGIN
        ).rstrip("/")
        if raw_url.endswith("/v1"):
            self.base_url = raw_url[:-3].rstrip("/")
            self.v1_url = raw_url
        else:
            self.base_url = raw_url
            self.v1_url = f"{raw_url}/v1"

        _, self.host, _ = endpoint_origin(
            self.base_url,
            error_cls=CloudParseError,
            message="云端解析服务地址源无效",
        )
        self._validate_endpoint()

        self.use_proxy = bool(settings_values.get("vlm_use_proxy", False))
        self.request_timeout = float(settings_values.get("cloud_request_timeout", 30.0))
        self.poll_interval = max(0.05, float(settings_values.get("cloud_poll_interval", 1.5)))
        self.job_timeout = max(5.0, float(settings_values.get("cloud_job_timeout", 300.0)))
        self.api_key = self._resolve_api_key(settings_values)

    def _validate_endpoint(self) -> None:
        if self.host.strip("[]") in _LOOPBACK_HOSTS:
            return
        try:
            validate_public_url(self.base_url)
        except WebSnapshotError as error:
            raise CloudParseError(str(error)) from error

    def _resolve_api_key(self, settings_values: dict[str, Any]) -> str:
        try:
            key = resolve_ai_api_key("xuntu_cloud", self.v1_url, scope="vlm")
        except AIProviderError as error:
            raise CloudParseError(str(error)) from error
        if key:
            return key
        target_origin = endpoint_origin(
            self.base_url, error_cls=CloudParseError, message="云端解析服务地址源无效"
        )
        raw_models = settings_values.get("ai_models")
        if isinstance(raw_models, list):
            for item in raw_models:
                if not isinstance(item, dict) or item.get("provider") != "xuntu_cloud":
                    continue
                pid = str(item.get("id") or "").strip()
                if not pid:
                    continue
                prof_origin_raw = str(
                    item.get("base_url") or ""
                ).strip() or default_origin_for_provider("xuntu_cloud")
                try:
                    prof_origin = endpoint_origin(prof_origin_raw, error_cls=CloudParseError)
                except CloudParseError:
                    continue
                if prof_origin != target_origin:
                    continue
                try:
                    key = resolve_ai_api_key(
                        "xuntu_cloud",
                        self.v1_url,
                        scope="vlm",
                        profile_id=pid,
                        bound_profile_origin=prof_origin_raw,
                    )
                except AIProviderError as error:
                    raise CloudParseError(str(error)) from error
                if key:
                    return key
        return ""

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "X-Xuntu-Client": XUNTU_CLIENT_VERSION,
            "X-Xuntu-Role": "cloud_parse",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if extra:
            headers.update(extra)
        return headers

    def _client(self, *, timeout_seconds: float | None = None) -> httpx2.Client:
        self._validate_endpoint()
        timeout = timeout_seconds if timeout_seconds is not None else self.request_timeout
        return httpx2.Client(
            timeout=httpx2.Timeout(timeout, connect=10.0),
            trust_env=self.use_proxy,
            follow_redirects=False,
        )

    def lookup_sha256(self, source_sha256: str, page_count: int) -> CloudLookupResult:
        url = f"{self.v1_url}/parse/lookup"
        body = {
            "source_sha256": source_sha256,
            "protocol": "metrail-source@1",
            "page_count": int(page_count),
        }
        try:
            with self._client() as client:
                response = client.post(url, json=body, headers=self._headers())
        except httpx2.HTTPError as error:
            raise CloudParseError(f"无法连接云端 SHA-256 查询接口：{error}") from error

        if response.status_code == 404:
            return CloudLookupResult(hit=False, service_url=self.base_url)
        if response.status_code in (401, 403):
            raise CloudParseError(
                f"云端解析鉴权失败（HTTP {response.status_code}），请检查寻途云密钥"
            )
        if response.status_code >= 400:
            raise CloudParseError(f"云端 SHA-256 查询失败（HTTP {response.status_code}）")

        _check_response_size(response)
        try:
            payload = response.json()
        except ValueError as error:
            raise CloudParseError("云端 SHA-256 查询未返回有效 JSON") from error
        if not isinstance(payload, dict):
            raise CloudParseError("云端 SHA-256 查询响应格式无效")

        status = payload.get("status")
        if status == "miss":
            return CloudLookupResult(hit=False, service_url=self.base_url)
        if status == "hit":
            chunks_bytes, structure_bytes, backend = _decode_artifacts_payload(payload)
            return CloudLookupResult(
                hit=True,
                chunks=chunks_bytes,
                raw_structure=structure_bytes,
                backend=backend,
                service_url=self.base_url,
            )
        raise CloudParseError(f"云端 SHA-256 查询返回未知状态：{status}")

    def submit_and_poll(
        self,
        pdf_path: Path,
        source_sha256: str,
        *,
        is_cancelled: Callable[[], bool] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[bytes, bytes, str]:
        if is_cancelled and is_cancelled():
            raise CloudParseCancelled("云端解析任务已取消")

        pdf_bytes = pdf_path.read_bytes()
        if hashlib.sha256(pdf_bytes).hexdigest() != source_sha256:
            raise CloudParseError("论文原文 SHA-256 校验不一致，已取消云端上传")

        submit_url = f"{self.v1_url}/parse/jobs"
        submit_headers = self._headers(
            {
                "Content-Type": "application/pdf",
                "X-Source-Sha256": source_sha256,
            }
        )
        deadline = time.monotonic() + self.job_timeout
        try:
            with self._client(timeout_seconds=max(self.request_timeout, 60.0)) as client:
                submit_resp = client.post(submit_url, content=pdf_bytes, headers=submit_headers)
                if submit_resp.status_code in (401, 403):
                    raise CloudParseError(
                        f"云端解析提交鉴权失败（HTTP {submit_resp.status_code}），请检查寻途云密钥"
                    )
                if submit_resp.status_code >= 400:
                    raise CloudParseError(f"云端解析提交失败（HTTP {submit_resp.status_code}）")
                _check_response_size(submit_resp)
                submit_payload = submit_resp.json()
                if not isinstance(submit_payload, dict):
                    raise CloudParseError("云端解析提交响应格式无效")

                if submit_payload.get("status") == "ready":
                    return _decode_artifacts_payload(submit_payload)

                job_id = str(submit_payload.get("job_id") or "").strip()
                if not _JOB_ID_RE.fullmatch(job_id):
                    raise CloudParseError("云端解析未返回有效的任务 ID")

                poll_url = f"{self.v1_url}/parse/jobs/{job_id}"
                while True:
                    if is_cancelled and is_cancelled():
                        raise CloudParseCancelled("云端解析任务已取消")
                    if time.monotonic() >= deadline:
                        raise CloudParseError("云端解析任务轮询超时")

                    poll_resp = client.get(poll_url, headers=self._headers())
                    if poll_resp.status_code in (401, 403):
                        raise CloudParseError(
                            f"云端解析轮询鉴权失败（HTTP {poll_resp.status_code}），请检查寻途云密钥"
                        )
                    if poll_resp.status_code >= 400:
                        raise CloudParseError(f"云端解析轮询失败（HTTP {poll_resp.status_code}）")
                    _check_response_size(poll_resp)
                    poll_payload = poll_resp.json()
                    if not isinstance(poll_payload, dict):
                        raise CloudParseError("云端解析轮询响应格式无效")

                    status = poll_payload.get("status")
                    if status == "ready":
                        return _decode_artifacts_payload(poll_payload)
                    if status in {"error", "failed", "cancelled"}:
                        err_detail = str(poll_payload.get("error") or status).strip()
                        raise CloudParseError(f"云端解析失败：{err_detail}")

                    progress = poll_payload.get("progress")
                    if isinstance(progress, dict) and on_progress is not None:
                        on_progress(progress)

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CloudParseError("云端解析任务轮询超时")
                    sleep_target = min(self.poll_interval, remaining)
                    step_end = time.monotonic() + sleep_target
                    while time.monotonic() < step_end:
                        if is_cancelled and is_cancelled():
                            raise CloudParseCancelled("云端解析任务已取消")
                        time.sleep(min(0.1, max(0.0, step_end - time.monotonic())))
        except CloudParseError:
            raise
        except httpx2.HTTPError as error:
            raise CloudParseError(f"云端解析网络请求异常：{error}") from error
        except ValueError as error:
            raise CloudParseError("云端解析接口未返回有效 JSON") from error

    def check_connection(self) -> dict[str, Any]:
        health_url = f"{self.v1_url}/parse/health"
        models_url = f"{self.v1_url}/models"
        payload: dict[str, Any] = {}
        try:
            with self._client(timeout_seconds=min(self.request_timeout, 25.0)) as client:
                response = client.get(health_url, headers=self._headers())
                if response.status_code == 404:
                    response = client.get(models_url, headers=self._headers())
                if response.status_code in (401, 403):
                    raise CloudParseError(
                        f"云端解析鉴权失败（HTTP {response.status_code}），请检查寻途云密钥"
                    )
                if response.status_code >= 400:
                    raise CloudParseError(f"云端解析健康检查失败（HTTP {response.status_code}）")
                try:
                    raw_payload = response.json()
                    if isinstance(raw_payload, dict):
                        payload = raw_payload
                except ValueError:
                    payload = {}
        except CloudParseError:
            raise
        except httpx2.HTTPError as error:
            raise CloudParseError(f"无法连接云端解析服务（{self.base_url}）：{error}") from error

        version = str(payload.get("version") or "metrail-source@1")
        return {
            "ok": True,
            "compatible": True,
            "mode": "cloud_only",
            "service": "Xuntu Cloud Parse",
            "endpoint": self.base_url,
            "version": version,
            "message": f"云端 SHA-256 解析接口连接正常（{self.base_url}），产物遵循 metrail-source@1 标准协议",
        }
