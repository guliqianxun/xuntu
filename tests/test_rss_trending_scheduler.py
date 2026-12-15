"""Tests for HF/GitHub Trending adapters, Three-Timestamp Inbox, Scheduler, and follow-up flow."""

from __future__ import annotations

import json
import socket
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from xuntu import main
from xuntu.core.errors import Invalid
from xuntu.library import rss_adapters, rss_feeds
from xuntu.parsing import web_import_worker, web_snapshot
from xuntu.reader import web_reader


def _public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )


def test_hf_and_github_trending_adapters_and_iso_week_fallback() -> None:
    assert (
        rss_adapters.detect_source_kind("https://huggingface.co/api/daily_papers?limit=40")
        == "hf_papers"
    )
    assert (
        rss_adapters.detect_source_kind("https://huggingface.co/api/models?sort=trending")
        == "hf_models"
    )
    assert (
        rss_adapters.detect_source_kind("https://huggingface.co/api/spaces?sort=trending")
        == "hf_models"
    )
    assert (
        rss_adapters.detect_source_kind("https://github.com/trending/python?since=weekly")
        == "github_trending"
    )
    assert rss_adapters.detect_source_kind("https://rss.arxiv.org/rss/cs.AI") == "rss"

    ref_ts = 1_770_000_000.0
    dt = datetime.fromtimestamp(ref_ts, tz=timezone.utc)
    cur_iso = dt.isocalendar()
    prev_iso = (dt - timedelta(days=7)).isocalendar()
    urls = rss_adapters.resolve_adapter_fetch_urls(
        "https://huggingface.co/api/daily_papers?period=weekly",
        "hf_papers",
        now=ref_ts,
    )
    assert urls == [
        f"https://huggingface.co/api/daily_papers?week={cur_iso.year}-W{cur_iso.week:02d}",
        f"https://huggingface.co/api/daily_papers?week={prev_iso.year}-W{prev_iso.week:02d}",
    ]
    assert rss_adapters.resolve_adapter_fetch_urls(
        "https://huggingface.co/api/models?sort=trending&limit=30",
        "hf_models",
        now=ref_ts,
    ) == ["https://huggingface.co/api/models?sort=trendingScore&limit=30&full=true&cardData=true"]
    assert rss_adapters.resolve_adapter_fetch_urls(
        "https://huggingface.co/api/spaces?sort=trending&limit=30",
        "hf_models",
        now=ref_ts,
    ) == ["https://huggingface.co/api/spaces?sort=trendingScore&limit=30&full=true&cardData=true"]

    hf_payload = json.dumps(
        [
            {
                "paper": {
                    "id": "2602.10001",
                    "title": "Low Vote Paper",
                    "summary": "Baseline method",
                    "authors": [{"name": "Alice"}],
                    "upvotes": 12,
                },
                "submittedOnDailyAt": "2026-02-10T08:00:00.000Z",
                "numComments": 2,
            },
            {
                "paper": {
                    "id": "2602.10002",
                    "title": "Top Reasoning Agent",
                    "aiSummary": "Outperforms baselines on long-horizon tasks",
                    "summary": "Full abstract body.",
                    "authors": [{"name": "Bob"}, "Carol"],
                    "upvotes": 95,
                    "githubRepo": "https://github.com/org/top-agent",
                    "githubStars": 1420,
                },
                "submittedOnDailyAt": "2026-02-11T12:30:00.000Z",
                "numComments": 9,
            },
        ]
    )
    parsed_weekly = rss_adapters.parse_hf_papers_json(hf_payload, period="weekly")
    assert parsed_weekly["title"] == "HF Daily Papers（周榜）"
    assert [e["title"] for e in parsed_weekly["entries"]] == [
        "Top Reasoning Agent",
        "Low Vote Paper",
    ]
    top_entry = parsed_weekly["entries"][0]
    assert top_entry["html_url"] == "https://arxiv.org/html/2602.10002"
    assert top_entry["pdf_url"] == "https://arxiv.org/pdf/2602.10002"
    assert top_entry["summary"] == "Full abstract body."
    assert top_entry["metrics"]["ai_summary"] == "Outperforms baselines on long-horizon tasks"
    assert top_entry["metrics"]["upvotes"] == 95
    assert top_entry["metrics"]["num_comments"] == 9
    assert top_entry["metrics"]["github_repo"] == "https://github.com/org/top-agent"
    assert top_entry["metrics"]["github_stars"] == 1420

    hf_models_payload = json.dumps(
        [
            {
                "id": "org/vlm-reader",
                "tags": ["vision-language", "arxiv:2602.01234"],
                "likes": 310,
                "downloads": 58000,
                "trendingScore": 845,
                "pipeline_tag": "image-text-to-text",
                "createdAt": "2026-02-12T04:15:00Z",
            }
        ]
    )
    models_res = rss_adapters.parse_hf_models_json(hf_models_payload, is_space=True)
    assert models_res["title"] == "HF Trending Spaces（热门）"
    m_entry = models_res["entries"][0]
    assert m_entry["link"] == "https://huggingface.co/spaces/org/vlm-reader"
    assert m_entry["html_url"] == "https://arxiv.org/html/2602.01234"
    assert m_entry["pdf_url"] == "https://arxiv.org/pdf/2602.01234"
    assert m_entry["metrics"] == {
        "kind": "space",
        "likes": 310,
        "downloads": 58000,
        "trending_score": 845,
        "pipeline_tag": "image-text-to-text",
    }

    # A model card says what the model is from Hub metadata alone: no page scraping.
    card_entry = rss_adapters.parse_hf_models_json(
        json.dumps(
            [
                {
                    "id": "org/coder-7b",
                    "pipeline_tag": "text-generation",
                    "library_name": "transformers",
                    "tags": ["transformers", "text-generation", "region:us", "agent"],
                    "gated": "manual",
                    "siblings": [
                        {"rfilename": "model.safetensors"},
                        {"rfilename": "coder-7b.Q4_K_M.gguf"},
                        {"rfilename": ".eval_results/swe-bench.yaml"},
                    ],
                    "cardData": {
                        "license": "apache-2.0",
                        "base_model": "org/base-7b",
                        "base_model_relation": "finetune",
                        "language": ["en", "zh"],
                        "model-index": [{"results": [{"dataset": {"name": "HumanEval"}}]}],
                    },
                }
            ]
        )
    )["entries"][0]
    assert card_entry["metrics"] == {
        "kind": "model",
        "likes": 0,
        "downloads": 0,
        "pipeline_tag": "text-generation",
        "library": "transformers",
        "license": "apache-2.0",
        "base_model": "org/base-7b（finetune）",
        "languages": ["en", "zh"],
        "formats": ["GGUF", "safetensors"],
        "evals": ["swe-bench", "HumanEval"],
        "gated": True,
        "file_count": 3,
    }
    assert card_entry["summary"] == (
        "任务类型：text-generation · 框架：transformers · 基座：org/base-7b（finetune）"
        " · 许可：apache-2.0 · 语言：en, zh · 格式：GGUF, safetensors"
        " · 评测：swe-bench, HumanEval · 需申请访问 · 标签：agent"
    )

    # Long abstracts (>1600 chars) are retained cleanly without premature truncation
    long_abstract = "word " * 500
    assert len(rss_feeds._clean_summary(long_abstract)) > 2000

    # Legacy HF sort=trending URLs are healed on schema init
    import sqlite3

    mem = sqlite3.connect(":memory:")
    rss_feeds.ensure_rss_schema(mem)
    mem.execute(
        """
        INSERT INTO rss_feeds (id, title, feed_url, last_error, created_at, updated_at)
        VALUES ('f_old', 'HF Models', 'https://huggingface.co/api/models?sort=trending&limit=30', 'HTTP 400', 1.0, 1.0)
        """
    )
    mem.commit()
    rss_feeds.ensure_rss_schema(mem)
    healed = mem.execute("SELECT feed_url, last_error FROM rss_feeds WHERE id = 'f_old'").fetchone()
    assert healed == ("https://huggingface.co/api/models?sort=trendingScore&limit=30", None)
    mem.close()

    gh_html = """
    <html><body>
      <article class="Box-row">
        <h2><a href="/org/fast-vlm">org / fast-vlm</a></h2>
        <p>Compact multimodal reasoning engine</p>
        <span itemprop="programmingLanguage">Python</span>
        <a href="/org/fast-vlm/stargazers">1,250</a>
        <a href="/org/fast-vlm/forks">88</a>
        <span class="float-sm-right">412 stars this week</span>
      </article>
      <article class="Box-row">
        <h2><a href="/foo/nano-rag">foo / nano-rag</a></h2>
        <p>Minimalist vector retrieval</p>
        <a href="/foo/nano-rag/stargazers">520</a>
        <span class="text-sm-right">90 stars today</span>
      </article>
    </body></html>
    """
    gh_weekly = rss_adapters.parse_github_trending_html(
        gh_html, since="weekly", language_hint="python", fetched_at=ref_ts
    )
    assert gh_weekly["title"] == "GitHub Trending · python（周榜）"
    assert len(gh_weekly["entries"]) == 2
    assert gh_weekly["entries"][0]["title"] == "org/fast-vlm"
    assert gh_weekly["entries"][0]["link"] == "https://github.com/org/fast-vlm"
    assert gh_weekly["entries"][0]["metrics"] == {
        "period": "weekly",
        "language": "Python",
        "total_stars": 1250,
        "period_stars": 412,
        "forks": 88,
    }
    gh_daily = rss_adapters.parse_github_trending_html(gh_html, since="daily", fetched_at=ref_ts)
    assert gh_daily["entries"][1]["metrics"]["period"] == "daily"
    assert gh_daily["entries"][1]["metrics"]["period_stars"] == 90


def test_github_readme_markdown_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _public_dns(monkeypatch)
    monkeypatch.setattr(
        web_import_worker,
        "_try_fetch_github_readme",
        lambda owner, repo, *, timeout: (
            f"# {owner}/{repo}\n\n"
            "![arch](docs/arch.png)\n\n"
            "Read the [Guide](docs/guide.md) for setup.\n"
        ),
    )

    fmt, snapshot = web_import_worker.run_web_import_pipeline(
        url="https://github.com/org/awesome-vlm",
        title="awesome-vlm",
        archive_images=False,
        data_root=tmp_path / "data",
    )
    assert fmt == "markdown"
    serialized = json.dumps(snapshot, ensure_ascii=False)
    assert "https://raw.githubusercontent.com/org/awesome-vlm/HEAD/docs/arch.png" in serialized
    assert "https://raw.githubusercontent.com/org/awesome-vlm/HEAD/docs/guide.md" in serialized

    # No README -> explicit failure, never an HTML scrape of the repo page
    monkeypatch.setattr(
        web_import_worker, "_try_fetch_github_readme", lambda owner, repo, *, timeout: None
    )
    with pytest.raises(web_snapshot.WebSnapshotError, match="不做 HTML 抓取"):
        web_import_worker.run_web_import_pipeline(
            url="https://github.com/org/awesome-vlm",
            title="awesome-vlm",
            archive_images=False,
            data_root=tmp_path / "data",
        )


def test_inbox_three_timestamps_scheduler_followup_batch_and_xunzhi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)
    _public_dns(monkeypatch)

    state = {"upvotes": 42, "gh_stars": 120, "calls": []}
    submitted_jobs: list[dict[str, object]] = []

    def _fake_fetch_conditional(url: str, *, etag: str = "", last_modified: str = "", **_kw):
        rss_feeds.validate_public_url(url)
        state["calls"].append(url)
        if "daily_papers" in url and "week=" in url:
            candidate_urls = rss_adapters.resolve_adapter_fetch_urls(
                "https://huggingface.co/api/daily_papers?period=weekly",
                "hf_papers",
                now=time.time(),
            )
            # First candidate (cur_week) returns empty to exercise prev_week fallback
            if url == candidate_urls[0]:
                return {
                    "not_modified": False,
                    "status": 200,
                    "etag": "",
                    "last_modified": "",
                    "content_type": "application/json",
                    "body": b"[]",
                }
            payload = [
                {
                    "paper": {
                        "id": "2602.77889",
                        "title": "Agentic Scientific Reading",
                        "summary": "Structured framework for reading papers.",
                        "authors": [{"name": "Lin"}],
                        "upvotes": state["upvotes"],
                        "githubRepo": "https://github.com/org/paper-code",
                        "githubStars": 880,
                    },
                    "submittedOnDailyAt": "2026-02-18T10:15:00Z",
                    "numComments": 5,
                }
            ]
            return {
                "not_modified": False,
                "status": 200,
                "etag": "",
                "last_modified": "",
                "content_type": "application/json",
                "body": json.dumps(payload).encode("utf-8"),
            }

        if "github.com/trending" in url:
            html_body = f"""
            <article class="Box-row">
              <h2><a href="/org/trending-tool">org / trending-tool</a></h2>
              <p>Research helper CLI</p>
              <span itemprop="programmingLanguage">Rust</span>
              <a href="/org/trending-tool/stargazers">990</a>
              <span class="float-sm-right">{state["gh_stars"]} stars today</span>
            </article>
            """.encode("utf-8")
            return {
                "not_modified": False,
                "status": 200,
                "etag": "",
                "last_modified": "",
                "content_type": "text/html",
                "body": html_body,
            }

        raise AssertionError(f"Unexpected test fetch URL: {url}")

    def _fake_web_submit(*, url: str, title: str = "", archive_images: bool = True):
        job = {
            "job_id": f"wjob_{len(submitted_jobs) + 1}",
            "url": url,
            "title": title,
            "archive_images": archive_images,
            "status": "queued",
            "progress": "排队中",
            "error": None,
            "paper": None,
            "created_at": 100.0,
            "updated_at": 100.0,
        }
        submitted_jobs.append(job)
        return job

    monkeypatch.setattr(rss_feeds, "fetch_rss_conditional", _fake_fetch_conditional)
    monkeypatch.setattr(main.WEB_IMPORTER, "submit", _fake_web_submit)

    with TestClient(main.app) as client:
        # 1) Subscribe HF Weekly (verifying prev_week ISO fallback) & GitHub Daily
        hf_sub = client.post(
            "/api/rss/feeds",
            json={
                "feed_url": "https://huggingface.co/api/daily_papers?period=weekly",
                "fetch_now": True,
            },
        )
        assert hf_sub.status_code == 201, hf_sub.text
        hf_feed = hf_sub.json()["feed"]
        assert hf_sub.json()["added_entries"] == 1
        assert len(state["calls"]) == 2  # tried cur_week then prev_week fallback

        gh_sub = client.post(
            "/api/rss/feeds",
            json={"feed_url": "https://github.com/trending?since=daily", "fetch_now": True},
        )
        assert gh_sub.status_code == 201, gh_sub.text

        # Check initial Three-Timestamp contract
        entries = client.get("/api/rss/entries", params={"view": "all"}).json()["items"]
        hf_entry = next(e for e in entries if e["feed_id"] == hf_feed["id"])
        gh_entry = next(e for e in entries if e["source_kind"] == "github_trending")
        assert hf_entry["published_at"] == "2026-02-18"

        # Repo pages are link-only: bookmark, no automatic web snapshot
        assert gh_entry["link_only"] is True and hf_entry["link_only"] is False
        auto_gh = client.post(f"/api/rss/entries/{gh_entry['id']}/save", json={"mode": "auto"})
        assert auto_gh.status_code == 422, auto_gh.text
        assert hf_entry["published_ts"] > 0
        orig_created_at = hf_entry["created_at"]
        assert orig_created_at > 0
        assert hf_entry["curated_at"] is None
        assert hf_entry["metrics"]["upvotes"] == 42

        # 2) Re-refresh with changed upvotes preserves immutable created_at while bumping last_seen_at
        time.sleep(0.02)
        state["upvotes"] = 188
        ref = client.post(f"/api/rss/feeds/{hf_feed['id']}/refresh")
        assert ref.status_code == 200
        refetched = next(
            e
            for e in client.get("/api/rss/entries", params={"view": "all"}).json()["items"]
            if e["id"] == hf_entry["id"]
        )
        assert refetched["created_at"] == orig_created_at
        assert refetched["last_seen_at"] >= orig_created_at
        assert refetched["metrics"]["upvotes"] == 188

        # 3) Per-feed config & Scheduler timer endpoints + direct run_due_once
        patch_feed = client.patch(
            f"/api/rss/feeds/{hf_feed['id']}",
            json={"refresh_interval_minutes": 60},
        )
        assert patch_feed.status_code == 200
        updated_hf_feed = next(f for f in patch_feed.json()["feeds"] if f["id"] == hf_feed["id"])
        assert updated_hf_feed["refresh_interval_minutes"] == 60
        assert updated_hf_feed["config_updated_at"] >= hf_feed["config_updated_at"]

        put_sched = client.put(
            "/api/rss/scheduler",
            json={"enabled": True, "default_interval_minutes": 180},
        )
        assert put_sched.status_code == 200
        sched = put_sched.json()["scheduler"]
        assert sched["enabled"] is True
        assert sched["default_interval_minutes"] == 180
        assert sched["configured_at"] > 0

        run_force = client.post("/api/rss/scheduler/run", json={"force_all": True})
        assert run_force.status_code == 200
        assert run_force.json()["ran_feeds"] == 2
        assert run_force.json()["scheduler"]["last_run_at"] > 0

        state["gh_stars"] = 333
        due_res = main.RSS_SCHEDULER.run_due_once(now=time.time() + 100_000.0)
        assert due_res["ran_feeds"] == 2

        # 4) Follow-up due filter + curated_at timestamp + batch clear
        past_ts = time.time() - 10.0
        fu_res = client.patch(
            f"/api/rss/entries/{gh_entry['id']}",
            json={"follow_up_at": past_ts, "follow_up_note": "精读实验章节"},
        )
        assert fu_res.status_code == 200
        fu_item = fu_res.json()
        assert fu_item["curated_at"] is not None
        assert fu_item["follow_up_due"] is True
        assert fu_item["follow_up_note"] == "精读实验章节"

        feeds_summary = client.get("/api/rss/feeds").json()
        assert feeds_summary["due_follow_up_count"] == 1
        assert feeds_summary["pending_follow_up_count"] == 1

        due_entries = client.get("/api/rss/entries", params={"view": "follow_up_due"}).json()
        assert [e["id"] for e in due_entries["items"]] == [gh_entry["id"]]

        batch_clear = client.post(
            "/api/rss/entries/batch",
            json={"entry_ids": [gh_entry["id"]], "action": "clear_follow_up"},
        )
        assert batch_clear.status_code == 200
        assert batch_clear.json()["updated_count"] == 1
        assert batch_clear.json()["due_follow_up_count"] == 0

        # 5) Save HF entry's associated GitHub repo via mode="github_repo"
        save_gh = client.post(
            f"/api/rss/entries/{hf_entry['id']}/save",
            json={"mode": "github_repo"},
        )
        assert save_gh.status_code == 200, save_gh.text
        assert save_gh.json()["kind"] == "web_job"
        assert submitted_jobs[-1]["url"] == "https://github.com/org/paper-code"

        # 6) Exercise 「寻之」 follow-up preview-then-confirm proposal
        def scripted_followup_agent(messages, _info: AgentInfo):
            tool_returns = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if not tool_returns:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="propose_follow_up_rss_entries",
                            args={
                                "entry_ids": [gh_entry["id"]],
                                "delay_hours": 12.0,
                                "note": "周报重点复盘",
                            },
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart(content="已生成设置跟进提醒的操作建议。")])

        monkeypatch.setattr(
            main.PI_AGENT, "_model_override", FunctionModel(scripted_followup_agent)
        )
        chat = client.post(
            "/api/agent/chat", json={"message": "帮我把刚才的 GitHub 热榜设为 12 小时后跟进"}
        )
        assert chat.status_code == 200, chat.text
        prop = chat.json()["message"]["proposals"][0]
        assert prop["action_type"] == "follow_up_rss_entries"

        # Preview must NOT set follow_up_at before confirmation
        assert client.get("/api/rss/feeds").json()["pending_follow_up_count"] == 0

        confirmed = client.post(f"/api/agent/proposals/{prop['proposal_id']}/confirm")
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["proposal"]["status"] == "executed"

        after_confirm = client.get("/api/rss/entries", params={"view": "follow_up"}).json()
        assert len(after_confirm["items"]) == 1
        assert after_confirm["items"][0]["id"] == gh_entry["id"]
        assert after_confirm["items"][0]["follow_up_note"] == "周报重点复盘"


def test_storage_lifecycle_and_library_reference_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_a = tmp_path / "data_a"
    lib_a = tmp_path / "lib_a"
    lib_a.mkdir()
    monkeypatch.setattr(main, "DATA", data_a)
    monkeypatch.setattr(main, "LIBRARY", lib_a)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)
    _public_dns(monkeypatch)

    gh_html_items = [
        ("org/alpha-tool", "Alpha release note", 200),
        ("org/beta-tool", "Beta release note", 150),
    ]

    def _fake_fetch_feed(url: str, *, etag: str = "", last_modified: str = "", **_kw):
        rss_feeds.validate_public_url(url)
        rows_html = "\n".join(
            f"""
            <article class="Box-row">
              <h2><a href="/{repo}">{repo}</a></h2>
              <p>{summary}</p>
              <span itemprop="programmingLanguage">Python</span>
              <a href="/{repo}/stargazers">1,000</a>
              <span class="float-sm-right">{stars} stars today</span>
            </article>
            """
            for repo, summary, stars in gh_html_items
        )
        return {
            "not_modified": False,
            "status": 200,
            "etag": "",
            "last_modified": "",
            "content_type": "text/html",
            "body": f"<html><body>{rows_html}</body></html>".encode("utf-8"),
        }

    scrape_mode = {"fail": False}

    def _fake_fetch_safe(url: str, **_kw):
        rss_feeds.validate_public_url(url)
        if scrape_mode["fail"]:
            raise web_snapshot.WebSnapshotError("simulated upstream failure")
        return (
            url,
            "text/html; charset=utf-8",
            b"<html><head><title>Repo Snapshot</title></head>"
            b"<body><article><h1>Repo Snapshot</h1><p>Detailed engineering doc.</p></article></body></html>",
        )

    monkeypatch.setattr(rss_feeds, "fetch_rss_conditional", _fake_fetch_feed)
    monkeypatch.setattr(web_reader, "fetch_safe_url", _fake_fetch_safe)

    with TestClient(main.app) as client:
        sub = client.post(
            "/api/rss/feeds",
            json={"feed_url": "https://github.com/trending?since=daily", "fetch_now": True},
        )
        assert sub.status_code == 201, sub.text
        feed_id = sub.json()["feed"]["id"]
        entries = client.get("/api/rss/entries", params={"view": "all"}).json()["items"]
        alpha = next(e for e in entries if e["title"] == "org/alpha-tool")
        beta = next(e for e in entries if e["title"] == "org/beta-tool")

        # 1) Async WebImportJobs completion backfills saved_paper_id and clears saved_web_job_id
        save_ok = client.post(f"/api/rss/entries/{alpha['id']}/save", json={"mode": "web"})
        assert save_ok.status_code == 200, save_ok.text
        job_id = save_ok.json()["job"]["job_id"]

        deadline = time.monotonic() + 5.0
        job_state = None
        while time.monotonic() < deadline:
            poll = client.get(f"/api/web/import-jobs/{job_id}").json()
            if poll["status"] in {"completed", "failed", "cancelled"}:
                job_state = poll
                break
            time.sleep(0.05)
        assert job_state is not None and job_state["status"] == "completed"
        saved_paper_id = job_state["paper"]["id"]

        saved_list = client.get("/api/rss/entries", params={"view": "saved"}).json()["items"]
        assert len(saved_list) == 1
        assert saved_list[0]["id"] == alpha["id"]
        assert saved_list[0]["saved_paper_id"] == saved_paper_id
        assert saved_list[0]["saved_web_job_id"] is None

        # 2) Failed WebImportJobs clears saved_web_job_id so entry is not stuck in "queued"
        scrape_mode["fail"] = True
        save_fail = client.post(f"/api/rss/entries/{beta['id']}/save", json={"mode": "web"})
        assert save_fail.status_code == 200
        fail_job_id = save_fail.json()["job"]["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            poll = client.get(f"/api/web/import-jobs/{fail_job_id}").json()
            if poll["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.05)
        with closing(main.connect()) as db:
            row = db.execute(
                "SELECT saved_web_job_id, saved_paper_id FROM rss_entries WHERE id = ?",
                (beta["id"],),
            ).fetchone()
            assert row["saved_web_job_id"] is None
            assert row["saved_paper_id"] is None

        # Simulate interrupted server restart leaving a dangling saved_web_job_id
        with closing(main.connect()) as db, db:
            db.execute(
                "UPDATE rss_entries SET saved_web_job_id = 'dangling-job-1' WHERE id = ?",
                (beta["id"],),
            )
        main.WEB_IMPORTER.start()
        with closing(main.connect()) as db:
            row = db.execute(
                "SELECT saved_web_job_id FROM rss_entries WHERE id = ?", (beta["id"],)
            ).fetchone()
            assert row["saved_web_job_id"] is None

        # 3) Deleting the saved library paper clears rss_entries.saved_paper_id cleanly
        del_paper = client.delete(f"/api/papers/{saved_paper_id}")
        assert del_paper.status_code == 200, del_paper.text
        assert client.get("/api/rss/feeds").json()["saved_count"] == 0
        assert client.get("/api/rss/entries", params={"view": "saved"}).json()["items"] == []
        with closing(main.connect()) as db:
            row = db.execute(
                "SELECT saved_paper_id FROM rss_entries WHERE id = ?", (alpha["id"],)
            ).fetchone()
            assert row["saved_paper_id"] is None

        # 4) Retention pruning removes >30d read/uncurated entries while keeping starred/follow-up/unread
        old_ts = time.time() - (rss_feeds.UNCURATED_RETENTION_DAYS + 5) * 86400.0
        with closing(main.connect()) as db, db:
            for uid, is_read, is_star, fup in (
                ("old:read_plain", 1, 0, None),
                ("old:read_starred", 1, 1, None),
                ("old:read_followup", 1, 0, time.time() + 3600.0),
                ("old:unread_plain", 0, 0, None),
            ):
                db.execute(
                    """
                    INSERT INTO rss_entries (
                        id, feed_id, entry_uid, title, link, summary, authors_json,
                        published_at, published_ts, is_read, is_starred,
                        last_seen_at, curated_at, follow_up_at, follow_up_note, metrics_json, created_at
                    ) VALUES (?, ?, ?, ?, '', '', '[]', '', 0, ?, ?, ?, NULL, ?, '', '{}', ?)
                    """,
                    (f"rsse_{uid}", feed_id, uid, uid, is_read, is_star, old_ts, fup, old_ts),
                )
        ref = client.post(f"/api/rss/feeds/{feed_id}/refresh")
        assert ref.status_code == 200
        surviving_uids = {
            e["entry_uid"]
            for e in client.get("/api/rss/entries", params={"view": "all"}).json()["items"]
        }
        assert "old:read_plain" not in surviving_uids
        assert {"old:read_starred", "old:read_followup", "old:unread_plain"}.issubset(
            surviving_uids
        )

        # 5) Backup export & cross-machine import preserves feeds, stars, follow-ups, and scheduler state
        client.put("/api/rss/scheduler", json={"enabled": False, "default_interval_minutes": 720})
        with closing(main.connect()) as db, db:
            db.execute(
                "UPDATE rss_entries SET detail_md = '# Kept card', detail_fetched_at = 5.0"
                " WHERE entry_uid = 'old:read_starred'"
            )
        export_resp = client.get("/api/migration/export", params={"scope": "metadata"})
        assert export_resp.status_code == 200, export_resp.text
        backup_zip = export_resp.content

        # Curated entries are frozen: upstream edits only reach uncurated ones
        client.patch(f"/api/rss/entries/{beta['id']}", json={"is_starred": True})
        gh_html_items[:] = [
            ("org/alpha-tool", "Alpha rewritten upstream", 200),
            ("org/beta-tool", "Beta rewritten upstream", 150),
        ]
        assert client.post(f"/api/rss/feeds/{feed_id}/refresh").status_code == 200
        after = {
            e["id"]: e
            for e in client.get("/api/rss/entries", params={"view": "all"}).json()["items"]
        }
        assert after[beta["id"]]["summary"] == "Beta release note"
        assert after[alpha["id"]]["summary"] == "Alpha rewritten upstream"

        # Unsubscribing would cascade-delete starred / follow-up entries: refused unless forced
        assert client.get("/api/rss/feeds").json()["feeds"][0]["curated_count"] == 3
        assert client.delete(f"/api/rss/feeds/{feed_id}").status_code == 409
        assert client.delete(f"/api/rss/feeds/{feed_id}", params={"force": True}).status_code == 200
        with closing(main.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM rss_entries").fetchone()[0] == 0

    # Restore backup on isolated fresh machine B
    data_b = tmp_path / "data_b"
    lib_b = tmp_path / "lib_b"
    lib_b.mkdir()
    monkeypatch.setattr(main, "DATA", data_b)
    monkeypatch.setattr(main, "LIBRARY", lib_b)
    with TestClient(main.app) as client_b:
        imp_resp = client_b.post(
            "/api/migration/import",
            content=backup_zip,
            headers={"Content-Type": "application/zip"},
        )
        assert imp_resp.status_code == 200, imp_resp.text
        restored = client_b.get("/api/rss/feeds").json()
        assert len(restored["feeds"]) == 1
        assert restored["scheduler"]["enabled"] is False
        assert restored["scheduler"]["default_interval_minutes"] == 720
        restored_uids = {
            e["entry_uid"]
            for e in client_b.get("/api/rss/entries", params={"view": "all"}).json()["items"]
        }
        assert {"old:read_starred", "old:read_followup", "old:unread_plain"}.issubset(restored_uids)
        kept = client_b.post("/api/rss/entries/rsse_old:read_starred/detail")
        assert kept.json() == {"markdown": "# Kept card", "fetched_at": 5.0}


def test_entry_detail_keeps_the_model_card_once_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(tmp_path / "rss.sqlite3")
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db, db:
        rss_feeds.ensure_rss_schema(db)
        db.execute(
            "INSERT INTO rss_feeds (id, title, feed_url, source_kind, created_at, updated_at)"
            " VALUES ('f1', 'HF', 'https://huggingface.co/api/models', 'hf_models', 1, 1)"
        )
        for entry_id, link in (
            ("m1", "https://huggingface.co/org/coder-7b"),
            ("p1", "https://example.org/blog/post"),
        ):
            db.execute(
                "INSERT INTO rss_entries (id, feed_id, entry_uid, title, link, created_at)"
                " VALUES (?, 'f1', ?, 't', ?, 1)",
                (entry_id, entry_id, link),
            )

    card: dict[str, str | None] = {
        "body": "---\nlicense: mit\n---\n# Coder 7B\n\n![bench](assets/bench.png)\n"
    }
    fetched: list[str] = []

    def _fake_fetch_safe(url: str, **_kw):
        fetched.append(url)
        if card["body"] is None:
            raise web_snapshot.WebSnapshotError("HTTP 404")
        return url, "text/plain", card["body"].encode("utf-8")

    monkeypatch.setattr(rss_feeds, "fetch_safe_url", _fake_fetch_safe)

    first = rss_feeds.load_entry_detail(connect, "m1")
    assert fetched == ["https://huggingface.co/org/coder-7b/raw/main/README.md"]
    assert first["markdown"] == (
        "# Coder 7B\n\n![bench](https://huggingface.co/org/coder-7b/resolve/main/assets/bench.png)"
    )

    # Upstream edits or deletes the card: the kept copy is what we serve, without another request.
    card["body"] = None
    assert rss_feeds.load_entry_detail(connect, "m1") == first
    assert len(fetched) == 1
    # An explicit refresh that fails must not wipe the kept copy either.
    with pytest.raises(Invalid):
        rss_feeds.load_entry_detail(connect, "m1", refresh=True)
    assert rss_feeds.load_entry_detail(connect, "m1") == first

    with pytest.raises(Invalid):
        rss_feeds.load_entry_detail(connect, "p1")
    assert len(fetched) == 2

    # Only repo-shaped links have a card: a Hub paper page or an org page is not a model.
    cards = {
        "https://huggingface.co/org/coder-7b": True,
        "https://huggingface.co/spaces/org/demo": True,
        "https://huggingface.co/papers/2602.10002": False,
        "https://huggingface.co/org": False,
        "https://huggingface.co/org/coder-7b/tree/main": False,
        "https://github.com/org/fast-vlm": True,
        "https://github.com/trending": False,
        "https://arxiv.org/abs/2602.10002": False,
    }
    assert {link: bool(rss_feeds._card_sources(link)) for link in cards} == cards


def test_feed_timeout_is_recorded_instead_of_retried_every_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(tmp_path / "rss.sqlite3")
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db, db:
        rss_feeds.ensure_rss_schema(db)
        db.execute(
            "INSERT INTO rss_feeds (id, title, feed_url, source_kind, created_at, updated_at)"
            " VALUES ('f1', 'Slow', 'https://slow.example.com/rss.xml', 'rss', 1, 1)"
        )

    class _SilentServer:
        def open(self, *_args, **_kwargs):
            # What urllib raises, unwrapped, when the response headers never arrive.
            raise TimeoutError("timed out")

    monkeypatch.setattr(
        rss_feeds,
        "validate_public_url_target",
        lambda url: (url, "slow.example.com", ["93.184.216.34"], False),
    )
    monkeypatch.setattr(rss_feeds, "build_pinned_opener", lambda host, ip: _SilentServer())

    before = time.time()
    with pytest.raises(Invalid, match="无法连接订阅源"):
        rss_feeds.refresh_feed(connect, "f1")
    with closing(connect()) as db:
        row = db.execute(
            "SELECT last_checked_at, next_refresh_at, last_error FROM rss_feeds WHERE id = 'f1'"
        ).fetchone()
    assert "timed out" in row["last_error"]
    assert row["last_checked_at"] >= before
    # Not due again on the next 15 s scheduler tick.
    assert row["next_refresh_at"] > before + 60
