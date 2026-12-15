import { readMachineTextBoundary } from './machine-text-dom.ts';
import {
  machineTextExcerpt,
  type MachineTextLayout,
  type MachineTextPage,
} from './machine-text-selection.ts';
import {
  selectionPdfRects,
  type PdfPosition,
  type SelectionExcerpt,
  type ViewportTransform,
} from './paper-reader-state.ts';

export type SelectablePdfPage = {
  pageNumber: number;
  element: HTMLDivElement;
  viewport: ViewportTransform;
  kind: 'native' | 'machine';
  /** Exact rendered layout page; prevents capture against a replacement machine layout. */
  machinePage?: MachineTextPage;
  ready: boolean;
  /** Canvas availability is separate from text readiness used by multi-page selection. */
  renderReady?: boolean;
  renderError?: string;
};
export function selectionLayer(page: SelectablePdfPage): HTMLElement | null {
  return page.element.querySelector(
    page.kind === 'machine' ? '.machine-text-layer' : '.react-pdf__Page__textContent',
  );
}
function selectedPage(node: Node, pages: SelectablePdfPage[]): SelectablePdfPage {
  const page = pages.find((item) => selectionLayer(item)?.contains(node));
  if (!page) throw new Error('请选择 PDF 文字层内的起点和终点；页外内容没有保存或截断。');
  return page;
}
function pageRange(range: Range, layer: HTMLElement): Range {
  const limit = layer.ownerDocument.createRange();
  limit.selectNodeContents(layer);
  const result = range.cloneRange();
  if (result.compareBoundaryPoints(Range.START_TO_START, limit) < 0)
    result.setStart(limit.startContainer, limit.startOffset);
  if (result.compareBoundaryPoints(Range.END_TO_END, limit) > 0)
    result.setEnd(limit.endContainer, limit.endOffset);
  return result;
}
function isZeroAdvanceKerningSpace(
  spaceRects: DOMRect[],
  nextRects: DOMRect[] | undefined,
): boolean {
  if (spaceRects.length !== 1 || !nextRects?.length) return false;
  const space = spaceRects[0];
  const next = nextRects[0];
  const minHeight = Math.min(space.height, next.height);
  const overlapY = Math.min(space.bottom, next.bottom) - Math.max(space.top, next.top);
  if (minHeight <= 0 || space.width <= 0 || overlapY < minHeight * 0.5) return false;
  // PDF.js streamTextContent({ includeMarkedContent: true }) emits 0-width ' ' spans at
  // intra-word style boundaries (e.g. underlined initials), rendered unscaled in TextLayer
  // while the next glyph starts at the exact same PDF x coordinate.
  return next.left - space.left < space.width * 0.25;
}

function nativeRangeContent(
  range: Range,
  layer: HTMLElement,
): { text: string; rectangles: DOMRect[] } {
  const walker = layer.ownerDocument.createTreeWalker(
    layer,
    NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT,
  );
  const pieces: ({ kind: 'br' } | { kind: 'text'; slice: string; rects: DOMRect[] })[] = [];
  let glyphRange: Range | null = null;
  let node: Node | null;
  while ((node = walker.nextNode())) {
    if (!range.intersectsNode(node)) continue;
    if (node.nodeType === Node.TEXT_NODE) {
      const value = node.textContent || '';
      const start = node === range.startContainer ? range.startOffset : 0;
      const end = node === range.endContainer ? range.endOffset : value.length;
      const slice = value.slice(start, end);
      let rects: DOMRect[] = [];
      if (start < end) {
        glyphRange ??= layer.ownerDocument.createRange();
        glyphRange.setStart(node, start);
        glyphRange.setEnd(node, end);
        rects = Array.from(glyphRange.getClientRects());
      }
      if (slice.length || rects.length) pieces.push({ kind: 'text', slice, rects });
    } else if ((node as Element).tagName === 'BR') {
      pieces.push({ kind: 'br' });
    }
  }
  let text = '';
  const rectangles: DOMRect[] = [];
  for (let i = 0; i < pieces.length; i += 1) {
    const piece = pieces[i];
    if (piece.kind === 'br') {
      text += '\n';
      continue;
    }
    const next = pieces[i + 1];
    if (
      piece.slice === ' ' &&
      next?.kind === 'text' &&
      isZeroAdvanceKerningSpace(piece.rects, next.rects)
    ) {
      continue;
    }
    text += piece.slice;
    rectangles.push(...piece.rects);
  }
  return { text, rectangles };
}

type TextSelection = Pick<Selection, 'rangeCount' | 'isCollapsed' | 'getRangeAt'>;

/** Slice only the text layer; DOM page labels, links and placeholders cannot enter the quote. */
export function readPdfSelection(
  selection: TextSelection,
  pages: SelectablePdfPage[],
  machineLayout: MachineTextLayout | null,
): SelectionExcerpt {
  if (selection.rangeCount !== 1 || selection.isCollapsed) throw new Error('请选择 PDF 文字。');
  const range = selection.getRangeAt(0);
  const first = selectedPage(range.startContainer, pages),
    last = selectedPage(range.endContainer, pages);
  if (last.pageNumber < first.pageNumber) throw new Error('选区页面顺序无效，请重新选择。');
  const selected: SelectablePdfPage[] = [];
  for (let number = first.pageNumber; number <= last.pageNumber; number += 1) {
    const page = pages.find((item) => item.pageNumber === number);
    if (!page?.ready || !selectionLayer(page))
      throw new Error(`第 ${number} 页文字尚未载入；没有保存或截断，请等待后重新选择。`);
    if (page.kind !== first.kind)
      throw new Error('不能混选原生与机器解析文字；没有保存或截断，请在同一种文字层内选择。');
    selected.push(page);
  }
  if (first.kind === 'machine') {
    if (!machineLayout) throw new Error('机器文字版本已变化，请重新选择。');
    return machineTextExcerpt(
      machineLayout,
      first.pageNumber - 1,
      readMachineTextBoundary(
        selectionLayer(first)!,
        range.startContainer,
        range.startOffset,
        false,
      ),
      readMachineTextBoundary(selectionLayer(last)!, range.endContainer, range.endOffset, true),
      last.pageNumber - 1,
    );
  }
  const positions: { pageIndex: number; rects: NonNullable<PdfPosition['rects']> }[] = [];
  const texts: string[] = [];
  for (const page of selected) {
    const layer = selectionLayer(page)!;
    const part = pageRange(range, layer);
    const { text, rectangles } = nativeRangeContent(part, layer);
    const rects = selectionPdfRects(rectangles, layer.getBoundingClientRect(), page.viewport);
    if (!text.trim() || !rects.length) {
      // A boundary exactly before/after a page selects no text from that boundary page.
      if ((page === first || page === last) && !text.length) continue;
      throw new Error(
        `第 ${page.pageNumber} 页没有可选文字或有效位置；没有保存或截断，请缩小选区。`,
      );
    }
    positions.push({ pageIndex: page.pageNumber - 1, rects });
    texts.push(text);
  }
  const text = texts.join('\n');
  if (!positions.length || Array.from(text).length > 20000)
    throw new Error('选区为空或超过 20,000 字符；没有保存或截断，请缩小选区。');
  return {
    text,
    position: {
      ...positions[0],
      ...(positions.length > 1 ? { additionalPages: positions.slice(1) } : {}),
    },
  };
}

/** One browser gesture, split only where provenance changes; capture is all-or-nothing. */
export function readPdfSelectionParts(
  selection: TextSelection,
  pages: SelectablePdfPage[],
  machineLayout: MachineTextLayout | null,
): SelectionExcerpt[] {
  if (selection.rangeCount !== 1 || selection.isCollapsed) throw new Error('请选择 PDF 文字。');
  const range = selection.getRangeAt(0);
  const first = selectedPage(range.startContainer, pages);
  const last = selectedPage(range.endContainer, pages);
  if (last.pageNumber < first.pageNumber) throw new Error('选区页面顺序无效，请重新选择。');
  const groups: SelectablePdfPage[][] = [];
  for (let number = first.pageNumber; number <= last.pageNumber; number++) {
    const page = pages.find((item) => item.pageNumber === number);
    if (!page?.ready || page.renderError || !selectionLayer(page))
      throw new Error(`第 ${number} 页文字尚未载入；没有保存或截断，请等待后重新选择。`);
    if (
      page.kind === 'machine' &&
      (!machineLayout || page.machinePage !== machineLayout.pages[number - 1])
    )
      throw new Error('机器文字版本已变化，请重新选择。');
    const group = groups.at(-1);
    if (group?.[0].kind === page.kind) group.push(page);
    else groups.push([page]);
  }
  const parts = groups.map((group) => {
    const part = range.cloneRange();
    if (group[0] !== first) part.setStart(selectionLayer(group[0])!, 0);
    const endPage = group.at(-1)!;
    if (endPage !== last) {
      const layer = selectionLayer(endPage)!;
      part.setEnd(layer, layer.childNodes.length);
    }
    return readPdfSelection(
      { rangeCount: 1, isCollapsed: false, getRangeAt: () => part },
      group,
      machineLayout,
    );
  });
  if (Array.from(parts.map((part) => part.text).join('\n')).length > 20000)
    throw new Error('选区超过 20,000 字符；没有保存或截断，请缩小选区。');
  if (
    parts.reduce((count, part) => count + (part.xuntu_text_source?.segments.length || 0), 0) > 200
  )
    throw new Error('选区超过 200 个机器文字片段；没有保存或截断，请缩小选区。');
  return parts;
}
