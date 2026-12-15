"""Validate a machine-text excerpt against a trusted, decoded layout.

The caller must verify archive membership and PDF identity before supplying the
layout. This checks text and whole-span locations, not recognition correctness.
Offsets count Unicode codepoints. Spans on one parsed line concatenate as-is;
a newline separates fragments from different parsed lines or consecutive pages.
"""

from xuntu.reader.pdf_positions import validated_position_pages

SOURCE_KEYS = frozenset(
    {
        "kind",
        "source_sha256",
        "archive_sha256",
        "layout_member",
        "layout_sha256",
        "segments",
        "offset_unit",
        "precision",
    }
)
SEGMENT_KEYS = frozenset({"span_id", "json_pointer", "start", "end"})
MULTIPAGE_SEGMENT_KEYS = SEGMENT_KEYS | {"page_index"}
IDENTITY_FIELDS = ("source_sha256", "archive_sha256", "layout_member", "layout_sha256")
MAX_SEGMENTS = 200


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate_machine_selection(annotation: dict, layout: dict) -> None:
    """Reject fabricated, stale, reordered or partially positioned machine quotes.

    Native annotations should not call this function. Presence of the source
    field is intentional: null cannot silently downgrade to a native excerpt.
    Neither the annotation nor the trusted layout is modified.
    """
    source = annotation.get("xuntu_text_source")
    _require(isinstance(source, dict) and set(source) == SOURCE_KEYS, "机器文字出处字段缺失或无效")
    _require(
        source["kind"] == "mineru_layout"
        and source["precision"] == "layout_span"
        and source["offset_unit"] == "unicode_codepoint",
        "机器文字出处协议不支持",
    )
    _require(
        layout.get("schema") == "mineru-layout@1" and layout.get("origin") == "machine",
        "机器文字布局协议不支持",
    )
    _require(
        all(source[key] == layout.get(key) for key in IDENTITY_FIELDS),
        "机器文字出处与已核验的解析版本不一致",
    )
    _require(annotation.get("type") in ("highlight", "underline"), "机器文字只支持文字高亮或下划线")
    position = annotation.get("position")
    _require(isinstance(position, dict), "机器文字页码无效")
    multiple = "additionalPages" in position
    expected_keys = (
        {"pageIndex", "rects", "additionalPages"} if multiple else {"pageIndex", "rects"}
    )
    _require(set(position) == expected_keys, "机器文字页码无效")
    positions = validated_position_pages(position, len(layout["pages"]))
    by_page = {page["page_index"]: page for page in layout["pages"]}
    selected_pages = []
    for item in positions:
        page = by_page.get(item["pageIndex"])
        _require(
            page is not None and page["status"] == "supported", "选区包含不支持机器文字定位的页面"
        )
        _require(bool(page["spans"]), "选区包含无机器文字的页面，不能跳过空页保存")
        selected_pages.append(page)
    segments = source["segments"]
    _require(
        isinstance(segments, list) and 1 <= len(segments) <= MAX_SEGMENTS, "机器文字选区数量无效"
    )
    # Flatten only the selected consecutive pages. Requiring consecutive indices
    # below includes every intervening span, including both sides of each page
    # boundary, while allowing the two outer selection endpoints to be partial.
    available = {}
    for page in selected_pages:
        for span in page["spans"]:
            available[span["id"]] = (len(available), page["page_index"], span)
    text, previous_index = [], -1
    rectangles = {item["pageIndex"]: [] for item in positions}
    previous_line = None
    seen_pages = []
    for segment_number, segment in enumerate(segments):
        _require(
            isinstance(segment, dict)
            and set(segment) == (MULTIPAGE_SEGMENT_KEYS if multiple else SEGMENT_KEYS),
            "机器文字片段字段无效",
        )
        ident = segment["span_id"]
        _require(isinstance(ident, str) and ident in available, "机器文字片段不属于选区页面")
        index, page_index, span = available[ident]
        if multiple:
            _require(
                type(segment["page_index"]) is int and segment["page_index"] == page_index,
                "机器文字片段页码与已核验布局不一致",
            )
        _require(index > previous_index, "机器文字选区重复或不按原始阅读顺序")
        _require(
            segment["json_pointer"] == span["provenance"]["json_pointer"], "机器文字片段路径不匹配"
        )
        start, end = segment["start"], segment["end"]
        _require(
            type(start) is int and type(end) is int and 0 <= start < end <= len(span["text"]),
            "机器文字选区偏移无效",
        )
        if previous_index >= 0:
            _require(
                index == previous_index + 1 and start == 0, "机器文字选区不能跳过中间片段或文字"
            )
        if segment_number < len(segments) - 1:
            _require(end == len(span["text"]), "跨片段选区必须包含中间文字")
        previous_index = index
        line = (page_index, span["provenance"]["json_pointer"].rsplit("/spans/", 1)[0])
        if previous_line is not None and line != previous_line:
            text.append("\n")
        text.append(span["text"][start:end])
        previous_line = line
        rectangles[page_index].append(span["pdf_rect"])
        if not seen_pages or seen_pages[-1] != page_index:
            seen_pages.append(page_index)
    _require(
        seen_pages == [item["pageIndex"] for item in positions],
        "机器文字选区必须覆盖所列的每一页，不能遗漏或跳过页面",
    )
    _require(annotation.get("text") == "".join(text), "保存文字与解析片段选区不一致")
    for item in positions:
        _require(
            item["rects"] == rectangles[item["pageIndex"]],
            "机器文字位置必须保留完整片段矩形",
        )
