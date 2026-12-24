"""Local write-only API credential storage for desktop and self-hosted setups.

Security boundaries:
- Secrets are stored in `<data_root>/.credentials.json` (0o600 on POSIX),
  completely separated from `xuntu.sqlite3` and exportable settings JSON.
- A configuration's own key comes first, then the server's environment variables, then the
  saved keys that configurations share.
- Read APIs only expose booleans and masked previews (never plaintext keys).
- Next to each model key stands where it may be sent, as `scheme://host[:port]` origins. A key
  with none is kept but never sent. A key whose name has no entry at all was saved by a version
  that did not record this; `bind_unrecorded_origins` gives it one at the next start.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

CredentialName = Literal[
    "vlm_api_key",
    "google_api_key",
    "deepseek_api_key",
    "model_api_key",
    "xuntu_cloud_api_key",
    "openalex_api_key",
]

CREDENTIAL_NAMES: tuple[CredentialName, ...] = (
    "vlm_api_key",
    "google_api_key",
    "deepseek_api_key",
    "model_api_key",
    "xuntu_cloud_api_key",
    "openalex_api_key",
)

#: Not a model key: it goes to OpenAlex's one fixed address, so no address is recorded for it.
OPENALEX: CredentialName = "openalex_api_key"

_DPAPI_PREFIX = "dpapi:v1:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _win_dpapi_protect(raw: bytes) -> bytes:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise RuntimeError("Windows DPAPI 不可用")
    crypt32 = windll.crypt32
    kernel32 = windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(raw, len(raw)) if raw else ctypes.create_string_buffer(1)
    blob_in = _DataBlob(
        len(raw),
        ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)),
    )
    blob_out = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        win_err = getattr(ctypes, "WinError", OSError)
        raise win_err()
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _win_dpapi_unprotect(raw: bytes) -> bytes:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise RuntimeError("Windows DPAPI 不可用")
    crypt32 = windll.crypt32
    kernel32 = windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(raw, len(raw)) if raw else ctypes.create_string_buffer(1)
    blob_in = _DataBlob(
        len(raw),
        ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)),
    )
    blob_out = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        win_err = getattr(ctypes, "WinError", OSError)
        raise win_err()
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _encrypt_secret_at_rest(plaintext: str) -> str:
    if not plaintext:
        return ""
    if os.name != "nt":
        return plaintext
    protected = _win_dpapi_protect(plaintext.encode("utf-8"))
    return _DPAPI_PREFIX + base64.b64encode(protected).decode("ascii")


def _decrypt_secret_at_rest(stored: str) -> str:
    cleaned = stored.strip()
    if not cleaned:
        return ""
    if not cleaned.startswith(_DPAPI_PREFIX):
        return cleaned
    if os.name != "nt":
        return ""
    encoded = cleaned[len(_DPAPI_PREFIX) :]
    try:
        cipher = base64.b64decode(encoded, validate=True)
        plain = _win_dpapi_unprotect(cipher).decode("utf-8").strip()
    except (OSError, ValueError, UnicodeDecodeError, RuntimeError):
        return ""
    return plain


_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_LOCK = threading.Lock()
_ROOT_RESOLVER: Callable[[], Path] | None = None


def set_credentials_root(resolver: Callable[[], Path] | None) -> None:
    """Register the active data directory resolver (called once from main.py)."""
    global _ROOT_RESOLVER
    _ROOT_RESOLVER = resolver


def _credentials_path(data_dir: Path | None = None) -> Path | None:
    root = data_dir if data_dir is not None else (_ROOT_RESOLVER() if _ROOT_RESOLVER else None)
    if root is None:
        return None
    return root / ".credentials.json"


def validate_secret_value(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > 512:
        raise ValueError("API 密钥长度超过限制（最多 512 字符）")
    if any(ord(ch) < 32 or ord(ch) > 126 or ch.isspace() for ch in cleaned):
        raise ValueError("API 密钥包含无效字符或空白，请检查粘贴内容")
    return cleaned


def mask_secret(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:3]}••••{cleaned[-4:]}"


@dataclass
class Credentials:
    """The credentials file, decrypted, as it was at one moment."""

    keys: dict[str, str] = field(default_factory=dict)
    profile_keys: dict[str, str] = field(default_factory=dict)
    key_origins: dict[str, list[str]] = field(default_factory=dict)
    profile_key_origins: dict[str, list[str]] = field(default_factory=dict)


def _read_file_unlocked(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _recorded_origins(raw: Any, keys: Iterable[str]) -> dict[str, list[str]]:
    """What the file says about where these keys go; no entry for one from before the upgrade."""
    # Damage is not absence: these keys were given an address once and get no other.
    if not isinstance(raw, dict):
        return {name: [] for name in keys}
    return {
        name: [origin for origin in origins if isinstance(origin, str)]
        if isinstance(origins, list)
        else []
        for name, origins in raw.items()
    }


def _read_unlocked(path: Path) -> Credentials:
    raw = _read_file_unlocked(path)
    found = Credentials()
    for name in CREDENTIAL_NAMES:
        val = raw.get(name)
        if isinstance(val, str) and val.strip():
            decrypted = _decrypt_secret_at_rest(val)
            if decrypted:
                found.keys[name] = decrypted
    raw_profiles = raw.get("profile_keys")
    if isinstance(raw_profiles, dict):
        for pid, val in raw_profiles.items():
            if (
                isinstance(pid, str)
                and _PROFILE_ID_RE.fullmatch(pid.strip())
                and isinstance(val, str)
                and val.strip()
            ):
                decrypted = _decrypt_secret_at_rest(val)
                if decrypted:
                    found.profile_keys[pid.strip()] = decrypted
    found.key_origins = _recorded_origins(
        raw.get("key_origins", {}), found.keys.keys() - {OPENALEX}
    )
    found.profile_key_origins = _recorded_origins(
        raw.get("profile_key_origins", {}), found.profile_keys
    )
    return found


def _write_unlocked(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    if os.name != "nt":
        os.chmod(path, 0o600)


def read_credentials(data_dir: Path | None = None) -> Credentials:
    """Keys and where they may go, read together: a key is never paired with another's address."""
    path = _credentials_path(data_dir)
    if path is None:
        return Credentials()
    with _LOCK:
        return _read_unlocked(path)


def read_local_credentials(data_dir: Path | None = None) -> dict[str, str]:
    return read_credentials(data_dir).keys


def get_local_credential(name: CredentialName, data_dir: Path | None = None) -> str:
    return read_local_credentials(data_dir).get(name, "")


def read_profile_credentials(data_dir: Path | None = None) -> dict[str, str]:
    return read_credentials(data_dir).profile_keys


def bind_unrecorded_origins(
    key_origins: Mapping[str, list[str]],
    profile_key_origins: Mapping[str, list[str]],
    data_dir: Path | None = None,
) -> None:
    """Record these for the keys that have no entry yet. The keys themselves are not rewritten."""
    path = _credentials_path(data_dir)
    if path is None:
        return
    with _LOCK:
        raw = _read_file_unlocked(path)
        changed = False
        for name, given in (
            ("key_origins", key_origins),
            ("profile_key_origins", profile_key_origins),
        ):
            recorded = _recorded_origins(raw.get(name, {}), given)
            missing = {ident: origins for ident, origins in given.items() if ident not in recorded}
            if missing:
                raw[name] = {**recorded, **missing}
                changed = True
        if changed:
            _write_unlocked(path, raw)


def save_local_credentials(
    updates: dict[str, Any],
    data_dir: Path | None = None,
    *,
    profile_keys: Mapping[str, str | None] | None = None,
    key_origins: Mapping[str, list[str]] | None = None,
    profile_key_origins: Mapping[str, list[str]] | None = None,
) -> dict[str, str]:
    """Save, replace or (with an empty value) remove keys. A key saved without origins has none."""
    path = _credentials_path(data_dir)
    if path is None:
        raise ValueError("尚未初始化本机数据目录，无法保存密钥")
    resolved_profile_updates = profile_keys
    if resolved_profile_updates is None and isinstance(updates.get("profile_keys"), dict):
        resolved_profile_updates = updates["profile_keys"]

    with _LOCK:
        stored = _read_unlocked(path)
        current, current_profiles = stored.keys, stored.profile_keys

        for name in CREDENTIAL_NAMES:
            if name not in updates:
                continue
            val = updates[name]
            if val is None:
                continue
            if not isinstance(val, str):
                raise ValueError("API 密钥必须为字符串")
            cleaned = validate_secret_value(val)
            if cleaned:
                current[name] = cleaned
                if name != OPENALEX:
                    stored.key_origins[name] = list((key_origins or {}).get(name, []))
            else:
                current.pop(name, None)
                stored.key_origins.pop(name, None)

        if resolved_profile_updates is not None:
            for pid, val in resolved_profile_updates.items():
                if not isinstance(pid, str) or not _PROFILE_ID_RE.fullmatch(pid):
                    raise ValueError("模型配置 ID 格式无效")
                if val is None:
                    continue
                if not isinstance(val, str):
                    raise ValueError("API 密钥必须为字符串")
                cleaned = validate_secret_value(val)
                if cleaned:
                    current_profiles[pid] = cleaned
                    stored.profile_key_origins[pid] = list((profile_key_origins or {}).get(pid, []))
                else:
                    current_profiles.pop(pid, None)
                    stored.profile_key_origins.pop(pid, None)

        path.parent.mkdir(parents=True, exist_ok=True)
        if not current and not current_profiles:
            if path.exists():
                path.unlink()
            return {}

        payload: dict[str, Any] = {
            name: _encrypt_secret_at_rest(val) for name, val in current.items()
        }
        if current_profiles:
            payload["profile_keys"] = {
                pid: _encrypt_secret_at_rest(val) for pid, val in current_profiles.items()
            }

        if stored.key_origins:
            payload["key_origins"] = stored.key_origins
        if stored.profile_key_origins:
            payload["profile_key_origins"] = stored.profile_key_origins
        _write_unlocked(path, payload)
        return dict(current)


def local_credential_masks(data_dir: Path | None = None) -> dict[str, str]:
    saved = read_local_credentials(data_dir)
    return {name: mask_secret(val) for name, val in saved.items()}


def local_profile_credential_masks(data_dir: Path | None = None) -> dict[str, str]:
    saved = read_profile_credentials(data_dir)
    return {pid: mask_secret(val) for pid, val in saved.items()}


def local_credential_origins(data_dir: Path | None = None) -> dict[str, list[str]]:
    """Where each saved model key may be sent; empty for one that is not sent anywhere."""
    saved = read_credentials(data_dir)
    return {name: saved.key_origins.get(name, []) for name in saved.keys if name != OPENALEX}


def local_profile_credential_origins(data_dir: Path | None = None) -> dict[str, list[str]]:
    saved = read_credentials(data_dir)
    return {ident: saved.profile_key_origins.get(ident, []) for ident in saved.profile_keys}
