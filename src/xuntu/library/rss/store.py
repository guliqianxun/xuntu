"""The feed inbox in SQLite, kept apart from the library: its tables, and reading and writing their
rows."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any, Literal
from urllib.parse import urlsplit

from xuntu.core import paper_records
from xuntu.core.errors import Invalid, NotFound
from xuntu.library.answers import Feed, FeedsSummary, Scheduler
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.rss.parse import (
    _collapse_ws,
    _extract_arxiv_and_doi,
    _strip_arxiv_version,
    entry_passes_filter,
    parse_keywords,
)
from xuntu.library.rss_adapters import detect_source_kind
from xuntu.parsing.doi_lookup import normalize_exact_url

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

DEFAULT_INTERVAL_MINUTES = 360
MAX_UNCURATED_ENTRIES_PER_FEED = 500
UNCURATED_RETENTION_DAYS = 30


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


def _serialize_scheduler(sched_row: sqlite3.Row, next_due_at: float | None) -> Scheduler:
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


def _row_to_feed(row: sqlite3.Row, sched_row: sqlite3.Row | None = None) -> Feed:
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
    with closing(connect()) as db:
        ensure_rss_schema(db)
        return {**feeds_summary(db)}


def feeds_summary(db: sqlite3.Connection) -> FeedsSummary:
    """The subscriptions, their counts and the scheduler: what GET /api/rss/feeds returns. Only
    reads, so it fits in a read snapshot; the tables must exist (`ensure_rss_schema`)."""
    now = time.time()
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
    for pid, paper in paper_records.load_all(db).items():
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
