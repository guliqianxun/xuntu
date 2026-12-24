"""What the page asks for first is declared on its routes (#94): `/api/papers`,
`/api/papers/{ident}` and `/api/bootstrap` answer what they say, and a paper comes with every field
the page's own `LibraryPaper` reads."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, get_args, get_type_hints

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from pypdf import PdfWriter
from test_bootstrap_and_static import _library, _seed
from test_custom_fields import _tier_field, _version

from xuntu import main
from xuntu.core import paper_records

PAGE_TYPES = Path(__file__).parents[1] / "apps/web/src/library/library-state.ts"
# All that can be stored about a paper and shown.
EVERYTHING: dict[str, Any] = {
    "id": "everything",
    "title": "全的一篇",
    "filename": "a.pdf",
    "origin_url": "https://example.org/a.pdf",
    "source_format": "pdf",
    "parent_paper_id": None,
    "sha256": "0" * 64,
    "page_count": 9,
    "pdf_detached": True,
    "created_at": 2.0,
    "updated_at": 3.0,
    "last_opened_at": 4.0,
    "author": "甲",
    "authors": ["甲", "乙"],
    "year": 2020,
    "venue": "刊",
    "issn": ["1234-5678"],
    "doi": "10.1000/a",
    "arxiv_id": "2001.00001",
    "abstract": "摘要",
    "citation_key": "a2020",
    "state": "error",
    "error": "解析失败",
    "parser_provider": "mineru",
    "parse_service_url": "https://example.org",
    "parse_uncertain": True,
    "parse_progress": {"done_pages": 1, "total_pages": 9},
    "parse_provenance": {"provider": "mineru"},
    "block_count": 3,
    "source_count": 2,
    "companion_html": {"status": "ready", "fetched_at": 5.0, "error": None},
}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """A library with something in every part of the three answers."""
    root = tmp_path_factory.mktemp("answers")
    with pytest.MonkeyPatch.context() as patch:
        for name, empty in (("CATALOG", {}), ("CATALOG_COLLECTIONS", []), ("LIBRARY_STATUS", {})):
            patch.setattr(main, name, empty)
        client = _library(root, patch)
        _seed(root, client)

        def send(method: str, path: str, **body: Any) -> Any:
            response = client.request(method, f"/api{path}", json=body)
            assert response.status_code < 300, response.text
            return response.json()

        with closing(main.connect()) as db, db:
            paper_records.save(db, EVERYTHING)
            for ident in ("by-rule", "cleared"):
                paper_records.save(db, {"id": ident, "title": ident, "venue": "刊"})
        send("POST", "/field-groups", base_version=_version(client), name="期刊", key="journals")
        _tier_field(client, group_key="journals")
        rule = {"match_kind": "venue_norm", "pattern": "刊", "value": "q1"}
        rules = {"base_version": _version(client), "mode": "replace", "rules": [rule]}
        send("PUT", "/fields/tier/lookup-rules", **rules)
        send("PUT", "/papers/everything/fields", values={"tier": "q2", "tags": ["雾"]})
        send("PUT", "/papers/cleared/fields", values={"tier": None})
        send("PUT", "/papers/everything/verdict", verdict="flawed", reason="样本只有一季")
        there = client.get("/api/organization").json()
        [collection] = there["collections"]
        version = {"base_version": there["version"]}
        send("PUT", "/papers/everything/collections", **version, collection_ids=[collection["id"]])
        # One from the folder of papers, which says where it was found there.
        folder = root / "library" / "近刊"
        folder.mkdir()
        writer = PdfWriter()
        writer.add_blank_page(width=500, height=700)
        writer.write(folder / "甲 - 2023 - 海雾.pdf")
        send("POST", "/library/refresh")
        [found] = client.get("/api/library").json()["items"]
        send("POST", "/papers", library_id=found["id"])
        yield client


def _declared(path: str) -> Any:
    """The type the GET route of this path says it answers."""
    routes = [route for route in main.app.routes if getattr(route, "path", None) == path]
    return next(route.response_model for route in routes if "GET" in route.methods)


def _page_reads() -> set[str]:
    """The fields of the page's `LibraryPaper`; a line of it this does not know fails."""
    after = PAGE_TYPES.read_text(encoding="utf-8").split("export type LibraryPaper = {\n")[1]
    fields, end = re.split(r"^(\}.*)$", after, maxsplit=1, flags=re.MULTILINE)[:2]
    lines = [
        line for line in re.findall(r"^  (\S.*)$", fields, re.MULTILINE) if line[0] not in "/}"
    ]
    names = [re.match(r"(\w+)\??:", line) for line in lines]
    assert end == "};" and all(names), f"write it plainly, or teach this to read it: {lines}"
    return {name[1] for name in names if name}


def test_every_field_the_page_reads_is_declared() -> None:
    fields = _page_reads()
    assert {"id", "venue_key", "parse_provenance"} <= fields, "the first, one between, the last"
    [paper] = get_args(_declared("/api/papers"))
    assert fields - get_type_hints(paper).keys() == set()


def test_a_paper_with_everything_comes_with_every_field_the_page_reads(client: TestClient) -> None:
    listed = {paper["id"]: paper for paper in client.get("/api/papers").json()}["everything"]
    alone = client.get("/api/papers/everything").json()
    assert _page_reads() - listed.keys() == set()
    assert _page_reads() - alone.keys() == {"critique"}, "only the list brings the verdict"


@pytest.mark.parametrize("path", ["/api/papers", "/api/papers/{ident}", "/api/bootstrap"])
def test_an_answer_is_what_its_route_declares(client: TestClient, path: str) -> None:
    """Nothing of another type, nothing missing, and nothing that is not declared: that would be
    gone after reading it as the declared type."""
    answer = client.get(path.replace("{ident}", "everything")).json()
    declared = TypeAdapter(_declared(path))
    assert declared.dump_python(declared.validate_python(answer, strict=True)) == answer


def test_the_library_behind_these_answers_leaves_nothing_empty(client: TestClient) -> None:
    body = client.get("/api/bootstrap").json()
    fields = {paper["id"]: paper["custom_fields"].get("tier") for paper in body["papers"]}
    assert [fields[ident]["source"] for ident in ("everything", "cleared", "by-rule")] == [
        "manual",
        "manual_clear",
        "rule",
    ]
    assert body["organization"]["collections"] and body["organization"]["memberships"]
    assert body["custom_fields"]["groups"] and body["rss_summary"]["feeds"]
    assert body["latex_macros"]
