"""Tests for M1.1 unified SQLite workbench schema, legacy migration, and reading guide API."""

import hashlib
import io
import json
import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main


def _pdf_bytes(pages: int = 3) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _sample_guide(sha256: str) -> dict:
    return {
        "version": 1,
        "sourceSha256": sha256,
        "example": False,
        "framework": {
            "problem": "Precipitation nowcasting loses physical consistency over long horizons.",
            "gap": "Pure radar sequence models ignore advection-diffusion physics.",
            "approach": "Jointly estimate a velocity field from radar + satellite modalities.",
            "contribution": "Physics-informed multi-modal transport formulation.",
        },
        "frameworkChecks": {
            "premises": {"text": "Mass conservation holds locally.", "attribution": "paper"},
            "boundaries": {"text": "Extreme convective initiation.", "attribution": "inference"},
            "alternatives": {"text": "Pure diffusion baseline.", "attribution": "question"},
            "tests": {"text": "Ablate advection branch.", "attribution": "question"},
        },
        "frameworkComparisons": [
            {
                "id": "comp-1",
                "claimId": "claim-1",
                "dimension": "6h CSI score",
                "baseline": "NowcastNet",
                "proposal": "PiMMNet",
                "conditions": "SEVIR + HKO-7",
                "judgement": "Consistent gain at 3-6h lead time.",
                "attribution": "paper",
            }
        ],
        "argumentNotes": [
            {
                "id": "arg-note-1",
                "claimId": "claim-1",
                "kind": "boundaries",
                "text": "Requires aligned satellite frames.",
                "attribution": "inference",
            }
        ],
        "recall": "Combines advection velocity estimation with stochastic source diffusion.",
        "claims": [
            {
                "id": "claim-1",
                "title": "Unified cross-modal velocity field",
                "statement": "Radar and satellite share a physical motion field.",
                "source": {
                    "page": 1,
                    "quote": "physics-constrained velocity field",
                    "position": {"pageIndex": 0, "rects": [[40, 100, 220, 118]]},
                    "kind": "text",
                    "origin": "annotation",
                    "annotationId": "hl-1",
                },
                "detail": "Derived from continuity equation.",
                "question": "How sensitive to missing IR channel?",
                "formula": "du/dt + v . grad(u) = S",
                "reflection": "Bridges physical prior and generative residual.",
                "relations": [
                    {
                        "id": "rel-1",
                        "kind": "supports",
                        "title": "Table 1 benchmark",
                        "explanation": "Outperforms single-modality radar models.",
                        "origin": "reader",
                        "source": {
                            "page": 2,
                            "quote": "CSI improves by 8.4%",
                            "position": {"pageIndex": 1, "rects": [[50, 200, 180, 215]]},
                            "kind": "table",
                            "origin": "selection",
                        },
                    }
                ],
                "connections": [
                    {
                        "id": "edge-1",
                        "from": "source:rel-1",
                        "to": "claim",
                        "kind": "supports",
                        "explanation": "Empirical support on two datasets.",
                    }
                ],
                "graphPositions": {
                    "claim": {"x": 320, "y": 180},
                    "source:rel-1": {"x": 120, "y": 240},
                },
            }
        ],
        "sources": {
            "framework:problem": [
                {
                    "page": 1,
                    "quote": "extending forecast horizons",
                    "position": {"pageIndex": 0, "rects": [[30, 80, 200, 95]]},
                    "kind": "text",
                    "origin": "annotation",
                    "annotationId": "hl-1",
                }
            ]
        },
    }


def test_unified_tables_reading_guide_cas_and_portable_export(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    raw_pdf = _pdf_bytes(3)
    sha256 = hashlib.sha256(raw_pdf).hexdigest()

    with TestClient(main.app) as client:
        uploaded = client.post(
            "/api/papers/upload?filename=pimmnet.pdf",
            content=raw_pdf,
            headers={"content-type": "application/pdf"},
        )
        assert uploaded.status_code == 202, uploaded.text
        paper_id = uploaded.json()["id"]

        # Verify initial GET returns empty state without creating paper/data side effects
        initial = client.get(f"/api/papers/{paper_id}/reading-guide")
        assert initial.status_code == 200
        assert initial.json() == {
            "exists": False,
            "version": 0,
            "updated_at": None,
            "guide": None,
        }

        guide = _sample_guide(sha256)

        # Save v1 and verify normalized relational decomposition in xuntu.sqlite3
        saved = client.put(
            f"/api/papers/{paper_id}/reading-guide",
            json={"base_version": 0, "guide": guide},
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["exists"] is True
        assert body["version"] == 1
        assert body["guide"] == guide

        # Stale base_version is rejected with 409 Conflict
        stale = client.put(
            f"/api/papers/{paper_id}/reading-guide",
            json={"base_version": 0, "guide": {**guide, "recall": "Conflict attempt"}},
        )
        assert stale.status_code == 409

        # Wrong sourceSha256 or out-of-bounds page is rejected
        wrong_sha = client.put(
            f"/api/papers/{paper_id}/reading-guide",
            json={"base_version": 1, "guide": {**guide, "sourceSha256": "0" * 64}},
        )
        assert wrong_sha.status_code == 409

        bad_page = json.loads(json.dumps(guide))
        bad_page["claims"][0]["source"]["page"] = 99
        assert (
            client.put(
                f"/api/papers/{paper_id}/reading-guide",
                json={"base_version": 1, "guide": bad_page},
            ).status_code
            == 422
        )

        # Verify normalized tables in xuntu.sqlite3
        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            mat = db.execute("SELECT * FROM materials WHERE id=?", (paper_id,)).fetchone()
            assert mat is not None and mat["media_kind"] == "pdf"
            snap = db.execute(
                "SELECT * FROM material_snapshots WHERE material_id=?", (paper_id,)
            ).fetchone()
            assert snap is not None and snap["source_sha256"] == sha256
            claims = db.execute("SELECT * FROM claims WHERE material_id=?", (paper_id,)).fetchall()
            assert len(claims) == 1 and claims[0]["title"] == "Unified cross-modal velocity field"
            arg_items = db.execute(
                "SELECT role, epistemic_status FROM argument_items WHERE material_id=?",
                (paper_id,),
            ).fetchall()
            assert {(row["role"], row["epistemic_status"]) for row in arg_items} == {
                ("evidence", "reported"),
                ("boundary", "inferred"),
            }
            comps = db.execute(
                "SELECT dimension, epistemic_status FROM comparisons WHERE material_id=?",
                (paper_id,),
            ).fetchall()
            assert len(comps) == 1 and comps[0]["epistemic_status"] == "reported"
            rels = db.execute(
                "SELECT relation_type FROM relations WHERE material_id=?", (paper_id,)
            ).fetchall()
            assert len(rels) == 1 and rels[0]["relation_type"] == "supports"
            layouts = db.execute(
                "SELECT node_positions_json FROM canvas_layouts WHERE material_id=?",
                (paper_id,),
            ).fetchall()
            assert len(layouts) == 1 and "source:rel-1" in layouts[0]["node_positions_json"]
            links = db.execute(
                "SELECT highlight_id, state FROM evidence_links WHERE material_id=?",
                (paper_id,),
            ).fetchall()
            assert any(row["highlight_id"] == "hl-1" and row["state"] == "draft" for row in links)

        # Verify portable reading-export includes reading_guide in JSON and Markdown
        exported_json = client.get(f"/api/papers/{paper_id}/reading-export").json()
        assert exported_json["reading_guide"]["version"] == 1
        assert exported_json["reading_guide"]["guide"]["recall"] == guide["recall"]
        exported_md = client.get(f"/api/papers/{paper_id}/reading-export?format=markdown").text
        assert "## 研读框架" in exported_md
        assert "Unified cross-modal velocity field" in exported_md


def test_batch_migration_and_legacy_annotations_knowledge_sync(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    pdf_one = _pdf_bytes(2)
    sha_one = hashlib.sha256(pdf_one).hexdigest()

    with TestClient(main.app) as client:
        paper_one = client.post(
            "/api/papers/upload?filename=one.pdf",
            content=pdf_one,
            headers={"content-type": "application/pdf"},
        ).json()
        pid = paper_one["id"]

        # Save a highlight and a pinned note, verifying live sync into highlights/anchors/atomic_units
        ann_initial = client.get(f"/api/papers/{pid}/pdf-annotations").json()
        ann_doc = ann_initial["document"]
        ann_doc["annotations"] = [
            {
                "id": "hl-1",
                "type": "highlight",
                "text": "Advection-diffusion equation",
                "comment": "Core PDE",
                "color": "#ffd400",
                "sortIndex": "00000|1",
                "position": {"pageIndex": 0, "rects": [[10, 20, 120, 35]]},
            }
        ]
        ann_doc["entities"] = [
            {
                "annotation_id": "hl-1",
                "annotator_id": "local",
                "target_id": "hl-1",
                "decision": "active",
            }
        ]
        ann_saved = client.put(
            f"/api/papers/{pid}/pdf-annotations",
            json={"revision": ann_initial["revision"], "document": ann_doc},
        )
        assert ann_saved.status_code == 200, ann_saved.text

        k_saved = client.put(
            f"/api/papers/{pid}/knowledge",
            json={
                "base_version": 0,
                "actor": {"id": "local", "kind": "human"},
                "notes": [
                    {
                        "id": "note-1",
                        "revision_id": "rev-1",
                        "document_id": pid,
                        "kind": "question",
                        "body": "Does mass conservation hold on cropped grids?",
                    }
                ],
                "links": [],
                "native_anchor_ids": {"note-1": ["hl-1"]},
                "pdf_revision": ann_saved.json()["revision"],
            },
        )
        assert k_saved.status_code == 200, k_saved.text

        # Test batch browser localStorage migration endpoint
        guide = _sample_guide(sha_one)
        example_guide = {**guide, "example": True}
        migration = client.post(
            "/api/reading-guides/migrate",
            json={
                "items": [
                    {"paper_id": pid, "guide": guide},
                    {"paper_id": "missing-paper", "guide": guide},
                    {"paper_id": pid, "guide": example_guide},
                ]
            },
        )
        assert migration.status_code == 200, migration.text
        assert migration.json() == {
            "migrated": [pid],
            "already_exists": [],
            "skipped": ["missing-paper", pid],
        }

        # Second migration call never overwrites already-saved SQLite guide
        second = client.post(
            "/api/reading-guides/migrate",
            json={"items": [{"paper_id": pid, "guide": {**guide, "recall": "Old browser copy"}}]},
        )
        assert second.status_code == 200
        assert second.json()["already_exists"] == [pid]
        assert (
            client.get(f"/api/papers/{pid}/reading-guide").json()["guide"]["recall"]
            == guide["recall"]
        )

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            hl_count = db.execute("SELECT COUNT(*) FROM highlights").fetchone()[0]
            anchor_count = db.execute("SELECT COUNT(*) FROM anchors").fetchone()[0]
            unit_row = db.execute(
                "SELECT unit_kind, epistemic_status FROM atomic_units WHERE id='note-1'"
            ).fetchone()
            assert hl_count == 1
            assert anchor_count == 1
            assert tuple(unit_row) == ("question", "question")


def test_three_state_lifecycle_pin_anchor_and_survive_highlight_deletion(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    raw_pdf = _pdf_bytes(3)
    sha256 = hashlib.sha256(raw_pdf).hexdigest()

    with TestClient(main.app) as client:
        paper = client.post(
            "/api/papers/upload?filename=three-state.pdf",
            content=raw_pdf,
            headers={"content-type": "application/pdf"},
        ).json()
        pid = paper["id"]

        # 1. Create mutable highlight hl-1
        ann_init = client.get(f"/api/papers/{pid}/pdf-annotations").json()
        doc = ann_init["document"]
        doc["annotations"] = [
            {
                "id": "hl-1",
                "type": "highlight",
                "text": "Original pinned sentence.",
                "comment": "Mutable draft mark",
                "color": "#ffd400",
                "sortIndex": "00000|1",
                "position": {"pageIndex": 0, "rects": [[20, 40, 240, 56]]},
            }
        ]
        doc["entities"] = [
            {
                "annotation_id": "hl-1",
                "annotator_id": "local",
                "target_id": "hl-1",
                "decision": "active",
            }
        ]
        ann_saved = client.put(
            f"/api/papers/{pid}/pdf-annotations",
            json={"revision": ann_init["revision"], "document": doc},
        )
        assert ann_saved.status_code == 200

        # Page-only source without coordinates cannot be pinned
        assert (
            client.post(
                f"/api/papers/{pid}/anchors/pin",
                json={"source": {"page": 1}},
            ).status_code
            == 422
        )

        # 2. Explicitly confirm/pin evidence from hl-1
        source_payload = {
            "page": 1,
            "quote": "Original pinned sentence.",
            "position": {"pageIndex": 0, "rects": [[20, 40, 240, 56]]},
            "kind": "text",
            "origin": "annotation",
            "annotationId": "hl-1",
        }
        pin_res = client.post(
            f"/api/papers/{pid}/anchors/pin",
            json={"source": source_payload},
        )
        assert pin_res.status_code == 200, pin_res.text
        pinned = pin_res.json()
        assert pinned["anchor_id"].startswith("anchor:")
        assert pinned["anchor_kind"] == "pdf_native"

        # Idempotent re-pin returns exact same anchor_id and pinned_at
        pin_again = client.post(
            f"/api/papers/{pid}/anchors/pin",
            json={"source": source_payload},
        ).json()
        assert pin_again == pinned

        # Save ReadingGuide containing both a confirmed source and a draft source
        guide = _sample_guide(sha256)
        guide["claims"][0]["source"] = {
            **source_payload,
            "evidenceState": "confirmed",
            "anchorId": pinned["anchor_id"],
            "pinnedAt": pinned["pinned_at"],
        }
        guide["sources"] = {
            "claim:claim-1:statement": [guide["claims"][0]["source"]],
            "framework:problem": [source_payload],
        }
        saved_guide = client.put(
            f"/api/papers/{pid}/reading-guide",
            json={"base_version": 0, "guide": guide},
        )
        assert saved_guide.status_code == 200, saved_guide.text

        # Forged anchorId tampering quote is rejected
        tampered = json.loads(json.dumps(guide))
        tampered["claims"][0]["source"]["quote"] = "Tampered text after confirmation"
        assert (
            client.put(
                f"/api/papers/{pid}/reading-guide",
                json={"base_version": 1, "guide": tampered},
            ).status_code
            == 422
        )

        # 3. Delete mutable highlight hl-1 completely from the PDF
        doc["annotations"] = []
        doc["entities"] = []
        deleted_ann = client.put(
            f"/api/papers/{pid}/pdf-annotations",
            json={"revision": ann_saved.json()["revision"], "document": doc},
        )
        assert deleted_ann.status_code == 200

        # Highlights table is now empty, while Confirmed Anchor and confirmed evidence_link survive intact!
        anchors_list = client.get(f"/api/papers/{pid}/anchors").json()["anchors"]
        assert len(anchors_list) == 1
        assert anchors_list[0]["id"] == pinned["anchor_id"]
        assert anchors_list[0]["quote"] == "Original pinned sentence."

        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            assert db.execute("SELECT COUNT(*) FROM highlights").fetchone()[0] == 0
            states = db.execute(
                "SELECT field_key, state, highlight_id, anchor_id FROM evidence_links WHERE material_id=?",
                (pid,),
            ).fetchall()
            assert ("statement", "confirmed", "hl-1", pinned["anchor_id"]) in states
            assert ("framework:problem", "draft", "hl-1", None) in states

        # Verify SQLite foreign keys are enabled on app connections and cascade deletes cleanly
        with closing(main.connect()) as db, db:
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            db.execute("DELETE FROM materials WHERE id=?", (pid,))
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM material_snapshots WHERE material_id=?", (pid,)
                ).fetchone()[0]
                == 0
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM anchors WHERE id=?", (pinned["anchor_id"],)
                ).fetchone()[0]
                == 0
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM evidence_links WHERE material_id=?", (pid,)
                ).fetchone()[0]
                == 0
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM material_overviews WHERE material_id=?", (pid,)
                ).fetchone()[0]
                == 0
            )


def test_compose_forwards_host_allowlist_env():
    from pathlib import Path

    compose_text = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text(
        encoding="utf-8"
    )
    assert "XUNTU_BIND_HOST: ${XUNTU_BIND_HOST:-127.0.0.1}" in compose_text
    assert "XUNTU_ALLOWED_HOSTS: ${XUNTU_ALLOWED_HOSTS:-}" in compose_text


def test_m13_inbox_atomic_units_and_collapsed_canvas_persistence(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    raw_pdf = _pdf_bytes(3)
    sha256 = hashlib.sha256(raw_pdf).hexdigest()

    with TestClient(main.app) as client:
        paper = client.post(
            "/api/papers/upload?filename=m13.pdf",
            content=raw_pdf,
            headers={"content-type": "application/pdf"},
        ).json()
        pid = paper["id"]

        # Create a knowledge note first so we verify inbox rows and knowledge notes coexist cleanly
        ann_init = client.get(f"/api/papers/{pid}/pdf-annotations").json()
        k_saved = client.put(
            f"/api/papers/{pid}/knowledge",
            json={
                "base_version": 0,
                "actor": {"id": "local", "kind": "human"},
                "notes": [
                    {
                        "id": "kn-1",
                        "revision_id": "rev-1",
                        "document_id": pid,
                        "kind": "observation",
                        "body": "Existing knowledge note",
                    }
                ],
                "links": [],
                "pdf_revision": ann_init["revision"],
            },
        )
        assert k_saved.status_code == 200

        guide = _sample_guide(sha256)
        guide["inbox"] = [
            {
                "id": "inbox-term-1",
                "kind": "term",
                "title": "Advection-Diffusion",
                "body": "PDE constraint used in velocity estimation.",
                "attribution": "paper",
                "createdAt": 1700000200,
                "source": {
                    "page": 1,
                    "quote": "advection-diffusion physics",
                    "position": {"pageIndex": 0, "rects": [[12, 34, 150, 50]]},
                    "kind": "text",
                    "origin": "selection",
                },
            }
        ]
        guide["claims"][0]["collapsedNodes"] = ["claim"]

        saved = client.put(
            f"/api/papers/{pid}/reading-guide",
            json={"base_version": 0, "guide": guide},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["guide"]["inbox"][0]["id"] == "inbox-term-1"
        assert saved.json()["guide"]["claims"][0]["collapsedNodes"] == ["claim"]

        # Invalid collapsed node ID is rejected
        bad_collapsed = json.loads(json.dumps(guide))
        bad_collapsed["claims"][0]["collapsedNodes"] = ["source:unknown"]
        assert (
            client.put(
                f"/api/papers/{pid}/reading-guide",
                json={"base_version": 1, "guide": bad_collapsed},
            ).status_code
            == 422
        )

        # Verify SQLite persistence: inbox rows in atomic_units + collapsed_ids_json in canvas_layouts
        with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            units = {
                row["id"]: (row["unit_kind"], row["epistemic_status"])
                for row in db.execute(
                    "SELECT id, unit_kind, epistemic_status FROM atomic_units WHERE material_id=?",
                    (pid,),
                ).fetchall()
            }
            assert units["kn-1"] == ("note", "reported")
            assert units["inbox:inbox-term-1"] == ("term", "reported")
            layout = db.execute(
                "SELECT collapsed_ids_json FROM canvas_layouts WHERE material_id=?",
                (pid,),
            ).fetchone()
            assert json.loads(layout["collapsed_ids_json"]) == ["claim"]
            inbox_link = db.execute(
                "SELECT state FROM evidence_links WHERE material_id=? AND owner_type='inbox_item' AND owner_id='inbox-term-1'",
                (pid,),
            ).fetchone()
            assert inbox_link is not None and inbox_link["state"] == "draft"

        # Portable Markdown export includes the L0 Atomic Inbox section
        exported_md = client.get(f"/api/papers/{pid}/reading-export?format=markdown").text
        assert "### L0 原子收件箱" in exported_md
        assert "Advection-Diffusion" in exported_md
