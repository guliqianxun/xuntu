"""Validate and project PDF annotation pages without rewriting saved identities.

Legacy ``nextPageRects`` remains a two-page representation. New text selections
use ``additionalPages`` for an ordered, uninterrupted sequence of nonempty pages.
The projection is for readers and validators; it must not replace the original
position in a saved annotation or change an existing fixed anchor's identity.
"""

import math
from copy import deepcopy


def _rectangles(value: object, *, positive: bool) -> bool:
    if not isinstance(value, list) or (positive and not value):
        return False
    for rectangle in value:
        if not isinstance(rectangle, list) or len(rectangle) != 4:
            return False
        try:
            if any(
                type(number) not in (int, float) or not math.isfinite(number)
                for number in rectangle
            ):
                return False
        except OverflowError:
            return False
        x0, y0, x1, y1 = rectangle
        if x0 > x1 or y0 > y1 or (positive and (x0 == x1 or y0 == y1)):
            return False
    return True


def validated_position_pages(position: dict, page_count: int) -> list[dict]:
    """Return copied ``{pageIndex, rects}`` entries, or raise ``ValueError``.

    Other native position fields are preserved by callers and are not projected.
    A missing legacy rect list is legal for note/ink positions. New multi-page
    text positions always have at least one positive-area rectangle on every page.
    """
    if type(page_count) is not int or page_count < 1:
        raise ValueError("PDF 总页数无效")
    if (
        not isinstance(position, dict)
        or type(position.get("pageIndex")) is not int
        or not 0 <= position["pageIndex"] < page_count
    ):
        raise ValueError("PDF 页码无效")
    first = position["pageIndex"]
    additional = "additionalPages" in position
    if additional and "nextPageRects" in position:
        raise ValueError("跨页位置不能同时使用 additionalPages 和 nextPageRects")
    rects = position.get("rects", [])
    if not _rectangles(rects, positive=additional):
        raise ValueError("PDF 坐标无效；多页选区每页需要非空且具有正面积的矩形")
    pages = [{"pageIndex": first, "rects": rects}]
    if additional:
        remaining = position["additionalPages"]
        if not isinstance(remaining, list) or not 1 <= len(remaining) < page_count - first:
            raise ValueError("跨页选区必须包含后续页且不能超出论文范围")
        for offset, page in enumerate(remaining, start=1):
            if (
                not isinstance(page, dict)
                or set(page) != {"pageIndex", "rects"}
                or type(page["pageIndex"]) is not int
                or page["pageIndex"] != first + offset
            ):
                raise ValueError("跨页选区页码必须连续有序，不能重复或跳过页面")
            if not _rectangles(page["rects"], positive=True):
                raise ValueError("跨页选区每页需要非空且具有正面积的矩形")
            pages.append(page)
    else:
        next_rects = position.get("nextPageRects", [])
        if not _rectangles(next_rects, positive=False):
            raise ValueError("PDF 坐标无效")
        if next_rects:
            if first + 1 >= page_count:
                raise ValueError("跨页高亮超出论文范围")
            pages.append({"pageIndex": first + 1, "rects": next_rects})
    return deepcopy(pages)
