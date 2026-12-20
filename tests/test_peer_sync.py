"""Two installations syncing one category over HTTP: metadata and PDFs as separate channels.

The peer is the other installation's app in this same process. Its HTTP calls are routed to it by
a transport that points `main.DATA` at its data for the length of one request. No network, no DNS.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from test_custom_fields import _tier_field, _version
from test_migration_sync import (
    HOME,
    LAPTOP,
    Machines,
    _annotate,
    _collection,
    _comments,
    _file,
    _recall,
    _upload,
    _write_guide,
)

from xuntu import main, peer_sync
from xuntu.core import xunzhi_memory
from xuntu.library.paper_store import SourceIntegrityError

TOKEN = "s3cret-sync-token"
PEERS = {"http://home.test": HOME, "http://laptop.test": LAPTOP}
URL = {name: url for url, name in PEERS.items()}


class Peer(httpx2.BaseTransport):
    """Sends a request to whichever installation its host names, inside this process."""

    def __init__(self, machines: Machines) -> None:
        self.machines = machines
        self.seen: list[httpx2.Request] = []
        #: paper id -> bytes after which that file's transfer is cut off, once.
        self.cut: dict[str, int] = {}
        self.redirect = False
        #: What the puller's token looks like by the time it reaches the peer, if not its own.
        self.token: str | None = None

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        if self.redirect:
            return httpx2.Response(302, headers={"Location": "http://169.254.169.254/"})
        name = PEERS[f"{request.url.scheme}://{request.url.host}"]
        before = main.DATA, main.LIBRARY
        main.DATA, main.LIBRARY = self.machines.data(name), self.machines.root / name / "library"
        try:
            from fastapi.testclient import TestClient

            got = TestClient(main.app).request(
                request.method,
                request.url.raw_path.decode(),
                headers={
                    **{
                        k: v
                        for k, v in request.headers.items()
                        if k.lower() != "host"
                        and not (self.token is not None and k.lower() == "x-xuntu-sync-token")
                    },
                    **({"X-Xuntu-Sync-Token": self.token} if self.token is not None else {}),
                },
                content=request.read(),
            )
        finally:
            main.DATA, main.LIBRARY = before
        headers = {k: v for k, v in got.headers.items() if k.lower() != "content-encoding"}
        paper = request.url.path.rsplit("/", 1)[-1]
        if request.url.path.startswith("/api/sync/files/") and paper in self.cut:
            return httpx2.Response(
                got.status_code, headers=headers, stream=_Cut(got.content, self.cut.pop(paper))
            )
        return httpx2.Response(got.status_code, headers=headers, content=got.content)


class _Cut(httpx2.SyncByteStream):
    def __init__(self, body: bytes, after: int) -> None:
        self.body, self.after = body, after

    def __iter__(self) -> Iterator[bytes]:
        yield self.body[: self.after]
        raise httpx2.ReadError("connection reset")


@pytest.fixture
def peer(machines: Machines, monkeypatch: pytest.MonkeyPatch) -> Peer:
    monkeypatch.setenv("XUNTU_SYNC_TOKEN", TOKEN)
    monkeypatch.setenv("XUNTU_SYNC_PEERS", ",".join(PEERS))
    transport = Peer(machines)
    monkeypatch.setattr(peer_sync, "TRANSPORT", transport)
    return transport


@pytest.fixture
def machines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machines:
    return Machines(tmp_path, monkeypatch)


def _manifest(machines: Machines, name: str, collection: str) -> list[dict]:
    with machines.on(name) as client:
        got = client.get(
            "/api/sync/manifest",
            params={"collection_id": collection},
            headers={"X-Xuntu-Sync-Token": TOKEN},
        )
        assert got.status_code == 200, got.text
        return got.json()["papers"]


def _pull(machines: Machines, name: str, collection: str) -> dict:
    """`name` pulls `collection` from the other one."""
    other = LAPTOP if name == HOME else HOME
    with machines.on(name) as client:
        done = client.post("/api/sync/pull", json={"peer": URL[other], "collection_id": collection})
        assert done.status_code == 200, done.text
        return done.json()


def _both_ways(machines: Machines, collection: str) -> tuple[dict, dict]:
    return _pull(machines, LAPTOP, collection), _pull(machines, HOME, collection)


def _moved(summary: dict) -> tuple[int, int, int]:
    return summary["records_merged"], summary["files_fetched"], summary["bytes"]


def _seed(machines: Machines) -> tuple[str, list[str], str]:
    """Home has a category of three PDFs and a web page, with highlights and a guide."""
    with machines.on(HOME) as home:
        trip = _collection(home, "出差")
        pdfs = [_upload(home, width, trip) for width in (500, 510, 520)]
        _annotate(home, pdfs[0], a="home")
        _write_guide(home, pdfs[0], "v0")
        page = home.post(
            "/api/web/import-content",
            json={
                "content": "<html><body><article><h1>W</h1><p>Some web text.</p></article></body></html>",
                "format": "html",
                "title": "W",
            },
        ).json()["id"]
        _file(home, page, trip)
    with machines.on(LAPTOP):
        pass
    return trip, pdfs, page


# --- S1 S2 S3 ------------------------------------------------------------------------------


def test_both_ways_reaches_parity_and_a_second_run_moves_nothing(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, page = _seed(machines)
    first, back = _both_ways(machines, trip)
    assert first["records_merged"] == 4 and first["files_fetched"] == 3
    assert first["bytes"] > 0 and first["files_failed"] == []
    assert _moved(back) == (0, 0, 0), "the laptop holds exactly what home sent"

    # S1: the two sides describe the category identically.
    home, laptop = _manifest(machines, HOME, trip), _manifest(machines, LAPTOP, trip)
    assert home == laptop
    assert {row["paper_id"] for row in home} == {*pdfs, page}
    assert {row["paper_id"]: row["has_pdf"] for row in home} == {
        **dict.fromkeys(pdfs, True),
        page: False,
    }

    # S2: every PDF that arrived is the file its id names.
    for pid in pdfs:
        raw = (machines.data(LAPTOP) / pid / "source.pdf").read_bytes()
        assert hashlib.sha256(raw).hexdigest()[:24] == pid
    assert not list(machines.data(LAPTOP).glob(".sync-*")), "no part files left behind"

    with machines.on(LAPTOP) as laptop_client:
        assert _comments(laptop_client, pdfs[0]) == {"a": "home"}
        assert _recall(laptop_client, pdfs[0]) == "v0"
        listed = {p["id"]: p for p in laptop_client.get("/api/papers").json()}
        assert not any(listed[pid].get("pdf_detached") for pid in pdfs)
        snapshot = laptop_client.get(f"/api/papers/{page}/web-snapshot")
        assert snapshot.status_code == 200, "the web page came with the records"

    # S3: nothing changed, nothing moves, either way.
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


def _reading_events(machines: Machines, name: str) -> list[tuple]:
    with machines.on(name), closing(main.connect()) as db:
        return db.execute(
            "SELECT kind, paper_id, object_id, created_at FROM reading_events"
            " ORDER BY kind, paper_id, object_id"
        ).fetchall()


def test_reading_events_come_along_and_syncing_records_nothing(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    recorded = _reading_events(machines, HOME)
    assert {row[0] for row in recorded} == {"highlight", "synthesis"}, "home's own saves"
    _both_ways(machines, trip)
    assert _reading_events(machines, LAPTOP) == recorded, "as recorded, with home's times"

    # Both sides recorded the same thing at different moments: each keeps its own time and
    # the two still agree, so nothing moves.
    for name, at in ((HOME, 1.0), (LAPTOP, 2.0)):
        with machines.on(name), closing(main.connect()) as db, db:
            db.execute(
                "INSERT INTO reading_events VALUES ('grade', ?, ?, ?)", (pdfs[0], pdfs[0], at)
            )
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


def _seconds(machines: Machines, name: str) -> dict[str, int]:
    with machines.on(name) as client:
        body = client.get("/api/analytics/footprints").json()
        return {book["id"]: book["seconds"] for book in body["books"]}


def test_reading_time_read_on_two_machines_adds_up_once(machines: Machines, peer: Peer) -> None:
    trip, pdfs, _ = _seed(machines)
    _both_ways(machines, trip)
    for name, seconds in ((HOME, 600), (LAPTOP, 120)):
        with machines.on(name) as client:
            done = client.post(f"/api/papers/{pdfs[0]}/reading-time", json={"seconds": seconds})
            assert done.status_code == 200, done.text
    _both_ways(machines, trip)
    assert _seconds(machines, HOME)[pdfs[0]] == _seconds(machines, LAPTOP)[pdfs[0]] == 720
    # Syncing again, either way, counts nothing twice and moves nothing.
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]
    assert _seconds(machines, HOME)[pdfs[0]] == _seconds(machines, LAPTOP)[pdfs[0]] == 720
    # More reading at home since: only that comes over.
    with machines.on(HOME) as client:
        client.post(f"/api/papers/{pdfs[0]}/reading-time", json={"seconds": 60})
    _both_ways(machines, trip)
    assert _seconds(machines, LAPTOP)[pdfs[0]] == 780


def test_xunzhi_memory_stays_on_each_machine(machines: Machines, peer: Peer) -> None:
    trip, pdfs, _ = _seed(machines)
    with machines.on(HOME), closing(main.connect()) as db, db:
        xunzhi_memory.mute(db, "quote", f"synthesis:{pdfs[0]}", pdfs[0])
        xunzhi_memory.mention(db, "quote", f"verdict:{pdfs[0]}", pdfs[0])
    _both_ways(machines, trip)
    with machines.on(LAPTOP), closing(main.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM xunzhi_memory").fetchone()[0] == 0
    # Memory on one side only, or different on both: the two still agree; nothing moves.
    with machines.on(LAPTOP), closing(main.connect()) as db, db:
        xunzhi_memory.mute(db, "quote", f"note:{pdfs[1]}:x", pdfs[1])
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


# --- S4 ------------------------------------------------------------------------------------


def test_one_highlight_edit_sends_only_that_paper(machines: Machines, peer: Peer) -> None:
    trip, pdfs, _ = _seed(machines)
    _both_ways(machines, trip)
    with machines.on(HOME) as home:
        _annotate(home, pdfs[1], b="new on home")
    summary = _pull(machines, LAPTOP, trip)
    assert (summary["records_merged"], summary["files_fetched"]) == (1, 0)
    with machines.on(LAPTOP) as laptop:
        assert _comments(laptop, pdfs[1]) == {"b": "new on home"}


def _fields_of(client: TestClient, paper_id: str) -> dict:
    return client.get(f"/api/papers/{paper_id}").json()["custom_fields"]


def test_one_field_value_edit_sends_only_that_paper_and_both_sides_converge(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    with machines.on(HOME) as home:
        schema = home.get("/api/custom-fields/schema").json()
        made = home.post(
            "/api/fields",
            json={
                "base_version": schema["version"],
                "key": "notes",
                "label": "备注",
                "value_type": "text",
            },
        )
        assert made.status_code == 201, made.text
    _both_ways(machines, trip)

    with machines.on(HOME) as home:
        saved = home.put(f"/api/papers/{pdfs[1]}/fields", json={"values": {"notes": "读第三节"}})
        assert saved.status_code == 200, saved.text
    summary = _pull(machines, LAPTOP, trip)
    assert (summary["records_merged"], summary["files_fetched"]) == (1, 0)
    with machines.on(LAPTOP) as laptop:
        assert _fields_of(laptop, pdfs[1])["notes"] == {"value": "读第三节", "source": "manual"}
        laptop.put(f"/api/papers/{pdfs[1]}/fields", json={"values": {"notes": None}})
    assert _pull(machines, HOME, trip)["records_merged"] == 1
    with machines.on(HOME) as home:
        assert _fields_of(home, pdfs[1])["notes"] == {"value": None, "source": "manual_clear"}
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


def test_a_reset_to_the_rule_and_cleared_tags_reach_the_other_side(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    paper = pdfs[0]
    with machines.on(HOME) as home:
        _tier_field(home)
        rules = [{"match_kind": "venue_norm", "pattern": "Nature", "value": "q1"}]
        saved = home.put(
            "/api/fields/tier/lookup-rules",
            json={"base_version": _version(home), "mode": "replace", "rules": rules},
        )
        assert saved.status_code == 200, saved.text
        home.patch(f"/api/papers/{paper}/metadata", json={"venue": "Nature"})
        home.put(f"/api/papers/{paper}/fields", json={"values": {"tier": "q2", "tags": ["雷达"]}})
    _both_ways(machines, trip)
    with machines.on(LAPTOP) as laptop:
        assert _fields_of(laptop, paper)["tier"] == {"value": "q2", "source": "manual"}
        assert laptop.get(f"/api/papers/{paper}").json()["tags"] == ["雷达"]

    with machines.on(HOME) as home:
        reset = home.put(f"/api/papers/{paper}/fields", json={"reset": ["tier"]})
        assert reset.json()["custom_fields"]["tier"]["source"] == "rule"
        assert home.patch(f"/api/papers/{paper}/metadata", json={"tags": []}).status_code == 200
    assert _pull(machines, LAPTOP, trip)["records_merged"] == 1
    with machines.on(LAPTOP) as laptop:
        rule = {"value": "q1", "source": "rule", "matched_by": "venue_exact"}
        assert _fields_of(laptop, paper)["tier"] == rule
        assert laptop.get(f"/api/papers/{paper}").json()["tags"] == []
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


def _tier_rules(client: TestClient, *rules: tuple[str, str]) -> None:
    saved = client.put(
        "/api/fields/tier/lookup-rules",
        json={
            "base_version": _version(client),
            "mode": "replace",
            "rules": [
                {"match_kind": "venue_norm", "pattern": venue, "value": value}
                for venue, value in rules
            ],
        },
    )
    assert saved.status_code == 200, saved.text


def test_a_differing_rule_table_comes_back_to_choose_and_field_edits_are_counted(
    machines: Machines, peer: Peer
) -> None:
    """#23: the pull lists both tables row by row; 采用对方 is their table through the rules API."""
    trip, pdfs, _ = _seed(machines)
    with machines.on(HOME) as home:
        _tier_field(home)
        _tier_rules(home, ("Nature", "q1"), ("Science", "q2"))
    first = _pull(machines, LAPTOP, trip)
    assert first["rule_conflicts"] == [] and first["custom_fields_updated"] > 0
    with machines.on(LAPTOP) as laptop:
        _tier_rules(laptop, ("Nature", "q3"), ("Cell", "q1"))
        laptop_rules = laptop.get("/api/fields/tier/lookup-rules").json()["rules"]
    with machines.on(HOME) as home:
        saved = home.put(f"/api/papers/{pdfs[1]}/fields", json={"values": {"tier": "q4"}})
        assert saved.status_code == 200, saved.text
        home_rules = home.get("/api/fields/tier/lookup-rules").json()["rules"]

    summary = _pull(machines, LAPTOP, trip)
    assert (summary["records_merged"], summary["custom_fields_updated"]) == (1, 1)
    [conflict] = summary["rule_conflicts"]
    assert (conflict["field_key"], conflict["field_label"]) == ("tier", "分区")
    assert sorted((line["op"], line["pattern"]) for line in conflict["lines"]) == [
        ("+", "Science"),
        ("-", "Cell"),
        ("~", "Nature"),
    ]
    nature = next(line for line in conflict["lines"] if line["op"] == "~")
    assert (nature["value"], nature["local_value"]) == ("q1", "q3")
    with machines.on(LAPTOP) as laptop:
        assert laptop.get("/api/fields/tier/lookup-rules").json()["rules"] == laptop_rules
        taken = laptop.put(
            "/api/fields/tier/lookup-rules",
            json={
                "base_version": summary["rules_version"],
                "mode": "replace",
                "rules": conflict["rules"],
            },
        )
        assert taken.status_code == 200, taken.text
        assert laptop.get("/api/fields/tier/lookup-rules").json()["rules"] == home_rules
        assert _fields_of(laptop, pdfs[1])["tier"] == {"value": "q4", "source": "manual"}
    assert _pull(machines, LAPTOP, trip)["rule_conflicts"] == []


# --- S5 S6---------------------------------------------------------------------------------


def test_edits_on_both_sides_are_all_kept_and_a_clash_is_surfaced(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    _both_ways(machines, trip)
    with machines.on(LAPTOP) as laptop:
        _annotate(laptop, pdfs[0], from_laptop="l")
        _write_guide(laptop, pdfs[0], "laptop")
    with machines.on(HOME) as home:
        _annotate(home, pdfs[0], from_home="h")
        _write_guide(home, pdfs[0], "home")  # later, so it wins

    _both_ways(machines, trip)
    for name in (HOME, LAPTOP):
        with machines.on(name) as client:
            assert _comments(client, pdfs[0]) == {"a": "home", "from_laptop": "l", "from_home": "h"}
            assert _recall(client, pdfs[0]) == "home"
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)

    # The laptop's guide lost; it is kept beside the paper and listed under 「两边都改过」.
    with machines.on(LAPTOP) as laptop:
        (conflict,) = laptop.get("/api/migration/status").json()["conflicts"]
        assert (conflict["paper_id"], conflict["kind"]) == (pdfs[0], "guide")
        kept = laptop.get(f"/api/migration/conflicts/{pdfs[0]}/{conflict['name']}").json()
        assert kept["recall"] == "laptop"
    assert list((machines.data(LAPTOP) / pdfs[0] / "data" / "revisions").glob("conflict-guide-*"))


# --- S7 ------------------------------------------------------------------------------------


def test_a_cut_transfer_leaves_no_partial_pdf_and_the_next_run_resumes(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    peer.cut[pdfs[0]] = 300
    first = _pull(machines, LAPTOP, trip)
    assert first["files_failed"] == [pdfs[0]] and first["files_fetched"] == 2
    assert not (machines.data(LAPTOP) / pdfs[0] / "source.pdf").exists()
    assert (machines.data(LAPTOP) / f".sync-{pdfs[0]}.part").stat().st_size == 300

    peer.seen.clear()
    again = _pull(machines, LAPTOP, trip)
    assert (again["files_fetched"], again["files_failed"]) == (1, [])
    (fetch,) = [r for r in peer.seen if r.url.path == f"/api/sync/files/{pdfs[0]}"]
    assert fetch.headers["range"] == "bytes=300-", "it picked up where it was cut"
    raw = (machines.data(LAPTOP) / pdfs[0] / "source.pdf").read_bytes()
    assert hashlib.sha256(raw).hexdigest()[:24] == pdfs[0]
    _pull(machines, HOME, trip)
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)


def test_a_part_file_that_does_not_add_up_is_thrown_away(machines: Machines, peer: Peer) -> None:
    trip, pdfs, _ = _seed(machines)
    (machines.data(LAPTOP) / f".sync-{pdfs[0]}.part").write_bytes(b"not the start of that pdf")
    summary = _pull(machines, LAPTOP, trip)
    assert summary["files_failed"] == [pdfs[0]]
    assert not (machines.data(LAPTOP) / pdfs[0] / "source.pdf").exists()
    assert not (machines.data(LAPTOP) / f".sync-{pdfs[0]}.part").exists()
    assert _pull(machines, LAPTOP, trip)["files_failed"] == []
    raw = (machines.data(LAPTOP) / pdfs[0] / "source.pdf").read_bytes()
    assert hashlib.sha256(raw).hexdigest()[:24] == pdfs[0]


# --- S8 ------------------------------------------------------------------------------------


def test_without_the_token_the_sync_endpoints_say_401(machines: Machines, peer: Peer) -> None:
    trip, pdfs, _ = _seed(machines)
    calls = [
        ("GET", "/api/sync/manifest", {"params": {"collection_id": trip}}),
        ("GET", "/api/sync/collections", {}),
        ("POST", "/api/sync/records", {"json": {"collection_id": trip, "paper_ids": pdfs}}),
        ("GET", f"/api/sync/files/{pdfs[0]}", {}),
    ]
    with machines.on(HOME) as home:
        for method, path, kwargs in calls:
            for headers in ({}, {"X-Xuntu-Sync-Token": "wrong"}):
                got = home.request(method, path, headers=headers, **kwargs)
                assert got.status_code == 401, (path, headers, got.text)
            assert (
                home.request(
                    method, path, headers={"X-Xuntu-Sync-Token": TOKEN}, **kwargs
                ).status_code
                == 200
            )


def test_a_side_without_a_token_set_refuses_everyone(
    machines: Machines, peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip, _, _ = _seed(machines)
    monkeypatch.setenv("XUNTU_SYNC_TOKEN", "")
    with machines.on(HOME) as home:
        got = home.get(
            "/api/sync/manifest", params={"collection_id": trip}, headers={"X-Xuntu-Sync-Token": ""}
        )
        assert got.status_code == 401
        assert home.get("/api/sync/peers").json()["enabled"] is False


def test_a_wrong_token_refused_peer_off_the_list_or_redirect_changes_nothing(
    machines: Machines, peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip, pdfs, _ = _seed(machines)
    _pull(machines, LAPTOP, trip)
    with machines.on(HOME) as home:
        _annotate(home, pdfs[1], pending="a pull would bring this")
        _upload(home, 530, trip)
    before = _manifest(machines, LAPTOP, trip)

    with machines.on(LAPTOP) as laptop:
        # Not on the list: refused before anything is sent anywhere.
        sent = len(peer.seen)
        off_list = laptop.post(
            "/api/sync/pull", json={"peer": "http://evil.test", "collection_id": trip}
        )
        assert off_list.status_code == 403
        assert len(peer.seen) == sent

        peer.redirect = True
        redirected = laptop.post("/api/sync/pull", json={"peer": URL[HOME], "collection_id": trip})
        assert redirected.status_code == 502, redirected.text
        assert "169.254" not in str(peer.seen[-1].url)
        peer.redirect = False

        # One process, one environment: the token is bent on the way instead.
        peer.token = "not-what-home-expects"
        wrong = laptop.post("/api/sync/pull", json={"peer": URL[HOME], "collection_id": trip})
        assert wrong.status_code == 502, wrong.text
        peer.token = None

        # What the page is told: the peers, never the token.
        listed = laptop.get("/api/sync/peers").json()
        assert listed == {"enabled": True, "peers": list(PEERS)}
        assert TOKEN not in json.dumps(listed)

    assert _manifest(machines, LAPTOP, trip) == before
    assert _pull(machines, LAPTOP, trip)["records_merged"] == 2, "and a good pull still works"


def test_the_page_lists_the_peers_categories(machines: Machines, peer: Peer) -> None:
    trip, _, _ = _seed(machines)
    with machines.on(LAPTOP) as laptop:
        got = laptop.get("/api/sync/peer-collections", params={"peer": URL[HOME]})
        assert got.status_code == 200, got.text
        assert [(c["id"], c["name"]) for c in got.json()["collections"]] == [(trip, "出差")]
        refused = laptop.get("/api/sync/peer-collections", params={"peer": "http://evil.test"})
        assert refused.status_code == 403


# --- Ids that are not a PDF's hash ----------------------------------------------------------


def _doi_paper(machines: Machines, name: str, ident: str, like: str, **changes: object) -> None:
    """A `doi-*` record on `name`, shaped like paper `like` there (and with its PDF if it has one)."""
    with closing(main.connect()) as db, db:
        payload = json.loads(
            db.execute("SELECT payload FROM papers WHERE id = ?", (like,)).fetchone()[0]
        )
        payload.update(id=ident, **changes)
        db.execute("INSERT INTO papers(id, payload) VALUES (?, ?)", (ident, json.dumps(payload)))
    source = machines.data(name) / like / "source.pdf"
    if not changes.get("pdf_detached") and source.exists():
        (machines.data(name) / ident).mkdir()
        shutil.copy(source, machines.data(name) / ident / "source.pdf")


def test_a_doi_paper_is_checked_against_its_recorded_hash(machines: Machines, peer: Peer) -> None:
    trip, pdfs, _ = _seed(machines)
    _pull(machines, LAPTOP, trip)
    fetched, stub, lying = "doi-" + "a" * 20, "doi-" + "b" * 20, "doi-" + "c" * 20
    with machines.on(HOME) as home:
        _doi_paper(machines, HOME, fetched, pdfs[0])
        _doi_paper(machines, HOME, stub, pdfs[1])
        _doi_paper(machines, HOME, lying, pdfs[2], sha256="0" * 64)
        for ident in (fetched, stub, lying):
            _file(home, ident, trip)
    with machines.on(LAPTOP):
        _doi_paper(machines, LAPTOP, stub, pdfs[1], sha256="", pdf_detached=True)

    summary = _pull(machines, LAPTOP, trip)
    assert summary["files_failed"] == [lying], "a file that does not hash to its record"
    assert any(stub in warning for warning in summary["warnings"])
    laptop = machines.data(LAPTOP)
    raw = (laptop / fetched / "source.pdf").read_bytes()
    assert hashlib.sha256(raw).hexdigest()[:24] == pdfs[0], "the same file, under its DOI id"
    assert not (laptop / stub / "source.pdf").exists(), "binding a DOI stub is 补齐 PDF's job"
    assert not (laptop / lying / "source.pdf").exists()
    assert not list(laptop.glob(".sync-*"))


# --- Found in review ------------------------------------------------------------------------


def test_the_same_pdf_imported_on_both_sides_still_converges(
    machines: Machines, peer: Peer
) -> None:
    """Each side's own import time stays in its rows; it must not keep the digests apart."""
    trip, _, _ = _seed(machines)
    _both_ways(machines, trip)
    with machines.on(HOME) as home:
        twice = _upload(home, 555, trip)
        _annotate(home, twice, h="home")
    with machines.on(LAPTOP) as laptop:
        assert _upload(laptop, 555, trip) == twice
        _annotate(laptop, twice, l="laptop")
    _both_ways(machines, trip)
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


def test_when_the_records_cannot_be_had_nothing_lands(
    machines: Machines, peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip, pdfs, _ = _seed(machines)
    forward = peer.handle_request

    def no_records(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/sync/records":
            return httpx2.Response(302, headers={"Location": "http://169.254.169.254/"})
        return forward(request)

    monkeypatch.setattr(peer, "handle_request", no_records)
    with machines.on(LAPTOP) as laptop:
        got = laptop.post("/api/sync/pull", json={"peer": URL[HOME], "collection_id": trip})
        assert got.status_code == 502, got.text
        assert laptop.get("/api/papers").json() == []
    assert not any((machines.data(LAPTOP) / pid).exists() for pid in pdfs)


def test_an_unreadable_answer_is_a_refusal_not_a_crash(
    machines: Machines, peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip, _, _ = _seed(machines)
    html = httpx2.Response(
        200, headers={"content-type": "text/html"}, content=b"<html>proxy</html>"
    )
    monkeypatch.setattr(peer, "handle_request", lambda request: html)
    with machines.on(LAPTOP) as laptop:
        pulled = laptop.post("/api/sync/pull", json={"peer": URL[HOME], "collection_id": trip})
        assert pulled.status_code == 502, pulled.text
        listed = laptop.get("/api/sync/peer-collections", params={"peer": URL[HOME]})
        assert listed.status_code == 502, listed.text


def test_one_pull_at_a_time(machines: Machines, peer: Peer) -> None:
    trip, _, _ = _seed(machines)
    with machines.on(LAPTOP) as laptop:
        with peer_sync._PULLING:
            busy = laptop.post("/api/sync/pull", json={"peer": URL[HOME], "collection_id": trip})
        assert busy.status_code == 409
    assert _pull(machines, LAPTOP, trip)["files_fetched"] == 3, "and it is free again"


def _canvas_guide(client: TestClient, paper_id: str, pan_x: int) -> None:
    url = f"/api/papers/{paper_id}/reading-guide"
    guide = {
        "version": 1,
        "example": False,
        "sourceSha256": client.get(f"/api/papers/{paper_id}").json()["sha256"],
        "framework": {"problem": "P", "gap": "G", "approach": "A", "contribution": "C"},
        "recall": f"canvas at {pan_x}",
        "claims": [],
        "objectCanvas": {
            "version": 1,
            "viewport": {"panX": pan_x, "panY": 20, "zoom": 1.0},
            "nodes": [],
            "edges": [],
        },
    }
    saved = client.put(
        url, json={"base_version": client.get(url).json()["version"], "guide": guide}
    )
    assert saved.status_code == 200, saved.text


def _pan_x(client: TestClient, paper_id: str) -> int:
    guide = client.get(f"/api/papers/{paper_id}/reading-guide").json()["guide"]
    return int(guide["objectCanvas"]["viewport"]["panX"])


def test_a_guide_with_an_object_canvas_converges(machines: Machines, peer: Peer) -> None:
    """The canvas layout travels with its own time and the later save wins, as the guide does."""
    trip, pdfs, _ = _seed(machines)
    with machines.on(HOME) as home:
        _canvas_guide(home, pdfs[0], 10)
    _both_ways(machines, trip)
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]

    # Both move it once: the same number of saves each, so only the time can tell them apart.
    with machines.on(HOME) as home:
        _canvas_guide(home, pdfs[0], 20)
    with machines.on(LAPTOP) as laptop:
        _canvas_guide(laptop, pdfs[0], 99)
    _both_ways(machines, trip)
    for name in (HOME, LAPTOP):
        with machines.on(name) as client:
            assert _pan_x(client, pdfs[0]) == 99
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]


def test_a_paper_folder_that_cannot_be_written_fails_that_file_only(
    machines: Machines, peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip, pdfs, _ = _seed(machines)
    broken = sorted(pdfs)[1]
    real = peer_sync.source_pdf_path

    def guarded(data: Path, ident: str) -> Path:
        if ident == broken and data.resolve() == machines.data(LAPTOP).resolve():
            raise SourceIntegrityError("论文原文目录不可访问")
        return real(data, ident)

    monkeypatch.setattr(peer_sync, "source_pdf_path", guarded)
    summary = _pull(machines, LAPTOP, trip)
    assert summary["files_failed"] == [broken] and summary["files_fetched"] == 2
    assert not (machines.data(LAPTOP) / f".sync-{broken}.part").exists()
    with machines.on(LAPTOP) as laptop:
        listed = {p["id"]: p for p in laptop.get("/api/papers").json()}
    assert [pid for pid in pdfs if listed[pid].get("pdf_detached")] == [broken]


def test_a_pdf_that_arrived_another_way_clears_its_part_file(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    peer.cut[pdfs[0]] = 300
    _pull(machines, LAPTOP, trip)
    part = machines.data(LAPTOP) / f".sync-{pdfs[0]}.part"
    assert part.exists()
    with machines.on(LAPTOP) as laptop:
        attached = laptop.post(
            "/api/migration/attach-pdf",
            params={"filename": "p.pdf", "paper_id": pdfs[0]},
            headers={"Content-Type": "application/pdf"},
            content=(machines.data(HOME) / pdfs[0] / "source.pdf").read_bytes(),
        )
        assert attached.status_code == 200, attached.text
    assert _pull(machines, LAPTOP, trip)["files_fetched"] == 0
    assert not part.exists()


def test_a_value_typed_before_the_other_side_made_it_an_option_converges(
    machines: Machines, peer: Peer
) -> None:
    trip, pdfs, _ = _seed(machines)
    paper = pdfs[1]
    with machines.on(HOME) as home:
        topics = {"key": "topics", "label": "主题", "value_type": "multi_select"}
        body = {"base_version": _version(home), **topics, "allow_custom_values": True}
        assert home.post("/api/fields", json=body).status_code == 201
    _both_ways(machines, trip)
    with machines.on(LAPTOP) as laptop:
        options = [{"key": "fog", "label": "Fog"}]
        body = {"base_version": _version(laptop), "options": options}
        assert laptop.put("/api/fields/topics", json=body).status_code == 200
    with machines.on(HOME) as home:
        saved = home.put(f"/api/papers/{paper}/fields", json={"values": {"topics": ["Fog"]}})
        assert saved.status_code == 200, saved.text

    _both_ways(machines, trip)
    rows = {}
    for name in (HOME, LAPTOP):
        with machines.on(name), closing(main.connect()) as db:
            rows[name] = db.execute(
                "SELECT value_json, updated_at FROM paper_field_values "
                "WHERE paper_id = ? AND field_key = 'topics'",
                (paper,),
            ).fetchall()
    assert [tuple(row) for row in rows[HOME]] == [tuple(row) for row in rows[LAPTOP]]
    assert rows[HOME][0][0] == '["fog"]'
    assert [_moved(s) for s in _both_ways(machines, trip)] == [(0, 0, 0), (0, 0, 0)]
    assert _manifest(machines, HOME, trip) == _manifest(machines, LAPTOP, trip)
