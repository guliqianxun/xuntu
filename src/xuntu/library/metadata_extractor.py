"""Three-tier automatic bibliographic metadata extraction and BibTeX formatting."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, BinaryContent, ModelSettings, PromptedOutput
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from xuntu.core.ai_provider import (
    AIProviderError,
    build_pydantic_ai_model,
    resolve_role_model_config,
)
from xuntu.core.paper_types import PublicPaper
from xuntu.library.custom_fields import (
    ISSN_SPLIT,
    MAX_TAGS,
    normalize_issn,
    normalize_issns,
    paper_extras,
    set_paper_tags,
)
from xuntu.library.paper_store import PaperStore, open_verified_pdf, source_pdf_path
from xuntu.library.scholarly_sources import parse_arxiv_atom, reconstruct_openalex_abstract
from xuntu.library.zotero_library import build_citation_key
from xuntu.parsing.source_builder import render_pdf_page_png

logger = logging.getLogger(__name__)

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
_ARXIV_RE = re.compile(
    r"(?:arXiv\s*[:=]\s*|arxiv\.org/(?:abs|html|pdf)/)"
    r"((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_JUNK_TITLES = frozenset(
    {
        "untitled",
        "microsoft word",
        "document",
        "paper",
        "preprint",
        "manuscript",
        "slide 1",
    }
)
_HTTP_TIMEOUT_S = 12.0


class ExtractedMetadataModel(BaseModel):
    title: str = Field(default="")
    authors: list[str] = Field(default_factory=list)
    year: str | None = Field(default=None)
    venue: str | None = Field(default=None)
    doi: str | None = Field(default=None)
    arxiv_id: str | None = Field(default=None)
    abstract: str | None = Field(default=None)


def _clean_doi(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().rstrip(".,;)]}")
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", cleaned, flags=re.IGNORECASE)
    return cleaned or None


def _is_usable_title(value: str | None) -> bool:
    if not value:
        return False
    low = " ".join(value.split()).strip().lower()
    if len(low) < 4 or low in _JUNK_TITLES:
        return False
    if low.startswith(("microsoft word -", "untitled", "arxiv:")):
        return False
    return not low.endswith(".pdf")


def extract_local_identifiers(pdf_path: Path) -> dict[str, Any]:
    """Pure offline extraction from PDF /Info and leading two pages (zero network calls)."""
    out: dict[str, Any] = {
        "title": None,
        "authors": [],
        "author": None,
        "year": None,
        "doi": None,
        "arxiv_id": None,
    }
    try:
        reader = PdfReader(str(pdf_path))
    except (OSError, ValueError, PdfReadError):
        return out

    meta = reader.metadata or {}
    raw_title = str(meta.get("/Title") or "").strip()
    if _is_usable_title(raw_title):
        out["title"] = " ".join(raw_title.split())
    raw_author = str(meta.get("/Author") or "").strip()
    if raw_author and raw_author.lower() not in {"unknown", "author"}:
        authors = [a.strip() for a in re.split(r"[;,]\s*|\band\b", raw_author) if a.strip()]
        if authors:
            out["authors"] = authors[:12]
            out["author"] = "; ".join(out["authors"])
    creation = str(meta.get("/CreationDate") or "")
    ym = re.search(r"(19\d{2}|20\d{2})", creation)
    if ym:
        out["year"] = ym.group(1)

    text_chunks: list[str] = []
    for page in reader.pages[:2]:
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        if txt.strip():
            text_chunks.append(txt)
    leading_text = "\n".join(text_chunks)
    if leading_text:
        doi_m = _DOI_RE.search(leading_text)
        if doi_m:
            out["doi"] = _clean_doi(doi_m.group(1))
        arxiv_m = _ARXIV_RE.search(leading_text)
        if arxiv_m:
            out["arxiv_id"] = arxiv_m.group(1)
            if not out["year"] and re.match(r"^\d{2}\d{2}\.", out["arxiv_id"]):
                yy = int(out["arxiv_id"][:2])
                out["year"] = f"{2000 + yy if yy < 90 else 1900 + yy}"

    if out["title"] or out["authors"]:
        ck = build_citation_key(out["authors"], out["year"], out["title"])
        if ck:
            out["citation_key"] = ck
    return out


def _squash(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text).casefold() if c.isalnum())


def _headlines_front_page(pdf_path: Path, title: str) -> bool:
    """Whether `title` is what the paper itself is called: printed at the top of its first page."""
    try:
        front = PdfReader(str(pdf_path)).pages[0].extract_text() or ""
    except Exception:
        return False
    wanted = _squash(title)
    return len(wanted) >= 8 and wanted in _squash(front[:2500])


def _default_http_get(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Xuntu/0.2 (mailto:research@xuntu.local)",
            "Accept": "application/json, application/atom+xml;q=0.9, */*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp:
        return resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")


def _listed(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def crossref_issns(message: dict[str, Any]) -> list[str]:
    typed = [item.get("value") for item in message.get("issn-type") or [] if isinstance(item, dict)]
    return normalize_issns([*_listed(message.get("ISSN")), *typed])


def openalex_issns(work: dict[str, Any]) -> list[str]:
    source = (work.get("primary_location") or {}).get("source") or {}
    return normalize_issns([source.get("issn_l"), *_listed(source.get("issn"))])


def _lookup_doi_metadata(
    doi: str,
    http_get: Callable[[str], str],
) -> dict[str, Any] | None:
    encoded = urllib.parse.quote(doi, safe="")
    # Crossref first
    try:
        raw = http_get(f"https://api.crossref.org/works/{encoded}")
        msg = (json.loads(raw) or {}).get("message") or {}
        titles = msg.get("title") or []
        title = " ".join(str(titles[0]).split()) if titles else ""
        if title:
            authors = []
            for a in msg.get("author") or []:
                if not isinstance(a, dict):
                    continue
                given = str(a.get("given") or "").strip()
                family = str(a.get("family") or "").strip()
                full = f"{given} {family}".strip() if (given or family) else ""
                if full:
                    authors.append(full)
            year = None
            for date_key in ("published-print", "published-online", "issued", "created"):
                parts = ((msg.get(date_key) or {}).get("date-parts") or [[]])[0]
                if parts and isinstance(parts[0], int):
                    year = str(parts[0])
                    break
            venues = msg.get("container-title") or msg.get("short-container-title") or []
            venue = " ".join(str(venues[0]).split()) if venues else None
            abstract = re.sub(r"<[^>]+>", "", str(msg.get("abstract") or "")).strip() or None
            return {
                "title": title,
                "authors": authors[:12],
                "author": "; ".join(authors[:12]) if authors else None,
                "year": year,
                "venue": venue,
                "issn": crossref_issns(msg),
                "doi": doi,
                "abstract": abstract,
            }
    except Exception:
        logger.warning("Crossref lookup failed for DOI %s", doi, exc_info=True)

    # Fallback: OpenAlex by DOI
    try:
        raw = http_get(f"https://api.openalex.org/works/https://doi.org/{encoded}")
        item = json.loads(raw)
        title = " ".join(str(item.get("display_name") or item.get("title") or "").split())
        if title:
            authors = [
                str((a.get("author") or {}).get("display_name") or "").strip()
                for a in (item.get("authorships") or [])
                if isinstance(a, dict)
            ]
            authors = [a for a in authors if a][:12]
            year = str(item["publication_year"]) if item.get("publication_year") else None
            venue = (
                str(
                    ((item.get("primary_location") or {}).get("source") or {}).get("display_name")
                    or ""
                ).strip()
                or None
            )
            abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index")) or None
            return {
                "title": title,
                "authors": authors,
                "author": "; ".join(authors) if authors else None,
                "year": year,
                "venue": venue,
                "issn": openalex_issns(item),
                "doi": doi,
                "abstract": abstract,
            }
    except Exception:
        logger.warning("OpenAlex lookup failed for DOI %s", doi, exc_info=True)
    return None


def _lookup_arxiv_metadata(
    arxiv_id: str,
    http_get: Callable[[str], str],
) -> dict[str, Any] | None:
    base_id = re.sub(r"v\d+$", "", arxiv_id.strip(), flags=re.IGNORECASE)
    try:
        xml_text = http_get(
            f"https://export.arxiv.org/api/query?id_list={urllib.parse.quote(base_id)}"
        )
        works = parse_arxiv_atom(xml_text)
        if not works:
            return None
        w = works[0]
        year = str(w.get("published") or "")[:4] or None
        authors = list(w.get("authors") or [])
        return {
            "title": w["title"],
            "authors": authors,
            "author": "; ".join(authors) if authors else None,
            "year": year,
            "venue": w.get("venue") or "arXiv",
            "doi": w.get("doi"),
            "arxiv_id": arxiv_id,
            "abstract": w.get("abstract") or None,
        }
    except Exception:
        logger.warning("arXiv metadata lookup failed for %s", arxiv_id, exc_info=True)
        return None


def _resolve_fallback_model_cfg(settings_values: dict[str, Any]) -> dict[str, Any] | None:
    for role in ("synthesis", "agent", "vlm"):
        try:
            return resolve_role_model_config(settings_values, role)
        except AIProviderError:
            continue
    return None


async def _extract_via_ai(
    *,
    pdf_path: Path,
    leading_text: str,
    settings_values: dict[str, Any],
    model_override: Any = None,
) -> dict[str, Any] | None:
    http_client = None
    if model_override is not None:
        model = model_override
    else:
        cfg = _resolve_fallback_model_cfg(settings_values)
        if cfg is None:
            return None
        model, http_client, _ = build_pydantic_ai_model(
            provider=cfg["provider"],
            model_name=cfg["model_name"],
            base_url=cfg["base_url"],
            timeout=cfg["timeout"],
            use_proxy=cfg["use_proxy"],
            scope=cfg["scope"],
            role="synthesis",
            profile_id=cfg.get("profile_id"),
        )
    agent = Agent(
        model=model,
        output_type=PromptedOutput(ExtractedMetadataModel),
        instructions=(
            "Extract bibliographic metadata (title, authors, 4-digit year, venue, doi, arxiv_id, abstract) "
            "from the first pages of this paper. Return empty/null for unknown fields; never guess."
        ),
        model_settings=ModelSettings(temperature=0.0, max_tokens=1500),
    )
    try:
        if leading_text.strip():
            result = await agent.run(f"Leading PDF text:\n{leading_text[:8000]}")
        else:
            png, _, _ = render_pdf_page_png(pdf_path, 0, scale=1.5, max_edge_px=1200)
            result = await agent.run(
                [
                    "Extract bibliographic metadata from page 1.",
                    BinaryContent(data=png, media_type="image/png"),
                ]
            )
        out = result.output
        authors = [a.strip() for a in out.authors if a.strip()][:12]
        return {
            "title": out.title.strip() or None,
            "authors": authors,
            "author": "; ".join(authors) if authors else None,
            "year": out.year.strip() if out.year else None,
            "venue": out.venue.strip() if out.venue else None,
            "doi": _clean_doi(out.doi),
            "arxiv_id": out.arxiv_id.strip() if out.arxiv_id else None,
            "abstract": out.abstract.strip() if out.abstract else None,
        }
    finally:
        if http_client is not None:
            await http_client.aclose()


def enrich_paper_metadata(
    *,
    pdf_path: Path,
    paper: dict[str, Any],
    settings_values: dict[str, Any],
    http_get: Callable[[str], str] | None = None,
    model_override: Any = None,
    automatic: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run three-tier bibliographic extraction: local IDs -> Crossref/arXiv -> AI fallback.

    `automatic`: nobody asked for it or is looking at the result. No model is called, a record is only
    taken when this PDF carries its title (the first identifier in the text may be one it cites), and
    only what was read from the file is replaced, never what the reader corrected by hand.
    """
    fetcher = http_get or _default_http_get
    local = extract_local_identifiers(pdf_path)
    doi = _clean_doi(paper.get("doi")) or local.get("doi")
    arxiv_id = str(paper.get("arxiv_id") or "").strip() or local.get("arxiv_id")

    def accepted(found: dict[str, Any] | None) -> bool:
        return bool(found) and (not automatic or _headlines_front_page(pdf_path, found["title"]))

    source = "local"
    enriched: dict[str, Any] = {}
    if doi:
        found = _lookup_doi_metadata(doi, fetcher)
        if accepted(found):
            enriched = found or {}
            source = "doi"
    if not enriched and arxiv_id:
        found = _lookup_arxiv_metadata(arxiv_id, fetcher)
        if accepted(found):
            enriched = found or {}
            source = "arxiv"

    if (
        not enriched
        and not automatic
        and (model_override is not None or _resolve_fallback_model_cfg(settings_values))
    ):
        leading_text = ""
        try:
            reader = PdfReader(str(pdf_path))
            leading_text = "\n".join((p.extract_text() or "") for p in reader.pages[:2])
        except Exception:
            pass
        ai_res = asyncio.run(
            _extract_via_ai(
                pdf_path=pdf_path,
                leading_text=leading_text,
                settings_values=settings_values,
                model_override=model_override,
            )
        )
        if ai_res:
            enriched = ai_res
            source = "ai"

    if not enriched:
        enriched = {k: v for k, v in local.items() if v}

    merged = dict(paper)
    as_imported = {**local, "title": local.get("title") or Path(str(paper.get("filename"))).stem}
    for key in (
        "title",
        "authors",
        "author",
        "year",
        "venue",
        "issn",
        "doi",
        "arxiv_id",
        "abstract",
    ):
        if automatic and paper.get(key) and paper[key] != as_imported.get(key):
            continue
        val = enriched.get(key)
        if key == "authors":
            if isinstance(val, list) and val:
                merged["authors"] = val
        elif val:
            merged[key] = val
    if doi and not merged.get("doi"):
        merged["doi"] = doi
    if arxiv_id and not merged.get("arxiv_id"):
        merged["arxiv_id"] = arxiv_id
    if merged.get("authors") and not merged.get("author"):
        merged["author"] = "; ".join(merged["authors"])

    old_auto_ck = build_citation_key(
        list(paper.get("authors") or []),
        paper.get("year"),
        paper.get("title"),
    )
    existing_ck = merged.get("citation_key")
    if not existing_ck or existing_ck == old_auto_ck:
        ck = build_citation_key(
            list(merged.get("authors") or []),
            merged.get("year"),
            merged.get("title"),
        )
        if ck:
            merged["citation_key"] = ck

    return merged, {
        "source": source,
        "matched": bool(enriched.get("title") or enriched.get("authors")),
    }


def format_paper_bibtex(paper: dict[str, Any]) -> str:
    """Format a standard BibTeX entry from paper bibliographic fields."""
    authors = paper.get("authors") or (
        [a.strip() for a in str(paper.get("author") or "").split(";") if a.strip()]
    )
    ck = (
        str(paper.get("citation_key") or "").strip()
        or build_citation_key(authors, paper.get("year"), paper.get("title"))
        or f"paper_{str(paper.get('id') or '')[:8]}"
    )
    venue = str(paper.get("venue") or "").strip()
    arxiv_id = str(paper.get("arxiv_id") or "").strip()
    if venue and any(
        kw in venue.lower()
        for kw in ("conference", "proc", "icml", "neurips", "iclr", "cvpr", "acl", "emnlp", "sig")
    ):
        entry_type = "inproceedings"
        venue_field = "booktitle"
    elif venue and not venue.lower().startswith("arxiv"):
        entry_type = "article"
        venue_field = "journal"
    else:
        entry_type = "misc"
        venue_field = "howpublished"

    lines = [f"@{entry_type}{{{ck},"]
    title = (
        str(paper.get("title") or paper.get("filename") or paper.get("id") or "")
        .replace("{", "\\{")
        .replace("}", "\\}")
    )
    lines.append(f"  title = {{{title}}},")
    if authors:
        lines.append(f"  author = {{{' and '.join(authors)}}},")
    if paper.get("year"):
        lines.append(f"  year = {{{paper['year']}}},")
    if venue:
        lines.append(f"  {venue_field} = {{{venue}}},")
    if paper.get("doi"):
        lines.append(f"  doi = {{{paper['doi']}}},")
    if arxiv_id:
        lines.append(f"  eprint = {{{arxiv_id}}},")
        lines.append("  archivePrefix = {arXiv},")
    url = paper.get("origin_url") or (f"https://doi.org/{paper['doi']}" if paper.get("doi") else "")
    if url:
        lines.append(f"  url = {{{url}}},")
    lines.append("}")
    return "\n".join(lines)


class PaperMetadataPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=500)
    authors: list[str] | None = Field(default=None, max_length=32)
    author: str | None = Field(default=None, max_length=500)
    year: str | None = Field(default=None, max_length=20)
    venue: str | None = Field(default=None, max_length=300)
    issn: list[str] | None = Field(default=None, max_length=20)
    doi: str | None = Field(default=None, max_length=200)
    arxiv_id: str | None = Field(default=None, max_length=80)
    citation_key: str | None = Field(default=None, max_length=120)
    abstract: str | None = Field(default=None, max_length=10000)
    tags: list[str] | None = Field(default=None, max_length=MAX_TAGS)


def create_metadata_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], Any],
    get_paper: Callable[[str], dict[str, Any]],
    public: PublicPaper,
    settings: Any,
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.post("/metadata/extract")
    def extract_metadata(ident: str, automatic: bool = False):
        paper = get_paper(ident)
        if paper.get("media_kind") == "web":
            raise HTTPException(409, "网页快照暂不支持 PDF 题录自动补全")
        root = data_root()
        with open_verified_pdf(root, paper):
            pass
        pdf_path = source_pdf_path(root, ident)
        merged, info = enrich_paper_metadata(
            pdf_path=pdf_path,
            paper=paper,
            settings_values=settings.read()["values"],
            automatic=automatic,
        )
        # The lookup took seconds. Only what it found is written, and only where nothing else changed
        # meanwhile: the paper may have been opened, parsed or renamed since it was read.
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise HTTPException(404, "文献已被删除")
            saved = json.loads(row["payload"])
            saved.update(
                {
                    key: value
                    for key, value in merged.items()
                    if value != paper.get(key) and saved.get(key) == paper.get(key)
                }
            )
            saved["updated_at"] = time.time()
            PaperStore._save(db, saved)
            extras = paper_extras(db, [saved])[ident]
        return {"paper": {**public(saved), **extras}, **info}

    @router.patch("/metadata")
    def patch_metadata(ident: str, body: PaperMetadataPatch):
        paper = get_paper(ident)
        updates = body.model_dump(exclude_unset=True)
        replace_tags = "tags" in updates
        tags = updates.pop("tags", None) or []
        merged = dict(paper)
        for key, value in updates.items():
            if key == "authors" and isinstance(value, list):
                cleaned = [a.strip() for a in value if a.strip()][:32]
                merged["authors"] = cleaned
                if "author" not in updates:
                    merged["author"] = "; ".join(cleaned) if cleaned else None
            elif key == "issn":
                parts = [part for item in value or [] for part in ISSN_SPLIT.split(item) if part]
                if bad := [part for part in parts if not normalize_issn(part)]:
                    raise HTTPException(422, f"ISSN「{bad[0]}」格式不正确")
                merged["issn"] = normalize_issns(parts)
            elif key == "title":
                if value is not None and value.strip():
                    merged["title"] = value.strip()
            elif isinstance(value, str):
                merged[key] = value.strip() or None
            else:
                merged[key] = value
        merged["updated_at"] = time.time()
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if replace_tags:  # the system field, replaced; `_save` would only add to it
                merged.pop("tags", None)
                set_paper_tags(db, ident, tags)
            PaperStore._save(db, merged)
            extras = paper_extras(db, [merged])[ident]
        return {**public(merged), **extras}

    @router.get("/bibtex")
    def get_bibtex(ident: str):
        paper = get_paper(ident)
        bib = format_paper_bibtex(paper)
        return Response(
            bib,
            media_type="application/x-bibtex; charset=utf-8",
            headers={"Content-Disposition": f'inline; filename="{ident}.bib"'},
        )

    return router
