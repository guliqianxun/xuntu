"""Page projections preserve legacy identities and reject ambiguous new ranges."""

from copy import deepcopy

import pytest

from xuntu.reader.pdf_positions import validated_position_pages


def position():
    return {
        "pageIndex": 1,
        "rects": [[10, 20, 30, 40]],
        "additionalPages": [
            {"pageIndex": 2, "rects": [[100, 200, 300, 400]]},
            {"pageIndex": 3, "rects": [[20, 50, 60, 70]]},
            {"pageIndex": 4, "rects": [[30, 60, 70, 80]]},
        ],
    }


def test_any_continuous_page_range_is_copied_without_rewriting_input():
    original = position()
    before = deepcopy(original)
    pages = validated_position_pages(original, 61)
    assert [page["pageIndex"] for page in pages] == [1, 2, 3, 4]
    pages[-1]["rects"][0][0] = 999
    assert original == before


@pytest.mark.parametrize(
    "legacy",
    [
        {"pageIndex": 0},
        {"pageIndex": 0, "rects": [[1, 2, 1, 2]], "rotation": 90},
        {"pageIndex": 0, "rects": [[1, 2, 3, 4]], "nextPageRects": []},
        {"pageIndex": 0, "rects": [[1, 2, 3, 4]], "nextPageRects": [[2, 3, 4, 5]]},
    ],
)
def test_preexisting_position_shapes_remain_readable_and_unchanged(legacy):
    before = deepcopy(legacy)
    pages = validated_position_pages(legacy, 3)
    assert legacy == before
    assert len(pages) == (2 if legacy.get("nextPageRects") else 1)
    assert pages[0]["rects"] == legacy.get("rects", [])


@pytest.mark.parametrize(
    "mutation",
    [
        "empty",
        "null",
        "duplicate",
        "skip",
        "unordered",
        "boolean_page",
        "extra_field",
        "first_empty",
        "later_empty",
        "zero_area",
        "inverted",
        "bool_coordinate",
        "infinite",
        "huge_integer",
        "both_formats",
        "both_formats_empty",
        "outside",
        "nonlist",
    ],
)
def test_new_positions_require_unambiguous_nonempty_consecutive_pages(mutation):
    value = position()
    pages = value["additionalPages"]
    if mutation == "empty":
        value["additionalPages"] = []
    elif mutation == "null":
        value["additionalPages"] = None
    elif mutation == "duplicate":
        pages[1]["pageIndex"] = 2
    elif mutation == "skip":
        pages.pop(0)
    elif mutation == "unordered":
        pages.reverse()
    elif mutation == "boolean_page":
        pages[0]["pageIndex"] = True
    elif mutation == "extra_field":
        pages[0]["other"] = "ignored?"
    elif mutation == "first_empty":
        value["rects"] = []
    elif mutation == "later_empty":
        pages[0]["rects"] = []
    elif mutation == "zero_area":
        pages[0]["rects"] = [[10, 20, 10, 40]]
    elif mutation == "inverted":
        pages[0]["rects"] = [[20, 20, 10, 40]]
    elif mutation in {"bool_coordinate", "infinite", "huge_integer"}:
        pages[0]["rects"][0][0] = {
            "bool_coordinate": False,
            "infinite": float("inf"),
            "huge_integer": 10**500,
        }[mutation]
    elif mutation.startswith("both_formats"):
        value["nextPageRects"] = [] if mutation.endswith("empty") else [[1, 2, 3, 4]]
    elif mutation == "outside":
        value["pageIndex"] = 60
    else:
        pages[0]["rects"] = "not a list"
    with pytest.raises(ValueError):
        validated_position_pages(value, 61)


def test_legacy_next_page_must_still_exist():
    with pytest.raises(ValueError):
        validated_position_pages({"pageIndex": 0, "rects": [], "nextPageRects": [[1, 2, 3, 4]]}, 1)
