/** Layout uses each page's rotated PDF aspect ratio; canvases exist only near the viewport. */
export type PageLayout = { top: number; height: number; bottom: number };
export type PageAnchor = { index: number; fraction: number };

/** Keep DOM text nodes mounted only when a selection reaches beyond the rendered range. */
export function retainPagesForSelection(
  previous: [number, number] | null,
  requested: [number, number],
  visible: [number, number],
): [number, number] | null {
  const first = Math.min(previous?.[0] ?? requested[0], requested[0]);
  const last = Math.max(previous?.[1] ?? requested[1], requested[1]);
  if (!previous && first >= visible[0] && last <= visible[1]) return null;
  if (previous?.[0] === first && previous[1] === last) return previous;
  return [first, last];
}

export function layoutPdfPages(ratios: number[], width: number, gap = 20): PageLayout[] {
  let top = 0;
  return ratios.map((ratio) => {
    const height = width * ratio;
    const page = { top, height, bottom: top + height };
    top = page.bottom + gap;
    return page;
  });
}

export function pageAtOffset(pages: PageLayout[], offset: number): number {
  let low = 0;
  let high = pages.length - 1;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (pages[middle].top <= offset) low = middle;
    else high = middle - 1;
  }
  return low;
}

export function visiblePdfPages(
  pages: PageLayout[],
  top: number,
  height: number,
): [number, number] {
  return [pageAtOffset(pages, top - height), pageAtOffset(pages, top + height * 2)];
}

export function pdfScrollAnchor(pages: PageLayout[], offset: number): PageAnchor {
  const index = pageAtOffset(pages, offset);
  const page = pages[index];
  return {
    index,
    fraction: page ? Math.max(0, Math.min(1, (offset - page.top) / page.height)) : 0,
  };
}

export function pdfAnchorOffset(pages: PageLayout[], anchor: PageAnchor): number {
  const page = pages[anchor.index];
  return page ? page.top + page.height * anchor.fraction : 0;
}
