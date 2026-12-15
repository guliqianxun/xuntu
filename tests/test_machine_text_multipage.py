"""Several real PDF pages remain one complete, fixed machine excerpt."""

import hashlib
import json
import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter
from test_machine_text_annotations import payload, receipt_files, save, workspace
from test_reader_machine_text import archive, layout, retain

from xuntu.knowledge import note_graph
from xuntu.parsing.document import inspect_pdf
from xuntu.reader import pdf_annotations
from xuntu.reader.machine_text_selection import validate_machine_selection
from xuntu.reader.machine_text_verification import verification_record
from xuntu.reader.pdf_anchor_policy import pin_annotation
from xuntu.reader.reader_machine_text import load_machine_text


def update_paper(data, **changes):
    with sqlite3.connect(data / "xuntu.sqlite3") as db:
        current = json.loads(
            db.execute("SELECT payload FROM papers WHERE id='paper'").fetchone()[0]
        )
        record = current | changes
        db.execute("UPDATE papers SET payload=? WHERE id='paper'", (json.dumps(record),))
    return record


@pytest.fixture
def library(tmp_path):
    data = tmp_path / "library"
    source = data / "paper/source.pdf"
    source.parent.mkdir(parents=True)
    pdf = PdfWriter()
    pdf.add_blank_page(width=600, height=800)
    pdf.write(source)
    paper = {
        "id": "paper",
        "state": "imported",
        "title": "Fixture",
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "page_count": 1,
        "pdf_info": inspect_pdf(source),
    }
    with sqlite3.connect(data / "xuntu.sqlite3") as db:
        db.execute("CREATE TABLE papers(id TEXT PRIMARY KEY,payload TEXT)")
        db.execute("INSERT INTO papers VALUES (?,?)", (paper["id"], json.dumps(paper)))
    return data


@pytest.fixture
def multipage(library):  # noqa: F811 - reuse the isolated real SQLite library
    pdf = library / "paper/source.pdf"
    writer, raw = PdfWriter(), layout()
    template = deepcopy(raw["pdf_info"][0])
    raw["pdf_info"] = []
    for index, (width, height) in enumerate([(100, 200), (300, 400), (150, 250), (200, 300)]):
        writer.add_blank_page(width=width, height=height)
        page = deepcopy(template)
        page.update(page_idx=index, page_size=[width, height])
        block = page["para_blocks"][0]
        block["bbox"] = [10, 20, 90, 80]
        block["lines"] = [
            {
                "bbox": [10, y, 90, y + 20],
                "spans": [
                    {
                        "type": "text",
                        "bbox": [10, y, 90, y + 20],
                        "content": f"page {index + 1} line {line} α🧪",
                    }
                ],
            }
            for line, y in enumerate((20, 60))
        ]
        raw["pdf_info"].append(page)
    writer.write(pdf)
    paper = update_paper(
        library,
        sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),
        page_count=4,
        pdf_info=inspect_pdf(pdf),
        state="ready",
        parser_provider="mineru",
    )
    state = SimpleNamespace(data=library, directory=library / "paper", pdf=pdf, paper=paper)
    retain(state, archive([("layout.json", json.dumps(raw).encode())]))
    update_paper(library, **state.paper)
    (state.directory / "document.json").write_text("[]", encoding="utf-8")
    (state.directory / state.archive.name.replace(".zip", ".json")).write_text(
        json.dumps(state.paper["parse_provenance"]), encoding="utf-8"
    )
    state.layout = load_machine_text(state.data, state.paper)
    state.annotation = selection(state.layout)
    return state


def selection(parsed):
    positions, segments, quotes = [], [], []
    for page_number, page in enumerate(parsed["pages"]):
        spans = page["spans"]
        chosen = spans[1:] if page_number == 0 else spans[:1] if page_number == 3 else spans
        positions.append({"pageIndex": page_number, "rects": [span["pdf_rect"] for span in chosen]})
        for span_number, span in enumerate(chosen):
            start = 1 if page_number == 0 and span_number == 0 else 0
            end = len(span["text"]) - 2 if page_number == 3 else len(span["text"])
            quotes.append(span["text"][start:end])
            segments.append(
                {
                    "span_id": span["id"],
                    "json_pointer": span["provenance"]["json_pointer"],
                    "start": start,
                    "end": end,
                    "page_index": page_number,
                }
            )
    return {
        "id": "machine",
        "type": "highlight",
        "color": "#ffd400",
        "sortIndex": "0",
        "text": "\n".join(quotes),
        "position": {**positions[0], "additionalPages": positions[1:]},
        "xuntu_text_source": {
            "kind": "mineru_layout",
            "precision": "layout_span",
            "offset_unit": "unicode_codepoint",
            **{
                key: parsed[key]
                for key in ("source_sha256", "archive_sha256", "layout_sha256", "layout_member")
            },
            "segments": segments,
        },
    }


def test_four_page_unicode_selection_uses_each_pages_actual_geometry(multipage):
    before = deepcopy(multipage.annotation)
    validate_machine_selection(multipage.annotation, multipage.layout)
    assert multipage.annotation == before
    rects = [
        before["position"]["rects"][0],
        *[p["rects"][0] for p in before["position"]["additionalPages"]],
    ]
    assert [r[1] for r in rects] == [120, 360, 210, 260]
    assert len(before["text"].split("\n")) == 6


def test_multi_page_selection_keeps_the_existing_total_segment_budget(multipage, monkeypatch):
    from xuntu.reader import machine_text_selection

    monkeypatch.setattr(machine_text_selection, "MAX_SEGMENTS", 5)
    with pytest.raises(ValueError, match="选区数量"):
        validate_machine_selection(multipage.annotation, multipage.layout)


@pytest.mark.parametrize("kind", ["image", "note", "text", "ink"])
def test_new_multi_page_positions_are_only_text_selections(multipage, kind):
    entry = deepcopy(multipage.annotation)
    entry.pop("xuntu_text_source")
    entry["type"] = kind
    document = pdf_annotations.Document(
        source_sha256=multipage.paper["sha256"], annotations=[entry], entities=[]
    )
    with pytest.raises(HTTPException, match="只支持文字") as error:
        pdf_annotations.check(
            document,
            {
                "pdf_sha256": multipage.paper["sha256"],
                "pdf_page_count": 4,
            },
        )
    assert error.value.status_code == 422


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_page_index",
        "boolean_page_index",
        "wrong_page",
        "extra_segment_field",
        "skip_middle_span",
        "duplicate",
        "reordered",
        "skip_page",
        "truncated_page_tail",
        "truncated_page_head",
        "wrong_page_rect",
        "missing_separator",
        "empty_page",
        "unsupported_page",
        "only_first_page_segments",
        "page_jump",
        "legacy_mix",
    ],
)
def test_cross_page_selection_cannot_omit_or_reassign_text(multipage, mutation):
    entry, parsed = deepcopy(multipage.annotation), deepcopy(multipage.layout)
    segments = entry["xuntu_text_source"]["segments"]
    if mutation == "missing_page_index":
        segments[0].pop("page_index")
    elif mutation == "boolean_page_index":
        segments[0]["page_index"] = False
    elif mutation == "wrong_page":
        segments[1]["page_index"] = 0
    elif mutation == "extra_segment_field":
        segments[0]["unexpected"] = True
    elif mutation == "skip_middle_span":
        segments.pop(2)
    elif mutation == "duplicate":
        segments.insert(1, deepcopy(segments[0]))
    elif mutation == "reordered":
        segments.reverse()
    elif mutation == "skip_page":
        entry["xuntu_text_source"]["segments"] = [s for s in segments if s["page_index"] != 2]
    elif mutation == "truncated_page_tail":
        segments[0]["end"] -= 1
    elif mutation == "truncated_page_head":
        segments[1]["start"] = 1
    elif mutation == "wrong_page_rect":
        entry["position"]["additionalPages"][0]["rects"] = entry["position"]["rects"]
    elif mutation == "missing_separator":
        entry["text"] = entry["text"].replace("\n", "")
    elif mutation == "empty_page":
        parsed["pages"][1]["spans"] = []
    elif mutation == "unsupported_page":
        parsed["pages"][1]["status"] = "unsupported"
    elif mutation == "only_first_page_segments":
        entry["xuntu_text_source"]["segments"] = segments[:1]
    elif mutation == "page_jump":
        entry["position"]["additionalPages"].pop(0)
    else:
        entry["position"]["nextPageRects"] = []
    with pytest.raises(ValueError):
        validate_machine_selection(entry, parsed)


def test_multpage_receipt_note_and_reload_preserve_every_page(multipage):
    state, entry = multipage, multipage.annotation
    saved = save(state, payload(state, [entry]))
    receipt = receipt_files(state)[0].read_bytes()
    record = json.loads(receipt)
    assert record == verification_record("paper", state.paper["sha256"], entry)
    graph = note_graph.save_workspace(
        workspace(state),
        note_graph.Change.model_validate(
            {
                "base_version": 0,
                "actor": {"id": "local", "kind": "human"},
                "notes": [
                    {
                        "id": "note",
                        "revision_id": "note-1",
                        "document_id": "paper",
                        "kind": "context",
                        "body": "Four page evidence",
                    }
                ],
                "native_anchor_ids": {"note": ["machine"]},
            }
        ),
    )
    fixed_id = graph["notes"]["note"]["anchor_ids"][0]
    assert graph["anchors"][fixed_id]["position"] == entry["position"]
    altered = deepcopy(entry)
    altered["position"]["additionalPages"][-1]["rects"][0][0] += 1
    assert pin_annotation(altered, state.paper["sha256"])[0] != fixed_id
    saved["document"]["annotations"][0]["comment"] = "Personal interpretation"
    save(state, saved)
    assert receipt_files(state)[0].read_bytes() == receipt
    current = payload(state)
    current["document"]["annotations"][0]["color"] = "#ff6666"
    assert save(state, current)["document"]["annotations"][0]["position"] == entry["position"]
    assert note_graph.load_workspace(workspace(state))["anchors"] == graph["anchors"]
