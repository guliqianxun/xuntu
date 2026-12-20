"""Zotero-style paper item hierarchy, cascading deletion, and parsed asset tree helpers."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.paper_types import PublicPaper
from xuntu.parsing.arxiv_companion import (
    load_or_build_companion_materials,
    normalize_material_key,
)
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.web_snapshot import WebSnapshotError, load_verified_web_snapshot

logger = logging.getLogger(__name__)

OPTIONAL_PAPER_TABLES = (
    "parse_jobs",
    "extraction_runs",
    "local_memberships",
    "paper_zotero_sources",
    "image_annotations",
    "formula_overrides",
    "latex_macros",
    "material_curation",
    "pdf_ink_strokes",
    "paper_verdicts",
    "paper_problems",
    "paper_review_suggestions",
    "paper_conversations",
    "paper_conversation_links",
    "sync_received",
    "reading_positions",
    "reading_events",
    "reading_time",
    "xunzhi_memory",
    "paper_field_values",
)


class AttachPaperBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_parent_id: str = Field(min_length=1, max_length=120)


def table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        is not None
    )


def bump_org_version(db: sqlite3.Connection) -> None:
    if table_exists(db, "organization_version"):
        db.execute("UPDATE organization_version SET version = version + 1 WHERE id = 1")


def safe_remove_paper_dir(data_root: Path, paper_id: str) -> None:
    root = data_root.resolve()
    target = (root / paper_id).resolve()
    if target.parent != root or target.name != paper_id:
        return
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


def delete_single_paper_in_tx(db: sqlite3.Connection, paper_id: str) -> None:
    db.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
    if table_exists(db, "materials"):
        db.execute("DELETE FROM materials WHERE id = ?", (paper_id,))
    for table in OPTIONAL_PAPER_TABLES:
        if table_exists(db, table):
            db.execute(f"DELETE FROM {table} WHERE paper_id = ?", (paper_id,))
    if table_exists(db, "rss_entries"):
        db.execute(
            "UPDATE rss_entries SET saved_paper_id = NULL WHERE saved_paper_id = ?",
            (paper_id,),
        )


def all_papers_in_tx(db: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = db.execute("SELECT id, payload FROM papers").fetchall()
    return {str(row["id"]): json.loads(row["payload"]) for row in rows}


def save_paper_in_tx(db: sqlite3.Connection, paper: dict[str, Any]) -> None:
    db.execute(
        "UPDATE papers SET payload = ? WHERE id = ?",
        (json.dumps(paper, ensure_ascii=False), paper["id"]),
    )


# Backward-compatible private aliases for existing callers/tests.
_table_exists = table_exists
_bump_org_version = bump_org_version
_safe_remove_paper_dir = safe_remove_paper_dir
_delete_single_paper_in_tx = delete_single_paper_in_tx
_all_papers_in_tx = all_papers_in_tx
_save_paper_in_tx = save_paper_in_tx


def delete_paper_cascade(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    cascade: bool = True,
    cancel_parse: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Delete a paper (and optionally attached child items) from SQLite and disk."""
    # Pre-scan targets outside any write lock so cancel_parse cannot deadlock on SQLite.
    pre_targets: list[str] = [paper_id]
    if cascade:
        with closing(connect()) as db:
            all_items = _all_papers_in_tx(db)
            if paper_id not in all_items:
                raise HTTPException(404, "论文不存在")
            pre_targets.extend(
                item["id"] for item in all_items.values() if item.get("parent_paper_id") == paper_id
            )
    if cancel_parse is not None:
        for pid in pre_targets:
            try:
                cancel_parse(pid)
            except Exception:
                logger.warning("cancelling parse job failed for %s", pid, exc_info=True)

    to_remove: list[str] = []
    promoted_parent_id: str | None = None

    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        all_items = _all_papers_in_tx(db)
        target = all_items.get(paper_id)
        if target is None:
            raise HTTPException(404, "论文不存在")

        children = sorted(
            (item for item in all_items.values() if item.get("parent_paper_id") == paper_id),
            key=lambda item: float(item.get("created_at") or 0.0),
        )
        if cascade:
            to_remove = [paper_id, *[child["id"] for child in children]]
        else:
            to_remove = [paper_id]
            if children:
                new_parent = dict(children[0])
                new_parent["parent_paper_id"] = None
                new_parent["updated_at"] = time.time()
                _save_paper_in_tx(db, new_parent)
                promoted_parent_id = new_parent["id"]
                for sibling in children[1:]:
                    updated = dict(sibling)
                    updated["parent_paper_id"] = promoted_parent_id
                    updated["updated_at"] = time.time()
                    _save_paper_in_tx(db, updated)

        for pid in to_remove:
            _delete_single_paper_in_tx(db, pid)
        _bump_org_version(db)

    for pid in to_remove:
        _safe_remove_paper_dir(data_root, pid)

    return {
        "deleted_ids": to_remove,
        "promoted_parent_id": promoted_parent_id,
    }


def attach_paper_to_parent(
    *,
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
    target_parent_id: str,
) -> dict[str, Any]:
    """Attach a paper (and any of its children, flattened to 1 level) under target_parent_id."""
    if paper_id == target_parent_id:
        raise HTTPException(422, "不能将文献合并到自身")

    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        all_items = _all_papers_in_tx(db)
        child = all_items.get(paper_id)
        target = all_items.get(target_parent_id)
        if child is None or target is None:
            raise HTTPException(404, "文献不存在")

        # Keep Zotero-style single-level hierarchy: resolve to top-level parent if target is a child.
        resolved_parent_id = str(target.get("parent_paper_id") or target["id"])
        if resolved_parent_id == paper_id or resolved_parent_id not in all_items:
            raise HTTPException(422, "目标主体无效或存在循环引用")

        now = time.time()
        updated_child = dict(child)
        updated_child["parent_paper_id"] = resolved_parent_id
        updated_child["updated_at"] = now
        _save_paper_in_tx(db, updated_child)

        # Re-parent any existing children of `paper_id` directly under `resolved_parent_id`.
        reparented: list[str] = []
        for item in all_items.values():
            if item.get("parent_paper_id") == paper_id:
                moved = dict(item)
                moved["parent_paper_id"] = resolved_parent_id
                moved["updated_at"] = now
                _save_paper_in_tx(db, moved)
                reparented.append(moved["id"])

        # Copy local collection memberships up to the parent item so organization stays intact.
        if _table_exists(db, "local_memberships"):
            rows = db.execute(
                "SELECT collection_id FROM local_memberships WHERE paper_id = ?",
                (paper_id,),
            ).fetchall()
            for row in rows:
                db.execute(
                    "INSERT OR IGNORE INTO local_memberships (paper_id, collection_id) VALUES (?, ?)",
                    (resolved_parent_id, row["collection_id"]),
                )
            if rows:
                _bump_org_version(db)

    return {
        "paper": updated_child,
        "parent_paper_id": resolved_parent_id,
        "reparented_ids": reparented,
    }


def detach_paper_from_parent(
    *,
    connect: Callable[[], sqlite3.Connection],
    paper_id: str,
) -> dict[str, Any]:
    """Promote an attached child paper back to an independent top-level item."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        all_items = _all_papers_in_tx(db)
        item = all_items.get(paper_id)
        if item is None:
            raise HTTPException(404, "文献不存在")
        updated = dict(item)
        updated["parent_paper_id"] = None
        updated["updated_at"] = time.time()
        _save_paper_in_tx(db, updated)
    return updated


def _extract_single_paper_assets(
    *,
    data_root: Path,
    db: sqlite3.Connection,
    paper: dict[str, Any],
) -> dict[str, Any]:
    paper_id = str(paper["id"])
    media_kind = str(paper.get("media_kind") or "pdf")
    materials: list[dict[str, Any]] = []
    has_canonical_parse = False

    if media_kind == "web":
        try:
            snap = load_verified_web_snapshot(data_root, paper)
            fig_idx = tbl_idx = eq_idx = 0
            for blk in snap.get("blocks") or []:
                kind = blk.get("kind")
                bid = str(blk.get("block_id") or "")
                if kind == "figure":
                    fig_idx += 1
                    caption = str(blk.get("caption") or blk.get("alt") or f"插图 {fig_idx}").strip()
                    materials.append(
                        {
                            "id": bid or f"fig-{fig_idx}",
                            "kind": "figure",
                            "label": f"图 {fig_idx}",
                            "title": caption[:140],
                            "location": bid or f"#{fig_idx}",
                        }
                    )
                elif kind == "table":
                    tbl_idx += 1
                    headers = blk.get("headers") or []
                    caption = str(blk.get("caption") or "").strip() or (
                        " · ".join(str(h) for h in headers[:4] if str(h).strip())
                        or f"表格 {tbl_idx}"
                    )
                    materials.append(
                        {
                            "id": bid or f"tbl-{tbl_idx}",
                            "kind": "table",
                            "label": f"表 {tbl_idx}",
                            "title": caption[:140],
                            "location": bid or f"#{tbl_idx}",
                        }
                    )
                elif kind == "math_block":
                    eq_idx += 1
                    tex = str(blk.get("tex") or "").strip()
                    materials.append(
                        {
                            "id": bid or f"eq-{eq_idx}",
                            "kind": "equation",
                            "label": f"式 ({eq_idx})",
                            "title": tex[:120],
                            "location": bid or f"#{eq_idx}",
                        }
                    )
        except WebSnapshotError:
            pass
    else:
        if paper.get("state") == "ready" and paper.get("parser_provider") in CANONICAL_PROVIDERS:
            try:
                verified = load_verified_parse(data_root, paper)
                has_canonical_parse = True
                fig_idx = tbl_idx = eq_idx = 0
                for page_obj in verified.structure.get("pages") or []:
                    page_num = int(page_obj.get("index", 0)) + 1
                    for fig in page_obj.get("figures") or []:
                        fig_idx += 1
                        caption = str(
                            fig.get("caption") or fig.get("label") or f"插图 {fig_idx}"
                        ).strip()
                        materials.append(
                            {
                                "id": str(fig.get("id") or f"p{page_num}-fig-{fig_idx}"),
                                "kind": "figure",
                                "label": f"图 {fig_idx}",
                                "title": caption[:140],
                                "location": f"p.{page_num}",
                            }
                        )
                    for tbl in page_obj.get("tables") or []:
                        tbl_idx += 1
                        caption = str(tbl.get("caption") or f"表格 {tbl_idx}").strip()
                        materials.append(
                            {
                                "id": str(tbl.get("id") or f"p{page_num}-tbl-{tbl_idx}"),
                                "kind": "table",
                                "label": f"表 {tbl_idx}",
                                "title": caption[:140],
                                "location": f"p.{page_num}",
                            }
                        )
                    for eq in page_obj.get("equations") or []:
                        eq_idx += 1
                        tex = str(eq.get("latex") or eq.get("text") or "").strip()
                        materials.append(
                            {
                                "id": str(eq.get("id") or f"p{page_num}-eq-{eq_idx}"),
                                "kind": "equation",
                                "label": f"式 ({eq_idx})",
                                "title": tex[:120],
                                "location": f"p.{page_num}",
                            }
                        )
            except Exception:
                logger.warning(
                    "listing parsed materials failed for %s", paper.get("id"), exc_info=True
                )

        companion_meta = paper.get("companion_html")
        if isinstance(companion_meta, dict) and companion_meta.get("status") == "ready":
            try:
                comp_items = load_or_build_companion_materials(data_root, paper)
                seen_keys = {
                    k
                    for m in materials
                    for k in [
                        normalize_material_key(
                            str(m.get("kind") or ""),
                            str(m.get("label") or ""),
                            str(m.get("title") or ""),
                        )
                    ]
                    if k is not None
                }
                for c_item in comp_items:
                    c_key = normalize_material_key(
                        str(c_item.get("kind") or ""),
                        str(c_item.get("label") or ""),
                        str(c_item.get("caption") or c_item.get("text") or ""),
                    )
                    if c_key and c_key in seen_keys:
                        continue
                    if c_key:
                        seen_keys.add(c_key)
                    materials.append(
                        {
                            "id": str(c_item.get("id") or ""),
                            "kind": str(c_item.get("kind") or "figure"),
                            "label": str(c_item.get("label") or ""),
                            "title": str(c_item.get("caption") or c_item.get("text") or "")[:140],
                            "location": f"p.{c_item.get('page', 1)}",
                        }
                    )
            except Exception:
                logger.warning(
                    "listing companion materials failed for %s", paper.get("id"), exc_info=True
                )

        # Include curated custom materials (and omit hidden ones) when material_curation exists.
        if _table_exists(db, "material_curation"):
            cur_rows = db.execute(
                "SELECT item_id, op, payload_json FROM material_curation WHERE paper_id = ?",
                (paper_id,),
            ).fetchall()
            hidden_ids = {str(r["item_id"]) for r in cur_rows if r["op"] == "hide"}
            if hidden_ids:
                materials = [m for m in materials if m["id"] not in hidden_ids]
            for r in cur_rows:
                if r["op"] == "custom":
                    try:
                        payload = json.loads(r["payload_json"])
                    except ValueError:
                        continue
                    materials.append(
                        {
                            "id": str(r["item_id"]),
                            "kind": str(payload.get("kind") or "figure"),
                            "label": str(payload.get("label") or "自定义素材"),
                            "title": str(payload.get("title") or payload.get("tex") or "")[:140],
                            "location": f"p.{payload.get('page', 1)}",
                        }
                    )

    highlight_count = 0
    if _table_exists(db, "highlights") and _table_exists(db, "material_snapshots"):
        row = db.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM highlights h
            JOIN material_snapshots s ON s.id = h.snapshot_id
            WHERE s.material_id = ?
            """,
            (paper_id,),
        ).fetchone()
        if row is not None:
            highlight_count = int(row["cnt"])

    ink_stroke_count = 0
    if _table_exists(db, "pdf_ink_strokes"):
        row = db.execute(
            "SELECT payload_json FROM pdf_ink_strokes WHERE paper_id = ?",
            (paper_id,),
        ).fetchone()
        if row is not None:
            try:
                parsed_strokes = json.loads(row["payload_json"])
                if isinstance(parsed_strokes, list):
                    ink_stroke_count = len(parsed_strokes)
            except ValueError:
                pass

    counts = {
        "figures": sum(1 for m in materials if m["kind"] == "figure"),
        "tables": sum(1 for m in materials if m["kind"] == "table"),
        "equations": sum(1 for m in materials if m["kind"] == "equation"),
        "highlights": highlight_count,
        "ink_strokes": ink_stroke_count,
    }
    return {
        "paper_id": paper_id,
        "media_kind": media_kind,
        "has_canonical_parse": has_canonical_parse,
        "companion_html": paper.get("companion_html"),
        "parser_provider": paper.get("parser_provider"),
        "counts": counts,
        "materials": materials[:80],
        "total_materials": len(materials),
    }


def create_paper_hierarchy_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
    get_paper: Callable[[str], dict[str, Any]],
    public: PublicPaper,
    cancel_parse: Callable[[str], Any] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/papers")

    @router.delete("/{ident}")
    def delete_paper(
        ident: str,
        cascade: bool = Query(default=True),
    ):
        return delete_paper_cascade(
            data_root=data_root(),
            connect=connect,
            paper_id=ident,
            cascade=cascade,
            cancel_parse=cancel_parse,
        )

    @router.post("/{ident}/attach")
    def attach_paper(ident: str, body: AttachPaperBody):
        result = attach_paper_to_parent(
            connect=connect,
            paper_id=ident,
            target_parent_id=body.target_parent_id,
        )
        return {
            "paper": public(result["paper"]),
            "parent_paper_id": result["parent_paper_id"],
            "reparented_ids": result["reparented_ids"],
        }

    @router.post("/{ident}/detach")
    def detach_paper(ident: str):
        updated = detach_paper_from_parent(connect=connect, paper_id=ident)
        return public(updated)

    @router.get("/{ident}/assets-tree")
    def get_paper_assets_tree(ident: str):
        paper = get_paper(ident)
        with closing(connect()) as db:
            primary = _extract_single_paper_assets(data_root=data_root(), db=db, paper=paper)
            all_items = _all_papers_in_tx(db)
            children = sorted(
                (item for item in all_items.values() if item.get("parent_paper_id") == ident),
                key=lambda item: float(item.get("created_at") or 0.0),
            )
            child_assets = [
                {
                    "paper": public(child),
                    "assets": _extract_single_paper_assets(
                        data_root=data_root(), db=db, paper=child
                    ),
                }
                for child in children
            ]
        return {
            "paper_id": ident,
            "primary": primary,
            "attachments": child_assets,
        }

    return router
