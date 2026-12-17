"""Taking a category to another machine and bringing the work back, with both sides editing."""

from __future__ import annotations

import io
import json
import sqlite3
import time
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.data_migration import _merge_paper

HOME, LAPTOP = "home", "laptop"


class Machines:
    """Two installations in one process: `on(name)` is a client for that one's data."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.patch = root, monkeypatch

    def data(self, name: str) -> Path:
        return self.root / name / "data"

    def on(self, name: str) -> TestClient:
        library = self.root / name / "library"
        library.mkdir(parents=True, exist_ok=True)
        self.patch.setattr(main, "DATA", self.data(name))
        self.patch.setattr(main, "LIBRARY", library)
        self.patch.delenv("XUNTU_ZOTERO_DB", raising=False)
        # Every edit is strictly later than whatever the other machine did before.
        time.sleep(0.01)
        return TestClient(main.app)


@pytest.fixture
def machines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machines:
    return Machines(tmp_path, monkeypatch)


def _pdf(width: int) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=800)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _upload(client: TestClient, width: int, collection: str | None = None) -> str:
    paper = client.post(
        f"/api/papers/upload?filename=p{width}.pdf&parse=false",
        headers={"Content-Type": "application/pdf"},
        content=_pdf(width),
    ).json()
    if collection:
        _file(client, paper["id"], collection)
    return paper["id"]


def _file(client: TestClient, paper_id: str, *collections: str) -> None:
    version = client.get("/api/organization").json()["version"]
    saved = client.put(
        f"/api/papers/{paper_id}/collections",
        json={"base_version": version, "collection_ids": list(collections)},
    )
    assert saved.status_code == 200, saved.text


def _collection(client: TestClient, name: str, parent: str | None = None) -> str:
    version = client.get("/api/organization").json()["version"]
    made = client.post(
        "/api/collections", json={"base_version": version, "name": name, "parent_id": parent}
    )
    assert made.status_code in {200, 201}, made.text
    return next(
        c["id"] for c in client.get("/api/organization").json()["collections"] if c["name"] == name
    )


def _annotate(client: TestClient, paper_id: str, **comments: str) -> None:
    """Saves these highlights with these comments, leaving the document's others as they are."""
    url = f"/api/papers/{paper_id}/pdf-annotations"
    current = client.get(url).json()
    document = current["document"]
    by_id = {item["id"]: item for item in document["annotations"]}
    for index, (ident, comment) in enumerate(comments.items()):
        if ident in by_id:
            by_id[ident]["comment"] = comment
            continue
        document["annotations"].append(
            {
                "id": ident,
                "type": "highlight",
                "color": "#ffd400",
                "text": f"quote {ident}",
                "comment": comment,
                "sortIndex": f"00000|0000{index}|0",
                "position": {"pageIndex": 0, "rects": [[10, 10, 80, 30]]},
            }
        )
        document["entities"].append(
            {
                "annotation_id": ident,
                "annotator_id": "local",
                "decision": "active",
                "status": "draft",
                "reviewer": "",
            }
        )
    saved = client.put(url, json={"revision": current["revision"], "document": document})
    assert saved.status_code == 200, saved.text


def _comments(client: TestClient, paper_id: str) -> dict[str, str]:
    document = client.get(f"/api/papers/{paper_id}/pdf-annotations").json()["document"]
    return {item["id"]: item["comment"] for item in document["annotations"]}


def _write_guide(client: TestClient, paper_id: str, recall: str) -> None:
    url = f"/api/papers/{paper_id}/reading-guide"
    sha = client.get(f"/api/papers/{paper_id}").json()["sha256"]
    framework = {"problem": "", "gap": "", "approach": "", "contribution": ""}
    saved = client.put(
        url,
        json={
            "base_version": client.get(url).json()["version"],
            "guide": {
                "version": 1,
                "example": False,
                "sourceSha256": sha,
                "framework": framework,
                "recall": recall,
                "claims": [],
            },
        },
    )
    assert saved.status_code == 200, saved.text


def _recall(client: TestClient, paper_id: str) -> str:
    return client.get(f"/api/papers/{paper_id}/reading-guide").json()["guide"]["recall"]


def _export(client: TestClient, **params: object) -> bytes:
    bundle = client.get("/api/migration/export", params={"scope": "full", **params})
    assert bundle.status_code == 200, bundle.text
    return bundle.content


def _import(client: TestClient, bundle: bytes) -> dict:
    done = client.post(
        "/api/migration/import", headers={"Content-Type": "application/zip"}, content=bundle
    )
    assert done.status_code == 200, done.text
    return done.json()


def _names(bundle: bytes) -> set[str]:
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        return set(archive.namelist())


def _tables(bundle: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        return json.loads(archive.read("db/tables.json"))


def test_a_partial_bundle_holds_only_what_the_picked_categories_hold(machines: Machines) -> None:
    with machines.on(HOME) as home:
        radar = _collection(home, "雷达")
        nowcast = _collection(home, "短临", radar)
        other = _collection(home, "别的")
        in_radar, in_child = _upload(home, 500, radar), _upload(home, 510, nowcast)
        in_other, loose = _upload(home, 520, other), _upload(home, 530)
        _file(home, in_radar, radar, other)
        attached = _upload(home, 540)
        hung = home.post(f"/api/papers/{attached}/attach", json={"target_parent_id": in_radar})
        assert hung.status_code == 200, hung.text
        for paper in (in_radar, in_other):
            _annotate(home, paper, **{f"h-{paper[:4]}": "c"})
            _write_guide(home, paper, "r")
        with closing(sqlite3.connect(machines.data(HOME) / "xuntu.sqlite3")) as db, db:
            for session, cited in (("about-radar", in_radar), ("about-other", in_other)):
                db.execute("INSERT INTO agent_sessions VALUES (?, 't', 1, 1)", (session,))
                db.execute(
                    "INSERT INTO agent_messages(id, session_id, role, content, cited_papers_json,"
                    " created_at) VALUES (?, ?, 'assistant', 'a', ?, 1)",
                    (f"m-{session}", session, json.dumps([{"id": cited}])),
                )

        # A category does not imply its branches: each one is picked or left.
        picked = home.get("/api/migration/selection", params={"collection_id": radar}).json()
        assert picked["paper_count"] == 2, "the paper filed there and what is attached to it"
        bundle = _export(home, collection_id=radar)
        tables = _tables(bundle)
        assert {row["id"] for row in tables["papers"]} == {in_radar, attached}
        assert {c["name"] for c in tables["collections"]} == {"雷达"}
        assert {m["collection_id"] for m in tables["local_memberships"]} == {radar}
        assert [row["id"] for row in tables["highlights"]] == [f"h-{in_radar[:4]}"]
        assert [row["material_id"] for row in tables["material_overviews"]] == [in_radar]
        assert [row["id"] for row in tables["agent_sessions"]] == ["about-radar"]
        for left in (in_other, in_child, loose):
            assert left not in json.dumps(tables)
            assert not any(left in name for name in _names(bundle))

        # A branch brings its ancestors' names, so it lands in the same place.
        branch = _tables(_export(home, collection_id=nowcast))
        assert {c["name"] for c in branch["collections"]} == {"雷达", "短临"}
        assert {row["id"] for row in branch["papers"]} == {in_child}
        assert {row["id"] for row in _tables(_export(home, unfiled=True))["papers"]} == {loose}

        empty = _collection(home, "空的")
        refused = home.get("/api/migration/export", params={"collection_id": empty})
        assert refused.status_code == 422


def test_work_done_away_comes_back_without_losing_what_was_done_at_home(
    machines: Machines,
) -> None:
    with machines.on(HOME) as home:
        trip = _collection(home, "出差")
        shared, quiet = _upload(home, 500, trip), _upload(home, 510, trip)
        stays = _upload(home, 520)
        _annotate(home, shared, both="v0", mine="v0")
        _write_guide(home, shared, "v0")
        _write_guide(home, quiet, "v0")
        taken = _export(home, collection_id=trip, skip_held_files=True)
        assert f"files/{shared}/source.pdf" in _names(taken), "nothing is known to be there yet"

    with machines.on(LAPTOP) as laptop:
        assert _import(laptop, taken)["papers_added"] == 2
        assert {p["id"] for p in laptop.get("/api/papers").json()} == {shared, quiet}
        _annotate(laptop, shared, mine="laptop", new="laptop")
        _write_guide(laptop, shared, "laptop")
        _write_guide(laptop, quiet, "laptop")
        found = _upload(laptop, 600, trip)
        # A newer title on the laptop must not drag older annotations along.
        renamed = laptop.patch(f"/api/papers/{shared}/metadata", json={"title": "改过的题目"})
        assert renamed.status_code == 200, renamed.text
        brought = _export(laptop, collection_id=trip, unfiled=True, skip_held_files=True)
        names = _names(brought)
        assert f"files/{found}/source.pdf" in names
        assert f"files/{shared}/source.pdf" not in names, "home has that one"

    with machines.on(HOME) as home:
        _annotate(home, shared, both="home")
        _write_guide(home, shared, "home")
        result = _import(home, brought)
        assert result["papers_added"] == 1 and result["missing_pdf_count"] == 0
        assert _comments(home, shared) == {"both": "home", "mine": "laptop", "new": "laptop"}
        assert home.get(f"/api/papers/{shared}").json()["title"] == "改过的题目"
        assert _recall(home, quiet) == "laptop", "only one side changed it: simply taken"

        # Both wrote this guide. The later one is in place, the other is kept and said so.
        assert _recall(home, shared) == "home"
        assert result["conflict_count"] == 1
        (conflict,) = home.get("/api/migration/status").json()["conflicts"]
        assert (conflict["paper_id"], conflict["kind"]) == (shared, "guide")
        url = f"/api/migration/conflicts/{shared}/{conflict['name']}"
        assert home.get(url).json()["recall"] == "laptop"

        # The same bundle again changes nothing and raises nothing new.
        again = _import(home, brought)
        assert (again["highlights_merged"], again["guides_merged"]) == (0, 0)
        assert home.delete(url).status_code == 204
        assert home.get("/api/migration/status").json()["conflicts"] == []
        assert home.get(url).status_code == 404
        assert home.get(f"/api/migration/conflicts/{shared}/document.json").status_code == 422

        # Off again: the laptop is now known to hold all three, so no PDF travels twice.
        second = _export(home, collection_id=trip, skip_held_files=True)
        assert not any(name.startswith("files/") for name in _names(second))
        assert stays not in json.dumps(_tables(second))

    with machines.on(LAPTOP) as laptop:
        result = _import(laptop, second)
        assert result["missing_pdf_count"] == 0
        assert _comments(laptop, shared) == {"both": "home", "mine": "laptop", "new": "laptop"}
        assert _recall(laptop, shared) == "home"
        assert result["conflict_count"] == 0, "the laptop had not touched it since"


def _save_web_highlights(client: TestClient, paper: str, **comments: str) -> int:
    url = f"/api/papers/{paper}/web-highlights"
    block = next(
        b
        for b in client.get(f"/api/papers/{paper}/web-snapshot").json()["blocks"]
        if b["kind"] == "paragraph"
    )
    current = client.get(url).json()
    known = {item["id"]: item for item in current["highlights"]}
    for index, (ident, comment) in enumerate(comments.items()):
        text = block["text"][index : index + 4]
        fresh = {"id": ident, "blockId": block["block_id"], "start": index, "end": index + 4}
        known[ident] = {**fresh, "quote": text, **known.get(ident, {}), "comment": comment}
    saved = client.put(
        url, json={"base_version": current["version"], "highlights": list(known.values())}
    )
    assert saved.status_code == 200, saved.text
    return saved.json()["version"]


def test_web_highlights_merge_one_by_one_and_an_open_page_cannot_undo_it(
    machines: Machines,
) -> None:
    html = (
        "<html><body><article><h1>T</h1><p>Enough text to mark twice.</p></article></body></html>"
    )
    with machines.on(HOME) as home:
        paper = home.post(
            "/api/web/import-content", json={"content": html, "format": "html", "title": "T"}
        ).json()["id"]
        _save_web_highlights(home, paper, a="v0", b="v0")
        taken = _export(home, unfiled=True)
    with machines.on(LAPTOP) as laptop:
        _import(laptop, taken)
        _save_web_highlights(laptop, paper, a="laptop")
        brought = _export(laptop, unfiled=True)
    with machines.on(HOME) as home:
        # Saving b rewrites every row; a must not look newly edited because of it.
        open_page = _save_web_highlights(home, paper, b="home")
        _import(home, brought)
        merged = home.get(f"/api/papers/{paper}/web-highlights").json()
        assert {h["id"]: h["comment"] for h in merged["highlights"]} == {"a": "laptop", "b": "home"}
        stale = home.put(
            f"/api/papers/{paper}/web-highlights",
            json={"base_version": open_page, "highlights": []},
        )
        assert stale.status_code == 409


def test_a_finished_parse_survives_a_newer_title_from_either_side() -> None:
    parsed = {"id": "p", "title": "旧", "updated_at": 1.0, "state": "ready", "parse_artifact": "x"}
    renamed = {"id": "p", "title": "新", "updated_at": 2.0, "state": "imported", "error": "e"}
    both = {"id": "p", "title": "新", "updated_at": 2.0, "state": "ready", "parse_artifact": "x"}
    assert _merge_paper(parsed, renamed) == (both, False), "parsed here, renamed there"
    assert _merge_paper(renamed, parsed) == (both, True), "renamed here, parsed there"
    assert _merge_paper(parsed, {**parsed, "updated_at": 3.0}) == (
        {**parsed, "updated_at": 3.0},
        True,
    )
    assert _merge_paper(renamed, {**renamed, "updated_at": 1.0}) == (renamed, False)


def test_free_notes_written_on_both_sides_keep_the_further_one_and_save_the_other(
    machines: Machines,
) -> None:
    def write(name: str, paper: str, version: int, text: str) -> None:
        folder = machines.data(name) / paper / "data"
        folder.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(folder / "knowledge.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS graph (id INTEGER PRIMARY KEY, payload TEXT)")
            payload = json.dumps({"version": version, "text": text})
            db.execute("INSERT OR REPLACE INTO graph VALUES (1, ?)", (payload,))

    def read(name: str, paper: str) -> str:
        path = machines.data(name) / paper / "data" / "knowledge.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            return json.loads(db.execute("SELECT payload FROM graph").fetchone()[0])["text"]

    with machines.on(HOME) as home:
        both, theirs = _upload(home, 500), _upload(home, 510)
        write(HOME, both, 1, "v1")
        write(HOME, theirs, 1, "v1")
        taken = _export(home)
    with machines.on(LAPTOP) as laptop:
        _import(laptop, taken)
        write(LAPTOP, both, 3, "laptop")
        write(LAPTOP, theirs, 2, "laptop")
        brought = _export(laptop)
    with machines.on(HOME) as home:
        write(HOME, both, 2, "home")
        assert _import(home, brought)["conflict_count"] == 1
        assert (read(HOME, both), read(HOME, theirs)) == ("laptop", "laptop")
        (conflict,) = home.get("/api/migration/status").json()["conflicts"]
        assert (conflict["kind"], conflict["paper_id"]) == ("notes", both)
        lost = home.get(f"/api/migration/conflicts/{both}/{conflict['name']}").json()
        assert lost["text"] == "home"
        # It stays here: the laptop is not sent this machine's conflicts.
        assert not any("conflict-" in name for name in _names(_export(home)))
