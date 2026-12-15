"""Import immutable PDF copies and explicitly queue their parser jobs.

An import is usable before any parser is contacted. Content-addressed imports
and queue requests share a SQLite write transaction so duplicates cannot reset
an existing paper or cause another upload.
"""

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import AsyncIterable, Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import BinaryIO

from pypdf.errors import PdfReadError

from xuntu.core.limits import COPY_CHUNK_BYTES, MAX_PDF_BYTES
from xuntu.parsing.document import inspect_pdf


class PaperImportError(ValueError):
    """The supplied document cannot be imported."""


class PDFTooLarge(PaperImportError):
    def __init__(self) -> None:
        super().__init__("PDF 超过 80 MB 限制")


class PaperNotFound(KeyError):
    """No imported paper exists with this ID."""


class ParseRequestConflict(ValueError):
    """The current paper requires a different action before parsing."""


class SourceIntegrityError(ValueError):
    """The local PDF no longer matches the immutable imported source."""


def source_pdf_path(data: Path, ident: str) -> Path:
    root = data.resolve()
    directory = (root / ident).resolve()
    if directory.parent != root or directory.name != ident:
        raise SourceIntegrityError("论文原文目录不可访问")
    source = directory / "source.pdf"
    if not source.resolve().is_relative_to(directory):
        raise SourceIntegrityError("原文副本不能指向论文目录之外")
    return source


@contextmanager
def open_verified_pdf(data: Path, paper: dict) -> Iterator[BinaryIO]:
    """Verify and rewind the same open file that the caller will consume."""
    path = source_pdf_path(data, paper["id"])
    try:
        source = path.open("rb")
    except OSError as exc:
        raise SourceIntegrityError("原文副本不可访问，请先核对本地文件") from exc
    with source:
        if hashlib.file_digest(source, "sha256").hexdigest() != paper["sha256"]:
            raise SourceIntegrityError("PDF 已改变，与导入时的 SHA-256 不一致；未覆盖原文或笔记")
        source.seek(0)
        yield source


def upload_filename(value: str) -> str:
    """Keep only a display filename; client paths never select storage paths."""
    filename = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename or any(ord(character) < 32 for character in filename):
        raise PaperImportError("请提供有效的 PDF 文件名")
    return filename


def copy_pdf_snapshot(source: Path, snapshot: Path) -> None:
    """Bound copying even when a library file grows after its initial stat."""
    if source.stat().st_size > MAX_PDF_BYTES:
        raise PDFTooLarge()
    total = 0
    with source.open("rb") as incoming, snapshot.open("xb") as outgoing:
        while chunk := incoming.read(COPY_CHUNK_BYTES):
            total += len(chunk)
            if total > MAX_PDF_BYTES:
                raise PDFTooLarge()
            outgoing.write(chunk)


async def write_pdf_upload(snapshot: Path, chunks: AsyncIterable[bytes]) -> None:
    """Write a streaming request without buffering the complete PDF in memory."""
    total = 0
    with snapshot.open("xb") as outgoing:
        async for chunk in chunks:
            total += len(chunk)
            if total > MAX_PDF_BYTES:
                raise PDFTooLarge()
            outgoing.write(chunk)


class PaperStore:
    def __init__(self, data: Path, connect: Callable[[], sqlite3.Connection]) -> None:
        self.data = data
        self.connect = connect

    @contextmanager
    def temporary_snapshot(self) -> Iterator[Path]:
        snapshot = self.data / f"{uuid.uuid4().hex}.upload"
        try:
            yield snapshot
        finally:
            snapshot.unlink(missing_ok=True)

    def import_snapshot(self, snapshot: Path, metadata: dict, parse: bool = False) -> dict:
        """Validate, deduplicate and publish a complete local source copy."""
        size = snapshot.stat().st_size
        if size > MAX_PDF_BYTES:
            raise PDFTooLarge()
        try:
            info = inspect_pdf(snapshot)
        except (ValueError, PdfReadError) as exc:
            raise PaperImportError(str(exc)) from exc
        with snapshot.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        ident = digest[:24]
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if row is not None:
                paper = json.loads(row["payload"])
                if paper.get("sha256") != digest:
                    raise PaperImportError("文档标识冲突，未覆盖已有论文")
            else:
                now = time.time()
                paper = {
                    **metadata,
                    "id": ident,
                    "sha256": digest,
                    "bytes": size,
                    "state": "imported",
                    "remote_id": None,
                    "created_at": now,
                    "updated_at": now,
                    "page_count": len(info["pages"]),
                    "pdf_info": info,
                    "error": None,
                }

            source = source_pdf_path(self.data, ident)
            restored = False
            # Existing records and orphaned copies are never silently repaired.
            # Detached metadata-only migrations allow explicit verified restoration.
            if (
                row is not None
                and paper.get("pdf_detached") is True
                and not source.exists()
                and not source.is_symlink()
            ):
                source.parent.mkdir(parents=True, exist_ok=True)
                snapshot.replace(source)
                paper.pop("pdf_detached", None)
                paper["updated_at"] = time.time()
                restored = True
            elif row is not None or source.exists() or source.is_symlink():
                with open_verified_pdf(self.data, paper):
                    pass
            else:
                source.parent.mkdir(exist_ok=True)
                snapshot.replace(source)
            should_queue = parse and paper["state"] == "imported"
            if should_queue:
                paper.update(state="queued", error=None, updated_at=time.time())
            if row is None or should_queue or restored:
                self._save(db, paper)
        return paper

    def restore_detached_pdf(
        self,
        snapshot: Path,
        *,
        expected_paper_id: str | None = None,
        filename: str | None = None,
    ) -> dict:
        """Attach a local PDF file to an existing metadata record.

        Migrated records with a recorded SHA-256 enforce strict content-hash equality;
        metadata-only DOI records (`pdf_detached=True` and empty `sha256`) bind the
        uploaded PDF and adopt its verified SHA-256 while rejecting duplicate PDFs.
        """
        size = snapshot.stat().st_size
        if size > MAX_PDF_BYTES:
            raise PDFTooLarge()
        try:
            info = inspect_pdf(snapshot)
        except (ValueError, PdfReadError) as exc:
            raise PaperImportError(str(exc)) from exc
        with snapshot.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        ident = digest[:24]
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if expected_paper_id is not None:
                target_row = db.execute(
                    "SELECT payload FROM papers WHERE id=?", (expected_paper_id,)
                ).fetchone()
                if target_row is not None:
                    target_paper = json.loads(target_row["payload"])
                    if (
                        target_paper.get("media_kind") != "web"
                        and target_paper.get("pdf_detached") is True
                        and not str(target_paper.get("sha256") or "").strip()
                    ):
                        # Unbound DOI metadata stub awaiting its first local PDF.
                        dup_row = db.execute(
                            "SELECT id FROM papers WHERE id = ? OR json_extract(payload, '$.sha256') = ?",
                            (ident, digest),
                        ).fetchone()
                        if dup_row is not None:
                            raise PaperImportError("该 PDF 已存在于文献库中，请勿重复绑定")
                        source = source_pdf_path(self.data, expected_paper_id)
                        if source.exists() or source.is_symlink():
                            raise SourceIntegrityError("目标文献目录已存在原件，未覆盖")
                        source.parent.mkdir(parents=True, exist_ok=True)
                        snapshot.replace(source)
                        target_paper.pop("pdf_detached", None)
                        target_paper["sha256"] = digest
                        target_paper["bytes"] = size
                        target_paper["page_count"] = len(info["pages"])
                        target_paper["pdf_info"] = info
                        target_paper["state"] = "imported"
                        target_paper["error"] = None
                        if filename:
                            target_paper["filename"] = upload_filename(filename)
                        elif not target_paper.get("filename"):
                            target_paper["filename"] = f"{expected_paper_id}.pdf"
                        target_paper["updated_at"] = time.time()
                        self._save(db, target_paper)
                        return {"status": "restored", "paper": target_paper}

            if expected_paper_id is not None and ident != expected_paper_id:
                raise PaperImportError("所选 PDF 的内容指纹（SHA-256）与目标文献不匹配")

            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if row is None:
                return {"status": "unmatched", "sha256": digest, "paper_id": ident}
            paper = json.loads(row["payload"])
            if paper.get("media_kind") == "web" or paper.get("sha256") != digest:
                raise SourceIntegrityError("文档标识与记录的 SHA-256 不一致")
            source = source_pdf_path(self.data, ident)
            if source.exists() or source.is_symlink():
                with open_verified_pdf(self.data, paper):
                    pass
                if paper.get("pdf_detached"):
                    paper.pop("pdf_detached", None)
                    paper["updated_at"] = time.time()
                    self._save(db, paper)
                return {"status": "already_present", "paper": paper}
            source.parent.mkdir(parents=True, exist_ok=True)
            snapshot.replace(source)
            paper.pop("pdf_detached", None)
            if not paper.get("pdf_info", {}).get("pages"):
                paper["pdf_info"] = info
                paper["page_count"] = len(info["pages"])
            paper["updated_at"] = time.time()
            self._save(db, paper)
            return {"status": "restored", "paper": paper}

    def request_parse(self, ident: str, provider: str = "local_vlm") -> dict:
        """Idempotently queue an imported paper without restarting existing jobs."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise PaperNotFound(ident)
            paper = json.loads(row["payload"])
            with open_verified_pdf(self.data, paper):
                pass
            if paper["state"] in ("queued", "uploading", "parsing", "ready"):
                return paper
            if paper["state"] == "error":
                raise ParseRequestConflict("解析失败，请使用重试操作继续已有任务")
            if paper["state"] != "imported":
                raise ParseRequestConflict("当前论文状态不支持请求解析")
            paper.update(
                state="queued", error=None, parser_provider=provider, updated_at=time.time()
            )
            self._save(db, paper)
            return paper

    def resume_parse(
        self,
        ident: str,
        *,
        provider: str,
        expected_remote_id: str | None,
        expected_data_id: str | None,
        expected_provider: str | None,
    ) -> dict:
        """Resume the observed failed task without overwriting a concurrent new attempt."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise PaperNotFound(ident)
            paper = json.loads(row["payload"])
            if (
                paper["state"] != "error"
                or paper.get("remote_id") != expected_remote_id
                or paper.get("mineru_data_id") != expected_data_id
                or paper.get("parser_provider") != expected_provider
            ):
                raise ParseRequestConflict("任务已改变，未重试；请刷新后检查当前任务")
            now = time.time()
            paper.update(
                state="parsing" if paper.get("remote_id") else "queued",
                parser_provider=provider,
                error=None,
                started_at=now,
                updated_at=now,
            )
            self._save(db, paper)
            return paper

    def create_parse_attempt(
        self,
        ident: str,
        *,
        expected_remote_id: str,
        expected_data_id: str,
        remote_state: str,
    ) -> dict:
        """Queue an explicitly requested replacement only if the observed task is unchanged.

        The caller just polled this exact remote identity. Compare it again inside
        the write transaction: a concurrent retry or second click must not replace
        the first request. Retain prior identities and artifacts without touching
        source files, parsed documents, or personal knowledge.
        """
        if remote_state not in ("waiting-file", "failed"):
            raise ParseRequestConflict("已有 MinerU 任务仍在处理或已完成，请继续查询原任务")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise PaperNotFound(ident)
            paper = json.loads(row["payload"])
            if (
                paper["state"] != "error"
                or paper.get("parser_provider") != "mineru"
                or paper.get("remote_id") != expected_remote_id
                or paper.get("mineru_data_id") != expected_data_id
            ):
                raise ParseRequestConflict("任务已改变，未重新提交；请刷新后检查已有任务")
            if paper.get("page_count", 0) > 200:
                raise ParseRequestConflict("MinerU 精准解析当前最多支持 200 页，原文仍可本地阅读")
            with open_verified_pdf(self.data, paper):
                pass
            now = time.time()
            attempt_fields = (
                "state",
                "parser_provider",
                "remote_id",
                "mineru_data_id",
                "started_at",
                "updated_at",
                "error",
                "parse_artifact",
                "parse_provenance",
                "parse_progress",
                "block_count",
                "region_count",
            )
            previous = {key: paper[key] for key in attempt_fields if key in paper}
            previous.update(remote_state=remote_state, superseded_at=now)
            paper.setdefault("parse_attempts", []).append(previous)
            for key in (
                "mineru_data_id",
                "remote_state",
                "started_at",
                "parse_artifact",
                "parse_provenance",
                "parse_progress",
                "block_count",
                "region_count",
            ):
                paper.pop(key, None)
            paper.update(state="queued", remote_id=None, error=None, updated_at=now)
            self._save(db, paper)
            return paper

    @staticmethod
    def _save(db: sqlite3.Connection, paper: dict) -> None:
        db.execute(
            "INSERT INTO papers VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (paper["id"], json.dumps(paper, ensure_ascii=False)),
        )
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='materials'"
        ).fetchone():
            from xuntu.knowledge.workbench_store import WorkbenchStore

            WorkbenchStore.ensure_material_from_paper(db, paper)
