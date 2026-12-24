"""The backup bundle code is split by what each part of a library holds (#37).

Each domain module says which tables it carries, how to make them, how to export them and how to
merge them back; `registry.DOMAINS` runs them in order. A new kind of record is one new module
and one line in that list, and `data_migration` is left with its routes and the names callers
imported from it before the split.
"""

from __future__ import annotations

import ast
import sqlite3
from contextlib import closing
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "xuntu"
DOMAINS = [
    "papers",
    "organization",
    "knowledge",
    "topic_spaces",
    "reading",
    "agent",
    "rss",
    "custom_fields",
]
# What main, peer_sync and the tests imported from data_migration before the split.
OLD_NAMES = [
    "BACKUP_SCHEMA",
    "MAX_IMPORT_ARCHIVE_BYTES",
    "PAPER_ID_RE",
    "SHA256_RE",
    "MigrationError",
    "build_export_archive",
    "create_data_migration_router",
    "import_archive",
    "migration_status",
    "partial_selection",
    "relink_missing_pdfs_from_library",
    "_backup_sqlite_bytes",
    "_collect_sqlite_tables",
    "_fetch_dicts",
    "_iter_lightweight_paper_files",
    "_knowledge_graph_state",
    "_merge_paper",
    "_merge_rss_tables_in_tx",
    "_safe_regular_file",
    "_sanitize_exported_paper",
    "_sha256_file",
    "_unlink_quietly",
]


def test_data_migration_keeps_only_its_routes_and_the_old_names() -> None:
    from xuntu import data_migration

    lines = (SRC / "data_migration.py").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 600, f"data_migration.py has {len(lines)} lines"
    assert [name for name in OLD_NAMES if not hasattr(data_migration, name)] == []


def test_the_registry_runs_each_domain_once_in_merge_order() -> None:
    from xuntu.migration import registry

    assert [domain.__name__.rsplit(".", 1)[-1] for domain in registry.DOMAINS] == DOMAINS
    for domain in registry.DOMAINS:
        assert domain.TABLES, domain.__name__
        assert all(callable(getattr(domain, hook)) for hook in ("ensure", "export", "merge"))
    claimed = [table for domain in registry.DOMAINS for table in domain.TABLES]
    assert len(claimed) == len(set(claimed)), "a table belongs to one domain"


def test_a_domain_does_not_reach_into_another() -> None:
    for name in DOMAINS:
        path = SRC / "migration" / "domains" / f"{name}.py"
        imported = {
            node.module or ""
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.ImportFrom)
        }
        crossing = {
            module
            for module in imported
            if module.startswith("xuntu.migration.domains") or module == "xuntu.migration.registry"
        }
        assert crossing == set(), f"{name} imports {crossing}"


def test_a_bundle_carries_exactly_the_tables_the_domains_declare(tmp_path: Path) -> None:
    from xuntu.migration import registry

    db = sqlite3.connect(tmp_path / "library.sqlite3")
    db.row_factory = sqlite3.Row
    with closing(db):
        registry.ensure_tables(db)
        tables = registry.collect_tables(db, include_agent=True)
        without_agent = registry.collect_tables(db, include_agent=False)
    assert list(tables) == [table for domain in registry.DOMAINS for table in domain.TABLES]
    assert set(tables) - set(without_agent) == {
        "agent_sessions",
        "agent_messages",
        "agent_proposals",
    }
