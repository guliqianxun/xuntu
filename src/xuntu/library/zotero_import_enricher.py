"""Idempotent enrichment of imported papers with Zotero metadata, PDF annotations, and notes."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any, cast

from fastapi import HTTPException

from xuntu.core.paper_types import PaperRecord
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.custom_fields import paper_tags, project_papers
from xuntu.library.paper_store import PaperStore
from xuntu.library.zotero_library import normalize_zotero_annotation_type
from xuntu.parsing.doi_lookup import normalize_issns
from xuntu.reader import pdf_annotations
from xuntu.reader.pdf_positions import validated_position_pages
from xuntu.reader.reader_workspace import paper_workspace

METADATA_KEYS = (
    "authors",
    "author",
    "year",
    "venue",
    "issn",
    "doi",
    "arxiv_id",
    "abstract",
    "citation_key",
    "tags",
)

_COLOR_ALIASES = {
    "yellow": "#ffd400",
    "red": "#ff6666",
    "green": "#5fb236",
    "blue": "#2ea8e5",
    "purple": "#a28ae5",
    "magenta": "#e56eee",
    "orange": "#f19837",
    "gray": "#aaaaaa",
    "grey": "#aaaaaa",
}
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_ZOTERO_ANNOTATOR = {"id": "zotero", "name": "Zotero 导入", "kind": "import", "model_version": ""}


def _normalize_color(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if _HEX_COLOR_RE.fullmatch(val):
        return val
    if val in _COLOR_ALIASES:
        return _COLOR_ALIASES[val]
    if re.fullmatch(r"#[0-9a-f]{3}", val):
        return f"#{val[1] * 2}{val[2] * 2}{val[3] * 2}"
    return "#ffd400"


def merge_paper_metadata(
    existing: PaperRecord,
    incoming: Mapping[str, Any],
    *,
    overwrite_auto_title: bool = True,
) -> tuple[PaperRecord, bool]:
    """Fill missing bibliographic fields on an existing paper without clobbering user edits."""
    updated: dict[str, Any] = dict(existing)
    changed = False

    incoming_title = str(incoming.get("title") or "").strip()
    existing_title = str(updated.get("title") or "").strip()
    filename_stem = Path(str(updated.get("filename") or "")).stem
    if incoming_title and (
        not existing_title or (overwrite_auto_title and existing_title == filename_stem)
    ):
        if incoming_title != existing_title:
            updated["title"] = incoming_title
            changed = True

    for key in METADATA_KEYS:
        val = incoming.get(key)
        if key == "tags":
            if isinstance(val, list):
                merged_tags = list(
                    dict.fromkeys(
                        str(t).strip()
                        for t in [*(updated.get("tags") or []), *val]
                        if str(t).strip()
                    )
                )
                if merged_tags != (updated.get("tags") or []):
                    updated["tags"] = merged_tags
                    changed = True
            continue
        if key == "authors":
            if isinstance(val, list) and val and not updated.get("authors"):
                updated["authors"] = [str(a).strip() for a in val if str(a).strip()]
                changed = True
            continue
        if key == "issn":
            if not updated.get("issn") and (issns := normalize_issns(val)):
                updated["issn"] = issns
                changed = True
            continue
        if val is not None and str(val).strip() and not updated.get(key):
            updated[key] = str(val).strip()
            changed = True

    if updated.get("authors") and not updated.get("author"):
        updated["author"] = "; ".join(updated["authors"])
        changed = True
    if changed:
        updated["updated_at"] = time.time()
    return cast(PaperRecord, updated), changed


def _import_zotero_pdf_annotations(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
    paper: PaperRecord,
    raw_annotations: list[dict[str, Any]],
) -> int:
    if not raw_annotations:
        return 0
    ident = paper["id"]
    ws = paper_workspace(
        ident,
        data_root=data_root,
        get_paper=get_paper,
        evidence_sources=lambda _: [],
    )
    loaded = pdf_annotations.load_workspace(ws)
    doc_dict = json.loads(json.dumps(loaded["document"], ensure_ascii=False))
    revision = loaded["revision"]
    page_count = int(
        paper.get("page_count") or len((paper.get("pdf_info") or {}).get("pages") or [])
    )
    if page_count < 1:
        return 0

    existing_ids = {
        a.get("id") for a in doc_dict.get("annotations", []) if isinstance(a.get("id"), str)
    }
    config = doc_dict.setdefault("configuration", {})
    annotators = list(config.get("annotators") or [])
    if not any(isinstance(a, dict) and a.get("id") == "zotero" for a in annotators):
        annotators.append(dict(_ZOTERO_ANNOTATOR))
    config["annotators"] = annotators

    added = 0
    new_annotations: list[dict[str, Any]] = []
    new_entities: list[dict[str, Any]] = []

    for raw in raw_annotations:
        if len(existing_ids) + len(new_annotations) >= 10000:
            break
        key = str(raw.get("key") or "").strip()
        if not key:
            continue
        ann_id = f"zotero-{key}"[:100]
        if ann_id in existing_ids:
            continue
        raw_type = normalize_zotero_annotation_type(raw.get("type"))
        if raw_type not in ("highlight", "underline", "note", "text", "image", "ink"):
            continue
        pos = raw.get("position")
        if isinstance(pos, str):
            try:
                pos = json.loads(pos)
            except ValueError:
                continue
        if not isinstance(pos, dict):
            continue
        try:
            validated_position_pages(pos, page_count)
        except ValueError:
            continue

        rects = pos.get("rects") if isinstance(pos.get("rects"), list) else []
        comment = str(raw.get("comment") or "")
        text = str(raw.get("text") or "")
        # Promote positioned Zotero sticky notes/free-text boxes into highlight anchors so they
        # display cleanly on the PDF, appear in the annotation sidebar, and feed AI synthesis.
        if raw_type in ("note", "text") and rects:
            raw_type = "highlight"
        if raw_type in ("highlight", "underline"):
            if not rects:
                continue
            if not text.strip():
                text = comment.strip() or "[Zotero 批注]"

        ann_entry: dict[str, Any] = {
            "id": ann_id,
            "type": raw_type,
            "color": _normalize_color(raw.get("color")),
            "sortIndex": str(raw.get("sortIndex") or ""),
            "position": pos,
            "text": text,
            "comment": comment,
            "tags": [],
        }
        if raw.get("pageLabel") is not None:
            ann_entry["pageLabel"] = str(raw["pageLabel"])
        new_annotations.append(ann_entry)
        existing_ids.add(ann_id)
        if raw_type in ("highlight", "underline"):
            new_entities.append(
                {
                    "annotation_id": ann_id,
                    "annotator_id": "zotero",
                    "target_id": ann_id,
                    "derived_from": None,
                    "decision": "active",
                    "label": None,
                    "notes": comment,
                    "question": "",
                    "resolution": "",
                    "status": "draft",
                    "reviewer": "",
                }
            )
        added += 1

    if not added:
        return 0

    doc_dict["annotations"] = [*doc_dict.get("annotations", []), *new_annotations]
    doc_dict["entities"] = [*doc_dict.get("entities", []), *new_entities]
    payload = pdf_annotations.Save(
        revision=revision,
        document=pdf_annotations.Document.model_validate(doc_dict),
    )
    saved = pdf_annotations.save_workspace(ws, payload)
    with closing(connect()) as db, db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='highlights'"
        ).fetchone():
            WorkbenchStore.sync_highlights_from_document(db, paper, saved["document"])
    return added


def _import_zotero_notes(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    paper: PaperRecord,
    raw_notes: list[dict[str, Any]],
) -> int:
    if not raw_notes:
        return 0
    wb = WorkbenchStore(connect=connect, data_root=lambda: data_root)
    current = wb.get_reading_guide(paper)
    guide = current.get("guide")
    if guide is None:
        guide = {
            "version": 1,
            "sourceSha256": paper["sha256"],
            "example": False,
            "recall": "",
            "framework": {"problem": "", "gap": "", "approach": "", "contribution": ""},
            "claims": [],
            "inbox": [],
        }
    inbox = list(guide.get("inbox") or [])
    existing_ids = {item.get("id") for item in inbox if isinstance(item, dict)}
    now_ms = int(time.time() * 1000)
    added = 0
    for raw in raw_notes:
        key = str(raw.get("key") or "").strip()
        if not key:
            continue
        item_id = f"zotero_note_{key}"
        if item_id in existing_ids:
            continue
        title = str(raw.get("title") or "").strip() or "Zotero 笔记"
        body = str(raw.get("body") or "").strip() or title
        inbox.append(
            {
                "id": item_id,
                "kind": "observation",
                "title": title[:160],
                "body": body,
                "attribution": "inference",
                "createdAt": now_ms,
            }
        )
        existing_ids.add(item_id)
        added += 1

    if not added:
        return 0
    guide["inbox"] = inbox
    wb.save_reading_guide(
        paper,
        base_version=int(current.get("version") or 0),
        guide=guide,
    )
    return added


def enrich_imported_paper(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], PaperRecord],
    paper: PaperRecord,
    entry: Mapping[str, Any],
) -> PaperRecord:
    """Apply Zotero bibliographic metadata, native PDF annotations, and standalone notes idempotently."""
    with closing(connect()) as db:  # tags are kept in the system field, not on the paper
        tags = paper_tags(project_papers(db, [paper]).get(str(paper["id"]), {}))
    updated, changed = merge_paper_metadata({**paper, "tags": tags}, entry)
    if changed:
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            PaperStore._save(db, updated)
        paper = updated

    raw_annotations = entry.get("zotero_annotations")
    if isinstance(raw_annotations, list) and raw_annotations:
        try:
            _import_zotero_pdf_annotations(
                data_root=data_root,
                connect=connect,
                get_paper=get_paper,
                paper=paper,
                raw_annotations=raw_annotations,
            )
        except HTTPException:
            pass

    raw_notes = entry.get("zotero_notes")
    if isinstance(raw_notes, list) and raw_notes:
        try:
            _import_zotero_notes(
                data_root=data_root,
                connect=connect,
                paper=paper,
                raw_notes=raw_notes,
            )
        except HTTPException:
            pass

    return paper
