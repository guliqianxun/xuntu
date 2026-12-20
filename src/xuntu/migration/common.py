"""What every part of the bundle code shares: the format's limits and entry rules, small file and
SQLite helpers, and the state an export or a merge passes from one domain to the next."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import stat
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from xuntu.core.limits import COPY_CHUNK_BYTES, MAX_PDF_BYTES
from xuntu.migration_sync import Base, Conflict
from xuntu.parsing.web_snapshot import MAX_IMAGE_BYTES

BACKUP_SCHEMA = "xuntu-backup@1"
MAX_IMPORT_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_UNCOMPRESSED_TOTAL_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
MAX_ARCHIVE_ENTRIES = 20_000
MAX_METADATA_ENTRY_BYTES = 64 * 1024 * 1024  # 64 MiB

PAPER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_ASSET_RE = re.compile(r"^[A-Za-z0-9._-]{1,180}$")
METRAIL_FILE_RE = re.compile(r"^metrail-[0-9a-f]{64}\.jsonl$")
STRUCTURE_FILE_RE = re.compile(r"^structure-[0-9a-f]{64}\.json$")

ExportScope = Literal["metadata", "files", "full"]

PORTABLE_SETTINGS_KEYS = (
    "parser_mode",
    "vlm_provider",
    "vlm_url",
    "vlm_model",
    "vlm_timeout",
    "vlm_max_output_tokens",
    "vlm_render_scale",
    "vlm_response_format",
    "vlm_use_proxy",
    "model_url",
    "model_name",
    "model_timeout",
    "model_max_input_chars",
    "model_max_output_tokens",
    "model_response_format",
    "model_enable_thinking",
    "ai_models",
    "ai_roles",
    "enabled_format_plugins",
)

SUMMARY_KEYS = (
    "papers_added",
    "papers_updated",
    "collections_added",
    "highlights_merged",
    "guides_merged",
    "agent_sessions_added",
    "custom_fields_updated",
)


class MigrationError(ValueError):
    """Domain error mapped cleanly to an HTTP status code."""

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class Export:
    """One export being collected: what was picked, and the tables so far, in domain order."""

    include_agent: bool
    #: None takes the whole library; otherwise only these papers, filed only in `collection_ids`.
    paper_ids: set[str] | None = None
    collection_ids: set[str] = field(default_factory=set)
    tables: dict[str, Any] = field(default_factory=dict)
    #: The papers going in; set by the papers domain, which runs first.
    exported: set[str] = field(default_factory=set)

    @property
    def partial(self) -> bool:
        return self.paper_ids is not None


@dataclass
class Merge:
    """One bundle being merged in one transaction; each domain reads it and adds to it in turn."""

    tables: dict[str, Any]
    data_root: Path
    include_agent: bool
    warnings: list[str]
    bases: dict[str, Base]
    conflicts: list[Conflict]
    rule_conflicts: list[dict[str, Any]]
    summary: dict[str, int] = field(default_factory=lambda: dict.fromkeys(SUMMARY_KEYS, 0))
    #: Every paper here once the papers domain has run: what the other rows may hang on.
    paper_ids: set[str] = field(default_factory=set)
    #: Papers whose parse came with the bundle: their parse files come too.
    newer_paper_ids: set[str] = field(default_factory=set)
    #: Per paper, the highlights taken from the bundle, and those kept because edited later here.
    updated_highlight_ids: dict[str, set[str]] = field(default_factory=dict)
    newer_here_highlight_ids: dict[str, set[str]] = field(default_factory=dict)


def unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        is not None
    )


def fetch_dicts(db: sqlite3.Connection, table_name: str, order_by: str = "") -> list[dict[str, Any]]:
    if not table_exists(db, table_name):
        return []
    suffix = f" ORDER BY {order_by}" if order_by else ""
    return [dict(row) for row in db.execute(f"SELECT * FROM {table_name}{suffix}")]


def safe_regular_file(path: Path, *, max_bytes: int | None = None) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    if max_bytes is not None:
        try:
            if path.stat().st_size > max_bytes:
                return False
        except OSError:
            return False
    return True


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_write_bytes(dest: Path, payload: bytes, tmp_dir: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f".mig-{uuid.uuid4().hex}.tmp"
    try:
        tmp_path.write_bytes(payload)
        tmp_path.replace(dest)
    except Exception:
        unlink_quietly(tmp_path)
        raise


# --- Entries of a bundle --------------------------------------------------------------------


def validate_archive_entry(info: zipfile.ZipInfo) -> tuple[str, str, int]:
    """Validate path safety, symlink bit, allowlist, and return `(path, category, max_bytes)`."""
    raw_name = info.filename
    mode = info.external_attr >> 16
    if mode and stat.S_ISLNK(mode):
        raise MigrationError(f"迁移包禁止包含符号链接：{raw_name}", 422)
    if (
        not raw_name
        or raw_name.startswith("/")
        or "\\" in raw_name
        or ":" in raw_name
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_name)
    ):
        raise MigrationError(f"迁移包包含非法路径：{raw_name}", 422)

    cleaned = raw_name.rstrip("/") if info.is_dir() else raw_name
    parts = cleaned.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise MigrationError(f"迁移包路径存在目录穿越风险：{raw_name}", 422)
    if info.is_dir():
        if parts[0] not in ("db", "papers", "files"):
            raise MigrationError(f"迁移包包含不受支持的目录：{raw_name}", 422)
        return cleaned, "dir", 0

    if parts == ["manifest.json"]:
        return raw_name, "manifest", MAX_METADATA_ENTRY_BYTES
    if parts == ["db", "tables.json"]:
        return raw_name, "db_tables", MAX_METADATA_ENTRY_BYTES
    if parts == ["db", "portable_settings.json"]:
        return raw_name, "portable_settings", MAX_METADATA_ENTRY_BYTES

    if len(parts) >= 3 and parts[0] == "files" and PAPER_ID_RE.fullmatch(parts[1]):
        if parts[2:] == ["source.pdf"]:
            return raw_name, "pdf", MAX_PDF_BYTES
        if len(parts) == 4 and parts[2] == "assets" and SAFE_ASSET_RE.fullmatch(parts[3]):
            return raw_name, "web_asset", MAX_IMAGE_BYTES

    if len(parts) >= 3 and parts[0] == "papers" and PAPER_ID_RE.fullmatch(parts[1]):
        sub = parts[2:]
        if sub == ["document.json"] or sub == ["web_snapshot.json"]:
            return raw_name, "mutable_artifact", MAX_METADATA_ENTRY_BYTES
        if len(sub) == 1 and (
            METRAIL_FILE_RE.fullmatch(sub[0]) or STRUCTURE_FILE_RE.fullmatch(sub[0])
        ):
            return raw_name, "immutable_artifact", MAX_METADATA_ENTRY_BYTES
        if sub == ["data", "pdf_annotations.json"] or sub == ["data", "knowledge.sqlite3"]:
            return raw_name, "mutable_artifact", MAX_METADATA_ENTRY_BYTES
        if (
            len(sub) == 3
            and sub[:2] == ["data", "revisions"]
            and SAFE_ASSET_RE.fullmatch(sub[2])
            and sub[2].endswith(".json")
        ):
            return raw_name, "immutable_artifact", MAX_METADATA_ENTRY_BYTES

    raise MigrationError(f"迁移包包含不受支持的条目：{raw_name}", 422)


def read_zip_member_to_file(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    dest: Path,
    *,
    max_bytes: int,
) -> tuple[int, str]:
    total = 0
    hasher = hashlib.sha256()
    with zf.open(info, "r") as src, dest.open("wb") as out:
        while chunk := src.read(COPY_CHUNK_BYTES):
            total += len(chunk)
            if total > max_bytes:
                raise MigrationError(f"迁移包条目超过大小限制：{info.filename}", 413)
            hasher.update(chunk)
            out.write(chunk)
    return total, hasher.hexdigest()


def read_zip_member_bytes(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as src:
        while chunk := src.read(COPY_CHUNK_BYTES):
            total += len(chunk)
            if total > max_bytes:
                raise MigrationError(f"迁移包条目超过大小限制：{info.filename}", 413)
            chunks.append(chunk)
    return b"".join(chunks)
