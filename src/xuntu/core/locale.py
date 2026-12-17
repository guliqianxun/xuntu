"""Interface language of the current request.

The web app keeps its choice in a cookie. Documents the server writes (exports) and answers it
asks models for follow that choice. Errors and task progress do not: they are stored in Chinese
and the web app translates them when it shows them, using the same catalog served here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

COOKIE = "xuntu_locale"
LANGUAGES = {"zh": "Simplified Chinese", "en": "English", "ja": "Japanese"}
CATALOGS = Path(__file__).resolve().parent.parent / "locales"

_locale: ContextVar[str] = ContextVar("xuntu_locale", default="zh")


def current_locale() -> str:
    return _locale.get()


def language_tag() -> str:
    return "zh-CN" if current_locale() == "zh" else current_locale()


async def locale_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    chosen = request.cookies.get(COOKIE, "zh")
    _locale.set(chosen if chosen in LANGUAGES else "zh")
    return await call_next(request)


@lru_cache
def catalog(locale: str) -> dict[str, str]:
    """Chinese text -> translation. The source text is the key, so Chinese needs no catalog."""
    if locale == "zh":
        return {}
    return json.loads((CATALOGS / f"{locale}.json").read_text(encoding="utf-8"))


def tr(text: str, *values: object) -> str:
    """`text` in the current language, with `{0}`, `{1}`… replaced by `values`."""
    translated = catalog(current_locale()).get(text, text)
    if not values:
        return translated
    return re.sub(r"\{(\d+)\}", lambda match: str(values[int(match[1])]), translated)


def answer_in_locale(instructions: str) -> str:
    """Model instructions, extended so that what the model writes is in the current language."""
    if current_locale() == "zh":
        return instructions
    language = LANGUAGES[current_locale()]
    return (
        f"{instructions}\n\nOutput language: write all prose and every human-readable value in "
        f"{language}, even where the instructions above ask for Chinese or give Chinese wording. "
        "Keep verbatim quotes, titles, identifiers, LaTeX and enum values exactly as they are. "
        "In this language the app is called Xuntu and its assistant (寻之) Xunzhi."
    )


def create_locale_router() -> APIRouter:
    router = APIRouter(prefix="/api/locales")

    @router.get("/{locale}")
    def read_catalog(locale: str) -> dict[str, str]:
        if locale not in LANGUAGES:
            raise HTTPException(404, "没有这种界面语言")
        return catalog(locale)

    return router
