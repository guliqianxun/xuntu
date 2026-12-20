"""「足迹」: what is recorded as reading, what is not, and how 寻之 grows from it."""

from __future__ import annotations

import io
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.knowledge import analytics
from xuntu.knowledge import footprints as fp
from xuntu.knowledge.workbench_store import WorkbenchStore
from xuntu.library import paper_batch
from xuntu.reader import paper_reader
from xuntu.reader.pdf_annotations import Entity

CST = timezone(timedelta(hours=8))


def _ts(day: str, hour: int = 12) -> float:
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=CST).timestamp()


# --- The cart, the shelves and the road ---------------------------------------------------


NOW = _ts("2026-12-17", 15)  # a Thursday


def _lib(
    events: list[fp.Event],
    titles: dict[str, str] | None = None,
    shelves: list[fp.Shelf] | None = None,
    unfiled: frozenset[str] = frozenset(),
    parents: dict[str, str] | None = None,
) -> fp.Library:
    titles = titles if titles is not None else {e.paper_id: e.paper_id.upper() for e in events}
    return fp.Library(events, titles, parents or {}, shelves or [], unfiled)


def _build(lib: fp.Library) -> dict[str, Any]:
    return fp.build_footprints(lib, now=NOW, tz_offset_minutes=-480)


def test_cart_sizes_at_their_boundaries() -> None:
    assert [fp.cart_for(n) for n in (0, 5, 6, 29, 30, 500)] == [
        "small",
        "small",
        "large",
        "large",
        "library",
        "library",
    ]


def test_how_deep_a_book_was_read() -> None:
    assert fp.depth_of({"highlight": 4, "grade": 1}) == "read"
    assert fp.depth_of({"open": 3}) == "read", "opened only: 读过, no fourth spine"
    assert fp.depth_of({"highlight": 4, "note": 1}) == "noted"
    assert fp.depth_of({"anchor": 1}) == "noted"
    assert fp.depth_of({"note": 3, "synthesis": 1}) == "synthesized"


def test_books_are_the_documents_with_anything_recorded() -> None:
    day = _ts("2026-12-14")
    events = [
        fp.Event("highlight", "a", day),
        fp.Event("grade", "a", day + 60),
        fp.Event("note", "b", day + 120),
        fp.Event("synthesis", "c", day - 86400 * 30),
        fp.Event("highlight", "gone", day),  # a document no longer in the library
    ]
    body = _build(_lib(events, titles={"a": "A", "b": "B", "c": "C"}))
    assert [book["id"] for book in body["books"]] == ["b", "a", "c"], "latest first"
    a = body["books"][1]
    assert a["title"] == "A" and a["depth"] == "read"
    assert (a["first_at"], a["last_at"]) == (day, day + 60)
    assert a["counts"] == {
        "open": 0,
        "highlight": 1,
        "note": 0,
        "anchor": 0,
        "synthesis": 0,
        "grade": 1,
    }
    assert a["days"] == 1
    assert body["cart"] == {
        "size": "small",
        "books": 3,
        "depths": {"read": 1, "noted": 1, "synthesized": 1},
    }


def _tree_library(tmp_path: Path) -> fp.Library:
    """遥感 > 卫星 > 海雾 and a flat 基准, as the sidebar's tree; a in two, att attached to parent."""
    db = sqlite3.connect(tmp_path / "tree.sqlite3")
    db.executescript(
        """
        CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE collections (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT, source TEXT NOT NULL,
            source_id TEXT
        );
        CREATE TABLE local_memberships (paper_id TEXT, collection_id TEXT);
        CREATE TABLE reading_events (
            kind TEXT, paper_id TEXT, object_id TEXT, created_at REAL,
            PRIMARY KEY (kind, paper_id, object_id)
        );
        INSERT INTO collections VALUES
            ('rs', '遥感', NULL, 'local', NULL),
            ('sat', '卫星', 'rs', 'local', NULL),
            ('fog', '海雾', 'sat', 'local', NULL),
            ('bench', '基准', NULL, 'local', NULL),
            ('z', 'Zotero 分类', NULL, 'zotero', 'k');
        INSERT INTO local_memberships VALUES
            ('a', 'fog'), ('a', 'bench'), ('b', 'fog'), ('x', 'sat'), ('r', 'rs'), ('parent', 'bench');
        """
    )
    for pid in ("a", "b", "x", "r", "parent", "loose"):
        db.execute("INSERT INTO papers VALUES (?, ?)", (pid, json.dumps({"title": pid.upper()})))
    db.execute(
        "INSERT INTO papers VALUES ('att', ?)",
        (json.dumps({"title": "ATT", "parent_paper_id": "parent"}),),
    )
    day = _ts("2026-12-14")
    db.executemany(
        "INSERT INTO reading_events VALUES (?, ?, ?, ?)",
        [
            ("highlight", "a", "h1", day),
            ("note", "b", "n1", day + 60),
            ("highlight", "loose", "h2", day + 120),
            ("highlight", "att", "h3", day + 180),
        ],
    )
    db.commit()
    try:
        return fp.read_library(db)
    finally:
        db.close()


def test_shelves_follow_the_sidebars_tree(tmp_path: Path) -> None:
    body = _build(_tree_library(tmp_path))
    by_id = {shelf["id"]: shelf for shelf in body["shelves"]}
    assert set(by_id) == {"rs", "sat", "fog", "bench", None}, "local categories only"
    # Totals count subcategories, as the sidebar does; books sit only where they were filed.
    assert by_id["rs"] == {
        "id": "rs",
        "parent_id": None,
        "name": "遥感",
        "path": "遥感",
        "total": 4,
        "books": [],
    }
    assert by_id["sat"]["parent_id"] == "rs" and by_id["sat"]["total"] == 3
    assert by_id["sat"]["books"] == []
    assert by_id["fog"] == {
        "id": "fog",
        "parent_id": "sat",
        "name": "海雾",
        "path": "遥感 / 卫星 / 海雾",
        "total": 2,
        "books": ["b", "a"],
    }
    # A book in two categories is on both; an attachment sits with its document.
    assert by_id["bench"]["books"] == ["att", "a"] and by_id["bench"]["total"] == 2
    assert by_id[None] == {
        "id": None,
        "parent_id": None,
        "name": "未归类",
        "path": "未归类",
        "total": 1,
        "books": ["loose"],
    }


def test_the_road_is_twelve_weeks_of_local_days_from_monday() -> None:
    events = [
        # 23:30 and 00:30 local are two days; in UTC they are one.
        fp.Event("note", "p", _ts("2026-12-15", 23) + 1800),
        fp.Event("note", "p", _ts("2026-12-16", 0) + 1800),
        fp.Event("highlight", "p", _ts("2026-09-28")),  # the Monday twelve weeks back
        fp.Event("highlight", "p", _ts("2026-09-27")),  # the day before the road starts
    ]
    body = _build(_lib(events))
    days = body["road"]["days"]
    assert len(days) == 84 and days[0]["date"] == "2026-09-28" and days[-1]["date"] == "2026-12-20"
    assert body["road"]["read_days"] == 3 and body["this_week"]["read_days"] == 2
    assert [w["start"] for w in body["weeks"][:2]] == ["2026-12-14", "2026-12-07"]
    assert len(body["weeks"]) == 12
    in_utc = fp.build_footprints(_lib(events), now=NOW, tz_offset_minutes=0)
    assert in_utc["this_week"]["read_days"] == 1
    assert fp.week_start(date(2026, 12, 20)) == date(2026, 12, 14)  # Sunday


def test_this_week_and_resting() -> None:
    body = _build(_lib([fp.Event("highlight", "p", _ts("2026-12-11"))]))  # last Friday
    assert body["this_week"]["read_days"] == 0 and body["resting"] is False
    body = _build(_lib([fp.Event("highlight", "p", _ts("2026-12-09"))]))
    assert body["resting"] is True
    assert body["weeks"][1]["papers"] == [
        {
            "id": "p",
            "title": "P",
            "counts": {
                "open": 0,
                "highlight": 1,
                "note": 0,
                "anchor": 0,
                "synthesis": 0,
                "grade": 0,
            },
            "days": 1,
        }
    ]


def test_an_empty_cart() -> None:
    body = _build(_lib([], titles={"x": "X"}, unfiled=frozenset({"x"})))
    assert body["cart"] == {
        "size": "small",
        "books": 0,
        "depths": {"read": 0, "noted": 0, "synthesized": 0},
    }
    assert body["books"] == [] and body["road"]["read_days"] == 0 and body["resting"] is True
    assert body["shelves"] == [
        {"id": None, "parent_id": None, "name": "未归类", "path": "未归类", "total": 1, "books": []}
    ]


# --- Recording -----------------------------------------------------------------------------


def _on(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> TestClient:
    library = root / name / "library"
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA", root / name / "data")
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    return TestClient(main.app)


def _upload(client: TestClient, pages: int = 3) -> dict[str, Any]:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    out = io.BytesIO()
    writer.write(out)
    return client.post(
        "/api/papers/upload?filename=p.pdf",
        headers={"Content-Type": "application/pdf"},
        content=out.getvalue(),
    ).json()


def _events() -> list[tuple[Any, ...]]:
    with main.connect() as db:
        return [
            tuple(row)
            for row in db.execute(
                "SELECT kind, paper_id, object_id, created_at FROM reading_events"
                " ORDER BY kind, object_id"
            )
        ]


def _kinds() -> list[tuple[Any, Any]]:
    return [(row[0], row[2]) for row in _events()]


def _highlight(ident: str) -> dict[str, Any]:
    return {
        "id": ident,
        "type": "highlight",
        "text": f"quote {ident}",
        "color": "#ffd400",
        "sortIndex": "00000|00000|0",
        "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
    }


def _save_highlights(client: TestClient, pid: str, ids: list[str]) -> None:
    payload = client.get(f"/api/papers/{pid}/pdf-annotations").json()
    document = payload["document"]
    document["annotations"] = [_highlight(ident) for ident in ids]
    document["entities"] = [Entity(annotation_id=ident).model_dump() for ident in ids]
    saved = client.put(
        f"/api/papers/{pid}/pdf-annotations",
        json={"revision": payload["revision"], "document": document},
    )
    assert saved.status_code == 200, saved.text


def _guide(sha: str, *, recall: str = "", inbox: list[dict[str, Any]] | None = None) -> dict:
    return {
        "version": 1,
        "sourceSha256": sha,
        "example": False,
        "framework": {"problem": "", "gap": "", "approach": "", "contribution": ""},
        "recall": recall,
        "claims": [],
        "inbox": inbox or [],
    }


def _note(ident: str) -> dict[str, Any]:
    return {
        "id": ident,
        "kind": "observation",
        "title": "note",
        "body": "",
        "attribution": "inference",
        "createdAt": 1_700_000_000.0,
    }


def _save_guide(client: TestClient, paper: dict[str, Any], **guide: Any) -> None:
    current = client.get(f"/api/papers/{paper['id']}/reading-guide").json()
    saved = client.put(
        f"/api/papers/{paper['id']}/reading-guide",
        json={"base_version": current["version"], "guide": _guide(paper["sha256"], **guide)},
    )
    assert saved.status_code == 200, saved.text


def test_the_readers_own_actions_are_recorded_once_and_never_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _upload(client)
        pid = paper["id"]
        assert _events() == []

        # Highlights: only ids a save brings; deleting one later keeps its row and time.
        _save_highlights(client, pid, ["h1"])
        _save_highlights(client, pid, ["h1", "h2"])
        first = _events()
        _save_highlights(client, pid, ["h2"])
        assert _kinds() == [("highlight", "h1"), ("highlight", "h2")]
        assert _events() == first

        # Notes the reader wrote; 寻之's drafts and Zotero notes are not. The 综合判断 is
        # recorded the first time it is written, not again after being emptied and rewritten.
        own, drafted, zotero = _note("n1"), _note("ai-inbox-x"), _note("zotero_note_K")
        _save_guide(client, paper, inbox=[own, drafted, zotero])
        _save_guide(client, paper, inbox=[own, drafted, zotero], recall="贡献与边界")
        _save_guide(client, paper, inbox=[], recall="")
        _save_guide(client, paper, inbox=[], recall="再写一次")

        # A locked source, a grade (changed later: still once), a 朱批 (marked twice: once).
        source = {
            "page": 1,
            "quote": "quote h2",
            "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
            "kind": "text",
            "origin": "annotation",
            "annotationId": "h2",
        }
        pinned = client.post(f"/api/papers/{pid}/anchors/pin", json={"source": source})
        assert pinned.status_code == 200, pinned.text
        client.post(f"/api/papers/{pid}/anchors/pin", json={"source": source})
        assert client.put(f"/api/papers/{pid}/verdict", json={"verdict": "trash"}).is_success
        assert client.put(f"/api/papers/{pid}/verdict", json={"verdict": "flawed"}).is_success
        for _ in range(2):
            marked = client.post(f"/api/papers/{pid}/problems", json={"highlight_id": "h2"})
            assert marked.status_code == 201, marked.text

        assert _kinds() == [
            ("anchor", pinned.json()["anchor_id"]),
            ("grade", pid),
            ("highlight", "h1"),
            ("highlight", "h2"),
            ("highlight", "problem:h2"),
            ("note", "n1"),
            ("synthesis", pid),
        ]


def test_a_web_highlight_kept_from_a_translation_records_a_gloss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Web highlights record 留 in the save's own transaction: only ids the save keeps."""
    with _on(tmp_path, monkeypatch, "web") as client:
        html = "<html><body><article><h1>Fog</h1><p>Generated text for a test.</p></article></body></html>"
        pid = client.post(
            "/api/web/import-content", json={"content": html, "format": "html", "title": "Fog"}
        ).json()["id"]
        block = next(
            b
            for b in client.get(f"/api/papers/{pid}/web-snapshot").json()["blocks"]
            if b["kind"] == "paragraph"
        )
        url = f"/api/papers/{pid}/web-highlights"
        mark = {"blockId": block["block_id"], "start": 0, "end": 9, "quote": block["text"][:9]}
        saved = client.put(
            url,
            json={
                "base_version": client.get(url).json()["version"],
                "highlights": [{"id": "w1", **mark}, {"id": "w2", **mark}],
                "gloss_ids": ["w1", "not-in-this-save"],
            },
        )
        assert saved.status_code == 200, saved.text
        assert _kinds() == [("gloss", "w1"), ("highlight", "w1"), ("highlight", "w2")]


def _clock(monkeypatch: pytest.MonkeyPatch, at: float) -> None:
    """The time the touch endpoint sees."""
    monkeypatch.setattr(paper_batch, "time", SimpleNamespace(time=lambda: at))


def test_opening_a_document_counts_once_a_day_in_the_readers_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening is reading, as 「最近阅读」 has it: once per document and local day, from phone or
    desktop alike; an opened-only document is on the cart, with today's hoofprint."""
    with _on(tmp_path, monkeypatch, "open") as client:
        pid = _upload(client)["id"]
        assert _events() == [], "uploading is not reading"
        # 23:30 on the 16th in China is 15:30 UTC: the reader's day is the 16th, not the server's.
        late = _ts("2026-12-16", 23) + 1800
        _clock(monkeypatch, late)
        touch = f"/api/papers/{pid}/touch?tz_offset=-480"
        assert client.post(touch).status_code == 200
        _clock(monkeypatch, late + 600)
        assert client.post(touch).status_code == 200
        assert _events() == [("open", pid, "2026-12-16", late)], "the day's first opening stays"
        _clock(monkeypatch, _ts("2026-12-17", 9))
        assert client.post(touch).status_code == 200
        assert [row[2] for row in _events()] == ["2026-12-16", "2026-12-17"]

        monkeypatch.setattr(analytics, "time", SimpleNamespace(time=lambda: NOW))
        body = client.get("/api/analytics/footprints", params={"tz_offset": -480}).json()
        assert body["cart"]["books"] == 1 and body["cart"]["depths"]["read"] == 1
        assert body["books"][0]["counts"]["open"] == 2 and body["books"][0]["days"] == 2
        assert body["road"]["days"][-4] == {"date": "2026-12-17", "read": True, "seconds": 0}
        assert body["this_week"]["read_days"] == 2 and body["resting"] is False


@pytest.mark.parametrize(
    "failure", [sqlite3.OperationalError("database is locked"), RuntimeError("anything else")]
)
def test_an_opening_that_cannot_be_recorded_still_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    with _on(tmp_path, monkeypatch, "locked") as client:
        pid = _upload(client)["id"]

        def locked(*_args: Any, **_kwargs: Any) -> int:
            raise failure

        monkeypatch.setattr(paper_batch.reading_events, "record", locked)
        opened = client.post(f"/api/papers/{pid}/touch?tz_offset=-480")
        assert opened.status_code == 200
        assert (
            client.get(f"/api/papers/{pid}").json()["last_opened_at"]
            == opened.json()["last_opened_at"]
        )
        assert _events() == []


def test_imports_and_upkeep_are_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _upload(client)
        html = "<html><body><article><h1>Fog</h1><p>Generated text.</p></article></body></html>"
        imported = client.post(
            "/api/web/import-content", json={"content": html, "format": "html", "title": "Fog"}
        )
        assert imported.status_code == 201
        body = client.get("/api/analytics/footprints").json()
        assert body["cart"]["books"] == 0, "uploading and importing open nothing"
        # What imports, 寻之 and upgrades use: the store itself, not the reader's save.
        wb = WorkbenchStore(connect=main.connect, data_root=lambda: main.DATA)
        wb.save_reading_guide(
            paper, base_version=0, guide=_guide(paper["sha256"], recall="x", inbox=[_note("z")])
        )
        # A later reader save that keeps them does not make them the reader's.
        _save_guide(client, paper, recall="x", inbox=[_note("z")])
        assert _events() == []


def _export(client: TestClient) -> bytes:
    return client.get("/api/migration/export", params={"scope": "full"}).content


def _import(client: TestClient, bundle: bytes) -> None:
    done = client.post(
        "/api/migration/import", headers={"Content-Type": "application/zip"}, content=bundle
    )
    assert done.status_code == 200, done.text


def test_events_travel_in_a_bundle_and_keep_their_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "home") as home:
        paper = _upload(home)
        _save_highlights(home, paper["id"], ["h1"])
        _save_guide(home, paper, inbox=[_note("n1")])
        recorded = _events()
        bundle = _export(home)
        assert len(recorded) == 2
    with _on(tmp_path, monkeypatch, "laptop") as laptop:
        _import(laptop, bundle)
        assert _events() == recorded, "restored as recorded, nothing recorded anew"
        _import(laptop, bundle)
        assert _events() == recorded

        # Deleting the paper takes its events, like its reading position.
        laptop.delete(f"/api/papers/{paper['id']}")
        assert _events() == []


def test_usage_reports_and_clearing_usage_leave_events_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _upload(client)
        _save_highlights(client, paper["id"], ["secret-highlight-id"])
        report = client.get("/api/usage/export", params={"days": 30}).text
        assert "reading_events" not in report and "secret-highlight-id" not in report
        assert client.delete("/api/usage").is_success
        assert _kinds() == [("highlight", "secret-highlight-id")]


def test_footprints_endpoint_reads_the_events_and_the_categories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        filed = _upload(client, pages=3)
        loose = _upload(client, pages=4)
        version = client.get("/api/organization").json()["version"]
        made = client.post(
            "/api/collections",
            json={"name": "海雾预报", "parent_id": None, "base_version": version},
        )
        assert made.status_code == 201, made.text
        organization = client.get("/api/organization").json()
        fog = next(c for c in organization["collections"] if c["name"] == "海雾预报")
        moved = client.put(
            f"/api/papers/{filed['id']}/collections",
            json={"collection_ids": [fog["id"]], "base_version": organization["version"]},
        )
        assert moved.status_code == 200, moved.text
        monday = _ts("2026-12-14", 9)
        with main.connect() as db:
            db.executemany(
                "INSERT INTO reading_events (kind, paper_id, object_id, created_at)"
                " VALUES (?, ?, ?, ?)",
                [
                    ("synthesis", filed["id"], filed["id"], monday),
                    ("highlight", filed["id"], "h1", monday),
                    ("grade", loose["id"], loose["id"], _ts("2026-12-08")),
                ],
            )
        monkeypatch.setattr(analytics, "time", SimpleNamespace(time=lambda: NOW))
        body = client.get("/api/analytics/footprints?tz_offset=-480").json()

    assert body["cart"]["size"] == "small" and body["cart"]["books"] == 2
    assert [(b["id"], b["depth"]) for b in body["books"]] == [
        (filed["id"], "synthesized"),
        (loose["id"], "read"),
    ]
    assert body["shelves"] == [
        {
            "id": fog["id"],
            "parent_id": None,
            "name": "海雾预报",
            "path": "海雾预报",
            "total": 1,
            "books": [filed["id"]],
        },
        {
            "id": None,
            "parent_id": None,
            "name": "未归类",
            "path": "未归类",
            "total": 1,
            "books": [loose["id"]],
        },
    ]
    assert body["road"]["read_days"] == 2 and body["this_week"]["read_days"] == 1
    assert body["resting"] is False
    assert json.dumps(body["weeks"][2:]).count('"papers": []') == 10


def _three_saves(client: TestClient) -> dict[str, Any]:
    """A highlight, a guide with a note and a 综合判断, a locked source: what each save returns."""
    paper = _upload(client)
    pid = paper["id"]
    payload = client.get(f"/api/papers/{pid}/pdf-annotations").json()
    document = payload["document"]
    document["annotations"] = [_highlight("h1")]
    document["entities"] = [Entity(annotation_id="h1").model_dump()]
    pdf = client.put(
        f"/api/papers/{pid}/pdf-annotations",
        json={"revision": payload["revision"], "document": document, "gloss_ids": ["h1"]},
    )
    guide = client.put(
        f"/api/papers/{pid}/reading-guide",
        json={
            "base_version": 0,
            "guide": _guide(paper["sha256"], recall="贡献与边界", inbox=[_note("n1")]),
        },
    )
    source = {
        "page": 1,
        "quote": "quote h1",
        "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
        "kind": "text",
        "origin": "annotation",
        "annotationId": "h1",
    }
    pin = client.post(f"/api/papers/{pid}/anchors/pin", json={"source": source})
    assert [pdf.status_code, guide.status_code, pin.status_code] == [200, 200, 200]
    return {
        "pdf": pdf.json(),
        "guide": {key: guide.json()[key] for key in ("exists", "version", "guide")},
        "pin": {key: pin.json()[key] for key in ("anchor_id", "anchor_kind", "source_sha256")},
    }


def test_a_record_that_cannot_be_written_never_fails_the_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "normal") as client:
        normal = _three_saves(client)
        assert len(_events()) == 5

    def locked(*args: Any, **kwargs: Any) -> int:
        raise sqlite3.OperationalError("database is locked")

    with _on(tmp_path, monkeypatch, "locked") as client:
        monkeypatch.setattr(paper_reader.reading_events, "record", locked)
        assert _three_saves(client) == normal, "the same answers, nothing recorded"
        monkeypatch.undo()
    with _on(tmp_path, monkeypatch, "older") as client:
        with main.connect() as db:
            db.execute("DROP TABLE reading_events")
        assert _three_saves(client) == normal, "a library without the table saves as before"
