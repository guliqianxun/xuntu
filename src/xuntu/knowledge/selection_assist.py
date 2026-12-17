"""Selection-driven AI assists: a role/title suggestion for an excerpt, and its translation (译)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, ModelSettings, PromptedOutput
from pydantic_ai.models import Model

from xuntu.core.ai_provider import (
    AIProviderError,
    build_pydantic_ai_model,
    resolve_role_model_config,
)
from xuntu.core.locale import LANGUAGES, answer_in_locale, current_locale


class SelectionAssistError(ValueError):
    pass


class SelectionAssistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote: str = Field(min_length=1, max_length=4000)
    page: int | None = Field(default=None, ge=1)
    context: str = Field(default="", max_length=2000)
    existing_claims: list[str] = Field(default_factory=list, max_length=30)


class SelectionSuggestion(BaseModel):
    recommended_target: Literal["claim", "evidence", "inbox"] = "evidence"
    relation_kind: Literal[
        "supports",
        "illustrates",
        "defines",
        "context",
        "limits",
        "premise",
        "compares",
        "alternative",
        "tests",
    ] = "supports"
    inbox_kind: Literal["term", "observation", "question", "snippet"] = "snippet"
    note_kind: Literal["reason", "premises", "boundaries", "alternatives", "tests"] = "reason"
    attribution: Literal["paper", "inference", "question"] = "paper"
    title: str = Field(min_length=1, max_length=80)
    statement: str = Field(min_length=1, max_length=400)
    matched_claim_index: int | None = None


SELECTION_ASSIST_INSTRUCTIONS = (
    "You are a concise academic reading assistant helping a researcher classify a selected excerpt.\n"
    "Given an excerpt (`quote`), optional surrounding `context`, and a numbered list of `existing_claims`,\n"
    "recommend:\n"
    "- `recommended_target`: 'claim' (new main claim), 'evidence' (supports/explains/limits an existing claim), or 'inbox' (atomic term/metric/open question).\n"
    "- `relation_kind`: best fit among supports, illustrates, defines, context, limits, premise, compares, alternative, tests.\n"
    "- `inbox_kind`: best fit among term, observation, question, snippet.\n"
    "- `note_kind`: best fit among reason, premises, boundaries, alternatives, tests.\n"
    "- `attribution`: paper (explicitly stated in text), inference (reader synthesis), or question.\n"
    "- `title`: short Chinese label (<= 24 chars when possible) summarizing this excerpt.\n"
    "- `statement`: 1-2 clear Chinese sentences explaining the role or point without inventing ungrounded metrics.\n"
    "- `matched_claim_index`: 0-based index into `existing_claims` if `evidence` fits an existing claim, else null."
)


# 译 keeps one client between requests: a new connection to the provider costs seconds (measured
# 3-10 s through a proxy, against about 1.5 s on a kept one). It belongs to the event loop it was
# made on and to one model configuration; any failure drops it, so a changed key is picked up.
_WARM_KEEPALIVE_SECONDS = 240.0
_warm: tuple[tuple[Any, ...], Model, Any, dict[str, Any]] | None = None


def _build_model(model_cfg: dict[str, Any], **extra: Any) -> tuple[Model, Any, dict[str, Any]]:
    try:
        return build_pydantic_ai_model(
            provider=model_cfg["provider"],
            model_name=model_cfg["model_name"],
            base_url=model_cfg["base_url"],
            timeout=min(int(model_cfg.get("timeout", 60)), 60),
            use_proxy=bool(model_cfg.get("use_proxy", False)),
            scope=model_cfg["scope"],
            role="synthesis",
            profile_id=model_cfg.get("profile_id"),
            **extra,
        )
    except AIProviderError as error:
        raise SelectionAssistError(str(error)) from error


async def _drop_warm() -> None:
    global _warm
    stale, _warm = _warm, None
    if stale is not None:
        try:
            await stale[2].aclose()
        except (
            Exception
        ):  # A client from a finished event loop cannot be closed; it is gone anyway.
            pass


async def _warm_model(model_cfg: dict[str, Any]) -> tuple[Model, dict[str, Any]]:
    global _warm
    key = (
        id(asyncio.get_running_loop()),
        *(
            model_cfg.get(name)
            for name in ("provider", "model_name", "base_url", "use_proxy", "scope", "profile_id")
        ),
    )
    if _warm is None or _warm[0] != key:
        await _drop_warm()
        model, client, meta = _build_model(model_cfg, keepalive_expiry=_WARM_KEEPALIVE_SECONDS)
        _warm = (key, model, client, meta)
    return _warm[1], _warm[3]


async def _run_agent(
    *,
    output_type: type[BaseModel],
    instructions: str,
    payload: dict[str, Any],
    model_cfg: dict[str, Any],
    model_override: Model | None,
    failure: str,
    settings: ModelSettings | None = None,
    keep_warm: bool = False,
) -> tuple[Any, dict[str, Any]]:
    http_client = None
    if model_override is not None:
        model = model_override
        meta = {"provider": model_cfg["provider"], "model": model_cfg["model_name"]}
    elif keep_warm:
        model, meta = await _warm_model(model_cfg)
    else:
        model, http_client, meta = _build_model(model_cfg)

    agent = Agent(
        model=model,
        output_type=PromptedOutput(output_type),
        instructions=instructions,
        model_settings=ModelSettings(max_tokens=1024, temperature=0.1, **(settings or {})),
        retries=1,
    )
    try:
        result = await agent.run(json.dumps(payload, ensure_ascii=False))
        return result.output, meta
    except Exception as error:
        if keep_warm:
            await _drop_warm()
        raise SelectionAssistError(f"{failure}：{error}") from error
    finally:
        if http_client is not None:
            await http_client.aclose()


def _model_cfg(settings: dict[str, Any], model_override: Model | None) -> dict[str, Any]:
    if model_override is not None:
        return {
            "provider": "openai_compatible",
            "base_url": "override",
            "model_name": "override",
            "timeout": 60,
            "use_proxy": False,
            "scope": "model",
        }
    try:
        return resolve_role_model_config(settings, "synthesis")
    except AIProviderError as error:
        raise SelectionAssistError(str(error)) from error


def _paper_title(paper: dict[str, Any]) -> str:
    return str(paper.get("title") or paper.get("filename") or paper.get("id") or "")


def suggest_selection_role(
    *,
    paper: dict[str, Any],
    body: SelectionAssistRequest,
    settings: dict[str, Any],
    model_override: Model | None = None,
) -> dict[str, Any]:
    """Recommend target slot, relation kind, title, and concise statement for a highlighted excerpt."""
    if not body.quote.strip():
        raise SelectionAssistError("请提供非空的选区原文内容")
    suggestion, meta = asyncio.run(
        _run_agent(
            output_type=SelectionSuggestion,
            instructions=answer_in_locale(SELECTION_ASSIST_INSTRUCTIONS),
            payload={
                "paper_title": _paper_title(paper),
                "page": body.page,
                "quote": body.quote.strip(),
                "context": body.context.strip(),
                "existing_claims": [
                    {"index": idx, "title": claim_title}
                    for idx, claim_title in enumerate(body.existing_claims)
                ],
            },
            model_cfg=_model_cfg(settings, model_override),
            model_override=model_override,
            failure="AI 选区分析失败",
        )
    )
    dumped = suggestion.model_dump()
    dumped["title"] = dumped["title"].strip()[:80]
    dumped["statement"] = dumped["statement"].strip()[:400]
    matched = dumped.get("matched_claim_index")
    if matched is not None and not (0 <= matched < len(body.existing_claims)):
        dumped["matched_claim_index"] = None
    return {
        **dumped,
        "provider": meta.get("provider"),
        "model": meta.get("model"),
    }


# —— 译: translate the selection, and name the words in it worth a closer look ——


class TranslateSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote: str = Field(min_length=1, max_length=4000)
    context: str = Field(default="", max_length=2000)
    target: Literal["zh", "en", "ja"] | None = None


class GlossTerm(BaseModel):
    term: str = Field(min_length=1, max_length=80)
    sense: str = Field(default="", max_length=80)
    is_name: bool = False


class SelectionTranslation(BaseModel):
    translation: str = Field(min_length=1, max_length=6000)
    terms: list[GlossTerm] = Field(default_factory=list)


MAX_GLOSS_TERMS = 6


def _translate_instructions(target: str | None) -> str:
    """Into `target`, or the interface language when the reader has not chosen one."""
    interface = current_locale()
    into = target or interface
    # A quote already in that language goes the other way, so 译 always has something to say.
    other = interface if interface != into else "en"
    short = {code: "Chinese" if code == "zh" else name for code, name in LANGUAGES.items()}
    return TRANSLATE_INSTRUCTIONS.format(
        language=LANGUAGES[into],
        same_language=f"{short[into]}, "
        + (
            "restate it in simpler English"
            if other == into
            else f"translate it into {short[other]}"
        ),
        short_language=short[into],
    )


TRANSLATE_INSTRUCTIONS = (
    "You translate an excerpt a researcher selected while reading.\n"
    "- `translation`: the `quote` in {language}, faithful and plain; if the quote is already\n"
    "  {same_language}. When the quote is a single word or short phrase, give\n"
    "  the meaning it has in `context`, not a dictionary list. Translate only the quote.\n"
    "- `terms`: at most 6 words or phrases inside the quote that a reader may not know: technical\n"
    "  terms and proper names. `term` is copied verbatim from the quote. `sense` is its meaning\n"
    "  here in a few {short_language} words. For a proper name (a framework, product, dataset, benchmark,\n"
    "  organisation) set `is_name` to true and leave `sense` empty: do not explain what it is,\n"
    "  you have no source for that. Leave `terms` empty when the quote is itself one term."
)


async def translate_selection(
    *,
    paper: dict[str, Any],
    body: TranslateSelectionRequest,
    settings: dict[str, Any],
    model_override: Model | None = None,
) -> dict[str, Any]:
    """Translate a selection; terms the model names must occur in the quote or are dropped."""
    quote = body.quote.strip()
    if not quote:
        raise SelectionAssistError("请提供非空的选区原文内容")
    output, meta = await _run_agent(
        output_type=SelectionTranslation,
        instructions=_translate_instructions(body.target),
        payload={
            "paper_title": _paper_title(paper),
            "quote": quote,
            "context": body.context.strip(),
        },
        model_cfg=_model_cfg(settings, model_override),
        model_override=model_override,
        failure="翻译失败",
        # The reader is waiting on a selection: no reasoning pass before a translation.
        settings=ModelSettings(thinking=False),
        keep_warm=True,
    )
    folded = quote.casefold()
    terms: dict[str, dict[str, Any]] = {}
    for item in output.terms:
        term = item.term.strip()
        key = term.casefold()
        # The model only points at words; one that is not in the quote points at nothing.
        if not term or key == folded or key not in folded or key in terms:
            continue
        terms[key] = {
            "term": term,
            "sense": "" if item.is_name else item.sense.strip(),
            "is_name": item.is_name,
        }
    return {
        "translation": output.translation.strip(),
        "terms": list(terms.values())[:MAX_GLOSS_TERMS],
        "provider": meta.get("provider"),
        "model": meta.get("model"),
    }
