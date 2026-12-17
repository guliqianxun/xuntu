"""Free notes move into the reading guide, where notes have their one place.

Until 2026-12 a PDF's free notes were written below its highlights and kept in a store of their own
(`data/knowledge.sqlite3`). Each one still live becomes a note of the reading guide. The original is
archived where it is, with its history and fixed excerpts, and stays part of the exports.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from xuntu.knowledge.graph_synthesis import blank_guide
from xuntu.knowledge.knowledge_types import Actor, Note
from xuntu.knowledge.note_graph import append, invalidate, token, transaction
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.reader.pdf_positions import validated_position_pages

logger = logging.getLogger(__name__)


def _live_notes(store: Path) -> dict[str, Any] | None:
    """The stored graph when it holds a note that is not archived. Read-only: most files hold none."""
    with closing(sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'graph'").fetchone():
            return None
        row = db.execute("SELECT payload FROM graph WHERE id = 1").fetchone()
    state = json.loads(row[0]) if row else {"notes": {}}
    live = any(note["status"] != "archived" for note in state["notes"].values())
    return state if live else None


def _drawable(position: dict[str, Any], page_count: int) -> dict[str, Any] | None:
    """The excerpt's place, if the reader's page can draw it. Highlights are checked less strictly, and
    one place the page refuses would keep it from opening the whole guide."""
    position = {key: value for key, value in position.items() if key != "nextPageRects" or value}
    try:
        pages = validated_position_pages(position, page_count)
    except ValueError:
        return None
    areas = [
        page["rects"] and all(x0 < x1 and y0 < y1 for x0, y0, x1, y1 in page["rects"])
        for page in pages
    ]
    return position if all(areas) else None


def _as_guide_note(
    state: dict[str, Any], note: dict[str, Any], *, page_count: int
) -> dict[str, Any]:
    sample = note.get("sample") or {}
    details = [
        ("理由", sample.get("reason")),
        ("条件", sample.get("conditions")),
        ("存疑", sample.get("uncertainties")),
    ]
    for item in note["qualifiers"]:
        value = item.get("value")
        details.append((item["name"], item.get("reason") if value is None else value))
    body = "\n".join(
        [note["body"], *(f"{name}：{value}" for name, value in details if value not in (None, ""))]
    )
    question = note["kind"] == "question" or sample.get("attribution") == "question"
    carried = {
        "id": f"note-{note['id']}",
        "kind": "question"
        if question
        else "term"
        if sample.get("kind") == "term"
        else "observation",
        "title": note["body"].strip().splitlines()[0][:60],
        "body": body,
        "attribution": "question" if question else "inference",
        "createdAt": datetime.fromisoformat(
            state["revisions"][note["revision_id"]]["created_at"]
        ).timestamp(),
    }
    # A guide note points at one place; further excerpts stay with the archived original.
    for anchor in (state["anchors"].get(ident) for ident in note["anchor_ids"]):
        if anchor and isinstance(anchor.get("position"), dict):
            position = _drawable(anchor["position"], page_count)
            carried["source"] = {
                "page": anchor["position"]["pageIndex"] + 1,
                "quote": anchor.get("text") or "",
                "kind": "figure" if anchor.get("type") == "image" else "text",
                "origin": "annotation",
                **({"position": position} if position else {}),
                **(
                    {"machineText": anchor["xuntu_text_source"]}
                    if anchor.get("xuntu_text_source")
                    else {}
                ),
            }
            break
    return carried


def _not_yet_kept(
    fresh: list[dict[str, Any]], live: list[dict[str, Any]], kept: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A note carried before and then changed on another, older installation comes in beside it: which
    of the two texts is right is for the reader to say."""
    texts = {item["id"]: item["body"] for item in kept}
    added = []
    for item, note in zip(fresh, live, strict=True):
        if item["id"] in texts and texts[item["id"]] != item["body"]:
            item = item | {"id": f"{item['id']}-{note['revision_id']}"}
        if item["id"] not in texts:
            added.append(item)
    return added


def carry_free_notes(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    workbench: WorkbenchStore,
) -> int:
    """Carry every live free note over once. Safe to run again; a paper that fails is left as it is."""
    with closing(connect()) as db:
        papers = [json.loads(row["payload"]) for row in db.execute("SELECT payload FROM papers")]
    carried = 0
    for paper in papers:
        directory = data_root / str(paper["id"])
        store = directory / "data/knowledge.sqlite3"
        if not store.is_file() or store.is_symlink():
            continue
        try:
            state = _live_notes(store)
            if state is None:
                continue
            live = [note for note in state["notes"].values() if note["status"] != "archived"]
            current = workbench.get_reading_guide(paper)
            guide = current["guide"] or blank_guide(paper["sha256"])
            kept = guide.get("inbox") or []
            page_count = int(paper.get("page_count") or len(paper["pdf_info"]["pages"]))
            fresh = [_as_guide_note(state, note, page_count=page_count) for note in live]
            added = _not_yet_kept(fresh, live, kept)
            guide["inbox"] = [*added, *kept]
            workbench.save_reading_guide(
                paper,
                base_version=current["version"],
                guide=guide,
                edited_at=current["updated_at"] or max(item["createdAt"] for item in fresh),
            )

            def archive(saved: dict[str, Any], live: list[dict[str, Any]] = live) -> None:
                actor = Actor(id="xuntu", kind="import")
                for note in live:
                    if saved["notes"][note["id"]]["revision_id"] == note["revision_id"]:
                        moved = Note(**(note | {"revision_id": token(), "status": "archived"}))
                        append(saved, moved, "note", actor, "Moved to the reading guide's notes")
                invalidate(saved, actor)

            archived, _ = transaction(directory, archive)
            with closing(connect()) as db, db:
                workbench.sync_knowledge_state(db, paper, archived)
            carried += len(added)
        except Exception:
            logger.warning("free notes of %s were not carried over", paper["id"], exc_info=True)
    return carried
