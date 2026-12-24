"""Adapt a document's storage and evidence to the shared reading commands.

This module owns no application configuration or database lookup. The normal
paper adapter receives both from its caller; the experiment adapter keeps the
existing file layout readable without pretending a paper is an experiment.
"""

import hashlib
import json
import os
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from xuntu.core.paper_types import PaperRecord
from xuntu.reader.reader_machine_text import (
    MachineTextConflict,
    MachineTextUnavailable,
    load_machine_text,
)

PdfSourceReader = Callable[[], tuple[dict[str, Any], Path]]
PaperLookup = Callable[[str], PaperRecord]
EvidenceLookup = Callable[[str], list[dict[str, Any]]]


def pdf_file_identity(details: os.stat_result) -> tuple[int, ...]:
    # stat_result tuple equality truncates timestamps to seconds; use nanoseconds.
    return (
        details.st_dev,
        details.st_ino,
        details.st_size,
        details.st_mtime_ns,
        details.st_ctime_ns,
    )


def _pdf_path_identity(path: Path) -> tuple[int, ...]:
    if os.name != "nt":
        return pdf_file_identity(path.stat())
    # On Windows, Path.stat() puts CreationTime in st_ctime_ns whereas os.fstat()
    # puts NTFS ChangeTime; query handle metadata so descriptor and path checks
    # agree and still detect in-place writes followed by utime().
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        return pdf_file_identity(os.fstat(descriptor))
    finally:
        os.close(descriptor)


@dataclass(frozen=True)
class TextSources:
    source_sha256: str
    records: list[dict[str, Any]]


@dataclass(frozen=True)
class ReaderWorkspace:
    document_id: str
    directory: Path
    read_pdf_source: PdfSourceReader
    read_text_sources: Callable[[], TextSources | None]
    incremental_sources: bool = False
    read_machine_text: Callable[[], dict] | None = None

    def prepare_storage(self) -> None:
        storage = self.directory / "data"
        if not storage.resolve().is_relative_to(self.directory.resolve()):
            raise HTTPException(409, "阅读数据目录不能指向文献目录之外")
        storage.mkdir(exist_ok=True)


def experiment_workspace(
    directory: Path, source_reader: Callable[[Path], tuple[dict[str, Any], Path]]
) -> ReaderWorkspace:
    """Keep legacy project source IDs and the original snapshot loading policy."""

    def read_text_sources() -> TextSources | None:
        parsed_file = directory / "data/parsed/parse.json"
        if not parsed_file.is_file():
            return None
        parsed = json.loads(parsed_file.read_text(encoding="utf-8"))
        return TextSources(
            source_sha256=parsed["source_sha256"],
            records=[
                {
                    "id": block["block_id"],
                    "text": block["markdown"],
                    "page": block["pdf_page"],
                    "kind": block["kind"],
                    "bbox": None,
                }
                for block in parsed["blocks"]
            ],
        )

    return ReaderWorkspace(
        document_id=directory.name,
        directory=directory,
        read_pdf_source=lambda: source_reader(directory),
        read_text_sources=read_text_sources,
    )


def version_text_sources(records: list[dict[str, Any]], source_sha256: str) -> list[dict[str, Any]]:
    """Give parser units immutable IDs, retaining their provider ID as metadata.

    A parser may reuse a block ID on reparse. Notes instead cite the returned
    reader ID, which includes the original unit and its ancestor versions.
    """
    by_id = {record["id"]: record for record in records}
    if len(by_id) != len(records):
        raise HTTPException(409, "解析来源包含重复 ID，无法建立固定出处")
    identities = {}
    for record in records:
        ancestors = []
        seen = {record["id"]}
        parent_id = record.get("parent_id")
        while parent_id in by_id:
            if parent_id in seen:
                raise HTTPException(409, "解析来源的父级引用存在循环")
            seen.add(parent_id)
            parent = by_id[parent_id]
            ancestors.append(parent)
            parent_id = parent.get("parent_id")
        encoded = json.dumps(
            {"source_sha256": source_sha256, "record": record, "ancestors": ancestors},
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        identities[record["id"]] = "reader-source:" + hashlib.sha256(encoded).hexdigest()
    versioned = []
    for record in records:
        saved = deepcopy(record)
        saved.update(id=identities[record["id"]], source_id=record["id"])
        if record.get("parent_id"):
            saved["source_parent_id"] = record["parent_id"]
            saved["parent_id"] = identities.get(record["parent_id"])
        versioned.append(saved)
    return versioned


def paper_workspace(
    ident: str,
    *,
    data_root: Path,
    get_paper: PaperLookup,
    evidence_sources: EvidenceLookup,
) -> ReaderWorkspace:
    """Resolve and verify one normal paper for the lifetime of a request."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", ident):
        raise HTTPException(404, "论文不存在")
    paper = get_paper(ident)
    if paper.get("id") != ident:
        raise HTTPException(409, "论文记录与请求 ID 不一致")
    root = data_root.resolve()
    directory = (root / ident).resolve()
    if directory.parent != root or directory.name != ident:
        raise HTTPException(404, "论文目录不可访问")
    pdf = (directory / "source.pdf").resolve()
    if not pdf.is_relative_to(directory) or not pdf.is_file():
        raise HTTPException(404, "工作台原文副本不可访问")
    with pdf.open("rb") as stream:
        verified_stat = pdf_file_identity(os.fstat(stream.fileno()))
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if _pdf_path_identity(pdf) != verified_stat:
            raise HTTPException(409, "PDF 在校验过程中改变，请重新载入")
    if digest != paper.get("sha256"):
        raise HTTPException(409, "PDF 已改变，请先核对论文版本")
    pages = paper.get("pdf_info", {}).get("pages", [])
    if not pages:
        raise HTTPException(409, "论文缺少导入时记录的 PDF 页信息")
    info = {
        "pdf_sha256": digest,
        "pdf_page_count": len(pages),
        "title": paper["title"],
    }

    def read_text_sources() -> TextSources:
        records = evidence_sources(ident) if paper.get("state") == "ready" else []
        return TextSources(digest, version_text_sources(records, digest))

    def read_pdf_source() -> tuple[dict, Path]:
        current = get_paper(ident)
        if current.get("id") != ident or current.get("sha256") != digest:
            raise HTTPException(409, "论文原文身份已改变，请重新载入")
        try:
            # Reuse only this request's verified bytes. Every new workspace hashes
            # again; inode/size/mtime/ctime changes require re-verification here.
            actual = digest
            details = _pdf_path_identity(pdf)
            if details != verified_stat:
                with pdf.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                    if (
                        pdf_file_identity(os.fstat(stream.fileno())) != details
                        or _pdf_path_identity(pdf) != details
                    ):
                        raise HTTPException(409, "PDF 在校验过程中改变，请重新载入")
        except OSError as error:
            raise HTTPException(409, "工作台原文副本不可访问") from error
        if actual != digest:
            raise HTTPException(409, "PDF 已改变，请先核对论文版本")
        return info, pdf

    def read_machine_text() -> dict:
        current = get_paper(ident)
        if current.get("id") != ident or current.get("sha256") != digest:
            raise HTTPException(409, "机器文字与当前论文原文身份不一致")
        try:
            return load_machine_text(root, current, get_paper=get_paper)
        except (MachineTextUnavailable, MachineTextConflict) as error:
            raise HTTPException(409, str(error)) from error

    return ReaderWorkspace(
        document_id=ident,
        directory=directory,
        read_pdf_source=read_pdf_source,
        read_text_sources=read_text_sources,
        incremental_sources=True,
        read_machine_text=read_machine_text,
    )
