"""Unified local SQLite storage for materials, snapshots, marks, anchors, and reading guides.

Implements the M1.1 normalized schema in xuntu.sqlite3 while preserving lossless,
non-destructive compatibility with existing source.pdf, pdf_annotations.json,
and knowledge.sqlite3 files.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, TypeGuard

from fastapi import HTTPException

from xuntu.reader import pdf_annotations
from xuntu.reader.pdf_positions import validated_position_pages

logger = logging.getLogger(__name__)

FRAMEWORK_KEYS = ("problem", "gap", "approach", "contribution")
CHECK_KEYS = ("premises", "boundaries", "alternatives", "tests")
COMPARISON_KEYS = ("baseline", "proposal", "conditions", "judgement")
ATTRIBUTIONS = {"paper": "reported", "inference": "inferred", "question": "question"}
NOTE_KINDS = {
    "reason": "evidence",
    "premises": "premise",
    "boundaries": "boundary",
    "alternatives": "alternative",
    "tests": "test",
}
RELATION_KINDS = {
    "supports",
    "illustrates",
    "defines",
    "context",
    "limits",
    "premise",
    "compares",
    "alternative",
    "tests",
}
SOURCE_KINDS = {"text", "figure", "table", "equation", "page"}
SOURCE_ORIGINS = {"selection", "annotation", "demo"}
INBOX_KINDS = {"term", "observation", "question", "snippet"}
OBJECT_CANVAS_NODE_KINDS = {"note", "material", "group"}
OBJECT_CANVAS_EDGE_KINDS = {
    "supports",
    "illustrates",
    "limits",
    "compares",
    "questions",
    "leads_to",
}
OBJECT_CANVAS_PORT_SIDES = {"top", "right", "bottom", "left"}
OBJECT_CANVAS_COLORS = {"teal", "amber", "rose", "slate", "violet"}
OBJECT_CANVAS_PRESET_COLORS = {"1", "2", "3", "4", "5", "6"}
_HEX_CANVAS_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
OBJECT_CANVAS_MATERIAL_KINDS = {"figure", "table", "equation"}


def _valid_canvas_color(value: Any) -> bool:
    if not _is_str(value):
        return False
    return (
        value in OBJECT_CANVAS_COLORS
        or value in OBJECT_CANVAS_PRESET_COLORS
        or bool(_HEX_CANVAS_COLOR_RE.fullmatch(value))
    )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS materials (
    id TEXT PRIMARY KEY,
    media_kind TEXT NOT NULL CHECK(media_kind IN ('pdf', 'web')),
    active_snapshot_id TEXT,
    title TEXT NOT NULL,
    origin_url TEXT,
    visibility_policy TEXT NOT NULL DEFAULT 'default'
        CHECK(visibility_policy IN ('default', 'local_only')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS material_snapshots (
    id TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    metadata_json TEXT NOT NULL,
    supersedes_id TEXT,
    captured_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_material_snapshots_material
    ON material_snapshots(material_id, source_sha256);

CREATE TABLE IF NOT EXISTS highlights (
    id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES material_snapshots(id) ON DELETE CASCADE,
    mark_type TEXT NOT NULL,
    color TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    locator_json TEXT NOT NULL,
    sort_index TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (snapshot_id, id)
);

CREATE TABLE IF NOT EXISTS anchors (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES material_snapshots(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    anchor_kind TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    locator_json TEXT NOT NULL,
    pinned_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anchors_snapshot ON anchors(snapshot_id);

CREATE TABLE IF NOT EXISTS evidence_links (
    id TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    owner_type TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    field_key TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL CHECK(state IN ('draft', 'confirmed')),
    highlight_id TEXT,
    anchor_id TEXT REFERENCES anchors(id),
    locator_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_links_material
    ON evidence_links(material_id, owner_type, owner_id);

CREATE TABLE IF NOT EXISTS atomic_units (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    unit_kind TEXT NOT NULL,
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('reported', 'inferred', 'question')),
    review_state TEXT NOT NULL CHECK(review_state IN ('draft', 'confirmed', 'archived')),
    title TEXT NOT NULL DEFAULT '',
    body_json TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS claims (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    detail_markdown TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS argument_items (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    claim_id TEXT,
    parent_item_id TEXT,
    role TEXT NOT NULL,
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('reported', 'inferred', 'question')),
    review_state TEXT NOT NULL CHECK(review_state IN ('draft', 'confirmed')),
    summary TEXT NOT NULL,
    detail_body TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS comparisons (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    claim_id TEXT,
    sort_order INTEGER NOT NULL,
    dimension TEXT NOT NULL,
    baseline TEXT NOT NULL,
    proposal TEXT NOT NULL,
    conditions TEXT NOT NULL,
    judgement TEXT NOT NULL,
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('reported', 'inferred', 'question')),
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, id)
);

CREATE TABLE IF NOT EXISTS relations (
    id TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    scope_kind TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    source_ref_json TEXT NOT NULL,
    target_ref_json TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    review_state TEXT NOT NULL CHECK(review_state IN ('draft', 'confirmed')),
    explanation TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (material_id, scope_id, id)
);

CREATE TABLE IF NOT EXISTS canvas_layouts (
    scope_key TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    viewport_json TEXT NOT NULL DEFAULT '{}',
    collapsed_ids_json TEXT NOT NULL DEFAULT '[]',
    node_positions_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS material_overviews (
    material_id TEXT PRIMARY KEY REFERENCES materials(id) ON DELETE CASCADE,
    snapshot_id TEXT NOT NULL REFERENCES material_snapshots(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    example INTEGER NOT NULL DEFAULT 0,
    framework_json TEXT NOT NULL,
    recall TEXT NOT NULL DEFAULT '',
    guide_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def snapshot_id_for(material_id: str, source_sha256: str) -> str:
    return f"snap:{material_id}:{source_sha256[:16]}"


def _is_str(value: Any) -> TypeGuard[str]:
    return isinstance(value, str)


def _is_finite_num(value: Any, low: float, high: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and low <= float(value) <= high
    )


def _valid_canvas_image_src(value: Any) -> bool:
    if not _is_str(value):
        return False
    if value == "":
        return True
    if len(value) > 2048 or any(ord(ch) < 32 for ch in value) or "\\" in value:
        return False
    if not value.startswith("/api/"):
        return False
    path_part = value.split("?", 1)[0]
    if ".." in path_part.split("/") or "://" in path_part:
        return False
    return True


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def compute_confirmed_anchor_id(source_sha256: str, source: dict[str, Any]) -> tuple[str, str]:
    """Compute deterministic content-addressed Confirmed Anchor ID and anchor_kind."""
    if source.get("webAnchor"):
        anchor_kind = "web_block"
        payload: dict[str, Any] = {
            "anchor_kind": anchor_kind,
            "quote": source.get("quote") or "",
            "source_sha256": source_sha256,
            "webAnchor": source["webAnchor"],
        }
        digest = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        return f"anchor:{digest}", anchor_kind
    if source.get("machineText"):
        anchor_kind = "pdf_machine"
    elif (
        source.get("kind") in ("figure", "table", "equation")
        and not (source.get("quote") or "").strip()
    ):
        anchor_kind = "pdf_region"
    else:
        anchor_kind = "pdf_native"
    payload = {
        "anchor_kind": anchor_kind,
        "position": source["position"],
        "quote": source.get("quote") or "",
        "source_sha256": source_sha256,
    }
    if source.get("machineText") is not None:
        payload["machineText"] = source["machineText"]
    digest = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return f"anchor:{digest}", anchor_kind


def _valid_web_anchor(web_anchor: Any) -> bool:
    if not isinstance(web_anchor, dict):
        return False
    block_id = web_anchor.get("blockId")
    start = web_anchor.get("start")
    end = web_anchor.get("end")
    if not _is_str(block_id) or not block_id:
        return False
    if type(start) is not int or type(end) is not int or start < 0 or end < start:
        return False
    line_range = web_anchor.get("lineRange")
    if line_range is not None:
        if (
            not isinstance(line_range, list)
            or len(line_range) != 2
            or type(line_range[0]) is not int
            or type(line_range[1]) is not int
            or line_range[0] < 1
            or line_range[1] < line_range[0]
        ):
            return False
    selector = web_anchor.get("selector")
    if selector is not None:
        if not isinstance(selector, dict) or not all(
            _is_str(k) and _is_str(v) for k, v in selector.items()
        ):
            return False
    return True


def _valid_source(source: Any, *, source_sha256: str, page_count: int) -> bool:
    if not isinstance(source, dict):
        return False
    page = source.get("page")
    if type(page) is not int or not 1 <= page <= page_count:
        return False
    if "quote" in source and source["quote"] is not None and not _is_str(source["quote"]):
        return False
    if "kind" in source and source["kind"] is not None and source["kind"] not in SOURCE_KINDS:
        return False
    if (
        "origin" in source
        and source["origin"] is not None
        and source["origin"] not in SOURCE_ORIGINS
    ):
        return False
    if (
        "annotationId" in source
        and source["annotationId"] is not None
        and not _is_str(source["annotationId"])
    ):
        return False
    evidence_state = source.get("evidenceState")
    if evidence_state is not None and evidence_state not in ("draft", "confirmed"):
        return False
    anchor_id = source.get("anchorId")
    if anchor_id is not None and (
        not _is_str(anchor_id)
        or not re.fullmatch(r"(?:anchor|pdf-anchor):[0-9a-f]{32,64}", anchor_id)
    ):
        return False
    pinned_at = source.get("pinnedAt")
    if pinned_at is not None and (
        not isinstance(pinned_at, (int, float))
        or isinstance(pinned_at, bool)
        or not math.isfinite(float(pinned_at))
        or float(pinned_at) < 0
    ):
        return False
    machine = source.get("machineText")
    if machine is not None:
        if (
            not isinstance(machine, dict)
            or machine.get("source_sha256") != source_sha256
            or not _is_str(machine.get("layout_sha256"))
        ):
            return False
    position = source.get("position")
    if position is not None:
        if not isinstance(position, dict) or position.get("pageIndex") != page - 1:
            return False
        try:
            pages = validated_position_pages(position, page_count)
        except ValueError:
            return False
        if not pages:
            return False
    web_anchor = source.get("webAnchor")
    if web_anchor is not None and not _valid_web_anchor(web_anchor):
        return False
    if evidence_state == "confirmed":
        if (position is None and web_anchor is None) or not anchor_id:
            return False
        expected_id, _ = compute_confirmed_anchor_id(source_sha256, source)
        if anchor_id.startswith("anchor:") and anchor_id != expected_id:
            return False
    return True


def validate_reading_guide(guide: Any, *, source_sha256: str, page_count: int) -> dict[str, Any]:
    """Validate incoming ReadingGuide payload against exact source SHA-256 and PDF geometry."""
    if not isinstance(guide, dict):
        raise HTTPException(422, "阅读框架记录格式无效")
    if guide.get("version") != 1:
        raise HTTPException(422, "不支持的阅读框架版本")
    if guide.get("sourceSha256") != source_sha256:
        raise HTTPException(409, "阅读框架与当前原文 SHA-256 不一致；原记录未被覆盖")
    if not isinstance(guide.get("example"), bool) or not _is_str(guide.get("recall")):
        raise HTTPException(422, "阅读框架摘要字段无效")
    framework = guide.get("framework")
    if not isinstance(framework, dict) or any(
        not _is_str(framework.get(key)) for key in FRAMEWORK_KEYS
    ):
        raise HTTPException(422, "阅读框架研究问题或核心概括字段无效")

    checks = guide.get("frameworkChecks")
    if checks is not None:
        if not isinstance(checks, dict):
            raise HTTPException(422, "阅读框架检验项格式无效")
        for key in CHECK_KEYS:
            entry = checks.get(key)
            if (
                not isinstance(entry, dict)
                or not _is_str(entry.get("text"))
                or entry.get("attribution") not in ATTRIBUTIONS
            ):
                raise HTTPException(422, "阅读框架检验项内容或归因无效")

    claims = guide.get("claims")
    if not isinstance(claims, list) or len(claims) > 500:
        raise HTTPException(422, "阅读框架论点列表无效")
    claim_ids: set[str] = set()
    for claim in claims:
        if not isinstance(claim, dict):
            raise HTTPException(422, "论点结构无效")
        cid = claim.get("id")
        if not _is_str(cid) or not cid or cid in claim_ids:
            raise HTTPException(422, "论点 ID 缺失或重复")
        claim_ids.add(cid)

    comparisons = guide.get("frameworkComparisons")
    if comparisons is not None:
        if not isinstance(comparisons, list) or len(comparisons) > 1000:
            raise HTTPException(422, "横向比较列表无效")
        comp_ids: set[str] = set()
        for row in comparisons:
            if not isinstance(row, dict):
                raise HTTPException(422, "横向比较项结构无效")
            rid = row.get("id")
            owner = row.get("claimId")
            if (
                not _is_str(rid)
                or not rid
                or rid in comp_ids
                or (owner is not None and owner not in claim_ids)
                or not _is_str(row.get("dimension"))
                or any(not _is_str(row.get(k)) for k in COMPARISON_KEYS)
                or row.get("attribution") not in ATTRIBUTIONS
            ):
                raise HTTPException(422, "横向比较项字段或归属论点无效")
            comp_ids.add(rid)

    notes = guide.get("argumentNotes")
    if notes is not None:
        if not isinstance(notes, list) or len(notes) > 2000:
            raise HTTPException(422, "论证补充笔记列表无效")
        note_ids: set[str] = set()
        for item in notes:
            if not isinstance(item, dict):
                raise HTTPException(422, "论证补充笔记结构无效")
            nid = item.get("id")
            owner = item.get("claimId")
            if (
                not _is_str(nid)
                or not nid
                or nid in note_ids
                or not _is_str(item.get("text"))
                or (owner is not None and owner not in claim_ids)
                or item.get("kind") not in NOTE_KINDS
                or item.get("attribution") not in ATTRIBUTIONS
            ):
                raise HTTPException(422, "论证补充笔记字段或归属论点无效")
            note_ids.add(nid)

    inbox = guide.get("inbox")
    if inbox is not None:
        if not isinstance(inbox, list) or len(inbox) > 1000:
            raise HTTPException(422, "笔记列表无效")
        inbox_ids: set[str] = set()
        for item in inbox:
            if not isinstance(item, dict):
                raise HTTPException(422, "笔记结构无效")
            iid = item.get("id")
            created_at = item.get("createdAt")
            src = item.get("source")
            if (
                not _is_str(iid)
                or not iid
                or iid in inbox_ids
                or item.get("kind") not in INBOX_KINDS
                or not _is_str(item.get("title"))
                or not _is_str(item.get("body"))
                or item.get("attribution") not in ATTRIBUTIONS
                or not isinstance(created_at, (int, float))
                or isinstance(created_at, bool)
                or not math.isfinite(float(created_at))
                or float(created_at) < 0
                or (
                    src is not None
                    and not _valid_source(src, source_sha256=source_sha256, page_count=page_count)
                )
            ):
                raise HTTPException(422, "笔记字段或出处无效")
            inbox_ids.add(iid)

    sources_map = guide.get("sources")
    if sources_map is not None:
        if not isinstance(sources_map, dict):
            raise HTTPException(422, "阅读框架原文关联映射无效")
        for key, items in sources_map.items():
            if (
                not _is_str(key)
                or not isinstance(items, list)
                or not all(
                    _valid_source(src, source_sha256=source_sha256, page_count=page_count)
                    for src in items
                )
            ):
                raise HTTPException(422, "阅读框架关联出处页码或坐标无效")

    for claim in claims:
        if any(
            not _is_str(claim.get(field))
            for field in ("title", "statement", "detail", "question", "formula", "reflection")
        ) or not _valid_source(
            claim.get("source"), source_sha256=source_sha256, page_count=page_count
        ):
            raise HTTPException(422, "论点内容或出处无效")
        relations = claim.get("relations")
        if not isinstance(relations, list):
            raise HTTPException(422, "论点证据关联列表无效")
        rel_ids: set[str] = set()
        for rel in relations:
            if not isinstance(rel, dict):
                raise HTTPException(422, "论点证据项无效")
            rid = rel.get("id")
            if (
                not _is_str(rid)
                or not rid
                or rid in rel_ids
                or not _is_str(rel.get("title"))
                or not _is_str(rel.get("explanation"))
                or rel.get("kind") not in RELATION_KINDS
                or rel.get("origin") not in {"demo", "reader"}
                or not _valid_source(
                    rel.get("source"), source_sha256=source_sha256, page_count=page_count
                )
                or (
                    "detached" in rel
                    and rel["detached"] is not None
                    and not isinstance(rel["detached"], bool)
                )
            ):
                raise HTTPException(422, "论点证据关联字段或出处无效")
            rel_ids.add(rid)

        valid_nodes = (
            {"claim"}
            | {f"source:{rel['id']}" for rel in relations}
            | {f"note:{item['id']}" for item in (notes or []) if item.get("claimId") == claim["id"]}
            | {
                f"comparison:{row['id']}"
                for row in (comparisons or [])
                if row.get("claimId") == claim["id"]
            }
        )
        positions = claim.get("graphPositions")
        if positions is not None:
            if not isinstance(positions, dict):
                raise HTTPException(422, "关系图节点位置格式无效")
            for node_id, point in positions.items():
                if (
                    node_id not in valid_nodes
                    or not isinstance(point, dict)
                    or not all(
                        isinstance(point.get(axis), (int, float))
                        and not isinstance(point.get(axis), bool)
                        and 0 <= float(point[axis]) <= 4000
                        for axis in ("x", "y")
                    )
                ):
                    raise HTTPException(422, "关系图节点位置超出允许范围或指向未知节点")
        collapsed = claim.get("collapsedNodes")
        if collapsed is not None:
            if (
                not isinstance(collapsed, list)
                or len(set(collapsed)) != len(collapsed)
                or not all(_is_str(node_id) and node_id in valid_nodes for node_id in collapsed)
            ):
                raise HTTPException(422, "关系图折叠节点列表无效")
        connections = claim.get("connections")
        if connections is not None:
            if not isinstance(connections, list):
                raise HTTPException(422, "关系图连线列表无效")
            edge_ids: set[str] = set()
            for edge in connections:
                if not isinstance(edge, dict):
                    raise HTTPException(422, "关系图连线结构无效")
                eid = edge.get("id")
                edge_sources = edge.get("sources")
                if (
                    not _is_str(eid)
                    or not eid
                    or eid in edge_ids
                    or edge.get("from") not in valid_nodes
                    or edge.get("to") not in valid_nodes
                    or edge.get("from") == edge.get("to")
                    or edge.get("kind") not in RELATION_KINDS
                    or not _is_str(edge.get("explanation"))
                    or (
                        edge_sources is not None
                        and (
                            not isinstance(edge_sources, list)
                            or not all(
                                _valid_source(
                                    src, source_sha256=source_sha256, page_count=page_count
                                )
                                for src in edge_sources
                            )
                        )
                    )
                ):
                    raise HTTPException(422, "关系图连线端点或出处无效")
                edge_ids.add(eid)

    object_canvas = guide.get("objectCanvas")
    if object_canvas is not None:
        if (
            not isinstance(object_canvas, dict)
            or type(object_canvas.get("version")) is not int
            or object_canvas.get("version") != 1
        ):
            raise HTTPException(422, "对象白板结构或版本无效")
        viewport = object_canvas.get("viewport")
        if viewport is not None:
            if (
                not isinstance(viewport, dict)
                or not _is_finite_num(viewport.get("panX"), -100000.0, 100000.0)
                or not _is_finite_num(viewport.get("panY"), -100000.0, 100000.0)
                or not _is_finite_num(viewport.get("zoom"), 0.15, 3.0)
            ):
                raise HTTPException(422, "对象白板视口参数超出允许范围")
        canvas_nodes = object_canvas.get("nodes")
        if not isinstance(canvas_nodes, list) or len(canvas_nodes) > 1000:
            raise HTTPException(422, "对象白板节点列表无效或超出上限")
        canvas_node_ids: set[str] = set()
        for node in canvas_nodes:
            if not isinstance(node, dict):
                raise HTTPException(422, "对象白板节点结构无效")
            nid = node.get("id")
            width = node.get("width")
            height = node.get("height")
            color = node.get("color")
            mat_id = node.get("materialId")
            mat_kind = node.get("materialKind")
            img_src = node.get("imageSrc")
            tex = node.get("tex")
            node_src = node.get("source")
            if (
                not _is_str(nid)
                or not nid
                or nid in canvas_node_ids
                or node.get("kind") not in OBJECT_CANVAS_NODE_KINDS
                or not _is_finite_num(node.get("x"), -50000.0, 50000.0)
                or not _is_finite_num(node.get("y"), -50000.0, 50000.0)
                or (width is not None and not _is_finite_num(width, 120.0, 2400.0))
                or (height is not None and not _is_finite_num(height, 60.0, 2400.0))
                or not _is_str(node.get("title"))
                or not _is_str(node.get("markdown"))
                or (color is not None and not _valid_canvas_color(color))
                or (mat_id is not None and not _is_str(mat_id))
                or (mat_kind is not None and mat_kind not in OBJECT_CANVAS_MATERIAL_KINDS)
                or (img_src is not None and not _valid_canvas_image_src(img_src))
                or (tex is not None and not _is_str(tex))
                or (
                    node_src is not None
                    and not _valid_source(
                        node_src, source_sha256=source_sha256, page_count=page_count
                    )
                )
            ):
                raise HTTPException(422, "对象白板节点字段、坐标或资源路径无效")
            canvas_node_ids.add(nid)

        canvas_edges = object_canvas.get("edges")
        if not isinstance(canvas_edges, list) or len(canvas_edges) > 2000:
            raise HTTPException(422, "对象白板连线列表无效或超出上限")
        canvas_edge_ids: set[str] = set()
        for edge in canvas_edges:
            if not isinstance(edge, dict):
                raise HTTPException(422, "对象白板连线结构无效")
            eid = edge.get("id")
            from_node = edge.get("fromNode")
            to_node = edge.get("toNode")
            from_side = edge.get("fromSide")
            to_side = edge.get("toSide")
            if (
                not _is_str(eid)
                or not eid
                or eid in canvas_edge_ids
                or not _is_str(from_node)
                or not _is_str(to_node)
                or from_node == to_node
                or from_node not in canvas_node_ids
                or to_node not in canvas_node_ids
                or (from_side is not None and from_side not in OBJECT_CANVAS_PORT_SIDES)
                or (to_side is not None and to_side not in OBJECT_CANVAS_PORT_SIDES)
                or edge.get("kind") not in OBJECT_CANVAS_EDGE_KINDS
                or not _is_str(edge.get("label"))
            ):
                raise HTTPException(422, "对象白板连线端点或关系类型无效")
            canvas_edge_ids.add(eid)

    try:
        _json_text(guide)
    except ValueError as error:
        raise HTTPException(422, "阅读框架包含非法数值") from error
    return guide


class WorkbenchStore:
    """Manage unified local SQLite tables in xuntu.sqlite3."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        data_root: Callable[[], Path],
    ) -> None:
        self.connect = connect
        self.data_root = data_root

    @staticmethod
    def initialize(db: sqlite3.Connection) -> None:
        db.executescript(SCHEMA_SQL)
        cols = {str(row[1]) for row in db.execute("PRAGMA table_info(canvas_layouts)").fetchall()}
        if "updated_at" not in cols:
            db.execute("ALTER TABLE canvas_layouts ADD COLUMN updated_at REAL NOT NULL DEFAULT 0")

    @staticmethod
    def ensure_material_from_paper(db: sqlite3.Connection, paper: dict[str, Any]) -> str:
        ident = paper["id"]
        digest = paper["sha256"]
        snap_id = snapshot_id_for(ident, digest)
        now = time.time()
        created = float(paper.get("created_at") or now)
        updated = float(paper.get("updated_at") or now)
        title = str(paper.get("title") or ident)
        media_kind = "web" if paper.get("media_kind") == "web" else "pdf"
        origin_url = paper.get("origin_url") or None
        byte_size = int(paper.get("bytes") or 0)
        metadata_json = _json_text(paper.get("pdf_info") or {})

        db.execute(
            """
            INSERT INTO materials (
                id, media_kind, active_snapshot_id, title, origin_url,
                visibility_policy, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'default', ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                active_snapshot_id = excluded.active_snapshot_id,
                title = excluded.title,
                origin_url = COALESCE(excluded.origin_url, materials.origin_url),
                updated_at = excluded.updated_at
            """,
            (ident, media_kind, snap_id, title, origin_url, created, updated),
        )
        db.execute(
            """
            INSERT INTO material_snapshots (
                id, material_id, source_sha256, byte_size, metadata_json, supersedes_id, captured_at
            ) VALUES (?, ?, ?, ?, ?, NULL, ?)
            ON CONFLICT(id) DO UPDATE SET
                byte_size = excluded.byte_size,
                metadata_json = excluded.metadata_json
            """,
            (snap_id, ident, digest, byte_size, metadata_json, created),
        )
        return snap_id

    @classmethod
    def sync_highlights_from_document(
        cls, db: sqlite3.Connection, paper: dict[str, Any], document: dict[str, Any]
    ) -> None:
        if document.get("source_sha256") != paper.get("sha256"):
            return
        snap_id = cls.ensure_material_from_paper(db, paper)
        entities = {
            item["annotation_id"]: item
            for item in document.get("entities", [])
            if isinstance(item, dict) and isinstance(item.get("annotation_id"), str)
        }
        now = time.time()
        existing_rows = db.execute(
            """
            SELECT id, mark_type, color, quote, comment, locator_json, sort_index, updated_at
            FROM highlights
            WHERE snapshot_id = ?
            """,
            (snap_id,),
        ).fetchall()
        existing_by_id: dict[str, tuple[tuple[str, str, str, str, str, str], float]] = {
            str(r["id"]): (
                (
                    str(r["mark_type"]),
                    str(r["color"]),
                    str(r["quote"]),
                    str(r["comment"]),
                    str(r["locator_json"]),
                    str(r["sort_index"]),
                ),
                float(r["updated_at"]),
            )
            for r in existing_rows
        }
        db.execute("DELETE FROM highlights WHERE snapshot_id = ?", (snap_id,))
        for raw in document.get("annotations", []):
            if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
                continue
            ann_id = raw["id"]
            raw_type = str(raw.get("type") or "highlight")
            mark_type = "region" if raw_type == "image" else raw_type
            color = str(raw.get("color") or "#ffd400")
            quote = str(raw.get("text") or "")
            comment = str(raw.get("comment") or "")
            locator = {
                "position": raw.get("position"),
                "raw_type": raw_type,
                "pageLabel": raw.get("pageLabel"),
                "tags": raw.get("tags", []),
                **(
                    {"xuntu_text_source": raw["xuntu_text_source"]}
                    if "xuntu_text_source" in raw
                    else {}
                ),
                **({"entity": entities[ann_id]} if ann_id in entities else {}),
            }
            locator_json = _json_text(locator)
            sort_index = str(raw.get("sortIndex") or "")
            fingerprint = (mark_type, color, quote, comment, locator_json, sort_index)
            prev = existing_by_id.get(ann_id)
            row_updated_at = prev[1] if prev is not None and prev[0] == fingerprint else now
            db.execute(
                """
                INSERT INTO highlights (
                    id, snapshot_id, mark_type, color, quote, comment,
                    locator_json, sort_index, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ann_id,
                    snap_id,
                    mark_type,
                    color,
                    quote,
                    comment,
                    locator_json,
                    sort_index,
                    row_updated_at,
                ),
            )

    @classmethod
    def sync_knowledge_state(
        cls, db: sqlite3.Connection, paper: dict[str, Any], state: dict[str, Any]
    ) -> None:
        digest = paper["sha256"]
        if state.get("source_sha256", digest) != digest:
            return
        ident = paper["id"]
        snap_id = cls.ensure_material_from_paper(db, paper)
        now = time.time()

        anchors = state.get("anchors")
        if isinstance(anchors, dict):
            for anchor_id, anchor in anchors.items():
                if not isinstance(anchor_id, str) or not isinstance(anchor, dict):
                    continue
                if anchor.get("source_sha256", digest) != digest:
                    continue
                if anchor.get("xuntu_text_source"):
                    anchor_kind = "pdf_machine"
                elif anchor.get("type") == "image":
                    anchor_kind = "pdf_region"
                else:
                    anchor_kind = "pdf_native"
                db.execute(
                    """
                    INSERT OR IGNORE INTO anchors (
                        id, snapshot_id, source_sha256, anchor_kind, quote, locator_json, pinned_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        anchor_id,
                        snap_id,
                        digest,
                        anchor_kind,
                        str(anchor.get("text") or ""),
                        _json_text(anchor),
                        now,
                    ),
                )

        notes = state.get("notes")
        if isinstance(notes, dict):
            db.execute(
                "DELETE FROM atomic_units WHERE material_id = ? AND id NOT LIKE 'inbox:%'",
                (ident,),
            )
            db.execute(
                "DELETE FROM evidence_links WHERE material_id = ? AND owner_type = 'atomic_unit'",
                (ident,),
            )
            for note_id, note in notes.items():
                if not isinstance(note_id, str) or not isinstance(note, dict):
                    continue
                research = note.get("research")
                if isinstance(research, dict) and research.get("object_type") == "term":
                    unit_kind = "term"
                elif isinstance(research, dict) and research.get("object_type") == "fact":
                    unit_kind = "observation"
                elif note.get("kind") == "question":
                    unit_kind = "question"
                else:
                    unit_kind = "note"

                if isinstance(research, dict) and research.get("inference") == "inferred":
                    epistemic = "inferred"
                elif note.get("kind") == "question":
                    epistemic = "question"
                else:
                    epistemic = "reported"

                status = note.get("status")
                if status == "archived":
                    review_state = "archived"
                elif status == "reviewed":
                    review_state = "confirmed"
                else:
                    review_state = "draft"

                title = ""
                if isinstance(research, dict):
                    title = str(research.get("canonical_name") or research.get("claim_text") or "")
                if not title:
                    title = str(note.get("title") or note.get("body", "")[:80])

                db.execute(
                    """
                    INSERT INTO atomic_units (
                        id, material_id, unit_kind, epistemic_status, review_state,
                        title, body_json, revision_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        note_id,
                        ident,
                        unit_kind,
                        epistemic,
                        review_state,
                        title,
                        _json_text(note),
                        str(note.get("revision_id") or uuid.uuid4().hex),
                        now,
                    ),
                )
                for index, anchor_id in enumerate(note.get("anchor_ids") or []):
                    if not isinstance(anchor_id, str):
                        continue
                    anchor_exists = db.execute(
                        "SELECT 1 FROM anchors WHERE id = ?", (anchor_id,)
                    ).fetchone()
                    if not anchor_exists:
                        continue
                    link_id = hashlib.sha256(
                        f"{ident}:atomic_unit:{note_id}:{index}:{anchor_id}".encode()
                    ).hexdigest()[:24]
                    db.execute(
                        """
                        INSERT OR REPLACE INTO evidence_links (
                            id, material_id, owner_type, owner_id, field_key,
                            state, highlight_id, anchor_id, locator_json
                        ) VALUES (?, ?, 'atomic_unit', ?, 'anchor', 'confirmed', NULL, ?, '{}')
                        """,
                        (link_id, ident, note_id, anchor_id),
                    )

    def bootstrap_legacy_storage(self) -> None:
        """Idempotently map existing papers, pdf_annotations.json, and knowledge.sqlite3 into SQLite."""
        root = self.data_root().resolve()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.initialize(db)
            has_papers = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='papers'"
            ).fetchone()
            if not has_papers:
                return
            rows = db.execute("SELECT payload FROM papers").fetchall()
            for row in rows:
                try:
                    paper = json.loads(row[0])
                except ValueError:
                    continue
                if (
                    not isinstance(paper, dict)
                    or not _is_str(paper.get("id"))
                    or not _is_str(paper.get("sha256"))
                ):
                    continue
                self.ensure_material_from_paper(db, paper)
                ident = paper["id"]
                if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
                    continue
                directory = (root / ident).resolve()
                if directory.parent != root:
                    continue
                ann_file = directory / "data/pdf_annotations.json"
                if ann_file.is_file() and not ann_file.is_symlink():
                    try:
                        pages = paper.get("pdf_info", {}).get("pages", [])
                        info = {
                            "pdf_sha256": paper["sha256"],
                            "pdf_page_count": len(pages),
                            "title": paper.get("title", ident),
                        }
                        doc, _, _ = pdf_annotations.read(directory, info)
                        self.sync_highlights_from_document(db, paper, doc)
                    except Exception:
                        logger.warning("legacy highlight sync failed for %s", ident, exc_info=True)
                knowledge_file = directory / "data/knowledge.sqlite3"
                if knowledge_file.is_file() and not knowledge_file.is_symlink():
                    try:
                        with closing(
                            sqlite3.connect(
                                knowledge_file.resolve().as_uri() + "?mode=ro", uri=True
                            )
                        ) as kdb:
                            kdb.execute("PRAGMA query_only = ON")
                            krow = kdb.execute("SELECT payload FROM graph WHERE id=1").fetchone()
                            if krow:
                                self.sync_knowledge_state(db, paper, json.loads(krow[0]))
                    except Exception:
                        logger.warning(
                            "legacy knowledge graph sync failed for %s", ident, exc_info=True
                        )

    def pin_reading_source(self, paper: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
        """Mint an immutable, content-addressed Confirmed Anchor in the anchors table."""
        digest = paper["sha256"]
        pages = paper.get("pdf_info", {}).get("pages", [])
        page_count = int(paper.get("page_count") or len(pages))
        if page_count < 1:
            raise HTTPException(409, "论文缺少有效页数信息，无法固化证据锚点")
        stripped = {
            k: v for k, v in source.items() if k not in ("evidenceState", "anchorId", "pinnedAt")
        }
        if not _valid_source(stripped, source_sha256=digest, page_count=page_count):
            raise HTTPException(422, "待固化证据的页码或几何坐标无效")
        if stripped.get("position") is None and stripped.get("webAnchor") is None:
            raise HTTPException(422, "仅页码定位无法固化为精确证据锚点；请先选文或框选区域")
        anchor_id, anchor_kind = compute_confirmed_anchor_id(digest, stripped)
        now = time.time()
        locator = {
            "page": stripped["page"],
            **({"position": stripped["position"]} if stripped.get("position") is not None else {}),
            **(
                {"webAnchor": stripped["webAnchor"]}
                if stripped.get("webAnchor") is not None
                else {}
            ),
            "kind": stripped.get("kind") or "text",
            **(
                {"native_annotation_id": stripped["annotationId"]}
                if stripped.get("annotationId")
                else {}
            ),
            **(
                {"xuntu_text_source": stripped["machineText"]}
                if stripped.get("machineText")
                else {}
            ),
        }
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.initialize(db)
            snap_id = self.ensure_material_from_paper(db, paper)
            db.execute(
                """
                INSERT OR IGNORE INTO anchors (
                    id, snapshot_id, source_sha256, anchor_kind, quote, locator_json, pinned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    anchor_id,
                    snap_id,
                    digest,
                    anchor_kind,
                    str(stripped.get("quote") or ""),
                    _json_text(locator),
                    now,
                ),
            )
            row = db.execute("SELECT pinned_at FROM anchors WHERE id = ?", (anchor_id,)).fetchone()
            pinned_at = float(row[0]) if row else now
        return {
            "anchor_id": anchor_id,
            "anchor_kind": anchor_kind,
            "source_sha256": digest,
            "pinned_at": pinned_at,
        }

    def list_anchors(self, paper: dict[str, Any]) -> list[dict[str, Any]]:
        snap_id = snapshot_id_for(paper["id"], paper["sha256"])
        with closing(self.connect()) as db:
            self.initialize(db)
            rows = db.execute(
                """
                SELECT id, source_sha256, anchor_kind, quote, locator_json, pinned_at
                FROM anchors WHERE snapshot_id = ? ORDER BY pinned_at ASC, id ASC
                """,
                (snap_id,),
            ).fetchall()
        return [
            {
                "id": row[0],
                "source_sha256": row[1],
                "anchor_kind": row[2],
                "quote": row[3],
                "locator": json.loads(row[4]),
                "pinned_at": float(row[5]),
            }
            for row in rows
        ]

    def get_reading_guide(self, paper: dict[str, Any]) -> dict[str, Any]:
        ident = paper["id"]
        digest = paper["sha256"]
        with closing(self.connect()) as db:
            self.initialize(db)
            row = db.execute(
                """
                SELECT source_sha256, version, guide_json, updated_at
                FROM material_overviews WHERE material_id = ?
                """,
                (ident,),
            ).fetchone()
        if row is None:
            return {"exists": False, "version": 0, "updated_at": None, "guide": None}
        if row[0] != digest:
            raise HTTPException(409, "已保存的阅读框架与当前论文原文版本不一致")
        return {
            "exists": True,
            "version": int(row[1]),
            "updated_at": float(row[3]),
            "guide": json.loads(row[2]),
        }

    def save_reading_guide(
        self,
        paper: dict[str, Any],
        *,
        base_version: int,
        guide: dict[str, Any],
        edited_at: float | None = None,
    ) -> dict[str, Any]:
        """`edited_at`: when the reader last changed it, if that is not now. Merging two copies of a
        library keeps the later one, so upkeep must not make an old guide look newly edited."""
        ident = paper["id"]
        digest = paper["sha256"]
        pages = paper.get("pdf_info", {}).get("pages", [])
        page_count = int(paper.get("page_count") or len(pages))
        if page_count < 1:
            raise HTTPException(409, "论文缺少有效页数信息，无法校验阅读框架")
        validated = validate_reading_guide(guide, source_sha256=digest, page_count=page_count)
        now = time.time() if edited_at is None else edited_at
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.initialize(db)
            snap_id = self.ensure_material_from_paper(db, paper)
            existing = db.execute(
                "SELECT source_sha256, version, guide_json FROM material_overviews WHERE material_id = ?",
                (ident,),
            ).fetchone()
            current_version = int(existing[1]) if existing else 0
            if existing and existing[0] != digest:
                raise HTTPException(409, "已保存的阅读框架与当前论文原文版本不一致")
            if base_version != current_version:
                raise HTTPException(409, "研读框架已在其他窗口更新，请重新载入或先下载当前草稿")
            if existing and json.loads(existing[2]) == validated:
                return {
                    "exists": True,
                    "version": current_version,
                    "updated_at": now,
                    "guide": validated,
                }
            next_version = current_version + 1
            self._write_normalized_guide(
                db,
                material_id=ident,
                snapshot_id=snap_id,
                source_sha256=digest,
                version=next_version,
                guide=validated,
                updated_at=now,
            )
        return {
            "exists": True,
            "version": next_version,
            "updated_at": now,
            "guide": validated,
        }

    def migrate_reading_guides(self, items: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Idempotently import legacy browser localStorage ReadingGuide entries into SQLite."""
        migrated: list[str] = []
        already_exists: list[str] = []
        skipped: list[str] = []
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.initialize(db)
            for entry in items:
                paper_id = entry.get("paper_id")
                raw_guide = entry.get("guide")
                if not _is_str(paper_id) or not isinstance(raw_guide, dict):
                    skipped.append(str(paper_id or ""))
                    continue
                if raw_guide.get("example") is True:
                    skipped.append(paper_id)
                    continue
                prow = db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()
                if prow is None:
                    skipped.append(paper_id)
                    continue
                paper = json.loads(prow[0])
                digest = paper.get("sha256")
                pages = paper.get("pdf_info", {}).get("pages", [])
                page_count = int(paper.get("page_count") or len(pages))
                if not _is_str(digest) or page_count < 1 or raw_guide.get("sourceSha256") != digest:
                    skipped.append(paper_id)
                    continue
                existing = db.execute(
                    "SELECT version FROM material_overviews WHERE material_id = ?",
                    (paper_id,),
                ).fetchone()
                if existing is not None:
                    already_exists.append(paper_id)
                    continue
                try:
                    validated = validate_reading_guide(
                        raw_guide, source_sha256=digest, page_count=page_count
                    )
                except HTTPException:
                    skipped.append(paper_id)
                    continue
                snap_id = self.ensure_material_from_paper(db, paper)
                self._write_normalized_guide(
                    db,
                    material_id=paper_id,
                    snapshot_id=snap_id,
                    source_sha256=digest,
                    version=1,
                    guide=validated,
                    updated_at=now,
                )
                migrated.append(paper_id)
        return {
            "migrated": migrated,
            "already_exists": already_exists,
            "skipped": skipped,
        }

    @classmethod
    def save_validated_guide_in_tx(
        cls,
        db: sqlite3.Connection,
        *,
        paper: dict[str, Any],
        guide: dict[str, Any],
        version: int,
        updated_at: float,
        page_count: int | None = None,
    ) -> dict[str, Any]:
        """Validate and persist a ReadingGuide within an active IMMEDIATE transaction."""
        ident = str(paper["id"])
        digest = str(paper["sha256"])
        pages = paper.get("pdf_info", {}).get("pages", [])
        resolved_pages = max(1, int(page_count or paper.get("page_count") or len(pages) or 1))
        validated = validate_reading_guide(guide, source_sha256=digest, page_count=resolved_pages)
        snap_id = cls.ensure_material_from_paper(db, paper)
        cls._write_normalized_guide(
            db,
            material_id=ident,
            snapshot_id=snap_id,
            source_sha256=digest,
            version=version,
            guide=validated,
            updated_at=updated_at,
        )
        return validated

    @staticmethod
    def _write_normalized_guide(
        db: sqlite3.Connection,
        *,
        material_id: str,
        snapshot_id: str,
        source_sha256: str,
        version: int,
        guide: dict[str, Any],
        updated_at: float,
    ) -> None:
        rev_prefix = f"g{version}"
        db.execute("DELETE FROM claims WHERE material_id = ?", (material_id,))
        db.execute("DELETE FROM argument_items WHERE material_id = ?", (material_id,))
        db.execute("DELETE FROM comparisons WHERE material_id = ?", (material_id,))
        db.execute("DELETE FROM relations WHERE material_id = ?", (material_id,))
        db.execute(
            "DELETE FROM canvas_layouts WHERE material_id = ? AND scope_key NOT LIKE 'web-highlights:%'",
            (material_id,),
        )
        db.execute(
            "DELETE FROM atomic_units WHERE material_id = ? AND id LIKE 'inbox:%'",
            (material_id,),
        )
        db.execute(
            "DELETE FROM evidence_links WHERE material_id = ? AND owner_type != 'atomic_unit'",
            (material_id,),
        )

        def record_sources(
            owner_type: str, owner_id: str, field_key: str, sources: list[dict]
        ) -> None:
            for idx, src in enumerate(sources):
                ann_id = (
                    src.get("annotationId") if isinstance(src.get("annotationId"), str) else None
                )
                is_confirmed = src.get("evidenceState") == "confirmed" and isinstance(
                    src.get("anchorId"), str
                )
                link_state = "confirmed" if is_confirmed else "draft"
                anchor_id: str | None = None
                if is_confirmed:
                    anchor_id = src["anchorId"]
                    _, anchor_kind = compute_confirmed_anchor_id(source_sha256, src)
                    anchor_locator = {
                        "page": src["page"],
                        **(
                            {"position": src["position"]} if src.get("position") is not None else {}
                        ),
                        **(
                            {"webAnchor": src["webAnchor"]}
                            if src.get("webAnchor") is not None
                            else {}
                        ),
                        "kind": src.get("kind") or "text",
                        **({"native_annotation_id": ann_id} if ann_id else {}),
                        **(
                            {"xuntu_text_source": src["machineText"]}
                            if src.get("machineText")
                            else {}
                        ),
                    }
                    db.execute(
                        """
                        INSERT OR IGNORE INTO anchors (
                            id, snapshot_id, source_sha256, anchor_kind, quote, locator_json, pinned_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            anchor_id,
                            snapshot_id,
                            source_sha256,
                            anchor_kind,
                            str(src.get("quote") or ""),
                            _json_text(anchor_locator),
                            float(src.get("pinnedAt") or updated_at),
                        ),
                    )
                link_id = hashlib.sha256(
                    f"{material_id}:{owner_type}:{owner_id}:{field_key}:{idx}".encode()
                ).hexdigest()[:24]
                db.execute(
                    """
                    INSERT OR REPLACE INTO evidence_links (
                        id, material_id, owner_type, owner_id, field_key,
                        state, highlight_id, anchor_id, locator_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        link_id,
                        material_id,
                        owner_type,
                        owner_id,
                        field_key,
                        link_state,
                        ann_id,
                        anchor_id,
                        _json_text(src),
                    ),
                )

        framework_payload = {
            "framework": guide["framework"],
            **({"frameworkChecks": guide["frameworkChecks"]} if "frameworkChecks" in guide else {}),
        }
        db.execute(
            """
            INSERT INTO material_overviews (
                material_id, snapshot_id, source_sha256, version, example,
                framework_json, recall, guide_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(material_id) DO UPDATE SET
                snapshot_id = excluded.snapshot_id,
                source_sha256 = excluded.source_sha256,
                version = excluded.version,
                example = excluded.example,
                framework_json = excluded.framework_json,
                recall = excluded.recall,
                guide_json = excluded.guide_json,
                updated_at = excluded.updated_at
            """,
            (
                material_id,
                snapshot_id,
                source_sha256,
                version,
                1 if guide.get("example") else 0,
                _json_text(framework_payload),
                guide.get("recall", ""),
                _json_text(guide),
                updated_at,
            ),
        )

        sources_map: dict[str, list[dict]] = guide.get("sources") or {}
        for key, src_list in sources_map.items():
            if (
                key == "recall"
                or key.startswith("framework:")
                or key.startswith("framework-check:")
            ):
                record_sources("framework", material_id, key, src_list)

        for order, claim in enumerate(guide.get("claims", [])):
            cid = claim["id"]
            detail_bundle = {
                "detail": claim["detail"],
                "formula": claim["formula"],
                "question": claim["question"],
                "reflection": claim["reflection"],
                "source": claim["source"],
            }
            db.execute(
                """
                INSERT INTO claims (
                    id, material_id, sort_order, title, summary, detail_markdown, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    material_id,
                    order,
                    claim["title"],
                    claim["statement"],
                    _json_text(detail_bundle),
                    f"{rev_prefix}:claim:{cid}",
                ),
            )
            stmt_sources = sources_map.get(f"claim:{cid}:statement") or [claim["source"]]
            record_sources("claim", cid, "statement", stmt_sources)
            for field_name in ("detail", "formula", "question", "reflection"):
                if sources_map.get(f"claim:{cid}:{field_name}"):
                    record_sources(
                        "claim", cid, field_name, sources_map[f"claim:{cid}:{field_name}"]
                    )

            for rel in claim.get("relations", []):
                rid = rel["id"]
                item_id = f"rel:{cid}:{rid}"
                db.execute(
                    """
                    INSERT INTO argument_items (
                        id, material_id, claim_id, parent_item_id, role,
                        epistemic_status, review_state, summary, detail_body, revision_id
                    ) VALUES (?, ?, ?, NULL, 'evidence', 'reported', 'draft', ?, ?, ?)
                    """,
                    (
                        item_id,
                        material_id,
                        cid,
                        rel["title"],
                        _json_text(
                            {
                                "kind": rel["kind"],
                                "explanation": rel["explanation"],
                                "origin": rel["origin"],
                                "detached": bool(rel.get("detached")),
                            }
                        ),
                        f"{rev_prefix}:rel:{rid}",
                    ),
                )
                rel_sources = sources_map.get(f"relation:{cid}:{rid}") or [rel["source"]]
                record_sources("argument_item", item_id, "source", rel_sources)

            if claim.get("graphPositions") or claim.get("collapsedNodes"):
                scope_key = f"material:{material_id}:claim:{cid}"
                db.execute(
                    """
                    INSERT INTO canvas_layouts (
                        scope_key, material_id, version, viewport_json,
                        collapsed_ids_json, node_positions_json, updated_at
                    ) VALUES (?, ?, ?, '{}', ?, ?, ?)
                    """,
                    (
                        scope_key,
                        material_id,
                        version,
                        _json_text(claim.get("collapsedNodes") or []),
                        _json_text(claim.get("graphPositions") or {}),
                        updated_at,
                    ),
                )

            for edge in claim.get("connections") or []:
                eid = edge["id"]
                db.execute(
                    """
                    INSERT INTO relations (
                        id, material_id, scope_kind, scope_id, source_ref_json,
                        target_ref_json, relation_type, review_state, explanation, revision_id
                    ) VALUES (?, ?, 'claim', ?, ?, ?, ?, 'draft', ?, ?)
                    """,
                    (
                        eid,
                        material_id,
                        cid,
                        _json_text({"node": edge["from"]}),
                        _json_text({"node": edge["to"]}),
                        edge["kind"],
                        edge["explanation"],
                        f"{rev_prefix}:edge:{eid}",
                    ),
                )
                if edge.get("sources"):
                    record_sources("relation", f"{cid}:{eid}", "sources", edge["sources"])

        for item in guide.get("inbox") or []:
            iid = item["id"]
            src = item.get("source")
            is_confirmed = isinstance(src, dict) and src.get("evidenceState") == "confirmed"
            db.execute(
                """
                INSERT INTO atomic_units (
                    id, material_id, unit_kind, epistemic_status, review_state,
                    title, body_json, revision_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"inbox:{iid}",
                    material_id,
                    item["kind"],
                    ATTRIBUTIONS[item["attribution"]],
                    "confirmed" if is_confirmed else "draft",
                    item["title"] or item["body"][:80],
                    _json_text(item),
                    f"{rev_prefix}:inbox:{iid}",
                    updated_at,
                ),
            )
            if isinstance(src, dict):
                record_sources("inbox_item", iid, "source", [src])

        for note in guide.get("argumentNotes") or []:
            nid = note["id"]
            item_id = f"note:{nid}"
            db.execute(
                """
                INSERT INTO argument_items (
                    id, material_id, claim_id, parent_item_id, role,
                    epistemic_status, review_state, summary, detail_body, revision_id
                ) VALUES (?, ?, ?, NULL, ?, ?, 'draft', ?, ?, ?)
                """,
                (
                    item_id,
                    material_id,
                    note.get("claimId"),
                    NOTE_KINDS[note["kind"]],
                    ATTRIBUTIONS[note["attribution"]],
                    note["text"][:120],
                    note["text"],
                    f"{rev_prefix}:note:{nid}",
                ),
            )
            if sources_map.get(f"argument-note:{nid}"):
                record_sources(
                    "argument_item", item_id, "source", sources_map[f"argument-note:{nid}"]
                )

        for idx, comp in enumerate(guide.get("frameworkComparisons") or []):
            comp_id = comp["id"]
            db.execute(
                """
                INSERT INTO comparisons (
                    id, material_id, claim_id, sort_order, dimension,
                    baseline, proposal, conditions, judgement, epistemic_status, revision_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    comp_id,
                    material_id,
                    comp.get("claimId"),
                    idx,
                    comp["dimension"],
                    comp["baseline"],
                    comp["proposal"],
                    comp["conditions"],
                    comp["judgement"],
                    ATTRIBUTIONS[comp["attribution"]],
                    f"{rev_prefix}:comp:{comp_id}",
                ),
            )
            if sources_map.get(f"framework-compare:{comp_id}"):
                record_sources(
                    "comparison", comp_id, "dimension", sources_map[f"framework-compare:{comp_id}"]
                )
            for key in COMPARISON_KEYS:
                if sources_map.get(f"framework-compare:{comp_id}:{key}"):
                    record_sources(
                        "comparison",
                        comp_id,
                        key,
                        sources_map[f"framework-compare:{comp_id}:{key}"],
                    )

        object_canvas = guide.get("objectCanvas")
        if isinstance(object_canvas, dict):
            node_positions = {
                node["id"]: {"x": node["x"], "y": node["y"]}
                for node in object_canvas.get("nodes", [])
            }
            db.execute(
                """
                INSERT INTO canvas_layouts (
                    scope_key, material_id, version, viewport_json,
                    collapsed_ids_json, node_positions_json, updated_at
                ) VALUES (?, ?, ?, ?, '[]', ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    material_id = excluded.material_id,
                    version = excluded.version,
                    viewport_json = excluded.viewport_json,
                    collapsed_ids_json = excluded.collapsed_ids_json,
                    node_positions_json = excluded.node_positions_json,
                    updated_at = excluded.updated_at
                """,
                (
                    f"object-canvas:{material_id}",
                    material_id,
                    version,
                    _json_text(object_canvas.get("viewport") or {}),
                    _json_text(node_positions),
                    updated_at,
                ),
            )
            for node in object_canvas.get("nodes", []):
                node_src = node.get("source")
                if isinstance(node_src, dict):
                    record_sources("canvas_node", node["id"], "source", [node_src])
