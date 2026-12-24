"""Every SQLite table xuntu creates is declared, with whether bundles and peer sync carry it (#37).

The sources are scanned for CREATE TABLE: a table nobody declared in `xuntu.migration.tables`
fails here, so whether it travels is decided before it ships, not found out after a migration
left it behind.
"""

from __future__ import annotations

import importlib.util
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from xuntu.migration.tables import CARRIED_AS_FILES, TABLES

SRC = Path(__file__).resolve().parents[1] / "src" / "xuntu"
CREATE = re.compile(
    r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)", re.IGNORECASE
)


def created_tables(root: Path, package: str = "xuntu") -> dict[str, set[str]]:
    """Table name -> the modules whose source creates it."""
    found: dict[str, set[str]] = {}
    for path in root.rglob("*.py"):
        module = ".".join((package, *path.relative_to(root).with_suffix("").parts))
        for name in CREATE.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, set()).add(module.removesuffix(".__init__"))
    return found


def undeclared(root: Path) -> set[str]:
    return set(created_tables(root)) - set(TABLES)


def test_every_table_the_code_creates_is_declared() -> None:
    assert undeclared(SRC) == set(), "declare these in src/xuntu/migration/tables.py"


def test_a_table_nobody_declared_is_caught(tmp_path: Path) -> None:
    (tmp_path / "feature.py").write_text(
        'SCHEMA = """\nCREATE TABLE IF NOT EXISTS shiny_new_feature (\n  id TEXT\n);\n"""\n',
        encoding="utf-8",
    )
    assert undeclared(tmp_path) == {"shiny_new_feature"}


def test_each_declaration_names_real_modules_and_a_reason_to_stay() -> None:
    created = created_tables(SRC)
    assert set(TABLES) - set(created) == set(), "declared, but nothing creates them any more"
    for name, policy in TABLES.items():
        assert policy.schema_source in created[name], (name, created[name])
        assert importlib.util.find_spec(policy.owner_module) is not None, name
        assert policy.in_migration_bundle or not policy.in_peer_sync, name
        assert policy.in_migration_bundle or policy.note, f"{name}: say why it stays here"


def test_the_tables_declared_for_bundles_are_the_ones_the_domains_carry() -> None:
    from xuntu.migration.registry import DOMAINS

    carried = {table for domain in DOMAINS for table in domain.TABLES}
    declared = {name for name, policy in TABLES.items() if policy.in_migration_bundle}
    assert declared - CARRIED_AS_FILES == carried


def test_a_peer_pull_keeps_rows_of_exactly_the_tables_declared_for_it(tmp_path: Path) -> None:
    """One row about paper `p` (or canvas `p`, filed in `c`) in every carried table, cut down as
    category `c` is when pulled."""
    from xuntu.migration.registry import DOMAINS, ensure_tables
    from xuntu.migration_sync import keep_only

    db = sqlite3.connect(tmp_path / "library.sqlite3")
    with closing(db):
        ensure_tables(db)
        columns = {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for domain in DOMAINS
            for table in domain.TABLES
        }
    about_p = {
        "id": "p",
        "paper_id": "p",
        "material_id": "p",
        "snapshot_id": "snap",
        "session_id": "s",
        "message_id": "m",
        "cited_papers_json": '[{"id": "p"}]',
        "paper_ids_json": '["p"]',
        "space_id": "p",
        "collection_id": "c",
        "ref_paper_id": "p",
    }
    tables = {name: [{col: about_p.get(col, "x") for col in cols}] for name, cols in columns.items()}
    tables["material_snapshots"][0]["id"] = "snap"
    tables["agent_sessions"][0]["id"] = "s"
    tables["agent_messages"][0]["id"] = "m"
    keep_only(tables, {"p"}, {"c"})
    kept = {name for name, rows in tables.items() if rows}
    declared = {name for name, policy in TABLES.items() if policy.in_peer_sync}
    assert kept == declared - CARRIED_AS_FILES


def test_every_table_a_new_library_makes_is_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the scan cannot see (a name built at run time, a table renamed into place): the
    tables a new library actually has once started, plus those made on first use."""
    from xuntu import main
    from xuntu.migration.registry import ensure_tables

    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    main.init_db()
    with closing(main.connect()) as db:
        ensure_tables(db)
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    internal = {name for name in names if name.startswith(("sqlite_", "paper_search_fts_"))}
    assert names - internal - set(TABLES) == set(), "declare these in src/xuntu/migration/tables.py"
