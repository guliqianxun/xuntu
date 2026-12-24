"""The cloud services have no default address: without one, nothing is sent (#107).

Earlier versions had a default whose service never went online. Wherever that address is still
found, it counts as left blank. Requests stop inside the process here; keys are fake.
"""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from test_key_address_binding import (  # noqa: F401
    ASK_AGAIN,
    CALLS,
    KEY,
    NEW_KEY,
    Service,
    _pdf,
    configure,
    isolated,
    new,
    profile,
    save_keys,
    told,
)

from xuntu import main
from xuntu.core import ai_provider
from xuntu.core.ai_provider import (
    DEFAULT_GOOGLE_ORIGIN,
    AIProviderError,
    resolve_ai_api_key,
    resolve_role_model_config,
)
from xuntu.migration.bundle import _import_settings

RETIRED = ai_provider.RETIRED_CLOUD_HOST
SPELLINGS = (f"https://{RETIRED}", f"HTTP://{RETIRED.upper()}:8443/v1", f"https://{RETIRED}./v1/x")
NO_ADDRESS = "没有填写"


@pytest.fixture(autouse=True)
def left(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What would have left this machine: requests to other hosts, and names looked up."""
    found: list[str] = []
    here = {"127.0.0.1", "localhost", "testserver"}
    for transport, name in (
        (httpx2.HTTPTransport, "handle_request"),
        (httpx2.AsyncHTTPTransport, "handle_async_request"),
    ):

        def stop(self: Any, request: Any, real: Any = getattr(transport, name)) -> Any:
            if request.url.host in here:
                return real(self, request)
            found.append(f"{request.method} {request.url}")
            raise httpx2.ConnectError("stopped by the test", request=request)

        monkeypatch.setattr(transport, name, stop)
    look_up = socket.getaddrinfo

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host in here:
            return look_up(host, *args, **kwargs)
        found.append(f"lookup {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return found


def _stored(**changes: Any) -> None:
    """Settings as an earlier version left them, written past today's checks."""
    with closing(main.connect()) as db, db:
        row = db.execute("SELECT value FROM application_settings").fetchone()
        values = {**json.loads(row[0]), **changes}
        db.execute("UPDATE application_settings SET value=?", (json.dumps(values),))


def _upload(client: TestClient, tmp_path: Path) -> str:
    answer = client.post(
        "/api/papers/upload?filename=paper.pdf",
        headers={"Content-Type": "application/pdf"},
        content=_pdf(tmp_path).read_bytes(),
    )
    return str(answer.json()["id"])


def _settled(ident: str) -> dict[str, Any]:
    for _ in range(100):
        paper = main.get_paper(ident)
        if paper["state"] not in ("queued", "parsing"):
            break
        time.sleep(0.1)
    return dict(paper)


def _use_everything(client: TestClient, tmp_path: Path) -> list[str]:
    """Each thing a reader can do that uses the service; what they were told."""
    values = client.get("/api/settings").json()["values"]
    gateway = profile("m1", "", "xuntu_cloud")
    answers = [
        client.post(f"/api/settings/{path}", json=body).text
        for path, body in (
            ("parser-check", {**values, "parser_mode": "cloud_only"}),
            ("parser-check", {**values, "parser_mode": "cloud_hybrid"}),
            ("model-check", gateway),
            ("list-models", {"provider": "xuntu_cloud", "profile_id": "m1"}),
        )
    ]
    ident = _upload(client, tmp_path)
    for mode in (None, "cloud_hybrid", "cloud_only"):
        client.post(f"/api/papers/{ident}/parse", json={"mode": mode, "force": True})
        answers.append(str(_settled(ident).get("error")))
    return answers + [told(call, tmp_path) for call in CALLS.values()]


GATEWAY = {
    "ai_models": [profile("m1", "", "xuntu_cloud")],
    "ai_roles": {f"{role}_profile_id": "m1" for role in ("vlm", "agent", "synthesis")},
}


@pytest.mark.parametrize("key", ["no key", "environment key"])
@pytest.mark.parametrize(
    "chosen",
    [{}, {"parser_mode": "cloud_hybrid"}, {"parser_mode": "cloud_only"}, GATEWAY],
    ids=["defaults", "cloud_hybrid", "cloud_only", "gateway"],
)
def test_without_an_address_nothing_is_sent(
    chosen: dict[str, Any],
    key: str,
    left: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if key == "environment key":
        monkeypatch.setenv("XUNTU_CLOUD_API_KEY", KEY)
    with TestClient(main.app) as client:
        _stored(**chosen)
        shown = client.get("/api/settings").json()
        assert "xuntu_cloud" not in shown["default_origins"]
        assert shown["values"]["parser_mode"] == chosen.get("parser_mode", "local_vlm")
        answers = _use_everything(client, tmp_path)
        assert left == []
        assert all(NO_ADDRESS in answer for answer in answers[:4]), answers[:4]
        assert "XUNTU_CLOUD_BASE_URL" in answers[0] and "XUNTU_CLOUD_BASE_URL" in answers[2]
        assert KEY not in "".join(answers)


@pytest.mark.parametrize("address", SPELLINGS, ids=["plain", "capitals and port", "final dot"])
@pytest.mark.parametrize("where", ["settings", "single fields", "environment"])
def test_the_earlier_default_counts_as_left_blank(
    where: str, address: str, left: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XUNTU_CLOUD_API_KEY", KEY)
    if where == "environment":
        monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", address)
        monkeypatch.setenv("XUNTU_CLOUD_ALLOWED_ORIGINS", f"https://{RETIRED}")
    with TestClient(main.app) as client:
        if where == "settings":
            other = {**profile("m2", address), "supports_vision": False}
            models = [profile("m1", address, "xuntu_cloud"), other]
            roles = {"vlm_profile_id": "m1", "agent_profile_id": "m1", "synthesis_profile_id": "m2"}
            _stored(
                parser_mode="cloud_hybrid",
                cloud_parse_url=address,
                ai_models=models,
                ai_roles=roles,
            )
        elif where == "single fields":
            _stored(vlm_provider="xuntu_cloud", vlm_url=address, model_url=address, model_name="m")
        else:
            _stored(parser_mode="cloud_only", **GATEWAY)
        assert RETIRED not in client.get("/api/settings").text.lower()
        answers = _use_everything(client, tmp_path)
        assert left == []
        assert all(NO_ADDRESS in answer for answer in answers[:4]), answers[:4]
        assert "XUNTU_CLOUD_BASE_URL" in answers[0] and "XUNTU_CLOUD_BASE_URL" in answers[2]


@pytest.mark.parametrize(
    ("provider", "variables", "goes_to"),
    [
        ("xuntu_cloud", {"CLOUD_ALLOWED_ORIGINS": "{old}", "CLOUD_BASE_URL": "{own}"}, "{own}"),
        ("xuntu_cloud", {"CLOUD_ALLOWED_ORIGINS": "{old},{own}"}, "{own}"),
        ("google", {"VLM_BASE_URL": "{old}"}, DEFAULT_GOOGLE_ORIGIN),
        ("google", {"VLM_ALLOWED_ORIGINS": "{old}"}, DEFAULT_GOOGLE_ORIGIN),
        (
            "openai_compatible",
            {"MODEL_ALLOWED_ORIGINS": "{old}", "MODEL_BASE_URL": "{own}"},
            "{own}",
        ),
        ("xuntu_cloud", {}, None),
        ("xuntu_cloud", {"CLOUD_ALLOWED_ORIGINS": "{old}"}, None),
        ("xuntu_cloud", {"CLOUD_ALLOWED_ORIGINS": " , ", "CLOUD_BASE_URL": "{own}"}, None),
    ],
)
def test_the_earlier_default_in_a_variable_counts_as_left_blank(
    provider: Any, variables: dict[str, str], goes_to: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = "https://own.example.com"
    for name in ("XUNTU_CLOUD_API_KEY", "GEMINI_API_KEY", "XUNTU_MODEL_API_KEY"):
        monkeypatch.setenv(name, KEY)
    for name, value in variables.items():
        monkeypatch.setenv(f"XUNTU_{name}", value.format(old=SPELLINGS[0], own=own))
    if goes_to:
        assert resolve_ai_api_key(provider, goes_to.format(own=own), scope="model") == KEY
    else:
        with pytest.raises(AIProviderError, match=" XUNTU_CLOUD_BASE_URL"):
            resolve_ai_api_key(provider, own)


def test_the_earlier_default_in_a_migration_package_counts_as_left_blank(left: list[str]) -> None:
    package = {
        "ai_models": [profile("m1", SPELLINGS[0], "xuntu_cloud")],
        "ai_roles": {"agent_profile_id": "m1"},
        "vlm_url": SPELLINGS[0],
        "model_url": SPELLINGS[0],
    }
    with TestClient(main.app) as client:
        _import_settings(main.SETTINGS, json.dumps(package).encode())
        assert RETIRED not in client.get("/api/settings").text
        assert left == []


def test_a_saved_key_is_entered_again_for_the_readers_own_address(
    new: Service,  # noqa: F811
    left: list[str],
    tmp_path: Path,
) -> None:
    """The earlier default counts as left blank in the key records too."""
    kept = {
        "xuntu_cloud_api_key": KEY,
        "key_origins": {"xuntu_cloud_api_key": [f"https://{RETIRED}"]},
        "profile_keys": {"m1": KEY},
        "profile_key_origins": {"m1": [f"https://{RETIRED}"]},
    }
    main.DATA.mkdir(parents=True)
    (main.DATA / ".credentials.json").write_text(json.dumps(kept), encoding="utf-8")
    with TestClient(main.app) as client:
        _stored(parser_mode="cloud_only", **GATEWAY)
        shown = client.get("/api/settings").json()
        assert shown["credential_origins"] == {"xuntu_cloud_api_key": []}
        assert shown["profile_credential_origins"] == {"m1": []}
        _use_everything(client, tmp_path)
        assert left == []

        gateway = profile("m1", new.url, "xuntu_cloud")
        configure(client, gateway, parser_mode="cloud_only", cloud_parse_url=new.url)
        for path, body in (
            ("parser-check", client.get("/api/settings").json()["values"]),
            ("model-check", gateway),
        ):
            refused = client.post(f"/api/settings/{path}", json=body)
            assert refused.status_code == 502
            assert ASK_AGAIN in refused.json()["detail"]
        assert new.requests == []

        service = {"provider": "xuntu_cloud", "base_url": new.url}
        save_keys(
            client,
            xuntu_cloud_api_key=NEW_KEY,
            profile_keys={"m1": NEW_KEY},
            key_services={"xuntu_cloud_api_key": service},
            profile_key_services={"m1": service},
        )
        assert client.post("/api/settings/model-check", json=gateway).status_code == 200
        ident = _upload(client, tmp_path)
        assert client.post(f"/api/papers/{ident}/parse", json={}).status_code == 202
        _settled(ident)
        assert len(new.requests) > 1 and set(new.requests) == {NEW_KEY}
        assert left == []


@pytest.mark.parametrize("provider", ["cloud_only", "cloud_hybrid", "local_vlm"])
def test_a_parse_that_was_running_ends_without_an_address(
    provider: str, left: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job keeps the settings it was started with, and goes on with them after a restart."""
    monkeypatch.setenv("XUNTU_CLOUD_API_KEY", KEY)
    address = f"https://{RETIRED}/v1"
    with TestClient(main.app) as client:
        ident = _upload(client, tmp_path)
        values = main.SETTINGS.read()["values"]
        digest = main.get_paper(ident)["sha256"]
    job = {
        "token": "t",
        "paper_id": ident,
        "provider": provider,
        "source_sha256": digest,
        "state": "parsing",
        "settings": {
            **values,
            "parser_mode": provider,
            "cloud_parse_url": address,
            "cloud_upload_on_miss": True,
            **GATEWAY,
            "ai_models": [profile("m1", address, "xuntu_cloud")],
        },
    }
    with closing(main.connect()) as db, db:
        db.execute("INSERT INTO parse_jobs VALUES (?,?)", (ident, json.dumps(job)))
        paper = {**main.get_paper(ident), "state": "parsing"}
        db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), ident))
    with TestClient(main.app):
        ended = _settled(ident)
        assert left == []
        assert ended["state"] == "error"
        assert NO_ADDRESS in ended["error"]


def test_parsing_without_a_cloud_address(
    new: Service,  # noqa: F811
    left: list[str],
    tmp_path: Path,
) -> None:
    with TestClient(main.app) as client:
        ident = _upload(client, tmp_path)
        configure(client, profile("m1", new.url), parser_mode="cloud_only")
        refused = client.post(f"/api/papers/{ident}/parse", json={})
        assert refused.status_code == 422
        assert NO_ADDRESS in refused.json()["detail"] and "解析服务" in refused.json()["detail"]
        assert new.requests == []

        # With a model of the reader's own, that one parses it.
        configure(client, profile("m1", new.url), parser_mode="cloud_hybrid")
        started = client.post(f"/api/papers/{ident}/parse", json={})
        assert started.status_code == 202
        assert started.json()["parse_service_url"] == new.url
        _settled(ident)
        assert new.requests
        assert left == []


@pytest.mark.parametrize("address", ["", SPELLINGS[0], "cloud.example.com"])
def test_a_gateway_without_an_address_does_not_stand_in_the_way(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XUNTU_CLOUD_BASE_URL", address)
    values: dict[str, Any] = {
        "ai_models": [
            profile("m1", "", "xuntu_cloud"),
            profile("m2", "https://models.example.com/v1"),
        ],
        "ai_roles": {},
    }
    assert resolve_role_model_config(values, "agent").profile_id == "m2"
    if address != "cloud.example.com":  # not an address at all: refused when it is used
        with pytest.raises(AIProviderError, match=NO_ADDRESS):
            resolve_role_model_config({**values, "ai_roles": {"vlm_profile_id": "m1"}}, "vlm")


def test_only_that_one_host_is_refused() -> None:
    check: Callable[[str], Any] = ai_provider.endpoint_origin
    for address in SPELLINGS:
        with pytest.raises(AIProviderError, match=NO_ADDRESS):
            check(address)
    for host in (f"eu.{RETIRED}", f"{RETIRED}.example.com", RETIRED.partition(".")[2]):
        assert check(f"https://{host}/v1")[1] == host
