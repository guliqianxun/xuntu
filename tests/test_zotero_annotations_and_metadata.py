"""Tests for Zotero metadata/annotation import, 3-tier PDF metadata extraction, BibTeX, and SQLite FTS5."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from xuntu import main
from xuntu.core.ai_provider import AIProviderError
from xuntu.library import metadata_extractor
from xuntu.library.search_index import search_indexed_chunks


def _make_pdf(path: Path, *, title: str | None = None, author: str | None = None) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    meta = {}
    if title:
        meta["/Title"] = title
    if author:
        meta["/Author"] = author
    if meta:
        writer.add_metadata(meta)
    writer.write(path)


def test_zotero_rich_metadata_annotations_and_notes_import_idempotently(tmp_path, monkeypatch):
    z_root = tmp_path / "Zotero"
    storage_dir = z_root / "storage" / "AAAAAAAA"
    storage_dir.mkdir(parents=True)
    _make_pdf(storage_dir / "attention.pdf")

    zdb = z_root / "zotero.sqlite"
    with closing(sqlite3.connect(zdb)) as db, db:
        db.executescript(
            """
            CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT);
            CREATE TABLE groups (libraryID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT, parentCollectionID INTEGER, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedCollections (collectionID INTEGER);
            CREATE TABLE collectionItems (collectionID INTEGER, itemID INTEGER);
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedItems (itemID INTEGER);
            CREATE TABLE itemAttachments (itemID INTEGER, parentItemID INTEGER, path TEXT, contentType TEXT);
            CREATE TABLE fields (fieldID INTEGER, fieldName TEXT);
            CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
            CREATE TABLE itemDataValues (valueID INTEGER, value TEXT);
            CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT, fieldMode INTEGER);
            CREATE TABLE itemCreators (itemID INTEGER, creatorID INTEGER, orderIndex INTEGER);
            CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE itemTags (itemID INTEGER, tagID INTEGER);
            CREATE TABLE itemAnnotations (
                itemID INTEGER PRIMARY KEY, parentItemID INTEGER, type TEXT, authorName TEXT,
                text TEXT, comment TEXT, color TEXT, pageLabel TEXT, sortIndex TEXT, position TEXT
            );
            CREATE TABLE itemNotes (itemID INTEGER PRIMARY KEY, parentItemID INTEGER, note TEXT, title TEXT);

            INSERT INTO libraries VALUES (1, 'user');
            INSERT INTO collections VALUES (1, 'Transformers', NULL, 1, 'COLL0001');
            INSERT INTO items VALUES
                (1, 1, 'PARENT01'),
                (2, 1, 'AAAAAAAA'),
                (3, 1, 'ANNKEY01'),
                (4, 1, 'ANNKEY02'),
                (5, 1, 'NOTE0001');
            INSERT INTO collectionItems VALUES (1, 1);
            INSERT INTO itemAttachments VALUES (2, 1, 'storage:attention.pdf', 'application/pdf');
            INSERT INTO fields VALUES
                (1, 'title'), (2, 'date'), (3, 'DOI'), (4, 'publicationTitle'),
                (5, 'abstractNote'), (6, 'extra');
            INSERT INTO itemDataValues VALUES
                (1, 'Attention Is All You Need'),
                (2, '2017-06-12'),
                (3, '10.48550/arXiv.1706.03762'),
                (4, 'NeurIPS'),
                (5, 'The dominant sequence transduction models are based on recurrence.'),
                (6, 'arXiv: 1706.03762\nCitation Key: vaswani2017attention');
            INSERT INTO itemData VALUES
                (1, 1, 1), (1, 2, 2), (1, 3, 3), (1, 4, 4), (1, 5, 5), (1, 6, 6);
            INSERT INTO creators VALUES (1, 'Ashish', 'Vaswani', 0), (2, 'Noam', 'Shazeer', 0);
            INSERT INTO itemCreators VALUES (1, 1, 0), (1, 2, 1);
            INSERT INTO tags VALUES (1, 'NLP'), (2, 'Self-Attention');
            INSERT INTO itemTags VALUES (1, 1), (1, 2);
            INSERT INTO itemAnnotations VALUES
                (3, 2, 'highlight', 'Alice', 'Multi-head attention allows joint attending.', 'Core mechanism', 'yellow', '1', '00001|000000|00000', '{"pageIndex": 0, "rects": [[72, 600, 320, 620]]}'),
                (4, 2, 'highlight', 'Alice', 'Out of bounds', 'Skip safely', '#ff6666', '99', '00002|000000|00000', '{"pageIndex": 9, "rects": [[72, 600, 320, 620]]}');
            INSERT INTO itemNotes VALUES (5, 1, '<p>Read Section 3.2 carefully.<br/>Check scaled dot-product.</p>', 'Reading Memo');
            """
        )

    data_dir = tmp_path / "data"
    monkeypatch.setattr(main, "DATA", data_dir)
    monkeypatch.setattr(main, "LIBRARY", z_root)
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    with TestClient(main.app) as client:
        lib = client.get("/api/library").json()
        assert lib["total"] == 1
        item = lib["items"][0]
        assert "zotero_annotations" not in item
        assert "zotero_notes" not in item

        imported = client.post("/api/papers", json={"library_id": item["id"]})
        assert imported.status_code == 202, imported.text
        paper = imported.json()
        assert paper["title"] == "Attention Is All You Need"
        assert paper["authors"] == ["Ashish Vaswani", "Noam Shazeer"]
        assert paper["venue"] == "NeurIPS"
        assert paper["doi"] == "10.48550/arXiv.1706.03762"
        assert paper["arxiv_id"] == "1706.03762"
        assert paper["citation_key"] == "vaswani2017attention"
        # Tags are kept in the system field and read back with the paper.
        detail = client.get(f"/api/papers/{paper['id']}").json()
        assert detail["tags"] == ["NLP", "Self-Attention"]

        # Valid highlight imported into pdf_annotations & highlights table; invalid out-of-range skipped.
        anns = client.get(f"/api/papers/{paper['id']}/pdf-annotations").json()["document"][
            "annotations"
        ]
        assert len(anns) == 1
        assert anns[0]["id"] == "zotero-ANNKEY01"
        assert anns[0]["text"] == "Multi-head attention allows joint attending."
        assert anns[0]["comment"] == "Core mechanism"
        assert anns[0]["color"] == "#ffd400"

        # Standalone Zotero note imported into ReadingGuide inbox.
        guide = client.get(f"/api/papers/{paper['id']}/reading-guide").json()["guide"]
        assert any(
            n["id"] == "zotero_note_NOTE0001" and "Section 3.2" in n["body"] for n in guide["inbox"]
        )

        # Re-importing same Zotero item stays idempotent (no duplicate annotations/notes).
        again = client.post("/api/papers", json={"library_id": item["id"]})
        assert again.status_code == 202
        anns_after = client.get(f"/api/papers/{paper['id']}/pdf-annotations").json()["document"][
            "annotations"
        ]
        assert len(anns_after) == 1

        # BibTeX endpoint returns valid entry.
        bib = client.get(f"/api/papers/{paper['id']}/bibtex")
        assert bib.status_code == 200
        assert "@inproceedings{vaswani2017attention," in bib.text
        assert "Ashish Vaswani and Noam Shazeer" in bib.text

        # SQLite FTS5 finds the paper via imported Zotero highlight, tags, and abstract.
        with closing(main.connect()) as db, db:
            hits_en = search_indexed_chunks(
                db,
                data_dir,
                {paper["id"]: paper},
                {paper["id"]: ["Transformers"]},
                "Multi-head attention",
            )
            assert paper["id"] in hits_en
            hits_cjk = search_indexed_chunks(
                db,
                data_dir,
                {paper["id"]: paper},
                {paper["id"]: ["Transformers"]},
                "Section 3.2",
            )
            assert paper["id"] in hits_cjk


def test_bare_pdf_three_tier_metadata_extraction_and_patch(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "lib"
    library_dir.mkdir()
    monkeypatch.setattr(main, "DATA", data_dir)
    monkeypatch.setattr(main, "LIBRARY", library_dir)
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})

    pdf_path = tmp_path / "raw_upload.pdf"
    _make_pdf(pdf_path, title="Raw Preprint Draft", author="Jane Doe")

    monkeypatch.setattr(
        metadata_extractor,
        "_default_http_get",
        lambda url: (
            json.dumps(
                {
                    "message": {
                        "title": ["Verified Crossref Paper Title"],
                        "author": [
                            {"given": "Jane", "family": "Doe"},
                            {"given": "Bob", "family": "Smith"},
                        ],
                        "published-print": {"date-parts": [[2025, 4]]},
                        "container-title": ["Journal of Verified Science"],
                    }
                }
            )
            if "api.crossref.org" in url
            else ""
        ),
    )

    with TestClient(main.app) as client:
        up = client.post(
            "/api/papers/upload?filename=raw_upload.pdf&parse=false",
            headers={"Content-Type": "application/pdf"},
            content=pdf_path.read_bytes(),
        )
        assert up.status_code == 202, up.text
        paper = up.json()
        assert paper["title"] == "Raw Preprint Draft"
        assert paper["authors"] == ["Jane Doe"]

        # Patch DOI, then trigger metadata/extract (Tier 2 Crossref lookup).
        patched = client.patch(
            f"/api/papers/{paper['id']}/metadata",
            json={"doi": "10.1000/verified.2025"},
        )
        assert patched.status_code == 200
        assert patched.json()["doi"] == "10.1000/verified.2025"

        extracted = client.post(f"/api/papers/{paper['id']}/metadata/extract")
        assert extracted.status_code == 200, extracted.text
        body = extracted.json()
        assert body["source"] == "doi"
        assert body["paper"]["title"] == "Verified Crossref Paper Title"
        assert body["paper"]["authors"] == ["Jane Doe", "Bob Smith"]
        assert body["paper"]["year"] == "2025"
        assert body["paper"]["venue"] == "Journal of Verified Science"
        assert body["paper"]["citation_key"] == "doe2025verified"

        bib = client.get(f"/api/papers/{paper['id']}/bibtex").text
        assert "@article{doe2025verified," in bib
        assert "doi = {10.1000/verified.2025}" in bib


def test_zotero_integer_annotation_enums_import_all_five_types(tmp_path, monkeypatch):
    z_root = tmp_path / "ZoteroInt"
    storage_dir = z_root / "storage" / "BBBBBBBB"
    storage_dir.mkdir(parents=True)
    _make_pdf(storage_dir / "enums.pdf")

    zdb = z_root / "zotero.sqlite"
    with closing(sqlite3.connect(zdb)) as db, db:
        db.executescript(
            """
            CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT);
            CREATE TABLE groups (libraryID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT, parentCollectionID INTEGER, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedCollections (collectionID INTEGER);
            CREATE TABLE collectionItems (collectionID INTEGER, itemID INTEGER);
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, libraryID INTEGER, key TEXT);
            CREATE TABLE deletedItems (itemID INTEGER);
            CREATE TABLE itemAttachments (itemID INTEGER, parentItemID INTEGER, path TEXT, contentType TEXT);
            CREATE TABLE fields (fieldID INTEGER, fieldName TEXT);
            CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
            CREATE TABLE itemDataValues (valueID INTEGER, value TEXT);
            CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT, fieldMode INTEGER);
            CREATE TABLE itemCreators (itemID INTEGER, creatorID INTEGER, orderIndex INTEGER);
            CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE itemTags (itemID INTEGER, tagID INTEGER);
            CREATE TABLE itemAnnotations (
                itemID INTEGER PRIMARY KEY, parentItemID INTEGER, type INTEGER, authorName TEXT,
                text TEXT, comment TEXT, color TEXT, pageLabel TEXT, sortIndex TEXT, position TEXT
            );
            CREATE TABLE itemNotes (itemID INTEGER PRIMARY KEY, parentItemID INTEGER, note TEXT, title TEXT);

            INSERT INTO libraries VALUES (1, 'user');
            INSERT INTO collections VALUES (1, 'Enums', NULL, 1, 'COLLENUM');
            INSERT INTO items VALUES
                (1, 1, 'PARENUM1'),
                (2, 1, 'BBBBBBBB'),
                (10, 1, 'INTANN01'),
                (11, 1, 'INTANN02'),
                (12, 1, 'INTANN03'),
                (13, 1, 'INTANN04'),
                (14, 1, 'INTANN05'),
                (15, 1, 'EPUB0001');
            INSERT INTO collectionItems VALUES (1, 1);
            INSERT INTO itemAttachments VALUES (2, 1, 'storage:enums.pdf', 'application/pdf');
            INSERT INTO fields VALUES (1, 'title');
            INSERT INTO itemDataValues VALUES (1, 'Integer Annotation Paper');
            INSERT INTO itemData VALUES (1, 1, 1);
            INSERT INTO itemAnnotations VALUES
                (10, 2, 1, 'Alice', 'Type 1 highlight text.', '', '#ffd400', '1', '00000|00001|00001', '{"pageIndex": 0, "rects": [[72, 600, 320, 620]]}'),
                (11, 2, 2, 'Alice', '', 'Type 2 sticky note comment', '#2ea8e5', '1', '00000|00002|00002', '{"pageIndex": 0, "rects": [[115, 502, 137, 524]]}'),
                (12, 2, 3, 'Alice', '', 'Figure 1 crop', '#5fb236', '1', '00000|00003|00003', '{"pageIndex": 0, "rects": [[80, 300, 400, 480]]}'),
                (13, 2, 4, 'Alice', '', '', '#ff6666', '1', '00000|00004|00004', '{"pageIndex": 0, "width": 2, "paths": [[100, 400, 200, 420]]}'),
                (14, 2, 5, 'Alice', 'Type 5 underline text.', 'Key formula', '#a28ae5', '1', '00000|00005|00005', '{"pageIndex": 0, "rects": [[72, 220, 300, 238]]}'),
                (15, 2, 1, 'Alice', 'EPUB selector ignored safely', '', '#ffd400', '1', '00000|00006|00006', '{"type": "FragmentSelector", "value": "epubcfi(/6/14!/4)"}');
            """
        )

    data_dir = tmp_path / "data"
    monkeypatch.setattr(main, "DATA", data_dir)
    monkeypatch.setattr(main, "LIBRARY", z_root)
    monkeypatch.setattr(main, "CATALOG", {})
    monkeypatch.setattr(main, "CATALOG_COLLECTIONS", [])
    monkeypatch.setattr(main, "LIBRARY_STATUS", {})

    with TestClient(main.app) as client:
        s = client.get("/api/settings").json()
        client.put(
            "/api/settings",
            json={
                "version": s["version"],
                "values": {**s["values"], "library_path": str(z_root), "zotero_database": str(zdb)},
            },
        )
        items = client.get("/api/library").json()["items"]
        assert len(items) == 1
        imported = client.post("/api/papers", json={"library_id": items[0]["id"], "parse": False})
        assert imported.status_code == 202, imported.text
        paper = imported.json()

        anns_doc = client.get(f"/api/papers/{paper['id']}/pdf-annotations").json()["document"]
        by_id = {a["id"]: a for a in anns_doc["annotations"]}
        assert set(by_id) == {
            "zotero-INTANN01",
            "zotero-INTANN02",
            "zotero-INTANN03",
            "zotero-INTANN04",
            "zotero-INTANN05",
        }
        assert by_id["zotero-INTANN01"]["type"] == "highlight"
        assert by_id["zotero-INTANN02"]["type"] == "highlight"
        assert by_id["zotero-INTANN02"]["text"] == "Type 2 sticky note comment"
        assert by_id["zotero-INTANN03"]["type"] == "image"
        assert by_id["zotero-INTANN04"]["type"] == "ink"
        assert by_id["zotero-INTANN05"]["type"] == "underline"

        with closing(main.connect()) as db:
            hl_count = db.execute("SELECT COUNT(*) FROM highlights").fetchone()[0]
        assert hl_count == 5


def _make_text_pdf(path: Path, *lines: str) -> None:
    """One page whose text is `lines`, from the top down."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    body = "".join(f"({line}) Tj 0 -24 Td\n" for line in lines)
    stream.set_data(f"BT /F1 11 Tf 60 720 Td\n{body}ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


def _arxiv_answer(title: str, author: str) -> str:
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        "<id>http://arxiv.org/abs/2407.01502v1</id>"
        f"<title>{title}</title><published>2024-07-01T00:00:00Z</published>"
        f"<summary>About it.</summary><author><name>{author}</name></author>"
        "</entry></feed>"
    )


def test_automatic_metadata_fills_an_upload_and_never_guesses(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(
        metadata_extractor, "_extract_via_ai", lambda **_: pytest.fail("no model without asking")
    )
    answers = {"text": _arxiv_answer("AI Agents That Matter", "Sayash Kapoor")}
    during_lookup: list = []

    def fake_get(_url: str) -> str:
        for act in during_lookup:
            act()
        return answers["text"]

    monkeypatch.setattr(metadata_extractor, "_default_http_get", fake_get)

    with TestClient(main.app) as client:

        def upload(name: str, *lines: str) -> dict:
            path = tmp_path / name
            _make_text_pdf(path, *lines)
            response = client.post(
                f"/api/papers/upload?filename={name}",
                headers={"Content-Type": "application/pdf"},
                content=path.read_bytes(),
            )
            assert response.status_code == 202, response.text
            return response.json()

        def fill(ident: str) -> dict:
            response = client.post(f"/api/papers/{ident}/metadata/extract?automatic=true")
            assert response.status_code == 200, response.text
            return response.json()["paper"]

        # The title of the record is printed on the page (across a line break), so the record is its own.
        own = upload("2407.01502.pdf", "AI Agents", "That Matter", "arXiv:2407.01502v1 [cs.LG]")
        assert own["title"] == "2407.01502"

        # Opened while the lookup runs: that must survive the save.
        during_lookup.append(lambda: client.post(f"/api/papers/{own['id']}/touch"))
        filled = fill(own["id"])
        during_lookup.clear()
        assert filled["title"] == "AI Agents That Matter"
        assert filled["authors"] == ["Sayash Kapoor"]
        assert filled["last_opened_at"]

        # The same record found through a paper that only cites it is refused.
        citing = upload("survey.pdf", "A Survey of Evaluation", "We follow arXiv:2407.01502 here.")
        untouched = fill(citing["id"])
        assert untouched["title"] == "survey"
        assert not untouched.get("authors")

        # A title corrected by hand stays, also when the same file is uploaded again.
        client.patch(f"/api/papers/{own['id']}/metadata", json={"title": "我起的名字"})
        again = fill(own["id"])
        assert again["title"] == "我起的名字"
        assert again["authors"] == ["Sayash Kapoor"]


def test_a_model_borrowed_from_another_role_is_still_asked_as_synthesis(tmp_path, monkeypatch):
    """The cloud gateway is told what a call is for, not whose model it borrows."""
    asked = []

    def build(connection):
        asked.append((connection.model_name, connection.role))
        raise AIProviderError("far enough")

    monkeypatch.setattr(metadata_extractor, "build_pydantic_ai_model", build)
    settings = {
        "ai_models": [
            {"id": "half", "provider": "openai_compatible", "model_name": "m", "base_url": ""},
            {
                "id": "cloud",
                "provider": "xuntu_cloud",
                "model_name": "",
                "base_url": "https://cloud.example.com",
            },
        ],
        "ai_roles": {"synthesis_profile_id": "half", "agent_profile_id": "cloud"},
    }
    with pytest.raises(AIProviderError, match="far enough"):
        asyncio.run(
            metadata_extractor._extract_via_ai(
                pdf_path=tmp_path / "a.pdf", leading_text="A title", settings_values=settings
            )
        )
    assert asked == [("xuntu-agent-auto", "synthesis")]
