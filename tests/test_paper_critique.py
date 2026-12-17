"""Problem papers: verdicts, problems anchored to saved highlights, and default exclusion."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from xuntu import main
from xuntu.library import paper_critique

ARTICLE = """
<html><body><article><h1>{title}</h1>
<p>The method beats every baseline by a wide margin on all benchmarks.</p>
</article></body></html>
"""


def _import(client: TestClient, title: str) -> str:
    paper = client.post(
        "/api/web/import-content",
        json={"content": ARTICLE.format(title=title), "format": "html", "title": title},
    )
    assert paper.status_code == 201, paper.text
    return paper.json()["id"]


def test_problems_anchor_to_saved_highlights_and_flagged_papers_leave_retrieval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    with TestClient(main.app) as client:
        bad = _import(client, "Overclaiming paper")
        good = _import(client, "Careful paper")

        block = next(
            b
            for b in client.get(f"/api/papers/{bad}/web-snapshot").json()["blocks"]
            if b["kind"] == "paragraph"
        )
        quote = "beats every baseline"
        start = block["text"].index(quote)
        saved = client.put(
            f"/api/papers/{bad}/web-highlights",
            json={
                "base_version": 0,
                "highlights": [
                    {
                        "id": "hl-1",
                        "blockId": block["block_id"],
                        "start": start,
                        "end": start + len(quote),
                        "quote": quote,
                        "color": "#ff6666",
                        "comment": "",
                    }
                ],
            },
        )
        assert saved.status_code == 200, saved.text

        # A problem must point at a saved highlight; quote and place come from that row.
        missing = client.post(
            f"/api/papers/{bad}/problems", json={"highlight_id": "nope", "kind": "overclaim"}
        )
        assert missing.status_code == 409
        # ✗ straight from the highlight menu: no kind, no note yet.
        added = client.post(f"/api/papers/{bad}/problems", json={"highlight_id": "hl-1"})
        assert added.status_code == 201, added.text
        [problem] = added.json()["problems"]
        assert problem["quote"] == quote
        assert problem["location"] == f"段落 {block['block_id']}"
        assert problem["severity"] == "wrong" and problem["kind"] == ""
        assert problem["anchored"] is True

        edited = client.patch(
            f"/api/papers/{bad}/problems/{problem['id']}",
            json={"severity": "doubtful", "note": "只比了两个旧基线"},
        )
        assert edited.json()["problems"][0]["severity"] == "doubtful"
        # Marking the same highlight again only switches the mark: one 朱批 per highlight.
        again = client.post(
            f"/api/papers/{bad}/problems", json={"highlight_id": "hl-1", "severity": "wrong"}
        )
        [problem] = again.json()["problems"]
        assert problem["severity"] == "wrong" and problem["note"] == "只比了两个旧基线"
        gone = client.patch(f"/api/papers/{bad}/problems/nope", json={"note": "x"})
        assert gone.status_code == 404
        assert client.delete(f"/api/papers/{bad}/problems/nope").status_code == 404

        verdict = client.put(
            f"/api/papers/{bad}/verdict", json={"verdict": "trash", "reason": "结论夸大"}
        )
        assert verdict.json()["verdict"]["verdict"] == "trash"
        # Seal and 判语 are saved independently, so either write leaves the other intact.
        resealed = client.put(f"/api/papers/{bad}/verdict", json={"verdict": "flawed"})
        assert resealed.json()["verdict"]["reason"] == "结论夸大"
        reasoned = client.put(f"/api/papers/{bad}/verdict", json={"reason": " 结论夸大 "})
        assert reasoned.json()["verdict"]["verdict"] == "flawed"
        client.put(f"/api/papers/{bad}/verdict", json={"verdict": "trash"})
        listed = {p["id"]: p["critique"] for p in client.get("/api/papers").json()}
        assert listed[bad] == {
            "verdict": "trash",
            "grade": {
                "key": "trash",
                "seal": "废",
                "label": "垃圾堆",
                "negative": True,
                "reference_only": False,
            },
            "reason": "结论夸大",
            "problem_count": 1,
        }
        assert listed[good] is None

        # 好评 is a grade, not a problem: the paper stays in retrieval and carries no caveat.
        praised = client.put(f"/api/papers/{good}/verdict", json={"verdict": "good"})
        assert praised.json()["verdict"]["verdict"] == "good"
        with closing(main.connect()) as db:
            assert paper_critique.flagged_paper_ids(db) == {bad}
            assert paper_critique.critique_summary(db, good) is None

        # 「寻之」: the flagged paper is hidden from the overview, and reading it by id
        # carries the user's verdict and anchored problem.
        returned: dict[str, object] = {}

        def model(messages, _info: AgentInfo):
            for msg in messages:
                for part in getattr(msg, "parts", []):
                    if getattr(part, "part_kind", None) == "tool-return":
                        returned[part.tool_name] = part.content
            if len(returned) == 2:
                return ModelResponse(parts=[TextPart(content="完成")])
            return ModelResponse(
                parts=[
                    ToolCallPart(tool_name="list_library_overview", args={}),
                    ToolCallPart(tool_name="inspect_paper_detail", args={"paper_id": bad}),
                ]
            )

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(model))
        reply = client.post("/api/agent/chat", json={"message": "看看我的文献库"})
        assert reply.status_code == 200, reply.text
        overview = returned["list_library_overview"]
        overview = json.loads(overview) if isinstance(overview, str) else overview
        assert [p["id"] for p in overview["papers"]] == [good]
        assert overview["stats"]["flagged_papers_hidden"] == 1
        detail = returned["inspect_paper_detail"]
        detail = json.loads(detail) if isinstance(detail, str) else detail
        assert "垃圾堆" in detail["user_critique"] and "只比了两个旧基线" in detail["user_critique"]

        # Clearing the verdict brings the paper back; deleting it removes its critique.
        client.put(f"/api/papers/{bad}/verdict", json={"verdict": None})
        assert client.get(f"/api/papers/{bad}/critique").json()["verdict"] is None
        assert client.delete(f"/api/papers/{bad}").status_code in {200, 204}
        client.put(f"/api/papers/{good}/verdict", json={"verdict": None})
        assert client.get(f"/api/papers/{good}/critique").json() == {
            "verdict": None,
            "problems": [],
        }


def test_grades_are_the_users_own_and_a_stamped_one_cannot_be_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    with TestClient(main.app) as client:
        paper = _import(client, "Any document")
        offered = client.get("/api/verdict-grades").json()
        assert [(g["key"], g["seal"], g["negative"]) for g in offered] == [
            ("good", "佳", False),
            ("tool", "器", False),
            ("trash", "废", True),
        ]
        saved = client.put(
            "/api/verdict-grades",
            json={
                "grades": [
                    *offered,
                    {"seal": " 精 ", "label": "精读"},
                    {"seal": "水", "label": "灌水", "negative": True},
                ]
            },
        )
        assert saved.status_code == 200, saved.text
        fine, thin = saved.json()[3:]
        assert (fine["seal"], fine["negative"], thin["negative"]) == ("精", False, True)

        # The grade decides whether the document is a problem one, not its name.
        stamped = client.put(f"/api/papers/{paper}/verdict", json={"verdict": thin["key"]})
        assert stamped.json()["verdict"]["grade"] == thin
        with closing(main.connect()) as db:
            assert paper_critique.flagged_paper_ids(db) == {paper}
            assert "灌水" in (paper_critique.critique_summary(db, paper) or "")
        client.put(f"/api/papers/{paper}/verdict", json={"verdict": fine["key"]})
        with closing(main.connect()) as db:
            assert paper_critique.flagged_paper_ids(db) == set()
            assert paper_critique.critique_summary(db, paper) is None

        # A grade still on a document cannot be dropped; an undefined one cannot be stamped.
        dropped = client.put("/api/verdict-grades", json={"grades": offered})
        assert dropped.status_code == 409 and "精" in dropped.json()["detail"]
        assert len(client.get("/api/verdict-grades").json()) == 5
        assert (
            client.put(f"/api/papers/{paper}/verdict", json={"verdict": "nope"}).status_code == 422
        )
        assert client.put("/api/verdict-grades", json={"grades": []}).status_code == 422
        assert (
            client.put(
                "/api/verdict-grades", json={"grades": [{"seal": "两字", "label": "x"}]}
            ).status_code
            == 422
        )
        client.put(f"/api/papers/{paper}/verdict", json={"verdict": None})
        assert client.put("/api/verdict-grades", json={"grades": offered}).json() == offered


def test_a_verdict_table_with_fixed_grades_is_rebuilt_with_its_rows() -> None:
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE paper_verdicts (paper_id TEXT PRIMARY KEY,"
        " verdict TEXT NOT NULL CHECK (verdict IN ('doubtful', 'flawed', 'trash')),"
        " reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL);"
        "INSERT INTO paper_verdicts VALUES ('p1', 'flawed', 'r', 1.0);"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO paper_verdicts VALUES ('p2', 'good', '', 2.0)")

    paper_critique.ensure_tables(db)
    paper_critique.ensure_tables(db)  # already rebuilt: nothing to do, grades seeded once
    db.execute("INSERT INTO paper_verdicts VALUES ('p2', 'good', '', 2.0)")
    rows = db.execute("SELECT paper_id, verdict, reason FROM paper_verdicts ORDER BY 1").fetchall()
    assert rows == [("p1", "flawed", "r"), ("p2", "good", "")]
    # 误 is no longer offered, yet a document that carries it still reads as a problem one.
    assert [g["seal"] for g in paper_critique.grades(db)] == ["佳", "器", "废"]
    assert paper_critique.flagged_paper_ids(db) == {"p1"}
    assert paper_critique.verdicts(db)["p1"]["grade"]["label"] == "有硬伤"
    db.close()


def _grades_before_reference_only(*rows: tuple[str, str, str, int, int]) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE verdict_grades (key TEXT PRIMARY KEY, seal TEXT NOT NULL,"
        " label TEXT NOT NULL, negative INTEGER NOT NULL, position INTEGER NOT NULL)"
    )
    db.executemany("INSERT INTO verdict_grades VALUES (?, ?, ?, ?, ?)", rows)
    return db


def test_an_existing_library_gets_the_tool_grade_once_and_keeps_its_own() -> None:
    db = _grades_before_reference_only(("good", "佳", "好评", 0, 0), ("x1", "水", "灌水", 1, 1))
    paper_critique.ensure_tables(db)
    assert [(g["seal"], g["negative"], g["reference_only"]) for g in paper_critique.grades(db)] == [
        ("佳", False, False),
        ("水", True, False),
        ("器", False, True),
    ]
    # Dropped by the user: the next start does not bring it back.
    db.execute("DELETE FROM verdict_grades WHERE key = 'tool'")
    paper_critique.ensure_tables(db)
    assert [g["seal"] for g in paper_critique.grades(db)] == ["佳", "水"]
    db.close()

    # A 器 the user already made, or a full set of eight, stands as it is.
    mine = _grades_before_reference_only(("k", "器", "我的", 0, 0))
    paper_critique.ensure_tables(mine)
    assert [(g["label"], g["reference_only"]) for g in paper_critique.grades(mine)] == [
        ("我的", False)
    ]
    mine.close()
    full = _grades_before_reference_only(*((f"k{i}", "一", "x", 0, i) for i in range(8)))
    paper_critique.ensure_tables(full)
    assert len(paper_critique.grades(full)) == 8
    full.close()


def test_a_tool_stays_findable_and_says_so_every_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()

    with TestClient(main.app) as client:
        checklist = _import(client, "Checklist paper")
        plain = _import(client, "Plain paper")
        client.put(
            f"/api/papers/{checklist}/verdict", json={"verdict": "tool", "reason": "只有清单"}
        )
        with closing(main.connect()) as db:
            assert paper_critique.flagged_paper_ids(db) == set()

        returned: list[object] = []

        def model(messages, _info: AgentInfo):
            for part in messages[-1].parts:
                if part.part_kind == "tool-return":
                    returned.append(part.content)
            if returned:
                return ModelResponse(parts=[TextPart(content="完成")])
            call = ToolCallPart(tool_name="search_local_library", args={"query": "every baseline"})
            return ModelResponse(parts=[call])

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(model))
        reply = client.post("/api/agent/chat", json={"message": "找基线"})
        assert reply.status_code == 200, reply.text
        found = json.loads(returned[0]) if isinstance(returned[0], str) else returned[0]
        hits = {hit["paper_id"]: hit for hit in found["hits"]}
        assert set(hits) == {checklist, plain}
        assert "不作论证依据" in hits[checklist]["user_critique"]
        assert "只有清单" in hits[checklist]["user_critique"]
        assert "user_critique" not in hits[plain]

        # One grade, one consequence.
        both = {"seal": "乱", "label": "x", "negative": True, "reference_only": True}
        assert client.put("/api/verdict-grades", json={"grades": [both]}).status_code == 422
