"""Lightweight reads preserve saved evidence and HTTP revalidation verifies the PDF."""

import hashlib
import os
import sys
from copy import deepcopy

import pytest
import test_paper_reader as fixtures
from fastapi import HTTPException
from test_paper_reader import ACTOR, BASE, note, save_highlight, save_notes

from xuntu import main
from xuntu.reader import reader_workspace

paper_reader = fixtures.paper_reader
READER = BASE + "/knowledge?view=reader"


def reviewed_pair(client):
    saved = save_highlight(client)
    first = note("term", sample={"kind": "term", "entity_type": "Method"}, status="reviewed")
    second = note(
        "fact",
        kind="observation",
        sample={
            "kind": "fact",
            "term_refs": [{"record_id": first["id"], "revision_id": first["revision_id"]}],
        },
        status="reviewed",
    )
    response = save_notes(
        client,
        [second, first],
        native_anchor_ids={"term": ["native"], "fact": ["native"]},
        pdf_revision=saved["revision"],
    )
    assert response.status_code == 200, response.text
    return response.json(), saved


def test_allowed_hosts_excludes_test_hosts_outside_test_mode(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("XUNTU_ALLOW_TEST_HOSTS", raising=False)
    monkeypatch.delenv("XUNTU_BIND_HOST", raising=False)
    monkeypatch.delenv("XUNTU_ALLOWED_HOSTS", raising=False)
    monkeypatch.delitem(sys.modules, "pytest", raising=False)
    assert main._allowed_hosts() == {"127.0.0.1", "localhost", "::1"}
    monkeypatch.setenv("XUNTU_ALLOW_TEST_HOSTS", "1")
    assert main._allowed_hosts() == {"127.0.0.1", "localhost", "::1", "testserver", "test"}


def test_empty_reader_does_not_build_parser_sources(paper_reader, monkeypatch):
    client, paper, sources, _, _ = paper_reader
    paper["state"] = "ready"
    sources.extend(
        {"id": f"word-{i}", "text": "word " * 100, "page": 1, "kind": "word"} for i in range(8969)
    )
    full = client.get(BASE + "/knowledge").json()
    assert len(full["sources"]) == 8969

    def forbidden(*args):
        pytest.fail("A lightweight read must not build the current parser source inventory")

    monkeypatch.setattr(reader_workspace, "version_text_sources", forbidden)
    response = client.get(READER)
    assert response.status_code == 200
    assert len(response.content) <= 100_000
    assert response.json()["sources"] == []
    assert response.json()["revisions"] == {}
    assert response.json()["source_sha256"] == paper["sha256"]
    assert response.json()["version"] == full["version"]
    assert (
        client.get(READER, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    )


def test_reader_etag_changes_with_saves_and_parse_identity(paper_reader):
    client, paper, _, _, _ = paper_reader
    first = client.get(READER)
    assert first.headers["cache-control"] == "private, no-cache"
    tag = first.headers["etag"]
    assert client.get(READER, headers={"If-None-Match": '"other", W/' + tag}).status_code == 304
    saved = client.put(
        READER,
        json={"actor": ACTOR, "base_version": first.json()["version"], "notes": [note("first")]},
    )
    assert saved.status_code == 200
    assert saved.json()["view"] == "reader"
    assert saved.json()["revisions"] == {}
    second = client.get(READER, headers={"If-None-Match": tag})
    assert second.status_code == 200
    assert second.json()["notes"]["first"]["body"] == "first"
    assert (
        client.put(
            READER, json={"actor": ACTOR, "base_version": 0, "notes": [note("stale")]}
        ).status_code
        == 409
    )
    tag = second.headers["etag"]
    paper["structure_snapshot"] = "b" * 64
    changed = client.get(READER, headers={"If-None-Match": tag})
    assert changed.status_code == 200
    assert changed.headers["etag"] != tag
    assert changed.json()["version"] == second.json()["version"]
    assert client.get(READER + "&history=missing").status_code == 404


def test_reader_retains_citations_ancestors_and_on_demand_history(paper_reader):
    client, paper, sources, _, _ = paper_reader
    paper["state"] = "ready"
    sources.extend(
        [
            {"id": "layer", "text": "Original quote", "page": 1, "kind": "text", "bbox": None},
            {
                "id": "word",
                "parent_id": "layer",
                "text": "quote",
                "page": 1,
                "kind": "word",
                "bbox": None,
            },
            {"id": "unused", "text": "Not cited", "page": 2, "kind": "word", "bbox": None},
        ]
    )
    full = client.get(BASE + "/knowledge").json()
    word = next(source for source in full["sources"] if source["source_id"] == "word")
    cited = note("cited", citations=[{"block_id": word["id"], "quote": "quote"}])
    saved = save_notes(client, [cited]).json()
    first = client.get(READER).json()
    assert {source["source_id"] for source in first["sources"]} == {"word", "layer"}
    assert first["sources"] == [
        source for source in saved["sources"] if source["source_id"] != "unused"
    ]
    assert first["revisions"] == {}
    # The current record stops citing the old quote, but history still exposes it.
    updated = {**cited, "revision_id": "cited-2", "citations": []}
    assert save_notes(client, [updated]).status_code == 200
    sources[0]["text"] = "New parser context"
    second = client.get(READER).json()
    assert second["sources"] == []
    assert second["revision_counts"] == {"cited": 2}
    history = client.get(READER + "&history=cited").json()
    assert set(history["revisions"]) == {"cited-1", "cited-2"}
    assert history["sources"] == first["sources"]
    assert history["revisions"]["cited-1"] == saved["revisions"]["cited-1"]
    assert len(client.get(BASE + "/knowledge").json()["sources"]) > len(history["sources"])


def test_reader_preserves_manual_sample_review_and_pinned_term_revisions(paper_reader):
    client, _, _, _, _ = paper_reader
    original, _ = reviewed_pair(client)
    changed = {**original["notes"]["term"], "revision_id": "term-2", "body": "Changed name"}
    assert save_notes(client, [changed]).status_code == 200
    full = client.get(BASE + "/knowledge").json()
    lean = client.get(READER).json()
    assert lean["notes"] == full["notes"]
    assert lean["anchors"] == full["anchors"]
    assert lean["sample_health"] == full["sample_health"]
    assert lean["sample_health"]["fact"]["stale"]
    assert lean["revisions"]["term-1"] == original["revisions"]["term-1"]
    assert "term-2" not in lean["revisions"]
    history = client.get(READER + "&history=term").json()
    assert "term-2" in history["revisions"]


def test_pdf_conditional_range_head_and_integrity(paper_reader):
    client, paper, _, directory, _ = paper_reader
    response = client.get(BASE + "/pdf")
    original = response.content
    tag = response.headers["etag"]
    assert tag == f'"{paper["sha256"]}"'
    assert response.headers["cache-control"] == "private, no-cache"
    assert client.head(BASE + "/pdf").headers["content-length"] == str(len(original))
    for headers in [
        {"If-None-Match": tag},
        {"If-None-Match": '"old", W/' + tag},
        {"If-None-Match": "*"},
        {"If-Modified-Since": response.headers["last-modified"]},
    ]:
        cached = client.get(BASE + "/pdf", headers=headers)
        assert cached.status_code == 304
        assert cached.content == b""
    assert (
        client.get(
            BASE + "/pdf",
            headers={
                "If-None-Match": '"different"',
                "If-Modified-Since": response.headers["last-modified"],
            },
        ).status_code
        == 200
    )
    assert client.get(BASE + "/pdf", headers={"If-Modified-Since": "invalid"}).status_code == 200
    ranged = client.get(BASE + "/pdf", headers={"Range": "bytes=10-29", "If-Range": tag})
    assert ranged.status_code == 206
    assert ranged.content == original[10:30]
    assert ranged.headers["content-range"] == f"bytes 10-29/{len(original)}"
    assert (
        client.get(
            BASE + "/pdf",
            headers={
                "Range": "bytes=10-29",
                "If-Range": '"old"',
            },
        ).content
        == original
    )
    assert client.get(BASE + "/pdf", headers={"Range": "bytes=999999-"}).status_code == 416
    path = directory / "source.pdf"
    before = path.stat()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    for suffix in ["/pdf", "/knowledge?view=reader"]:
        assert client.get(BASE + suffix, headers={"If-None-Match": tag}).status_code == 409
    path.unlink()
    assert client.get(BASE + "/pdf", headers={"If-None-Match": tag}).status_code == 404


def test_pdf_hash_is_request_scoped_and_rechecks_changed_bytes(paper_reader, monkeypatch):
    client, paper, _, directory, root = paper_reader
    original_digest = hashlib.file_digest
    calls = []

    def digest(*args, **kwargs):
        calls.append(True)
        return original_digest(*args, **kwargs)

    monkeypatch.setattr(hashlib, "file_digest", digest)
    assert client.get(BASE + "/pdf").status_code == 200
    assert len(calls) == 1
    tag = client.get(BASE + "/pdf").headers["etag"]
    assert len(calls) == 2
    assert client.get(BASE + "/pdf", headers={"If-None-Match": tag}).status_code == 304
    assert len(calls) == 3
    workspace = reader_workspace.paper_workspace(
        "paper",
        data_root=root["path"],
        get_paper=lambda _: deepcopy(paper),
        evidence_sources=lambda _: [],
    )
    path = directory / "source.pdf"
    before = path.stat()
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(HTTPException) as caught:
        workspace.read_pdf_source()
    assert caught.value.status_code == 409


def test_fingerprinted_pdf_cache_is_bound_to_verified_original(paper_reader):
    client, paper, _, directory, _ = paper_reader
    url = BASE + "/pdf?sha256=" + paper["sha256"]
    full = client.get(url)
    assert full.status_code == 200
    assert full.headers["cache-control"] == "private, max-age=300"
    ranged = client.get(url, headers={"Range": "bytes=0-31"})
    assert ranged.status_code == 206
    assert ranged.content == full.content[:32]
    expired = client.get(url, headers={"If-None-Match": full.headers["etag"]})
    assert expired.status_code == 304
    assert expired.headers["cache-control"] == full.headers["cache-control"]
    assert client.get(BASE + "/pdf?sha256=" + "0" * 64).status_code == 409
    assert client.get(BASE + "/pdf?sha256=invalid").status_code == 422
    (directory / "source.pdf").write_bytes(full.content + b"changed")
    assert client.get(url, headers={"If-None-Match": full.headers["etag"]}).status_code == 409
