"""Tests for selection-driven AI role/title quick-suggest API."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pydantic_ai
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pypdf import PdfWriter

from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore
from xuntu.knowledge import selection_assist as sa
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library.paper_store import PaperStore
from xuntu.reader.paper_reader import create_paper_reader_router


def _setup_paper(tmp_path):
    def connect():
        db = sqlite3.connect(tmp_path / "xuntu.sqlite3")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    with closing(connect()) as db, db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        SettingsStore.initialize(
            db,
            RuntimeSettings(
                parser_mode="local_vlm",
                vlm_provider="openai_compatible",
                vlm_url="http://127.0.0.1:11434/v1",
                vlm_model="qwen2.5vl:7b",
            ),
        )
        WorkbenchStore.initialize(db)

    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    pdf_path = tmp_path / "sample.pdf"
    writer.write(pdf_path)
    paper = PaperStore(tmp_path, connect).import_snapshot(
        pdf_path, {"title": "Advection Diffusion Forecasting", "filename": "sample.pdf"}
    )

    def get_paper(ident):
        with closing(connect()) as db:
            return json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )

    app = FastAPI()
    app.include_router(
        create_paper_reader_router(
            data_root=lambda: tmp_path,
            get_paper=get_paper,
            evidence_sources=lambda _: [],
            workbench=WorkbenchStore(connect=connect, data_root=lambda: tmp_path),
            settings=SettingsStore(connect),
        )
    )
    return connect, paper, app


def test_selection_assist_route_returns_clamped_suggestion(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    _, paper, app = _setup_paper(tmp_path)

    fake_output = sa.SelectionSuggestion(
        recommended_target="evidence",
        relation_kind="supports",
        inbox_kind="observation",
        note_kind="reason",
        attribution="paper",
        title="Table 2 对比结果支持多模态耦合优势",
        statement="实验表 2 显示，在 3 小时预报窗口内误差降低 12.4%。",
        matched_claim_index=99,  # Out-of-bounds index must be clamped to None
    )
    fake_model = FunctionModel(
        lambda messages, info: ModelResponse(parts=[TextPart(fake_output.model_dump_json())])
    )
    original_fn = sa.suggest_selection_role
    monkeypatch.setattr(
        sa,
        "suggest_selection_role",
        lambda **kwargs: original_fn(**kwargs, model_override=fake_model),
    )

    with TestClient(app) as client:
        resp = client.post(
            f"/api/papers/{paper['id']}/ai-suggest-selection",
            json={
                "quote": "Table 2 shows a 12.4% MSE reduction at 3h lead time.",
                "page": 5,
                "existing_claims": ["物理耦合速度场有效"],
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["recommended_target"] == "evidence"
        assert data["relation_kind"] == "supports"
        assert data["inbox_kind"] == "observation"
        assert data["title"] == "Table 2 对比结果支持多模态耦合优势"
        assert "12.4%" in data["statement"]
        assert data["matched_claim_index"] is None


def test_selection_assist_unconfigured_model_returns_422(tmp_path):
    connect, paper, app = _setup_paper(tmp_path)
    SettingsStore(connect).save(SettingsChange(version=1, values=RuntimeSettings()))

    with TestClient(app) as client:
        resp = client.post(
            f"/api/papers/{paper['id']}/ai-suggest-selection",
            json={"quote": "Sample quote"},
        )
        assert resp.status_code == 422


def _translate_with(monkeypatch: pytest.MonkeyPatch, output: sa.SelectionTranslation) -> list[str]:
    """Route the translate call through a fake model; returns the prompts it was sent."""
    sent: list[str] = []

    def reply(messages, info):
        sent.append(str(messages[-1].parts[-1].content))
        return ModelResponse(parts=[TextPart(output.model_dump_json())])

    original_fn = sa.translate_selection
    monkeypatch.setattr(
        sa,
        "translate_selection",
        lambda **kwargs: original_fn(**kwargs, model_override=FunctionModel(reply)),
    )
    return sent


def test_translate_selection_keeps_only_terms_found_in_the_quote(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    _, paper, app = _setup_paper(tmp_path)
    quote = "The benchmark is built upon the Harbor framework, a containerized evaluation toolkit."
    sent = _translate_with(
        monkeypatch,
        sa.SelectionTranslation(
            translation=" 这个基准建立在 Harbor 框架之上，它是一套容器化的评测工具包。 ",
            terms=[
                sa.GlossTerm(term="Harbor", sense="一个评测框架", is_name=True),
                sa.GlossTerm(term="containerized", sense="容器化的"),
                sa.GlossTerm(term="CONTAINERIZED", sense="重复"),
                sa.GlossTerm(term="Terminal-Bench", sense="不在选区里", is_name=True),
            ],
        ),
    )
    with TestClient(app) as client:
        resp = client.post(
            f"/api/papers/{paper['id']}/translate-selection",
            json={"quote": quote, "context": "1 Introduction"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["translation"] == "这个基准建立在 Harbor 框架之上，它是一套容器化的评测工具包。"
    # A name carries no explanation (the model has no source for one); a term not in the quote
    # and a repeated term are dropped.
    assert data["terms"] == [
        {"term": "Harbor", "sense": "", "is_name": True},
        {"term": "containerized", "sense": "容器化的", "is_name": False},
    ]
    assert quote in json.loads(sent[0])["quote"]


def test_translate_selection_of_one_word_lists_no_terms(tmp_path, monkeypatch: pytest.MonkeyPatch):
    _, paper, app = _setup_paper(tmp_path)
    _translate_with(
        monkeypatch,
        sa.SelectionTranslation(
            translation="验证器", terms=[sa.GlossTerm(term="Verifier", sense="验证器")]
        ),
    )
    with TestClient(app) as client:
        resp = client.post(
            f"/api/papers/{paper['id']}/translate-selection", json={"quote": "verifier"}
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["terms"] == []


def test_translate_selection_refuses_a_local_only_document(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    connect, paper, app = _setup_paper(tmp_path)
    sent = _translate_with(monkeypatch, sa.SelectionTranslation(translation="不该出现"))
    with closing(connect()) as db, db:
        changed = db.execute(
            "UPDATE materials SET visibility_policy = 'local_only' WHERE id = ?", (paper["id"],)
        ).rowcount
    assert changed == 1
    with TestClient(app) as client:
        resp = client.post(
            f"/api/papers/{paper['id']}/translate-selection", json={"quote": "verifier"}
        )
    assert resp.status_code == 409
    assert "仅限本地" in resp.json()["detail"]
    assert sent == []


def test_translate_selection_unconfigured_model_returns_422(tmp_path):
    connect, paper, app = _setup_paper(tmp_path)
    SettingsStore(connect).save(SettingsChange(version=1, values=RuntimeSettings()))
    with TestClient(app) as client:
        resp = client.post(
            f"/api/papers/{paper['id']}/translate-selection", json={"quote": "verifier"}
        )
    assert resp.status_code == 422


def test_a_changed_timeout_reaches_the_next_translation(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """The kept client was made with the old timeout; the reader has just changed it."""
    connect, paper, app = _setup_paper(tmp_path)
    timeouts: list[int] = []

    class FakeClient:
        async def aclose(self):
            pass

    def fake_build(connection):
        timeouts.append(connection.timeout)
        answer = sa.SelectionTranslation(translation="验证器").model_dump_json()
        model = FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart(answer)]))
        return model, FakeClient(), {"provider": "fake", "model": "fake"}

    monkeypatch.setattr(sa, "build_pydantic_ai_model", fake_build)
    monkeypatch.setattr(sa, "_warm", None)
    store = SettingsStore(connect)
    with TestClient(app) as client:
        for seconds in (40, 20):
            now = store.read()
            values = RuntimeSettings(**{**now["values"], "vlm_timeout": seconds})
            store.save(SettingsChange(version=now["version"], values=values))
            url = f"/api/papers/{paper['id']}/translate-selection"
            assert client.post(url, json={"quote": "verifier"}).status_code == 200
    assert timeouts == [40, 20]


def test_translate_selection_keeps_one_warm_client_and_drops_it_on_failure(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """A new connection to the provider costs seconds, so 译 reuses its client between requests."""
    _, paper, app = _setup_paper(tmp_path)
    built: list[dict] = []
    closed: list[int] = []
    asked: list[dict] = []
    fail = {"next": False}

    class FakeClient:
        async def aclose(self):
            closed.append(id(self))

    def reply(messages, info):
        if fail["next"]:
            fail["next"] = False
            raise RuntimeError("connection reset")
        return ModelResponse(
            parts=[TextPart(sa.SelectionTranslation(translation="验证器").model_dump_json())]
        )

    def fake_build(connection):
        built.append(connection)
        return FunctionModel(reply), FakeClient(), {"provider": "fake", "model": "fake"}

    class SpyAgent(pydantic_ai.Agent):
        def __init__(self, *args, **kwargs):
            asked.append(dict(kwargs["model_settings"]))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(sa, "build_pydantic_ai_model", fake_build)
    monkeypatch.setattr(pydantic_ai, "Agent", SpyAgent)
    monkeypatch.setattr(sa, "_warm", None)
    url = f"/api/papers/{paper['id']}/translate-selection"
    with TestClient(app) as client:
        assert client.post(url, json={"quote": "verifier"}).status_code == 200
        assert client.post(url, json={"quote": "verifier"}).status_code == 200
        assert len(built) == 1 and closed == []
        assert built[0].keepalive_expiry > 60
        # The reader is waiting on a selection: no reasoning pass before a translation.
        assert asked[0]["thinking"] is False

        fail["next"] = True
        assert client.post(url, json={"quote": "verifier"}).status_code == 422
        assert len(closed) == 1
        assert client.post(url, json={"quote": "verifier"}).status_code == 200
        assert len(built) == 2


@pytest.mark.parametrize(
    ("interface", "target", "into", "already"),
    [
        ("zh", None, "Simplified Chinese", "Chinese, translate it into English"),
        ("ja", None, "Japanese", "Japanese, translate it into English"),
        ("en", None, "English", "English, restate it in simpler English"),
        ("en", "zh", "Simplified Chinese", "Chinese, translate it into English"),
        ("zh", "en", "English", "English, translate it into Chinese"),
        ("ja", "zh", "Simplified Chinese", "Chinese, translate it into Japanese"),
    ],
)
def test_translation_language_can_differ_from_the_interface(
    monkeypatch: pytest.MonkeyPatch, interface: str, target: str | None, into: str, already: str
):
    monkeypatch.setattr(sa, "current_locale", lambda: interface)
    text = sa._translate_instructions(target)
    assert f"the `quote` in {into}, faithful" in text
    assert already in " ".join(text.split())
