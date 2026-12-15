function isPositiveRectangle(rectangle) {
  return (
    Array.isArray(rectangle) &&
    rectangle.length === 4 &&
    rectangle.every(Number.isFinite) &&
    rectangle[0] < rectangle[2] &&
    rectangle[1] < rectangle[3]
  );
}

function hasCompleteRectangles(page) {
  return (
    Array.isArray(page.rects) && page.rects.length > 0 && page.rects.every(isPositiveRectangle)
  );
}

/** Read-only page projection. Never rewrites a stored position or its evidence identity. */
export function positionPages(position) {
  if (!position || !Number.isInteger(position.pageIndex) || position.pageIndex < 0) return [];
  const rects = (value) =>
    Array.isArray(value)
      ? value.filter(
          (rect) => Array.isArray(rect) && rect.length === 4 && rect.every(Number.isFinite),
        )
      : [];
  const pages = [{ pageIndex: position.pageIndex, rects: rects(position.rects) }];
  if (Object.hasOwn(position, 'additionalPages')) {
    if (
      !hasCompleteRectangles(position) ||
      Object.hasOwn(position, 'nextPageRects') ||
      !Array.isArray(position.additionalPages) ||
      !position.additionalPages.length
    )
      return [];
    for (const [index, page] of position.additionalPages.entries()) {
      // Extended excerpts are indivisible evidence: a malformed rectangle must
      // not silently become a smaller, apparently valid highlight or page label.
      if (
        !page ||
        Object.keys(page).length !== 2 ||
        page.pageIndex !== position.pageIndex + index + 1 ||
        !hasCompleteRectangles(page)
      )
        return [];
      pages.push({ pageIndex: page.pageIndex, rects: rects(page.rects) });
    }
  } else if (Array.isArray(position.nextPageRects) && position.nextPageRects.length) {
    pages.push({ pageIndex: position.pageIndex + 1, rects: rects(position.nextPageRects) });
  }
  return pages;
}
export function positionPageLabel(position) {
  const pages = positionPages(position);
  if (!pages.length) return '';
  const first = pages[0].pageIndex + 1,
    last = pages.at(-1).pageIndex + 1;
  return first === last ? String(first) : `${first}–${last}`;
}
