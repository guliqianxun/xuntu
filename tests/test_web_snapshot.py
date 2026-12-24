"""Tests for M2 local web article & Markdown snapshots, SSRF blocking, and web_block anchors."""

from __future__ import annotations

import gzip
import http.server
import json
import socket
import sqlite3
import ssl
import threading
import urllib.request
import zlib
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.parsing import web_snapshot


def test_ssrf_blocks_private_loopback_metadata_and_dns_rebinding(monkeypatch):
    for blocked in (
        "http://127.0.0.1:8010/api/health",
        "http://localhost:8080/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.20/admin",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://198.18.1.103/direct-fake-ip",
        "http://intranet/admin",
        "http://mybox.local/doc",
    ):
        with pytest.raises(web_snapshot.SSRFBlockedError):
            web_snapshot.validate_public_url(blocked)

    with pytest.raises(web_snapshot.WebSnapshotError):
        web_snapshot.validate_public_url("file:///etc/passwd")

    # Domain resolving to a private IP must be blocked
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 80))],
    )
    with pytest.raises(web_snapshot.SSRFBlockedError):
        web_snapshot.validate_public_url("https://rebind.example.com/post")

    # Public FQDN resolving to Clash/TUN Fake-IP (198.18.0.0/15) is permitted
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.1.103", 443))
        ],
    )
    assert (
        web_snapshot.validate_public_url(
            "https://claude.com/resources/articles/building-always-on-agents"
        )
        == "https://claude.com/resources/articles/building-always-on-agents"
    )

    # Domain resolving to a globally routable IP passes validation
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    assert (
        web_snapshot.validate_public_url("https://example.com/blog") == "https://example.com/blog"
    )


def test_html_sanitizer_strips_xss_and_produces_deterministic_ast():
    raw_html = """
    <!doctype html>
    <html>
      <head>
        <title>FlashAttention Deep Dive</title>
        <style>body { color: red; }</style>
        <script>alert('xss')</script>
      </head>
      <body>
        <nav><a href="/">Navigation noise</a></nav>
        <article>
          <h1>FlashAttention Deep Dive</h1>
          <p onclick="evil()">FlashAttention uses tiling to avoid materializing the N x N matrix in HBM.</p>
          <iframe src="https://evil.example/frame"></iframe>
          <h2>Algorithm</h2>
          <pre><code class="language-python">for j in range(Tc):
    load_kv_block(j)</code></pre>
          <script type="math/tex; mode=display">O = \\text{softmax}(Q K^T) V</script>
          <table>
            <tr><th>Method</th><th>HBM IO</th></tr>
            <tr><td>Standard</td><td>O(N^2)</td></tr>
            <tr><td>FlashAttention</td><td>O(N^2 d^2 / M)</td></tr>
          </table>
          <figure>
            <img src="/imgs/tiling.png" alt="Tiling diagram" />
            <figcaption>SRAM tiling hierarchy</figcaption>
          </figure>
        </article>
        <footer>Copyright noise</footer>
      </body>
    </html>
    """
    snap = web_snapshot.parse_html_snapshot(raw_html, origin_url="https://blog.example.com/fa")
    assert snap["schema"] == "web-snapshot@1"
    assert snap["title"] == "FlashAttention Deep Dive"
    kinds = [b["kind"] for b in snap["blocks"]]
    assert kinds == [
        "heading",
        "paragraph",
        "heading",
        "code_block",
        "math_block",
        "table",
        "figure",
    ]
    serialized = json.dumps(snap, ensure_ascii=False)
    assert "alert(" not in serialized
    assert "Navigation noise" not in serialized
    assert "Copyright noise" not in serialized
    assert "evil.example" not in serialized
    assert snap["blocks"][3]["language"] == "python"
    assert snap["blocks"][3]["lines"] == ["for j in range(Tc):", "    load_kv_block(j)"]
    assert snap["blocks"][6]["src"] == "https://blog.example.com/imgs/tiling.png"

    # Re-parsing the same HTML yields identical content-addressed SHA-256
    snap2 = web_snapshot.parse_html_snapshot(raw_html, origin_url="https://blog.example.com/fa")
    assert snap["source_sha256"] == snap2["source_sha256"]


def test_markdown_snapshot_and_end_to_end_web_highlights_and_pinned_anchors(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    markdown = """# Understanding KV Cache Quantization

KV cache memory scales linearly with sequence length and batch size.

## Implementation Sketch

```python
scale = x.abs().max() / 127.0
q = (x / scale).round().clamp(-128, 127)
```

$$
\\hat{x} = q \\cdot s
$$

| Precision | Memory |
| --- | --- |
| FP16 | 1.0x |
| INT8 | 0.5x |
"""

    with TestClient(main.app) as client:
        # SSRF-blocked URL import returns 403
        blocked = client.post(
            "/api/web/import-url",
            json={"url": "http://127.0.0.1:8010/api/health"},
        )
        assert blocked.status_code == 403

        # Import Markdown content
        imported = client.post(
            "/api/web/import-content",
            json={
                "content": markdown,
                "format": "markdown",
                "origin_url": "https://notes.example.org/kv-quant",
            },
        )
        assert imported.status_code == 201, imported.text
        item = imported.json()
        assert item["media_kind"] == "web"
        assert item["readable"] is True
        assert item["title"] == "Understanding KV Cache Quantization"
        wid = item["id"]
        sha = item["sha256"]

        # Verify web-snapshot endpoint returns verified blocks
        snap = client.get(f"/api/papers/{wid}/web-snapshot").json()
        assert snap["source_sha256"] == sha
        para = next(b for b in snap["blocks"] if b["kind"] == "paragraph")
        quote = "KV cache memory scales linearly"
        start = para["text"].index(quote)
        end = start + len(quote)

        # Create mutable web highlight via CAS PUT
        hl_put = client.put(
            f"/api/papers/{wid}/web-highlights",
            json={
                "base_version": 0,
                "highlights": [
                    {
                        "id": "whl-1",
                        "blockId": para["block_id"],
                        "start": start,
                        "end": end,
                        "quote": quote,
                        "color": "#ffd400",
                        "comment": "Bottleneck in long-context decoding",
                    }
                ],
            },
        )
        assert hl_put.status_code == 200, hl_put.text
        assert hl_put.json()["version"] == 1

        # Stale base_version returns 409; out-of-range offset returns 422
        assert (
            client.put(
                f"/api/papers/{wid}/web-highlights",
                json={"base_version": 0, "highlights": []},
            ).status_code
            == 409
        )
        assert (
            client.put(
                f"/api/papers/{wid}/web-highlights",
                json={
                    "base_version": 1,
                    "highlights": [
                        {
                            "id": "whl-bad",
                            "blockId": para["block_id"],
                            "start": 0,
                            "end": 9999,
                            "quote": "bad",
                        }
                    ],
                },
            ).status_code
            == 422
        )

        # Pin a Confirmed web_block Anchor and verify tampered quote is rejected
        web_source = {
            "page": 1,
            "quote": quote,
            "kind": "text",
            "origin": "annotation",
            "annotationId": "whl-1",
            "webAnchor": {
                "blockId": para["block_id"],
                "start": start,
                "end": end,
            },
        }
        assert (
            client.post(
                f"/api/papers/{wid}/anchors/pin",
                json={"source": {**web_source, "quote": "tampered quote"}},
            ).status_code
            == 422
        )
        pin_res = client.post(
            f"/api/papers/{wid}/anchors/pin",
            json={"source": web_source},
        )
        assert pin_res.status_code == 200, pin_res.text
        pinned = pin_res.json()
        assert pinned["anchor_kind"] == "web_block"
        assert pinned["anchor_id"].startswith("anchor:")

        # Save ReadingGuide referencing the confirmed web_block anchor
        guide = {
            "version": 1,
            "sourceSha256": sha,
            "example": False,
            "framework": {
                "problem": "KV cache memory pressure",
                "gap": "FP16 scales linearly",
                "approach": "INT8 quantization",
                "contribution": "2x memory reduction",
            },
            "recall": "Quantizing KV cache halves memory bandwidth.",
            "claims": [
                {
                    "id": "c-web-1",
                    "title": "Linear KV growth",
                    "statement": quote,
                    "source": {
                        **web_source,
                        "evidenceState": "confirmed",
                        "anchorId": pinned["anchor_id"],
                        "pinnedAt": pinned["pinned_at"],
                    },
                    "detail": "",
                    "question": "",
                    "formula": "",
                    "reflection": "",
                    "relations": [],
                }
            ],
        }
        saved_guide = client.put(
            f"/api/papers/{wid}/reading-guide",
            json={"base_version": 0, "guide": guide},
        )
        assert saved_guide.status_code == 200, saved_guide.text

        # Delete mutable web highlight; Confirmed Anchor and web-highlights version stay intact
        deleted = client.put(
            f"/api/papers/{wid}/web-highlights",
            json={"base_version": 1, "highlights": []},
        )
        assert deleted.status_code == 200
        assert deleted.json()["version"] == 2
        anchors = client.get(f"/api/papers/{wid}/anchors").json()["anchors"]
        assert len(anchors) == 1 and anchors[0]["anchor_kind"] == "web_block"

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            mat = db.execute(
                "SELECT media_kind, origin_url FROM materials WHERE id=?", (wid,)
            ).fetchone()
            assert tuple(mat) == ("web", "https://notes.example.org/kv-quant")


def test_background_web_url_import_job_queue(tmp_path, monkeypatch):
    import time

    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    monkeypatch.setattr(
        "xuntu.library.web_import_jobs.fetch_safe_url",
        lambda url, **kwargs: (
            url,
            "text/html; charset=utf-8",
            b"<html><head><title>Async Blog</title></head><body><article><h1>Async Blog</h1><p>Processed in background worker.</p></article></body></html>",
        ),
    )

    with TestClient(main.app) as client:
        submitted = client.post(
            "/api/web/import-url",
            json={"url": "https://example.com/async-blog", "archive_images": False},
        )
        assert submitted.status_code == 202, submitted.text
        job = submitted.json()
        assert job["job_id"]
        assert job["status"] in {"queued", "fetching", "saving", "completed"}

        deadline = time.time() + 5.0
        final_job = job
        while time.time() < deadline:
            poll = client.get(f"/api/web/import-jobs/{job['job_id']}")
            assert poll.status_code == 200
            final_job = poll.json()
            if final_job["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert final_job["status"] == "completed", final_job
        assert final_job["paper"]["title"] == "Async Blog"
        assert final_job["paper"]["media_kind"] == "web"
        listed = client.get("/api/web/import-jobs").json()["jobs"]
        assert any(item["job_id"] == job["job_id"] for item in listed)


def test_parse_arxiv_latexml_inline_and_display_math():
    from xuntu.parsing.web_snapshot import parse_html_snapshot

    html = """
    <html>
      <head><title>PiMMNet arXiv HTML</title></head>
      <body>
        <article>
          <h1>PiMMNet</h1>
          <p>We predict <math class="ltx_Math" alttext="x^{1:K}" display="inline"><semantics><mrow><msup><mi>x</mi><mrow><mn>1</mn><mo>:</mo><mi>K</mi></mrow></msup></mrow><annotation encoding="application/x-tex">x^{1:K}</annotation></semantics></math> given radar frames.</p>
          <math class="ltx_Math" alttext="\\mathcal{L} = \\|x - \\hat{x}\\|^2" display="block"><semantics><mrow><mi>L</mi></mrow></semantics></math>
        </article>
      </body>
    </html>
    """
    snap = parse_html_snapshot(html, origin_url="https://arxiv.org/html/2501.00001v1")
    kinds = [b["kind"] for b in snap["blocks"]]
    assert kinds == ["heading", "paragraph", "math_block"]
    assert snap["blocks"][1]["text"] == "We predict $x^{1:K}$ given radar frames."
    assert snap["blocks"][2]["tex"] == r"\mathcal{L} = \|x - \hat{x}\|^2"


def test_parse_html_ignores_void_input_and_embed_before_article():
    from xuntu.parsing.web_snapshot import parse_html_snapshot

    html = """
    <!DOCTYPE html>
    <html>
      <head><title>ArXiv Paper With Search Input</title></head>
      <body>
        <div class="toolbar">
          <input class="form-control" id="form_title" name="form_title" required placeholder="Enter title">
          <embed src="ignored.swf">
        </div>
        <article class="ltx_document">
          <h1>Vision in the Era of Agents</h1>
          <p>First body paragraph after unclosed void input.</p>
          <figure>
            <img src="2611.41879v1/DNA.png" alt="DNA figure">
            <figcaption>Fig. 2: Foundations.</figcaption>
          </figure>
        </article>
      </body>
    </html>
    """
    snap = parse_html_snapshot(html, origin_url="https://arxiv.org/html/2611.41879")
    assert snap["title"] == "ArXiv Paper With Search Input"
    assert [b["kind"] for b in snap["blocks"]] == ["heading", "paragraph", "figure"]
    assert snap["blocks"][1]["text"] == "First body paragraph after unclosed void input."
    assert snap["blocks"][2]["src"] == "https://arxiv.org/html/2611.41879v1/DNA.png"


def test_parse_arxiv_latexml_equations_pubnotes_and_table_cleanup():
    from xuntu.parsing.web_snapshot import parse_html_snapshot

    html = """
    <!DOCTYPE html>
    <html>
      <head><title>Vision in the Era of Agents</title></head>
      <body>
        <article class="ltx_document">
          <h1 class="ltx_title ltx_title_document">Vision in the Era of Agents<span class="ltx_pubnotes"><span class="ltx_pubnote ltx_role_thanks">Thanks: Authors.</span></span></h1>
          <table id="S2.E1" class="ltx_equation ltx_eqn_table">
            <tbody>
              <tr class="ltx_equation ltx_eqn_row">
                <td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>
                <td class="ltx_eqn_cell ltx_align_center"><math alttext="W_{t+1} = \\Phi(W_t)" display="block"><semantics><mi>W</mi></semantics></math></td>
                <td class="ltx_eqn_cell ltx_eqn_eqno">(1)</td>
              </tr>
            </tbody>
          </table>
          <figure id="S3.T1" class="ltx_table">
            <figcaption class="ltx_caption">TABLE I: Adaptation Mechanisms.</figcaption>
            <table class="ltx_tabular ltx_figure_panel">
              <tbody>
                <tr>
                  <td class="ltx_td ltx_border_tt">[][] Dimension</td>
                  <td class="ltx_td ltx_border_tt">Mechanism</td>
                </tr>
                <tr>
                  <td class="ltx_td ltx_border_t">[][]</td>
                  <td class="ltx_td ltx_border_t">Adaptive Observation</td>
                </tr>
                <tr>
                  <td class="ltx_td ltx_border_t">[][] Adaptive Perception</td>
                  <td class="ltx_td ltx_border_t">Re-Observation</td>
                </tr>
              </tbody>
            </table>
          </figure>
        </article>
      </body>
    </html>
    """
    snap = parse_html_snapshot(html, origin_url="https://arxiv.org/html/2611.41879")
    assert [b["kind"] for b in snap["blocks"]] == ["heading", "math_block", "table"]
    assert snap["blocks"][0]["text"] == "Vision in the Era of Agents"
    assert snap["blocks"][1]["tex"] == r"W_{t+1} = \Phi(W_t) \tag{1}"
    tbl = snap["blocks"][2]
    assert tbl["caption"] == "TABLE I: Adaptation Mechanisms."
    assert tbl["headers"] == ["Dimension", "Mechanism"]
    assert tbl["rows"] == [["", "Adaptive Observation"], ["Adaptive Perception", "Re-Observation"]]


def test_web_import_subprocess_isolation_crash_timeout_and_cancel(tmp_path, monkeypatch):
    import sys
    import time

    from xuntu.library.web_import_jobs import WebImportJobs

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )

    def _dummy_connect():
        raise AssertionError("DB should not be written for crashed/timed-out/cancelled jobs")

    # 1. Crash containment: abrupt child exit never affects the parent process.
    crash_jobs = WebImportJobs(
        data_root=lambda: tmp_path / "crash",
        connect=_dummy_connect,
        public=lambda p: p,
        job_timeout_seconds=10.0,
        isolation="subprocess",
        worker_command_factory=lambda _in, _out: [
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('simulated crash\\n'); sys.exit(42)",
        ],
    )
    crash_jobs.start()
    try:
        j1 = crash_jobs.submit(url="https://example.com/crash", title="", archive_images=False)
        deadline = time.time() + 6.0
        cur = j1
        while time.time() < deadline:
            cur = crash_jobs.get_job(j1["job_id"])
            assert cur is not None
            if cur["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.05)
        assert cur["status"] == "failed"
        assert "exit=42" in (cur["error"] or "")
        assert "主服务未受影响" in (cur["error"] or "")
    finally:
        crash_jobs.close()

    # 2. Hard timeout: hung child process is forcibly terminated.
    timeout_jobs = WebImportJobs(
        data_root=lambda: tmp_path / "timeout",
        connect=_dummy_connect,
        public=lambda p: p,
        job_timeout_seconds=1.0,
        isolation="subprocess",
        worker_command_factory=lambda _in, _out: [
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        ],
    )
    timeout_jobs.start()
    try:
        j2 = timeout_jobs.submit(url="https://example.com/hang", title="", archive_images=False)
        deadline = time.time() + 6.0
        cur = j2
        while time.time() < deadline:
            cur = timeout_jobs.get_job(j2["job_id"])
            assert cur is not None
            if cur["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.05)
        assert cur["status"] == "failed"
        assert "超时" in (cur["error"] or "")
    finally:
        timeout_jobs.close()

    # 3. Explicit cancellation: terminates the live child process immediately.
    cancel_jobs = WebImportJobs(
        data_root=lambda: tmp_path / "cancel",
        connect=_dummy_connect,
        public=lambda p: p,
        job_timeout_seconds=30.0,
        isolation="subprocess",
        worker_command_factory=lambda _in, _out: [
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        ],
    )
    cancel_jobs.start()
    try:
        j3 = cancel_jobs.submit(url="https://example.com/cancel", title="", archive_images=False)
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if j3["job_id"] in cancel_jobs._procs:
                break
            time.sleep(0.05)
        cancelled = cancel_jobs.cancel(j3["job_id"])
        assert cancelled is not None
        assert cancelled["status"] == "cancelled"
        assert "worker_pid" not in cancelled
    finally:
        cancel_jobs.close()


def test_web_ink_strokes_and_reading_export(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    with TestClient(main.app) as client:
        imported = client.post(
            "/api/web/import-content",
            json={
                "format": "markdown",
                "title": "Unified Reader Parity Test",
                "origin_url": "https://example.com/parity",
                "content": "# Intro\n\nWeb articles support ink strokes and portable export.\n",
            },
        )
        assert imported.status_code == 201, imported.text
        paper = imported.json()
        pid = paper["id"]

        # 1. Ink strokes GET / PUT work identically for web articles.
        init_ink = client.get(f"/api/papers/{pid}/ink-strokes")
        assert init_ink.status_code == 200, init_ink.text
        assert init_ink.json()["strokes"] == []

        put_ink = client.put(
            f"/api/papers/{pid}/ink-strokes",
            json={
                "strokes": [
                    {
                        "id": "web-stroke-1",
                        "page": 1,
                        "tool": "pen",
                        "color": "#dc2626",
                        "width": 2.8,
                        "opacity": 1.0,
                        "points": [[0.1, 0.2], [0.5, 0.4]],
                    }
                ]
            },
        )
        assert put_ink.status_code == 200, put_ink.text
        assert (
            client.get(f"/api/papers/{pid}/ink-strokes").json()["strokes"][0]["id"]
            == "web-stroke-1"
        )

        # 2. Create a saved highlight and reading guide claim, then verify reading-export JSON & Markdown.
        snap = client.get(f"/api/papers/{pid}/web-snapshot").json()
        para_block = next(b for b in snap["blocks"] if b["kind"] == "paragraph")
        quote = "ink strokes and portable export"
        start = para_block["text"].index(quote)
        end = start + len(quote)
        hl_res = client.put(
            f"/api/papers/{pid}/web-highlights",
            json={
                "base_version": 0,
                "highlights": [
                    {
                        "id": "hl-web-1",
                        "blockId": para_block["block_id"],
                        "start": start,
                        "end": end,
                        "quote": quote,
                        "color": "#ffd400",
                        "comment": "Parity check",
                    }
                ],
            },
        )
        assert hl_res.status_code == 200, hl_res.text

        export_json = client.get(f"/api/papers/{pid}/reading-export")
        assert export_json.status_code == 200, export_json.text
        pkt = export_json.json()
        assert pkt["schema"] == "xuntu-reading-export@1"
        assert pkt["pdf"]["media_kind"] == "web"
        assert pkt["pdf"]["origin_url"] == "https://example.com/parity"
        assert pkt["annotations"]["document"]["annotations"][0]["text"] == quote
        assert (
            pkt["annotations"]["document"]["annotations"][0]["webAnchor"]["blockId"]
            == para_block["block_id"]
        )

        export_md = client.get(f"/api/papers/{pid}/reading-export?format=markdown")
        assert export_md.status_code == 200, export_md.text
        md_text = export_md.text
        assert "Unified Reader Parity Test" in md_text
        assert quote in md_text
        assert "Parity check" in md_text
        assert para_block["block_id"] in md_text


def test_decompress_bounded_handles_valid_streams_and_rejects_bombs():
    payload = b"xuntu-stream-data-" * 64
    gzip_bytes = gzip.compress(payload)
    multi_gzip = gzip.compress(b"hello ") + gzip.compress(b"world")
    zlib_deflate = zlib.compress(payload)
    raw_deflate = zlib.compress(payload)[2:-4]

    assert web_snapshot.decompress_bounded(gzip_bytes, "gzip", 4096) == payload
    assert web_snapshot.decompress_bounded(multi_gzip, "gzip", 4096) == b"hello world"
    assert web_snapshot.decompress_bounded(zlib_deflate, "deflate", 4096) == payload
    assert web_snapshot.decompress_bounded(raw_deflate, "deflate", 4096) == payload
    assert web_snapshot.decompress_bounded(b"plain", "", 4096) == b"plain"

    with pytest.raises(web_snapshot.WebSnapshotError, match="网页解压后体积超过限制"):
        web_snapshot.decompress_bounded(b"A" * 100, "identity", 64)

    bomb_plain = b"A" * (1024 * 1024)
    gzip_bomb = gzip.compress(bomb_plain)
    assert len(gzip_bomb) < 4096
    with pytest.raises(web_snapshot.WebSnapshotError, match="网页解压后体积超过限制"):
        web_snapshot.decompress_bounded(gzip_bomb, "gzip", 4096)

    deflate_bomb = zlib.compress(bomb_plain)
    with pytest.raises(web_snapshot.WebSnapshotError, match="网页解压后体积超过限制"):
        web_snapshot.decompress_bounded(deflate_bomb, "deflate", 4096)
    with pytest.raises(web_snapshot.WebSnapshotError, match="网页解压后体积超过限制"):
        web_snapshot.decompress_bounded(deflate_bomb[2:-4], "deflate", 4096)


def test_validate_public_url_target_and_pinned_opener_prevent_rebinding(monkeypatch):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    cleaned, hostname, ips, used_fake_ip = web_snapshot.validate_public_url_target(
        "https://Example.COM/article"
    )
    assert cleaned == "https://Example.COM/article"
    assert hostname == "example.com"
    assert ips == ["93.184.216.34"]
    assert used_fake_ip is False

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.1.103", 443))
        ],
    )
    _, host_fake, ips_fake, is_fake = web_snapshot.validate_public_url_target(
        "https://claude.com/post"
    )
    assert host_fake == "claude.com"
    assert ips_fake == ["198.18.1.103"]
    assert is_fake is True

    _, lit_host, lit_ips, lit_fake = web_snapshot.validate_public_url_target(
        "http://93.184.216.34/raw"
    )
    assert lit_host == "93.184.216.34"
    assert lit_ips == ["93.184.216.34"]
    assert lit_fake is False

    # Spin up an ephemeral local HTTP server to verify TCP pinning + Host header + gzip bomb guard.
    seen_hosts: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen_hosts.append(self.headers.get("Host", ""))
            if self.path == "/bomb":
                body = gzip.compress(b"B" * (512 * 1024))
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = gzip.compress(b"<article><h1>Pinned</h1><p>OK</p></article>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Ensure build_pinned_opener connects directly to 127.0.0.1 without invoking DNS.
        def _forbid_dns(*_args, **_kwargs):
            raise AssertionError("opener unexpectedly performed a DNS lookup")

        monkeypatch.setattr(socket, "getaddrinfo", _forbid_dns)
        opener = web_snapshot.build_pinned_opener("rebind.example.com", "127.0.0.1")
        with opener.open(f"http://rebind.example.com:{port}/ok", timeout=5) as resp:
            assert resp.status == 200
            assert gzip.decompress(resp.read()) == b"<article><h1>Pinned</h1><p>OK</p></article>"
        assert seen_hosts[-1] == f"rebind.example.com:{port}"

        # End-to-end fetch_safe_url with pinned IP target & bounded gzip decompression.
        monkeypatch.setattr(
            web_snapshot,
            "validate_public_url_target",
            lambda u: (u, "rebind.example.com", ["127.0.0.1"], False),
        )
        final_url, ctype, raw_body = web_snapshot.fetch_safe_url(
            f"http://rebind.example.com:{port}/ok",
            max_bytes=4096,
        )
        assert final_url == f"http://rebind.example.com:{port}/ok"
        assert "text/html" in ctype
        assert raw_body == b"<article><h1>Pinned</h1><p>OK</p></article>"

        with pytest.raises(web_snapshot.WebSnapshotError, match="网页解压后体积超过限制"):
            web_snapshot.fetch_safe_url(
                f"http://rebind.example.com:{port}/bomb",
                max_bytes=4096,
            )
    finally:
        server.shutdown()
        server.server_close()

    # Verify HTTPS SNI server_hostname and Fake-IP skip-pinning behavior.
    captured_pins: list[tuple[str, str | None]] = []
    real_build_opener = urllib.request.build_opener

    class _FakeSocket:
        def setsockopt(self, *_args) -> None:
            return

        def close(self) -> None:
            return

    sni_seen: list[str | None] = []
    monkeypatch.setattr(
        web_snapshot,
        "_connect_pinned_ip",
        lambda ip, port, timeout, src: _FakeSocket(),
    )
    monkeypatch.setattr(
        ssl.SSLContext,
        "wrap_socket",
        lambda self, sock, server_hostname=None, **_kw: sni_seen.append(server_hostname) or sock,
    )
    https_opener = web_snapshot.build_pinned_opener("rebind.example.com", "93.184.216.34")
    https_handler = next(
        h for h in https_opener.handlers if type(h).__name__ == "_PinnedHTTPSHandler"
    )
    conn_cls = None

    def _capture_do_open(http_class, _req, **kwargs):
        nonlocal conn_cls
        conn_cls = http_class
        conn = http_class("rebind.example.com", **kwargs)
        conn.connect()
        raise urllib.error.URLError("probe complete")

    monkeypatch.setattr(https_handler, "do_open", _capture_do_open)
    with pytest.raises(urllib.error.URLError, match="probe complete"):
        https_opener.open("https://rebind.example.com/test", timeout=5)
    assert sni_seen == ["rebind.example.com"]

    # Fake-IP skips IP pinning (pinned_ip=None).
    monkeypatch.setattr(
        web_snapshot,
        "validate_public_url_target",
        lambda u: (u, "claude.com", ["198.18.1.103"], True),
    )

    def _spy_build_pinned(host: str, pinned_ip: str | None):
        captured_pins.append((host, pinned_ip))
        opener = real_build_opener(web_snapshot._NoRedirectHandler)
        monkeypatch.setattr(
            opener, "open", lambda *_a, **_kw: (_ for _ in ()).throw(urllib.error.URLError("stop"))
        )
        return opener

    monkeypatch.setattr(web_snapshot, "build_pinned_opener", _spy_build_pinned)
    with pytest.raises(web_snapshot.WebSnapshotError, match="无法连接目标网页"):
        web_snapshot.fetch_safe_url("https://claude.com/post")
    assert captured_pins == [("claude.com", None)]


def test_parse_arxiv_latexml_algorithm_keeps_lines_and_inline_math():
    from xuntu.parsing.web_snapshot import parse_html_snapshot

    html = r"""
    <html><body><article class="ltx_document">
    <p class="ltx_p">Before the algorithm.</p>
    <figure id="alg1" class="ltx_float ltx_float_algorithm ltx_framed">
      <figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_float">Algorithm 1</span> Online training</figcaption>
      <div class="ltx_listing">
        <div class="ltx_listingline"><span class="ltx_tag ltx_tag_listingline">1:</span>
          <span class="ltx_text ltx_font_bold">Require:</span><span class="ltx_text"> policy </span>
          <math class="ltx_Math" alttext="\pi_{\theta}" display="inline"><mi>p</mi></math><span class="ltx_text">, reward </span>
          <math class="ltx_Math" alttext="r(x)" display="inline"><mi>r</mi></math><span class="ltx_text">.</span>
        </div>
        <div class="ltx_listingline"><span class="ltx_tag ltx_tag_listingline">2:</span>
          <span class="ltx_text ltx_font_bold">return</span>
          <math class="ltx_Math" alttext="N\geq 1" display="inline"><mi>N</mi></math>
        </div>
      </div>
    </figure>
    <p class="ltx_p">After the algorithm.</p>
    </article></body></html>
    """
    snap = parse_html_snapshot(html, origin_url="https://arxiv.org/html/2501.00002v1")
    assert [(block["kind"], block.get("text")) for block in snap["blocks"]] == [
        ("paragraph", "Before the algorithm."),
        ("paragraph", "Algorithm 1 Online training"),
        ("paragraph", r"1: Require: policy $\pi_{\theta}$, reward $r(x)$."),
        ("paragraph", r"2: return $N\geq 1$"),
        ("paragraph", "After the algorithm."),
    ]
