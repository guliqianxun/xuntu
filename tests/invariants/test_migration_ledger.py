"""Invariant: one schema migration per number, in ascending order, and LATEST is the last one.

Rule: docs/architecture.md「兼容性契约」, the 数据库迁移 row (只追加新版本，不篡改旧迁移).
Incident: 45f023e — two unmerged branches both took number 4 (custom fields / group_tags and the reading-events cart); the owner gave 4 to
group_tags and 5 to the cart. Had a merge kept both `(4, …)` entries, a new library would record
only the second name, and the next start refuses to open it (run_schema_migrations).

The entries are read from one place, so there is one way to write them, FORM below; any other
statement that binds or deletes MIGRATIONS in that file is a violation, whatever it is.

Not checked: changes that never name the variable there (another module setting it, globals(),
setattr, exec), a runner that adds entries of its own, and LATEST_SCHEMA_VERSION bound twice.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

RULE = "migration-ledger"
LEDGER = Path(__file__).resolve().parents[2] / "src" / "xuntu" / "core" / "schema_migrations.py"
Violation = tuple[str, str, int, str]
FORM = (
    "bind MIGRATIONS once, at the top level of this file, as 'MIGRATIONS: <type> = (...)' with every "
    "entry written out; nothing else here may bind or delete it, or could ('import *')"
)


def _is_int(node: ast.expr | None) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    )


# The nodes where the word MIGRATIONS is not a variable of this file: text, x.MIGRATIONS,
# f(MIGRATIONS=…), a module's name, a class pattern's keyword, and the source text a template string
# keeps (t"{MIGRATIONS}", Python 3.14). Of all the syntax up to 3.14, no other node is like that.
NOT_A_VARIABLE = (ast.Constant, ast.Attribute, ast.keyword, ast.ImportFrom, ast.MatchClass)
NOT_A_VARIABLE += (getattr(ast, "Interpolation", ast.Constant),)


def _binds_ledger(node: ast.AST) -> bool:
    """Does this node bind or delete the name MIGRATIONS? Every node with a field that is this
    name does, unless it reads it (Load) or the word is not a variable there."""
    if isinstance(node, ast.alias):
        return (node.asname or node.name).split(".")[0] in ("MIGRATIONS", "*")
    if isinstance(getattr(node, "ctx", None), ast.Load) or isinstance(node, NOT_A_VARIABLE):
        return False
    return any(
        "MIGRATIONS" in (value if isinstance(value, list) else [value])
        for _, value in ast.iter_fields(node)
    )


def check_ledger(path: Path) -> tuple[int, list[Violation]]:
    """(entries scanned, violations) for the MIGRATIONS tuple in `path`."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values = {
        target.id: node
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    found: list[Violation] = []

    def flag(line: int, message: str) -> None:
        found.append((RULE, path.as_posix(), line, message))

    ledger = next(
        (
            node
            for node in tree.body
            if isinstance(node, ast.AnnAssign)
            and _binds_ledger(node.target)
            and isinstance(node.value, ast.Tuple)
        ),
        None,
    )
    entries = ledger.value.elts if ledger else []
    others = {
        node.lineno
        for node in ast.walk(tree)
        if _binds_ledger(node) and not (entries and node is ledger.target)
    }
    for line in sorted(others) if others or entries else [0]:
        flag(line, f"{len(entries)} migrations scanned: {FORM}")
    seen: dict[int, int] = {}
    for entry in entries:
        if not (
            isinstance(entry, ast.Tuple)
            and len(entry.elts) == 3
            and _is_int(entry.elts[0])
            and isinstance(entry.elts[1], ast.Constant)
            and isinstance(entry.elts[1].value, str)
        ):
            flag(entry.lineno, f"{ast.unparse(entry)} is not a (number, name, function) entry")
            continue
        version, name = (ast.literal_eval(elt) for elt in entry.elts[:2])
        function = ast.unparse(entry.elts[2])
        if version in seen:
            flag(
                entry.lineno,
                f"migration {version} is taken at line {seen[version]}: one number, one migration",
            )
            continue
        if seen and version < max(seen):
            flag(
                entry.lineno, f"migration {version} comes after {max(seen)}: only append at the end"
            )
        seen[version] = entry.lineno
        if not name.startswith(f"v{version}_"):
            flag(
                entry.lineno,
                f"migration {version} is named {name!r}; it must start with v{version}_",
            )
        if (number := re.fullmatch(r"_migrate_v(\d+)", function)) and int(number[1]) != version:
            flag(entry.lineno, f"migration {version} calls {function}")
    latest = values.get("LATEST_SCHEMA_VERSION")
    if latest is None or latest.value is None:
        flag(0, "LATEST_SCHEMA_VERSION is missing")
    elif not _is_int(latest.value):
        flag(latest.lineno, "LATEST_SCHEMA_VERSION must be a number written out")
    elif seen and latest.value.value != max(seen):
        flag(latest.lineno, f"LATEST_SCHEMA_VERSION must be the highest migration, {max(seen)}")
    return len(entries), found


# The tail of MIGRATIONS had both branches been merged keeping each side (lines as on 45f023e^ and
# on main today).
MERGED_BOTH_FOURS = """\
LATEST_SCHEMA_VERSION: int = 4
MIGRATIONS: tuple[tuple[int, str, MigrationFn], ...] = (
    (1, "v1_baseline_ledger", _migrate_v1),
    (2, "v2_indexes_and_compatibility", _migrate_v2),
    (3, "v3_reading_positions", _migrate_v3),
    (4, "v4_custom_fields", _migrate_v4),
    (4, "v4_reading_events", _migrate_v4),
)
"""


def test_two_branches_on_one_number_are_caught(tmp_path: Path) -> None:
    sample = tmp_path / "schema_migrations.py"
    sample.write_text(MERGED_BOTH_FOURS, encoding="utf-8")
    scanned, violations = check_ledger(sample)
    assert scanned == 5
    assert [(rule, line) for rule, _, line, _ in violations] == [(RULE, 7)]
    assert "migration 4 is taken at line 6" in violations[0][3]


HEAD = "LATEST_SCHEMA_VERSION: int = {latest}\nMIGRATIONS: Ledger = (\n"


@pytest.mark.parametrize(
    ("latest", "entries", "line", "words"),
    [
        ("5", '    (5, "v5_a", _migrate_v5),\n    (4, "v4_b", _migrate_v4),\n', 4, "comes after 5"),
        ("1", '    (1, "baseline", _migrate_v1),\n', 3, "must start with v1_"),
        ("2", '    (2, "v2_a", _migrate_v1),\n', 3, "calls _migrate_v1"),
        ("3", '    (2, "v2_a", _migrate_v2),\n', 1, "must be the highest migration, 2"),
        ("MIGRATIONS[-1][0]", '    (2, "v2_a", _migrate_v2),\n', 1, "must be a number"),
        ("2", '    (2, "v2_a", _migrate_v2),\n    ENTRY,\n', 4, "is not a (number, name"),
        ("2", '    *OLDER,\n    (2, "v2_a", _migrate_v2),\n', 3, "is not a (number, name"),
        ("2", '    ("2", "v2_a", _migrate_v2),\n', 3, "is not a (number, name"),
        ("1", "    (1, None, _migrate_v1),\n", 3, "is not a (number, name"),
        ("True", '    (1, "v1_a", _migrate_v1),\n', 1, "must be a number"),
    ],
)
def test_each_ledger_rule_is_caught(
    tmp_path: Path, latest: str, entries: str, line: int, words: str
) -> None:
    sample = tmp_path / "schema_migrations.py"
    sample.write_text(HEAD.format(latest=latest) + entries + ")\n", encoding="utf-8")
    _, violations = check_ledger(sample)
    assert [(rule, at) for rule, _, at, _ in violations] == [(RULE, line)], violations
    assert words in violations[0][3]


def test_main_ledger_passes() -> None:
    _, violations = check_ledger(LEDGER)
    assert not violations, "\n".join(f"{f}:{n} [{r}] {m}" for r, f, n, m in violations)


def check_as_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """Run the check on the repository's ledger with `text` in its place."""
    sample = tmp_path / "schema_migrations.py"
    sample.write_text(text, encoding="utf-8")
    monkeypatch.setitem(globals(), "LEDGER", sample)
    test_main_ledger_passes()


def test_the_number_of_migrations_does_not_matter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tree behind this one (the public repository) has fewer entries, all of them fine."""
    entries = "".join(f'    ({n}, "v{n}_a", _migrate_v{n}),\n' for n in range(1, 8))
    check_as_main(tmp_path, monkeypatch, HEAD.format(latest=7) + entries + ")\n")


TWO = HEAD.format(latest=2) + '    (1, "v1_a", _migrate_v1),\n    (2, "v2_a", _migrate_v2),\n)\n'
ENTRY_2, ENTRY_3 = '(2, "v2_b", _migrate_v2)', '(3, "v3_a", _migrate_v3)'


@pytest.mark.parametrize(
    ("more", "line"),
    [
        # Two branches on number 2 again, past a check that reads only the first tuple.
        (f"MIGRATIONS += ({ENTRY_2},)\n", 6),
        (f"MIGRATIONS += ({ENTRY_3},)\n", 6),
        (f"MIGRATIONS = MIGRATIONS + ({ENTRY_2},)\n", 6),
        (f"MIGRATIONS = ({ENTRY_2},)\n", 6),
        (f"MIGRATIONS: Ledger = ({ENTRY_2},)\n", 6),
        (f"if FLAG:\n    MIGRATIONS = ({ENTRY_2},)\n", 7),
        (f"try:\n    pass\nfinally:\n    MIGRATIONS: Ledger = ({ENTRY_2},)\n", 9),
        ("def add(entry):\n    global MIGRATIONS\n", 7),
        ("def add(entry):\n    MIGRATIONS = (entry,)\n", 7),
        ("def add(MIGRATIONS):\n    pass\n", 6),
        ("def MIGRATIONS():\n    pass\n", 6),
        ("class MIGRATIONS:\n    pass\n", 6),
        ("type MIGRATIONS = tuple\n", 6),
        ("def add[MIGRATIONS](entry):\n    pass\n", 6),
        ("from .more import MIGRATIONS\n", 6),
        ("from .more import EXTRA as MIGRATIONS\n", 6),
        ("import MIGRATIONS.more\n", 6),
        ("from .more import *\n", 6),  # may bind any name
        ("first, *MIGRATIONS = LEDGERS\n", 6),
        ("for MIGRATIONS in LEDGERS:\n    pass\n", 6),
        ("with ledger() as MIGRATIONS:\n    pass\n", 6),
        ("print(MIGRATIONS := ())\n", 6),
        ("match LEDGERS:\n    case [*MIGRATIONS]:\n        pass\n", 7),
        ("match LEDGERS:\n    case {'a': 1, **MIGRATIONS}:\n        pass\n", 7),
        ("match LEDGERS:\n    case MIGRATIONS:\n        pass\n", 7),
        ("try:\n    pass\nexcept OSError as MIGRATIONS:\n    pass\n", 8),
        ("del MIGRATIONS\n", 6),
        ("MIGRATIONS: Ledger\n", 6),
    ],
)
def test_binding_the_ledger_a_second_time_is_caught(tmp_path: Path, more: str, line: int) -> None:
    sample = tmp_path / "schema_migrations.py"
    sample.write_text(TWO + more, encoding="utf-8")
    scanned, violations = check_ledger(sample)
    assert scanned == 2
    assert [(rule, at) for rule, _, at, _ in violations] == [(RULE, line)], violations
    assert violations[0][3] == f"2 migrations scanned: {FORM}"


def test_each_line_is_reported_once_in_order(tmp_path: Path) -> None:
    sample = tmp_path / "schema_migrations.py"
    more = "if FLAG:\n    MIGRATIONS = ()\nMIGRATIONS = MIGRATIONS = ()\n"
    sample.write_text(TWO + more, encoding="utf-8")
    assert [line for _, _, line, _ in check_ledger(sample)[1]] == [7, 8]


def test_reading_the_ledger_is_fine(tmp_path: Path) -> None:
    sample = tmp_path / "schema_migrations.py"
    sample.write_text(
        "from .older import MIGRATIONS as OLDER\n"
        "from MIGRATIONS import helper\n"
        '__all__ = ["MIGRATIONS"]\n'
        "OTHER: tuple[int, ...] = (1, 2)\n" + TWO + "NAMES = {name for _, name, _ in MIGRATIONS}\n"
        "assert MIGRATIONS[-1][0] == LATEST_SCHEMA_VERSION and len(MIGRATIONS) == 2\n"
        "def run(db, ledger=MIGRATIONS):\n"
        "    for version, name, migrate in MIGRATIONS:\n"
        "        migrate(db, note=f'{MIGRATIONS}')\n"
        "    backup = MIGRATIONS + older.MIGRATIONS\n"
        "    older.MIGRATIONS = backup\n"
        "    run(db, MIGRATIONS=MIGRATIONS)\n"
        "    match db:\n"
        "        case Library(MIGRATIONS=kept) if kept in MIGRATIONS:\n"
        "            return backup\n"
        # Template strings keep the text between the braces; older versions cannot parse them.
         + ("TEXT = t'{MIGRATIONS}'\n" if sys.version_info >= (3, 14) else ""),
        encoding="utf-8",
    )
    assert check_ledger(sample) == (2, [])


@pytest.mark.parametrize(
    ("ledger", "line"),
    [
        ("", 0),
        ("print(MIGRATIONS)\n", 0),
        ("MIGRATIONS: Ledger = tuple(ENTRIES)\n", 2),
        ("MIGRATIONS: Ledger = ()\n", 2),
        (f"MIGRATIONS: Ledger = [{ENTRY_2}]\n", 2),
        (f"MIGRATIONS = ({ENTRY_2},)\n", 2),
        (f"if FLAG:\n    MIGRATIONS: Ledger = ({ENTRY_2},)\n", 3),
        (f"MIGRATIONS: Ledger = OLDER + ({ENTRY_2},)\n", 2),
    ],
)
def test_an_empty_scan_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger: str, line: int
) -> None:
    with pytest.raises(AssertionError) as caught:
        check_as_main(tmp_path, monkeypatch, "LATEST_SCHEMA_VERSION = 2\n" + ledger)
    where, _, message = str(caught.value).splitlines()[0].partition(f" [{RULE}] ")
    assert where.endswith(f"/schema_migrations.py:{line}")
    assert message == f"0 migrations scanned: {FORM}" and message.isascii()
