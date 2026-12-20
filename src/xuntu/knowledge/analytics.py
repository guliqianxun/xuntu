"""Cross-library analytics overview: totals, reading funnel, library health, and insights."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query

from xuntu.core.paper_types import paper_media_kind
from xuntu.knowledge.footprints import build_footprints, read_library
from xuntu.library.custom_fields import paper_tags, project_papers
from xuntu.library.paper_critique import flagged_paper_ids
from xuntu.library.paper_hierarchy import table_exists


def is_incomplete_paper_metadata(paper: dict[str, Any]) -> bool:
    """Return True when a paper lacks author, publication year, or DOI/arXiv identifier (for PDFs)."""
    has_author = bool(
        str(paper.get("author") or "").strip()
        or any(str(author).strip() for author in (paper.get("authors") or []))
    )
    has_year = bool(str(paper.get("year") or "").strip())
    media_kind = paper_media_kind(paper)
    if media_kind == "web":
        return not (has_author and has_year)
    has_ident = bool(
        str(paper.get("doi") or "").strip() or str(paper.get("arxiv_id") or "").strip()
    )
    return not (has_author and has_year and has_ident)


def _extract_text(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("text") or "").strip()
    if raw is None:
        return ""
    return str(raw).strip()


def _extract_guide_insights(
    *,
    paper_id: str,
    paper_title: str,
    year: str | None,
    guide: dict[str, Any],
    open_questions: list[dict[str, Any]],
    boundaries_and_premises: list[dict[str, Any]],
    key_terms: list[dict[str, Any]],
) -> None:
    framework_checks = guide.get("frameworkChecks")
    if isinstance(framework_checks, dict):
        tests_val = _extract_text(framework_checks.get("tests"))
        if tests_val:
            open_questions.append(
                {
                    "id": f"fc:tests:{paper_id}",
                    "paper_id": paper_id,
                    "paper_title": paper_title,
                    "year": year,
                    "kind": "test",
                    "text": tests_val,
                }
            )
        for check_key, kind_label in (("boundaries", "boundary"), ("premises", "premise")):
            raw_check = framework_checks.get(check_key)
            val = _extract_text(raw_check)
            if val:
                is_q = isinstance(raw_check, dict) and raw_check.get("attribution") == "question"
                target_list = open_questions if is_q else boundaries_and_premises
                target_list.append(
                    {
                        "id": f"fc:{check_key}:{paper_id}",
                        "paper_id": paper_id,
                        "paper_title": paper_title,
                        "year": year,
                        "kind": "question" if is_q else kind_label,
                        "text": val,
                    }
                )

    for idx, claim in enumerate(guide.get("claims") or []):
        if not isinstance(claim, dict):
            continue
        question = str(claim.get("question") or "").strip()
        if question:
            claim_id = str(claim.get("id") or idx)
            open_questions.append(
                {
                    "id": f"claim:{paper_id}:{claim_id}",
                    "paper_id": paper_id,
                    "paper_title": paper_title,
                    "year": year,
                    "kind": "claim_question",
                    "text": question,
                }
            )

    for idx, note in enumerate(guide.get("argumentNotes") or []):
        if not isinstance(note, dict):
            continue
        kind = str(note.get("kind") or "")
        text = str(note.get("text") or "").strip()
        if not text:
            continue
        note_id = str(note.get("id") or idx)
        if kind == "tests":
            open_questions.append(
                {
                    "id": f"note:{paper_id}:{note_id}",
                    "paper_id": paper_id,
                    "paper_title": paper_title,
                    "year": year,
                    "kind": "test",
                    "text": text,
                }
            )
        elif kind in ("boundaries", "premises"):
            boundaries_and_premises.append(
                {
                    "id": f"note:{paper_id}:{note_id}",
                    "paper_id": paper_id,
                    "paper_title": paper_title,
                    "year": year,
                    "kind": "boundary" if kind == "boundaries" else "premise",
                    "text": text,
                }
            )

    for idx, item in enumerate(guide.get("inbox") or []):
        if not isinstance(item, dict):
            continue
        item_kind = str(item.get("kind") or "")
        title = str(item.get("title") or "").strip()
        body = str(item.get("body") or "").strip()
        label = (
            f"{title}：{body}".strip("：") if title and body and title != body else (title or body)
        )
        if not label:
            continue
        item_id = str(item.get("id") or idx)
        if item_kind == "question" or item.get("attribution") == "question":
            open_questions.append(
                {
                    "id": f"inbox:{paper_id}:{item_id}",
                    "paper_id": paper_id,
                    "paper_title": paper_title,
                    "year": year,
                    "kind": "question",
                    "text": label,
                }
            )
        elif item_kind == "term":
            key_terms.append(
                {
                    "id": f"term:{paper_id}:{item_id}",
                    "paper_id": paper_id,
                    "paper_title": paper_title,
                    "term": title or label,
                    "text": body,
                }
            )


def build_analytics_overview(
    *,
    data_root: Path,
    db: sqlite3.Connection,
) -> dict[str, Any]:
    """Aggregate library statistics, reading funnel, health issues, and insights in one pass."""
    papers_by_id: dict[str, dict[str, Any]] = {}
    if table_exists(db, "papers"):
        for row in db.execute("SELECT id, payload FROM papers"):
            try:
                payload = json.loads(row["payload"])
            except ValueError:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("id"), str):
                papers_by_id[payload["id"]] = payload

    # Given a problem grade: still counted in totals, kept out of cross-paper insights.
    flagged = flagged_paper_ids(db)

    top_level_papers: list[dict[str, Any]] = []
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for paper in papers_by_id.values():
        parent_id = paper.get("parent_paper_id")
        if (
            isinstance(parent_id, str)
            and parent_id
            and parent_id != paper["id"]
            and parent_id in papers_by_id
        ):
            children_by_parent.setdefault(parent_id, []).append(paper)
        else:
            top_level_papers.append(paper)

    # Memberships inside user's local collections
    locally_filed_ids: set[str] = set()
    if table_exists(db, "local_memberships"):
        for row in db.execute("SELECT DISTINCT paper_id FROM local_memberships"):
            locally_filed_ids.add(str(row["paper_id"]))

    # Highlights count per material_id via material_snapshots
    highlights_by_paper: dict[str, int] = {}
    total_highlights = 0
    if table_exists(db, "highlights") and table_exists(db, "material_snapshots"):
        for row in db.execute(
            """
            SELECT ms.material_id AS paper_id, COUNT(*) AS cnt
            FROM highlights h
            JOIN material_snapshots ms ON ms.id = h.snapshot_id
            GROUP BY ms.material_id
            """
        ):
            cnt = int(row["cnt"] or 0)
            highlights_by_paper[str(row["paper_id"])] = cnt
            total_highlights += cnt

    # Atomic notes (non-archived) count & question notes
    atomic_by_paper: dict[str, int] = {}
    total_atomic_notes = 0
    atomic_questions_seen: set[tuple[str, str]] = set()
    open_questions: list[dict[str, Any]] = []
    boundaries_and_premises: list[dict[str, Any]] = []
    key_terms: list[dict[str, Any]] = []

    if table_exists(db, "atomic_units"):
        for row in db.execute(
            """
            SELECT id, material_id, unit_kind, epistemic_status, review_state, title, body_json
            FROM atomic_units
            WHERE review_state != 'archived'
            """
        ):
            pid = str(row["material_id"])
            atomic_by_paper[pid] = atomic_by_paper.get(pid, 0) + 1
            total_atomic_notes += 1
            if row["epistemic_status"] == "question" or row["unit_kind"] == "question":
                uid = str(row["id"])
                # inbox:* questions are extracted cleanly with full context from material_overviews
                if not uid.startswith("inbox:") and pid in papers_by_id and pid not in flagged:
                    p = papers_by_id[pid]
                    text = str(row["title"] or "").strip()
                    if not text and row["body_json"]:
                        try:
                            body = json.loads(row["body_json"])
                            text = str(body.get("body") or body.get("text") or "").strip()
                        except ValueError:
                            text = ""
                    if text:
                        atomic_questions_seen.add((pid, text))
                        open_questions.append(
                            {
                                "id": f"atomic:{pid}:{uid}",
                                "paper_id": pid,
                                "paper_title": str(p.get("title") or pid),
                                "year": p.get("year"),
                                "kind": "question",
                                "text": text,
                            }
                        )

    # Reading guides (non-example)
    synthesized_papers: set[str] = set()
    if table_exists(db, "material_overviews"):
        for row in db.execute(
            """
            SELECT material_id, example, guide_json
            FROM material_overviews
            WHERE COALESCE(example, 0) = 0
            ORDER BY updated_at DESC
            """
        ):
            pid = str(row["material_id"])
            overview_paper = papers_by_id.get(pid)
            if overview_paper is None:
                continue
            try:
                guide = json.loads(row["guide_json"])
            except ValueError:
                continue
            if not isinstance(guide, dict) or guide.get("example") is True:
                continue
            framework = guide.get("framework")
            framework_nonempty = isinstance(framework, dict) and any(
                _extract_text(v) for v in framework.values()
            )
            checks = guide.get("frameworkChecks")
            checks_nonempty = isinstance(checks, dict) and any(
                _extract_text(v) for v in checks.values()
            )
            has_content = bool(
                framework_nonempty
                or checks_nonempty
                or str(guide.get("recall") or "").strip()
                or guide.get("claims")
                or guide.get("argumentNotes")
                or guide.get("frameworkComparisons")
                or guide.get("inbox")
            )
            if has_content:
                synthesized_papers.add(pid)
            if pid in flagged:
                continue
            _extract_guide_insights(
                paper_id=pid,
                paper_title=str(overview_paper.get("title") or pid),
                year=overview_paper.get("year"),
                guide=guide,
                open_questions=open_questions,
                boundaries_and_premises=boundaries_and_premises,
                key_terms=key_terms,
            )

    # Confirmed evidence links or pinned anchors also count towards synthesized depth
    if table_exists(db, "evidence_links"):
        for row in db.execute(
            "SELECT DISTINCT material_id FROM evidence_links WHERE state = 'confirmed'"
        ):
            synthesized_papers.add(str(row["material_id"]))
    if table_exists(db, "anchors") and table_exists(db, "material_snapshots"):
        for row in db.execute(
            """
            SELECT DISTINCT ms.material_id
            FROM anchors a
            JOIN material_snapshots ms ON ms.id = a.snapshot_id
            """
        ):
            synthesized_papers.add(str(row["material_id"]))

    comparison_count = 0
    if table_exists(db, "comparison_matrices"):
        row = db.execute("SELECT COUNT(*) AS cnt FROM comparison_matrices").fetchone()
        comparison_count = int(row["cnt"] or 0) if row is not None else 0

    pdf_papers = 0
    web_papers = 0
    for paper in papers_by_id.values():
        if paper_media_kind(paper) == "web":
            web_papers += 1
        else:
            pdf_papers += 1

    # Funnel & health calculated over top-level paper families
    parsed_ready_count = 0
    annotated_count = 0
    synthesized_count = 0
    unfiled_count = 0
    missing_pdf_count = 0
    incomplete_metadata_count = 0

    year_counter: Counter[str] = Counter()
    unknown_year_count = 0
    venue_counter: Counter[str] = Counter()
    tag_counter: Counter[str] = Counter()
    author_counter: Counter[str] = Counter()
    fields = project_papers(db, top_level_papers)

    for paper in top_level_papers:
        pid = str(paper["id"])
        kids = children_by_parent.get(pid, [])
        family = [paper, *kids]

        if any(item.get("state") == "ready" or paper_media_kind(item) == "web" for item in family):
            parsed_ready_count += 1
        if any(
            highlights_by_paper.get(str(item["id"]), 0) > 0
            or atomic_by_paper.get(str(item["id"]), 0) > 0
            for item in family
        ):
            annotated_count += 1
        if any(str(item["id"]) in synthesized_papers for item in family):
            synthesized_count += 1

        if not any(str(item["id"]) in locally_filed_ids for item in family):
            unfiled_count += 1

        if paper_media_kind(paper) != "web" and not (data_root / pid / "source.pdf").is_file():
            missing_pdf_count += 1

        if is_incomplete_paper_metadata(paper):
            incomplete_metadata_count += 1

        raw_year = str(paper.get("year") or "").strip()
        if raw_year.isdigit() and len(raw_year) == 4:
            year_counter[raw_year] += 1
        elif raw_year:
            year_counter[raw_year[:4] if raw_year[:4].isdigit() else raw_year] += 1
        else:
            unknown_year_count += 1

        raw_venue = str(paper.get("venue") or "").strip()
        if raw_venue:
            venue_counter[raw_venue] += 1

        seen_tags: set[str] = set()
        for raw_tag in paper_tags(fields.get(pid, {})):
            clean_tag = str(raw_tag or "").strip()
            if clean_tag and clean_tag not in seen_tags:
                seen_tags.add(clean_tag)
                tag_counter[clean_tag] += 1

        authors = [str(a).strip() for a in (paper.get("authors") or []) if str(a).strip()]
        if not authors and paper.get("author"):
            authors = [a.strip() for a in str(paper["author"]).split(";") if a.strip()]
        seen_authors: set[str] = set()
        for author in authors:
            if author not in seen_authors:
                seen_authors.add(author)
                author_counter[author] += 1

    by_year = [
        {"year": year, "count": count}
        for year, count in sorted(year_counter.items(), key=lambda pair: pair[0])
    ]

    return {
        "totals": {
            "total_papers": len(papers_by_id),
            "top_level_papers": len(top_level_papers),
            "attached_papers": len(papers_by_id) - len(top_level_papers),
            "pdf_papers": pdf_papers,
            "web_papers": web_papers,
            "total_highlights": total_highlights,
            "total_atomic_notes": total_atomic_notes,
            "comparison_count": comparison_count,
        },
        "funnel": {
            "imported": len(top_level_papers),
            "parsed_ready": parsed_ready_count,
            "annotated": annotated_count,
            "synthesized": synthesized_count,
        },
        "health": {
            "unfiled_count": unfiled_count,
            "missing_pdf_count": missing_pdf_count,
            "incomplete_metadata_count": incomplete_metadata_count,
        },
        "distributions": {
            "by_year": by_year,
            "unknown_year_count": unknown_year_count,
            "top_venues": [{"venue": k, "count": v} for k, v in venue_counter.most_common(12)],
            "top_tags": [{"tag": k, "count": v} for k, v in tag_counter.most_common(24)],
            "top_authors": [{"author": k, "count": v} for k, v in author_counter.most_common(16)],
        },
        "insights": {
            "open_questions": open_questions[:50],
            "boundaries_and_premises": boundaries_and_premises[:50],
            "key_terms": key_terms[:40],
        },
    }


def create_analytics_router(
    *,
    data_root: Callable[[], Path],
    connect: Callable[[], sqlite3.Connection],
) -> APIRouter:
    """Mount read-only analytics endpoints under /api/analytics."""
    router = APIRouter(prefix="/api/analytics")

    @router.get("/overview")
    def analytics_overview() -> dict[str, Any]:
        with closing(connect()) as db:
            return build_analytics_overview(data_root=data_root(), db=db)

    @router.get("/footprints")
    def analytics_footprints(tz_offset: int = Query(default=0, ge=-840, le=720)) -> dict[str, Any]:
        """The cart of read documents, its shelves and the road, from the recorded reading events."""
        with closing(connect()) as db:
            library = read_library(db)
        return build_footprints(library, now=time.time(), tz_offset_minutes=tz_offset)

    return router
