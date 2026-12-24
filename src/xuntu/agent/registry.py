"""Modular skill-pack registry and shared turn state for Xuntu's built-in PI Agent."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from xuntu.agent.proposal_versions import version_of
from xuntu.core.errors import Conflict
from xuntu.core.paper_types import PaperRecord, PublicPaper

if TYPE_CHECKING:
    from pydantic_ai import Agent


class ToolTraceItem(BaseModel):
    """Glass-box trace record emitted whenever a PI Agent tool runs."""

    tool_name: str
    label: str
    status: Literal["ok", "error"] = "ok"
    summary: str
    detail: dict[str, Any] = Field(default_factory=dict)


class CitedPaperCard(BaseModel):
    """Local library item referenced or surfaced during retrieval/inspection."""

    id: str
    title: str
    source_kind: str = "pdf"
    state: str = "ready"
    filename: str | None = None
    source_url: str | None = None
    parent_paper_id: str | None = None
    collection_names: list[str] = Field(default_factory=list)
    snippet: str | None = None
    page: int | None = None
    block_id: str | None = None


class ExternalPaperCard(BaseModel):
    """External scholarly discovery card returned from arXiv or OpenAlex."""

    source: Literal["arxiv", "openalex"]
    external_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    published: str | None = None
    venue: str | None = None
    abstract: str = ""
    landing_url: str | None = None
    html_url: str | None = None
    pdf_url: str | None = None
    doi: str | None = None
    cited_by_count: int | None = None
    already_in_library: bool = False
    library_paper_id: str | None = None


class ActionProposal(BaseModel):
    """Persisted single-use write/import proposal awaiting explicit user confirmation."""

    proposal_id: str
    session_id: str
    action_type: str
    title: str
    summary: str
    payload: dict[str, Any]
    status: Literal["pending", "executed", "dismissed", "failed"] = "pending"
    created_at: float
    resolved_at: float | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    # What confirming would write over, as it was when this was proposed (`proposal_versions`).
    base_version: str | None = None


class ProposalExecutionResult(BaseModel):
    """Result returned after confirming and executing an ActionProposal."""

    proposal: ActionProposal
    organization_changed: bool = False
    papers_changed: bool = False
    web_jobs: list[dict[str, Any]] = Field(default_factory=list)


@dataclass(frozen=True)
class AgentSkillPack:
    """Extensible unit of PI Agent tools and proposal executors (e.g. ISBE / ESSAIES packs)."""

    pack_id: str
    title: str
    description: str
    tool_names: tuple[str, ...]
    action_types: tuple[str, ...]
    register_tools: Callable[[Agent[AgentTurnDeps, str]], None]
    execute_proposal: Callable[[AgentTurnDeps, ActionProposal], ProposalExecutionResult]


@dataclass
class AgentTurnDeps:
    """Dependencies and turn-scoped outputs passed via pydantic-ai RunContext."""

    session_id: str
    connect: Callable[[], sqlite3.Connection]
    data_root: Callable[[], Path]
    get_paper: Callable[[str], PaperRecord]
    public: PublicPaper
    web_importer: Any | None = None
    # What the user typed this turn: tools may only act on addresses the user supplied.
    user_prompt: str = ""
    # The canvas frame this turn was asked from (#57): what 寻之 fills, never named by the model.
    topic_frame: dict[str, Any] | None = None
    persist_proposal: Callable[[ActionProposal], None] | None = None
    trace: list[ToolTraceItem] = field(default_factory=list)
    cited_papers: dict[str, CitedPaperCard] = field(default_factory=dict)
    external_papers: list[ExternalPaperCard] = field(default_factory=list)
    proposals: list[ActionProposal] = field(default_factory=list)
    _external_keys: set[tuple[str, str]] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def record_trace(
        self,
        *,
        tool_name: str,
        label: str,
        summary: str,
        status: Literal["ok", "error"] = "ok",
        detail: dict[str, Any] | None = None,
    ) -> None:
        item = ToolTraceItem(
            tool_name=tool_name,
            label=label,
            status=status,
            summary=summary,
            detail=detail or {},
        )
        with self._lock:
            self.trace.append(item)

    def cite_paper(self, card: CitedPaperCard) -> None:
        with self._lock:
            existing = self.cited_papers.get(card.id)
            if existing is None:
                self.cited_papers[card.id] = card
                return
            # Prefer cards with concrete snippets / page anchors while preserving richer collection lists.
            merged_collections = list(
                dict.fromkeys([*existing.collection_names, *card.collection_names])
            )
            snippet = card.snippet or existing.snippet
            page = card.page if card.page is not None else existing.page
            block_id = card.block_id or existing.block_id
            self.cited_papers[card.id] = existing.model_copy(
                update={
                    "title": card.title or existing.title,
                    "collection_names": merged_collections,
                    "snippet": snippet,
                    "page": page,
                    "block_id": block_id,
                }
            )

    def add_external(self, card: ExternalPaperCard) -> None:
        key = (card.source, card.external_id)
        with self._lock:
            if key in self._external_keys:
                return
            self._external_keys.add(key)
            self.external_papers.append(card)

    def create_proposal(
        self,
        *,
        action_type: str,
        title: str,
        summary: str,
        payload: dict[str, Any],
    ) -> ActionProposal:
        proposal = ActionProposal(
            proposal_id=f"prop_{uuid.uuid4().hex[:16]}",
            session_id=self.session_id,
            action_type=action_type,
            title=title,
            summary=summary,
            payload=payload,
            status="pending",
            created_at=time.time(),
            base_version=version_of(self.connect, action_type, payload),
        )
        if self.persist_proposal is not None:
            self.persist_proposal(proposal)
        with self._lock:
            self.proposals.append(proposal)
        return proposal


class PiAgentRegistry:
    """Registry collecting AgentSkillPack modules bound onto each PI Agent run."""

    def __init__(self, defaults: Callable[[], list[AgentSkillPack]] | None = None) -> None:
        # Default packs import pydantic-ai, so they load on first use rather than at startup.
        self._defaults = defaults
        self._lock = threading.RLock()
        self._packs: dict[str, AgentSkillPack] = {}
        self._action_handlers: dict[
            str, Callable[[AgentTurnDeps, ActionProposal], ProposalExecutionResult]
        ] = {}

    def register(self, pack: AgentSkillPack) -> None:
        with self._lock:
            self._packs[pack.pack_id] = pack
            for action_type in pack.action_types:
                self._action_handlers[action_type] = pack.execute_proposal

    def _load_defaults(self) -> None:
        with self._lock:
            if self._defaults is None:
                return
            # Defaults first, then whatever was registered before they loaded (e.g. the Pro pack).
            ordered = [*self._defaults(), *self._packs.values()]
            self._packs.clear()
            self._action_handlers.clear()
            for pack in ordered:
                self.register(pack)
            self._defaults = None

    def packs(self) -> list[AgentSkillPack]:
        self._load_defaults()
        with self._lock:
            return list(self._packs.values())

    def bind_tools(
        self, agent: Agent[AgentTurnDeps, str], pack_ids: Collection[str] | None = None
    ) -> None:
        """Every pack's tools, or only those of `pack_ids` (a turn with one job, #57)."""
        for pack in self.packs():
            if pack_ids is None or pack.pack_id in pack_ids:
                pack.register_tools(agent)

    def execute_proposal(
        self, deps: AgentTurnDeps, proposal: ActionProposal
    ) -> ProposalExecutionResult:
        self._load_defaults()
        handler = self._action_handlers.get(proposal.action_type)
        if handler is None:
            raise ValueError(f"未注册的操作建议类型: {proposal.action_type}")
        # ponytail: compared right before the write, not in its transaction, so what the reader
        # changes in that instant is still written over. If it ever matters, compare in there too.
        version = version_of(deps.connect, proposal.action_type, proposal.payload)
        if version is not None and version != proposal.base_version:
            raise Conflict("要改的内容和提出这条建议时对不上了，没有执行；请让寻之重新提一次")
        return handler(deps, proposal)

    def capabilities_payload(self) -> list[dict[str, Any]]:
        return [
            {
                "pack_id": pack.pack_id,
                "title": pack.title,
                "description": pack.description,
                "tool_names": list(pack.tool_names),
                "action_types": list(pack.action_types),
            }
            for pack in self.packs()
        ]
