from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "build_sidecar",
    Path(__file__).resolve().parents[1] / "apps" / "desktop" / "scripts" / "build_sidecar.py",
)
assert SPEC and SPEC.loader
build_sidecar = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_sidecar)


def test_freezing_pins_hash_seed_and_timestamps(monkeypatch: pytest.MonkeyPatch) -> None:
    def last_commit(cmd: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        assert cmd[:2] == ["git", "log"]
        return subprocess.CompletedProcess(cmd, 0, stdout="1797591076\n")

    monkeypatch.setattr(build_sidecar.subprocess, "run", last_commit)
    env = build_sidecar.reproducible_env({"PATH": "x"})
    assert env == {"PATH": "x", "PYTHONHASHSEED": "0", "SOURCE_DATE_EPOCH": "1797591076"}

    given = build_sidecar.reproducible_env({"SOURCE_DATE_EPOCH": "1700000000"})
    assert given["SOURCE_DATE_EPOCH"] == "1700000000"
    empty = build_sidecar.reproducible_env({"SOURCE_DATE_EPOCH": ""})
    assert empty["SOURCE_DATE_EPOCH"] == "1797591076", "an empty value is not a timestamp"


def test_without_git_the_build_still_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_git(*_a: object, **_k: object) -> object:
        raise FileNotFoundError("git")

    monkeypatch.setattr(build_sidecar.subprocess, "run", no_git)
    assert build_sidecar.reproducible_env({}) == {"PYTHONHASHSEED": "0"}
    assert build_sidecar.reproducible_env({"SOURCE_DATE_EPOCH": ""}) == {"PYTHONHASHSEED": "0"}
