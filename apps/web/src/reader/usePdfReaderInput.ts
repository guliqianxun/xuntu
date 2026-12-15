import { useEffect, useRef, useState, type RefObject } from 'react';
import type { PdfPageInteraction } from './ContinuousPdfPages';
import type { InkTool } from './PdfInkLayer';
import type { SelectablePdfPage } from './pdf-selection';

/** True while Alt is held outside a form field: a temporary area-selection modifier. */
export function useAltKeyHeld(active: boolean) {
  const [altAreaHeld, setAltAreaHeld] = useState(false);
  useEffect(() => {
    if (!active) {
      setAltAreaHeld(false);
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Alt' && !event.repeat) {
        const target = event.target as HTMLElement | null;
        if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
        setAltAreaHeld(true);
      }
    };
    const release = () => setAltAreaHeld(false);
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.key === 'Alt') release();
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', release);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', release);
    };
  }, [active]);
  return altAreaHeld;
}

type TouchSelectionHandler = {
  captureSelection: (interaction: PdfPageInteraction) => void;
  areaMode: boolean;
  inkOpen: boolean;
  inkTool: InkTool;
};

/**
 * Touch devices raise no mouseup after a long-press selection, so a settled
 * `selectionchange` inside the pane is forwarded to the reader's capture handler.
 */
export function useTouchSelectionCapture(
  handler: TouchSelectionHandler,
  capturedSelection: RefObject<Pick<
    Range,
    'startContainer' | 'startOffset' | 'endContainer' | 'endOffset'
  > | null>,
  pane: RefObject<HTMLDivElement | null>,
  selectionPageRegistry: { current: Map<number, SelectablePdfPage> },
) {
  const touchSelectionHandlerRef = useRef(handler);
  touchSelectionHandlerRef.current = handler;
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
          captureSelection: runCapture,
          areaMode: area,
          inkOpen: inkActive,
          inkTool: tool,
        } = touchSelectionHandlerRef.current;
        if (area || (inkActive && tool !== 'select')) return;
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed || sel.rangeCount === 0) return;
        const range = sel.getRangeAt(0);
        const prev = capturedSelection.current;
        if (
          prev &&
          prev.startContainer === range.startContainer &&
          prev.startOffset === range.startOffset &&
          prev.endContainer === range.endContainer &&
          prev.endOffset === range.endOffset
        ) {
          return;
        }
        if (!pane.current?.contains(sel.anchorNode) || !pane.current?.contains(sel.focusNode)) {
          return;
        }
        const pages = [...selectionPageRegistry.current.values()];
        const anchorPage = pages.find((item) => item.element.contains(sel.anchorNode));
        if (!anchorPage) return;
        runCapture({
          pageNumber: anchorPage.pageNumber,
          element: anchorPage.element,
          viewport: anchorPage.viewport,
          pages,
        });
      }, 180);
    };
    document.addEventListener('selectionchange', onSelectionChange);
    return () => {
      if (timer !== null) window.clearTimeout(timer);
      document.removeEventListener('selectionchange', onSelectionChange);
    };
  }, [selectionPageRegistry, capturedSelection, pane]);
}
