"""The parts of a library a bundle carries, in the order an import merges them (#37).

Adding a kind of record: a module in `domains/` (TABLES, ensure, export, merge), its line in
DOMAINS, and its tables in `tables.py`, where tests/test_schema_registry.py looks for them.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from xuntu.core.schema_migrations import run_schema_migrations
from xuntu.library.organization import bump_version
from xuntu.migration.common import Export, Merge
from xuntu.migration.domains import (
    agent,
    custom_fields,
    knowledge,
    organization,
    papers,
    reading,
    rss,
    topic_spaces,
)
from xuntu.migration_sync import ensure_tables as ensure_sync_tables
from xuntu.migration_sync import keep_only

# Papers first: every other row hangs on a paper that is here. Within knowledge, foreign-key order.
DOMAINS = (papers, organization, knowledge, topic_spaces, reading, agent, rss, custom_fields)


def ensure_tables(db: sqlite3.Connection) -> None:
    """Every table an import may write, as this version makes them. Commits (DDL scripts do
    anyway): call it before the import transaction, never inside it."""
    for domain in DOMAINS:
        domain.ensure(db)
    ensure_sync_tables(db)
    run_schema_migrations(db)
    if db.in_transaction:
        db.commit()


def collect_tables(
    db: sqlite3.Connection,
    *,
    include_agent: bool,
    paper_ids: set[str] | None = None,
    collection_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Every portable row; with `paper_ids`, only those papers', filed only in `collection_ids`."""
    export = Export(
        include_agent=include_agent, paper_ids=paper_ids, collection_ids=collection_ids or set()
    )
    for domain in DOMAINS:
        domain.export(db, export)
    if export.partial:
        keep_only(export.tables, export.exported, export.collection_ids)
    return export.tables


def merge_tables(db: sqlite3.Connection, merge: Merge) -> None:
    """Each domain's rows in turn, inside the caller's transaction; the library is marked changed."""
    for domain in DOMAINS:
        domain.merge(db, merge)
    bump_version(db)
