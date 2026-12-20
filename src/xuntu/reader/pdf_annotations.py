"""PDF-native annotations: deliberately separate from adjudicated text spans."""

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from xuntu.knowledge.knowledge_types import Label
from xuntu.reader.annotations import LOCK, folder
from xuntu.reader.machine_text_verification import (
    publish_verification_records,
    validate_machine_annotations,
)
from xuntu.reader.pdf_anchor_policy import excerpt_identity
from xuntu.reader.pdf_positions import validated_position_pages
from xuntu.reader.reader_workspace import ReaderWorkspace, experiment_workspace

router = APIRouter(prefix="/api/annotations")
LIBRARY = Path(
    os.getenv("XUNTU_LIBRARY", str(Path(__file__).resolve().parents[3] / "library"))
).resolve()


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    annotation_id: str = Field(min_length=1, max_length=100)
    annotator_id: str = Field(default="local", min_length=1, max_length=100)
    target_id: str = Field(default="", max_length=100)
    derived_from: str | None = Field(default=None, max_length=100)
    decision: Literal["active", "excluded"] = "active"
    label: Label | None = None
    notes: str = Field(default="", max_length=20000)
    question: str = Field(default="", max_length=20000)
    resolution: str = Field(default="", max_length=20000)
    status: Literal["draft", "reviewed"] = "draft"
    reviewer: str = Field(default="", max_length=200)


class Annotator(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200, pattern=r"\S")
    kind: Literal["human", "model", "import"]
    model_version: str = Field(default="", max_length=200)


class Configuration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # List order is the entity system's display priority, highest first.
    annotators: list[Annotator] = Field(
        default_factory=lambda: [
            Annotator(id="local", name="本地标注", kind="human"),
            Annotator(id="legacy", name="历史预标注", kind="import"),
        ],
        min_length=1,
        max_length=100,
    )
    current_annotator: str = "local"
    system: Literal["entity"] = "entity"


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["pdf-1.1"] = "pdf-1.1"
    configuration: Configuration = Field(default_factory=Configuration)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    annotations: list[dict] = Field(max_length=10000)
    entities: list[Entity] = Field(max_length=10000)


class Save(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    document: Document
    # Highlights kept from 译 (留): their comment is a translation, not the reader's words. Kept
    # beside the document (in `reading_events`), never in it, so no export changes.
    gloss_ids: list[str] = Field(default_factory=list, max_length=10000)


def source(path):
    info = json.loads((path / "data/samples.json").read_text(encoding="utf-8"))["source"]
    pdf = restored_source(path, info)
    if pdf is None:
        pdf = Path(info["local_pdf_path"]).resolve()
        if not pdf.is_relative_to(LIBRARY) or not pdf.is_file():
            raise HTTPException(404, "原始 PDF 不在配置的文献库中")
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != info["pdf_sha256"]:
        raise HTTPException(409, "PDF 已改变，请先核对论文版本")
    return info, pdf


def restored_source(path: Path, info: dict) -> Path | None:
    """Resolve an explicitly restored PDF without rewriting historical metadata."""
    root = path.parent.resolve()
    mapping_file = root / ".xuntu-source-map.json"
    if not mapping_file.exists():
        return None
    try:
        if mapping_file.is_symlink():
            raise ValueError("source map is a symbolic link")
        mapping = json.loads(mapping_file.read_text(encoding="utf-8"))
        if mapping["schema"] != "xuntu-experiment-sources@1":
            raise ValueError("unsupported source map")
        entry = mapping["sources"].get(path.name)
        if entry is None:
            return None
        expected = f".xuntu-sources/{path.name}.pdf"
        if entry["path"] != expected or entry["sha256"] != info["pdf_sha256"]:
            raise ValueError("source map identity mismatch")
        target = root / expected
        if target.is_symlink() or target.parent.is_symlink() or not target.is_file():
            raise ValueError("restored source missing or linked outside the bundle")
        return target.resolve()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise HTTPException(409, "恢复的 PDF 映射无效或文件缺失，请核对恢复报告") from error


def read(path, info):
    file = path / "data/pdf_annotations.json"
    raw = file.read_bytes() if file.exists() else b""
    doc = (
        json.loads(raw)
        if raw
        else Document(source_sha256=info["pdf_sha256"], annotations=[], entities=[]).model_dump()
    )
    if doc["source_sha256"] != info["pdf_sha256"]:
        raise HTTPException(409, "标注与 PDF 版本不一致")
    revision = hashlib.sha256(info["pdf_sha256"].encode() + b"\0" + raw).hexdigest()
    if doc.get("schema_version") == "pdf-1.0":
        # Upgrade in memory; the original file is backed up on the first actual save.
        doc["schema_version"] = "pdf-1.1"
        doc["configuration"] = Configuration().model_dump()
        native = {a["id"]: a for a in doc["annotations"]}
        for e in doc["entities"]:
            a = native[e["annotation_id"]]
            e.update(
                annotator_id="legacy" if a.get("preannotation_source") else "local",
                target_id=e["annotation_id"],
                derived_from=None,
                decision="active",
            )
    return Document.model_validate(doc).model_dump(), revision, raw


def check(doc, info):
    if doc.source_sha256 != info["pdf_sha256"]:
        raise HTTPException(422, "不可改写来源")
    config = doc.configuration
    annotators = {a.id: a for a in config.annotators}
    if (
        len(annotators) != len(config.annotators)
        or config.current_annotator not in annotators
        or annotators[config.current_annotator].kind != "human"
    ):
        raise HTTPException(422, "标注员必须唯一，当前操作者必须是人工标注员")
    ids = set()
    text_ids = set()
    for a in doc.annotations:
        ident = a.get("id")
        p = a.get("position", {})
        if not isinstance(ident, str) or not 1 <= len(ident) <= 100 or ident in ids:
            raise HTTPException(422, "批注 ID 无效或重复")
        ids.add(ident)
        if (
            not isinstance(a.get("sortIndex"), str)
            or not isinstance(a.get("color"), str)
            or not re.fullmatch(r"#[0-9a-fA-F]{6}", a["color"])
        ):
            raise HTTPException(422, "批注排序或颜色无效")
        tags = a.get("tags", [])
        if not isinstance(tags, list) or any(
            not isinstance(t, dict) or not isinstance(t.get("name"), str) for t in tags
        ):
            raise HTTPException(422, "批注标签无效")
        if a.get("type") not in ("highlight", "underline", "note", "text", "image", "ink"):
            raise HTTPException(422, "不支持的批注类型")
        try:
            validated_position_pages(p, info["pdf_page_count"])
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if "additionalPages" in p and a["type"] not in ("highlight", "underline"):
            raise HTTPException(422, "连续多页选区只支持文字高亮或下划线")
        if not isinstance(a.get("text", ""), str) or not isinstance(a.get("comment", ""), str):
            raise HTTPException(422, "批注文字无效")
        rects = p.get("rects", [])
        if a["type"] in ("highlight", "underline"):
            if not rects or not a.get("text", "").strip():
                raise HTTPException(422, "实体高亮需要文字与矩形位置")
            text_ids.add(ident)
    entity_ids = [e.annotation_id for e in doc.entities]
    if len(entity_ids) != len(set(entity_ids)) or set(entity_ids) != text_ids:
        raise HTTPException(422, "文字高亮与实体记录必须一一对应")
    for e in doc.entities:
        e.target_id = e.target_id or e.annotation_id
    records = {e.annotation_id: e for e in doc.entities}
    versions = set()
    for e in doc.entities:
        if e.annotator_id not in annotators:
            raise HTTPException(422, "标注员不存在")
        e.target_id = e.target_id or e.annotation_id
        key = (e.target_id, e.annotator_id)
        if key in versions:
            raise HTTPException(422, "同一目标每位标注员只保留一个当前版本")
        versions.add(key)
        seen = {e.annotation_id}
        parent = e
        while parent.derived_from:
            if parent.derived_from in seen or parent.derived_from not in records:
                raise HTTPException(422, "来源引用缺失或循环")
            seen.add(parent.derived_from)
            parent = records[parent.derived_from]
            if parent.target_id != e.target_id:
                raise HTTPException(422, "派生版本必须关联同一目标")
        if e.status == "reviewed" and (
            not e.label
            or not e.reviewer.strip()
            or (e.question.strip() and not e.resolution.strip())
        ):
            raise HTTPException(422, "复核需要实体类型、复核人及疑问裁决")


def downgrade_changed_reviews(previous: dict, document: Document) -> None:
    """A review applies to the saved excerpt and classification, never a later edit.

    The revision backup retains the original reviewer. A caller must first save
    changed content, then review that saved version in a subsequent request.
    Decoration changes (color, tags, sorting) do not change the reviewed meaning.
    """
    old_annotations = {item["id"]: item for item in previous["annotations"]}
    old_entities = {item["annotation_id"]: item for item in previous["entities"]}
    annotations = {
        item.get("id"): item for item in document.annotations if isinstance(item.get("id"), str)
    }
    reviewed_fields = (
        "label",
        "decision",
        "annotator_id",
        "derived_from",
        "notes",
        "question",
        "resolution",
    )
    for entity in document.entities:
        old_annotation = old_annotations.get(entity.annotation_id)
        old_entity = old_entities.get(entity.annotation_id)
        annotation = annotations.get(entity.annotation_id)
        if entity.status != "reviewed" or not old_entity or not annotation:
            continue
        changed = (
            old_annotation is None
            or excerpt_identity(old_annotation) != excerpt_identity(annotation)
            or any(old_entity[field] != getattr(entity, field) for field in reviewed_fields)
            or (old_entity["target_id"] or entity.annotation_id)
            != (entity.target_id or entity.annotation_id)
        )
        if changed:
            entity.status = "draft"
            entity.reviewer = ""


@router.get("/{project}/pdf")
def pdf(project: str):
    _, file = source(folder(project))
    return FileResponse(file, media_type="application/pdf")


@router.get("/{project}/pdf-annotations")
def load(project: str):
    return load_workspace(experiment_workspace(folder(project), source))


def load_workspace(workspace: ReaderWorkspace) -> dict:
    """Read annotations using the caller's verified document and storage context."""
    with LOCK:
        info, _ = workspace.read_pdf_source()
        doc, revision, _ = read(workspace.directory, info)
    return {"document": doc, "revision": revision, "title": info["title"]}


@router.put("/{project}/pdf-annotations")
def save(project: str, payload: Save):
    return save_workspace(experiment_workspace(folder(project), source), payload)


def save_workspace(workspace: ReaderWorkspace, payload: Save) -> dict:
    """Keep concurrency checks, source validation and publication shared by both APIs."""
    path = workspace.directory
    with LOCK:
        info, _ = workspace.read_pdf_source()
        workspace.prepare_storage()
        previous, revision, raw = read(path, info)
        if revision != payload.revision:
            raise HTTPException(409, "其他窗口已保存。请导出当前编辑，再重新载入，避免覆盖。")
        check(payload.document, info)
        machine_receipts = validate_machine_annotations(
            workspace, previous, payload.document.annotations, info["pdf_sha256"]
        )
        downgrade_changed_reviews(previous, payload.document)
        try:
            content = (
                json.dumps(
                    payload.document.model_dump(), ensure_ascii=False, indent=2, allow_nan=False
                )
                + "\n"
            ).encode()
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "批注数据无效") from exc
        if len(content) > 5_000_000:
            raise HTTPException(422, "批注超过 5 MB，请减少图片或笔迹内容")
        publish_verification_records(path, machine_receipts)
        backups = path / "data/revisions"
        backups.mkdir(exist_ok=True)
        token = uuid.uuid4().hex
        if raw:
            (backups / f"pdf-{token}.json").write_bytes(raw)
        temp = path / f"data/.pdf-{token}.tmp"
        try:
            temp.write_bytes(content)
            temp.replace(path / "data/pdf_annotations.json")
        finally:
            temp.unlink(missing_ok=True)
        doc, revision, _ = read(path, info)
    return {"document": doc, "revision": revision}
