"""Live scholarly discovery (arXiv Atom + OpenAlex) and SSRF-guarded URL import skill pack."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from xuntu.agent.registry import (
    ActionProposal,
    AgentSkillPack,
    AgentTurnDeps,
    ExternalPaperCard,
    ProposalExecutionResult,
)
from xuntu.core.paper_types import paper_origin_url
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.scholarly_sources import (
    _collapse_ws,
    _extract_arxiv_id,
    _strip_arxiv_version,
    parse_arxiv_atom,
    reconstruct_openalex_abstract,
)
from xuntu.parsing.web_snapshot import (
    SSRFBlockedError,
    WebSnapshotError,
    validate_public_url,
)
from xuntu.reader.web_reader import find_duplicate_web_papers, normalize_exact_url

ARXIV_API_URL = "https://export.arxiv.org/api/query"
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
ARXIV_MIN_INTERVAL_SECONDS = 3.0
HTTP_TIMEOUT_SECONDS = 18.0
USER_AGENT = "Xuntu-PI-Agent/1.0 (https://github.com/xuntu)"

_ARXIV_PREFIX_RE = re.compile(r"\b(?:all|ti|au|abs|cat|co|jr|rn|id):")

_ARXIV_RATE_LOCK = threading.Lock()
_LAST_ARXIV_SLOT = 0.0


class ImportUrlItem(BaseModel):
    """Validated public URL entry in an import_web_urls confirmation proposal."""

    url: str = Field(
        description="Public HTTP(S) URL (arXiv links automatically prioritize PDF download with co-located companion HTML)"
    )
    title: str = Field(default="", description="Optional title hint shown before capture finishes")
    archive_images: bool = Field(
        default=True,
        description="Whether to download and archive referenced figures offline",
    )


def _format_arxiv_query(query: str) -> str:
    cleaned = _collapse_ws(query)
    if not cleaned:
        return ""
    if _ARXIV_PREFIX_RE.search(cleaned):
        return cleaned
    terms = [tok.strip('"') for tok in cleaned.split() if tok.strip('"')]
    if not terms:
        return ""
    return " AND ".join(f"all:{term}" for term in terms[:10])


def parse_openalex_works(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse OpenAlex /works JSON payload into uniform ExternalPaperCard dicts."""
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return []

    works: list[dict[str, Any]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or "").strip()
        external_id = raw_id.rsplit("/", 1)[-1] or raw_id
        title = _collapse_ws(str(item.get("display_name") or item.get("title") or ""))
        if not external_id or not title:
            continue

        authors: list[str] = []
        for authorship in item.get("authorships") or []:
            if not isinstance(authorship, dict):
                continue
            author_obj = authorship.get("author") or {}
            name = _collapse_ws(str(author_obj.get("display_name") or ""))
            if name and name not in authors:
                authors.append(name)
            if len(authors) >= 12:
                break

        pub_date = item.get("publication_date") or (
            str(item["publication_year"]) if item.get("publication_year") is not None else None
        )
        primary_loc = item.get("primary_location") or {}
        source_obj = primary_loc.get("source") or {}
        venue = _collapse_ws(str(source_obj.get("display_name") or "")) or None

        open_access = item.get("open_access") or {}
        landing_url = (
            primary_loc.get("landing_page_url")
            or open_access.get("oa_url")
            or item.get("doi")
            or raw_id
        )
        pdf_url = primary_loc.get("pdf_url") or open_access.get("oa_url")
        if isinstance(landing_url, str) and landing_url.startswith("http://arxiv.org/"):
            landing_url = landing_url.replace("http://", "https://", 1)

        arxiv_id: str | None = None
        ids_map = item.get("ids") or {}
        for candidate in (
            ids_map.get("arxiv"),
            landing_url,
            pdf_url,
            open_access.get("oa_url"),
        ):
            if isinstance(candidate, str):
                arxiv_id = _extract_arxiv_id(candidate)
                if arxiv_id:
                    break
        html_url = f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None

        doi_raw = item.get("doi")
        doi = (
            str(doi_raw).replace("https://doi.org/", "").strip()
            if isinstance(doi_raw, str) and doi_raw.strip()
            else None
        )

        cited_raw = item.get("cited_by_count")
        cited_by_count = cited_raw if type(cited_raw) is int else None
        abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index"))

        works.append(
            {
                "source": "openalex",
                "external_id": external_id,
                "title": title,
                "authors": authors,
                "published": str(pub_date) if pub_date else None,
                "venue": venue,
                "abstract": abstract,
                "landing_url": str(landing_url) if landing_url else None,
                "html_url": html_url,
                "pdf_url": str(pdf_url) if pdf_url else None,
                "doi": doi,
                "cited_by_count": cited_by_count,
            }
        )
    return works


def _local_library_index(
    deps: AgentTurnDeps,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    url_to_id: dict[str, str] = {}
    arxiv_to_id: dict[str, str] = {}
    title_to_id: dict[str, str] = {}
    with closing(deps.connect()) as db:
        if not table_exists(db, "papers"):
            return url_to_id, arxiv_to_id, title_to_id
        for row in db.execute("SELECT id, payload FROM papers"):
            paper = json.loads(row["payload"])
            pid = str(paper["id"])
            raw_aid = str(paper.get("arxiv_id") or "").strip()
            if raw_aid:
                direct_aid = _extract_arxiv_id(raw_aid) or raw_aid
                arxiv_to_id.setdefault(_strip_arxiv_version(direct_aid), pid)
            src_url = paper_origin_url(paper)
            if src_url:
                url_to_id.setdefault(normalize_exact_url(src_url), pid)
                aid = _extract_arxiv_id(src_url)
                if aid:
                    arxiv_to_id.setdefault(_strip_arxiv_version(aid), pid)
            title = _collapse_ws(str(paper.get("title") or "")).lower()
            if title:
                title_to_id.setdefault(title, pid)
    return url_to_id, arxiv_to_id, title_to_id


def _annotate_in_library(
    deps: AgentTurnDeps, raw_works: list[dict[str, Any]]
) -> list[ExternalPaperCard]:
    url_to_id, arxiv_to_id, title_to_id = _local_library_index(deps)
    cards: list[ExternalPaperCard] = []
    for work in raw_works:
        matched_id: str | None = None
        for candidate_url in (work.get("html_url"), work.get("landing_url"), work.get("pdf_url")):
            if isinstance(candidate_url, str) and candidate_url:
                matched_id = url_to_id.get(normalize_exact_url(candidate_url))
                if matched_id:
                    break
                aid = _extract_arxiv_id(candidate_url)
                if aid:
                    matched_id = arxiv_to_id.get(_strip_arxiv_version(aid))
                    if matched_id:
                        break
        if matched_id is None and work.get("source") == "arxiv":
            matched_id = arxiv_to_id.get(_strip_arxiv_version(work["external_id"]))
        if matched_id is None:
            matched_id = title_to_id.get(_collapse_ws(work.get("title")).lower())

        cards.append(
            ExternalPaperCard(
                **work,
                already_in_library=matched_id is not None,
                library_paper_id=matched_id,
            )
        )
    return cards


def _reserve_arxiv_delay() -> float:
    """Thread-safe reservation of arXiv's polite 3-second request interval across event loops."""
    global _LAST_ARXIV_SLOT
    with _ARXIV_RATE_LOCK:
        now = time.monotonic()
        target = max(now, _LAST_ARXIV_SLOT + ARXIV_MIN_INTERVAL_SECONDS)
        delay = max(0.0, target - now)
        _LAST_ARXIV_SLOT = target
        return delay


def _http_get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def _register_discovery_tools(agent: Agent[AgentTurnDeps, str]) -> None:
    @agent.tool
    async def search_arxiv(
        ctx: RunContext[AgentTurnDeps],
        query: str,
        max_results: int = 8,
        sort_by: Literal["relevance", "submittedDate", "lastUpdatedDate"] = "relevance",
    ) -> dict[str, Any]:
        """Search arXiv preprints live (returns title, authors, abstract, arXiv HTML URL, and library status)."""
        formatted = _format_arxiv_query(query)
        if not formatted:
            ctx.deps.record_trace(
                tool_name="search_arxiv",
                label="检索 arXiv",
                status="error",
                summary="arXiv 检索关键词为空",
            )
            return {"query": query, "papers": [], "error": "请提供有效的检索关键词"}

        bounded = max(1, min(max_results, 15))
        params = urllib.parse.urlencode(
            {
                "search_query": formatted,
                "start": 0,
                "max_results": bounded,
                "sortBy": sort_by,
                "sortOrder": "descending",
            }
        )
        url = f"{ARXIV_API_URL}?{params}"

        delay = _reserve_arxiv_delay()
        if delay > 0:
            await asyncio.sleep(delay)

        try:
            xml_text = await asyncio.to_thread(_http_get_text, url)
            parsed = parse_arxiv_atom(xml_text)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            ctx.deps.record_trace(
                tool_name="search_arxiv",
                label="检索 arXiv",
                status="error",
                summary=f"arXiv 检索失败: {exc}",
                detail={"query": formatted},
            )
            return {"query": query, "papers": [], "error": f"arXiv 请求失败: {exc}"}

        cards = _annotate_in_library(ctx.deps, parsed)
        for card in cards:
            ctx.deps.add_external(card)

        ctx.deps.record_trace(
            tool_name="search_arxiv",
            label="检索 arXiv",
            summary=f"检索「{query.strip()}」，返回 {len(cards)} 篇预印本",
            detail={"query": formatted, "count": len(cards)},
        )
        return {
            "query": query,
            "search_query": formatted,
            "count": len(cards),
            "papers": [card.model_dump() for card in cards],
        }

    @agent.tool
    async def search_openalex(
        ctx: RunContext[AgentTurnDeps],
        query: str,
        from_year: int | None = None,
        min_citations: int | None = None,
        max_results: int = 8,
    ) -> dict[str, Any]:
        """Search OpenAlex scholarly works with optional year and citation filters."""
        cleaned = _collapse_ws(query)
        if not cleaned:
            ctx.deps.record_trace(
                tool_name="search_openalex",
                label="检索 OpenAlex",
                status="error",
                summary="OpenAlex 检索关键词为空",
            )
            return {"query": query, "papers": [], "error": "请提供有效的检索关键词"}

        bounded = max(1, min(max_results, 15))
        query_params: dict[str, Any] = {
            "search": cleaned,
            "per-page": bounded,
        }
        filters: list[str] = []
        if from_year is not None and 1900 <= from_year <= 2100:
            filters.append(f"publication_year:>={from_year}")
        if min_citations is not None and min_citations >= 0:
            filters.append(f"cited_by_count:>={min_citations}")
        if filters:
            query_params["filter"] = ",".join(filters)

        url = f"{OPENALEX_WORKS_URL}?{urllib.parse.urlencode(query_params)}"
        try:
            raw_json = await asyncio.to_thread(_http_get_text, url)
            payload = json.loads(raw_json)
            parsed = parse_openalex_works(payload)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            ctx.deps.record_trace(
                tool_name="search_openalex",
                label="检索 OpenAlex",
                status="error",
                summary=f"OpenAlex 检索失败: {exc}",
                detail={"query": cleaned},
            )
            return {"query": query, "papers": [], "error": f"OpenAlex 请求失败: {exc}"}

        cards = _annotate_in_library(ctx.deps, parsed)
        for card in cards:
            ctx.deps.add_external(card)

        ctx.deps.record_trace(
            tool_name="search_openalex",
            label="检索 OpenAlex",
            summary=f"检索「{cleaned}」，返回 {len(cards)} 篇学术文献",
            detail={"query": cleaned, "count": len(cards), "filters": filters},
        )
        return {
            "query": query,
            "count": len(cards),
            "papers": [card.model_dump() for card in cards],
        }

    @agent.tool
    def propose_import_web_urls(
        ctx: RunContext[AgentTurnDeps],
        items: list[ImportUrlItem],
    ) -> dict[str, Any]:
        """Validate public URLs (including arXiv HTML) against SSRF rules and propose queuing web import jobs."""
        try:
            if not items or len(items) > 8:
                raise ValueError("每次抓取建议需包含 1 到 8 个公开网页链接")

            normalized_items: list[dict[str, Any]] = []
            seen_urls: set[str] = set()
            for item in items:
                validated_url = validate_public_url(item.url)
                canonical_key = normalize_exact_url(validated_url)
                if canonical_key in seen_urls:
                    continue
                seen_urls.add(canonical_key)
                duplicates = find_duplicate_web_papers(ctx.deps.connect, validated_url)
                normalized_items.append(
                    {
                        "url": validated_url,
                        "title": _collapse_ws(item.title),
                        "archive_images": bool(item.archive_images),
                        "duplicate_papers": [
                            {
                                "id": dup["id"],
                                "title": dup.get("title") or paper_origin_url(dup) or dup["id"],
                            }
                            for dup in duplicates
                        ],
                    }
                )
        except (ValueError, SSRFBlockedError, WebSnapshotError) as exc:
            msg = str(exc)
            ctx.deps.record_trace(
                tool_name="propose_import_web_urls",
                label="生成网页抓取建议",
                status="error",
                summary=msg,
            )
            return {"error": msg, "proposal": None}

        dup_count = sum(1 for item in normalized_items if item["duplicate_papers"])
        summary = f"向独立后台队列提交 {len(normalized_items)} 个文献抓取任务（arXiv 自动优先 PDF 并同目录同步 HTML）"
        if dup_count:
            summary += f"（其中 {dup_count} 个链接在库中已有相似条目）"

        proposal = ctx.deps.create_proposal(
            action_type="import_web_urls",
            title=f"抓取并入库网页（{len(normalized_items)} 篇）",
            summary=summary,
            payload={"items": normalized_items},
        )
        ctx.deps.record_trace(
            tool_name="propose_import_web_urls",
            label="生成网页抓取建议",
            summary=summary,
            detail={"proposal_id": proposal.proposal_id, "count": len(normalized_items)},
        )
        return proposal.model_dump()


def execute_discovery_proposal(
    deps: AgentTurnDeps, proposal: ActionProposal
) -> ProposalExecutionResult:
    """Execute a confirmed literature_discovery ActionProposal."""
    if proposal.action_type != "import_web_urls":
        raise ValueError(f"不支持的检索抓取操作类型: {proposal.action_type}")
    if deps.web_importer is None:
        raise RuntimeError("网页抓取任务调度器未就绪")

    jobs: list[dict[str, Any]] = []
    for item in proposal.payload.get("items") or []:
        job = deps.web_importer.submit(
            url=str(item["url"]),
            title=str(item.get("title") or ""),
            archive_images=bool(item.get("archive_images", True)),
        )
        jobs.append(job)

    updated = proposal.model_copy(
        update={
            "status": "executed",
            "result": {"queued_job_ids": [job["job_id"] for job in jobs]},
        }
    )
    return ProposalExecutionResult(proposal=updated, web_jobs=jobs)


LITERATURE_DISCOVERY_PACK = AgentSkillPack(
    pack_id="literature_discovery",
    title="外部学术检索与网页入库",
    description="支持 arXiv Atom（遵循 3 秒 polite interval）与 OpenAlex 实时文献检索，以及经 SSRF 校验的网页/arXiv HTML 抓取入库建议。",
    tool_names=("search_arxiv", "search_openalex", "propose_import_web_urls"),
    action_types=("import_web_urls",),
    register_tools=_register_discovery_tools,
    execute_proposal=execute_discovery_proposal,
)
