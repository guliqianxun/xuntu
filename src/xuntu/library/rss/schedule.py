"""Subscribing, refreshing a feed, and the thread that refreshes what is due."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from typing import Any, get_args
from urllib.parse import urlsplit

from xuntu.core import paper_records
from xuntu.core.errors import DomainError, Invalid, NotFound
from xuntu.library.rss.fetch import (
    FeedFetchError,
    _get_openalex,
    _origin,
    fetch_rss_conditional,
    resolve_rsshub_url,
    rsshub_base_url,
    validate_feed_url,
)
from xuntu.library.rss.parse import (
    RSSHUB_SCHEME,
    _collapse_ws,
    _enrich_entry,
    entry_passes_filter,
    keyword_terms,
    parse_feed_payload,
    store_keywords,
)
from xuntu.library.rss.store import (
    DEFAULT_INTERVAL_MINUTES,
    _collection_name,
    _compute_next_refresh,
    _library_lookup_maps,
    _prune_uncurated_entries_in_tx,
    _scheduler_row,
    ensure_rss_schema,
    list_feeds,
)
from xuntu.library.rss_adapters import (
    SourceKind,
    adapter_default_title,
    detect_source_kind,
    parse_adapter_payload,
    resolve_adapter_fetch_urls,
)
from xuntu.library.topic_recommend import recommend, search_text, topic_params
from xuntu.parsing.web_snapshot import SSRFBlockedError, WebSnapshotError

logger = logging.getLogger(__name__)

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


def _validate_feed_interval(value: int) -> int:
    if value in (-1, 0) or (15 <= value <= 10080):
        return value
    raise Invalid("定时搜集间隔须为 15–10080 分钟，或设为 0（跟随全局）/ -1（仅手动）")


def _recommend_for_collection(
    connect: Callable[[], sqlite3.Connection], feed_url: str, *, now: float
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    collection_id, keywords = topic_params(feed_url)
    with closing(connect()) as db:
        if _collection_name(db, collection_id) is None:
            raise ValueError("这个推荐源对应的分类已不存在，可退订后为新的分类重新订阅")
        filed = db.execute(
            """
            SELECT paper_id FROM local_memberships WHERE collection_id = ?
            UNION
            SELECT p.paper_id FROM paper_zotero_sources p
            JOIN zotero_memberships z
              ON p.source_id = z.source_id AND p.attachment_id = z.attachment_id
            WHERE z.collection_id = ?
            """,
            (collection_id, collection_id),
        )
        papers = list(paper_records.load_all(db, [row[0] for row in filed]).values())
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
