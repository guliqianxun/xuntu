"""Canonical strong-typed data contracts and safe accessors for Xuntu papers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Literal, TypedDict
from urllib.parse import urlsplit

MediaKind = Literal["pdf", "web"]
PaperState = Literal["imported", "queued", "uploading", "parsing", "ready", "error"]
CompanionStatus = Literal["queued", "fetching", "ready", "unavailable", "failed"]


class CompanionHtmlMeta(TypedDict, total=False):
    """Metadata for a co-located companion arXiv HTML snapshot stored in the same paper directory."""

    status: CompanionStatus
    url: str
    sha256: str | None
    title: str
    block_count: int
    figure_count: int
    table_count: int
    equation_count: int
    fetched_at: float | None
    error: str | None
    job_id: str | None


class PaperRecord(TypedDict, total=False):
    """Persisted paper JSON record stored in SQLite `papers.payload`."""

    id: str
    media_kind: MediaKind
    title: str
    filename: str
    origin_url: str
    source_url: str
    source_format: str
    parent_paper_id: str | None
    sha256: str
    bytes: int
    page_count: int
    block_count: int
    state: PaperState
    remote_id: str | None
    created_at: float
    updated_at: float
    last_opened_at: float | None
    pdf_detached: bool
    parser_provider: str | None
    parse_artifact: str | None
    structure_snapshot: str | None
    parse_progress: dict[str, Any] | None
    pdf_info: dict[str, Any]
    import_source: str
    error: str | None
    author: str | None
    authors: list[str]
    year: str | int | None
    venue: str | None
    issn: list[str]
    doi: str | None
    arxiv_id: str | None
    abstract: str | None
    citation_key: str | None
    tags: list[str]
    path: str
    companion_html: CompanionHtmlMeta | None


class PublicPaperRecord(PaperRecord, total=False):
    """API-facing serialized paper record returned by `public()`."""

    readable: bool
    reader_url: str


# The serializer main.py hands to routers and services that return papers to the client.
PublicPaper = Callable[[dict[str, Any]], PublicPaperRecord]


def paper_media_kind(paper: Mapping[str, Any]) -> MediaKind:
    """Return canonical media kind (`'pdf'` or `'web'`), defaulting unknown values to `'pdf'`."""
    return "web" if paper.get("media_kind") == "web" else "pdf"


def is_web_paper(paper: Mapping[str, Any]) -> bool:
    """Return True when the paper record represents a web article or text/document snapshot."""
    return paper_media_kind(paper) == "web"


def paper_origin_url(paper: Mapping[str, Any]) -> str | None:
    """Return canonical origin URL, falling back cleanly from legacy `source_url` if present."""
    for key in ("origin_url", "source_url"):
        raw = paper.get(key)
        if isinstance(raw, str):
            cleaned = raw.strip()
            if cleaned:
                return cleaned
    return None


def paper_source_domain(paper: Mapping[str, Any]) -> str:
    """Extract lowercase hostname from a paper's origin URL, or empty string if unavailable."""
    url = paper_origin_url(paper)
    if not url:
        return ""
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
