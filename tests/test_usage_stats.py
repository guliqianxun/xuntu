"""Local usage statistics: what is counted, error buckets, sanitized export, and route coverage."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core.usage_stats import (
    FEATURE_RE,
    REPORT_SCHEMA,
    build_usage_report,
    ensure_tables,
    record,
    record_error,
    route_feature,
    summarize,
)


def test_api_actions_are_counted_and_ui_events_are_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    with TestClient(main.app) as client:
        created = client.post(
            "/api/collections", json={"base_version": 0, "name": "Agents", "parent_id": None}
        )
        assert created.status_code == 201
        # Regular reads are ignored; failed writes stay out of `features` and land in `errors`.
        client.get("/api/library")
        assert client.delete("/api/papers/missing").status_code == 404

        now = time.time()
        kept = client.post(
            "/api/usage/events",
            json={
                "events": [
                    {"feature": "ui:reader.view", "ts": now},
                    {"feature": "ui:Reader View", "ts": now},  # not a feature key
                    {
                        "feature": "api:POST /api/collections",
                        "ts": now,
                    },  # only the server counts api
                    {"feature": "ui:reader.view", "ts": now - 3 * 86400},  # too old
                ]
            },
        )
        assert kept.json() == {"kept": 1}

        summary = client.get("/api/usage/summary").json()
        assert summary["level"] == "counts"
        assert {f["feature"]: f["count"] for f in summary["features"]} == {
            "api:POST /api/collections": 1,
            "ui:reader.view": 1,
        }
        assert summary["error_total"] == 1
        assert summary["errors"] == [
            {
                "feature": "api:DELETE /api/papers/{ident}",
                "status_code": 404,
                "count": 1,
                "days": 1,
            }
        ]
        assert summary["steps"] == []  # no timestamps are kept at the counts level

        # Turning statistics off stops recording; clearing deletes counts, events, and errors.
        assert client.put("/api/usage/level", json={"level": "off"}).status_code == 200
        off = client.post("/api/usage/events", json={"events": [{"feature": "ui:x", "ts": now}]})
        assert off.json() == {"kept": 0}
        assert len(client.get("/api/usage/summary").json()["features"]) == 2
        assert client.delete("/api/usage").status_code == 200
        cleared = client.get("/api/usage/summary").json()
        assert cleared["features"] == []
        assert cleared["errors"] == []
        assert cleared["error_total"] == 0


def test_counted_get_exports_and_ignored_reads() -> None:
    assert (
        route_feature("GET", "/api/papers/{ident}/reading-export")
        == "api:GET /api/papers/{ident}/reading-export"
    )
    assert (
        route_feature("GET", "/api/papers/{ident}/canvas-export")
        == "api:GET /api/papers/{ident}/canvas-export"
    )
    assert route_feature("GET", "/api/migration/export") == "api:GET /api/migration/export"
    assert route_feature("GET", "/api/library") is None
    assert route_feature("GET", "/api/usage/export") is None
    assert route_feature("POST", "/api/usage/events") is None


def test_summary_tiers_local_hours_and_next_steps(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "usage.sqlite3")
    ensure_tables(db)
    db.execute("INSERT INTO usage_prefs VALUES (1, 'timeline')")
    # 00:30 UTC on six consecutive days, ending yesterday.
    midnight = time.time() // 86400 * 86400
    days = [midnight - d * 86400 + 1800 for d in range(1, 7)]
    events = [("ui:reader.open", ts) for ts in days]  # every day
    events += [("ui:reader.search", days[0] + 60)]  # one day in six
    events += [("ui:reader.open", days[0] + 120), ("ui:agent.open", days[0] + 180)]
    events += [("ui:agent.open", days[0] + 3600)]  # an hour later: not the same sequence
    record(db, events)
    record_error(db, "api:POST /api/papers/{ident}/parse", 502, days[0] + 200)

    summary = summarize(db, days=30, tz_offset_minutes=-480)  # UTC+8
    tiers = {f["feature"]: f["tier"] for f in summary["features"]}
    assert tiers == {
        "ui:reader.open": "high",
        "ui:agent.open": "occasional",
        "ui:reader.search": "occasional",
    }
    assert summary["active_days"] == 6
    assert summary["by_hour"][8] == summary["total"] - 1  # 00:30 UTC is 08:30 in UTC+8
    assert summary["by_hour"][9] == 1
    assert {(s["from"], s["to"]): s["count"] for s in summary["steps"]} == {
        ("ui:reader.open", "ui:reader.search"): 1,
        ("ui:reader.search", "ui:reader.open"): 1,
        ("ui:reader.open", "ui:agent.open"): 1,
    }
    assert summary["error_total"] == 1
    assert summary["errors"][0]["status_code"] == 502

    report = build_usage_report(
        db, days=30, tz_offset_minutes=-480, app_version="0.2.0a4", runtime="desktop"
    )
    assert report["schema"] == REPORT_SCHEMA
    assert report["app"]["runtime"] == "desktop"
    assert len(report["timeline_sessions"]) == 7  # 6 daily sessions + 1 hour-later session
    last_two = report["timeline_sessions"][-2:]
    assert [ev["dt_sec"] for ev in last_two[0]["events"]] == [0, 60, 120, 180]
    assert [ev["dt_sec"] for ev in last_two[1]["events"]] == [0]


def test_usage_export_is_sanitized_and_supports_json_and_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    secret_title = "TOP-SECRET-CONFIDENTIAL-MANUSCRIPT-999"
    secret_url = "https://private.example.invalid/secret-token-xyz"

    with TestClient(main.app) as client:
        # Seed a paper row with sensitive strings to ensure export never leaks document metadata.
        with sqlite3.connect(tmp_path / "data" / "xuntu.sqlite3") as db:
            db.execute(
                "INSERT INTO papers (id, payload) VALUES (?, ?)",
                (
                    "p-secret-1",
                    json.dumps(
                        {
                            "id": "p-secret-1",
                            "title": secret_title,
                            "origin_url": secret_url,
                            "media_kind": "web",
                            "state": "ready",
                        }
                    ),
                ),
            )
            db.commit()

        assert client.put("/api/usage/level", json={"level": "timeline"}).status_code == 200
        assert (
            client.post(
                "/api/collections", json={"base_version": 0, "name": "SecretCol", "parent_id": None}
            ).status_code
            == 201
        )
        assert client.get("/api/migration/export?scope=metadata").status_code == 200
        assert client.delete("/api/papers/not-here").status_code == 404

        json_resp = client.get("/api/usage/export?format=json&days=30&tz_offset=-480&runtime=web")
        assert json_resp.status_code == 200
        assert json_resp.headers["cache-control"] == "private, no-store"
        assert 'filename="xuntu-usage-report-' in json_resp.headers["content-disposition"]
        assert secret_title not in json_resp.text
        assert secret_url not in json_resp.text
        assert "SecretCol" not in json_resp.text

        payload = json_resp.json()
        assert payload["schema"] == REPORT_SCHEMA
        assert payload["privacy"] == {
            "local_only": True,
            "contains_document_content": False,
            "contains_paths_or_urls": False,
            "contains_credentials": False,
        }
        assert payload["app"]["version"] == main.app.version
        assert payload["app"]["runtime"] == "web"
        assert payload["library_shape"]["total_papers"] == 1
        assert payload["library_shape"]["web_papers"] == 1
        assert payload["library_shape"]["collections"] == 1
        counts = {item["feature"]: item["count"] for item in payload["summary"]["features"]}
        assert counts["api:POST /api/collections"] == 1
        assert counts["api:GET /api/migration/export"] == 1
        assert payload["summary"]["error_total"] == 1
        assert len(payload["timeline_sessions"]) >= 1

        no_shape = client.get("/api/usage/export?format=json&include_library_shape=false").json()
        assert no_shape["library_shape"] is None

        md_resp = client.get("/api/usage/export?format=markdown&days=30&tz_offset=-480")
        assert md_resp.status_code == 200
        assert "Xuntu 使用记录报告（脱敏）" in md_resp.text
        assert "api:GET /api/migration/export" in md_resp.text
        assert "HTTP" not in md_resp.text or "404" in md_resp.text
        assert "404" in md_resp.text
        assert secret_title not in md_resp.text
        assert secret_url not in md_resp.text


def test_feature_labels_name_real_routes_and_valid_ui_keys() -> None:
    """Each `api:` key in the usage pane is a real route and every `ui:` key passes FEATURE_RE."""
    pane = Path(__file__).parents[1] / "apps/web/src/library/UsageHabitsPane.tsx"
    source = pane.read_text(encoding="utf-8")

    api_keys = re.findall(r"'api:([A-Z]+) ([^']+)'", source)
    assert api_keys
    routes = {
        (method.upper(), path)
        for path, operations in main.app.openapi()["paths"].items()
        for method in operations
    }
    assert [key for key in api_keys if key not in routes] == []

    ui_keys = re.findall(r"'(ui:[^']+)'", source)
    assert ui_keys
    assert [key for key in ui_keys if not FEATURE_RE.fullmatch(key)] == []
