"""Exercise real imports, source refreshes and independent research collections."""

import hashlib
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.library.zotero_library import ZoteroLibraryError, read_zotero
from xuntu.reader.pdf_annotations import Entity


@pytest.fixture
def zotero(tmp_path):
    library = tmp_path / "Zotero"
    library.mkdir()
    database = library / "zotero.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT);
            CREATE TABLE groups (libraryID INTEGER, name TEXT);
            CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT,
                parentCollectionID INTEGER, libraryID INTEGER, key TEXT);
            CREATE TABLE collectionItems (collectionID INTEGER, itemID INTEGER);
            CREATE TABLE deletedCollections (collectionID INTEGER);
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedItems (itemID INTEGER);
            CREATE TABLE itemAttachments (itemID INTEGER, parentItemID INTEGER, path TEXT,
                contentType TEXT);
            CREATE TABLE fields (fieldID INTEGER, fieldName TEXT);
            CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
            CREATE TABLE itemDataValues (valueID INTEGER, value TEXT);
            INSERT INTO libraries VALUES (1, 'user'), (2, 'group');
            INSERT INTO groups VALUES (2, 'Research group');
            INSERT INTO collections VALUES
                (1, 'Deep learning', NULL, 1, 'COLLAAAA'),
                (2, 'Video prediction', 1, 1, 'COLLBBBB'),
                (3, 'Weekly reading', NULL, 1, 'COLLCCCC'),
                (4, 'Group topic', NULL, 2, 'COLLAAAA'),
                (5, 'Empty topic', 1, 1, 'COLLDDDD'),
                (6, 'Deleted topic', NULL, 1, 'COLLEEEE');
            INSERT INTO deletedCollections VALUES (6);
            INSERT INTO items VALUES (1, 1, 'PAPERAAA'), (2, 1, 'AAAAAAAA'),
                (3, 2, 'PAPERBBB'), (4, 2, 'BBBBBBBB'), (5, 1, 'CCCCCCCC'),
                (6, 1, 'PAPERDDD'), (7, 1, 'DDDDDDDD');
            INSERT INTO collectionItems VALUES (2, 1), (3, 1), (4, 3), (2, 5), (6, 1);
            INSERT INTO itemAttachments VALUES
                (2, 1, 'storage:paper.pdf', 'application/pdf'),
                (4, 3, 'storage:paper.pdf', 'application/pdf'),
                (5, NULL, 'storage:missing.pdf', 'application/pdf'),
                (7, 6, 'storage:trashed.pdf', 'application/pdf');
            INSERT INTO deletedItems VALUES (6);
            INSERT INTO fields VALUES (1, 'title'), (2, 'date');
            INSERT INTO itemDataValues VALUES (1, 'Video research'), (2, '2024-03-01'),
                (3, 'Same PDF in group');
            INSERT INTO itemData VALUES (1, 1, 1), (1, 2, 2), (3, 1, 3);
        """)
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    for key in ("AAAAAAAA", "BBBBBBBB", "DDDDDDDD"):
        directory = library / "storage" / key
        directory.mkdir(parents=True)
        writer.write(directory / ("trashed.pdf" if key == "DDDDDDDD" else "paper.pdf"))
    return library, database


@pytest.fixture
def client(zotero, tmp_path, monkeypatch):
    library, database = zotero
    monkeypatch.setattr(main, "DATA", tmp_path / "xuntu-data")
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})
    monkeypatch.setenv("XUNTU_ZOTERO_DB", str(database))
    with TestClient(main.app) as value:
        yield value


def state(client):
    response = client.get("/api/organization")
    assert response.status_code == 200, response.text
    return response.json()


def collection(client, name, parent_id=None):
    response = client.post(
        "/api/collections",
        json={
            "base_version": state(client)["version"],
            "name": name,
            "parent_id": parent_id,
        },
    )
    assert response.status_code == 201, response.text
    return next(
        row["id"]
        for row in response.json()["collections"]
        if row["source"] == "local" and row["name"] == name
    )


def imported(client, key="AAAAAAAA"):
    entries = client.get("/api/library").json()["items"]
    entry = next(row for row in entries if key in row["relative_path"])
    response = client.post("/api/papers", json={"library_id": entry["id"]})
    assert response.status_code == 202, response.text
    return response.json()


def organize(client, paper, ids, version=None):
    return client.put(
        f"/api/papers/{paper['id']}/collections",
        json={
            "base_version": state(client)["version"] if version is None else version,
            "collection_ids": ids,
        },
    )


def test_reads_real_hierarchy_metadata_multiple_memberships_and_groups(client, zotero):
    _, database = zotero
    before = database.read_bytes()
    result = client.get("/api/library").json()
    assert result["status"]["mode"] == "zotero" and result["status"]["skipped"] == 1
    assert result["total"] == 2  # missing attachment and trashed parent are not listed
    video = next(row for row in result["items"] if row["title"] == "Video research")
    assert video["year"] == "2024"
    names = {row["name"]: row for row in result["collections"]}
    assert "Empty topic" in names and "Deleted topic" not in names
    assert names["Video prediction"]["parent_id"] == names["Deep learning"]["id"]
    assert names["Deep learning"]["id"] != names["Group topic"]["id"]
    assert {names["Video prediction"]["id"], names["Weekly reading"]["id"]} <= set(
        video["collection_ids"]
    )
    filtered = client.get(
        "/api/library", params={"collection_id": names["Deep learning"]["id"]}
    ).json()
    assert filtered["total"] == 1 and filtered["items"][0]["id"] == video["id"]
    assert client.get("/api/library?q=Video%20research").json()["total"] == 1
    assert client.get("/api/library?offset=1&limit=1").json()["total"] == 2
    assert client.post("/api/library/refresh").status_code == 200
    assert database.read_bytes() == before


def test_dedup_unions_source_memberships_and_keeps_actual_reading_records(client):
    paper = imported(client)
    ident = paper["id"]
    first = collection(client, "Baselines")
    second = collection(client, "This week")
    assert organize(client, paper, [first, second]).status_code == 200
    base = f"/api/papers/{ident}"
    annotations = client.get(base + "/pdf-annotations").json()
    annotations["document"]["annotations"] = [
        {
            "id": "quote",
            "type": "highlight",
            "text": "Evidence",
            "color": "#ffd400",
            "sortIndex": "00000|00000|0",
            "position": {"pageIndex": 0, "rects": [[10, 10, 50, 30]]},
        }
    ]
    annotations["document"]["entities"] = [
        Entity(
            annotation_id="quote", label="METHOD", status="reviewed", reviewer="local"
        ).model_dump()
    ]
    saved_annotations = client.put(
        base + "/pdf-annotations",
        json={
            "revision": annotations["revision"],
            "document": annotations["document"],
        },
    )
    assert saved_annotations.status_code == 200, saved_annotations.text
    annotations_before = client.get(base + "/pdf-annotations").json()
    note = client.put(
        base + "/knowledge",
        json={
            "base_version": client.get(base + "/knowledge").json()["version"],
            "actor": {"id": "local", "kind": "human"},
            "notes": [
                {
                    "id": "note",
                    "revision_id": "note-1",
                    "document_id": ident,
                    "kind": "context",
                    "body": "Keep this reading note",
                }
            ],
            "links": [],
            "native_anchor_ids": {"note": ["quote"]},
            "pdf_revision": saved_annotations.json()["revision"],
        },
    )
    assert note.status_code == 200, note.text
    pdf_before = client.get(base + "/pdf").content
    again = imported(client, "BBBBBBBB")
    assert again["id"] == ident
    assert len(client.get("/api/papers").json()) == 1
    organization = state(client)
    memberships = {
        row["collection_id"] for row in organization["memberships"] if row["paper_id"] == ident
    }
    assert {first, second} <= memberships
    assert {"Video prediction", "Weekly reading", "Group topic"} <= {
        row["name"] for row in organization["collections"] if row["id"] in memberships
    }
    assert organize(client, paper, [second]).status_code == 200
    assert imported(client)["id"] == ident
    assert client.get(base + "/pdf").content == pdf_before
    assert client.get(base + "/pdf-annotations").json() == annotations_before
    assert client.get(base + "/knowledge").json()["notes"] == note.json()["notes"]
    assert client.get(base + "/knowledge").json()["anchors"] == note.json()["anchors"]


def test_refresh_updates_only_source_and_failure_preserves_snapshot(client, zotero):
    _, database = zotero
    paper = imported(client)
    local = collection(client, "My research")
    assert organize(client, paper, [local]).status_code == 200
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE collections SET collectionName = 'Forecasting', parentCollectionID = 3 WHERE collectionID = 2"
        )
        db.execute("DELETE FROM collectionItems WHERE collectionID = 3")
    assert client.post("/api/library/refresh").status_code == 200
    organization = state(client)
    names = {row["name"]: row for row in organization["collections"]}
    assert names["Forecasting"]["parent_id"] == names["Weekly reading"]["id"]
    assert {"paper_id": paper["id"], "collection_id": local} in organization["memberships"]
    assert {
        "paper_id": paper["id"],
        "collection_id": names["Weekly reading"]["id"],
    } not in organization["memberships"]
    database.rename(database.with_suffix(".unavailable"))
    assert client.post("/api/library/refresh").status_code == 503
    assert state(client) == organization
    assert len(client.get("/api/library").json()["items"]) == 2
    assert client.get(f"/api/papers/{paper['id']}/pdf").status_code == 200


def test_local_hierarchy_rejects_cycles_source_edits_duplicates_and_stale_writes(client):
    parent = collection(client, "Project")
    child = collection(client, "Methods", parent)
    base_version = state(client)["version"]
    update = {"base_version": base_version, "name": "Project", "parent_id": child}
    assert client.put(f"/api/collections/{parent}", json=update).status_code == 422
    assert (
        client.delete(f"/api/collections/{parent}?base_version={base_version}").status_code == 409
    )
    assert (
        client.post(
            "/api/collections", json={"base_version": base_version, "name": " project "}
        ).status_code
        == 409
    )
    source = next(row["id"] for row in state(client)["collections"] if row["source"] == "zotero")
    assert (
        client.put(f"/api/collections/{source}", json={**update, "parent_id": None}).status_code
        == 409
    )
    assert (
        client.post(
            "/api/collections",
            json={"base_version": base_version, "name": "new", "parent_id": source},
        ).status_code
        == 409
    )
    response = client.put(
        f"/api/collections/{child}",
        json={"base_version": base_version, "name": "Renamed", "parent_id": None},
    )
    assert response.status_code == 200
    assert (
        client.put(f"/api/collections/{child}", json={**update, "parent_id": None}).status_code
        == 409
    )
    assert (
        client.post(
            "/api/collections", json={"base_version": state(client)["version"], "name": "   "}
        ).status_code
        == 422
    )


def test_membership_validation_is_atomic_and_delete_preserves_pdf(client):
    paper = imported(client)
    local = collection(client, "One")
    assert organize(client, paper, [local]).status_code == 200
    before = state(client)
    assert organize(client, paper, [local, "missing"]).status_code == 404
    source = next(row["id"] for row in before["collections"] if row["source"] == "zotero")
    assert organize(client, paper, [source]).status_code == 409
    assert organize(client, paper, [], before["version"] - 1).status_code == 409
    assert state(client) == before
    assert (
        client.delete(f"/api/collections/{local}?base_version={before['version']}").status_code
        == 200
    )
    assert all(row["collection_id"] != local for row in state(client)["memberships"])
    assert client.get(f"/api/papers/{paper['id']}/pdf").status_code == 200


def test_source_paths_do_not_escape_library_and_cycles_are_rejected(zotero, tmp_path):
    library, database = zotero
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"not an authorized library file")
    attachment = library / "storage" / "AAAAAAAA" / "paper.pdf"
    attachment.unlink()
    try:
        attachment.symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
    else:
        snapshot = read_zotero(database, library)
        assert snapshot["skipped"] == 2
        assert (
            next(row for row in snapshot["attachments"] if row["attachment_id"] == "1:AAAAAAAA")[
                "path"
            ]
            is None
        )
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE collections SET parentCollectionID = 2 WHERE collectionID = 1")
    with pytest.raises(ZoteroLibraryError, match="循环"):
        read_zotero(database, library)


def test_missing_pdf_keeps_imported_memberships_but_source_deletion_updates_them(client, zotero):
    library, database = zotero
    paper = imported(client)
    before = state(client)["memberships"]
    (library / "storage" / "AAAAAAAA" / "paper.pdf").unlink()
    assert client.post("/api/library/refresh").status_code == 200
    assert state(client)["memberships"] == before
    assert client.get(f"/api/papers/{paper['id']}/pdf").status_code == 200
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO deletedCollections VALUES (1)")
    assert client.post("/api/library/refresh").status_code == 200
    current = state(client)
    assert "Video prediction" not in {row["name"] for row in current["collections"]}
    assert "Weekly reading" in {row["name"] for row in current["collections"]}
    assert len(current["memberships"]) < len(before)
    assert client.get(f"/api/papers/{paper['id']}/pdf").status_code == 200


def test_missing_auto_detected_database_is_not_silently_treated_as_plain_directory(
    client, zotero, monkeypatch
):
    _, database = zotero
    monkeypatch.delenv("XUNTU_ZOTERO_DB")
    before = state(client)
    database.rename(database.with_suffix(".unavailable"))
    assert client.post("/api/library/refresh").status_code == 503
    assert state(client) == before
    assert client.get("/api/library").json()["status"]["error"]


def test_stored_pdf_path_cannot_traverse_into_a_different_attachment(zotero):
    library, database = zotero
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE itemAttachments SET path = 'storage:../BBBBBBBB/paper.pdf' WHERE itemID = 2"
        )
    snapshot = read_zotero(database, library)
    assert (
        next(row for row in snapshot["attachments"] if row["attachment_id"] == "1:AAAAAAAA")["path"]
        is None
    )


def test_plain_directory_uploads_and_legacy_database_still_work(tmp_path, monkeypatch):
    library = tmp_path / "plain"
    library.mkdir()
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(library / "plain.pdf")
    data = tmp_path / "data"
    data.mkdir()
    with closing(sqlite3.connect(data / "xuntu.sqlite3")) as db:
        db.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as client:
        result = client.get("/api/library").json()
        assert result["status"]["mode"] == "directory" and result["total"] == 1
        assert state(client)["collections"] == []
        uploaded = client.post(
            "/api/papers/upload?filename=plain.pdf",
            content=(library / "plain.pdf").read_bytes(),
            headers={"content-type": "application/pdf"},
        )
        assert uploaded.status_code == 202
        ident = uploaded.json()["id"]
        local = collection(client, "Uploads")
        assert organize(client, uploaded.json(), [local]).status_code == 200
        assert (
            client.post("/api/papers", json={"library_id": result["items"][0]["id"]}).json()["id"]
            == ident
        )
        assert (
            hashlib.sha256((data / ident / "source.pdf").read_bytes()).hexdigest()
            == uploaded.json()["sha256"]
        )
    with TestClient(main.app) as client:
        assert {"paper_id": ident, "collection_id": local} in state(client)["memberships"]


def test_zotero_attachments_prefix_and_locked_database_snapshot_fallback(
    zotero, tmp_path, monkeypatch
):
    library, database = zotero
    linked_base = tmp_path / "obsidian-zotero"
    (linked_base / "sub").mkdir(parents=True)
    pdf_bytes = (library / "storage" / "AAAAAAAA" / "paper.pdf").read_bytes()
    (linked_base / "sub" / "linked.pdf").write_bytes(pdf_bytes)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE itemAttachments SET path='attachments:sub/linked.pdf' WHERE itemID=2")
    # Simulate Zotero Desktop holding a lock on Windows during initial direct open
    real_connect = sqlite3.connect
    calls = []

    def locked_first(target, *args, **kwargs):
        calls.append(target)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", locked_first)
    snapshot = read_zotero(database, linked_base)
    assert len(calls) == 2
    matched = next(row for row in snapshot["attachments"] if row["attachment_id"] == "1:AAAAAAAA")
    assert matched["path"] == str((linked_base / "sub" / "linked.pdf").resolve())
