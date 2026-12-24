"""Read optional machine text from the active, retained MinerU result.

No cache, database, directory or parser job is created. Archive hashes establish
local integrity and membership, not transcription accuracy or PDF equivalence.
Every request reads page geometry from the imported PDF, never its cloud copy.
"""

import hashlib
import io
import json
import math
import os
import re
import stat
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from xuntu.core.paper_types import PaperRecord
from xuntu.library.paper_store import MAX_PDF_BYTES
from xuntu.parsing.mineru_layout import MAX_PAGES, MinerULayoutError, parse_layout
from xuntu.parsing.mineru_result import MAX_ARCHIVE_BYTES, MinerUResultError, read_layout_member
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, MAX_ARTIFACT_BYTES

PaperLookup = Callable[[str], PaperRecord]
IDENTITY_FIELDS = (
    "id",
    "sha256",
    "state",
    "parser_provider",
    "page_count",
    "pdf_info",
    "parse_artifact",
    "parse_provenance",
    "structure_snapshot",
)


class MachineTextUnavailable(ValueError):
    """The paper has no usable active MinerU layout to offer."""


class MachineTextConflict(ValueError):
    """Saved parse identity or retained source files failed verification."""


def _identity(paper: PaperRecord) -> dict:
    return deepcopy({key: paper.get(key) for key in IDENTITY_FIELDS})


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    if os.name == "nt":
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _file_state(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise MachineTextConflict("机器文字来源必须是论文目录内的普通文件，不能使用链接")
    return _fingerprint(info)


def _read_file(path: Path, maximum: int) -> tuple[bytes, tuple[int, ...]]:
    before = _file_state(path)
    if not 0 < before[2] <= maximum:
        raise MachineTextConflict("机器文字来源文件为空或超过读取大小限制")
    # Where available, O_NOFOLLOW also closes the lstat/open link replacement
    # window. The descriptor and path identity checks are required everywhere.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != before:
            raise MachineTextConflict("机器文字来源在读取时已改变，请重新加载")
        content = stream.read(maximum + 1)
        if (
            len(content) != before[2]
            or _fingerprint(os.fstat(stream.fileno())) != before
            or _file_state(path) != before
        ):
            raise MachineTextConflict("机器文字来源在读取时已改变，请重新加载")
    return content, before


def _pdf_geometry(content: bytes, paper: PaperRecord) -> dict:
    if not content.startswith(b"%PDF-"):
        raise MachineTextConflict("原文副本不是有效 PDF")
    pdf = PdfReader(io.BytesIO(content))
    if pdf.is_encrypted or not 1 <= len(pdf.pages) <= MAX_PAGES:
        raise MachineTextConflict("原 PDF 加密或页数不受支持")
    if type(paper.get("page_count")) is not int or paper["page_count"] != len(pdf.pages):
        raise MachineTextConflict("原 PDF 页数与保存的论文身份不一致")
    stored = paper.get("pdf_info")
    saved_pages = stored.get("pages") if isinstance(stored, dict) else None
    if not isinstance(saved_pages, list) or len(saved_pages) != len(pdf.pages):
        raise MachineTextConflict("保存的原 PDF 页面信息不完整")
    pages = []
    for page, saved in zip(pdf.pages, saved_pages, strict=True):
        if not isinstance(page.rotation, int) or isinstance(page.rotation, bool):
            raise MachineTextConflict("原 PDF 页面旋转信息无效")
        actual = {
            "width": float(page.mediabox.width),
            "height": float(page.mediabox.height),
            "rotation": int(page.rotation),
            "media_box": [float(value) for value in page.mediabox],
            "crop_box": [float(value) for value in page.cropbox],
            "user_unit": float(page.user_unit),
        }
        # Missing old crop/unit metadata is not guessed: the parser supplies the
        # PDF-defined defaults from the actual source. Stored geometry, if any,
        # must agree; unusual valid geometry becomes an unsupported layout page.
        if not isinstance(saved, dict) or any(
            key not in saved or saved[key] != actual[key] for key in ("width", "height", "rotation")
        ):
            raise MachineTextConflict("原 PDF 页面尺寸或旋转与保存的论文身份不一致")
        if any(key in saved and saved[key] != actual[key] for key in actual):
            raise MachineTextConflict("原 PDF 页面几何与保存的论文身份不一致")
        pages.append(actual)
    return {"pages": pages}


def load_machine_text(
    data_root: Path, paper: PaperRecord, *, get_paper: PaperLookup | None = None
) -> dict:
    """Verify and return the active layout, optionally rechecking its DB identity.

    Routes should supply their existing lookup so a concurrent reparse cannot
    return a stale active result. Other callers must hold their metadata snapshot
    stable themselves when omitting it. PDF and ZIP stability is always checked.
    """
    paper = deepcopy(paper)
    try:
        return _load(data_root, paper, get_paper)
    except (MachineTextUnavailable, MachineTextConflict):
        raise
    except (
        OSError,
        PdfReadError,
        MinerULayoutError,
        MinerUResultError,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
    ) as error:
        raise MachineTextConflict("机器文字来源无法验证：" + str(error)) from error


def _build_canonical_layout(
    structure: dict,
    geometry: dict,
    *,
    source_sha256: str,
    artifact_sha256: str,
    structure_name: str,
    structure_sha256: str,
) -> dict | None:
    if not isinstance(structure, dict) or structure.get("schema") != "metrail-source@1":
        raise MachineTextConflict("标准来源快照格式不受支持")
    raw_pages = structure.get("pages")
    if not isinstance(raw_pages, list):
        raise MachineTextConflict("标准来源快照缺少页面列表")
    by_index: dict[int, dict] = {}
    for entry in raw_pages:
        if isinstance(entry, dict) and isinstance(entry.get("index"), int):
            by_index[entry["index"]] = entry

    pages_out: list[dict] = []
    any_spans = False
    for page_index, geom in enumerate(geometry["pages"]):
        width = float(geom["width"])
        height = float(geom["height"])
        rotation = int(geom["rotation"])
        media_box = geom.get("media_box")
        crop_box = geom.get("crop_box")
        user_unit = float(geom.get("user_unit", 1.0))
        if (
            rotation != 0
            or user_unit != 1.0
            or media_box != [0.0, 0.0, width, height]
            or crop_box != media_box
        ):
            pages_out.append(
                {
                    "page_index": page_index,
                    "width": width,
                    "height": height,
                    "status": "unsupported",
                    "reason": "页面包含旋转或非标准裁剪框，已保留原生 PDF 文字层",
                    "spans": [],
                }
            )
            continue

        page_obj = by_index.get(page_index) or {}
        src_w = float(page_obj.get("width") or width)
        src_h = float(page_obj.get("height") or height)
        scale_x = width / src_w if src_w > 0 else 1.0
        scale_y = height / src_h if src_h > 0 else 1.0
        spans: list[dict] = []
        span_counter = 0

        for layer_idx, layer in enumerate(page_obj.get("text_layers") or []):
            if not isinstance(layer, dict):
                continue
            layer_text = layer.get("text")
            if not isinstance(layer_text, str):
                continue
            for unit_idx, unit in enumerate(layer.get("units") or []):
                if not isinstance(unit, dict):
                    continue
                start = unit.get("start")
                end = unit.get("end")
                if (
                    not isinstance(start, int)
                    or not isinstance(end, int)
                    or not (0 <= start < end <= len(layer_text))
                ):
                    continue
                text = layer_text[start:end].strip()
                if not text:
                    continue
                bbox = unit.get("bbox")
                if not isinstance(bbox, dict):
                    continue
                try:
                    x0 = round(float(bbox["x0"]) * scale_x, 2)
                    y0 = round(float(bbox["y0"]) * scale_y, 2)
                    x1 = round(float(bbox["x1"]) * scale_x, 2)
                    y1 = round(float(bbox["y1"]) * scale_y, 2)
                except (KeyError, TypeError, ValueError):
                    continue
                if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
                    continue
                x0 = max(0.0, min(x0, width))
                x1 = max(0.0, min(x1, width))
                y0 = max(0.0, min(y0, height))
                y1 = max(0.0, min(y1, height))
                if not (x0 < x1 and y0 < y1):
                    continue
                # Must match browser readMachineTextLayout exact IEEE-754 identity:
                # pdf_rect === [left, page.height - bottom, right, page.height - top].
                pdf_y0 = height - y1
                pdf_y1 = height - y0
                if not (0.0 <= pdf_y0 < pdf_y1 <= height):
                    continue
                block_idx = span_counter
                span_counter += 1
                pointer = f"/pdf_info/{page_index}/para_blocks/{block_idx}/lines/0/spans/0"
                span_hash = hashlib.sha256(
                    f"{source_sha256}:{structure_sha256}:{page_index}:{layer_idx}:{unit_idx}:{pointer}".encode()
                ).hexdigest()
                spans.append(
                    {
                        "id": f"mineru-layout:{span_hash}",
                        "kind": "machine_text",
                        "text": text,
                        "bbox": [x0, y0, x1, y1],
                        "pdf_rect": [x0, pdf_y0, x1, pdf_y1],
                        "location_precision": "layout_span",
                        "provenance": {
                            "source_sha256": source_sha256,
                            "archive_sha256": artifact_sha256,
                            "layout_member": structure_name,
                            "layout_sha256": structure_sha256,
                            "json_pointer": pointer,
                            "span_type": "text",
                            "raw_score": None,
                        },
                    }
                )

        if spans:
            any_spans = True
            pages_out.append(
                {
                    "page_index": page_index,
                    "width": width,
                    "height": height,
                    "status": "supported",
                    "reason": None,
                    "spans": spans,
                }
            )
        else:
            pages_out.append(
                {
                    "page_index": page_index,
                    "width": width,
                    "height": height,
                    "status": "unsupported",
                    "reason": "该页解析结果未提供文字框坐标，已自动回退原生 PDF 文字层",
                    "spans": [],
                }
            )

    if not any_spans:
        return None
    return {
        "schema": "mineru-layout@1",
        "origin": "machine",
        "source_sha256": source_sha256,
        "archive_sha256": artifact_sha256,
        "layout_member": structure_name,
        "layout_sha256": structure_sha256,
        "location_precision": "layout_span",
        "coordinates": {
            "bbox": "layout_points_top_left",
            "pdf_rect": "pdf_user_space_bottom_left",
        },
        "pages": pages_out,
    }


def _load_canonical(
    data_root: Path, paper: PaperRecord, identity: dict, get_paper: PaperLookup | None
) -> dict:
    ident = paper["id"]
    provider = paper.get("parser_provider")
    provenance = paper.get("parse_provenance")
    snapshot = paper.get("structure_snapshot")
    if not isinstance(provenance, dict):
        raise MachineTextConflict("解析来源身份缺失")
    source_hash = paper.get("sha256")
    artifact_hash = provenance.get("artifact_sha256")
    structure_hash = provenance.get("structure_sha256")
    if not all(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
        for value in (source_hash, artifact_hash, structure_hash, snapshot)
    ):
        raise MachineTextConflict("解析来源 SHA-256 无效")
    artifact_name = f"metrail-{artifact_hash}.jsonl"
    structure_name = f"structure-{snapshot}.json"
    if (
        paper.get("parse_artifact") != artifact_name
        or provenance.get("source_sha256") != source_hash
        or provenance.get("provider") != provider
        or provenance.get("structure_file") != structure_name
    ):
        raise MachineTextConflict("解析归档与当前论文解析身份不一致")
    root = data_root.resolve()
    directory = root / ident
    if directory.is_symlink() or directory.resolve() != directory or not directory.is_dir():
        raise MachineTextConflict("论文原文目录不可访问或使用了链接")
    directory_state = directory.stat()
    pdf_path, structure_path = directory / "source.pdf", directory / structure_name
    pdf_bytes, pdf_state = _read_file(pdf_path, MAX_PDF_BYTES)
    if hashlib.sha256(pdf_bytes).hexdigest() != source_hash:
        raise MachineTextConflict("PDF 已改变，与导入时的 SHA-256 不一致")
    geometry = _pdf_geometry(pdf_bytes, paper)
    structure_bytes, structure_state = _read_file(structure_path, MAX_ARTIFACT_BYTES)
    if hashlib.sha256(structure_bytes).hexdigest() != structure_hash:
        raise MachineTextConflict("解析来源快照与保存的 SHA-256 不一致")
    structure = json.loads(structure_bytes.decode("utf-8"))
    if structure.get("snapshot_id") != snapshot:
        raise MachineTextConflict("解析来源快照身份不一致")
    result = _build_canonical_layout(
        structure,
        geometry,
        source_sha256=source_hash,
        artifact_sha256=artifact_hash,
        structure_name=structure_name,
        structure_sha256=structure_hash,
    )
    current_directory = directory.lstat()
    if (
        not stat.S_ISDIR(current_directory.st_mode)
        or (current_directory.st_dev, current_directory.st_ino)
        != (directory_state.st_dev, directory_state.st_ino)
        or _file_state(pdf_path) != pdf_state
        or _file_state(structure_path) != structure_state
        or (get_paper is not None and _identity(get_paper(ident)) != identity)
    ):
        raise MachineTextConflict("机器文字来源或当前解析身份在读取时已改变，请重新加载")
    if result is None:
        raise MachineTextUnavailable("当前解析结果未包含可用的文字框坐标，暂不能提供机器文字层")
    return result


def _load(data_root: Path, paper: PaperRecord, get_paper: PaperLookup | None) -> dict:
    ident = paper.get("id")
    if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
        raise MachineTextConflict("论文标识无效")
    identity = _identity(paper)
    if get_paper is not None and _identity(get_paper(ident)) != identity:
        raise MachineTextConflict("当前解析身份已改变，请重新加载")
    provider = paper.get("parser_provider")
    if paper.get("state") != "ready":
        raise MachineTextUnavailable("该论文尚无已完成的机器文字解析结果")
    if provider in CANONICAL_PROVIDERS:
        if not paper.get("structure_snapshot"):
            raise MachineTextUnavailable("该论文尚无已完成的机器文字解析结果")
        return _load_canonical(data_root, paper, identity, get_paper)
    if provider != "mineru":
        raise MachineTextUnavailable("该论文尚无已完成的机器文字解析结果")
    provenance = paper.get("parse_provenance")
    if not isinstance(provenance, dict):
        raise MachineTextConflict("MinerU 解析来源身份缺失")
    source_hash, archive_hash = paper.get("sha256"), provenance.get("archive_sha256")
    if not all(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
        for value in (source_hash, archive_hash)
    ):
        raise MachineTextConflict("MinerU 解析来源 SHA-256 无效")
    archive_name = f"mineru-{archive_hash}.zip"
    if (
        paper.get("parse_artifact") != archive_name
        or provenance.get("source_sha256") != source_hash
        or provenance.get("provider") != "mineru"
        or provenance.get("archive_file", archive_name) != archive_name
    ):
        raise MachineTextConflict("MinerU 归档与当前论文解析身份不一致")
    root = data_root.resolve()
    directory = root / ident
    if directory.is_symlink() or directory.resolve() != directory or not directory.is_dir():
        raise MachineTextConflict("论文原文目录不可访问或使用了链接")
    directory_state = directory.stat()
    pdf_path, archive_path = directory / "source.pdf", directory / archive_name
    pdf_bytes, pdf_state = _read_file(pdf_path, MAX_PDF_BYTES)
    if hashlib.sha256(pdf_bytes).hexdigest() != source_hash:
        raise MachineTextConflict("PDF 已改变，与导入时的 SHA-256 不一致")
    geometry = _pdf_geometry(pdf_bytes, paper)
    archive, archive_state = _read_file(archive_path, MAX_ARCHIVE_BYTES)
    if hashlib.sha256(archive).hexdigest() != archive_hash:
        raise MachineTextConflict("MinerU 保留归档与保存的 SHA-256 不一致")
    layout = read_layout_member(archive)
    result = (
        None
        if layout is None
        else parse_layout(
            layout[1],
            geometry,
            member=layout[0],
            archive_sha256=archive_hash,
            source_sha256=source_hash,
        )
    )
    current_directory = directory.lstat()
    if (
        not stat.S_ISDIR(current_directory.st_mode)
        or (current_directory.st_dev, current_directory.st_ino)
        != (directory_state.st_dev, directory_state.st_ino)
        or _file_state(pdf_path) != pdf_state
        or _file_state(archive_path) != archive_state
        or (get_paper is not None and _identity(get_paper(ident)) != identity)
    ):
        raise MachineTextConflict("机器文字来源或当前解析身份在读取时已改变，请重新加载")
    if result is None:
        raise MachineTextUnavailable("保留的 MinerU 结果没有 layout.json，暂不能提供机器文字层")
    return result
