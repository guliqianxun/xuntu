"""Selection offsets and PDF boxes are independently checked against retained text."""

from copy import deepcopy

import pytest

from xuntu.reader.machine_text_selection import validate_machine_selection


def fixture():
    layout = {
        "schema": "mineru-layout@1",
        "origin": "machine",
        "source_sha256": "a" * 64,
        "archive_sha256": "b" * 64,
        "layout_member": "layout.json",
        "layout_sha256": "c" * 64,
        "pages": [
            {
                "page_index": 0,
                "status": "supported",
                "spans": [
                    {
                        "id": "first",
                        "text": "α🧪 evidence",
                        "pdf_rect": [10, 50, 90, 70],
                        "provenance": {"json_pointer": "/pdf_info/0/para_blocks/0/lines/0/spans/0"},
                    },
                    {
                        "id": "second",
                        "text": "and conditions",
                        "pdf_rect": [10, 20, 90, 40],
                        "provenance": {"json_pointer": "/pdf_info/0/para_blocks/0/lines/1/spans/0"},
                    },
                ],
            }
        ],
    }
    first = layout["pages"][0]["spans"][0]
    annotation = {
        "type": "highlight",
        "text": "🧪 evidence",
        "position": {"pageIndex": 0, "rects": [first["pdf_rect"][:]]},
        "xuntu_text_source": {
            "kind": "mineru_layout",
            **{
                k: layout[k]
                for k in ("source_sha256", "archive_sha256", "layout_member", "layout_sha256")
            },
            "offset_unit": "unicode_codepoint",
            "precision": "layout_span",
            "segments": [
                {
                    "span_id": "first",
                    "json_pointer": first["provenance"]["json_pointer"],
                    "start": 1,
                    "end": len(first["text"]),
                }
            ],
        },
    }
    return annotation, layout


def test_partial_unicode_selection_keeps_full_span_box_without_mutation():
    annotation, layout = fixture()
    before = deepcopy((annotation, layout))
    validate_machine_selection(annotation, layout)
    assert (annotation, layout) == before


def test_contiguous_multiline_selection_has_explicit_newline_contract():
    annotation, layout = fixture()
    second = layout["pages"][0]["spans"][1]
    annotation["xuntu_text_source"]["segments"].append(
        {
            "span_id": "second",
            "json_pointer": second["provenance"]["json_pointer"],
            "start": 0,
            "end": 3,
        }
    )
    annotation["text"] += "\nand"
    annotation["position"]["rects"].append(second["pdf_rect"][:])
    validate_machine_selection(annotation, layout)
    annotation["xuntu_text_source"]["segments"][0]["end"] = 2
    annotation["text"] = "🧪\nand"
    with pytest.raises(ValueError, match="中间文字"):
        validate_machine_selection(annotation, layout)


@pytest.mark.parametrize(
    "field", ["source_sha256", "archive_sha256", "layout_sha256", "layout_member"]
)
def test_foreign_provenance_rejected(field):
    annotation, layout = fixture()
    annotation["xuntu_text_source"][field] = "foreign"
    with pytest.raises(ValueError, match="解析版本"):
        validate_machine_selection(annotation, layout)


@pytest.mark.parametrize(
    "change",
    ["quote", "rect", "page", "span", "pointer", "duplicate", "null", "extra", "type", "precision"],
)
def test_claimed_metadata_cannot_forge_the_actual_evidence(change):
    annotation, layout = fixture()
    source = annotation["xuntu_text_source"]
    segment = source["segments"][0]
    if change == "quote":
        annotation["text"] = "Different finding"
    elif change == "rect":
        annotation["position"]["rects"][0][0] = 20
    elif change == "page":
        annotation["position"]["pageIndex"] = 1
    elif change == "span":
        segment["span_id"] = "other-page"
    elif change == "pointer":
        segment["json_pointer"] = "/invented"
    elif change == "duplicate":
        source["segments"].append(deepcopy(segment))
    elif change == "null":
        annotation["xuntu_text_source"] = None
    elif change == "extra":
        source["verified"] = True
    elif change == "type":
        annotation["type"] = "image"
    elif change == "precision":
        source["precision"] = "glyph"
    with pytest.raises(ValueError):
        validate_machine_selection(annotation, layout)


@pytest.mark.parametrize("start,end", [(True, 2), (-1, 2), (0, 1000), (2, 2), (1.5, 3), (0, False)])
def test_offsets_are_bounded_unicode_codepoints(start, end):
    annotation, layout = fixture()
    annotation["xuntu_text_source"]["segments"][0].update(start=start, end=end)
    with pytest.raises(ValueError, match="偏移"):
        validate_machine_selection(annotation, layout)


def test_unsupported_page_cannot_supply_an_overlay():
    annotation, layout = fixture()
    layout["pages"][0]["status"] = "unsupported"
    with pytest.raises(ValueError, match="不支持"):
        validate_machine_selection(annotation, layout)


def test_boolean_coordinates_cannot_equal_numeric_coordinates():
    annotation, layout = fixture()
    layout["pages"][0]["spans"][0]["pdf_rect"][0] = 1
    annotation["position"]["rects"][0][0] = True
    with pytest.raises(ValueError, match="坐标"):
        validate_machine_selection(annotation, layout)


def test_spans_on_same_line_do_not_gain_invented_newlines_or_spaces():
    annotation, layout = fixture()
    second = layout["pages"][0]["spans"][1]
    second["text"] = " and conditions"
    second["provenance"]["json_pointer"] = "/pdf_info/0/para_blocks/0/lines/0/spans/1"
    annotation["xuntu_text_source"]["segments"].append(
        {
            "span_id": "second",
            "json_pointer": second["provenance"]["json_pointer"],
            "start": 0,
            "end": len(second["text"]),
        }
    )
    annotation["position"]["rects"].append(second["pdf_rect"][:])
    annotation["text"] += second["text"]
    validate_machine_selection(annotation, layout)
    annotation["text"] = annotation["text"].replace(" and", "\nand")
    with pytest.raises(ValueError, match="保存文字"):
        validate_machine_selection(annotation, layout)


@pytest.mark.parametrize(
    "field,value", [("nextPageRects", [[1, 2, 3, 4]]), ("rotation", 90), ("paths", [[1, 2]])]
)
def test_unverified_extra_position_geometry_is_rejected(field, value):
    annotation, layout = fixture()
    annotation["position"][field] = value
    with pytest.raises(ValueError, match="页码无效"):
        validate_machine_selection(annotation, layout)
