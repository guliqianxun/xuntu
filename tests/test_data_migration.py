"""Tests for cross-platform split metadata/PDF export, import, re-linking, and safety bounds."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import stat
import zipfile
from contextlib import closing

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main


def _make_pdf_bytes(width: int = 600, height: int = 800, pages: int = 1) -> bytes:
    writer = PdfWriter()
    for idx in range(pages):
        writer.add_blank_page(width=width + idx, height=height)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _setup_instance(tmp_path, monkeypatch, name: str):
    root = tmp_path / name
    data = root / "data"
    library = root / "library"
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})
    return data, library


def test_split_metadata_and_files_cross_machine_roundtrip(tmp_path, monkeypatch):
    data_a, lib_a = _setup_instance(tmp_path, monkeypatch, "machine_a")
    pdf_bytes = _make_pdf_bytes(width=612, height=792, pages=2)
    secret_key = "sk-secret-do-not-export-ever"

    with TestClient(main.app) as client_a:
        # 1. Configure settings & secret credentials on Machine A
        cur_settings = client_a.get("/api/settings").json()
        put_cred = client_a.put(
            "/api/settings/credentials",
            json={"vlm_api_key": secret_key},
        )
        assert put_cred.status_code == 200, put_cred.text
        updated_values = {
            **cur_settings["values"],
            "library_path": str(lib_a.resolve()),
            "parser_mode": "local_vlm",
            "ai_models": [
                {
                    "id": "prof-a",
                    "name": "Gemini Portable",
                    "provider": "google",
                    "base_url": "",
                    "model_name": "gemini-2.5-flash",
                    "timeout": 120,
                    "max_output_tokens": 8192,
                    "use_proxy": False,
                    "supports_vision": True,
                }
            ],
            "ai_roles": {
                "vlm_profile_id": "prof-a",
                "agent_profile_id": "prof-a",
                "synthesis_profile_id": None,
                "vlm_model": None,
                "agent_model": "gemini-2.5-pro",
                "synthesis_model": None,
            },
        }
        put_settings = client_a.put(
            "/api/settings",
            json={"version": cur_settings["version"], "values": updated_values},
        )
        assert put_settings.status_code == 200, put_settings.text

        # 2. Upload PDF + import web markdown + attach hierarchy + collections
        r_pdf = client_a.post(
            "/api/papers/upload?filename=study.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf_bytes,
        )
        assert r_pdf.status_code == 202, r_pdf.text
        pdf_paper = r_pdf.json()
        pdf_id = pdf_paper["id"]
        pdf_sha = pdf_paper["sha256"]

        r_web = client_a.post(
            "/api/web/import-content",
            json={
                "format": "markdown",
                "title": "Portable Web Notes",
                "content": "# Heading\n\nBody with $E = mc^2$.",
            },
        )
        assert r_web.status_code == 201, r_web.text
        web_paper = r_web.json()
        web_id = web_paper["id"]

        # Create dummy archived image inside web_a/assets
        web_assets_dir = data_a / web_id / "assets"
        web_assets_dir.mkdir(parents=True, exist_ok=True)
        asset_bytes = b"\x89PNG\r\n\x1a\nfake-png-content"
        (web_assets_dir / "diagram.png").write_bytes(asset_bytes)

        # Create canonical parse artifact on disk for pdf_id
        artifact_raw = (
            json.dumps(
                {
                    "page_idx": 0,
                    "text": "Sample parsed block",
                    "type": "text",
                    "bbox": [10, 10, 100, 30],
                }
            )
            + "\n"
        ).encode("utf-8")
        artifact_sha = hashlib.sha256(artifact_raw).hexdigest()
        snapshot_sha = hashlib.sha256(b"snapshot-structure").hexdigest()
        (data_a / pdf_id / f"metrail-{artifact_sha}.jsonl").write_bytes(artifact_raw)
        (data_a / pdf_id / f"structure-{snapshot_sha}.json").write_text(
            json.dumps(
                {
                    "schema": "metrail-source@1",
                    "snapshot_id": snapshot_sha,
                    "pages": [],
                }
            ),
            encoding="utf-8",
        )

        # Organize into nested collection and attach web_paper under pdf_paper
        c_parent = client_a.post(
            "/api/collections",
            json={"base_version": 0, "name": "Research", "parent_id": None},
        )
        assert c_parent.status_code == 201
        org = c_parent.json()
        parent_cid = org["collections"][0]["id"]
        c_child = client_a.post(
            "/api/collections",
            json={"base_version": org["version"], "name": "Agents", "parent_id": parent_cid},
        )
        assert c_child.status_code == 201
        org2 = c_child.json()
        child_cid = next(c["id"] for c in org2["collections"] if c["name"] == "Agents")

        put_mem = client_a.put(
            f"/api/papers/{pdf_id}/collections",
            json={"base_version": org2["version"], "collection_ids": [child_cid]},
        )
        assert put_mem.status_code == 200
        assert (
            client_a.post(
                f"/api/papers/{web_id}/attach", json={"target_parent_id": pdf_id}
            ).status_code
            == 200
        )

        # Save PDF highlight, reading guide, ink stroke, formula override, and PI Agent session
        ann_snap = client_a.get(f"/api/papers/{pdf_id}/pdf-annotations").json()
        ann_doc = ann_snap["document"]
        ann_doc["annotations"].append(
            {
                "id": "hl-1",
                "type": "highlight",
                "color": "#ffd400",
                "text": "Key finding quote",
                "comment": "Important result",
                "sortIndex": "00000|00000|0",
                "position": {"pageIndex": 0, "rects": [[10, 10, 120, 40]]},
            }
        )
        ann_doc["entities"].append(
            {
                "annotation_id": "hl-1",
                "annotator_id": "local",
                "decision": "active",
                "status": "draft",
                "reviewer": "",
            }
        )
        r_ann = client_a.put(
            f"/api/papers/{pdf_id}/pdf-annotations",
            json={"revision": ann_snap["revision"], "document": ann_doc},
        )
        assert r_ann.status_code == 200, r_ann.text
        problem = client_a.post(
            f"/api/papers/{pdf_id}/problems",
            json={"highlight_id": "hl-1", "kind": "method", "note": "缺对照组"},
        )
        assert problem.status_code == 201, problem.text
        client_a.put(f"/api/papers/{pdf_id}/verdict", json={"verdict": "flawed", "reason": "r"})
        # A grade the user defined travels with the verdict that carries it.
        own_grades = client_a.put(
            "/api/verdict-grades",
            json={"grades": [{"seal": "精", "label": "精读", "reference_only": True}]},
        )
        assert own_grades.status_code == 200, own_grades.text
        client_a.put(f"/api/papers/{web_id}/verdict", json={"verdict": own_grades.json()[0]["key"]})

        guide_res = client_a.get(f"/api/papers/{pdf_id}/reading-guide").json()
        guide_payload = {
            "version": 1,
            "example": False,
            "sourceSha256": pdf_sha,
            "framework": {
                "problem": "How to split metadata from binaries.",
                "gap": "Monolithic folders are hard to sync.",
                "approach": "Content-addressed SHA-256 links.",
                "contribution": "Lossless split migration.",
            },
            "recall": "Split bundle keeps notes tiny.",
            "claims": [],
        }
        r_guide = client_a.put(
            f"/api/papers/{pdf_id}/reading-guide",
            json={"base_version": guide_res["version"], "guide": guide_payload},
        )
        assert r_guide.status_code == 200, r_guide.text

        r_ink = client_a.put(
            f"/api/papers/{pdf_id}/ink-strokes",
            json={
                "strokes": [
                    {
                        "id": "s1",
                        "page": 1,
                        "tool": "pen",
                        "color": "#176d59",
                        "width": 2.0,
                        "opacity": 1.0,
                        "points": [[0.1, 0.2], [0.3, 0.4]],
                    }
                ]
            },
        )
        assert r_ink.status_code == 200, r_ink.text
        r_formula = client_a.put(
            f"/api/papers/{web_id}/formula-overrides?target=eq-1",
            json={"tex": r"\alpha + \beta", "source": "manual"},
        )
        assert r_formula.status_code == 200, r_formula.text
        for macro in (
            {"name": r"\TV", "definition": r"\operatorname{TV}"},
            {"name": r"\sg", "definition": r"\operatorname{sg}", "paper_id": web_id},
        ):
            assert client_a.put("/api/latex-macros", json=macro).status_code == 200

        with closing(sqlite3.connect(data_a / "xuntu.sqlite3")) as db, db:
            db.execute(
                "INSERT INTO agent_sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("sess-1", "Migrated session", 100.0, 200.0),
            )
            db.execute(
                "INSERT INTO agent_messages(id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                ("msg-1", "sess-1", "user", "Summarize migrated papers", 101.0),
            )
            db.execute(
                "INSERT INTO agent_messages(id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                ("msg-2", "sess-1", "assistant", "A checklist [p.1].", 102.0),
            )
        kept = client_a.post(f"/api/papers/{pdf_id}/conversations", json={"message_id": "msg-2"})
        assert kept.status_code == 201, kept.text
        kept = client_a.post(
            f"/api/papers/{pdf_id}/conversations/{kept.json()[0]['id']}/links",
            json={"highlight_id": "hl-1"},
        )
        assert kept.status_code == 200, kept.text
        assert kept.json()[0]["links"][0]["anchored"] is True

        # Check status & export split bundles
        status_a = client_a.get("/api/migration/status").json()
        assert status_a["paper_count"] == 2
        assert status_a["pdf_count"] == 1
        assert status_a["web_count"] == 1
        assert status_a["missing_pdf_count"] == 0
        assert status_a["highlights_count"] == 1
        assert status_a["guides_count"] == 1
        assert status_a["agent_sessions_count"] == 1

        exp_meta = client_a.get(
            "/api/migration/export?scope=metadata&include_parse_artifacts=true&include_agent=true&include_settings=true"
        )
        assert exp_meta.status_code == 200
        metadata_zip = exp_meta.content

        exp_files = client_a.get("/api/migration/export?scope=files")
        assert exp_files.status_code == 200
        files_zip = exp_files.content

    # Inspect metadata zip strictly excludes source.pdf and API credentials
    with zipfile.ZipFile(io.BytesIO(metadata_zip), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "db/tables.json" in names
        assert "db/portable_settings.json" in names
        assert f"papers/{pdf_id}/data/pdf_annotations.json" in names
        assert f"papers/{pdf_id}/metrail-{artifact_sha}.jsonl" in names
        assert f"papers/{web_id}/web_snapshot.json" in names
        assert not any(n.endswith("source.pdf") for n in names)
        assert not any(n.startswith("files/") for n in names)
        assert not any(".credentials" in n for n in names)
        for n in names:
            assert secret_key.encode("utf-8") not in zf.read(n)
        portable = json.loads(zf.read("db/portable_settings.json"))
        assert "library_path" not in portable
        assert "zotero_database" not in portable
        assert portable["ai_roles"]["agent_model"] == "gemini-2.5-pro"

    with zipfile.ZipFile(io.BytesIO(files_zip), "r") as zf:
        names = set(zf.namelist())
        assert names == {
            "manifest.json",
            f"files/{pdf_id}/source.pdf",
            f"files/{web_id}/assets/diagram.png",
        }
        assert zf.read(f"files/{pdf_id}/source.pdf") == pdf_bytes
        assert zf.read(f"files/{web_id}/assets/diagram.png") == asset_bytes

    # 3. Import ONLY metadata onto Machine B (clean machine)
    data_b, lib_b = _setup_instance(tmp_path, monkeypatch, "machine_b")
    with TestClient(main.app) as client_b:
        imp1 = client_b.post(
            "/api/migration/import?include_agent=true&include_settings=true",
            headers={"Content-Type": "application/zip"},
            content=metadata_zip,
        )
        assert imp1.status_code == 200, imp1.text
        res1 = imp1.json()
        assert res1["papers_added"] == 2
        assert res1["collections_added"] == 2
        assert res1["highlights_merged"] == 1
        assert res1["guides_merged"] == 1
        assert res1["agent_sessions_added"] == 1
        assert res1["pdfs_restored"] == 0
        assert res1["missing_pdf_count"] == 1
        assert res1["settings_applied"] is True

        # Machine B's local library_path must NOT be overwritten, and credentials must not leak
        settings_b = client_b.get("/api/settings").json()
        assert settings_b["values"]["library_path"] == str(lib_b.resolve())
        assert settings_b["values"]["ai_models"][0]["id"] == "prof-a"
        assert settings_b["credentials"]["vlm_api_key"] is False

        # PDF paper is listed cleanly as unreadable/detached; web paper is immediately readable
        listed = {p["id"]: p for p in client_b.get("/api/papers").json()}
        assert listed[pdf_id]["readable"] is False
        assert listed[pdf_id]["pdf_detached"] is True
        assert listed[web_id]["readable"] is True
        assert listed[web_id]["parent_paper_id"] == pdf_id

        # Collections & agent session preserved
        org_b = client_b.get("/api/organization").json()
        assert {c["name"] for c in org_b["collections"]} == {"Research", "Agents"}
        assert any(m["paper_id"] == pdf_id for m in org_b["memberships"])
        sessions_b = client_b.get("/api/agent/sessions").json()
        assert [s["id"] for s in sessions_b] == ["sess-1"]
        assert (data_b / pdf_id / f"metrail-{artifact_sha}.jsonl").is_file()

        # 4. Now import the separate PDF/media package onto Machine B
        imp2 = client_b.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=files_zip,
        )
        assert imp2.status_code == 200, imp2.text
        res2 = imp2.json()
        assert res2["pdfs_restored"] == 1
        assert res2["web_assets_restored"] == 1
        assert res2["missing_pdf_count"] == 0

        # PDF & all annotations/guides now resolve cleanly
        refetched = client_b.get(f"/api/papers/{pdf_id}").json()
        assert refetched["readable"] is True
        assert "pdf_detached" not in refetched
        r_raw_pdf = client_b.get(f"/api/papers/{pdf_id}/pdf")
        assert r_raw_pdf.status_code == 200
        assert r_raw_pdf.content == pdf_bytes
        r_guide_b = client_b.get(f"/api/papers/{pdf_id}/reading-guide")
        assert r_guide_b.status_code == 200
        assert r_guide_b.json()["guide"]["framework"]["contribution"] == "Lossless split migration."
        r_ann_b = client_b.get(f"/api/papers/{pdf_id}/pdf-annotations")
        assert r_ann_b.status_code == 200
        assert r_ann_b.json()["document"]["annotations"][0]["comment"] == "Important result"
        r_ink_b = client_b.get(f"/api/papers/{pdf_id}/ink-strokes")
        assert r_ink_b.status_code == 200
        assert len(r_ink_b.json()["strokes"]) == 1
        assert r_ink_b.json()["strokes"][0]["id"] == "s1"
        r_formula_b = client_b.get(f"/api/papers/{web_id}/formula-overrides")
        assert r_formula_b.status_code == 200
        assert r_formula_b.json()["items"]["eq-1"]["tex"] == r"\alpha + \beta"
        critique_b = client_b.get(f"/api/papers/{pdf_id}/critique").json()
        assert critique_b["verdict"]["verdict"] == "flawed"
        own_b = client_b.get(f"/api/papers/{web_id}/critique").json()["verdict"]["grade"]
        assert (own_b["seal"], own_b["negative"], own_b["reference_only"]) == ("精", False, True)
        seals_b = [g["seal"] for g in client_b.get("/api/verdict-grades").json()]
        assert seals_b == ["佳", "器", "废", "精"]
        assert [(p["highlight_id"], p["note"], p["anchored"]) for p in critique_b["problems"]] == [
            ("hl-1", "缺对照组", True)
        ]
        assert client_b.get(f"/api/papers/{pdf_id}/conversations").json() == kept.json()
        macros_b = client_b.get("/api/latex-macros/effective", params={"paper_id": web_id})
        assert macros_b.json()["macros"] == {
            r"\TV": r"\operatorname{TV}",
            r"\sg": r"\operatorname{sg}",
        }
        assert (data_b / web_id / "assets" / "diagram.png").read_bytes() == asset_bytes

        # 5. Re-importing the same files/metadata bundles is completely idempotent
        imp_dup = client_b.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=metadata_zip,
        )
        assert imp_dup.status_code == 200
        assert imp_dup.json()["papers_added"] == 0
        assert imp_dup.json()["collections_added"] == 0


def test_reverse_order_files_then_metadata_and_full_bundle(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, "src_machine")
    pdf_bytes = _make_pdf_bytes(width=595, height=842)
    with TestClient(main.app) as client_src:
        pid = client_src.post(
            "/api/papers/upload?filename=reverse.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf_bytes,
        ).json()["id"]
        meta_zip = client_src.get("/api/migration/export?scope=metadata").content
        files_zip = client_src.get("/api/migration/export?scope=files").content
        full_zip = client_src.get("/api/migration/export?scope=full").content

    # Reverse order: files FIRST, then metadata
    _setup_instance(tmp_path, monkeypatch, "dst_reverse")
    with TestClient(main.app) as client_rev:
        r1 = client_rev.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=files_zip,
        )
        assert r1.status_code == 200
        assert r1.json()["pdfs_restored"] == 1

        r2 = client_rev.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=meta_zip,
        )
        assert r2.status_code == 200
        assert r2.json()["papers_added"] == 1
        assert r2.json()["missing_pdf_count"] == 0
        paper = client_rev.get(f"/api/papers/{pid}").json()
        assert paper["readable"] is True
        assert "pdf_detached" not in paper

    # Full bundle in one step
    _setup_instance(tmp_path, monkeypatch, "dst_full")
    with TestClient(main.app) as client_full:
        rf = client_full.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=full_zip,
        )
        assert rf.status_code == 200
        body = rf.json()
        assert body["papers_added"] == 1
        assert body["pdfs_restored"] == 1
        assert body["missing_pdf_count"] == 0
        assert client_full.get(f"/api/papers/{pid}/pdf").content == pdf_bytes


def test_relink_library_attach_pdf_and_upload_integrity_boundary(tmp_path, monkeypatch):
    pdf1 = _make_pdf_bytes(width=600, height=800)
    pdf2 = _make_pdf_bytes(width=640, height=820)
    pdf3 = _make_pdf_bytes(width=680, height=860)
    unrelated_pdf = _make_pdf_bytes(width=700, height=900)

    _setup_instance(tmp_path, monkeypatch, "origin")
    with TestClient(main.app) as client_orig:
        p1 = client_orig.post(
            "/api/papers/upload?filename=p1.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf1,
        ).json()
        p2 = client_orig.post(
            "/api/papers/upload?filename=p2.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf2,
        ).json()
        p3 = client_orig.post(
            "/api/papers/upload?filename=p3.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf3,
        ).json()
        meta_zip = client_orig.get("/api/migration/export?scope=metadata").content

    data_dst, lib_dst = _setup_instance(tmp_path, monkeypatch, "target")
    nested = lib_dst / "ZoteroFiles" / "Sub"
    nested.mkdir(parents=True)
    # Place p1 in configured server library dir alongside an unrelated PDF
    (nested / "renamed-paper-1.pdf").write_bytes(pdf1)
    (nested / "unrelated.pdf").write_bytes(unrelated_pdf)

    with TestClient(main.app) as client_dst:
        imp = client_dst.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=meta_zip,
        )
        assert imp.status_code == 200
        assert imp.json()["missing_pdf_count"] == 3

        # 1. Auto-relink from server library recovers p1 and ignores unrelated.pdf
        relink = client_dst.post("/api/migration/relink-library")
        assert relink.status_code == 200, relink.text
        relink_body = relink.json()
        assert relink_body["matched_count"] == 1
        assert relink_body["restored_ids"] == [p1["id"]]
        assert relink_body["still_missing_count"] == 2
        assert (nested / "renamed-paper-1.pdf").is_file()  # Original library file untouched
        assert client_dst.get(f"/api/papers/{p1['id']}").json()["readable"] is True

        # 2. attach-pdf rejects wrong PDF when paper_id is specified
        wrong = client_dst.post(
            f"/api/migration/attach-pdf?filename=wrong.pdf&paper_id={p2['id']}",
            headers={"Content-Type": "application/pdf"},
            content=unrelated_pdf,
        )
        assert wrong.status_code == 422

        # Unmatched PDF without paper_id returns status="unmatched"
        unmatched = client_dst.post(
            "/api/migration/attach-pdf?filename=unrelated.pdf",
            headers={"Content-Type": "application/pdf"},
            content=unrelated_pdf,
        )
        assert unmatched.status_code == 200
        assert unmatched.json()["status"] == "unmatched"

        # Matching PDF via attach-pdf restores p2
        restored = client_dst.post(
            f"/api/migration/attach-pdf?filename=p2.pdf&paper_id={p2['id']}",
            headers={"Content-Type": "application/pdf"},
            content=pdf2,
        )
        assert restored.status_code == 200
        assert restored.json()["status"] == "restored"
        assert restored.json()["paper"]["readable"] is True

        # 3. Normal /api/papers/upload restores a pdf_detached paper (p3) cleanly,
        #    while deleting source.pdf on a non-detached paper (p1) still enforces 409 integrity!
        reupload_p3 = client_dst.post(
            "/api/papers/upload?filename=p3.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf3,
        )
        assert reupload_p3.status_code == 202, reupload_p3.text
        assert reupload_p3.json()["id"] == p3["id"]
        assert reupload_p3.json()["readable"] is True
        assert "pdf_detached" not in reupload_p3.json()

        (data_dst / p1["id"] / "source.pdf").unlink()
        strict_fail = client_dst.post(
            "/api/papers/upload?filename=p1.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf1,
        )
        assert strict_fail.status_code == 409


def test_migration_import_rejects_malicious_or_corrupt_archives(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, "sec")
    pdf_bytes = _make_pdf_bytes()
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
    pid = pdf_sha[:24]

    def _build_custom_zip(writer_fn) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            writer_fn(zf)
        return buf.getvalue()

    valid_manifest = json.dumps({"schema": "xuntu-backup@1", "scope": "files", "files": []})

    with TestClient(main.app) as client:
        # 1. Invalid ZIP bytes
        assert (
            client.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=b"not a zip at all",
            ).status_code
            == 422
        )

        # 2. Zip-slip traversal
        slip_zip = _build_custom_zip(
            lambda zf: (
                zf.writestr("manifest.json", valid_manifest),
                zf.writestr("../evil.txt", "boom"),
            )
        )
        assert (
            client.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=slip_zip,
            ).status_code
            == 422
        )

        # 3. Disallowed entry path (.credentials.json)
        secret_zip = _build_custom_zip(
            lambda zf: (
                zf.writestr("manifest.json", valid_manifest),
                zf.writestr(".credentials.json", "{}"),
            )
        )
        assert (
            client.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=secret_zip,
            ).status_code
            == 422
        )

        # 4. Symlink entry
        def _write_symlink(zf: zipfile.ZipFile):
            zf.writestr("manifest.json", valid_manifest)
            info = zipfile.ZipInfo(f"files/{pid}/source.pdf")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")

        symlink_zip = _build_custom_zip(_write_symlink)
        assert (
            client.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=symlink_zip,
            ).status_code
            == 422
        )

        # 5. Tampered PDF digest inside files/<pid>/source.pdf
        tampered_pdf = _make_pdf_bytes(width=555, height=555)
        bad_hash_zip = _build_custom_zip(
            lambda zf: (
                zf.writestr("manifest.json", valid_manifest),
                zf.writestr(f"files/{pid}/source.pdf", tampered_pdf),
            )
        )
        assert (
            client.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=bad_hash_zip,
            ).status_code
            == 422
        )


def test_incremental_annotation_merge_dangling_evidence_cleanup_and_relink_guard(
    tmp_path, monkeypatch
):
    import time

    pdf_bytes = _make_pdf_bytes(width=600, height=800, pages=2)
    other_pdf_bytes = _make_pdf_bytes(width=620, height=810, pages=1)

    # 1. Machine A uploads a PDF, creates hl-shared (v1) and reading guide v1 (claim-old)
    _setup_instance(tmp_path, monkeypatch, "inc_a")
    with TestClient(main.app) as client_a:
        pdf_rec = client_a.post(
            "/api/papers/upload?filename=shared.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf_bytes,
        ).json()
        pid = pdf_rec["id"]
        sha = pdf_rec["sha256"]

        ann_a1 = client_a.get(f"/api/papers/{pid}/pdf-annotations").json()
        doc_a1 = ann_a1["document"]
        doc_a1["annotations"].append(
            {
                "id": "hl-shared",
                "type": "highlight",
                "color": "#ffd400",
                "text": "Shared quote",
                "comment": "v1",
                "sortIndex": "00000|00000|0",
                "position": {"pageIndex": 0, "rects": [[10, 10, 80, 30]]},
            }
        )
        doc_a1["entities"].append(
            {
                "annotation_id": "hl-shared",
                "annotator_id": "local",
                "decision": "active",
                "status": "draft",
                "reviewer": "",
            }
        )
        assert (
            client_a.put(
                f"/api/papers/{pid}/pdf-annotations",
                json={"revision": ann_a1["revision"], "document": doc_a1},
            ).status_code
            == 200
        )

        g1 = client_a.get(f"/api/papers/{pid}/reading-guide").json()
        src_old = {
            "page": 1,
            "quote": "Evidence for old claim",
            "kind": "text",
            "position": {"pageIndex": 0, "rects": [[10, 10, 90, 30]]},
        }
        assert (
            client_a.put(
                f"/api/papers/{pid}/reading-guide",
                json={
                    "base_version": g1["version"],
                    "guide": {
                        "version": 1,
                        "example": False,
                        "sourceSha256": sha,
                        "framework": {
                            "problem": "P1",
                            "gap": "G1",
                            "approach": "A1",
                            "contribution": "C1",
                        },
                        "recall": "R1",
                        "claims": [
                            {
                                "id": "claim-old",
                                "title": "Old Claim",
                                "statement": "Old statement",
                                "detail": "Old detail",
                                "question": "",
                                "formula": "",
                                "reflection": "",
                                "source": src_old,
                                "relations": [],
                            }
                        ],
                    },
                },
            ).status_code
            == 200
        )
        full_v1 = client_a.get("/api/migration/export?scope=full").content

    # 2. Machine B imports full_v1, adds local hl-b AND an atomic_unit evidence link
    data_b, _ = _setup_instance(tmp_path, monkeypatch, "inc_b")
    with TestClient(main.app) as client_b:
        assert (
            client_b.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=full_v1,
            ).status_code
            == 200
        )
        ann_b = client_b.get(f"/api/papers/{pid}/pdf-annotations").json()
        doc_b = ann_b["document"]
        doc_b["annotations"].append(
            {
                "id": "hl-b",
                "type": "highlight",
                "color": "#5fb236",
                "text": "Local note on B",
                "comment": "keep me",
                "sortIndex": "00000|00001|0",
                "position": {"pageIndex": 0, "rects": [[20, 40, 100, 60]]},
            }
        )
        doc_b["entities"].append(
            {
                "annotation_id": "hl-b",
                "annotator_id": "local",
                "decision": "active",
                "status": "draft",
                "reviewer": "",
            }
        )
        assert (
            client_b.put(
                f"/api/papers/{pid}/pdf-annotations",
                json={"revision": ann_b["revision"], "document": doc_b},
            ).status_code
            == 200
        )
        with closing(sqlite3.connect(data_b / "xuntu.sqlite3")) as db, db:
            db.execute(
                """
                INSERT INTO evidence_links (
                    id, material_id, owner_type, owner_id, field_key,
                    state, highlight_id, anchor_id, locator_json
                ) VALUES (?, ?, 'atomic_unit', ?, 'body', 'draft', NULL, NULL, ?)
                """,
                (
                    "ev-atom-keep",
                    pid,
                    "atom-1",
                    json.dumps(
                        {
                            "page": 1,
                            "quote": "Atom source quote",
                            "kind": "text",
                            "position": {"pageIndex": 0, "rects": [[15, 15, 70, 35]]},
                        }
                    ),
                ),
            )

    # Sleep briefly so Machine A timestamps are strictly newer than Machine B's highlights/guide
    time.sleep(0.02)

    # 3. Back on Machine A: edit hl-shared, add hl-a, and replace guide claim-old -> claim-new
    #    (notice papers.updated_at is NOT bumped by pdf-annotations or reading-guide).
    _setup_instance(tmp_path, monkeypatch, "inc_a")
    with TestClient(main.app) as client_a2:
        ann_a2 = client_a2.get(f"/api/papers/{pid}/pdf-annotations").json()
        doc_a2 = ann_a2["document"]
        doc_a2["annotations"][0]["comment"] = "v2 on A"
        doc_a2["annotations"].append(
            {
                "id": "hl-a",
                "type": "highlight",
                "color": "#2ea8e5",
                "text": "New quote from A",
                "comment": "added on A",
                "sortIndex": "00000|00002|0",
                "position": {"pageIndex": 1, "rects": [[10, 10, 90, 30]]},
            }
        )
        doc_a2["entities"].append(
            {
                "annotation_id": "hl-a",
                "annotator_id": "local",
                "decision": "active",
                "status": "draft",
                "reviewer": "",
            }
        )
        assert (
            client_a2.put(
                f"/api/papers/{pid}/pdf-annotations",
                json={"revision": ann_a2["revision"], "document": doc_a2},
            ).status_code
            == 200
        )

        g2 = client_a2.get(f"/api/papers/{pid}/reading-guide").json()
        assert (
            client_a2.put(
                f"/api/papers/{pid}/reading-guide",
                json={
                    "base_version": g2["version"],
                    "guide": {
                        "version": 1,
                        "example": False,
                        "sourceSha256": sha,
                        "framework": {
                            "problem": "P2",
                            "gap": "G2",
                            "approach": "A2",
                            "contribution": "C2",
                        },
                        "recall": "R2",
                        "claims": [
                            {
                                "id": "claim-new",
                                "title": "New Claim",
                                "statement": "New statement",
                                "detail": "New detail",
                                "question": "",
                                "formula": "",
                                "reflection": "",
                                "source": {
                                    "page": 2,
                                    "quote": "Evidence for new claim",
                                    "kind": "text",
                                    "position": {"pageIndex": 1, "rects": [[10, 10, 90, 30]]},
                                },
                                "relations": [],
                            }
                        ],
                    },
                },
            ).status_code
            == 200
        )
        meta_delta = client_a2.get("/api/migration/export?scope=metadata").content

    # 4. Import metadata delta onto Machine B -> annotations merged & stale claim evidence cleaned
    data_b, _ = _setup_instance(tmp_path, monkeypatch, "inc_b")
    with TestClient(main.app) as client_b2:
        imp_delta = client_b2.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=meta_delta,
        )
        assert imp_delta.status_code == 200, imp_delta.text
        merged_anns = {
            a["id"]: a
            for a in client_b2.get(f"/api/papers/{pid}/pdf-annotations").json()["document"][
                "annotations"
            ]
        }
        assert set(merged_anns) == {"hl-shared", "hl-a", "hl-b"}
        assert merged_anns["hl-shared"]["comment"] == "v2 on A"
        assert merged_anns["hl-a"]["comment"] == "added on A"
        assert merged_anns["hl-b"]["comment"] == "keep me"

        with closing(sqlite3.connect(data_b / "xuntu.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            owners = {
                (r["owner_type"], r["owner_id"])
                for r in db.execute(
                    "SELECT owner_type, owner_id FROM evidence_links WHERE material_id = ?",
                    (pid,),
                ).fetchall()
            }
        assert ("claim", "claim-old") not in owners
        assert ("claim", "claim-new") in owners
        assert any(otype == "atomic_unit" for otype, _ in owners)

    # 5. relink_missing_pdfs_from_library skips data_root even if library_path is its parent dir
    parent_root = tmp_path / "inc_relink"
    relink_data = parent_root / "data"
    sibling_lib = parent_root / "pdfs"
    sibling_lib.mkdir(parents=True)
    monkeypatch.setattr(main, "DATA", relink_data)
    monkeypatch.setattr(main, "LIBRARY", sibling_lib)
    with TestClient(main.app) as client_r:
        other_rec = client_r.post(
            "/api/papers/upload?filename=other.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=other_pdf_bytes,
        ).json()
        assert (relink_data / other_rec["id"] / "source.pdf").is_file()
        # Import metadata-only for pdf_bytes, leaving it missing on disk
        meta_only_a = meta_delta
        assert (
            client_r.post(
                "/api/migration/import",
                headers={"Content-Type": "application/zip"},
                content=meta_only_a,
            ).status_code
            == 200
        )
        # Put matching file in sibling_lib and point library_path to parent_root (which contains data_root!)
        (sibling_lib / "recovered.pdf").write_bytes(pdf_bytes)
        cur_s = client_r.get("/api/settings").json()
        assert (
            client_r.put(
                "/api/settings",
                json={
                    "version": cur_s["version"],
                    "values": {**cur_s["values"], "library_path": str(parent_root.resolve())},
                },
            ).status_code
            == 200
        )
        relink_res = client_r.post("/api/migration/relink-library")
        assert relink_res.status_code == 200, relink_res.text
        rbody = relink_res.json()
        assert rbody["matched_count"] == 1
        assert rbody["restored_ids"] == [pid]
        # scanned_files only saw recovered.pdf in sibling_lib, NOT other.pdf inside data_root!
        assert rbody["scanned_files"] == 1
