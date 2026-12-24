"""Subscriptions, their entries (stars, follow-ups, kept cards) and the scheduler's settings.

A whole-library bundle carries them; a partial one leaves them at home (`keep_only`). Merging never
removes: a feed is matched by its URL, an entry by its feed and uid, and the later curation wins.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from typing import Any, get_args
from urllib.parse import urlsplit

from xuntu.core.errors import Invalid
from xuntu.library.rss.parse import (
    MAX_KEYWORD_LEN,
    MAX_KEYWORD_TERMS,
    MAX_KEYWORDS_CHARS,
    RSSHUB_SCHEME,
    keyword_terms,
    normalize_rsshub_route,
)
from xuntu.library.rss.store import DEFAULT_INTERVAL_MINUTES, ensure_rss_schema
from xuntu.library.rss_adapters import SourceKind
from xuntu.migration.common import Export, Merge, fetch_dicts

TABLES = ("rss_feeds", "rss_scheduler_state", "rss_entries")


def ensure(db: sqlite3.Connection) -> None:
    ensure_rss_schema(db)


def export(db: sqlite3.Connection, export: Export) -> None:
    exported_paper_ids = export.exported
    export.tables["rss_feeds"] = fetch_dicts(db, "rss_feeds", "id")
    export.tables["rss_scheduler_state"] = fetch_dicts(db, "rss_scheduler_state", "id")
    export.tables["rss_entries"] = [
        {
            **row,
            "saved_web_job_id": None,
            "saved_paper_id": (
                row.get("saved_paper_id")
                if isinstance(row.get("saved_paper_id"), str)
                and row.get("saved_paper_id") in exported_paper_ids
                else None
            ),
        }
        for row in fetch_dicts(db, "rss_entries", "feed_id, created_at, id")
    ]


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    merge_rss_tables(db, tables=merge.tables, valid_paper_ids=merge.paper_ids)


def _bundle_keywords(raw: Any) -> str:
    """Filter rules from a bundle, cut to what the editor accepts (terms, length, total)."""
    kept: list[str] = []
    for term in keyword_terms(raw):
        if len(kept) == MAX_KEYWORD_TERMS:
            break
        if len(term) <= MAX_KEYWORD_LEN and len(",".join([*kept, term])) <= MAX_KEYWORDS_CHARS:
            kept.append(term)
    return ",".join(kept)


def merge_rss_tables(
    db: sqlite3.Connection,
    *,
    tables: dict[str, Any],
    valid_paper_ids: set[str],
) -> None:
    """Non-destructively merge RSS subscriptions, entries, follow-up timers, and scheduler config."""
    for srow in tables.get("rss_scheduler_state") or []:
        if not isinstance(srow, dict):
            continue
        local_sched = db.execute(
            "SELECT configured_at FROM rss_scheduler_state WHERE id = 1"
        ).fetchone()
        in_cfg_ts = float(srow.get("configured_at") or 0.0)
        if local_sched is not None and in_cfg_ts > float(local_sched["configured_at"] or 0.0):
            interval = int(srow.get("default_interval_minutes") or DEFAULT_INTERVAL_MINUTES)
            bounded_interval = max(15, min(interval, 10080))
            db.execute(
                """
                UPDATE rss_scheduler_state
                SET enabled = ?, default_interval_minutes = ?, configured_at = ?
                WHERE id = 1
                """,
                (1 if srow.get("enabled", 1) else 0, bounded_interval, in_cfg_ts),
            )
        break

    existing_feed_ids = {str(r["id"]) for r in db.execute("SELECT id FROM rss_feeds")}
    feed_id_remap: dict[str, str] = {}
    now = time.time()

    for frow in tables.get("rss_feeds") or []:
        if not isinstance(frow, dict):
            continue
        src_id = str(frow.get("id") or "").strip()
        feed_url = str(frow.get("feed_url") or "").strip()
        if not src_id or not feed_url:
            continue
        if feed_url.lower().startswith(RSSHUB_SCHEME):
            try:
                feed_url = normalize_rsshub_route(feed_url)
            except Invalid:
                continue
        else:
            parsed_url = urlsplit(feed_url)
            if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.netloc:
                continue
        # Older bundles have no filter columns: empty means "keep everything". Each column is
        # cleaned on its own and cut to the limits instead of being refused.
        include_kw, exclude_kw = (
            _bundle_keywords(frow.get(col)) for col in ("include_keywords", "exclude_keywords")
        )

        existing_feed = db.execute(
            "SELECT id, updated_at FROM rss_feeds WHERE feed_url = ?",
            (feed_url,),
        ).fetchone()
        if existing_feed is None:
            existing_feed = db.execute(
                "SELECT id, updated_at FROM rss_feeds WHERE id = ?",
                (src_id,),
            ).fetchone()

        in_updated = float(frow.get("updated_at") or now)
        in_interval = int(frow.get("refresh_interval_minutes") or 0)
        if in_interval not in (-1, 0) and not (15 <= in_interval <= 10080):
            in_interval = 0
        source_kind = str(frow.get("source_kind") or "rss")
        if source_kind not in get_args(SourceKind):
            source_kind = "rss"

        if existing_feed is not None:
            target_id = str(existing_feed["id"])
            feed_id_remap[src_id] = target_id
            if in_updated > float(existing_feed["updated_at"] or 0.0):
                db.execute(
                    """
                    UPDATE rss_feeds
                    SET title = ?, site_url = ?, category = ?, source_kind = ?,
                        refresh_interval_minutes = ?, next_refresh_at = ?,
                        config_updated_at = ?, updated_at = ?,
                        include_keywords = ?, exclude_keywords = ?
                    WHERE id = ?
                    """,
                    (
                        str(frow.get("title") or feed_url),
                        str(frow.get("site_url") or ""),
                        str(frow.get("category") or ""),
                        source_kind,
                        in_interval,
                        frow.get("next_refresh_at"),
                        float(frow.get("config_updated_at") or in_updated),
                        in_updated,
                        include_kw,
                        exclude_kw,
                        target_id,
                    ),
                )
        else:
            target_id = src_id
            feed_id_remap[src_id] = target_id
            existing_feed_ids.add(target_id)
            db.execute(
                """
                INSERT INTO rss_feeds (
                    id, title, feed_url, site_url, category, source_kind,
                    refresh_interval_minutes, next_refresh_at, config_updated_at,
                    etag, last_modified, last_checked_at, last_error, created_at, updated_at,
                    include_keywords, exclude_keywords
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    target_id,
                    str(frow.get("title") or feed_url),
                    feed_url,
                    str(frow.get("site_url") or ""),
                    str(frow.get("category") or ""),
                    source_kind,
                    in_interval,
                    frow.get("next_refresh_at"),
                    float(frow.get("config_updated_at") or in_updated),
                    float(frow.get("created_at") or in_updated),
                    in_updated,
                    include_kw,
                    exclude_kw,
                ),
            )

    for erow in tables.get("rss_entries") or []:
        if not isinstance(erow, dict):
            continue
        src_feed_id = str(erow.get("feed_id") or "").strip()
        entry_uid = str(erow.get("entry_uid") or "").strip()
        target_feed_id = feed_id_remap.get(src_feed_id) or (
            src_feed_id if src_feed_id in existing_feed_ids else ""
        )
        if not target_feed_id or not entry_uid:
            continue

        raw_saved = erow.get("saved_paper_id")
        in_saved_pid = (
            str(raw_saved) if isinstance(raw_saved, str) and raw_saved in valid_paper_ids else None
        )
        in_created = float(erow.get("created_at") or now)
        in_last_seen = float(erow.get("last_seen_at") or in_created)
        in_curated = float(erow["curated_at"]) if erow.get("curated_at") is not None else None
        in_follow_up = float(erow["follow_up_at"]) if erow.get("follow_up_at") is not None else None
        in_follow_note = str(erow.get("follow_up_note") or "")
        in_starred = 1 if erow.get("is_starred") else 0
        in_read = 1 if erow.get("is_read") else 0
        # Kept model card / README (absent in older packages): fill in, never overwrite a local copy.
        keep_detail = (
            "UPDATE rss_entries SET detail_md = ?, detail_fetched_at = ?"
            " WHERE feed_id = ? AND entry_uid = ? AND detail_fetched_at IS NULL AND ? IS NOT NULL",
            (
                erow.get("detail_md"),
                erow.get("detail_fetched_at"),
                target_feed_id,
                entry_uid,
                erow.get("detail_fetched_at"),
            ),
        )

        existing_entry = db.execute(
            """
            SELECT id, is_starred, saved_paper_id, curated_at, last_seen_at, created_at
            FROM rss_entries
            WHERE feed_id = ? AND entry_uid = ?
            """,
            (target_feed_id, entry_uid),
        ).fetchone()
        if existing_entry is None:
            eid = str(erow.get("id") or "").strip() or f"rsse_{uuid.uuid4().hex[:16]}"
            if db.execute("SELECT 1 FROM rss_entries WHERE id = ?", (eid,)).fetchone() is not None:
                eid = f"rsse_{uuid.uuid4().hex[:16]}"
            db.execute(
                """
                INSERT INTO rss_entries (
                    id, feed_id, entry_uid, title, link, summary, authors_json,
                    published_at, published_ts, arxiv_id, doi, html_url, pdf_url,
                    is_read, is_starred, saved_paper_id, saved_web_job_id,
                    last_seen_at, curated_at, follow_up_at, follow_up_note, metrics_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    target_feed_id,
                    entry_uid,
                    str(erow.get("title") or entry_uid),
                    str(erow.get("link") or ""),
                    str(erow.get("summary") or ""),
                    str(erow.get("authors_json") or "[]"),
                    str(erow.get("published_at") or ""),
                    float(erow.get("published_ts") or 0.0),
                    erow.get("arxiv_id"),
                    erow.get("doi"),
                    erow.get("html_url"),
                    erow.get("pdf_url"),
                    in_read,
                    in_starred,
                    in_saved_pid,
                    in_last_seen,
                    in_curated,
                    in_follow_up,
                    in_follow_note,
                    str(erow.get("metrics_json") or "{}"),
                    in_created,
                ),
            )
            db.execute(*keep_detail)
            continue

        db.execute(*keep_detail)

        merged_starred = 1 if (int(existing_entry["is_starred"] or 0) or in_starred) else 0
        ex_saved_raw = existing_entry["saved_paper_id"]
        ex_saved = (
            str(ex_saved_raw)
            if isinstance(ex_saved_raw, str) and ex_saved_raw in valid_paper_ids
            else None
        )
        merged_saved = ex_saved or in_saved_pid
        ex_curated = (
            float(existing_entry["curated_at"])
            if existing_entry["curated_at"] is not None
            else None
        )
        merged_last_seen = max(
            float(existing_entry["last_seen_at"] or existing_entry["created_at"] or 0.0),
            in_last_seen,
        )
        if (in_curated or 0.0) > (ex_curated or 0.0):
            db.execute(
                """
                UPDATE rss_entries
                SET is_read = ?, is_starred = ?, saved_paper_id = ?,
                    follow_up_at = ?, follow_up_note = ?, curated_at = ?,
                    last_seen_at = ?, metrics_json = ?
                WHERE id = ?
                """,
                (
                    in_read,
                    merged_starred,
                    merged_saved,
                    in_follow_up,
                    in_follow_note,
                    in_curated,
                    merged_last_seen,
                    str(erow.get("metrics_json") or "{}"),
                    existing_entry["id"],
                ),
            )
        else:
            db.execute(
                """
                UPDATE rss_entries
                SET is_starred = ?, saved_paper_id = ?, last_seen_at = ?
                WHERE id = ?
                """,
                (merged_starred, merged_saved, merged_last_seen, existing_entry["id"]),
            )
