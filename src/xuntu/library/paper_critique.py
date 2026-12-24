"""Critique: the user's verdict on a paper and the problems they found in it.

A verdict is one row per paper, carrying the key of a grade the user defined (`verdict_grades`,
佳 / 器 / 废 to start with). Each problem is anchored to a saved
highlight (PDF annotation or web highlight, both mirrored in the `highlights` table): the quote
and page or block are copied from that row on the server, never taken from the client, so every
problem points back at the original text. Papers whose grade is marked negative are left out of
「寻之」 library retrieval, comparison picking and cross-paper insights by default
(`flagged_paper_ids`); a positive grade is a grade, not a problem, and hides nothing.

Between the two, a `reference_only` grade (器) is for a document worth keeping for what it can be
used for (a checklist, a standard, a survey) and not for what it argues: it stays findable, and
「寻之」 is told so every time it comes up.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from xuntu.core import reading_events
from xuntu.core.paper_types import PaperRecord
from xuntu.library.answers import CritiqueSummary, Grade

CRITIQUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_verdicts (
    paper_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_problems (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    highlight_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('wrong', 'doubtful')),
    note TEXT NOT NULL DEFAULT '',
    quote TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_problems_paper ON paper_problems (paper_id);
CREATE TABLE IF NOT EXISTS verdict_grades (
    key TEXT PRIMARY KEY,
    seal TEXT NOT NULL,
    label TEXT NOT NULL,
    negative INTEGER NOT NULL,
    position INTEGER NOT NULL,
    reference_only INTEGER NOT NULL DEFAULT 0
);
INSERT INTO verdict_grades (key, seal, label, negative, reference_only, position)
SELECT * FROM (VALUES
    ('good', '佳', '好评', 0, 0, 0),
    ('tool', '器', '工具', 0, 1, 1),
    ('trash', '废', '垃圾堆', 1, 0, 2))
WHERE NOT EXISTS (SELECT 1 FROM verdict_grades);
"""
MAX_GRADES = 8

# "" = not classified: a 朱批 can be just ✗ or ？ with a note.
Kind = Literal["", "factual", "method", "overclaim", "logic", "citation", "irreproducible"]
Severity = Literal["wrong", "doubtful"]

# Grades that shipped before they became user-defined: a verdict carrying one of these keys stays
# readable (and importable) even when the user no longer offers it.
BUILTIN_GRADES: dict[str, tuple[str, str, bool, bool]] = {
    "good": ("佳", "好评", False, False),
    "tool": ("器", "工具", False, True),
    "doubtful": ("疑", "存疑", True, False),
    "flawed": ("误", "有硬伤", True, False),
    "trash": ("废", "垃圾堆", True, False),
}
KIND_LABELS = {
    "factual": "事实或数据错误",
    "method": "方法缺陷",
    "overclaim": "结论夸大",
    "logic": "逻辑漏洞",
    "citation": "引用不实",
    "irreproducible": "不可复现",
}
SEVERITY_LABELS = {"wrong": "绝对错误", "doubtful": "存疑"}


def _add_reference_grade(db: sqlite3.Connection) -> None:
    """A library from before `reference_only` gets the column, and 器 once, after its own grades."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(verdict_grades)")}
    if not columns or "reference_only" in columns:
        return
    db.execute("ALTER TABLE verdict_grades ADD COLUMN reference_only INTEGER NOT NULL DEFAULT 0")
    rows = db.execute("SELECT key, seal, position FROM verdict_grades").fetchall()
    # The user may have made their own 器, or filled the dialog: then theirs stand as they are.
    if len(rows) < MAX_GRADES and not any(row[0] == "tool" or row[1] == "器" for row in rows):
        db.execute(
            "INSERT INTO verdict_grades (key, seal, label, negative, reference_only, position)"
            " VALUES ('tool', '器', '工具', 0, 1, ?)",
            (max((row[2] for row in rows), default=-1) + 1,),
        )


def ensure_tables(db: sqlite3.Connection) -> None:
    _add_reference_grade(db)
    db.executescript(CRITIQUE_SCHEMA)
    created = db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'paper_verdicts'"
    ).fetchone()[0]
    if "CHECK (verdict" in created:
        # A table made while the grades were fixed carries a CHECK on them. SQLite cannot drop a
        # constraint, so the rows are copied into a table without it, in a single transaction.
        db.executescript(
            "BEGIN;"
            "ALTER TABLE paper_verdicts RENAME TO paper_verdicts_fixed_grades;"
            + CRITIQUE_SCHEMA
            + "INSERT INTO paper_verdicts SELECT paper_id, verdict, reason, updated_at"
            " FROM paper_verdicts_fixed_grades;"
            "DROP TABLE paper_verdicts_fixed_grades;"
            "COMMIT;"
        )


def _has_tables(db: sqlite3.Connection) -> bool:
    """Read-only callers (「寻之」 tools, insights) may open a database init_db never touched."""
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'verdict_grades'"
        ).fetchone()
        is not None
    )


def _grade(
    key: str, seal: str, label: str, negative: object, reference_only: object = False
) -> Grade:
    return {
        "key": key,
        "seal": seal,
        "label": label,
        "negative": bool(negative),
        "reference_only": bool(reference_only),
    }


def grades(db: sqlite3.Connection) -> list[Grade]:
    """The grades the user offers, in their order."""
    return [
        _grade(*row)
        for row in db.execute(
            "SELECT key, seal, label, negative, reference_only FROM verdict_grades"
            " ORDER BY position, key"
        )
    ]


def grade_map(db: sqlite3.Connection) -> dict[str, Grade]:
    """Every grade a verdict may carry: the built-in ones, overridden by the user's."""
    known = {key: _grade(key, *builtin) for key, builtin in BUILTIN_GRADES.items()}
    known.update({grade["key"]: grade for grade in grades(db)})
    return known


def _resolve(known: dict[str, Grade], key: str) -> Grade:
    # ponytail: an undefined key cannot be written (PUT and import both check); if one appears
    # anyway it reads as negative, so 「寻之」 never leans on a judgement nobody can read.
    return known.get(key) or _grade(key, "？", key, True)


def flagged_paper_ids(db: sqlite3.Connection) -> set[str]:
    """Papers the user judged against: excluded from retrieval and insights by default."""
    if not _has_tables(db):
        return set()
    known = grade_map(db)
    return {
        paper_id
        for paper_id, key in db.execute("SELECT paper_id, verdict FROM paper_verdicts")
        if _resolve(known, key)["negative"]
    }


def verdicts(db: sqlite3.Connection) -> dict[str, CritiqueSummary]:
    """paper_id → {verdict, grade, reason, problem_count} for every paper with either."""
    known = grade_map(db)
    out: dict[str, CritiqueSummary] = {
        row[0]: {
            "verdict": row[1],
            "grade": _resolve(known, row[1]),
            "reason": row[2],
            "problem_count": 0,
        }
        for row in db.execute("SELECT paper_id, verdict, reason FROM paper_verdicts")
    }
    for paper_id, count in db.execute(
        "SELECT paper_id, COUNT(*) FROM paper_problems GROUP BY paper_id"
    ):
        out.setdefault(paper_id, {"verdict": None, "grade": None, "reason": "", "problem_count": 0})
        out[paper_id]["problem_count"] = count
    return out


def _highlight(db: sqlite3.Connection, paper_id: str, highlight_id: str) -> sqlite3.Row | None:
    return db.execute(
        """
        SELECT h.quote, h.locator_json FROM highlights h
        JOIN material_snapshots ms ON ms.id = h.snapshot_id
        WHERE ms.material_id = ? AND h.id = ?
        """,
        (paper_id, highlight_id),
    ).fetchone()


def _location(locator: dict[str, Any]) -> str:
    """Where a highlight sits, in the reader's terms: PDF page, or web block id."""
    position = locator.get("position") or {}
    if isinstance(position, dict) and isinstance(position.get("pageIndex"), int):
        label = locator.get("pageLabel") or position["pageIndex"] + 1
        return f"p.{label}"
    block = locator.get("blockId")
    return f"段落 {block}" if isinstance(block, str) and block else ""


def quote_and_place(
    db: sqlite3.Connection, paper_id: str, highlight_id: str
) -> tuple[str, str] | None:
    """A saved highlight's text and where it sits; None when this document has no such highlight."""
    row = _highlight(db, paper_id, highlight_id)
    return (row["quote"], _location(json.loads(row["locator_json"]))) if row else None


def paper_critique(db: sqlite3.Connection, paper_id: str) -> dict[str, Any]:
    """The verdict and problems for one paper, for the reader and for 「寻之」."""
    verdict = db.execute(
        "SELECT verdict, reason, updated_at FROM paper_verdicts WHERE paper_id = ?", (paper_id,)
    ).fetchone()
    problems = []
    for row in db.execute(
        "SELECT * FROM paper_problems WHERE paper_id = ? ORDER BY created_at", (paper_id,)
    ).fetchall():
        item = dict(row)
        # The highlight may have been deleted since: the copied quote stays, the jump does not.
        item["anchored"] = _highlight(db, paper_id, row["highlight_id"]) is not None
        problems.append(item)
    judged = None
    if verdict:
        judged = {
            "verdict": verdict[0],
            "grade": _resolve(grade_map(db), verdict[0]),
            "reason": verdict[1],
            "updated_at": verdict[2],
        }
    return {"verdict": judged, "problems": problems}


def critique_summary(db: sqlite3.Connection, paper_id: str) -> str | None:
    """One paragraph a model must repeat before using this paper; None when there is nothing."""
    if not _has_tables(db):
        return None
    critique = paper_critique(db, paper_id)
    # A positive grade is not a caveat: only a negative or reference-only one, or a marked
    # problem, is repeated.
    verdict = critique["verdict"]
    if verdict and not (verdict["grade"]["negative"] or verdict["grade"]["reference_only"]):
        verdict = None
    if not verdict and not critique["problems"]:
        return None
    parts = []
    if verdict:
        reason = f"，理由：{verdict['reason']}" if verdict["reason"] else ""
        use = (
            "（只当清单、标准或工具查用，不作论证依据）"
            if verdict["grade"]["reference_only"]
            else ""
        )
        parts.append(f"用户判定为「{verdict['grade']['label']}」{use}{reason}")
    for problem in critique["problems"][:12]:
        label = SEVERITY_LABELS[problem["severity"]]
        if problem["kind"]:
            label += f"·{KIND_LABELS[problem['kind']]}"
        where = f"（{problem['location']}）" if problem["location"] else ""
        note = f"：{problem['note']}" if problem["note"] else ""
        parts.append(f"{label}{where}「{problem['quote'][:120]}」{note}")
    return "；".join(parts)


def mark_problem(
    db: sqlite3.Connection,
    paper_id: str,
    highlight_id: str,
    *,
    severity: str,
    kind: str = "",
    note: str = "",
) -> None:
    """One 朱批 per highlight: marking a marked highlight again only sets its severity."""
    highlight = quote_and_place(db, paper_id, highlight_id)
    if highlight is None:
        raise HTTPException(409, "找不到这条高亮：请等高亮保存完成后再标为问题")
    now = time.time()
    # One statement, so two quick clicks cannot both insert (SQLite serialises writes).
    inserted = db.execute(
        """
        INSERT INTO paper_problems (id, paper_id, highlight_id, kind, severity, note,
            quote, location, created_at, updated_at)
        SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        WHERE NOT EXISTS (
            SELECT 1 FROM paper_problems WHERE paper_id = ? AND highlight_id = ?
        )
        """,
        (
            uuid.uuid4().hex,
            paper_id,
            highlight_id,
            kind,
            severity,
            note.strip(),
            *highlight,
            now,
            now,
            paper_id,
            highlight_id,
        ),
    )
    if inserted.rowcount == 0:
        db.execute(
            "UPDATE paper_problems SET severity = ?, updated_at = ? "
            "WHERE paper_id = ? AND highlight_id = ?",
            (severity, now, paper_id, highlight_id),
        )


class VerdictBody(BaseModel):
    """Partial: the seal and the 判语 are saved independently, so their writes commute.

    `verdict` omitted keeps it, null clears it (and its reason); `reason` omitted keeps it.
    """

    model_config = ConfigDict(extra="forbid")
    verdict: str | None = Field(default=None, max_length=40)
    reason: str | None = Field(default=None, max_length=500)


class GradeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: str = Field(default="", max_length=40)  # "" = a new grade
    seal: str = Field(min_length=1, max_length=1)
    label: str = Field(min_length=1, max_length=12)
    negative: bool = False
    reference_only: bool = False

    @model_validator(mode="after")
    def _one_consequence(self) -> GradeBody:
        if self.negative and self.reference_only:
            raise ValueError("一个等级不能既算「问题」又算「工具」")
        return self


class GradesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grades: list[GradeBody] = Field(min_length=1, max_length=MAX_GRADES)


class ProblemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    highlight_id: str = Field(min_length=1, max_length=128)
    kind: Kind = ""
    severity: Severity = "wrong"
    note: str = Field(default="", max_length=2000)


class ProblemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind | None = None
    severity: Severity | None = None
    note: str | None = Field(default=None, max_length=2000)


_GONE = "这条朱批已不存在（可能已在别处删除），已刷新"


def create_critique_router(
    *, connect: Callable[[], sqlite3.Connection], get_paper: Callable[[str], PaperRecord]
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.get("/critique")
    def get_critique(ident: str):
        get_paper(ident)
        with closing(connect()) as db:
            return paper_critique(db, ident)

    @router.put("/verdict")
    def put_verdict(ident: str, body: VerdictBody):
        get_paper(ident)
        reason = body.reason.strip() if body.reason is not None else None
        with closing(connect()) as db, db:
            if body.verdict is not None:
                if body.verdict not in grade_map(db):
                    raise HTTPException(422, "没有这个判定等级，请刷新后重试")
                db.execute(
                    """
                    INSERT INTO paper_verdicts (paper_id, verdict, reason, updated_at)
                    VALUES (?, ?, COALESCE(?, ''), ?)
                    ON CONFLICT(paper_id) DO UPDATE SET verdict = excluded.verdict,
                        reason = COALESCE(?, paper_verdicts.reason),
                        updated_at = excluded.updated_at
                    """,
                    (ident, body.verdict, reason, time.time(), reason),
                )
                reading_events.record(db, "grade", ident, [ident])
            elif "verdict" in body.model_fields_set:
                db.execute("DELETE FROM paper_verdicts WHERE paper_id = ?", (ident,))
            elif reason is not None:
                # A 判语 belongs to a verdict: with none set this changes nothing.
                db.execute(
                    "UPDATE paper_verdicts SET reason = ?, updated_at = ? WHERE paper_id = ?",
                    (reason, time.time(), ident),
                )
            return paper_critique(db, ident)

    @router.post("/problems", status_code=201)
    def add_problem(ident: str, body: ProblemBody):
        get_paper(ident)
        with closing(connect()) as db, db:
            marked = db.execute(
                "SELECT 1 FROM paper_problems WHERE paper_id = ? AND highlight_id = ?",
                (ident, body.highlight_id),
            ).fetchone()
            mark_problem(
                db,
                ident,
                body.highlight_id,
                severity=body.severity,
                kind=body.kind,
                note=body.note,
            )
            if marked is None:  # A 朱批 is a highlight the reader made; marking again is not.
                reading_events.record(db, "highlight", ident, [f"problem:{body.highlight_id}"])
            return paper_critique(db, ident)

    @router.patch("/problems/{problem_id}")
    def edit_problem(ident: str, problem_id: str, body: ProblemPatch):
        get_paper(ident)
        changes = body.model_dump(exclude_none=True)
        assignments = "".join(f"{key} = ?, " for key in changes)
        with closing(connect()) as db, db:
            updated = db.execute(
                f"UPDATE paper_problems SET {assignments}updated_at = ? "
                "WHERE id = ? AND paper_id = ?",
                (*changes.values(), time.time(), problem_id, ident),
            )
            if updated.rowcount == 0:
                raise HTTPException(404, _GONE)
            return paper_critique(db, ident)

    @router.delete("/problems/{problem_id}")
    def delete_problem(ident: str, problem_id: str):
        get_paper(ident)
        with closing(connect()) as db, db:
            deleted = db.execute(
                "DELETE FROM paper_problems WHERE id = ? AND paper_id = ?", (problem_id, ident)
            )
            if deleted.rowcount == 0:
                raise HTTPException(404, _GONE)
            return paper_critique(db, ident)

    grades_router = APIRouter(prefix="/api/verdict-grades")

    @grades_router.get("")
    def get_grades():
        with closing(connect()) as db:
            return grades(db)

    @grades_router.put("")
    def put_grades(body: GradesBody):
        """Replaces the offered grades. One still stamped on a document cannot be dropped."""
        rows = [
            (
                grade.key or uuid.uuid4().hex[:8],
                grade.seal,
                grade.label,
                grade.negative,
                grade.reference_only,
                position,
            )
            for position, grade in enumerate(body.grades)
        ]
        kept = {row[0] for row in rows}
        if len(kept) != len(rows):
            raise HTTPException(422, "判定等级重复，请刷新后重试")
        with closing(connect()) as db, db:
            for old in grades(db):
                if old["key"] in kept:
                    continue
                used = db.execute(
                    "SELECT COUNT(*) FROM paper_verdicts WHERE verdict = ?", (old["key"],)
                ).fetchone()[0]
                if used:
                    raise HTTPException(
                        409,
                        f"还有 {used} 篇文档盖着「{old['seal']}」，先撤销这些判定再删除这个等级",
                    )
            db.execute("DELETE FROM verdict_grades")
            db.executemany(
                "INSERT INTO verdict_grades (key, seal, label, negative, reference_only, position)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            return grades(db)

    root = APIRouter()
    root.include_router(router)
    root.include_router(grades_router)
    return root
