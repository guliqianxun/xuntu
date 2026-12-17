"""Built-in public trending source adapters (Hugging Face Daily/Weekly & GitHub Trending)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

SourceKind = Literal["rss", "hf_papers", "hf_models", "github_trending", "openalex"]

_HF_ARXIV_IN_TEXT_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|html|pdf)/|huggingface\.co/papers/|arxiv:)((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_PERIOD_STARS_RE = re.compile(
    r"([\d,]+)\s+stars\s+(today|this\s+week|this\s+month)",
    re.IGNORECASE,
)


def _collapse_ws(text: str | None) -> str:
    return " ".join((text or "").split())


def _parse_int_metric(raw: str | int | float | None) -> int:
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    text = _collapse_ws(str(raw or "")).replace(",", "").lower()
    if not text:
        return 0
    try:
        if text.endswith("k"):
            return max(0, int(float(text[:-1]) * 1000))
        if text.endswith("m"):
            return max(0, int(float(text[:-1]) * 1_000_000))
        m = re.search(r"\d+(?:\.\d+)?", text)
        return max(0, int(float(m.group(0)))) if m else 0
    except ValueError:
        return 0


def detect_source_kind(url: str) -> SourceKind:
    """Identify whether a URL targets a built-in HF / GitHub trending endpoint or generic RSS."""
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/").lower()
    if host in {"huggingface.co", "www.huggingface.co"}:
        if path in {"/api/daily_papers", "/papers"} or path.startswith("/papers/"):
            return "hf_papers"
        if path in {"/api/models", "/api/spaces"}:
            return "hf_models"
    if host in {"github.com", "www.github.com"} and (
        path == "/trending" or path.startswith("/trending/")
    ):
        return "github_trending"
    if host == "api.openalex.org" and path == "/works":
        return "openalex"
    return "rss"


def github_trending_params(url: str) -> tuple[str, Literal["daily", "weekly"]]:
    """Extract normalized `(language, since)` from a GitHub Trending URL."""
    parsed = urlsplit(url.strip())
    parts = [unquote(p) for p in parsed.path.strip("/").split("/") if p]
    language = parts[1].lower() if len(parts) >= 2 and parts[0].lower() == "trending" else ""
    if language == "all":
        language = ""
    qs = parse_qs(parsed.query)
    raw_since = (qs.get("since") or ["daily"])[0].strip().lower()
    since: Literal["daily", "weekly"] = "weekly" if raw_since == "weekly" else "daily"
    return language, since


def hf_papers_period(url: str) -> Literal["daily", "weekly"]:
    qs = parse_qs(urlsplit(url.strip()).query)
    period = (qs.get("period") or [""])[0].strip().lower()
    if period == "weekly" or "week" in qs:
        return "weekly"
    return "daily"


def adapter_default_title(url: str, source_kind: SourceKind) -> str | None:
    """Return a clean Chinese-friendly feed title for built-in trending sources."""
    if source_kind == "hf_papers":
        period = hf_papers_period(url)
        return "HF Daily Papers（周榜）" if period == "weekly" else "HF Daily Papers（日榜）"
    if source_kind == "hf_models":
        path = urlsplit(url.strip()).path.lower()
        if "/api/spaces" in path:
            return "HF Trending Spaces（热门）"
        return "HF Trending Models（热门）"
    if source_kind == "github_trending":
        lang, since = github_trending_params(url)
        lang_label = lang if lang else "All"
        period_label = "周榜" if since == "weekly" else "日榜"
        return f"GitHub Trending · {lang_label}（{period_label}）"
    return None


def resolve_adapter_fetch_urls(
    feed_url: str,
    source_kind: SourceKind,
    *,
    now: float,
) -> list[str]:
    """Resolve one or more candidate public HTTP URLs to try for a built-in source."""
    if source_kind == "hf_papers":
        qs = parse_qs(urlsplit(feed_url.strip()).query)
        if "week" in qs and qs["week"][0].strip():
            return [f"https://huggingface.co/api/daily_papers?week={qs['week'][0].strip()}"]
        if hf_papers_period(feed_url) == "weekly":
            dt = datetime.fromtimestamp(now, tz=timezone.utc)
            iso = dt.isocalendar()
            cur_week = f"{iso.year}-W{iso.week:02d}"
            prev_dt = dt - timedelta(days=7)
            prev_iso = prev_dt.isocalendar()
            prev_week = f"{prev_iso.year}-W{prev_iso.week:02d}"
            return [
                f"https://huggingface.co/api/daily_papers?week={cur_week}",
                f"https://huggingface.co/api/daily_papers?week={prev_week}",
            ]
        return ["https://huggingface.co/api/daily_papers?limit=40"]

    if source_kind == "hf_models":
        parsed = urlsplit(feed_url.strip())
        # full + cardData: task, library, licence, base model and the file list arrive with the
        # list itself, so a card can say what a model is without one more request per model.
        kind = "spaces" if "/api/spaces" in parsed.path.lower() else "models"
        return [
            f"https://huggingface.co/api/{kind}?sort=trendingScore&limit=30&full=true&cardData=true"
        ]

    if source_kind == "github_trending":
        lang, since = github_trending_params(feed_url)
        base = f"https://github.com/trending/{lang}" if lang else "https://github.com/trending"
        return [f"{base}?since={since}"]

    return [feed_url]


def _extract_arxiv_tag(value: Any) -> str | None:
    if not value:
        return None
    m = _HF_ARXIV_IN_TEXT_RE.search(str(value))
    return m.group(1).removesuffix(".pdf") if m else None


def parse_hf_papers_json(
    text: str, *, period: Literal["daily", "weekly"] = "daily"
) -> dict[str, Any]:
    """Parse `/api/daily_papers` JSON array into normalized feed entries."""
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Hugging Face Daily Papers JSON 解析失败：{exc}") from exc
    if not isinstance(payload, list):
        raise ValueError("Hugging Face Daily Papers 返回格式应为 JSON 数组")

    entries: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_paper = item.get("paper")
        paper: dict[str, Any] = raw_paper if isinstance(raw_paper, dict) else item
        arxiv_id = _collapse_ws(str(paper.get("id") or item.get("id") or ""))
        title = _collapse_ws(str(paper.get("title") or item.get("title") or ""))
        if not arxiv_id and not title:
            continue

        ai_summary = _collapse_ws(str(paper.get("aiSummary") or item.get("aiSummary") or ""))
        raw_summary = _collapse_ws(str(paper.get("summary") or item.get("summary") or ""))
        summary = raw_summary or ai_summary

        raw_authors = paper.get("authors") or item.get("authors") or []
        authors: list[str] = []
        for author in raw_authors:
            if isinstance(author, dict):
                name = _collapse_ws(str(author.get("name") or ""))
                if name:
                    authors.append(name)
            elif isinstance(author, str) and _collapse_ws(author):
                authors.append(_collapse_ws(author))

        pub_raw = _collapse_ws(
            str(
                item.get("submittedOnDailyAt")
                or paper.get("submittedOnDailyAt")
                or paper.get("publishedAt")
                or item.get("publishedAt")
                or ""
            )
        )
        upvotes = _parse_int_metric(
            paper.get("upvotes") if "upvotes" in paper else item.get("upvotes")
        )
        num_comments = _parse_int_metric(
            item.get("numComments") if "numComments" in item else paper.get("numComments")
        )
        github_repo = (
            _collapse_ws(str(paper.get("githubRepo") or item.get("githubRepo") or "")) or None
        )
        github_stars = (
            _parse_int_metric(paper.get("githubStars") or item.get("githubStars"))
            if (paper.get("githubStars") is not None or item.get("githubStars") is not None)
            else None
        )

        clean_aid = _extract_arxiv_tag(f"arxiv:{arxiv_id}") or (
            arxiv_id if re.match(r"^\d{4}\.\d{4,5}", arxiv_id) else None
        )
        hf_link = (
            f"https://huggingface.co/papers/{clean_aid}"
            if clean_aid
            else _collapse_ws(str(paper.get("url") or item.get("url") or ""))
        )
        entries.append(
            {
                "entry_uid": f"hf-paper:{clean_aid or hf_link or title}",
                "title": title or (f"arXiv:{clean_aid}" if clean_aid else "Untitled HF Paper"),
                "link": hf_link,
                "summary": summary,
                "authors": authors,
                "published_at": pub_raw,
                "html_url": f"https://arxiv.org/html/{clean_aid}" if clean_aid else None,
                "pdf_url": f"https://arxiv.org/pdf/{clean_aid}" if clean_aid else None,
                "metrics": {
                    "period": period,
                    "upvotes": upvotes,
                    "num_comments": num_comments,
                    "github_repo": github_repo,
                    "github_stars": github_stars,
                    **({"ai_summary": ai_summary} if ai_summary else {}),
                },
            }
        )

    if period == "weekly":
        entries.sort(key=lambda item: int(item["metrics"].get("upvotes", 0)), reverse=True)

    feed_title = "HF Daily Papers（周榜）" if period == "weekly" else "HF Daily Papers（日榜）"
    return {
        "title": feed_title,
        "site_url": "https://huggingface.co/papers",
        "entries": entries,
    }


_HF_WEIGHT_FORMATS = {".safetensors": "safetensors", ".gguf": "GGUF", ".onnx": "ONNX"}


def _str_list(value: Any, limit: int) -> list[str]:
    items = value if isinstance(value, list) else [value]
    return [_collapse_ws(v) for v in items if isinstance(v, str) and v.strip()][:limit]


def _hf_card_facts(item: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    """What a model is, straight from Hub metadata: no page scraping, only present keys."""
    files = [
        str(s.get("rfilename") or "") for s in (item.get("siblings") or []) if isinstance(s, dict)
    ]
    # Benchmarks the authors report: Hub eval-result files plus the legacy model-index block.
    evals = [PurePosixPath(f).stem for f in files if f.startswith(".eval_results/")]
    for model in card.get("model-index") or []:
        for result in (model.get("results") or []) if isinstance(model, dict) else []:
            dataset = result.get("dataset") if isinstance(result, dict) else None
            if isinstance(dataset, dict):
                evals += _str_list(dataset.get("name") or dataset.get("type"), 1)
    base_models = _str_list(card.get("base_model"), 3)
    relation = _collapse_ws(str(card.get("base_model_relation") or ""))
    facts: dict[str, Any] = {
        "library": _collapse_ws(
            str(item.get("library_name") or card.get("library_name") or item.get("sdk") or "")
        ),
        "license": _collapse_ws(str(card.get("license_name") or card.get("license") or "")),
        "base_model": (
            f"{', '.join(base_models)}（{relation}）" if base_models and relation else base_models
        ),
        "languages": _str_list(card.get("language"), 6),
        "formats": sorted(
            {fmt for f in files for ext, fmt in _HF_WEIGHT_FORMATS.items() if f.endswith(ext)}
        ),
        "evals": list(dict.fromkeys(evals))[:8],
        "gated": bool(item.get("gated")),
        "file_count": len(files),
    }
    return {key: value for key, value in facts.items() if value}


def parse_hf_models_json(text: str, *, is_space: bool = False) -> dict[str, Any]:
    """Parse `/api/models?sort=trending` or `/api/spaces?sort=trending` JSON array."""
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Hugging Face Trending JSON 解析失败：{exc}") from exc
    if not isinstance(payload, list):
        raise ValueError("Hugging Face Trending 返回格式应为 JSON 数组")

    entries: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        repo_id = _collapse_ws(str(item.get("id") or ""))
        if not repo_id:
            continue
        owner = (
            repo_id.split("/", 1)[0]
            if "/" in repo_id
            else _collapse_ws(str(item.get("author") or ""))
        )
        tags = [str(tag) for tag in (item.get("tags") or []) if isinstance(tag, str)]
        arxiv_id: str | None = None
        for tag in tags:
            arxiv_id = _extract_arxiv_tag(tag)
            if arxiv_id:
                break
        pipeline_tag = _collapse_ws(str(item.get("pipeline_tag") or "")) or None
        raw_card = item.get("cardData")
        card_data: dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
        facts = _hf_card_facts(item, card_data)
        summary_text = _collapse_ws(
            str(item.get("description") or card_data.get("short_description") or "")
        )
        if not summary_text:
            noise = ("region:", "license:", "base_model:", "arxiv:", "dataset:", "doi:")
            # Hub plumbing tags say nothing about what the model does.
            known = {
                "endpoints_compatible",
                "autotrain_compatible",
                "text-generation-inference",
                "eval-results",
                "custom_code",
            } | {
                str(v).lower()
                for value in (*facts.values(), pipeline_tag)
                for v in (value if isinstance(value, list) else [value])
            }
            clean_tags = [t for t in tags if not t.startswith(noise) and t.lower() not in known]
            parts = []
            if pipeline_tag:
                parts.append(f"任务类型：{pipeline_tag}")
            for key, label in (
                ("library", "框架"),
                ("base_model", "基座"),
                ("license", "许可"),
                ("languages", "语言"),
                ("formats", "格式"),
                ("evals", "评测"),
            ):
                value = facts.get(key)
                if value:
                    parts.append(
                        f"{label}：{', '.join(value) if isinstance(value, list) else value}"
                    )
            if facts.get("gated"):
                parts.append("需申请访问")
            if clean_tags:
                parts.append("标签：" + ", ".join(clean_tags[:6]))
            summary_text = " · ".join(parts)

        likes = _parse_int_metric(item.get("likes"))
        downloads = _parse_int_metric(item.get("downloads"))
        trending_score = _parse_int_metric(item.get("trendingScore"))
        pub_raw = _collapse_ws(str(item.get("createdAt") or item.get("lastModified") or ""))
        prefix = "spaces/" if is_space else ""
        entries.append(
            {
                "entry_uid": f"hf-{'space' if is_space else 'model'}:{repo_id}",
                "title": repo_id,
                "link": f"https://huggingface.co/{prefix}{repo_id}",
                "summary": summary_text,
                "authors": [owner] if owner else [],
                "published_at": pub_raw,
                "html_url": f"https://arxiv.org/html/{arxiv_id}" if arxiv_id else None,
                "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else None,
                "metrics": {
                    "kind": "space" if is_space else "model",
                    "likes": likes,
                    "downloads": downloads,
                    **({"trending_score": trending_score} if trending_score > 0 else {}),
                    "pipeline_tag": pipeline_tag,
                    **facts,
                },
            }
        )

    return {
        "title": "HF Trending Spaces（热门）" if is_space else "HF Trending Models（热门）",
        "site_url": f"https://huggingface.co/{'spaces' if is_space else 'models'}",
        "entries": entries,
    }


class _GitHubTrendingHTMLParser(HTMLParser):
    """Zero-dependency HTMLParser extracting `<article class="Box-row">` repository cards."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, Any]] = []
        self._article_depth = 0
        self._cur: dict[str, Any] | None = None
        self._in_h2 = False
        self._in_title_a = False
        self._in_desc_p = False
        self._in_lang = False
        self._in_stars_a = False
        self._in_forks_a = False
        self._in_period_span = False
        self._capture_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())
        if tag == "article" and "Box-row" in classes and self._article_depth == 0:
            self._article_depth = 1
            self._cur = {
                "repo": "",
                "href": "",
                "summary": "",
                "language": "",
                "total_stars": 0,
                "forks": 0,
                "period_stars": 0,
                "period_unit": "",
            }
            return
        if self._article_depth == 0 or self._cur is None:
            return
        if tag == "article":
            self._article_depth += 1

        if tag == "h2":
            self._in_h2 = True
        elif tag == "a":
            href = _collapse_ws(attr_map.get("href"))
            if self._in_h2 and href.startswith("/") and not self._cur["href"]:
                self._cur["href"] = href
                self._in_title_a = True
                self._capture_buf = []
            elif href.endswith("/stargazers"):
                self._in_stars_a = True
                self._capture_buf = []
            elif href.endswith("/forks") or "/network/members" in href:
                self._in_forks_a = True
                self._capture_buf = []
        elif tag == "p" and not self._cur["summary"]:
            self._in_desc_p = True
            self._capture_buf = []
        elif tag == "span":
            if attr_map.get("itemprop") == "programmingLanguage":
                self._in_lang = True
                self._capture_buf = []
            elif "float-sm-right" in classes or "text-sm-right" in classes:
                self._in_period_span = True
                self._capture_buf = []

    def handle_data(self, data: str) -> None:
        if any(
            (
                self._in_title_a,
                self._in_desc_p,
                self._in_lang,
                self._in_stars_a,
                self._in_forks_a,
                self._in_period_span,
            )
        ):
            self._capture_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._article_depth == 0 or self._cur is None:
            return
        if tag == "a":
            if self._in_title_a:
                self._cur["repo"] = _collapse_ws("".join(self._capture_buf)).replace(" / ", "/")
                self._in_title_a = False
            elif self._in_stars_a:
                self._cur["total_stars"] = _parse_int_metric("".join(self._capture_buf))
                self._in_stars_a = False
            elif self._in_forks_a:
                self._cur["forks"] = _parse_int_metric("".join(self._capture_buf))
                self._in_forks_a = False
        elif tag == "h2":
            self._in_h2 = False
        elif tag == "p" and self._in_desc_p:
            self._cur["summary"] = _collapse_ws("".join(self._capture_buf))
            self._in_desc_p = False
        elif tag == "span":
            if self._in_lang:
                self._cur["language"] = _collapse_ws("".join(self._capture_buf))
                self._in_lang = False
            elif self._in_period_span:
                raw_period = _collapse_ws("".join(self._capture_buf))
                m = _PERIOD_STARS_RE.search(raw_period)
                if m:
                    self._cur["period_stars"] = _parse_int_metric(m.group(1))
                    self._cur["period_unit"] = _collapse_ws(m.group(2)).lower()
                self._in_period_span = False
        elif tag == "article":
            self._article_depth -= 1
            if self._article_depth == 0:
                if self._cur.get("href"):
                    self.rows.append(self._cur)
                self._cur = None


def parse_github_trending_html(
    html_text: str,
    *,
    since: Literal["daily", "weekly"] = "daily",
    language_hint: str = "",
    fetched_at: float,
) -> dict[str, Any]:
    """Parse GitHub Trending HTML page into normalized entries."""
    parser = _GitHubTrendingHTMLParser()
    parser.feed(html_text)
    parser.close()

    iso_day = datetime.fromtimestamp(fetched_at, tz=timezone.utc).strftime("%Y-%m-%d")
    entries: list[dict[str, Any]] = []
    for row in parser.rows:
        href = str(row["href"]).strip()
        repo_path = href.lstrip("/")
        if "/" not in repo_path:
            continue
        owner, repo_name = repo_path.split("/", 1)
        repo_name = repo_name.split("/", 1)[0]
        full_name = f"{owner}/{repo_name}"
        lang = row["language"] or language_hint
        entries.append(
            {
                "entry_uid": f"github:{full_name}",
                "title": full_name,
                "link": f"https://github.com/{full_name}",
                "summary": row["summary"],
                "authors": [owner],
                "published_at": iso_day,
                "metrics": {
                    "period": since,
                    "language": lang,
                    "total_stars": int(row["total_stars"]),
                    "period_stars": int(row["period_stars"]),
                    "forks": int(row["forks"]),
                },
            }
        )

    lang_label = language_hint or "All"
    period_label = "周榜" if since == "weekly" else "日榜"
    return {
        "title": f"GitHub Trending · {lang_label}（{period_label}）",
        "site_url": "https://github.com/trending",
        "entries": entries,
    }


def parse_adapter_payload(
    raw_bytes: bytes,
    *,
    source_kind: SourceKind,
    feed_url: str,
    fetched_at: float,
) -> dict[str, Any]:
    """Dispatch payload decoding to the appropriate built-in trending parser."""
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if source_kind == "hf_papers":
        return parse_hf_papers_json(text, period=hf_papers_period(feed_url))
    if source_kind == "hf_models":
        is_space = "/api/spaces" in urlparse(feed_url).path.lower()
        return parse_hf_models_json(text, is_space=is_space)
    if source_kind == "github_trending":
        lang, since = github_trending_params(feed_url)
        return parse_github_trending_html(
            text,
            since=since,
            language_hint=lang,
            fetched_at=fetched_at,
        )
    raise ValueError(f"Unsupported adapter source_kind: {source_kind}")
