"""Read MinerU cloud result archives without extracting files or inventing locations.

The cloud API names ``full.md`` and ``*_content_list.json``. We accept the flat
content-list V1 contract documented in MinerU's ``mineru-3.4.5-released`` output
reference, not the unrelated model JSON, page-grouped V2, or 4.0 document model.
The caller must retain the original ZIP: each block points into that exact file.
"""

import hashlib
import io
import json
import math
import re
import stat
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from xuntu.core.limits import MAX_PDF_BYTES

MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_CONTENT_ITEMS = 100_000
READ_CHUNK_BYTES = 1024 * 1024

TEXT_TYPES = frozenset(
    {
        "text",
        "header",
        "footer",
        "page_number",
        "aside_text",
        "page_footnote",
        "ref_text",
        "phonetic",
    }
)
VISUAL_FIELDS = {
    "image": ("image_caption", "content", "image_footnote"),
    "chart": ("chart_caption", "content", "chart_footnote"),
    "table": ("table_caption", "table_body", "table_footnote"),
    "code": ("code_caption", "code_body", "code_footnote"),
}
LIST_FIELDS = frozenset(
    {
        "list_items",
        *(f"{kind}_{part}" for kind in VISUAL_FIELDS for part in ("caption", "footnote")),
    }
)


class MinerUResultError(ValueError):
    """The downloaded archive cannot be interpreted as a supported result."""


@dataclass(frozen=True)
class MinerUResult:
    blocks: list[dict[str, Any]]
    markdown: str | None
    metadata: dict[str, Any]
    content_list: bytes
    page_count: int


def _safe_member_path(name: str) -> str:
    """Reject aliases as well as traversal, so archive references stay unambiguous."""
    path = name[:-1] if name.endswith("/") else name
    if (
        not path
        or "\\" in path
        or ":" in path
        or any(ord(char) < 32 for char in path)
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise MinerUResultError("MinerU ZIP 包含不安全的成员路径")
    return path


def _is_origin_pdf(member: zipfile.ZipInfo) -> bool:
    return not member.is_dir() and member.filename.endswith("_origin.pdf")


def _member_size_limit(member: zipfile.ZipInfo) -> int:
    # The cloud includes a PDF copy, which can exceed the text/asset budget for
    # a valid imported paper. It remains streamed, never loaded into memory.
    return MAX_PDF_BYTES if _is_origin_pdf(member) else MAX_MEMBER_BYTES


def _archive_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    if len(members) > MAX_MEMBERS:
        raise MinerUResultError("MinerU ZIP 成员数量超过限制")
    seen: set[str] = set()
    total = 0
    for member in members:
        path = _safe_member_path(member.orig_filename)
        canonical = unicodedata.normalize("NFC", path).casefold()
        if canonical in seen:
            raise MinerUResultError("MinerU ZIP 包含重复或歧义成员路径")
        seen.add(canonical)
        file_type = stat.S_IFMT(member.external_attr >> 16)
        allowed_types = {0, stat.S_IFDIR} if member.is_dir() else {0, stat.S_IFREG}
        if file_type not in allowed_types or member.flag_bits & 1:
            raise MinerUResultError("MinerU ZIP 不支持链接、特殊文件或加密成员")
        if member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
            raise MinerUResultError("MinerU ZIP 成员压缩格式不受支持")
        if not 0 <= member.file_size <= _member_size_limit(member):
            raise MinerUResultError("MinerU ZIP 单个成员展开大小超过限制")
        if member.is_dir() and member.file_size:
            raise MinerUResultError("MinerU ZIP 目录成员包含文件内容")
        total += member.file_size
        if total > MAX_TOTAL_BYTES:
            raise MinerUResultError("MinerU ZIP 总展开大小超过限制")
    return members


def _select_result_files(members: list[zipfile.ZipInfo]) -> tuple[str, str | None]:
    files = [member.filename for member in members if not member.is_dir()]
    content_lists = [
        path
        for path in files
        if PurePosixPath(path).name == "content_list.json" or path.endswith("_content_list.json")
    ]
    if len(content_lists) != 1:
        raise MinerUResultError("MinerU ZIP 必须包含唯一的 content_list V1 JSON")
    content_member = content_lists[0]
    markdown_members = [path for path in files if PurePosixPath(path).name == "full.md"]
    if len(markdown_members) > 1:
        raise MinerUResultError("MinerU ZIP 包含多个 full.md，无法确定对应文档")
    markdown_member = markdown_members[0] if markdown_members else None
    if (
        markdown_member
        and PurePosixPath(markdown_member).parent != PurePosixPath(content_member).parent
    ):
        raise MinerUResultError("MinerU ZIP 的 Markdown 与内容列表不属于同一目录")
    return content_member, markdown_member


def _read_members(
    archive: zipfile.ZipFile, members: list[zipfile.ZipInfo], selected: set[str]
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    """Stream every member to verify CRC and bounds; keep only selected files."""
    result: dict[str, bytes] = {}
    derived_pdfs: list[dict[str, Any]] = []
    total = 0
    for member in members:
        if member.is_dir():
            continue
        chunks = []
        size = 0
        pdf_hash = hashlib.sha256() if _is_origin_pdf(member) else None
        with archive.open(member) as stream:
            while chunk := stream.read(READ_CHUNK_BYTES):
                if pdf_hash is not None:
                    if size == 0 and not chunk.startswith(b"%PDF-"):
                        raise MinerUResultError("MinerU ZIP 的 origin PDF 缺少 PDF 文件签名")
                    pdf_hash.update(chunk)
                size += len(chunk)
                total += len(chunk)
                if size > _member_size_limit(member) or total > MAX_TOTAL_BYTES:
                    raise MinerUResultError("MinerU ZIP 实际展开大小超过限制")
                if member.filename in selected:
                    chunks.append(chunk)
        if size != member.file_size:
            raise MinerUResultError("MinerU ZIP 成员大小与目录记录不匹配")
        if member.filename in selected:
            result[member.filename] = b"".join(chunks)
        if pdf_hash is not None:
            if size < 5:
                raise MinerUResultError("MinerU ZIP 的 origin PDF 缺少 PDF 文件签名")
            # Cloud output may reserialize the submitted PDF. Its hash does not
            # establish equivalence and must never replace the imported identity.
            derived_pdfs.append(
                {
                    "member": member.filename,
                    "sha256": pdf_hash.hexdigest(),
                    "role": "cloud_derived_pdf",
                    "source_equivalence": {"text": "not_verified", "pixels": "not_verified"},
                }
            )
    return result, derived_pdfs


def read_layout_member(archive: bytes) -> tuple[str, bytes] | None:
    """Read the optional unique layout, checking the entire ZIP without extraction.

    Reuse the result decoder's member, expansion and CRC policy even for assets
    that the reader does not display. A second layout cannot be chosen by order.
    """
    if not isinstance(archive, bytes) or not 0 < len(archive) <= MAX_ARCHIVE_BYTES:
        raise MinerUResultError("MinerU ZIP 为空或下载大小超过限制")
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as result_zip:
            members = _archive_members(result_zip)
            content_member, _ = _select_result_files(members)
            layouts = [
                member.filename
                for member in members
                if not member.is_dir() and PurePosixPath(member.filename).name == "layout.json"
            ]
            if len(layouts) > 1:
                raise MinerUResultError("MinerU ZIP 包含多个 layout.json，无法确定对应文档")
            if layouts and PurePosixPath(layouts[0]).parent != PurePosixPath(content_member).parent:
                raise MinerUResultError("MinerU ZIP 的布局与内容列表不属于同一目录")
            content, _ = _read_members(result_zip, members, set(layouts))
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, UnicodeError, zlib.error) as exc:
        raise MinerUResultError("MinerU ZIP 损坏或无法完整读取") from exc
    return (layouts[0], content[layouts[0]]) if layouts else None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise MinerUResultError("MinerU 内容列表 JSON 包含重复字段")
        result[key] = value
    return result


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise MinerUResultError("MinerU 内容列表 JSON 包含非有限数值")
    return number


def _decode_utf8(raw: bytes, context: str) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MinerUResultError(f"MinerU {context}不是 UTF-8 文本") from exc


def _content_items(raw: bytes) -> list[dict[str, Any]]:
    try:
        payload = json.loads(
            _decode_utf8(raw, "内容列表"),
            object_pairs_hook=_unique_object,
            parse_constant=_finite_float,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, MinerUResultError):
            raise
        raise MinerUResultError("MinerU 内容列表不是有效 JSON") from exc
    if (
        not isinstance(payload, list)
        or not payload
        or len(payload) > MAX_CONTENT_ITEMS
        or any(not isinstance(item, dict) for item in payload)
    ):
        raise MinerUResultError("MinerU 内容列表必须是非空的 V1 对象列表，且条目数量不能超限")
    return payload


def _text_value(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise MinerUResultError(f"MinerU 内容列表字段 {field} 必须是字符串")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise MinerUResultError(f"MinerU 内容列表字段 {field} 包含无效 Unicode") from exc
    return value


def _text_and_fields(item: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Keep text verbatim and record where each joined fragment came from."""
    kind = item.get("type")
    if not isinstance(kind, str):
        raise MinerUResultError("MinerU 内容列表缺少有效的 type 字段")
    if kind in TEXT_TYPES:
        fields = ("text",)
        required = "text"
    elif kind == "equation":
        fields = ("text",)
        required = "text" if "text" in item else "img_path"
    elif kind == "list":
        fields = ("list_items",)
        required = "list_items"
    elif kind in VISUAL_FIELDS:
        fields = VISUAL_FIELDS[kind]
        required = "code_body" if kind == "code" else None
        if not any(field in item for field in (*fields, "img_path")):
            raise MinerUResultError("MinerU 图表条目缺少 V1 内容字段")
    else:
        raise MinerUResultError("MinerU 内容列表包含不支持的 V1 内容类型")
    if required is not None and required not in item:
        raise MinerUResultError(f"MinerU 内容列表缺少字段 {required}")

    parts: list[str] = []
    origins: list[dict[str, Any]] = []
    length = 0
    for field in fields:
        if field not in item:
            continue
        value = item[field]
        if field in LIST_FIELDS:
            if not isinstance(value, list):
                raise MinerUResultError(f"MinerU 内容列表字段 {field} 必须是字符串数组")
            values = enumerate(value)
        else:
            values = [(None, value)]
        for field_index, part in values:
            text = _text_value(part, field)
            if parts:
                length += 2
            origins.append(
                {"field": field, "index": field_index, "start": length, "end": length + len(text)}
            )
            parts.append(text)
            length += len(text)
    return "\n\n".join(parts), origins


def _make_block(
    item: dict[str, Any], index: int, member: str, archive_hash: str, source_hash: str, pages: int
) -> dict[str, Any]:
    page = item.get("page_idx")
    if type(page) is not int or not 0 <= page < pages:
        raise MinerUResultError(f"MinerU 内容列表第 {index + 1} 项页码无效或超出原 PDF")
    text, fields = _text_and_fields(item)
    provenance = {
        "provider": "mineru",
        "archive_sha256": archive_hash,
        "member": member,
        "index": index,
        "source_sha256": source_hash,
        "text_fields": fields,
        "offset_unit": "unicode_codepoint",
    }
    if "bbox" in item:
        bbox = item["bbox"]
        if (
            not isinstance(bbox, list)
            or len(bbox) != 4
            or any(
                type(value) not in (int, float)
                or (isinstance(value, float) and not math.isfinite(value))
                for value in bbox
            )
        ):
            raise MinerUResultError("MinerU 内容列表 bbox 字段无效")
        provenance["raw_bbox"] = bbox
    if "img_path" in item:
        image_path = _text_value(item["img_path"], "img_path")
        if image_path:
            _safe_member_path(image_path)
        provenance["img_path"] = image_path
    member_hash = hashlib.sha256(member.encode("utf-8")).hexdigest()
    return {
        "id": f"mineru:{archive_hash}:{member_hash}:{index}",
        "page": page + 1,
        "kind": item["type"],
        "text": text,
        # Cloud ZIPs do not pin their output protocol/rotation mapping. Do not
        # guess whether a box describes 0..1000, page points, or a rotated page.
        "bbox": None,
        "location": "page",
        "image": None,
        "provenance": provenance,
    }


def decode_content_list(
    raw: bytes,
    *,
    member: str,
    archive_sha256: str,
    source_sha256: str,
    page_count: int,
) -> list[dict[str, Any]]:
    """Restore exact V1 blocks from an already captured archive member.

    This validates the member and its supplied identities, not the rest of its
    archive. Fresh ZIPs must pass ``decode_result`` before becoming snapshots.
    """
    if any(
        not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
        for value in (archive_sha256, source_sha256)
    ):
        raise MinerUResultError("MinerU 内容列表的来源或压缩包 SHA-256 无效")
    if type(page_count) is not int or not 1 <= page_count <= 400:
        raise MinerUResultError("MinerU 内容列表的原 PDF 页数无效")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MEMBER_BYTES:
        raise MinerUResultError("MinerU 内容列表为空或超过单个成员大小限制")
    if not isinstance(member, str) or member.endswith("/"):
        raise MinerUResultError("MinerU 内容列表成员路径无效")
    _safe_member_path(member)
    _text_value(member, "member")
    if PurePosixPath(member).name != "content_list.json" and not member.endswith(
        "_content_list.json"
    ):
        raise MinerUResultError("MinerU 来源快照必须引用 content_list V1 成员")
    return [
        _make_block(item, index, member, archive_sha256, source_sha256, page_count)
        for index, item in enumerate(_content_items(raw))
    ]


def decode_result(archive: bytes, pdf_info: dict, source_sha256: str) -> MinerUResult:
    """Validate a cloud ZIP and convert its V1 content list to document blocks.

    No files are written and no archive assets are exposed as local images. The
    original bytes, not a re-created ZIP, must be persisted alongside ``metadata``.
    Markdown is an optional reading aid; it never substitutes for located blocks.
    """
    if not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise ValueError("原 PDF SHA-256 无效")
    pages = pdf_info.get("pages")
    if not isinstance(pages, list) or not pages:
        raise ValueError("原 PDF 页信息无效")
    if not isinstance(archive, bytes) or not 0 < len(archive) <= MAX_ARCHIVE_BYTES:
        raise MinerUResultError("MinerU ZIP 为空或下载大小超过限制")
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as result_zip:
            members = _archive_members(result_zip)
            content_member, markdown_member = _select_result_files(members)
            selected = {content_member}
            if markdown_member:
                selected.add(markdown_member)
            content, derived_pdfs = _read_members(result_zip, members, selected)
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, UnicodeError, zlib.error) as exc:
        raise MinerUResultError("MinerU ZIP 损坏或无法完整读取") from exc

    archive_hash = hashlib.sha256(archive).hexdigest()
    blocks = decode_content_list(
        content[content_member],
        member=content_member,
        archive_sha256=archive_hash,
        source_sha256=source_sha256,
        page_count=len(pages),
    )
    markdown = _decode_utf8(content[markdown_member], "Markdown") if markdown_member else None
    return MinerUResult(
        blocks=blocks,
        markdown=markdown,
        metadata={
            "provider": "mineru",
            "format": "content-list-v1",
            "archive_sha256": archive_hash,
            "source_sha256": source_sha256,
            "content_list_member": content_member,
            "content_list_sha256": hashlib.sha256(content[content_member]).hexdigest(),
            "markdown_member": markdown_member,
            "page_base": 1,
            "coordinates": "page_only",
            "derived_pdfs": derived_pdfs,
            "members": [
                {"path": member.filename, "size": member.file_size}
                for member in members
                if not member.is_dir()
            ],
        },
        content_list=content[content_member],
        page_count=len(pages),
    )
