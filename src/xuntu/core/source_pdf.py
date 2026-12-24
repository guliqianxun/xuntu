"""Where a paper's immutable source PDF lives, and opening it only while it is still that PDF.

In core so parsing can read the source without importing the library layer (#37). `paper_store`
still exports these names, but `open_verified_pdf` looks up `source_pdf_path` here: a test that
wants to change where it looks patches `xuntu.core.source_pdf`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from xuntu.core.paper_types import PaperRecord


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
def open_verified_pdf(data: Path, paper: PaperRecord) -> Iterator[BinaryIO]:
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
