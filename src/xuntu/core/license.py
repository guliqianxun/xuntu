"""Offline Ed25519 desktop license verification, issuance, and local persistence."""

from __future__ import annotations

import base64
import importlib
import importlib.util
import json
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core import ed25519

LICENSE_PREFIX = "XUNTU1"
LICENSE_FILENAME = ".license.json"

LicensePlan = Literal["pro_lifetime", "pro_annual", "supporter", "team"]

PLAN_LABELS: dict[str, str] = {
    "community": "社区免费版",
    "pro_lifetime": "Pro 买断版",
    "pro_annual": "Pro 年度版",
    "supporter": "早鸟支持者版",
    "team": "课题组 / 团队版",
}

# Every paid plan unlocks the single "pro" entitlement that `xuntu_pro` gates on. Add a
# finer-grained feature name here only once shipped code actually checks it: names are
# baked into signed keys, so a phantom feature is a promise that cannot be recalled.
DEFAULT_PLAN_FEATURES: dict[str, tuple[str, ...]] = {
    "pro_lifetime": ("pro",),
    "pro_annual": ("pro",),
    "supporter": ("pro",),
    "team": ("pro",),
}

# Embed your production Ed25519 public key(s) here before cutting commercial desktop installers.
# Generate a fresh keypair locally with:
#   uv run python scripts/xuntu_license_cli.py keygen
# Keep the private seed strictly offline (NEVER commit private keys to git).
EMBEDDED_PUBLIC_KEYS: dict[str, str] = {}


class LicenseError(ValueError):
    """Raised when an offline license key is malformed, invalid, or expired."""


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(token: str) -> bytes:
    cleaned = token.strip()
    if not cleaned:
        raise LicenseError("授权码格式无效")
    pad = "=" * ((4 - len(cleaned) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(cleaned + pad)
    except (ValueError, TypeError) as exc:
        raise LicenseError("授权码编码格式无效") from exc


def decode_key_bytes(encoded: str) -> bytes:
    """Decode a 32-byte Ed25519 key from base64url or hex string."""
    cleaned = encoded.strip()
    if len(cleaned) == 64:
        try:
            raw_hex = bytes.fromhex(cleaned)
            if len(raw_hex) == 32:
                return raw_hex
        except ValueError:
            pass
    raw = b64url_decode(cleaned)
    if len(raw) != 32:
        raise ValueError("Ed25519 密钥长度必须为 32 字节")
    return raw


def configured_public_keys(
    override: dict[str, str] | None = None,
) -> dict[str, bytes]:
    """Resolve active verification public keys from explicit override, env, or embedded map."""
    raw_map: dict[str, str] = dict(EMBEDDED_PUBLIC_KEYS)
    if raw_map:
        # Release build: trust only the embedded issuer keys. Honouring the environment
        # here would let anyone self-issue a license against an official installer.
        return _decode_public_keys(raw_map, override)

    env_json = os.getenv("XUNTU_LICENSE_PUBLIC_KEYS", "").strip()
    if env_json:
        try:
            parsed = json.loads(env_json)
        except ValueError as exc:
            raise LicenseError("环境变量 XUNTU_LICENSE_PUBLIC_KEYS 不是合法 JSON") from exc
        if isinstance(parsed, dict):
            for kid, val in parsed.items():
                if isinstance(kid, str) and isinstance(val, str) and kid.strip() and val.strip():
                    raw_map[kid.strip()] = val.strip()

    env_single = os.getenv("XUNTU_LICENSE_PUBLIC_KEY", "").strip()
    if env_single:
        raw_map["k1"] = env_single

    return _decode_public_keys(raw_map, override)


def _decode_public_keys(
    raw_map: dict[str, str], override: dict[str, str] | None
) -> dict[str, bytes]:
    if override:
        for kid, val in override.items():
            if kid.strip() and val.strip():
                raw_map[kid.strip()] = val.strip()

    decoded: dict[str, bytes] = {}
    for kid, encoded in raw_map.items():
        try:
            decoded[kid] = decode_key_bytes(encoded)
        except (ValueError, LicenseError):
            continue
    return decoded


def issue_license_key(
    *,
    private_seed: bytes,
    plan: LicensePlan = "pro_lifetime",
    holder_name: str = "",
    holder_email: str = "",
    features: list[str] | tuple[str, ...] | None = None,
    expires_at: int | None = None,
    seats: int = 1,
    key_id: str = "k1",
    license_id: str | None = None,
    issued_at: int | None = None,
) -> str:
    """Mint a signed offline `XUNTU1.<payload>.<signature>` license key."""
    if plan not in DEFAULT_PLAN_FEATURES:
        raise ValueError(f"不支持的授权方案: {plan}")
    clean_features = list(
        dict.fromkeys(
            str(item).strip()
            for item in (features if features is not None else DEFAULT_PLAN_FEATURES[plan])
            if str(item).strip()
        )
    )
    if "pro" not in clean_features:
        clean_features.insert(0, "pro")

    payload: dict[str, Any] = {
        "v": 1,
        "kid": key_id.strip() or "k1",
        "lid": (license_id or f"lic_{secrets.token_hex(6)}").strip(),
        "plan": plan,
        "name": holder_name.strip()[:80],
        "email": holder_email.strip()[:120],
        "features": clean_features,
        "seats": max(1, int(seats)),
        "iat": int(issued_at if issued_at is not None else time.time()),
        "exp": int(expires_at) if expires_at is not None else None,
    }
    encoded_payload = b64url_encode(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
    )
    signing_input = f"{LICENSE_PREFIX}.{encoded_payload}".encode("ascii")
    signature = ed25519.sign(private_seed, signing_input)
    return f"{LICENSE_PREFIX}.{encoded_payload}.{b64url_encode(signature)}"


def mask_license_key(key: str) -> str:
    compact = "".join(key.strip().split())
    if len(compact) <= 20:
        return compact
    return f"{compact[:12]}…{compact[-8:]}"


def verify_license_key(
    license_key: str,
    *,
    public_keys: dict[str, bytes] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify an offline license key strictly using Ed25519 public key cryptography."""
    compact = "".join((license_key or "").strip().split())
    parts = compact.split(".")
    if len(parts) != 3 or parts[0] != LICENSE_PREFIX:
        raise LicenseError("授权码格式不正确，应以 XUNTU1. 开头并包含三段内容")

    payload_b64, sig_b64 = parts[1], parts[2]
    payload_bytes = b64url_decode(payload_b64)
    sig_bytes = b64url_decode(sig_b64)
    if len(sig_bytes) != 64:
        raise LicenseError("授权码签名长度无效")

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LicenseError("授权码载荷无法解析") from exc
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise LicenseError("不支持的授权码版本")

    keys = public_keys if public_keys is not None else configured_public_keys()
    if not keys:
        raise LicenseError(
            "当前构建尚未配置离线授权公钥，请先通过 xuntu_license_cli.py keygen 生成并配置公钥"
        )

    kid = str(payload.get("kid") or "k1").strip()
    pubkey = keys.get(kid)
    if pubkey is None:
        raise LicenseError(f"授权码密钥标识（{kid}）不受当前版本信任")

    signing_input = f"{LICENSE_PREFIX}.{payload_b64}".encode("ascii")
    if not ed25519.verify(pubkey, signing_input, sig_bytes):
        raise LicenseError("授权码签名校验失败，请确认未遗漏或修改字符")

    plan = str(payload.get("plan") or "").strip()
    if plan not in DEFAULT_PLAN_FEATURES:
        raise LicenseError(f"授权码包含无效的方案标识: {plan or '空'}")

    raw_features = payload.get("features")
    features = (
        [str(item).strip() for item in raw_features if isinstance(item, str) and item.strip()]
        if isinstance(raw_features, list)
        else list(DEFAULT_PLAN_FEATURES[plan])
    )
    expires_at_raw = payload.get("exp")
    expires_at = int(expires_at_raw) if isinstance(expires_at_raw, (int, float)) else None
    issued_at_raw = payload.get("iat")
    issued_at = int(issued_at_raw) if isinstance(issued_at_raw, (int, float)) else None
    current_ts = float(now if now is not None else time.time())
    expired = expires_at is not None and current_ts > float(expires_at)

    return {
        "status": "expired" if expired else "active",
        "is_pro": not expired,
        "plan": plan,
        "plan_label": PLAN_LABELS.get(plan, plan),
        "features": [] if expired else features,
        "holder_name": str(payload.get("name") or "").strip(),
        "holder_email": str(payload.get("email") or "").strip(),
        "license_id": str(payload.get("lid") or "").strip(),
        "seats": max(1, int(payload.get("seats") or 1)),
        "issued_at": issued_at,
        "expires_at": expires_at,
        "key_id": kid,
        "key_preview": mask_license_key(compact),
        "issuer_configured": True,
        "error": "该授权码已过期，请续费或更换有效授权码" if expired else None,
    }


def _community_status(
    *,
    issuer_configured: bool,
    status: Literal["community", "invalid"] = "community",
    error: str | None = None,
    key_preview: str = "",
) -> dict[str, Any]:
    return {
        "status": status,
        "is_pro": False,
        "plan": "community",
        "plan_label": PLAN_LABELS["community"],
        "features": [],
        "holder_name": "",
        "holder_email": "",
        "license_id": "",
        "seats": 1,
        "issued_at": None,
        "expires_at": None,
        "key_id": "",
        "key_preview": key_preview,
        "issuer_configured": issuer_configured,
        "error": error,
    }


class LicenseStore:
    """Manages local offline license activation stored inside Xuntu's data directory."""

    def __init__(
        self,
        *,
        data_root: Callable[[], Path],
        public_keys_override: dict[str, str] | None = None,
    ) -> None:
        self._data_root = data_root
        self._public_keys_override = public_keys_override

    def _file_path(self) -> Path:
        return self._data_root() / LICENSE_FILENAME

    def _public_keys(self) -> dict[str, bytes]:
        return configured_public_keys(self._public_keys_override)

    def read_status(self, *, now: float | None = None) -> dict[str, Any]:
        keys = self._public_keys()
        issuer_configured = bool(keys)
        path = self._file_path()
        if not path.is_file():
            return _community_status(issuer_configured=issuer_configured)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _community_status(
                issuer_configured=issuer_configured,
                status="invalid",
                error="本地授权文件已损坏，请重新输入授权码激活",
            )
        license_key = str(raw.get("license_key") or "").strip() if isinstance(raw, dict) else ""
        if not license_key:
            return _community_status(issuer_configured=issuer_configured)
        try:
            return verify_license_key(license_key, public_keys=keys, now=now)
        except LicenseError as exc:
            return _community_status(
                issuer_configured=issuer_configured,
                status="invalid",
                error=str(exc),
                key_preview=mask_license_key(license_key),
            )

    def has_feature(self, feature: str = "pro") -> bool:
        return feature in self.read_status()["features"]

    def activate(self, license_key: str, *, now: float | None = None) -> dict[str, Any]:
        compact = "".join((license_key or "").strip().split())
        keys = self._public_keys()
        verified = verify_license_key(compact, public_keys=keys, now=now)
        if not verified["is_pro"]:
            raise LicenseError(verified["error"] or "该授权码已过期，无法激活")

        root = self._data_root()
        root.mkdir(parents=True, exist_ok=True)
        path = self._file_path()
        tmp = path.with_suffix(".tmp")
        payload = {
            "schema": "xuntu-license@1",
            "license_key": compact,
            "activated_at": int(now if now is not None else time.time()),
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return verified

    def deactivate(self) -> dict[str, Any]:
        path = self._file_path()
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            raise HTTPException(500, f"无法移除本地授权文件: {exc}") from exc
        return _community_status(issuer_configured=bool(self._public_keys()))


class ActivateLicenseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    license_key: str = Field(min_length=16, max_length=4096)


def create_license_router(store: LicenseStore) -> APIRouter:
    """Create FastAPI endpoints mounted under /api/license."""
    router = APIRouter(prefix="/api/license")

    @router.get("")
    def get_license_status() -> dict[str, Any]:
        return store.read_status()

    @router.post("/activate")
    def activate_license(body: ActivateLicenseBody) -> dict[str, Any]:
        try:
            return store.activate(body.license_key)
        except LicenseError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.delete("")
    def deactivate_license() -> dict[str, Any]:
        return store.deactivate()

    return router


def require_feature(store: LicenseStore, feature: str = "pro") -> Callable[[], None]:
    """FastAPI dependency that rejects the request with 402 unless the license grants `feature`."""

    def dependency() -> None:
        if not store.has_feature(feature):
            raise HTTPException(402, "该功能需要有效的 Pro 授权，请在「设置」中激活授权码")

    return dependency


PRO_PACKAGE = "xuntu_pro"


def load_pro_plugin(app: FastAPI, store: LicenseStore) -> bool:
    """Open-core seam: mount the separately distributed closed package when it is installed.

    `xuntu_pro` is not part of this repository. It must expose
    `register(app: FastAPI, license_store: LicenseStore) -> None` and guard its own routes
    with `Depends(require_feature(license_store))`. A broken install fails startup loudly
    rather than silently shipping a paid build without it.
    """
    if importlib.util.find_spec(PRO_PACKAGE) is None:
        return False
    importlib.import_module(PRO_PACKAGE).register(app, store)
    return True
