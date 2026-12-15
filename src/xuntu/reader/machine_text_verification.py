"""Server-owned receipts for previously verified machine excerpt identities.

These receipts establish that a saved excerpt passed local source validation,
not that recognition or its scientific interpretation is correct. The request
cannot submit receipts. Reuse additionally requires the same currently saved
annotation identity, so an orphan receipt or a deleted ID grants no authority.
"""

import hashlib
import json
import re
import uuid
from copy import deepcopy
from pathlib import Path

from fastapi import HTTPException

from xuntu.reader.machine_text_selection import SOURCE_KEYS, validate_machine_selection
from xuntu.reader.pdf_anchor_policy import excerpt_identity
from xuntu.reader.reader_workspace import ReaderWorkspace

SCHEMA = "xuntu-machine-text-verification@1"
MAX_VERIFICATION_BYTES = 5_000_000
RECORD_FIELDS = frozenset(
    {"schema_version", "document_id", "source_sha256", "annotation_id", "excerpt_sha256", "excerpt"}
)


def _canonical(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_verification_record(value: object) -> dict:
    """Check receipt schema and internal binding; not external file provenance.

    Backup import must also validate ``excerpt`` against the retained archive's
    trusted layout. A self-consistent hash is not proof that the server issued it.
    """
    if not isinstance(value, dict) or set(value) != RECORD_FIELDS:
        raise ValueError("机器出处核验凭据字段无效")
    excerpt = value["excerpt"]
    if (
        value["schema_version"] != SCHEMA
        or not isinstance(value["document_id"], str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", value["document_id"])
        or not isinstance(value["annotation_id"], str)
        or not 1 <= len(value["annotation_id"]) <= 100
        or not _sha(value["source_sha256"])
        or not _sha(value["excerpt_sha256"])
        or not isinstance(excerpt, dict)
        or set(excerpt) != {"type", "text", "position", "xuntu_text_source"}
        or excerpt["type"] not in ("highlight", "underline")
        or not isinstance(excerpt["text"], str)
        or not excerpt["text"].strip()
        or not isinstance(excerpt["position"], dict)
    ):
        raise ValueError("机器出处核验凭据身份无效")
    source = excerpt["xuntu_text_source"]
    if (
        not isinstance(source, dict)
        or set(source) != SOURCE_KEYS
        or source["source_sha256"] != value["source_sha256"]
        or source["kind"] != "mineru_layout"
        or source["precision"] != "layout_span"
        or source["offset_unit"] != "unicode_codepoint"
        or not _sha(source["archive_sha256"])
        or not _sha(source["layout_sha256"])
        or hashlib.sha256(_canonical(excerpt)).hexdigest() != value["excerpt_sha256"]
        or len(_canonical(value)) + 1 > MAX_VERIFICATION_BYTES
    ):
        raise ValueError("机器出处核验凭据与摘录身份不一致")
    return deepcopy(value)


def verification_record(document_id: str, source_sha256: str, annotation: dict) -> dict:
    excerpt = excerpt_identity(annotation)
    return validate_verification_record(
        {
            "schema_version": SCHEMA,
            "document_id": document_id,
            "source_sha256": source_sha256,
            "annotation_id": annotation["id"],
            "excerpt_sha256": hashlib.sha256(_canonical(excerpt)).hexdigest(),
            "excerpt": excerpt,
        }
    )


def verification_filename(record: dict) -> str:
    return hashlib.sha256(_canonical(validate_verification_record(record))).hexdigest() + ".json"


def _receipt_path(directory: Path, record: dict) -> Path:
    storage = directory / "data/machine-text-verifications"
    if storage.is_symlink() or not storage.resolve().is_relative_to(directory.resolve()):
        raise HTTPException(409, "机器出处核验凭据目录不能使用外部路径或链接")
    return storage / verification_filename(record)


def _has_receipt(directory: Path, record: dict) -> bool:
    path = _receipt_path(directory, record)
    if path.is_symlink():
        raise HTTPException(409, "机器出处核验凭据不能使用链接")
    if not path.exists():
        return False
    try:
        with path.open("rb") as stream:
            content = stream.read(MAX_VERIFICATION_BYTES + 1)
        if content != _canonical(record) + b"\n":
            raise ValueError("receipt differs from the verified identity")
    except (OSError, ValueError) as error:
        raise HTTPException(409, "机器出处核验凭据损坏，请先核对保存历史") from error
    return True


def validate_machine_annotations(
    workspace: ReaderWorkspace, previous: dict, annotations: list[dict], source_sha256: str
) -> list[dict]:
    """Return newly verified receipts, without writing any files yet."""
    old = {annotation["id"]: annotation for annotation in previous["annotations"]}
    pending, layout = [], None
    for annotation in annotations:
        before = old.get(annotation["id"])
        if "xuntu_text_source" not in annotation:
            if before is not None and "xuntu_text_source" in before:
                raise HTTPException(422, "不可移除已保存机器摘录的来源身份；可删除该标注")
            continue
        if workspace.read_machine_text is None:
            raise HTTPException(422, "此阅读入口不支持经过来源核验的机器文字标注")
        try:
            record = verification_record(workspace.document_id, source_sha256, annotation)
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(422, "机器文字出处无效：" + str(error)) from error
        if (
            before is not None
            and _canonical(excerpt_identity(before)) == _canonical(excerpt_identity(annotation))
            and _has_receipt(workspace.directory, record)
        ):
            continue
        if layout is None:
            layout = workspace.read_machine_text()
        try:
            validate_machine_selection(annotation, layout)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        pending.append(record)
    return pending


def publish_verification_records(directory: Path, records: list[dict]) -> None:
    """Publish before annotations; unused receipts are harmless and auditable."""
    for record in records:
        if _has_receipt(directory, record):
            continue
        path = _receipt_path(directory, record)
        path.parent.mkdir(exist_ok=True)
        temporary = path.parent / f".{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as stream:
                stream.write(_canonical(record) + b"\n")
            # Publication is serialized by the annotation save lock. A present
            # immutable receipt must match instead of being silently replaced.
            if not _has_receipt(directory, record):
                temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
