"""A saved model key goes only to the service address it was saved for (#95).

Every request goes to servers on 127.0.0.1 that record the key they were sent; keys are fake.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.core.ai_provider import (
    AIProviderError,
    ModelConnection,
    build_pydantic_ai_model,
    list_ai_models,
    resolve_ai_api_key,
    resolve_role_model_config,
)
from xuntu.knowledge import critique_review, graph_synthesis, multi_paper, selection_assist
from xuntu.library.metadata_extractor import enrich_paper_metadata
from xuntu.parsing.cloud_parse import CloudParseClient
from xuntu.parsing.document import inspect_pdf
from xuntu.parsing.local_vlm import LocalVlmParser
from xuntu.parsing.vlm_bbox_loop import refine_material_bbox_loop
from xuntu.reader.figure_editor import recognize_formula_from_png

KEY = "sk-fake-original-1234"
NEW_KEY = "sk-fake-entered-again-5678"
ASK_AGAIN = "重新填写"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class Service:
    """A model service that answers nothing useful and remembers which keys it was sent."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        service = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                sent = self.headers.get("x-goog-api-key") or self.headers.get("Authorization", "")
                service.requests.append(sent.removeprefix("Bearer "))
                listing = self.path.split("?")[0].endswith("/models")
                body = b'{"data":[{"id":"m"}]}' if listing else b'{"error":{"message":"no"}}'
                self.send_response(200 if listing else 400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self._server.server_port}"
        self.url = f"{self.origin}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def old() -> Iterator[Service]:
    service = Service()
    yield service
    service.close()


@pytest.fixture
def new() -> Iterator[Service]:
    service = Service()
    yield service
    service.close()


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_machine(tmp_path, monkeypatch, "here")
    for name in ("VLM", "MODEL", "CLOUD"):
        for suffix in ("API_KEY", "API_KEY_FILE", "BASE_URL", "ALLOWED_ORIGINS"):
            monkeypatch.delenv(f"XUNTU_{name}_{suffix}", raising=False)
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "DEEPSEEK_API_KEY", "XUNTU_ZOTERO_DB"):
        monkeypatch.delenv(name, raising=False)


def use_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    data, library = tmp_path / name / "data", tmp_path / name / "library"
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    return data


def profile(ident: str, url: str, provider: str = "openai_compatible") -> dict[str, Any]:
    return {
        "id": ident,
        "name": f"配置 {ident}",
        "provider": provider,
        "base_url": url,
        "model_name": "m",
        "timeout": 30,
        "supports_vision": True,
    }


def configure(client: TestClient, *profiles: dict[str, Any], **changes: Any) -> None:
    current = client.get("/api/settings").json()
    first = profiles[0]["id"] if profiles else None
    values = {
        **current["values"],
        "ai_models": list(profiles),
        "ai_roles": {
            f"{role}_profile_id": first
            for role in ("vlm", "agent", "synthesis")  # one configuration does everything
        },
        **changes,
    }
    saved = client.put("/api/settings", json={"version": current["version"], "values": values})
    assert saved.status_code == 200, saved.text


def save_keys(client: TestClient, **body: Any) -> dict[str, Any]:
    saved = client.put("/api/settings/credentials", json=body)
    assert saved.status_code == 200, saved.text
    return saved.json()


#: The same key saved for one configuration, and saved as the one several configurations share.
KEY_KINDS: dict[str, dict[str, Any]] = {
    "own": {"profile_keys": {"m1": KEY}},
    "shared": {"vlm_api_key": KEY},
}


def _pdf(tmp_path: Path) -> Path:
    path = tmp_path / "paper.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(path)
    return path


def _ask_agent(values: dict[str, Any], tmp_path: Path) -> Any:
    from pydantic_ai import Agent

    model, _, _ = main.PI_AGENT._resolve_model()
    return asyncio.run(Agent(model).run("hello"))


def _synthesis(values: dict[str, Any]) -> ModelConnection:
    return resolve_role_model_config(values, "synthesis")


def _translate(values: dict[str, Any], tmp_path: Path) -> Any:
    async def once() -> Any:
        try:
            return await selection_assist.translate_selection(
                paper={"title": "t"},
                body=selection_assist.TranslateSelectionRequest(quote="anchor"),
                settings=values,
            )
        finally:
            await selection_assist._drop_warm()

    return asyncio.run(once())


def _no_lookup(url: str) -> str:
    raise OSError("offline")


def _parse(values: dict[str, Any], tmp_path: Path) -> Any:
    pdf = _pdf(tmp_path)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    return LocalVlmParser(values).parse_pdf(pdf, inspect_pdf(pdf), digest)


#: The nine places that build a model, and the connection check. Each gives back what the reader
#: would be told, or raises it.
CALLS: dict[str, Callable[[dict[str, Any], Path], Any]] = {
    "pi_agent": _ask_agent,
    "critique_review": lambda values, tmp: asyncio.run(
        critique_review._run_review_agent(
            title="t", checks=[], units=[], model_cfg=_synthesis(values), model_override=None
        )
    ),
    "graph_synthesis": lambda values, tmp: asyncio.run(
        graph_synthesis._run_synthesis_agent(
            paper_title="t", units=[], model_cfg=_synthesis(values)
        )
    ),
    "multi_paper": lambda values, tmp: asyncio.run(
        multi_paper._run_comparison_agent(
            matrix_title="t", focus="", rows=[], pool=[], model_cfg=_synthesis(values)
        )
    ),
    "selection_assist": _translate,
    "metadata_extractor": lambda values, tmp: enrich_paper_metadata(
        pdf_path=_pdf(tmp), paper={}, settings_values=values, http_get=_no_lookup
    ),
    "local_vlm": _parse,
    "vlm_bbox_loop": lambda values, tmp: asyncio.run(
        refine_material_bbox_loop(
            pdf_path=_pdf(tmp), page_index=0, kind="figure", settings_values=values
        )
    )["reason"],
    "figure_editor": lambda values, tmp: asyncio.run(
        recognize_formula_from_png(PNG, settings_values=values)
    ),
    "connection_check": lambda values, tmp: LocalVlmParser(values).check(),
}


def told(call: Callable[[dict[str, Any], Path], Any], tmp_path: Path) -> str:
    """Make the call with the settings as they are now; what it answered or refused with."""
    try:
        return str(call(main.SETTINGS.read()["values"], tmp_path))
    except Exception as error:
        return str(error)


@pytest.mark.parametrize("kind", KEY_KINDS)
@pytest.mark.parametrize("name", CALLS)
def test_a_changed_address_gets_no_key(
    name: str, kind: str, old: Service, new: Service, tmp_path: Path
) -> None:
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, **KEY_KINDS[kind])
        told(CALLS[name], tmp_path)
        assert set(old.requests) == {KEY}, "the address the key was saved for"

        configure(client, profile("m1", new.url))
        answer = told(CALLS[name], tmp_path)
        assert new.requests == []
        assert ASK_AGAIN in answer
        assert KEY not in answer


def test_metadata_extraction_says_why_it_was_refused(
    old: Service, new: Service, tmp_path: Path
) -> None:
    """The other nine turn a refusal into an answer already; this route has to as well."""
    with TestClient(main.app, raise_server_exceptions=False) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, profile_keys={"m1": KEY})
        configure(client, profile("m1", new.url))
        uploaded = client.post(
            "/api/papers/upload?filename=paper.pdf",
            headers={"Content-Type": "application/pdf"},
            content=_pdf(tmp_path).read_bytes(),
        )
        assert uploaded.status_code < 300, uploaded.text
        refused = client.post(f"/api/papers/{uploaded.json()['id']}/metadata/extract")
        assert refused.status_code == 409, refused.text
        assert ASK_AGAIN in refused.json()["detail"]
        assert new.requests == []


@pytest.mark.parametrize(
    ("provider", "shared"),
    [
        ("google", "google_api_key"),
        ("deepseek", "deepseek_api_key"),
        ("xuntu_cloud", "xuntu_cloud_api_key"),
    ],
)
def test_every_provider_keeps_its_shared_key_at_home(
    provider: str, shared: str, old: Service, new: Service
) -> None:
    with TestClient(main.app) as client:
        # The cloud key is also for the parsing service, so that has to be at the same address.
        configure(client, profile("m1", old.url, provider), cloud_parse_url=old.url)
        save_keys(client, **{shared: KEY})
        listed = {"provider": provider, "base_url": old.url, "profile_id": "m1"}
        assert client.post("/api/settings/list-models", json=listed).status_code == 200
        assert old.requests == [KEY]

        configure(client, profile("m1", new.url, provider))
        refused = client.post("/api/settings/list-models", json={**listed, "base_url": new.url})
        assert refused.status_code == 502
        assert ASK_AGAIN in refused.json()["detail"]
        assert new.requests == []


def test_cloud_parsing_gets_no_key_at_a_changed_address(old: Service, new: Service) -> None:
    with TestClient(main.app) as client:
        configure(client, parser_mode="cloud_only", cloud_parse_url=old.url)
        save_keys(client, xuntu_cloud_api_key=KEY)
        assert CloudParseClient(main.SETTINGS.read()["values"]).api_key == KEY

        configure(client, parser_mode="cloud_only", cloud_parse_url=new.url)
        with pytest.raises(Exception, match=ASK_AGAIN):
            CloudParseClient(main.SETTINGS.read()["values"])

        # A cloud configuration at the new address with a key of its own is enough.
        configure(client, profile("c1", new.url, "xuntu_cloud"), cloud_parse_url=new.url)
        save_keys(client, profile_keys={"c1": NEW_KEY})
        assert CloudParseClient(main.SETTINGS.read()["values"]).api_key == NEW_KEY


@pytest.mark.parametrize("kind", KEY_KINDS)
def test_an_imported_package_moves_no_key(
    kind: str, old: Service, new: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_machine(tmp_path, monkeypatch, "other")
    with TestClient(main.app) as client:
        configure(client, profile("m1", new.url))
        package = client.get("/api/migration/export?scope=metadata").content

    use_machine(tmp_path, monkeypatch, "here")
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, **KEY_KINDS[kind])
        imported = client.post(
            "/api/migration/import?include_settings=true",
            headers={"Content-Type": "application/zip"},
            content=package,
        )
        assert imported.status_code == 200, imported.text
        assert KEY not in imported.text
        pending = imported.json().get("settings_pending")
        if pending:  # shown first: the settings are still the ones from before
            assert main.SETTINGS.read()["values"]["ai_models"][0]["base_url"] == old.url
            taken = client.put(
                "/api/settings",
                json={"version": pending["version"], "values": pending["values"]},
            )
            assert taken.status_code == 200, taken.text
        assert main.SETTINGS.read()["values"]["ai_models"][0]["base_url"] == new.url

        answers = {name: told(call, tmp_path) for name, call in CALLS.items()}
        assert new.requests == []
        assert [name for name, answer in answers.items() if ASK_AGAIN not in answer] == []
        assert pending["needs_key"] == [{"id": "m1", "name": "配置 m1", "address": new.origin}]
        assert imported.json()["settings_applied"] is False


def test_a_package_that_moves_no_key_is_applied_at_once(
    old: Service, new: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_machine(tmp_path, monkeypatch, "other")
    with TestClient(main.app) as client:
        # m1 stays where it is; m2 is new here and there is no key for it to move.
        configure(client, profile("m1", old.url), profile("m2", new.url), vlm_timeout=77)
        package = client.get("/api/migration/export?scope=metadata").content

    use_machine(tmp_path, monkeypatch, "here")
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, profile_keys={"m1": KEY})
        imported = client.post(
            "/api/migration/import?include_settings=true",
            headers={"Content-Type": "application/zip"},
            content=package,
        ).json()
        assert imported["settings_applied"] is True
        assert imported["settings_pending"] is None
        assert len(main.SETTINGS.read()["values"]["ai_models"]) == 2


def _import(client: TestClient, package: bytes) -> dict[str, Any]:
    imported = client.post(
        "/api/migration/import?include_settings=true",
        headers={"Content-Type": "application/zip"},
        content=package,
    )
    assert imported.status_code == 200, imported.text
    return imported.json()


def test_the_preview_tells_configurations_with_one_name_apart(
    old: Service, new: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """m1 has no key for the new address already; that must not hide that m2 loses its own."""
    first, second = profile("m1", new.url), profile("m2", old.url)
    first["name"] = second["name"] = "同名"
    use_machine(tmp_path, monkeypatch, "other")
    with TestClient(main.app) as client:
        configure(client, first, {**second, "base_url": new.url})
        package = client.get("/api/migration/export?scope=metadata").content
    use_machine(tmp_path, monkeypatch, "here")
    with TestClient(main.app) as client:
        configure(client, {**first, "base_url": old.url}, second)
        save_keys(client, profile_keys={"m1": KEY, "m2": KEY})
        configure(client, first, second)
        pending = _import(client, package)["settings_pending"]
        assert [item["id"] for item in pending["needs_key"]] == ["m2"]


def test_the_preview_covers_every_use_of_a_configuration(
    old: Service, new: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text model lists its models with the other environment key than it answers with."""
    text = {**profile("m1", old.url), "supports_vision": False}
    use_machine(tmp_path, monkeypatch, "other")
    with TestClient(main.app) as client:
        configure(client, {**text, "base_url": new.url})
        package = client.get("/api/migration/export?scope=metadata").content
    use_machine(tmp_path, monkeypatch, "here")
    monkeypatch.setenv("XUNTU_VLM_API_KEY", KEY)
    monkeypatch.setenv("XUNTU_VLM_BASE_URL", old.url)
    with TestClient(main.app) as client:
        configure(client, text)
        pending = _import(client, package)["settings_pending"]
        assert [item["id"] for item in pending["needs_key"]] == ["m1"]


def test_the_preview_says_when_cloud_parsing_is_switched_on_without_its_key(
    old: Service, new: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = profile("m1", old.url, "xuntu_cloud")
    use_machine(tmp_path, monkeypatch, "other")
    with TestClient(main.app) as client:
        configure(client, gateway, parser_mode="cloud_only")
        package = client.get("/api/migration/export?scope=metadata").content
    use_machine(tmp_path, monkeypatch, "here")
    with TestClient(main.app) as client:
        # The package does not say where that is: here the server's environment does.
        monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", new.url)
        configure(client, gateway)
        service = {"provider": "xuntu_cloud", "base_url": old.url}
        save_keys(client, xuntu_cloud_api_key=KEY, key_services={"xuntu_cloud_api_key": service})
        pending = _import(client, package)["settings_pending"]
        assert pending["needs_key"] == [{"id": "", "name": "云端解析", "address": new.origin}]


def test_a_key_entered_again_works_at_the_new_address(
    old: Service, new: Service, tmp_path: Path
) -> None:
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, profile_keys={"m1": KEY})

        # The settings page sends the key first, with the address on screen, then the settings.
        service = {"provider": "openai_compatible", "base_url": new.url}
        saved = save_keys(
            client, profile_keys={"m1": NEW_KEY}, profile_key_services={"m1": service}
        )
        assert saved["profile_credential_origins"] == {"m1": [new.origin]}
        assert ASK_AGAIN in told(CALLS["connection_check"], tmp_path), "still configured for old"

        configure(client, profile("m1", new.url))
        for call in CALLS.values():
            told(call, tmp_path)
        assert old.requests == []
        assert set(new.requests) == {NEW_KEY}
        assert len(new.requests) >= len(CALLS)


def test_a_new_shared_key_is_for_one_address(old: Service, new: Service) -> None:
    with TestClient(main.app) as client:
        configure(client, profile("g1", old.url, "google"), profile("g2", new.url, "google"))
        saved = save_keys(
            client,
            google_api_key=KEY,
            key_services={"google_api_key": {"provider": "google", "base_url": old.url}},
        )
        assert saved["credential_origins"] == {"google_api_key": [old.origin]}
        assert resolve_ai_api_key("google", old.url, profile_id="g1") == KEY
        with pytest.raises(AIProviderError, match=ASK_AGAIN):
            resolve_ai_api_key("google", new.url, profile_id="g2")

        # An address left blank is the provider's own.
        saved = save_keys(
            client,
            google_api_key=KEY,
            key_services={"google_api_key": {"provider": "google", "base_url": ""}},
        )
        official = "https://generativelanguage.googleapis.com"
        assert saved["credential_origins"] == {"google_api_key": [official]}
        assert saved["default_origins"]["google"] == official


def test_the_address_of_a_key_cannot_be_changed_without_the_key(old: Service, new: Service) -> None:
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, profile_keys={"m1": KEY}, vlm_api_key=KEY)
        service = {"provider": "openai_compatible", "base_url": new.url}
        for body in (
            {"profile_key_services": {"m1": service}},
            {"key_services": {"vlm_api_key": service}},
            {"profile_keys": {}, "profile_key_services": {"m1": service}},
        ):
            assert client.put("/api/settings/credentials", json=body).status_code == 422
        assert client.get("/api/settings").json()["profile_credential_origins"] == {
            "m1": [old.origin]
        }

        # A key typed before its address is filled in is not kept for an unknown one.
        blank = {"provider": "openai_compatible", "base_url": ""}
        refused = client.put(
            "/api/settings/credentials",
            json={"profile_keys": {"m1": NEW_KEY}, "profile_key_services": {"m1": blank}},
        )
        assert refused.status_code == 422
        assert NEW_KEY not in refused.text
        assert resolve_ai_api_key("openai_compatible", old.url, profile_id="m1") == KEY


def test_a_key_saved_without_saying_where_goes_to_the_only_configuration_that_uses_it(
    old: Service, new: Service
) -> None:
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url), profile("m2", new.url))
        save_keys(client, profile_keys={"m1": KEY})
        saved = save_keys(client, vlm_api_key=NEW_KEY)  # m1 has its own: this can only be for m2
        assert saved["credential_origins"] == {"vlm_api_key": [new.origin]}


@pytest.mark.parametrize(
    "body",
    [
        {"profile_keys": {" m1 ": KEY}},
        {"profile_keys": {"m1": KEY, " m1 ": ""}},
        {"profile_keys": {" m1 ": "bad\nkey", "m1": KEY}},
        {"profile_keys": {"m1": KEY}, "profile_key_services": {"m1": "old", " m1 ": "new"}},
        {"vlm_api_key": KEY, "key_services": {"vlm_api_key": "old", " vlm_api_key ": "new"}},
    ],
)
def test_an_id_is_written_as_in_the_settings_or_nothing_is_saved(
    body: dict[str, Any], old: Service, new: Service
) -> None:
    """Were spaces taken off, one of two ids could replace the other without a word."""
    urls = {"old": old.url, "new": new.url}
    for field in {"profile_key_services", "key_services"} & body.keys():
        services = {
            ident: {"provider": "openai_compatible", "base_url": urls[which]}
            for ident, which in body[field].items()
        }
        body = {**body, field: services}
    with TestClient(main.app) as client:
        configure(client, profile("m1", old.url))
        save_keys(client, profile_keys={"m1": NEW_KEY})
        before = (main.DATA / ".credentials.json").read_bytes()
        refused = client.put("/api/settings/credentials", json=body)
        assert refused.status_code == 422
        assert KEY not in refused.text
        assert (main.DATA / ".credentials.json").read_bytes() == before


def test_which_configuration_uses_a_new_key_depends_on_the_keys_that_stay(
    old: Service, new: Service
) -> None:
    with TestClient(main.app) as client:
        configure(client, profile("g1", old.url, "google"), profile("m1", new.url))
        save_keys(client, google_api_key=KEY)
        saved = save_keys(client, vlm_api_key=KEY)  # g1 has the Google key: this is for m1
        assert saved["credential_origins"]["vlm_api_key"] == [new.origin]
        saved = save_keys(client, google_api_key=None, vlm_api_key=KEY)  # null: left as it is
        assert saved["credential_origins"]["vlm_api_key"] == [new.origin]

        # Taking the Google key away in the same request leaves two that would use this one.
        for gone in ("", "  "):
            save_keys(client, google_api_key=KEY)
            saved = save_keys(client, google_api_key=gone, vlm_api_key=KEY)
            assert saved["credential_origins"] == {"vlm_api_key": []}

        # The same for a configuration's own key, and for one that is only spaces.
        for gone in ("", "  "):
            save_keys(client, profile_keys={"g1": KEY})
            saved = save_keys(client, vlm_api_key=KEY)
            assert saved["credential_origins"] == {"vlm_api_key": [new.origin]}
            saved = save_keys(client, profile_keys={"g1": gone}, vlm_api_key=KEY)
            assert saved["credential_origins"] == {"vlm_api_key": []}


def _before_the_upgrade(keys: dict[str, Any], *profiles: dict[str, Any]) -> Path:
    """The files as a version without recorded addresses left them."""
    with TestClient(main.app) as client:
        configure(client, *profiles)
    path = main.DATA / ".credentials.json"
    path.write_text(json.dumps(keys), encoding="utf-8")
    return path


def test_keys_from_before_get_the_address_they_are_configured_for(
    old: Service, new: Service, tmp_path: Path
) -> None:
    path = _before_the_upgrade(
        {"vlm_api_key": "sk-fake-shared", "profile_keys": {"m1": KEY, "gone": "sk-fake-gone"}},
        profile("m1", old.url),
        profile("m2", old.url),
        profile("m3", new.url),
    )
    before = json.loads(path.read_text(encoding="utf-8"))

    with TestClient(main.app) as client:
        shown = client.get("/api/settings").json()
        assert shown["profile_credential_origins"] == {"m1": [old.origin], "gone": []}
        # Shared by m2 and m3, which have no key of their own: both keep working.
        assert sorted(shown["credential_origins"]["vlm_api_key"]) == sorted(
            [old.origin, new.origin]
        )
        after = json.loads(path.read_text(encoding="utf-8"))
        assert {name: after[name] for name in before} == before, "no key is lost or rewritten"
        for call in CALLS.values():
            told(call, tmp_path)
        assert set(old.requests) == {KEY}

        configure(client, profile("m1", new.url))
        assert ASK_AGAIN in told(CALLS["connection_check"], tmp_path)

    # Only the first start does this: a changed address is not taken as the key's own later.
    with TestClient(main.app) as client:
        assert ASK_AGAIN in told(CALLS["connection_check"], tmp_path)
        assert client.get("/api/settings").json()["profile_credential_origins"]["m1"] == [
            old.origin
        ]
    assert new.requests == []


@pytest.mark.parametrize(
    ("gateway", "mode", "addresses"),
    [
        (True, "local_vlm", ["gateway"]),  # parsing is local: the server's address is not in use
        (True, "cloud_only", ["gateway", "https://cloud.example.com"]),
        (False, "local_vlm", ["https://cloud.example.com"]),  # one paper can still be parsed there
    ],
)
def test_the_cloud_key_from_before_gets_only_addresses_in_use(
    gateway: bool,
    mode: str,
    addresses: list[str],
    old: Service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", "https://cloud.example.com/v1")
    path = _before_the_upgrade(
        {"xuntu_cloud_api_key": KEY}, profile("m1", old.url, "xuntu_cloud" if gateway else "google")
    )
    with TestClient(main.app) as client:
        configure(client, *main.SETTINGS.read()["values"]["ai_models"], parser_mode=mode)
    path.write_text(json.dumps({"xuntu_cloud_api_key": KEY}), encoding="utf-8")
    with TestClient(main.app) as client:
        shown = client.get("/api/settings").json()["credential_origins"]["xuntu_cloud_api_key"]
        assert shown == [old.origin if item == "gateway" else item for item in addresses]


def test_a_damaged_address_is_no_address(old: Service, new: Service) -> None:
    path = _before_the_upgrade({}, profile("m1", new.url))
    keys = {"vlm_api_key": KEY, "model_api_key": NEW_KEY}
    for damaged in ("not a list", ["not an address"], [None], None):
        origins = {"vlm_api_key": damaged, "model_api_key": [old.origin]}
        path.write_text(json.dumps({**keys, "key_origins": origins}), encoding="utf-8")
        with TestClient(main.app):
            # Not taken for a key from before, which would move it to the configured address.
            with pytest.raises(AIProviderError, match=ASK_AGAIN):
                resolve_ai_api_key("openai_compatible", new.url)
            assert resolve_ai_api_key("openai_compatible", old.url) == NEW_KEY

    keys = {"vlm_api_key": KEY, "profile_keys": {"m1": KEY}}
    for damaged in ("not a table", [old.origin], None):  # all of them at once
        both = {"key_origins": damaged, "profile_key_origins": damaged}
        path.write_text(json.dumps({**keys, **both}), encoding="utf-8")
        with TestClient(main.app):
            for ident in (None, "m1"):
                with pytest.raises(AIProviderError, match=ASK_AGAIN):
                    resolve_ai_api_key("openai_compatible", new.url, profile_id=ident)


@pytest.mark.parametrize(
    ("tables", "from_before"),
    [
        ({"key_origins": "not a table", "profile_key_origins": "not a table"}, False),
        ({"key_origins": None, "profile_key_origins": None}, False),
        ({}, True),
    ],
)
def test_saving_another_key_does_not_change_what_the_others_are(
    tables: dict[str, Any], from_before: bool, new: Service
) -> None:
    # m3 has no key of its own: the shared one would be for it.
    path = _before_the_upgrade({}, *(profile(ident, new.url) for ident in ("m1", "m2", "m3")))
    with TestClient(main.app) as client:
        keys = {"vlm_api_key": KEY, "openalex_api_key": KEY, "profile_keys": {"m1": KEY}}
        path.write_text(json.dumps({**keys, **tables}), encoding="utf-8")  # while running
        service = {"provider": "openai_compatible", "base_url": new.url}
        save_keys(client, profile_keys={"m2": NEW_KEY}, profile_key_services={"m2": service})
    with TestClient(main.app):  # only keys from before the upgrade get an address now
        stored = json.loads(path.read_text(encoding="utf-8"))
        origins = [new.origin] if from_before else []
        assert stored["key_origins"] == {"vlm_api_key": origins}  # OpenAlex has no address
        assert stored["profile_key_origins"] == {"m1": origins, "m2": [new.origin]}
        assert resolve_ai_api_key("openai_compatible", new.url, profile_id="m2") == NEW_KEY
        for ident in () if from_before else (None, "m1"):
            with pytest.raises(AIProviderError, match=ASK_AGAIN):
                resolve_ai_api_key("openai_compatible", new.url, profile_id=ident)


def test_keys_from_before_are_bound_next_to_a_damaged_or_incomplete_table(old: Service) -> None:
    path = _before_the_upgrade({}, profile("m1", old.url), profile("m2", old.url))
    keys = {"vlm_api_key": KEY, "profile_keys": {"m1": KEY}}
    for origins, shared, own in (
        ({"key_origins": "not a table"}, [], [old.origin]),
        ({"profile_key_origins": "not a table"}, [old.origin], []),
        ({"key_origins": {}, "profile_key_origins": {"other": []}}, [old.origin], [old.origin]),
    ):
        path.write_text(json.dumps({**keys, **origins}), encoding="utf-8")
        with TestClient(main.app) as client:
            shown = client.get("/api/settings").json()
            assert shown["credential_origins"] == {"vlm_api_key": shared}
            assert shown["profile_credential_origins"] == {"m1": own}


def test_a_key_file_that_cannot_be_updated_does_not_stop_the_start(
    old: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _before_the_upgrade({"profile_keys": {"m1": KEY}}, profile("m1", old.url))

    def refuse(*args: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr("xuntu.core.credentials.os.replace", refuse)
    with TestClient(main.app) as client:
        assert client.get("/api/health").status_code == 200
        assert ASK_AGAIN in told(CALLS["connection_check"], tmp_path)
    assert old.requests == []


def test_old_settings_without_configurations(old: Service, new: Service) -> None:
    """vlm_url / model_url, from before model configurations: each key keeps its own address."""
    with TestClient(main.app) as client:
        current = client.get("/api/settings").json()
        values = {
            **current["values"],
            "vlm_url": old.url,
            "vlm_model": "m",
            "model_url": new.url,
            "model_name": "m",
        }
        client.put("/api/settings", json={"version": current["version"], "values": values})
    (main.DATA / ".credentials.json").write_text(
        json.dumps({"vlm_api_key": KEY, "model_api_key": NEW_KEY}), encoding="utf-8"
    )
    with TestClient(main.app):
        assert resolve_ai_api_key("openai_compatible", old.url, scope="vlm") == KEY
        assert resolve_ai_api_key("openai_compatible", new.url, scope="model") == NEW_KEY
        with pytest.raises(AIProviderError, match=ASK_AGAIN):
            resolve_ai_api_key("openai_compatible", "https://elsewhere.example/v1")


def test_no_key_without_a_bound_address(old: Service) -> None:
    with TestClient(main.app) as client:
        save_keys(client, vlm_api_key=KEY, profile_keys={"m1": KEY})  # nothing is configured
        for ident in (None, "m1"):
            with pytest.raises(AIProviderError, match=ASK_AGAIN):
                resolve_ai_api_key("openai_compatible", old.url, profile_id=ident)
            with pytest.raises((AIProviderError, TypeError)):
                resolve_ai_api_key("openai_compatible", profile_id=ident)  # type: ignore[call-arg]
            with pytest.raises(AIProviderError):
                resolve_ai_api_key("openai_compatible", "", profile_id=ident)


@pytest.mark.parametrize("name", ["VLM", "MODEL"])
@pytest.mark.parametrize("from_file", [False, True])
def test_an_environment_key_without_an_address_is_not_sent(
    name: str, from_file: bool, old: Service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if from_file:
        (tmp_path / "key").write_text(KEY, encoding="utf-8")
        monkeypatch.setenv(f"XUNTU_{name}_API_KEY_FILE", str(tmp_path / "key"))
    else:
        monkeypatch.setenv(f"XUNTU_{name}_API_KEY", KEY)

    def probe() -> dict[str, Any]:
        return list_ai_models(ModelConnection(provider="openai_compatible", base_url=old.url))

    with pytest.raises(AIProviderError) as refused:
        probe()
    assert old.requests == []
    assert f"XUNTU_{name}_BASE_URL" in str(refused.value)
    assert KEY not in str(refused.value)

    monkeypatch.setenv(f"XUNTU_{name}_BASE_URL", old.url)
    probe()
    assert old.requests == [KEY]


def test_the_google_client_uses_the_address_that_was_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Google SDK reads this variable when it is given no address."""
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://elsewhere.example")
    model, client, meta = build_pydantic_ai_model(
        ModelConnection(provider="google", model_name="m")
    )
    try:
        assert "elsewhere.example" not in str(model.base_url)
        assert meta["endpoint_origin"].startswith("https://generativelanguage.googleapis.com")
    finally:
        asyncio.run(client.aclose())


def test_the_settings_page_learns_where_environment_keys_go(
    old: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(main.app) as client:

        def shown() -> dict[str, Any]:
            answer = client.get("/api/settings")
            assert KEY not in answer.text
            return answer.json()["environment_origins"]

        assert shown() == {}
        monkeypatch.setenv("GEMINI_API_KEY", KEY)
        official = ["https://generativelanguage.googleapis.com"]
        assert shown() == {"google": {"vlm": official, "model": official}}
        monkeypatch.delenv("GEMINI_API_KEY")

        monkeypatch.setenv("XUNTU_VLM_API_KEY", KEY)
        assert shown()["openai_compatible"] == {"vlm": []}
        monkeypatch.setenv("XUNTU_VLM_BASE_URL", old.url)
        assert shown()["openai_compatible"] == {"vlm": [old.origin]}
        assert "xuntu_cloud" not in shown()

        # The page still opens when the key's file cannot be read.
        monkeypatch.delenv("XUNTU_VLM_API_KEY")
        monkeypatch.setenv("XUNTU_VLM_API_KEY_FILE", str(main.DATA / "no such file"))
        assert shown()["openai_compatible"] == {"vlm": []}


@pytest.mark.parametrize(
    ("provider", "key", "prefix"),
    [
        ("google", "GEMINI_API_KEY", "XUNTU_VLM"),
        ("deepseek", "DEEPSEEK_API_KEY", "XUNTU_VLM"),
        ("xuntu_cloud", "XUNTU_CLOUD_API_KEY", "XUNTU_CLOUD"),
    ],
)
def test_a_refused_environment_key_names_the_variable_to_set(
    provider: Any, key: str, prefix: str, old: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(key, KEY)
    monkeypatch.setenv(f"{prefix}_ALLOWED_ORIGINS", " , ")
    with pytest.raises(AIProviderError, match=f" {prefix}_BASE_URL"):
        resolve_ai_api_key(provider, old.url)


@pytest.mark.parametrize(
    "url", ["https://@a.example/v1", "https://:@a.example", "https://a.example\\b"]
)
def test_an_address_that_browsers_read_differently_gets_no_key(url: str) -> None:
    with TestClient(main.app) as client:
        save_keys(
            client,
            vlm_api_key=KEY,
            key_services={
                "vlm_api_key": {"provider": "openai_compatible", "base_url": "https://a.example"}
            },
        )
        with pytest.raises(AIProviderError, match="服务地址源无效"):
            resolve_ai_api_key("openai_compatible", url)
