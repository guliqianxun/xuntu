"""What a pasted line points at (a DOI, an arXiv ID, a PDF, a page), and what OpenAlex and Crossref
know about a DOI. The ISSN and abstract helpers read those two services' answers.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any
from urllib.parse import quote, urlsplit

from xuntu.parsing.arxiv_companion import extract_arxiv_id_from_url_or_text, strip_arxiv_version
from xuntu.parsing.web_snapshot import (
    SSRFBlockedError,
    WebSnapshotError,
    fetch_safe_url,
    validate_public_url,
)

logger = logging.getLogger(__name__)

_DEFAULT_FETCH_SAFE_URL = fetch_safe_url
ISSN_RE = re.compile(r"\d{7}[\dX]")
ISSN_SPLIT = re.compile(r"[,;/\s]+")


def normalize_issn(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    kept = "".join(ch for ch in unicodedata.normalize("NFKC", raw) if ch in "0123456789Xx")
    kept = kept.upper()
    return kept if ISSN_RE.fullmatch(kept) else None


def normalize_issns(value: object) -> list[str]:
    items = [value] if isinstance(value, str) else value if isinstance(value, list | tuple) else []
    parts = (part for item in items if isinstance(item, str) for part in ISSN_SPLIT.split(item))
    return list(dict.fromkeys(issn for part in parts if (issn := normalize_issn(part))))


def _listed(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def crossref_issns(message: dict[str, Any]) -> list[str]:
    typed = [item.get("value") for item in message.get("issn-type") or [] if isinstance(item, dict)]
    return normalize_issns([*_listed(message.get("ISSN")), *typed])


def openalex_issns(work: dict[str, Any]) -> list[str]:
    source = (work.get("primary_location") or {}).get("source") or {}
    return normalize_issns([source.get("issn_l"), *_listed(source.get("issn"))])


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


_LIST_PREFIX_RE = re.compile(r"^(?:(?:\[\d+\]|\(?\d+\)?[.)、])\s+|[-*•·]\s+)")
_DOI_URL_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+)$", re.IGNORECASE)
_DOI_PREFIX_RE = re.compile(r"^(?:doi\s*:\s*)?(10\.\d{4,9}/\S+)$", re.IGNORECASE)
_BARE_ARXIV_RE = re.compile(
    r"^(?:arxiv\s*:\s*)?((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)$",
    re.IGNORECASE,
)


def _clean_doi_value(raw: str) -> str:
    return raw.strip().rstrip(".,;)]}>\"'")


def parse_batch_import_line(raw: str) -> dict[str, Any]:
    """Parse one line of batch input into a normalized DOI, arXiv, PDF URL, or Web URL target."""
    text = raw.strip()
    text = _LIST_PREFIX_RE.sub("", text).strip()
    if len(text) >= 2 and text[0] in "<\"'(" and text[-1] in ">\"')":
        text = text[1:-1].strip()
    if not text:
        raise WebSnapshotError("空行")

    doi_url_match = _DOI_URL_RE.match(text)
    if doi_url_match:
        doi = _clean_doi_value(doi_url_match.group(1))
        return {
            "kind": "doi",
            "doi": doi,
            "url": f"https://doi.org/{doi}",
            "dedupe_key": f"doi:{doi.lower()}",
            "label": f"DOI: {doi}",
        }

    doi_match = _DOI_PREFIX_RE.match(text)
    if doi_match:
        doi = _clean_doi_value(doi_match.group(1))
        return {
            "kind": "doi",
            "doi": doi,
            "url": f"https://doi.org/{doi}",
            "dedupe_key": f"doi:{doi.lower()}",
            "label": f"DOI: {doi}",
        }

    bare_arxiv = _BARE_ARXIV_RE.match(text)
    if bare_arxiv:
        aid = bare_arxiv.group(1).removesuffix(".pdf")
        base_id = strip_arxiv_version(aid).lower()
        return {
            "kind": "arxiv",
            "arxiv_id": aid,
            "url": f"https://arxiv.org/abs/{aid}",
            "dedupe_key": f"arxiv:{base_id}",
            "label": f"arXiv:{aid}",
        }

    if text.lower().startswith(("http://", "https://")):
        validated = validate_public_url(text)
        arxiv_id = extract_arxiv_id_from_url_or_text(validated)
        if arxiv_id:
            return {
                "kind": "arxiv",
                "arxiv_id": arxiv_id,
                "url": validated,
                "dedupe_key": f"arxiv:{strip_arxiv_version(arxiv_id).lower()}",
                "label": f"arXiv:{arxiv_id}",
            }
        path_lower = (urlsplit(validated).path or "").lower()
        kind = "pdf_url" if path_lower.endswith(".pdf") else "url"
        return {
            "kind": kind,
            "url": validated,
            "dedupe_key": f"url:{normalize_exact_url(validated)}",
            "label": validated,
        }

    raise WebSnapshotError("无法识别为有效链接、DOI 或 arXiv 编号")


def normalize_exact_url(url: str) -> str:
    """Normalize an HTTP(S) URL for exact-URL duplicate checks (scheme/host/port/trailing slash)."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port
    default_port = 443 if scheme == "https" else 80
    netloc = host if (port is None or port == default_port) else f"{host}:{port}"
    path = parsed.path or ""
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    elif path == "/":
        path = ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def _normalize_doi_key(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", str(raw).strip(), flags=re.IGNORECASE)
    return _clean_doi_value(cleaned).lower()


def _pick_public_http_url(candidates: list[Any]) -> str | None:
    for raw in candidates:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned.lower().startswith(("http://", "https://")):
            continue
        try:
            return validate_public_url(cleaned)
        except (SSRFBlockedError, WebSnapshotError):
            continue
    return None


def _resolve_doi_via_safe_fetch(doi: str, *, timeout_sec: int) -> dict[str, Any] | None:
    """Resolve DOI bibliographic metadata plus optional arXiv ID / open-access PDF URL via SSRF-safe fetch."""
    encoded = quote(doi, safe="")
    fetch_kwargs: dict[str, Any] = {"max_bytes": 2 * 1024 * 1024}
    if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
        fetch_kwargs["timeout"] = min(20, max(5, timeout_sec))

    # 1. OpenAlex first (richer OA PDF + arXiv discovery alongside full metadata).
    try:
        _final, _ctype, raw = fetch_safe_url(
            f"https://api.openalex.org/works/https://doi.org/{encoded}",
            **fetch_kwargs,
        )
        item = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(item, dict):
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
                        ((item.get("primary_location") or {}).get("source") or {}).get(
                            "display_name"
                        )
                        or ""
                    ).strip()
                    or None
                )
                abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index")) or None
                best_oa = item.get("best_oa_location") or {}
                primary = item.get("primary_location") or {}
                oa_info = item.get("open_access") or {}
                locations = item.get("locations") or []
                arxiv_candidates: list[Any] = [
                    (item.get("ids") or {}).get("arxiv"),
                    best_oa.get("landing_page_url"),
                    best_oa.get("pdf_url"),
                    primary.get("landing_page_url"),
                    oa_info.get("oa_url"),
                    *(
                        loc.get("landing_page_url")
                        for loc in locations
                        if isinstance(loc, dict)
                    ),
                ]
                arxiv_id: str | None = None
                for cand in arxiv_candidates:
                    if isinstance(cand, str) and cand.strip():
                        found = extract_arxiv_id_from_url_or_text(cand)
                        if found:
                            arxiv_id = found
                            break
                pdf_candidates: list[Any] = [
                    best_oa.get("pdf_url"),
                    primary.get("pdf_url"),
                    *(loc.get("pdf_url") for loc in locations if isinstance(loc, dict)),
                    oa_info.get("oa_url"),
                ]
                oa_pdf_url = _pick_public_http_url(pdf_candidates)
                return {
                    "title": title,
                    "authors": authors,
                    "author": "; ".join(authors) if authors else None,
                    "year": year,
                    "venue": venue,
                    "issn": openalex_issns(item),
                    "doi": doi,
                    "arxiv_id": arxiv_id,
                    "abstract": abstract,
                    "oa_pdf_url": oa_pdf_url,
                }
    except Exception:
        logger.warning("OpenAlex DOI resolution failed for %s", doi, exc_info=True)

    # 2. Crossref fallback.
    try:
        _final, _ctype, raw = fetch_safe_url(
            f"https://api.crossref.org/works/{encoded}",
            **fetch_kwargs,
        )
        msg = (json.loads(raw.decode("utf-8", errors="replace")) or {}).get("message") or {}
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
            pdf_links = [
                lk.get("URL")
                for lk in (msg.get("link") or [])
                if isinstance(lk, dict)
                and "pdf" in str(lk.get("content-type") or "").lower()
                and lk.get("URL")
            ]
            return {
                "title": title,
                "authors": authors[:12],
                "author": "; ".join(authors[:12]) if authors else None,
                "year": year,
                "venue": venue,
                "issn": crossref_issns(msg),
                "doi": doi,
                "arxiv_id": None,
                "abstract": abstract,
                "oa_pdf_url": _pick_public_http_url(pdf_links),
            }
    except Exception:
        logger.warning("Crossref DOI resolution failed for %s", doi, exc_info=True)

    return None
