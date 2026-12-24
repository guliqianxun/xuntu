"""#104: a paper's web version, and the highlights on it, stay open whatever a later fetch comes to."""

from __future__ import annotations

import io
import json
import logging
import socket
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.library.rss.save import save_rss_entry_to_library
from xuntu.library.web_papers import _store_companion_web_snapshot
from xuntu.parsing.web_snapshot import WebSnapshotError

ARXIV = "https://arxiv.org/abs/2601.10000v1"
KEPT = "没有抓到新的网页版，原来的网页版和高亮都还在"
EMPTY = b"<html><body><script>x</script></body></html>"


class Site:
    """arXiv, made up: `html` answers for the web version, and is counted."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.html: Callable[[], bytes] = lambda: self.page(1)

    @staticmethod
    def page(revision: int) -> bytes:
        return (
            "<article><h1>Synthetic</h1><p>The same words in every revision.</p>"
            f"<p>Revision {revision}.</p></article>"
        ).encode()

    def fetch(self, url: str, **_kwargs: Any) -> tuple[str, str, bytes]:
        self.asked.append(url)
        if "/pdf/" in url:
            return url, "application/pdf", _pdf(url)
        return url, "text/html; charset=utf-8", self.html()

    def web_versions_asked(self) -> int:
        return sum("/html/" in url for url in self.asked)


def _pdf(words: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    writer.add_metadata({"/Title": words})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    made = Site()
    monkeypatch.setattr("xuntu.library.web_import_jobs.fetch_safe_url", made.fetch)
    monkeypatch.setattr("xuntu.library.rss.save.fetch_safe_url", made.fetch)
    return made


def _finished(client: TestClient, job_id: str) -> dict[str, Any]:
    deadline = time.time() + 10
    while time.time() < deadline:
        job = client.get(f"/api/web/import-jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


def _import(client: TestClient) -> dict[str, Any]:
    answer = client.post("/api/web/import-url", json={"url": ARXIV, "archive_images": False})
    assert answer.status_code == 202, answer.text
    return _finished(client, answer.json()["job_id"])


def _sync(client: TestClient, ident: str) -> str:
    answer = client.post(f"/api/papers/{ident}/companion-html/sync", json={"archive_images": False})
    assert answer.status_code == 202, answer.text
    return answer.json()["job"]["job_id"]


def _with_highlight(client: TestClient) -> str:
    ident = _import(client)["paper"]["id"]
    block = client.get(f"/api/papers/{ident}/web-snapshot").json()["blocks"][1]
    saved = client.put(
        f"/api/papers/{ident}/web-highlights",
        json={
            "base_version": 0,
            "highlights": [
                {
                    "id": "h1",
                    "blockId": block["block_id"],
                    "start": 0,
                    "end": 8,
                    "quote": block["text"][:8],
                    "comment": "mine",
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    return ident


def _opens(client: TestClient, ident: str) -> bool:
    snapshot = client.get(f"/api/papers/{ident}/web-snapshot")
    marks = client.get(f"/api/papers/{ident}/web-highlights")
    return (
        snapshot.status_code == 200
        and marks.status_code == 200
        and [mark["comment"] for mark in marks.json()["highlights"]] == ["mine"]
    )


def _raises(message: str) -> Callable[[], bytes]:
    def fail() -> bytes:
        raise WebSnapshotError(message)

    return fail


FAILURES = {
    "dropped": _raises("无法连接目标网页：RemoteDisconnected"),
    "timeout": _raises("无法连接目标网页：timed out"),
    "404": _raises("网页抓取失败（HTTP 404）"),
    "429": _raises("网页抓取失败（HTTP 429）"),
    "no text": lambda: EMPTY,
}


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_refetch_leaves_the_web_version_open(site: Site, failure: str) -> None:
    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        site.html = FAILURES[failure]
        job = _finished(client, _sync(client, ident))
        assert _opens(client, ident)
        assert (job["status"], job["error"][: len(KEPT)]) == ("failed", KEPT)


def test_importing_again_does_not_ask_for_the_web_version(site: Site) -> None:
    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        assert site.web_versions_asked() == 1, "the first import fetches it"
        site.html = FAILURES["404"]
        again = _import(client)
        assert (again["status"], again["paper"]["id"]) == ("completed", ident)
        assert site.web_versions_asked() == 1
        assert _opens(client, ident)


def test_saving_from_a_feed_again_does_not_ask_for_the_web_version(site: Site) -> None:
    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        with closing(main.connect()) as db, db:
            db.execute(
                "INSERT INTO rss_feeds (id, title, feed_url, created_at, updated_at)"
                " VALUES ('f', 'f', 'https://feed.example.org', 1, 1)"
            )
            db.execute(
                "INSERT INTO rss_entries (id, feed_id, entry_uid, title, link, arxiv_id, pdf_url,"
                " created_at) VALUES ('e', 'f', 'g', 'Synthetic', ?, '2601.10000v1', ?, 1)",
                (ARXIV, "https://arxiv.org/pdf/2601.10000v1"),
            )
        before = main.WEB_IMPORTER.list_jobs()  # the history outlives a test
        saved = save_rss_entry_to_library(
            data_root=main.DATA,
            connect=main.connect,
            public=main.public,
            web_importer=main.WEB_IMPORTER,
            entry_id="e",
            mode="auto",
        )
        assert saved["paper"]["id"] == ident
        assert main.WEB_IMPORTER.list_jobs() == before
        assert _opens(client, ident)


def test_the_web_version_opens_while_it_is_fetched_again(site: Site) -> None:
    asked, answer = threading.Event(), threading.Event()

    def slow() -> bytes:
        asked.set()
        answer.wait(10)
        return site.page(1)

    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        site.html = slow
        job = _sync(client, ident)
        try:
            assert _opens(client, ident)
            assert asked.wait(5)
            assert _opens(client, ident)
        finally:
            answer.set()
        assert _finished(client, job)["status"] == "completed"
        assert _opens(client, ident)


def _refuses_to_commit(before_it_says_so: Callable[[], None]) -> Callable[[], sqlite3.Connection]:
    """A disk that is full once Revision 2 is in place. As SQLite does, it lets the lock go first."""

    class Refusing(sqlite3.Connection):
        def commit(self) -> None:
            snapshots = main.DATA.glob("*/web_snapshot.json")
            if not any(b"Revision 2" in path.read_bytes() for path in snapshots):
                return super().commit()
            self.rollback()
            before_it_says_so()
            raise sqlite3.OperationalError("database or disk is full")

        def __exit__(self, kind: Any, *_rest: Any) -> Any:
            self.commit() if kind is None else self.rollback()
            return False

    def connect() -> sqlite3.Connection:
        db = sqlite3.connect(main.DATA / "xuntu.sqlite3", timeout=15, factory=Refusing)
        db.row_factory = sqlite3.Row
        return db

    return connect


@pytest.mark.parametrize("held", [False, True])
def test_a_web_version_the_database_did_not_take_is_put_back(
    site: Site, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """If a reader holds the file just then, the old one is kept beside it."""
    replace = Path.replace

    def busy(self: Path, target: Path) -> Path:
        if held and self.suffix == ".old":
            raise PermissionError("in use")
        return replace(self, target)

    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        site.html = lambda: site.page(2)
        monkeypatch.setattr(Path, "replace", busy)
        monkeypatch.setattr(main.WEB_IMPORTER, "_connect", _refuses_to_commit(lambda: None))
        assert _finished(client, _sync(client, ident))["status"] == "failed"
        beside = [
            path.read_bytes()
            for path in (main.DATA / ident).glob("web_snapshot.json*")
            if path.name != "web_snapshot.json"
        ]
        if held:
            assert [b"Revision 1" in old for old in beside] == [True]
        else:
            assert _opens(client, ident)
            assert beside == [], "nothing is left beside it"


def test_putting_the_old_one_back_does_not_undo_another_fetch(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        fetched = {}
        for revision in (3, 2, 1):
            site.html = lambda revision=revision: site.page(revision)
            assert _finished(client, _sync(client, ident))["status"] == "completed"
            fetched[revision] = client.get(f"/api/papers/{ident}/web-snapshot").json()

        def store(revision: int, connect: Callable[[], sqlite3.Connection]) -> None:
            _store_companion_web_snapshot(
                data_root=main.DATA,
                connect=connect,
                paper_id=ident,
                snapshot=fetched[revision],
                url="",
            )

        other = threading.Thread(target=store, args=(3, main.connect))

        def meanwhile() -> None:
            other.start()
            other.join(1)

        with pytest.raises(sqlite3.OperationalError):
            store(2, _refuses_to_commit(meanwhile))
        other.join(10)
        now = client.get(f"/api/papers/{ident}/web-snapshot")
        assert (now.status_code, "Revision 3" in now.text) == (200, True)


def test_starting_opens_again_what_a_failed_refetch_had_closed(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    def status(ident: str) -> str:
        with closing(main.connect()) as db:
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (ident,)).fetchone()
        return json.loads(row["payload"])["companion_html"]["status"]

    with TestClient(main.app) as client:
        ident = _with_highlight(client)
        with closing(main.connect()) as db, db:
            row = db.execute("SELECT payload FROM papers WHERE id = ?", (ident,)).fetchone()
            paper = json.loads(row["payload"])
            for name, was, source in (
                ("closed", "failed", True),
                ("closed-404", "unavailable", True),
                ("no-file", "unavailable", False),
                ("other-file", "failed", True),
            ):
                companion = paper["companion_html"] | {"status": was, "error": "x"}
                if name == "other-file":
                    companion["sha256"] = "0" * 64
                other = paper | {"id": name, "companion_html": companion}
                db.execute("INSERT INTO papers VALUES (?, ?)", (name, json.dumps(other)))
                if source:
                    (main.DATA / name).mkdir()
                    (main.DATA / name / "web_snapshot.json").write_bytes(
                        (main.DATA / ident / "web_snapshot.json").read_bytes()
                    )
        with caplog.at_level(logging.INFO, logger="xuntu"):
            main.WEB_IMPORTER.start()
        assert {name: status(name) for name in ("closed", "closed-404")} == {
            "closed": "ready",
            "closed-404": "ready",
        }
        assert (status("no-file"), status("other-file")) == ("unavailable", "failed")
        assert client.get("/api/papers/closed/web-snapshot").status_code == 200
        said = [r.getMessage() for r in caplog.records if "web version" in r.getMessage()]
        assert len(said) == 1 and "2" in said[0]


def test_a_first_fetch_that_fails_is_still_told_as_before(site: Site) -> None:
    site.html = FAILURES["404"]
    with TestClient(main.app) as client:
        job = _import(client)
        assert job["status"] == "completed"
        assert job["paper"]["companion_html"]["status"] == "unavailable"
        site.html = lambda: site.page(1)
        assert _finished(client, _sync(client, job["paper"]["id"]))["status"] == "completed"
        paper = client.get(f"/api/papers/{job['paper']['id']}").json()
        assert paper["companion_html"]["status"] == "ready"
