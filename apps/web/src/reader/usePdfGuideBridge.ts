import { useState } from 'react';
import {
  isSynthesisTab,
  sourcesFromSelection,
  type ReadingSource,
  type ReadingTab,
} from '../guide/reading-guide';
import type { MachineTextLayout } from './machine-text-selection';
import type { NativeAnnotation, SelectionExcerpt } from './paper-reader-state';
import { readPdfSelectionParts, type SelectablePdfPage } from './pdf-selection';

/** Everything the PDF pane hands to the reading guide: selections, annotations and sources. */
export function usePdfGuideBridge({
  excerpt,
  setExcerpt,
  selectionPageRegistry,
  machineLayout,
  readingTab,
  setReadingTab,
  setNotesOpen,
  setMessage,
  setAnnotationError,
}: {
  excerpt: SelectionExcerpt[] | null;
  setExcerpt: (value: SelectionExcerpt[] | null) => void;
  selectionPageRegistry: { current: Map<number, SelectablePdfPage> };
  machineLayout: MachineTextLayout | null;
  readingTab: ReadingTab;
  setReadingTab: (tab: ReadingTab) => void;
  setNotesOpen: (open: boolean) => void;
  setMessage: (message: string) => void;
  setAnnotationError: (message: string) => void;
}) {
  const [guideSelection, setGuideSelection] = useState<{
    id: string;
    parts: SelectionExcerpt[];
    autoCreateClaim?: boolean;
  } | null>(null);
  const [incomingAnnotationClaim, setIncomingAnnotationClaim] = useState<{
    id: string;
    annotation: NativeAnnotation;
  } | null>(null);
  const [incomingInboxCapture, setIncomingInboxCapture] = useState<{
    id: string;
    source: ReadingSource;
    title?: string;
    body?: string;
  } | null>(null);
  const [incomingMaterialSource, setIncomingMaterialSource] = useState<{
    id: string;
    source: ReadingSource;
    autoCreateClaim?: boolean;
  } | null>(null);

  function captureReadingSelection() {
    if (!excerpt) return;
    try {
      const selection = window.getSelection();
      if (
        !selection ||
        JSON.stringify(
          readPdfSelectionParts(
            selection,
            Array.from(selectionPageRegistry.current.values()),
            machineLayout,
          ),
        ) !== JSON.stringify(excerpt)
      )
        throw new Error('选区或文字版本已变化，请重新选择。');
      setGuideSelection({ id: crypto.randomUUID(), parts: structuredClone(excerpt) });
      setNotesOpen(true);
      setExcerpt(null);
      selection.removeAllRanges();
      setMessage('已保留原文选区。请在右侧选择要关联的字段，或添加原文节点。');
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  function sendSelectionToSynthesis(autoCreateClaim = false) {
    if (!excerpt) return;
    if (!autoCreateClaim) {
      captureReadingSelection();
      if (!isSynthesisTab(readingTab)) {
        setReadingTab('framework');
      }
      return;
    }
    try {
      const selection = window.getSelection();
      if (
        !selection ||
        JSON.stringify(
          readPdfSelectionParts(
            selection,
            Array.from(selectionPageRegistry.current.values()),
            machineLayout,
          ),
        ) !== JSON.stringify(excerpt)
      )
        throw new Error('选区或文字版本已变化，请重新选择。');
      setGuideSelection({
        id: crypto.randomUUID(),
        parts: structuredClone(excerpt),
        autoCreateClaim: true,
      });
      setNotesOpen(true);
      setReadingTab('details');
      setExcerpt(null);
      selection.removeAllRanges();
      setMessage('已根据选区创建新论点并展开梳理面板。');
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  function captureSelectionToInbox() {
    if (!excerpt?.length) return;
    const srcs = sourcesFromSelection(excerpt);
    if (!srcs.length) return;
    setIncomingInboxCapture({
      id: crypto.randomUUID(),
      source: srcs[0],
      body: excerpt.map((part) => part.text).join('\n'),
    });
    setExcerpt(null);
    window.getSelection()?.removeAllRanges();
    setMessage('已收入 L0 原子收件箱（可在「梳理 → 框架」查看或升格）。');
  }

  function captureToInbox(
    source: ReadingSource,
    title: string | undefined,
    body: string | undefined,
    notice: string,
  ) {
    setIncomingInboxCapture({ id: crypto.randomUUID(), source, title, body });
    setMessage(notice);
  }

  function sendSourceToGuide(source: ReadingSource, openNotes: boolean) {
    setGuideSelection(null);
    setIncomingMaterialSource({ id: crypto.randomUUID(), source, autoCreateClaim: false });
    if (openNotes) setNotesOpen(true);
    setReadingTab('framework');
  }

  function promoteAnnotationToClaim(annotation: NativeAnnotation) {
    setIncomingAnnotationClaim({
      id: crypto.randomUUID(),
      annotation: structuredClone(annotation),
    });
    setReadingTab('details');
  }

  return {
    guideSelection,
    incomingAnnotationClaim,
    incomingInboxCapture,
    incomingMaterialSource,
    sendSelectionToSynthesis,
    captureSelectionToInbox,
    captureToInbox,
    sendSourceToGuide,
    promoteAnnotationToClaim,
  };
}
