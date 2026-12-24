"""Canonical strong-typed data contracts and safe accessors for Xuntu papers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Literal, TypedDict
from urllib.parse import urlsplit

from pydantic import FiniteFloat

MediaKind = Literal["pdf", "web"]


class CompanionHtmlMeta(TypedDict, total=False):
    """Metadata for a co-located companion arXiv HTML snapshot stored in the same paper directory."""

    status: str  # queued, fetching, ready, unavailable, failed
    url: str
    sha256: str | None
    title: str
    block_count: int
    figure_count: int
    table_count: int
    equation_count: int
    fetched_at: FiniteFloat | None
    error: str | None
    job_id: str | None


class PaperFacts(TypedDict, total=False):
    """What is both stored about a paper and told to the page. The two types below add the rest."""

    filename: str
    origin_url: str | None
    source_url: str | None  # what origin_url was called once
    source_format: str
    import_source: str
    library_id: str
    relative_path: str  # in the folder of papers or Zotero's storage it was taken from
    visibility_policy: str  # local_only: never sent to a model or a cloud parser
    sha256: str
    bytes: int
    page_count: int
    pdf_detached: bool
    created_at: FiniteFloat
    updated_at: FiniteFloat
    last_opened_at: FiniteFloat | None
    # What it is
    author: str | None
    authors: list[str] | None
    year: str | int | None
    venue: str | None
    issn: list[str] | str  # one text in older bundles
    doi: str | None
    arxiv_id: str | None
    abstract: str | None
    citation_key: str | None
    # Its last parse
    state: str  # imported, queued, uploading, parsing, ready, error, cancelled
    error: str | None
    remote_id: str | None
    remote_state: str
    mineru_data_id: str | None
    started_at: FiniteFloat
    parser_provider: str | None
    parse_service_url: str | None
    parse_uncertain: bool
    parse_progress: dict[str, Any] | None
    parse_artifact: str | None
    parse_provenance: dict[str, Any] | None
    parse_attempts: list[dict[str, Any]]
    structure_snapshot: str | None
    block_count: int
    region_count: int
    source_count: int
    companion_html: CompanionHtmlMeta | None


class PaperRecord(PaperFacts, total=False):
    """A paper as stored in SQLite `papers.payload`. Only `core/paper_records.py` reads and writes
    that column, and checks these types there: a field here is of its type or absent. A field not
    listed is one another version wrote: it is kept as it is.

    `state` and `status` are texts, not one of a few: a paper from a newer version may be in a
    state this one does not know."""

    id: str
    media_kind: str  # "web"; anything else is a PDF, see paper_media_kind()
    title: str | None
    parent_paper_id: str | None
    path: str
    pdf_info: dict[str, Any]
    tags: list[str]  # only on its way in: saving moves them to the field 「文献标签」


class PublicPaperRecord(PaperFacts):
    """A paper as the page is told of it, by `public()`: these fields always, and never `path` or
    `pdf_info`."""

    id: str
    media_kind: MediaKind
    title: str
    parent_paper_id: str | None
    readable: bool
    reader_url: str


# The serializer main.py hands to routers and services that return papers to the client.
PublicPaper = Callable[[PaperRecord], PublicPaperRecord]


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
