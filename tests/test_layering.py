"""Ratchet for backend dependency direction: imports must point down the layer order."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "xuntu"
# Stable cores first, volatile shells last. Top-level modules (main, data_migration,
# desktop_sidecar) form the application shell and may import anything.
LAYERS = ["core", "parsing", "library", "reader", "knowledge", "agent"]

# Known upward imports, frozen so the debt cannot grow. Delete an entry when its import
# is removed; never add one.
KNOWN_UPWARD = {
    ("core/settings.py", "parsing"),
    ("library/paper_store.py", "knowledge"),
    ("library/rss_feeds.py", "reader"),
    ("library/zotero_import_enricher.py", "knowledge"),
    ("library/zotero_import_enricher.py", "reader"),
    ("parsing/arxiv_companion.py", "library"),
    ("parsing/parse_artifacts.py", "library"),
    ("parsing/parse_jobs.py", "library"),
    ("parsing/token_graph.py", "library"),
    ("reader/paper_reader.py", "knowledge"),
    ("reader/pdf_annotations.py", "knowledge"),
    ("reader/web_reader.py", "knowledge"),
}


def upward_imports() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC)
        if len(rel.parts) < 2 or rel.parts[0] not in LAYERS:
            continue
        rank = LAYERS.index(rel.parts[0])
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for name in names:
                parts = name.split(".")
                if parts[0] != "xuntu" or len(parts) < 2:
                    continue
                if parts[1] not in LAYERS or LAYERS.index(parts[1]) > rank:
                    found.add((rel.as_posix(), parts[1]))
    return found


def test_backend_imports_point_down_the_layer_order() -> None:
    actual = upward_imports()
    assert actual - KNOWN_UPWARD == set(), "new upward import: depend on a lower layer instead"
    assert KNOWN_UPWARD - actual == set(), "debt paid: remove these entries from KNOWN_UPWARD"
