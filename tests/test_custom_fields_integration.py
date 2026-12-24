"""Custom fields (issue #20) wired into the rest: imports, metadata edits, search, backups, analytics."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import sqlite3
import zipfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from test_custom_fields import _add_papers, _on, _projection, _tier_field, _version
from test_migration_sync import _collection, _export, _file, _import, _tables, _upload

from xuntu import main
from xuntu.library import custom_fields as cf
from xuntu.library import metadata_extractor, web_papers
from xuntu.library.search_index import load_library_state, search_indexed_chunks
from xuntu.parsing import doi_lookup
from xuntu.parsing.format_plugins import get_format_plugin

FIELD_TABLES = (
    "field_groups",
    "field_definitions",
    "paper_field_values",
    "venue_aliases",
    "field_lookup_rules",
)
SHA = "0" * 64  # papers written straight into the table still need what a save reads


def _payload(paper_id: str) -> dict[str, Any]:
    with closing(main.connect()) as db:
        row = db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()
    return json.loads(row[0])


def _rows(sql: str) -> list[tuple[Any, ...]]:
    with closing(main.connect()) as db:
        return [tuple(row) for row in db.execute(sql)]


def _tag_row(paper_id: str) -> list[str] | None:
    rows = _rows(
        f"SELECT value_json FROM paper_field_values WHERE paper_id = '{paper_id}' "
        "AND field_key = 'tags'"
    )
    return json.loads(rows[0][0]) if rows else None


def _rules(client: TestClient, field_key: str = "tier") -> list[dict[str, Any]]:
    rules = client.get(f"/api/fields/{field_key}/lookup-rules").json()["rules"]
    return sorted(rules, key=lambda rule: (rule["match_kind"], rule["match_key_norm"]))


def _put_rules(client: TestClient, rules: list[dict[str, Any]]) -> None:
    saved = client.put(
        "/api/fields/tier/lookup-rules",
        json={"base_version": _version(client), "mode": "replace", "rules": rules},
    )
    assert saved.status_code == 200, saved.text


# --- S1: every way tags come in lands in the system field ------------------------------------


def _zotero(root: Path) -> None:
    storage = root / "storage" / "AAAAAAAA"
    storage.mkdir(parents=True)
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.write(storage / "paper.pdf")
    with closing(sqlite3.connect(root / "zotero.sqlite")) as db, db:
        db.executescript(
            """
            CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT);
            CREATE TABLE groups (libraryID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT,
                parentCollectionID INTEGER, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedCollections (collectionID INTEGER);
            CREATE TABLE collectionItems (collectionID INTEGER, itemID INTEGER);
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedItems (itemID INTEGER);
            CREATE TABLE itemAttachments (itemID INTEGER, parentItemID INTEGER, path TEXT,
                contentType TEXT);
            CREATE TABLE fields (fieldID INTEGER, fieldName TEXT);
            CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
            CREATE TABLE itemDataValues (valueID INTEGER, value TEXT);
            CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE itemTags (itemID INTEGER, tagID INTEGER);
            INSERT INTO libraries VALUES (1, 'user');
            INSERT INTO items VALUES (1, 1, 'PARENT01'), (2, 1, 'AAAAAAAA');
            INSERT INTO itemAttachments VALUES (2, 1, 'storage:paper.pdf', 'application/pdf');
            INSERT INTO fields VALUES (1, 'title'), (2, 'publicationTitle'), (3, 'ISSN');
            INSERT INTO itemDataValues VALUES (1, 'Sea Fog Nowcasting'),
                (2, 'Remote Sensing of Environment'), (3, '1234-5678, 8765-432x');
            INSERT INTO itemData VALUES (1, 1, 1), (1, 2, 2), (1, 3, 3);
            INSERT INTO tags VALUES (1, 'NLP'), (2, 'Self-Attention');
            INSERT INTO itemTags VALUES (1, 1), (1, 2);
            """
        )


def test_s1_zotero_tags_land_in_the_system_field_and_issn_is_normalised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zotero = tmp_path / "Zotero"
    _zotero(zotero)
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", zotero)
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as client:
        item = client.get("/api/library").json()["items"][0]
        imported = client.post("/api/papers", json={"library_id": item["id"]})
        assert imported.status_code == 202, imported.text
        paper_id = imported.json()["id"]
        stored = _payload(paper_id)
        assert "tags" not in stored
        assert stored["issn"] == ["12345678", "8765432X"]
        assert _tag_row(paper_id) == ["NLP", "Self-Attention"]
        detail = client.get(f"/api/papers/{paper_id}").json()
        assert detail["tags"] == ["NLP", "Self-Attention"]
        assert detail["custom_fields"]["tags"] == {
            "value": ["NLP", "Self-Attention"],
            "source": "manual",
        }

        # Importing the same item again changes nothing.
        again = client.post("/api/papers", json={"library_id": item["id"]})
        assert again.status_code == 202, again.text
        assert _payload(paper_id) == stored
        assert _tag_row(paper_id) == ["NLP", "Self-Attention"]


def _rewritten(bundle: bytes, change: Callable[[dict[str, Any]], None]) -> bytes:
    """The bundle with `change` applied to its tables, its manifest still adding up."""
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    tables = json.loads(files["db/tables.json"])
    change(tables)
    files["db/tables.json"] = json.dumps(tables).encode()
    manifest = json.loads(files["manifest.json"])
    for item in manifest["files"]:
        if item["path"] == "db/tables.json":
            item["sha256"] = hashlib.sha256(files["db/tables.json"]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return out.getvalue()


def _as_v3_bundle(bundle: bytes, tags: dict[str, list[str]], newer_by: float = 0.0) -> bytes:
    """The bundle as a version before custom fields wrote it: tags inside the paper payloads."""

    def change(tables: dict[str, Any]) -> None:
        for name in FIELD_TABLES:
            del tables[name]
        for row in tables["papers"]:
            if row["id"] in tags:
                row["payload"]["tags"] = tags[row["id"]]
                row["payload"]["updated_at"] += newer_by

    return _rewritten(bundle, change)


def test_s1_an_old_backup_brings_its_tags_into_the_system_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        a.put(f"/api/papers/{paper}/fields", json={"values": {"tags": ["Local"]}})
        bundle = _export(a)
    old = _as_v3_bundle(bundle, {paper: ["Old", " Legacy ", "Old"]}, newer_by=100.0)
    assert "paper_field_values" not in _tables(old)

    with _on(tmp_path, monkeypatch, "b") as b:
        summary = _import(b, old)
        assert summary["papers_added"] == 1
        assert b.get(f"/api/papers/{paper}").json()["tags"] == ["Old", "Legacy"]
        assert "tags" not in _payload(paper)

    with _on(tmp_path, monkeypatch, "a") as a:
        _import(a, old)  # the newer payload with tags replaces the local one
        assert a.get(f"/api/papers/{paper}").json()["tags"] == ["Local", "Old", "Legacy"]
        assert "tags" not in _payload(paper)


def test_s1_patch_metadata_replaces_the_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "CVPR", "updated_at": 1.0, "sha256": SHA}])
        url = "/api/papers/p1/metadata"
        first = client.patch(url, json={"tags": [" a ", "b", "a"], "title": "Renamed"})
        assert first.status_code == 200, first.text
        assert first.json()["tags"] == ["a", "b"]
        assert first.json()["custom_fields"]["tags"]["value"] == ["a", "b"]
        assert first.json()["title"] == "Renamed"
        assert client.patch(url, json={"tags": ["c"]}).json()["tags"] == ["c"]
        assert client.get("/api/papers/p1").json()["tags"] == ["c"]
        assert "tags" not in _payload("p1")
        assert client.patch(url, json={"tags": ["x" * 201]}).status_code == 422
        assert _tag_row("p1") == ["c"], "a refused edit leaves the tags as they were"
        assert client.patch(url, json={"venue": "ICCV"}).json()["tags"] == ["c"]
        assert client.patch(url, json={"tags": []}).json()["tags"] == []
        assert _tag_row("p1") == [], "an explicit empty list, so an older copy cannot win"


# --- S4: venue and ISSN edits re-project; the reader's own values stay ------------------------


def test_s4_venue_and_issn_edits_reproject_but_keep_what_the_reader_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers(
            [
                {"id": pid, "venue": "Old Journal", "sha256": SHA}
                for pid in ("derived", "manual", "clear")
            ]
        )
        _tier_field(client)
        _put_rules(
            client,
            [
                {"match_kind": "venue_norm", "pattern": "Old Journal", "value": "q2"},
                {"match_kind": "venue_norm", "pattern": "New Journal", "value": "q1"},
                {"match_kind": "issn", "pattern": "0196-2892", "value": "q3"},
            ],
        )
        client.put("/api/papers/manual/fields", json={"values": {"tier": "q4"}})
        client.put("/api/papers/clear/fields", json={"values": {"tier": None}})
        before = _projection(client, "tier")
        assert before["derived"] == {"value": "q2", "source": "rule", "matched_by": "venue_exact"}

        for pid in ("derived", "manual", "clear"):
            moved = client.patch(f"/api/papers/{pid}/metadata", json={"venue": "New Journal"})
            assert moved.status_code == 200, moved.text
        after = _projection(client, "tier")
        assert after["derived"] == {"value": "q1", "source": "rule", "matched_by": "venue_exact"}
        assert after["manual"] == {"value": "q4", "source": "manual"}
        assert after["clear"] == {"value": None, "source": "manual_clear"}

        for pid in ("derived", "manual", "clear"):
            patched = client.patch(f"/api/papers/{pid}/metadata", json={"issn": ["0196-2892"]})
            assert patched.status_code == 200, patched.text
            assert _payload(pid)["issn"] == ["01962892"]
        after = _projection(client, "tier")
        assert after["derived"] == {"value": "q3", "source": "rule", "matched_by": "issn"}
        assert after["manual"] == {"value": "q4", "source": "manual"}
        assert after["clear"] == {"value": None, "source": "manual_clear"}

        refused = client.patch("/api/papers/derived/metadata", json={"issn": ["12-34"]})
        assert refused.status_code == 422
        assert _payload("derived")["issn"] == ["01962892"]
        cleared = client.patch("/api/papers/derived/metadata", json={"issn": []})
        assert cleared.status_code == 200 and _payload("derived")["issn"] == []
        assert _projection(client, "tier")["derived"]["value"] == "q1"


# --- ISSN capture -----------------------------------------------------------------------------

CROSSREF = {
    "message": {
        "title": ["Fog Detection From Space"],
        "author": [{"given": "Ada", "family": "Lovelace"}],
        "container-title": ["Remote Sensing of Environment"],
        "ISSN": ["0034-4257", "1879-0704"],
        "issn-type": [
            {"value": "0034-4257", "type": "print"},
            {"value": "1879-070x", "type": "electronic"},
        ],
    }
}
OPENALEX = {
    "display_name": "Fog Detection From Space",
    "publication_year": 2024,
    "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
    "primary_location": {
        "source": {
            "display_name": "Computers & Geosciences",
            "issn_l": "0098-3004",
            "issn": ["0098-3004", "1873-7803"],
        }
    },
}


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )


def test_issn_comes_from_crossref_and_openalex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crossref_only(url: str) -> str:
        assert "api.crossref.org" in url
        return json.dumps(CROSSREF)

    def openalex_only(url: str) -> str:
        if "api.crossref.org" in url:
            raise OSError("down")
        return json.dumps(OPENALEX)

    found = metadata_extractor._lookup_doi_metadata("10.1000/fog", crossref_only)
    assert found is not None and found["issn"] == ["00344257", "18790704", "1879070X"]
    found = metadata_extractor._lookup_doi_metadata("10.1000/fog", openalex_only)
    assert found is not None and found["issn"] == ["00983004", "18737803"]

    # The SSRF-checked resolver behind DOI imports reads the same fields.
    _mock_public_dns(monkeypatch)
    replies = {"openalex": OPENALEX, "crossref": CROSSREF}

    def fake_fetch(url: str, **_kwargs: Any) -> tuple[str, str, bytes]:
        for name, body in replies.items():
            if name in url:
                return url, "application/json", json.dumps(body).encode()
        raise doi_lookup.WebSnapshotError(f"unexpected {url}")

    monkeypatch.setattr(doi_lookup, "fetch_safe_url", fake_fetch)
    resolved = doi_lookup._resolve_doi_via_safe_fetch("10.1000/fog", timeout_sec=5)
    assert resolved is not None and resolved["issn"] == ["00983004", "18737803"]
    del replies["openalex"]
    resolved = doi_lookup._resolve_doi_via_safe_fetch("10.1000/fog", timeout_sec=5)
    assert resolved is not None and resolved["issn"] == ["00344257", "18790704", "1879070X"]

    # Extraction writes it on the paper.
    monkeypatch.setattr(metadata_extractor, "_default_http_get", crossref_only)
    with _on(tmp_path, monkeypatch) as client:
        paper = _upload(client, 500)
        client.patch(f"/api/papers/{paper}/metadata", json={"doi": "10.1000/fog"})
        extracted = client.post(f"/api/papers/{paper}/metadata/extract")
        assert extracted.status_code == 200, extracted.text
        assert _payload(paper)["issn"] == ["00344257", "18790704", "1879070X"]
        assert client.get(f"/api/papers/{paper}").json()["issn"] == [
            "00344257",
            "18790704",
            "1879070X",
        ]


# --- S7: search follows the projection; backups carry every table exactly --------------------


def _search(query: str) -> set[str]:
    with closing(main.connect()) as db, db:
        papers, _, _, names, _ = load_library_state(db)
        return set(search_indexed_chunks(db, main.DATA, papers, names, query))


def test_s7_search_finds_a_paper_by_its_rule_label_and_follows_rule_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers(
            [
                {"id": "rse", "venue": "Remote Sensing of Environment"},
                {"id": "other", "venue": "Some Other Venue", "sha256": SHA},
            ]
        )
        _tier_field(client)
        _put_rules(
            client,
            [
                {
                    "match_kind": "venue_norm",
                    "pattern": "Remote Sensing of Environment",
                    "value": "q1",
                }
            ],
        )
        assert _search("一区") == {"rse"}
        _put_rules(
            client,
            [
                {
                    "match_kind": "venue_norm",
                    "pattern": "Remote Sensing of Environment",
                    "value": "q2",
                }
            ],
        )
        assert _search("二区") == {"rse"}
        assert _search("一区") == set()

        client.put("/api/papers/other/fields", json={"values": {"tags": ["海雾"]}})
        assert _search("海雾") == {"other"}
        client.patch("/api/papers/other/metadata", json={"tags": ["卫星"]})
        assert _search("海雾") == set() and _search("卫星") == {"other"}


def _field_state() -> dict[str, list[tuple[Any, ...]]]:
    return {
        "groups": _rows("SELECT * FROM field_groups ORDER BY key"),
        "fields": _rows("SELECT * FROM field_definitions WHERE is_system = 0 ORDER BY key"),
        "values": _rows("SELECT * FROM paper_field_values ORDER BY paper_id, field_key"),
        "aliases": _rows("SELECT * FROM venue_aliases ORDER BY alias_norm"),
        "rules": _rows("SELECT * FROM field_lookup_rules ORDER BY 1, 2, 3"),
    }


def test_s7_a_backup_restores_custom_fields_exactly_and_keeps_a_differing_local_rule_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        first, second = _upload(a, 500), _upload(a, 510)
        for pid, venue in ((first, "IEEE TGRS"), (second, "Remote Sensing of Environment")):
            a.patch(f"/api/papers/{pid}/metadata", json={"venue": venue})
        made = a.post(
            "/api/field-groups",
            json={"base_version": _version(a), "key": "journal", "name": "期刊评价"},
        )
        assert made.status_code == 201, made.text
        _tier_field(a, group_key="journal")
        for body in (
            {"key": "notes", "label": "备注", "value_type": "text"},
            {
                "key": "topics",
                "label": "主题",
                "value_type": "multi_select",
                "allow_custom_values": True,
            },
        ):
            made = a.post("/api/fields", json={"base_version": _version(a), **body})
            assert made.status_code == 201, made.text
        _put_rules(
            a,
            [
                {
                    "match_kind": "venue_norm",
                    "pattern": "Remote Sensing of Environment",
                    "value": "q1",
                },
                {"match_kind": "issn", "pattern": "0196-2892", "value": "q2"},
            ],
        )
        a.put(
            "/api/venue-aliases",
            json={
                "base_version": _version(a),
                "aliases": [
                    {
                        "alias": "IEEE TGRS",
                        "canonical_venue": "IEEE Transactions on Geoscience and Remote Sensing",
                        "issn": "0196-2892",
                    }
                ],
            },
        )
        a.put(
            f"/api/papers/{first}/fields", json={"values": {"notes": "读第三节", "tags": ["雷达"]}}
        )
        a.put(f"/api/papers/{second}/fields", json={"values": {"tier": None, "topics": ["海雾"]}})
        expected = _field_state()
        listed_a = {p["id"]: p["custom_fields"] for p in a.get("/api/papers").json()}
        assert listed_a[first]["tier"] == {
            "value": "q2",
            "source": "rule",
            "matched_by": "venue_alias",
        }
        assert listed_a[second]["tier"] == {"value": None, "source": "manual_clear"}
        schema_a = a.get("/api/custom-fields/schema").json()
        bundle = _export(a)

        # A category's bundle holds its papers' values and every field table whole.
        trip = _collection(a, "出差")
        _file(a, first, trip)
        partial = _tables(_export(a, collection_id=trip))
        assert {row["paper_id"] for row in partial["paper_field_values"]} == {first}
        assert len(partial["field_lookup_rules"]) == 2 and len(partial["venue_aliases"]) == 1
        assert {row["key"] for row in partial["field_definitions"]} >= {"tier", "notes", "topics"}

    with _on(tmp_path, monkeypatch, "b") as b:
        assert _version(b) == 0
        result = _import(b, bundle)
        assert result["rule_conflicts"] == []
        assert _field_state() == expected
        assert {p["id"]: p["custom_fields"] for p in b.get("/api/papers").json()} == listed_a
        schema_b = b.get("/api/custom-fields/schema").json()
        assert {**schema_b, "version": 0} == {**schema_a, "version": 0}
        assert schema_b["version"] == 1, "the import changed the field setup once"

        _import(b, bundle)
        assert _version(b) == 1 and _field_state() == expected, "a second import changes nothing"

        theirs = _rules(b)
        _put_rules(b, [{"match_kind": "venue_norm", "pattern": "Elsewhere", "value": "q4"}])
        local_rules = _rules(b)
        result = _import(b, bundle)
        assert _rules(b) == local_rules, "the local table stays until it is chosen otherwise"
        [conflict] = result["rule_conflicts"]
        assert {k: conflict[k] for k in ("field_key", "field_label", "local_count")} == {
            "field_key": "tier",
            "field_label": "分区",
            "local_count": 1,
        }
        assert (conflict["incoming_count"], conflict["add"], conflict["change"]) == (2, 2, 0)
        assert conflict["remove"] == 1
        assert sorted((line["op"], line["pattern"]) for line in conflict["lines"]) == [
            ("+", "0196-2892"),
            ("+", "Remote Sensing of Environment"),
            ("-", "Elsewhere"),
        ]

        # 采用对方: their whole table through the rules API, from the version the import left.
        use_theirs = {"mode": "replace", "rules": conflict["rules"]}
        stale = b.put(
            "/api/fields/tier/lookup-rules",
            json={**use_theirs, "base_version": result["rules_version"] - 1},
        )
        assert stale.status_code == 409 and _rules(b) == local_rules
        taken = b.put(
            "/api/fields/tier/lookup-rules",
            json={**use_theirs, "base_version": result["rules_version"]},
        )
        assert taken.status_code == 200, taken.text
        assert _rules(b) == theirs
        assert _import(b, bundle)["rule_conflicts"] == [], "both tables are now the same"


def test_s7_broken_field_rows_in_a_bundle_are_left_out_and_the_rest_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        bundle = _export(a)
    now = 1.0
    field = {
        "key": "bad",
        "label": "坏字段",
        "group_key": None,
        "value_type": "single_select",
        "allow_custom_values": 0,
        "options_json": "not json",
        "display_mode": "row_badge",
        "sortable": 0,
        "filterable": 1,
        "rule_mode": "lookup_with_override",
        "source_field": "venue",
        "is_system": 0,
        "position": 1,
        "archived": 0,
        "created_at": now,
        "updated_at": now,
    }

    def hostile(tables: dict[str, Any]) -> None:
        tables["field_groups"] += [
            {"key": "g", "name": "<script>", "position": 0, "created_at": now, "updated_at": now}
        ]
        tables["field_definitions"] += [
            field,
            {**field, "key": "kind", "value_type": "colour", "options_json": "[]"},
            {**field, "key": "notes", "value_type": "text", "options_json": "[]"},
            {**field, "key": "row3", "value_type": "text", "options_json": "[]"},
            {**field, "key": "tags", "label": "Tags", "is_system": 0, "options_json": "[]"},
        ]
        tables["paper_field_values"] += [
            {"paper_id": paper, "field_key": "notes", "value_json": "{", "updated_at": now},
            {"paper_id": paper, "field_key": "notes", "value_json": "[1]", "updated_at": now},
            {"paper_id": "x" * 24, "field_key": "notes", "value_json": '"x"', "updated_at": now},
        ]
        tables["field_lookup_rules"] += [
            {
                "field_key": "notes",
                "match_kind": "regex",
                "match_key_norm": ".*",
                "raw_pattern": ".*",
                "target_value_json": '"x"',
                "updated_at": now,
            }
        ]
        tables["venue_aliases"] += [
            {"alias_norm": "x", "canonical_venue": "<b>", "issn": "", "updated_at": now}
        ]

    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, _rewritten(bundle, hostile))
        schema = b.get("/api/custom-fields/schema").json()
        fields = {f["key"]: f for f in schema["fields"]}
        assert sorted(fields) == ["notes", "row3", "tags"]
        assert fields["tags"]["label"] == "标签", "the system field here is not replaced"
        assert fields["notes"]["display_mode"] == "row_badge"
        assert fields["row3"]["display_mode"] == "detail_only", "the row budget holds"
        assert schema["groups"] == [] and schema["alias_count"] == 0
        assert _rows("SELECT * FROM paper_field_values") == []
        assert _rows("SELECT * FROM field_lookup_rules") == []
        assert b.get("/api/papers").status_code == 200


# --- review round 1: backup and sync merges ---------------------------------------------------


def _field_row(key: str, **changes: Any) -> dict[str, Any]:
    """A field_definitions row as an export writes it."""
    return {
        "key": key,
        "label": key,
        "group_key": None,
        "value_type": "text",
        "allow_custom_values": 0,
        "options_json": "[]",
        "display_mode": "detail_only",
        "sortable": 0,
        "filterable": 1,
        "rule_mode": "manual",
        "source_field": "venue",
        "is_system": 0,
        "position": 1,
        "archived": 0,
        "created_at": 1.0,
        "updated_at": 1.0,
        **changes,
    }


def _value_row(paper_id: str, field_key: str, value: Any, at: float = 1.0) -> dict[str, Any]:
    return {
        "paper_id": paper_id,
        "field_key": field_key,
        "value_json": json.dumps(value),
        "updated_at": at,
    }


def _rule_row(field_key: str, kind: str, pattern: str, value: Any, **changes: Any) -> dict:
    return {
        "field_key": field_key,
        "match_kind": kind,
        "match_key_norm": pattern,
        "raw_pattern": pattern,
        "target_value_json": json.dumps(value),
        "updated_at": 1.0,
        **changes,
    }


def _options(client: TestClient, field_key: str = "tier") -> list[tuple[str, str, str]]:
    fields = client.get("/api/custom-fields/schema").json()["fields"]
    field = next(f for f in fields if f["key"] == field_key)
    return [(o["key"], o["label"], o["tone"]) for o in field["options"]]


def _fields_of(client: TestClient, paper_id: str) -> dict[str, Any]:
    return client.get(f"/api/papers/{paper_id}").json()["custom_fields"]


def test_r1_a_backup_brings_options_added_elsewhere_and_names_values_it_cannot_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        first, second = _upload(a, 500), _upload(a, 510)
        tier = next(f for f in _tier_field(a)["fields"] if f["key"] == "tier")
        a.put(f"/api/papers/{first}/fields", json={"values": {"tier": "q1"}})
        bundle = _export(a)
    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, bundle)
        renamed = [
            {**o, "label": "一区（本地）"} if o["key"] == "q1" else o for o in tier["options"]
        ]
        saved = b.put("/api/fields/tier", json={"base_version": _version(b), "options": renamed})
        assert saved.status_code == 200, saved.text
        local_options = _options(b)

    with _on(tmp_path, monkeypatch, "a") as a:
        options = [*tier["options"], {"key": "q5", "label": "五区", "tone": "warn"}]
        saved = a.put("/api/fields/tier", json={"base_version": _version(a), "options": options})
        assert saved.status_code == 200, saved.text
        a.put(f"/api/papers/{first}/fields", json={"values": {"tier": "q5"}})
        bundle = _export(a)

    def strays(tables: dict[str, Any]) -> None:  # values no copy of the field knows
        tables["paper_field_values"] += [
            _value_row(paper, "tier", "zz", at=10**10) for paper in (second, "x" * 24)
        ]
        tables["paper_field_values"].append(_value_row(second, "tier", "yy", at=10**10))

    with _on(tmp_path, monkeypatch, "b") as b:
        result = _import(b, _rewritten(bundle, strays))
        assert _options(b) == [*local_options, ("q5", "五区", "warn")], "theirs appended, ours kept"
        assert _fields_of(b, first)["tier"] == {"value": "q5", "source": "manual"}
        assert "tier" not in _fields_of(b, second)
        mismatch = [w for w in result["warnings"] if "与本地定义不符" in w]
        assert mismatch == ["字段「分区」有 2 个值与本地定义不符，已跳过"]


def test_r1_a_backup_stops_adding_groups_and_fields_at_the_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        bundle = _export(a)
    last = cf.MAX_FIELDS  # one more than fits

    def crowded(tables: dict[str, Any]) -> None:
        tables["field_groups"] = [
            {
                "key": f"g{i:02}",
                "name": f"组{i}",
                "position": i,
                "created_at": 1.0,
                "updated_at": 1.0,
            }
            for i in range(cf.MAX_GROUPS + 2)
        ]
        tables["field_definitions"] += [
            _field_row(f"f{i:02}", group_key=f"g{i % (cf.MAX_GROUPS + 2):02}") for i in range(last)
        ]
        tables["field_definitions"].append(
            _field_row(
                f"f{last}",
                value_type="single_select",
                options_json=json.dumps([{"key": "q1", "label": "一区"}]),
                rule_mode="lookup_with_override",
            )
        )
        tables["paper_field_values"] += [
            _value_row(paper, f"f{i:02}" if i < last else f"f{last}", "q1") for i in range(last + 1)
        ]
        tables["field_lookup_rules"] = [_rule_row(f"f{last}", "venue_norm", "nature", "q1")]

    with _on(tmp_path, monkeypatch, "b") as b:
        result = _import(b, _rewritten(bundle, crowded))
        schema = b.get("/api/custom-fields/schema").json()
        assert len(schema["groups"]) == cf.MAX_GROUPS
        fields = {f["key"] for f in schema["fields"] if not f["is_system"]}
        assert len(fields) == cf.MAX_FIELDS and f"f{last}" not in fields
        assert f"f{last}" not in _fields_of(b, paper)
        assert _rows("SELECT COUNT(*) FROM field_lookup_rules") == [(0,)]
        assert f"已达分组上限（{cf.MAX_GROUPS} 个），另有 2 个分组未导入" in result["warnings"]
        assert (
            f"已达字段上限（{cf.MAX_FIELDS} 个，含已归档），另有 1 个字段及其值和映射规则未导入"
            in result["warnings"]
        )
        made = b.post(
            "/api/fields",
            json={"base_version": _version(b), "label": "再一个", "value_type": "text"},
        )
        assert made.status_code == 422, "the limit holds afterwards, as it does for any library"


def test_r1_an_unedited_tags_field_takes_the_settings_of_the_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        _upload(a, 500)
        made = a.post("/api/field-groups", json={"base_version": _version(a), "name": "期刊评价"})
        group = made.json()["groups"][0]["key"]
        hidden = a.put(
            "/api/fields/tags",
            json={
                "base_version": _version(a),
                "display_mode": "detail_only",
                "filterable": False,
                "position": 7,
                "group_key": group,
            },
        )
        assert hidden.status_code == 200, hidden.text
        for key in ("f1", "f2"):
            made = a.post(
                "/api/fields",
                json={
                    "base_version": _version(a),
                    "key": key,
                    "label": key,
                    "value_type": "text",
                    "display_mode": "row_meta",
                },
            )
            assert made.status_code == 201, made.text
        bundle = _export(a)

    def modes(client: TestClient) -> dict[str, tuple[Any, ...]]:
        fields = client.get("/api/custom-fields/schema").json()["fields"]
        return {
            f["key"]: (f["display_mode"], f["filterable"], f["position"], f["group_key"])
            for f in fields
        }

    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, bundle)
        got = modes(b)
        assert got["tags"] == ("detail_only", False, 7, group)
        assert got["f1"][0] == got["f2"][0] == "row_meta", "the row budget counts their tags"

    with _on(tmp_path, monkeypatch, "c") as c:
        moved = c.put("/api/fields/tags", json={"base_version": _version(c), "position": 3})
        assert moved.status_code == 200, moved.text
        _import(c, bundle)
        got = modes(c)
        assert got["tags"] == ("row_badge", True, 3, None), "an edited tags field stays as it is"
        assert (got["f1"][0], got["f2"][0]) == ("row_meta", "detail_only")


def test_r1_a_bundle_keeps_a_tags_copy_for_older_versions_that_v4_does_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper, bare = _upload(a, 500), _upload(a, 510)
        a.put(f"/api/papers/{paper}/fields", json={"values": {"tags": ["a", "b"]}})
        payloads = {row["id"]: row["payload"] for row in _tables(_export(a))["papers"]}
        assert payloads[paper]["tags"] == ["a", "b"], "what an older xuntu reads tags from"
        assert "tags" not in payloads[bare]
        assert "tags" not in _payload(paper), "only the bundle carries the copy"
        bundle = _export(a)
    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, bundle)
        b.put(f"/api/papers/{paper}/fields", json={"values": {"tags": ["a"]}})
    with _on(tmp_path, monkeypatch, "a") as a:
        a.patch(f"/api/papers/{paper}/metadata", json={"title": "Renamed on A"})
        bundle = _export(a)  # its record is newer; its tags row is older than B's
    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, bundle)
        listed = b.get(f"/api/papers/{paper}").json()
        assert listed["title"] == "Renamed on A"
        assert listed["tags"] == ["a"], "the copy in the record does not bring 'b' back"
        assert "tags" not in _payload(paper)


def test_r1_a_field_of_another_type_brings_neither_values_nor_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        bundle = _export(a)
    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, bundle)
        made = b.post(
            "/api/fields",
            json={
                "base_version": _version(b),
                "key": "tier",
                "label": "我的备注",
                "value_type": "text",
            },
        )
        assert made.status_code == 201, made.text
        b.put(f"/api/papers/{paper}/fields", json={"values": {"tier": "my own note"}})
    with _on(tmp_path, monkeypatch, "a") as a:
        _tier_field(a)
        _put_rules(a, [{"match_kind": "venue_norm", "pattern": "Nature", "value": "q1"}])
        a.put(f"/api/papers/{paper}/fields", json={"values": {"tier": "q1"}})  # newer
        bundle = _export(a)
    with _on(tmp_path, monkeypatch, "b") as b:
        result = _import(b, bundle)
        assert _fields_of(b, paper)["tier"] == {"value": "my own note", "source": "manual"}
        assert _rows("SELECT COUNT(*) FROM field_lookup_rules") == [(0,)]
        assert "字段「我的备注」类型与本地不同，已跳过它的值和映射规则" in result["warnings"]


def test_r1_one_row_too_big_or_too_deep_does_not_stop_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        a.post(
            "/api/fields",
            json={
                "base_version": _version(a),
                "key": "notes",
                "label": "备注",
                "value_type": "text",
            },
        )
        bundle = _export(a)
    deep = "[" * 200_000 + "]" * 200_000

    def broken(tables: dict[str, Any]) -> None:
        tables["field_groups"] = [
            {"key": "g", "name": "组", "position": 10**30, "created_at": 1.0, "updated_at": 1.0},
            {"key": "h", "name": "组二", "position": 0, "created_at": 10**400, "updated_at": 1.0},
        ]
        tables["paper_field_values"] = [
            {"paper_id": paper, "field_key": "notes", "value_json": deep, "updated_at": 9.0}
        ]

    with _on(tmp_path, monkeypatch, "b") as b:
        summary = _import(b, _rewritten(bundle, broken))
        assert summary["papers_added"] == 1
        assert [p["id"] for p in b.get("/api/papers").json()] == [paper]
        assert b.get("/api/custom-fields/schema").json()["groups"] == []


def test_r1_a_backup_normalises_alias_and_rule_keys_and_drops_what_the_api_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        a.patch(f"/api/papers/{paper}/metadata", json={"venue": "IEEE TGRS"})
        _tier_field(a)
        bundle = _export(a)

    def raw(tables: dict[str, Any]) -> None:
        tables["venue_aliases"] = [
            {"alias_norm": alias, "canonical_venue": venue, "issn": issn, "updated_at": 1.0}
            for alias, venue, issn in (
                ("IEEE TGRS", "Some Journal", ""),
                ("<img src=x onerror=alert(1)>", "Journal X", ""),
                ("   ", "Journal Y", ""),
                ("Bad ISSN", "Journal Z", "12-34"),
                ("Long", "x" * 301, ""),
            )
        ]
        tables["field_lookup_rules"] = [
            _rule_row("tier", "venue_norm", "Some Journal", "q1"),
            _rule_row("tier", "issn", "0196-2892", "q2"),
            _rule_row("tier", "venue_norm", "y" * 301, "q3"),
            _rule_row("tier", "venue_norm", "!!!", "q3"),
        ]
        tables["field_groups"] = [
            {
                "key": "gdesc",
                "name": "坏说明",
                "description": "\x00\x01dd",
                "created_at": 1.0,
                "updated_at": 1.0,
            },
            {
                "key": "glong",
                "name": "长说明",
                "description": "d" * 501,
                "created_at": 1.0,
                "updated_at": 1.0,
            },
            {
                "key": "gok",
                "name": "好说明",
                "description": " 说明\n第二行 ",
                "created_at": 1.0,
                "updated_at": 1.0,
            },
        ]

    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, _rewritten(bundle, raw))
        assert _rows("SELECT alias_norm, canonical_venue FROM venue_aliases ORDER BY 1") == [
            ("ieee tgrs", "Some Journal"),
            ("img src x onerror alert 1", "Journal X"),
        ]
        assert _rows("SELECT match_kind, match_key_norm FROM field_lookup_rules ORDER BY 1") == [
            ("issn", "01962892"),
            ("venue_norm", "some journal"),
        ]
        assert _rows("SELECT key, description FROM field_groups") == [("gok", "说明\n第二行")]
        assert _fields_of(b, paper)["tier"] == {
            "value": "q1",
            "source": "rule",
            "matched_by": "venue_alias",
        }


def test_23_r1_an_empty_rule_value_is_left_out_as_the_rules_api_leaves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their table offered for 换成对方的 must be one the rules API takes whole."""
    with _on(tmp_path, monkeypatch, "a") as a:
        _upload(a, 500)
        _kw_field(a, ["Fog"])
        bundle = _export(a)

    def raw(tables: dict[str, Any]) -> None:
        tables["field_lookup_rules"] = [
            _rule_row("kw", "venue_norm", "CVPR", ["Radar"]),
            _rule_row("kw", "venue_norm", "ICCV", []),
        ]

    with _on(tmp_path, monkeypatch, "b") as b:
        _kw_field(b, ["Fog"])
        result = _import(b, _rewritten(bundle, raw))
        [conflict] = result["rule_conflicts"]
        assert [rule["pattern"] for rule in conflict["rules"]] == ["CVPR"]
        taken = b.put(
            "/api/fields/kw/lookup-rules",
            json={
                "base_version": result["rules_version"],
                "mode": "replace",
                "rules": conflict["rules"],
            },
        )
        assert taken.status_code == 200, taken.text


# --- the rest that read paper tags ------------------------------------------------------------


def test_analytics_counts_tags_from_the_system_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": f"p{i}", "sha256": SHA} for i in range(3)])
        client.put("/api/papers/p0/fields", json={"values": {"tags": ["雷达", "海雾"]}})
        client.put("/api/papers/p1/fields", json={"values": {"tags": ["雷达"]}})
        client.patch("/api/papers/p2/metadata", json={"tags": ["雷达", "卫星"]})
        tops = client.get("/api/analytics/overview").json()["distributions"]["top_tags"]
        assert tops[0] == {"tag": "雷达", "count": 3}
        assert {row["tag"]: row["count"] for row in tops} == {"雷达": 3, "海雾": 1, "卫星": 1}


def test_a_refreshed_web_page_keeps_its_field_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        page = client.post(
            "/api/web/import-content",
            json={"content": "<article><h1>W</h1><p>v1</p></article>", "format": "html"},
        ).json()["id"]
        client.put(f"/api/papers/{page}/fields", json={"values": {"tags": ["保留"]}})
        plugin = get_format_plugin("html")
        assert plugin is not None
        snapshot = plugin.parse_text("<article><h1>W</h1><p>v2</p></article>", origin_url="")
        fresh = web_papers._store_web_snapshot(
            data_root=main.DATA,
            connect=main.connect,
            snapshot=snapshot,
            fmt=plugin.id,
            replace_paper_id=page,
        )
        assert fresh["id"] != page
        assert client.get(f"/api/papers/{fresh['id']}").json()["tags"] == ["保留"]
        assert _tag_row(page) is None


# --- review round 2 ---------------------------------------------------------------------------


def test_r2_a_backup_leaves_out_field_rows_the_api_refuses_and_rule_tables_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        _upload(a, 500)
        bundle = _export(a)
    option = json.dumps([{"key": "q1", "label": "一区", "order": 0, "tone": "neutral"}])

    def crafted(tables: dict[str, Any]) -> None:
        tables["field_groups"] = [
            {"key": "gneg", "name": "负", "position": -5, "created_at": 1.0, "updated_at": 1.0}
        ]
        tables["field_definitions"] = [
            _field_row("fsort", sortable=1),
            _field_row("fopt", options_json=option),
            _field_row("fsrc", source_field="bogus"),
            _field_row("fneg", position=-10),
            _field_row("ftop", position=10**6),
            _field_row("ok_text"),
            _field_row(
                "tier2",
                value_type="single_select",
                options_json=option,
                rule_mode="lookup_with_override",
            ),
        ]
        tables["field_lookup_rules"] = [
            _rule_row("tier2", "venue_norm", f"Journal {i}", "q1") for i in range(3)
        ]

    monkeypatch.setattr(cf, "MAX_RULES", 2)
    with _on(tmp_path, monkeypatch, "b") as b:
        result = _import(b, _rewritten(bundle, crafted))
        schema = b.get("/api/custom-fields/schema").json()
        keys = {field["key"] for field in schema["fields"]}
        assert {"ok_text", "tier2"} <= keys
        assert not {"fsort", "fopt", "fsrc", "fneg", "ftop"} & keys
        assert schema["groups"] == []
        assert _rows("SELECT COUNT(*) FROM field_lookup_rules") == [(0,)]
        assert "字段「tier2」的映射规则超过 2 条，未导入" in result["warnings"]


# --- review round 2: rows as sent, options added later, what an import counts ------------------


KW = {
    "key": "kw",
    "label": "关键词",
    "value_type": "multi_select",
    "allow_custom_values": True,
    "rule_mode": "lookup_with_override",
}


def _kw_rows() -> list[tuple[Any, ...]]:
    return _rows(
        "SELECT 'value', value_json, updated_at FROM paper_field_values WHERE field_key = 'kw' "
        "UNION ALL SELECT 'rule', target_value_json, updated_at FROM field_lookup_rules "
        "WHERE field_key = 'kw' ORDER BY 1"
    )


def _kw_field(client: TestClient, rule_value: list[str], **extra: Any) -> None:
    made = client.post("/api/fields", json={"base_version": _version(client), **KW, **extra})
    assert made.status_code == 201, made.text
    rule = {"match_kind": "venue_norm", "pattern": "CVPR", "value": rule_value}
    saved = client.put(
        "/api/fields/kw/lookup-rules",
        json={"base_version": _version(client), "mode": "replace", "rules": [rule]},
    )
    assert saved.status_code == 200, saved.text


def test_r3_a_backup_stores_field_rows_in_the_form_this_side_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        _kw_field(a, ["Fog", "Radar"])
        a.put(f"/api/papers/{paper}/fields", json={"values": {"kw": ["Fog", "Radar"]}})
        bundle = _export(a)
    columns = {"paper_field_values": "value_json", "field_lookup_rules": "target_value_json"}

    def compact(tables: dict[str, Any]) -> None:  # as another writer may encode them
        for name, column in columns.items():
            for row in tables[name]:
                if row["field_key"] == "kw":
                    row[column] = json.dumps(json.loads(row[column]), separators=(",", ":"))

    sent = _rewritten(bundle, compact)
    with _on(tmp_path, monkeypatch, "b") as b:
        _import(b, sent)
        stored = [(kind, raw) for kind, raw, _ in _kw_rows()]
        assert stored == [("rule", '["Fog", "Radar"]'), ("value", '["Fog", "Radar"]')]


def test_r2_an_option_one_side_added_makes_both_sides_store_its_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        _kw_field(a, ["Fog"])
        a.put(f"/api/papers/{paper}/fields", json={"values": {"kw": ["Fog", "Radar"]}})
        from_a = _export(a)
    with _on(tmp_path, monkeypatch, "b") as b:
        _kw_field(b, ["fog"], options=[{"key": "fog", "label": "Fog"}])
        summary = _import(b, from_a)
        assert summary["rule_conflicts"] == []
        in_b = _kw_rows()
        assert [raw for _, raw, _ in in_b] == ['["fog"]', '["fog", "Radar"]']
        from_b = _export(b)
    with _on(tmp_path, monkeypatch, "a") as a:
        for _ in range(2):
            summary = _import(a, from_b)
            assert summary["rule_conflicts"] == []
        assert [raw for _, raw, _ in _kw_rows()] == ['["fog"]', '["fog", "Radar"]']
        assert _kw_rows()[1] == in_b[1], "the value row is the same on both sides, stamp and all"


def test_r2_an_import_counts_the_field_rows_it_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        made = a.post(
            "/api/fields",
            json={
                "base_version": _version(a),
                "key": "notes",
                "label": "备注",
                "value_type": "text",
            },
        )
        assert made.status_code == 201, made.text
        a.put(f"/api/papers/{paper}/fields", json={"values": {"notes": "v1"}})
        first = _export(a)
        a.put(f"/api/papers/{paper}/fields", json={"values": {"notes": "v2"}})
        edited = _export(a)
        a.put(f"/api/papers/{paper}/fields", json={"reset": ["notes"]})
        reset = _export(a)
    with _on(tmp_path, monkeypatch, "b") as b:
        assert _import(b, first)["custom_fields_updated"] > 0
        assert _import(b, first)["custom_fields_updated"] == 0, "nothing new the second time"
        for bundle in (edited, reset):
            summary = _import(b, bundle)
            assert (summary["papers_updated"], summary["custom_fields_updated"]) == (0, 1)
        assert "notes" not in _fields_of(b, paper)


# --- review round 3 ---------------------------------------------------------------------------


def test_r3_an_open_and_a_closed_copy_of_a_field_converge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Home types 'Fog' into an open field; the laptop's copy is closed with the option Fog."""
    with _on(tmp_path, monkeypatch, "a") as a:
        paper = _upload(a, 500)
        _kw_field(a, ["Fog"])
        a.put(f"/api/papers/{paper}/fields", json={"values": {"kw": ["Fog"]}})
        from_a = _export(a)
    closed = {"options": [{"key": "fog", "label": "Fog"}], "allow_custom_values": False}
    with _on(tmp_path, monkeypatch, "b") as b:
        _kw_field(b, ["fog"], **closed)
        _import(b, from_a)
        in_b = _kw_rows()
        assert [raw for _, raw, _ in in_b] == ['["fog"]', '["fog"]'], "never the label as typed"
        from_b = _export(b)
    with _on(tmp_path, monkeypatch, "a") as a:
        _import(a, from_b)
        rows = _kw_rows()
        assert [raw for _, raw, _ in rows] == ['["fog"]', '["fog"]']
        # Each side keeps its own rule table; the value row is the same, bytes and stamp.
        assert rows[1] == in_b[1], "same value row on both sides"
        assert _import(a, from_b)["custom_fields_updated"] == 0


def test_r3_backup_merge_keeps_the_alias_limit_and_tags_positions_in_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "a") as a:
        _upload(a, 500)
        bundle = _export(a)

    def crafted(tables: dict[str, Any]) -> None:
        tables["venue_aliases"] = [
            {"alias_norm": f"j{i}", "canonical_venue": f"Journal {i}", "issn": "", "updated_at": 1.0}
            for i in range(5)
        ]
        tags = next(row for row in tables["field_definitions"] if row["key"] == "tags")
        tags["position"] = -7
        tags["display_mode"] = "detail_only"

    monkeypatch.setattr(cf, "MAX_ALIASES", 3)
    with _on(tmp_path, monkeypatch, "b") as b:
        result = _import(b, _rewritten(bundle, crafted))
        assert _rows("SELECT COUNT(*) FROM venue_aliases") == [(3,)]
        assert "已达期刊别名上限（3 条），另有 2 条别名未导入" in result["warnings"]
        tags = next(f for f in b.get("/api/custom-fields/schema").json()["fields"] if f["key"] == "tags")
        assert (tags["display_mode"], tags["position"]) == ("detail_only", 0)
