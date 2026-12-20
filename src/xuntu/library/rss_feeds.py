"""Two-tier RSS/Atom/JSON Feed & OPML service: separate feed inbox from curated papers."""

from __future__ import annotations

import email.utils
import html
import http.client
import inspect
import json
import logging
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import unquote, urljoin, urlsplit

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.errors import Conflict, DomainError, Invalid, NotFound, TooLarge, Unavailable
from xuntu.core.limits import MAX_PDF_BYTES
from xuntu.library.metadata_extractor import extract_local_identifiers
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.paper_store import PaperImportError, PaperStore, PDFTooLarge
from xuntu.library.rss_adapters import (
    SourceKind,
    adapter_default_title,
    detect_source_kind,
    parse_adapter_payload,
    resolve_adapter_fetch_urls,
)
from xuntu.library.scholarly_sources import with_openalex_key
from xuntu.library.topic_recommend import recommend, search_text, topic_params
from xuntu.parsing.web_import_worker import absolutize_markdown_urls
from xuntu.parsing.web_snapshot import (
    SSRFBlockedError,
    WebSnapshotError,
    build_pinned_opener,
    decompress_bounded,
    fetch_safe_url,
    validate_public_url,
    validate_public_url_target,
)
from xuntu.reader.web_reader import normalize_exact_url

logger = logging.getLogger(__name__)

RSS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rss_feeds (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    feed_url TEXT NOT NULL UNIQUE,
    site_url TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL DEFAULT 'rss',
    refresh_interval_minutes INTEGER NOT NULL DEFAULT 0,
    next_refresh_at REAL,
    config_updated_at REAL,
    etag TEXT NOT NULL DEFAULT '',
    last_modified TEXT NOT NULL DEFAULT '',
    last_checked_at REAL,
    last_error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS rss_entries (
    id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL REFERENCES rss_feeds(id) ON DELETE CASCADE,
    entry_uid TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    authors_json TEXT NOT NULL DEFAULT '[]',
    published_at TEXT NOT NULL DEFAULT '',
    published_ts REAL NOT NULL DEFAULT 0,
    arxiv_id TEXT,
    doi TEXT,
    html_url TEXT,
    pdf_url TEXT,
    is_read INTEGER NOT NULL DEFAULT 0,
    is_starred INTEGER NOT NULL DEFAULT 0,
    saved_paper_id TEXT,
    saved_web_job_id TEXT,
    last_seen_at REAL,
    curated_at REAL,
    follow_up_at REAL,
    follow_up_note TEXT NOT NULL DEFAULT '',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    UNIQUE (feed_id, entry_uid)
);

CREATE INDEX IF NOT EXISTS idx_rss_entries_feed_pub
    ON rss_entries(feed_id, published_ts DESC, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_rss_entries_unread_pub
    ON rss_entries(is_read, published_ts DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS rss_scheduler_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 1,
    default_interval_minutes INTEGER NOT NULL DEFAULT 360,
    last_run_at REAL,
    last_run_added INTEGER NOT NULL DEFAULT 0,
    last_run_errors INTEGER NOT NULL DEFAULT 0,
    configured_at REAL NOT NULL
);
"""

MAX_FEED_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 5
FEED_TIMEOUT_SECONDS = 15
FEED_USER_AGENT = "xuntu-rss-reader/0.2 (+local-research-workbench)"
DEFAULT_INTERVAL_MINUTES = 360
MAX_UNCURATED_ENTRIES_PER_FEED = 500
UNCURATED_RETENTION_DAYS = 30
MAX_KEYWORDS_CHARS = 500
MAX_KEYWORD_TERMS = 20
MAX_KEYWORD_LEN = 64
# Discovery: one request for the page plus at most this many guessed feed paths.
DISCOVERY_PROBE_PATHS = ("/feed.xml", "/rss.xml", "/atom.xml", "/feed")
DISCOVERY_MAX_BYTES = 2 * 1024 * 1024
DISCOVERY_TIMEOUT_SECONDS = 8
RSSHUB_SCHEME = "rsshub://"
# A route is a relative path plus query on the configured RSSHub host, nothing that could
# climb out of it or name another host.
_RSSHUB_ROUTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~\-/%+,=&?]*$")

_FEED_LOCKS_GUARD = threading.Lock()
_FEED_REFRESH_LOCKS: dict[str, threading.Lock] = {}


def _get_feed_lock(feed_id: str) -> threading.Lock:
    with _FEED_LOCKS_GUARD:
        if len(_FEED_REFRESH_LOCKS) > 512:
            idle = [k for k, lk in _FEED_REFRESH_LOCKS.items() if not lk.locked()]
            for k in idle[: len(_FEED_REFRESH_LOCKS) - 256]:
                _FEED_REFRESH_LOCKS.pop(k, None)
        lock = _FEED_REFRESH_LOCKS.get(feed_id)
        if lock is None:
            lock = threading.Lock()
            _FEED_REFRESH_LOCKS[feed_id] = lock
        return lock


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


def _validate_feed_interval(value: int) -> int:
    if value in (-1, 0) or (15 <= value <= 10080):
        return value
    raise Invalid("定时搜集间隔须为 15–10080 分钟，或设为 0（跟随全局）/ -1（仅手动）")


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


def rsshub_base_url(db: sqlite3.Connection) -> str:
    """The RSSHub instance the user set on this machine; never taken from a feed, OPML or 寻之."""
    if not table_exists(db, "application_settings"):
        return ""
    row = db.execute("SELECT value FROM application_settings WHERE id = 1").fetchone()
    try:
        values = json.loads(row[0]) if row is not None else {}
    except ValueError:
        return ""
    return str(values.get("rsshub_base_url") or "").strip().rstrip("/")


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


def resolve_rsshub_url(feed_url: str, base: str) -> str:
    """The HTTP address of an `rsshub://` route on the configured instance, same host and port."""
    route = normalize_rsshub_route(feed_url)[len(RSSHUB_SCHEME) :]
    if not base:
        raise Invalid("尚未设置 RSSHub 实例地址：请先在订阅源管理里填写，再订阅 rsshub:// 路由")
    url = f"{base.rstrip('/')}/{route}"
    if not _within_base(url, base):
        raise Invalid("RSSHub 路由无效：不能切换到其他主机")
    return url


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        port = -1
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def _within_base(url: str, base: str) -> bool:
    """Same origin, no userinfo, and under the base path when the instance is mounted on one."""
    parts = urlsplit(url)
    prefix = urlsplit(base).path.rstrip("/")
    # Judge the path as a proxy in front of the instance would see it once decoded.
    path = unquote(parts.path)
    return (
        _origin(url) == _origin(base)
        and "@" not in parts.netloc
        and ".." not in path
        and "\\" not in path
        and (not prefix or path == prefix or path.startswith(prefix + "/"))
    )


def validate_feed_url(connect: Callable[[], sqlite3.Connection], feed_url: str) -> str:
    """A public http(s) URL, or an `rsshub://` route when this machine has an RSSHub instance."""
    if feed_url.strip().lower().startswith(RSSHUB_SCHEME):
        clean = normalize_rsshub_route(feed_url)
        with closing(connect()) as db:
            resolve_rsshub_url(clean, rsshub_base_url(db))
        return clean
    try:
        return validate_public_url(feed_url)
    except (SSRFBlockedError, WebSnapshotError, ValueError) as exc:
        raise Invalid(str(exc)) from exc


class SubscribeFeedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feed_url: str = Field(min_length=8, max_length=2048)
    title: str = Field(default="", max_length=200)
    category: str = Field(default="", max_length=120)
    refresh_interval_minutes: int = Field(default=0, ge=-1, le=10080)
    fetch_now: bool = True
    include_keywords: str = Field(default="", max_length=MAX_KEYWORDS_CHARS)
    exclude_keywords: str = Field(default="", max_length=MAX_KEYWORDS_CHARS)


class UpdateFeedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=120)
    refresh_interval_minutes: int | None = Field(default=None, ge=-1, le=10080)
    include_keywords: str | None = Field(default=None, max_length=MAX_KEYWORDS_CHARS)
    exclude_keywords: str | None = Field(default=None, max_length=MAX_KEYWORDS_CHARS)


class DiscoverFeedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=2048)


class FilterPreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_keywords: str = Field(default="", max_length=MAX_KEYWORDS_CHARS)
    exclude_keywords: str = Field(default="", max_length=MAX_KEYWORDS_CHARS)


class UpdateSchedulerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    default_interval_minutes: int | None = Field(default=None, ge=15, le=10080)


class RunSchedulerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force_all: bool = False


class UpdateEntryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_read: bool | None = None
    is_starred: bool | None = None
    follow_up_at: float | None = Field(default=None, ge=0)
    clear_follow_up: bool = False
    follow_up_note: str | None = Field(default=None, max_length=400)


class BatchEntriesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_ids: list[str] = Field(min_length=1, max_length=200)
    action: Literal[
        "mark_read", "mark_unread", "star", "unstar", "set_follow_up", "clear_follow_up"
    ]
    follow_up_at: float | None = Field(default=None, ge=0)
    follow_up_note: str | None = Field(default=None, max_length=400)


class MarkAllReadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feed_id: str | None = Field(default=None, max_length=120)


class OpmlImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opml_xml: str = Field(min_length=10, max_length=2 * 1024 * 1024)
    fetch_now: bool = False


class SaveEntryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "arxiv_html", "pdf", "web", "github_repo"] = "auto"


def _ensure_column(db: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {str(row[1]) for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def ensure_rss_schema(db: sqlite3.Connection) -> None:
    was_in_tx = db.in_transaction
    db.executescript(RSS_SCHEMA_SQL)
    _ensure_column(db, "rss_feeds", "source_kind", "TEXT NOT NULL DEFAULT 'rss'")
    _ensure_column(db, "rss_feeds", "refresh_interval_minutes", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(db, "rss_feeds", "next_refresh_at", "REAL")
    _ensure_column(db, "rss_feeds", "config_updated_at", "REAL")
    # Who cites whom among a recommendation source's entries and its collection, as last fetched.
    _ensure_column(db, "rss_feeds", "map_json", "TEXT")
    _ensure_column(db, "rss_feeds", "include_keywords", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(db, "rss_feeds", "exclude_keywords", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(db, "rss_entries", "last_seen_at", "REAL")
    _ensure_column(db, "rss_entries", "curated_at", "REAL")
    _ensure_column(db, "rss_entries", "follow_up_at", "REAL")
    _ensure_column(db, "rss_entries", "follow_up_note", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(db, "rss_entries", "metrics_json", "TEXT NOT NULL DEFAULT '{}'")
    # The model card / README as fetched, kept so a later upstream edit or deletion loses nothing.
    _ensure_column(db, "rss_entries", "detail_md", "TEXT")
    _ensure_column(db, "rss_entries", "detail_fetched_at", "REAL")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_rss_entries_followup ON rss_entries(follow_up_at) WHERE follow_up_at IS NOT NULL"
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_rss_entries_created ON rss_entries(created_at DESC)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_rss_entries_saved_paper ON rss_entries(saved_paper_id) WHERE saved_paper_id IS NOT NULL"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_rss_entries_web_job ON rss_entries(saved_web_job_id) WHERE saved_web_job_id IS NOT NULL"
    )
    db.execute(
        """
        INSERT OR IGNORE INTO rss_scheduler_state (
            id, enabled, default_interval_minutes, last_run_at, last_run_added, last_run_errors, configured_at
        ) VALUES (1, 1, ?, NULL, 0, 0, 0.0)
        """,
        (DEFAULT_INTERVAL_MINUTES,),
    )
    for old_url, new_url in (
        (
            "https://huggingface.co/api/models?sort=trending&limit=30",
            "https://huggingface.co/api/models?sort=trendingScore&limit=30",
        ),
        (
            "https://huggingface.co/api/spaces?sort=trending&limit=30",
            "https://huggingface.co/api/spaces?sort=trendingScore&limit=30",
        ),
    ):
        db.execute(
            """
            UPDATE rss_feeds
            SET feed_url = ?, last_error = NULL
            WHERE feed_url = ?
              AND NOT EXISTS (SELECT 1 FROM rss_feeds f2 WHERE f2.feed_url = ?)
            """,
            (new_url, old_url, new_url),
        )
    if not was_in_tx and db.in_transaction:
        db.commit()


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


class FeedFetchError(ValueError):
    """A source that answered with an HTTP error (`status`), or could not be reached (None)."""

    def __init__(
        self, message: str, *, status: int | None = None, retry_after: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        # The same request may work after this many seconds; None: there is no use in asking again.
        self.retry_after: int | None = None
        if status is None or status == 429:
            self.retry_after = int(retry_after) if retry_after and retry_after.isdigit() else 2


def fetch_rss_conditional(
    url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    max_bytes: int = MAX_FEED_BYTES,
    timeout: int = FEED_TIMEOUT_SECONDS,
    trusted_base: str = "",
    max_redirects: int = MAX_REDIRECTS,
    hops: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch a public RSS/Atom/JSON/Trending resource safely with SSRF checks, IP pinning, and conditional headers.

    `trusted_base` is the user's own RSSHub instance: hops on its exact origin skip the public-IP
    check (it may sit on the LAN), every hop anywhere else is validated as usual.
    """

    def target(next_url: str) -> tuple[str, str, list[str], bool]:
        if trusted_base and _within_base(next_url, trusted_base):
            return next_url, urlsplit(next_url).hostname or "", [], False
        return validate_public_url_target(next_url)

    current, hostname, validated_ips, used_fake_ip = target(url)
    for _ in range(max_redirects + 1):
        pinned_ip = None if used_fake_ip else (validated_ips[0] if validated_ips else None)
        opener = build_pinned_opener(hostname, pinned_ip)
        headers = {
            "User-Agent": FEED_USER_AGENT,
            "Accept": (
                "application/rss+xml,application/atom+xml,application/feed+json,"
                "application/json,text/html,application/xhtml+xml,application/xml,text/xml;q=0.9,*/*;q=0.5"
            ),
            "Accept-Encoding": "gzip",
        }
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        req = urllib.request.Request(current, headers=headers)
        if hops is not None:
            hops.append(current)
        try:
            with opener.open(req, timeout=timeout) as resp:
                content_type = resp.headers.get("Content-Type", "application/xml")
                resp_etag = _collapse_ws(resp.headers.get("ETag")) or etag
                resp_lm = _collapse_ws(resp.headers.get("Last-Modified")) or last_modified
                declared = resp.headers.get("Content-Length")
                if declared is not None:
                    try:
                        if int(declared) > max_bytes:
                            raise ValueError("订阅源内容体积超过 4 MB 限制")
                    except ValueError as exc:
                        if "体积超过" in str(exc):
                            raise
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("订阅源内容体积超过 4 MB 限制")
                    chunks.append(chunk)
                encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
                data = decompress_bounded(
                    b"".join(chunks),
                    encoding,
                    max_bytes=max_bytes,
                    error_cls=ValueError,
                    label="订阅源",
                )
                return {
                    "not_modified": False,
                    "final_url": current,
                    "content_type": content_type,
                    "etag": resp_etag,
                    "last_modified": resp_lm,
                    "body": data,
                }
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                return {
                    "not_modified": True,
                    "final_url": current,
                    "content_type": "",
                    "etag": _collapse_ws(exc.headers.get("ETag")) or etag,
                    "last_modified": _collapse_ws(exc.headers.get("Last-Modified"))
                    or last_modified,
                    "body": b"",
                }
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise ValueError("订阅源重定向缺少 Location 头") from exc
                current, hostname, validated_ips, used_fake_ip = target(urljoin(current, location))
                continue
            reason = "，请求过于频繁或当日免费额度已用完" if exc.code == 429 else ""
            raise FeedFetchError(
                f"拉取订阅源失败（HTTP {exc.code}{reason}）",
                status=exc.code,
                retry_after=exc.headers.get("Retry-After"),
            ) from exc
        except urllib.error.URLError as exc:
            raise FeedFetchError(f"无法连接订阅源：{exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            # urllib leaves timeouts and dropped connections during the response unwrapped.
            raise FeedFetchError(f"无法连接订阅源：{exc or type(exc).__name__}") from exc
    raise ValueError("订阅源重定向次数过多，已中止拉取")


def _scheduler_row(db: sqlite3.Connection) -> sqlite3.Row:
    row = db.execute("SELECT * FROM rss_scheduler_state WHERE id = 1").fetchone()
    assert row is not None
    return row


def _compute_next_refresh(
    feed_row: sqlite3.Row | dict[str, Any], sched_row: sqlite3.Row
) -> float | None:
    interval = int(feed_row["refresh_interval_minutes"] or 0)
    if interval == -1 or not bool(sched_row["enabled"]):
        return None
    effective = (
        interval
        if interval > 0
        else int(sched_row["default_interval_minutes"] or DEFAULT_INTERVAL_MINUTES)
    )
    last_checked = feed_row["last_checked_at"]
    base = float(last_checked if last_checked is not None else feed_row["created_at"])
    return base + max(15, effective) * 60.0


def _serialize_scheduler(sched_row: sqlite3.Row, next_due_at: float | None) -> dict[str, Any]:
    return {
        "enabled": bool(sched_row["enabled"]),
        "default_interval_minutes": int(
            sched_row["default_interval_minutes"] or DEFAULT_INTERVAL_MINUTES
        ),
        "last_run_at": float(sched_row["last_run_at"])
        if sched_row["last_run_at"] is not None
        else None,
        "last_run_added": int(sched_row["last_run_added"] or 0),
        "last_run_errors": int(sched_row["last_run_errors"] or 0),
        "configured_at": float(sched_row["configured_at"]),
        "next_due_at": next_due_at,
    }


def _row_to_feed(row: sqlite3.Row, sched_row: sqlite3.Row | None = None) -> dict[str, Any]:
    feed_url = str(row["feed_url"])
    keys = set(row.keys())
    source_kind = (
        str(row["source_kind"])
        if "source_kind" in keys and row["source_kind"]
        else detect_source_kind(feed_url)
    )
    refresh_interval = (
        int(row["refresh_interval_minutes"] or 0) if "refresh_interval_minutes" in keys else 0
    )
    if sched_row is not None:
        next_refresh_at = _compute_next_refresh(row, sched_row)
    elif "next_refresh_at" in keys and row["next_refresh_at"] is not None:
        next_refresh_at = float(row["next_refresh_at"])
    else:
        next_refresh_at = None
    config_updated_at = (
        float(row["config_updated_at"])
        if "config_updated_at" in keys and row["config_updated_at"] is not None
        else float(row["created_at"])
    )
    return {
        "id": str(row["id"]),
        "title": str(row["title"]),
        "feed_url": feed_url,
        "site_url": str(row["site_url"] or ""),
        "category": str(row["category"] or ""),
        "source_kind": source_kind,
        "refresh_interval_minutes": refresh_interval,
        "next_refresh_at": next_refresh_at,
        "config_updated_at": config_updated_at,
        "etag": str(row["etag"] or ""),
        "last_modified": str(row["last_modified"] or ""),
        "last_checked_at": float(row["last_checked_at"])
        if row["last_checked_at"] is not None
        else None,
        "last_error": str(row["last_error"]) if row["last_error"] else None,
        "include_keywords": str(row["include_keywords"] or "")
        if "include_keywords" in keys
        else "",
        "exclude_keywords": str(row["exclude_keywords"] or "")
        if "exclude_keywords" in keys
        else "",
        "unread_count": int(row["unread_count"] or 0) if "unread_count" in keys else 0,
        "total_count": int(row["total_count"] or 0) if "total_count" in keys else 0,
        "curated_count": int(row["curated_count"] or 0) if "curated_count" in keys else 0,
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def list_feeds(connect: Callable[[], sqlite3.Connection]) -> dict[str, Any]:
    now = time.time()
    with closing(connect()) as db:
        ensure_rss_schema(db)
        sched_row = _scheduler_row(db)
        has_papers = table_exists(db, "papers")
        saved_expr = (
            "(saved_paper_id IS NOT NULL AND EXISTS (SELECT 1 FROM papers p WHERE p.id = rss_entries.saved_paper_id)) OR saved_web_job_id IS NOT NULL"
            if has_papers
            else "saved_paper_id IS NOT NULL OR saved_web_job_id IS NOT NULL"
        )
        rows = db.execute(
            """
            SELECT
                f.*,
                COALESCE(SUM(CASE WHEN e.is_read = 0 THEN 1 ELSE 0 END), 0) AS unread_count,
                COALESCE(SUM(CASE WHEN e.is_starred = 1 OR e.follow_up_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS curated_count,
                COUNT(e.id) AS total_count
            FROM rss_feeds f
            LEFT JOIN rss_entries e ON e.feed_id = f.id
            GROUP BY f.id
            ORDER BY f.category, f.title, f.created_at
            """
        ).fetchall()
        counts_row = db.execute(
            f"""
            SELECT
                COUNT(*) AS total_entries,
                COALESCE(SUM(CASE WHEN is_starred = 1 THEN 1 ELSE 0 END), 0) AS starred_count,
                COALESCE(SUM(CASE WHEN {saved_expr} THEN 1 ELSE 0 END), 0) AS saved_count,
                COALESCE(SUM(CASE WHEN follow_up_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS pending_follow_up_count,
                COALESCE(SUM(CASE WHEN follow_up_at IS NOT NULL AND follow_up_at <= ? THEN 1 ELSE 0 END), 0) AS due_follow_up_count
            FROM rss_entries
            """,
            (now,),
        ).fetchone()
    feeds = [_row_to_feed(row, sched_row) for row in rows]
    due_candidates = [
        float(f["next_refresh_at"]) for f in feeds if f["next_refresh_at"] is not None
    ]
    next_due_at = min(due_candidates) if due_candidates else None
    return {
        "feeds": feeds,
        "total_unread": sum(item["unread_count"] for item in feeds),
        "starred_count": int(counts_row["starred_count"] or 0) if counts_row else 0,
        "saved_count": int(counts_row["saved_count"] or 0) if counts_row else 0,
        "total_entries": int(counts_row["total_entries"] or 0) if counts_row else 0,
        "pending_follow_up_count": int(counts_row["pending_follow_up_count"] or 0)
        if counts_row
        else 0,
        "due_follow_up_count": int(counts_row["due_follow_up_count"] or 0) if counts_row else 0,
        "scheduler": _serialize_scheduler(sched_row, next_due_at),
    }


def _library_lookup_maps(
    db: sqlite3.Connection,
) -> tuple[set[str], dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    existing_ids: set[str] = set()
    url_to_id: dict[str, str] = {}
    arxiv_to_id: dict[str, str] = {}
    doi_to_id: dict[str, str] = {}
    title_to_id: dict[str, str] = {}
    if not table_exists(db, "papers"):
        return existing_ids, url_to_id, arxiv_to_id, doi_to_id, title_to_id
    for row in db.execute("SELECT payload FROM papers"):
        try:
            paper = json.loads(row["payload"])
        except ValueError:
            continue
        pid = str(paper.get("id") or "")
        if not pid:
            continue
        existing_ids.add(pid)
        origin = str(paper.get("origin_url") or "").strip()
        if origin:
            url_to_id.setdefault(normalize_exact_url(origin), pid)
        aid = str(paper.get("arxiv_id") or "").strip()
        if not aid and origin:
            extracted_aid, _ = _extract_arxiv_and_doi(origin)
            aid = extracted_aid or ""
        if aid:
            arxiv_to_id.setdefault(_strip_arxiv_version(aid.lower()), pid)
        doi = str(paper.get("doi") or "").strip().lower()
        if doi:
            doi_to_id.setdefault(doi, pid)
        title = _collapse_ws(paper.get("title")).lower()
        if title:
            title_to_id.setdefault(title, pid)
    return existing_ids, url_to_id, arxiv_to_id, doi_to_id, title_to_id


def _is_link_only(link: str | None, source_kind: str, *, has_paper_source: bool) -> bool:
    """Repo / model pages are living objects, not articles: bookmark the link, never HTML-snapshot."""
    if has_paper_source:
        return False
    if source_kind in {"github_trending", "github_org", "hf_models"}:
        return True
    return (urlsplit(link or "").hostname or "").lower() in {"github.com", "www.github.com"}


def _row_to_entry(
    row: sqlite3.Row,
    lookup: tuple[set[str], dict[str, str], dict[str, str], dict[str, str], dict[str, str]],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    ref_now = now if now is not None else time.time()
    keys = set(row.keys())
    existing_ids, url_to_id, arxiv_to_id, doi_to_id, title_to_id = lookup
    saved_pid = str(row["saved_paper_id"]) if row["saved_paper_id"] else None
    matched_id: str | None = saved_pid if saved_pid and saved_pid in existing_ids else None
    if matched_id is None and row["arxiv_id"]:
        matched_id = arxiv_to_id.get(_strip_arxiv_version(str(row["arxiv_id"]).lower()))
    if matched_id is None and row["doi"]:
        matched_id = doi_to_id.get(str(row["doi"]).lower())
    if matched_id is None:
        for cand in (row["html_url"], row["link"], row["pdf_url"]):
            if cand:
                matched_id = url_to_id.get(normalize_exact_url(str(cand)))
                if matched_id:
                    break
    if matched_id is None:
        matched_id = title_to_id.get(_collapse_ws(row["title"]).lower())

    try:
        authors = json.loads(row["authors_json"] or "[]")
    except ValueError:
        authors = []
    try:
        raw_metrics = json.loads(row["metrics_json"] or "{}") if "metrics_json" in keys else {}
        metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    except ValueError:
        metrics = {}
    follow_up_at = (
        float(row["follow_up_at"])
        if "follow_up_at" in keys and row["follow_up_at"] is not None
        else None
    )
    last_seen_at = (
        float(row["last_seen_at"])
        if "last_seen_at" in keys and row["last_seen_at"] is not None
        else float(row["created_at"])
    )
    curated_at = (
        float(row["curated_at"]) if "curated_at" in keys and row["curated_at"] is not None else None
    )
    follow_up_note = str(row["follow_up_note"] or "") if "follow_up_note" in keys else ""
    source_kind = (
        str(row["feed_source_kind"] or "rss")
        if "feed_source_kind" in keys and row["feed_source_kind"]
        else "rss"
    )
    return {
        "id": str(row["id"]),
        "feed_id": str(row["feed_id"]),
        "feed_title": str(row["feed_title"] or ""),
        "feed_category": str(row["feed_category"] or ""),
        "source_kind": source_kind,
        "entry_uid": str(row["entry_uid"]),
        "title": str(row["title"]),
        "link": str(row["link"] or ""),
        "summary": str(row["summary"] or ""),
        "authors": authors if isinstance(authors, list) else [],
        "published_at": str(row["published_at"] or ""),
        "published_ts": float(row["published_ts"] or 0.0),
        "arxiv_id": str(row["arxiv_id"]) if row["arxiv_id"] else None,
        "doi": str(row["doi"]) if row["doi"] else None,
        "html_url": str(row["html_url"]) if row["html_url"] else None,
        "pdf_url": str(row["pdf_url"]) if row["pdf_url"] else None,
        "is_read": bool(row["is_read"]),
        "is_starred": bool(row["is_starred"]),
        "saved_paper_id": saved_pid if saved_pid and saved_pid in existing_ids else None,
        "saved_web_job_id": str(row["saved_web_job_id"]) if row["saved_web_job_id"] else None,
        "already_in_library": matched_id is not None,
        "library_paper_id": matched_id,
        "can_detail": bool(_card_sources(str(row["link"] or ""))),
        "has_detail": bool("detail_fetched_at" in keys and row["detail_fetched_at"]),
        "link_only": _is_link_only(
            row["link"],
            source_kind,
            has_paper_source=bool(row["arxiv_id"] or row["pdf_url"] or row["html_url"]),
        ),
        "created_at": float(row["created_at"]),
        "last_seen_at": last_seen_at,
        "curated_at": curated_at,
        "follow_up_at": follow_up_at,
        "follow_up_due": bool(follow_up_at is not None and follow_up_at <= ref_now),
        "follow_up_note": follow_up_note,
        "metrics": metrics,
    }


def list_entries(
    connect: Callable[[], sqlite3.Connection],
    *,
    feed_id: str | None = None,
    category: str | None = None,
    view: Literal["unread", "follow_up", "follow_up_due", "starred", "saved", "all"] | None = None,
    unread_only: bool = False,
    starred_only: bool = False,
    sort: Literal[
        "ingested_desc", "source_desc", "follow_up_asc", "curated_desc", "hot_desc"
    ] = "source_desc",
    query: str = "",
    limit: int = 60,
    offset: int = 0,
) -> dict[str, Any]:
    now = time.time()
    clauses: list[str] = []
    params: list[Any] = []
    if feed_id:
        clauses.append("e.feed_id = ?")
        params.append(feed_id)
    if category is not None and category != "":
        if category == "__uncategorized__":
            clauses.append("COALESCE(f.category, '') = ''")
        else:
            clauses.append("f.category = ?")
            params.append(category)

    if view == "unread" or (view is None and unread_only):
        clauses.append("e.is_read = 0")
    elif view == "follow_up":
        clauses.append("e.follow_up_at IS NOT NULL")
    elif view == "follow_up_due":
        clauses.append("e.follow_up_at IS NOT NULL AND e.follow_up_at <= ?")
        params.append(now)
    elif view == "starred" or (view is None and starred_only):
        clauses.append("e.is_starred = 1")
    elif view == "saved":
        clauses.append("__VIEW_SAVED__")

    needle = _collapse_ws(query).lower()
    if needle:
        clauses.append(
            "(LOWER(e.title) LIKE ? OR LOWER(e.summary) LIKE ? OR LOWER(e.authors_json) LIKE ? OR LOWER(f.title) LIKE ?)"
        )
        like = f"%{needle}%"
        params.extend([like, like, like, like])

    order_map = {
        "ingested_desc": "e.created_at DESC, COALESCE(NULLIF(e.published_ts, 0), e.created_at) DESC",
        "source_desc": "COALESCE(NULLIF(e.published_ts, 0), e.created_at) DESC, e.created_at DESC",
        "follow_up_asc": "(CASE WHEN e.follow_up_at IS NULL THEN 1 ELSE 0 END) ASC, COALESCE(e.follow_up_at, 0) ASC, e.created_at DESC",
        "curated_desc": "COALESCE(e.curated_at, e.created_at) DESC, e.created_at DESC",
        "hot_desc": (
            "CAST(COALESCE("
            "json_extract(e.metrics_json, '$.score'), "
            "json_extract(e.metrics_json, '$.upvotes'), "
            "json_extract(e.metrics_json, '$.period_stars'), "
            "json_extract(e.metrics_json, '$.trending_score'), "
            "json_extract(e.metrics_json, '$.likes'), "
            "0) AS INTEGER) DESC, e.created_at DESC"
        ),
    }
    order_sql = order_map.get(sort, order_map["source_desc"])

    bounded_limit = max(1, min(limit, 200))
    bounded_offset = max(0, offset)

    with closing(connect()) as db:
        ensure_rss_schema(db)
        if view == "saved":
            saved_clause = (
                "((e.saved_paper_id IS NOT NULL AND EXISTS (SELECT 1 FROM papers p WHERE p.id = e.saved_paper_id)) OR e.saved_web_job_id IS NOT NULL)"
                if table_exists(db, "papers")
                else "(e.saved_paper_id IS NOT NULL OR e.saved_web_job_id IS NOT NULL)"
            )
            clauses = [saved_clause if c == "__VIEW_SAVED__" else c for c in clauses]
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lookup = _library_lookup_maps(db)
        total = int(
            db.execute(
                f"""
                SELECT COUNT(*)
                FROM rss_entries e
                JOIN rss_feeds f ON f.id = e.feed_id
                {where_sql}
                """,
                params,
            ).fetchone()[0]
        )
        rows = db.execute(
            f"""
            SELECT e.*, f.title AS feed_title, f.category AS feed_category, f.source_kind AS feed_source_kind
            FROM rss_entries e
            JOIN rss_feeds f ON f.id = e.feed_id
            {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, bounded_limit, bounded_offset],
        ).fetchall()
    return {
        "total": total,
        "items": [_row_to_entry(row, lookup, now=now) for row in rows],
    }


def _prune_uncurated_entries_in_tx(db: sqlite3.Connection, feed_id: str, now: float) -> int:
    """Prune old read, unstarred, non-saved, non-follow-up entries to bound per-feed growth."""
    cutoff = now - UNCURATED_RETENTION_DAYS * 86400.0
    cur_old = db.execute(
        """
        DELETE FROM rss_entries
        WHERE feed_id = ?
          AND is_read = 1
          AND is_starred = 0
          AND follow_up_at IS NULL
          AND saved_paper_id IS NULL
          AND saved_web_job_id IS NULL
          AND COALESCE(last_seen_at, created_at) < ?
        """,
        (feed_id, cutoff),
    )
    deleted = int(cur_old.rowcount or 0)
    cur_cap = db.execute(
        """
        DELETE FROM rss_entries
        WHERE id IN (
            SELECT id FROM rss_entries
            WHERE feed_id = ?
              AND is_read = 1
              AND is_starred = 0
              AND follow_up_at IS NULL
              AND saved_paper_id IS NULL
              AND saved_web_job_id IS NULL
            ORDER BY COALESCE(last_seen_at, created_at) DESC, created_at DESC
            LIMIT -1 OFFSET ?
        )
        """,
        (feed_id, MAX_UNCURATED_ENTRIES_PER_FEED),
    )
    deleted += int(cur_cap.rowcount or 0)
    return deleted


def _get_openalex(url: str) -> dict[str, Any]:
    """One OpenAlex answer. A refresh asks seven times in a row, so one drop must not lose it all."""
    attempt = 1
    while True:
        try:
            body = fetch_rss_conditional(with_openalex_key(url), timeout=40)["body"]
            break
        except FeedFetchError as exc:
            if exc.status == 401:
                raise ValueError("OpenAlex 不认这个 API Key，请检查或清空后重试") from exc
            # Searches without a key are throttled for seconds; a spent daily budget names hours.
            if exc.retry_after is None or exc.retry_after > 30 or attempt == 4:
                raise
            time.sleep(exc.retry_after * attempt)
            attempt += 1
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise ValueError("OpenAlex 返回了无法识别的内容")
    return payload


def _recommend_for_collection(
    connect: Callable[[], sqlite3.Connection], feed_url: str, *, now: float
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    collection_id, keywords = topic_params(feed_url)
    with closing(connect()) as db:
        if _collection_name(db, collection_id) is None:
            raise ValueError("这个推荐源对应的分类已不存在，可退订后为新的分类重新订阅")
        papers = [
            json.loads(row["payload"])
            for row in db.execute(
                """
                SELECT payload FROM papers WHERE id IN (
                    SELECT paper_id FROM local_memberships WHERE collection_id = ?
                    UNION
                    SELECT p.paper_id FROM paper_zotero_sources p
                    JOIN zotero_memberships z
                      ON p.source_id = z.source_id AND p.attachment_id = z.attachment_id
                    WHERE z.collection_id = ?
                )
                """,
                (collection_id, collection_id),
            )
        ]
        _ids, _urls, arxiv_to_id, doi_to_id, title_to_id = _library_lookup_maps(db)
    papers.sort(key=lambda paper: float(paper.get("created_at") or 0), reverse=True)

    def in_library(work: dict[str, Any]) -> bool:
        doi = str(work.get("doi") or "").lower().removeprefix("https://doi.org/")
        return (
            doi in doi_to_id
            or doi.removeprefix("10.48550/arxiv.") in arxiv_to_id
            or _collapse_ws(work.get("title")).lower() in title_to_id
        )

    entries, network = recommend(
        papers, keywords, in_library=in_library, get=_get_openalex, now=now
    )
    return [_enrich_entry(entry) for entry in entries], network


def feed_map(connect: Callable[[], sqlite3.Connection], feed_id: str) -> dict[str, Any]:
    """The citation map of a recommendation source, with the entries its nodes stand for."""
    with closing(connect()) as db:
        ensure_rss_schema(db)
        feed = db.execute("SELECT map_json FROM rss_feeds WHERE id = ?", (feed_id,)).fetchone()
        if feed is None:
            raise NotFound("订阅源不存在")
        if not feed["map_json"]:
            raise NotFound("这个源还没有脉络图，刷新一次后生成")
        # `left_out` came later than the first maps kept.
        network = {"left_out": 0, **json.loads(feed["map_json"])}
        uids = [node["uid"] for node in network["nodes"]]
        rows = db.execute(
            f"""
            SELECT e.*, f.title AS feed_title, f.category AS feed_category, f.source_kind AS feed_source_kind
            FROM rss_entries e JOIN rss_feeds f ON f.id = e.feed_id
            WHERE e.feed_id = ? AND e.entry_uid IN ({",".join("?" for _ in uids)})
            """,
            [feed_id, *uids],
        ).fetchall()
        lookup = _library_lookup_maps(db)
    return {**network, "entries": [_row_to_entry(row, lookup) for row in rows]}


def _collection_name(db: sqlite3.Connection, collection_id: str) -> str | None:
    if not collection_id or not table_exists(db, "collections"):
        return None
    row = db.execute("SELECT name FROM collections WHERE id = ?", (collection_id,)).fetchone()
    return str(row["name"]) if row is not None else None


def refresh_feed(connect: Callable[[], sqlite3.Connection], feed_id: str) -> dict[str, Any]:
    """Refresh one feed serialized by a per-feed mutex so manual & timer polls never collide."""
    with _get_feed_lock(feed_id):
        return _refresh_feed_locked(connect, feed_id)


def _refresh_feed_locked(connect: Callable[[], sqlite3.Connection], feed_id: str) -> dict[str, Any]:
    with closing(connect()) as db:
        ensure_rss_schema(db)
        sched_row = _scheduler_row(db)
        row = db.execute("SELECT * FROM rss_feeds WHERE id = ?", (feed_id,)).fetchone()
        if row is None:
            raise NotFound("订阅源不存在")
        feed_url = str(row["feed_url"])
        source_kind_raw = str(row["source_kind"] or "") or detect_source_kind(feed_url)
        source_kind: SourceKind = next(
            (kind for kind in get_args(SourceKind) if kind == source_kind_raw), "rss"
        )
        etag = str(row["etag"] or "")
        last_modified = str(row["last_modified"] or "")
        include = keyword_terms(row["include_keywords"])
        exclude = keyword_terms(row["exclude_keywords"])
        is_rsshub = feed_url.startswith(RSSHUB_SCHEME)
        trusted_base = rsshub_base_url(db) if is_rsshub else ""

    now = time.time()
    try:
        # A recommendation is asked for in several steps, not read from one address.
        if source_kind == "openalex":
            candidate_urls: list[str] = []
        elif is_rsshub:
            candidate_urls = [resolve_rsshub_url(feed_url, trusted_base)]
        else:
            candidate_urls = resolve_adapter_fetch_urls(feed_url, source_kind, now=now)
        use_cond = len(candidate_urls) == 1
        fetched: dict[str, Any] | None = None
        parsed: dict[str, Any] | None = None
        map_json: str | None = None
        if source_kind == "openalex":
            fetched = {"etag": "", "last_modified": ""}
            recommended, network = _recommend_for_collection(connect, feed_url, now=now)
            parsed = {"entries": recommended}
            map_json = json.dumps(network, ensure_ascii=False)
        for idx, target_url in enumerate(candidate_urls):
            fetched = fetch_rss_conditional(
                target_url,
                etag=etag if use_cond else "",
                last_modified=last_modified if use_cond else "",
                trusted_base=trusted_base,
            )
            if fetched["not_modified"]:
                next_refresh = _compute_next_refresh(
                    {
                        "refresh_interval_minutes": row["refresh_interval_minutes"],
                        "last_checked_at": now,
                        "created_at": row["created_at"],
                    },
                    sched_row,
                )
                with closing(connect()) as db, db:
                    db.execute(
                        """
                        UPDATE rss_feeds
                        SET etag = ?, last_modified = ?, last_checked_at = ?,
                            next_refresh_at = ?, last_error = NULL, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            fetched["etag"],
                            fetched["last_modified"],
                            now,
                            next_refresh,
                            now,
                            feed_id,
                        ),
                    )
                feed_data = next(
                    (f for f in list_feeds(connect)["feeds"] if f["id"] == feed_id), None
                )
                return {
                    "feed": feed_data,
                    "not_modified": True,
                    "added_entries": 0,
                    "filtered_out": 0,
                }

            if source_kind == "rss":
                parsed = parse_feed_payload(fetched["body"], fetched["content_type"])
            else:
                adapter_raw = parse_adapter_payload(
                    fetched["body"],
                    source_kind=source_kind,
                    feed_url=feed_url,
                    fetched_at=now,
                )
                parsed = {
                    "title": adapter_raw.get("title") or "",
                    "site_url": adapter_raw.get("site_url") or "",
                    "entries": [_enrich_entry(e) for e in adapter_raw.get("entries") or []],
                }
            if parsed["entries"] or idx == len(candidate_urls) - 1:
                break
        assert fetched is not None and parsed is not None
    except (SSRFBlockedError, WebSnapshotError, ValueError, Invalid) as exc:
        err_msg = str(exc)
        if (
            source_kind == "github_org"
            and isinstance(exc, FeedFetchError)
            and exc.status in (403, 429)
        ):
            err_msg = (
                "GitHub 匿名 API 额度已用完（每个 IP 每小时 60 次，304 也计数），"
                "请稍后再试，或把该源的搜集周期调到 6 小时以上"
            )
        next_refresh = _compute_next_refresh(
            {
                "refresh_interval_minutes": row["refresh_interval_minutes"],
                "last_checked_at": now,
                "created_at": row["created_at"],
            },
            sched_row,
        )
        with closing(connect()) as db, db:
            db.execute(
                """
                UPDATE rss_feeds
                SET last_checked_at = ?, next_refresh_at = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, next_refresh, err_msg, now, feed_id),
            )
        raise Invalid(err_msg) from exc

    added = 0
    filtered_out = 0
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        sched_row = _scheduler_row(db)
        cur_row = db.execute(
            "SELECT title, site_url, refresh_interval_minutes, created_at FROM rss_feeds WHERE id = ?",
            (feed_id,),
        ).fetchone()
        if cur_row is None:
            raise NotFound("订阅源不存在")
        next_title = str(cur_row["title"])
        fallback_title = adapter_default_title(feed_url, source_kind)
        if parsed.get("title") and (not next_title or next_title == feed_url):
            next_title = str(parsed["title"])
        elif (not next_title or next_title == feed_url) and fallback_title:
            next_title = fallback_title
        next_site = str(parsed.get("site_url") or cur_row["site_url"] or "")
        if is_rsshub and (urlsplit(next_site).hostname or "").lower() == _origin(trusted_base)[1]:
            # The instance may be on the LAN; the site address ends up in exported OPML.
            next_site = ""
        next_refresh = _compute_next_refresh(
            {
                "refresh_interval_minutes": cur_row["refresh_interval_minutes"],
                "last_checked_at": now,
                "created_at": cur_row["created_at"],
            },
            sched_row,
        )
        db.execute(
            """
            UPDATE rss_feeds
            SET title = ?, site_url = ?, source_kind = ?, etag = ?, last_modified = ?,
                last_checked_at = ?, next_refresh_at = ?, last_error = NULL, updated_at = ?,
                map_json = ?
            WHERE id = ?
            """,
            (
                next_title,
                next_site,
                source_kind,
                fetched["etag"],
                fetched["last_modified"],
                now,
                next_refresh,
                now,
                map_json,
                feed_id,
            ),
        )
        for entry in parsed["entries"]:
            metrics_str = json.dumps(entry.get("metrics") or {}, ensure_ascii=False)
            existing = db.execute(
                """
                SELECT id,
                       (is_starred = 1 OR follow_up_at IS NOT NULL OR saved_paper_id IS NOT NULL
                        OR saved_web_job_id IS NOT NULL) AS curated
                FROM rss_entries WHERE feed_id = ? AND entry_uid = ?
                """,
                (feed_id, entry["entry_uid"]),
            ).fetchone()
            if existing is None and not entry_passes_filter(entry, include, exclude):
                # Filtered before it is written: never counts as unread, never needs pruning.
                filtered_out += 1
            elif existing is None:
                eid = f"rsse_{uuid.uuid4().hex[:16]}"
                db.execute(
                    """
                    INSERT INTO rss_entries (
                        id, feed_id, entry_uid, title, link, summary, authors_json,
                        published_at, published_ts, arxiv_id, doi, html_url, pdf_url,
                        is_read, is_starred, saved_paper_id, saved_web_job_id,
                        last_seen_at, curated_at, follow_up_at, follow_up_note, metrics_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, NULL, NULL, ?, NULL, NULL, '', ?, ?)
                    """,
                    (
                        eid,
                        feed_id,
                        entry["entry_uid"],
                        entry["title"],
                        entry["link"],
                        entry["summary"],
                        json.dumps(entry["authors"], ensure_ascii=False),
                        entry["published_at"],
                        entry["published_ts"],
                        entry["arxiv_id"],
                        entry["doi"],
                        entry["html_url"],
                        entry["pdf_url"],
                        now,
                        metrics_str,
                        now,
                    ),
                )
                added += 1
            elif existing["curated"]:
                # Curated entries are frozen as the user saw them: upstream edits never overwrite
                # title / link / summary, only liveness and metrics keep tracking.
                db.execute(
                    """
                    UPDATE rss_entries
                    SET last_seen_at = ?,
                        metrics_json = CASE WHEN ? != '{}' THEN ? ELSE metrics_json END
                    WHERE id = ?
                    """,
                    (now, metrics_str, metrics_str, existing["id"]),
                )
            else:
                db.execute(
                    """
                    UPDATE rss_entries
                    SET title = ?, link = ?, summary = ?, authors_json = ?,
                        published_at = COALESCE(NULLIF(?, ''), published_at),
                        published_ts = CASE WHEN ? > 0 THEN ? ELSE published_ts END,
                        arxiv_id = COALESCE(?, arxiv_id),
                        doi = COALESCE(?, doi),
                        html_url = COALESCE(?, html_url),
                        pdf_url = COALESCE(?, pdf_url),
                        last_seen_at = ?,
                        metrics_json = CASE WHEN ? != '{}' THEN ? ELSE metrics_json END
                    WHERE id = ?
                    """,
                    (
                        entry["title"],
                        entry["link"],
                        entry["summary"],
                        json.dumps(entry["authors"], ensure_ascii=False),
                        entry["published_at"],
                        entry["published_ts"],
                        entry["published_ts"],
                        entry["arxiv_id"],
                        entry["doi"],
                        entry["html_url"],
                        entry["pdf_url"],
                        now,
                        metrics_str,
                        metrics_str,
                        existing["id"],
                    ),
                )
        _prune_uncurated_entries_in_tx(db, feed_id, now)

    feed_data = next((f for f in list_feeds(connect)["feeds"] if f["id"] == feed_id), None)
    return {
        "feed": feed_data,
        "not_modified": False,
        "added_entries": added,
        "filtered_out": filtered_out,
    }


def subscribe_feed(
    connect: Callable[[], sqlite3.Connection],
    *,
    feed_url: str,
    title: str = "",
    category: str = "",
    refresh_interval_minutes: int = 0,
    fetch_now: bool = True,
    include_keywords: str = "",
    exclude_keywords: str = "",
) -> dict[str, Any]:
    interval = _validate_feed_interval(refresh_interval_minutes)
    include = store_keywords(include_keywords)
    exclude = store_keywords(exclude_keywords)
    clean_url = validate_feed_url(connect, feed_url)

    now = time.time()
    source_kind = detect_source_kind(clean_url)
    default_title = adapter_default_title(clean_url, source_kind)
    clean_title = _collapse_ws(title) or default_title or clean_url
    clean_category = _collapse_ws(category)
    if not clean_category:
        if source_kind in ("hf_papers", "hf_models"):
            clean_category = "Hugging Face"
        elif source_kind == "github_trending":
            clean_category = "GitHub Trending"
        elif source_kind == "github_org":
            clean_category = "GitHub"
        elif source_kind == "openalex":
            clean_category = "按分类推荐"

    with closing(connect()) as db, db:
        ensure_rss_schema(db)
        if source_kind == "openalex":
            collection_id, keywords = topic_params(clean_url)
            name = _collection_name(db, collection_id)
            if name is None:
                raise Invalid("请选择一个已有的分类作为推荐的依据")
            try:
                search_text(keywords)
            except ValueError as exc:
                raise Invalid(str(exc)) from exc
            clean_title = _collapse_ws(title) or name
        if db.in_transaction:
            db.commit()
        db.execute("BEGIN IMMEDIATE")
        sched_row = _scheduler_row(db)
        existing = db.execute(
            "SELECT id, last_checked_at, created_at FROM rss_feeds WHERE feed_url = ?", (clean_url,)
        ).fetchone()
        if existing is None and source_kind == "openalex":
            # One source per collection: subscribing again with other keywords changes them.
            existing = next(
                (
                    row
                    for row in db.execute("SELECT * FROM rss_feeds WHERE source_kind = 'openalex'")
                    if topic_params(str(row["feed_url"]))[0] == collection_id
                ),
                None,
            )
        if existing is not None:
            feed_id = str(existing["id"])
            next_refresh = _compute_next_refresh(
                {
                    "refresh_interval_minutes": interval,
                    "last_checked_at": existing["last_checked_at"],
                    "created_at": existing["created_at"],
                },
                sched_row,
            )
            if (
                _collapse_ws(title)
                or refresh_interval_minutes != 0
                or clean_category
                or include
                or exclude
            ):
                db.execute(
                    """
                    UPDATE rss_feeds
                    SET feed_url = ?,
                        title = COALESCE(NULLIF(?, ''), title),
                        category = COALESCE(NULLIF(?, ''), category),
                        source_kind = ?,
                        refresh_interval_minutes = ?,
                        next_refresh_at = ?,
                        include_keywords = COALESCE(NULLIF(?, ''), include_keywords),
                        exclude_keywords = COALESCE(NULLIF(?, ''), exclude_keywords),
                        config_updated_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_url,
                        _collapse_ws(title),
                        clean_category,
                        source_kind,
                        interval,
                        next_refresh,
                        include,
                        exclude,
                        now,
                        now,
                        feed_id,
                    ),
                )
        else:
            feed_id = f"rssf_{uuid.uuid4().hex[:14]}"
            next_refresh = _compute_next_refresh(
                {
                    "refresh_interval_minutes": interval,
                    "last_checked_at": None,
                    "created_at": now,
                },
                sched_row,
            )
            db.execute(
                """
                INSERT INTO rss_feeds (
                    id, title, feed_url, site_url, category, source_kind,
                    refresh_interval_minutes, next_refresh_at, config_updated_at,
                    etag, last_modified, last_checked_at, last_error, created_at, updated_at,
                    include_keywords, exclude_keywords
                ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, '', '', NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    feed_id,
                    clean_title,
                    clean_url,
                    clean_category,
                    source_kind,
                    interval,
                    next_refresh,
                    now,
                    now,
                    now,
                    include,
                    exclude,
                ),
            )

    if fetch_now:
        res = refresh_feed(connect, feed_id)
        return {
            "feed": res["feed"],
            "added_entries": res["added_entries"],
            "filtered_out": res.get("filtered_out", 0),
        }

    feed_data = next((f for f in list_feeds(connect)["feeds"] if f["id"] == feed_id), None)
    return {"feed": feed_data, "added_entries": 0, "filtered_out": 0}


def update_feed_config(
    connect: Callable[[], sqlite3.Connection],
    feed_id: str,
    *,
    title: str | None = None,
    category: str | None = None,
    refresh_interval_minutes: int | None = None,
    include_keywords: str | None = None,
    exclude_keywords: str | None = None,
) -> dict[str, Any]:
    if refresh_interval_minutes is not None:
        _validate_feed_interval(refresh_interval_minutes)
    include = None if include_keywords is None else store_keywords(include_keywords)
    exclude = None if exclude_keywords is None else store_keywords(exclude_keywords)
    now = time.time()
    with closing(connect()) as db, db:
        ensure_rss_schema(db)
        if db.in_transaction:
            db.commit()
        db.execute("BEGIN IMMEDIATE")
        sched_row = _scheduler_row(db)
        row = db.execute("SELECT * FROM rss_feeds WHERE id = ?", (feed_id,)).fetchone()
        if row is None:
            raise NotFound("订阅源不存在")
        next_title = _collapse_ws(title) if title is not None else str(row["title"])
        if not next_title:
            next_title = str(row["feed_url"])
        next_category = (
            _collapse_ws(category) if category is not None else str(row["category"] or "")
        )
        next_interval = (
            int(refresh_interval_minutes)
            if refresh_interval_minutes is not None
            else int(row["refresh_interval_minutes"] or 0)
        )
        next_refresh = _compute_next_refresh(
            {
                "refresh_interval_minutes": next_interval,
                "last_checked_at": row["last_checked_at"],
                "created_at": row["created_at"],
            },
            sched_row,
        )
        db.execute(
            """
            UPDATE rss_feeds
            SET title = ?, category = ?, refresh_interval_minutes = ?,
                next_refresh_at = ?, config_updated_at = ?, updated_at = ?,
                include_keywords = COALESCE(?, include_keywords),
                exclude_keywords = COALESCE(?, exclude_keywords)
            WHERE id = ?
            """,
            (
                next_title,
                next_category,
                next_interval,
                next_refresh,
                now,
                now,
                include,
                exclude,
                feed_id,
            ),
        )
    return list_feeds(connect)


def update_scheduler_config(
    connect: Callable[[], sqlite3.Connection],
    *,
    enabled: bool | None = None,
    default_interval_minutes: int | None = None,
) -> dict[str, Any]:
    now = time.time()
    with closing(connect()) as db, db:
        ensure_rss_schema(db)
        if db.in_transaction:
            db.commit()
        db.execute("BEGIN IMMEDIATE")
        sched = _scheduler_row(db)
        next_enabled = int(bool(enabled)) if enabled is not None else int(sched["enabled"])
        next_interval = (
            int(default_interval_minutes)
            if default_interval_minutes is not None
            else int(sched["default_interval_minutes"] or DEFAULT_INTERVAL_MINUTES)
        )
        db.execute(
            """
            UPDATE rss_scheduler_state
            SET enabled = ?, default_interval_minutes = ?, configured_at = ?
            WHERE id = 1
            """,
            (next_enabled, next_interval, now),
        )
        updated_sched = _scheduler_row(db)
        for feed_row in db.execute("SELECT * FROM rss_feeds").fetchall():
            next_refresh = _compute_next_refresh(feed_row, updated_sched)
            db.execute(
                "UPDATE rss_feeds SET next_refresh_at = ? WHERE id = ?",
                (next_refresh, feed_row["id"]),
            )
    return list_feeds(connect)


class RssScheduler:
    """Built-in lightweight daemon timer that checks due feeds and updates run state."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        *,
        poll_check_seconds: float = 15.0,
    ) -> None:
        self._connect = connect
        self._poll_check_seconds = max(0.5, float(poll_check_seconds))
        self._stop_event = threading.Event()
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="xuntu-rss-scheduler",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self._poll_check_seconds):
            try:
                self.run_due_once()
            except Exception:
                logger.warning("RSS scheduler tick failed", exc_info=True)

    def run_due_once(
        self,
        *,
        now: float | None = None,
        force_all: bool = False,
    ) -> dict[str, Any]:
        with self._run_lock:
            ref_now = now if now is not None else time.time()
            with closing(self._connect()) as db:
                ensure_rss_schema(db)
                sched_row = _scheduler_row(db)
                sched_enabled = bool(sched_row["enabled"])
                rows = db.execute("SELECT * FROM rss_feeds ORDER BY created_at").fetchall()

            due_feeds: list[tuple[str, str]] = []
            for row in rows:
                if force_all:
                    due_feeds.append((str(row["id"]), str(row["title"])))
                    continue
                if not sched_enabled:
                    continue
                next_due = _compute_next_refresh(row, sched_row)
                if next_due is not None and next_due <= ref_now:
                    due_feeds.append((str(row["id"]), str(row["title"])))

            ran_feeds = 0
            added_total = 0
            errors: list[dict[str, str]] = []
            for fid, ftitle in due_feeds:
                ran_feeds += 1
                try:
                    res = refresh_feed(self._connect, fid)
                    added_total += int(res.get("added_entries") or 0)
                except DomainError as exc:
                    errors.append({"feed_id": fid, "title": ftitle, "error": str(exc)})
                except Exception as exc:
                    errors.append({"feed_id": fid, "title": ftitle, "error": str(exc)})

            if ran_feeds > 0 or force_all:
                run_ts = now if now is not None else time.time()
                with closing(self._connect()) as db, db:
                    ensure_rss_schema(db)
                    db.execute(
                        """
                        UPDATE rss_scheduler_state
                        SET last_run_at = ?, last_run_added = ?, last_run_errors = ?
                        WHERE id = 1
                        """,
                        (run_ts, added_total, len(errors)),
                    )

            state = list_feeds(self._connect)
            return {
                "ran_feeds": ran_feeds,
                "added_entries": added_total,
                "errors": errors,
                **state,
            }


def save_rss_entry_to_library(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    public: Callable[[dict[str, Any]], Any],
    web_importer: Any,
    entry_id: str,
    mode: Literal["auto", "arxiv_html", "pdf", "web", "github_repo"] = "auto",
) -> dict[str, Any]:
    with closing(connect()) as db:
        ensure_rss_schema(db)
        row = db.execute(
            """
            SELECT e.*, f.source_kind AS feed_source_kind, f.feed_url AS feed_url
            FROM rss_entries e JOIN rss_feeds f ON f.id = e.feed_id
            WHERE e.id = ?
            """,
            (entry_id,),
        ).fetchone()
        if row is None:
            raise NotFound("订阅条目不存在")
        entry = dict(row)

    arxiv_id = str(entry.get("arxiv_id") or "").strip() or None
    html_url = str(entry.get("html_url") or "").strip() or None
    pdf_url = str(entry.get("pdf_url") or "").strip() or None
    link = str(entry.get("link") or "").strip() or None
    authors: list[str] = []
    try:
        authors = json.loads(entry.get("authors_json") or "[]")
    except ValueError:
        authors = []
    try:
        metrics = json.loads(entry.get("metrics_json") or "{}")
        if not isinstance(metrics, dict):
            metrics = {}
    except ValueError:
        metrics = {}
    title = str(entry.get("title") or "").strip()
    now = time.time()

    is_recommended = entry.get("feed_source_kind") == "openalex"
    chosen_mode = mode
    if is_recommended and mode in ("auto", "pdf"):
        # The importer takes a DOI or arXiv link, looks for an open PDF and files the result.
        chosen_mode = "web"
    if chosen_mode == "auto":
        if _is_link_only(
            link,
            str(entry.get("feed_source_kind") or "rss"),
            has_paper_source=bool(arxiv_id or pdf_url or html_url),
        ):
            raise Invalid(
                "仓库 / 模型页不是文章，不做网页快照：请直接收藏该条目；"
                "GitHub 仓库可在「⋯」菜单中保存 README 原文。",
            )
        if pdf_url or arxiv_id:
            chosen_mode = "pdf"
        elif html_url:
            chosen_mode = "arxiv_html"
        elif link and not (link.lower().endswith(".pdf") or "/pdf/" in link.lower()):
            chosen_mode = "web"
        elif link:
            chosen_mode = "pdf"
        else:
            raise Invalid("该订阅条目缺少可转存的链接")

    if chosen_mode == "pdf":
        target_pdf = pdf_url or (
            f"https://arxiv.org/pdf/{arxiv_id}"
            if arxiv_id
            else (link if link and ".pdf" in link.lower() else None)
        )
        if not target_pdf:
            raise Invalid("该订阅条目未提供 PDF 下载链接，可改用网页快照方式抓取")
        try:
            _final_url, _ctype, pdf_bytes = fetch_safe_url(target_pdf, max_bytes=MAX_PDF_BYTES)
        except (SSRFBlockedError, WebSnapshotError, ValueError) as exc:
            raise Invalid(str(exc)) from exc

        data_root.mkdir(parents=True, exist_ok=True)
        store = PaperStore(data_root, connect)
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", arxiv_id or title[:40] or "rss-paper").strip(
            "_"
        )
        filename = f"{safe_stem or 'rss-paper'}.pdf"
        try:
            with store.temporary_snapshot() as snapshot:
                snapshot.write_bytes(pdf_bytes)
                local_meta = extract_local_identifiers(snapshot)
                pub_year = str(entry.get("published_at") or "")[:4]
                year = pub_year if pub_year.isdigit() else local_meta.get("year")
                final_authors = authors or local_meta.get("authors") or []
                meta: dict[str, Any] = {
                    "title": title or local_meta.get("title") or Path(filename).stem,
                    "filename": filename,
                    "year": year,
                    "import_source": "rss",
                }
                if final_authors:
                    meta["authors"] = final_authors
                    meta["author"] = "; ".join(final_authors)
                if entry.get("doi") or local_meta.get("doi"):
                    meta["doi"] = entry.get("doi") or local_meta.get("doi")
                if arxiv_id or local_meta.get("arxiv_id"):
                    meta["arxiv_id"] = arxiv_id or local_meta.get("arxiv_id")
                if entry.get("summary"):
                    meta["abstract"] = entry["summary"]
                if link:
                    meta["origin_url"] = link
                imported = store.import_snapshot(snapshot, meta)
        except PDFTooLarge as exc:
            raise TooLarge(str(exc)) from exc
        except PaperImportError as exc:
            raise Invalid(str(exc)) from exc

        companion_url = html_url or (f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None)
        if (
            companion_url
            and web_importer is not None
            and hasattr(web_importer, "submit_companion_html")
        ):
            try:
                web_importer.submit_companion_html(
                    paper_id=str(imported["id"]),
                    url=companion_url,
                    title=str(imported.get("title") or title),
                    archive_images=True,
                )
            except Exception:
                logger.warning(
                    "queueing companion HTML failed for %s", imported.get("id"), exc_info=True
                )

        with closing(connect()) as db, db:
            db.execute(
                """
                UPDATE rss_entries
                SET saved_paper_id = ?, is_read = 1, curated_at = ?,
                    follow_up_at = NULL, follow_up_note = ''
                WHERE id = ?
                """,
                (imported["id"], now, entry_id),
            )
            latest_row = db.execute(
                "SELECT payload FROM papers WHERE id = ?", (imported["id"],)
            ).fetchone()
            if latest_row is not None:
                imported = json.loads(latest_row["payload"])
        return {"kind": "paper", "paper": public(imported)}

    job_title = title
    if chosen_mode == "github_repo":
        repo_url = str(metrics.get("github_repo") or "").strip()
        target_url = repo_url or None
        if title and repo_url:
            job_title = f"{title} · GitHub Repo"
    elif chosen_mode == "arxiv_html":
        target_url = html_url or (f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None)
    else:
        target_url = link or html_url

    if not target_url:
        raise Invalid("该订阅条目缺少可抓取的网页、仓库或 arXiv HTML 链接")
    if web_importer is None:
        raise Unavailable("网页抓取任务调度器未就绪")
    try:
        validated = validate_public_url(target_url)
    except (SSRFBlockedError, WebSnapshotError, ValueError) as exc:
        raise Invalid(str(exc)) from exc

    submit_params = inspect.signature(web_importer.submit).parameters
    submit_kwargs: dict[str, Any] = {
        "url": validated,
        "title": job_title,
        "archive_images": True,
    }
    if chosen_mode == "arxiv_html" and "prefer_html_only" in submit_params:
        submit_kwargs["prefer_html_only"] = True
    if is_recommended:
        # Saved into the collection that asked for it, so the next refresh asks with it too.
        submit_kwargs["collection_id"] = topic_params(str(entry["feed_url"]))[0]
    has_rss_hook = "rss_entry_id" in submit_params
    if has_rss_hook:
        submit_kwargs["rss_entry_id"] = entry_id
    job = web_importer.submit(**submit_kwargs)
    if not has_rss_hook:
        with closing(connect()) as db, db:
            db.execute(
                """
                UPDATE rss_entries
                SET saved_web_job_id = ?, is_read = 1, curated_at = ?,
                    follow_up_at = NULL, follow_up_note = ''
                WHERE id = ?
                """,
                (job["job_id"], now, entry_id),
            )
    return {"kind": "web_job", "job": job}


MAX_DETAIL_CHARS = 200_000
_FRONT_MATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.DOTALL)


_HF_NON_REPO_ROOTS = frozenset(
    "papers spaces datasets models docs blog collections posts learn tasks organizations"
    " api join login settings chat pricing enterprise".split()
)


def _card_sources(link: str) -> list[tuple[str, str]]:
    """`(readme_url, asset_base)` candidates for a Hub model / space page or a GitHub repo."""
    parsed = urlsplit(link.strip())
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    if host in {"huggingface.co", "www.huggingface.co"}:
        # `owner/name` is a model; spaces and datasets carry their kind as a first segment.
        # Everything else under the host (`/papers/<id>`, `/docs/...`, an org page) has no card.
        prefixed = len(parts) == 3 and parts[0] in {"spaces", "datasets"}
        if not prefixed and not (len(parts) == 2 and parts[0] not in _HF_NON_REPO_ROOTS):
            return []
        repo = "/".join(parts)
        return [
            (
                f"https://huggingface.co/{repo}/raw/main/README.md",
                f"https://huggingface.co/{repo}/resolve/main/",
            )
        ]
    if host in {"github.com", "www.github.com"} and len(parts) == 2:
        base = f"https://raw.githubusercontent.com/{parts[0]}/{parts[1]}/HEAD/"
        # ponytail: the two usual spellings only; other README names need the GitHub API.
        return [(base + "README.md", base), (base + "readme.md", base)]
    return []


_FEED_MIME_TYPES = frozenset(
    {"application/rss+xml", "application/atom+xml", "application/feed+json", "application/json"}
)
# First path segments on github.com that are site pages, not an account.
_GITHUB_NON_ACCOUNT = frozenset(
    "about apps collections contact copilot enterprise events explore features issues login"
    " marketplace new notifications organizations orgs pricing pulls search security settings"
    " site sponsors topics trending".split()
)
DISCOVERY_HINT = (
    "没有在这个页面找到订阅源。没有 RSS 的站点可以交给 RSSHub 或 changedetection.io 转成订阅源："
    "填好 RSSHub 实例地址后用 rsshub://<路由> 订阅，或直接粘贴它们生成的订阅地址。"
)


class _FeedLinkParser(HTMLParser):
    """`<link rel="alternate" type="application/rss+xml" href=...>` declarations in a page head."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        rel = set(a.get("rel", "").lower().split())
        mime = a.get("type", "").split(";")[0].strip().lower()
        if tag == "link" and "alternate" in rel and mime in _FEED_MIME_TYPES and a.get("href"):
            self.links.append((a["href"].strip(), _collapse_ws(a.get("title"))))


_GITHUB_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_HF_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
DISCOVERY_MAX_REQUESTS = 1 + len(DISCOVERY_PROBE_PATHS)


def _known_candidates(url: str) -> list[dict[str, Any]] | None:
    """Candidates that need no request at all: built-in adapters, GitHub and Hub accounts."""
    kind = detect_source_kind(url)
    if kind not in ("rss", "openalex"):
        return [
            {
                "feed_url": url,
                "title": adapter_default_title(url, kind) or url,
                "source_kind": kind,
                "reason": "adapter",
            }
        ]
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.path.lower().endswith(".atom"):
        return None  # Already a feed (GitHub tags.atom, a user's .atom, ...): fetch it as is.
    if host in {"github.com", "www.github.com"} and parts:
        if parts[0].lower() == "orgs" and len(parts) >= 2:
            parts = parts[1:2]
        elif parts[0].lower() in _GITHUB_NON_ACCOUNT:
            return None
        if not _GITHUB_ACCOUNT_RE.match(parts[0]):
            return None
        if len(parts) == 1:
            # `/users/` also lists an organisation's public repositories; `/orgs/` 404s on a person.
            api = f"https://api.github.com/users/{parts[0]}/repos?sort=created&direction=desc&per_page=30"
            return [
                {
                    "feed_url": api,
                    "title": adapter_default_title(api, "github_org") or api,
                    "source_kind": "github_org",
                    "reason": "github_org",
                }
            ]
        name = parts[1].removesuffix(".git")
        if not _GITHUB_REPO_RE.match(name) or name in {".", ".."}:
            return None
        repo = f"{parts[0]}/{name}"
        return [
            {
                "feed_url": f"https://github.com/{repo}/{feed}.atom",
                "title": f"{repo} · {label}",
                "source_kind": "rss",
                "reason": f"github_{feed}",
            }
            for feed, label in (("releases", "Releases"), ("commits", "Commits"))
        ]
    if (
        host in {"huggingface.co", "www.huggingface.co"}
        and len(parts) == 1
        and parts[0].lower() not in _HF_NON_REPO_ROOTS
        and _HF_ACCOUNT_RE.match(parts[0])
    ):
        api = f"https://huggingface.co/api/models?author={parts[0]}&sort=lastModified&direction=-1"
        return [
            {
                "feed_url": api,
                "title": adapter_default_title(api, "hf_models") or api,
                "source_kind": "hf_models",
                "reason": "hf_org",
            }
        ]
    return None


def discover_feeds(connect: Callable[[], sqlite3.Connection], url: str) -> dict[str, Any]:
    """Read-only: what could be subscribed for a pasted page; at most 5 requests in all
    (redirects included), each one SSRF-checked."""
    raw = url.strip()
    if raw.lower().startswith(RSSHUB_SCHEME):
        route = validate_feed_url(connect, raw)
        return {
            "input_url": route,
            "candidates": [
                {"feed_url": route, "title": route, "source_kind": "rss", "reason": "rsshub"}
            ],
            "hint": None,
        }
    clean = validate_feed_url(connect, raw)
    known = _known_candidates(clean)
    if known is not None:
        return {"input_url": clean, "candidates": known, "hint": None}

    hops: list[str] = []

    def fetch(target: str, max_redirects: int) -> dict[str, Any]:
        return fetch_rss_conditional(
            target,
            max_bytes=DISCOVERY_MAX_BYTES,
            timeout=DISCOVERY_TIMEOUT_SECONDS,
            max_redirects=max_redirects,
            hops=hops,
        )

    candidates: list[dict[str, Any]] = []
    try:
        page = fetch(clean, 2)
    except WebSnapshotError as exc:
        # The page itself, or a redirect from it, points somewhere private.
        raise Invalid(str(exc)) from exc
    except ValueError:
        page = None
    if page is not None:
        try:
            # Some servers label feeds text/html, so the body decides, not the header.
            parsed = parse_feed_payload(page["body"], page["content_type"])
            candidates.append(
                {
                    "feed_url": page["final_url"],
                    "title": parsed.get("title") or page["final_url"],
                    "source_kind": "rss",
                    "reason": "feed",
                }
            )
        except ValueError:
            links = _FeedLinkParser()
            links.feed(page["body"].decode("utf-8", errors="replace"))
            seen: set[str] = set()
            for href, title in links.links[:8]:
                try:
                    feed_url = validate_public_url(urljoin(page["final_url"], href))
                except ValueError:
                    continue
                if feed_url not in seen:
                    seen.add(feed_url)
                    candidates.append(
                        {
                            "feed_url": feed_url,
                            "title": title or feed_url,
                            "source_kind": "rss",
                            "reason": "link",
                        }
                    )
    if not candidates:
        # Probe where the page ended up, not where it started.
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(hops[-1] if hops else clean))
        for path in DISCOVERY_PROBE_PATHS:
            left = DISCOVERY_MAX_REQUESTS - len(hops)
            if left <= 0:
                break
            try:
                fetched = fetch(origin + path, min(1, left - 1))
                parsed = parse_feed_payload(fetched["body"], fetched["content_type"])
            except ValueError:
                continue
            candidates.append(
                {
                    "feed_url": fetched["final_url"],
                    "title": parsed.get("title") or fetched["final_url"],
                    "source_kind": "rss",
                    "reason": "probe",
                }
            )
            break
    return {
        "input_url": clean,
        "candidates": candidates,
        "hint": None if candidates else DISCOVERY_HINT,
    }


def preview_feed_filter(
    connect: Callable[[], sqlite3.Connection],
    feed_id: str,
    *,
    include_keywords: str,
    exclude_keywords: str,
) -> dict[str, Any]:
    """Apply candidate rules to the entries this feed already holds, without changing anything."""
    include = parse_keywords(include_keywords)
    exclude = parse_keywords(exclude_keywords)
    with closing(connect()) as db:
        ensure_rss_schema(db)
        if db.execute("SELECT 1 FROM rss_feeds WHERE id = ?", (feed_id,)).fetchone() is None:
            raise NotFound("订阅源不存在")
        rows = db.execute(
            """
            SELECT id, title, summary, authors_json FROM rss_entries
            WHERE feed_id = ? ORDER BY published_ts DESC, created_at DESC LIMIT ?
            """,
            (feed_id, MAX_UNCURATED_ENTRIES_PER_FEED),
        ).fetchall()
    matched: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for row in rows:
        try:
            authors = json.loads(row["authors_json"] or "[]")
        except ValueError:
            authors = []
        entry = {
            "title": row["title"],
            "summary": row["summary"],
            "authors": [str(a) for a in authors] if isinstance(authors, list) else [],
        }
        bucket = matched if entry_passes_filter(entry, include, exclude) else excluded
        bucket.append({"id": str(row["id"]), "title": str(row["title"])})
    return {
        "total": len(rows),
        "matched": len(matched),
        "excluded": len(excluded),
        "sample_matched": matched[:5],
        "sample_excluded": excluded[:5],
    }


def load_entry_detail(
    connect: Callable[[], sqlite3.Connection], entry_id: str, *, refresh: bool = False
) -> dict[str, Any]:
    """Return the entry's model card / README, fetching and keeping it on first request."""
    with closing(connect()) as db:
        ensure_rss_schema(db)
        row = db.execute(
            "SELECT link, detail_md, detail_fetched_at FROM rss_entries WHERE id = ?", (entry_id,)
        ).fetchone()
    if row is None:
        raise NotFound("订阅条目不存在")
    if row["detail_fetched_at"] and not refresh:
        return {"markdown": row["detail_md"] or "", "fetched_at": float(row["detail_fetched_at"])}

    sources = _card_sources(str(row["link"] or ""))
    if not sources:
        raise Invalid("该条目没有可保存的模型卡或 README")
    markdown = ""
    error = "未取到模型卡或 README"
    for readme_url, asset_base in sources:
        try:
            _final, _ctype, raw = fetch_safe_url(readme_url, max_bytes=1024 * 1024)
        except (WebSnapshotError, ValueError) as exc:
            error = str(exc)
            continue
        text = _FRONT_MATTER_RE.sub("", raw.decode("utf-8", errors="replace"), count=1)
        markdown = absolutize_markdown_urls(text, asset_base).strip()[:MAX_DETAIL_CHARS]
        if markdown:
            break
    if not markdown:
        raise Invalid(f"{error}（需申请访问的模型无法匿名读取模型卡）")

    now = time.time()
    with closing(connect()) as db, db:
        db.execute(
            "UPDATE rss_entries SET detail_md = ?, detail_fetched_at = ? WHERE id = ?",
            (markdown, now, entry_id),
        )
    return {"markdown": markdown, "fetched_at": now}


def _fetch_entry_dict(db: sqlite3.Connection, entry_id: str, now: float) -> dict[str, Any]:
    row = db.execute(
        """
        SELECT e.*, f.title AS feed_title, f.category AS feed_category, f.source_kind AS feed_source_kind
        FROM rss_entries e
        JOIN rss_feeds f ON f.id = e.feed_id
        WHERE e.id = ?
        """,
        (entry_id,),
    ).fetchone()
    if row is None:
        raise NotFound("订阅条目不存在")
    lookup = _library_lookup_maps(db)
    return _row_to_entry(row, lookup, now=now)


def update_rss_entry(
    connect: Callable[[], sqlite3.Connection],
    entry_id: str,
    *,
    is_read: bool | None = None,
    is_starred: bool | None = None,
    follow_up_at: float | None = None,
    clear_follow_up: bool = False,
    follow_up_note: str | None = None,
) -> dict[str, Any]:
    now = time.time()
    updates: list[str] = []
    params: list[Any] = []
    if is_read is not None:
        updates.append("is_read = ?")
        params.append(1 if is_read else 0)
    if is_starred is not None:
        updates.append("is_starred = ?")
        params.append(1 if is_starred else 0)
    if clear_follow_up:
        updates.append("follow_up_at = NULL")
        updates.append("follow_up_note = ''")
    elif follow_up_at is not None:
        updates.append("follow_up_at = ?")
        params.append(float(follow_up_at))
    if follow_up_note is not None and not clear_follow_up:
        updates.append("follow_up_note = ?")
        params.append(_collapse_ws(follow_up_note)[:400])
    if not updates:
        raise Invalid("请指定要更新的状态字段")
    updates.append("curated_at = ?")
    params.append(now)

    with closing(connect()) as db, db:
        ensure_rss_schema(db)
        cur = db.execute(
            f"UPDATE rss_entries SET {', '.join(updates)} WHERE id = ?",
            [*params, entry_id],
        )
        if cur.rowcount == 0:
            raise NotFound("订阅条目不存在")
        return _fetch_entry_dict(db, entry_id, now)


def batch_update_rss_entries(
    connect: Callable[[], sqlite3.Connection],
    *,
    entry_ids: list[str],
    action: Literal[
        "mark_read", "mark_unread", "star", "unstar", "set_follow_up", "clear_follow_up"
    ],
    follow_up_at: float | None = None,
    follow_up_note: str | None = None,
) -> dict[str, Any]:
    unique_ids = list(dict.fromkeys(eid.strip() for eid in entry_ids if eid.strip()))[:200]
    if not unique_ids:
        raise Invalid("请至少选择一个订阅条目")
    now = time.time()
    note = _collapse_ws(follow_up_note)[:400] if follow_up_note is not None else None
    placeholders = ",".join("?" for _ in unique_ids)

    sql_fragment = ""
    extra_params: list[Any] = []
    if action == "mark_read":
        sql_fragment = "is_read = 1, curated_at = ?"
        extra_params = [now]
    elif action == "mark_unread":
        sql_fragment = "is_read = 0, curated_at = ?"
        extra_params = [now]
    elif action == "star":
        sql_fragment = "is_starred = 1, curated_at = ?"
        extra_params = [now]
    elif action == "unstar":
        sql_fragment = "is_starred = 0, curated_at = ?"
        extra_params = [now]
    elif action == "set_follow_up":
        target_ts = float(follow_up_at) if follow_up_at is not None else now + 86400.0
        if note is not None:
            sql_fragment = "follow_up_at = ?, follow_up_note = ?, curated_at = ?"
            extra_params = [target_ts, note, now]
        else:
            sql_fragment = "follow_up_at = ?, curated_at = ?"
            extra_params = [target_ts, now]
    elif action == "clear_follow_up":
        sql_fragment = "follow_up_at = NULL, follow_up_note = '', curated_at = ?"
        extra_params = [now]

    with closing(connect()) as db, db:
        ensure_rss_schema(db)
        cur = db.execute(
            f"UPDATE rss_entries SET {sql_fragment} WHERE id IN ({placeholders})",
            [*extra_params, *unique_ids],
        )
        updated_count = int(cur.rowcount or 0)
    return {"updated_count": updated_count, **list_feeds(connect)}


def create_rss_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    public: Callable[[dict[str, Any]], Any],
    web_importer: Any,
    scheduler: RssScheduler | None = None,
) -> APIRouter:
    """Mount two-tier RSS subscription & scheduler endpoints under /api/rss."""
    router = APIRouter(prefix="/api/rss")
    active_scheduler = scheduler or RssScheduler(connect)

    @router.get("/feeds")
    def api_list_feeds() -> dict[str, Any]:
        return list_feeds(connect)

    @router.post("/feeds", status_code=201)
    def api_subscribe_feed(body: SubscribeFeedBody) -> dict[str, Any]:
        return subscribe_feed(
            connect,
            feed_url=body.feed_url,
            title=body.title,
            category=body.category,
            refresh_interval_minutes=body.refresh_interval_minutes,
            fetch_now=body.fetch_now,
            include_keywords=body.include_keywords,
            exclude_keywords=body.exclude_keywords,
        )

    @router.post("/discover")
    def api_discover(body: DiscoverFeedBody) -> dict[str, Any]:
        return discover_feeds(connect, body.url)

    @router.patch("/feeds/{feed_id}")
    def api_update_feed(feed_id: str, body: UpdateFeedBody) -> dict[str, Any]:
        return update_feed_config(
            connect,
            feed_id,
            title=body.title,
            category=body.category,
            refresh_interval_minutes=body.refresh_interval_minutes,
            include_keywords=body.include_keywords,
            exclude_keywords=body.exclude_keywords,
        )

    @router.post("/feeds/{feed_id}/filter-preview")
    def api_filter_preview(feed_id: str, body: FilterPreviewBody) -> dict[str, Any]:
        return preview_feed_filter(
            connect,
            feed_id,
            include_keywords=body.include_keywords,
            exclude_keywords=body.exclude_keywords,
        )

    @router.post("/entries/{entry_id}/detail")
    def api_entry_detail(entry_id: str, refresh: bool = False) -> dict[str, Any]:
        return load_entry_detail(connect, entry_id, refresh=refresh)

    @router.delete("/feeds/{feed_id}")
    def api_delete_feed(feed_id: str, force: bool = False) -> dict[str, Any]:
        with closing(connect()) as db, db:
            ensure_rss_schema(db)
            if db.in_transaction:
                db.commit()
            db.execute("BEGIN IMMEDIATE")
            # Entries cascade with their feed, so starred / follow-up items need an explicit go-ahead.
            curated = db.execute(
                """
                SELECT COUNT(*) FROM rss_entries
                WHERE feed_id = ? AND (is_starred = 1 OR follow_up_at IS NOT NULL)
                """,
                (feed_id,),
            ).fetchone()[0]
            if curated and not force:
                raise Conflict(
                    f"该订阅源下有 {curated} 条收藏 / 待跟进动态，退订会一并删除。"
                    "如需保留，请改为把搜集周期设为「仅手动刷新」。",
                )
            cur = db.execute("DELETE FROM rss_feeds WHERE id = ?", (feed_id,))
            if cur.rowcount == 0:
                raise NotFound("订阅源不存在")
        return list_feeds(connect)

    @router.post("/feeds/{feed_id}/refresh")
    def api_refresh_feed(feed_id: str) -> dict[str, Any]:
        return refresh_feed(connect, feed_id)

    @router.get("/feeds/{feed_id}/map")
    def api_feed_map(feed_id: str) -> dict[str, Any]:
        return feed_map(connect, feed_id)

    @router.post("/refresh-all")
    def api_refresh_all() -> dict[str, Any]:
        return active_scheduler.run_due_once(force_all=True)

    @router.get("/scheduler")
    def api_get_scheduler() -> dict[str, Any]:
        return list_feeds(connect)["scheduler"]

    @router.put("/scheduler")
    def api_update_scheduler(body: UpdateSchedulerBody) -> dict[str, Any]:
        return update_scheduler_config(
            connect,
            enabled=body.enabled,
            default_interval_minutes=body.default_interval_minutes,
        )

    @router.post("/scheduler/run")
    def api_run_scheduler(body: RunSchedulerBody | None = None) -> dict[str, Any]:
        return active_scheduler.run_due_once(force_all=bool(body and body.force_all))

    @router.get("/entries")
    def api_list_entries(
        feed_id: str | None = None,
        category: str | None = None,
        view: Literal["unread", "follow_up", "follow_up_due", "starred", "saved", "all"]
        | None = None,
        unread_only: bool = False,
        starred_only: bool = False,
        sort: Literal[
            "ingested_desc", "source_desc", "follow_up_asc", "curated_desc", "hot_desc"
        ] = "source_desc",
        q: str = "",
        limit: int = 60,
        offset: int = 0,
    ) -> dict[str, Any]:
        return list_entries(
            connect,
            feed_id=feed_id,
            category=category,
            view=view,
            unread_only=unread_only,
            starred_only=starred_only,
            sort=sort,
            query=q,
            limit=limit,
            offset=offset,
        )

    @router.patch("/entries/{entry_id}")
    def api_update_entry(entry_id: str, body: UpdateEntryBody) -> dict[str, Any]:
        return update_rss_entry(
            connect,
            entry_id,
            is_read=body.is_read,
            is_starred=body.is_starred,
            follow_up_at=body.follow_up_at,
            clear_follow_up=body.clear_follow_up,
            follow_up_note=body.follow_up_note,
        )

    @router.post("/entries/batch")
    def api_batch_update_entries(body: BatchEntriesBody) -> dict[str, Any]:
        return batch_update_rss_entries(
            connect,
            entry_ids=body.entry_ids,
            action=body.action,
            follow_up_at=body.follow_up_at,
            follow_up_note=body.follow_up_note,
        )

    @router.post("/entries/mark-all-read")
    def api_mark_all_read(body: MarkAllReadBody | None = None) -> dict[str, Any]:
        target_feed = body.feed_id if body is not None else None
        now = time.time()
        with closing(connect()) as db, db:
            ensure_rss_schema(db)
            if target_feed:
                cur = db.execute(
                    "UPDATE rss_entries SET is_read = 1, curated_at = ? WHERE feed_id = ? AND is_read = 0",
                    (now, target_feed),
                )
            else:
                cur = db.execute(
                    "UPDATE rss_entries SET is_read = 1, curated_at = ? WHERE is_read = 0",
                    (now,),
                )
        return {"marked": cur.rowcount, **list_feeds(connect)}

    @router.post("/entries/{entry_id}/save")
    def api_save_entry(entry_id: str, body: SaveEntryBody | None = None) -> dict[str, Any]:
        return save_rss_entry_to_library(
            data_root=data_root(),
            connect=connect,
            public=public,
            web_importer=web_importer,
            entry_id=entry_id,
            mode=body.mode if body is not None else "auto",
        )

    @router.post("/opml/import")
    def api_import_opml(body: OpmlImportBody) -> dict[str, Any]:
        try:
            parsed_feeds = parse_opml_feeds(body.opml_xml)
        except ValueError as exc:
            raise Invalid(str(exc)) from exc

        imported = 0
        skipped = 0
        for item in parsed_feeds[:200]:
            try:
                # subscribe_feed validates again; an OPML file can never set the RSSHub host.
                subscribe_feed(
                    connect,
                    feed_url=item["feed_url"],
                    title=item["title"],
                    category=item["category"],
                    fetch_now=body.fetch_now,
                )
                imported += 1
            except DomainError:
                skipped += 1

        return {"imported_count": imported, "skipped_count": skipped, **list_feeds(connect)}

    @router.get("/opml/export")
    def api_export_opml() -> Response:
        feeds = list_feeds(connect)["feeds"]
        xml_text = export_opml_xml(feeds)
        return Response(
            xml_text,
            media_type="application/xml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="xuntu-rss-feeds.opml"'},
        )

    return router
