"""Local usage statistics and sanitized export: how features are used, and where requests fail.

All data stays on this machine unless the user explicitly exports a sanitized report.

Levels: `off`; `counts` (default) keeps per-feature counts per clock hour; `timeline` also keeps
each event's timestamp for 30 days, which shows the order people work in. Feature keys are
route templates (`api:PUT /api/papers/{ident}/pdf-annotations`) or fixed UI names
(`ui:reader.view`), never paper titles, text, notes, paths, URLs, or ids.
"""

from __future__ import annotations

import json
import platform
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.locale import tr
from xuntu.core.paper_types import paper_media_kind

USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_counts (
    hour INTEGER NOT NULL,
    feature TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (hour, feature)
);
CREATE TABLE IF NOT EXISTS usage_events (ts REAL NOT NULL, feature TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS usage_events_ts ON usage_events (ts);
CREATE TABLE IF NOT EXISTS usage_errors (
    hour INTEGER NOT NULL,
    feature TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (hour, feature, status_code)
);
CREATE TABLE IF NOT EXISTS usage_prefs (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    level TEXT NOT NULL
);
"""
REPORT_SCHEMA = "xuntu-usage-report@1"
Level = Literal["off", "counts", "timeline"]
RuntimeKind = Literal["desktop", "web", "unknown"]
DEFAULT_LEVEL: Level = "counts"
TIMELINE_DAYS = 30
STEP_GAP_SECONDS = 10 * 60  # two events further apart are not one sequence of work
MAX_EXPORT_EVENTS = 2000
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
COUNTED_GET_ROUTES = frozenset(
    {
        "/api/papers/{ident}/reading-export",
        "/api/papers/{ident}/canvas-export",
        "/api/papers/{ident}/bibtex",
        "/api/comparisons/{matrix_id}/export",
        "/api/migration/export",
        "/api/latex-macros/export",
    }
)
# Sent by the reader while scrolling, not by something the user did.
UNCOUNTED_ROUTES = frozenset(
    {
        "/api/papers/{ident}/reading-position",
        "/api/papers/{ident}/reading-time",
        # 寻之's memory of what it brought back stays out of usage stats altogether.
        "/api/analytics/recall",
        "/api/analytics/recall/mention",
        "/api/analytics/recall/mute",
    }
)
FEATURE_RE = re.compile(
    r"ui:[a-z0-9_.-]{1,64}|api:(?:GET|POST|PUT|PATCH|DELETE) /api/[A-Za-z0-9_{}/.-]{1,160}"
)


def ensure_tables(db: sqlite3.Connection) -> None:
    db.executescript(USAGE_SCHEMA)


def _table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table_name,)
    ).fetchone()
    return row is not None


def get_level(db: sqlite3.Connection) -> Level:
    row = db.execute("SELECT level FROM usage_prefs WHERE id = 1").fetchone()
    if row and row[0] in ("off", "counts", "timeline"):
        level: Level = row[0]
        return level
    return DEFAULT_LEVEL


def route_feature(method: str, route_path: str | None) -> str | None:
    """The feature key for an API call, or None when it is not a user action worth counting."""
    if not route_path or route_path.startswith("/api/usage"):
        return None
    if method in MUTATING and route_path not in UNCOUNTED_ROUTES:
        return f"api:{method} {route_path}"
    if method == "GET" and route_path in COUNTED_GET_ROUTES:
        return f"api:GET {route_path}"
    return None


def record(db: sqlite3.Connection, events: Iterable[tuple[str, float]]) -> int:
    """Store events at the current level. Returns how many were kept."""
    level = get_level(db)
    if level == "off":
        return 0
    kept = 0
    for feature, ts in events:
        if not FEATURE_RE.fullmatch(feature):
            continue
        db.execute(
            """
            INSERT INTO usage_counts (hour, feature, count) VALUES (?, ?, 1)
            ON CONFLICT(hour, feature) DO UPDATE SET count = count + 1
            """,
            (int(ts // 3600), feature),
        )
        if level == "timeline":
            db.execute("INSERT INTO usage_events (ts, feature) VALUES (?, ?)", (ts, feature))
        kept += 1
    if level == "timeline":
        db.execute("DELETE FROM usage_events WHERE ts < ?", (time.time() - TIMELINE_DAYS * 86400,))
    return kept


def record_error(db: sqlite3.Connection, feature: str, status_code: int, ts: float) -> bool:
    """Store an anonymized HTTP error bucket (no message, path, URL, or document content)."""
    if get_level(db) == "off":
        return False
    if not FEATURE_RE.fullmatch(feature) or status_code < 400 or status_code > 599:
        return False
    if not _table_exists(db, "usage_errors"):
        ensure_tables(db)
    db.execute(
        """
        INSERT INTO usage_errors (hour, feature, status_code, count) VALUES (?, ?, ?, 1)
        ON CONFLICT(hour, feature, status_code) DO UPDATE SET count = count + 1
        """,
        (int(ts // 3600), feature, int(status_code)),
    )
    return True


def _count_table(db: sqlite3.Connection, table_name: str, where_sql: str = "") -> int:
    if not _table_exists(db, table_name):
        return 0
    clause = f" WHERE {where_sql}" if where_sql else ""
    row = db.execute(f"SELECT COUNT(*) FROM {table_name}{clause}").fetchone()
    return int(row[0]) if row else 0


def collect_library_shape(db: sqlite3.Connection) -> dict[str, int]:
    """Anonymous integer counts describing library scale; never reads titles, quotes, or paths."""
    total_papers = 0
    pdf_papers = 0
    web_papers = 0
    parsed_papers = 0
    if _table_exists(db, "papers"):
        for (raw_payload,) in db.execute("SELECT payload FROM papers"):
            try:
                payload = json.loads(raw_payload)
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            total_papers += 1
            kind = paper_media_kind(payload)
            if kind == "web":
                web_papers += 1
                parsed_papers += 1
            else:
                pdf_papers += 1
                if payload.get("state") == "ready":
                    parsed_papers += 1

    return {
        "total_papers": total_papers,
        "pdf_papers": pdf_papers,
        "web_papers": web_papers,
        "parsed_papers": parsed_papers,
        "collections": _count_table(db, "collections"),
        "highlights": _count_table(db, "highlights"),
        "anchors": _count_table(db, "anchors"),
        "reading_guides": _count_table(db, "material_overviews", "COALESCE(example, 0) = 0"),
        "comparisons": _count_table(db, "comparison_matrices"),
        "verdicts": _count_table(db, "paper_verdicts"),
        "problems": _count_table(db, "paper_problems"),
        "rss_feeds": _count_table(db, "rss_feeds"),
        "rss_entries": _count_table(db, "rss_entries"),
        "agent_sessions": _count_table(db, "agent_sessions"),
    }


def _summarize_errors(
    db: sqlite3.Connection, since_hour: int, local: timezone
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(db, "usage_errors"):
        return 0, []
    rows = db.execute(
        "SELECT hour, feature, status_code, count FROM usage_errors WHERE hour >= ?",
        (since_hour,),
    ).fetchall()
    totals: Counter[tuple[str, int]] = Counter()
    error_days: defaultdict[tuple[str, int], set[str]] = defaultdict(set)
    for hour, feature, status_code, count in rows:
        day = datetime.fromtimestamp(hour * 3600, local).date().isoformat()
        key = (str(feature), int(status_code))
        totals[key] += int(count)
        error_days[key].add(day)
    items = [
        {
            "feature": feature,
            "status_code": status_code,
            "count": count,
            "days": len(error_days[(feature, status_code)]),
        }
        for (feature, status_code), count in totals.most_common()
    ]
    return sum(totals.values()), items


def _build_timeline_sessions(
    events: list[tuple[float, str]], local: timezone
) -> list[dict[str, Any]]:
    """Group recent timeline events into anonymous sessions with relative offsets."""
    if not events:
        return []
    clipped = events[-MAX_EXPORT_EVENTS:]
    sessions: list[dict[str, Any]] = []
    cur_start: float | None = None
    cur_last: float | None = None
    cur_events: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal cur_start, cur_last, cur_events
        if cur_start is None or cur_last is None or not cur_events:
            return
        moment = datetime.fromtimestamp(cur_start, local)
        sessions.append(
            {
                "day": moment.date().isoformat(),
                "hour": moment.hour,
                "duration_sec": max(0, int(round(cur_last - cur_start))),
                "events": cur_events,
            }
        )
        cur_start = None
        cur_last = None
        cur_events = []

    for ts, feature in clipped:
        if cur_start is None or cur_last is None or ts - cur_last > STEP_GAP_SECONDS:
            flush()
            cur_start = ts
            cur_last = ts
            cur_events = [{"feature": feature, "dt_sec": 0}]
        else:
            cur_events.append({"feature": feature, "dt_sec": max(0, int(round(ts - cur_start)))})
            cur_last = ts
    flush()
    return sessions


def summarize(
    db: sqlite3.Connection, days: int, tz_offset_minutes: int, *, step_limit: int = 15
) -> dict[str, Any]:
    """Totals, frequency tiers, activity by local hour and day, error buckets, and next steps.

    `tz_offset_minutes` is the browser's `Date#getTimezoneOffset()` (UTC minus local time).
    """
    now = time.time()
    since = now - days * 86400
    since_hour = int(since // 3600)
    local = timezone(timedelta(minutes=-tz_offset_minutes))
    rows = db.execute(
        "SELECT hour, feature, count FROM usage_counts WHERE hour >= ?", (since_hour,)
    ).fetchall()

    totals: Counter[str] = Counter()
    by_hour = [0] * 24
    by_day: Counter[str] = Counter()
    feature_days: defaultdict[str, set[str]] = defaultdict(set)
    for hour, feature, count in rows:
        moment = datetime.fromtimestamp(hour * 3600, local)
        day = moment.date().isoformat()
        totals[feature] += count
        by_hour[moment.hour] += count
        by_day[day] += count
        feature_days[feature].add(day)

    active_days = len(by_day)
    features = []
    for feature, count in totals.most_common():
        share = len(feature_days[feature]) / active_days if active_days else 0
        tier = "high" if share >= 0.5 else "regular" if share >= 0.2 else "occasional"
        features.append(
            {"feature": feature, "count": count, "days": len(feature_days[feature]), "tier": tier}
        )

    error_total, errors = _summarize_errors(db, since_hour, local)

    steps: Counter[tuple[str, str]] = Counter()
    events = db.execute(
        "SELECT ts, feature FROM usage_events WHERE ts >= ? ORDER BY ts", (since,)
    ).fetchall()
    for (ts_a, a), (ts_b, b) in zip(events, events[1:]):
        if a != b and ts_b - ts_a <= STEP_GAP_SECONDS:
            steps[(a, b)] += 1

    return {
        "level": get_level(db),
        "days": days,
        "active_days": active_days,
        "total": sum(totals.values()),
        "error_total": error_total,
        "features": features,
        "errors": errors,
        "by_hour": by_hour,
        "by_day": [{"day": day, "count": by_day[day]} for day in sorted(by_day)],
        "steps": [{"from": a, "to": b, "count": n} for (a, b), n in steps.most_common(step_limit)],
    }


def build_usage_report(
    db: sqlite3.Connection,
    *,
    days: int,
    tz_offset_minutes: int,
    app_version: str,
    runtime: RuntimeKind = "unknown",
    include_library_shape: bool = True,
) -> dict[str, Any]:
    """Build a self-contained, content-free usage report suitable for voluntary feedback export."""
    summary = summarize(db, days=days, tz_offset_minutes=tz_offset_minutes, step_limit=30)
    local = timezone(timedelta(minutes=-tz_offset_minutes))
    by_day = summary["by_day"]
    first_active_day = by_day[0]["day"] if by_day else None
    last_active_day = by_day[-1]["day"] if by_day else None

    timeline_sessions: list[dict[str, Any]] = []
    if summary["level"] == "timeline":
        since = time.time() - days * 86400
        raw_events = [
            (float(ts), str(feature))
            for ts, feature in db.execute(
                "SELECT ts, feature FROM usage_events WHERE ts >= ? ORDER BY ts", (since,)
            ).fetchall()
        ]
        timeline_sessions = _build_timeline_sessions(raw_events, local)

    return {
        "schema": REPORT_SCHEMA,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "app": {
            "name": "xuntu",
            "version": app_version,
            "os": platform.system() or "unknown",
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "runtime": runtime,
        },
        "privacy": {
            "local_only": True,
            "contains_document_content": False,
            "contains_paths_or_urls": False,
            "contains_credentials": False,
        },
        "library_shape": collect_library_shape(db) if include_library_shape else None,
        "period": {
            "days": days,
            "tz_offset_minutes": tz_offset_minutes,
            "level": summary["level"],
            "active_days": summary["active_days"],
            "first_active_day": first_active_day,
            "last_active_day": last_active_day,
        },
        "summary": {
            "total": summary["total"],
            "error_total": summary["error_total"],
            "features": summary["features"],
            "errors": summary["errors"],
            "by_hour": summary["by_hour"],
            "by_day": by_day,
            "steps": summary["steps"],
        },
        "timeline_sessions": timeline_sessions,
    }


def render_usage_report_markdown(report: dict[str, Any]) -> str:
    """Render a sanitized usage report as readable Markdown for quick privacy check & sharing."""
    app = report["app"]
    period = report["period"]
    summary = report["summary"]
    shape = report.get("library_shape")
    lines = [
        tr("# Xuntu 使用记录报告（脱敏）"),
        "",
        tr("- 协议：`{0}`", report["schema"]),
        tr("- 导出时间：`{0}`", report["exported_at"]),
        tr("- 版本与环境：`xuntu {0}` · `{1}` · `{2}`", app["version"], app["os"], app["runtime"]),
        tr(
            "- 统计窗口：近 `{0}` 天 · 记录级别：`{1}` · 活跃 `{2}` 天 · 成功操作 `{3}` 次 · 异常 `{4}` 次",
            period["days"],
            period["level"],
            period["active_days"],
            summary["total"],
            summary["error_total"],
        ),
        tr(
            "- 隐私边界：仅含固定功能键、HTTP 状态码与匿名整数规模，不含任何文档标题、原文、路径、URL 或密钥。"
        ),
        "",
    ]

    if isinstance(shape, dict):
        lines += [
            tr("## 馆藏规模（匿名计数）"),
            "",
            tr(
                "- 文档总数：{0}（PDF {1} · 网页 {2} · 已就绪 {3}）",
                shape["total_papers"],
                shape["pdf_papers"],
                shape["web_papers"],
                shape["parsed_papers"],
            ),
            tr(
                "- 精读沉淀：高亮 {0} · 固化锚点 {1} · 阅读指南 {2} · 判语 {3} · 问题标记 {4}",
                shape["highlights"],
                shape["anchors"],
                shape["reading_guides"],
                shape["verdicts"],
                shape["problems"],
            ),
            tr(
                "- 组织与综合：分类 {0} · 多篇对比 {1} · 订阅源 {2}（条目 {3}）· 寻之会话 {4}",
                shape["collections"],
                shape["comparisons"],
                shape["rss_feeds"],
                shape["rss_entries"],
                shape["agent_sessions"],
            ),
            "",
        ]

    lines += [tr("## 功能使用分布"), ""]
    features = summary["features"]
    if not features:
        lines.append(tr("（该时间范围内无记录）"))
    else:
        lines += [tr("| 功能键 | 层级 | 次数 | 活跃天数 |"), "| --- | --- | ---: | ---: |"]
        for item in features:
            lines.append(
                f"| `{item['feature']}` | {item['tier']} | {item['count']} | {item['days']} |"
            )
    lines.append("")

    errors = summary["errors"]
    if errors:
        lines += [
            tr("## 异常与失败分布"),
            "",
            tr("| 接口键 | 状态码 | 次数 | 出现天数 |"),
            "| --- | ---: | ---: | ---: |",
        ]
        for err in errors:
            lines.append(
                f"| `{err['feature']}` | {err['status_code']} | {err['count']} | {err['days']} |"
            )
        lines.append("")

    steps = summary["steps"]
    if steps:
        lines += [tr("## 常见连续操作（10 分钟内）"), ""]
        for step in steps[:20]:
            lines.append(tr("- `{0}` → `{1}`：**{2}** 次", step["from"], step["to"], step["count"]))
        lines.append("")

    sessions = report.get("timeline_sessions") or []
    if sessions:
        lines += [
            tr(
                "## 匿名工作流会话（共 {0} 段，展示最近 {1} 段）",
                len(sessions),
                min(len(sessions), 10),
            ),
            "",
        ]
        for sess in sessions[-10:]:
            seq = " → ".join(f"`{ev['feature']}`(+{ev['dt_sec']}s)" for ev in sess["events"][:12])
            if len(sess["events"]) > 12:
                seq += tr(" …（共 {0} 步）", len(sess["events"]))
            lines.append(f"- {sess['day']} {sess['hour']:02d}:00（{sess['duration_sec']}s）：{seq}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


class UsageEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feature: str = Field(max_length=200)
    ts: float


class UsageEventsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[UsageEvent] = Field(max_length=200)


class UsageLevelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Level


def create_usage_router(
    connect: Callable[[], sqlite3.Connection], *, app_version: str = "unknown"
) -> APIRouter:
    router = APIRouter(prefix="/api/usage")

    @router.post("/events")
    def post_events(body: UsageEventsBody):
        now = time.time()
        # Only UI events from the last day; a skewed clock must not write the future.
        events = [
            (e.feature, min(e.ts, now))
            for e in body.events
            if e.feature.startswith("ui:") and e.ts > now - 86400
        ]
        with closing(connect()) as db, db:
            return {"kept": record(db, events)}

    @router.get("/summary")
    def get_summary(
        days: int = Query(default=30, ge=1, le=365),
        tz_offset: int = Query(default=0, ge=-840, le=720),
    ):
        with closing(connect()) as db, db:
            return summarize(db, days, tz_offset)

    @router.get("/export")
    def export_usage(
        days: int = Query(default=30, ge=1, le=365),
        tz_offset: int = Query(default=0, ge=-840, le=720),
        format: Literal["json", "markdown"] = Query(default="json"),
        runtime: RuntimeKind = Query(default="unknown"),
        include_library_shape: bool = Query(default=True),
    ):
        with closing(connect()) as db:
            report = build_usage_report(
                db,
                days=days,
                tz_offset_minutes=tz_offset,
                app_version=app_version,
                runtime=runtime,
                include_library_shape=include_library_shape,
            )
        stamp = datetime.now(timezone(timedelta(minutes=-tz_offset))).strftime("%Y%m%d")
        if format == "markdown":
            body = render_usage_report_markdown(report)
            return Response(
                content=body.encode("utf-8"),
                media_type="text/markdown; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="xuntu-usage-report-{stamp}.md"',
                    "Cache-Control": "private, no-store",
                },
            )
        payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        return Response(
            content=payload.encode("utf-8"),
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="xuntu-usage-report-{stamp}.json"',
                "Cache-Control": "private, no-store",
            },
        )

    @router.put("/level")
    def put_level(body: UsageLevelBody):
        with closing(connect()) as db, db:
            db.execute(
                "INSERT INTO usage_prefs (id, level) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET level = excluded.level",
                (body.level,),
            )
            if body.level != "timeline":
                db.execute("DELETE FROM usage_events")  # timestamps exist only at that level
        return {"level": body.level}

    @router.delete("")
    def clear():
        with closing(connect()) as db, db:
            db.execute("DELETE FROM usage_counts")
            db.execute("DELETE FROM usage_events")
            if _table_exists(db, "usage_errors"):
                db.execute("DELETE FROM usage_errors")
        return {"ok": True}

    return router
