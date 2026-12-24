"""End-to-end tests for arXiv PDF-first import, co-located HTML sync, and shared materials."""

from __future__ import annotations

import base64
import json
import socket
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xuntu import data_migration, main
from xuntu.core.settings import SettingsStore
from xuntu.library import web_import_jobs
from xuntu.library.rss import save, schedule
from xuntu.parsing import arxiv_companion, web_snapshot
from xuntu.parsing.web_snapshot import WebSnapshotError

# Valid 1x1 transparent PNG bytes.
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _build_2page_arxiv_pdf(*, arxiv_tag: str = "2602.12345v1") -> bytes:
    """Create a valid 2-page PDF with Helvetica text lines for deterministic page anchoring."""
    p1_stream = (
        f"BT\n/F1 11 Tf\n72 720 Td\n(arXiv:{arxiv_tag}  cs.CV) Tj\n"
        f"0 -36 Td\n(1 Introduction) Tj\n"
        f"0 -20 Td\n(We study multimodal scientific reading.) Tj\nET\n"
    ).encode("latin-1")
    p2_stream = (
        b"0.1 w\n"
        b"72 520 220 90 re S\n"
        b"72 340 m 500 340 l S\n"
        b"72 280 m 500 280 l S\n"
        b"BT\n/F1 11 Tf\n"
        b"72 500 Td\n(Figure 1: Architecture overview.) Tj\n"
        b"0 -140 Td\n(Table 1: Main benchmark.) Tj\n"
        b"0 -120 Td\n(x + y = z \\(1\\)) Tj\n"
        b"ET\n"
    )

    parts: list[bytes] = [b"%PDF-1.4\n"]
    offsets: list[int] = []

    def add_obj(body: bytes) -> int:
        offsets.append(sum(len(p) for p in parts))
        idx = len(offsets)
        parts.append(f"{idx} 0 obj\n".encode() + body + b"\nendobj\n")
        return idx

    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")  # 1
    add_obj(b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>")  # 2
    add_obj(
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>"
    )  # 3
    add_obj(
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>"
    )  # 4
    add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")  # 5
    add_obj(f"<< /Length {len(p1_stream)} >>\nstream\n".encode() + p1_stream + b"\nendstream")  # 6
    add_obj(f"<< /Length {len(p2_stream)} >>\nstream\n".encode() + p2_stream + b"\nendstream")  # 7

    xref_pos = sum(len(p) for p in parts)
    parts.append(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        parts.append(f"{off:010d} 00000 n \n".encode())
    parts.append(
        f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return b"".join(parts)


_ARXIV_HTML_DOC = b"""<!DOCTYPE html>
<html>
  <head><title>Dual-Modal Scientific Reading</title></head>
  <body>
    <article class="ltx_document">
      <h1 class="ltx_title">Dual-Modal Scientific Reading</h1>
      <h2>1 Introduction</h2>
      <p>We study multimodal scientific reading across PDF and HTML.</p>
      <figure id="S2.F1">
        <img src="2602.12345v1/x1.png" alt="Architecture diagram">
        <figcaption>Figure 1: Architecture overview.</figcaption>
      </figure>
      <figure id="S2.T1" class="ltx_table">
        <figcaption class="ltx_caption">TABLE I: Main benchmark.</figcaption>
        <table class="ltx_tabular">
          <tbody>
            <tr>
              <th class="ltx_th">Model</th>
              <th class="ltx_th">Acc</th>
            </tr>
            <tr>
              <td class="ltx_td">Xuntu</td>
              <td class="ltx_td">96.4</td>
            </tr>
          </tbody>
        </table>
      </figure>
      <table id="S2.E1" class="ltx_equation ltx_eqn_table">
        <tbody>
          <tr>
            <td class="ltx_eqn_cell"><math alttext="x + y = z" display="block"><semantics><mi>x</mi></semantics></math></td>
            <td class="ltx_eqn_eqno">(1)</td>
          </tr>
        </tbody>
      </table>
    </article>
  </body>
</html>
"""

_RSS_ARXIV_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>arXiv cs.CV Feed</title>
    <link>https://arxiv.org</link>
    <item>
      <guid>arxiv-2602-12345v1</guid>
      <title>Dual-Modal Scientific Reading</title>
      <link>https://arxiv.org/abs/2602.12345v1</link>
      <dc:creator>Alice Chen, Bob Li</dc:creator>
      <pubDate>Tue, 10 Feb 2026 09:00:00 GMT</pubDate>
      <description>Abstract text for dual-modal paper.</description>
    </item>
  </channel>
</rss>
"""


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )


def _poll_until(predicate, *, timeout_s: float = 8.0):
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Condition timed out after {timeout_s}s (last={last!r})")


def test_rss_auto_mode_defaults_to_pdf_and_colocates_companion_html(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    _mock_public_dns(monkeypatch)

    pdf_bytes = _build_2page_arxiv_pdf(arxiv_tag="2602.12345v1")

    def _fake_fetch_cond(url: str, **_kwargs):
        web_snapshot.validate_public_url(url)
        return {
            "not_modified": False,
            "final_url": url,
            "content_type": "application/rss+xml",
            "etag": '"e1"',
            "last_modified": "",
            "body": _RSS_ARXIV_FEED,
        }

    def _fake_fetch_safe(url: str, **_kwargs):
        web_snapshot.validate_public_url(url)
        if "/pdf/" in url:
            return url, "application/pdf", pdf_bytes
        if url.endswith("x1.png"):
            return url, "image/png", _PNG_1X1
        if "/html/" in url:
            return url, "text/html; charset=utf-8", _ARXIV_HTML_DOC
        raise AssertionError(f"Unexpected URL fetch: {url}")

    monkeypatch.setattr(schedule, "fetch_rss_conditional", _fake_fetch_cond)
    monkeypatch.setattr(save, "fetch_safe_url", _fake_fetch_safe)
    monkeypatch.setattr(web_import_jobs, "fetch_safe_url", _fake_fetch_safe)
    monkeypatch.setattr(web_snapshot, "fetch_safe_url", _fake_fetch_safe)

    with TestClient(main.app) as client:
        sub = client.post(
            "/api/rss/feeds",
            json={"feed_url": "https://rss.arxiv.org/rss/cs.CV", "fetch_now": True},
        )
        assert sub.status_code == 201, sub.text
        entries = client.get("/api/rss/entries", params={"view": "all"}).json()["items"]
        assert len(entries) == 1
        entry_id = entries[0]["id"]

        saved = client.post(f"/api/rss/entries/{entry_id}/save", json={"mode": "auto"})
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["kind"] == "paper"
        pid = body["paper"]["id"]
        assert body["paper"]["media_kind"] == "pdf"
        assert (data / pid / "source.pdf").is_file()

        ready_paper = _poll_until(
            lambda: (
                p
                if (p := client.get(f"/api/papers/{pid}").json())
                and (p.get("companion_html") or {}).get("status") == "ready"
                else None
            )
        )
        assert ready_paper["media_kind"] == "pdf"
        assert (data / pid / "web_snapshot.json").is_file()
        asset_files = list((data / pid / "assets").glob("*.png"))
        assert len(asset_files) == 1
        asset_name = asset_files[0].name

        # Pre-VLM shared materials route aligns HTML figure, TABLE I, and Eq (1) onto page 2!
        mats = client.get(f"/api/papers/{pid}/parse-result?format=materials")
        assert mats.status_code == 200, mats.text
        mat_items = mats.json()["items"]
        assert len(mat_items) == 3
        fig_item = next(i for i in mat_items if i["kind"] == "figure")
        tbl_item = next(i for i in mat_items if i["kind"] == "table")
        eq_item = next(i for i in mat_items if i["kind"] == "equation")

        assert fig_item["page"] == 2
        assert fig_item["image_url"] == f"/api/papers/{pid}/assets/{asset_name}"
        assert fig_item["shared_from_html"] is True

        assert tbl_item["page"] == 2
        assert tbl_item["rows"] == [["Model", "Acc"], ["Xuntu", "96.4"]]
        assert tbl_item["shared_from_html"] is True

        assert eq_item["page"] == 2
        assert eq_item["text"] == r"x + y = z \tag{1}"
        assert eq_item["label"] == "式 (1)"

        # Asset tree exposes the shared counts cleanly before VLM parsing.
        tree = client.get(f"/api/papers/{pid}/assets-tree")
        assert tree.status_code == 200, tree.text
        primary_assets = tree.json()["primary"]
        assert primary_assets["counts"]["figures"] == 1
        assert primary_assets["counts"]["tables"] == 1
        assert primary_assets["counts"]["equations"] == 1

        # Co-located HTML snapshot, image asset, and companion web-highlights all work on PDF record.
        snap_res = client.get(f"/api/papers/{pid}/web-snapshot")
        assert snap_res.status_code == 200, snap_res.text
        assert snap_res.json()["source_sha256"] == ready_paper["companion_html"]["sha256"]

        img_res = client.get(f"/api/papers/{pid}/assets/{asset_name}")
        assert img_res.status_code == 200
        assert img_res.content == _PNG_1X1

        para_blk = next(b for b in snap_res.json()["blocks"] if b["kind"] == "paragraph")
        hl_put = client.put(
            f"/api/papers/{pid}/web-highlights",
            json={
                "base_version": 0,
                "highlights": [
                    {
                        "id": "ch-1",
                        "blockId": para_blk["block_id"],
                        "start": 0,
                        "end": 8,
                        "quote": para_blk["text"][:8],
                        "color": "#ffd400",
                        "comment": "Companion note",
                    }
                ],
            },
        )
        assert hl_put.status_code == 200, hl_put.text
        assert (
            client.get(f"/api/papers/{pid}/web-highlights").json()["highlights"][0]["id"] == "ch-1"
        )


def test_arxiv_url_import_pdf_first_and_html_404_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    _mock_public_dns(monkeypatch)

    pdf_v1 = _build_2page_arxiv_pdf(arxiv_tag="2602.12345v1")
    pdf_no_html = _build_2page_arxiv_pdf(arxiv_tag="2602.99999v1")

    def _fake_fetch_safe(url: str, **_kwargs):
        web_snapshot.validate_public_url(url)
        if "2602.99999" in url:
            if "/pdf/" in url:
                return url, "application/pdf", pdf_no_html
            raise WebSnapshotError("网页抓取失败（HTTP 404）")
        if "/pdf/" in url:
            return url, "application/pdf", pdf_v1
        if url.endswith("x1.png"):
            return url, "image/png", _PNG_1X1
        if "/html/" in url:
            return url, "text/html; charset=utf-8", _ARXIV_HTML_DOC
        raise AssertionError(f"Unexpected URL fetch: {url}")

    monkeypatch.setattr(web_import_jobs, "fetch_safe_url", _fake_fetch_safe)
    monkeypatch.setattr(web_snapshot, "fetch_safe_url", _fake_fetch_safe)

    with TestClient(main.app) as client:
        # 1) Importing arxiv.org/abs/... downloads PDF first + co-locates HTML in the same dir.
        res1 = client.post(
            "/api/web/import-url",
            json={"url": "https://arxiv.org/abs/2602.12345v1", "archive_images": True},
        )
        assert res1.status_code == 202, res1.text
        job1_id = res1.json()["job_id"]
        done1 = _poll_until(
            lambda: (
                j
                if (j := client.get(f"/api/web/import-jobs/{job1_id}").json())["status"]
                in {"completed", "failed"}
                else None
            )
        )
        assert done1["status"] == "completed", done1
        pid1 = done1["paper"]["id"]
        assert done1["paper"]["media_kind"] == "pdf"
        assert done1["paper"]["companion_html"]["status"] == "ready"
        assert (data / pid1 / "source.pdf").is_file()
        assert (data / pid1 / "web_snapshot.json").is_file()

        # Duplicate check matches existing arXiv PDF across abs/html/vN variants.
        dup = client.get(
            "/api/web/check-duplicate",
            params={"url": "https://arxiv.org/html/2602.12345v2", "prefer_html_only": "false"},
        )
        assert dup.status_code == 200
        assert dup.json()["duplicates"][0]["id"] == pid1

        # 2) When arXiv HTML returns 404, PDF import still succeeds cleanly with status="unavailable".
        res2 = client.post(
            "/api/web/import-url",
            json={"url": "https://arxiv.org/html/2602.99999v1", "archive_images": True},
        )
        assert res2.status_code == 202
        job2_id = res2.json()["job_id"]
        done2 = _poll_until(
            lambda: (
                j
                if (j := client.get(f"/api/web/import-jobs/{job2_id}").json())["status"]
                in {"completed", "failed"}
                else None
            )
        )
        assert done2["status"] == "completed", done2
        pid2 = done2["paper"]["id"]
        assert done2["paper"]["media_kind"] == "pdf"
        assert (data / pid2 / "source.pdf").is_file()
        assert done2["paper"]["companion_html"]["status"] == "unavailable"

        # 3) Explicit prefer_html_only=True preserves standalone web snapshot path.
        res3 = client.post(
            "/api/web/import-url",
            json={
                "url": "https://arxiv.org/html/2602.12345v1",
                "archive_images": False,
                "prefer_html_only": True,
            },
        )
        assert res3.status_code == 202
        job3_id = res3.json()["job_id"]
        done3 = _poll_until(
            lambda: (
                j
                if (j := client.get(f"/api/web/import-jobs/{job3_id}").json())["status"]
                in {"completed", "failed"}
                else None
            )
        )
        assert done3["status"] == "completed", done3
        assert done3["paper"]["media_kind"] == "web"


def test_companion_sync_vlm_merge_and_backup_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = tmp_path / "data"
    restored = tmp_path / "restored"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    _mock_public_dns(monkeypatch)

    pdf_bytes = _build_2page_arxiv_pdf(arxiv_tag="2602.55555v1")

    def _fake_fetch_safe(url: str, **_kwargs):
        web_snapshot.validate_public_url(url)
        if url.endswith("x1.png"):
            return url, "image/png", _PNG_1X1
        if "/html/" in url:
            return url, "text/html; charset=utf-8", _ARXIV_HTML_DOC
        raise AssertionError(f"Unexpected URL fetch: {url}")

    monkeypatch.setattr(web_import_jobs, "fetch_safe_url", _fake_fetch_safe)
    monkeypatch.setattr(web_snapshot, "fetch_safe_url", _fake_fetch_safe)

    with TestClient(main.app) as client:
        # 1) Upload local arXiv PDF -> auto-detects arxiv_id -> sync companion HTML on demand.
        up = client.post(
            "/api/papers/upload?filename=2602.55555v1.pdf&parse=false",
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
        assert up.status_code in (200, 201, 202), up.text
        pid = up.json()["id"]
        assert up.json()["arxiv_id"] == "2602.55555v1"

        sync_res = client.post(f"/api/papers/{pid}/companion-html/sync", json={})
        assert sync_res.status_code == 202, sync_res.text

        ready_paper = _poll_until(
            lambda: (
                p
                if (p := client.get(f"/api/papers/{pid}").json())
                and (p.get("companion_html") or {}).get("status") == "ready"
                else None
            )
        )
        comp_items = arxiv_companion.load_or_build_companion_materials(data, ready_paper)
        assert len(comp_items) == 3

        # 2) Test canonical VLM + companion HTML material fusion directly.
        vlm_stub = [
            {
                "id": "vlm-tbl-1",
                "kind": "table",
                "page": 2,
                "page_width": 612.0,
                "page_height": 792.0,
                "bbox": {"x0": 70.0, "y0": 260.0, "x1": 500.0, "y1": 350.0},
                "caption": "Table 1",
                "rows": [],
                "total_rows": 0,
                "text": "Table 1",
            },
            {
                "id": "vlm-eq-1",
                "kind": "equation",
                "page": 2,
                "page_width": 612.0,
                "page_height": 792.0,
                "bbox": {"x0": 80.0, "y0": 460.0, "x1": 450.0, "y1": 495.0},
                "caption": "",
                "text": "x + y = z (1)",
            },
        ]
        merged = arxiv_companion.merge_canonical_and_companion_materials(vlm_stub, comp_items)
        merged_tbl = next(i for i in merged if i["id"] == "vlm-tbl-1")
        merged_eq = next(i for i in merged if i["id"] == "vlm-eq-1")
        assert merged_tbl["rows"] == [["Model", "Acc"], ["Xuntu", "96.4"]]
        assert merged_tbl["shared_from_html"] is True
        assert merged_tbl["bbox"] == {"x0": 70.0, "y0": 260.0, "x1": 500.0, "y1": 350.0}
        assert merged_eq["text"] == r"x + y = z \tag{1}"
        assert merged_eq["shared_from_html"] is True
        assert any(i["kind"] == "figure" and i.get("image_url") for i in merged)

        # 3) Full export/import preserves source.pdf, web_snapshot.json, and co-located assets/.
        zip_path, _name, manifest = data_migration.build_export_archive(
            data_root=data,
            connect=main.connect,
            settings=main.SETTINGS,
            app_version="test",
            scope="full",
        )
        try:
            assert manifest["stats"]["pdfs"] == 1
            assert manifest["stats"]["web_assets"] == 1

            def _connect_restored():
                import sqlite3

                restored.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(restored / "xuntu.sqlite3", timeout=15)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                return conn

            restored_settings = SettingsStore(_connect_restored)
            summary = data_migration.import_archive(
                archive_path=zip_path,
                data_root=restored,
                connect=_connect_restored,
                settings=restored_settings,
            )
            assert summary["pdfs_restored"] == 1
            assert summary["web_assets_restored"] == 1
            assert (restored / pid / "source.pdf").is_file()
            assert (restored / pid / "web_snapshot.json").is_file()
            assert len(list((restored / pid / "assets").glob("*.png"))) == 1
            restored_loaded = json.loads(
                (restored / pid / "web_snapshot.json").read_text(encoding="utf-8")
            )
            assert restored_loaded["source_sha256"] == ready_paper["companion_html"]["sha256"]
        finally:
            zip_path.unlink(missing_ok=True)


def test_companion_restart_recovery_and_export_sanitization(tmp_path: Path):
    import sqlite3
    from contextlib import closing

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    db_path = data / "xuntu.sqlite3"

    def _connect():
        conn = sqlite3.connect(db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    ready_id = "a" * 24
    failed_id = "b" * 24
    (data / ready_id).mkdir(parents=True, exist_ok=True)
    (data / ready_id / "web_snapshot.json").write_text('{"blocks": []}', encoding="utf-8")

    p_ready = {
        "id": ready_id,
        "title": "Paper Ready",
        "media_kind": "pdf",
        "companion_html": {
            "status": "fetching",
            "url": "https://arxiv.org/html/2602.11111v1",
            "sha256": "deadbeef" * 8,
            "job_id": "job-1",
            "error": None,
        },
        "updated_at": 100.0,
    }
    p_failed = {
        "id": failed_id,
        "title": "Paper Interrupted",
        "media_kind": "pdf",
        "companion_html": {
            "status": "queued",
            "url": "https://arxiv.org/html/2602.22222v1",
            "sha256": None,
            "job_id": "job-2",
            "error": None,
        },
        "updated_at": 100.0,
    }

    sanitized_ready = data_migration._sanitize_exported_paper(p_ready)
    assert sanitized_ready["companion_html"]["status"] == "ready"
    assert sanitized_ready["companion_html"]["job_id"] is None
    assert sanitized_ready["companion_html"]["error"] is None

    sanitized_failed = data_migration._sanitize_exported_paper(p_failed)
    assert sanitized_failed["companion_html"]["status"] == "failed"
    assert sanitized_failed["companion_html"]["job_id"] is None
    assert "未完成" in sanitized_failed["companion_html"]["error"]

    with closing(_connect()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        for item in (p_ready, p_failed):
            db.execute(
                "INSERT OR REPLACE INTO papers (id, payload) VALUES (?, ?)",
                (item["id"], json.dumps(item, ensure_ascii=False)),
            )

    jobs = web_import_jobs.WebImportJobs(
        data_root=lambda: data,
        connect=_connect,
        public=lambda p: p,
    )
    jobs.start()

    with closing(_connect()) as db:
        got_ready = json.loads(
            db.execute("SELECT payload FROM papers WHERE id = ?", (ready_id,)).fetchone()["payload"]
        )
        got_failed = json.loads(
            db.execute("SELECT payload FROM papers WHERE id = ?", (failed_id,)).fetchone()[
                "payload"
            ]
        )

    assert got_ready["companion_html"]["status"] == "ready"
    assert got_ready["companion_html"]["job_id"] is None
    assert got_ready["companion_html"]["error"] is None

    assert got_failed["companion_html"]["status"] == "failed"
    assert got_failed["companion_html"]["job_id"] is None
    assert "中断" in got_failed["companion_html"]["error"]


def test_companion_anchor_pin_verification_and_ink_page_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import threading

    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    _mock_public_dns(monkeypatch)

    pdf_bytes = _build_2page_arxiv_pdf(arxiv_tag="2602.54321v1")
    html_gate = threading.Event()
    use_gate = False

    def _fake_fetch_safe(url: str, **_kwargs):
        web_snapshot.validate_public_url(url)
        if "/pdf/" in url:
            return url, "application/pdf", pdf_bytes
        if url.endswith("x1.png"):
            return url, "image/png", _PNG_1X1
        if "/html/" in url:
            if use_gate:
                html_gate.wait(timeout=3.0)
            return url, "text/html; charset=utf-8", _ARXIV_HTML_DOC
        raise AssertionError(f"Unexpected URL fetch: {url}")

    monkeypatch.setattr(web_import_jobs, "fetch_safe_url", _fake_fetch_safe)
    monkeypatch.setattr(web_snapshot, "fetch_safe_url", _fake_fetch_safe)

    with TestClient(main.app) as client:
        imp = client.post(
            "/api/web/import-url",
            json={"url": "https://arxiv.org/abs/2602.54321v1", "archive_images": True},
        )
        assert imp.status_code == 202, imp.text
        job = imp.json()
        completed = _poll_until(
            lambda: (
                j
                if (j := client.get(f"/api/web/import-jobs/{job['job_id']}").json())
                and j["status"] in {"completed", "failed"}
                else None
            )
        )
        assert completed["status"] == "completed", completed
        pid = completed["paper"]["id"]

        snap_res = client.get(f"/api/papers/{pid}/web-snapshot")
        assert snap_res.status_code == 200, snap_res.text
        snap = snap_res.json()
        para = next(b for b in snap["blocks"] if b["kind"] == "paragraph")
        para_text = para["text"]
        quote = "multimodal scientific reading"
        start = para_text.index(quote)
        end = start + len(quote)

        # Valid companion HTML webAnchor pins cleanly with anchor_kind == web_block.
        pin_ok = client.post(
            f"/api/papers/{pid}/anchors/pin",
            json={
                "source": {
                    "page": 1,
                    "quote": quote,
                    "kind": "text",
                    "origin": "selection",
                    "webAnchor": {
                        "blockId": para["block_id"],
                        "start": start,
                        "end": end,
                    },
                }
            },
        )
        assert pin_ok.status_code == 200, pin_ok.text
        assert pin_ok.json()["anchor_kind"] == "web_block"

        # Fabricated quote or missing blockId on a PDF paper with companion HTML must fail 422.
        pin_bad_quote = client.post(
            f"/api/papers/{pid}/anchors/pin",
            json={
                "source": {
                    "page": 1,
                    "quote": "fabricated non-existent sentence",
                    "kind": "text",
                    "origin": "selection",
                    "webAnchor": {
                        "blockId": para["block_id"],
                        "start": start,
                        "end": end,
                    },
                }
            },
        )
        assert pin_bad_quote.status_code == 422

        pin_bad_block = client.post(
            f"/api/papers/{pid}/anchors/pin",
            json={
                "source": {
                    "page": 1,
                    "quote": quote,
                    "kind": "text",
                    "origin": "selection",
                    "webAnchor": {
                        "blockId": "b-9999",
                        "start": 0,
                        "end": len(quote),
                    },
                }
            },
        )
        assert pin_bad_block.status_code == 422

        # Freehand ink strokes isolate companion HTML (page=0) from PDF page 1 (page=1).
        put_ink = client.put(
            f"/api/papers/{pid}/ink-strokes",
            json={
                "strokes": [
                    {
                        "id": "ink-html-0",
                        "page": 0,
                        "tool": "pen",
                        "color": "#dc2626",
                        "width": 2.8,
                        "opacity": 1.0,
                        "points": [[0.1, 0.1], [0.2, 0.2]],
                    },
                    {
                        "id": "ink-pdf-1",
                        "page": 1,
                        "tool": "highlighter",
                        "color": "#facc15",
                        "width": 16.0,
                        "opacity": 0.36,
                        "points": [[0.2, 0.2], [0.4, 0.2]],
                    },
                ]
            },
        )
        assert put_ink.status_code == 200, put_ink.text
        got_ink = client.get(f"/api/papers/{pid}/ink-strokes")
        assert got_ink.status_code == 200
        assert [(s["id"], s["page"]) for s in got_ink.json()["strokes"]] == [
            ("ink-html-0", 0),
            ("ink-pdf-1", 1),
        ]

        # Concurrent companion-html sync requests for the same PDF coalesce onto one active job.
        use_gate = True
        sync1 = client.post(f"/api/papers/{pid}/companion-html/sync", json={})
        sync2 = client.post(f"/api/papers/{pid}/companion-html/sync", json={})
        assert sync1.status_code == 202, sync1.text
        assert sync2.status_code == 202, sync2.text
        assert sync2.json()["job"]["job_id"] == sync1.json()["job"]["job_id"]
        html_gate.set()
        sync_done = _poll_until(
            lambda: (
                j
                if (j := client.get(f"/api/web/import-jobs/{sync1.json()['job']['job_id']}").json())
                and j["status"] in {"completed", "failed"}
                else None
            )
        )
        assert sync_done["status"] == "completed", sync_done
