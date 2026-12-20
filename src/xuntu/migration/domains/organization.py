"""Categories and what is filed in them, Zotero's included.

A whole-library bundle takes every local category; a partial one only the picked categories. Either
way a Zotero category comes with every ancestor, so its tree arrives whole.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from xuntu.library.organization import init_organization
from xuntu.migration.common import Export, Merge, fetch_dicts

TABLES = ("collections", "local_memberships", "paper_zotero_sources", "zotero_memberships")


def ensure(db: sqlite3.Connection) -> None:
    init_organization(db)


def topological_collections(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order collections so parent rows always precede children."""
    by_id = {row["id"]: row for row in rows if isinstance(row.get("id"), str)}
    ordered: list[dict[str, Any]] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(cid: str) -> None:
        if cid in visited or cid in visiting:
            return
        row = by_id.get(cid)
        if row is None:
            return
        visiting.add(cid)
        parent_id = row.get("parent_id")
        if isinstance(parent_id, str) and parent_id in by_id:
            visit(parent_id)
        visiting.remove(cid)
        visited.add(cid)
        ordered.append(row)

    for cid in sorted(by_id):
        visit(cid)
    return ordered


def export(db: sqlite3.Connection, export: Export) -> None:
    partial, exported_paper_ids = export.partial, export.exported
    picked_collections = export.collection_ids
    paper_zotero_sources = [
        row
        for row in fetch_dicts(db, "paper_zotero_sources", "paper_id, source_id, attachment_id")
        if row["paper_id"] in exported_paper_ids
    ]
    referenced_attachments = {
        (row["source_id"], row["attachment_id"]) for row in paper_zotero_sources
    }
    zotero_memberships = [
        row
        for row in fetch_dicts(db, "zotero_memberships", "source_id, attachment_id, collection_id")
        if (row["source_id"], row["attachment_id"]) in referenced_attachments
        and (not partial or row["collection_id"] in picked_collections)
    ]
    all_collections = fetch_dicts(db, "collections", "id")
    collections_by_id = {row["id"]: row for row in all_collections}
    needed_collection_ids: set[str] = (
        set(picked_collections)
        if partial
        else {row["id"] for row in all_collections if row.get("source") == "local"}
    )
    local_memberships = [
        row
        for row in fetch_dicts(db, "local_memberships", "paper_id, collection_id")
        if row["paper_id"] in exported_paper_ids
        and (not partial or row["collection_id"] in picked_collections)
    ]
    needed_collection_ids.update(row["collection_id"] for row in local_memberships)
    needed_collection_ids.update(row["collection_id"] for row in zotero_memberships)

    # Walk parent pointers so every referenced Zotero collection preserves its full ancestor tree.
    queue = list(needed_collection_ids)
    while queue:
        cid = queue.pop()
        col_row = collections_by_id.get(cid)
        if col_row is None:
            continue
        parent_id = col_row.get("parent_id")
        if (
            isinstance(parent_id, str)
            and parent_id in collections_by_id
            and parent_id not in needed_collection_ids
        ):
            needed_collection_ids.add(parent_id)
            queue.append(parent_id)

    export.tables["collections"] = topological_collections(
        [collections_by_id[cid] for cid in needed_collection_ids if cid in collections_by_id]
    )
    export.tables["local_memberships"] = local_memberships
    export.tables["paper_zotero_sources"] = paper_zotero_sources
    export.tables["zotero_memberships"] = zotero_memberships


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    tables, valid_paper_ids = merge.tables, merge.paper_ids
    existing_collection_ids = {row["id"] for row in db.execute("SELECT id FROM collections")}
    for row in topological_collections(
        [r for r in (tables.get("collections") or []) if isinstance(r, dict)]
    ):
        cid = row.get("id")
        name = row.get("name")
        source = row.get("source")
        if (
            not isinstance(cid, str)
            or not isinstance(name, str)
            or source not in ("local", "zotero")
        ):
            continue
        if cid not in existing_collection_ids:
            db.execute(
                "INSERT OR IGNORE INTO collections(id, name, parent_id, source, source_id) VALUES (?, ?, ?, ?, ?)",
                (cid, name, row.get("parent_id"), source, row.get("source_id")),
            )
            existing_collection_ids.add(cid)
            merge.summary["collections_added"] += 1

    for row in tables.get("local_memberships") or []:
        if (
            isinstance(row, dict)
            and row.get("paper_id") in valid_paper_ids
            and row.get("collection_id") in existing_collection_ids
        ):
            db.execute(
                "INSERT OR IGNORE INTO local_memberships(paper_id, collection_id) VALUES (?, ?)",
                (row["paper_id"], row["collection_id"]),
            )

    for row in tables.get("paper_zotero_sources") or []:
        if (
            isinstance(row, dict)
            and row.get("paper_id") in valid_paper_ids
            and isinstance(row.get("source_id"), str)
            and isinstance(row.get("attachment_id"), str)
        ):
            db.execute(
                "INSERT OR IGNORE INTO paper_zotero_sources(paper_id, source_id, attachment_id) VALUES (?, ?, ?)",
                (row["paper_id"], row["source_id"], row["attachment_id"]),
            )

    for row in tables.get("zotero_memberships") or []:
        if (
            isinstance(row, dict)
            and isinstance(row.get("source_id"), str)
            and isinstance(row.get("attachment_id"), str)
            and row.get("collection_id") in existing_collection_ids
        ):
            db.execute(
                "INSERT OR IGNORE INTO zotero_memberships(source_id, attachment_id, collection_id) VALUES (?, ?, ?)",
                (row["source_id"], row["attachment_id"], row["collection_id"]),
            )
