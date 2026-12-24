"""Personal LaTeX macro library for formula rendering, and author macros read from arXiv sources.

KaTeX cannot load packages or a paper's preamble. Rendering merges three layers: the macros the
frontend ships, the user's global macros (`paper_id = ''`) and the macros of the open paper.
"""

from __future__ import annotations

import gzip
import io
import re
import sqlite3
import tarfile
import time
import zlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core import paper_records
from xuntu.core.paper_types import PaperRecord, is_web_paper, paper_origin_url
from xuntu.library.scholarly_sources import _extract_arxiv_id
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    load_verified_web_snapshot,
    open_safe_url,
)

LATEX_MACROS_SCHEMA = """
CREATE TABLE IF NOT EXISTS latex_macros (
    paper_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    definition TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    evidence TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (paper_id, name)
);
"""
MACRO_PACK_SCHEMA = "xuntu-latex-macros@1"
MacroSource = Literal["manual", "arxiv_source", "guess", "pack"]

NAME_RE = re.compile(r"\\[A-Za-z]{1,40}")
MAX_DEFINITION = 600
MAX_MACROS = 500
MAX_SOURCE_BYTES = 150 * 1024 * 1024  # figures make arXiv sources large
MAX_SOURCE_UNPACKED = 600 * 1024 * 1024
MAX_TEX_FILE = 5 * 1024 * 1024
GZIP_MAGIC = bytes([0x1F, 0x8B])
_COMMAND_RE = re.compile(r"\\[A-Za-z]+")
_DEFINE_RE = re.compile(
    r"\\(?:(?P<cmd>newcommand|renewcommand|providecommand)\*?"
    r"|(?P<op>DeclareMathOperator)(?P<star>\*?)"
    r"|(?P<def>[gex]?def)(?![A-Za-z]))"
)


class MacroBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=NAME_RE.pattern, max_length=41)
    definition: str = Field(min_length=1, max_length=MAX_DEFINITION)
    paper_id: str = Field(default="", max_length=128)


class PackProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["manual", "arxiv_source", "guess", "pack"] = "pack"
    evidence: str = Field(default="", max_length=300)


class MacroPack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: str = Field(alias="schema")
    macros: dict[str, str] = Field(max_length=MAX_MACROS)
    # Where each macro came from, so whoever merges a pack can tell author definitions from
    # guesses. Optional: packs without it import as source "pack".
    provenance: dict[str, PackProvenance] = Field(default_factory=dict, max_length=MAX_MACROS)


def ensure_table(db: sqlite3.Connection) -> None:
    db.executescript(LATEX_MACROS_SCHEMA)


def _strip_comments(text: str) -> str:
    return "\n".join(re.sub(r"(?<!\\)%.*", "", line) for line in text.split("\n"))


def _group(text: str, start: int) -> tuple[str, int] | None:
    """Read the `{...}` group at `start` (after spaces); return its inner text and end index."""
    i = start
    while i < len(text) and text[i] in " \t\n":
        i += 1
    if i >= len(text) or text[i] != "{":
        return None
    depth = 0
    j = i
    while j < len(text):
        ch = text[j]
        if ch == "\\":
            j += 2  # an escaped character, such as \{ or \\
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
        j += 1
    return None


def _name_at(text: str, start: int) -> tuple[str, int] | None:
    """A macro name written as `\\name` or `{\\name}`."""
    i = start
    while i < len(text) and text[i] in " \t\n":
        i += 1
    braced = _group(text, i)
    if braced is not None:
        inner, end = braced
        match = NAME_RE.fullmatch(inner.strip())
        return (match.group(0), end) if match else None
    match = NAME_RE.match(text, i)
    if not match or (match.end() < len(text) and text[match.end()].isalpha()):
        return None
    return match.group(0), match.end()


def extract_tex_macros(text: str, filename: str) -> dict[str, tuple[str, str]]:
    """Map each macro a TeX source defines to `(KaTeX definition, "file:line")`.

    Covers `\\newcommand` / `\\renewcommand` / `\\providecommand` (with `[n]` arguments),
    `\\DeclareMathOperator` and `\\def` with plain `#1#2` parameters. Macros with an optional
    argument or delimited parameters have no KaTeX equivalent and are left out.
    """
    text = _strip_comments(text)
    found: dict[str, tuple[str, str]] = {}
    for match in _DEFINE_RE.finditer(text):
        named = _name_at(text, match.end())
        if named is None:
            continue
        name, pos = named
        if match.group("op"):
            body = _group(text, pos)
            if body is None:
                continue
            star = "*" if match.group("star") else ""
            definition = f"\\operatorname{star}{{{body[0].strip()}}}"
        elif match.group("cmd"):
            args = re.match(r"\s*\[(\d)\]", text[pos:])
            if args:
                pos += args.end()
            if re.match(r"\s*\[", text[pos:]):
                continue  # optional argument
            body = _group(text, pos)
            if body is None:
                continue
            definition = body[0]
        else:
            params = re.match(r"(?:#\d)*", text[pos:])
            pos += params.end() if params else 0
            body = _group(text, pos)
            if body is None:
                continue  # delimited parameters such as \def\a#1.{...}
            definition = body[0]
        definition = definition.strip()
        if not definition or len(definition) > MAX_DEFINITION:
            continue
        line = text.count("\n", 0, match.start()) + 1
        found.setdefault(name, (definition, f"{filename}:{line}"))
    return found


class _Capped(io.RawIOBase):
    """A read-only stream that fails once more than `limit` bytes came through."""

    def __init__(self, inner: Any, limit: int, label: str) -> None:
        self.inner, self.limit, self.label, self.total = inner, limit, label, 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        count = self.inner.readinto(buffer) or 0
        self.total += count
        if self.total > self.limit:
            raise WebSnapshotError(f"{self.label}体积超过限制")
        return count


def _source_texts(raw: Any) -> Iterator[tuple[str, str]]:
    """The .tex/.sty files of an e-print, read as a stream: images are skipped, never held."""
    stream = io.BufferedReader(_Capped(raw, MAX_SOURCE_BYTES, "arXiv 源码"), 1 << 16)
    if stream.peek(2)[:2] == GZIP_MAGIC:
        unpacked = _Capped(gzip.GzipFile(fileobj=stream), MAX_SOURCE_UNPACKED, "arXiv 源码解压后")
        stream = io.BufferedReader(unpacked, 1 << 16)
    head = stream.peek(512)
    if head.startswith(b"%PDF"):
        return  # the authors posted no source
    try:
        if head[257:262] != b"ustar":
            yield "main.tex", stream.read(MAX_TEX_FILE).decode("utf-8", errors="replace")
            return
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                name = member.name
                if not member.isfile() or member.size > MAX_TEX_FILE:
                    continue
                if not name.lower().endswith((".tex", ".sty")):
                    continue
                handle = archive.extractfile(member)
                if handle is not None:
                    yield name, handle.read().decode("utf-8", errors="replace")
    except (OSError, EOFError, tarfile.TarError, zlib.error) as exc:
        raise WebSnapshotError("arXiv 源码包损坏，无法读取") from exc


def arxiv_source_macros(
    arxiv_id: str,
    opener: Callable[[str], AbstractContextManager[tuple[str, Any]]] = open_safe_url,
) -> dict[str, tuple[str, str]]:
    """Author macros from the arXiv e-print, opened through the SSRF-checked opener."""
    macros: dict[str, tuple[str, str]] = {}
    with opener(f"https://arxiv.org/e-print/{arxiv_id}") as (_url, response):
        for name, text in _source_texts(response):
            for macro, value in extract_tex_macros(text, name).items():
                macros.setdefault(macro, value)
    return macros


def paper_arxiv_id(paper: PaperRecord) -> str | None:
    raw = str(paper.get("arxiv_id") or "").strip()
    if re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+/\d{7}(?:v\d+)?", raw, re.IGNORECASE):
        return raw
    return _extract_arxiv_id(paper_origin_url(paper))


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


_INLINE_MATH_RE = re.compile(r"(?<!\\)\$([^$\n]+?)(?<!\\)\$")


def paper_formulas(data_root: Path, paper: PaperRecord) -> list[str]:
    """Every formula the reader renders for this paper: display blocks and inline `$...$`.

    Raises WebSnapshotError / OSError / ValueError when the stored document cannot be read."""
    if is_web_paper(paper):
        source: Any = load_verified_web_snapshot(data_root, paper).get("blocks") or []
    elif paper.get("parser_provider") in CANONICAL_PROVIDERS:
        source = load_verified_parse(data_root, paper).blocks
    else:
        return []
    formulas: list[str] = []
    for text in _strings(source):
        inline = _INLINE_MATH_RE.findall(text)
        formulas.extend(inline)
        if not inline and "\\" in text and "$" not in text and len(text) < 2000:
            formulas.append(text)  # a display formula stored as bare TeX
    return formulas


def used_commands(formulas: list[str]) -> set[str]:
    return {name for formula in formulas for name in _COMMAND_RE.findall(formula)}


def with_dependencies(
    names: set[str], defined: dict[str, tuple[str, str]]
) -> dict[str, tuple[str, str]]:
    """The macros named, plus the author macros their definitions call."""
    chosen: dict[str, tuple[str, str]] = {}
    pending = [name for name in names if name in defined]
    while pending:
        name = pending.pop()
        if name in chosen:
            continue
        chosen[name] = defined[name]
        pending.extend(n for n in _COMMAND_RE.findall(defined[name][0]) if n in defined)
    return chosen


def save_macros(
    db: sqlite3.Connection,
    paper_id: str,
    macros: dict[str, str],
    source: str,
    evidence: dict[str, str] | None = None,
) -> None:
    now = time.time()
    for name, definition in macros.items():
        db.execute(
            """
            INSERT INTO latex_macros (paper_id, name, definition, source, evidence, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, name) DO UPDATE SET definition = excluded.definition,
                source = excluded.source, evidence = excluded.evidence,
                updated_at = excluded.updated_at
            """,
            (paper_id, name, definition, source, (evidence or {}).get(name, ""), now),
        )


def effective_macros(db: sqlite3.Connection, paper_id: str) -> dict[str, str]:
    """Name → definition for rendering: global macros, overridden by the paper's own."""
    rows = db.execute(
        "SELECT name, definition FROM latex_macros WHERE paper_id IN ('', ?) "
        "ORDER BY paper_id = '' DESC",
        (paper_id,),
    ).fetchall()
    return {row["name"]: row["definition"] for row in rows}


def create_latex_macros_router(
    *,
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
) -> APIRouter:
    router = APIRouter(prefix="/api/latex-macros")

    @router.get("")
    def list_macros():
        with closing(connect()) as db:
            rows = db.execute(
                "SELECT paper_id, name, definition, source, evidence, updated_at"
                " FROM latex_macros ORDER BY paper_id, name"
            ).fetchall()
            papers = paper_records.load_all(db, {row["paper_id"] for row in rows})
        titles = {ident: paper.get("title") for ident, paper in papers.items()}
        return {"items": [{**row, "paper_title": titles.get(row["paper_id"])} for row in rows]}

    @router.get("/effective")
    def get_effective_macros(paper_id: str = Query(default="", max_length=128)):
        with closing(connect()) as db:
            return {"macros": effective_macros(db, paper_id)}

    @router.put("")
    def put_macro(body: MacroBody):
        if body.paper_id:
            get_paper(body.paper_id)
        with closing(connect()) as db, db:
            save_macros(db, body.paper_id, {body.name: body.definition.strip()}, "manual")
        return {"ok": True}

    @router.delete("")
    def delete_macro(
        name: str = Query(pattern=NAME_RE.pattern, max_length=41),
        paper_id: str = Query(default="", max_length=128),
    ):
        with closing(connect()) as db, db:
            db.execute("DELETE FROM latex_macros WHERE paper_id = ? AND name = ?", (paper_id, name))
        return {"ok": True}

    @router.get("/export")
    def export_pack():
        """The global library as a shareable pack: definitions and where each came from."""
        with closing(connect()) as db:
            rows = db.execute(
                "SELECT name, definition, source, evidence FROM latex_macros "
                "WHERE paper_id = '' ORDER BY name"
            ).fetchall()
        return {
            "schema": MACRO_PACK_SCHEMA,
            "macros": {r["name"]: r["definition"] for r in rows},
            "provenance": {
                r["name"]: {"source": r["source"], "evidence": r["evidence"]} for r in rows
            },
        }

    @router.post("/import")
    def import_pack(pack: MacroPack):
        if pack.schema_ != MACRO_PACK_SCHEMA:
            raise HTTPException(422, "不是寻途公式宏包")
        bad = [
            name
            for name, definition in pack.macros.items()
            if not NAME_RE.fullmatch(name) or not 0 < len(definition.strip()) <= MAX_DEFINITION
        ]
        if bad:
            raise HTTPException(422, f"宏包中的命令无效：{', '.join(bad[:5])}")
        by_source: dict[str, dict[str, str]] = {}
        evidence: dict[str, str] = {}
        for name, definition in pack.macros.items():
            origin = pack.provenance.get(name) or PackProvenance()
            by_source.setdefault(origin.source, {})[name] = definition.strip()
            evidence[name] = origin.evidence
        with closing(connect()) as db, db:
            for source, macros in by_source.items():
                save_macros(db, "", macros, source, evidence)
        return {"imported": len(pack.macros)}

    return router
