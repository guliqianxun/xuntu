"""Invariant: a model's address and whose key goes with it are handed over as one object (#94).

Rule: docs/architecture.md「数据在入口认一次」. `resolve_role_model_config()` makes a `ModelConnection`
out of the settings, and whoever calls a model passes that on. Passed one by one, the address could
come from one place and the owner of the key from another, or one of them be left out; the same if
a caller filled in such an object itself.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src" / "xuntu"
TAKE_ONE = {"build_pydantic_ai_model", "check_ai_connection", "list_ai_models"}
#: Where one is filled in: from the settings, and from the form the reader is trying out.
MAKERS = {"core/ai_provider.py", "core/settings.py"}
WHERE_TO = {"provider", "base_url", "profile_id", "scope"}


def _name(node: ast.expr) -> str:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def _one_object(call: ast.Call | None) -> bool:
    if call is None:  # handed on, for something else to call
        return False
    given = [*call.args, *call.keywords]
    unpacked = any(isinstance(g, ast.Starred) or getattr(g, "arg", "") is None for g in given)
    return len(given) == 1 and not unpacked


def loose(source: str, maker: bool = False) -> list[int]:
    """Lines that give one of them anything but one object, or fill in such an object."""
    found: list[int] = []
    tree = ast.parse(source)
    calls = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)):
            name, call = _name(node), calls.get(id(node))
            if name in TAKE_ONE and not _one_object(call):
                found.append(node.lineno)
            elif call and not maker:
                named = {keyword.arg for keyword in call.keywords}
                if name == "ModelConnection" or (name == "replace" and named & WHERE_TO):
                    found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):  # under another name the call would not be seen
            if any(a.asname and a.name in {*TAKE_ONE, "ModelConnection"} for a in node.names):
                found.append(node.lineno)
    return found


def test_a_model_is_called_with_one_object() -> None:
    found = {
        path: lines
        for file in SOURCE.rglob("*.py")
        if (path := file.relative_to(SOURCE).as_posix())
        and (lines := loose(file.read_text(encoding="utf-8"), maker=path in MAKERS))
    }
    assert found == {}, "pass the ModelConnection that resolve_role_model_config() returns"


@pytest.mark.parametrize(
    "call",
    [
        "build_pydantic_ai_model(provider=p, model_name=m, base_url=url)",
        "build_pydantic_ai_model(connection, base_url=url)",
        "build_pydantic_ai_model(connection, url)",
        "ai_provider.check_ai_connection(**config)",
        "list_ai_models(*parts)",
        "asyncio.to_thread(list_ai_models, p, url)",
        "from xuntu.core.ai_provider import build_pydantic_ai_model as build",
        "build_pydantic_ai_model(ModelConnection(provider=p, base_url=url))",
        "build_pydantic_ai_model(replace(connection, base_url=url))",
    ],
)
def test_each_way_to_pass_them_one_by_one_is_caught(call: str) -> None:
    assert loose(call) == [1]


@pytest.mark.parametrize("given", ["replace(connection, timeout=60)", "connection=connection"])
def test_one_object_is_let_through(given: str) -> None:
    assert loose(f"build_pydantic_ai_model({given})") == []


def test_only_the_settings_fill_one_in() -> None:
    assert loose("check_ai_connection(ModelConnection(provider=p))", maker=True) == []
