import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_library_organization import zotero  # noqa: F401

from xuntu import main
from xuntu.library import paper_store, zotero_upload
from xuntu.library.zotero_library import read_zotero


@pytest.fixture
def source(zotero):  # noqa: F811 — imported pytest fixture
    library, database = zotero
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            CREATE TABLE settings (setting TEXT, key TEXT, value TEXT);
            INSERT INTO settings VALUES ('account', 'localUserKey', 'Local123');
        """)
    return library, database


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "server-library")
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    with TestClient(main.app) as client:
        yield client


def preview(client, source):
    response = client.post(
        "/api/zotero/uploads",
        content=source[1].read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def start(client, result):
    response = client.post(f"/api/zotero/uploads/{result['session_id']}/start")
    assert response.status_code == 200, response.text


def upload(client, result, source, key="AAAAAAAA"):
    return client.post(
        f"/api/zotero/uploads/{result['session_id']}/attachments",
        params={"attachment_id": f"{2 if key == 'BBBBBBBB' else 1}:{key}"},
        content=(source[0] / "storage" / key / "paper.pdf").read_bytes(),
        headers={"Content-Type": "application/pdf"},
    )


def test_preview_is_read_only_and_database_removed(client, source):
    before = source[1].read_bytes()
    result = preview(client, source)
    assert client.get("/api/organization").json()["collections"] == []
    assert client.get("/api/papers").json() == []
    assert source[1].read_bytes() == before
    assert not list(main.DATA.glob("zotero-upload-*"))
    assert {a["relative_path"] for a in result["attachments"]} == {
        "storage/AAAAAAAA/paper.pdf",
        "storage/BBBBBBBB/paper.pdf",
        "storage/CCCCCCCC/missing.pdf",
    }
    assert not any("path" in a for a in result["attachments"])
    assert upload(client, result, source).status_code == 409


def test_batch_preserves_tree_multiple_memberships_and_deduplicates(client, source):
    result = preview(client, source)
    start(client, result)
    paper = upload(client, result, source)
    assert paper.status_code == 202, paper.text
    paper = paper.json()
    assert paper["title"] == "Video research" and paper["year"] == "2024"
    assert upload(client, result, source, "BBBBBBBB").json()["id"] == paper["id"]
    assert len(client.get("/api/papers").json()) == 1
    organization = client.get("/api/organization").json()
    names = {row["name"]: row for row in organization["collections"]}
    assert names["Video prediction"]["parent_id"] == names["Deep learning"]["id"]
    assert "Empty topic" in names and "Deleted topic" not in names
    ids = {row["collection_id"] for row in organization["memberships"]}
    assert {names[n]["id"] for n in ["Video prediction", "Weekly reading", "Group topic"]} <= ids
    assert not list(main.DATA.glob("*.upload"))


def test_repeat_directory_refresh_preserves_existing_paper_and_local_organization(client, source):
    result = preview(client, source)
    start(client, result)
    paper = upload(client, result, source).json()
    original = (main.DATA / paper["id"] / "source.pdf").read_bytes()
    # Reading artifacts are never rewritten by a duplicate import.
    note = main.DATA / paper["id"] / "reading-workspace.json"
    note.write_text('{"notes": ["keep me"]}', encoding="utf-8")
    organization = client.get("/api/organization").json()
    local = client.post(
        "/api/collections", json={"name": "My topic", "base_version": organization["version"]}
    ).json()
    local_id = next(c["id"] for c in local["collections"] if c["source"] == "local")
    assert (
        client.put(
            f"/api/papers/{paper['id']}/collections",
            json={"collection_ids": [local_id], "base_version": local["version"]},
        ).status_code
        == 200
    )
    with closing(sqlite3.connect(source[1])) as db, db:
        db.execute("UPDATE collections SET collectionName='Renamed topic' WHERE collectionID=2")
    updated = preview(client, source)
    assert updated["source_id"] == result["source_id"]
    start(client, updated)
    assert upload(client, result, source).status_code == 410  # Superseded batch cannot relink.
    assert upload(client, updated, source).json() == paper
    organization = client.get("/api/organization").json()
    assert len(organization["collections"]) == len(result["collections"]) + 1
    assert any(c["name"] == "Renamed topic" for c in organization["collections"])
    assert {"paper_id": paper["id"], "collection_id": local_id} in organization["memberships"]
    assert note.read_text(encoding="utf-8") == '{"notes": ["keep me"]}'
    assert (main.DATA / paper["id"] / "source.pdf").read_bytes() == original


def test_invalid_database_and_size_limits_leave_no_data(client, source, monkeypatch):
    for content in [b"", b"not sqlite", b"SQLite format 3\0" + b"x" * 4096]:
        response = client.post(
            "/api/zotero/uploads",
            content=content,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 422
    monkeypatch.setattr(zotero_upload, "MAX_DATABASE_BYTES", 30)
    assert (
        client.post(
            "/api/zotero/uploads",
            content=source[1].read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        ).status_code
        == 413
    )
    assert (
        client.post(
            "/api/zotero/uploads",
            content=iter([b"x" * 31]),
            headers={"Content-Type": "application/octet-stream"},
        ).status_code
        == 413
    )
    assert not list(main.DATA.glob("zotero-upload-*"))
    assert client.get("/api/organization").json()["collections"] == []


@pytest.mark.parametrize(
    "stored_path",
    ["/etc/passwd", "storage:../../secret.pdf", "storage:/etc/passwd", "storage:..\\secret.pdf"],
)
def test_client_database_paths_never_select_server_files(client, source, stored_path):
    with closing(sqlite3.connect(source[1])) as db, db:
        db.execute("UPDATE itemAttachments SET path=? WHERE itemID=2", (stored_path,))
    result = preview(client, source)
    attachment = next(a for a in result["attachments"] if a["attachment_id"] == "1:AAAAAAAA")
    assert attachment["relative_path"] is None
    start(client, result)
    assert upload(client, result, source).status_code == 404
    assert client.get("/api/papers").json() == []


def test_failed_pdf_can_retry_and_streams_are_limited(client, source, monkeypatch):
    result = preview(client, source)
    start(client, result)
    url = f"/api/zotero/uploads/{result['session_id']}/attachments?attachment_id=1:AAAAAAAA"
    assert (
        client.post(
            url, content=b"invalid", headers={"Content-Type": "application/pdf"}
        ).status_code
        == 422
    )
    assert not list(main.DATA.glob("*.upload"))
    assert upload(client, result, source).status_code == 202
    monkeypatch.setattr(paper_store, "MAX_PDF_BYTES", 10)
    assert (
        client.post(
            url, content=iter([b"x" * 11]), headers={"Content-Type": "application/pdf"}
        ).status_code
        == 413
    )
    assert not list(main.DATA.glob("*.upload"))
    assert len(client.get("/api/papers").json()) == 1


def test_sessions_expire_and_same_source_start_is_idempotent(client, source, monkeypatch):
    first = preview(client, source)
    second = preview(client, source)
    start(client, second)
    organization = client.get("/api/organization").json()
    start(client, second)
    assert client.get("/api/organization").json() == organization
    assert client.post(f"/api/zotero/uploads/{first['session_id']}/start").status_code == 409
    monkeypatch.setattr(zotero_upload, "SESSION_SECONDS", -1)
    assert upload(client, second, source).status_code == 410


def test_deleted_session_cannot_upload_and_origin_is_checked(client, source):
    result = preview(client, source)
    assert (
        client.get(
            "/api/health",
            headers={"Host": "rebind.attacker.example:8010"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/zotero/uploads/{result['session_id']}/start",
            headers={
                "Host": "rebind.attacker.example:8010",
                "Origin": "http://rebind.attacker.example:8010",
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/api/zotero/uploads/{result['session_id']}/start",
            headers={"Origin": "http://other-site"},
        ).status_code
        == 403
    )
    start(client, result)
    assert client.delete(f"/api/zotero/uploads/{result['session_id']}").status_code == 204
    assert upload(client, result, source).status_code == 410


def test_stable_source_id_independent_of_upload_location(source, tmp_path):
    copy = tmp_path / "copy.sqlite"
    copy.write_bytes(source[1].read_bytes())
    first = read_zotero(source[1], Path("/nonexistent"), uploaded=True)
    assert first["source_id"] == read_zotero(copy, Path("/nonexistent"), uploaded=True)["source_id"]
    assert all(a["path"] is None for a in first["attachments"])
    with closing(sqlite3.connect(copy)) as db, db:
        db.execute("UPDATE settings SET value='Other123'")
    assert first["source_id"] != read_zotero(copy, Path("/nonexistent"), uploaded=True)["source_id"]
