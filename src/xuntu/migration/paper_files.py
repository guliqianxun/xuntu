"""The files kept beside each paper that travel in a metadata bundle, and how two copies of the
annotations or of the free-notes graph are told apart and merged."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from xuntu.migration.common import (
    MAX_METADATA_ENTRY_BYTES,
    METRAIL_FILE_RE,
    SAFE_ASSET_RE,
    STRUCTURE_FILE_RE,
    safe_regular_file,
    table_exists,
    unlink_quietly,
)
from xuntu.migration_sync import CONFLICT_FILE_RE


def iter_lightweight_paper_files(
    paper_dir: Path,
    paper_id: str,
    *,
    include_parse_artifacts: bool,
) -> list[tuple[Path, str, str]]:
    """Return `(disk_path, zip_rel_path, kind)` for non-binary-PDF per-paper files."""
    if not paper_dir.is_dir() or paper_dir.is_symlink():
        return []
    entries: list[tuple[Path, str, str]] = []
    fixed = [
        ("data/pdf_annotations.json", "annotations"),
        ("data/knowledge.sqlite3", "legacy_knowledge"),
        ("web_snapshot.json", "web_snapshot"),
    ]
    if include_parse_artifacts:
        fixed.append(("document.json", "parse_document"))
    for rel, kind in fixed:
        candidate = paper_dir / rel
        if safe_regular_file(candidate, max_bytes=MAX_METADATA_ENTRY_BYTES):
            entries.append((candidate, f"papers/{paper_id}/{rel}", kind))

    revisions_dir = paper_dir / "data" / "revisions"
    if revisions_dir.is_dir() and not revisions_dir.is_symlink():
        for rev_file in sorted(revisions_dir.iterdir()):
            if (
                SAFE_ASSET_RE.fullmatch(rev_file.name)
                and rev_file.name.endswith(".json")
                and not CONFLICT_FILE_RE.fullmatch(rev_file.name)
                and safe_regular_file(rev_file, max_bytes=MAX_METADATA_ENTRY_BYTES)
            ):
                entries.append(
                    (
                        rev_file,
                        f"papers/{paper_id}/data/revisions/{rev_file.name}",
                        "annotation_revision",
                    )
                )

    if include_parse_artifacts:
        for child in sorted(paper_dir.iterdir()):
            if (
                METRAIL_FILE_RE.fullmatch(child.name) or STRUCTURE_FILE_RE.fullmatch(child.name)
            ) and (safe_regular_file(child, max_bytes=MAX_METADATA_ENTRY_BYTES)):
                entries.append((child, f"papers/{paper_id}/{child.name}", "parse_artifact"))
    return entries


def backup_sqlite_bytes(src_path: Path) -> bytes:
    """Create a WAL-consistent snapshot of a per-paper SQLite database."""
    handle = tempfile.NamedTemporaryFile(prefix="xuntu-kb-", suffix=".sqlite3", delete=False)
    tmp_path = Path(handle.name)
    handle.close()
    try:
        with (
            closing(sqlite3.connect(src_path)) as src_db,
            closing(sqlite3.connect(tmp_path)) as dst_db,
        ):
            src_db.backup(dst_db)
        return tmp_path.read_bytes()
    finally:
        unlink_quietly(tmp_path)


def knowledge_graph_state(raw: bytes) -> tuple[int, str]:
    """`(version, payload)` of a serialized per-paper `knowledge.sqlite3`; version -1 if unreadable."""
    if not raw.startswith(b"SQLite format 3\x00"):
        return -1, ""
    handle = tempfile.NamedTemporaryFile(prefix="xuntu-kbver-", suffix=".sqlite3", delete=False)
    tmp_path = Path(handle.name)
    handle.close()
    try:
        tmp_path.write_bytes(raw)
        with closing(sqlite3.connect(tmp_path)) as db:
            if not table_exists(db, "graph"):
                return -1, ""
            row = db.execute("SELECT payload FROM graph WHERE id = 1").fetchone()
            if row is None:
                return -1, ""
            ver = json.loads(row[0]).get("version")
            return (ver, row[0]) if type(ver) is int and ver >= 0 else (-1, "")
    except (OSError, sqlite3.DatabaseError, ValueError, TypeError):
        return -1, ""
    finally:
        unlink_quietly(tmp_path)


def merge_pdf_annotations_json(
    existing_bytes: bytes,
    incoming_bytes: bytes,
    *,
    updated_ids: set[str],
    newer_here_ids: set[str],
    prefer_incoming: bool,
) -> bytes | None:
    """Non-destructively merge incoming `data/pdf_annotations.json` with existing file.

    `prefer_incoming` (their paper record is newer) decides only for annotations whose own
    timestamps do not: one that was edited later here is in `newer_here_ids` and stays.
    """
    try:
        incoming = json.loads(incoming_bytes)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(incoming, dict) or not isinstance(incoming.get("annotations"), list):
        return None
    try:
        existing = json.loads(existing_bytes)
    except (ValueError, UnicodeDecodeError):
        return incoming_bytes
    if not isinstance(existing, dict) or not isinstance(existing.get("annotations"), list):
        return incoming_bytes

    ex_sha = existing.get("source_sha256")
    in_sha = incoming.get("source_sha256")
    if isinstance(ex_sha, str) and isinstance(in_sha, str) and ex_sha != in_sha:
        return None

    def take(annotation_id: str) -> bool:
        return annotation_id in updated_ids or (
            prefer_incoming and annotation_id not in newer_here_ids
        )

    merged = dict(existing)
    merged_anns = [dict(a) if isinstance(a, dict) else a for a in existing["annotations"]]
    ann_pos_by_id: dict[str, int] = {}
    for idx, item in enumerate(merged_anns):
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            ann_pos_by_id[item["id"]] = idx

    changed = False
    for item in incoming["annotations"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        aid = item["id"]
        if aid not in ann_pos_by_id:
            ann_pos_by_id[aid] = len(merged_anns)
            merged_anns.append(item)
            changed = True
        elif take(aid) and merged_anns[ann_pos_by_id[aid]] != item:
            merged_anns[ann_pos_by_id[aid]] = item
            changed = True
    merged["annotations"] = merged_anns

    ex_entities_raw = existing.get("entities")
    merged_entities = list(ex_entities_raw) if isinstance(ex_entities_raw, list) else []
    ent_pos_by_key: dict[tuple[str, str], int] = {}
    for idx, ent in enumerate(merged_entities):
        if isinstance(ent, dict) and isinstance(ent.get("annotation_id"), str):
            key = (ent["annotation_id"], str(ent.get("annotator_id") or "local"))
            ent_pos_by_key[key] = idx

    in_entities_raw = incoming.get("entities")
    if isinstance(in_entities_raw, list):
        for ent in in_entities_raw:
            if not isinstance(ent, dict) or not isinstance(ent.get("annotation_id"), str):
                continue
            key = (ent["annotation_id"], str(ent.get("annotator_id") or "local"))
            if key not in ent_pos_by_key:
                ent_pos_by_key[key] = len(merged_entities)
                merged_entities.append(ent)
                changed = True
            elif take(key[0]) and merged_entities[ent_pos_by_key[key]] != ent:
                merged_entities[ent_pos_by_key[key]] = ent
                changed = True
    merged["entities"] = merged_entities

    ex_cfg = existing.get("configuration")
    in_cfg = incoming.get("configuration")
    if isinstance(ex_cfg, dict) and isinstance(in_cfg, dict):
        ex_ann_list = ex_cfg.get("annotators")
        in_ann_list = in_cfg.get("annotators")
        if isinstance(ex_ann_list, list) and isinstance(in_ann_list, list):
            seen_ann_ids = {
                a.get("id")
                for a in ex_ann_list
                if isinstance(a, dict) and isinstance(a.get("id"), str)
            }
            next_anns = list(ex_ann_list)
            for ann in in_ann_list:
                if (
                    isinstance(ann, dict)
                    and isinstance(ann.get("id"), str)
                    and ann["id"] not in seen_ann_ids
                ):
                    seen_ann_ids.add(ann["id"])
                    next_anns.append(ann)
                    changed = True
            if changed:
                merged["configuration"] = {**ex_cfg, "annotators": next_anns}

    if not changed:
        return None
    return (json.dumps(merged, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(
        "utf-8"
    )
