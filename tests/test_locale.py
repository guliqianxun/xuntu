"""The server's part of the interface language: catalogs, exports and model instructions."""

import ast
import json
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core import locale

SOURCE = Path(locale.__file__).resolve().parent.parent
CHINESE = re.compile(r"[\u4e00-\u9fff]")
PLACEHOLDER = re.compile(r"\{\d+\}")


def _templates() -> tuple[set[str], set[str]]:
    """Every string in the server source as a catalog key, and those passed to `tr`."""
    found: set[str] = set()
    in_tr: set[str] = set()

    def key(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            text, count = "", 0
            for part in node.values:
                if isinstance(part, ast.Constant):
                    text += str(part.value)
                else:
                    text += f"{{{count}}}"
                    count += 1
            return text
        return None

    for path in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (text := key(node)) is not None:
                found.add(text)
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and node.args:
                if (text := key(node.args[0])) is not None and CHINESE.search(text):
                    in_tr.add(text)
    return found, in_tr


@pytest.mark.parametrize("language", ["en", "ja"])
def test_catalog_matches_the_source(language: str) -> None:
    catalog = locale.catalog(language)
    found, in_tr = _templates()
    assert in_tr - catalog.keys() == set(), "text used in exports has no translation"
    assert catalog.keys() - found == set(), "translations of text the source no longer has"
    for source, translation in catalog.items():
        assert set(PLACEHOLDER.findall(source)) == set(PLACEHOLDER.findall(translation)), source


def test_both_catalogs_cover_the_same_text() -> None:
    assert locale.catalog("en").keys() == locale.catalog("ja").keys()


def test_cookie_chooses_the_language() -> None:
    app = FastAPI()
    app.middleware("http")(locale.locale_middleware)

    @app.get("/probe")
    def probe() -> list[str]:  # sync: runs in a worker thread, as most routes do
        return [locale.tr("作者：{0}", "{0} A"), locale.answer_in_locale("Do it.")]

    def ask(cookie: str) -> list[str]:
        return TestClient(app).get("/probe", headers={"cookie": cookie}).json()

    assert ask("") == ask("xuntu_locale=../../etc") == ["作者：{0} A", "Do it."]
    authors, instructions = ask("xuntu_locale=en")
    assert authors == "Authors: {0} A"
    assert "in English" in instructions


def test_the_app_serves_the_catalog_and_reads_the_cookie() -> None:
    client = TestClient(main.app)
    assert client.get("/api/locales/ja").json()["论文不存在"] == "論文が存在しません"
    assert client.get("/api/locales/fr").status_code == 404
    assert any(
        getattr(middleware, "kwargs", {}).get("dispatch") is locale.locale_middleware
        for middleware in main.app.user_middleware
    )


def test_no_key_is_translated_twice() -> None:
    for language in ("en", "ja"):
        raw = (locale.CATALOGS / f"{language}.json").read_text(encoding="utf-8")
        pairs = json.loads(raw, object_pairs_hook=list)
        assert len(pairs) == len({key for key, _ in pairs}), "a key is translated twice"


def test_no_key_is_a_bare_pattern() -> None:
    """「{0}：{1}」 would match any text with a colon and cut short better translations of it."""
    for language in ("en", "ja"):
        for source in locale.catalog(language):
            assert CHINESE.search(PLACEHOLDER.sub("", source)), source
