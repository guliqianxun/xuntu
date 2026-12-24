"""A bundle carries the reader's comparison matrices and review checks (#39).

A matrix spans papers: a partial bundle or a peer pull takes one only with all its papers, and an
import keeps one only when all its papers are here and its content reads back. Review checks
travel whole, like the verdict grades. The receiving side takes them when its own are still the
four it was seeded with; otherwise it keeps its own and adds the other side's own checks it lacks,
up to the editor's limit.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any

from fastapi.testclient import TestClient
from test_migration_compat import (  # noqa: F401  (library is a fixture)
    P1,
    P2,
    T0,
    W,
    _export,
    _import,
    _unzip,
    _zip,
    library,
    seed_library,
)
from test_migration_sync import HOME, LAPTOP, Machines, _annotate
from test_peer_sync import _pull, _seed, machines, peer  # noqa: F401  (fixtures)

from xuntu import main
from xuntu.knowledge.critique_review import DEFAULT_CHECKS
from xuntu.knowledge.multi_paper import list_comparison_matrices, save_comparison_matrix
from xuntu.migration.registry import collect_tables


def _cell(summary: str) -> dict[str, Any]:
    return {"summary": summary, "evidence_refs": [{"page": 1, "quote": summary}]}


MATRIX: dict[str, Any] = {
    "id": "cmp-fixture",
    "title": "两篇对比",
    "paper_ids": [P1, P2],
    "focus_question": "哪一篇的证据更稳？",
    "columns": [
        {"key": "approach", "label": "核心方法与路线", "is_custom": False},
        {"key": "my_col", "label": "我加的列", "is_custom": True},
    ],
    "rows": [
        {
            "paper_id": P1,
            "title": "Fixture paper one",
            "citation_key": "One",
            "cells": {"approach": _cell("甲"), "my_col": _cell("x")},
        },
        {
            "paper_id": P2,
            "title": "Fixture paper two",
            "citation_key": "Two",
            "cells": {"approach": _cell("乙"), "my_col": _cell("y")},
        },
    ],
    "synthesis_markdown": "**结论**：甲更稳。",
    "created_at": T0,
}
# A's checks: one preset edited, one preset kept, one of the reader's own.
EDITED = [
    {"key": "clarity", "label": "清楚", "look_for": "A 改过：术语第一次出现时有没有定义。"},
    dict(zip(("key", "label", "look_for"), DEFAULT_CHECKS[3], strict=True)),
    {"key": "data", "label": "数据", "look_for": "数据来源与样本量交代了吗。"},
]


def _checks(client: TestClient) -> list[dict[str, Any]]:
    got = client.get("/api/review-checks")
    assert got.status_code == 200, got.text
    return got.json()


def _put_checks(client: TestClient, checks: list[dict[str, Any]]) -> None:
    put = client.put("/api/review-checks", json={"checks": checks})
    assert put.status_code == 200, put.text


def _matrices() -> list[dict[str, Any]]:
    with closing(main.connect()) as db:
        return list_comparison_matrices(db)


def _retitle(title: str, updated_at: float) -> None:
    with closing(main.connect()) as db, db:
        db.execute("UPDATE comparison_matrices SET title = ?, updated_at = ?", (title, updated_at))


def _library_a(library) -> TestClient:  # noqa: F811
    client = library("a")
    seed_library(main.DATA)
    with closing(main.connect()) as db, db:
        save_comparison_matrix(db, MATRIX)
    _put_checks(client, EDITED)
    return client


def _empty_library(library, name: str) -> TestClient:  # noqa: F811
    client = library(name)
    main.init_db()
    return client


# --- B1: a whole-library bundle brings both ---------------------------------------------------


def test_a_whole_library_bundle_brings_matrices_and_edited_review_checks(library) -> None:  # noqa: F811
    a = _library_a(library)
    matrices, checks = _matrices(), _checks(a)
    bundle = _export(a)

    b = _empty_library(library, "b")
    summary = _import(b, bundle)

    assert summary["warnings"] == []
    assert _matrices() == matrices
    assert _checks(b) == checks


# --- B5: checks edited on both sides ----------------------------------------------------------


def test_checks_edited_here_stay_and_only_the_missing_ones_are_added(library) -> None:  # noqa: F811
    bundle = _export(_library_a(library))
    b = _empty_library(library, "b")
    mine = [{"key": "clarity", "label": "说清", "look_for": "B 改过的版本。"}]
    _put_checks(b, mine)

    _import(b, bundle)

    assert _checks(b) == [*mine, EDITED[2]]  # EDITED[1] is an untouched preset: not theirs


def test_added_checks_stop_at_the_editors_limit(library) -> None:  # noqa: F811
    bundle = _export(_library_a(library))
    b = _empty_library(library, "b")
    mine = [{"key": f"k{n}", "label": f"第{n}条", "look_for": ""} for n in range(9)]
    _put_checks(b, mine)

    summary = _import(b, bundle)

    assert [check["key"] for check in _checks(b)] == [*(c["key"] for c in mine), "clarity"]
    assert summary["warnings"] == ["已达审读标签上限（10 个），另有 1 个未导入"]
    _put_checks(b, _checks(b))  # what came in can still be saved from the editor


def test_presets_untouched_on_both_sides_stay_the_presets(library) -> None:  # noqa: F811
    bundle = _export(_empty_library(library, "a"))
    b = _empty_library(library, "b")
    preset = _checks(b)

    _import(b, bundle)

    assert len(preset) == 4 and _checks(b) == preset


def test_presets_and_an_own_check_from_there_replace_untouched_presets_here(
    library,  # noqa: F811
) -> None:
    a = _empty_library(library, "a")
    _put_checks(a, [*_checks(a), EDITED[2]])
    bundle = _export(a)
    b = _empty_library(library, "b")

    _import(b, bundle)

    assert _checks(b) == _checks(library("a"))


def test_a_preset_deleted_here_does_not_come_back_from_a_side_that_never_edited_it(
    library,  # noqa: F811
) -> None:
    a = _empty_library(library, "a")
    bundle = _export(a)  # its checks are the four presets, untouched
    b = _empty_library(library, "b")
    mine = [c for c in _checks(b) if c["key"] != "acceptability"]
    mine[0] = {**mine[0], "look_for": "B 改过的版本。"}
    _put_checks(b, mine)

    _import(b, bundle)

    assert _checks(b) == mine


# --- B4: a matrix goes only with all its papers -----------------------------------------------


def test_a_partial_bundle_takes_a_matrix_only_with_all_its_papers(library) -> None:  # noqa: F811
    library("a")
    seed_library(main.DATA)
    with closing(main.connect()) as db, db:
        save_comparison_matrix(db, {**MATRIX, "id": "cmp-one-web", "paper_ids": [P1, W]})
        save_comparison_matrix(db, {**MATRIX, "id": "cmp-one-two", "paper_ids": [P1, P2]})
    with closing(main.connect()) as db:
        db.row_factory = sqlite3.Row
        partial = collect_tables(db, include_agent=False, paper_ids={P1, W})
        whole = collect_tables(db, include_agent=False)

    assert [row["id"] for row in partial["comparison_matrices"]] == ["cmp-one-web"]
    assert {row["id"] for row in whole["comparison_matrices"]} == {"cmp-one-web", "cmp-one-two"}


def test_an_import_skips_matrices_it_cannot_hang_on_papers_here_or_read_back(library) -> None:  # noqa: F811
    manifest, tables, files = _unzip(_export(_library_a(library)))
    good = tables["comparison_matrices"][0]
    tables["comparison_matrices"] += [
        {**good, "id": "cmp-missing-paper", "paper_ids_json": json.dumps([P1, "not-here"])},
        {**good, "id": "cmp-broken-rows", "rows_json": "{not json"},
        {**good, "id": "cmp-not-a-list", "paper_ids_json": json.dumps({"id": P1})},
        {**good, "id": "cmp-no-time", "updated_at": "soon"},
        {**good, "id": "cmp-nan-time", "updated_at": float("nan")},
        {**good, "id": "cmp-bool-time", "updated_at": True},
        {**good, "id": "cmp-huge-time", "created_at": 10**400},
        {
            **good,
            "id": "cmp-row-of-another-paper",
            "rows_json": json.dumps([{"paper_id": "not-here", "authors": [123], "cells": {}}]),
        },
        {**good, "id": 'cmp-"quoted"'},
        {
            **good,
            "id": "cmp-nan-cell",
            "rows_json": good["rows_json"].replace('"page": 1', '"page": NaN'),
        },
        {
            **good,
            "id": "cmp-huge-cell",
            "rows_json": good["rows_json"].replace('"page": 1', '"page": 1e999'),
        },
        {**good, "id": "cmp-column-without-key", "columns_json": "[{}]"},
        {
            **good,
            "id": "cmp-cell-not-a-cell",
            "rows_json": json.dumps([{"paper_id": P1, "cells": {"approach": "bad"}}]),
        },
    ]
    tables["review_checks"].append({"key": "bad", "label": "", "look_for": "", "position": 9})

    b = _empty_library(library, "b")
    _import(b, _zip(manifest, tables, files))

    assert [matrix["id"] for matrix in _matrices()] == [good["id"]]
    assert "bad" not in {check["key"] for check in _checks(b)}
    # What came in can be listed, opened and exported.
    assert b.get("/api/comparisons").status_code == 200
    assert b.get(f"/api/comparisons/{good['id']}/export").status_code == 200


def test_a_bundle_whose_table_is_not_a_list_is_refused_and_changes_nothing(library) -> None:  # noqa: F811
    manifest, tables, files = _unzip(_export(_library_a(library)))
    b = _empty_library(library, "b")
    preset = _checks(b)
    for name in ("review_checks", "comparison_matrices"):
        bad = {**tables, name: 123}
        refused = b.post(
            "/api/migration/import",
            headers={"Content-Type": "application/zip"},
            content=_zip(manifest, bad, files),
        )
        assert refused.status_code == 422, refused.text
    assert (_matrices(), _checks(b)) == ([], preset)


def test_the_newer_side_of_a_matrix_wins_both_ways(library) -> None:  # noqa: F811
    a = _library_a(library)
    _retitle(MATRIX["title"], T0 + 10)
    older = _export(a)
    b = _empty_library(library, "b")
    _import(b, older)
    assert [matrix["title"] for matrix in _matrices()] == [MATRIX["title"]]

    _retitle("B 后来改的标题", T0 + 20)
    _import(b, older)  # the older copy comes again
    assert [matrix["title"] for matrix in _matrices()] == ["B 后来改的标题"]

    library("a")
    _retitle("A 最后改的标题", T0 + 30)
    newer = _export(a)
    library("b")
    _import(b, newer)
    assert [matrix["title"] for matrix in _matrices()] == ["A 最后改的标题"]


# --- Peer sync: the same rules over /api/sync/pull --------------------------------------------


def test_a_peer_pull_brings_the_checks_and_a_matrix_whose_papers_all_come(
    machines: Machines,  # noqa: F811
    peer,  # noqa: F811
) -> None:
    trip, pdfs, _ = _seed(machines)
    with machines.on(HOME) as home:
        made = home.post("/api/comparisons", json={"paper_ids": pdfs[:2], "title": "出差对比"})
        assert made.status_code == 201, made.text
        _put_checks(home, EDITED)
        checks = _checks(home)

    _pull(machines, LAPTOP, trip)  # every paper is new there: all come, and the matrix with them
    with machines.on(LAPTOP) as laptop:
        assert [m["title"] for m in laptop.get("/api/comparisons").json()["items"]] == ["出差对比"]
        assert _checks(laptop) == checks

    # The known boundary (#39): a pull takes only papers whose records changed. A renamed matrix
    # whose other paper did not change stays behind until both come in one pull.
    with machines.on(HOME) as home:
        _retitle("改过名的对比", T0 * 2)
        _annotate(home, pdfs[0], a="new on home")
    _pull(machines, LAPTOP, trip)
    with machines.on(LAPTOP) as laptop:
        assert [m["title"] for m in laptop.get("/api/comparisons").json()["items"]] == ["出差对比"]


# --- B2: a bundle from before #39 ------------------------------------------------------------


def test_a_bundle_without_either_table_leaves_both_as_they_are(library) -> None:  # noqa: F811
    manifest, tables, files = _unzip(_export(_library_a(library)))
    del tables["comparison_matrices"], tables["review_checks"]
    b = _empty_library(library, "b")
    preset = _checks(b)

    _import(b, _zip(manifest, tables, files))

    assert _matrices() == []
    assert _checks(b) == preset
