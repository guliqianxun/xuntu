"""A paper's record is checked where it comes in (#94). One stored wrong affects only itself: every
other paper, and everything read across the library, is as before. A wrong value is refused when it
is written or imported, and the refusal names the paper."""

from __future__ import annotations

import io
import json
import socket
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.reader import annotations

NAN = float("nan")
# Fields no version knows yet, of every JSON kind.
UNKNOWN = {
    "x_text": "以后的版本写的 𝒳 🌫 \u2028",
    "x_int": 2**60,
    "x_float": 0.1,
    "x_flag": False,
    "x_null": None,
    "x_list": [1, 2.5, "三", None, [], {"deep": [True]}],
    "x_object": {"名字": {"a": 1.0, "b": []}, "": 0},
}


class Library(NamedTuple):
    client: TestClient
    one: str  # the paper these tests store wrong
    two: str
    web: str

    def stored(self, ident: str) -> Any:
        with closing(main.connect()) as db:
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (ident,)).fetchone()
        return json.loads(row[0])

    def store(self, ident: str, payload: str | bytes) -> None:
        """Past every check, as an older version or a damaged disk would leave it."""
        value = "CAST(? AS TEXT)" if isinstance(payload, bytes) else "?"
        with closing(main.connect()) as db, db:
            db.execute(f"UPDATE papers SET payload = {value} WHERE id = ?", (payload, ident))

    def change(self, ident: str, **fields: Any) -> None:
        self.store(ident, json.dumps(self.stored(ident) | fields))

    def listed(self) -> dict[str, Any]:
        papers = self.client.get("/api/papers")
        assert papers.status_code == 200, papers.text
        return {paper["id"]: paper for paper in papers.json()}

    def export(self) -> dict[str, bytes]:
        response = self.client.get("/api/migration/export?scope=metadata")
        assert response.status_code == 200, response.text
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            return {name: bundle.read(name) for name in bundle.namelist()}

    def take_in(self, files: dict[str, bytes]) -> dict[str, Any]:
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as bundle:
            for name, content in files.items():
                bundle.writestr(name, content)
        response = self.client.post(
            "/api/migration/import",
            content=packed.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        assert response.status_code == 200, response.text
        return response.json()


def _pdf(width: int) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=800)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _open(patch: pytest.MonkeyPatch, root: Path) -> TestClient:
    (root / "library").mkdir(parents=True)
    patch.setattr(main, "DATA", root / "data")
    patch.setattr(main, "LIBRARY", root / "library")
    patch.setattr(main, "CATALOG", {})
    patch.setattr(main, "CATALOG_COLLECTIONS", [])
    patch.setattr(main, "LIBRARY_STATUS", {})
    patch.setattr(annotations, "ROOT", root / "experiments")
    patch.delenv("XUNTU_ZOTERO_DB", raising=False)
    public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
    patch.setattr(socket, "getaddrinfo", lambda *_, **__: [public])

    def no_network(*_: Any, **__: Any) -> None:
        raise OSError("no network in tests")

    patch.setattr(socket, "create_connection", no_network)
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Library]:
    root = tmp_path_factory.mktemp("paper-records")
    with pytest.MonkeyPatch.context() as patch, _open(patch, root) as client:
        ids = [
            client.post(
                f"/api/papers/upload?filename={name}.pdf&parse=false",
                content=_pdf(width),
                headers={"Content-Type": "application/pdf"},
            ).json()["id"]
            for name, width in (("one", 600), ("two", 601))
        ]
        web = client.post(
            "/api/web/import-content",
            json={"format": "markdown", "title": "网页", "content": "# 标题\n\n正文。"},
        ).json()["id"]
        for ident, year in zip(ids, ("2020", "2021"), strict=True):
            patch_body = {"title": f"文献 {year}", "year": year, "authors": ["甲"], "venue": "刊"}
            assert client.patch(f"/api/papers/{ident}/metadata", json=patch_body).status_code == 200
        yield Library(client, *ids, web)


@pytest.fixture
def library(home: Library) -> Iterator[Library]:
    """The module's library; the three records are put back afterwards."""
    kept = {ident: json.dumps(home.stored(ident)) for ident in home[1:]}
    yield home
    with closing(main.connect()) as db, db:
        db.execute("DELETE FROM papers")
        db.executemany("INSERT INTO papers (id, payload) VALUES (?, ?)", kept.items())


# How a record can be stored wrong: what replaces it, and whether the paper can still be shown.
def _with(**fields: Any) -> Any:
    return lambda record: json.dumps(record | fields)


def _too_large(field: str) -> Any:
    """1e999, which every JSON parser reads as infinity."""
    return lambda record: _with(**{field: {"pages": ["@"]}})(record).replace('"@"', "1e999")


def _without(*fields: str) -> Any:
    return lambda record: json.dumps({k: v for k, v in record.items() if k not in fields})


STORED_WRONG: dict[str, tuple[Any, bool]] = {
    "year NaN": (_with(year=NAN), True),
    "created_at Infinity": (_with(created_at=float("inf")), True),
    "updated_at NaN": (_with(updated_at=NAN), True),
    "NaN in a field nobody knows": (_with(x_new={"deep": [NAN]}), True),
    "a number too large in a field nobody knows": (_too_large("x_new"), True),
    "a number too large in the page sizes": (_too_large("pdf_info"), True),
    "NaN in the page sizes": (_with(pdf_info={"pages": [{"width": NAN, "height": 800}]}), True),
    "half an emoji in the title": (_with(title="雾\ud83d"), True),
    "half an emoji in a field nobody knows": (_with(x_new=["\ud83d"]), True),
    "title a number": (_with(title=5), True),
    "title null": (_with(title=None), True),
    "authors a text": (_with(authors="甲"), True),
    "authors of numbers": (_with(authors=[1, None]), True),
    "year an object": (_with(year={"from": 1999}), True),
    "venue a list": (_with(venue=["刊"]), True),
    "tags a number": (_with(tags=7), True),
    "created_at a text": (_with(created_at="昨天"), True),
    "created_at missing": (_without("created_at"), True),
    "updated_at a list": (_with(updated_at=[]), True),
    "last_opened_at a text": (_with(last_opened_at="昨天"), True),
    "parent an object": (_with(parent_paper_id={}), True),
    "media_kind a list": (_with(media_kind=[]), True),
    "state missing": (_without("state"), True),
    "bytes a text": (_with(bytes="很多"), True),
    "pdf_info a list": (_with(pdf_info=[1]), True),
    "companion_html a text": (_with(companion_html="ready"), True),
    "companion_html of the wrong parts": (_with(companion_html={"status": 5}), True),
    "id missing": (_without("id"), True),
    "id of another": (_with(id="someone-else"), True),
    "only an id": (lambda record: json.dumps({"id": record["id"]}), True),
    "bytes that are not UTF-8": (
        lambda record: json.dumps(record | {"title": "@"}).encode().replace(b"@", b"a\xffb"),
        True,
    ),
    "a list": (lambda _: "[]", False),
    "null": (lambda _: "null", False),
    "cut short": (lambda record: json.dumps(record)[:40], False),
    "nested too deep": (lambda _: "[" * 200_000, False),
    "empty": (lambda _: "", False),
}


@pytest.mark.parametrize("wrong", STORED_WRONG)
def test_a_paper_stored_wrong_affects_only_itself(library: Library, wrong: str) -> None:
    before, others = library.listed(), {library.two, library.web}
    damage, still_shown = STORED_WRONG[wrong]
    library.store(library.one, damage(library.stored(library.one)))

    after = library.listed()
    assert {ident: after[ident] for ident in others} == {ident: before[ident] for ident in others}
    assert after.keys() == before.keys() if still_shown else after.keys() == others
    if still_shown:  # under a name, whatever its title is
        assert isinstance(after[library.one]["title"], str)
        assert after[library.one]["title"]
    bootstrap = library.client.get("/api/bootstrap")
    assert bootstrap.status_code == 200, bootstrap.text
    assert {paper["id"]: paper for paper in bootstrap.json()["papers"]} == after


def _answers(library: Library) -> dict[str, int]:
    """The status of every GET that reads across the library or is about one of the good papers. A 409
    is asked again: the reading export answers it when a background thread closes the library just
    then."""
    query = {
        "/api/web/check-duplicate": "?url=https://example.org/a",
        "/api/migration/export": "?scope=metadata",
        "/api/migration/selection": "?unfiled=true",
        "/api/usage/export": "?include_library_shape=true",
    }
    found = {}
    for path, methods in main.app.openapi()["paths"].items():
        for ident in (library.two, library.web) if "{ident}" in path else ("",):
            url = path.replace("{ident}", ident) + query.get(path, "")
            if "get" in methods and "{" not in url:
                tries = (library.client.get(url).status_code for _ in range(5))
                found[url] = next((status for status in tries if status != 409), 409)
    return found


def test_a_library_with_every_kind_of_damage_works(library: Library) -> None:
    """All of them at once, besides three good papers: the app starts, every page that reads across
    the library answers as before, and what reads it all before writing (attaching, deleting,
    importing) still works on the good ones."""
    client, one, two, web = library
    answers, files = _answers(library), library.export()
    assert not [url for url, status in answers.items() if status >= 500]

    client.__exit__(None, None, None)
    rows = []
    for index, (damage, _) in enumerate(STORED_WRONG.values()):
        payload = damage(library.stored(one) | {"id": f"wrong-{index}", "sha256": f"{index:064}"})
        rows.append((f"wrong-{index}", payload if isinstance(payload, bytes) else payload.encode()))
    rows += [(None, b'{"title": "no id"}'), (b"\xff", b'{"title": "its id is no text"}')]
    with closing(main.connect()) as db, db:
        db.executemany("INSERT INTO papers (id, payload) VALUES (?, CAST(? AS TEXT))", rows)
    client.__enter__()

    shown = sum(still_shown for _, still_shown in STORED_WRONG.values())
    assert len(library.listed()) == 3 + shown
    assert _answers(library) == answers
    assert client.post(f"/api/papers/{two}/touch").status_code == 200
    attached = client.post(f"/api/papers/{web}/attach", json={"target_parent_id": two})
    assert attached.status_code == 200, attached.text
    assert client.post(f"/api/papers/{web}/detach").status_code == 200
    assert client.delete(f"/api/papers/{web}").status_code == 200
    assert library.take_in(files)["papers_added"] == 1
    assert len(library.listed()) == 3 + shown


@contextmanager
def _elsewhere(library: Library, root: Path) -> Iterator[Library]:
    """Another, empty library, open in place of the module's."""
    library.client.__exit__(None, None, None)
    with pytest.MonkeyPatch.context() as patch, _open(patch, root / "b") as client:
        yield library._replace(client=client)
    library.client.__enter__()


def test_fields_nobody_knows_come_back_as_they_were(library: Library, tmp_path: Path) -> None:
    """Read, saved, exported and imported elsewhere (S4)."""
    library.change(library.one, **UNKNOWN)
    before = library.stored(library.one)
    assert library.client.post(f"/api/papers/{library.one}/touch").status_code == 200
    saved = library.stored(library.one)
    assert saved == before | {"last_opened_at": saved["last_opened_at"]}
    files = library.export()

    with _elsewhere(library, tmp_path) as there:
        assert there.take_in(files)["papers_added"] == 3
        taken = there.stored(library.one)
        # Without its PDF, which a metadata bundle does not carry.
        assert taken == saved | {"pdf_detached": True}
        assert json.dumps({key: taken[key] for key in UNKNOWN}) == json.dumps(UNKNOWN)


@pytest.mark.parametrize(
    ("field", "value"),
    [("authors", "甲；乙"), ("year", {"from": 1999, "to": 2001}), ("venue", ["刊"])],
)
def test_a_known_field_of_another_shape_stays_stored(
    library: Library, field: str, value: Any
) -> None:
    """A newer version may write it differently: not shown here, but not lost by opening the paper."""
    library.change(library.one, **{field: value})
    assert not library.listed()[library.one].get(field)
    assert library.client.post(f"/api/papers/{library.one}/touch").status_code == 200
    assert library.stored(library.one)[field] == value
    patched = library.client.patch(f"/api/papers/{library.one}/metadata", json={"title": "改过"})
    assert patched.status_code == 200, patched.text
    assert library.stored(library.one)[field] == value
    assert library.stored(library.one)["title"] == "改过"


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        ({"year": NAN}, "year"),
        ({"created_at": float("inf")}, "created_at"),
        ({"updated_at": "昨天"}, "updated_at"),
        ({"authors": "甲"}, "authors"),
        ({"title": 5}, "title"),
        ({"x_new": {"deep": [NAN]}}, "x_new"),
        ([], "记录"),
    ],
)
def test_an_import_refuses_a_wrong_paper_by_name(
    library: Library, tmp_path: Path, fields: dict | list, named: str
) -> None:
    files = library.export()
    tables = json.loads(files["db/tables.json"])
    for row in tables["papers"]:
        if row["id"] == library.one:
            row["payload"] = row["payload"] | fields if isinstance(fields, dict) else fields
    files["db/tables.json"] = json.dumps(tables).encode()
    files["manifest.json"] = json.dumps(json.loads(files["manifest.json"]) | {"files": []}).encode()

    # Here, where the paper already is: what is here stays.
    before = library.stored(library.one)
    refused = [line for line in library.take_in(files)["warnings"] if library.one in line]
    assert len(refused) == 1, refused
    assert named in refused[0]
    assert library.stored(library.one) == before

    # Elsewhere: the others come in, and the library opens.
    with _elsewhere(library, tmp_path) as there:
        result = there.take_in(files)
        assert result["papers_added"] == 2
        assert [line for line in result["warnings"] if library.one in line] == refused
        assert there.listed().keys() == {library.two, library.web}
        assert there.client.get("/api/bootstrap").status_code == 200
        with closing(main.connect()) as db:  # nor does anything else of the refused paper
            assert {row[0] for row in db.execute("SELECT id FROM materials")} == {
                library.two,
                library.web,
            }


def test_importing_again_repairs_a_record_that_does_not_read(library: Library) -> None:
    files, before = library.export(), library.listed()
    library.store(library.one, "[]")
    library.take_in(files)
    assert library.listed() == before


@pytest.mark.parametrize("ident", [{}, {"id": None}, {"id": 123}])
def test_a_materials_row_without_an_id_stays_out(library: Library, ident: dict) -> None:
    """And is not taken for the one of a paper called "None" or "123"."""
    with closing(main.connect()) as db, db:
        for name in ("None", "123"):
            record = json.dumps(library.stored(library.one) | {"id": name})
            db.execute("INSERT INTO papers (id, payload) VALUES (?, ?)", (name, record))
    files = library.export()
    tables = json.loads(files["db/tables.json"])
    row = {key: value for key, value in tables["materials"][0].items() if key != "id"} | ident
    files["db/tables.json"] = json.dumps(tables | {"materials": [row]}).encode()
    files["manifest.json"] = json.dumps(json.loads(files["manifest.json"]) | {"files": []}).encode()
    library.take_in(files)
    with closing(main.connect()) as db:
        taken = db.execute("SELECT id FROM materials WHERE id IS NULL OR id = '123'").fetchall()
    assert taken == []


def test_a_year_stored_as_a_number_is_cited(library: Library) -> None:
    library.change(library.one, year=2020)
    cited = library.client.get(f"/api/papers/{library.one}/bibtex")
    assert cited.status_code == 200, cited.text
    assert "year = {2020}" in cited.text


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"year": NAN}, "「文献 2020」.*year"),
        ({"title": ["a"]}, "title"),
        ({"x_new": [NAN]}, "「文献 2020」.*x_new"),
    ],
)
def test_a_wrong_value_is_not_written(library: Library, fields: dict, said: str) -> None:
    from xuntu.core import paper_records
    from xuntu.core.errors import Invalid

    before = library.stored(library.one)
    with closing(main.connect()) as db, db:
        paper = paper_records.load(db, library.one)
        assert paper is not None
        with pytest.raises(Invalid, match=said) as refused:
            paper_records.save(db, paper | fields)  # type: ignore[typeddict-item]
        assert library.one in str(refused.value)
    assert library.stored(library.one) == before


@pytest.mark.parametrize("paper", [{"title": "没有编号"}, {"id": None, "title": "没有编号"}])
def test_a_paper_without_an_id_is_not_written(library: Library, paper: Any) -> None:
    from xuntu.core import paper_records
    from xuntu.core.errors import Invalid

    with closing(main.connect()) as db, db:
        with pytest.raises(Invalid, match="「没有编号」.*id"):
            paper_records.save(db, paper)
        assert db.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 3


def test_a_number_json_has_no_word_for_is_found_in_a_tuple_too() -> None:
    from xuntu.core import paper_records
    from xuntu.core.errors import Invalid

    with pytest.raises(Invalid, match="x_new"):
        paper_records.check({"id": "a", "x_new": (NAN,)})
