"""Self-contained MinerU V1 source snapshots with unchanged archive block IDs.

Snapshots preserve the exact content-list bytes from a completely validated ZIP.
They can establish the integrity of fixed parsed text without opening that ZIP;
they do not certify model accuracy or equivalence to the original PDF. Locations
remain page-only. The original ZIP remains the authoritative archive provenance.

The entire JSON snapshot must fit the existing 32 MiB source-file budget. Base64
adds size, so some otherwise valid large ZIP results cannot become snapshots yet.
"""

import base64
import binascii
import hashlib
import json
import re
from typing import Any

from xuntu.parsing.mineru_result import (
    MAX_MEMBER_BYTES,
    MinerUResult,
    MinerUResultError,
    decode_content_list,
    decode_result,
)

MAX_SOURCE_BYTES = 32 * 1024 * 1024
SCHEMA_CONVENTIONS = {
    "schema": "mineru-source@1",
    "provider": "mineru",
    "format": "content-list-v1",
    "page_base": 1,
    "content_page_base": 0,
    "coordinates": "page_only",
    "offset_unit": "unicode_codepoint",
}
SOURCE_FIELDS = frozenset(
    {
        *SCHEMA_CONVENTIONS,
        "archive_sha256",
        "source_sha256",
        "page_count",
        "content_list",
        "snapshot_id",
    }
)
CONTENT_FIELDS = frozenset({"member", "sha256", "encoding", "data"})


def _encoded_snapshot(payload: dict) -> bytes:
    try:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode(
            "utf-8"
        )
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise MinerUResultError("MinerU 来源快照不是有效的 UTF-8 JSON") from error
    if len(encoded) > MAX_SOURCE_BYTES:
        raise MinerUResultError("MinerU 来源快照超过 32 MiB 大小限制")
    return encoded


def _sha256(value: Any, description: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise MinerUResultError(f"MinerU 来源快照的 {description} SHA-256 无效")
    return value


def _page_count(info: dict) -> int:
    pages = info.get("pages") if isinstance(info, dict) else None
    if not isinstance(pages, list) or not 1 <= len(pages) <= 400:
        raise MinerUResultError("MinerU 来源快照的原 PDF 页信息无效")
    return len(pages)


def normalize_source_snapshot(payload: dict, info: dict, source_sha256: str) -> list[dict]:
    """Validate a fixed snapshot and restore exactly the original block dictionaries.

    No filesystem or network access is required. Supplied hashes bind identities;
    offline snapshots cannot independently prove the claimed archive membership.
    """
    if not isinstance(payload, dict) or set(payload) != SOURCE_FIELDS:
        raise MinerUResultError("MinerU 来源快照字段缺失或包含未定义字段")
    if any(
        type(payload.get(key)) is not type(expected) or payload.get(key) != expected
        for key, expected in SCHEMA_CONVENTIONS.items()
    ):
        raise MinerUResultError("MinerU 来源快照的版本、页码或坐标约定不匹配")
    expected_source = _sha256(source_sha256, "原 PDF")
    if payload["source_sha256"] != expected_source:
        raise MinerUResultError("MinerU 来源快照与原 PDF SHA-256 不匹配")
    archive_sha = _sha256(payload["archive_sha256"], "压缩包")
    snapshot_id = _sha256(payload["snapshot_id"], "快照")
    page_count = _page_count(info)
    if type(payload["page_count"]) is not int or payload["page_count"] != page_count:
        raise MinerUResultError("MinerU 来源快照页数与原 PDF 不匹配")
    content = payload["content_list"]
    if not isinstance(content, dict) or set(content) != CONTENT_FIELDS:
        raise MinerUResultError("MinerU 来源快照的内容列表字段无效")
    content_sha = _sha256(content["sha256"], "内容列表")
    encoded = content["data"]
    if (
        content["encoding"] != "base64"
        or not isinstance(encoded, str)
        or len(encoded) > min(MAX_SOURCE_BYTES, 4 * ((MAX_MEMBER_BYTES + 2) // 3))
    ):
        raise MinerUResultError("MinerU 来源快照内容编码无效或超过大小限制")
    _encoded_snapshot(payload)
    identity = {key: value for key, value in payload.items() if key != "snapshot_id"}
    if hashlib.sha256(_encoded_snapshot(identity)).hexdigest() != snapshot_id:
        raise MinerUResultError("MinerU 来源快照内容与哈希不匹配")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise MinerUResultError("MinerU 来源快照的 Base64 内容无效") from error
    if base64.b64encode(raw).decode("ascii") != encoded:
        raise MinerUResultError("MinerU 来源快照必须使用规范 Base64 编码")
    if not 0 < len(raw) <= MAX_MEMBER_BYTES:
        raise MinerUResultError("MinerU 来源快照内容为空或超过单个成员大小限制")
    if hashlib.sha256(raw).hexdigest() != content_sha:
        raise MinerUResultError("MinerU 来源快照原始内容列表字节与哈希不匹配")
    return decode_content_list(
        raw,
        member=content["member"],
        archive_sha256=archive_sha,
        source_sha256=expected_source,
        page_count=page_count,
    )


def source_snapshot_from_result(result: MinerUResult, pdf_info: dict, source_sha256: str) -> dict:
    """Build from ``decode_result`` without reading and validating the ZIP twice."""
    source_sha = _sha256(source_sha256, "原 PDF")
    page_count = _page_count(pdf_info)
    metadata = result.metadata
    if (
        result.page_count != page_count
        or metadata.get("source_sha256") != source_sha
        or metadata.get("provider") != "mineru"
        or metadata.get("format") != "content-list-v1"
        or metadata.get("coordinates") != "page_only"
        or metadata.get("page_base") != 1
    ):
        raise MinerUResultError("MinerU 已解码结果与来源快照约定不匹配")
    if (
        not isinstance(result.content_list, bytes)
        or not 0 < len(result.content_list) <= MAX_MEMBER_BYTES
    ):
        raise MinerUResultError("MinerU 已解码内容列表为空或超过大小限制")
    payload = {
        **SCHEMA_CONVENTIONS,
        "archive_sha256": metadata.get("archive_sha256"),
        "source_sha256": source_sha,
        "page_count": page_count,
        "content_list": {
            "member": metadata.get("content_list_member"),
            "sha256": metadata.get("content_list_sha256"),
            "encoding": "base64",
            "data": base64.b64encode(result.content_list).decode("ascii"),
        },
    }
    payload["snapshot_id"] = hashlib.sha256(_encoded_snapshot(payload)).hexdigest()
    blocks = normalize_source_snapshot(payload, pdf_info, source_sha)
    if blocks != result.blocks:
        raise MinerUResultError("MinerU 已解码块与保存的原始内容列表不一致")
    return payload


def build_source_snapshot(archive: bytes, pdf_info: dict, source_sha256: str) -> dict:
    """Validate the complete ZIP, then capture its original V1 member for offline use."""
    result = decode_result(archive, pdf_info, source_sha256)
    return source_snapshot_from_result(result, pdf_info, source_sha256)
