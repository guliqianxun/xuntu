"""「寻之」formula rendering pack: propose LaTeX macros so a paper's formulas render.

Definitions come from the paper's own arXiv source where possible; anything else the model
proposes is stored as a guess. Nothing is written until the user confirms the proposal.
"""

from __future__ import annotations

from contextlib import closing
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    ProposalExecutionResult,
)
from xuntu.parsing.web_snapshot import WebSnapshotError
from xuntu.reader.latex_macros import (
    MAX_DEFINITION,
    NAME_RE,
    arxiv_source_macros,
    paper_arxiv_id,
    paper_formulas,
    save_macros,
    used_commands,
    with_dependencies,
)

_TOOL = "propose_latex_macros"
_LABEL = "生成公式宏修复建议"


class GuessedMacro(BaseModel):
    name: str = Field(description="LaTeX 命令名，如 \\TV")
    definition: str = Field(description="KaTeX 宏定义，参数写作 #1、#2")


def _example(formulas: list[str], name: str) -> str | None:
    hits = [f for f in formulas if name in f]
    return min(hits, key=len)[:300] if hits else None


def _register_formula_tools(agent: Agent[AgentTurnDeps, str]) -> None:
    @agent.tool
    def propose_latex_macros(
        ctx: RunContext[AgentTurnDeps],
        paper_id: str,
        guessed_macros: list[GuessedMacro] | None = None,
        scope: Literal["paper", "global"] = "paper",
    ) -> dict[str, Any]:
        """Propose LaTeX macro definitions so this paper's formulas render (red formulas,
        undefined commands such as \\TV). Reads the author's own \\newcommand definitions from
        the arXiv source automatically; pass guessed_macros only for commands that source
        cannot cover. scope="global" adds the macros to the user's library for every paper."""
        try:
            paper = ctx.deps.get_paper(paper_id)
        except (HTTPException, KeyError) as exc:
            ctx.deps.record_trace(tool_name=_TOOL, label=_LABEL, status="error", summary=str(exc))
            return {"error": f"文献不存在: {paper_id}", "proposal": None}

        notes: list[str] = []
        try:
            formulas = paper_formulas(ctx.deps.data_root(), paper)
        except (WebSnapshotError, OSError, ValueError) as exc:
            formulas = []
            notes.append(f"未能读取这篇文献的解析结果：{exc}")
        used = used_commands(formulas)
        macros: list[dict[str, Any]] = []

        arxiv_id = paper_arxiv_id(paper)
        if arxiv_id:
            try:
                defined = arxiv_source_macros(arxiv_id)
                for name, (definition, evidence) in sorted(
                    with_dependencies(used, defined).items()
                ):
                    macros.append(
                        {
                            "name": name,
                            "definition": definition,
                            "source": "arxiv_source",
                            "evidence": f"arXiv:{arxiv_id} {evidence}",
                            "example": _example(formulas, name),
                        }
                    )
            except (WebSnapshotError, OSError, ValueError) as exc:
                notes.append(f"未能读取 arXiv 源码：{exc}")
        else:
            notes.append("这篇文献没有 arXiv 编号，无法读取作者源码中的宏定义")

        taken = {m["name"] for m in macros}
        if guessed_macros and scope == "global":
            # A guess fits at most the paper it was made for; never apply it to every paper.
            notes.append("推测的定义不加入全局宏库；需要时请只为这篇文献补充")
        for guess in guessed_macros or []:
            name, definition = guess.name.strip(), guess.definition.strip()
            # Only commands this paper's formulas really use: a guess must point at the text.
            if name in taken or name not in used or not NAME_RE.fullmatch(name):
                continue
            if scope == "global":
                continue
            if not definition or len(definition) > MAX_DEFINITION:
                continue
            taken.add(name)
            macros.append(
                {
                    "name": name,
                    "definition": definition,
                    "source": "guess",
                    "evidence": "寻之推测，非作者定义",
                    "example": _example(formulas, name),
                }
            )

        if not macros:
            summary = "；".join(notes) or "原文公式用到的命令都不需要额外定义"
            ctx.deps.record_trace(tool_name=_TOOL, label=_LABEL, summary=summary)
            return {"proposal": None, "message": summary}

        title = str(paper.get("title") or paper.get("filename") or paper_id)
        from_source = sum(m["source"] == "arxiv_source" for m in macros)
        parts = [f"{from_source} 条来自作者源码"] if from_source else []
        if len(macros) > from_source:
            parts.append(f"{len(macros) - from_source} 条为推测")
        where = "我的全局公式宏库" if scope == "global" else "这篇文献的公式宏"
        proposal = ctx.deps.create_proposal(
            action_type="save_latex_macros",
            title=f"补充 {len(macros)} 条公式宏：{title}",
            summary=f"写入{where}（{'，'.join(parts)}）",
            payload={
                "paper_id": paper_id,
                "paper_title": title,
                "scope": scope,
                "macros": macros,
                "notes": notes,
            },
        )
        ctx.deps.record_trace(
            tool_name=_TOOL,
            label=_LABEL,
            summary=proposal.summary,
            detail={"proposal_id": proposal.proposal_id, "names": [m["name"] for m in macros]},
        )
        return proposal.model_dump()


def execute_formula_proposal(
    deps: AgentTurnDeps, proposal: ActionProposal
) -> ProposalExecutionResult:
    if proposal.action_type != "save_latex_macros":
        raise ValueError(f"不支持的公式操作类型: {proposal.action_type}")
    payload = proposal.payload
    paper_id = str(payload["paper_id"])
    deps.get_paper(paper_id)
    target = "" if payload.get("scope") == "global" else paper_id
    by_source: dict[str, dict[str, str]] = {}
    evidence: dict[str, str] = {}
    for item in payload.get("macros") or []:
        by_source.setdefault(str(item["source"]), {})[str(item["name"])] = str(item["definition"])
        evidence[str(item["name"])] = str(item.get("evidence") or "")
    with closing(deps.connect()) as db, db:
        for source, macros in by_source.items():
            save_macros(db, target, macros, source, evidence)
    updated = proposal.model_copy(
        update={
            "status": "executed",
            "result": {"scope": payload.get("scope"), "saved": len(evidence)},
        }
    )
    return ProposalExecutionResult(proposal=updated)


FORMULA_RENDERING_PACK = AgentSkillPack(
    pack_id="formula_rendering",
    title="公式渲染修复",
    description="从 arXiv 源码读取作者自定义的 LaTeX 宏，或给出推测定义，确认后写入个人公式宏库，修复公式渲染。",
    tool_names=(_TOOL,),
    action_types=("save_latex_macros",),
    register_tools=_register_formula_tools,
    execute_proposal=execute_formula_proposal,
)
