"""寻之 chat sessions with their messages and proposals, when the export or import includes them.

Table names and columns are the compatibility contract of AGENTS.md §3: they never change here.
"""

from __future__ import annotations

import sqlite3

from xuntu.agent.pi_agent import PI_AGENT_SCHEMA
from xuntu.migration.common import Export, Merge, fetch_dicts

TABLES = ("agent_sessions", "agent_messages", "agent_proposals")


def ensure(db: sqlite3.Connection) -> None:
    db.executescript(PI_AGENT_SCHEMA)


def export(db: sqlite3.Connection, export: Export) -> None:
    if export.include_agent:
        export.tables["agent_sessions"] = fetch_dicts(db, "agent_sessions", "created_at, id")
        export.tables["agent_messages"] = fetch_dicts(db, "agent_messages", "created_at, id")
        export.tables["agent_proposals"] = fetch_dicts(db, "agent_proposals", "created_at, id")


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    if not merge.include_agent:
        return
    tables = merge.tables
    for row in tables.get("agent_sessions") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        cur = db.execute(
            "SELECT updated_at FROM agent_sessions WHERE id = ?", (row["id"],)
        ).fetchone()
        if cur is None:
            db.execute(
                "INSERT INTO agent_sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (
                    row["id"],
                    row["title"],
                    float(row["created_at"]),
                    float(row["updated_at"]),
                ),
            )
            merge.summary["agent_sessions_added"] += 1
        elif float(row["updated_at"]) > float(cur["updated_at"]):
            db.execute(
                "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
                (row["title"], float(row["updated_at"]), row["id"]),
            )

    valid_sessions = {row["id"] for row in db.execute("SELECT id FROM agent_sessions")}
    for row in tables.get("agent_messages") or []:
        if isinstance(row, dict) and row.get("session_id") in valid_sessions:
            db.execute(
                """
                INSERT OR IGNORE INTO agent_messages(
                    id, session_id, role, content, trace_json, cited_papers_json,
                    external_papers_json, proposal_ids_json, model_label, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["session_id"],
                    row["role"],
                    row["content"],
                    row.get("trace_json", "[]"),
                    row.get("cited_papers_json", "[]"),
                    row.get("external_papers_json", "[]"),
                    row.get("proposal_ids_json", "[]"),
                    row.get("model_label", ""),
                    float(row["created_at"]),
                ),
            )

    for row in tables.get("agent_proposals") or []:
        if isinstance(row, dict) and row.get("session_id") in valid_sessions:
            db.execute(
                """
                INSERT OR IGNORE INTO agent_proposals(
                    id, session_id, action_type, title, summary, payload_json,
                    status, result_json, error, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["session_id"],
                    row["action_type"],
                    row["title"],
                    row["summary"],
                    row["payload_json"],
                    row["status"],
                    row.get("result_json"),
                    row.get("error"),
                    float(row["created_at"]),
                    row.get("resolved_at"),
                ),
            )
