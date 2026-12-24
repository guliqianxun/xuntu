"""Invariant: `papers.payload` is read and written in one place, `core/paper_records.py`.

Rule: AGENTS.md §7. Incident (#94): 57 places in 30 files read the JSON with their own SQL and 13
wrote it, so what a stored value may be was up to each of them. One paper with the year `NaN`, taken
in from a bundle, and `/api/papers` answered 500 for the whole library.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

RULE = "paper-records"
SRC = Path(__file__).resolve().parents[2] / "src" / "xuntu"
# The door itself, and migrations of the past: those are never rewritten.
EXEMPT = ("core/paper_records.py", "core/schema_migrations.py")

TABLE = r"(\w+\.)?[\"'`\[]?papers\b"
PAPERS = re.compile(rf"\b(from|join)\s+([\w\s.]+,\s*)*{TABLE}", re.IGNORECASE)
WRITES = re.compile(rf"\b(into|update(\s+or\s+\w+)?)\s+{TABLE}", re.IGNORECASE)
PAYLOAD = re.compile(
    r"\bpayload\b|\bselect\s+(distinct\s+)?([\w.]+\s*,\s*)*(\w+\.)?\*", re.IGNORECASE
)


def _text(node: ast.AST) -> str:
    """The constant text of a string, an f-string or strings added together."""
    parts = (n.value for n in ast.walk(node) if isinstance(n, ast.Constant))
    return " ".join(part for part in parts if isinstance(part, str))


def direct_access(root: Path) -> list[str]:
    """Every SQL text under `root` that reads or writes the papers' JSON, and every call that has
    a helper read the whole table (`fetch_dicts(db, "papers", …)`). Asking whether a paper is
    there, listing ids and deleting a paper are no business of the door's. A table named only at
    run time is not seen."""
    found: dict[tuple[str, int], str] = {}
    for path in sorted(root.rglob("*.py")):
        file = path.relative_to(root).as_posix()
        if file in EXEMPT:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            does = ""
            if isinstance(node, ast.Constant | ast.JoinedStr | ast.BinOp):
                text = _text(node)
                if WRITES.search(text):
                    does = "writes"
                elif PAPERS.search(text) and PAYLOAD.search(text):
                    does = "reads"
            elif isinstance(node, ast.Call) and ast.unparse(node.func).endswith("fetch_dicts"):
                given = [*node.args, *(keyword.value for keyword in node.keywords)]
                if any(isinstance(arg, ast.Constant) and arg.value == "papers" for arg in given):
                    does = "reads"
            if does:
                found.setdefault((file, node.lineno), does)
    return [
        f"{file}:{line} [{RULE}] {does} papers.payload itself: use xuntu.core.paper_records"
        for (file, line), does in sorted(found.items())
    ]


def test_papers_go_through_one_door() -> None:
    found = direct_access(SRC)
    assert not found, f"{len(found)} places\n" + "\n".join(found)
    assert all((SRC / file).is_file() for file in EXEMPT)


@pytest.mark.parametrize(
    ("source", "does"),
    [
        ("db.execute('SELECT payload FROM papers WHERE id = ?', (i,))", "reads"),
        ("rows(db, '''\n  SELECT p.payload AS x\n  FROM a LEFT JOIN papers p ON p.id = a.id''')", "reads"),
        ("db.execute(\"SELECT id FROM papers WHERE json_extract(payload, '$.sha256') = ?\")", "reads"),
        ("db.execute('SELECT * FROM papers')", "reads"),
        ("db.execute(f'SELECT id, payload FROM papers {where}')", "reads"),
        ("db.execute('SELECT id, payload ' + 'FROM papers')", "reads"),
        ("fetch_dicts(db, 'papers', 'id')", "reads"),
        ("fetch_dicts(db, table_name='papers')", "reads"),
        ("db.execute('SELECT DISTINCT * FROM papers')", "reads"),
        ("db.execute('SELECT a.id, p.* FROM a, papers p')", "reads"),
        ("db.execute('SELECT payload FROM main.\"papers\"')", "reads"),
        ("db.execute('INSERT INTO papers VALUES (?, ?)')", "writes"),
        ("db.execute('INSERT OR REPLACE INTO papers (id, payload) VALUES (?, ?)')", "writes"),
        ("db.execute('update papers set payload = ?')", "writes"),
        ("db.execute('UPDATE OR REPLACE papers SET payload = ?')", "writes"),
        ("db.execute('INSERT INTO main.papers VALUES (?, ?)')", "writes"),
        ("db.execute('SELECT 1 FROM papers WHERE id = ?', (i,))", None),
        ("db.execute('SELECT id FROM papers')", None),
        ("db.execute('SELECT COUNT(*) FROM papers')", None),
        ("db.execute('DELETE FROM papers WHERE id = ?', (i,))", None),
        ("db.execute('SELECT payload FROM parse_jobs WHERE paper_id = ?', (i,))", None),
        ("db.execute('CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')", None),
        ("table_exists(db, 'papers')", None),
    ],
)  # fmt: skip
def test_each_way_past_the_door_is_caught(tmp_path: Path, source: str, does: str | None) -> None:
    (tmp_path / "a.py").write_text(f"\n{source}\n", encoding="utf-8")
    found = direct_access(tmp_path)
    assert [line.split("] ")[1].split()[0] for line in found] == ([does] if does else [])
    assert all(line.startswith("a.py:2 ") for line in found)
