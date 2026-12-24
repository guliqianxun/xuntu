"""寻之 notes what a proposal would write over when it makes it (#94). What the reader changes after
that stays: confirming the proposal then is refused (409). One that only adds is never refused, and
proposals made together do not spoil each other."""

from __future__ import annotations

import io
import itertools
import json
import socket
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any, NamedTuple

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.agent import pi_agent
from xuntu.library.rss import schedule

WIDTH = itertools.count(600)  # every paper a different file


class Library(NamedTuple):
    """Three papers in no category, two categories and one entry of a feed, made for one test."""

    client: TestClient
    one: str
    two: str
    three: str
    a: str
    b: str
    feed: str
    entry: str

    def ok(self, method: str, path: str, **body: Any) -> Any:
        response = self.client.request(method, f"/api{path}", json=body or None)
        assert response.is_success, response.text
        return response.json()

    def propose(self, action: str, payload: dict[str, Any]) -> str:
        """As a tool of 寻之 makes it: stored, waiting for the reader."""
        session = self.ok("POST", "/agent/sessions")["id"]
        deps = main.PI_AGENT._build_turn_deps(session_id=session, with_proposal_writer=True)
        made = deps.create_proposal(action_type=action, title="t", summary="s", payload=payload)
        return made.proposal_id

    def confirm(self, proposal: str) -> Any:
        return self.client.post(f"/api/agent/proposals/{proposal}/confirm")

    def put_in(self, paper: str, *categories: str) -> None:
        version = self.ok("GET", "/organization")["version"]
        body = {"base_version": version, "collection_ids": categories}
        self.ok("PUT", f"/papers/{paper}/collections", **body)

    def categories(self, paper: str) -> list[str]:
        held = self.ok("GET", "/organization")["memberships"]
        return sorted(row["collection_id"] for row in held if row["paper_id"] == paper)

    def parent(self, paper: str) -> str | None:
        return self.ok("GET", f"/papers/{paper}").get("parent_paper_id")

    def whiteboard(self, *titles: str) -> None:
        """The reader's own whiteboard: a card for each title, ids n1, n2…"""
        guide = self.ok("GET", f"/papers/{self.one}/reading-guide")
        digest = self.ok("GET", f"/papers/{self.one}")["sha256"]
        cards = [_card(f"n{at}", title) for at, title in enumerate(titles, 1)]
        blank = dict.fromkeys(("problem", "gap", "approach", "contribution"), "")
        body = {
            "version": 1,
            "sourceSha256": digest,
            "example": False,
            "framework": blank,
            "recall": "",
            "claims": [],
            "objectCanvas": {"version": 1, "nodes": cards, "edges": []},
        }
        path = f"/papers/{self.one}/reading-guide"
        self.ok("PUT", path, base_version=guide["version"], guide=body)

    def cards(self) -> list[str]:
        guide = self.ok("GET", f"/papers/{self.one}/reading-guide")["guide"] or {}
        return [node["title"] for node in (guide.get("objectCanvas") or {}).get("nodes") or []]

    def macro(self, definition: str, paper: str) -> None:
        self.ok("PUT", "/latex-macros", paper_id=paper, name="\\TV", definition=definition)

    def macros(self, paper: str) -> list[str]:
        """What each stands for, and whether it was typed in (manual) or guessed."""
        held = self.ok("GET", "/latex-macros")["items"]
        return [f"{row['definition']} {row['source']}" for row in held if row["paper_id"] == paper]

    def remind(self, note: str) -> None:
        body = {"entry_ids": [self.entry], "action": "set_follow_up", "follow_up_note": note}
        self.ok("POST", "/rss/entries/batch", **body)

    def reminder(self) -> str:
        with closing(main.connect()) as db:
            query = "SELECT follow_up_note FROM rss_entries WHERE id = ?"
            return str(db.execute(query, (self.entry,)).fetchone()[0])

    def fetched(self) -> int:
        """How often the page of the entry was asked for, to save it."""
        jobs = self.ok("GET", "/web/import-jobs")["jobs"]
        return sum(job["url"].endswith(f"/{self.entry}") for job in jobs)

    def subscribe(self, category: str) -> None:
        body = {"feed_url": self.feed, "title": "我起的名", "category": category}
        self.ok("POST", "/rss/feeds", fetch_now=False, **body)

    def subscribed(self) -> list[str]:
        feeds = self.ok("GET", "/rss/feeds")["feeds"]
        return [feed["category"] for feed in feeds if feed["feed_url"] == self.feed]


def _card(ident: str, title: str) -> dict[str, Any]:
    return {"id": ident, "kind": "note", "x": 0, "y": 0, "title": title, "markdown": ""}


def _pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=next(WIDTH), height=800)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    root = tmp_path_factory.mktemp("proposal-versions")
    (root / "library").mkdir()
    public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
    nothing_new = {"not_modified": True, "etag": "", "last_modified": ""}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main, "DATA", root / "data")
        patch.setattr(main, "LIBRARY", root / "library")
        patch.delenv("XUNTU_ZOTERO_DB", raising=False)
        patch.setenv("XUNTU_DISABLE_RSS_SCHEDULER", "1")
        patch.setattr(socket, "getaddrinfo", lambda *_, **__: [public])
        patch.setattr(schedule, "fetch_rss_conditional", lambda *_, **__: nothing_new)
        patch.setattr(main.WEB_IMPORTER, "_run", lambda *_, **__: None)  # no page is fetched
        patch.setattr(main.WEB_IMPORTER, "_jobs", {})  # nor left in the queue for the next test
        with TestClient(main.app) as opened:
            yield opened


@pytest.fixture
def library(client: TestClient) -> Library:
    mark = next(WIDTH)
    papers = [
        client.post(
            f"/api/papers/upload?filename={mark}-{name}.pdf&parse=false",
            content=_pdf(),
            headers={"Content-Type": "application/pdf"},
        ).json()["id"]
        for name in ("one", "two", "three")
    ]
    categories = []
    for name in ("甲", "乙"):
        version = client.get("/api/organization").json()["version"]
        body = {"base_version": version, "name": f"{name}{mark}"}
        held = client.post("/api/collections", json=body).json()["collections"]
        categories.append(next(row["id"] for row in held if row["name"] == f"{name}{mark}"))
    client.get("/api/rss/feeds")
    with closing(main.connect()) as db, db:
        db.execute(
            "INSERT INTO rss_feeds (id, title, feed_url, created_at, updated_at)"
            " VALUES (?, 'f', ?, 0, 0)",
            (f"feed-{mark}", f"https://example.org/{mark}/other.xml"),
        )
        db.execute(
            "INSERT INTO rss_entries (id, feed_id, entry_uid, title, link, created_at)"
            " VALUES (?, ?, 'u', 'e', ?, 0)",
            (f"entry-{mark}", f"feed-{mark}", f"https://example.org/entry-{mark}"),
        )
    feed = f"https://example.org/{mark}/feed.xml"
    return Library(client, *papers, *categories, feed, f"entry-{mark}")


class Case(NamedTuple):
    action: str
    payload: Callable[[Library], dict[str, Any]]
    by_hand: Callable[[Library], Any]  # what the reader does after the proposal was made
    stored: Callable[[Library], Any]  # what the two are about
    mine: Callable[[Library], Any]  # stored, after the reader's change
    proposed: Callable[[Library], Any]  # stored, after a confirm nothing stands in the way of
    before: Callable[[Library], Any] = lambda lib: None  # there already when it was proposed


def _reset(lib: Library) -> dict[str, Any]:
    return {"mode": "replace", "assignments": [{"paper_id": lib.one, "collection_ids": [lib.a]}]}


def _attach(lib: Library) -> dict[str, Any]:
    return {"target_parent_id": lib.two, "child_papers": [{"id": lib.one}]}


def _whiteboard(mode: str) -> Callable[[Library], dict[str, Any]]:
    cards = [_card("n1", "寻之的")]
    return lambda lib: {"paper_id": lib.one, "mode": mode, "nodes": cards, "edges": []}


def _macros(scope: str) -> Callable[[Library], dict[str, Any]]:
    macros = [{"name": "\\TV", "definition": "寻之的", "source": "guess"}]
    return lambda lib: {"paper_id": lib.one, "scope": scope, "macros": macros}


def _save(lib: Library) -> dict[str, Any]:
    return {"mode": "web", "items": [{"id": lib.entry}]}


CASES = {
    "categories": Case(
        "organize_papers",
        _reset,
        by_hand=lambda lib: lib.put_in(lib.one, lib.b),
        stored=lambda lib: lib.categories(lib.one),
        mine=lambda lib: [lib.b],
        proposed=lambda lib: [lib.a],
    ),
    "taken out of its category": Case(
        "organize_papers",
        _reset,
        before=lambda lib: lib.put_in(lib.one, lib.b),
        by_hand=lambda lib: lib.put_in(lib.one),
        stored=lambda lib: lib.categories(lib.one),
        mine=lambda lib: [],
        proposed=lambda lib: [lib.a],
    ),
    "parent": Case(
        "attach_papers",
        _attach,
        by_hand=lambda lib: lib.ok("POST", f"/papers/{lib.one}/attach", target_parent_id=lib.three),
        stored=lambda lib: lib.parent(lib.one),
        mine=lambda lib: lib.three,
        proposed=lambda lib: lib.two,
    ),
    "a child of what moves": Case(
        "attach_papers",
        _attach,
        by_hand=lambda lib: lib.ok("POST", f"/papers/{lib.three}/attach", target_parent_id=lib.one),
        stored=lambda lib: (lib.parent(lib.one), lib.parent(lib.three)),
        mine=lambda lib: (None, lib.one),
        proposed=lambda lib: (lib.two, None),
    ),
    "what it is to go under": Case(
        "attach_papers",
        _attach,
        by_hand=lambda lib: lib.ok("POST", f"/papers/{lib.two}/attach", target_parent_id=lib.three),
        stored=lambda lib: (lib.parent(lib.one), lib.parent(lib.two)),
        mine=lambda lib: (None, lib.three),
        proposed=lambda lib: (lib.two, None),
    ),
    "the whole whiteboard": Case(
        "build_object_canvas",
        _whiteboard("replace"),
        by_hand=lambda lib: lib.whiteboard("我的", "我的二"),
        stored=Library.cards,
        mine=lambda lib: ["我的", "我的二"],
        proposed=lambda lib: ["寻之的"],
    ),
    "a card on the whiteboard": Case(
        "build_object_canvas",
        _whiteboard("merge"),
        before=lambda lib: lib.whiteboard("原来的", "别的"),
        by_hand=lambda lib: lib.whiteboard("我改过的", "别的"),
        stored=Library.cards,
        mine=lambda lib: ["我改过的", "别的"],
        proposed=lambda lib: ["寻之的", "别的"],
    ),
    "a paper's macro": Case(
        "save_latex_macros",
        _macros("paper"),
        by_hand=lambda lib: lib.macro("我的", lib.one),
        stored=lambda lib: lib.macros(lib.one),
        mine=lambda lib: ["我的 manual"],
        proposed=lambda lib: ["寻之的 guess"],
    ),
    "a guess the reader has made theirs": Case(
        "save_latex_macros",
        _macros("paper"),
        before=lambda lib: lib.confirm(lib.propose("save_latex_macros", _macros("paper")(lib))),
        by_hand=lambda lib: lib.macro("寻之的", lib.one),
        stored=lambda lib: lib.macros(lib.one),
        mine=lambda lib: ["寻之的 manual"],
        proposed=lambda lib: ["寻之的 guess"],
    ),
    "a macro for every paper": Case(
        "save_latex_macros",
        _macros("global"),
        before=lambda lib: lib.macro("原来的", ""),
        by_hand=lambda lib: lib.macro("我的", ""),
        stored=lambda lib: lib.macros(""),
        mine=lambda lib: ["我的 manual"],
        proposed=lambda lib: ["寻之的 guess"],
    ),
    "subscription": Case(
        "subscribe_rss_feed",
        lambda lib: {"feed_url": lib.feed, "title": "寻之起的名", "category": "寻之的"},
        by_hand=lambda lib: lib.subscribe("我的"),
        stored=Library.subscribed,
        mine=lambda lib: ["我的"],
        proposed=lambda lib: ["寻之的"],
    ),
    "reminder": Case(
        "follow_up_rss_entries",
        lambda lib: {
            "items": [{"id": lib.entry}],
            "follow_up_at": 4e9,
            "follow_up_note": "寻之的",
        },
        by_hand=lambda lib: lib.remind("我的"),
        stored=Library.reminder,
        mine=lambda lib: "我的",
        proposed=lambda lib: "寻之的",
    ),
    "a reminder that saving takes away": Case(
        "save_rss_entries",
        _save,
        by_hand=lambda lib: lib.remind("我的"),
        stored=lambda lib: (lib.reminder(), lib.fetched()),
        mine=lambda lib: ("我的", 0),
        proposed=lambda lib: ("", 1),
    ),
    "an entry the reader has saved": Case(
        "save_rss_entries",
        _save,
        by_hand=lambda lib: lib.ok("POST", f"/rss/entries/{lib.entry}/save", mode="web"),
        stored=Library.fetched,
        mine=lambda lib: 1,
        proposed=lambda lib: 1,
    ),
}
# What only adds, or (a canvas frame) checks what it fills by itself.
ONLY_ADDS = {"create_collection", "import_web_urls", "fill_topic_frame"}


@pytest.mark.parametrize("name", CASES)
def test_what_the_reader_changed_since_stays(library: Library, name: str) -> None:
    case = CASES[name]
    case.before(library)
    proposal = library.propose(case.action, case.payload(library))
    case.by_hand(library)
    assert case.stored(library) == case.mine(library)

    refused = library.confirm(proposal)

    assert refused.status_code == 409, refused.text
    assert case.stored(library) == case.mine(library)
    with closing(main.connect()) as db:
        query = "SELECT status, error FROM agent_proposals WHERE id = ?"
        row = db.execute(query, (proposal,)).fetchone()
    assert tuple(row) == ("failed", refused.json()["detail"])
    assert library.confirm(proposal).status_code == 409  # and it stays refused
    assert case.stored(library) == case.mine(library)


@pytest.mark.parametrize("name", CASES)
def test_nothing_changed_since_and_it_does_what_it_says(library: Library, name: str) -> None:
    case = CASES[name]
    case.before(library)
    proposal = library.propose(case.action, case.payload(library))

    confirmed = library.confirm(proposal)

    assert confirmed.status_code == 200, confirmed.text
    assert case.stored(library) == case.proposed(library)


def test_adding_to_a_category_is_never_refused(library: Library) -> None:
    proposal = library.propose("organize_papers", _reset(library) | {"mode": "add"})
    library.put_in(library.one, library.b)

    assert library.confirm(proposal).status_code == 200
    assert library.categories(library.one) == sorted([library.a, library.b])


def test_new_cards_are_added_to_a_whiteboard_changed_since(library: Library) -> None:
    library.whiteboard("原来的")
    payload = _whiteboard("merge")(library) | {"nodes": [_card("new", "寻之的")]}
    proposal = library.propose("build_object_canvas", payload)
    library.whiteboard("我改过的", "我加的")

    assert library.confirm(proposal).status_code == 200
    assert library.cards() == ["我改过的", "我加的", "寻之的"]


def test_proposals_made_together_do_not_spoil_each_other(library: Library) -> None:
    def reset(paper: str) -> str:
        assigned = [{"paper_id": paper, "collection_ids": [library.a]}]
        payload = {"mode": "replace", "assignments": assigned}
        return library.propose("organize_papers", payload)

    made = [
        library.propose("create_collection", {"name": f"丙{next(WIDTH)}"}),
        reset(library.one),
        reset(library.two),
        library.propose(
            "attach_papers", _attach(library) | {"child_papers": [{"id": library.three}]}
        ),
    ]
    library.ok(
        "PUT",
        f"/papers/{library.three}/collections",
        collection_ids=[],
        base_version=(library.ok("GET", "/organization")["version"]),
    )

    assert [library.confirm(proposal).status_code for proposal in made] == [200] * 4
    assert library.categories(library.one) == library.categories(library.two) == [library.a]


def test_of_two_for_the_same_paper_the_one_left_over_does_not_undo_the_other(
    library: Library,
) -> None:
    first = library.propose("organize_papers", _reset(library))
    better = _reset(library)
    better["assignments"][0]["collection_ids"] = [library.b]
    second = library.propose("organize_papers", better)

    assert library.confirm(second).status_code == 200
    assert library.confirm(first).status_code == 409
    assert library.categories(library.one) == [library.b]


@pytest.mark.parametrize(("mode", "answer"), [("replace", 409), ("add", 200)])
def test_one_left_from_an_older_version(library: Library, mode: str, answer: int) -> None:
    """It noted the version of all categories, or nothing: what it writes over cannot be compared,
    so only one that adds still goes through."""
    proposal = library.propose("organize_papers", _reset(library) | {"mode": mode})
    left = json.dumps({"base_version": 3} | _reset(library) | {"mode": mode})
    with closing(main.connect()) as db, db:
        db.execute("UPDATE agent_proposals SET payload_json = ? WHERE id = ?", (left, proposal))
    library.put_in(library.one, library.b)

    assert library.confirm(proposal).status_code == answer
    assert library.b in library.categories(library.one)


def test_other_sites_can_ask_for_a_collection_too(library: Library) -> None:
    """Only recommendations are one subscription per category, whatever else the address says."""
    feed = f"{library.feed}?collection=all"
    proposal = library.propose("subscribe_rss_feed", {"feed_url": feed, "category": "寻之的"})
    theirs = f"https://example.net/{next(WIDTH)}.xml?collection=all"
    library.ok("POST", "/rss/feeds", feed_url=theirs, fetch_now=False)

    assert library.confirm(proposal).status_code == 200


@pytest.mark.parametrize(
    ("action", "payload", "answer"),
    [
        ("organize_papers", lambda lib: {"mode": "replace"}, 200),
        ("attach_papers", lambda lib: {"target_parent_id": lib.two}, 200),
        ("build_object_canvas", lambda lib: {"mode": "merge"}, 409),
        ("build_object_canvas", lambda lib: {"mode": "merge", "paper_id": lib.one}, 200),
        (
            "build_object_canvas",
            lambda lib: {"mode": "merge", "paper_id": lib.one, "nodes": ["no card"]},
            200,
        ),
        ("save_latex_macros", lambda lib: {"scope": "paper", "paper_id": lib.one}, 200),
        ("follow_up_rss_entries", lambda lib: {}, 422),
        ("save_rss_entries", lambda lib: {}, 200),
    ],
)
def test_one_with_a_part_missing_gets_an_answer(
    library: Library, action: str, payload: Callable[[Library], dict[str, Any]], answer: int
) -> None:
    assert library.confirm(library.propose(action, payload(library))).status_code == answer


def test_a_guide_that_does_not_read_stops_no_proposal(library: Library) -> None:
    library.whiteboard("原来的")
    with closing(main.connect()) as db, db:
        update = "UPDATE material_overviews SET guide_json = '{' WHERE material_id = ?"
        db.execute(update, (library.one,))

    proposal = library.propose("build_object_canvas", _whiteboard("merge")(library))

    assert library.confirm(proposal).status_code == 200
    assert library.cards() == ["寻之的"]


def test_every_kind_of_proposal_says_what_it_writes_over() -> None:
    """A new kind goes red here until it is in the list, with a case above if it writes over
    anything."""
    from xuntu.agent.proposal_versions import WRITES_OVER

    built_in = {action for pack in pi_agent._default_packs() for action in pack.action_types}
    assert built_in == set(WRITES_OVER)
    assert {case.action for case in CASES.values()} == built_in - ONLY_ADDS
    assert {action for action, over in WRITES_OVER.items() if over is None} == ONLY_ADDS
