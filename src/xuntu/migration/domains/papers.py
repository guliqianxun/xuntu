"""Paper records. Runs first: every other row hangs on a paper that is here.

A record comes with the parse it finished, whichever side's record is newer, and a paper whose
PDF has not arrived is marked `pdf_detached` until it does.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from xuntu.migration.common import (
    PAPER_ID_RE,
    Export,
    Merge,
    fetch_dicts,
    safe_regular_file,
)

TABLES = ("papers",)

# What a parse run writes on the paper. These move as a set: half of one run is not a parse.
PARSE_FIELDS = (
    "state",
    "parser_provider",
    "remote_id",
    "remote_state",
    "mineru_data_id",
    "started_at",
    "error",
    "parse_artifact",
    "parse_provenance",
    "parse_progress",
    "parse_service_url",
    "parse_attempts",
    "structure_snapshot",
    "block_count",
    "region_count",
)


def ensure(db: sqlite3.Connection) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")


def sanitize_exported_paper(paper: dict[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in paper.items() if k not in ("path", "pdf_detached")}
    if cleaned.get("state") in ("queued", "uploading", "parsing"):
        if cleaned.get("parse_artifact") and cleaned.get("structure_snapshot"):
            cleaned["state"] = "ready"
        else:
            cleaned["state"] = "imported"
        cleaned.pop("parse_progress", None)
    if isinstance(cleaned.get("companion_html"), dict):
        comp = dict(cleaned["companion_html"])
        comp["job_id"] = None
        if comp.get("status") in ("queued", "fetching"):
            if comp.get("sha256"):
                comp["status"] = "ready"
                comp["error"] = None
            else:
                comp["status"] = "failed"
                comp["error"] = comp.get("error") or "导出时伴随 HTML 尚未完成同步"
        cleaned["companion_html"] = comp
    return cleaned


def merge_paper(current: dict[str, Any], incoming: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """The newer record, with whichever side's finished parse; and whether that is theirs."""
    theirs_newer = float(incoming.get("updated_at") or 0.0) > float(
        current.get("updated_at") or 0.0
    )
    newer, older = (incoming, current) if theirs_newer else (current, incoming)
    if older.get("state") != "ready" or newer.get("state") == "ready":
        return dict(newer), theirs_newer
    merged = {key: value for key, value in newer.items() if key not in PARSE_FIELDS}
    merged.update({key: older[key] for key in PARSE_FIELDS if key in older})
    return merged, not theirs_newer


def export(db: sqlite3.Connection, export: Export) -> None:
    papers_out: list[dict[str, Any]] = []
    for row in fetch_dicts(db, "papers", "id"):
        pid = str(row["id"])
        if not PAPER_ID_RE.fullmatch(pid) or (
            export.paper_ids is not None and pid not in export.paper_ids
        ):
            continue
        payload = sanitize_exported_paper(json.loads(row["payload"]))
        papers_out.append({"id": pid, "payload": payload})
        export.exported.add(pid)
    export.tables["papers"] = papers_out


def merge(db: sqlite3.Connection, merge: Merge) -> None:
    tables, data_root, summary = merge.tables, merge.data_root, merge.summary
    existing_papers = {
        row["id"]: json.loads(row["payload"])
        for row in db.execute("SELECT id, payload FROM papers")
    }
    for row in tables.get("papers") or []:
        if not isinstance(row, dict):
            continue
        pid = row.get("id")
        payload = row.get("payload")
        if (
            not isinstance(pid, str)
            or not PAPER_ID_RE.fullmatch(pid)
            or not isinstance(payload, dict)
        ):
            continue
        incoming = sanitize_exported_paper(payload)
        incoming["id"] = pid
        if "paper_field_values" in tables:
            incoming.pop("tags", None)  # the copy for older versions; the field table holds them
        media_kind = incoming.get("media_kind", "pdf")
        has_pdf = media_kind == "web" or safe_regular_file(data_root / pid / "source.pdf")

        current = existing_papers.get(pid)
        if current is None:
            if not has_pdf:
                incoming["pdf_detached"] = True
            db.execute(
                "INSERT INTO papers(id, payload) VALUES (?, ?)",
                (pid, json.dumps(incoming, ensure_ascii=False)),
            )
            existing_papers[pid] = incoming
            merge.newer_paper_ids.add(pid)
            summary["papers_added"] += 1
        else:
            if current.get("sha256") != incoming.get("sha256"):
                merge.warnings.append(f"文献 ID {pid} 的内容摘要不一致，已保留本地现有版本")
                continue
            merged, parse_is_theirs = merge_paper(current, incoming)
            if parse_is_theirs or merged != current:
                if media_kind != "web":
                    if has_pdf:
                        merged.pop("pdf_detached", None)
                    else:
                        merged["pdf_detached"] = True
                db.execute(
                    "UPDATE papers SET payload = ? WHERE id = ?",
                    (json.dumps(merged, ensure_ascii=False), pid),
                )
                existing_papers[pid] = merged
                # Parse files go with the parse they belong to, not with a newer title.
                if parse_is_theirs:
                    merge.newer_paper_ids.add(pid)
                summary["papers_updated"] += 1
            elif media_kind != "web" and has_pdf and current.get("pdf_detached"):
                current.pop("pdf_detached", None)
                db.execute(
                    "UPDATE papers SET payload = ? WHERE id = ?",
                    (json.dumps(current, ensure_ascii=False), pid),
                )

    merge.paper_ids = set(existing_papers.keys())
