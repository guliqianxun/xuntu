"""Offline parsers for arXiv Atom and OpenAlex payloads, shared by metadata lookup and 寻之."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_ARXIV_ID_RE = re.compile(
    r"arxiv\.org/(?:abs|html|pdf)/((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_UNSAFE_XML_RE = re.compile(
    r"<!\s*(?:ENTITY|ATTLIST|ELEMENT|NOTATION)\b|<!\s*DOCTYPE\b[^>]*(?:\[|\bSYSTEM\b|\bPUBLIC\b)",
    re.IGNORECASE,
)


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
