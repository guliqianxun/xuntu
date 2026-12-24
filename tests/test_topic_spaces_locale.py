"""The canvas's errors and import warnings read in English and Japanese (#71).

The server keeps them in Chinese and the web app shows them through the server catalog
(`serverText` in `apps/web/src/app/i18n.ts`). `_shown` does what that does: the whole text, or a
`{0}` template whose values are shown the same way, a 「name」 as it was written.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_topic_spaces import _edge, _nested, _note, _patch, _rows, _space, client  # noqa: F401

from xuntu import main
from xuntu.core import locale
from xuntu.knowledge import topic_spaces
from xuntu.migration.common import Merge
from xuntu.migration.domains import topic_spaces as canvas_domain

HAN = re.compile(r"[一-鿿]")
KANA = re.compile(r"[぀-ヿ]")
PLACEHOLDER = re.compile(r"\{(\d+)\}")
SOURCES = (Path(topic_spaces.__file__), Path(canvas_domain.__file__))


def _shown(text: str, language: str) -> str:
    catalog = locale.catalog(language)
    if not HAN.search(text) or text in catalog:
        return catalog.get(text, text)
    # The most specific template first, as the web app does.
    for key in sorted(
        (key for key in catalog if "{0}" in key), key=lambda key: -len(PLACEHOLDER.sub("", key))
    ):
        parts = re.split(r"\{\d+\}", key)
        found = re.fullmatch("(.*?)".join(map(re.escape, parts)), text, re.S)
        if found:
            values = [
                value
                if parts[index].endswith("「") and parts[index + 1].startswith("」")
                else _shown(value, language)
                for index, value in enumerate(found.groups())
            ]
            return PLACEHOLDER.sub(lambda placeholder: values[int(placeholder[1])], catalog[key])
    return text


def _translated(source: str, shown: str, language: str) -> bool:
    """English has no Chinese left; Japanese may keep kanji, so it must have changed into kana."""
    if language == "en":
        return not HAN.search(shown)
    return shown != source and bool(KANA.search(shown))


def _chinese_text(path: Path) -> set[str]:
    """Every Chinese string and f-string in a module, an f-string with {0}, {1}… for its values."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parts = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in node.values
    }
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in parts:
            found.add(node.value)
        elif isinstance(node, ast.JoinedStr):
            count = iter(range(len(node.values)))
            found.add(
                "".join(
                    str(part.value) if isinstance(part, ast.Constant) else f"{{{next(count)}}}"
                    for part in node.values
                )
            )
    return {text for text in found if HAN.search(text)}


@pytest.mark.parametrize("language", ["en", "ja"])
def test_every_chinese_message_of_the_canvas_has_a_translation(language: str) -> None:
    catalog = locale.catalog(language)
    for path in SOURCES:
        for text in _chinese_text(path):
            assert text in catalog, f"{path.name}: no {language} for {text!r}"
            assert _translated(text, catalog[text], language), (language, text)


@contextmanager
def _full(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The canvas made by `_details` (two cards) is full of cards, lines and frames."""
    with monkeypatch.context() as patched:
        patched.setattr(topic_spaces, "MAX_ITEMS", 2)
        patched.setattr(topic_spaces, "MAX_EDGES", 0)
        patched.setattr(topic_spaces, "MAX_FRAMES", 0)
        yield


def _details(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[str]:  # noqa: F811
    """What the canvas routes answer with when they refuse, one of each kind."""
    said: list[str] = []

    def refused(method: str, url: str, status: int, **body: object) -> None:
        sent = client.request(
            method, url, content=json.dumps(body), headers={"Content-Type": "application/json"}
        )
        assert sent.status_code == status, sent.text
        said.append(sent.json()["detail"])

    space = _space(client, "Fog")["id"]
    url = f"/api/topic-spaces/{space}"
    _patch(client, space, items={"upsert": [_note("n1"), _note("n2")]})
    with _full(monkeypatch):
        refused("PATCH", url, 422, items={"upsert": [_note("n3")]})
        refused("PATCH", url, 422, edges={"upsert": [_edge("e1", "n1", "n2")]})
        frame = {"id": "f", "x": 0, "y": 0, "width": 1, "height": 1}
        refused("PATCH", url, 422, frames={"upsert": [frame]})
    for rows in (
        {"items": {"upsert": [_note("n1"), _note("n1")]}},
        {"items": {"upsert": [_note("n1", attrs={"n": 10**400})]}},
        {"items": {"upsert": [_note("n1", attrs={"a": "x" * 17_000})]}},
        {"items": {"upsert": [_note("n1", label="x")]}},
        {"items": {"upsert": [_note("n1", ref_object_id="h1")]}},
        {
            "items": {
                "upsert": [
                    {"id": "c1", "kind": "paper", "ref_paper_id": "p", "title": "t", "x": 0, "y": 0}
                ]
            }
        },
        {"edges": {"upsert": [_edge("e1", "n1", "n1")]}},
        {"attrs": _nested(33)},
    ):
        refused("PATCH", url, 422, **rows)
    refused("POST", f"{url}/items", 422, items=[{"kind": "free", "frame_id": "nope"}])
    refused("POST", f"{url}/items", 422, items=[{"kind": "paper"}])
    refused("POST", f"{url}/items", 422, items=[{"kind": "paper", "ref_paper_id": "nope"}])
    refused("POST", f"{url}/items", 422, items=[{"kind": "free", "label": "x"}])
    refused("POST", "/api/topic-spaces", 422, title="t", collection_id="nope")
    refused("GET", "/api/topic-spaces/nope", 404)
    with monkeypatch.context() as patched:
        patched.setattr(topic_spaces, "MAX_BODY_BYTES", 10)
        refused("PATCH", url, 413, title="a title longer than ten bytes")
    sent = client.patch(url, content=b"{", headers={"Content-Type": "application/json"})
    said.append(sent.json()["detail"])
    return said


def _warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What an import says about canvas rows it left out, one of each kind."""
    item = _rows("topic_space_items")[0]
    frame = {
        **{k: item[k] for k in ("space_id", "x", "y", "created_at", "updated_at")},
        **{"id": "f9", "title": "", "width": 1, "height": 1, "color": None, "binding_json": "{}"},
    }
    edge = {
        **{k: item[k] for k in ("space_id", "created_at", "updated_at")},
        **{"id": "e9", "from_item_id": "n1", "to_item_id": "n2", "from_side": None},
        **{"to_side": None, "kind": "supports", "label": "", "attrs_json": "{}"},
    }
    tables = {
        "topic_space_frames": [frame],
        "topic_space_items": [
            {**item, "id": "n9"},
            {**item, "id": "bad", "kind": "claim"},
            {**item, "id": "ahead", "updated_at": 1e300},
        ],
        "topic_space_edges": [edge],
    }
    merge = Merge(tables, Path("."), False, [], {}, [], [])
    with _full(monkeypatch), closing(main.connect()) as db, db:
        canvas_domain.merge(db, merge)
    assert len(merge.warnings) == 5, merge.warnings
    return merge.warnings


def test_the_canvas_refusals_and_import_warnings_read_in_english_and_japanese(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages = [*_details(client, monkeypatch), *_warnings(monkeypatch)]
    assert all(HAN.search(text) for text in messages), "each is stored in Chinese"
    for language in ("en", "ja"):
        for text in messages:
            shown = _shown(text, language)
            assert _translated(text, shown, language), (language, text, shown)
