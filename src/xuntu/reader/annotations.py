"""Edit versioned scientific-IE annotation files through the local workbench."""

import copy
import hashlib
import importlib.util
import json
import os
import re
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

ROOT = Path(
    os.getenv(
        "XUNTU_EXPERIMENTS_ROOT",
        str(Path(__file__).resolve().parents[3] / "experiments/scientific_ie"),
    )
).resolve()
router = APIRouter(prefix="/api/annotations")
# one local API process; use database transactions before multi-worker deployment.
LOCK = threading.Lock()


def folder(project):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", project):
        raise HTTPException(404, "标注项目不存在")
    path = (ROOT / project).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not all(
        (path / p).is_file() for p in ("data/samples.json", "data/gold.json", "validate.py")
    ):
        raise HTTPException(404, "标注项目不存在")
    return path


def read(path):
    source = (path / "data/samples.json").read_bytes()
    raw = (path / "data/gold.json").read_bytes()
    return (
        json.loads(source),
        json.loads(raw),
        hashlib.sha256(source + b"\0" + raw).hexdigest(),
        raw,
    )


def validate(path, gold):
    spec = importlib.util.spec_from_file_location("annotation_validator", path / "validate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        module.validate(path, gold=gold, report=False)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise HTTPException(422, f"标注检查未通过：{exc}") from exc


@router.get("")
def projects():
    result = []
    for path in sorted(ROOT.glob("*")):
        if all(
            (path / p).is_file() for p in ("data/samples.json", "data/gold.json", "validate.py")
        ):
            samples = json.loads((path / "data/samples.json").read_text(encoding="utf-8"))
            result.append({"id": path.name, "title": samples["source"]["title"]})
    return result


@router.get("/{project}")
def load(project: str):
    path = folder(project)
    with LOCK:
        samples, gold, revision, _ = read(path)
    pages = sorted(
        {
            p
            for s in samples["samples"]
            for p in s["pdf_pages"]
            if (path / f"data/parsed/assets/page-{p:02}.png").is_file()
        }
    )
    return {"samples": samples, "gold": gold, "revision": revision, "available_pages": pages}


class Save(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    annotation: dict


@router.put("/{project}/samples/{sample_id}")
def save(project: str, sample_id: str, payload: Save):
    path = folder(project)
    with LOCK:
        _, gold, revision, raw = read(path)
        if revision != payload.revision:
            raise HTTPException(
                409, "文件已被其他窗口修改。请先导出当前编辑，再重新载入，避免覆盖。"
            )
        index = next(
            (i for i, a in enumerate(gold["annotations"]) if a["sample_id"] == sample_id), None
        )
        if index is None:
            raise HTTPException(404, "样例不存在")
        old = gold["annotations"][index]
        new = copy.deepcopy(payload.annotation)
        if set(new) != set(old) or any(
            new[k] != old[k] for k in ("sample_id", "text_sha256", "annotator")
        ):
            raise HTTPException(422, "样例来源与标注来源字段不可改写")
        gold["annotations"][index] = new
        gold["annotation_status"] = (
            "human_adjudicated"
            if all(a["status"] == "reviewed" for a in gold["annotations"])
            else "draft_not_human_adjudicated"
        )
        validate(path, gold)
        content = (json.dumps(gold, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        backups = path / "data/revisions"
        backups.mkdir(exist_ok=True)
        token = uuid.uuid4().hex
        backup = backups / f"{token}.json"
        backup.write_bytes(raw)
        temporary = path / f"data/.gold-{token}.tmp"
        try:
            temporary.write_bytes(content)
            temporary.replace(path / "data/gold.json")
        finally:
            temporary.unlink(missing_ok=True)
        _, saved, new_revision, _ = read(path)
    return {"gold": saved, "revision": new_revision}


@router.get("/{project}/pages/{page}")
def page_image(project: str, page: int):
    path = folder(project)
    samples, _, _, _ = read(path)
    if not 1 <= page <= samples["source"]["pdf_page_count"]:
        raise HTTPException(404, "页码不存在")
    image = path / f"data/parsed/assets/page-{page:02}.png"
    if not image.is_file():
        raise HTTPException(404, "请先生成本地原页图")
    return FileResponse(image, media_type="image/png")


@router.get("/{project}/graph")
def research_graph(project: str):
    path = folder(project) / "data/research_graph.json"
    if not path.is_file():
        raise HTTPException(404, "请先生成论文图谱")
    return FileResponse(path, media_type="application/json", headers={"Cache-Control": "no-store"})
