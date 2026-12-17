"""Offline parsers for arXiv Atom and OpenAlex payloads, shared by metadata lookup and 寻之."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urlencode

from xuntu.core.credentials import get_local_credential

OPENALEX_WORKS_URL = "https://api.openalex.org/works"

_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_ARXIV_ID_RE = re.compile(
    r"arxiv\.org/(?:abs|html|pdf)/((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_UNSAFE_XML_RE = re.compile(
    r"<!\s*(?:ENTITY|ATTLIST|ELEMENT|NOTATION)\b|<!\s*DOCTYPE\b[^>]*(?:\[|\bSYSTEM\b|\bPUBLIC\b)",
    re.IGNORECASE,
)


def with_openalex_key(url: str) -> str:
    """The same request on the reader's own OpenAlex budget, when a key was given. Optional:
    without one, everybody behind the same IP address shares 1000 credits a day."""
    key = os.getenv("OPENALEX_API_KEY", "").strip() or get_local_credential("openalex_api_key")
    return f"{url}&{urlencode({'api_key': key})}" if key else url


def _collapse_ws(text: str | None) -> str:
    return " ".join((text or "").split())


def _extract_arxiv_id(text: str | None) -> str | None:
    if not text:
        return None
    match = _ARXIV_ID_RE.search(text.strip())
    if not match:
        return None
    return match.group(1).removesuffix(".pdf")


def _strip_arxiv_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id, flags=re.IGNORECASE)


def parse_arxiv_atom(xml_text: str) -> list[dict[str, Any]]:
    """Parse arXiv Atom XML feed cleanly without external network calls."""
    if not xml_text or not xml_text.strip():
        return []
    if _UNSAFE_XML_RE.search(xml_text):
        raise ValueError("安全边界拦截：拒绝解析包含实体或外部 DTD 的 XML 文档")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"arXiv 返回了无法解析的 XML: {exc}") from exc

    works: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        raw_id_url = _collapse_ws(entry.findtext("atom:id", default="", namespaces=_ATOM_NS))
        raw_id = _extract_arxiv_id(raw_id_url) or raw_id_url.rsplit("/", 1)[-1]
        if not raw_id:
            continue
        base_id = _strip_arxiv_version(raw_id)
        title = _collapse_ws(entry.findtext("atom:title", default="", namespaces=_ATOM_NS))
        if not title:
            continue
        abstract = _collapse_ws(entry.findtext("atom:summary", default="", namespaces=_ATOM_NS))
        published_raw = _collapse_ws(
            entry.findtext("atom:published", default="", namespaces=_ATOM_NS)
        )
        published = published_raw[:10] if published_raw else None

        authors = [
            _collapse_ws(node.findtext("atom:name", default="", namespaces=_ATOM_NS))
            for node in entry.findall("atom:author", _ATOM_NS)
        ]
        authors = [name for name in authors if name][:12]

        pdf_url: str | None = None
        for link in entry.findall("atom:link", _ATOM_NS):
            if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                href = (link.attrib.get("href") or "").strip()
                if href:
                    pdf_url = href.replace("http://", "https://", 1)
                    break

        primary_cat_node = entry.find("arxiv:primary_category", _ATOM_NS)
        venue = (
            f"arXiv:{primary_cat_node.attrib.get('term')}"
            if primary_cat_node is not None and primary_cat_node.attrib.get("term")
            else "arXiv"
        )
        doi = _collapse_ws(entry.findtext("arxiv:doi", default="", namespaces=_ATOM_NS)) or None

        works.append(
            {
                "source": "arxiv",
                "external_id": raw_id,
                "title": title,
                "authors": authors,
                "published": published,
                "venue": venue,
                "abstract": abstract,
                "landing_url": f"https://arxiv.org/abs/{base_id}",
                "html_url": f"https://arxiv.org/html/{raw_id}",
                "pdf_url": pdf_url or f"https://arxiv.org/pdf/{base_id}",
                "doi": doi,
                "cited_by_count": None,
            }
        )
    return works


def reconstruct_openalex_abstract(inverted_index: dict[str, Any] | None) -> str:
    """Reconstruct plain abstract text from an OpenAlex abstract_inverted_index map."""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    positioned: dict[int, str] = {}
    max_pos = -1
    for word, indices in inverted_index.items():
        if not isinstance(word, str) or not isinstance(indices, list):
            continue
        for pos in indices:
            if type(pos) is int and 0 <= pos <= 20000:
                positioned[pos] = word
                if pos > max_pos:
                    max_pos = pos
    if max_pos < 0:
        return ""
    return " ".join(positioned[idx] for idx in sorted(positioned))


def parse_openalex_works(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse OpenAlex /works JSON payload into the same work dicts `parse_arxiv_atom` returns."""
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return []

    works: list[dict[str, Any]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or "").strip()
        external_id = raw_id.rsplit("/", 1)[-1] or raw_id
        title = _collapse_ws(str(item.get("display_name") or item.get("title") or ""))
        if not external_id or not title:
            continue

        authors: list[str] = []
        for authorship in item.get("authorships") or []:
            if not isinstance(authorship, dict):
                continue
            author_obj = authorship.get("author") or {}
            name = _collapse_ws(str(author_obj.get("display_name") or ""))
            if name and name not in authors:
                authors.append(name)
            if len(authors) >= 12:
                break

        pub_date = item.get("publication_date") or (
            str(item["publication_year"]) if item.get("publication_year") is not None else None
        )
        primary_loc = item.get("primary_location") or {}
        source_obj = primary_loc.get("source") or {}
        venue = _collapse_ws(str(source_obj.get("display_name") or "")) or None

        open_access = item.get("open_access") or {}
        landing_url = (
            primary_loc.get("landing_page_url")
            or open_access.get("oa_url")
            or item.get("doi")
            or raw_id
        )
        pdf_url = primary_loc.get("pdf_url") or open_access.get("oa_url")
        if isinstance(landing_url, str) and landing_url.startswith("http://arxiv.org/"):
            landing_url = landing_url.replace("http://", "https://", 1)

        arxiv_id: str | None = None
        ids_map = item.get("ids") or {}
        for candidate in (
            ids_map.get("arxiv"),
            landing_url,
            pdf_url,
            open_access.get("oa_url"),
        ):
            if isinstance(candidate, str):
                arxiv_id = _extract_arxiv_id(candidate)
                if arxiv_id:
                    break
        html_url = f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None

        doi_raw = item.get("doi")
        doi = (
            str(doi_raw).replace("https://doi.org/", "").strip()
            if isinstance(doi_raw, str) and doi_raw.strip()
            else None
        )

        cited_raw = item.get("cited_by_count")
        cited_by_count = cited_raw if type(cited_raw) is int else None
        abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index"))

        works.append(
            {
                "source": "openalex",
                "external_id": external_id,
                "title": title,
                "authors": authors,
                "published": str(pub_date) if pub_date else None,
                "venue": venue,
                "abstract": abstract,
                "landing_url": str(landing_url) if landing_url else None,
                "html_url": html_url,
                "pdf_url": str(pdf_url) if pdf_url else None,
                "doi": doi,
                "cited_by_count": cited_by_count,
            }
        )
    return works
