"""Custom fields (issue #20): schema v4, field CRUD, lookup rules, share packs and projection."""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core.schema_migrations import LATEST_SCHEMA_VERSION, clean_tags, run_schema_migrations
from xuntu.library import custom_fields as cf


def _on(root: Path, monkeypatch: pytest.MonkeyPatch, name: str = "a") -> TestClient:
    library = root / name / "library"
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA", root / name / "data")
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    return TestClient(main.app)


def _add_papers(rows: list[dict[str, Any]]) -> None:
    with closing(main.connect()) as db, db:
        db.executemany(
            "INSERT INTO papers VALUES (?, ?)",
            [
                (
                    row["id"],
                    json.dumps(
                        {"created_at": 1.0, "title": f"Title {row['id']}", **row},
                        ensure_ascii=False,
                    ),
                )
                for row in rows
            ],
        )


def _value_rows(field_key: str | None = None) -> list[tuple[Any, ...]]:
    with closing(main.connect()) as db:
        rows = db.execute(
            "SELECT paper_id, field_key, value_json FROM paper_field_values ORDER BY 1, 2"
        ).fetchall()
    return [tuple(r) for r in rows if field_key is None or r[1] == field_key]


def _version(client: TestClient) -> int:
    return int(client.get("/api/custom-fields/schema").json()["version"])


def _projection(client: TestClient, field_key: str) -> dict[str, Any]:
    return {p["id"]: p["custom_fields"].get(field_key) for p in client.get("/api/papers").json()}


def _tier_field(client: TestClient, *, group_key: str | None = None) -> dict[str, Any]:
    response = client.post(
        "/api/fields",
        json={
            "base_version": _version(client),
            "key": "tier",
            "label": "分区",
            "group_key": group_key,
            "value_type": "single_select",
            "options": [
                {"key": "q1", "label": "一区", "tone": "ok"},
                {"key": "q2", "label": "二区", "tone": "info"},
                {"key": "q3", "label": "三区"},
                {"key": "q4", "label": "四区", "tone": "warn"},
            ],
            "display_mode": "row_meta",
            "sortable": True,
            "rule_mode": "lookup_with_override",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


# --- pure helpers -----------------------------------------------------------------------------


def test_normalisation_examples() -> None:
    assert cf.normalize_issn("0034-425x") == "0034425X"
    assert cf.normalize_issn("ISSN 0098-3004") == "00983004"
    assert cf.normalize_issn("12-34") is None
    assert cf.normalize_issn("0034-42X5") is None
    assert cf.normalize_issns("1234-5678, 8765-4321;bad / 1234-5678") == ["12345678", "87654321"]
    assert cf.normalize_issns(["0034-425x", None, "0034425X"]) == ["0034425X"]
    assert cf.normalize_issns(None) == []
    assert cf.normalize_venue("Computers &amp; Geosciences") == "computers and geosciences"
    assert cf.normalize_venue("Computers &amp;amp; Geosciences") == "computers and geosciences"
    assert cf.normalize_venue("CVPR 2024") == "cvpr"
    assert cf.normalize_venue("Remote Sensing of Environment") == "remote sensing of environment"
    assert cf.normalize_venue("IEEE Trans. Geosci. Remote Sens.") == (
        "ieee trans geosci remote sens"
    )
    assert cf.normalize_venue("The Geo‐science Letters") == cf.normalize_venue(
        "Geo-science Letters"
    )
    assert cf.normalize_venue("ＣＶＰＲ　2023 2024") == "cvpr"
    assert cf.normalize_venue(None) == "" == cf.normalize_venue("  ")


def test_validate_value_by_type() -> None:
    single = {
        "key": "tier",
        "label": "分区",
        "value_type": "single_select",
        "allow_custom_values": True,
        "options": [{"key": "q1", "label": "一区", "order": 0, "tone": "ok"}],
    }
    assert cf.validate_value(single, "q1") == "q1"
    assert cf.validate_value(single, "一区") == "q1"
    assert cf.validate_value(single, None) is None
    with pytest.raises(cf.HTTPException) as caught:
        cf.validate_value(single, "五区")  # allow_custom_values is ignored for single_select
    assert caught.value.status_code == 422
    closed = {**single, "value_type": "multi_select", "allow_custom_values": False}
    assert cf.validate_value(closed, [" 一区 ", "q1"]) == ["q1"]
    with pytest.raises(cf.HTTPException):
        cf.validate_value(closed, ["x"])
    open_multi = {**closed, "allow_custom_values": True}
    assert cf.validate_value(open_multi, ["a", "b", "a"]) == ["a", "b"]
    with pytest.raises(cf.HTTPException):
        cf.validate_value(open_multi, ["x" * 81])
    with pytest.raises(cf.HTTPException):
        cf.validate_value(open_multi, [str(i) for i in range(51)])
    text = {"key": "n", "label": "备注", "value_type": "text", "options": []}
    assert cf.validate_value(text, " <b>x</b>\n\ty ") == "<b>x</b>\n\ty"
    bad: Any
    for bad in ("", "   ", "a\x07b", "x" * 2001, 5):
        with pytest.raises(cf.HTTPException):
            cf.validate_value(text, bad)
    number = {"key": "s", "label": "分数", "value_type": "number", "options": []}
    assert cf.validate_value(number, 3) == 3
    assert cf.validate_value(number, " 2.5 ") == 2.5
    for bad in (True, "abc", float("nan"), float("inf"), [1]):
        with pytest.raises(cf.HTTPException):
            cf.validate_value(number, bad)


def test_resolution_order_and_display_helpers() -> None:
    tier = {
        "key": "tier",
        "label": "分区",
        "value_type": "single_select",
        "rule_mode": "lookup_with_override",
        "archived": False,
        "options": [
            {"key": "q1", "label": "一区", "order": 0, "tone": "ok"},
            {"key": "q2", "label": "二区", "order": 1, "tone": "ok"},
        ],
    }
    tags = {"key": "tags", "label": "标签", "value_type": "multi_select", "rule_mode": "manual"}
    old = {**tier, "key": "old", "archived": True}
    rules = {
        "tier": {("issn", "0034425X"): "q1", ("venue_norm", "cvpr"): "q2"},
        "old": {("venue_norm", "cvpr"): "q1"},
    }
    aliases = {"ieee tgrs": {"canonical_venue": "CVPR", "issn": ""}}
    papers: list[dict[str, Any]] = [
        {"id": "a", "venue": "Whatever", "issn": ["1111-1111", "0034-425x"]},
        {"id": "b", "venue": "CVPR 2024", "issn": []},
        {"id": "c", "venue": "IEEE TGRS"},
        {"id": "d", "venue": "CVPR"},
        {"id": "e", "venue": "CVPR"},
        {"id": "f", "venue": "Nowhere"},
    ]
    manual = {("d", "tier"): '"q1"', ("e", "tier"): "null", ("a", "tags"): '["x", "y"]'}
    out = cf.resolve_paper_fields(papers, [tags, tier, old], aliases, rules, manual)
    assert out["a"]["tier"] == {"value": "q1", "source": "rule", "matched_by": "issn"}
    assert out["b"]["tier"] == {"value": "q2", "source": "rule", "matched_by": "venue_exact"}
    assert out["c"]["tier"] == {"value": "q2", "source": "rule", "matched_by": "venue_alias"}
    assert out["d"]["tier"] == {"value": "q1", "source": "manual"}
    assert out["e"]["tier"] == {"value": None, "source": "manual_clear"}
    assert out["f"] == {}
    assert "old" not in out["b"]
    assert cf.paper_tags(out["a"]) == ["x", "y"] and cf.paper_tags(out["f"]) == []
    assert cf.field_display_text(tier, "q2") == "二区"
    assert cf.field_display_text(tags, ["x", "y"]) == "x y"
    assert cf.field_display_text({"value_type": "number"}, 3.0) == "3"
    assert cf.search_text(out["a"], [tags, tier]) == "x y 一区"


def test_rule_csv_accepts_bom_and_chinese_headers() -> None:
    tier = {
        "key": "tier",
        "label": "分区",
        "value_type": "single_select",
        "options": [{"key": "q1", "label": "一区", "order": 0, "tone": "ok"}],
    }
    text = "\ufeff刊名,ISSN,eISSN,分区\nRemote Sensing,0034-425X,1879-0704,一区\n,,,一区\nX,12,,q1\nY,,,五区\n"
    rules, invalid = cf.parse_rules(tier, None, text)
    assert rules == {
        ("issn", "0034425X"): ("0034-425X", "q1"),
        ("issn", "18790704"): ("1879-0704", "q1"),
        ("venue_norm", "remote sensing"): ("Remote Sensing", "q1"),
    }
    assert [row["line"] for row in invalid] == [3, 4, 5]
    _, invalid = cf.parse_rules(tier, None, "venue\nA\n")
    assert invalid and invalid[0]["line"] == 1


# --- S1: migration ------------------------------------------------------------------------------


def test_s1_v3_library_moves_payload_tags_into_the_system_field(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "v3.sqlite3")) as db:
        db.executescript(
            """
            CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL);
            INSERT INTO schema_migrations VALUES (1, 'v1_baseline_ledger', 1.0),
                (2, 'v2_indexes_and_compatibility', 2.0), (3, 'v3_reading_positions', 3.0);
            CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT,
                source TEXT NOT NULL, source_id TEXT);
            INSERT INTO collections VALUES ('c1', 'A', NULL, 'local', NULL),
                ('c2', 'B', 'c1', 'local', NULL), ('c3', 'Z', NULL, 'zotero', 's');
            CREATE TABLE paper_verdicts (paper_id TEXT PRIMARY KEY, verdict TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL);
            PRAGMA user_version = 3;
            """
        )
        expected: dict[str, list[str]] = {}
        for i in range(50):
            payload: dict[str, Any] = {"id": f"p{i}", "title": f"T{i}", "updated_at": 100.0 + i}
            if i % 10 == 9:
                pass  # no tags key at all
            elif i % 10 == 8:
                payload["tags"] = ["", "  "]
            else:
                payload["tags"] = [
                    "Zotero-Auto",
                    f"manual-{i % 7}",
                    "",
                    "  ",
                    f"manual-{i % 7}",
                    " Zotero-Auto ",
                    f"Bad\x07Tag{i % 3}",
                ]
                expected[f"p{i}"] = ["Zotero-Auto", f"manual-{i % 7}", f"BadTag{i % 3}"]
            db.execute("INSERT INTO papers VALUES (?, ?)", (payload["id"], json.dumps(payload)))
        db.executemany(
            "INSERT INTO paper_verdicts VALUES (?, 'good', '', 1.0)", [(f"p{i}",) for i in range(5)]
        )
        db.commit()

        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert db.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
        # 4 (custom fields) and every later migration ran.
        assert [r[0] for r in db.execute("SELECT version FROM schema_migrations ORDER BY 1")] == [
            *range(1, LATEST_SCHEMA_VERSION + 1)
        ]
        system = db.execute(
            "SELECT value_type, allow_custom_values, is_system, display_mode FROM "
            "field_definitions WHERE key = 'tags'"
        ).fetchone()
        assert system == ("multi_select", 1, 1, "row_badge")
        stored = {
            pid: json.loads(raw)
            for pid, raw in db.execute(
                "SELECT paper_id, value_json FROM paper_field_values WHERE field_key = 'tags'"
            )
        }
        assert stored == expected
        assert all(len(tags) == len(set(tags)) for tags in stored.values())
        for pid, raw in db.execute("SELECT id, payload FROM papers"):
            payload = json.loads(raw)
            assert "tags" not in payload
            assert payload["updated_at"] == 100.0 + int(pid[1:])
        assert db.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM paper_verdicts").fetchone()[0] == 5

        snapshot = (
            db.execute("SELECT * FROM paper_field_values ORDER BY paper_id").fetchall(),
            db.execute("SELECT * FROM papers ORDER BY id").fetchall(),
            db.execute("SELECT * FROM schema_migrations").fetchall(),
        )
        assert run_schema_migrations(db) == LATEST_SCHEMA_VERSION
        assert snapshot == (
            db.execute("SELECT * FROM paper_field_values ORDER BY paper_id").fetchall(),
            db.execute("SELECT * FROM papers ORDER BY id").fetchall(),
            db.execute("SELECT * FROM schema_migrations").fetchall(),
        )

        # Absorbing later payload tags unions with the stored row (an explicit clear counts as []).
        db.execute("UPDATE paper_field_values SET value_json = 'null' WHERE paper_id = 'p1'")
        db.execute(
            "UPDATE papers SET payload = ? WHERE id IN ('p0', 'p1')",
            (json.dumps({"tags": ["new", "Zotero-Auto"]}),),
        )
        assert cf.migrate_payload_tags(db) == 2
        assert cf.migrate_payload_tags(db) == 0
        rows = dict(db.execute("SELECT paper_id, value_json FROM paper_field_values"))
        assert json.loads(rows["p0"]) == [*expected["p0"], "new"]
        assert json.loads(rows["p1"]) == ["new", "Zotero-Auto"]


def test_absorb_and_set_paper_tags(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "x.sqlite3")) as db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        run_schema_migrations(db)
        paper = {"id": "p", "tags": ["a", " b ", "a"]}
        cf.absorb_paper_tags(db, paper)
        assert paper == {"id": "p"}
        cf.absorb_paper_tags(db, {"id": "p", "tags": ["c", "a"]})
        assert cf.project_papers(db, [{"id": "p"}])["p"]["tags"]["value"] == ["a", "b", "c"]
        assert cf.set_paper_tags(db, "p", ["z", " z", ""]) == ["z"]
        assert cf.paper_tags(cf.project_papers(db, [{"id": "p"}])["p"]) == ["z"]
        assert cf.set_paper_tags(db, "p", []) == []
        # An explicit empty list, newer than the tags it replaced, so a merge cannot bring them back.
        assert db.execute("SELECT value_json FROM paper_field_values").fetchall() == [("[]",)]
        assert cf.project_papers(db, [{"id": "p"}]) == {
            "p": {"tags": {"value": [], "source": "manual"}}
        }
        before = cf.current_version(db)
        cf.bump_version(db)
        assert cf.current_version(db) == before + 1
    with closing(sqlite3.connect(tmp_path / "empty.sqlite3")) as db:
        assert cf.project_papers(db, [{"id": "p"}]) == {"p": {}}
        assert cf.load_projection_inputs(db) == ([], {}, {}, {})


# --- S2: groups and fields ----------------------------------------------------------------------


def test_s2_groups_fields_and_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch) as client:
        schema = client.get("/api/custom-fields/schema").json()
        assert [f["key"] for f in schema["fields"]] == ["tags"]
        assert schema["fields"][0]["is_system"] is True
        assert schema["limits"] == {
            "max_fields": 50,
            "max_groups": 15,
            "max_row_fields": 2,
            "max_rules": 50000,
            "max_upload_bytes": 10 * 1024 * 1024,
            "max_batch": 200,
        }
        version = schema["version"]
        made = client.post(
            "/api/field-groups",
            json={"base_version": version, "key": "journal", "name": "期刊评价"},
        )
        assert made.status_code == 201
        assert made.json()["version"] == version + 1
        stale = client.post("/api/field-groups", json={"base_version": version, "name": "实验信息"})
        assert stale.status_code == 409
        assert "刷新" in stale.json()["detail"]
        made = client.post(
            "/api/field-groups",
            json={"base_version": _version(client), "name": "实验信息", "collapsed_default": True},
        )
        exp = next(g["key"] for g in made.json()["groups"] if g["name"] == "实验信息")
        assert re.fullmatch(r"g_[0-9a-f]{8}", exp)
        dup = client.post(
            "/api/field-groups", json={"base_version": _version(client), "name": "期刊评价"}
        )
        assert dup.status_code == 409

        _tier_field(client, group_key="journal")  # row_meta: tags + tier = 2 row fields
        for body in (
            {
                "key": "topics",
                "label": "主题",
                "value_type": "multi_select",
                "group_key": exp,
                "allow_custom_values": True,
            },
            {"key": "notes", "label": "实验备注", "value_type": "text", "group_key": exp},
            {"label": "样本量", "value_type": "number", "group_key": exp, "sortable": True},
        ):
            response = client.post("/api/fields", json={"base_version": _version(client), **body})
            assert response.status_code == 201, response.text
        schema = response.json()
        auto = next(f["key"] for f in schema["fields"] if f["label"] == "样本量")
        assert re.fullmatch(r"f_[0-9a-f]{8}", auto)
        third = client.put(
            "/api/fields/notes",
            json={"base_version": _version(client), "display_mode": "row_badge"},
        )
        assert third.status_code == 422 and "2 个字段" in third.json()["detail"]
        third = client.post(
            "/api/fields",
            json={
                "base_version": _version(client),
                "label": "x",
                "value_type": "text",
                "display_mode": "row_meta",
            },
        )
        assert third.status_code == 422
        assert (
            client.post(
                "/api/fields",
                json={
                    "base_version": _version(client),
                    "label": "x",
                    "value_type": "text",
                    "sortable": True,
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/fields",
                json={
                    "base_version": _version(client),
                    "key": "notes",
                    "label": "x",
                    "value_type": "text",
                },
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/fields",
                json={
                    "base_version": _version(client),
                    "label": "x",
                    "value_type": "text",
                    "group_key": "missing",
                },
            ).status_code
            == 422
        )

        # rename, reorder, collapse, archive
        assert (
            client.put(
                "/api/field-groups/journal",
                json={
                    "base_version": _version(client),
                    "name": "期刊分级",
                    "position": 5,
                    "collapsed_default": True,
                },
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/field-groups/{exp}", json={"base_version": _version(client), "position": 0}
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/fields/notes",
                json={"base_version": _version(client), "label": "备注", "position": 0},
            ).status_code
            == 200
        )
        archived = client.put(
            "/api/fields/tier", json={"base_version": _version(client), "archived": True}
        )
        assert archived.status_code == 200
        # The archived tier no longer counts, so notes may now show in the row.
        assert (
            client.put(
                "/api/fields/notes",
                json={"base_version": _version(client), "display_mode": "row_badge"},
            ).status_code
            == 200
        )
        unarchive = client.put(
            "/api/fields/tier", json={"base_version": _version(client), "archived": False}
        )
        assert unarchive.status_code == 422
        schema = client.get("/api/custom-fields/schema").json()
        assert [(g["key"], g["name"], g["collapsed_default"]) for g in schema["groups"]] == [
            (exp, "实验信息", True),
            ("journal", "期刊分级", True),
        ]
        fields = {f["key"]: f for f in schema["fields"]}
        assert [f["key"] for f in schema["fields"]][0] == "notes"
        assert fields["notes"]["label"] == "备注"
        assert fields["tier"]["archived"] is True
        assert [o["label"] for o in fields["tier"]["options"]] == ["一区", "二区", "三区", "四区"]
        assert fields["tier"]["group_key"] == "journal"

        # the system field only changes how it is shown
        assert (
            client.put(
                "/api/fields/tags", json={"base_version": _version(client), "label": "Tags"}
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/fields/tags",
                json={
                    "base_version": _version(client),
                    "label": "标签",
                    "display_mode": "detail_only",
                },
            ).status_code
            == 200
        )
        assert client.delete(f"/api/fields/tags?base_version={_version(client)}").status_code == 409

        # deleting a group keeps its fields, ungrouped
        gone = client.delete(f"/api/field-groups/{exp}?base_version={_version(client)}").json()
        assert exp not in {g["key"] for g in gone["groups"]}
        assert {f["key"]: f["group_key"] for f in gone["fields"]}["topics"] is None

        # limits: 15 groups, 50 non-system fields
        groups = len(gone["groups"])
        for i in range(15 - groups):
            assert (
                client.post(
                    "/api/field-groups", json={"base_version": _version(client), "name": f"G{i}"}
                ).status_code
                == 201
            )
        over = client.post(
            "/api/field-groups", json={"base_version": _version(client), "name": "G+"}
        )
        assert over.status_code == 422
        count = len([f for f in gone["fields"] if not f["is_system"]])
        for i in range(50 - count):
            assert (
                client.post(
                    "/api/fields",
                    json={"base_version": _version(client), "label": f"F{i}", "value_type": "text"},
                ).status_code
                == 201
            )
        over = client.post(
            "/api/fields",
            json={"base_version": _version(client), "label": "F+", "value_type": "text"},
        )
        assert over.status_code == 422


def test_field_delete_and_option_removal_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "CVPR"}])
        _tier_field(client)
        client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "mode": "replace",
                "rules": [{"match_kind": "venue_norm", "pattern": "CVPR", "value": "一区"}],
            },
        )
        assert (
            client.put("/api/papers/p1/fields", json={"values": {"tier": "q2"}}).status_code == 200
        )
        options = [
            {"key": "q3", "label": "三区"},
            {"key": "q4", "label": "四区"},
        ]
        blocked = client.put(
            "/api/fields/tier", json={"base_version": _version(client), "options": options}
        )
        assert blocked.status_code == 409 and "一区" in blocked.json()["detail"]
        kept = client.put(
            "/api/fields/tier",
            json={
                "base_version": _version(client),
                "options": [{"key": "q1", "label": "一区"}, {"key": "q2", "label": "第二区"}],
            },
        )
        assert kept.status_code == 200
        tier = next(f for f in kept.json()["fields"] if f["key"] == "tier")
        assert tier["rule_count"] == 1 and tier["value_count"] == 1
        assert client.delete(f"/api/fields/tier?base_version={_version(client)}").status_code == 200
        assert _value_rows("tier") == []
        with closing(main.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM field_lookup_rules").fetchone()[0] == 0


# --- S3: rules, aliases, overrides --------------------------------------------------------------

GOLDEN_RULES = [
    ("0034-425X", "1879-0704", "Remote Sensing of Environment", "一区"),
    ("0098-3004", "", "Computers & Geosciences", "二区"),
    ("", "", "Geo-science Letters", "三区"),
    ("", "", "CVPR", "一区"),
    ("0196-2892", "", "IEEE Transactions on Geoscience and Remote Sensing", "一区"),
]
FILLER = 95
GOLDEN_PAPERS: list[dict[str, Any]] = [
    {"id": "rse", "venue": "Remote Sensing of Environment"},
    {"id": "cg", "venue": "Computers &amp; Geosciences"},
    {"id": "issn_lower", "venue": "Rem. Sens. Environ.", "issn": ["0034-425x"]},
    {"id": "two_issn", "venue": "Some Journal", "issn": ["1111-1111", "0098-3004"]},
    {"id": "hyphen", "venue": "Geo‐science Letters"},
    {"id": "cvpr", "venue": "CVPR 2024"},
    {"id": "tgrs", "venue": "IEEE TGRS"},
    {"id": "none", "venue": "Unknown Journal of Stuff", "issn": ["2222-2222"]},
    {"id": "empty", "venue": ""},
]
LABEL_KEY = {"一区": "q1", "二区": "q2", "三区": "q3", "四区": "q4"}


def _rule_csv() -> str:
    lines = ["ISSN,eISSN,Venue,Value"]
    lines += [",".join(f'"{cell}"' for cell in row) for row in GOLDEN_RULES]
    labels = list(LABEL_KEY)
    lines += [f"{5000 + i}-{i:04d},,Filler Journal {i},{labels[i % 4]}" for i in range(FILLER)]
    return "\n".join(lines) + "\n"


def _s3_papers() -> list[dict[str, Any]]:
    filler = [
        {"id": f"f{i}", "venue": f"Filler Journal {i}"}
        if i % 2
        else {"id": f"f{i}", "venue": f"FJ{i}", "issn": f"{5000 + i}-{i:04d}"}
        for i in range(26)
    ]
    return GOLDEN_PAPERS + filler


def test_s3_lookup_rules_aliases_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    papers = _s3_papers()
    assert len(papers) == 35 and len(_rule_csv().splitlines()) == 101
    with _on(tmp_path, monkeypatch) as client:
        _add_papers(papers)
        _tier_field(client)
        preview = client.post(
            "/api/fields/tier/lookup-rules/preview", json={"mode": "replace", "csv": _rule_csv()}
        ).json()
        assert preview["total_papers"] == 35
        assert preview["invalid"] == []
        assert preview["rule_count"] == 9 + 2 * FILLER
        assert {u["venue"] for u in preview["unmatched"]} == {
            "IEEE TGRS",
            "Unknown Journal of Stuff",
        }
        none_row = next(u for u in preview["unmatched"] if u["venue"] == "Unknown Journal of Stuff")
        assert none_row == {"venue": "Unknown Journal of Stuff", "count": 1, "issn": ["22222222"]}
        assert preview["matched"] == preview["changed"] == 32
        assert preview["manual_skipped"] == 0

        saved = client.put(
            "/api/fields/tier/lookup-rules",
            json={"base_version": _version(client), "mode": "replace", "csv": _rule_csv()},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["count"] == preview["rule_count"]
        projected = _projection(client, "tier")
        assert sum(1 for v in projected.values() if v and v["source"] == "rule") == 32
        assert projected["rse"] == {"value": "q1", "source": "rule", "matched_by": "venue_exact"}
        assert projected["cg"] == {"value": "q2", "source": "rule", "matched_by": "venue_exact"}
        assert projected["issn_lower"] == {"value": "q1", "source": "rule", "matched_by": "issn"}
        assert projected["two_issn"] == {"value": "q2", "source": "rule", "matched_by": "issn"}
        assert projected["hyphen"]["matched_by"] == "venue_exact"
        assert projected["hyphen"]["value"] == "q3"
        assert projected["cvpr"] == {"value": "q1", "source": "rule", "matched_by": "venue_exact"}
        assert (
            projected["tgrs"] is None and projected["none"] is None and projected["empty"] is None
        )
        assert projected["f0"]["matched_by"] == "issn" and projected["f1"]["matched_by"] == (
            "venue_exact"
        )
        current = client.post("/api/fields/tier/lookup-rules/preview", json={}).json()
        assert (current["matched"], current["changed"]) == (32, 0)
        listed = client.get("/api/fields/tier/lookup-rules").json()
        assert listed["count"] == preview["rule_count"]
        assert {
            "match_kind": "venue_norm",
            "match_key_norm": "computers and geosciences",
            "pattern": "Computers & Geosciences",
            "value": "q2",
        } in listed["rules"]

        # alias: visible immediately, no recompute
        alias = client.put(
            "/api/venue-aliases",
            json={
                "base_version": _version(client),
                "aliases": [
                    {
                        "alias": "IEEE TGRS",
                        "canonical_venue": "IEEE Transactions on Geoscience and Remote Sensing",
                        "issn": "0196-2892",
                    }
                ],
            },
        )
        assert alias.status_code == 200 and alias.json()["count"] == 1
        assert _projection(client, "tier")["tgrs"] == {
            "value": "q1",
            "source": "rule",
            "matched_by": "venue_alias",
        }
        assert client.get("/api/venue-aliases").json()["aliases"][0]["alias_norm"] == "ieee tgrs"
        assert _value_rows() == []

        # manual override + explicit clear
        override = client.put("/api/papers/rse/fields", json={"values": {"tier": "四区"}}).json()
        assert override["custom_fields"]["tier"] == {"value": "q4", "source": "manual"}
        cleared = client.put("/api/papers/cvpr/fields", json={"values": {"tier": None}}).json()
        assert cleared["custom_fields"]["tier"] == {"value": None, "source": "manual_clear"}

        # modify the rule table: RSE and CVPR change, but edited papers keep their values
        upsert = {
            "base_version": _version(client),
            "mode": "upsert",
            "rules": [
                {
                    "match_kind": "venue_norm",
                    "pattern": "Remote Sensing of Environment",
                    "value": "q2",
                },
                {"match_kind": "issn", "pattern": "0034-425X", "value": "q2"},
                {"match_kind": "venue_norm", "pattern": "CVPR", "value": "q3"},
            ],
        }
        preview = client.post(
            "/api/fields/tier/lookup-rules/preview",
            json={k: v for k, v in upsert.items() if k != "base_version"},
        ).json()
        assert preview["manual_skipped"] == 2 and preview["changed"] == 1
        assert client.put("/api/fields/tier/lookup-rules", json=upsert).status_code == 200
        projected = _projection(client, "tier")
        assert projected["rse"] == {"value": "q4", "source": "manual"}
        assert projected["cvpr"] == {"value": None, "source": "manual_clear"}
        assert projected["issn_lower"] == {"value": "q2", "source": "rule", "matched_by": "issn"}

        reset = client.put("/api/papers/rse/fields", json={"reset": ["tier"]}).json()
        assert reset["custom_fields"]["tier"] == {
            "value": "q2",
            "source": "rule",
            "matched_by": "venue_exact",
        }
        assert dict((row[0], row[2]) for row in _value_rows()) == {
            "cvpr": "null",
            "rse": cf.RESET_VALUE_JSON,
        }

        # delete mode and invalid rows
        bad = client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "mode": "upsert",
                "rules": [
                    {"match_kind": "issn", "pattern": "12", "value": "q1"},
                    {"match_kind": "venue_norm", "pattern": "X", "value": "九区"},
                ],
            },
        )
        assert bad.status_code == 422
        assert "第 1 行" in bad.json()["detail"] and "第 2 行" in bad.json()["detail"]
        gone = client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "mode": "delete",
                "rules": [{"match_kind": "venue_norm", "pattern": "cvpr 2024", "value": None}],
            },
        )
        assert gone.json()["count"] == preview["rule_count"] - 1


def test_rules_need_a_lookup_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch) as client:
        client.post(
            "/api/fields",
            json={
                "base_version": _version(client),
                "key": "notes",
                "label": "备注",
                "value_type": "text",
            },
        )
        response = client.put(
            "/api/fields/notes/lookup-rules", json={"base_version": _version(client), "rules": []}
        )
        assert response.status_code == 422
        assert client.get("/api/fields/missing/lookup-rules").status_code == 404


# --- paper values -------------------------------------------------------------------------------


def test_paper_values_batch_and_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": f"p{i}", "venue": "CVPR"} for i in range(5)])
        _tier_field(client)
        for body in (
            {
                "key": "topics",
                "label": "主题",
                "value_type": "multi_select",
                "allow_custom_values": True,
            },
            {"key": "notes", "label": "备注", "value_type": "text"},
        ):
            client.post("/api/fields", json={"base_version": _version(client), **body})
        client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "rules": [{"match_kind": "venue_norm", "pattern": "CVPR", "value": "q1"}],
            },
        )
        version = _version(client)

        one = client.put(
            "/api/papers/p0/fields",
            json={"values": {"notes": "<b>bold</b> & <i>", "tags": ["x", "y"], "topics": ["a"]}},
        )
        assert one.status_code == 200
        body = one.json()
        assert body["paper_id"] == "p0" and body["tags"] == ["x", "y"]
        assert body["custom_fields"]["notes"] == {"value": "<b>bold</b> & <i>", "source": "manual"}
        assert body["custom_fields"]["tier"]["source"] == "rule"
        detail = client.get("/api/papers/p0").json()
        assert detail["tags"] == ["x", "y"]
        assert detail["custom_fields"]["notes"]["value"] == "<b>bold</b> & <i>"
        cleared = client.put(
            "/api/papers/p0/fields", json={"values": {"notes": None}, "reset": ["topics"]}
        ).json()
        assert cleared["custom_fields"]["notes"] == {"value": None, "source": "manual_clear"}
        assert "topics" not in cleared["custom_fields"]
        assert client.put("/api/papers/nope/fields", json={"values": {}}).status_code == 404
        assert (
            client.put("/api/papers/p0/fields", json={"values": {"missing": 1}}).status_code == 422
        )
        assert (
            client.put("/api/papers/p0/fields", json={"values": {"notes": ""}}).status_code == 422
        )
        assert client.put("/api/papers/p0/fields", json={"other": 1}).status_code == 422

        ids = [f"p{i}" for i in range(5)]
        batch = "/api/papers/batch/fields"
        assert client.post(
            batch, json={"paper_ids": ids, "field_key": "topics", "mode": "set", "value": ["a"]}
        ).json() == {"updated": 5}
        assert client.post(
            batch,
            json={"paper_ids": ids[:2], "field_key": "topics", "mode": "add", "value": ["b", "a"]},
        ).json() == {"updated": 2}
        assert client.post(
            batch,
            json={"paper_ids": ids[1:3], "field_key": "topics", "mode": "remove", "value": ["a"]},
        ).json() == {"updated": 2}
        projected = _projection(client, "topics")
        assert [projected[p]["value"] for p in ids] == [["a", "b"], ["b"], [], ["a"], ["a"]]
        # add on a rule-derived base keeps the matched value list semantics for single fields only
        assert (
            client.post(
                batch, json={"paper_ids": ids, "field_key": "tier", "mode": "add", "value": ["q1"]}
            ).status_code
            == 422
        )
        assert client.post(
            batch, json={"paper_ids": ids[:2], "field_key": "tier", "mode": "clear"}
        ).json() == {"updated": 2}
        assert client.post(
            batch, json={"paper_ids": ids[:1], "field_key": "tier", "mode": "reset"}
        ).json() == {"updated": 1}
        projected = _projection(client, "tier")
        assert projected["p0"]["source"] == "rule"
        assert projected["p1"] == {"value": None, "source": "manual_clear"}
        assert (
            client.post(
                batch, json={"paper_ids": ["p0", "ghost"], "field_key": "tier", "mode": "clear"}
            ).status_code
            == 404
        )
        assert (
            client.post(
                batch,
                json={
                    "paper_ids": [f"x{i}" for i in range(201)],
                    "field_key": "tier",
                    "mode": "clear",
                },
            ).status_code
            == 422
        )
        assert _version(client) == version, "value writes do not bump the schema version"

        assert {row[0] for row in _value_rows()} >= {"p0", "p1"}
        assert client.delete("/api/papers/p0").status_code == 200
        assert "p0" not in {row[0] for row in _value_rows()}


# --- S5: share packs ----------------------------------------------------------------------------


def _rules_of(client: TestClient) -> dict[tuple[str, str], Any]:
    rules = client.get("/api/fields/tier/lookup-rules").json()["rules"]
    return {(r["match_kind"], r["match_key_norm"]): r["value"] for r in rules}


def test_s5_share_pack_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rules = [
        {"match_kind": "venue_norm", "pattern": f"Journal {i}", "value": f"q{i % 4 + 1}"}
        for i in range(5)
    ]
    secret_papers = [
        {"id": "secret-paper-id-1", "title": "Confidential Title One", "venue": "Journal 1"},
        {
            "id": "secret-paper-id-2",
            "title": "Confidential Title Two",
            "venue": "Journal 2",
            "path": "C:/private/file.pdf",
        },
    ]
    with _on(tmp_path, monkeypatch, "a") as a:
        _add_papers(secret_papers)
        a.post(
            "/api/field-groups",
            json={"base_version": _version(a), "key": "journal", "name": "期刊评价"},
        )
        _tier_field(a, group_key="journal")
        a.put("/api/fields/tier/lookup-rules", json={"base_version": _version(a), "rules": rules})
        a.put(
            "/api/venue-aliases",
            json={
                "base_version": _version(a),
                "aliases": [
                    {"alias": "J1", "canonical_venue": "Journal 1"},
                    {"alias": "J2", "canonical_venue": "Journal 2", "issn": "1234-5678"},
                ],
            },
        )
        a.put("/api/papers/secret-paper-id-1/fields", json={"values": {"tier": "q4"}})
        export = {
            "group_keys": ["journal"],
            "include_aliases": True,
            "include_rules": True,
            "meta": {"name": "期刊分区包", "author": "lab"},
        }
        pack = a.post("/api/custom-fields/pack/export", json=export).json()
    text = json.dumps(pack, ensure_ascii=False)
    for paper in secret_papers:
        assert paper["id"] not in text and paper["title"] not in text
    assert "private" not in text
    assert pack["schema"] == "xuntu-field-pack@1"
    assert pack["meta"]["includes_rules"] is True and pack["meta"]["name"] == "期刊分区包"
    assert [f["key"] for f in pack["fields"]] == ["tier"]
    assert {a["alias"] for a in pack["venue_aliases"]} == {"j1", "j2"}
    assert len(pack["lookup_rules"]) == 5

    with _on(tmp_path, monkeypatch, "b") as b:
        _add_papers([{"id": "b1", "venue": "Journal 3"}, {"id": "b2", "venue": "J1"}])
        diff = b.post("/api/custom-fields/pack/preview", content=json.dumps(pack)).json()
        assert diff["errors"] == []
        assert [(g["op"], g["key"]) for g in diff["groups"]] == [("+", "journal")]
        assert [(f["op"], f["key"]) for f in diff["fields"]] == [("+", "tier")]
        assert (diff["aliases"]["add"], diff["aliases"]["same"]) == (2, 0)
        assert diff["rules"][0]["add"] == 5 and diff["rules"][0]["conflict"] is False
        assert diff["estimated_matches"] == {"tier": 2}
        imported = b.post(
            "/api/custom-fields/pack/import",
            json={"base_version": _version(b), "pack": pack, "rule_resolution": {}},
        ).json()
        assert imported["groups_added"] == 1 and imported["fields_added"] == 1
        assert imported["aliases_added"] == 2 and imported["rules"] == {"tier": "added"}
        assert _projection(b, "tier")["b2"]["matched_by"] == "venue_alias"
        # B's local edit + manual override
        b.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(b),
                "mode": "upsert",
                "rules": [{"match_kind": "venue_norm", "pattern": "Journal 0", "value": "q4"}],
            },
        )
        b.put("/api/papers/b1/fields", json={"values": {"tier": "q2"}})
        b_rules = _rules_of(b)

    with _on(tmp_path, monkeypatch, "a") as a:
        a.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(a),
                "mode": "upsert",
                "rules": [
                    {"match_kind": "venue_norm", "pattern": "Journal 9", "value": "q1"},
                    {"match_kind": "venue_norm", "pattern": "Journal 1", "value": "q3"},
                ],
            },
        )
        a.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(a),
                "mode": "delete",
                "rules": [{"match_kind": "venue_norm", "pattern": "Journal 2"}],
            },
        )
        pack2 = a.post("/api/custom-fields/pack/export", json=export).json()
        a_rules = _rules_of(a)

    with _on(tmp_path, monkeypatch, "b") as b:
        diff = b.post("/api/custom-fields/pack/preview", content=json.dumps(pack2)).json()
        entry = diff["rules"][0]
        assert (entry["add"], entry["change"], entry["remove"]) == (1, 2, 1)
        assert entry["conflict"] is True
        journal = {"match_kind": "venue_norm"}
        assert entry["lines"] == [
            {"op": "~", **journal, "pattern": "Journal 0", "value": "q1", "local_value": "q4"},
            {"op": "~", **journal, "pattern": "Journal 1", "value": "q3", "local_value": "q2"},
            {"op": "+", **journal, "pattern": "Journal 9", "value": "q1"},
            {"op": "-", **journal, "pattern": "Journal 2", "value": "q3"},
        ]
        assert [(g["op"]) for g in diff["groups"]] == ["="]
        assert (diff["aliases"]["add"], diff["aliases"]["same"]) == (0, 2)
        groups_before = len(b.get("/api/custom-fields/schema").json()["groups"])
        fields_before = len(b.get("/api/custom-fields/schema").json()["fields"])
        kept = b.post(
            "/api/custom-fields/pack/import",
            json={
                "base_version": _version(b),
                "pack": pack2,
                "rule_resolution": {"tier": "keep_local"},
            },
        ).json()
        assert kept["rules"] == {"tier": "kept"} and _rules_of(b) == b_rules
        assert kept["groups_added"] == kept["fields_added"] == kept["aliases_added"] == 0
        assert _projection(b, "tier")["b1"] == {"value": "q2", "source": "manual"}
        replaced = b.post(
            "/api/custom-fields/pack/import",
            json={
                "base_version": _version(b),
                "pack": pack2,
                "rule_resolution": {"tier": "use_incoming"},
            },
        ).json()
        assert replaced["rules"] == {"tier": "replaced"} and _rules_of(b) == a_rules
        assert _projection(b, "tier")["b1"] == {"value": "q2", "source": "manual"}
        again = b.post(
            "/api/custom-fields/pack/import",
            json={"base_version": _version(b), "pack": pack2, "rule_resolution": {}},
        ).json()
        assert again["rules"] == {"tier": "unchanged"}
        schema = b.get("/api/custom-fields/schema").json()
        assert (len(schema["groups"]), len(schema["fields"])) == (groups_before, fields_before)
        stale = b.post(
            "/api/custom-fields/pack/import",
            json={"base_version": 0, "pack": pack2, "rule_resolution": {}},
        )
        assert stale.status_code == 409


def test_pack_merge_rejects_type_clash_and_unions_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack: dict[str, Any] = {
        "schema": "xuntu-field-pack@1",
        "meta": {"name": "p"},
        "groups": [],
        "fields": [
            {
                "key": "tier",
                "label": "分区",
                "group_key": None,
                "value_type": "single_select",
                "display_mode": "row_badge",
                "options": [{"key": "q1", "label": "Q1"}, {"key": "q9", "label": "九区"}],
            }
        ],
        "venue_aliases": [],
        "lookup_rules": [],
    }
    with _on(tmp_path, monkeypatch) as client:
        _tier_field(client)
        diff = client.post("/api/custom-fields/pack/preview", json=pack).json()
        assert diff["fields"][0]["op"] == "~" and any(
            "九区" in c for c in diff["fields"][0]["changes"]
        )
        done = client.post(
            "/api/custom-fields/pack/import", json={"base_version": _version(client), "pack": pack}
        ).json()
        assert done["fields_updated"] == 1
        tier = next(
            f
            for f in client.get("/api/custom-fields/schema").json()["fields"]
            if f["key"] == "tier"
        )
        assert {o["key"]: o["label"] for o in tier["options"]} == {
            "q1": "Q1",
            "q2": "二区",
            "q3": "三区",
            "q4": "四区",
            "q9": "九区",
        }
        assert tier["display_mode"] == "row_meta"
        clash = {**pack, "fields": [{**pack["fields"][0], "value_type": "text", "options": []}]}
        assert (
            "类型" in client.post("/api/custom-fields/pack/preview", json=clash).json()["errors"][0]
        )
        response = client.post(
            "/api/custom-fields/pack/import", json={"base_version": _version(client), "pack": clash}
        )
        assert response.status_code == 422
        # a new row_badge field beyond the row budget is demoted to detail_only
        extra = {**pack, "fields": [{**pack["fields"][0], "key": "rank", "label": "等级"}]}
        client.post(
            "/api/custom-fields/pack/import", json={"base_version": _version(client), "pack": extra}
        )
        rank = next(
            f
            for f in client.get("/api/custom-fields/schema").json()["fields"]
            if f["key"] == "rank"
        )
        assert rank["display_mode"] == "detail_only"


# --- S6: performance ----------------------------------------------------------------------------


def _perf_inputs() -> tuple[list[dict], list[dict], dict, dict, dict]:
    papers = [
        {"id": f"p{i}", "venue": f"Journal Number {i % 700}", "issn": [f"{1000 + i:04d}-0001"]}
        for i in range(1000)
    ]
    definitions: list[dict[str, Any]] = [
        {
            "key": f"look{n}",
            "value_type": "single_select",
            "rule_mode": "lookup_with_override",
            "archived": False,
            "options": [{"key": "q1", "label": "一区"}],
        }
        for n in range(3)
    ]
    definitions += [
        {"key": f"m{n}", "value_type": "text", "rule_mode": "manual", "archived": False}
        for n in range(7)
    ]
    rules = {
        f"look{n}": {
            **{("venue_norm", f"journal number {i}"): "q1" for i in range(0, 4000)},
            **{("issn", f"{1000 + i:04d}0001"): "q1" for i in range(0, 2000, 2)},
        }
        for n in range(3)
    }
    aliases = {f"jn{i}": {"canonical_venue": f"Journal Number {i}", "issn": ""} for i in range(500)}
    manual = {(f"p{i}", f"m{i % 7}"): json.dumps(f"v{i}") for i in range(0, 1000, 3)}
    return papers, definitions, aliases, rules, manual


def test_s6_projection_is_fast_and_the_list_carries_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    papers, definitions, aliases, rules, manual = _perf_inputs()
    assert [len(t) for t in rules.values()] == [5000, 5000, 5000]
    timings = []
    for _ in range(5):
        start = time.perf_counter()
        out = cf.resolve_paper_fields(papers, definitions, aliases, rules, manual)
        timings.append(time.perf_counter() - start)
    assert len(out) == 1000 and out["p0"]["look0"]["matched_by"] == "issn"
    assert statistics.median(timings) < 0.025, timings

    with _on(tmp_path, monkeypatch) as client:
        _tier_field(client)
        _add_papers([{"id": p["id"], "venue": p["venue"]} for p in papers])
        client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "rules": [
                    {"match_kind": "venue_norm", "pattern": "Journal Number 1", "value": "q1"}
                ],
            },
        )
        listed = client.get("/api/papers").json()
        assert len(listed) == 1000
        assert all("custom_fields" in p and p["tags"] == [] for p in listed)
        assert sum(1 for p in listed if "tier" in p["custom_fields"]) == 2


def test_s6_what_a_paper_list_adds_on_a_real_database_is_fast(tmp_path: Path) -> None:
    """The increment GET /api/papers pays: read the field tables, then project (issue S6)."""
    papers, definitions, aliases, rules, manual = _perf_inputs()
    with closing(sqlite3.connect(tmp_path / "perf.sqlite3")) as db:
        run_schema_migrations(db)
        with db:
            for position, field in enumerate(definitions, start=1):
                base = {"label": field["key"], "group_key": None, "allow_custom_values": False}
                more = {"display_mode": "detail_only", "sortable": False, "filterable": True}
                rest = {"source_field": "venue", "is_system": False, "position": position}
                cf._save_field(db, {"options": [], **base, **more, **rest, **field})
            db.executemany(
                "INSERT INTO field_lookup_rules VALUES (?, ?, ?, ?, ?, 0)",
                [
                    (key, kind, norm, norm, json.dumps(value))
                    for key, table in rules.items()
                    for (kind, norm), value in table.items()
                ],
            )
            db.executemany(
                "INSERT INTO venue_aliases VALUES (?, ?, ?, 'manual', 0)",
                [(norm, a["canonical_venue"], a["issn"]) for norm, a in aliases.items()],
            )
            db.executemany(
                "INSERT INTO paper_field_values VALUES (?, ?, ?, 0)",
                [(pid, key, raw) for (pid, key), raw in manual.items()],
            )
        ids = [paper["id"] for paper in papers]
        timings = []
        for _ in range(5):
            start = time.perf_counter()
            out = cf.resolve_paper_fields(papers, *cf.load_projection_inputs(db, ids))
            timings.append(time.perf_counter() - start)
    assert len(out) == 1000 and out["p0"]["look0"]["matched_by"] == "issn"
    assert out["p0"]["m0"] == {"value": "v0", "source": "manual"}
    # Shared Windows CI VMs take ~25–30 ms to read 15k SQLite rows + project 1k papers;
    # an N+1 query or per-row JSON decode regresses well past 150 ms.
    budget = 0.075 if sys.platform == "win32" else 0.05
    assert statistics.median(timings) < budget, timings


# --- S7: hostile input --------------------------------------------------------------------------


def test_s7_oversize_unknown_keys_and_markup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    huge = b'{"base_version": 0, "csv": "' + b"a" * (10 * 1024 * 1024) + b'"}'
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "X"}])
        _tier_field(client)
        for path, method in (
            ("/api/fields/tier/lookup-rules", "PUT"),
            ("/api/fields/tier/lookup-rules/preview", "POST"),
            ("/api/custom-fields/pack/preview", "POST"),
            ("/api/custom-fields/pack/import", "POST"),
        ):
            response = client.request(
                method, path, content=huge, headers={"content-type": "application/json"}
            )
            assert response.status_code == 422, path
            assert "10 MB" in response.json()["detail"]
        pack: dict[str, Any] = {
            "schema": "xuntu-field-pack@1",
            "meta": {"name": "p"},
            "groups": [],
            "fields": [],
            "venue_aliases": [],
            "lookup_rules": [],
            "papers": [],
        }
        assert client.post("/api/custom-fields/pack/preview", json=pack).status_code == 422
        del pack["papers"]
        pack["meta"]["secret"] = "x"
        assert client.post("/api/custom-fields/pack/preview", json=pack).status_code == 422
        not_pack = client.post("/api/custom-fields/pack/preview", json={"schema": "other"})
        assert not_pack.status_code == 422 and "分享包" in not_pack.json()["detail"]
        assert client.post("/api/custom-fields/pack/preview", content=b"{oops").status_code == 422
        assert (
            client.put(
                "/api/fields/tier/lookup-rules",
                json={"base_version": _version(client), "rules": [], "extra": 1},
            ).status_code
            == 422
        )

        script = "<script>alert(1)</script>"
        assert (
            client.post(
                "/api/field-groups", json={"base_version": _version(client), "name": script}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/fields",
                json={"base_version": _version(client), "label": script, "value_type": "text"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/fields/tier",
                json={
                    "base_version": _version(client),
                    "options": [{"key": "q1", "label": script}],
                },
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/venue-aliases",
                json={
                    "base_version": _version(client),
                    "aliases": [{"alias": "x", "canonical_venue": script}],
                },
            ).status_code
            == 422
        )
        evil_pack = {
            "schema": "xuntu-field-pack@1",
            "meta": {"name": "p"},
            "groups": [{"key": "g", "name": script}],
            "fields": [],
            "venue_aliases": [],
            "lookup_rules": [],
        }
        assert client.post("/api/custom-fields/pack/preview", json=evil_pack).json()["errors"]

        client.post(
            "/api/fields",
            json={
                "base_version": _version(client),
                "key": "notes",
                "label": "备注",
                "value_type": "text",
            },
        )
        stored = client.put("/api/papers/p1/fields", json={"values": {"notes": "<b>x</b>"}})
        assert stored.json()["custom_fields"]["notes"]["value"] == "<b>x</b>"
        assert _value_rows("notes") == [("p1", "notes", '"<b>x</b>"')]


# --- review round 1 ---------------------------------------------------------------------------

SHA = "0" * 64  # a paper written straight into the table still needs what a save reads


def _pack(**parts: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"schema": "xuntu-field-pack@1", "meta": {"name": "p"}, "groups": []}
    return {**base, "fields": [], "venue_aliases": [], "lookup_rules": [], **parts}


def _pack_field(key: str, **extra: Any) -> dict[str, Any]:
    options = [{"key": "q1", "label": "一区"}]
    return {"key": key, "label": key, "value_type": "single_select", "options": options, **extra}


def _import_pack(client: TestClient, pack: dict[str, Any], **resolution: str) -> Any:
    body = {"base_version": _version(client), "pack": pack, "rule_resolution": resolution}
    return client.post("/api/custom-fields/pack/import", json=body)


def _field_of(schema: dict[str, Any], key: str) -> dict[str, Any]:
    return next(field for field in schema["fields"] if field["key"] == key)


def test_r1_batch_add_checks_the_merged_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p0"}])
        topics = {"key": "topics", "label": "主题", "value_type": "multi_select"}
        body = {"base_version": _version(client), **topics, "allow_custom_values": True}
        assert client.post("/api/fields", json=body).status_code == 201
        held = [f"t{i}" for i in range(45)]
        client.put("/api/papers/p0/fields", json={"values": {"topics": held}})
        more = {"paper_ids": ["p0"], "field_key": "topics", "mode": "add"}
        added = client.post("/api/papers/batch/fields", json={**more, "value": list("abcdefghij")})
        assert added.status_code == 422 and "50" in added.json()["detail"]
        assert json.loads(_value_rows("topics")[0][2]) == held
        fits = client.post("/api/papers/batch/fields", json={**more, "value": list("abcde")})
        assert fits.json() == {"updated": 1}


def test_r1_pack_with_duplicate_keys_or_names_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packs = (
        _pack(groups=[{"key": "g1", "name": "A"}, {"key": "g1", "name": "B"}]),
        _pack(groups=[{"key": "ga", "name": "Same Name"}, {"key": "gb", "name": "same name"}]),
        _pack(
            fields=[
                _pack_field("fdup", display_mode="row_meta"),
                _pack_field("fdup", label="other", display_mode="row_meta"),
            ]
        ),
    )
    with _on(tmp_path, monkeypatch) as client:
        for pack in packs:
            preview = client.post("/api/custom-fields/pack/preview", json=pack)
            assert preview.status_code == 200 and preview.json()["errors"], pack
            assert _import_pack(client, pack).status_code == 422, pack
        schema = client.get("/api/custom-fields/schema").json()
        assert schema["groups"] == [] and [f["key"] for f in schema["fields"]] == ["tags"]


def test_r1_pack_meta_is_cleaned_on_preview_and_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        for meta in (
            {"name": "<script>alert(1)</script>"},
            {"name": "  "},
            {"name": "p", "author": "a\x07b"},
            {"name": "p", "description": "x\x00y"},
            {"name": "p", "pack_version": "1\x1b"},
            {"name": "p", "license_note": "\x01"},
            {"name": "p", "exported_at": "2026\x00"},
        ):
            preview = client.post("/api/custom-fields/pack/preview", json=_pack(meta=meta))
            assert preview.status_code == 200 and preview.json()["errors"], meta
            assert _import_pack(client, _pack(meta=meta)).status_code == 422, meta
        tidy = {
            "name": " 期刊包 ",
            "author": " lab ",
            "description": " 两行\n说明 ",
            "exported_at": "2026-12-19T00:00:00+00:00",
        }
        preview = client.post("/api/custom-fields/pack/preview", json=_pack(meta=tidy)).json()
        assert preview["errors"] == []
        assert preview["meta"] == {
            "name": "期刊包",
            "description": "两行\n说明",
            "author": "lab",
            "pack_version": "",
            "license_note": "",
            "exported_at": "2026-12-19T00:00:00+00:00",
            "includes_rules": False,
        }
        # A number is not a time the UI can show; the pack is refused, not echoed back.
        numeric = _pack(meta={"name": "p", "exported_at": 1734567890})
        assert client.post("/api/custom-fields/pack/preview", json=numeric).status_code == 422
        assert _import_pack(client, numeric).status_code == 422


def test_r1_pack_rules_follow_the_local_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cvpr = {"match_kind": "venue_norm", "pattern": "CVPR", "value": "q1"}
    manual = _pack(
        fields=[_pack_field("fman", rule_mode="manual")],
        lookup_rules=[{"field_key": "fman", **cvpr}],
    )
    with _on(tmp_path, monkeypatch) as client:
        assert client.post("/api/custom-fields/pack/preview", json=manual).json()["errors"]
        assert _import_pack(client, manual).status_code == 422
        assert client.get("/api/fields/fman/lookup-rules").status_code == 404

        # A local manual field stays manual, so incoming rules for it are refused too.
        level = {"key": "level", "label": "等级", "value_type": "single_select"}
        body = {
            "base_version": _version(client),
            **level,
            "options": [{"key": "q1", "label": "一"}],
        }
        assert client.post("/api/fields", json=body).status_code == 201
        lookup = _pack(
            fields=[_pack_field("level", rule_mode="lookup_with_override")],
            lookup_rules=[{"field_key": "level", **cvpr}],
        )
        assert client.post("/api/custom-fields/pack/preview", json=lookup).json()["errors"]
        assert _import_pack(client, lookup, level="use_incoming").status_code == 422

        # Rule values are checked against the local vocabulary the rules will land in.
        topics = {
            "key": "topics",
            "label": "主题",
            "value_type": "multi_select",
            "rule_mode": "lookup_with_override",
            "options": [{"key": "radar", "label": "雷达"}],
        }
        assert (
            client.post(
                "/api/fields", json={"base_version": _version(client), **topics}
            ).status_code
            == 201
        )
        incoming = {**topics, "allow_custom_values": True}
        rule = {"field_key": "topics", "match_kind": "venue_norm", "pattern": "Journal 1"}
        free = _pack(fields=[incoming], lookup_rules=[{**rule, "value": ["free-text-topic"]}])
        errors = client.post("/api/custom-fields/pack/preview", json=free).json()["errors"]
        assert any("free-text-topic" in error for error in errors), errors
        assert _import_pack(client, free, topics="use_incoming").status_code == 422
        assert client.get("/api/fields/topics/lookup-rules").json()["count"] == 0
        named = _pack(fields=[incoming], lookup_rules=[{**rule, "value": ["雷达"]}])
        assert client.post("/api/custom-fields/pack/preview", json=named).json()["errors"] == []
        assert _import_pack(client, named).json()["rules"] == {"topics": "added"}
        assert client.get("/api/fields/topics/lookup-rules").json()["rules"][0]["value"] == [
            "radar"
        ]


def test_r1_switching_a_field_to_manual_drops_its_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "CVPR"}])
        _tier_field(client)
        client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "rules": [{"match_kind": "venue_norm", "pattern": "CVPR", "value": "q1"}],
            },
        )
        switched = client.put(
            "/api/fields/tier", json={"base_version": _version(client), "rule_mode": "manual"}
        )
        assert switched.status_code == 200, switched.text
        assert _field_of(switched.json(), "tier")["rule_count"] == 0
        with closing(main.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM field_lookup_rules").fetchone()[0] == 0
        assert _projection(client, "tier")["p1"] is None
        # Nothing holds 一区 any more, so it can go.
        removed = client.put(
            "/api/fields/tier",
            json={"base_version": _version(client), "options": [{"key": "q2", "label": "二区"}]},
        )
        assert removed.status_code == 200, removed.text


def test_r1_a_rule_needs_a_value_and_batch_set_needs_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topics = {"key": "topics", "label": "主题", "value_type": "multi_select", "options": []}
    topics["allow_custom_values"] = True
    rules, invalid = cf.parse_rules(topics, None, "venue,value\nNature,;;;\nScience,a; b\n")
    assert rules == {("venue_norm", "science"): ("Science", ["a", "b"])}
    assert invalid == [{"line": 2, "reason": "缺少值"}]
    empty = cf.RuleIn(match_kind="venue_norm", pattern="X", value=[])
    assert cf.parse_rules(topics, [empty], None) == ({}, [{"line": 1, "reason": "缺少值"}])
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1"}])
        _tier_field(client)
        for body in ({"value": None}, {}):
            response = client.post(
                "/api/papers/batch/fields",
                json={"paper_ids": ["p1"], "field_key": "tier", "mode": "set", **body},
            )
            assert response.status_code == 422
            assert response.json()["detail"] == "请提供要设置的值"
        assert _value_rows() == []


def test_r1_imported_tags_can_always_be_saved_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = [f"t{i}" for i in range(350)]
    assert clean_tags(many) == many[:300]
    assert clean_tags(["y" * 250, "y" * 201 + "z", " a "]) == ["y" * 200, "a"]
    assert cf.validate_value(cf.TAGS_DEFINITION, ["z" * 200, *many[:299]]) == [
        "z" * 200,
        *many[:299],
    ]
    for bad in (["z" * 201], many[:301]):
        with pytest.raises(cf.HTTPException) as caught:
            cf.validate_value(cf.TAGS_DEFINITION, bad)
        assert "「文献标签」" in str(caught.value.detail)
    other = {"key": "topics", "label": "主题", "value_type": "multi_select"}
    with pytest.raises(cf.HTTPException):  # other fields keep 50 × 80
        cf.validate_value({**other, "allow_custom_values": True}, ["x" * 81])

    zotero = (
        "Remote sensing > Ocean > Sea fog > Satellite detection > Machine learning methods > CNN"
    )
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": p, "updated_at": 1.0, "sha256": SHA} for p in ("p1", "p2")])
        with closing(main.connect()) as db, db:
            cf.absorb_paper_tags(db, {"id": "p1", "tags": [zotero, "fog"]})
            cf.absorb_paper_tags(db, {"id": "p2", "tags": many[:60]})
        added = client.put(
            "/api/papers/p1/fields", json={"values": {"tags": [zotero, "fog", "new"]}}
        )
        assert added.status_code == 200, added.text
        assert added.json()["tags"] == [zotero, "fog", "new"]
        patched = client.patch("/api/papers/p1/metadata", json={"tags": [zotero, "fog"]})
        assert patched.status_code == 200 and patched.json()["tags"] == [zotero, "fog"]
        fewer = client.put("/api/papers/p2/fields", json={"values": {"tags": many[:59]}})
        assert fewer.status_code == 200, fewer.text
        patched = client.patch("/api/papers/p2/metadata", json={"tags": many[:60]})
        assert patched.status_code == 200 and len(patched.json()["tags"]) == 60
        refused = client.patch("/api/papers/p1/metadata", json={"tags": ["x" * 201]})
        assert refused.status_code == 422 and "「文献标签」" in refused.json()["detail"]


def test_r1_closing_a_vocabulary_needs_every_value_to_be_an_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "CVPR"}, {"id": "p2"}])
        topics = {
            "key": "topics",
            "label": "主题",
            "value_type": "multi_select",
            "allow_custom_values": True,
            "options": [{"key": "fog", "label": "海雾"}],
            "rule_mode": "lookup_with_override",
        }
        assert (
            client.post(
                "/api/fields", json={"base_version": _version(client), **topics}
            ).status_code
            == 201
        )
        client.put("/api/papers/p1/fields", json={"values": {"topics": ["fog", "卫星反演"]}})

        def close() -> Any:
            body = {"base_version": _version(client), "allow_custom_values": False}
            return client.put("/api/fields/topics", json=body)

        def rules(value: list[str]) -> None:
            rule = {"match_kind": "venue_norm", "pattern": "CVPR", "value": value}
            body = {"base_version": _version(client), "mode": "replace", "rules": [rule]}
            assert client.put("/api/fields/topics/lookup-rules", json=body).status_code == 200

        blocked = close()
        assert blocked.status_code == 409
        assert "1 篇" in blocked.json()["detail"] and "卫星反演" in blocked.json()["detail"]
        client.put("/api/papers/p1/fields", json={"values": {"topics": ["fog"]}})
        rules(["radar"])
        blocked = close()
        assert blocked.status_code == 409 and "radar" in blocked.json()["detail"]
        rules(["海雾"])  # an option's label is stored as its key
        closed = close()
        assert closed.status_code == 200, closed.text
        assert _field_of(closed.json(), "topics")["allow_custom_values"] is False


def test_r1_rule_rows_that_disagree_and_physical_line_numbers() -> None:
    tier = {
        "key": "tier",
        "label": "分区",
        "value_type": "single_select",
        "options": [
            {"key": "q1", "label": "一区", "order": 0, "tone": "ok"},
            {"key": "q2", "label": "二区", "order": 1, "tone": "ok"},
        ],
    }
    text = "venue,issn,value\nRSE,0034-4257,q1\nrse,,q2\nRSE,,一区\n"
    rules, invalid = cf.parse_rules(tier, None, text)
    assert invalid == [{"line": 3, "reason": "与第 2 行冲突"}]
    assert rules == {
        ("issn", "00344257"): ("0034-4257", "q1"),
        ("venue_norm", "rse"): ("RSE", "q1"),
    }
    listed = [
        cf.RuleIn(match_kind="venue_norm", pattern="A", value="q1"),
        cf.RuleIn(match_kind="venue_norm", pattern="a", value="q2"),
    ]
    assert cf.parse_rules(tier, listed, None)[1] == [{"line": 2, "reason": "与第 1 行冲突"}]
    # A quoted cell spanning two lines: the bad row is on physical line 4.
    _, invalid = cf.parse_rules(tier, None, 'venue,value\n"A\nB",q1\nC,zz\n')
    assert [row["line"] for row in invalid] == [4]


def test_r1_reset_leaves_a_tombstone_the_api_never_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cf.is_reset_marker(cf.RESET_VALUE_JSON)
    assert not any(cf.is_reset_marker(raw) for raw in ("null", "[]", '"q1"', '{"x": 1}'))
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": f"p{i}", "venue": "CVPR", "sha256": SHA} for i in range(3)])
        _tier_field(client)
        client.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": _version(client),
                "rules": [{"match_kind": "venue_norm", "pattern": "CVPR", "value": "q1"}],
            },
        )
        client.put("/api/papers/p0/fields", json={"values": {"tier": "q2", "tags": ["雷达"]}})
        client.put("/api/papers/p1/fields", json={"values": {"tier": "q3"}})

        def stamped() -> dict[tuple[str, str], tuple[str, float]]:
            with closing(main.connect()) as db:
                rows = db.execute(
                    "SELECT paper_id, field_key, value_json, updated_at FROM paper_field_values"
                )
                return {(row[0], row[1]): (row[2], row[3]) for row in rows}

        before = stamped()
        time.sleep(0.01)
        reset = client.put("/api/papers/p0/fields", json={"reset": ["tier", "tags"]}).json()
        rule = {"value": "q1", "source": "rule", "matched_by": "venue_exact"}
        assert reset["custom_fields"] == {"tier": rule} and reset["tags"] == []
        after = stamped()
        for key in ("tier", "tags"):
            assert after[("p0", key)][0] == cf.RESET_VALUE_JSON
            assert after[("p0", key)][1] > before[("p0", key)][1]
        batch = {"paper_ids": ["p0", "p1", "p2"], "field_key": "tier", "mode": "reset"}
        assert client.post("/api/papers/batch/fields", json=batch).json() == {"updated": 1}
        assert stamped()[("p1", "tier")][0] == cf.RESET_VALUE_JSON
        assert ("p2", "tier") not in stamped(), "nothing to reset, nothing written"

        schema = client.get("/api/custom-fields/schema").json()
        assert (
            _field_of(schema, "tier")["value_count"]
            == _field_of(schema, "tags")["value_count"]
            == 0
        )
        listed = client.get("/api/papers").json()
        assert all(p["custom_fields"] == {"tier": rule} and p["tags"] == [] for p in listed)
        assert "reset" not in json.dumps(listed) + json.dumps(client.get("/api/papers/p0").json())
        preview = client.post(
            "/api/fields/tier/lookup-rules/preview",
            json={"rules": [{"match_kind": "venue_norm", "pattern": "CVPR", "value": "q4"}]},
        ).json()
        assert (preview["manual_skipped"], preview["changed"]) == (0, 3)
        added = client.post(
            "/api/papers/batch/fields",
            json={"paper_ids": ["p0"], "field_key": "tags", "mode": "add", "value": ["卫星"]},
        )
        assert added.json() == {"updated": 1} and client.get("/api/papers/p0").json()["tags"] == [
            "卫星"
        ]
        # Tags absorbed onto a tombstone start from nothing.
        client.put("/api/papers/p1/fields", json={"reset": ["tags"]})
        with closing(main.connect()) as db, db:
            cf.absorb_paper_tags(db, {"id": "p1", "tags": ["a"]})
        assert client.get("/api/papers/p1").json()["tags"] == ["a"]
        # Clearing every tag through the metadata API stores [] rather than deleting the row.
        cleared = client.patch("/api/papers/p1/metadata", json={"tags": []})
        assert cleared.status_code == 200 and cleared.json()["tags"] == []
        assert stamped()[("p1", "tags")][0] == "[]"


def test_r1_deeply_nested_json_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deep = "[" * 100_000 + "]" * 100_000
    rule = {"field_key": "tier", "match_kind": "issn", "pattern": "x", "value": "VALUE"}
    pack = json.dumps(_pack(lookup_rules=[rule])).replace('"VALUE"', deep)
    with _on(tmp_path, monkeypatch) as client:
        _tier_field(client)
        for method, path, body in (
            ("PUT", "/api/fields/tier/lookup-rules", deep),
            ("POST", "/api/fields/tier/lookup-rules/preview", deep),
            ("POST", "/api/custom-fields/pack/preview", deep),
            ("POST", "/api/custom-fields/pack/import", deep),
            ("POST", "/api/custom-fields/pack/preview", pack),
        ):
            response = client.request(method, path, content=body.encode())
            assert response.status_code == 422, path
            assert response.json()["detail"] == "不是有效的 JSON"


def test_r1_positions_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch) as client:
        for bad in (10**30, -1, 100_001):
            group = {"base_version": _version(client), "name": "G", "position": bad}
            assert client.post("/api/field-groups", json=group).status_code == 422
            field = {"base_version": _version(client), "label": "F", "value_type": "text"}
            assert client.post("/api/fields", json={**field, "position": bad}).status_code == 422
            moved = {"base_version": _version(client), "position": bad}
            assert client.put("/api/fields/tags", json=moved).status_code == 422
            pack = _pack(groups=[{"key": "g", "name": "G", "position": bad}])
            assert client.post("/api/custom-fields/pack/preview", json=pack).status_code == 422
        made = client.post(
            "/api/field-groups",
            json={"base_version": _version(client), "key": "g", "name": "G", "position": 100_000},
        )
        assert made.status_code == 201
        moved = {"base_version": _version(client), "position": 10**30}
        assert client.put("/api/field-groups/g", json=moved).status_code == 422


def test_r1_a_rule_table_holds_at_most_50000_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _tier_field(client)
        with closing(main.connect()) as db, db:
            db.executemany(
                "INSERT INTO field_lookup_rules VALUES ('tier', 'issn', ?, ?, '\"q1\"', 0)",
                [(f"{i:08d}", f"{i:08d}") for i in range(cf.MAX_RULES - 1)],
            )

        def upsert(pattern: str, value: str = "q1") -> Any:
            rule = {"match_kind": "venue_norm", "pattern": pattern, "value": value}
            body = {"base_version": _version(client), "mode": "upsert", "rules": [rule]}
            return client.put("/api/fields/tier/lookup-rules", json=body)

        assert upsert("Journal A").json()["count"] == 50_000
        over = upsert("Journal B")
        assert over.status_code == 422 and over.json()["detail"] == "一个字段最多 50000 条映射规则"
        assert upsert("Journal A", "q2").json()["count"] == 50_000, "replacing a rule adds none"


def test_r1_papers_carry_a_venue_group_that_follows_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tgrs = "IEEE Transactions on Geoscience and Remote Sensing"
    with _on(tmp_path, monkeypatch) as client:
        _add_papers(
            [
                {"id": "short", "venue": "IEEE TGRS"},
                {"id": "long", "venue": f" {tgrs} "},
                {"id": "plain", "venue": "CVPR 2024"},
                {"id": "none"},
            ]
        )
        alias = {"alias": "IEEE TGRS", "canonical_venue": tgrs}
        body = {"base_version": _version(client), "aliases": [alias]}
        assert client.put("/api/venue-aliases", json=body).status_code == 200
        listed = {
            p["id"]: (p["venue_key"], p["venue_label"]) for p in client.get("/api/papers").json()
        }
        key = "ieee transactions on geoscience and remote sensing"
        assert listed == {
            "short": (key, tgrs),
            "long": (key, tgrs),
            "plain": ("cvpr", "CVPR 2024"),
            "none": ("", ""),
        }
        detail = client.get("/api/papers/short").json()
        assert (detail["venue_key"], detail["venue_label"]) == (key, tgrs)


def test_r1_venue_aliases_from_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tgrs = "IEEE Transactions on Geoscience and Remote Sensing"
    with _on(tmp_path, monkeypatch) as client:

        def put(**body: Any) -> Any:
            return client.put("/api/venue-aliases", json={"base_version": _version(client), **body})

        text = f"﻿别名,标准刊名,ISSN\nIEEE TGRS,{tgrs},0196-2892\n,,\nRSE,Remote Sensing of Environment,\n"
        saved = put(csv=text, source="import")
        assert saved.status_code == 200, saved.text
        assert saved.json()["count"] == 2
        aliases = client.get("/api/venue-aliases").json()["aliases"]
        assert [
            (a["alias_norm"], a["canonical_venue"], a["issn"], a["source"]) for a in aliases
        ] == [
            ("ieee tgrs", tgrs, "01962892", "import"),
            ("rse", "Remote Sensing of Environment", "", "import"),
        ]
        assert put(csv="Alias,Canonical_Venue\nCG,Computers & Geosciences\n").json()["count"] == 3
        bad = put(csv='alias,canonical_venue,issn\n"A\nB",Fine,\n,Missing,\nX,<b>,\nY,Ok,12\n')
        assert bad.status_code == 422
        detail = bad.json()["detail"]
        assert detail.startswith("别名表中有 3 行无效：第 4 行：别名为空；第 5 行：")
        assert "第 6 行：ISSN「12」格式不正确" in detail
        assert len(client.get("/api/venue-aliases").json()["aliases"]) == 3, "all or nothing"
        assert put(csv="foo,bar\nx,y\n").status_code == 422
        assert put().status_code == 422
        assert put(aliases=[], csv="alias,canonical_venue\n").status_code == 422


def test_r1_messages_name_the_system_field_paper_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1"}])
        renamed = client.put(
            "/api/fields/tags", json={"base_version": _version(client), "label": "T"}
        )
        assert renamed.json()["detail"] == "系统字段「文献标签」只能调整显示方式与位置"
        deleted = client.delete(f"/api/fields/tags?base_version={_version(client)}")
        assert deleted.json()["detail"] == "系统字段「文献标签」不能删除"
        _tier_field(client)
        third = client.post(
            "/api/fields",
            json={
                "base_version": _version(client),
                "label": "x",
                "value_type": "text",
                "display_mode": "row_meta",
            },
        )
        assert "（含「文献标签」）" in third.json()["detail"]
        pack = _pack(fields=[{"key": "tags", "label": "标签", "value_type": "multi_select"}])
        errors = client.post("/api/custom-fields/pack/preview", json=pack).json()["errors"]
        assert errors == ["分享包不能包含系统字段「文献标签」"]
        too_many = client.put(
            "/api/papers/p1/fields", json={"values": {"tags": [str(i) for i in range(301)]}}
        )
        assert too_many.status_code == 422 and "「文献标签」" in too_many.json()["detail"]


def test_r1_open_vocabulary_items_that_name_an_option_store_its_key() -> None:
    field = {
        "key": "topics",
        "label": "主题",
        "value_type": "multi_select",
        "allow_custom_values": True,
        "options": [
            {"key": "fog", "label": "海雾", "order": 0, "tone": "neutral"},
            {"key": "sat", "label": "Satellite", "order": 1, "tone": "neutral"},
        ],
    }
    assert cf.validate_value(field, ["海雾", "SATELLITE", "FOG", "radar"]) == [
        "fog",
        "sat",
        "radar",
    ]
    single = {**field, "value_type": "single_select"}
    assert cf.validate_value(single, "Sat") == "sat"


def test_r1_metadata_extract_returns_the_fields_like_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_migration_sync import _upload

    from xuntu.library import metadata_extractor

    crossref = {"message": {"title": ["Fog"], "container-title": ["CVPR"], "ISSN": ["0034-4257"]}}
    monkeypatch.setattr(metadata_extractor, "_default_http_get", lambda url: json.dumps(crossref))
    with _on(tmp_path, monkeypatch) as client:
        paper = _upload(client, 500)
        client.put(f"/api/papers/{paper}/fields", json={"values": {"tags": ["雷达"]}})
        client.patch(f"/api/papers/{paper}/metadata", json={"doi": "10.1000/fog"})
        extracted = client.post(f"/api/papers/{paper}/metadata/extract")
        assert extracted.status_code == 200, extracted.text
        body = extracted.json()["paper"]
        assert body["tags"] == ["雷达"]
        assert body["custom_fields"] == {"tags": {"value": ["雷达"], "source": "manual"}}


def test_r1_a_venue_that_normalises_to_nothing_is_listed_without_a_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「2024」 cannot become an alias (it normalises to ""), so it is listed nameless: no 归并."""
    with _on(tmp_path, monkeypatch) as client:
        _tier_field(client)
        _add_papers(
            [
                {"id": "y1", "venue": "2024", "issn": ["11111111"]},
                {"id": "y2", "venue": "", "issn": ["22222222"]},
                {"id": "y3", "venue": "2023"},
                {"id": "n1", "venue": "Some Journal"},
            ]
        )
        preview = client.post("/api/fields/tier/lookup-rules/preview", json={"mode": "upsert"})
        assert preview.status_code == 200, preview.text
        assert preview.json()["unmatched"] == [
            {"venue": "", "count": 2, "issn": ["11111111", "22222222"]},
            {"venue": "Some Journal", "count": 1, "issn": []},
        ]


# --- review round 2 ---------------------------------------------------------------------------


def test_r2_alias_upload_is_bounded_and_conflicting_rows_are_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:

        def put(**body: Any) -> Any:
            return client.put("/api/venue-aliases", json={"base_version": _version(client), **body})

        # Under 10 million characters, over 10 MB: the byte count is what is capped.
        big = "alias,canonical_venue\n" + ("期" * 200 + ",B\n") * 20_000
        too_big = client.put(
            "/api/venue-aliases",
            content=json.dumps({"base_version": _version(client), "csv": big}),
            headers={"Content-Type": "application/json"},
        )
        assert too_big.status_code == 422 and "10 MB" in too_big.json()["detail"]

        monkeypatch.setattr(cf, "MAX_ALIASES", 3)
        three = [{"alias": f"J{i}", "canonical_venue": f"Journal {i}"} for i in range(3)]
        assert put(aliases=three).json()["count"] == 3
        over = put(aliases=[{"alias": "J9", "canonical_venue": "Journal 9"}])
        assert over.status_code == 422 and over.json()["detail"] == "期刊别名最多 3 条"
        assert len(client.get("/api/venue-aliases").json()["aliases"]) == 3, "rolled back"

        monkeypatch.setattr(cf, "MAX_ALIASES", 50_000)
        clash = put(csv="alias,canonical_venue\nIEEE TGRS,Journal A\nieee tgrs,Journal B\n")
        assert clash.status_code == 422
        assert clash.json()["detail"] == "别名表中有 1 行无效：第 3 行：与第 2 行冲突"
        same = put(csv="alias,canonical_venue\nX1,Journal X\nx1,Journal X\n")
        assert same.status_code == 200, same.text


def test_r2_automatic_positions_delete_batches_and_unchanged_pack_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        top = cf.MAX_POSITION
        made = client.post(
            "/api/field-groups",
            json={"base_version": _version(client), "key": "gmax", "name": "满", "position": top},
        )
        assert made.status_code == 201, made.text
        after = client.post(
            "/api/field-groups",
            json={"base_version": _version(client), "key": "gnext", "name": "后"},
        )
        group = next(g for g in after.json()["groups"] if g["key"] == "gnext")
        assert group["position"] == top, "an automatic position stays within what PUT accepts"
        echoed = client.put(
            "/api/field-groups/gnext",
            json={"base_version": _version(client), "name": "后", "position": group["position"]},
        )
        assert echoed.status_code == 200, echoed.text

        _tier_field(client)
        rule = {"match_kind": "issn", "pattern": "0034-425x", "value": "q1"}
        body = {"base_version": _version(client), "mode": "replace", "rules": [rule]}
        assert client.put("/api/fields/tier/lookup-rules", json=body).status_code == 200
        twice = [rule, {**rule, "pattern": "0034-425X", "value": "q2"}]
        body = {"base_version": _version(client), "mode": "delete", "rules": twice}
        deleted = client.put("/api/fields/tier/lookup-rules", json=body)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["count"] == 0, "a delete batch ignores the values it carries"

        client.post(
            "/api/field-groups",
            json={"base_version": _version(client), "key": "g_ren", "name": "本地旧名"},
        )
        pack = _pack(groups=[{"key": "g_ren", "name": "分享包新名", "position": 0}])
        diff = client.post("/api/custom-fields/pack/preview", json=pack).json()
        assert diff["groups"] == [
            {"op": "=", "key": "g_ren", "name": "分享包新名", "local_name": "本地旧名"}
        ], "import keeps the local group, so the preview shows no change"
        assert _import_pack(client, pack).status_code == 200
        names = {
            g["key"]: g["name"] for g in client.get("/api/custom-fields/schema").json()["groups"]
        }
        assert names["g_ren"] == "本地旧名"


def test_r2_metadata_edits_answer_with_the_venue_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "Something", "sha256": "0" * 64}])
        aliases = [{"alias": "TGRS", "canonical_venue": "IEEE TGRS"}]
        saved = client.put(
            "/api/venue-aliases", json={"base_version": _version(client), "aliases": aliases}
        )
        assert saved.status_code == 200, saved.text
        patched = client.patch("/api/papers/p1/metadata", json={"venue": "TGRS"})
        assert patched.status_code == 200, patched.text
        got = client.get("/api/papers/p1").json()
        for answer in (patched.json(), got):
            assert (answer["venue_key"], answer["venue_label"]) == ("ieee tgrs", "IEEE TGRS")


# --- review round 2: what the other half of the review found --------------------------------


TOPICS = {
    "key": "topics",
    "label": "主题",
    "value_type": "multi_select",
    "allow_custom_values": True,
    "rule_mode": "lookup_with_override",
}
FOG = [{"key": "fog", "label": "Fog"}]


def _stamped_rows(field_key: str) -> dict[str, tuple[str, float]]:
    with closing(main.connect()) as db:
        rows = db.execute(
            "SELECT paper_id, value_json, updated_at FROM paper_field_values WHERE field_key = ?",
            (field_key,),
        ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def test_r2_an_option_added_later_takes_over_the_values_typed_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": f"p{i}", "venue": "CVPR" if i == 4 else ""} for i in range(1, 6)])
        made = client.post("/api/fields", json={"base_version": _version(client), **TOPICS})
        assert made.status_code == 201, made.text
        client.put("/api/papers/p1/fields", json={"values": {"topics": ["Fog", "Radar", "FOG"]}})
        client.put("/api/papers/p2/fields", json={"values": {"topics": ["Fog"]}})
        client.put("/api/papers/p3/fields", json={"values": {"topics": None}})
        client.put("/api/papers/p5/fields", json={"values": {"topics": ["Fog"]}})
        client.put("/api/papers/p5/fields", json={"reset": ["topics"]})
        rule = {"match_kind": "venue_norm", "pattern": "CVPR", "value": ["FOG"]}
        body = {"base_version": _version(client), "mode": "replace", "rules": [rule]}
        assert client.put("/api/fields/topics/lookup-rules", json=body).status_code == 200
        before = _stamped_rows("topics")

        body = {"base_version": _version(client), "options": FOG}
        assert client.put("/api/fields/topics", json=body).status_code == 200
        after = _stamped_rows("topics")
        assert after["p1"] == ('["fog", "Radar"]', before["p1"][1]), "rewritten, stamp kept"
        assert after["p2"] == ('["fog"]', before["p2"][1])
        assert after["p3"] == before["p3"] and after["p5"] == before["p5"], "clear and reset"
        rules = client.get("/api/fields/topics/lookup-rules").json()["rules"]
        assert [r["value"] for r in rules] == [["fog"]]

        remove = {"paper_ids": ["p1"], "field_key": "topics", "mode": "remove"}
        removed = client.post("/api/papers/batch/fields", json={**remove, "value": ["Fog"]})
        assert removed.json() == {"updated": 1}
        assert _stamped_rows("topics")["p1"][0] == '["Radar"]'
        client.post("/api/papers/batch/fields", json={**remove, "value": ["Radar"]})
        body = {"base_version": _version(client), "allow_custom_values": False}
        closed = client.put("/api/fields/topics", json=body)
        assert closed.status_code == 200, "an option named Fog covers the 'Fog' typed earlier"


def test_r2_a_pack_that_brings_the_option_rewrites_what_was_typed_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1"}])
        client.post("/api/fields", json={"base_version": _version(client), **TOPICS})
        client.put("/api/papers/p1/fields", json={"values": {"topics": ["fog", "Fog", "x"]}})
        stamp = _stamped_rows("topics")["p1"][1]
        field = {**TOPICS, "options": FOG}
        assert _import_pack(client, _pack(fields=[field])).status_code == 200
        assert _stamped_rows("topics")["p1"] == ('["fog", "x"]', stamp)


def test_23_a_pack_preview_reads_a_rule_typed_before_the_option_as_the_import_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'Fog' typed here before an option existed; the pack brings the option fog and ['fog']."""
    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "CVPR"}])
        client.post("/api/fields", json={"base_version": _version(client), **TOPICS})
        typed = {"match_kind": "venue_norm", "pattern": "CVPR", "value": ["Fog"]}
        body = {"base_version": _version(client), "mode": "replace", "rules": [typed]}
        assert client.put("/api/fields/topics/lookup-rules", json=body).status_code == 200
        pack = _pack(
            fields=[{**TOPICS, "options": FOG}],
            lookup_rules=[{"field_key": "topics", **typed, "value": ["fog"]}],
        )
        diff = client.post("/api/custom-fields/pack/preview", json=pack).json()
        assert diff["errors"] == []
        [table] = diff["rules"]
        assert (table["add"], table["change"], table["remove"], table["lines"]) == (0, 0, 0, [])
        assert table["conflict"] is False
        assert _import_pack(client, pack).json()["rules"] == {"topics": "unchanged"}

        # A rule that really differs still asks.
        other = {**typed, "pattern": "ICCV"}
        body = {"base_version": _version(client), "mode": "upsert", "rules": [other]}
        assert client.put("/api/fields/topics/lookup-rules", json=body).status_code == 200
        [table] = client.post("/api/custom-fields/pack/preview", json=pack).json()["rules"]
        assert table["conflict"] is True
        assert [(line["op"], line["pattern"]) for line in table["lines"]] == [("-", "ICCV")]


def test_r2_csv_errors_name_the_line_a_record_starts_on() -> None:
    tier = {
        "key": "tier",
        "label": "分区",
        "value_type": "single_select",
        "options": [{"key": "q1", "label": "一区", "order": 0, "tone": "ok"}],
    }
    _, invalid = cf.parse_rules(tier, None, 'venue,value\nCVPR,"zz\nmore"\n')
    assert [row["line"] for row in invalid] == [2]
    _, invalid = cf.parse_rules(tier, None, 'venue,value\nA,q1\n"B\nC",q1\nD,zz\n')
    assert [row["line"] for row in invalid] == [5]
    _, invalid = cf.clean_aliases(cf._alias_csv_rows('alias,canonical_venue\n"x\ny",\n'))
    assert invalid == ["第 2 行：名称需为 1–300 个字符"]


def test_r2_a_pack_estimates_rule_hits_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        venues = {"hit": "Journal 1", "manual_hit": "Journal 1", "manual": "Nature climate"}
        _add_papers([{"id": pid, "venue": venue} for pid, venue in venues.items()])
        _tier_field(client)
        for pid in ("manual_hit", "manual"):
            client.put(f"/api/papers/{pid}/fields", json={"values": {"tier": "q4"}})
        rule = {"match_kind": "venue_norm", "pattern": "Journal 1", "value": "q1"}
        tier = {**_pack_field("tier"), "rule_mode": "lookup_with_override"}
        pack = _pack(fields=[tier], lookup_rules=[{"field_key": "tier", **rule}])
        diff = client.post("/api/custom-fields/pack/preview", json=pack).json()
        assert diff["errors"] == []
        assert diff["estimated_matches"] == {"tier": 1}, "manual values are not rule hits"
        preview = client.post("/api/fields/tier/lookup-rules/preview", json={"rules": [rule]})
        assert preview.json()["matched"] == 1, "the same count the rule preview calls 命中"


def test_r2_venue_labels_show_no_entities_or_stray_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        venues = {
            "amp": "Computers &amp; Geosciences",
            "spaced": " Computers  &\tGeosciences ",
            "the": "The Remote Sensing of Environment",
        }
        _add_papers([{"id": pid, "venue": venue} for pid, venue in venues.items()])
        listed = {
            p["id"]: (p["venue_key"], p["venue_label"]) for p in client.get("/api/papers").json()
        }
        assert listed == {
            "amp": ("computers and geosciences", "Computers & Geosciences"),
            "spaced": ("computers and geosciences", "Computers & Geosciences"),
            "the": ("remote sensing of environment", "The Remote Sensing of Environment"),
        }


def test_23_a_row_shows_the_venue_as_written_minus_entities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """venue_label folds aliases for grouping; venue_text keeps the spelling the paper has."""
    with _on(tmp_path, monkeypatch) as client:
        venues = {
            "amp": "Ocean &amp; Coastal Management",
            "twice": "Earth &amp;amp; Space  Science",
            "plain": "CVPR",
        }
        _add_papers([*({"id": pid, "venue": v} for pid, v in venues.items()), {"id": "none"}])
        alias = {"alias": "Ocean & Coastal Management", "canonical_venue": "Ocean Coast Manag"}
        body = {"base_version": _version(client), "aliases": [alias]}
        assert client.put("/api/venue-aliases", json=body).status_code == 200
        listed = {
            p["id"]: (p.get("venue"), p["venue_label"], p["venue_text"])
            for p in client.get("/api/papers").json()
        }
        assert listed == {
            "amp": (venues["amp"], "Ocean Coast Manag", "Ocean & Coastal Management"),
            "twice": (venues["twice"], "Earth & Space Science", "Earth & Space Science"),
            "plain": ("CVPR", "CVPR", "CVPR"),
            "none": (None, "", ""),
        }
        assert client.get("/api/papers/amp").json()["venue_text"] == "Ocean & Coastal Management"


def test_r2_paper_lists_are_encoded_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fastapi.routing

    with _on(tmp_path, monkeypatch) as client:
        _add_papers([{"id": "p1", "venue": "期刊 · CVPR", "created_at": 2.0}, {"id": "p2"}])
        _tier_field(client)
        client.put("/api/papers/p1/fields", json={"values": {"tier": "q1"}})
        expected = client.get("/api/papers").json()
        detail = client.get("/api/papers/p1").json()

        def walked(_value: Any, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("the list went through jsonable_encoder")

        monkeypatch.setattr(fastapi.routing, "jsonable_encoder", walked)
        listed = client.get("/api/papers")
        assert listed.status_code == 200 and listed.json() == expected
        assert "期刊 · CVPR" in listed.text, "not escaped to \\u sequences"
        one = client.get("/api/papers/p1")
        assert one.status_code == 200 and one.json() == detail


# --- review round 3 ---------------------------------------------------------------------------


def test_r3_pack_import_keeps_positions_and_the_alias_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch) as client:
        top = cf.MAX_POSITION
        client.post(
            "/api/field-groups",
            json={"base_version": _version(client), "key": "gmax", "name": "满", "position": top},
        )
        made = client.post(
            "/api/fields",
            json={
                "base_version": _version(client),
                "key": "fmax",
                "label": "满",
                "value_type": "text",
                "position": top,
            },
        )
        assert made.status_code == 201, made.text
        pack = _pack(
            groups=[{"key": "gp1", "name": "一"}, {"key": "gp2", "name": "二"}],
            fields=[
                {"key": "fp1", "label": "f1", "value_type": "text"},
                {"key": "fp2", "label": "f2", "value_type": "text"},
            ],
        )
        assert _import_pack(client, pack).status_code == 200
        schema = client.get("/api/custom-fields/schema").json()
        positions = [g["position"] for g in schema["groups"]] + [
            f["position"] for f in schema["fields"]
        ]
        assert max(positions) == top, "every position stays within what PUT accepts"
        echoed = client.put(
            "/api/fields/fp2", json={"base_version": _version(client), "position": top}
        )
        assert echoed.status_code == 200, echoed.text

        monkeypatch.setattr(cf, "MAX_ALIASES", 2)
        aliases = [{"alias": f"J{i}", "canonical_venue": f"Journal {i}"} for i in range(3)]
        preview = client.post("/api/custom-fields/pack/preview", json=_pack(venue_aliases=aliases))
        assert "期刊别名最多 2 条" in preview.json()["errors"]
        refused = _import_pack(client, _pack(venue_aliases=aliases))
        assert refused.status_code == 422 and "期刊别名最多 2 条" in refused.json()["detail"]
        assert client.get("/api/venue-aliases").json()["aliases"] == []


def test_r3_hidden_fields_are_not_searched_and_venue_labels_unescape_twice() -> None:
    hidden = {"key": "grade", "value_type": "text", "display_mode": "hidden", "options": []}
    shown = {"key": "note", "value_type": "text", "display_mode": "detail_only", "options": []}
    projection = {"grade": {"value": "绝密甲等"}, "note": {"value": "公开"}}
    assert cf.search_text(projection, [hidden, shown]) == "公开"
    groups = cf.venue_groups([{"id": "p", "venue": "Computers &amp;amp; Geosciences"}], {})
    assert groups["p"]["venue_label"] == "Computers & Geosciences"


def test_r3_del_is_a_control_character_and_listings_show_clean_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tags_field = {
        "key": "tags",
        "label": "标签",
        "value_type": "multi_select",
        "allow_custom_values": True,
        "options": [],
    }
    with pytest.raises(Exception) as caught:
        cf.validate_value(tags_field, ["ok\x7f"])
    assert getattr(caught.value, "status_code", None) == 422, "the same rule clean_tags applies"
    with _on(tmp_path, monkeypatch) as client:
        _tier_field(client)
        _add_papers(
            [
                {"id": "u1", "venue": "Computers &amp;amp; Geosciences"},
                {"id": "u2", "venue": "Computers &amp; Geosciences"},
                {"id": "t1", "venue": "X", "sha256": "0" * 64},
                {"id": "t2", "venue": "Y", "sha256": "1" * 64},
            ]
        )
        preview = client.post("/api/fields/tier/lookup-rules/preview", json={"mode": "upsert"})
        first = preview.json()["unmatched"][0]
        assert (first["venue"], first["count"]) == ("Computers & Geosciences", 2)
        client.patch("/api/papers/t1/metadata", json={"tags": []})
        client.patch("/api/papers/t2/metadata", json={"tags": ["雷达"]})
        fields = client.get("/api/custom-fields/schema").json()["fields"]
        tags = next(field for field in fields if field["key"] == "tags")
        assert tags["value_count"] == 1, "an emptied list holds no value"


def test_r3_ci_saving_a_paper_never_rewrites_an_unchanged_tags_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mr-hetero-review P1: an explicit clear (null) met an empty payload tags list."""
    with _on(tmp_path, monkeypatch):
        with closing(main.connect()) as db, db:
            db.execute(
                "INSERT INTO paper_field_values VALUES ('p1', 'tags', 'null', 5.0), "
                "('p2', 'tags', '[\"雷达\"]', 6.0), ('p3', 'tags', ?, 7.0)",
                (cf.RESET_VALUE_JSON,),
            )
            for paper_id in ("p1", "p2", "p3"):
                cf.absorb_paper_tags(db, {"id": paper_id, "tags": []})
            cf.absorb_paper_tags(db, {"id": "p2", "tags": ["雷达"]})
        assert _value_rows("tags") == [
            ("p1", "tags", "null"),
            ("p2", "tags", '["雷达"]'),
            ("p3", "tags", cf.RESET_VALUE_JSON),
        ]
        with closing(main.connect()) as db:
            stamps = [
                row[0]
                for row in db.execute("SELECT updated_at FROM paper_field_values ORDER BY paper_id")
            ]
        assert stamps == [5.0, 6.0, 7.0], "no row restamped"
