"""Invariant: a source file has at most 1,500 lines and a function at most 300. What was already over
when this check came in is listed below with its size, and that number may only go down.

Rule: AGENTS.md §7. Incident (#94): #36 and #37 split the two readers and froze which way imports
point, but nothing held their size: PaperReader.tsx went from 1,581 lines back up to 1,734 and
WebArticleReader.tsx from 1,107 to 1,354.

A listed number is exact. Whoever makes one of these smaller writes the new number in the same
commit, or the next change could grow it back unseen. The frontend twin is
apps/web/tests/test-file-size.mjs.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

RULE = "file-size"
SRC = Path(__file__).resolve().parents[2] / "src" / "xuntu"
MAX_FILE, MAX_FUNCTION = 1500, 300

# "file" or "file:function" -> lines. Lower a number or delete an entry; never add or raise one.
KNOWN_LARGE: dict[str, int] = {
    "agent/tools_library.py:_register_library_tools": 635,
    "agent/tools_pi_mentor.py": 1839,
    "agent/tools_pi_mentor.py:_extract_visual_materials": 335,
    "agent/tools_pi_mentor.py:_register_pi_mentor_tools": 610,
    "knowledge/canvas_export.py": 2929,
    "knowledge/canvas_export.py:_synthesize_fallback_board": 612,
    "knowledge/workbench_store.py:WorkbenchStore._write_normalized_guide": 367,
    "knowledge/workbench_store.py:validate_reading_guide": 329,
    "library/custom_fields_routes.py:create_custom_fields_router": 680,
    "migration/bundle.py:import_archive": 316,
    "migration/domains/knowledge.py:merge": 486,
    "parsing/pdf_vector_crop.py:render_pdf_region_crop_svg": 304,
    "reader/figure_editor.py:create_figure_editor_router": 562,
    "reader/paper_reader.py:create_paper_reader_router": 402,
    "reader/web_reader.py:create_web_reader_router": 318,
}


def measure(root: Path) -> dict[str, int]:
    """Lines of every file under `root`, and of every function in it as "file:outer.inner"."""
    found: dict[str, int] = {}
    for path in sorted(root.rglob("*.py")):
        file = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        found[file] = text.count("\n") + (not text.endswith("\n"))
        nodes: list[tuple[ast.AST, str]] = [(ast.parse(text), "")]
        while nodes:
            node, outer = nodes.pop()
            for child in ast.iter_child_nodes(node):
                name = outer
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    name = f"{outer}.{child.name}" if outer else child.name
                    if not isinstance(child, ast.ClassDef):
                        lines = (child.end_lineno or child.lineno) - child.lineno + 1
                        key = f"{file}:{name}"  # the larger one, if a name is defined twice
                        found[key] = max(lines, found.get(key, 0))
                nodes.append((child, name))
    return found


def check_sizes(found: dict[str, int], known: dict[str, int]) -> list[str]:
    problems = []
    for name, lines in found.items():
        limit = MAX_FUNCTION if ":" in name else MAX_FILE
        listed = known.get(name)
        if listed is None:
            if lines > limit:
                problems.append(f"{name} [{RULE}] has {lines} lines, over {limit}: split it")
        elif lines > listed:
            problems.append(
                f"{name} [{RULE}] grew from {listed} to {lines} lines: move something out of it"
            )
        elif lines <= limit:
            problems.append(f"{name} [{RULE}] is down to {lines} lines: delete it from KNOWN_LARGE")
        elif lines < listed:
            problems.append(f"{name} [{RULE}] is down to {lines} lines: write that in KNOWN_LARGE")
    gone = sorted(known.keys() - found.keys())
    return problems + [f"{name} [{RULE}] is gone: delete it from KNOWN_LARGE" for name in gone]


def test_sizes_only_go_down() -> None:
    found = measure(SRC)
    assert found, f"no source files under {SRC}"
    problems = check_sizes(found, KNOWN_LARGE)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    ("lines", "listed", "message"),
    [
        (1500, None, None),
        (1501, None, "a.py [file-size] has 1501 lines, over 1500: split it"),
        (1600, 1600, None),
        (1601, 1600, "a.py [file-size] grew from 1600 to 1601 lines: move something out of it"),
        (1599, 1600, "a.py [file-size] is down to 1599 lines: write that in KNOWN_LARGE"),
        (1500, 1600, "a.py [file-size] is down to 1500 lines: delete it from KNOWN_LARGE"),
    ],
)
def test_each_file_rule_is_caught(
    tmp_path: Path, lines: int, listed: int | None, message: str | None
) -> None:
    (tmp_path / "a.py").write_text("x = 1\n" * lines, encoding="utf-8")
    known = {} if listed is None else {"a.py": listed}
    assert check_sizes(measure(tmp_path), known) == ([message] if message else [])


def test_functions_are_measured_wherever_they_are(tmp_path: Path) -> None:
    """From `def` to the last line, without decorators; the function around it counts it too."""
    body = "    " * 3 + "x = 1\n"
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text(
        "class Jobs:\n"
        "    if True:\n"
        "        @decorated\n"
        "        async def run(self):\n" + body * 299 + "        def ok(self):\n" + body * 298 +
        "def router():\n"
        "    @decorated\n"
        "    def result():\n" + body * 300,
        encoding="utf-8",
    )  # fmt: skip
    found = measure(tmp_path)
    assert {name: lines for name, lines in found.items() if ":" in name} == {
        "pkg/a.py:Jobs.run": 300,
        "pkg/a.py:Jobs.ok": 299,
        "pkg/a.py:router": 303,
        "pkg/a.py:router.result": 301,
    }
    assert check_sizes(found, {"pkg/a.py:router": 303}) == [
        "pkg/a.py:router.result [file-size] has 301 lines, over 300: split it"
    ]


def test_the_last_line_counts_without_a_newline_and_a_name_used_twice_is_the_larger(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.py").write_text(
        "def f():\n    x = 1\n    x = 2\ndef f():\n    x = 1", encoding="utf-8"
    )
    assert measure(tmp_path) == {"a.py": 5, "a.py:f": 3}


def test_an_entry_without_its_file_is_caught() -> None:
    assert check_sizes({"b.py": 1}, {"a.py": 1600, "b.py:f": 400}) == [
        "a.py [file-size] is gone: delete it from KNOWN_LARGE",
        "b.py:f [file-size] is gone: delete it from KNOWN_LARGE",
    ]
