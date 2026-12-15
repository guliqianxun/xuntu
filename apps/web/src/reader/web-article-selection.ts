import type { ReadingSource } from '../guide/reading-guide';

export type WebContextMenuModel =
  | { kind: 'selection'; point: { x: number; y: number } }
  | { kind: 'annotation'; point: { x: number; y: number }; highlightId: string };

export type WebSelectionDraft = {
  blockId: string;
  start: number;
  end: number;
  fullText: string;
  quote: string;
  kind: ReadingSource['kind'];
  lineRange?: [number, number];
  placement?: { left: number; top: number };
};

function isIgnoredSelectionNode(node: Node): boolean {
  const el = node instanceof Element ? node : node.parentElement;
  return Boolean(el?.closest('[data-web-selection-ignore="true"]'));
}

export function computeDomOffsets(
  container: HTMLElement,
  range: Range,
): { start: number; end: number; selectedText: string } | null {
  if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) {
    return null;
  }
  if (isIgnoredSelectionNode(range.startContainer) && isIgnoredSelectionNode(range.endContainer)) {
    return null;
  }
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let start = 0;
  let selectedText = '';
  let node = walker.nextNode();
  while (node) {
    if (!isIgnoredSelectionNode(node)) {
      const text = node.textContent || '';
      const len = text.length;
      if (node === range.startContainer && node === range.endContainer) {
        start += range.startOffset;
        selectedText += text.slice(range.startOffset, range.endOffset);
      } else if (node === range.startContainer) {
        start += range.startOffset;
        selectedText += text.slice(range.startOffset);
      } else if (node === range.endContainer) {
        selectedText += text.slice(0, range.endOffset);
      } else if (len > 0) {
        const c0 = range.comparePoint(node, 0);
        const c1 = range.comparePoint(node, len);
        if (c1 === -1) {
          start += len;
        } else if (c0 === 0 && c1 === 0) {
          selectedText += text;
        } else if (c0 === 1) {
          break;
        }
      }
    }
    node = walker.nextNode();
  }
  if (!selectedText.trim()) return null;
  return { start, end: start + selectedText.length, selectedText };
}
