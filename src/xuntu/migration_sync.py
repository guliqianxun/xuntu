"""Taking part of a library to another machine, and bringing the work back.

A partial bundle is an ordinary migration bundle holding only the papers of the categories the
reader picked. What makes the way back work is that each side remembers the last exchange, in
`sync_received`: which papers came, whether the other side holds their files, and how far each
guide and free-notes graph had got. With that,

- a bundle can leave out the PDFs the other side already has;
- an import can tell "only one side changed this" from "both did". Either way the newer one is
  kept, but when both changed, the other is written beside the paper as a conflict file instead
  of being dropped without a word.

Merging only ever adds and updates. A highlight, a category or a paper deleted on one side is
still there after the other side's bundle arrives.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from xuntu.core import paper_records
from xuntu.core.paper_types import PaperRecord
from xuntu.library.organization import organization

# ponytail: one row per paper, whoever sent it last. With three machines passing bundles around,
# the remembered exchange can be with the wrong one: a conflict may then be missed or reported
# needlessly. Key the rows by sender if that ever matters.
SYNC_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_received (
    paper_id TEXT PRIMARY KEY,
    has_files INTEGER NOT NULL DEFAULT 0,
    guide_updated_at REAL,
    notes_version INTEGER,
    received_at REAL NOT NULL
);
"""

ConflictKind = Literal["guide", "notes"]
CONFLICT_FILE_RE = re.compile(r"^conflict-(guide|notes)-\d{1,20}\.json$")


def ensure_tables(db: sqlite3.Connection) -> None:
    db.executescript(SYNC_SCHEMA)


# --- What to take ---------------------------------------------------------------------------


def select_papers(db: sqlite3.Connection, collection_ids: set[str], *, unfiled: bool) -> set[str]:
    """The papers filed in exactly these categories, with what is attached to them.

    Sub-categories are not implied: the caller names each one, so a reader can take a category
    and leave one of its branches. `unfiled` adds the papers that are in no category at all.
    """
    papers = paper_records.load_all(db)
    parents = {pid: paper.get("parent_paper_id") for pid, paper in papers.items()}
    memberships = organization(db)["memberships"]
    filed = {row["paper_id"] for row in memberships}
    picked = {row["paper_id"] for row in memberships if row["collection_id"] in collection_ids}
    if unfiled:
        # An attachment is filed through the paper it hangs on.
        picked |= {pid for pid, parent in parents.items() if pid not in filed and not parent}
    picked |= {str(parents[pid]) for pid in picked if parents.get(pid)}
    picked |= {pid for pid, parent in parents.items() if parent in picked}
    return picked & set(parents)


def keep_only(tables: dict[str, Any], paper_ids: set[str], collection_ids: set[str]) -> None:
    """Drops every row of a whole-library export that is not about these papers, in place.

    A topic canvas goes with the category it is filed in, whole: cards on papers left behind
    included, with the title they were placed under, which the other side shows on a placeholder
    (#51; the owner chose to carry that title, 2026-12-20).
    """
    snapshots = {
        row["id"] for row in tables["material_snapshots"] if row["material_id"] in paper_ids
    }
    spaces = {
        row["id"]
        for row in tables.get("topic_spaces", [])
        if row["collection_id"] in collection_ids
    }
    for name, rows in tables.items():
        if name == "topic_spaces":
            tables[name] = [row for row in rows if row["id"] in spaces]
        elif name.startswith("topic_space"):
            tables[name] = [row for row in rows if row["space_id"] in spaces]
        elif name == "materials":
            tables[name] = [row for row in rows if row["id"] in paper_ids]
        elif name == "comparison_matrices":
            # A matrix spans papers and goes only with all of them (#39).
            tables[name] = [
                row for row in rows if set(json.loads(row["paper_ids_json"])) <= paper_ids
            ]
        elif name.startswith("rss_"):
            tables[name] = []
        elif rows and "material_id" in rows[0]:
            tables[name] = [row for row in rows if row["material_id"] in paper_ids]
        elif rows and "snapshot_id" in rows[0]:
            tables[name] = [row for row in rows if row["snapshot_id"] in snapshots]
        elif rows and "paper_id" in rows[0]:
            # "" is a global LaTeX macro: it belongs to no paper and always comes along.
            tables[name] = [row for row in rows if row["paper_id"] in paper_ids | {""}]
    if "agent_sessions" in tables:
        kept = {row["message_id"] for row in tables["paper_conversations"]}
        sessions = {
            row["session_id"]
            for row in tables["agent_messages"]
            if row["id"] in kept
            or any(
                card.get("id") in paper_ids for card in json.loads(row["cited_papers_json"] or "[]")
            )
        }
        tables["agent_sessions"] = [r for r in tables["agent_sessions"] if r["id"] in sessions]
        for name in ("agent_messages", "agent_proposals"):
            tables[name] = [row for row in tables[name] if row["session_id"] in sessions]


# --- The last exchange ----------------------------------------------------------------------


def files_held_elsewhere(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT paper_id FROM sync_received WHERE has_files = 1")}


def describe_side(
    db: sqlite3.Connection, paper_ids: set[str], held: set[str]
) -> dict[str, list[Any]]:
    """What the receiving side needs to know about this one; both keys are optional to it."""
    return {
        "sync_held": sorted(held & paper_ids),
        "sync_base": [
            dict(row)
            for row in db.execute("SELECT * FROM sync_received ORDER BY paper_id")
            if row["paper_id"] in paper_ids
        ],
    }


@dataclass(frozen=True)
class Base:
    """Where both sides stood at their last exchange about one paper."""

    guide_updated_at: float | None
    notes_version: int | None
    at: float


def last_exchange(db: sqlite3.Connection, tables: dict[str, Any]) -> dict[str, Base]:
    """Per paper, the later of "they received ours" and "we received theirs"."""
    bases: dict[str, Base] = {}
    own = [dict(row) for row in db.execute("SELECT * FROM sync_received")]
    for row in [*own, *(tables.get("sync_base") or [])]:
        if not isinstance(row, dict) or not isinstance(row.get("paper_id"), str):
            continue
        guide, notes = row.get("guide_updated_at"), row.get("notes_version")
        base = Base(
            float(guide) if guide is not None else None,
            int(notes) if notes is not None else None,
            float(row.get("received_at") or 0.0),
        )
        known = bases.get(row["paper_id"])
        if known is None or base.at > known.at:
            bases[row["paper_id"]] = base
    return bases


def both_changed(base: float | None, here: float | None, incoming: float | None) -> bool:
    return here is not None and incoming is not None and here != base and incoming != base


def record_received(
    db: sqlite3.Connection, tables: dict[str, Any], notes_versions: dict[str, int]
) -> None:
    held = {pid for pid in tables.get("sync_held") or [] if isinstance(pid, str)}
    guides = {
        row["material_id"]: float(row["updated_at"])
        for row in tables.get("material_overviews") or []
        if isinstance(row, dict)
    }
    now = time.time()
    db.executemany(
        "INSERT OR REPLACE INTO sync_received"
        " (paper_id, has_files, guide_updated_at, notes_version, received_at)"
        " SELECT id, ?, ?, ?, ? FROM papers WHERE id = ?",
        [
            (
                row["id"] in held,
                guides.get(row["id"]),
                notes_versions.get(row["id"]),
                now,
                row["id"],
            )
            for row in tables.get("papers") or []
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        ],
    )


# --- Both sides changed it ------------------------------------------------------------------


@dataclass(frozen=True)
class Conflict:
    paper_id: str
    kind: ConflictKind
    #: Milliseconds for a guide, the version for a notes graph: only has to tell files apart.
    stamp: int
    #: The one that was not kept, as JSON.
    payload: str


def conflicts_dir(root: Path, paper_id: str) -> Path:
    return root / paper_id / "data" / "revisions"


def list_conflicts(root: Path, papers: dict[str, PaperRecord]) -> list[dict[str, Any]]:
    found = []
    for paper_id, paper in papers.items():
        folder = conflicts_dir(root, paper_id)
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in sorted(folder.glob("conflict-*.json")):
            match = CONFLICT_FILE_RE.fullmatch(path.name)
            if match and path.is_file() and not path.is_symlink():
                found.append(
                    {
                        "paper_id": paper_id,
                        "title": paper.get("title") or paper.get("filename") or paper_id,
                        "kind": match[1],
                        "name": path.name,
                    }
                )
    return found
