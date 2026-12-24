"""Invariant: a stored or environment model key is read in one place, which checks where it goes.

Rule: AGENTS.md §4「网络与解析安全边界」. `resolve_ai_api_key()` in core/ai_provider.py compares the
address a request goes to with the one the key was saved for (#95). Code that reads the key any
other way skips that comparison, so only core/ai_provider.py may read it.
"""

from __future__ import annotations

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "xuntu"
ALLOWED = {"core/ai_provider.py", "core/credentials.py"}
READERS = {
    "get_local_credential",
    "read_credentials",
    "read_local_credentials",
    "read_profile_credentials",
}
KEY_VARIABLES = {
    *(f"XUNTU_{name}_API_KEY{end}" for name in ("VLM", "MODEL", "CLOUD") for end in ("", "_FILE")),
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "DEEPSEEK_API_KEY",
}


def _name(node: ast.expr) -> str:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def violations(source: str) -> list[int]:
    """Lines that read a model key. OpenAlex's key goes to one fixed address and is not one."""
    found: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and _name(node.func) in READERS:
            first = node.args[0] if node.args else None
            if not (isinstance(first, ast.Constant) and first.value == "openalex_api_key"):
                found.append(node.lineno)
        elif isinstance(node, ast.Constant) and node.value in KEY_VARIABLES:
            found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):  # under another name the call would not be seen
            if any(alias.asname and alias.name in READERS for alias in node.names):
                found.append(node.lineno)
    return found


def test_only_the_provider_module_reads_model_keys() -> None:
    found = {
        path: lines
        for file in SOURCE.rglob("*.py")
        if (path := file.relative_to(SOURCE).as_posix()) not in ALLOWED
        and (lines := violations(file.read_text(encoding="utf-8")))
    }
    assert found == {}, "use resolve_ai_api_key(provider, address, ...)"


def test_the_check_sees_each_way_to_read_a_key() -> None:
    assert violations("key = get_local_credential('model_api_key')") == [1]
    assert violations("key = credentials.read_credentials().profile_keys[pid]") == [1]
    assert violations("key = os.environ['XUNTU_MODEL_API_KEY']") == [1]
    assert violations("from xuntu.core.credentials import read_credentials as rc") == [1]
    assert violations("key = get_local_credential('openalex_api_key')") == []
