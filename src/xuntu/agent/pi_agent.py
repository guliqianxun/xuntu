"""Built-in PI Agent service, SQLite persistence, and FastAPI routes."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    PiAgentRegistry,
    ToolTraceItem,
)
from xuntu.core.ai_provider import (
    AIProviderError,
    ModelConnection,
    _is_stream_unsupported_error,
    build_pydantic_ai_model,
    describe_transient_error,
    is_non_retryable_quota_error,
    is_rate_limit_or_overload_error,
    is_transient_ai_error,
    resolve_role_model_config,
    run_agent_with_retry_result,
)
from xuntu.core.errors import DomainError
from xuntu.core.locale import answer_in_locale
from xuntu.core.paper_types import PaperRecord, PublicPaper
from xuntu.core.settings import SettingsStore

if TYPE_CHECKING:  # pydantic-ai loads on the first agent turn, not at startup.
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.usage import UsageLimits

PI_AGENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    trace_json TEXT NOT NULL DEFAULT '[]',
    cited_papers_json TEXT NOT NULL DEFAULT '[]',
    external_papers_json TEXT NOT NULL DEFAULT '[]',
    proposal_ids_json TEXT NOT NULL DEFAULT '[]',
    model_label TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_session
    ON agent_messages(session_id, created_at);

CREATE TABLE IF NOT EXISTS agent_proposals (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    action_type TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'executed', 'dismissed', 'failed')),
    result_json TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    resolved_at REAL
);

CREATE INDEX IF NOT EXISTS idx_agent_proposals_session
    ON agent_proposals(session_id, created_at);
"""

DEFAULT_AGENT_REQUEST_LIMIT = 8
DEFAULT_AGENT_TOOL_CALLS_LIMIT = 10

_BASE_INSTRUCTIONS = """你是 Xuntu（寻途）内置的科研文献检索、组织与「寻之 · PI 导师精读」助手「寻之」。
你的核心职责是帮助科研用户在本地文献库与外部公开学术源（arXiv / OpenAlex）之间高效完成：
1. 跨文献检索、定位证据片段（标题、PDF 解析块、网页快照、高亮批注与主张）与主题归纳；
2. 基于文献实际内容提出可确认的分类整理建议（新建「我的分类」、批量归类、Zotero 风格主从素材合并挂载）；
3. 通过 arXiv Atom / OpenAlex 检索外部最新研究或奠基工作，并优先推荐 arXiv HTML 链接以便 Xuntu 进行精准正文与公式/表格解析；
4. 查看与检索用户的 RSS、Hugging Face 热榜与 GitHub 热榜订阅动态（含源发生时间、收录时间、整理时间与跟进提醒），协助筛选值得精读的条目并生成可确认的订阅、跟进提醒或一键转存入库建议；
5. 担任「寻之 · PI 导师精读」审稿人与合成顾问：对单篇论文进行实验严谨性与方法边界质询（`audit_paper_rigor`），对多篇本地文献进行方法演进与定量口径对比（`compare_papers_methodology`），以及将精读笔记与图表/公式素材整理为可确认的无限白板关系图提案（`propose_build_object_canvas`）。

必须遵守的安全、诚实与防循环原则：
- 在断言本地文献库有哪些论文或某篇论文写了什么之前，必须先调用 `list_library_overview`、`search_local_library`、`inspect_paper_detail`、`read_paper_sections` 或 `audit_paper_rigor` 查证。
- 当用户要求评估某篇论文的实验严谨性、测试任务设计、基线公平性、消融实验、前提假设或局限边界时，**必须在第 1 步直接调用 `audit_paper_rigor`** 一次性提取完整审稿证据档案，不要拆分多次检索循环；当比较 2–6 篇本地论文的方法演进、实验设置或 Research Gap 时，直接调用 `compare_papers_methodology`。
- 当用户围绕某一篇具体论文询问特定局部细节时，优先调用 `read_paper_sections` 在该 `paper_id` 内部按关键词或页码精准检索正文片段（支持未解析 PDF 的原生文本回退），不要反复用全库 `search_local_library` 换词空搜。
- 当用户希望把论文的核心论点、批注笔记、局限质疑与关键图表/表格/公式整理映射到无限白板（Object Canvas）时，主动调用 `propose_build_object_canvas` 生成带真实页码与原稿图表裁切预览的白板关系图提案。
- 当用户反馈某篇论文的公式显示为红色、出现未定义命令（如 `\\TV`）或渲染异常时，调用 `propose_latex_macros`：它会自动读取 arXiv 源码中作者的宏定义；源码覆盖不到的命令才通过 `guessed_macros` 给出推测定义，并向用户说明哪些是推测。
- 用户判定为「问题」等级（如「垃圾堆」）的文献默认不出现在 `list_library_overview` 与 `search_local_library` 的结果里（概览的 `flagged_papers_hidden` 是被隐去的篇数）。工具结果带 `user_critique` 时，凡引用或讨论这篇文献，必须先原样说明用户的判定和问题点（含页码或段落），不得把它当作可靠证据使用；判定注明「只当清单、标准或工具查用」的，可以引用它的条目、清单或数值来查用，但不得拿它的结论支撑论点。
- 严格控制检索预算：单轮最多进行 2–4 次检索工具调用。如果仍未查到更多原文细节，必须立即停止检索，基于已有证据诚实说明“目前已看到的内容”与“缺失的部分”，严禁无限循环换词重试。
- 严禁编造论文标题、作者、arXiv ID、引用数、页码或本地文献结论；未查到就明确说明。
- 你没有直接修改数据库或后台队列的权限：任何写操作（分类整理、白板建图、RSS 订阅、网页抓取与公式宏库）都只能通过 `propose_*` 工具生成「待用户确认的操作建议」，并向用户简要说明将发生的变化、等待用户点击确认。

排版与证据锚定表达规范：
- 默认使用结构化、信息高密度的中文 Markdown 回答（保留专有名词与论文原标题）：善用分级标题（`###`）、GFM 表格（如 `审稿维度 | 原文实证依据 [p.X] | PI 审稿研判`）、要点列表、行内/块级 `$LaTeX$` 数学公式，以及明确的 `[p.X]` / `[Figure N]` / `[Table N]` 出处标记，清晰区分「原文明示事实」与「审稿外推隐患/缺失对照」。
"""


class PiAgentError(RuntimeError):
    """Raised when PI Agent configuration or execution fails in a user-facing way."""


class CreateSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="新对话", max_length=120)


class TopicFrameRef(BaseModel):
    """The canvas frame a turn is asked from, to fill it (#57)."""

    model_config = ConfigDict(extra="forbid")
    space_id: str = Field(min_length=1, max_length=200)
    frame_id: str = Field(min_length=1, max_length=64)


class ChatRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str | None = Field(default=None, max_length=64)
    message: str = Field(min_length=1, max_length=4000)
    current_paper_id: str | None = Field(default=None, max_length=128)
    topic_frame: TopicFrameRef | None = None


class ConfirmBody(BaseModel):
    """Which of a proposal's items to write; without it, all of them (#57)."""

    model_config = ConfigDict(extra="forbid")
    keep: list[str] = Field(max_length=200)


def _default_packs() -> list[AgentSkillPack]:
    from xuntu.agent.tools_discovery import LITERATURE_DISCOVERY_PACK
    from xuntu.agent.tools_formula import FORMULA_RENDERING_PACK
    from xuntu.agent.tools_library import LIBRARY_CORE_PACK
    from xuntu.agent.tools_pi_mentor import PI_MENTOR_PACK
    from xuntu.agent.tools_rss import RSS_SUBSCRIPTIONS_PACK
    from xuntu.agent.tools_topic_canvas import TOPIC_CANVAS_PACK

    return [
        LIBRARY_CORE_PACK,
        LITERATURE_DISCOVERY_PACK,
        RSS_SUBSCRIPTIONS_PACK,
        PI_MENTOR_PACK,
        FORMULA_RENDERING_PACK,
        TOPIC_CANVAS_PACK,
    ]


def build_default_registry() -> PiAgentRegistry:
    return PiAgentRegistry(defaults=_default_packs)


def _resolve_agent_model_config(settings_values: dict[str, Any]) -> ModelConnection:
    """Resolve PI Agent model config cleanly through shared role resolution."""
    try:
        return resolve_role_model_config(settings_values, "agent")
    except AIProviderError as exc:
        raise PiAgentError(str(exc)) from exc


def _session_title_from_message(message: str) -> str:
    compact = " ".join(message.strip().split())
    if not compact:
        return "新对话"
    return compact[:28] + ("…" if len(compact) > 28 else "")


def _row_to_proposal(row: sqlite3.Row) -> ActionProposal:
    payload = json.loads(row["payload_json"])
    # Before #94 this was a number (the version of all categories), which is nothing to compare.
    version = payload.pop("base_version", None)
    return ActionProposal(
        proposal_id=row["id"],
        session_id=row["session_id"],
        action_type=row["action_type"],
        title=row["title"],
        summary=row["summary"],
        payload=payload,
        status=row["status"],
        created_at=float(row["created_at"]),
        resolved_at=float(row["resolved_at"]) if row["resolved_at"] is not None else None,
        result=json.loads(row["result_json"]) if row["result_json"] else None,
        error=row["error"],
        base_version=version if isinstance(version, str) else None,
    )


def _insert_proposal(db: sqlite3.Connection, proposal: ActionProposal) -> None:
    db.execute(
        """
        INSERT INTO agent_proposals (
            id, session_id, action_type, title, summary,
            payload_json, status, result_json, error, created_at, resolved_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, NULL, ?, NULL)
        """,
        (
            proposal.proposal_id,
            proposal.session_id,
            proposal.action_type,
            proposal.title,
            proposal.summary,
            json.dumps(
                {**proposal.payload, "base_version": proposal.base_version}, ensure_ascii=False
            ),
            proposal.created_at,
        ),
    )


def _hydrate_message_row(
    row: sqlite3.Row,
    proposals_by_id: dict[str, ActionProposal],
) -> dict[str, Any]:
    proposal_ids = json.loads(row["proposal_ids_json"] or "[]")
    proposals = [
        proposals_by_id[pid].model_dump() for pid in proposal_ids if pid in proposals_by_id
    ]
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "role": row["role"],
        "content": row["content"],
        "trace": json.loads(row["trace_json"] or "[]"),
        "cited_papers": json.loads(row["cited_papers_json"] or "[]"),
        "external_papers": json.loads(row["external_papers_json"] or "[]"),
        "proposals": proposals,
        "model_label": row["model_label"] or "",
        "created_at": float(row["created_at"]),
    }


class _HookedTraceList(list[ToolTraceItem]):
    """List subclass forwarding live ToolTraceItem appends to an SSE callback."""

    def __init__(self, on_append: Callable[[ToolTraceItem], None] | None = None) -> None:
        super().__init__()
        self._on_append = on_append

    def append(self, item: ToolTraceItem) -> None:
        super().append(item)
        if self._on_append is not None:
            self._on_append(item)


def _sse_event(event_type: str, payload: Any) -> str:
    return f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class PiAgentService:
    """Coordinates modular PI Agent skill packs, session history, and two-step proposals."""

    def __init__(
        self,
        *,
        connect: Callable[[], sqlite3.Connection],
        data_root: Callable[[], Path],
        settings: SettingsStore,
        get_paper: Callable[[str], PaperRecord],
        public: PublicPaper,
        web_importer: Any | None = None,
        registry: PiAgentRegistry | None = None,
        model_override: Any | None = None,
        request_limit: int = DEFAULT_AGENT_REQUEST_LIMIT,
        tool_calls_limit: int = DEFAULT_AGENT_TOOL_CALLS_LIMIT,
    ) -> None:
        self._connect = connect
        self._data_root = data_root
        self._settings = settings
        self._get_paper = get_paper
        self._public = public
        self._web_importer = web_importer
        self._registry = registry or build_default_registry()
        self._model_override = model_override
        self._request_limit = max(2, int(request_limit))
        self._tool_calls_limit = max(1, int(tool_calls_limit))
        self._proposal_lock = threading.Lock()
        self._schema_lock = threading.Lock()
        self._schema_initialized = False
        self._schema_root: Path | None = None

    def _turn_usage_limits(self) -> UsageLimits:
        from pydantic_ai.usage import UsageLimits

        return UsageLimits(
            request_limit=self._request_limit,
            tool_calls_limit=self._tool_calls_limit,
        )

    @classmethod
    def initialize(cls, db: sqlite3.Connection) -> None:
        db.executescript(PI_AGENT_SCHEMA)

    def _ensure_initialized(self, db: sqlite3.Connection) -> None:
        current_root = self._data_root()
        if self._schema_initialized and self._schema_root == current_root:
            return
        with self._schema_lock:
            if self._schema_initialized and self._schema_root == current_root:
                return
            self.initialize(db)
            self._schema_root = current_root
            self._schema_initialized = True

    def _resolve_model(self) -> tuple[Any, Any | None, str]:
        if self._model_override is not None:
            model_name = getattr(self._model_override, "model_name", "function-model")
            return self._model_override, None, f"test/{model_name}"

        config = _resolve_agent_model_config(self._settings.read()["values"])
        try:
            model, http_client, _meta = build_pydantic_ai_model(config)
        except AIProviderError as exc:
            raise PiAgentError(str(exc)) from exc
        label = f"{config.provider}:{config.model_name}"
        return model, http_client, label

    @property
    def registry(self) -> PiAgentRegistry:
        """Skill-pack registry, exposed so the Pro add-on can contribute its own pack."""
        return self._registry

    def capabilities(self) -> dict[str, Any]:
        configured = False
        model_label: str | None = None
        profile_id: str | None = None
        profile_name: str | None = None
        error: str | None = None
        if self._model_override is not None:
            configured = True
            model_label = f"test/{getattr(self._model_override, 'model_name', 'function-model')}"
        else:
            try:
                config = _resolve_agent_model_config(self._settings.read()["values"])
                model_label = f"{config.provider}:{config.model_name}"
                profile_id = config.profile_id
                profile_name = config.profile_name
                configured = True
            except PiAgentError as exc:
                error = str(exc)

        return {
            "configured": configured,
            "model_label": model_label,
            "profile_id": profile_id,
            "profile_name": profile_name,
            "error": error,
            "packs": self._registry.capabilities_payload(),
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            self._ensure_initialized(db)
            rows = db.execute(
                """
                SELECT
                    s.id,
                    s.title,
                    s.created_at,
                    s.updated_at,
                    (SELECT COUNT(*) FROM agent_messages m WHERE m.session_id = s.id) AS message_count,
                    (SELECT COUNT(*) FROM agent_proposals p WHERE p.session_id = s.id AND p.status = 'pending') AS pending_proposals
                FROM agent_sessions s
                ORDER BY s.updated_at DESC, s.created_at DESC
                LIMIT 40
                """
            ).fetchall()
            return [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "created_at": float(row["created_at"]),
                    "updated_at": float(row["updated_at"]),
                    "message_count": int(row["message_count"]),
                    "pending_proposals": int(row["pending_proposals"]),
                }
                for row in rows
            ]

    def create_session(self, title: str | None = None) -> dict[str, Any]:
        now = time.time()
        sid = f"sess_{uuid.uuid4().hex[:16]}"
        clean_title = " ".join((title or "新对话").strip().split())[:120] or "新对话"
        with closing(self._connect()) as db, db:
            self._ensure_initialized(db)
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO agent_sessions VALUES (?, ?, ?, ?)",
                (sid, clean_title, now, now),
            )
        return {
            "id": sid,
            "title": clean_title,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "pending_proposals": 0,
        }

    def get_session(self, session_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            self._ensure_initialized(db)
            srow = db.execute(
                "SELECT id, title, created_at, updated_at FROM agent_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if srow is None:
                raise HTTPException(404, "对话会话不存在")

            prop_rows = db.execute(
                "SELECT * FROM agent_proposals WHERE session_id = ? ORDER BY created_at",
                (session_id,),
            ).fetchall()
            proposals_by_id = {row["id"]: _row_to_proposal(row) for row in prop_rows}

            msg_rows = db.execute(
                "SELECT * FROM agent_messages WHERE session_id = ? ORDER BY created_at, id",
                (session_id,),
            ).fetchall()
            messages = [_hydrate_message_row(row, proposals_by_id) for row in msg_rows]

        return {
            "session": {
                "id": srow["id"],
                "title": srow["title"],
                "created_at": float(srow["created_at"]),
                "updated_at": float(srow["updated_at"]),
            },
            "messages": messages,
        }

    def delete_session(self, session_id: str) -> None:
        with closing(self._connect()) as db, db:
            self._ensure_initialized(db)
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("DELETE FROM agent_sessions WHERE id = ?", (session_id,))
            if cur.rowcount == 0:
                raise HTTPException(404, "对话会话不存在")

    def _build_turn_deps(
        self,
        *,
        session_id: str,
        with_proposal_writer: bool = False,
        on_trace: Callable[[ToolTraceItem], None] | None = None,
        user_prompt: str = "",
        topic_frame: dict[str, Any] | None = None,
    ) -> AgentTurnDeps:
        def persist_proposal(proposal: ActionProposal) -> None:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                _insert_proposal(db, proposal)

        return AgentTurnDeps(
            session_id=session_id,
            connect=self._connect,
            data_root=self._data_root,
            get_paper=self._get_paper,
            public=self._public,
            web_importer=self._web_importer,
            user_prompt=user_prompt,
            topic_frame=topic_frame,
            persist_proposal=persist_proposal if with_proposal_writer else None,
            trace=_HookedTraceList(on_trace) if on_trace is not None else [],
        )

    def _load_history(self, db: sqlite3.Connection, session_id: str) -> list[ModelMessage]:
        from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

        rows = db.execute(
            """
            SELECT role, content
            FROM agent_messages
            WHERE session_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 12
            """,
            (session_id,),
        ).fetchall()
        history: list[ModelMessage] = []
        for row in reversed(rows):
            if row["role"] == "user":
                history.append(ModelRequest(parts=[UserPromptPart(content=row["content"])]))
            else:
                history.append(ModelResponse(parts=[TextPart(content=row["content"])]))
        return history

    def fill_context(self, topic_frame: TopicFrameRef | None) -> dict[str, Any] | None:
        """The frame a fill turn is for (#57); said before the model is asked when it is gone."""
        if topic_frame is None:
            return None
        from xuntu.agent.tools_topic_canvas import GONE_FRAME, frame_context

        with closing(self._connect()) as db:
            found = frame_context(db, topic_frame.space_id, topic_frame.frame_id)
        if found is None:
            raise PiAgentError(GONE_FRAME)
        return found

    def _bind(self, agent: Agent[AgentTurnDeps, str], fill: dict[str, Any] | None) -> None:
        """A fill turn has the library and the fill tool only; any other turn all but the latter."""
        from xuntu.agent.tools_topic_canvas import FILL_PACKS

        if fill is not None:
            self._registry.bind_tools(agent, FILL_PACKS)
            return
        others = [p.pack_id for p in self._registry.packs() if p.pack_id != "topic_canvas"]
        self._registry.bind_tools(agent, others)

    def _build_instructions(
        self, current_paper_id: str | None, fill: dict[str, Any] | None = None
    ) -> str:
        if fill is not None:
            from xuntu.agent.tools_topic_canvas import fill_instructions

            return f"{_BASE_INSTRUCTIONS}\n{fill_instructions(fill)}"
        if not current_paper_id:
            return _BASE_INSTRUCTIONS
        try:
            paper = self._get_paper(current_paper_id)
            title = paper.get("title") or paper.get("filename") or current_paper_id
            return (
                f"{_BASE_INSTRUCTIONS}\n当前用户正在查看文献：《{title}》(paper_id={current_paper_id})。"
                "如用户的提问涉及「这篇论文/当前文章」，可直接围绕该 paper_id 检索或建议整理。"
            )
        except (HTTPException, KeyError):
            return _BASE_INSTRUCTIONS

    def _prepare_turn_session(
        self,
        prompt: str,
        session_id: str | None,
    ) -> tuple[str, list[ModelMessage], bool, bool]:
        if not prompt:
            raise HTTPException(422, "消息内容不能为空")
        with closing(self._connect()) as db, db:
            self._ensure_initialized(db)
            if session_id:
                srow = db.execute(
                    "SELECT id, title FROM agent_sessions WHERE id = ?",
                    (session_id,),
                ).fetchone()
                if srow is None:
                    raise HTTPException(404, "对话会话不存在")
                active_sid = str(srow["id"])
                history = self._load_history(db, active_sid)
                needs_title_update = not history and srow["title"] == "新对话"
                return active_sid, history, needs_title_update, False
            return f"sess_{uuid.uuid4().hex[:16]}", [], False, True

    def _persist_turn(
        self,
        *,
        active_sid: str,
        prompt: str,
        reply_text: str,
        deps: AgentTurnDeps,
        model_label: str,
        started_at: float,
        is_new_session: bool,
        needs_title_update: bool,
    ) -> dict[str, Any]:
        user_msg_id = f"msg_{uuid.uuid4().hex[:16]}"
        assistant_msg_id = f"msg_{uuid.uuid4().hex[:16]}"
        done_at = max(time.time(), started_at + 1e-4)
        trace_payload = [item.model_dump() for item in deps.trace]
        cited_payload = [item.model_dump() for item in deps.cited_papers.values()]
        external_payload = [item.model_dump() for item in deps.external_papers]
        proposal_ids = [item.proposal_id for item in deps.proposals]

        with closing(self._connect()) as db, db:
            self._ensure_initialized(db)
            db.execute("BEGIN IMMEDIATE")
            if is_new_session:
                db.execute(
                    "INSERT INTO agent_sessions VALUES (?, ?, ?, ?)",
                    (active_sid, _session_title_from_message(prompt), started_at, done_at),
                )
            else:
                srow = db.execute(
                    "SELECT id, title FROM agent_sessions WHERE id = ?",
                    (active_sid,),
                ).fetchone()
                if srow is None:
                    raise HTTPException(404, "对话会话不存在")
                if needs_title_update and srow["title"] == "新对话":
                    db.execute(
                        "UPDATE agent_sessions SET title = ?, updated_at = ? WHERE id = ?",
                        (_session_title_from_message(prompt), done_at, active_sid),
                    )
                else:
                    db.execute(
                        "UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
                        (done_at, active_sid),
                    )

            for prop in deps.proposals:
                _insert_proposal(db, prop)

            db.execute(
                """
                INSERT INTO agent_messages (
                    id, session_id, role, content, trace_json, cited_papers_json,
                    external_papers_json, proposal_ids_json, model_label, created_at
                ) VALUES (?, ?, 'user', ?, '[]', '[]', '[]', '[]', '', ?)
                """,
                (user_msg_id, active_sid, prompt, started_at),
            )
            db.execute(
                """
                INSERT INTO agent_messages (
                    id, session_id, role, content, trace_json, cited_papers_json,
                    external_papers_json, proposal_ids_json, model_label, created_at
                ) VALUES (?, ?, 'assistant', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assistant_msg_id,
                    active_sid,
                    reply_text,
                    json.dumps(trace_payload, ensure_ascii=False),
                    json.dumps(cited_payload, ensure_ascii=False),
                    json.dumps(external_payload, ensure_ascii=False),
                    json.dumps(proposal_ids, ensure_ascii=False),
                    model_label,
                    done_at,
                ),
            )
            srow = db.execute(
                "SELECT id, title, created_at, updated_at FROM agent_sessions WHERE id = ?",
                (active_sid,),
            ).fetchone()

        return {
            "session": {
                "id": srow["id"],
                "title": srow["title"],
                "created_at": float(srow["created_at"]),
                "updated_at": float(srow["updated_at"]),
            },
            "message": {
                "id": assistant_msg_id,
                "session_id": active_sid,
                "role": "assistant",
                "content": reply_text,
                "trace": trace_payload,
                "cited_papers": cited_payload,
                "external_papers": external_payload,
                "proposals": [item.model_dump() for item in deps.proposals],
                "model_label": model_label,
                "created_at": done_at,
            },
        }

    def _persist_interrupted_turn(
        self,
        *,
        active_sid: str,
        prompt: str,
        reason: str,
        deps: AgentTurnDeps,
        model_label: str,
        started_at: float,
        is_new_session: bool,
        needs_title_update: bool,
        partial_text: str = "",
    ) -> dict[str, Any]:
        """Persist an interrupted turn that already executed retrieval tools so its trace stays in history."""
        # Never persist unconfirmed write proposals from an interrupted turn.
        deps.proposals.clear()
        notice = (
            f"⚠️ 本轮检索已中断：{reason}\n\n"
            f"已保留本次执行的 {len(deps.trace)} 步检索轨迹与命中来源，可在历史会话中随时回看排查；"
            "你可以切换模型或缩小问题范围后继续追问。"
        )
        prefix = partial_text.strip()
        reply_text = f"{prefix}\n\n---\n{notice}" if prefix else notice
        payload = self._persist_turn(
            active_sid=active_sid,
            prompt=prompt,
            reply_text=reply_text,
            deps=deps,
            model_label=model_label,
            started_at=started_at,
            is_new_session=is_new_session,
            needs_title_update=needs_title_update,
        )
        payload["interrupted"] = True
        payload["error_detail"] = reason
        return payload

    async def chat(
        self,
        *,
        session_id: str | None,
        message: str,
        current_paper_id: str | None = None,
        topic_frame: TopicFrameRef | None = None,
    ) -> dict[str, Any]:
        prompt = message.strip()
        if not prompt:
            raise HTTPException(422, "消息内容不能为空")

        fill = self.fill_context(topic_frame)
        model, http_client, model_label = self._resolve_model()
        try:
            active_sid, history, needs_title_update, is_new_session = self._prepare_turn_session(
                prompt, session_id
            )

            from pydantic_ai import Agent
            from pydantic_ai.exceptions import UsageLimitExceeded

            agent: Agent[AgentTurnDeps, str] = Agent(
                model=model,
                deps_type=AgentTurnDeps,
                instructions=answer_in_locale(self._build_instructions(current_paper_id, fill)),
            )
            self._bind(agent, fill)
            started_at = time.time()
            last_deps: AgentTurnDeps | None = None

            def _make_deps() -> AgentTurnDeps:
                nonlocal last_deps
                created = self._build_turn_deps(
                    session_id=active_sid,
                    with_proposal_writer=False,
                    user_prompt=prompt,
                    topic_frame=fill,
                )
                last_deps = created
                return created

            try:
                output, deps = await run_agent_with_retry_result(
                    agent,
                    prompt,
                    deps_factory=_make_deps,
                    message_history=history or None,
                    usage_limits=self._turn_usage_limits(),
                    allow_stream=False,
                    max_attempts=3,
                    base_delay=1.0,
                    max_delay=4.0,
                    should_retry=lambda attempt_deps, err: (
                        not (len(attempt_deps.trace) > 0 and is_rate_limit_or_overload_error(err))
                    ),
                )
            except (HTTPException, PiAgentError):
                raise
            except UsageLimitExceeded as exc:
                reason = "寻之单轮检索次数已达上限（已自动停止以保护模型配额）。请缩小问题范围或指定目标论文/页码后重试。"
                if last_deps is not None and len(last_deps.trace) > 0:
                    return self._persist_interrupted_turn(
                        active_sid=active_sid,
                        prompt=prompt,
                        reason=reason,
                        deps=last_deps,
                        model_label=model_label,
                        started_at=started_at,
                        is_new_session=is_new_session,
                        needs_title_update=needs_title_update,
                    )
                raise PiAgentError(reason) from exc
            except Exception as exc:
                if is_non_retryable_quota_error(exc):
                    reason = f"寻之请求失败（{describe_transient_error(exc)}）：请切换其他模型、升级额度或稍后再试。"
                    if last_deps is not None and len(last_deps.trace) > 0:
                        return self._persist_interrupted_turn(
                            active_sid=active_sid,
                            prompt=prompt,
                            reason=reason,
                            deps=last_deps,
                            model_label=model_label,
                            started_at=started_at,
                            is_new_session=is_new_session,
                            needs_title_update=needs_title_update,
                        )
                    raise PiAgentError(reason) from exc
                if is_transient_ai_error(exc):
                    reason = f"寻之请求失败（{describe_transient_error(exc)}）：{exc}"
                    if (
                        last_deps is not None
                        and len(last_deps.trace) > 0
                        and is_rate_limit_or_overload_error(exc)
                    ):
                        return self._persist_interrupted_turn(
                            active_sid=active_sid,
                            prompt=prompt,
                            reason=reason,
                            deps=last_deps,
                            model_label=model_label,
                            started_at=started_at,
                            is_new_session=is_new_session,
                            needs_title_update=needs_title_update,
                        )
                    raise PiAgentError(reason) from exc
                raise PiAgentError(f"寻之模型调用失败：{exc}") from exc

            reply_text = str(output or "").strip() or "已完成检索与整理分析。"
            return self._persist_turn(
                active_sid=active_sid,
                prompt=prompt,
                reply_text=reply_text,
                deps=deps,
                model_label=model_label,
                started_at=started_at,
                is_new_session=is_new_session,
                needs_title_update=needs_title_update,
            )
        finally:
            if http_client is not None:
                await http_client.aclose()

    async def _stream_prepared_turn(
        self,
        *,
        model: Any,
        http_client: Any | None,
        model_label: str,
        active_sid: str,
        prompt: str,
        history: list[ModelMessage],
        needs_title_update: bool,
        is_new_session: bool,
        current_paper_id: str | None,
        fill: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        from pydantic_ai import Agent
        from pydantic_ai.exceptions import UsageLimitExceeded

        agent: Agent[AgentTurnDeps, str] = Agent(
            model=model,
            deps_type=AgentTurnDeps,
            instructions=answer_in_locale(self._build_instructions(current_paper_id, fill)),
        )
        self._bind(agent, fill)
        started_at = time.time()
        queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def emit_trace(item: ToolTraceItem) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ("trace", item.model_dump()))

        async def _producer() -> None:
            max_attempts = 3
            stream_supported = True
            try:
                for attempt in range(1, max_attempts + 1):
                    emitted_delta = False
                    streamed_parts: list[str] = []
                    deps = self._build_turn_deps(
                        session_id=active_sid,
                        with_proposal_writer=False,
                        on_trace=emit_trace,
                        user_prompt=prompt,
                        topic_frame=fill,
                    )
                    try:
                        output: Any
                        limits = self._turn_usage_limits()
                        if stream_supported:
                            try:
                                async with agent.run_stream(
                                    prompt,
                                    deps=deps,
                                    message_history=history or None,
                                    usage_limits=limits,
                                ) as streamed:
                                    async for chunk in streamed.stream_text(
                                        delta=True, debounce_by=None
                                    ):
                                        if chunk:
                                            emitted_delta = True
                                            streamed_parts.append(chunk)
                                            queue.put_nowait(("delta", {"delta": chunk}))
                                    output = await streamed.get_output()
                            except Exception as exc:
                                if (
                                    _is_stream_unsupported_error(exc)
                                    and not emitted_delta
                                    and len(deps.trace) == 0
                                ):
                                    stream_supported = False
                                    deps = self._build_turn_deps(
                                        session_id=active_sid,
                                        with_proposal_writer=False,
                                        on_trace=emit_trace,
                                        user_prompt=prompt,
                                        topic_frame=fill,
                                    )
                                    run_res = await agent.run(
                                        prompt,
                                        deps=deps,
                                        message_history=history or None,
                                        usage_limits=limits,
                                    )
                                    output = run_res.output
                                else:
                                    raise
                        else:
                            run_res = await agent.run(
                                prompt,
                                deps=deps,
                                message_history=history or None,
                                usage_limits=limits,
                            )
                            output = run_res.output

                        reply_text = str(output or "").strip() or "已完成检索与整理分析。"
                        if not emitted_delta:
                            queue.put_nowait(("delta", {"delta": reply_text}))

                        done_payload = self._persist_turn(
                            active_sid=active_sid,
                            prompt=prompt,
                            reply_text=reply_text,
                            deps=deps,
                            model_label=model_label,
                            started_at=started_at,
                            is_new_session=is_new_session,
                            needs_title_update=needs_title_update,
                        )
                        queue.put_nowait(("done", done_payload))
                        return
                    except HTTPException as exc:
                        queue.put_nowait(("error", {"detail": str(exc.detail)}))
                        return
                    except PiAgentError as exc:
                        queue.put_nowait(("error", {"detail": str(exc)}))
                        return
                    except UsageLimitExceeded:
                        reason = "寻之单轮检索次数已达上限（已自动停止以保护模型配额）。请缩小问题范围或指定目标论文/页码后重试。"
                        if len(deps.trace) > 0:
                            done_payload = self._persist_interrupted_turn(
                                active_sid=active_sid,
                                prompt=prompt,
                                reason=reason,
                                deps=deps,
                                model_label=model_label,
                                started_at=started_at,
                                is_new_session=is_new_session,
                                needs_title_update=needs_title_update,
                                partial_text="".join(streamed_parts),
                            )
                            queue.put_nowait(("done", done_payload))
                            return
                        queue.put_nowait(("error", {"detail": reason}))
                        return
                    except Exception as exc:
                        if is_non_retryable_quota_error(exc):
                            reason = f"寻之请求失败（{describe_transient_error(exc)}）：请切换其他模型、升级额度或稍后再试。"
                            if len(deps.trace) > 0:
                                done_payload = self._persist_interrupted_turn(
                                    active_sid=active_sid,
                                    prompt=prompt,
                                    reason=reason,
                                    deps=deps,
                                    model_label=model_label,
                                    started_at=started_at,
                                    is_new_session=is_new_session,
                                    needs_title_update=needs_title_update,
                                    partial_text="".join(streamed_parts),
                                )
                                queue.put_nowait(("done", done_payload))
                                return
                            queue.put_nowait(("error", {"detail": reason}))
                            return
                        if is_transient_ai_error(exc):
                            mid_turn_rate_limit = len(
                                deps.trace
                            ) > 0 and is_rate_limit_or_overload_error(exc)
                            if (
                                not emitted_delta
                                and not mid_turn_rate_limit
                                and attempt < max_attempts
                            ):
                                await asyncio.sleep(min(4.0, float(2 ** (attempt - 1))))
                                continue
                            reason = f"寻之请求失败（{describe_transient_error(exc)}）：{exc}"
                            if mid_turn_rate_limit:
                                done_payload = self._persist_interrupted_turn(
                                    active_sid=active_sid,
                                    prompt=prompt,
                                    reason=reason,
                                    deps=deps,
                                    model_label=model_label,
                                    started_at=started_at,
                                    is_new_session=is_new_session,
                                    needs_title_update=needs_title_update,
                                    partial_text="".join(streamed_parts),
                                )
                                queue.put_nowait(("done", done_payload))
                                return
                            queue.put_nowait(("error", {"detail": reason}))
                            return
                        queue.put_nowait(("error", {"detail": f"寻之模型调用失败：{exc}"}))
                        return
            finally:
                queue.put_nowait(None)

        producer_task = asyncio.create_task(_producer())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                event_type, payload = event
                yield _sse_event(event_type, payload)
        finally:
            if not producer_task.done():
                producer_task.cancel()
                try:
                    await producer_task
                except asyncio.CancelledError:
                    pass
            if http_client is not None:
                await http_client.aclose()

    async def chat_stream(
        self,
        *,
        session_id: str | None,
        message: str,
        current_paper_id: str | None = None,
        topic_frame: TopicFrameRef | None = None,
    ) -> AsyncIterator[str]:
        prompt = message.strip()
        if not prompt:
            raise HTTPException(422, "消息内容不能为空")

        fill = self.fill_context(topic_frame)
        model, http_client, model_label = self._resolve_model()
        try:
            active_sid, history, needs_title_update, is_new_session = self._prepare_turn_session(
                prompt, session_id
            )
        except BaseException:
            if http_client is not None:
                await http_client.aclose()
            raise

        async for frame in self._stream_prepared_turn(
            model=model,
            http_client=http_client,
            model_label=model_label,
            active_sid=active_sid,
            prompt=prompt,
            history=history,
            needs_title_update=needs_title_update,
            is_new_session=is_new_session,
            current_paper_id=current_paper_id,
            fill=fill,
        ):
            yield frame

    def confirm_proposal(self, proposal_id: str, keep: list[str] | None = None) -> dict[str, Any]:
        with self._proposal_lock:
            with closing(self._connect()) as db:
                self._ensure_initialized(db)
                row = db.execute(
                    "SELECT * FROM agent_proposals WHERE id = ?",
                    (proposal_id,),
                ).fetchone()
                if row is None:
                    raise HTTPException(404, "操作建议不存在")
                proposal = _row_to_proposal(row)
                if proposal.status != "pending":
                    raise HTTPException(409, "该操作建议已处理，不能重复执行")

            deps = self._build_turn_deps(session_id=proposal.session_id)
            now = time.time()
            if keep is not None:
                # What the reader kept goes to the executor only; the stored proposal is unchanged.
                proposal = proposal.model_copy(
                    update={"payload": {**proposal.payload, "keep": keep}}
                )
            try:
                exec_result = self._registry.execute_proposal(deps, proposal)
            except (HTTPException, DomainError) as exc:
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                with closing(self._connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        "UPDATE agent_proposals SET status = 'failed', error = ?, resolved_at = ? WHERE id = ?",
                        (str(detail), now, proposal_id),
                    )
                raise
            except (ValueError, RuntimeError) as exc:
                with closing(self._connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        "UPDATE agent_proposals SET status = 'failed', error = ?, resolved_at = ? WHERE id = ?",
                        (str(exc), now, proposal_id),
                    )
                raise HTTPException(409, str(exc)) from exc

            resolved = exec_result.proposal.model_copy(update={"resolved_at": now})
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """
                    UPDATE agent_proposals
                    SET status = ?, result_json = ?, error = NULL, resolved_at = ?
                    WHERE id = ?
                    """,
                    (
                        resolved.status,
                        json.dumps(resolved.result or {}, ensure_ascii=False),
                        now,
                        proposal_id,
                    ),
                )
            return {
                "proposal": resolved.model_dump(),
                "organization_changed": exec_result.organization_changed,
                "papers_changed": exec_result.papers_changed,
                "web_jobs": exec_result.web_jobs,
            }

    def dismiss_proposal(self, proposal_id: str) -> dict[str, Any]:
        with self._proposal_lock:
            with closing(self._connect()) as db, db:
                self._ensure_initialized(db)
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT * FROM agent_proposals WHERE id = ?",
                    (proposal_id,),
                ).fetchone()
                if row is None:
                    raise HTTPException(404, "操作建议不存在")
                proposal = _row_to_proposal(row)
                if proposal.status != "pending":
                    raise HTTPException(409, "该操作建议已处理，不能重复取消")
                now = time.time()
                db.execute(
                    "UPDATE agent_proposals SET status = 'dismissed', resolved_at = ? WHERE id = ?",
                    (now, proposal_id),
                )
                dismissed = proposal.model_copy(update={"status": "dismissed", "resolved_at": now})
            return {"proposal": dismissed.model_dump()}


def create_pi_agent_router(service: PiAgentService) -> APIRouter:
    """Create FastAPI endpoints mounted under /api/agent."""
    router = APIRouter(prefix="/api/agent")

    @router.get("/capabilities")
    def get_capabilities() -> dict[str, Any]:
        return service.capabilities()

    @router.get("/sessions")
    def list_sessions() -> list[dict[str, Any]]:
        return service.list_sessions()

    @router.post("/sessions", status_code=201)
    def create_session(body: CreateSessionBody | None = None) -> dict[str, Any]:
        return service.create_session(body.title if body is not None else None)

    @router.get("/sessions/{session_id}")
    def get_session(session_id: str) -> dict[str, Any]:
        return service.get_session(session_id)

    @router.delete("/sessions/{session_id}", status_code=204)
    def delete_session(session_id: str) -> None:
        service.delete_session(session_id)

    @router.post("/chat")
    async def post_chat(body: ChatRequestBody) -> dict[str, Any]:
        try:
            return await service.chat(
                session_id=body.session_id,
                message=body.message,
                current_paper_id=body.current_paper_id,
                topic_frame=body.topic_frame,
            )
        except PiAgentError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/chat/stream")
    async def post_chat_stream(body: ChatRequestBody) -> StreamingResponse:
        prompt = body.message.strip()
        if not prompt:
            raise HTTPException(422, "消息内容不能为空")
        try:
            fill = service.fill_context(body.topic_frame)
            model, http_client, model_label = service._resolve_model()
        except PiAgentError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            active_sid, history, needs_title_update, is_new_session = service._prepare_turn_session(
                prompt, body.session_id
            )
        except BaseException:
            if http_client is not None:
                await http_client.aclose()
            raise
        return StreamingResponse(
            service._stream_prepared_turn(
                model=model,
                http_client=http_client,
                model_label=model_label,
                active_sid=active_sid,
                prompt=prompt,
                history=history,
                needs_title_update=needs_title_update,
                is_new_session=is_new_session,
                current_paper_id=body.current_paper_id,
                fill=fill,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/proposals/{proposal_id}/confirm")
    def confirm_proposal(proposal_id: str, body: ConfirmBody | None = None) -> dict[str, Any]:
        return service.confirm_proposal(proposal_id, body.keep if body is not None else None)

    @router.post("/proposals/{proposal_id}/dismiss")
    def dismiss_proposal(proposal_id: str) -> dict[str, Any]:
        return service.dismiss_proposal(proposal_id)

    return router
