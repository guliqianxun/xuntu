"""Issue #22: feed discovery, HF / GitHub org tracking, per-feed keyword filters, RSSHub bridge."""

from __future__ import annotations

import email.message
import io
import json
import socket
import sqlite3
import urllib.error
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core.errors import Invalid
from xuntu.library import rss_adapters, rss_feeds

FIXTURES = Path(__file__).parent / "fixtures" / "rss"

RSS_BODY = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Lab Blog</title><link>https://lab.example.com/</link>
<item><guid>a</guid><title>DeepSeek releases a new MoE report</title><link>https://lab.example.com/a</link>
<description>Mixture of experts.</description></item>
<item><guid>b</guid><title>A survey of Anthropic interpretability work</title><link>https://lab.example.com/b</link>
<description>Survey.</description></item>
<item><guid>c</guid><title>Weather nowcasting notes</title><link>https://lab.example.com/c</link>
<description>Unrelated.</description></item>
<item><guid>d</guid><title>Constitutional classifiers</title><link>https://lab.example.com/d</link>
<description>Safety work.</description><dc:creator>Anthropic Team</dc:creator></item>
</channel></rss>
"""

BLOG_HTML = b"""<!doctype html><html><head><title>Lab</title>
<link rel="alternate" type="application/rss+xml" title="Lab RSS" href="/blog/rss.xml">
<link rel="alternate" type="application/atom+xml" href="https://lab.example.com/atom.xml">
<link rel="stylesheet" href="/x.css"></head><body>hi</body></html>"""

PLAIN_HTML = b"<!doctype html><html><head><title>No feed</title></head><body>x</body></html>"

PRIVATE_HOSTS = {"intranet.example.com"}


def _dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        ip = "10.0.0.5" if host in PRIVATE_HOSTS else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


class _Resp:
    def __init__(self, body: bytes, headers: dict[str, str]) -> None:
        self._buf = io.BytesIO(body)
        self.headers = email.message.Message()
        for k, v in headers.items():
            self.headers[k] = v

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


class FakeWeb:
    """Routes `url -> (status, headers, body)`; records every request that reaches the network."""

    def __init__(self, routes: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, str]]] = []

    def opener(self, _host: str, _ip: str | None) -> Any:
        web = self

        class _Opener:
            def open(self, req: Any, timeout: float = 0) -> Any:
                url = req.full_url
                headers = {k.lower(): v for k, v in req.header_items()}
                web.calls.append((url, headers))
                status, hdrs, body = web.routes.get(url, (404, {}, b""))
                if status == 200:
                    return _Resp(body, hdrs)
                msg = email.message.Message()
                for k, v in hdrs.items():
                    msg[k] = v
                raise urllib.error.HTTPError(url, status, "x", msg, io.BytesIO(body))

        return _Opener()


def _install(monkeypatch: pytest.MonkeyPatch, routes: dict[str, Any]) -> FakeWeb:
    _dns(monkeypatch)
    web = FakeWeb(routes)
    monkeypatch.setattr(rss_feeds, "build_pinned_opener", web.opener)
    return web


def _connect_factory(tmp_path: Path, rsshub_base: str = "") -> Any:
    path = tmp_path / "rss.sqlite3"

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS application_settings "
            "(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, value TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR REPLACE INTO application_settings VALUES (1, 1, ?)",
            (json.dumps({"rsshub_base_url": rsshub_base}),),
        )
    return connect


# --- R1 / S2: Hugging Face org tracking ------------------------------------------------------


def test_hf_models_keeps_author_and_defaults_to_last_modified() -> None:
    urls = rss_adapters.resolve_adapter_fetch_urls(
        "https://huggingface.co/api/models?author=deepseek-ai", "hf_models", now=0
    )
    assert len(urls) == 1
    qs = parse_qs(urlsplit(urls[0]).query)
    assert qs["author"] == ["deepseek-ai"]
    assert qs["sort"] == ["lastModified"]
    assert qs["direction"] == ["-1"]
    assert qs["full"] == ["true"] and qs["cardData"] == ["true"]
    assert (
        rss_adapters.adapter_default_title(
            "https://huggingface.co/api/models?author=deepseek-ai", "hf_models"
        )
        == "HF Models · deepseek-ai"
    )
    assert (
        rss_adapters.adapter_default_title(
            "https://huggingface.co/api/spaces?author=deepseek-ai", "hf_models"
        )
        == "HF Spaces · deepseek-ai"
    )
    # limit is clamped, unknown parameters are dropped.
    clamped = rss_adapters.resolve_adapter_fetch_urls(
        "https://huggingface.co/api/models?author=x&limit=999&evil=1&search=moe", "hf_models", now=0
    )[0]
    cq = parse_qs(urlsplit(clamped).query)
    assert cq["limit"] == ["50"] and cq["search"] == ["moe"] and "evil" not in cq


def test_hf_trending_presets_unchanged() -> None:
    for kind in ("models", "spaces"):
        for sort in ("trending", "trendingScore"):
            assert rss_adapters.resolve_adapter_fetch_urls(
                f"https://huggingface.co/api/{kind}?sort={sort}&limit=30", "hf_models", now=0
            ) == [
                f"https://huggingface.co/api/{kind}?sort=trendingScore&limit=30&full=true&cardData=true"
            ]
    assert (
        rss_adapters.adapter_default_title(
            "https://huggingface.co/api/models?sort=trendingScore&limit=30", "hf_models"
        )
        == "HF Trending Models（热门）"
    )


def test_hf_org_fixture_parses_with_org_title() -> None:
    body = (FIXTURES / "hf_models_author.json").read_bytes()
    parsed = rss_adapters.parse_adapter_payload(
        body,
        source_kind="hf_models",
        feed_url="https://huggingface.co/api/models?author=deepseek-ai",
        fetched_at=0,
    )
    assert parsed["title"] == "HF Models · deepseek-ai"
    assert parsed["entries"][0]["title"].startswith("deepseek-ai/")


# --- S3: GitHub org repositories ------------------------------------------------------------


def test_github_org_detection_and_parse() -> None:
    for url in (
        "https://api.github.com/orgs/deepseek-ai/repos",
        "https://api.github.com/users/deepseek-ai/repos?sort=created",
    ):
        assert rss_adapters.detect_source_kind(url) == "github_org"
    assert rss_adapters.detect_source_kind("https://api.github.com/repos/a/b") == "rss"
    parsed = rss_adapters.parse_github_org_repos_json(
        (FIXTURES / "github_org_repos.json").read_text("utf-8")
    )
    first = parsed["entries"][0]
    assert first["entry_uid"] == "github-repo:deepseek-ai/chat-demo"
    assert first["title"] == "deepseek-ai/chat-demo"
    assert first["link"] == "https://github.com/deepseek-ai/chat-demo"
    assert first["published_at"] == "2026-11-24T11:20:28Z"
    assert first["metrics"]["total_stars"] == 5843
    assert first["metrics"]["forks"] == 1440
    assert first["metrics"]["language"] == "TypeScript"
    assert "Chat Demo" in first["summary"]
    assert (
        rss_adapters.adapter_default_title(
            "https://api.github.com/users/deepseek-ai/repos", "github_org"
        )
        == "GitHub · deepseek-ai"
    )


def test_github_org_feed_304_detail_and_rate_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = _connect_factory(tmp_path)
    api = "https://api.github.com/users/deepseek-ai/repos?sort=created&direction=desc&per_page=30"
    body = (FIXTURES / "github_org_repos.json").read_bytes()
    web = _install(monkeypatch, {api: (200, {"ETag": 'W/"v1"'}, body)})
    sub = rss_feeds.subscribe_feed(connect, feed_url=api)
    feed = sub["feed"]
    assert feed["source_kind"] == "github_org"
    assert feed["title"] == "GitHub · deepseek-ai"
    items = rss_feeds.list_entries(connect, feed_id=feed["id"], view="all")["items"]
    assert {i["title"] for i in items} >= {"deepseek-ai/chat-demo"}
    assert all(i["link_only"] and i["can_detail"] for i in items)

    web.routes[api] = (304, {"ETag": 'W/"v1"'}, b"")
    again = rss_feeds.refresh_feed(connect, feed["id"])
    assert again["not_modified"] is True
    assert web.calls[-1][1].get("if-none-match") == 'W/"v1"'

    web.routes[api] = (403, {"X-RateLimit-Remaining": "0"}, b"{}")
    with pytest.raises(Invalid, match="GitHub"):
        rss_feeds.refresh_feed(connect, feed["id"])
    row = next(f for f in rss_feeds.list_feeds(connect)["feeds"] if f["id"] == feed["id"])
    assert "额度" in row["last_error"]


# --- S4: per-feed keyword filters -----------------------------------------------------------


def test_parse_keywords_limits() -> None:
    assert rss_feeds.parse_keywords("DeepSeek, Anthropic，deepseek\nMoE ") == [
        "deepseek",
        "anthropic",
        "moe",
    ]
    assert rss_feeds.parse_keywords("") == []
    with pytest.raises(Invalid):
        rss_feeds.parse_keywords(",".join(f"w{i}" for i in range(21)))
    with pytest.raises(Invalid):
        rss_feeds.parse_keywords("x" * 65)
    with pytest.raises(Invalid):
        rss_feeds.parse_keywords("a," * 260)


def test_keyword_filter_before_insert_preview_and_curated_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = _connect_factory(tmp_path)
    url = "https://lab.example.com/rss.xml"
    _install(monkeypatch, {url: (200, {"Content-Type": "application/rss+xml"}, RSS_BODY)})

    # Unfiltered first, so preview has a sample to work with.
    feed = rss_feeds.subscribe_feed(connect, feed_url=url)["feed"]
    preview = rss_feeds.preview_feed_filter(
        connect, feed["id"], include_keywords="DeepSeek, Anthropic", exclude_keywords="survey"
    )
    assert preview["total"] == 4
    assert preview["matched"] == 2
    assert preview["excluded"] == 2
    assert {e["title"] for e in preview["sample_matched"]} == {
        "DeepSeek releases a new MoE report",
        "Constitutional classifiers",
    }

    # Star one entry that the new rules would drop, then wipe the rest and refresh with rules.
    items = rss_feeds.list_entries(connect, feed_id=feed["id"], view="all")["items"]
    weather = next(i for i in items if i["title"] == "Weather nowcasting notes")
    rss_feeds.update_rss_entry(connect, weather["id"], is_starred=True)
    with closing(connect()) as db, db:
        db.execute("DELETE FROM rss_entries WHERE is_starred = 0")
    rss_feeds.update_feed_config(
        connect, feed["id"], include_keywords="DeepSeek, Anthropic", exclude_keywords="survey"
    )
    res = rss_feeds.refresh_feed(connect, feed["id"])
    assert res["added_entries"] == 2
    assert res["filtered_out"] == 1  # the survey; the starred weather entry already exists
    titles = {
        i["title"] for i in rss_feeds.list_entries(connect, feed_id=feed["id"], view="all")["items"]
    }
    assert titles == {
        "DeepSeek releases a new MoE report",
        "Constitutional classifiers",
        "Weather nowcasting notes",
    }
    listed = next(f for f in rss_feeds.list_feeds(connect)["feeds"] if f["id"] == feed["id"])
    assert listed["include_keywords"] == "deepseek,anthropic"
    assert listed["exclude_keywords"] == "survey"

    with pytest.raises(Invalid):
        rss_feeds.update_feed_config(connect, feed["id"], include_keywords="x" * 501)


# --- S1: discovery ----------------------------------------------------------------------------


def test_discover_direct_feed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://lab.example.com/rss.xml"
    web = _install(monkeypatch, {url: (200, {"Content-Type": "application/rss+xml"}, RSS_BODY)})
    res = rss_feeds.discover_feeds(_connect_factory(tmp_path), url)
    assert [c["feed_url"] for c in res["candidates"]] == [url]
    assert res["candidates"][0]["title"] == "Lab Blog"
    assert len(web.calls) == 1


def test_discover_html_link_alternate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = "https://lab.example.com/blog/"
    web = _install(monkeypatch, {page: (200, {"Content-Type": "text/html"}, BLOG_HTML)})
    res = rss_feeds.discover_feeds(_connect_factory(tmp_path), page)
    assert [c["feed_url"] for c in res["candidates"]] == [
        "https://lab.example.com/blog/rss.xml",
        "https://lab.example.com/atom.xml",
    ]
    assert res["candidates"][0]["title"] == "Lab RSS"
    assert len(web.calls) == 1


def test_discover_probes_common_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = "https://lab.example.com/news"
    web = _install(
        monkeypatch,
        {
            page: (200, {"Content-Type": "text/html"}, PLAIN_HTML),
            "https://lab.example.com/rss.xml": (200, {}, RSS_BODY),
        },
    )
    res = rss_feeds.discover_feeds(_connect_factory(tmp_path), page)
    assert [c["feed_url"] for c in res["candidates"]] == ["https://lab.example.com/rss.xml"]
    assert len(web.calls) <= 5

    web.routes.pop("https://lab.example.com/rss.xml")
    web.calls.clear()
    empty = rss_feeds.discover_feeds(_connect_factory(tmp_path), page)
    assert empty["candidates"] == []
    assert "RSSHub" in (empty["hint"] or "")
    assert len(web.calls) == 5


def test_discover_github_and_hf_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _install(monkeypatch, {})
    connect = _connect_factory(tmp_path)
    repo = rss_feeds.discover_feeds(connect, "https://github.com/deepseek-ai/DeepSeek-V3")
    assert [c["feed_url"] for c in repo["candidates"]] == [
        "https://github.com/deepseek-ai/DeepSeek-V3/releases.atom",
        "https://github.com/deepseek-ai/DeepSeek-V3/commits.atom",
    ]
    org = rss_feeds.discover_feeds(connect, "https://github.com/deepseek-ai")
    assert org["candidates"][0]["source_kind"] == "github_org"
    assert org["candidates"][0]["feed_url"].startswith(
        "https://api.github.com/users/deepseek-ai/repos"
    )
    hf = rss_feeds.discover_feeds(connect, "https://huggingface.co/deepseek-ai")
    assert hf["candidates"][0]["source_kind"] == "hf_models"
    assert "author=deepseek-ai" in hf["candidates"][0]["feed_url"]
    papers = rss_feeds.discover_feeds(connect, "https://huggingface.co/papers")
    assert papers["candidates"][0]["source_kind"] == "hf_papers"
    assert web.calls == []


def test_discover_blocks_private_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = "https://lab.example.com/go"
    web = _install(
        monkeypatch,
        {page: (302, {"Location": "http://169.254.169.254/latest/meta-data/"}, b"")},
    )
    connect = _connect_factory(tmp_path)
    for bad in (
        "http://127.0.0.1/feed",
        "http://192.168.1.10/rss",
        "https://intranet.example.com/",
    ):
        with pytest.raises(Invalid, match="安全边界"):
            rss_feeds.discover_feeds(connect, bad)
    with pytest.raises(Invalid, match="安全边界"):
        rss_feeds.discover_feeds(connect, page)
    assert [u for u, _h in web.calls] == [page]


# --- S5: RSSHub bridge ------------------------------------------------------------------------


def test_rsshub_unconfigured_and_route_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, {})
    with pytest.raises(Invalid, match="RSSHub"):
        rss_feeds.subscribe_feed(
            _connect_factory(tmp_path), feed_url="rsshub://anthropic/news", fetch_now=False
        )
    base = "http://192.168.1.10:1200"
    for bad in (
        "rsshub://../admin",
        "rsshub://@evil.com/x",
        "rsshub:///x",
        "rsshub://a//b",
        "rsshub://a/%2e%2e/b",
        "rsshub://a\\b",
        "rsshub://a/b\nc",
        "rsshub://http://evil.com/",
    ):
        with pytest.raises(Invalid):
            rss_feeds.resolve_rsshub_url(bad, base)
    assert (
        rss_feeds.resolve_rsshub_url("rsshub://anthropic/news?limit=5", base)
        == "http://192.168.1.10:1200/anthropic/news?limit=5"
    )


def test_rsshub_lan_fetch_and_cross_host_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = "http://192.168.1.10:1200"
    connect = _connect_factory(tmp_path, base)
    web = _install(
        monkeypatch,
        {
            f"{base}/anthropic/news": (200, {"Content-Type": "application/rss+xml"}, RSS_BODY),
            f"{base}/evil": (302, {"Location": "http://169.254.169.254/latest/meta-data/"}, b""),
        },
    )
    feed = rss_feeds.subscribe_feed(connect, feed_url="rsshub://anthropic/news")["feed"]
    assert feed["feed_url"] == "rsshub://anthropic/news"
    assert feed["source_kind"] == "rss"
    assert web.calls[-1][0] == f"{base}/anthropic/news"
    assert rss_feeds.list_feeds(connect)["feeds"][0]["total_count"] == 4

    evil = rss_feeds.subscribe_feed(connect, feed_url="rsshub://evil", fetch_now=False)["feed"]
    with pytest.raises(Invalid, match="安全边界"):
        rss_feeds.refresh_feed(connect, evil["id"])

    # A plain URL to the same LAN host is still refused.
    with pytest.raises(Invalid, match="安全边界"):
        rss_feeds.subscribe_feed(connect, feed_url=f"{base}/anthropic/news")

    # OPML export keeps the route, never the LAN base.
    opml = rss_feeds.export_opml_xml(rss_feeds.list_feeds(connect)["feeds"])
    assert "rsshub://anthropic/news" in opml and "192.168" not in opml


def test_rsshub_api_settings_and_opml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    base = "http://192.168.1.10:1200"
    _install(
        monkeypatch,
        {f"{base}/anthropic/news": (200, {"Content-Type": "application/rss+xml"}, RSS_BODY)},
    )
    with TestClient(main.app) as client:
        r = client.post("/api/rss/feeds", json={"feed_url": "rsshub://anthropic/news"})
        assert r.status_code == 422 and "RSSHub" in r.text

        current = client.get("/api/settings").json()
        bad = {**current["values"], "rsshub_base_url": "ftp://x"}
        assert (
            client.put(
                "/api/settings", json={"version": current["version"], "values": bad}
            ).status_code
            == 422
        )
        good = {**current["values"], "rsshub_base_url": base + "/"}
        saved = client.put("/api/settings", json={"version": current["version"], "values": good})
        assert saved.status_code == 200, saved.text
        assert saved.json()["values"]["rsshub_base_url"] == base

        r = client.post(
            "/api/rss/feeds",
            json={"feed_url": "rsshub://anthropic/news", "include_keywords": "deepseek"},
        )
        assert r.status_code == 201, r.text
        assert r.json()["added_entries"] == 1
        assert r.json()["filtered_out"] == 3

        d = client.post("/api/rss/discover", json={"url": "rsshub://anthropic/news"})
        assert (
            d.status_code == 200
            and d.json()["candidates"][0]["feed_url"] == "rsshub://anthropic/news"
        )

        opml = (
            '<?xml version="1.0"?><opml version="2.0"><body>'
            '<outline text="r" xmlUrl="rsshub://anthropic/news2"/>'
            '<outline text="bad" xmlUrl="rsshub://../x"/>'
            f'<outline text="lan" xmlUrl="{base}/x"/>'
            "</body></opml>"
        )
        imp = client.post("/api/rss/opml/import", json={"opml_xml": opml})
        assert imp.status_code == 200, imp.text
        assert imp.json()["imported_count"] == 1 and imp.json()["skipped_count"] == 2


def test_xunzhi_proposes_rsshub_routes_only_when_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic_ai import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    base = "http://192.168.1.10:1200"
    _install(
        monkeypatch,
        {f"{base}/anthropic/news": (200, {"Content-Type": "application/rss+xml"}, RSS_BODY)},
    )
    returns: list[Any] = []

    def scripted(feed_url: str) -> Any:
        def model(messages: list[Any], _info: AgentInfo) -> ModelResponse:
            done = [
                p
                for m in messages
                for p in getattr(m, "parts", [])
                if getattr(p, "part_kind", None) == "tool-return"
            ]
            if not done:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="propose_subscribe_rss_feed", args={"feed_url": feed_url}
                        )
                    ]
                )
            returns.append(done[0].content)
            return ModelResponse(parts=[TextPart(content="好")])

        return FunctionModel(model)

    with TestClient(main.app) as client:
        monkeypatch.setattr(main.PI_AGENT, "_model_override", scripted("rsshub://anthropic/news"))
        chat = client.post("/api/agent/chat", json={"message": "订阅 anthropic"})
        assert chat.status_code == 200, chat.text
        assert chat.json()["message"]["proposals"] == []
        assert "RSSHub" in returns[-1]["error"]

        current = client.get("/api/settings").json()
        client.put(
            "/api/settings",
            json={
                "version": current["version"],
                "values": {**current["values"], "rsshub_base_url": base},
            },
        ).raise_for_status()
        monkeypatch.setattr(main.PI_AGENT, "_model_override", scripted("rsshub://../admin"))
        client.post("/api/agent/chat", json={"message": "x"}).raise_for_status()
        assert "路由无效" in returns[-1]["error"]

        monkeypatch.setattr(main.PI_AGENT, "_model_override", scripted("rsshub://anthropic/news"))
        chat = client.post("/api/agent/chat", json={"message": "订阅 anthropic"})
        prop = chat.json()["message"]["proposals"][0]
        assert client.get("/api/rss/feeds").json()["feeds"] == []  # preview only
        client.post(f"/api/agent/proposals/{prop['proposal_id']}/confirm").raise_for_status()
        feeds = client.get("/api/rss/feeds").json()["feeds"]
        assert [f["feed_url"] for f in feeds] == ["rsshub://anthropic/news"]


def test_migration_merges_filters_and_rsshub_and_accepts_old_bundles(tmp_path: Path) -> None:
    from xuntu.data_migration import _fetch_dicts, _merge_rss_tables_in_tx

    (tmp_path / "a").mkdir()
    src = _connect_factory(tmp_path / "a")
    with closing(src()) as db, db:
        rss_feeds.ensure_rss_schema(db)
        for fid, url, inc in (
            ("f1", "rsshub://anthropic/news", "deepseek, anthropic"),
            ("f2", "https://api.github.com/users/deepseek-ai/repos", ""),
            ("f3", "rsshub://../escape", ""),
        ):
            db.execute(
                "INSERT INTO rss_feeds (id, title, feed_url, source_kind, include_keywords,"
                " exclude_keywords, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'survey', 1, 1)",
                (fid, fid, url, rss_adapters.detect_source_kind(url), inc),
            )
        tables = {"rss_feeds": _fetch_dicts(db, "rss_feeds", "id")}
    legacy = {
        "rss_feeds": [
            {
                "id": "old",
                "title": "Old",
                "feed_url": "https://lab.example.com/rss.xml",
                "updated_at": 1,
            }
        ]
    }

    (tmp_path / "b").mkdir()
    dst = _connect_factory(tmp_path / "b")
    with closing(dst()) as db, db:
        rss_feeds.ensure_rss_schema(db)
        _merge_rss_tables_in_tx(db, tables=tables, valid_paper_ids=set())
        _merge_rss_tables_in_tx(db, tables=legacy, valid_paper_ids=set())
    feeds = {f["id"]: f for f in rss_feeds.list_feeds(dst)["feeds"]}
    assert set(feeds) == {"f1", "f2", "old"}
    assert feeds["f1"]["feed_url"] == "rsshub://anthropic/news"
    assert feeds["f1"]["include_keywords"] == "deepseek,anthropic"
    assert feeds["f1"]["exclude_keywords"] == "survey"
    assert feeds["f2"]["source_kind"] == "github_org"
    assert feeds["old"]["include_keywords"] == "" and feeds["old"]["exclude_keywords"] == ""


# --- Review round 1 regressions ----------------------------------------------------------------


def test_r1_long_valid_keyword_list_never_bricks_a_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = _connect_factory(tmp_path)
    url = "https://lab.example.com/rss.xml"
    _install(monkeypatch, {url: (200, {"Content-Type": "application/rss+xml"}, RSS_BODY)})
    raw = ",".join(f"term{i:02d}" + "x" * 18 for i in range(20))[:499]
    assert len(raw) <= 500 and len(rss_feeds.parse_keywords(raw)) == 20
    feed = rss_feeds.subscribe_feed(connect, feed_url=url, exclude_keywords=raw)["feed"]
    assert len(feed["exclude_keywords"]) <= 500
    rss_feeds.refresh_feed(connect, feed["id"])
    # What the editor shows can be saved back unchanged.
    rss_feeds.update_feed_config(connect, feed["id"], exclude_keywords=feed["exclude_keywords"])


def test_r1_github_atom_urls_are_fetched_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tags = "https://github.com/deepseek-ai/DeepSeek-V3/tags.atom"
    user = "https://github.com/torvalds.atom"
    web = _install(
        monkeypatch,
        {
            tags: (200, {"Content-Type": "application/atom+xml"}, RSS_BODY),
            user: (200, {}, RSS_BODY),
        },
    )
    connect = _connect_factory(tmp_path)
    for url in (tags, user):
        res = rss_feeds.discover_feeds(connect, url)
        assert [c["feed_url"] for c in res["candidates"]] == [url]
        assert res["input_url"] == url
    assert [u for u, _ in web.calls] == [tags, user]
    web.calls.clear()
    odd = rss_feeds.discover_feeds(connect, "https://github.com/foo.bar")
    assert all(c["source_kind"] != "github_org" for c in odd["candidates"])
    assert web.calls  # not a GitHub login, so it is treated as an ordinary page


def test_r1_hf_org_guard_is_case_insensitive_and_rejects_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, {})
    connect = _connect_factory(tmp_path)
    for url in ("https://huggingface.co/Datasets", "https://huggingface.co/deepseek-ai&limit=1"):
        res = rss_feeds.discover_feeds(connect, url)
        assert all(c["reason"] != "hf_org" for c in res["candidates"]), url


def test_r1_rsshub_site_address_never_reaches_opml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = "http://192.168.1.10:1200"
    connect = _connect_factory(tmp_path, base)
    body = RSS_BODY.replace(
        b"<link>https://lab.example.com/</link>", f"<link>{base}/anthropic/news</link>".encode()
    )
    _install(monkeypatch, {f"{base}/anthropic/news": (200, {}, body)})
    feed = rss_feeds.subscribe_feed(connect, feed_url="rsshub://anthropic/news")["feed"]
    assert feed["site_url"] == ""
    assert "192.168" not in rss_feeds.export_opml_xml(rss_feeds.list_feeds(connect)["feeds"])


def test_r1_discovery_request_budget_includes_redirects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = {
        f"https://a.example.com/{i}": (302, {"Location": f"https://a.example.com/{i + 1}"}, b"")
        for i in range(20)
    }
    loop.update(
        {
            f"https://a.example.com{p}": (301, {"Location": f"https://a.example.com{p}/x"}, b"")
            for p in rss_feeds.DISCOVERY_PROBE_PATHS
        }
    )
    web = _install(monkeypatch, loop)
    res = rss_feeds.discover_feeds(_connect_factory(tmp_path), "https://a.example.com/0")
    assert res["candidates"] == []
    assert len(web.calls) <= 5

    web = _install(
        monkeypatch,
        {
            "https://old.example.com/blog": (
                301,
                {"Location": "https://new.example.com/blog"},
                b"",
            ),
            "https://new.example.com/blog": (200, {"Content-Type": "text/html"}, PLAIN_HTML),
            "https://new.example.com/feed.xml": (200, {}, RSS_BODY),
        },
    )
    res = rss_feeds.discover_feeds(_connect_factory(tmp_path), "https://old.example.com/blog")
    assert [c["feed_url"] for c in res["candidates"]] == ["https://new.example.com/feed.xml"]


def test_r1_trusted_base_is_origin_path_and_no_userinfo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = "http://192.168.1.10:1200/rsshub"
    routes = {
        f"{base}/a": (302, {"Location": "http://user:pw@192.168.1.10:1200/rsshub/b"}, b""),
        f"{base}/c": (302, {"Location": "http://192.168.1.10:1200/admin"}, b""),
        f"{base}/ok": (302, {"Location": f"{base}/final"}, b""),
        f"{base}/final": (200, {}, RSS_BODY),
    }
    _install(monkeypatch, routes)
    for path in ("a", "c"):
        with pytest.raises(rss_feeds.WebSnapshotError):
            rss_feeds.fetch_rss_conditional(f"{base}/{path}", trusted_base=base)
    assert (
        rss_feeds.fetch_rss_conditional(f"{base}/ok", trusted_base=base)["final_url"]
        == f"{base}/final"
    )
    assert (
        rss_feeds.resolve_rsshub_url("rsshub://x", "http://192.168.1.10:80")
        == "http://192.168.1.10:80/x"
    )
    assert rss_feeds._within_base("http://192.168.1.10/x", "http://192.168.1.10:80")


def test_r1_route_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in ("rsshub://a/%252e%252e/b", "rsshub://a/%7f", "http://evil.com/a/b"):
        with pytest.raises(Invalid):
            rss_feeds.normalize_rsshub_route(bad)
    _install(monkeypatch, {})
    res = rss_feeds.discover_feeds(
        _connect_factory(tmp_path, "http://192.168.1.10:1200"), "RSSHUB://anthropic/news"
    )
    assert res["input_url"] == res["candidates"][0]["feed_url"] == "rsshub://anthropic/news"


def test_r1_adapter_edge_cases() -> None:
    url = rss_adapters.resolve_adapter_fetch_urls(
        "https://huggingface.co/api/models?author=deepseek-ai&direction=1", "hf_models", now=0
    )[0]
    assert parse_qs(urlsplit(url).query)["direction"] == ["1"]
    assert (
        rss_adapters.detect_source_kind("https://api.github.com/Users/deepseek-ai/repos")
        == "github_org"
    )


def test_r1_migration_cleans_each_filter_column_on_its_own(tmp_path: Path) -> None:
    from xuntu.data_migration import _merge_rss_tables_in_tx

    connect = _connect_factory(tmp_path)
    rows = [
        {
            "id": "a",
            "feed_url": "https://lab.example.com/a",
            "updated_at": 1,
            "include_keywords": ["a", "b"],
            "exclude_keywords": "x",
        },
        {
            "id": "b",
            "feed_url": "https://lab.example.com/b",
            "updated_at": 1,
            "include_keywords": "keep",
            "exclude_keywords": ",".join(["y" * 80] + [f"w{i}" for i in range(30)]),
        },
    ]
    with closing(connect()) as db, db:
        rss_feeds.ensure_rss_schema(db)
        _merge_rss_tables_in_tx(db, tables={"rss_feeds": rows}, valid_paper_ids=set())
    feeds = {f["id"]: f for f in rss_feeds.list_feeds(connect)["feeds"]}
    assert feeds["a"]["include_keywords"] == "" and feeds["a"]["exclude_keywords"] == "x"
    assert feeds["b"]["include_keywords"] == "keep"
    assert feeds["b"]["exclude_keywords"].split(",") == [f"w{i}" for i in range(20)]


# --- Review round 2 regressions ----------------------------------------------------------------


def test_r2_trusted_base_decoded_path_userinfo_and_port() -> None:
    base = "http://192.168.1.10:1200/rsshub"
    for url in (
        f"{base}/%2e%2e/admin",
        f"{base}/..%2fadmin",
        f"{base}/..\\admin",
        "http://@192.168.1.10:1200/rsshub/admin",
        "http://192.168.1.10:0/rsshub/secret",
    ):
        assert not rss_feeds._within_base(url, base), url
    assert rss_feeds._within_base(f"{base}/anthropic/news", base)
    assert rss_feeds._within_base("http://192.168.1.10/x", "http://192.168.1.10:80")


def test_r2_dot_repo_names_and_opml_site_address(tmp_path: Path) -> None:
    for name in (".", ".."):
        assert rss_feeds._known_candidates(f"https://github.com/deepseek-ai/{name}") is None
    opml = rss_feeds.export_opml_xml(
        [
            {
                "title": "r",
                "feed_url": "rsshub://anthropic/news",
                "site_url": "http://192.168.1.10:1200/anthropic/news",
            },
            {
                "title": "p",
                "feed_url": "https://lab.example.com/rss.xml",
                "site_url": "https://lab.example.com/",
            },
        ]
    )
    assert "192.168" not in opml and 'htmlUrl="https://lab.example.com/"' in opml


def test_r2_migration_caps_total_keyword_length(tmp_path: Path) -> None:
    from xuntu.data_migration import _merge_rss_tables_in_tx

    connect = _connect_factory(tmp_path)
    raw = ",".join(f"{i:02d}" + "k" * 38 for i in range(20))
    rows = [
        {
            "id": "a",
            "feed_url": "https://lab.example.com/a",
            "updated_at": 1,
            "include_keywords": raw,
        }
    ]
    with closing(connect()) as db, db:
        rss_feeds.ensure_rss_schema(db)
        _merge_rss_tables_in_tx(db, tables={"rss_feeds": rows}, valid_paper_ids=set())
    stored = rss_feeds.list_feeds(connect)["feeds"][0]["include_keywords"]
    assert 0 < len(stored) <= 500
    rss_feeds.preview_feed_filter(connect, "a", include_keywords=stored, exclude_keywords="")
