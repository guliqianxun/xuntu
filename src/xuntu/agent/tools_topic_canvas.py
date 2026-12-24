"""寻之填框 (#57): fill a canvas frame with excerpts 寻之 found in the reader's own papers.

寻之 only points: which paper, which block or page, which words, which year. The words kept are the
source's own (`excerpt_match`), the place is the parse's, and a year has to be a number in those
words. Nothing is written until the reader confirms; then each excerpt becomes a highlight on the
source first (the reader's own save paths: `pdf_annotations.save_workspace`, the web highlights'
`write_web_highlights`), and a card in the frame pointing at it after (`topic_spaces.send_items`).

The PDF annotations are a file, so they are written before the one SQLite transaction that syncs
them into `highlights`, writes the web highlights and the cards. A highlight already at the same
place is used again, so trying again after a failure never makes a second one.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    ProposalExecutionResult,
)
from xuntu.core.errors import Conflict, DomainError, Invalid
from xuntu.core.paper_types import PaperRecord, is_web_paper
from xuntu.knowledge import excerpt_match, topic_spaces
from xuntu.knowledge.graph_synthesis import _norm_bbox_to_pdf_position
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    block_searchable_text,
    load_verified_web_snapshot,
)
from xuntu.reader import pdf_annotations
from xuntu.reader.reader_workspace import paper_workspace
from xuntu.reader.web_highlights import (
    WebHighlightItem,
    stored_web_highlights,
    write_web_highlights,
)

ACTION = "fill_topic_frame"
#: The packs a fill turn has: the library to read from, and this one (the issue's §2 table).
FILL_PACKS = ("library_core", "topic_canvas")
#: Candidates in one proposal (coordinator's call, the owner to confirm).
MAX_CANDIDATES = 40
MIN_CHARS = 10
MAX_CHARS = 600
#: The longest source span kept, whitespace and all: what `FrameCandidate.quote` takes back.
QUOTE_LIMIT = 2000
YEAR_LIMIT = 100_000
HIGHLIGHT_COLOR = "#ffd400"

# Why a candidate was dropped: what the trace says, and its clause in the trace's one line.
NOT_FOUND = "原文里找不到这段话"
WRONG_WEB_BLOCK = "段落不对：这段话在另一段"
ELIDED = "摘录中间省略了原文"
SPANS = "摘录跨了两段，请拆成两条"
UNPARSED = "这篇还没解析，摘录在原文上落不了位置"
NO_POSITION = "这一段在原文上没有位置"
NO_PAPER = "本机没有这篇文献"
UNREADABLE = "这篇的原文读不出来"
LENGTH = "摘录太短或太长（要 10 到 600 字）"
NO_PLACE = "没说在哪一段：网页要给段落，PDF 要给段落或页码"
TWICE = "同一处给了两次，只留一条"
CLAUSES = {
    NOT_FOUND: "原文里找不到 {0} 条",
    "wrong_page": "页码不对 {0} 条",
    WRONG_WEB_BLOCK: "段落不对 {0} 条",
    ELIDED: "中间省略了原文 {0} 条",
    SPANS: "跨段 {0} 条",
    UNPARSED: "文献没解析 {0} 条",
    NO_POSITION: "没有位置 {0} 条",
    NO_PAPER: "文献不在 {0} 条",
    UNREADABLE: "原文读不出来 {0} 条",
    LENGTH: "太短或太长 {0} 条",
    NO_PLACE: "没给位置 {0} 条",
    TWICE: "重复 {0} 条",
}
GONE_FRAME = "这个框不在了：可能还没存下，或者已经删掉了"


class _Told(Conflict):
    """A refusal that already says how many highlights were kept."""


class FrameCandidate(BaseModel):
    """One excerpt 寻之 proposes for the frame."""

    paper_id: str = Field(max_length=128, description="The paper's id in the local library.")
    block_id: str | None = Field(
        default=None,
        max_length=128,
        description="The section id read_paper_sections returned for the passage.",
    )
    page: int | None = Field(default=None, ge=1, le=100_000, description="PDF page, from 1.")
    quote: str = Field(
        max_length=QUOTE_LIMIT,
        description="Copied character for character from that one section: one unbroken stretch.",
    )
    note: str = Field(default="", max_length=200, description="One short line: why it fits.")
    year_from: int | None = Field(default=None, description="Only a year the quote itself states.")
    year_to: int | None = Field(default=None, description="Same as year_from for a single year.")


# --- The frame a turn was asked from ------------------------------------------------------------


def frame_context(db: sqlite3.Connection, space_id: str, frame_id: str) -> dict[str, Any] | None:
    """The canvas and frame a fill turn is for, or None when the frame is not there."""
    try:
        # A category deleted since leaves its id on the canvas; read as none, as read_space does.
        space = db.execute(
            "SELECT s.id, s.title, c.id AS collection_id FROM topic_spaces s"
            " LEFT JOIN collections c ON c.id = s.collection_id WHERE s.id = ?",
            (space_id,),
        ).fetchone()
        frame = db.execute(
            "SELECT id, title, binding_json FROM topic_space_frames WHERE space_id = ? AND id = ?",
            (space_id, frame_id),
        ).fetchone()
    except sqlite3.Error:
        return None
    if space is None or frame is None:
        return None
    try:
        binding = json.loads(frame["binding_json"])
    except (TypeError, ValueError):
        binding = {}
    return {
        "space_id": space["id"],
        "space_title": space["title"],
        "collection_id": space["collection_id"],
        "frame_id": frame["id"],
        "frame_title": frame["title"] or "未命名的框",
        "binding": binding if isinstance(binding, dict) else {},
    }


def _axis_words(binding: dict[str, Any]) -> str:
    lanes = [
        str(lane.get("label"))
        for lane in binding.get("lanes") or []
        if isinstance(lane, dict) and lane.get("label")
    ]
    said = []
    for name, side in (("x", "横轴"), ("y", "纵轴")):
        raw = binding.get(name)
        axis: dict[str, Any] = raw if isinstance(raw, dict) else {}
        kind = axis.get("kind")
        if kind == "time":
            said.append(f"{side}按年份")
        elif kind == "number":
            said.append(f"{side}按数字字段 {axis.get('field')}")
        elif kind == "lanes":
            field = axis.get("field")
            said.append(
                f"{side}按单选字段 {field} 分栏"
                if field
                else f"{side}按这个框自己的栏（{'、'.join(lanes) or '还没有栏'}）"
            )
    return "；".join(said) or "自由摆放，没有绑轴"


def fill_instructions(context: dict[str, Any]) -> str:
    """What the model is told in a fill turn, after the usual instructions."""
    scope = (
        f'用 search_local_library 时把 collection_id 填成 "{context["collection_id"]}"'
        "（画布所属的分类，含子分类）"
        if context["collection_id"]
        else "画布不属于任何分类：在全库里找"
    )
    return (
        f"读者从专题画布「{context['space_title']}」的框「{context['frame_title']}」发起了这一轮，"
        f"要你从本地文献里找能放进这个框的原文摘录。这个框：{_axis_words(context['binding'])}。\n"
        f"- {scope}；读者在问题里点名的文献也可以读。再用 read_paper_sections 读原文。\n"
        f"- 最后调用一次 propose_topic_frame_items，交上 1 到 {MAX_CANDIDATES} 条候选。\n"
        "- quote 必须逐字抄自 read_paper_sections 返回的某一段：连续的一段，不改字、不改标点、"
        "不省略、不跨段，10 到 600 字；block_id 给那一段的 id，PDF 再给页码。\n"
        "- 摘录里写明了年份才给 year_from / year_to（单个年份两者相同）；没写就不给，"
        "不要从别处推。\n"
        "- 工具会逐条核验原文，对不上的会丢掉并说明原因。照工具返回的结果，如实告诉读者留下了几条、"
        "丢了哪些、为什么。不要编造摘录、页码或年份。"
    )


# --- Checking a candidate against the source --------------------------------------------------


@dataclass(frozen=True)
class Unit:
    """One block of a paper's verified source, with its place on the page for a PDF."""

    block_id: str
    page: int | None
    text: str
    position: dict[str, Any] | None


@dataclass(frozen=True)
class Found:
    unit: Unit
    start: int
    end: int

    @property
    def quote(self) -> str:
        return self.unit.text[self.start : self.end]


def source_units(data_root: Path, paper: PaperRecord) -> list[Unit] | str:
    """A paper's blocks, the same ones read_paper_sections reads, or why there are none."""
    if is_web_paper(paper):
        try:
            snapshot = load_verified_web_snapshot(data_root, paper)
        except (WebSnapshotError, OSError, ValueError):
            return UNREADABLE
        return [
            Unit(str(block["block_id"]), None, text, None)
            for block in snapshot.get("blocks") or []
            if isinstance(block.get("block_id"), str) and (text := block_searchable_text(block))
        ]
    if paper.get("parser_provider") not in CANONICAL_PROVIDERS or paper.get("state") != "ready":
        return UNPARSED
    try:
        parsed = load_verified_parse(data_root, paper)
    except (ValueError, OSError):
        return UNPARSED
    pages = (paper.get("pdf_info") or {}).get("pages") or []
    units = []
    for block in parsed.blocks:
        text = str(block.get("text") or "")
        if not text.strip():
            continue
        page = int(block["page"])
        meta = pages[page - 1] if 0 < page <= len(pages) else None
        position = (
            _norm_bbox_to_pdf_position(
                block.get("bbox"), page - 1, float(meta["width"]), float(meta["height"])
            )
            if isinstance(meta, dict)
            else None
        )
        units.append(Unit(str(block["id"]), page, text, position))
    return units


def check(candidate: FrameCandidate, units: list[Unit], web: bool) -> Found | str:
    """Where the candidate's words are, in the place it gave, or why they are not taken."""
    quote = excerpt_match.trim(candidate.quote)
    if excerpt_match.elided(quote):
        return ELIDED
    if not MIN_CHARS <= excerpt_match.folded_length(quote) <= MAX_CHARS:
        return LENGTH
    if candidate.block_id is None and (web or candidate.page is None):
        return NO_PLACE
    if candidate.block_id is not None:
        given = [
            u
            for u in units
            if u.block_id == candidate.block_id
            and (web or candidate.page is None or u.page == candidate.page)
        ]
    else:
        given = [u for u in units if u.page == candidate.page]
    for unit in given:
        span = excerpt_match.locate(unit.text, quote)
        if span:
            # What is kept is checked as the confirmation will check it again.
            kept = unit.text[span[0] : span[1]]
            if excerpt_match.elided(kept):
                return ELIDED
            if len(kept) > QUOTE_LIMIT or excerpt_match.folded_length(kept) > MAX_CHARS:
                return LENGTH
            return Found(unit, *span) if web or unit.position else NO_POSITION
    for unit in units:
        if unit not in given and excerpt_match.locate(unit.text, quote):
            page = (
                candidate.page
                if candidate.page is not None
                else next((u.page for u in given), None)
            )
            same_page = page is not None and unit.page == page
            return WRONG_WEB_BLOCK if web or same_page else f"页码不对：这段话在 p.{unit.page}"
    for first, second in zip(units, units[1:], strict=False):
        if excerpt_match.locate(f"{first.text}\n{second.text}", quote):
            return SPANS
    return NOT_FOUND


def checked_years(candidate: FrameCandidate, quote: str) -> tuple[int, int] | None:
    """The candidate's years, if each is a number its words show; else none."""
    low = candidate.year_from if candidate.year_from is not None else candidate.year_to
    high = candidate.year_to if candidate.year_to is not None else low
    if low is None or high is None:
        return None
    if not (-YEAR_LIMIT <= low <= high <= YEAR_LIMIT):
        return None
    if not (excerpt_match.number_in(quote, low) and excerpt_match.number_in(quote, high)):
        return None
    return low, high


def _clause(reason: str) -> str:
    return CLAUSES["wrong_page"] if reason.startswith("页码不对") else CLAUSES[reason]


def _summary(asked: int, kept: int, reasons: list[str], years_off: int) -> str:
    counts: dict[str, int] = {}
    for reason in reasons:
        counts[_clause(reason)] = counts.get(_clause(reason), 0) + 1
    parts = [
        "核验 {0} 条：留下 {1} 条".format(asked, kept),
        *(["丢掉 {0} 条".format(len(reasons))] if reasons else []),
    ]
    said = "，".join(parts)
    clauses = [clause.format(count) for clause, count in counts.items()]
    if years_off:
        clauses.append("去掉年份 {0} 条".format(years_off))
    return "；".join([said, *clauses])


# --- The tool ------------------------------------------------------------------------------------


def _register_topic_canvas_tools(agent: Agent[AgentTurnDeps, str]) -> None:
    @agent.tool
    def propose_topic_frame_items(
        ctx: RunContext[AgentTurnDeps],
        proposal_title: str,
        candidates: Annotated[list[FrameCandidate], Field(min_length=1, max_length=MAX_CANDIDATES)],
    ) -> dict[str, Any]:
        """Propose excerpts from local papers to fill the canvas frame this turn was asked from. Each is checked against the source; what does not match is dropped. The reader confirms before anything is written."""
        frame = ctx.deps.topic_frame
        label = "核验摘录"
        if not frame:
            ctx.deps.record_trace(
                tool_name="propose_topic_frame_items",
                label=label,
                status="error",
                summary="这一轮不是从画布的框里发起的，填不了框",
            )
            return {"error": "这一轮不是从画布的框里发起的，填不了框"}
        data_root = ctx.deps.data_root()
        units_of: dict[str, list[Unit] | str] = {}
        papers: dict[str, PaperRecord] = {}
        kept: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        places: set[tuple[str, str, int, int]] = set()
        years_off = 0
        for index, candidate in enumerate(candidates[:MAX_CANDIDATES]):
            where = {"paper_id": candidate.paper_id, "page": candidate.page}
            if candidate.paper_id not in units_of:
                try:
                    papers[candidate.paper_id] = ctx.deps.get_paper(candidate.paper_id)
                    units_of[candidate.paper_id] = source_units(
                        data_root, papers[candidate.paper_id]
                    )
                except (HTTPException, KeyError):
                    units_of[candidate.paper_id] = NO_PAPER
            units = units_of[candidate.paper_id]
            web = candidate.paper_id in papers and is_web_paper(papers[candidate.paper_id])
            found = units if isinstance(units, str) else check(candidate, units, web)
            if isinstance(found, str):
                dropped.append({**where, "block_id": candidate.block_id, "reason": found})
                continue
            place = (candidate.paper_id, found.unit.block_id, found.start, found.end)
            if place in places:
                dropped.append({**where, "block_id": found.unit.block_id, "reason": TWICE})
                continue
            places.add(place)
            years = checked_years(candidate, found.quote)
            if years is None and (candidate.year_from, candidate.year_to) != (None, None):
                years_off += 1
            paper = papers[candidate.paper_id]
            kept.append(
                {
                    "id": f"c{index + 1}",
                    "paper_id": candidate.paper_id,
                    "paper_title": str(paper.get("title") or paper.get("filename") or ""),
                    "block_id": found.unit.block_id,
                    "page": found.unit.page,
                    "quote": found.quote,
                    "note": " ".join(candidate.note.split())[:200],
                    "year_from": years[0] if years else None,
                    "year_to": years[1] if years else None,
                }
            )
        summary = _summary(len(candidates), len(kept), [d["reason"] for d in dropped], years_off)
        detail: dict[str, Any] = {"dropped": dropped, "years_removed": years_off}
        if not kept:
            ctx.deps.record_trace(
                tool_name="propose_topic_frame_items",
                label=label,
                status="error",
                summary=summary,
                detail=detail,
            )
            return {"error": "一条都没对上原文，没有生成提案", **detail}
        title = " ".join(proposal_title.split())[:160] or f"填框「{frame['frame_title']}」"
        proposal = ctx.deps.create_proposal(
            action_type=ACTION,
            title=title,
            summary=f"{len(kept)} 条摘录放进框「{frame['frame_title']}」",
            payload={
                "space_id": frame["space_id"],
                "space_title": frame["space_title"],
                "frame_id": frame["frame_id"],
                "frame_title": frame["frame_title"],
                "dropped": len(dropped),
                "candidates": kept,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_topic_frame_items",
            label=label,
            summary=summary,
            detail={**detail, "proposal_id": proposal.proposal_id},
        )
        return {
            "proposal_id": proposal.proposal_id,
            "kept": len(kept),
            "kept_candidates": [
                {key: c[key] for key in ("id", "paper_id", "page", "year_from", "year_to")}
                for c in kept
            ],
            **detail,
        }


# --- Confirming ---------------------------------------------------------------------------------


def _iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _same_pdf_place(annotation: dict[str, Any], found: Found) -> bool:
    position = annotation.get("position")
    return (
        annotation.get("type") == "highlight"
        and annotation.get("text") == found.quote
        and isinstance(position, dict)
        and position.get("pageIndex") == (found.unit.page or 1) - 1
    )


def _pdf_highlights(
    ws: Any, items: list[tuple[dict[str, Any], Found]], written: list[int]
) -> tuple[list[str], dict[str, Any]]:
    """Highlight ids for these places on one PDF, saving those not there yet: the reader's own
    save, so the same checks and backups. Tries once more when the reader saved in between."""
    for attempt in (1, 2):
        loaded = pdf_annotations.load_workspace(ws)
        document = loaded["document"]
        annotator = document["configuration"]["current_annotator"]
        ids: list[str] = []
        added: list[dict[str, Any]] = []
        entities: list[dict[str, Any]] = []
        stamp = _iso_now()
        for _candidate, found in items:
            same = next((a for a in document["annotations"] if _same_pdf_place(a, found)), None)
            same = same or next((a for a in added if _same_pdf_place(a, found)), None)
            if same is not None:
                ids.append(str(same["id"]))
                continue
            ident = uuid.uuid4().hex
            page_index = (found.unit.page or 1) - 1
            added.append(
                {
                    "id": ident,
                    "type": "highlight",
                    "text": found.quote,
                    "comment": "",
                    "color": HIGHLIGHT_COLOR,
                    "position": json.loads(json.dumps(found.unit.position)),
                    "pageLabel": str(page_index + 1),
                    "sortIndex": f"{page_index:05d}|{stamp}|{ident}",
                    "dateCreated": stamp,
                    "dateModified": stamp,
                    "tags": [],
                }
            )
            entities.append({"annotation_id": ident, "annotator_id": annotator})
            ids.append(ident)
        if not added:
            return ids, document
        document = {
            **document,
            "annotations": [*document["annotations"], *added],
            "entities": [*document["entities"], *entities],
        }
        try:
            saved = pdf_annotations.save_workspace(
                ws,
                pdf_annotations.Save(
                    revision=loaded["revision"],
                    document=pdf_annotations.Document.model_validate(document),
                ),
            )
        except HTTPException as error:
            if error.status_code == 409 and attempt == 1:
                continue
            if error.status_code == 409:
                raise _Told(
                    f"阅读器刚存过这篇，没有放完：原文上已存下 {written[0]} 条高亮，卡没有放上画布。"
                    "稍后再让寻之找一次"
                ) from error
            raise
        written[0] += len(added)
        return ids, saved["document"]
    raise AssertionError("unreachable")


def _web_highlights(
    db: sqlite3.Connection,
    paper: PaperRecord,
    snapshot: dict[str, Any],
    items: list[tuple[dict[str, Any], Found]],
    now: float,
) -> tuple[list[str], int]:
    snap_id = WorkbenchStore.ensure_material_from_paper(db, paper)
    version, current = stored_web_highlights(db, snap_id)
    by_place = {(h["blockId"], h["start"], h["end"]): str(h["id"]) for h in current}
    ids: list[str] = []
    added: list[dict[str, Any]] = []
    for _candidate, found in items:
        place = (found.unit.block_id, found.start, found.end)
        if place not in by_place:
            by_place[place] = uuid.uuid4().hex
            added.append(
                {
                    "id": by_place[place],
                    "blockId": found.unit.block_id,
                    "start": found.start,
                    "end": found.end,
                    "quote": found.quote,
                    "color": HIGHLIGHT_COLOR,
                    "comment": "",
                }
            )
        ids.append(by_place[place])
    if added:
        write_web_highlights(
            db,
            paper,
            snapshot,
            [WebHighlightItem.model_validate(h) for h in [*current, *added]],
            version,
            now,
        )
    return ids, len(added)


def _fill(
    deps: AgentTurnDeps, payload: dict[str, Any], chosen: list[dict[str, Any]], written: list[int]
) -> dict[str, Any]:
    space_id = str(payload.get("space_id") or "")
    frame_id = str(payload.get("frame_id") or "")
    data_root = deps.data_root()
    with closing(deps.connect()) as db:
        topic_spaces.check_send(db, space_id, frame_id, len(chosen))

    # Each one again against the source as it is now: a re-parse or a new version may have moved it.
    papers: dict[str, PaperRecord] = {}
    units_of: dict[str, list[Unit] | str] = {}
    located: list[tuple[dict[str, Any], Found]] = []
    changed = 0
    for item in chosen:
        paper_id = str(item.get("paper_id") or "")
        if paper_id not in units_of:
            try:
                papers[paper_id] = deps.get_paper(paper_id)
                units_of[paper_id] = source_units(data_root, papers[paper_id])
            except (HTTPException, KeyError):
                units_of[paper_id] = NO_PAPER
        units = units_of[paper_id]
        found: Found | str = NOT_FOUND
        if not isinstance(units, str):
            try:
                candidate = FrameCandidate.model_validate(
                    {k: item.get(k) for k in ("paper_id", "block_id", "page", "quote")}
                )
                found = check(candidate, units, is_web_paper(papers[paper_id]))
            except ValueError:
                found = NOT_FOUND
        if isinstance(found, str) or found.quote != item.get("quote"):
            changed += 1
            continue
        located.append((item, found))
    if changed:
        raise Invalid(f"有 {changed} 条的原文已经变了，请再找一次")

    by_paper: dict[str, list[tuple[dict[str, Any], Found]]] = {}
    for item, found in located:
        by_paper.setdefault(str(item["paper_id"]), []).append((item, found))
    highlight_of: dict[int, str] = {}
    pdf_documents: dict[str, dict[str, Any]] = {}
    for paper_id, items in by_paper.items():
        if is_web_paper(papers[paper_id]):
            continue
        ws = paper_workspace(
            paper_id, data_root=data_root, get_paper=deps.get_paper, evidence_sources=lambda _: []
        )
        ids, pdf_documents[paper_id] = _pdf_highlights(ws, items, written)
        for (item, _found), ident in zip(items, ids, strict=True):
            highlight_of[id(item)] = ident

    now = time.time()
    web_new = 0
    with closing(deps.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # Every time, also for highlights used again: the cards are read from this table.
        for paper_id, document in pdf_documents.items():
            WorkbenchStore.sync_highlights_from_document(db, papers[paper_id], document)
        for paper_id, items in by_paper.items():
            if not is_web_paper(papers[paper_id]):
                continue
            snapshot = load_verified_web_snapshot(data_root, papers[paper_id])
            ids, count = _web_highlights(db, papers[paper_id], snapshot, items, now)
            web_new += count
            for (item, _found), ident in zip(items, ids, strict=True):
                highlight_of[id(item)] = ident
        sent = []
        for item, _found in located:
            years = (item.get("year_from"), item.get("year_to"))
            attrs = (
                {"slices": {"time": {"from": years[0], "to": years[1]}}}
                if all(type(year) is int for year in years)
                else {}
            )
            sent.append(
                topic_spaces.SendItem(
                    kind="highlight",
                    ref_paper_id=str(item["paper_id"]),
                    ref_object_id=highlight_of[id(item)],
                    frame_id=frame_id,
                    attrs=attrs,
                )
            )
        added, _existing = topic_spaces.send_items(db, space_id, sent)
    new = written[0] + web_new
    return {
        "space_id": space_id,
        "frame_id": frame_id,
        "frame_title": payload.get("frame_title") or "",
        "cards": len(added),
        "new_highlights": new,
        "reused_highlights": len(located) - new,
    }


def execute_topic_canvas_proposal(
    deps: AgentTurnDeps, proposal: ActionProposal
) -> ProposalExecutionResult:
    """Writes what the reader kept: highlights on the source first, then cards in the frame."""
    if proposal.action_type != ACTION:
        raise ValueError(f"不支持的专题画布操作建议类型: {proposal.action_type}")
    payload = proposal.payload
    keep = payload.get("keep")
    chosen = [
        item
        for item in payload.get("candidates") or []
        if isinstance(item, dict) and (not isinstance(keep, list) or item.get("id") in keep)
    ]
    if not chosen:
        raise Invalid("一条都没勾，没有放")
    written = [0]

    def failed(reason: str) -> DomainError:
        if written[0]:
            return Conflict(f"原文上已存下 {written[0]} 条高亮，卡没有放上画布：{reason}")
        return Conflict(f"{reason}，没有放")

    try:
        result = _fill(deps, payload, chosen, written)
    except _Told:
        raise
    except DomainError as error:
        if written[0]:
            raise failed(str(error)) from error
        raise
    except HTTPException as error:
        if written[0]:
            raise failed(str(error.detail)) from error
        raise
    except WebSnapshotError as error:
        raise failed(str(error)) from error
    except sqlite3.Error as error:
        raise failed("数据库正忙或出了错") from error
    except OSError as error:
        raise failed("批注文件写不进去") from error
    updated = proposal.model_copy(update={"status": "executed", "result": result})
    return ProposalExecutionResult(proposal=updated)


TOPIC_CANVAS_PACK = AgentSkillPack(
    pack_id="topic_canvas",
    title="专题画布填框",
    description="从本地文献里找带出处的原文摘录，核验后填进专题画布的框，读者确认后才写入",
    tool_names=("propose_topic_frame_items",),
    action_types=(ACTION,),
    register_tools=_register_topic_canvas_tools,
    execute_proposal=execute_topic_canvas_proposal,
)
