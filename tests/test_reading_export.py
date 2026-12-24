"""Reading export preserves saved evidence without initializing or changing it."""

import hashlib
import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from threading import Event, Thread

import pytest
from test_paper_reader import (  # noqa: F401
    ACTOR,
    BASE,
    note,
    save_highlight,
    save_notes,
)
from test_paper_reader import paper_reader as base_paper_reader

from xuntu.knowledge import reading_export

URL = BASE + "/reading-export"


@pytest.fixture
def paper_reader(tmp_path):
    for state in base_paper_reader.__wrapped__(tmp_path):
        with closing(sqlite3.connect(tmp_path / "xuntu.sqlite3")) as database:
            database.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            database.execute(
                "INSERT INTO papers VALUES (?, ?)", (state[1]["id"], json.dumps(state[1]))
            )
            database.commit()
        yield state


def files(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def graph_on_disk(directory):
    with closing(sqlite3.connect(directory / "data/knowledge.sqlite3")) as database:
        return json.loads(database.execute("SELECT payload FROM graph WHERE id=1").fetchone()[0])


@pytest.mark.parametrize("state", ["imported", "queued", "parsing", "error", "ready"])
def test_empty_export_needs_no_parse_and_creates_no_storage(paper_reader, state):
    client, paper, _, directory, _ = paper_reader
    paper["state"] = state
    before = files(directory)
    response = client.get(URL)
    assert response.status_code == 200, response.text
    packet = response.json()
    assert packet["schema"] == "xuntu-reading-export@1"
    assert packet["scope"] == "current_annotations_and_saved_note_graph"
    assert packet["pdf"]["identity_verified"] is True
    assert packet["annotations"]["document"]["annotations"] == []
    assert packet["annotations"]["stored_document"] is None
    assert packet["graph"] == reading_export.note_graph.empty()
    assert packet["not_a_backup"] is True
    assert "annotation_history_files" in packet["excluded"]
    assert "attachment" in response.headers["content-disposition"]
    markdown = client.get(URL + "?format=markdown")
    assert markdown.status_code == 200
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert "尚无已保存笔记" in markdown.text
    assert files(directory) == before
    assert not (directory / "data").exists()


def test_current_annotation_never_replaces_fixed_history_or_old_note_revisions(paper_reader):
    client, _, _, directory, _ = paper_reader
    saved = save_highlight(client)
    first = save_notes(
        client,
        [note("memo", body="First personal interpretation")],
        native_anchor_ids={"memo": ["native"]},
        pdf_revision=saved["revision"],
    ).json()
    anchor_id = first["notes"]["memo"]["anchor_ids"][0]
    changed = deepcopy(saved)
    changed["document"]["annotations"][0].update(
        text="Current changed quotation", comment="Current personal comment"
    )
    changed["document"]["entities"][0]["decision"] = "excluded"
    assert client.put(BASE + "/pdf-annotations", json=changed).status_code == 200
    revised = {
        **first["notes"]["memo"],
        "revision_id": "memo-2",
        "body": "Current personal interpretation",
    }
    assert save_notes(client, [revised]).status_code == 200
    before = files(directory)
    expected = graph_on_disk(directory)
    packet = client.get(URL).json()
    assert packet["graph"] == expected
    assert packet["graph"]["anchors"][anchor_id]["text"] == "Original quote"
    assert (
        packet["graph"]["revisions"]["memo-1"]["payload"]["body"] == "First personal interpretation"
    )
    assert packet["annotations"]["document"]["entities"][0]["decision"] == "excluded"
    markdown = client.get(URL + "?format=markdown").text
    current, fixed = markdown.split("## 固定历史出处", 1)
    assert "Current changed quotation" in current and '"decision": "excluded"' in current
    assert "Current personal comment" in current and "Current personal interpretation" in current
    assert "Original quote" in fixed and "Current changed quotation" not in fixed
    assert "First personal interpretation" not in markdown  # Full revision prose is JSON-only.
    assert files(directory) == before


def test_export_does_not_refresh_new_parser_sources(paper_reader):
    client, paper, sources, directory, _ = paper_reader
    paper["state"] = "ready"
    sources.append(
        {"id": "old", "text": "Old parsed text", "page": 1, "kind": "text", "bbox": None}
    )
    available = client.get(BASE + "/knowledge").json()["sources"][0]
    assert (
        save_notes(
            client,
            [note("memo", citations=[{"block_id": available["id"], "quote": available["text"]}])],
        ).status_code
        == 200
    )
    expected = graph_on_disk(directory)
    sources[0]["text"] = "New parser version, never saved in graph"
    before = files(directory)
    packet = client.get(URL).json()
    assert packet["graph"] == expected
    assert "New parser version" not in client.get(URL + "?format=markdown").text
    assert files(directory) == before


def test_missing_original_still_exports_saved_notes_but_mismatched_original_refuses(paper_reader):
    client, paper, _, directory, _ = paper_reader
    assert save_notes(client, [note("memo")]).status_code == 200
    pdf = directory / "source.pdf"
    original = pdf.read_bytes()
    pdf.unlink()
    before = files(directory)
    packet = client.get(URL).json()
    assert packet["pdf"] == {
        "paper_id": "paper",
        "title": paper["title"],
        "source_sha256": paper["sha256"],
        "page_count": 2,
        "availability": "missing",
        "identity_verified": False,
    }
    assert packet["graph"]["notes"]["memo"]["body"] == "memo"
    assert "原 PDF 缺失" in client.get(URL + "?format=markdown").text
    assert files(directory) == before
    pdf.write_bytes(original + b"modified")
    assert client.get(URL).status_code == 409


def test_machine_cross_page_unknown_attribution_and_literal_markdown(paper_reader):
    client, paper, _, directory, _ = paper_reader
    saved = save_highlight(client)
    document = saved["document"]
    annotation = document["annotations"][0]
    literal = '# forged heading\n```\n<img src="remote"> ![image](https://example.invalid)\n```'
    annotation.update(
        text=literal,
        comment="Author interpretation only",
        position={
            "pageIndex": 0,
            "rects": [[10, 10, 50, 30]],
            "additionalPages": [{"pageIndex": 1, "rects": [[10, 20, 40, 40]]}],
        },
        xuntu_text_source={
            "kind": "mineru_layout",
            "source_sha256": paper["sha256"],
            "archive_sha256": "b" * 64,
            "layout_sha256": "c" * 64,
            "layout_member": "layout.json",
            "offset_unit": "unicode_codepoint",
            "precision": "layout_span",
            "segments": [],
        },
    )
    # A retained machine record is exported without re-running receipt publication.
    path = directory / "data/pdf_annotations.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert save_notes(client, [note("memo", body=literal)]).status_code == 200
    before = files(directory)
    packet = client.get(URL).json()
    assert packet["annotations"]["document"]["annotations"][0] == annotation
    markdown = client.get(URL + "?format=markdown").text
    assert "页码：1–2" in markdown
    assert "机器解析文字：未核验" in markdown
    assert "不代表逐字字形定位" in markdown
    assert '"kind": "human"' in markdown  # Saved actor does not erase the machine warning.
    assert "````text\n" + literal + "\n````" in markdown
    assert files(directory) == before
    area = {
        "id": "legacy-area",
        "type": "image",
        "text": "",
        "color": "#ffd400",
        "sortIndex": "0",
        "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
    }
    document["annotations"] = [area]
    document["entities"] = []
    path.write_text(json.dumps(document), encoding="utf-8")
    markdown = client.get(URL + "?format=markdown").text
    assert '"kind": "unknown"' in markdown and "不含文字摘录" in markdown


def test_merge_envelope_and_full_history_export_without_rewriting(paper_reader):
    client, _, _, directory, _ = paper_reader
    state = save_notes(client, [note("one"), note("two")]).json()
    proposal = {
        "id": "merge",
        "inputs": [{"record_id": name, "revision_id": name + "-1"} for name in ("one", "two")],
        "classification": "duplicate",
        "rationale": "Saved proposal",
        "boundary_comparison": [
            {"name": "scope", "result": "equal", "rationale": "Explicitly reviewed"}
        ],
        "preview": note("merged"),
        "preview_links": [
            {
                "id": "from-" + name,
                "revision_id": "from-" + name + "-1",
                "source": {"record_id": name, "revision_id": name + "-1"},
                "target": {"kind": "note", "record_id": "merged", "revision_id": "merged-1"},
                "relation": "part_of",
                "rationale": "Keep original as provenance child",
            }
            for name in ("one", "two")
        ],
        "actor": ACTOR,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    result = client.post(
        BASE + "/knowledge/merges", json={"base_version": state["version"], "proposal": proposal}
    )
    assert result.status_code == 200, result.text
    before = files(directory)
    exported = client.get(URL)
    assert exported.status_code == 200, exported.text
    assert exported.json()["graph"] == graph_on_disk(directory)
    assert exported.json()["graph"]["merges"]["merge"]["request"]["id"] == "merge"
    assert client.get(URL + "?format=markdown").status_code == 200
    assert files(directory) == before
    for action in ("accept", "undo"):
        decision = client.post(
            BASE + "/knowledge/merges/merge",
            json={
                "base_version": exported.json()["graph"]["version"],
                "actor": ACTOR,
                "action": action,
            },
        )
        assert decision.status_code == 200, decision.text
        before = files(directory)
        exported = client.get(URL)
        assert exported.status_code == 200, exported.text
        assert exported.json()["graph"] == graph_on_disk(directory)
        assert client.get(URL + "?format=markdown").status_code == 200
        assert files(directory) == before


@pytest.mark.parametrize("live", [False, True])
def test_wal_read_preserves_rows_and_file_bytes(paper_reader, live):
    client, _, _, directory, _ = paper_reader
    assert save_notes(client, [note("memo")]).status_code == 200
    path = directory / "data/knowledge.sqlite3"
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
        state = json.loads(database.execute("SELECT payload FROM graph WHERE id=1").fetchone()[0])
        state["version"] += 1
        database.execute("UPDATE graph SET payload=? WHERE id=1", (json.dumps(state),))
        database.commit()
        if not live:
            database.close()
        before = files(directory)
        response = client.get(URL)
        assert response.status_code == 200, response.text
        assert response.json()["graph"] == state
        assert files(directory) == before


def test_closed_wal_drift_refuses_export(paper_reader, monkeypatch):
    client, _, _, directory, _ = paper_reader
    assert save_notes(client, [note("memo")]).status_code == 200
    path = directory / "data/knowledge.sqlite3"
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
    original = reading_export._file_state
    calls = 0

    def drift(paths):
        nonlocal calls
        calls += 1
        result = original(paths)
        if paths[0].name == "knowledge.sqlite3" and calls == 3:
            result[0] = (*result[0][:-1], result[0][-1] + 1)
        return result

    monkeypatch.setattr(reading_export, "_file_state", drift)
    assert client.get(URL).status_code == 409


def _during_the_copy(monkeypatch, name, happens):
    """Do this right after the file called `name` was copied for reading, the first time."""
    original, waiting = reading_export.shutil.copyfile, [happens]

    def copy(source, target):
        original(source, target)
        if waiting and source.name == name:
            waiting.pop()()

    monkeypatch.setattr(reading_export.shutil, "copyfile", copy)


@pytest.mark.parametrize("change", ["last one closes", "one opens"])
def test_a_connection_that_wrote_nothing_does_not_refuse_export(paper_reader, monkeypatch, change):
    client, paper, _, directory, _ = paper_reader
    path = directory.parent / "xuntu.sqlite3"
    wal = directory.parent / "xuntu.sqlite3-wal"
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
    with closing(sqlite3.connect(path, check_same_thread=False)) as other:  # the request's thread

        def look():
            other.execute("SELECT count(*) FROM papers").fetchone()

        if change == "last one closes":  # SQLite takes the empty -wal and the -shm away with it
            look()
        assert wal.exists() == (change == "last one closes")
        _during_the_copy(monkeypatch, path.name, other.close if wal.exists() else look)
        response = client.get(URL)
        assert wal.exists() == (change == "one opens")
    assert response.status_code == 200, response.text
    assert response.json()["pdf"]["title"] == paper["title"]


def _coarse_clock(monkeypatch):
    """Two writes within one tick of the file system's clock leave the same times."""
    original = reading_export._file_state
    monkeypatch.setattr(
        reading_export,
        "_file_state",
        lambda paths: [state and state[:3] for state in original(paths)],
    )


@pytest.mark.parametrize("after", ["stays open", "closes", "empties the -wal"])
def test_a_write_during_the_copy_still_refuses_export(paper_reader, monkeypatch, after):
    client, paper, _, directory, _ = paper_reader
    path = directory.parent / "xuntu.sqlite3"
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
    with closing(sqlite3.connect(path, check_same_thread=False)) as other:  # the request's thread

        def write():
            other.execute("UPDATE papers SET payload=?", (json.dumps({**paper, "title": "New"}),))
            other.commit()
            if after == "closes":
                other.close()
            elif after == "empties the -wal":
                other.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        _coarse_clock(monkeypatch)
        _during_the_copy(monkeypatch, path.name, write)
        assert client.get(URL).status_code == 409
        again = client.get(URL)
    assert again.status_code == 200, again.text
    assert again.json()["pdf"]["title"] == "New"


def test_half_of_each_of_two_writes_is_never_exported(paper_reader, monkeypatch):
    """The first write moves from the -wal into the library while the second takes its place."""
    client, paper, _, directory, _ = paper_reader
    path = directory.parent / "xuntu.sqlite3"
    with closing(sqlite3.connect(path, check_same_thread=False)) as other:  # the request's thread
        other.execute("PRAGMA journal_mode=WAL")

        def write(title):
            other.execute("UPDATE papers SET payload=?", (json.dumps({**paper, "title": title}),))
            other.commit()

        def next_one():
            other.execute("PRAGMA wal_checkpoint(RESTART)")
            write("Two")

        write("One")
        _coarse_clock(monkeypatch)
        _during_the_copy(monkeypatch, path.name, next_one)
        size = (directory.parent / "xuntu.sqlite3-wal").stat().st_size
        assert client.get(URL).status_code == 409
        assert (directory.parent / "xuntu.sqlite3-wal").stat().st_size == size
        assert client.get(URL).json()["pdf"]["title"] == "Two"


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_a_linked_file_beside_the_library_refuses_export(paper_reader, monkeypatch, suffix):
    client, _, _, directory, _ = paper_reader
    with closing(sqlite3.connect(directory.parent / "xuntu.sqlite3")) as database:
        database.execute("PRAGMA journal_mode=WAL")
    original = reading_export.Path.is_symlink
    monkeypatch.setattr(  # Windows makes links only for administrators
        reading_export.Path,
        "is_symlink",
        lambda path: path.name == "xuntu.sqlite3" + suffix or original(path),
    )
    assert client.get(URL).status_code == 409


def test_export_while_connections_open_and_close(paper_reader):
    client, _, _, directory, _ = paper_reader
    path = directory.parent / "xuntu.sqlite3"
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
    started, done = Event(), Event()
    errors = []

    def poll():
        try:
            while not done.is_set():
                with closing(sqlite3.connect(path)) as database:
                    database.execute("SELECT count(*) FROM papers").fetchone()
                started.set()
        except Exception as error:
            errors.append(error)

    thread = Thread(target=poll)
    thread.start()
    try:
        assert started.wait(5)
        answers = [client.get(URL).status_code for _ in range(200)]
    finally:
        done.set()
        thread.join()
    assert errors == []
    assert answers == [200] * 200


def test_export_does_not_deadlock_writer_waiting_for_annotation_lock(paper_reader, monkeypatch):
    client, _, _, directory, _ = paper_reader
    assert save_notes(client, [note("memo")]).status_code == 200
    started, complete = Event(), Event()
    errors = []
    expected = graph_on_disk(directory)
    original = reading_export.pdf_annotations.read

    def writer():
        try:
            with closing(
                sqlite3.connect(directory / "data/knowledge.sqlite3", timeout=2)
            ) as database:
                database.execute("BEGIN IMMEDIATE")
                started.set()
                with reading_export.LOCK:
                    database.commit()
        except Exception as error:
            errors.append(error)
        finally:
            complete.set()

    thread = Thread(target=writer)

    def read_while_writer_waits(*args):
        thread.start()
        assert started.wait(2)
        return original(*args)

    monkeypatch.setattr(reading_export.pdf_annotations, "read", read_while_writer_waits)
    response = client.get(URL)
    assert response.status_code == 200, response.text
    assert response.json()["graph"] == expected
    assert complete.wait(2)
    thread.join()
    assert errors == []


def test_invalid_storage_and_unknown_format_do_not_create_replacements(paper_reader):
    client, _, _, directory, _ = paper_reader
    assert client.get(URL + "?format=pdf").status_code == 422
    assert save_notes(client, [note("memo")]).status_code == 200
    graph = directory / "data/knowledge.sqlite3"
    graph.write_bytes(b"broken")
    before = files(directory)
    assert client.get(URL).status_code == 409
    assert files(directory) == before


def test_legacy_document_original_value_and_api_revision_are_both_retained(paper_reader):
    client, paper, _, directory, _ = paper_reader
    document = save_highlight(client)["document"]
    document["schema_version"] = "pdf-1.0"
    del document["configuration"]
    for entity in document["entities"]:
        for key in ("annotator_id", "target_id", "derived_from", "decision"):
            del entity[key]
    raw = json.dumps(document).encode()
    (directory / "data/pdf_annotations.json").write_bytes(raw)
    before = files(directory)
    response = client.get(URL)
    assert response.status_code == 200, response.text
    exported = response.json()["annotations"]
    assert exported["stored_document"] == document
    assert exported["document"]["schema_version"] == "pdf-1.1"
    assert (
        exported["revision"] == hashlib.sha256(paper["sha256"].encode() + b"\0" + raw).hexdigest()
    )
    markdown = client.get(URL + "?format=markdown").text
    assert '"kind": "unknown"' in markdown
    assert '"kind": "human"' not in markdown
    assert files(directory) == before


def test_missing_catalog_is_not_created(paper_reader):
    client, _, _, directory, _ = paper_reader
    (directory.parent / "xuntu.sqlite3").unlink()
    before = files(directory.parent)
    assert client.get(URL).status_code == 404
    assert files(directory.parent) == before


@pytest.mark.parametrize("live", [False, True])
def test_catalog_wal_is_read_without_sidecar_changes(paper_reader, live):
    client, paper, _, directory, _ = paper_reader
    path = directory.parent / "xuntu.sqlite3"
    with closing(sqlite3.connect(path)) as database:
        database.execute("PRAGMA journal_mode=WAL")
        updated = {**paper, "title": "Latest committed title"}
        database.execute("UPDATE papers SET payload=?", (json.dumps(updated),))
        database.commit()
        if not live:
            database.close()
        before = files(directory.parent)
        response = client.get(URL)
        assert response.status_code == 200, response.text
        assert response.json()["pdf"]["title"] == updated["title"]
        assert files(directory.parent) == before


@pytest.mark.parametrize("kind", ["note", "text", "ink", "image"])
def test_non_excerpt_annotation_content_never_becomes_a_quotation(paper_reader, kind):
    client, _, _, directory, _ = paper_reader
    document = save_highlight(client)["document"]
    document["annotations"][0].update(type=kind, text="My own explanation")
    document["entities"] = []
    (directory / "data/pdf_annotations.json").write_text(json.dumps(document), encoding="utf-8")
    response = client.get(URL + "?format=markdown")
    assert response.status_code == 200, response.text
    assert "标注内容 / 解释（非原文摘录）" in response.text
    assert "保存的原文摘录（" not in response.text
    assert "My own explanation" in response.text


@pytest.mark.parametrize(
    "kind,position",
    [
        ("image", {"pageIndex": 0, "rects": [[12, 24, 80, 95]]}),
        ("ink", {"pageIndex": 0, "paths": [[12, 24, 40, 55, 80, 95]], "width": 2}),
    ],
)
def test_nontext_geometry_keeps_current_and_fixed_positions(paper_reader, kind, position):
    client, _, _, directory, _ = paper_reader
    document = save_highlight(client)["document"]
    annotation = document["annotations"][0]
    annotation.update(type=kind, text="", position=position)
    document["entities"] = []
    path = directory / "data/pdf_annotations.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    saved = client.get(BASE + "/pdf-annotations").json()
    pinned = save_notes(
        client,
        [note("geometry")],
        native_anchor_ids={"geometry": ["native"]},
        pdf_revision=saved["revision"],
    )
    assert pinned.status_code == 200, pinned.text
    current_position = {"pageIndex": 1, "rects": [[110, 120, 150, 180]]}
    annotation["position"] = current_position
    path.write_text(json.dumps(document), encoding="utf-8")
    before = files(directory)

    response = client.get(URL + "?format=markdown")
    assert response.status_code == 200, response.text
    current, fixed = response.text.split("## 固定历史出处", 1)
    original_geometry = json.dumps(
        {"type": kind, "position": position}, ensure_ascii=False, indent=2
    )
    latest_geometry = json.dumps(
        {"type": kind, "position": current_position}, ensure_ascii=False, indent=2
    )
    assert latest_geometry in current and original_geometry not in current
    assert original_geometry in fixed and latest_geometry not in fixed
    assert "不在 Markdown 中渲染" in response.text
    assert files(directory) == before


def test_markdown_preserves_note_argument_roles_independently_of_kind(paper_reader):
    client, _, _, directory, _ = paper_reader
    roles = ["warrant", "acknowledgment"]
    saved = save_notes(client, [note("reasoning", kind="context", argument_roles=roles)])
    assert saved.status_code == 200, saved.text
    before = files(directory)
    response = client.get(URL + "?format=markdown")
    assert response.status_code == 200, response.text
    section = response.text.split("## 个人笔记 / 解释", 1)[1].split("## 笔记关系", 1)[0]
    assert '"kind": "context"' in section
    assert '"argument_roles": [\n    "warrant",\n    "acknowledgment"\n  ]' in section
    assert files(directory) == before


def test_qualifier_evidence_and_stale_link_keep_their_own_saved_versions(paper_reader):
    client, paper, sources, _, _ = paper_reader
    paper["state"] = "ready"
    sources.append(
        {
            "id": "block",
            "text": "Five days under test conditions",
            "page": 2,
            "kind": "text",
            "bbox": None,
        }
    )
    source = client.get(BASE + "/knowledge").json()["sources"][0]
    evidence = {"block_id": source["id"], "quote": "Five days", "start": 0, "end": 9}
    qualifiers = [
        {
            "name": "Duration",
            "value": 5,
            "unit": "days",
            "status": "inferred",
            "reason": "Human inference",
            "evidence": [evidence],
        },
        {"name": "Dataset", "status": "missing", "reason": "Not reported", "evidence": []},
    ]
    first = note("one", qualifiers=qualifiers)
    second = note("two")
    link = {
        "id": "link",
        "revision_id": "link-1",
        "source": {"record_id": "one", "revision_id": "one-1"},
        "target": {"kind": "note", "record_id": "two", "revision_id": "two-1"},
        "relation": "supports",
        "rationale": "My reasoning",
    }
    saved = save_notes(client, [first, second], links=[link])
    assert saved.status_code == 200, saved.text
    changed = save_notes(
        client, [{**second, "revision_id": "two-2", "body": "Changed interpretation"}]
    )
    assert changed.status_code == 200, changed.text
    packet = client.get(URL).json()
    stored_link = packet["graph"]["links"]["link"]
    assert stored_link["review_state"] == "stale"
    assert stored_link["target"]["revision_id"] == "two-1"
    markdown = client.get(URL + "?format=markdown").text
    assert '"status": "missing"' in markdown and "Not reported" in markdown
    assert '"status": "inferred"' in markdown and "Human inference" in markdown
    assert '"value": 5' in markdown and '"unit": "days"' in markdown
    assert "Five days" in markdown and '"saved_source_page": 2' in markdown
    relation_section = markdown.split("## 笔记关系", 1)[1].split("## 固定历史出处", 1)[0]
    assert '"revision_id": "two-1"' in relation_section
    assert '"revision_id": "two-2"' not in relation_section
