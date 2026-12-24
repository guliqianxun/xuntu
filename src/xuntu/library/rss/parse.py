"""What a feed says: RSS / Atom / JSON Feed and OPML text into entries and back, plus the keyword
rules and RSSHub routes a user types. No network, no database."""

from __future__ import annotations

import email.utils
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any
from urllib.parse import unquote

from xuntu.core.errors import Invalid

MAX_KEYWORDS_CHARS = 500
MAX_KEYWORD_TERMS = 20
MAX_KEYWORD_LEN = 64


RSSHUB_SCHEME = "rsshub://"
# A route is a relative path plus query on the configured RSSHub host, nothing that could
# climb out of it or name another host.
_RSSHUB_ROUTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~\-/%+,=&?]*$")


_UNSAFE_XML_RE = re.compile(
    r"<!\s*(?:ENTITY|ATTLIST|ELEMENT|NOTATION)\b|<!\s*DOCTYPE\b[^>]*(?:\[|\bSYSTEM\b|\bPUBLIC\b)",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|html|pdf)/|huggingface\.co/papers/|oai:arXiv\.org:|arxiv:)((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Z0-9]+)", re.IGNORECASE)
_ATOM_NS = "http://www.w3.org/2005/Atom"
_RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"


def keyword_terms(raw: Any) -> list[str]:
    """Split stored or incoming rules without judging them: lower-cased, de-duplicated."""
    if not isinstance(raw, str):
        return []
    parts = (_collapse_ws(p).lower() for p in re.split(r"[,，\n]", raw))
    return list(dict.fromkeys(t for t in parts if t))


def parse_keywords(raw: str) -> list[str]:
    """Comma / newline separated plain-text terms, lower-cased: substring match only, no regex."""
    if len(raw) > MAX_KEYWORDS_CHARS:
        raise Invalid("关键词总长度不能超过 500 个字符")
    terms = keyword_terms(raw)
    if len(terms) > MAX_KEYWORD_TERMS:
        raise Invalid("关键词最多 20 个")
    if any(len(t) > MAX_KEYWORD_LEN for t in terms):
        raise Invalid("单个关键词不能超过 64 个字符")
    return terms


def store_keywords(raw: str) -> str:
    """Validated rules as stored: joined by "," so the stored text is never longer than the input."""
    return ",".join(parse_keywords(raw))


def entry_passes_filter(entry: dict[str, Any], include: list[str], exclude: list[str]) -> bool:
    """Exclude wins over include; an empty include list lets everything else through."""
    text = f"{entry.get('title') or ''}\n{entry.get('summary') or ''}\n{' '.join(entry.get('authors') or [])}".lower()
    if any(term in text for term in exclude):
        return False
    return not include or any(term in text for term in include)


def normalize_rsshub_route(feed_url: str) -> str:
    """`rsshub://<route>` with the route checked; raises Invalid for anything that could escape."""
    raw = feed_url.strip()
    route = raw[len(RSSHUB_SCHEME) :]
    decoded = unquote(route)
    if (
        not raw.lower().startswith(RSSHUB_SCHEME)
        or not _RSSHUB_ROUTE_RE.match(route)
        # One decode is all anyone gets: no `%25` left to turn into `..` on the far side.
        or any(bad in decoded for bad in ("..", "//", "\\", "@", ":", "%"))
        or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in decoded)
    ):
        raise Invalid("RSSHub 路由无效：只能是相对路径（如 rsshub://anthropic/news）")
    return RSSHUB_SCHEME + route


def _collapse_ws(text: str | None) -> str:
    return " ".join((text or "").split())


def _clean_summary(raw: str | None) -> str:
    if not raw:
        return ""
    stripped = _HTML_TAG_RE.sub(" ", html.unescape(raw))
    cleaned = _collapse_ws(stripped)
    if len(cleaned) > 8000:
        return cleaned[:7997].rstrip() + "..."
    return cleaned


def _parse_date(raw: str | None) -> tuple[str, float]:
    value = _collapse_ws(raw)
    if not value:
        return "", 0.0
    iso_candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.strftime("%Y-%m-%d"), dt_utc.timestamp()
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.strftime("%Y-%m-%d"), dt_utc.timestamp()
    except (TypeError, ValueError, OverflowError):
        return value[:32], 0.0


def _strip_arxiv_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id, flags=re.IGNORECASE)


def _extract_arxiv_and_doi(*texts: str | None) -> tuple[str | None, str | None]:
    arxiv_id: str | None = None
    doi: str | None = None
    for chunk in texts:
        if not chunk:
            continue
        if arxiv_id is None:
            m_ax = _ARXIV_ID_RE.search(chunk)
            if m_ax:
                arxiv_id = m_ax.group(1).removesuffix(".pdf")
        if doi is None:
            m_doi = _DOI_RE.search(chunk)
            if m_doi:
                doi = m_doi.group(1).rstrip(".,;)]")
    return arxiv_id, doi


def _check_safe_xml(raw_xml: str) -> None:
    if _UNSAFE_XML_RE.search(raw_xml):
        raise ValueError("安全边界拦截：拒绝解析包含实体或外部 DTD 的 XML 文档")


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(elem: ET.Element, *names: str) -> str:
    wanted = {name.lower() for name in names}
    for child in elem:
        if _local_tag(child.tag) in wanted:
            txt = "".join(child.itertext())
            if txt and txt.strip():
                return txt.strip()
    return ""


def _enrich_entry(raw: dict[str, Any]) -> dict[str, Any]:
    title = _collapse_ws(raw.get("title")) or "(无标题)"
    link = _collapse_ws(raw.get("link"))
    uid = _collapse_ws(raw.get("entry_uid")) or link or title
    summary = _clean_summary(raw.get("summary"))
    authors = [
        _collapse_ws(a)
        for a in (raw.get("authors") or [])
        if isinstance(a, str) and _collapse_ws(a)
    ][:16]
    published_at, published_ts = _parse_date(raw.get("published_at"))
    pdf_url = _collapse_ws(raw.get("pdf_url")) or None
    html_url = _collapse_ws(raw.get("html_url")) or None
    arxiv_id, doi = _extract_arxiv_and_doi(link, uid, pdf_url, html_url, summary)
    # A source that states the DOI is believed: read out of a link, an old one is cut at its "<".
    doi = _collapse_ws(raw.get("doi")) or doi
    if arxiv_id:
        html_url = html_url or f"https://arxiv.org/html/{arxiv_id}"
        pdf_url = pdf_url or f"https://arxiv.org/pdf/{arxiv_id}"
    raw_metrics = raw.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    return {
        "entry_uid": uid[:400],
        "title": title[:500],
        "link": link[:2048],
        "summary": summary,
        "authors": authors,
        "published_at": published_at,
        "published_ts": published_ts,
        "arxiv_id": arxiv_id,
        "doi": doi,
        "html_url": html_url,
        "pdf_url": pdf_url,
        "metrics": metrics,
    }


def _parse_json_feed(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"JSON Feed 解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("JSON Feed 根节点必须为对象")
    version = str(payload.get("version") or "")
    if "jsonfeed.org" not in version and not isinstance(payload.get("items"), list):
        raise ValueError("不支持的 JSON 订阅格式（非 JSON Feed）")

    feed_authors = [
        _collapse_ws(a.get("name"))
        for a in (payload.get("authors") or [])
        if isinstance(a, dict) and _collapse_ws(a.get("name"))
    ]
    if not feed_authors and isinstance(payload.get("author"), dict):
        single = _collapse_ws(payload["author"].get("name"))
        if single:
            feed_authors = [single]

    entries: list[dict[str, Any]] = []
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        item_authors = [
            _collapse_ws(a.get("name"))
            for a in (item.get("authors") or [])
            if isinstance(a, dict) and _collapse_ws(a.get("name"))
        ]
        if not item_authors and isinstance(item.get("author"), dict):
            single = _collapse_ws(item["author"].get("name"))
            if single:
                item_authors = [single]
        pdf_url: str | None = None
        for att in item.get("attachments") or []:
            if isinstance(att, dict) and "pdf" in str(att.get("mime_type") or "").lower():
                att_url = _collapse_ws(att.get("url"))
                if att_url:
                    pdf_url = att_url
                    break
        entries.append(
            _enrich_entry(
                {
                    "entry_uid": str(item.get("id") or item.get("url") or ""),
                    "title": str(item.get("title") or ""),
                    "link": str(item.get("url") or item.get("external_url") or ""),
                    "summary": str(
                        item.get("summary")
                        or item.get("content_text")
                        or item.get("content_html")
                        or ""
                    ),
                    "authors": item_authors or feed_authors,
                    "published_at": str(
                        item.get("date_published") or item.get("date_modified") or ""
                    ),
                    "pdf_url": pdf_url,
                }
            )
        )
    return {
        "title": _collapse_ws(str(payload.get("title") or "")),
        "site_url": _collapse_ws(str(payload.get("home_page_url") or "")),
        "entries": entries,
    }


def _parse_atom_feed(root: ET.Element) -> dict[str, Any]:
    title = _collapse_ws(_child_text(root, "title"))
    site_url = ""
    for link_el in root:
        if _local_tag(link_el.tag) != "link":
            continue
        rel = (link_el.attrib.get("rel") or "alternate").lower()
        href = _collapse_ws(link_el.attrib.get("href"))
        if href and (rel == "alternate" or not site_url):
            site_url = href
            if rel == "alternate":
                break

    entries: list[dict[str, Any]] = []
    for entry in root:
        if _local_tag(entry.tag) != "entry":
            continue
        link = ""
        pdf_url: str | None = None
        for link_el in entry:
            if _local_tag(link_el.tag) != "link":
                continue
            href = _collapse_ws(link_el.attrib.get("href"))
            if not href:
                continue
            rel = (link_el.attrib.get("rel") or "alternate").lower()
            ltype = (link_el.attrib.get("type") or "").lower()
            ltitle = (link_el.attrib.get("title") or "").lower()
            if "pdf" in ltype or ltitle == "pdf":
                pdf_url = href
            elif rel == "alternate" or not link:
                link = href
        authors: list[str] = []
        for author_el in entry:
            if _local_tag(author_el.tag) == "author":
                name = _collapse_ws(_child_text(author_el, "name") or "".join(author_el.itertext()))
                if name:
                    authors.append(name)
        entries.append(
            _enrich_entry(
                {
                    "entry_uid": _child_text(entry, "id") or link,
                    "title": _child_text(entry, "title"),
                    "link": link,
                    "summary": _child_text(entry, "summary", "content"),
                    "authors": authors,
                    "published_at": _child_text(entry, "published", "updated"),
                    "pdf_url": pdf_url,
                }
            )
        )
    return {"title": title, "site_url": site_url, "entries": entries}


def _parse_rss_xml(root: ET.Element) -> dict[str, Any]:
    channel = next((el for el in root if _local_tag(el.tag) == "channel"), None)
    if channel is None:
        channel = root.find(".//{*}channel")
    feed_title = _collapse_ws(_child_text(channel, "title")) if channel is not None else ""
    site_url = _collapse_ws(_child_text(channel, "link")) if channel is not None else ""

    items = [el for el in root.iter() if _local_tag(el.tag) == "item"]
    entries: list[dict[str, Any]] = []
    for item in items:
        link = _collapse_ws(_child_text(item, "link"))
        guid = _collapse_ws(_child_text(item, "guid")) or _collapse_ws(
            item.attrib.get(f"{{{_RDF_NS}}}about") or item.attrib.get("about")
        )
        pdf_url: str | None = None
        for child in item:
            if _local_tag(child.tag) == "enclosure":
                etype = (child.attrib.get("type") or "").lower()
                eurl = _collapse_ws(child.attrib.get("url"))
                if eurl and ("pdf" in etype or eurl.lower().endswith(".pdf")):
                    pdf_url = eurl
                    break
        authors: list[str] = []
        for child in item:
            if _local_tag(child.tag) in ("creator", "author"):
                raw_author = _clean_summary("".join(child.itertext()))
                for part in re.split(r"[,;]", raw_author):
                    cleaned = _collapse_ws(part)
                    if cleaned and "@" not in cleaned:
                        authors.append(cleaned)
        summary = _child_text(item, "description") or _child_text(item, "encoded", "summary")
        pub_raw = _child_text(item, "pubdate", "date", "published", "updated")
        entries.append(
            _enrich_entry(
                {
                    "entry_uid": guid or link,
                    "title": _child_text(item, "title"),
                    "link": link,
                    "summary": summary,
                    "authors": authors,
                    "published_at": pub_raw,
                    "pdf_url": pdf_url,
                }
            )
        )
    return {"title": feed_title, "site_url": site_url, "entries": entries}


def parse_feed_payload(raw_bytes: bytes, content_type: str = "") -> dict[str, Any]:
    """Parse RSS 2.0, RSS 1.0/RDF, Atom 1.0, or JSON Feed 1.0/1.1 safely without DTD/entities."""
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if not text:
        raise ValueError("订阅源返回为空内容")
    if "json" in content_type.lower() or text.startswith("{"):
        return _parse_json_feed(text)

    _check_safe_xml(text)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"订阅源 XML 解析失败：{exc}") from exc

    root_tag = _local_tag(root.tag)
    if root_tag == "feed" or root.tag == f"{{{_ATOM_NS}}}feed":
        return _parse_atom_feed(root)
    if root_tag in ("rss", "rdf"):
        return _parse_rss_xml(root)
    raise ValueError(f"暂不支持的订阅格式根节点：<{root_tag}>")


def parse_opml_feeds(opml_xml: str) -> list[dict[str, str]]:
    """Parse OPML 1.0/2.0 subscription outlines with strict XXE checks."""
    cleaned = opml_xml.lstrip("\ufeff \t\r\n")
    if not cleaned:
        raise ValueError("OPML 内容为空")
    _check_safe_xml(cleaned)
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise ValueError(f"OPML XML 解析失败：{exc}") from exc
    if _local_tag(root.tag) != "opml":
        raise ValueError("无效的 OPML 文件（缺少 <opml> 根节点）")

    body = next((el for el in root if _local_tag(el.tag) == "body"), None)
    if body is None:
        return []

    found: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def walk(node: ET.Element, category: str) -> None:
        for child in node:
            if _local_tag(child.tag) != "outline":
                continue
            xml_url = _collapse_ws(child.attrib.get("xmlUrl") or child.attrib.get("xmlurl"))
            label = _collapse_ws(child.attrib.get("title") or child.attrib.get("text"))
            html_url = _collapse_ws(child.attrib.get("htmlUrl") or child.attrib.get("htmlurl"))
            if xml_url:
                if xml_url not in seen_urls:
                    seen_urls.add(xml_url)
                    found.append(
                        {
                            "feed_url": xml_url,
                            "title": label or xml_url,
                            "site_url": html_url,
                            "category": category,
                        }
                    )
            next_category = category or label
            walk(child, next_category if not xml_url else category)

    walk(body, "")
    return found


def export_opml_xml(feeds: list[dict[str, Any]]) -> str:
    """Export subscribed RSS feeds as clean OPML 2.0 XML."""
    root = ET.Element("opml", {"version": "2.0"})
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = "Xuntu 科研订阅导出"
    body = ET.SubElement(root, "body")

    by_category: dict[str, list[dict[str, Any]]] = {}
    for feed in feeds:
        cat = str(feed.get("category") or "").strip()
        by_category.setdefault(cat, []).append(feed)

    for cat, items in by_category.items():
        parent: ET.Element
        if cat:
            parent = ET.SubElement(body, "outline", {"text": cat, "title": cat})
        else:
            parent = body
        for item in items:
            attrs = {
                "type": "rss",
                "text": str(item.get("title") or item["feed_url"]),
                "title": str(item.get("title") or item["feed_url"]),
                "xmlUrl": str(item["feed_url"]),
            }
            # An RSSHub feed's site address may be the (LAN) instance itself, so it stays home.
            if item.get("site_url") and not str(item["feed_url"]).startswith(RSSHUB_SCHEME):
                attrs["htmlUrl"] = str(item["site_url"])
            ET.SubElement(parent, "outline", attrs)

    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
