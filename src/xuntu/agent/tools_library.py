"""Built-in library retrieval, inspection, and confirmable organization skill pack."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pypdf import PdfReader

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    CitedPaperCard,
    ProposalExecutionResult,
)
from xuntu.core.paper_types import (
    is_web_paper,
    paper_media_kind,
    paper_origin_url,
)
from xuntu.knowledge.multi_paper import MultiPaperComparisonError, build_comparison_matrix
from xuntu.library.organization import bump_version
from xuntu.library.paper_critique import critique_summary, flagged_paper_ids
from xuntu.library.paper_hierarchy import attach_paper_to_parent, table_exists
from xuntu.library.search_index import (
    load_library_state as _load_library_state,
)
from xuntu.library.search_index import (
    load_pdf_blocks_safe,
    score_text,
    search_indexed_chunks,
    snippet_for_terms,
    tokenize_query,
)
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    block_searchable_text,
    load_verified_web_snapshot,
)


class PaperCollectionAssignment(BaseModel):
    """Single paper's target local collections in a batch organization proposal."""

    paper_id: str = Field(description="Local paper ID in Xuntu")
    collection_ids: list[str] = Field(
        default_factory=list,
        description="Target local collection IDs (e.g. 'local:...')",
    )


def _collection_descendants(collections: list[dict[str, Any]], root_id: str) -> set[str]:
    children: dict[str | None, list[str]] = {}
    for row in collections:
        children.setdefault(row.get("parent_id"), []).append(row["id"])
    seen: set[str] = set()
    stack = [root_id]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(children.get(current, []))
    return seen


def _block_text_and_page(block: dict[str, Any]) -> tuple[str, int | None, str | None]:
    parts: list[str] = []
    for key in ("title", "text", "markdown", "caption", "latex"):
        val = block.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    page = block.get("page") if isinstance(block.get("page"), int) else None
    block_id = block.get("id") if isinstance(block.get("id"), str) else None
    return "\n".join(parts), page, block_id


def _extract_pdf_native_sections(
    data_root: Path,
    paper: dict[str, Any],
    *,
    max_pages: int = 120,
) -> tuple[list[dict[str, Any]], int]:
    """Read native text layer per page directly from source.pdf when parsed blocks are absent."""
    pdf_path = data_root / str(paper.get("id") or "") / "source.pdf"
    if not pdf_path.is_file():
        return [], 0
    try:
        reader = PdfReader(str(pdf_path))
    except Exception:
        return [], 0
    total_pages = len(reader.pages)
    sections: list[dict[str, Any]] = []
    for idx, page_obj in enumerate(reader.pages[:max_pages], start=1):
        try:
            raw_text = page_obj.extract_text() or ""
        except Exception:
            continue
        cleaned = " ".join(raw_text.split())
        if not cleaned:
            continue
        sections.append(
            {
                "id": f"pdf-page-{idx}",
                "type": "pdf_native_page",
                "page": idx,
                "text": cleaned,
            }
        )
    return sections, total_pages


def _load_paper_sections_corpus(
    data_root: Path,
    paper: dict[str, Any],
) -> tuple[list[dict[str, Any]], str, int | None]:
    """Load searchable full-document sections for a single paper (parsed blocks, web snapshot, or native PDF text)."""
    if is_web_paper(paper):
        sections: list[dict[str, Any]] = []
        try:
            snap = load_verified_web_snapshot(data_root, paper)
            for idx, block in enumerate(snap.get("blocks") or [], start=1):
                text = block_searchable_text(block)
                if text:
                    sections.append(
                        {
                            "id": str(block.get("id") or block.get("block_id") or f"web-{idx}"),
                            "type": str(block.get("kind") or "web_block"),
                            "page": None,
                            "text": text,
                        }
                    )
        except (WebSnapshotError, OSError, ValueError):
            return [], "none", None
        return sections, ("web_snapshot" if sections else "none"), None

    parsed_blocks = load_pdf_blocks_safe(data_root, paper)
    if parsed_blocks:
        sections = []
        max_page = 0
        for idx, block in enumerate(parsed_blocks, start=1):
            text, page, block_id = _block_text_and_page(block)
            if page is not None and page > max_page:
                max_page = page
            if text:
                sections.append(
                    {
                        "id": block_id or f"block-{idx}",
                        "type": str(block.get("type") or "block"),
                        "page": page,
                        "text": text,
                    }
                )
        if sections:
            return sections, "parsed_blocks", (max_page or None)

    native_sections, total_pages = _extract_pdf_native_sections(data_root, paper)
    if native_sections:
        return native_sections, "pdf_native", total_pages
    return [], "none", (total_pages or None)


def _to_cited_card(
    public_fn: Any,
    paper: dict[str, Any],
    collection_names: list[str],
    *,
    snippet: str | None = None,
    page: int | None = None,
    block_id: str | None = None,
) -> CitedPaperCard:
    pub = public_fn(paper)
    return CitedPaperCard(
        id=str(pub["id"]),
        title=str(pub.get("title") or pub.get("filename") or pub["id"]),
        source_kind=paper_media_kind(pub),
        state=str(pub.get("state") or "ready"),
        filename=pub.get("filename"),
        source_url=paper_origin_url(pub),
        parent_paper_id=pub.get("parent_paper_id"),
        collection_names=collection_names,
        snippet=snippet,
        page=page,
        block_id=block_id,
    )


def _local_collection_row(db: sqlite3.Connection, cid: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM collections WHERE id = ?", (cid,)).fetchone()
    if row is None:
        raise ValueError(f"分类不存在: {cid}")
    if row["source"] != "local":
        raise ValueError(f"分类「{row['name']}」为 Zotero 只读来源，只能在「我的分类」中修改")
    return row


def _validate_local_parent(db: sqlite3.Connection, cid: str, parent_id: str | None) -> None:
    seen = {cid}
    cursor = parent_id
    while cursor is not None:
        if cursor in seen:
            raise ValueError("不能把分类移入自身或其子分类")
        seen.add(cursor)
        cursor = _local_collection_row(db, cursor)["parent_id"]


def _validate_collection_name(
    db: sqlite3.Connection, cid: str, name: str, parent_id: str | None
) -> None:
    siblings = db.execute(
        "SELECT id, name FROM collections WHERE source = 'local' AND parent_id IS ?",
        (parent_id,),
    ).fetchall()
    if any(row["id"] != cid and row["name"].casefold() == name.casefold() for row in siblings):
        raise ValueError(f"同一层级已存在同名分类「{name}」")


def _proposal_error(
    ctx: RunContext[AgentTurnDeps], tool_name: str, label: str, exc: Exception
) -> dict[str, Any]:
    msg = str(exc)
    ctx.deps.record_trace(
        tool_name=tool_name,
        label=label,
        status="error",
        summary=msg,
    )
    return {"error": msg, "proposal": None}


def _register_library_tools(agent: Agent[AgentTurnDeps, str]) -> None:
    @agent.tool
    def list_library_overview(ctx: RunContext[AgentTurnDeps]) -> dict[str, Any]:
        """List all local and Zotero collections plus papers in Xuntu's library."""
        with closing(ctx.deps.connect()) as db:
            papers, org, _col_by_id, paper_col_names, paper_col_ids = _load_library_state(
                db, exclude_flagged=True
            )
            flagged_count = len(flagged_paper_ids(db))

        sorted_papers = sorted(
            papers.values(),
            key=lambda p: float(p.get("updated_at") or p.get("created_at") or 0),
            reverse=True,
        )
        root_count = sum(1 for p in sorted_papers if not p.get("parent_paper_id"))
        child_count = len(sorted_papers) - root_count
        web_count = sum(1 for p in sorted_papers if is_web_paper(p))
        ready_pdf_count = sum(
            1 for p in sorted_papers if not is_web_paper(p) and p.get("state") == "ready"
        )

        summarized_papers = []
        for paper in sorted_papers[:50]:
            pub = ctx.deps.public(paper)
            pid = pub["id"]
            summarized_papers.append(
                {
                    "id": pid,
                    "title": pub.get("title") or pub.get("filename") or pid,
                    "authors": pub.get("authors") or [],
                    "year": pub.get("year"),
                    "venue": pub.get("venue"),
                    "citation_key": pub.get("citation_key"),
                    "source_kind": paper_media_kind(pub),
                    "state": pub.get("state"),
                    "filename": pub.get("filename"),
                    "source_url": paper_origin_url(pub),
                    "parent_paper_id": pub.get("parent_paper_id"),
                    "collection_ids": sorted(paper_col_ids.get(pid, set())),
                    "collection_names": paper_col_names.get(pid, []),
                }
            )

        ctx.deps.record_trace(
            tool_name="list_library_overview",
            label="查看本地文献库概览",
            summary=f"共 {len(sorted_papers)} 篇文献（主体 {root_count} 篇 / 挂载 {child_count} 篇），{len(org['collections'])} 个分类",
            detail={"paper_count": len(sorted_papers), "collection_count": len(org["collections"])},
        )
        return {
            "organization_version": org["version"],
            "stats": {
                "total_papers": len(sorted_papers),
                "root_papers": root_count,
                "attached_papers": child_count,
                "web_snapshots": web_count,
                "parsed_ready_pdfs": ready_pdf_count,
                # Not listed: the user gave them a problem grade.
                "flagged_papers_hidden": flagged_count,
            },
            "collections": org["collections"],
            "papers": summarized_papers,
        }

    @agent.tool
    def search_local_library(
        ctx: RunContext[AgentTurnDeps],
        query: str,
        collection_id: str | None = None,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Search across local Xuntu papers using SQLite FTS5 over metadata, parsed PDF/web blocks, highlights, and claims."""
        bounded_limit = max(1, min(limit, 25))
        terms = tokenize_query(query)
        full_query = terms[0] if terms else ""
        if not terms:
            ctx.deps.record_trace(
                tool_name="search_local_library",
                label="检索本地文献库",
                status="error",
                summary="检索关键词为空",
            )
            return {"query": query, "hits": [], "message": "请提供非空检索关键词"}

        with closing(ctx.deps.connect()) as db, db:
            # The full library feeds the index sync (a missing paper would be dropped from the
            # index); flagged papers are filtered out of the hits instead.
            papers, org, _col_by_id, paper_col_names, paper_col_ids = _load_library_state(db)
            flagged = flagged_paper_ids(db)
            allowed_cols = (
                _collection_descendants(org["collections"], collection_id)
                if collection_id
                else None
            )
            allowed_paper_ids = (
                {pid for pid in papers if (paper_col_ids.get(pid, set()) & allowed_cols)}
                if allowed_cols is not None
                else set(papers)
            ) - flagged

            ranked: list[tuple[int, dict[str, Any], CitedPaperCard]] = []
            data_root = ctx.deps.data_root()
            chunks_by_paper = search_indexed_chunks(
                db,
                data_root,
                papers,
                paper_col_names,
                query,
                allowed_paper_ids=allowed_paper_ids,
            )
            for pid, chunks in chunks_by_paper.items():
                paper = papers.get(pid)
                if paper is None:
                    continue
                col_names = paper_col_names.get(pid, [])
                best_score = 0
                total_score = 0
                best_chunk: dict[str, Any] | None = None
                reasons: list[str] = []

                for chunk in chunks:
                    base = score_text(chunk["text"], full_query, terms)
                    if base <= 0:
                        continue
                    weighted = base * chunk["weight"]
                    total_score += weighted
                    if chunk["kind"] not in reasons and len(reasons) < 4:
                        reasons.append(chunk["kind"])
                    # Prefer content chunks over metadata when scores tie.
                    if (
                        best_chunk is None
                        or weighted > best_score
                        or (best_chunk["kind"] == "metadata" and chunk["kind"] != "metadata")
                    ):
                        best_score = weighted
                        best_chunk = chunk

                if total_score <= 0 or best_chunk is None:
                    continue

                snip = snippet_for_terms(best_chunk["text"], terms)
                card = _to_cited_card(
                    ctx.deps.public,
                    paper,
                    col_names,
                    snippet=snip,
                    page=best_chunk.get("page"),
                    block_id=best_chunk.get("block_id"),
                )
                hit = {
                    "paper_id": pid,
                    "title": card.title,
                    "authors": paper.get("authors") or [],
                    "year": paper.get("year"),
                    "venue": paper.get("venue"),
                    "citation_key": paper.get("citation_key"),
                    "source_kind": card.source_kind,
                    "parent_paper_id": card.parent_paper_id,
                    "collection_names": col_names,
                    "score": total_score,
                    "match_reasons": reasons,
                    "snippet": snip,
                    "page": best_chunk.get("page"),
                    "block_id": best_chunk.get("block_id"),
                }
                ranked.append((total_score, hit, card))

        ranked.sort(key=lambda item: item[0], reverse=True)
        top = ranked[:bounded_limit]
        with closing(ctx.deps.connect()) as db:
            for _score, hit, card in top:
                # A paper can be in the results and still carry a caveat: 器, or marked problems.
                critique = critique_summary(db, hit["paper_id"])
                if critique:
                    hit["user_critique"] = critique
                ctx.deps.cite_paper(card)

        ctx.deps.record_trace(
            tool_name="search_local_library",
            label="检索本地文献库",
            summary=f"检索「{query.strip()}」，命中 {len(ranked)} 篇（返回前 {len(top)} 篇）",
            detail={"query": query, "collection_id": collection_id, "hit_count": len(ranked)},
        )
        return {
            "query": query,
            "total_hits": len(ranked),
            "hits": [item[1] for item in top],
        }

    @agent.tool
    def inspect_paper_detail(ctx: RunContext[AgentTurnDeps], paper_id: str) -> dict[str, Any]:
        """Inspect one local paper's metadata, child attachments, highlights, claims, and leading blocks."""
        try:
            paper = ctx.deps.get_paper(paper_id)
        except (HTTPException, KeyError) as exc:
            ctx.deps.record_trace(
                tool_name="inspect_paper_detail",
                label="查看文献详情",
                status="error",
                summary=f"未找到文献 {paper_id}",
            )
            return {"error": f"文献不存在: {paper_id}", "detail": str(exc)}

        with closing(ctx.deps.connect()) as db:
            papers, _org, _col_by_id, paper_col_names, paper_col_ids = _load_library_state(db)
            critique = critique_summary(db, paper_id)
            col_names = paper_col_names.get(paper_id, [])
            children = [
                {
                    "id": item["id"],
                    "title": item.get("title") or item.get("filename") or item["id"],
                    "source_kind": paper_media_kind(item),
                    "state": item.get("state"),
                }
                for item in papers.values()
                if item.get("parent_paper_id") == paper_id
            ]
            highlights: list[dict[str, Any]] = []
            if table_exists(db, "highlights") and table_exists(db, "material_snapshots"):
                for row in db.execute(
                    """
                    SELECT h.quote, h.comment, h.color
                    FROM highlights h
                    JOIN material_snapshots ms ON ms.id = h.snapshot_id
                    WHERE ms.material_id = ?
                    ORDER BY h.updated_at DESC
                    LIMIT 15
                    """,
                    (paper_id,),
                ).fetchall():
                    highlights.append(
                        {"quote": row["quote"], "comment": row["comment"], "color": row["color"]}
                    )
            claims: list[dict[str, Any]] = []
            if table_exists(db, "claims"):
                for row in db.execute(
                    "SELECT id, title, summary FROM claims WHERE material_id = ? ORDER BY sort_order LIMIT 12",
                    (paper_id,),
                ).fetchall():
                    claims.append(
                        {"id": row["id"], "title": row["title"], "summary": row["summary"]}
                    )

        blocks_preview: list[dict[str, Any]] = []
        data_root = ctx.deps.data_root()
        if is_web_paper(paper):
            try:
                snap = load_verified_web_snapshot(data_root, paper)
                for block in (snap.get("blocks") or [])[:15]:
                    text = block_searchable_text(block)
                    if text:
                        blocks_preview.append(
                            {
                                "id": block.get("id") or block.get("block_id"),
                                "kind": block.get("kind"),
                                "text": text[:300],
                            }
                        )
            except (WebSnapshotError, OSError, ValueError):
                pass
        else:
            for block in load_pdf_blocks_safe(data_root, paper)[:15]:
                text, page, block_id = _block_text_and_page(block)
                if text:
                    blocks_preview.append(
                        {
                            "id": block_id,
                            "type": block.get("type"),
                            "page": page,
                            "text": text[:300],
                        }
                    )

        lead_snippet = blocks_preview[0]["text"][:200] if blocks_preview else None
        card = _to_cited_card(ctx.deps.public, paper, col_names, snippet=lead_snippet)
        ctx.deps.cite_paper(card)
        ctx.deps.record_trace(
            tool_name="inspect_paper_detail",
            label="查看文献详情",
            summary=f"已读取《{card.title}》（{len(blocks_preview)} 个片段，{len(highlights)} 条标注）",
            detail={"paper_id": paper_id},
        )
        return {
            "paper": ctx.deps.public(paper),
            "user_critique": critique,
            "collection_ids": sorted(paper_col_ids.get(paper_id, set())),
            "collection_names": col_names,
            "children": children,
            "highlights": highlights,
            "claims": claims,
            "blocks_preview": blocks_preview,
        }

    @agent.tool
    def read_paper_sections(
        ctx: RunContext[AgentTurnDeps],
        paper_id: str,
        query: str = "",
        page_start: int | None = None,
        page_end: int | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search or read sections inside a specific paper (supports parsed blocks, web snapshots, and native PDF text fallback)."""
        try:
            paper = ctx.deps.get_paper(paper_id)
        except (HTTPException, KeyError) as exc:
            ctx.deps.record_trace(
                tool_name="read_paper_sections",
                label="深读单篇正文片段",
                status="error",
                summary=f"未找到文献 {paper_id}",
            )
            return {"error": f"文献不存在: {paper_id}", "detail": str(exc)}

        bounded_limit = max(1, min(int(limit), 20))
        with closing(ctx.deps.connect()) as db:
            _papers, _org, _col_by_id, paper_col_names, _paper_col_ids = _load_library_state(db)
            critique = critique_summary(db, paper_id)
            col_names = paper_col_names.get(paper_id, [])

        corpus, text_source, total_pages = _load_paper_sections_corpus(ctx.deps.data_root(), paper)
        filtered: list[tuple[int, dict[str, Any]]] = []
        for idx, item in enumerate(corpus):
            page = item.get("page")
            if page_start is not None and isinstance(page, int) and page < page_start:
                continue
            if page_end is not None and isinstance(page, int) and page > page_end:
                continue
            filtered.append((idx, item))

        terms = tokenize_query(query)
        full_query = terms[0] if terms else ""
        matched_sections: list[dict[str, Any]] = []
        matched_total = 0

        if terms:
            scored: list[tuple[int, int, dict[str, Any]]] = []
            for idx, item in filtered:
                sc = score_text(item["text"], full_query, terms)
                if sc > 0:
                    scored.append((sc, idx, item))
            matched_total = len(scored)
            scored.sort(key=lambda row: (-row[0], row[1]))
            for sc, _idx, item in scored[:bounded_limit]:
                raw_text = item["text"]
                excerpt = (
                    snippet_for_terms(raw_text, terms, max_len=900)
                    if len(raw_text) > 900
                    else raw_text
                )
                matched_sections.append(
                    {
                        "id": item["id"],
                        "type": item["type"],
                        "page": item["page"],
                        "score": sc,
                        "text": excerpt,
                    }
                )
        else:
            matched_total = len(filtered)
            for _idx, item in filtered[:bounded_limit]:
                matched_sections.append(
                    {
                        "id": item["id"],
                        "type": item["type"],
                        "page": item["page"],
                        "text": item["text"][:900],
                    }
                )

        lead_snippet = matched_sections[0]["text"][:200] if matched_sections else None
        lead_page = matched_sections[0].get("page") if matched_sections else None
        lead_block = matched_sections[0].get("id") if matched_sections else None
        card = _to_cited_card(
            ctx.deps.public,
            paper,
            col_names,
            snippet=lead_snippet,
            page=lead_page if isinstance(lead_page, int) else None,
            block_id=lead_block if isinstance(lead_block, str) else None,
        )
        ctx.deps.cite_paper(card)
        scope_desc = f"「{query.strip()}」" if query.strip() else "顺序片段"
        if page_start is not None or page_end is not None:
            scope_desc += f"（p.{page_start or 1}-{page_end or total_pages or '末'}）"
        ctx.deps.record_trace(
            tool_name="read_paper_sections",
            label="深读单篇正文片段",
            summary=f"在《{card.title}》检索{scope_desc}，命中 {matched_total} 处（返回 {len(matched_sections)} 处，来源：{text_source}）",
            detail={
                "paper_id": paper_id,
                "query": query,
                "page_start": page_start,
                "page_end": page_end,
                "text_source": text_source,
                "matched_total": matched_total,
            },
        )
        return {
            "paper_id": paper_id,
            "title": card.title,
            "user_critique": critique,
            "text_source": text_source,
            "total_sections": len(corpus),
            "total_pages": total_pages,
            "matched_total": matched_total,
            "sections": matched_sections,
        }

    @agent.tool
    def compare_local_papers(
        ctx: RunContext[AgentTurnDeps],
        paper_ids: list[str],
        focus: str = "",
    ) -> dict[str, Any]:
        """Build a chronological cross-paper comparison matrix grounded in frameworks, claims, highlights, and abstracts."""
        try:
            with closing(ctx.deps.connect()) as db:
                papers, _org, _col_by_id, paper_col_names, _paper_col_ids = _load_library_state(db)
                matrix = build_comparison_matrix(
                    db,
                    ctx.deps.data_root(),
                    paper_ids,
                    focus=focus,
                )
                critiques = {pid: critique_summary(db, pid) for pid in paper_ids}
        except MultiPaperComparisonError as exc:
            msg = str(exc)
            ctx.deps.record_trace(
                tool_name="compare_local_papers",
                label="跨文献对比矩阵",
                status="error",
                summary=msg,
            )
            return {"error": msg}

        for row in matrix.get("rows") or []:
            pid = str(row["paper_id"])
            row["user_critique"] = critiques.get(pid)
            paper = papers.get(pid)
            if paper is not None:
                claims_summary = str(
                    (row.get("cells") or {}).get("claims_evidence", {}).get("summary") or ""
                )
                ctx.deps.cite_paper(
                    _to_cited_card(
                        ctx.deps.public,
                        paper,
                        paper_col_names.get(pid, []),
                        snippet=claims_summary[:180] or None,
                    )
                )

        ctx.deps.record_trace(
            tool_name="compare_local_papers",
            label="跨文献对比矩阵",
            summary=f"已按年份生成 {len(matrix['paper_ids'])} 篇文献的对比矩阵",
            detail={"paper_ids": matrix["paper_ids"], "focus": focus},
        )
        return matrix

    @agent.tool
    def propose_create_collection(
        ctx: RunContext[AgentTurnDeps],
        name: str,
        parent_collection_id: str | None = None,
        paper_ids_to_add: list[str] | None = None,
    ) -> dict[str, Any]:
        """Propose creating a new local collection (and optionally adding existing papers to it) for user confirmation."""
        try:
            cleaned = " ".join(name.strip().split())
            if not cleaned or len(cleaned) > 80:
                raise ValueError("分类名称不能为空且不超过 80 个字符")

            paper_ids = list(dict.fromkeys(paper_ids_to_add or []))
            with closing(ctx.deps.connect()) as db:
                papers, org, col_by_id, _pnames, _pids = _load_library_state(db)
                if parent_collection_id is not None:
                    _local_collection_row(db, parent_collection_id)
                _validate_collection_name(db, "local:preview", cleaned, parent_collection_id)
                missing = [pid for pid in paper_ids if pid not in papers]
                if missing:
                    raise ValueError(f"以下文献不存在: {', '.join(missing)}")
        except ValueError as exc:
            return _proposal_error(ctx, "propose_create_collection", "生成新建分类建议", exc)

        parent_name = (
            col_by_id[parent_collection_id]["name"]
            if parent_collection_id and parent_collection_id in col_by_id
            else None
        )
        paper_previews = [
            {
                "id": pid,
                "title": papers[pid].get("title") or papers[pid].get("filename") or pid,
            }
            for pid in paper_ids
        ]
        summary_parts = [f"新建我的分类「{cleaned}」"]
        if parent_name:
            summary_parts[0] = f"在「{parent_name}」下新建子分类「{cleaned}」"
        if paper_previews:
            summary_parts.append(f"并放入 {len(paper_previews)} 篇文献")

        proposal = ctx.deps.create_proposal(
            action_type="create_collection",
            title=f"新建分类：{cleaned}",
            summary="，".join(summary_parts),
            payload={
                "base_version": org["version"],
                "name": cleaned,
                "parent_collection_id": parent_collection_id,
                "parent_collection_name": parent_name,
                "paper_ids_to_add": paper_ids,
                "paper_previews": paper_previews,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_create_collection",
            label="生成新建分类建议",
            summary=proposal.summary,
            detail={"proposal_id": proposal.proposal_id},
        )
        return proposal.model_dump()

    @agent.tool
    def propose_organize_papers(
        ctx: RunContext[AgentTurnDeps],
        assignments: list[PaperCollectionAssignment],
        mode: Literal["add", "replace"] = "add",
    ) -> dict[str, Any]:
        """Propose adding or replacing local collections for one or more papers; waits for user confirmation."""
        try:
            if not assignments or len(assignments) > 40:
                raise ValueError("每次整理建议需包含 1 到 40 篇文献")

            normalized_items: list[dict[str, Any]] = []
            with closing(ctx.deps.connect()) as db:
                papers, org, col_by_id, _pnames, _pids = _load_library_state(db)
                for item in assignments:
                    paper = papers.get(item.paper_id)
                    if paper is None:
                        raise ValueError(f"文献不存在: {item.paper_id}")
                    col_ids = list(dict.fromkeys(item.collection_ids))
                    for cid in col_ids:
                        _local_collection_row(db, cid)
                    normalized_items.append(
                        {
                            "paper_id": item.paper_id,
                            "paper_title": paper.get("title")
                            or paper.get("filename")
                            or item.paper_id,
                            "collection_ids": col_ids,
                            "collection_names": [col_by_id[cid]["name"] for cid in col_ids],
                        }
                    )
        except ValueError as exc:
            return _proposal_error(ctx, "propose_organize_papers", "生成分类整理建议", exc)

        action_word = "加入" if mode == "add" else "重置并设为"
        proposal = ctx.deps.create_proposal(
            action_type="organize_papers",
            title=f"整理文献分类（{len(normalized_items)} 篇）",
            summary=f"将 {len(normalized_items)} 篇文献{action_word}指定「我的分类」",
            payload={
                "base_version": org["version"],
                "mode": mode,
                "assignments": normalized_items,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_organize_papers",
            label="生成分类整理建议",
            summary=proposal.summary,
            detail={"proposal_id": proposal.proposal_id, "count": len(normalized_items)},
        )
        return proposal.model_dump()

    @agent.tool
    def propose_attach_papers(
        ctx: RunContext[AgentTurnDeps],
        target_parent_id: str,
        child_paper_ids: list[str],
    ) -> dict[str, Any]:
        """Propose attaching duplicate/version materials as children under a Zotero-style parent item."""
        try:
            dedup_children = list(dict.fromkeys(child_paper_ids))
            if not dedup_children or len(dedup_children) > 20:
                raise ValueError("挂载建议需包含 1 到 20 篇子文献")

            with closing(ctx.deps.connect()) as db:
                papers, _org, _col_by_id, _pnames, _pids = _load_library_state(db)
                target = papers.get(target_parent_id)
                if target is None:
                    raise ValueError(f"目标主体文献不存在: {target_parent_id}")
                resolved_parent_id = str(target.get("parent_paper_id") or target["id"])
                resolved_parent = papers.get(resolved_parent_id)
                if resolved_parent is None:
                    raise ValueError("目标主体文献无效")
                if resolved_parent_id in dedup_children:
                    raise ValueError("不能将文献挂载到自身")
                children_info: list[dict[str, str]] = []
                for cid in dedup_children:
                    child = papers.get(cid)
                    if child is None:
                        raise ValueError(f"待挂载文献不存在: {cid}")
                    children_info.append(
                        {
                            "id": cid,
                            "title": str(child.get("title") or child.get("filename") or cid),
                        }
                    )
        except ValueError as exc:
            return _proposal_error(ctx, "propose_attach_papers", "生成合并挂载建议", exc)

        parent_title = str(
            resolved_parent.get("title") or resolved_parent.get("filename") or resolved_parent_id
        )
        proposal = ctx.deps.create_proposal(
            action_type="attach_papers",
            title=f"合并挂载到《{parent_title}》",
            summary=f"将 {len(children_info)} 份素材作为子附件挂载到主文献《{parent_title}》下",
            payload={
                "target_parent_id": resolved_parent_id,
                "target_parent_title": parent_title,
                "child_papers": children_info,
            },
        )
        ctx.deps.record_trace(
            tool_name="propose_attach_papers",
            label="生成合并挂载建议",
            summary=proposal.summary,
            detail={"proposal_id": proposal.proposal_id},
        )
        return proposal.model_dump()


def execute_library_proposal(
    deps: AgentTurnDeps, proposal: ActionProposal
) -> ProposalExecutionResult:
    """Execute a confirmed library_core ActionProposal."""
    payload = proposal.payload
    if proposal.action_type == "create_collection":
        name = " ".join(str(payload.get("name") or "").strip().split())
        parent_id = payload.get("parent_collection_id")
        paper_ids = [str(pid) for pid in (payload.get("paper_ids_to_add") or [])]
        new_id = "local:" + uuid.uuid4().hex
        with closing(deps.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if parent_id is not None:
                _local_collection_row(db, str(parent_id))
            _validate_local_parent(db, new_id, parent_id)
            _validate_collection_name(db, new_id, name, parent_id)
            db.execute(
                "INSERT INTO collections VALUES (?, ?, ?, 'local', NULL)",
                (new_id, name, parent_id),
            )
            for pid in paper_ids:
                if not db.execute("SELECT 1 FROM papers WHERE id = ?", (pid,)).fetchone():
                    raise HTTPException(404, f"文献不存在: {pid}")
                db.execute(
                    "INSERT OR IGNORE INTO local_memberships VALUES (?, ?)",
                    (pid, new_id),
                )
            bump_version(db)
        updated = proposal.model_copy(
            update={
                "status": "executed",
                "result": {"collection_id": new_id, "added_paper_ids": paper_ids},
            }
        )
        return ProposalExecutionResult(proposal=updated, organization_changed=True)

    if proposal.action_type == "organize_papers":
        mode = payload.get("mode", "add")
        assignments = payload.get("assignments") or []
        updated_papers: list[str] = []
        with closing(deps.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for item in assignments:
                pid = str(item["paper_id"])
                if not db.execute("SELECT 1 FROM papers WHERE id = ?", (pid,)).fetchone():
                    raise HTTPException(404, f"文献不存在: {pid}")
                cids = list(dict.fromkeys(str(cid) for cid in (item.get("collection_ids") or [])))
                for cid in cids:
                    _local_collection_row(db, cid)
                if mode == "replace":
                    db.execute("DELETE FROM local_memberships WHERE paper_id = ?", (pid,))
                db.executemany(
                    "INSERT OR IGNORE INTO local_memberships VALUES (?, ?)",
                    [(pid, cid) for cid in cids],
                )
                updated_papers.append(pid)
            bump_version(db)
        updated = proposal.model_copy(
            update={"status": "executed", "result": {"updated_paper_ids": updated_papers}}
        )
        return ProposalExecutionResult(proposal=updated, organization_changed=True)

    if proposal.action_type == "attach_papers":
        target_parent_id = str(payload["target_parent_id"])
        attached_ids: list[str] = []
        # attach_paper_to_parent opens its own BEGIN IMMEDIATE transaction; never nest inside another tx.
        for child in payload.get("child_papers") or []:
            child_id = str(child["id"])
            attach_paper_to_parent(
                connect=deps.connect,
                paper_id=child_id,
                target_parent_id=target_parent_id,
            )
            attached_ids.append(child_id)
        updated = proposal.model_copy(
            update={
                "status": "executed",
                "result": {
                    "target_parent_id": target_parent_id,
                    "attached_paper_ids": attached_ids,
                },
            }
        )
        return ProposalExecutionResult(
            proposal=updated,
            organization_changed=True,
            papers_changed=True,
        )

    raise ValueError(f"不支持的文献库操作类型: {proposal.action_type}")


LIBRARY_CORE_PACK = AgentSkillPack(
    pack_id="library_core",
    title="本地文献库检索与分类整理",
    description="支持全库文本/解析块/网页快照/高亮/主张检索、文献细览，以及可确认的新建分类、批量整理、Zotero 风格挂载合并。",
    tool_names=(
        "list_library_overview",
        "search_local_library",
        "inspect_paper_detail",
        "read_paper_sections",
        "compare_local_papers",
        "propose_create_collection",
        "propose_organize_papers",
        "propose_attach_papers",
    ),
    action_types=("create_collection", "organize_papers", "attach_papers"),
    register_tools=_register_library_tools,
    execute_proposal=execute_library_proposal,
)
