import { useCallback, useEffect, useRef, useState } from 'react';
import type { ReadingSource } from '../guide/reading-guide';
import type { InkTool } from './PdfInkLayer';
import {
  computeDomOffsets,
  type WebContextMenuModel,
  type WebSelectionDraft,
} from './web-article-selection';
import {
  blockPlainText,
  resolveBlockSelectionOffsets,
  type WebBlock,
  type WebHighlight,
  type WebSnapshot,
} from './web-article-state';

/**
 * Selection capture for the web reader: DOM text selections (mouse and coarse-pointer),
 * code-line ranges, whole-block anchors and the context-menu model. Keyboard shortcuts are
 * dispatched centrally by `ReaderShell` (#73 Phase 2).
 */
export function useWebSelection({
  snapshot,
  highlights,
  inkOpen,
  inkTool,
  scrollRef,
  blockElsRef,
  onSelectHighlight,
}: {
  snapshot: WebSnapshot | null;
  highlights: WebHighlight[];
  inkOpen: boolean;
  inkTool: InkTool;
  scrollRef: { current: HTMLDivElement | null };
  blockElsRef: { current: Map<string, HTMLElement> };
  onSelectHighlight: (id: string) => void;
}) {
  const [selection, setSelection] = useState<WebSelectionDraft | null>(null);
  const [contextMenu, setContextMenu] = useState<WebContextMenuModel | null>(null);
  const [codeLineAnchor, setCodeLineAnchor] = useState<{ blockId: string; line: number } | null>(
    null,
  );

  const clearSelection = useCallback(() => {
    setSelection(null);
    setContextMenu(null);
    setCodeLineAnchor(null);
  }, []);

  const computePopoverPlacement = useCallback(
    (rect: DOMRect | null): { left: number; top: number } | undefined => {
      const bounds = scrollRef.current?.getBoundingClientRect();
      if (!bounds || !rect) return undefined;
      // Half of the popover's max width: with a translation in it, it is that wide.
      const half = Math.min(230, Math.max(105, Math.floor((bounds.width - 16) / 2)));
      const left = Math.max(
        half,
        Math.min(Math.max(half, bounds.width - half), rect.left + rect.width / 2 - bounds.left),
      );
      const preferredTop = rect.top - bounds.top - 58;
      const top =
        preferredTop >= 12
          ? preferredTop
          : Math.min(bounds.height - 64, rect.bottom - bounds.top + 8);
      return { left, top: Math.max(12, top) };
    },
    [scrollRef],
  );

  function extractSelectionDraftFromDom(): WebSelectionDraft | null {
    if (!snapshot) return null;
    const domSel = window.getSelection();
    if (!domSel || domSel.isCollapsed || domSel.rangeCount === 0) return null;
    const range = domSel.getRangeAt(0);
    const startEl =
      range.startContainer instanceof Element
        ? range.startContainer
        : range.startContainer.parentElement;
    const blockEl = startEl?.closest<HTMLElement>('[data-web-text-block]');
    if (!blockEl) return null;
    const blockId = blockEl.getAttribute('data-web-text-block');
    if (!blockId) return null;
    const block = snapshot.blocks.find((b) => b.block_id === blockId);
    if (!block) return null;
    const fullText = blockPlainText(block);
    const domOffsets = computeDomOffsets(blockEl, range);
    if (!domOffsets) return null;
    const resolved = resolveBlockSelectionOffsets(fullText, domOffsets, domOffsets.selectedText);
    if (!resolved) return null;
    const kind: ReadingSource['kind'] =
      block.kind === 'math_block'
        ? 'equation'
        : block.kind === 'table'
          ? 'table'
          : block.kind === 'figure'
            ? 'figure'
            : 'text';
    return {
      blockId,
      start: resolved.start,
      end: resolved.end,
      fullText,
      quote: resolved.quote,
      kind,
      placement: computePopoverPlacement(range.getBoundingClientRect()),
    };
  }

  function handleTextMouseUp() {
    if (inkOpen && inkTool !== 'select') return;
    const draft = extractSelectionDraftFromDom();
    if (draft) {
      setContextMenu(null);
      setSelection(draft);
    }
  }

  const webTouchSelectionRef = useRef({
    extractSelectionDraftFromDom,
    inkOpen,
    inkTool,
  });
  webTouchSelectionRef.current = {
    extractSelectionDraftFromDom,
    inkOpen,
    inkTool,
  };
  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia?.('(pointer: coarse)')?.matches) {
      return;
    }
    let timer: number | null = null;
    const onSelectionChange = () => {
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        timer = null;
        const {
          extractSelectionDraftFromDom: extract,
          inkOpen: inkActive,
          inkTool: tool,
        } = webTouchSelectionRef.current;
        if (inkActive && tool !== 'select') return;
        const domSel = window.getSelection();
        if (!domSel || domSel.isCollapsed || domSel.rangeCount === 0) return;
        if (!scrollRef.current?.contains(domSel.anchorNode)) return;
        const draft = extract();
        if (draft) {
          setContextMenu(null);
          setSelection(draft);
        }
      }, 150);
    };
    document.addEventListener('selectionchange', onSelectionChange);
    return () => {
      if (timer !== null) window.clearTimeout(timer);
      document.removeEventListener('selectionchange', onSelectionChange);
    };
  }, [scrollRef]);

  function handleContextMenu(event: React.MouseEvent<HTMLDivElement>) {
    if (inkOpen && inkTool !== 'select') return;
    const target = event.target as HTMLElement | null;
    const markEl = target?.closest<HTMLElement>('[data-web-hl-id]');
    const hlId = markEl?.getAttribute('data-web-hl-id');
    if (hlId && highlights.some((item) => item.id === hlId)) {
      event.preventDefault();
      onSelectHighlight(hlId);
      setContextMenu({
        kind: 'annotation',
        point: { x: event.clientX, y: event.clientY },
        highlightId: hlId,
      });
      return;
    }

    const activeDraft = selection || extractSelectionDraftFromDom();
    if (activeDraft) {
      event.preventDefault();
      if (!selection) setSelection(activeDraft);
      setContextMenu({
        kind: 'selection',
        point: { x: event.clientX, y: event.clientY },
      });
    }
  }

  const handleCodeLineClick = useCallback(
    (block: Extract<WebBlock, { kind: 'code_block' }>, lineNo: number) => {
      if (inkOpen && inkTool !== 'select') return;
      let startLine = lineNo;
      let endLine = lineNo;
      if (codeLineAnchor && codeLineAnchor.blockId === block.block_id) {
        startLine = Math.min(codeLineAnchor.line, lineNo);
        endLine = Math.max(codeLineAnchor.line, lineNo);
        setCodeLineAnchor(null);
      } else {
        setCodeLineAnchor({ blockId: block.block_id, line: lineNo });
      }
      const fullText = block.code;
      let charStart = 0;
      for (let idx = 0; idx < startLine - 1; idx += 1) {
        charStart += block.lines[idx].length + 1;
      }
      let charEnd = charStart;
      for (let idx = startLine - 1; idx < endLine; idx += 1) {
        charEnd += block.lines[idx].length + (idx < endLine - 1 ? 1 : 0);
      }
      const blockRect = blockElsRef.current.get(block.block_id)?.getBoundingClientRect() || null;
      setContextMenu(null);
      setSelection({
        blockId: block.block_id,
        start: charStart,
        end: charEnd,
        fullText,
        quote: fullText.slice(charStart, charEnd),
        kind: 'text',
        lineRange: [startLine, endLine],
        placement: computePopoverPlacement(blockRect),
      });
    },
    [inkOpen, inkTool, codeLineAnchor, blockElsRef, computePopoverPlacement],
  );

  const selectBlockAnchor = useCallback(
    (
      block: Extract<WebBlock, { kind: 'math_block' | 'table' | 'figure' }>,
      kind: 'equation' | 'table' | 'figure',
    ) => {
      const fullText = blockPlainText(block);
      const blockRect = blockElsRef.current.get(block.block_id)?.getBoundingClientRect() || null;
      setContextMenu(null);
      setSelection({
        blockId: block.block_id,
        start: 0,
        end: fullText.length,
        fullText,
        quote: fullText || block.block_id,
        kind,
        placement: computePopoverPlacement(blockRect),
      });
    },
    [blockElsRef, computePopoverPlacement],
  );

  return {
    selection,
    setSelection,
    contextMenu,
    setContextMenu,
    codeLineAnchor,
    setCodeLineAnchor,
    clearSelection,
    handleTextMouseUp,
    handleContextMenu,
    handleCodeLineClick,
    selectBlockAnchor,
  };
}
