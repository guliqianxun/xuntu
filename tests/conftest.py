"""Keep API lifespan tests independent of an already running local workbench."""

import pytest

from xuntu.reader import annotations


@pytest.fixture(autouse=True)
def isolated_experiment_root(tmp_path, monkeypatch):
    # Individual experiment tests populate their own projects. The default
    # must never claim the real service's lock or inspect its annotation data.
    root = tmp_path / "isolated-experiments"
    root.mkdir()
    monkeypatch.setattr(annotations, "ROOT", root)
    monkeypatch.setenv("XUNTU_EXPERIMENTS_ROOT", str(root))
