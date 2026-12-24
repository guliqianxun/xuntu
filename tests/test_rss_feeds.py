"""Tests for two-tier RSS/Atom/JSON Feed & OPML subscription service and 「寻之」 RSS skill pack."""

from __future__ import annotations

import gzip
import http.server
import json
import socket
import threading
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pypdf import PdfWriter

from xuntu import main
from xuntu.agent import tools_discovery
from xuntu.library import citation_map, topic_recommend
from xuntu.library.rss import fetch, parse, save, schedule
from xuntu.parsing import web_snapshot

RSS2_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Precipitation &amp; Vision Blog</title>
    <link>https://example.org/blog</link>
    <item>
      <guid>post-2026-01</guid>
      <title>Multi-Scale Advection Priors in Diffusion</title>
      <link>https://arxiv.org/abs/2601.54321</link>
      <dc:creator>Alice Chen, Bob Li</dc:creator>
      <pubDate>Tue, 10 Feb 2026 09:00:00 GMT</pubDate>
      <description>&lt;p&gt;We benchmark &lt;b&gt;nowcasting&lt;/b&gt; with DOI 10.1000/adv.2026.&lt;/p&gt;</description>
    </item>
  </channel>
</rss>
"""

RSS1_RDF_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF
  xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
  xmlns="http://purl.org/rss/1.0/"
  xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel rdf:about="http://arxiv.org/rss/cs.CV">
    <title>cs.CV updates on arXiv.org</title>
    <link>http://arxiv.org/</link>
  </channel>
  <item rdf:about="http://arxiv.org/abs/2603.00123">
    <title>Grounded Token Graphs for Scientific Reading</title>
    <link>https://arxiv.org/abs/2603.00123</link>
    <dc:creator>Carol Zhang</dc:creator>
    <dc:date>2026-03-04T00:00:00Z</dc:date>
    <description>Abstract: Verifiable spans keep summaries honest.</description>
  </item>
</rdf:RDF>
"""

ATOM_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>AI Systems Atom Feed</title>
  <link rel="alternate" href="https://example.org/atom-site"/>
  <entry>
    <id>urn:entry:atom-1</id>
    <title>High-Throughput PDF Layout Parsing</title>
    <link rel="alternate" href="https://example.org/papers/layout"/>
    <link rel="related" type="application/pdf" href="https://example.org/papers/layout.pdf"/>
    <author><name>David Wang</name></author>
    <published>2026-04-01T12:00:00Z</published>
    <summary>Zero-dependency layout heuristics for multi-column manuscripts.</summary>
  </entry>
</feed>
"""

JSON_FEED_SAMPLE = json.dumps(
    {
        "version": "https://jsonfeed.org/version/1.1",
        "title": "ML Research Notes",
        "home_page_url": "https://example.org/ml",
        "items": [
            {
                "id": "jf-1",
                "url": "https://example.org/ml/note-1",
                "title": "Calibrated Ensembles for Extreme Events",
                "content_html": "<p>Short HTML <em>summary</em> for testing.</p>",
                "authors": [{"name": "Eve Liu"}],
                "date_published": "2026-05-01T08:00:00Z",
                "attachments": [
                    {"url": "https://example.org/ml/note-1.pdf", "mime_type": "application/pdf"}
                ],
            }
        ],
    }
).encode("utf-8")


def _pdf_bytes() -> bytes:
    import io

    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(buf)
    return buf.getvalue()


def test_rss_parsers_xxe_guard_and_opml_roundtrip():
    r2 = parse.parse_feed_payload(RSS2_SAMPLE, "application/rss+xml")
    assert r2["title"] == "Precipitation & Vision Blog"
    assert len(r2["entries"]) == 1
    e0 = r2["entries"][0]
    assert e0["arxiv_id"] == "2601.54321"
    assert e0["html_url"] == "https://arxiv.org/html/2601.54321"
    assert e0["pdf_url"] == "https://arxiv.org/pdf/2601.54321"
    assert e0["doi"] == "10.1000/adv.2026"
    assert e0["authors"] == ["Alice Chen", "Bob Li"]
    assert e0["published_at"] == "2026-02-10"
    assert "<p>" not in e0["summary"]

    rdf = parse.parse_feed_payload(RSS1_RDF_SAMPLE, "application/rdf+xml")
    assert rdf["title"] == "cs.CV updates on arXiv.org"
    assert rdf["entries"][0]["arxiv_id"] == "2603.00123"
    assert rdf["entries"][0]["published_at"] == "2026-03-04"

    atom = parse.parse_feed_payload(ATOM_SAMPLE, "application/atom+xml")
    assert atom["title"] == "AI Systems Atom Feed"
    assert atom["entries"][0]["pdf_url"] == "https://example.org/papers/layout.pdf"

    jf = parse.parse_feed_payload(JSON_FEED_SAMPLE, "application/feed+json")
    assert jf["title"] == "ML Research Notes"
    assert jf["entries"][0]["authors"] == ["Eve Liu"]
    assert jf["entries"][0]["pdf_url"] == "https://example.org/ml/note-1.pdf"

    xxe_payload = b"""<?xml version="1.0"?>
    <!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
    <rss version="2.0"><channel><title>&xxe;</title></channel></rss>
    """
    with pytest.raises(ValueError, match="安全边界拦截"):
        parse.parse_feed_payload(xxe_payload)

    opml_out = parse.export_opml_xml(
        [
            {
                "title": "cs.CV",
                "feed_url": "https://rss.arxiv.org/rss/cs.CV",
                "site_url": "https://arxiv.org/",
                "category": "arXiv",
            }
        ]
    )
    parsed_opml = parse.parse_opml_feeds(opml_out)
    assert len(parsed_opml) == 1
    assert parsed_opml[0]["category"] == "arXiv"
    assert parsed_opml[0]["feed_url"] == "https://rss.arxiv.org/rss/cs.CV"


def test_rss_two_tier_flow_ssrf_conditional_poll_and_xunzhi_proposals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    poll_state = {"calls": 0, "etag": '"v1"', "last_modified": "Tue, 10 Feb 2026 09:00:00 GMT"}
    sample_pdf = _pdf_bytes()

    def _fake_fetch_conditional(url: str, *, etag: str = "", last_modified: str = "", **_kwargs):
        web_snapshot.validate_public_url(url)
        poll_state["calls"] += 1
        if "atom.xml" in url:
            if etag == poll_state["etag"]:
                return {
                    "not_modified": True,
                    "final_url": url,
                    "content_type": "",
                    "etag": etag,
                    "last_modified": last_modified,
                    "body": b"",
                }
            return {
                "not_modified": False,
                "final_url": url,
                "content_type": "application/atom+xml",
                "etag": poll_state["etag"],
                "last_modified": poll_state["last_modified"],
                "body": ATOM_SAMPLE,
            }
        return {
            "not_modified": False,
            "final_url": url,
            "content_type": "application/rss+xml",
            "etag": "",
            "last_modified": "",
            "body": RSS2_SAMPLE,
        }

    def _fake_fetch_safe(url: str, **_kwargs):
        web_snapshot.validate_public_url(url)
        return url, "application/pdf", sample_pdf

    submitted_web_jobs: list[dict] = []

    def _fake_web_submit(*, url: str, title: str, archive_images: bool, replace_paper_id=None):
        job = {
            "job_id": f"rssweb{len(submitted_web_jobs) + 1}",
            "url": url,
            "title": title,
            "archive_images": archive_images,
            "status": "queued",
            "progress": "已入队",
            "paper": None,
            "error": None,
            "created_at": 100.0,
            "updated_at": 100.0,
        }
        submitted_web_jobs.append(job)
        return job

    monkeypatch.setattr(schedule, "fetch_rss_conditional", _fake_fetch_conditional)
    monkeypatch.setattr(save, "fetch_safe_url", _fake_fetch_safe)
    monkeypatch.setattr(main.WEB_IMPORTER, "submit", _fake_web_submit)

    with TestClient(main.app) as client:
        # 1) SSRF guard blocks loopback and metadata URLs synchronously
        bad_feed = client.post("/api/rss/feeds", json={"feed_url": "http://127.0.0.1:8011/rss.xml"})
        assert bad_feed.status_code == 422
        bad_meta = client.post(
            "/api/rss/feeds",
            json={"feed_url": "http://169.254.169.254/latest/meta-data/"},
        )
        assert bad_meta.status_code == 422

        # 2) Subscribe Atom feed & verify conditional 304 caching
        sub = client.post(
            "/api/rss/feeds",
            json={
                "feed_url": "https://example.org/atom.xml",
                "category": "Systems",
                "fetch_now": True,
            },
        )
        assert sub.status_code == 201, sub.text
        atom_feed = sub.json()["feed"]
        assert sub.json()["added_entries"] == 1
        assert atom_feed["unread_count"] == 1

        ref = client.post(f"/api/rss/feeds/{atom_feed['id']}/refresh")
        assert ref.status_code == 200
        assert ref.json()["not_modified"] is True
        assert ref.json()["added_entries"] == 0

        # 3) Two-tier guarantee: subscribing & polling NEVER pollutes curated /api/papers
        assert client.get("/api/papers").json() == []

        # 4) OPML import silently skips private URLs and keeps public ones
        opml_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <opml version="2.0"><body>
          <outline text="ML" title="ML">
            <outline type="rss" text="Diffusion" title="Diffusion" xmlUrl="https://example.org/rss2.xml"/>
            <outline type="rss" text="LocalSecret" title="LocalSecret" xmlUrl="http://127.0.0.1/secret.xml"/>
          </outline>
        </body></opml>"""
        imp = client.post("/api/rss/opml/import", json={"opml_xml": opml_xml, "fetch_now": True})
        assert imp.status_code == 200, imp.text
        assert imp.json()["imported_count"] == 1
        assert imp.json()["skipped_count"] == 1
        assert imp.json()["total_unread"] == 2

        # 5) Save Atom entry as PDF into curated PaperStore
        entries_res = client.get("/api/rss/entries", params={"unread_only": "true"}).json()
        atom_entry = next(
            item for item in entries_res["items"] if item["feed_id"] == atom_feed["id"]
        )
        rss2_entry = next(item for item in entries_res["items"] if item["arxiv_id"] == "2601.54321")

        saved_pdf = client.post(f"/api/rss/entries/{atom_entry['id']}/save", json={"mode": "pdf"})
        assert saved_pdf.status_code == 200, saved_pdf.text
        assert saved_pdf.json()["kind"] == "paper"
        assert len(client.get("/api/papers").json()) == 1
        # Saving from the inbox is no reading: nothing is recorded, nothing goes on the cart.
        footprints = client.get("/api/analytics/footprints").json()
        assert footprints["cart"]["books"] == 0 and footprints["road"]["read_days"] == 0

        # Saving arXiv RSS2 entry via arxiv_html queues background web snapshot without polluting PDFs
        saved_web = client.post(
            f"/api/rss/entries/{rss2_entry['id']}/save",
            json={"mode": "arxiv_html"},
        )
        assert saved_web.status_code == 200, saved_web.text
        assert saved_web.json()["kind"] == "web_job"
        assert submitted_web_jobs[0]["url"] == "https://arxiv.org/html/2601.54321"

        # 6) Exercise 「寻之」 RSS skill pack preview-then-confirm proposal
        def scripted_rss_agent(messages, _info: AgentInfo):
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
                            tool_name="propose_subscribe_rss_feed",
                            args={
                                "feed_url": "https://rss.arxiv.org/rss/cs.AI",
                                "title": "arXiv cs.AI",
                                "category": "arXiv",
                            },
                        )
                    ]
                )
            return ModelResponse(
                parts=[TextPart(content="已为你生成订阅 arXiv cs.AI 的操作建议。")]
            )

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(scripted_rss_agent))
        chat = client.post("/api/agent/chat", json={"message": "帮我订阅 arXiv cs.AI"})
        assert chat.status_code == 200, chat.text
        prop = chat.json()["message"]["proposals"][0]
        assert prop["action_type"] == "subscribe_rss_feed"
        assert len(client.get("/api/rss/feeds").json()["feeds"]) == 2  # not subscribed yet!

        confirmed = client.post(f"/api/agent/proposals/{prop['proposal_id']}/confirm")
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["proposal"]["status"] == "executed"
        assert len(client.get("/api/rss/feeds").json()["feeds"]) == 3


def test_fetch_rss_conditional_pinned_ip_redirects_and_gzip_bomb_guard(monkeypatch):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    seen_hosts: list[str] = []

    class _FeedHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen_hosts.append(self.headers.get("Host", ""))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://feed2.example.com:" + str(port) + "/feed.xml")
                self.end_headers()
                return
            if self.path == "/bomb.xml":
                body = gzip.compress(b"X" * (512 * 1024))
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = gzip.compress(RSS2_SAMPLE)
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FeedHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        pinned_calls: list[tuple[str, str | None]] = []
        real_build_pinned = fetch.build_pinned_opener

        def _spy_pinned(host: str, ip: str | None):
            pinned_calls.append((host, ip))
            return real_build_pinned(host, ip)

        def _fake_target(url: str):
            if "feed2.example.com" in url:
                return url, "feed2.example.com", ["127.0.0.1"], False
            return url, "feed1.example.com", ["127.0.0.1"], False

        def _forbid_dns(*_args, **_kwargs):
            raise AssertionError("DNS lookup must not happen after IP pinning")

        monkeypatch.setattr(fetch, "validate_public_url_target", _fake_target)
        monkeypatch.setattr(fetch, "build_pinned_opener", _spy_pinned)
        monkeypatch.setattr(socket, "getaddrinfo", _forbid_dns)

        res = fetch.fetch_rss_conditional(
            f"http://feed1.example.com:{port}/redirect", max_bytes=65536
        )
        assert res["not_modified"] is False
        assert res["final_url"] == f"http://feed2.example.com:{port}/feed.xml"
        assert res["body"] == RSS2_SAMPLE
        assert pinned_calls == [
            ("feed1.example.com", "127.0.0.1"),
            ("feed2.example.com", "127.0.0.1"),
        ]
        assert seen_hosts == [f"feed1.example.com:{port}", f"feed2.example.com:{port}"]

        with pytest.raises(ValueError, match="订阅源解压后体积超过限制"):
            fetch.fetch_rss_conditional(
                f"http://feed1.example.com:{port}/bomb.xml", max_bytes=2048
            )

        # Fake-IP target passes pinned_ip=None to build_pinned_opener.
        fake_pins: list[tuple[str, str | None]] = []
        monkeypatch.setattr(
            fetch,
            "validate_public_url_target",
            lambda u: (u, "fake.example.com", ["198.18.1.10"], True),
        )

        class _FailOpener:
            def open(self, *_a, **_kw):
                raise urllib.error.URLError("stop")

        monkeypatch.setattr(
            fetch,
            "build_pinned_opener",
            lambda host, ip: fake_pins.append((host, ip)) or _FailOpener(),
        )
        with pytest.raises(ValueError, match="无法连接订阅源"):
            fetch.fetch_rss_conditional("https://fake.example.com/rss.xml")
        assert fake_pins == [("fake.example.com", None)]
    finally:
        server.shutdown()
        server.server_close()


def test_parse_arxiv_atom_rejects_xxe_and_external_dtd():
    xxe_payloads = [
        """<?xml version="1.0"?>
        <!DOCTYPE feed [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
        <feed xmlns="http://www.w3.org/2005/Atom"><entry><title>&xxe;</title></entry></feed>""",
        """<?xml version="1.0"?>
        <!DOCTYPE feed SYSTEM "https://evil.example/external.dtd">
        <feed xmlns="http://www.w3.org/2005/Atom"></feed>""",
        """<?xml version="1.0"?>
        <!DOCTYPE feed PUBLIC "-//Example//DTD//" "https://evil.example/external.dtd">
        <feed xmlns="http://www.w3.org/2005/Atom"></feed>""",
        """<?xml version="1.0"?>
        <!ELEMENT feed ANY>
        <feed xmlns="http://www.w3.org/2005/Atom"></feed>""",
    ]
    for payload in xxe_payloads:
        with pytest.raises(ValueError, match="安全边界拦截"):
            tools_discovery.parse_arxiv_atom(payload)


def _work(num: int, refs: list[int], **extra) -> dict:
    return {
        "id": f"https://openalex.org/W{num}",
        "display_name": f"Paper {num}",
        "title": f"Paper {num}",
        "doi": f"https://doi.org/10.1/w{num}",
        "publication_date": "2026-01-01",
        "cited_by_count": num,
        "referenced_works": [f"https://openalex.org/W{ref}" for ref in refs],
        "abstract_inverted_index": {"Fog": [0]},
        **extra,
    }


def test_collection_recommendations_explain_themselves_and_file_what_is_saved(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    asked: list[dict[str, str]] = []
    throttled = [True]
    # Seeds 1 and 2 share reference 90. 10 cites a seed, 11 is already in the library, 12 only
    # matches the words and lists no references, 13 is a survey sharing one reference, 14 matches
    # the words but its references are about something else.
    survey = _work(13, [90, *range(1000, 1200)])
    works = {
        1: _work(1, [90, 91]),
        2: _work(2, [90, 92]),
        10: _work(10, [1, 90]),
        11: _work(11, [1, 2, 90]),
        12: _work(12, []),
        13: survey,
        14: _work(14, [500, 501]),
        90: _work(90, []),
    }

    def fake_fetch(url: str, **_kw):
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        asked.append(query)
        kind, _, value = query["filter"].partition(":")
        recent = "to_publication_date" in value and query.get("sort") == "publication_date:desc"
        if kind == "doi":
            # The second was asked by its arXiv DOI and has since come out in a journal.
            found = [
                works[1],
                {**works[2], "doi": "https://doi.org/10.9/j", "title": "MINE 1 rest"},
            ]
        elif kind == "cites":
            found = [survey, works[10], works[11]] if recent else []
        elif kind == "title_and_abstract.search":
            if throttled:
                throttled.clear()
                raise fetch.FeedFetchError("HTTP 429", status=429, retry_after="0")
            found = [works[12], works[14]]
        else:
            found = [works[int(ref[1:])] for ref in value.split("|")]
        return {"body": json.dumps({"results": found}).encode(), "etag": "", "last_modified": ""}

    submitted: list[dict] = []

    def fake_submit(*, url, title, archive_images, rss_entry_id=None, collection_id=None):
        submitted.append({"url": url, "entry": rss_entry_id, "collection": collection_id})
        return {"job_id": "job1"}

    monkeypatch.setattr(fetch, "fetch_rss_conditional", fake_fetch)
    monkeypatch.setattr(main.WEB_IMPORTER, "submit", fake_submit)

    with TestClient(main.app) as client:
        with closing(main.connect()) as db, db:
            for num, paper in enumerate(("10.1/W1", "10.1/w2", "10.1/w11", None)):
                payload = {"id": f"p{num}", "title": f"Mine {num}: rest", "doi": paper}
                db.execute("INSERT INTO papers VALUES (?, ?)", (f"p{num}", json.dumps(payload)))
            db.execute("INSERT INTO collections VALUES ('local:fog', '海雾', NULL, 'local', NULL)")
            db.executemany(
                "INSERT INTO local_memberships VALUES (?, 'local:fog')", [("p0",), ("p1",), ("p3",)]
            )

        def subscribe(collection: str, words: str):
            query = urlencode({"collection": collection, "q": words})
            return client.post(
                "/api/rss/feeds", json={"feed_url": f"https://api.openalex.org/works?{query}"}
            )

        assert subscribe("local:gone", "fog").status_code == 422
        # OpenAlex would take everything after an open quote, the dates too, as words to find.
        for broken in ('"sea fog', "(fog OR haze"):
            assert "成对" in subscribe("local:fog", broken).json()["detail"]
        assert client.get("/api/rss/feeds").json()["feeds"] == []
        first = subscribe("local:fog", "fog, “sea”?")
        assert first.status_code == 201, first.text
        feed = first.json()["feed"]
        assert (feed["title"], feed["category"], feed["last_error"]) == ("海雾", "按分类推荐", None)
        assert {q["filter"].split(",")[0] for q in asked} >= {
            "doi:10.1/w1|10.1/w2",
            "cites:W1|W2",
            'title_and_abstract.search:fog "sea"',
        }

        items = client.get(
            "/api/rss/entries", params={"feed_id": feed["id"], "sort": "hot_desc"}
        ).json()["items"]
        assert items[-1]["title"] == "Paper 12"  # nothing but the words speaks for it
        by_title = {item["title"]: item for item in items}
        assert set(by_title) == {"Paper 10", "Paper 12", "Paper 13", "Paper 90"}
        assert by_title["Paper 10"]["metrics"]["why"] == (
            "引用了你的《Mine 0》，有 1 篇参考文献与这个分类相同"
        )
        assert by_title["Paper 90"]["metrics"]["lane"] == "root"
        assert by_title["Paper 90"]["metrics"]["why"].startswith("这个分类里有 2 篇引用了它")
        assert "没有重合" in by_title["Paper 12"]["metrics"]["why"]

        network = client.get(f"/api/rss/feeds/{feed['id']}/map").json()
        at = {node["title"]: position for position, node in enumerate(network["nodes"])}
        assert [at["Paper 10"], at["Mine 0: rest"]] in network["cites"]
        assert [network["nodes"][at[f"Mine {n}: rest"]]["paper_id"] for n in (0, 1)] == ["p0", "p1"]
        assert network["unresolved"] == 1  # p3 has neither DOI nor arXiv id
        assert {item["title"] for item in network["entries"]} == set(by_title)
        # No key was given; one that is goes with the request and never comes back readable.
        assert "api_key" not in asked[-1]
        saved = client.put("/api/settings/credentials", json={"openalex_api_key": "oa-secret-1234"})
        assert saved.json()["credential_masks"]["openalex_api_key"] == "oa-••••1234"
        client.post(f"/api/rss/feeds/{feed['id']}/refresh")
        assert asked[-1]["api_key"] == "oa-secret-1234"
        assert "oa-secret" not in client.get("/api/rss/feeds").text

        entry = by_title["Paper 10"]
        assert client.post(f"/api/rss/entries/{entry['id']}/save", json={}).status_code == 200
        assert submitted == [
            {"url": "https://doi.org/10.1/w10", "entry": entry["id"], "collection": "local:fog"}
        ]

        # Other keywords for the same collection change its source instead of adding a second one.
        again = subscribe("local:fog", "haze").json()["feed"]
        assert again["id"] == feed["id"] and "haze" in again["feed_url"]


def test_recommendation_rank_prefers_shared_references_over_long_lists():
    seeds = [{"title": "Mine", "doi": "10.1/w1"}]
    focused, survey = _work(5, [90, 91]), _work(6, [90, 91, 92, *range(1000, 1300)])
    pool = [survey, *(_work(num, [90, *range(num * 50, num * 50 + 30)]) for num in range(40, 60))]

    def get(url: str) -> dict:
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        kind, _, value = query["filter"].partition(":")
        if kind == "doi":
            return {"results": [_work(1, [90, 91, 92])]}
        if kind == "cites":
            return {"results": [*pool, focused] if query["sort"] == "publication_date:desc" else []}
        wanted = {int(ref[1:]) for ref in value.split("|")}
        return {
            "results": [w for w in [*pool, focused] if int(w["id"].rsplit("W", 1)[1]) in wanted]
        }

    entries, _network = topic_recommend.recommend(
        seeds, "", in_library=lambda _w: False, get=get, now=1.8e9
    )
    assert entries[0]["title"] == "Paper 5"


def test_recommendations_say_which_papers_were_not_asked_about_and_keep_old_dois_whole():
    """A collection larger than one request, a paper with no identifier, one nobody has heard of,
    and a DOI of the kind a link parser cuts at its "<"."""
    old_doi = "10.1175/1520-0434(1995)010<0606:aitdaa>2.0.co;2"
    mine = [{"id": f"p{n}", "title": f"Mine {n}", "doi": f"10.1/w{n}"} for n in range(60)]
    mine = [{"id": "bare", "title": "No identifier"}, *mine]

    def get(url: str) -> dict:
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        kind, _, value = query["filter"].partition(":")
        if kind == "doi":
            asked = [int(doi.rsplit("w", 1)[1]) for doi in value.split("|")]
            return {"results": [_work(n, [900]) for n in asked if n != 7]}
        root = _work(900, [], doi=f"https://doi.org/{old_doi}")
        return {"results": [root] if kind == "openalex" else []}

    entries, network = topic_recommend.recommend(
        mine, "", in_library=lambda _w: False, get=get, now=1.8e9
    )
    assert (network["unresolved"], network["left_out"]) == (2, 10)
    assert parse._enrich_entry(entries[0])["doi"] == old_doi


def test_citation_map_finds_the_trunk_and_dates_preprints_by_their_number():
    def dated(num: int, date: str, refs: list[int], **extra) -> dict:
        return _work(num, refs, publication_date=date, **extra)

    works = [
        dated(1, "1995-09-01", []),
        dated(2, "2007-11-01", [1]),
        dated(3, "2020-05-01", [1, 2]),
        # Journal version of 2027, but the preprint is from 2021 and 5 already builds on it.
        dated(4, "2027-01-01", [3], arxiv_id="2103.00001"),
        dated(5, "2023-08-01", [2, 4]),
        dated(6, "2001-01-01", [5]),  # cites the future: kept as a citation, not walked
        dated(7, "2010-01-01", []),
    ]
    ids, cites, trunk = citation_map.citation_map({work["id"]: work for work in works})
    order = [int(work_id.rsplit("W", 1)[1]) for work_id in ids]
    assert order == [1, 6, 2, 7, 3, 4, 5]
    assert [order[position] for position in trunk] == [1, 2, 3, 4, 5]
    assert [order.index(6), order.index(5)] in cites and len(cites) == 7
    assert citation_map.citation_map({}) == ([], [], [])
