"""A bundle an older xuntu wrote still comes in whole, and this one still writes all it held.

`fixtures/migration/backup-v1.json` is the metadata bundle that e8797b4 (before the backup code
was split by domain, #37) exported from `seed_library`: one row or file in everything a bundle
carries. Remake it only on purpose, from the commit whose format it should pin:

    uv run --frozen python tests/test_migration_compat.py --write-fixture
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.reader.figure_editor import IMAGE_ANNOTATIONS_SCHEMA

FIXTURE = Path(__file__).with_name("fixtures") / "migration" / "backup-v1.json"
T0 = 1_765_000_000.0


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


SHA1, SHA2, SHAW = _sha("fixture-pdf-1"), _sha("fixture-pdf-2"), _sha("fixture-web")
P1, P2, W = SHA1[:24], SHA2[:24], SHAW[:24]
STRUCTURE = f"structure-{_sha('fixture-structure')}.json"

# What a bundle says about the machine that wrote it, not about the library.
PER_MACHINE_TABLES = {"sync_base", "sync_held", "rss_scheduler_state"}
AGENT_TABLES = ("agent_sessions", "agent_messages", "agent_proposals")


def _paper(ident: str, sha: str, **fields: Any) -> str:
    return json.dumps({"id": ident, "sha256": sha, "created_at": T0, **fields}, ensure_ascii=False)


def _insert(db: sqlite3.Connection, table: str, *rows: dict[str, Any]) -> None:
    for row in rows:
        names = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        db.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(row.values()))


def _js(value: Any) -> str:
    """JSON as xuntu stores it, so a row survives being validated and stored again."""
    return json.dumps(value, ensure_ascii=False)


def seed_library(data: Path) -> None:
    """One row or file in each part of a library a bundle carries; fixed times and ids."""
    main.init_db()
    with closing(main.connect()) as db, db:
        db.executescript(IMAGE_ANNOTATIONS_SCHEMA)  # made on first use, not at startup
        _insert(
            db,
            "papers",
            {
                "id": P1,
                "payload": _paper(
                    P1,
                    SHA1,
                    title="Fixture paper one",
                    filename="one.pdf",
                    bytes=1234,
                    page_count=2,
                    media_kind="pdf",
                    state="ready",
                    venue="Journal of Fixtures",
                    issn="1234-5679",
                    authors=["Ada Lovelace"],
                    updated_at=T0 + 1,
                ),
            },
            {
                "id": P2,
                "payload": _paper(
                    P2, SHA2, title="Fixture paper two", filename="two.pdf", bytes=2345,
                    page_count=1, media_kind="pdf", state="imported", updated_at=T0 + 1,
                ),
            },
            {
                "id": W,
                "payload": _paper(
                    W, SHAW, title="Fixture web article", media_kind="web", state="ready",
                    origin_url="https://example.org/a", updated_at=T0 + 1,
                ),
            },
        )
        _insert(
            db,
            "collections",
            {"id": "c_reading", "name": "Reading", "parent_id": None, "source": "local"},
            {"id": "c_deep", "name": "Deep", "parent_id": "c_reading", "source": "local"},
            {"id": "zotero:ZK1", "name": "Zotero inbox", "source": "zotero", "source_id": "ZK1"},
        )
        _insert(
            db,
            "local_memberships",
            {"paper_id": P1, "collection_id": "c_deep"},
            {"paper_id": W, "collection_id": "c_reading"},
        )
        _insert(
            db, "paper_zotero_sources", {"paper_id": P2, "source_id": "zs", "attachment_id": "AT1"}
        )
        _insert(
            db,
            "zotero_memberships",
            {"source_id": "zs", "attachment_id": "AT1", "collection_id": "zotero:ZK1"},
        )
        # The workbench: a guide on paper one, with what it is made of.
        _insert(
            db,
            "materials",
            {"id": P1, "media_kind": "pdf", "active_snapshot_id": "snap-1", "title": "Fixture "
             "paper one", "origin_url": None, "created_at": T0, "updated_at": T0 + 2},
            {"id": W, "media_kind": "web", "active_snapshot_id": "snap-w", "title": "Fixture web "
             "article", "origin_url": "https://example.org/a", "created_at": T0,
             "updated_at": T0 + 2},
        )
        _insert(
            db,
            "material_snapshots",
            {"id": "snap-1", "material_id": P1, "source_sha256": SHA1, "byte_size": 1234,
             "metadata_json": "{}", "captured_at": T0},
            {"id": "snap-w", "material_id": W, "source_sha256": SHAW, "byte_size": 999,
             "metadata_json": "{}", "captured_at": T0},
        )
        _insert(
            db,
            "highlights",
            {"id": "h1", "snapshot_id": "snap-1", "mark_type": "highlight", "color": "#ffd400",
             "quote": "quote one", "comment": "comment one", "locator_json": '{"page": 0}',
             "sort_index": "00000|00001|0", "updated_at": T0 + 3},
            {"id": "h2", "snapshot_id": "snap-1", "mark_type": "underline", "color": "#2ea8e5",
             "quote": "quote two", "locator_json": '{"page": 1}', "sort_index": "00001|00001|0",
             "updated_at": T0 + 4},
        )
        _insert(
            db,
            "anchors",
            {"id": "a1", "snapshot_id": "snap-1", "source_sha256": SHA1, "anchor_kind": "text",
             "quote": "quote one", "locator_json": '{"page": 0}', "pinned_at": T0 + 5},
        )
        _insert(
            db,
            "atomic_units",
            {"id": "u1", "material_id": P1, "unit_kind": "note", "epistemic_status": "reported",
             "review_state": "draft", "title": "A note", "body_json": '{"text": "note body"}',
             "revision_id": "rev-u1", "updated_at": T0 + 6},
        )
        _insert(
            db,
            "material_overviews",
            {"material_id": P1, "snapshot_id": "snap-1", "source_sha256": SHA1, "version": 2,
             "example": 0, "framework_json": '{"problem": "p"}', "recall": "recall text",
             "guide_json": '{"claims": []}', "updated_at": T0 + 7},
        )
        _insert(
            db,
            "claims",
            {"id": "c1", "material_id": P1, "sort_order": 0, "title": "Claim one",
             "summary": "summary", "detail_markdown": "detail", "revision_id": "rev-c1"},
        )
        _insert(
            db,
            "argument_items",
            {"id": "ai1", "material_id": P1, "claim_id": "c1", "parent_item_id": None,
             "role": "evidence", "epistemic_status": "reported", "review_state": "draft",
             "summary": "supports", "detail_body": "body", "revision_id": "rev-ai1"},
        )
        _insert(
            db,
            "comparisons",
            {"id": "cmp1", "material_id": P1, "claim_id": "c1", "sort_order": 0,
             "dimension": "speed", "baseline": "baseline", "proposal": "proposal",
             "conditions": "conditions", "judgement": "better", "epistemic_status": "reported",
             "revision_id": "rev-cmp1"},
        )
        _insert(
            db,
            "relations",
            {"id": "r1", "material_id": P1, "scope_kind": "claim", "scope_id": "c1",
             "source_ref_json": '{"id": "c1"}', "target_ref_json": '{"id": "h1"}',
             "relation_type": "supports", "review_state": "draft", "explanation": "because",
             "revision_id": "rev-r1"},
        )
        _insert(
            db,
            "evidence_links",
            {"id": "e1", "material_id": P1, "owner_type": "claim", "owner_id": "c1",
             "field_key": "summary", "state": "confirmed", "highlight_id": "h1",
             "anchor_id": "a1", "locator_json": '{"page": 0}'},
            {"id": "e2", "material_id": P1, "owner_type": "atomic_unit", "owner_id": "u1",
             "field_key": "", "state": "draft", "highlight_id": "h2", "anchor_id": None,
             "locator_json": '{"page": 1}'},
        )
        _insert(
            db,
            "canvas_layouts",
            {"scope_key": f"guide:{P1}", "material_id": P1, "version": 3,
             "viewport_json": '{"x": 0}', "collapsed_ids_json": "[]",
             "node_positions_json": '{"c1": [1, 2]}', "updated_at": T0 + 8},
        )
        # What the reader put on the pages.
        _insert(
            db,
            "formula_overrides",
            {"paper_id": P1, "target_key": "eq-1", "tex": "E=mc^2", "updated_at": T0 + 9},
        )
        _insert(
            db,
            "image_annotations",
            {"paper_id": P1, "target_key": "fig-1", "payload_json": '{"boxes": []}',
             "updated_at": T0 + 10},
        )
        _insert(
            db,
            "material_curation",
            {"paper_id": P1, "item_id": "item-1", "op": "hide", "payload_json": "{}",
             "updated_at": T0 + 11},
        )
        _insert(
            db, "pdf_ink_strokes", {"paper_id": P1, "payload_json": '{"strokes": []}',
                                    "updated_at": T0 + 12}
        )
        _insert(
            db,
            "latex_macros",
            {"paper_id": "", "name": "\\R", "definition": "\\mathbb{R}", "updated_at": T0 + 13},
            {"paper_id": P1, "name": "\\eps", "definition": "\\varepsilon",
             "updated_at": T0 + 14},
        )
        _insert(
            db,
            "verdict_grades",
            {"key": "must", "seal": "必", "label": "必读", "negative": 0, "position": 3},
        )
        _insert(
            db,
            "paper_verdicts",
            {"paper_id": P1, "verdict": "good", "reason": "solid", "updated_at": T0 + 15},
            {"paper_id": P2, "verdict": "must", "reason": "", "updated_at": T0 + 16},
        )
        _insert(
            db,
            "paper_problems",
            {"id": "pp1", "paper_id": P1, "highlight_id": "h1", "kind": "overclaim",
             "severity": "doubtful", "note": "too strong", "quote": "quote one",
             "location": "p.1", "created_at": T0 + 17, "updated_at": T0 + 17},
        )
        _insert(
            db,
            "paper_conversations",
            {"id": "conv1", "paper_id": P1, "message_id": "m2", "question": "What is it?",
             "answer": "An answer.", "model_label": "model-x", "pages_here": 1,
             "asked_at": T0 + 18, "created_at": T0 + 18},
        )
        _insert(
            db,
            "paper_conversation_links",
            {"conversation_id": "conv1", "highlight_id": "h1", "paper_id": P1,
             "quote": "quote one", "location": "p.1", "created_at": T0 + 19},
        )
        _insert(
            db,
            "reading_positions",
            {"paper_id": P1, "source_sha256": SHA1, "page_index": 1, "fraction": 0.5,
             "zoom": 1.25, "updated_at": T0 + 20},
        )
        _insert(
            db,
            "reading_events",
            {"kind": "open", "paper_id": P1, "object_id": "2025-12-06", "created_at": T0 + 21},
            {"kind": "highlight", "paper_id": P1, "object_id": "h1", "created_at": T0 + 22},
        )
        _insert(
            db,
            "reading_time",
            {"paper_id": P1, "day": "2025-12-06", "origin": "origin-a", "seconds": 600},
        )
        # Custom fields: a group, a lookup field with options, a text field, an alias, a rule,
        # and values (tags, a text, an option, a reset and a clear).
        options = [
            {"key": "q1", "label": "Q1", "order": 0, "tone": "accent"},
            {"key": "q2", "label": "Q2", "order": 1, "tone": "neutral"},
        ]
        _insert(
            db,
            "field_groups",
            {"key": "g_fixture", "name": "Fixture group", "description": "desc", "position": 0,
             "collapsed_default": 0, "created_at": T0 + 23, "updated_at": T0 + 23},
        )
        _insert(
            db,
            "field_definitions",
            {"key": "f_tier", "label": "Tier", "group_key": "g_fixture",
             "value_type": "single_select", "options_json": _js(options), "sortable": 1,
             "rule_mode": "lookup_with_override", "position": 1, "created_at": T0 + 24,
             "updated_at": T0 + 24},
            {"key": "f_note", "label": "Short note", "value_type": "text", "position": 2,
             "created_at": T0 + 25, "updated_at": T0 + 25},
        )
        _insert(
            db,
            "venue_aliases",
            {"alias_norm": "j fixtures", "canonical_venue": "Journal of Fixtures",
             "updated_at": T0 + 26},
        )
        _insert(
            db,
            "field_lookup_rules",
            {"field_key": "f_tier", "match_kind": "issn", "match_key_norm": "12345679",
             "raw_pattern": "1234-5679", "target_value_json": _js("q1"), "updated_at": T0 + 27},
        )
        _insert(
            db,
            "paper_field_values",
            {"paper_id": P1, "field_key": "tags", "value_json": _js(["fixture", "migration"]),
             "updated_at": T0 + 28},
            {"paper_id": P1, "field_key": "f_note", "value_json": _js("Read twice"),
             "updated_at": T0 + 29},
            {"paper_id": P2, "field_key": "f_tier", "value_json": _js("q2"),
             "updated_at": T0 + 30},
            {"paper_id": W, "field_key": "f_note", "value_json": '{"reset": true}',
             "updated_at": T0 + 31},
            {"paper_id": W, "field_key": "f_tier", "value_json": "null", "updated_at": T0 + 32},
        )
        _insert(
            db,
            "rss_feeds",
            {"id": "feed1", "title": "Fixture feed", "feed_url": "https://example.org/feed.xml",
             "site_url": "https://example.org", "category": "cat", "source_kind": "rss",
             "refresh_interval_minutes": 0, "next_refresh_at": None,
             "config_updated_at": T0 + 33, "created_at": T0 + 33, "updated_at": T0 + 34,
             "include_keywords": "llm,agents", "exclude_keywords": "spam"},
        )
        _insert(
            db,
            "rss_entries",
            {"id": "rsse_fixture1", "feed_id": "feed1", "entry_uid": "uid-1",
             "title": "Entry one", "link": "https://example.org/1", "summary": "summary",
             "published_at": "2025-12-06", "published_ts": T0, "is_read": 1, "is_starred": 1,
             "saved_paper_id": P1, "last_seen_at": T0 + 35, "curated_at": T0 + 35,
             "created_at": T0 + 35, "detail_md": "card", "detail_fetched_at": T0 + 36},
        )
        _insert(
            db,
            "agent_sessions",
            {"id": "s1", "title": "Fixture chat", "created_at": T0 + 37, "updated_at": T0 + 38},
        )
        _insert(
            db,
            "agent_messages",
            {"id": "m1", "session_id": "s1", "role": "user", "content": "question",
             "created_at": T0 + 37},
            {"id": "m2", "session_id": "s1", "role": "assistant", "content": "answer",
             "cited_papers_json": _js([{"id": P1}]), "proposal_ids_json": '["prop1"]',
             "model_label": "model-x", "created_at": T0 + 38},
        )
        _insert(
            db,
            "agent_proposals",
            {"id": "prop1", "session_id": "s1", "action_type": "tag_papers", "title": "Tag it",
             "summary": "summary", "payload_json": "{}", "status": "dismissed",
             "created_at": T0 + 38, "resolved_at": T0 + 39},
        )
    files = {
        f"{P1}/data/pdf_annotations.json": _js(
            {
                "schema_version": "pdf-1.1",
                "configuration": {
                    "annotators": [{"id": "local", "name": "本地标注", "kind": "human"}],
                    "current_annotator": "local",
                    "system": "entity",
                },
                "source_sha256": SHA1,
                "annotations": [
                    {
                        "id": "h1",
                        "type": "highlight",
                        "color": "#ffd400",
                        "text": "quote one",
                        "comment": "comment one",
                        "sortIndex": "00000|00001|0",
                        "position": {"pageIndex": 0, "rects": [[10, 10, 80, 30]]},
                    }
                ],
                "entities": [
                    {"annotation_id": "h1", "annotator_id": "local", "decision": "active"}
                ],
            }
        ),
        f"{P1}/data/revisions/rev-0001.json": '{"revision": 1}',
        f"{P1}/document.json": '{"blocks": []}',
        f"{P1}/{STRUCTURE}": "{}",
        f"{W}/web_snapshot.json": '{"schema": "web-snapshot@1", "title": "Fixture web article"}',
    }
    for rel, text in files.items():
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_text(text, encoding="utf-8")


# --- Reading and comparing bundles ------------------------------------------------------------


def _unzip(bundle: bytes) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """(manifest, db/tables.json, per-paper files) of a bundle."""
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        manifest = json.loads(archive.read("manifest.json"))
        tables = json.loads(archive.read("db/tables.json"))
        files = {
            name: archive.read(name).decode("utf-8")
            for name in names
            if name.startswith("papers/")
        }
    return manifest, tables, files


def _zip(manifest: dict[str, Any], tables: dict[str, Any], files: dict[str, str]) -> bytes:
    """A bundle holding exactly these, with digests the importer will check."""
    entries = {
        "db/tables.json": json.dumps(tables, ensure_ascii=False, separators=(",", ":")).encode(),
        **{name: text.encode() for name, text in files.items()},
    }
    listed = {item["path"]: item for item in manifest["files"]}
    manifest = {
        **manifest,
        "files": [
            {
                **listed.get(name, {"path": name}),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            }
            for name, raw in entries.items()
        ],
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, raw in entries.items():
            archive.writestr(name, raw)
    return out.getvalue()


def _comparable(table: str, row: dict[str, Any]) -> dict[str, Any]:
    """A row less what an import rightly sets anew on the receiving side."""
    drop: set[str] = set()
    if table == "verdict_grades":
        drop = {"position"}  # grades from elsewhere line up after the ones defined here
    elif table == "field_definitions" and row.get("is_system"):
        drop = {"created_at", "updated_at"}  # the system tags field is made by each install
    return {key: value for key, value in row.items() if key not in drop}


def assert_still_holds(old: bytes, new: bytes, leave_out: tuple[str, ...] = ()) -> None:
    """Every row and file of `old` is in `new`, unchanged; new tables and columns may be added.
    Tables in `leave_out` are not compared."""
    old_manifest, old_tables, old_files = _unzip(old)
    new_manifest, new_tables, new_files = _unzip(new)
    assert new_manifest["schema"] == old_manifest["schema"]
    for table, rows in old_tables.items():
        if table in PER_MACHINE_TABLES or table in leave_out:
            continue
        assert table in new_tables, f"{table} is no longer in the bundle"
        held = [_comparable(table, row) for row in new_tables[table]]
        for row in rows:
            want = _comparable(table, row)
            assert any(want.items() <= have.items() for have in held), (table, row)
    for name, text in old_files.items():
        assert new_files.get(name) == text, name


# --- Tests --------------------------------------------------------------------------------------


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A fresh installation: `library(name)` switches to it and returns a client."""

    def on(name: str) -> TestClient:
        root = tmp_path / name
        (root / "library").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(main, "DATA", root / "data")
        monkeypatch.setattr(main, "LIBRARY", root / "library")
        monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
        return TestClient(main.app)

    return on


def _export(client: TestClient) -> bytes:
    params = {"scope": "metadata", "include_settings": "false"}
    bundle = client.get("/api/migration/export", params=params)
    assert bundle.status_code == 200, bundle.text
    return bundle.content


def _old_bundle() -> bytes:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return _zip(fixture["manifest"], fixture["tables"], fixture["files"])


def _import(client: TestClient, bundle: bytes, **params: str) -> dict[str, Any]:
    done = client.post(
        "/api/migration/import",
        params=params,
        headers={"Content-Type": "application/zip"},
        content=bundle,
    )
    assert done.status_code == 200, done.text
    return done.json()


def _organization_version(client: TestClient) -> int:
    return client.get("/api/organization").json()["version"]


def test_an_old_bundle_comes_into_an_empty_library_without_losing_anything(library) -> None:
    old = _old_bundle()
    client = library("empty")
    main.init_db()
    version = _organization_version(client)
    summary = _import(client, old)
    assert summary["warnings"] == []
    assert summary["rule_conflicts"] == []
    assert (summary["papers_added"], summary["collections_added"]) == (3, 3)
    assert (summary["highlights_merged"], summary["guides_merged"]) == (2, 1)
    assert summary["agent_sessions_added"] == 1
    assert summary["artifacts_restored"] == 5
    # Open pages learn that the library changed under them.
    assert _organization_version(client) == version + 1
    assert_still_holds(old, _export(client))


def test_an_import_without_xunzhi_sessions_still_takes_everything_else(library) -> None:
    old = _old_bundle()
    client = library("no-sessions")
    main.init_db()
    summary = _import(client, old, include_agent="false")
    assert summary["agent_sessions_added"] == 0
    with closing(main.connect()) as db:
        counts = [db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in AGENT_TABLES]
    assert counts == [0, 0, 0]
    # An answer kept on a paper is the reader's, not chat history: it still comes.
    assert_still_holds(old, _export(client), leave_out=AGENT_TABLES)


def test_this_version_still_writes_everything_the_old_bundle_held(library) -> None:
    library("today")
    seed_library(main.DATA)
    assert_still_holds(_old_bundle(), _export(library("today")))


def _write_fixture(root: Path) -> None:
    """The metadata bundle this checkout exports from `seed_library`, as reviewable JSON."""
    main.DATA, main.LIBRARY = root / "data", root / "library"
    main.LIBRARY.mkdir(parents=True)
    seed_library(main.DATA)
    manifest, tables, files = _unzip(_export(TestClient(main.app)))
    for item in manifest["files"]:  # digests are made again when the bundle is rebuilt
        item.pop("sha256", None)
        item.pop("bytes", None)
    fixture = {"manifest": manifest, "tables": tables, "files": files}
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(fixture, ensure_ascii=False, indent=1) + "\n"
    FIXTURE.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {FIXTURE}")


if __name__ == "__main__" and sys.argv[1:] == ["--write-fixture"]:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="xuntu-fixture-") as temporary:
        _write_fixture(Path(temporary))
