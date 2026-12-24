"""Built-in 「寻之」 skill pack for RSS subscriptions and feed triage proposals."""

from __future__ import annotations

import time
from contextlib import closing
from typing import Any, Literal

from pydantic_ai import Agent, RunContext

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    ProposalExecutionResult,
)
from xuntu.core.errors import DomainError
from xuntu.library.rss.fetch import validate_feed_url
from xuntu.library.rss.save import save_rss_entry_to_library
from xuntu.library.rss.schedule import subscribe_feed
from xuntu.library.rss.store import (
    batch_update_rss_entries,
    ensure_rss_schema,
    list_entries,
    list_feeds,
)


def _register_rss_tools(agent: Agent[AgentTurnDeps, str]) -> None:
    @agent.tool
    def list_rss_feeds(ctx: RunContext[AgentTurnDeps]) -> dict[str, Any]:
        """List subscribed RSS/Atom/JSON feeds and their unread counts."""
        data = list_feeds(ctx.deps.connect)
        ctx.deps.record_trace(
            tool_name="list_rss_feeds",
            label="查看 RSS 订阅源",
            summary=f"共 {len(data['feeds'])} 个订阅源，未读 {data['total_unread']} 条",
        )
        return data

    @agent.tool
    def search_rss_entries(
        ctx: RunContext[AgentTurnDeps],
        query: str = "",
        feed_id: str | None = None,
        category: str = "",
        view: Literal["unread", "follow_up", "follow_up_due", "starred", "saved", "all"] = "unread",
        unread_only: bool | None = None,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Search RSS & trending inbox items by keyword, feed, category, view, and read state."""
        resolved_view: Literal[
            "unread", "follow_up", "follow_up_due", "starred", "saved", "all"
        ] = view
        if unread_only is not None and view == "unread" and unread_only is False:
            resolved_view = "all"
        res = list_entries(
            ctx.deps.connect,
            feed_id=feed_id,
            category=category or None,
            view=resolved_view,
            query=query,
            limit=max(1, min(limit, 30)),
        )
        ctx.deps.record_trace(
            tool_name="search_rss_entries",
            label="检索 RSS 订阅动态",
            summary=f"匹配 {len(res['items'])} / {res['total']} 条动态",
        )
        return res

    @agent.tool
    def propose_subscribe_rss_feed(
        ctx: RunContext[AgentTurnDeps],
        feed_url: str,
        title: str = "",
        category: str = "",
    ) -> dict[str, Any]:
        """Propose subscribing to a public RSS/Atom/JSON feed, or an `rsshub://<route>` on the
        user's configured RSSHub instance (requires user confirmation)."""
        try:
            validated_url = validate_feed_url(ctx.deps.connect, feed_url)
        except DomainError as exc:
            msg = str(exc)
            ctx.deps.record_trace(
                tool_name="propose_subscribe_rss_feed",
                label="建议订阅 RSS",
                status="error",
                summary=msg,
            )
            return {"error": msg, "proposal": None}

        clean_title = " ".join(title.split()) or validated_url
        clean_category = " ".join(category.split())
        summary = f"新增 RSS 订阅：{clean_title}"
        if clean_category:
            summary += f"（分组：{clean_category}）"

        proposal = ctx.deps.create_proposal(
            action_type="subscribe_rss_feed",
            title=f"订阅 RSS 源：{clean_title}",
            summary=summary,
            payload={
                "feed_url": validated_url,
                "title": clean_title,
                "category": clean_category,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_subscribe_rss_feed",
            label="建议订阅 RSS",
            summary=summary,
            detail={"proposal_id": proposal.proposal_id, "feed_url": validated_url},
        )
        return proposal.model_dump()

    @agent.tool
    def propose_save_rss_entries(
        ctx: RunContext[AgentTurnDeps],
        entry_ids: list[str],
        mode: Literal["auto", "arxiv_html", "pdf", "web", "github_repo"] = "auto",
    ) -> dict[str, Any]:
        """Propose saving selected RSS entries into the curated reading library (requires confirmation)."""
        unique_ids = list(dict.fromkeys(eid.strip() for eid in entry_ids if eid.strip()))[:10]
        if not unique_ids:
            return {"error": "请至少选择一个订阅条目 ID", "proposal": None}

        items: list[dict[str, Any]] = []
        with closing(ctx.deps.connect()) as db:
            ensure_rss_schema(db)
            for eid in unique_ids:
                row = db.execute(
                    "SELECT id, title, link, arxiv_id, html_url, pdf_url FROM rss_entries WHERE id = ?",
                    (eid,),
                ).fetchone()
                if row is not None:
                    items.append(dict(row))

        if not items:
            return {"error": "未找到对应的订阅条目", "proposal": None}

        summary = f"将 {len(items)} 篇订阅动态转存至精读文献库（方式：{mode}）"
        proposal = ctx.deps.create_proposal(
            action_type="save_rss_entries",
            title=f"转存订阅动态（{len(items)} 篇）",
            summary=summary,
            payload={"mode": mode, "items": items},
        )
        ctx.deps.record_trace(
            tool_name="propose_save_rss_entries",
            label="建议转存订阅文献",
            summary=summary,
            detail={"proposal_id": proposal.proposal_id, "count": len(items)},
        )
        return proposal.model_dump()

    @agent.tool
    def propose_follow_up_rss_entries(
        ctx: RunContext[AgentTurnDeps],
        entry_ids: list[str],
        delay_hours: float = 24.0,
        note: str = "",
    ) -> dict[str, Any]:
        """Propose scheduling a follow-up timer reminder for selected inbox entries (requires confirmation)."""
        unique_ids = list(dict.fromkeys(eid.strip() for eid in entry_ids if eid.strip()))[:20]
        if not unique_ids:
            return {"error": "请至少选择一个订阅条目 ID", "proposal": None}

        bounded_hours = max(0.25, min(float(delay_hours), 24.0 * 30.0))
        follow_up_at = time.time() + bounded_hours * 3600.0
        clean_note = " ".join(note.split())[:200]

        items: list[dict[str, Any]] = []
        with closing(ctx.deps.connect()) as db:
            ensure_rss_schema(db)
            for eid in unique_ids:
                row = db.execute(
                    "SELECT id, title, link FROM rss_entries WHERE id = ?",
                    (eid,),
                ).fetchone()
                if row is not None:
                    items.append(dict(row))

        if not items:
            return {"error": "未找到对应的订阅条目", "proposal": None}

        summary = f"为 {len(items)} 条动态设置 {bounded_hours:g} 小时后跟进提醒"
        if clean_note:
            summary += f"（备注：{clean_note}）"
        proposal = ctx.deps.create_proposal(
            action_type="follow_up_rss_entries",
            title=f"设定订阅跟进提醒（{len(items)} 条）",
            summary=summary,
            payload={
                "items": items,
                "delay_hours": bounded_hours,
                "follow_up_at": follow_up_at,
                "follow_up_note": clean_note,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_follow_up_rss_entries",
            label="建议设定跟进提醒",
            summary=summary,
            detail={"proposal_id": proposal.proposal_id, "count": len(items)},
        )
        return proposal.model_dump()


def execute_rss_proposal(deps: AgentTurnDeps, proposal: ActionProposal) -> ProposalExecutionResult:
    """Execute a confirmed RSS skill-pack ActionProposal."""
    if proposal.action_type == "subscribe_rss_feed":
        payload = proposal.payload
        res = subscribe_feed(
            deps.connect,
            feed_url=str(payload["feed_url"]),
            title=str(payload.get("title") or ""),
            category=str(payload.get("category") or ""),
            fetch_now=True,
        )
        updated = proposal.model_copy(
            update={
                "status": "executed",
                "result": {
                    "feed_id": res["feed"]["id"] if res.get("feed") else None,
                    "added_entries": res.get("added_entries", 0),
                },
            }
        )
        return ProposalExecutionResult(proposal=updated)

    if proposal.action_type == "save_rss_entries":
        mode_raw = str(proposal.payload.get("mode") or "auto")
        mode: Literal["auto", "arxiv_html", "pdf", "web", "github_repo"] = (
            mode_raw if mode_raw in ("auto", "arxiv_html", "pdf", "web", "github_repo") else "auto"  # type: ignore[assignment]
        )
        saved_papers: list[str] = []
        web_jobs: list[dict[str, Any]] = []
        for item in proposal.payload.get("items") or []:
            eid = str(item["id"])
            res = save_rss_entry_to_library(
                data_root=deps.data_root(),
                connect=deps.connect,
                public=deps.public,
                web_importer=deps.web_importer,
                entry_id=eid,
                mode=mode,
            )
            if res["kind"] == "paper":
                saved_papers.append(str(res["paper"]["id"]))
            elif res["kind"] == "web_job":
                web_jobs.append(res["job"])

        updated = proposal.model_copy(
            update={
                "status": "executed",
                "result": {
                    "saved_paper_ids": saved_papers,
                    "queued_job_ids": [job["job_id"] for job in web_jobs],
                },
            }
        )
        return ProposalExecutionResult(
            proposal=updated,
            papers_changed=bool(saved_papers),
            web_jobs=web_jobs,
        )

    if proposal.action_type == "follow_up_rss_entries":
        ids = [str(item["id"]) for item in (proposal.payload.get("items") or []) if item.get("id")]
        follow_up_at = float(proposal.payload.get("follow_up_at") or (time.time() + 86400.0))
        note = str(proposal.payload.get("follow_up_note") or "")
        batch_res = batch_update_rss_entries(
            deps.connect,
            entry_ids=ids,
            action="set_follow_up",
            follow_up_at=follow_up_at,
            follow_up_note=note,
        )
        updated = proposal.model_copy(
            update={
                "status": "executed",
                "result": {
                    "updated_count": batch_res["updated_count"],
                    "follow_up_at": follow_up_at,
                },
            }
        )
        return ProposalExecutionResult(proposal=updated)

    raise ValueError(f"不支持的 RSS 操作类型: {proposal.action_type}")


RSS_SUBSCRIPTIONS_PACK = AgentSkillPack(
    pack_id="rss_subscriptions",
    title="RSS 订阅与热榜跟进",
    description="查看与检索 RSS、Hugging Face 热榜与 GitHub 热榜订阅动态，支持生成可确认的订阅、跟进定时提醒与一键转存精读库建议。",
    tool_names=(
        "list_rss_feeds",
        "search_rss_entries",
        "propose_subscribe_rss_feed",
        "propose_save_rss_entries",
        "propose_follow_up_rss_entries",
    ),
    action_types=("subscribe_rss_feed", "save_rss_entries", "follow_up_rss_entries"),
    register_tools=_register_rss_tools,
    execute_proposal=execute_rss_proposal,
)
