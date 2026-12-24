"""Reading recommendations for one collection: the papers already in it ask OpenAlex what comes next."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from xuntu.core.paper_types import PaperRecord
from xuntu.library.citation_map import citation_map, first_seen
from xuntu.library.scholarly_sources import (
    OPENALEX_WORKS_URL,
    _extract_arxiv_id,
    _strip_arxiv_version,
    parse_openalex_works,
)

MAX_SEEDS = 50
NEW_DAYS = 90
CATCH_UP_DAYS = 3 * 365
# How many places each part has. They pace the source: a paper comes in only by outranking one
# that holds a place, and reading one into the library frees its place. What has come into the
# inbox stays there until it is read, whether or not it still holds one.
NEW_SHELF, CATCH_UP_SHELF, ROOTS_SHELF = 15, 15, 10

_SLIM = "id,doi,title,publication_date,cited_by_count,referenced_works"
_FULL = (
    "id,doi,ids,display_name,publication_date,authorships,primary_location,open_access,"
    "cited_by_count,abstract_inverted_index,type,primary_topic,is_retracted,"
    "citation_normalized_percentile"
)

Work = dict[str, Any]


def topic_params(feed_url: str) -> tuple[str, str]:
    """`(collection id, keywords)` of a recommendation source's `…/works?collection=…&q=…` address."""
    qs = parse_qs(urlsplit(feed_url.strip()).query)
    return (qs.get("collection") or [""])[0].strip(), (qs.get("q") or [""])[0].strip()


def search_text(keywords: str) -> str:
    """Keywords as an OpenAlex filter takes them. An open quote is refused here: OpenAlex would
    read the date conditions after it as more words to find, and answer with nothing."""
    text = keywords.translate(str.maketrans({"“": '"', "”": '"', "（": "(", "）": ")"}))
    if text.count('"') % 2 or text.count("(") != text.count(")"):
        raise ValueError("关键词里的引号或括号没有成对，请检查后再试")
    return " ".join(re.sub(r"[,|?!:;，；：？！]", " ", text).split())


def _short_id(work_id: str) -> str:
    return work_id.rsplit("/", 1)[-1]


def _any_of(work_ids: Iterable[str]) -> str:
    return "|".join(_short_id(work_id) for work_id in work_ids)


def _refs(work: Work) -> set[str]:
    return set(work.get("referenced_works") or [])


def _arxiv_id(paper: PaperRecord) -> str:
    return _strip_arxiv_version(str(paper.get("arxiv_id") or "").strip().lower())


def _seed_doi(paper: PaperRecord) -> str | None:
    arxiv_id = _arxiv_id(paper)
    doi = str(paper.get("doi") or "").strip().lower()
    doi = doi or (f"10.48550/arxiv.{arxiv_id}" if arxiv_id else "")
    # "," and "|" separate conditions in an OpenAlex filter.
    return doi if doi.startswith("10.") and not re.search(r"[,|\s]", doi) else None


def _short(title: str) -> str:
    head = re.split(r"[:：]", title.replace("$", ""), maxsplit=1)[0].strip()
    return head if len(head) <= 42 else f"{head[:40].rstrip()}…"


def _named(titles: Iterable[str]) -> str:
    return "".join(f"《{_short(title)}》" for title in sorted(titles, key=len)[:2])


def _key(title: str | None) -> str:
    return re.sub(r"\W+", " ", (title or "").lower()).strip()


def _facts(work: Work) -> dict[str, Any]:
    """What a reader may want beside a title, only what OpenAlex states."""
    source = (work.get("primary_location") or {}).get("source") or {}
    first_author = next(iter(work.get("authorships") or []), None) or {}
    institution = next(iter(first_author.get("institutions") or []), None) or {}
    standing = work.get("citation_normalized_percentile") or {}
    facts = {
        "publisher": source.get("host_organization_name"),
        "institution": institution.get("display_name"),
        "work_type": work.get("type"),
        "topic": (work.get("primary_topic") or {}).get("display_name"),
        # Against works of the same field, type and year, so a young paper is not judged by count.
        "top_percent": 1
        if standing.get("is_in_top_1_percent")
        else 10
        if standing.get("is_in_top_10_percent")
        else None,
        "is_oa": (work.get("open_access") or {}).get("is_oa"),
        "retracted": work.get("is_retracted"),
    }
    return {name: value for name, value in facts.items() if value}


def _entry(full: Work, pick: dict[str, Any]) -> dict[str, Any] | None:
    parsed = parse_openalex_works({"results": [full]})
    if not parsed:
        return None
    work = parsed[0]
    arxiv_url = str(work["html_url"] or "").replace("/html/", "/abs/")
    doi_url = f"https://doi.org/{work['doi']}" if work["doi"] else ""
    return {
        "entry_uid": f"openalex:{work['external_id']}",
        "title": work["title"],
        "link": arxiv_url or doi_url or work["landing_url"],
        "doi": work["doi"],
        "summary": work["abstract"],
        "authors": work["authors"],
        "published_at": work["published"],
        "metrics": {
            **pick,
            **_facts(full),
            "venue": work["venue"],
            "cited_by_count": work["cited_by_count"],
        },
    }


def _network(
    seeds: dict[str, Work], chosen: dict[str, Work], picks: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Who cites whom among the collection's own papers and what was picked for it."""
    shown = {**seeds, **chosen}
    ids, cites, trunk = citation_map(shown)
    nodes = [
        {
            "uid": f"openalex:{_short_id(work_id)}",
            "title": shown[work_id].get("title") or "",
            "date": first_seen(shown[work_id]),
            "lane": picks[work_id]["lane"] if work_id in picks else "mine",
            "cited_by_count": shown[work_id].get("cited_by_count") or 0,
            "paper_id": shown[work_id].get("paper_id"),
        }
        for work_id in ids
    ]
    return {"nodes": nodes, "cites": cites, "trunk": trunk}


def recommend(
    papers: list[PaperRecord],
    keywords: str,
    *,
    in_library: Callable[[Work], bool],
    get: Callable[[str], dict[str, Any]],
    now: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Raw feed entries for a collection (`papers`, newest first), each with the reason it is shown
    in `metrics.why`, and the map of who cites whom among them and the collection's own papers."""

    def works(filters: str, select: str = _SLIM, **extra: Any) -> list[Work]:
        query = urlencode({"filter": filters, "select": select, "per-page": 100, **extra})
        results = get(f"{OPENALEX_WORKS_URL}?{query}").get("results")
        return [w for w in results or [] if isinstance(w, dict) and w.get("id")]

    # ponytail: papers without a DOI or arXiv id are not seeds; a title lookup costs 10 of the
    # 1000 free daily credits each, every refresh. Cache resolved ids if too many are missed.
    mine = {doi: paper for paper in papers if (doi := _seed_doi(paper))}
    asked = list(mine)[:MAX_SEEDS]
    by_title = {_key(paper.get("title")): paper for paper in mine.values()}
    seeds: dict[str, Work] = {}
    for work in works(f"doi:{'|'.join(asked)}") if asked else []:
        # Asked by its arXiv DOI, a published paper answers with the journal's.
        doi = str(work.get("doi") or "").lower().removeprefix("https://doi.org/")
        paper = mine.get(doi) or by_title.get(_key(work.get("title"))) or {}
        seeds[work["id"]] = {
            **work,
            "title": str(paper.get("title") or work.get("title") or ""),
            "paper_id": paper.get("id"),
            "arxiv_id": _arxiv_id(paper),
        }
    text = search_text(keywords)
    if not seeds and not text:
        raise ValueError(
            "这个分类里还没有能在 OpenAlex 查到的文献：请放入带 DOI 或 arXiv 编号的文献，或填写关键词"
        )

    cited_by_seeds: dict[str, list[str]] = {}
    for seed in seeds.values():
        for ref in _refs(seed) - seeds.keys():
            cited_by_seeds.setdefault(ref, []).append(seed["title"])
    weight = Counter({ref: min(len(by), 2) for ref, by in cited_by_seeds.items()})

    def rank(work: Work) -> float:
        # Shared references say "same subject"; the root keeps a survey's long list from winning.
        refs = _refs(work)
        overlap = 3 * len(refs & seeds.keys()) + sum(weight[ref] for ref in refs)
        return overlap / math.sqrt(len(refs) + 5)

    def why(work: Work) -> str:
        parts = []
        if cited := [seeds[ref]["title"] for ref in _refs(work) & seeds.keys()]:
            named = _named(cited)
            if len(cited) > 2:
                named = f"{named}等 {len(cited)} 篇"
            parts.append(f"引用了你的{named}")
        if shared := len(_refs(work) & weight.keys()):
            parts.append(f"有 {shared} 篇参考文献与这个分类相同")
        return "，".join(parts) or "命中关键词，参考文献与这个分类没有重合"

    def citing_seeds(work: Work) -> float:
        return len(cited_by_seeds.get(work["id"], []))

    def why_root(work: Work) -> str:
        by = cited_by_seeds[work["id"]]
        return f"这个分类里有 {len(by)} 篇引用了它，如{_named(by)}"

    taken_titles = {_key(seed["title"]) for seed in seeds.values()}
    chosen: dict[str, Work] = {}
    picks: dict[str, dict[str, Any]] = {}

    def shelve(
        ranked: list[Work],
        places: int,
        lane: str,
        reason: Callable[[Work], str] = why,
        score: Callable[[Work], float] = rank,
    ) -> None:
        for work in ranked:
            if places == 0:
                return
            title = _key(work.get("title"))
            # A preprint and its journal version are two OpenAlex works with one title.
            if not title or title in taken_titles or work["id"] in seeds or in_library(work):
                continue
            taken_titles.add(title)
            chosen[work["id"]] = work
            picks[work["id"]] = {
                "lane": lane,
                "why": reason(work),
                "score": round(100 * score(work)),
            }
            places -= 1

    def day(days_ago: int) -> str:
        moment = datetime.fromtimestamp(now, tz=timezone.utc) - timedelta(days=days_ago)
        return moment.strftime("%Y-%m-%d")

    def candidates(span: str, sort: str) -> list[Work]:
        found: list[Work] = []
        if seeds:
            found += works(f"cites:{_any_of(seeds)},{span}", sort=sort, **{"per-page": 200})
        if text:
            found += works(f"title_and_abstract.search:{text},{span}", sort=sort)
        # A reference list that shares nothing with the collection's is evidence against; no list
        # at all (a dataset, a fresh record) is not.
        kept = [w for w in found if not seeds or rank(w) > 0 or not _refs(w)]
        return sorted(kept, key=rank, reverse=True)

    recent = f"from_publication_date:{day(NEW_DAYS)},to_publication_date:{day(0)}"
    earlier = f"from_publication_date:{day(CATCH_UP_DAYS)},to_publication_date:{day(NEW_DAYS + 1)}"
    shelve(candidates(recent, "publication_date:desc"), NEW_SHELF, "new")
    older = candidates(earlier, "cited_by_count:desc")
    shelve([w for w in older if not seeds or rank(w) > 0], CATCH_UP_SHELF, "catch_up")
    shared = [ref for ref, by in cited_by_seeds.items() if len(by) > 1]
    if shared:
        shared.sort(key=lambda ref: -len(cited_by_seeds[ref]))
        found = works(f"openalex:{_any_of(shared[:MAX_SEEDS])}")
        found.sort(key=lambda w: (citing_seeds(w), w.get("cited_by_count") or 0), reverse=True)
        shelve(found, ROOTS_SHELF, "root", why_root, citing_seeds)

    details = works(f"openalex:{_any_of(picks)}", select=_FULL) if picks else []
    by_uid = {
        entry["entry_uid"]: entry
        for full in details
        if full["id"] in picks and (entry := _entry(full, picks[full["id"]]))
    }
    entries = [
        by_uid[uid] for work_id in picks if (uid := f"openalex:{_short_id(work_id)}") in by_uid
    ]
    for work_id, work in chosen.items():
        entry = by_uid.get(f"openalex:{_short_id(work_id)}") or {}
        chosen[work_id] = {**work, "arxiv_id": _extract_arxiv_id(entry.get("link")) or ""}
    return entries, {
        **_network(seeds, chosen, picks),
        # Why a paper of the collection is missing: it could not be found, or was not asked about.
        "unresolved": len(papers) - len(mine) + max(0, len(asked) - len(seeds)),
        "left_out": len(mine) - len(asked),
    }
