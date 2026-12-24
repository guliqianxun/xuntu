"""Routes of the feed inbox."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.errors import Conflict, DomainError, Invalid, NotFound
from xuntu.core.paper_types import PublicPaper
from xuntu.library.rss.discover import discover_feeds
from xuntu.library.rss.parse import MAX_KEYWORDS_CHARS, export_opml_xml, parse_opml_feeds
from xuntu.library.rss.save import load_entry_detail, save_rss_entry_to_library
from xuntu.library.rss.schedule import (
    RssScheduler,
    refresh_feed,
    subscribe_feed,
    update_feed_config,
    update_scheduler_config,
)
from xuntu.library.rss.store import (
    batch_update_rss_entries,
    ensure_rss_schema,
    feed_map,
    list_entries,
    list_feeds,
    preview_feed_filter,
    update_rss_entry,
)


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


def create_rss_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    public: PublicPaper,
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
