import type { ReadingTab } from '../guide/reading-guide';
import type { NoteGraphAnchor, NoteGraphStatus } from '../knowledge/note-graph.js';
import {
  addAreaAnnotation,
  replaceHighlightSelection,
  updateAreaAnnotationRect,
  updateHighlight,
  removeHighlight,
  type HighlightPatch,
} from './highlight-editor-state';
import type { MachineTextLayout } from './machine-text-selection';
import { addHighlights, type PdfRect, type SelectionExcerpt } from './paper-reader-state';
import { readPdfSelectionParts, type SelectablePdfPage } from './pdf-selection';
import type { AnnotationWorkspace } from './useAnnotationWorkspace';

/**
 * Every edit of the annotation document made from the reader: each one checks that no save,
 * note operation or conflict is in progress, replaces the draft, then saves.
 */
export function pdfAnnotationCommands(
  {
    workspaceRef,
    replaceWorkspace,
    saveAnnotations,
    busy,
    pendingSave,
    conflict,
    setAnnotationError,
  }: AnnotationWorkspace,
  {
    noteStatus,
    excerpt,
    setExcerpt,
    selectionPageRegistry,
    machineLayout,
    setSelectedId,
    setHistorical,
    setNotesOpen,
    setReadingTab,
    setMessage,
    areaMode,
    altAreaHeld,
    setAreaMode,
  }: {
    noteStatus: NoteGraphStatus;
    excerpt: SelectionExcerpt[] | null;
    setExcerpt: (value: SelectionExcerpt[] | null) => void;
    selectionPageRegistry: { current: Map<number, SelectablePdfPage> };
    machineLayout: MachineTextLayout | null;
    setSelectedId: (id: string | null) => void;
    setHistorical: (anchor: NoteGraphAnchor | null) => void;
    setNotesOpen: (open: boolean) => void;
    setReadingTab: (tab: ReadingTab) => void;
    setMessage: (message: string) => void;
    areaMode: boolean;
    altAreaHeld: boolean;
    setAreaMode: (value: boolean) => void;
  },
) {
  function resizeAreaAnnotation(annotationId: string, nextRect: PdfRect) {
    const current = workspaceRef.current;
    if (!current || busy || pendingSave.current || noteStatus.busy || conflict) return;
    try {
      const document = updateAreaAnnotationRect(
        current.document,
        annotationId,
        nextRect,
        new Date().toISOString(),
      );
      replaceWorkspace({ ...current, document });
      setMessage('已更新框选区域范围。');
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  function updateHighlightRangeById(targetId: string, providedExcerpt?: SelectionExcerpt) {
    const current = workspaceRef.current;
    const nextExcerpt = providedExcerpt ?? (excerpt?.length === 1 ? excerpt[0] : null);
    if (!current || !nextExcerpt || busy || pendingSave.current || noteStatus.busy || conflict)
      return;
    try {
      const selection = window.getSelection();
      if (selection && !selection.isCollapsed) {
        const currentParts = readPdfSelectionParts(
          selection,
          Array.from(selectionPageRegistry.current.values()),
          machineLayout,
        );
        if (
          currentParts.length !== 1 ||
          JSON.stringify(currentParts[0]) !== JSON.stringify(nextExcerpt)
        )
          throw new Error('选区或文字版本已变化，请重新选择后再更新高亮范围。');
      }
      const document = replaceHighlightSelection(
        current.document,
        targetId,
        nextExcerpt,
        new Date().toISOString(),
      );
      replaceWorkspace({ ...current, document });
      setSelectedId(targetId);
      setHistorical(null);
      setExcerpt(null);
      window.getSelection()?.removeAllRanges();
      setMessage('已更新高亮范围；草稿态引用已自动同步，已锁定的证据锚点保持不变。');
      void saveAnnotations().catch(() => {});
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  /** Returns whether a highlight was created, so callers only focus its comment on success. */
  function createHighlight(color: string, openComment = false): boolean {
    const current = workspaceRef.current;
    if (!current || !excerpt || busy || pendingSave.current || noteStatus.busy || conflict)
      return false;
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
        throw new Error('选区或文字版本已变化，请重新选择；没有保存任何标注。');
      const ids: string[] = excerpt.map(() => crypto.randomUUID());
      const now = new Date().toISOString();
      const document = addHighlights(current.document, excerpt, ids, now, color);
      replaceWorkspace({ ...current, document });
      setSelectedId(ids[0]);
      setHistorical(null);
      if (openComment) {
        setNotesOpen(true);
        setReadingTab('annotations');
      }
      setExcerpt(null);
      window.getSelection()?.removeAllRanges();
      setMessage(
        excerpt.length > 1
          ? `已按阅读顺序创建 ${excerpt.length} 条标注，正在一次保存；各条可分别编辑、删除，当前选中第一条。`
          : '已创建高亮，正在保存。',
      );
      void saveAnnotations().catch(() => {});
      return true;
    } catch (error) {
      setAnnotationError((error as Error).message);
      return false;
    }
  }

  function createArea(pageNumber: number, rect: PdfRect) {
    const current = workspaceRef.current;
    if (
      !current ||
      (!areaMode && !altAreaHeld) ||
      busy ||
      pendingSave.current ||
      noteStatus.busy ||
      conflict
    )
      return;
    try {
      const id = crypto.randomUUID();
      replaceWorkspace({
        ...current,
        document: addAreaAnnotation(
          current.document,
          pageNumber - 1,
          rect,
          id,
          new Date().toISOString(),
        ),
      });
      setSelectedId(id);
      setHistorical(null);
      setExcerpt(null);
      setAreaMode(false);
      window.getSelection()?.removeAllRanges();
      setMessage('已框选原文区域，正在保存；未生成文字摘录。点击区域可写批注或关联笔记。');
      void saveAnnotations().catch(() => {});
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  function editHighlight(id: string, patch: HighlightPatch) {
    const current = workspaceRef.current;
    if (!current || busy || pendingSave.current || noteStatus.busy || conflict) return;
    try {
      const document = updateHighlight(current.document, id, patch, new Date().toISOString());
      if (document === current.document) return;
      replaceWorkspace({ ...current, document });
      if (patch.color !== undefined) void saveAnnotations().catch(() => {});
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  function deleteHighlight(id: string) {
    const current = workspaceRef.current;
    if (!current || busy || pendingSave.current || noteStatus.busy || conflict) return;
    try {
      replaceWorkspace({ ...current, document: removeHighlight(current.document, id) });
      setSelectedId(null);
      void saveAnnotations().catch(() => {});
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  return {
    createHighlight,
    createArea,
    editHighlight,
    deleteHighlight,
    resizeAreaAnnotation,
    updateHighlightRangeById,
  };
}
