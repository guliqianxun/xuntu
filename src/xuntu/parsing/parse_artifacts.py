"""Read the current parser snapshot from verified, immutable source artifacts."""

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from xuntu.core.paper_types import PaperRecord
from xuntu.core.source_pdf import open_verified_pdf, source_pdf_path
from xuntu.parsing.document import normalize, normalize_structure

MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
CANONICAL_PROVIDERS = frozenset({"metrail", "local_vlm", "cloud_parse"})


@dataclass(frozen=True)
class VerifiedParse:
    blocks: list[dict]
    sources: list[dict]
    structure: dict
    provenance: dict


def _read(path: Path, expected: str) -> bytes:
    # The descriptor check and O_NOFOLLOW also reject replacements by symlinks.
    if path.is_symlink():
        raise ValueError("解析产物不是普通文件，或超过大小限制")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    with os.fdopen(os.open(path, flags), "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_size > MAX_ARTIFACT_BYTES:
            raise ValueError("解析产物不是普通文件，或超过大小限制")
        raw = stream.read(MAX_ARTIFACT_BYTES + 1)
    if len(raw) > MAX_ARTIFACT_BYTES or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("解析产物已改变，与保存的 SHA-256 不一致")
    return raw


def load_verified_parse(data_root: Path, paper: PaperRecord) -> VerifiedParse:
    """Never use mutable document.json, previews, notes, or unrelated snapshots."""
    provider = paper.get("parser_provider")
    if paper.get("state") != "ready" or provider not in CANONICAL_PROVIDERS:
        raise ValueError("请先完成标准协议解析（metrail / 本机 VLM / 云端解析），再运行抽取")
    try:
        provenance = paper["parse_provenance"] or {}
        snapshot = paper["structure_snapshot"]
        for value in (
            snapshot,
            paper["sha256"],
            provenance["artifact_sha256"],
            provenance["structure_sha256"],
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError("解析产物身份信息无效")
        if provenance["provider"] != provider or provenance["source_sha256"] != paper["sha256"]:
            raise ValueError("解析产物与原文身份不一致")
        artifact_name = f"metrail-{provenance['artifact_sha256']}.jsonl"
        structure_name = f"structure-{snapshot}.json"
        if (
            paper["parse_artifact"] != artifact_name
            or provenance["structure_file"] != structure_name
        ):
            raise ValueError("解析产物文件名与保存的身份不一致")
        with open_verified_pdf(data_root, paper):
            pass
        directory = source_pdf_path(data_root, paper["id"]).parent
        raw = _read(directory / artifact_name, provenance["artifact_sha256"])
        structure = json.loads(_read(directory / structure_name, provenance["structure_sha256"]))
        if structure["snapshot_id"] != snapshot or structure["schema"] != "metrail-source@1":
            raise ValueError("当前来源快照身份不一致")
        blocks = normalize(raw.decode("utf-8"), paper["pdf_info"])
        sources = normalize_structure(structure, paper["pdf_info"], paper["sha256"])
        return VerifiedParse(blocks, sources, structure, dict(provenance))
    except (
        OSError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        UnicodeError,
        RecursionError,
    ) as error:
        raise ValueError("无法读取完整的原始解析快照，请重新核对解析结果") from error
