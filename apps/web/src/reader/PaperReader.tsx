import type { TextLayerMode } from './automatic-text-layer';
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { PdfTextSearch } from './PdfTextSearch';
import { copyTextToClipboard } from '../app/clipboard';
import { track } from '../app/usage';
import { ReaderIcon } from './ReaderIcon';
import {
  ReaderShell,
  closeSidebarOnNarrow,
  focusReaderPane,
  useReaderMessage,
} from './ReaderShell';
import { ReadingGuide } from '../guide/ReadingGuide';
import { ObjectStreamPanel } from '../guide/ObjectStreamPanel';
import { InfiniteObjectCanvas } from '../guide/InfiniteObjectCanvas';
import { sourceFromAnnotation, type ReadingSource } from '../guide/reading-guide';
import { PdfOutlinePanel } from './PdfOutlinePanel';
import { DocumentMaterialsPanel } from './DocumentMaterialsPanel';
import {
  keptMaterialId,
  suggestNextMaterialLabel,
  type DocumentMaterialItem,
} from './document-materials';
import { PdfMaterialBoxEditor } from './PdfMaterialBoxEditor';
import { usePdfMaterialCapture } from './usePdfMaterialCapture';
import { useAnnotationWorkspace } from './useAnnotationWorkspace';
import { useMachineTextLayout } from './useMachineTextLayout';
import { usePdfGuideBridge } from './usePdfGuideBridge';
import { pdfAnnotationCommands } from './pdf-annotation-commands';
import { useAltKeyHeld, useTouchSelectionCapture } from './usePdfReaderInput';
import {
  PdfToolsMenu,
  ReaderPageControls,
  ReaderSidebarButton,
  ReaderToolbar,
  ReaderViewSwitcher,
  inkToggle,
  pdfZoomOptions,
  type ReaderViewMode,
} from './PaperReaderToolbar';
import { PdfNoteBox, PdfSelectionPill, SelectionExcerptCard } from './PaperReaderSelection';
import { GLOSS_COLOR, GlossCard, PillGloss } from './SelectionGloss';
import { searchPdfText } from './pdf-text-search';
import { useSelectionGloss } from './useSelectionGloss';
import {
  AnnotationConflictPanel,
  AnnotationFilterBar,
  AnnotationSynthesisBridge,
  PdfPageMarks,
  filterAnnotations,
} from './PaperReaderAnnotations';
import { ParsedDocumentView } from './ParsedDocumentView';
import { PdfAreaHandles } from './PdfAreaHandles';
import type { CompanionHtmlInfo } from '../library/library-state';

const FigureEditorDialog = lazy(() =>
  import('./FigureEditorDialog').then((mod) => ({ default: mod.FigureEditorDialog })),
);
import { readPdfSelectionParts, type SelectablePdfPage } from './pdf-selection';
import { goTo, settleHere, type ReadingPlace } from './reading-place';
import { useReadingPlace } from './useReadingPlace';
import { useReadingProgress } from './useReadingProgress';
import {
  InkUnreadNotice,
  PdfInkPageOverlay,
  PdfInkToolbar,
  useReaderInk,
  type InkSurface,
} from './PdfInkLayer';
import { positionPages } from './pdf-positions.mjs';
import { HighlightEditor } from './HighlightEditor';
import { useReaderSidebar } from './useReaderSidebar';
import { CitationHover } from './CitationHover';
import { ConversationMentions, KeptConversations } from '../agent/KeptConversations';
import { useKeptConversations } from '../agent/kept-conversations';
import { AnnotationSidebarList } from './AnnotationSidebarList';
import { AnnotationHitPicker, useAnnotationHitPicker } from './AnnotationHitPicker';
import { annotationsAtPoint, annotationHitIdentity } from './annotation-hit-state';
import { PdfContextMenu } from './PdfContextMenu';
import { resolveRangeUpdateTarget, type PdfContextMenuModel } from './pdf-context-menu-state';
import { HIGHLIGHT_COLORS, annotationEditPolicy, updateHighlight } from './highlight-editor-state';
import { Document, pdfjs } from 'react-pdf';
import { ContinuousPdfPages, type PdfPageInteraction } from './ContinuousPdfPages';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { resolveAnchorNavigation } from './pdf-anchor-policy.mjs';
import {
  addHighlights,
  annotationDraftNeedsProtection,
  viewportRect,
  type FixedAnchor,
  type NativeAnnotation,
  type PdfRect,
  type SelectionExcerpt,
} from './paper-reader-state';
import 'react-pdf/dist/Page/TextLayer.css';
import 'react-pdf/dist/Page/AnnotationLayer.css';
import { useCritique, type ProblemSeverity } from '../critique/critique';
import { CritiquePanel } from '../critique/CritiquePanel';
import { useReview, type ReviewCandidate } from '../critique/review';
import { askSendToCanvas } from '../app/SendToCanvas';
import './paper-reader.css';
import '../guide/reading-guide.css';
import '../guide/object-canvas.css';

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url,
).toString();

/** The size the note box is given in paper-reader.css, to keep it inside the page area. */
const NOTE_BOX = { width: 380, height: 112 };

type Props = {
  defaultTextLayerMode?: TextLayerMode;
  paperId: string;
  title?: string;
  sourceSha256: string;
  pageCount: number;
  active: boolean;
  machineTextVersion?: string | null;
  companionHtml?: CompanionHtmlInfo | null;
  canSyncCompanionHtml?: boolean;
  syncingCompanionHtml?: boolean;
  onSyncCompanionHtml?: () => void;
  onJumpToCompanionBlock?: (blockId: string) => void;
  onOpenPaper?: (paperId: string, place?: ReadingPlace) => void;
  onNavigationBlockedChange?: (blocked: boolean) => void;
  immersive?: boolean;
  onToggleImmersive?: () => void;
};

export function PaperReader(props: Props) {
  return <PaperReaderDocument key={`${props.paperId}:${props.sourceSha256}`} {...props} />;
}

function PaperReaderDocument({
  defaultTextLayerMode = 'auto',
  paperId,
  title = '文档阅读记录',
  sourceSha256,
  pageCount,
  active,
  machineTextVersion,
  companionHtml,
  canSyncCompanionHtml = false,
  syncingCompanionHtml = false,
  onSyncCompanionHtml,
  onJumpToCompanionBlock,
  onOpenPaper,
  onNavigationBlockedChange,
  immersive = false,
  onToggleImmersive,
}: Props) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [excerpt, setExcerpt] = useState<SelectionExcerpt[] | null>(null);
  const excerptQuote = excerpt?.map((part) => part.text).join(' ') ?? null;
  const capturedSelection = useRef<Pick<
    Range,
    'startContainer' | 'startOffset' | 'endContainer' | 'endOffset'
  > | null>(null);
  const {
    page,
    setPage,
    navigation,
    navigate,
    here,
    zoom,
    setZoom,
    placed,
    onReadingPosition,
    progressNotice,
  } = useReadingProgress({ paperId, sourceSha256, pageCount }, active);
  const [selectionPlacement, setSelectionPlacement] = useState<{
    left: number;
    top: number;
  } | null>(null);
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const { notesOpen, setNotesOpen, readingTab, setReadingTab } = useReaderSidebar();
  const [contextMenu, setContextMenu] = useState<PdfContextMenuModel | null>(null);
  const [markFilter, setMarkFilter] = useState<string>('all');
  const { critique, error: critiqueError, mark, focusRequest } = useCritique(paperId);
  const review = useReview(paperId);
  const kept = useKeptConversations(paperId);
  const problemMarks = useMemo(
    () =>
      new Map<string, ProblemSeverity>(
        (critique?.problems ?? []).map((problem) => [problem.highlight_id, problem.severity]),
      ),
    [critique],
  );
  const [guideBlocked, setGuideBlocked] = useState(false);
  const commentInput = useRef<HTMLTextAreaElement>(null);
  const [focusComment, setFocusComment] = useState(false);
  const [note, setNote] = useState<{
    id: string;
    placement: { left: number; top: number } | null;
  } | null>(null);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- runs after every render until the pending focus lands; it clears its own flag, so it settles
  useLayoutEffect(() => {
    if (focusComment && notesOpen && commentInput.current) {
      commentInput.current.focus();
      setFocusComment(false);
    }
  });
  const [areaMode, setAreaMode] = useState(false);
  const altAreaHeld = useAltKeyHeld(active);
  const [message, setMessage] = useReaderMessage();
  const [machineNoticeDismissed, setMachineNoticeDismissed] = useState(false);
  const [historical, setHistorical] = useState<FixedAnchor | null>(null);
  const {
    figureEditor,
    setFigureEditor,
    materialFocus,
    setMaterialFocus,
    materialCapture,
    refiningMaterialId,
    incomingCanvasMaterial,
    incomingCustomMaterial,
    incomingMaterialPatch,
    pdfMaterials,
    pdfMaterialsLoading,
    pdfParsedMaterialCount,
    pdfHeuristicMaterialCount,
    mergedPdfMaterials,
    materialsSourceMode,
    handleMaterialsSourceChange,
    handleJumpPdfMaterial,
    openPdfRegionEditor,
    openMaterialImage,
    startMaterialCapture,
    cancelMaterialCapture,
    startPdfReboxForItem,
    runMaterialAiRefine,
    captureMaterialArea,
    reboxEditorHandlers,
  } = usePdfMaterialCapture({
    paperId,
    pdf,
    machineTextVersion,
    notesOpen,
    readingTab,
    setReadingTab,
    setNotesOpen,
    setSelectedId,
    setHistorical,
    setExcerpt,
    setAreaMode,
    setMessage,
    changePage,
  });
  const [textLayerMode, setTextLayerMode] = useState<TextLayerMode>(defaultTextLayerMode);
  const machineEnabled = textLayerMode !== 'native';
  const hasCanonicalParse = Boolean(
    machineTextVersion &&
    (machineTextVersion.startsWith('ready:local_vlm:') ||
      machineTextVersion.startsWith('ready:metrail:')),
  );
  const [readerViewMode, setReaderViewMode] = useState<ReaderViewMode>('pdf');
  const { machineLayout, machineError, machineLoading } = useMachineTextLayout({
    machineEnabled,
    paperId,
    sourceSha256,
    pageCount,
    machineTextVersion,
  });
  const [width, setWidth] = useState(600);
  const ink = useReaderInk({
    paperId,
    onOpen: () => {
      setAreaMode(false);
      cancelMaterialCapture();
      setExcerpt(null);
      window.getSelection()?.removeAllRanges();
    },
  });
  const currentPdfInkSurface: InkSurface = { kind: 'pdf_page', page };
  const applyZoom = useCallback(
    (next: number) => {
      setExcerpt(null);
      setZoom(next);
    },
    [setZoom],
  );
  const textLayerRendered = useCallback(() => {}, []);
  const [pdfError, setPdfError] = useState('');
  const store = useAnnotationWorkspace(paperId, sourceSha256, setMessage);
  const {
    workspace,
    workspaceRef,
    busy,
    pendingSave,
    conflict,
    latest,
    choices,
    setChoices,
    comparison,
    dirty,
    annotationError,
    setAnnotationError,
    storageError,
    downloadedDraft,
    saveAnnotations,
    readLatest,
    downloadDraft,
    confirmMerge,
  } = store;
  const selectionRequest = useRef(0);
  useEffect(
    () => () => {
      selectionRequest.current++;
    },
    [],
  );
  const pane = useRef<HTMLDivElement>(null);
  const pageElement = useRef<HTMLDivElement>(null);
  const baseWidth = !notesOpen ? Math.min(width, 980) : width;
  const renderedWidth = Math.round(baseWidth * zoom);
  // Preview geometry and manual selection share the same rendered-page registry.
  // Replacing its identity prevents old pages surviving PDF, mode or layout changes.
  const selectionPageRegistry = useMemo(
    () => ({ current: new Map<number, SelectablePdfPage>() }),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the dependency list replaces the registry when the PDF, mode or layout changes (see comment above)
    [paperId, sourceSha256, machineTextVersion, renderedWidth, textLayerMode],
  );
  const { incomingAnnotationClaim, incomingSource, sendSourceToGuide, claimFromAnnotations } =
    usePdfGuideBridge({ setReadingTab, setNotesOpen });
  const navigationBlocked =
    busy ||
    guideBlocked ||
    annotationDraftNeedsProtection(workspace, !!storageError, downloadedDraft);
  const annotations = workspace?.document.annotations || [];
  const visible = useMemo(
    () =>
      (workspace?.document.annotations || []).filter(
        (annotation) =>
          !workspace?.document.entities.some(
            (entity) => entity.annotation_id === annotation.id && entity.decision === 'excluded',
          ),
      ),
    [workspace?.document],
  );
  const hitIdentity = useMemo(() => annotationHitIdentity(visible), [visible]);
  const selected = annotations.find((annotation) => annotation.id === selectedId);
  const selectedPolicy =
    selected && workspace ? annotationEditPolicy(workspace.document, selected.id) : null;
  const canUpdateRange =
    !!selected &&
    ['highlight', 'underline'].includes(selected.type) &&
    !selectedPolicy?.readOnlyReason &&
    excerpt?.length === 1;
  const hitPicker = useAnnotationHitPicker(
    JSON.stringify([
      page,
      navigation.request,
      renderedWidth,
      areaMode,
      textLayerMode,
      machineLayout?.layout_sha256,
      hitIdentity,
    ]),
    active,
    pane,
  );

  // A stored excerpt must never outlive the rendered page/layer that produced its DOM selection.
  useLayoutEffect(() => {
    capturedSelection.current = null;
    setExcerpt(null);
    setSelectionPlacement(null);
    const selection = window.getSelection();
    if (selection && pane.current?.contains(selection.anchorNode)) selection.removeAllRanges();
  }, [
    navigation.request,
    active,
    renderedWidth,
    paperId,
    sourceSha256,
    textLayerMode,
    machineLayout,
  ]);

  useEffect(() => {
    const discardDetachedSelection = () => {
      const selection = window.getSelection();
      const captured = capturedSelection.current;
      const current = selection?.rangeCount === 1 ? selection.getRangeAt(0) : null;
      if (
        captured &&
        (!current ||
          captured.startContainer !== current.startContainer ||
          captured.startOffset !== current.startOffset ||
          captured.endContainer !== current.endContainer ||
          captured.endOffset !== current.endOffset)
      ) {
        capturedSelection.current = null;
        setExcerpt(null);
        setSelectionPlacement(null);
      }
      if (
        !selection ||
        selection.isCollapsed ||
        !pane.current?.contains(selection.anchorNode) ||
        !pane.current?.contains(selection.focusNode)
      ) {
        setExcerpt(null);
        setSelectionPlacement(null);
      }
    };
    document.addEventListener('selectionchange', discardDetachedSelection);
    return () => document.removeEventListener('selectionchange', discardDetachedSelection);
  }, []);

  useEffect(() => {
    if (!pane.current) return;
    const observer = new ResizeObserver((entries) => {
      const rawWidth = entries[0].contentRect.width;
      if (rawWidth > 0) setWidth(Math.max(180, rawWidth - (rawWidth <= 540 ? 4 : 24)));
    });
    observer.observe(pane.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const element = pane.current;
    const movePalette = () => setSelectionPlacement(null);
    element?.addEventListener('scroll', movePalette, { passive: true });
    return () => element?.removeEventListener('scroll', movePalette);
  }, []);
  useEffect(() => setSelectionPlacement(null), [renderedWidth]);

  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (dirty || navigationBlocked) event.preventDefault();
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty, navigationBlocked]);

  async function selectAnnotation(id: string | null, origin: 'sidebar' | 'pdf' = 'sidebar') {
    if (conflict || (busy && !pendingSave.current)) return;
    const request = ++selectionRequest.current;
    try {
      await saveAnnotations();
      if (request !== selectionRequest.current) return;
      const current = workspaceRef.current?.document;
      const target = id === null ? null : current?.annotations.find((item) => item.id === id);
      if (
        id !== null &&
        (!target ||
          !['highlight', 'underline', 'image'].includes(target.type) ||
          current?.entities.some(
            (entity) => entity.annotation_id === id && entity.decision === 'excluded',
          ))
      ) {
        setAnnotationError('这条标注已删除或排除，请重新选择。');
        return;
      }
      setSelectedId(id);
      setHistorical(null);
      if (target && origin === 'sidebar') changePage(target.position.pageIndex + 1);
      // Selecting on the page leaves the sidebar as it is: the right-click menu edits in place.
      if (target && origin === 'pdf') {
        setMessage(
          target.type === 'image'
            ? '已选中原文区域；未生成文字摘录，右键可写批注或关联到框架。'
            : '已选中原文高亮；右键可改颜色、写批注或关联到框架。',
        );
      }
    } catch (error) {
      if (request === selectionRequest.current) setAnnotationError((error as Error).message);
    }
  }

  const backTo = useReadingPlace({
    paperId,
    title,
    pane,
    resumes: true,
    here: () => here.current,
    go: (place) => {
      if (!('page' in place)) return false;
      setExcerpt(null);
      navigate(place.page, place.fraction);
      return true;
    },
    where: (place) => ('page' in place ? `第 ${place.page} 页` : ''),
  });

  /** Every jump in the document goes through here, so every jump can be taken back. */
  function changePage(next: number, fraction = 0) {
    goTo(paperId, { page: Math.max(1, Math.min(pageCount, next)), fraction });
  }

  /** The toolbar's page arrows turn pages, which is reading on; a page number further off is a jump. */
  function turnPage(next: number) {
    if (Math.abs(next - page) > 1) return changePage(next);
    settleHere();
    setExcerpt(null);
    navigate(next);
  }

  /** Go to a cited passage. Returns why it cannot be shown, or nothing. */
  function navigateAnchor(anchor: FixedAnchor | null | undefined): string {
    const target = resolveAnchorNavigation(
      anchor,
      workspaceRef.current?.document.annotations || [],
      sourceSha256,
    );
    if (target.kind === 'unavailable') return target.message;
    const current =
      target.kind === 'current'
        ? workspaceRef.current?.document.annotations.find(
            (annotation) => annotation.id === target.location.annotationID,
          )
        : null;
    const pageIndex = current?.position.pageIndex ?? anchor?.position?.pageIndex;
    if (pageIndex === undefined || pageIndex >= pageCount)
      return '固定出处页码超出当前 PDF，请核对原始版本。';
    changePage(pageIndex + 1);
    setSelectedId(current?.id || null);
    setHistorical(current ? null : anchor || null);
    const text = current
      ? '已定位保存的 PDF 出处。'
      : anchor?.position?.rects?.length
        ? '已绘制固定的历史出处，请对照保存的摘录。'
        : target.message || '';
    setMessage(text);
    pane.current?.scrollIntoView({ block: 'nearest' });
    return '';
  }

  function captureSelection({ pageNumber, element, viewport, point, pages }: PdfPageInteraction) {
    hitPicker.dismiss();
    if (conflict) return;
    const selection = window.getSelection();
    const selectingText = !!selection?.rangeCount && !selection.isCollapsed;
    // A collapsed click can await the current annotation save. A new text range cannot
    // enter creation while saving, including before React has rendered the busy flag.
    if (selectingText ? busy || pendingSave.current : busy && !pendingSave.current) return;
    capturedSelection.current = null;
    setExcerpt(null);
    setSelectionPlacement(null);
    if (!selection?.rangeCount || selection.isCollapsed) {
      if (!point) return;
      const bounds = (element.querySelector('.react-pdf__Page') || element).getBoundingClientRect();
      if (bounds.width <= 0 || bounds.height <= 0) return;
      const [x, y] = viewport.convertToPdfPoint(
        ((point.x - bounds.left) * viewport.width) / bounds.width,
        ((point.y - bounds.top) * viewport.height) / bounds.height,
      );
      const hits = annotationsAtPoint(visible, pageNumber, x, y);
      if (hits.length === 1) return selectAnnotation(hits[0].id, 'pdf');
      if (hits.length > 1) {
        selectionRequest.current++;
        hitPicker.show({ annotations: hits, page: pageNumber, point });
      }
      return;
    }
    let captured: SelectionExcerpt[];
    try {
      captured = readPdfSelectionParts(selection, pages, machineLayout);
    } catch (error) {
      setMessage((error as Error).message);
      return;
    }
    const range = selection.getRangeAt(0);
    capturedSelection.current = {
      startContainer: range.startContainer,
      startOffset: range.startOffset,
      endContainer: range.endContainer,
      endOffset: range.endOffset,
    };
    setExcerpt(captured);
    const bounds = range.getBoundingClientRect();
    const documentBounds = pane.current?.parentElement?.getBoundingClientRect();
    if (documentBounds) {
      // Half of the popover's max width: with a translation in it, it is that wide.
      const half = Math.min(230, Math.max(105, Math.floor((documentBounds.width - 16) / 2)));
      setSelectionPlacement({
        left: Math.max(
          half,
          Math.min(
            Math.max(half, documentBounds.width - half),
            bounds.left + bounds.width / 2 - documentBounds.left,
          ),
        ),
        top: Math.max(
          8,
          Math.min(documentBounds.height - 56, bounds.bottom - documentBounds.top + 8),
        ),
      });
    }
    setMessage(
      captured.length > 1
        ? `跨页选区 · ${captured.length} 段；选择颜色将一次保存全部标注，机器文字保留整段框。`
        : captured[0].xuntu_text_source
          ? '机器文字未核验；选择颜色保存，位置保留整段框。'
          : '选区已捕获，选择颜色即可建立高亮。',
    );
  }

  useTouchSelectionCapture(
    { captureSelection, areaMode, inkOpen: ink.open, inkTool: ink.tool },
    capturedSelection,
    pane,
    selectionPageRegistry,
  );

  const {
    createHighlight,
    createArea,
    editHighlight,
    deleteHighlight,
    resizeAreaAnnotation,
    updateHighlightRangeById,
  } = pdfAnnotationCommands(store, {
    excerpt,
    setExcerpt,
    selectionPageRegistry,
    machineLayout,
    setSelectedId,
    setHistorical,
    setMessage,
    areaMode,
    altAreaHeld,
    setAreaMode,
  });

  /** 本文 N 处, from the text this reader has loaded: the same search as 「查找」, parsed or not. */
  async function hereInPdf(term: string) {
    if (!pdf) throw new Error('PDF 尚未载入');
    const found = await searchPdfText(pdf, term, {
      signal: new AbortController().signal,
      machineLayout,
      textLayerMode,
    });
    return {
      here_indexed: true,
      here_count: found.matches,
      here: found.results.slice(0, 8).map((match) => ({
        page: match.page,
        block_id: null,
        snippet: `…${match.before}${match.text}${match.after}…`,
      })),
    };
  }

  const glossSelection = useMemo(
    () =>
      excerpt && excerptQuote !== null
        ? { quote: excerptQuote, context: '', anchor: structuredClone(excerpt) }
        : null,
    [excerpt, excerptQuote],
  );
  const {
    gloss,
    dismiss: dismissGloss,
    translate: translateExcerpt,
    lookup: lookupExcerpt,
    keep: keepGloss,
    canKeep: canKeepGloss,
    inSidebar: glossInNotes,
    jumpToHit: jumpToLookupHit,
  } = useSelectionGloss({
    paperId,
    selection: glossSelection,
    notesOpen,
    readingTab,
    keepDisabled: !workspace || busy || Boolean(pendingSave.current) || conflict,
    keepEvent: 'reader.gloss.keep',
    jumpEvent: 'reader.gloss.jump',
    here: pdf ? hereInPdf : undefined,
    onJumpHere: (hit) => {
      if (!hit.page) return false;
      changePage(hit.page);
      return true;
    },
    onOpenPaper,
    onKeep: (anchor, comment) => {
      const current = workspaceRef.current;
      if (!current || busy || pendingSave.current || conflict) return;
      try {
        const ids = anchor.map(() => crypto.randomUUID());
        const now = new Date().toISOString();
        const document = updateHighlight(
          addHighlights(current.document, anchor, ids, now, GLOSS_COLOR),
          ids[0],
          { comment },
          now,
        );
        store.replaceWorkspace({ ...current, document });
        ids.forEach((id) => store.glossIds.current.add(id));
        setSelectedId(ids[0]);
        setExcerpt(null);
        window.getSelection()?.removeAllRanges();
        setMessage('已留成紫色高亮，译文在批注里。');
        void saveAnnotations().catch(() => {});
      } catch (error) {
        setAnnotationError((error as Error).message);
      }
    },
  });

  /** Where the box for a note goes: under `around` (a selection, a highlight, a click), or above it. */
  function notePlacement(around: DOMRect | undefined) {
    const bounds = pane.current?.parentElement?.getBoundingClientRect();
    if (!bounds || !around) return null;
    const half = Math.min(NOTE_BOX.width, bounds.width - 20) / 2;
    const below = around.bottom - bounds.top + 8;
    return {
      left: Math.max(
        half + 8,
        Math.min(bounds.width - half - 8, around.left + around.width / 2 - bounds.left),
      ),
      top:
        below + NOTE_BOX.height <= bounds.height
          ? below
          : Math.max(8, around.top - bounds.top - NOTE_BOX.height - 8),
    };
  }

  /** Write the note of a highlight where the reader is looking, as 译 shows its result. */
  function openNote(id: string, around: DOMRect | undefined) {
    if (glossInNotes) setFocusComment(true);
    else setNote({ id, placement: notePlacement(around) });
  }

  function commentSelection() {
    const selection = window.getSelection();
    const around = selection?.rangeCount
      ? selection.getRangeAt(0).getBoundingClientRect()
      : undefined;
    const [id] = createHighlight(HIGHLIGHT_COLORS[0].color);
    if (id) openNote(id, around);
  }

  /** 「送入专题画布…」 (#54): a highlight as it is saved; a selection is kept as one first. */
  function sendToCanvas(
    from: Element | { x: number; y: number },
    annotation: { id: string } | null,
  ) {
    const id = annotation ? annotation.id : createHighlight(HIGHLIGHT_COLORS[0].color)[0];
    if (!id) return;
    askSendToCanvas(from, async () => {
      await pendingSave.current;
      return { kind: 'highlight', paperId, objectId: id };
    });
  }

  /** The picture in the editor as a card: an area highlight, or a figure entry kept first. */
  function figureEditorSend(editor: {
    target: { targetKey: string };
    materialItem?: DocumentMaterialItem;
  }) {
    const item = editor.materialItem;
    if (item)
      return (from: Element) =>
        askSendToCanvas(from, async () => ({
          kind: 'material',
          paperId,
          objectId: await keptMaterialId(paperId, item),
        }));
    const key = editor.target.targetKey;
    if (key.startsWith('ann:')) return (from: Element) => sendToCanvas(from, { id: key.slice(4) });
    return undefined;
  }

  /** The passage is highlighted first, so the claim rests on something that is kept on the page. */
  function claimSelection() {
    const ids = new Set(createHighlight(HIGHLIGHT_COLORS[0].color));
    const made = workspaceRef.current?.document.annotations.filter((item) => ids.has(item.id));
    if (made?.length) claimFromAnnotations(made);
  }

  async function closeNote(id: string, comment: string, byKey: boolean) {
    setNote(null);
    // The page has the caret again: still selected, the highlight would go with the next Backspace.
    setSelectedId((current) => (current === id ? null : current));
    if (byKey) pane.current?.focus({ preventScroll: true });
    // The highlight this note belongs to may itself still be on its way to the server.
    await pendingSave.current?.catch(() => {});
    const current = workspaceRef.current;
    if (!current) return;
    try {
      const document = updateHighlight(current.document, id, { comment }, new Date().toISOString());
      store.replaceWorkspace({ ...current, document });
      await saveAnnotations();
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  /** 审读: the highlight an adopted candidate is written on (the parsed block's box). */
  async function saveCandidateHighlight(candidate: ReviewCandidate) {
    const current = workspaceRef.current;
    const position = candidate.source.position;
    if (!current || !position || busy || pendingSave.current || conflict) return null;
    const id = crypto.randomUUID();
    const document = addHighlights(
      current.document,
      [{ text: candidate.quote, position }],
      [id],
      new Date().toISOString(),
      HIGHLIGHT_COLORS[0].color,
    );
    store.replaceWorkspace({ ...current, document });
    await saveAnnotations();
    return id;
  }

  function openReadingSource(source: ReadingSource) {
    closeSidebarOnNarrow(() => setNotesOpen(false));
    if (source.position) {
      const live = source.annotationId
        ? workspaceRef.current?.document.annotations.find((item) => item.id === source.annotationId)
        : undefined;
      const inferredType =
        source.kind === 'figure' && !source.quote ? 'image' : live?.type || 'highlight';
      const error = navigateAnchor({
        type: inferredType,
        ...(source.annotationId ? { native_annotation_id: source.annotationId } : {}),
        position: source.position,
        text: source.quote || '',
        ...(source.machineText ? { xuntu_text_source: source.machineText } : {}),
        source_sha256: sourceSha256,
      });
      if (error) setMessage(error);
    } else {
      if (source.webAnchor?.blockId && onJumpToCompanionBlock) {
        setHistorical(null);
        onJumpToCompanionBlock(source.webAnchor.blockId);
        return;
      }
      setHistorical(null);
      changePage(source.page);
    }
  }

  function updateSelectedHighlightRange() {
    if (selected) updateHighlightRangeById(selected.id);
  }

  useEffect(() => {
    const dismissMenu = () => setContextMenu(null);
    const element = pane.current;
    element?.addEventListener('scroll', dismissMenu, { passive: true });
    window.addEventListener('resize', dismissMenu);
    return () => {
      element?.removeEventListener('scroll', dismissMenu);
      window.removeEventListener('resize', dismissMenu);
    };
  }, []);

  function openContextMenu(event: React.MouseEvent<HTMLDivElement>) {
    if (event.shiftKey || areaMode || conflict) return;
    const targetNode = event.target instanceof HTMLElement ? event.target : null;
    if (
      targetNode?.closest(
        'input, textarea, select, button, a, [contenteditable]:not([contenteditable="false"])',
      )
    )
      return;

    let pointHits: NativeAnnotation[] = [];
    let clickedPageNumber = page;
    const pageWrapper = targetNode?.closest<HTMLElement>('[data-pdf-page]');
    const parsedPage = Number(pageWrapper?.dataset.pdfPage);
    if (pageWrapper && Number.isInteger(parsedPage) && parsedPage > 0) {
      clickedPageNumber = parsedPage;
      const registered = selectionPageRegistry.current.get(parsedPage);
      const bounds = (
        pageWrapper.querySelector('.react-pdf__Page') || pageWrapper
      ).getBoundingClientRect();
      if (registered && bounds.width > 0 && bounds.height > 0) {
        const [pdfX, pdfY] = registered.viewport.convertToPdfPoint(
          ((event.clientX - bounds.left) * registered.viewport.width) / bounds.width,
          ((event.clientY - bounds.top) * registered.viewport.height) / bounds.height,
        );
        pointHits = annotationsAtPoint(visible, parsedPage, pdfX, pdfY);
      }
    }

    const selection = window.getSelection();
    const hasLiveSelection =
      !!selection &&
      selection.rangeCount === 1 &&
      !selection.isCollapsed &&
      !!pane.current?.contains(selection.anchorNode);

    if (hasLiveSelection) {
      try {
        const parts = readPdfSelectionParts(
          selection,
          Array.from(selectionPageRegistry.current.values()),
          machineLayout,
        );
        setExcerpt(parts);
        const rangeUpdate = resolveRangeUpdateTarget(
          workspaceRef.current?.document,
          visible,
          parts,
          selected,
          pointHits,
        );
        event.preventDefault();
        hitPicker.dismiss();
        setContextMenu({
          kind: 'selection',
          point: { x: event.clientX, y: event.clientY },
          excerpts: parts,
          rangeUpdate,
        });
        return;
      } catch (error) {
        setMessage((error as Error).message);
        return;
      }
    }

    if (pointHits.length > 0) {
      event.preventDefault();
      hitPicker.dismiss();
      const preferred = pointHits.find((item) => item.id === selectedId) || pointHits[0];
      setSelectedId(preferred.id);
      setHistorical(null);
      setContextMenu({
        kind: 'annotation',
        point: { x: event.clientX, y: event.clientY },
        page: clickedPageNumber,
        annotations: pointHits,
        activeId: preferred.id,
      });
    }
  }

  function handleAreaSelected(pageNumber: number, rect: PdfRect) {
    if (captureMaterialArea(pageNumber, rect)) return;
    createArea(pageNumber, rect);
  }

  function annotationRects(
    annotation: NativeAnnotation | FixedAnchor,
    pageNumber: number,
  ): PdfRect[] {
    return (
      positionPages(annotation.position).find((item) => item.pageIndex === pageNumber - 1)?.rects ||
      []
    );
  }

  const syncMessage = busy
    ? '正在保存或载入标注'
    : annotationError
      ? '标注发生错误，请查看提示'
      : dirty
        ? '标注有未保存更改'
        : workspace
          ? '标注已同步'
          : '正在载入标注';
  const machineNotice = !machineEnabled
    ? ''
    : machineError ||
      (machineLoading
        ? '正在准备可选文字…'
        : machineLayout?.pages[page - 1]?.status === 'unsupported'
          ? '本页不支持机器文字定位，使用原生文字；图像可框选区域。'
          : selectionPageRegistry.current.get(page)?.kind === 'machine'
            ? '识别文字未核验；标注保留片段框。'
            : '');

  return (
    <ReaderShell
      paperId={paperId}
      label="原文阅读"
      sidebarLabel="文档研读与笔记侧栏"
      notesOpen={notesOpen}
      onCloseNotes={() => setNotesOpen(false)}
      navigationBlocked={navigationBlocked}
      onNavigationBlockedChange={onNavigationBlockedChange}
      shortcuts={{
        active,
        hasSelection: false,
        canHighlight: false,
        canTranslate: false,
        canKeepGloss: false,
        canCancel: false,
        resolve: () => {
          const selection = window.getSelection();
          const hasTextSelection = !!selection && !selection.isCollapsed;
          const blocked = busy || !!pendingSave.current || conflict;
          return {
            hasSelection: hasTextSelection,
            canSave: !!workspace && !blocked,
            canHighlight: !!workspace && !!excerpt && hasTextSelection && !blocked,
            canEdit: !!selected && !!selectedPolicy && !selectedPolicy.readOnlyReason && !blocked,
            canDelete:
              !!selected &&
              !!selectedPolicy &&
              !selectedPolicy.readOnlyReason &&
              !selectedPolicy.deleteDisabledReason &&
              !blocked,
            canTranslate: !!excerpt && hasTextSelection,
            canKeepGloss: canKeepGloss && !blocked,
            canCancel:
              ink.open ||
              areaMode ||
              !!materialCapture ||
              !!excerpt ||
              (hasTextSelection && !!pane.current?.contains(selection?.anchorNode ?? null)),
          };
        },
        onSave: () => void saveAnnotations().catch(() => {}),
        onHighlight: (color) => createHighlight(color),
        onToggleNotes: () => setNotesOpen(!notesOpen),
        onTranslate: translateExcerpt,
        onLookup: () => lookupExcerpt(),
        onKeepGloss: keepGloss,
        onComment: commentSelection,
        onEdit: () => {
          if (selected)
            openNote(
              selected.id,
              pane.current?.querySelector('.pdf-mark.selected')?.getBoundingClientRect(),
            );
        },
        onDelete: () => {
          if (selected) deleteHighlight(selected.id);
        },
        onCancel: () => {
          const selection = window.getSelection();
          const hadSelectionOrCapture =
            areaMode ||
            !!materialCapture ||
            !!excerpt ||
            Boolean(
              selection &&
              !selection.isCollapsed &&
              pane.current?.contains(selection.anchorNode ?? null),
            );
          if (ink.open) ink.close();
          setAreaMode(false);
          cancelMaterialCapture();
          setExcerpt(null);
          setSelectionPlacement(null);
          if (pane.current?.contains(selection?.anchorNode ?? null)) selection?.removeAllRanges();
          if (hadSelectionOrCapture) setMessage('已取消选区，恢复文字阅读。');
        },
      }}
      toolbar={
        <ReaderToolbar
          label="PDF 阅读工具"
          paperId={paperId}
          position={
            <ReaderPageControls page={page} pageCount={pageCount} onChangePage={turnPage} />
          }
          backTo={backTo}
          zoom={{
            value: zoom,
            options: pdfZoomOptions,
            onChange: (value) => {
              track('reader.zoom');
              applyZoom(value);
            },
          }}
          view={
            hasCanonicalParse && (
              <ReaderViewSwitcher
                readerViewMode={readerViewMode}
                onViewModeChange={(mode) => {
                  setReaderViewMode(mode);
                  if (mode === 'split' && window.innerWidth < 1680) setNotesOpen(false);
                }}
                hasMachineLayout={!!machineLayout}
                textLayerMode={textLayerMode}
                onToggleMachineText={() =>
                  setTextLayerMode((cur) => (cur === 'machine' ? 'auto' : 'machine'))
                }
              />
            )
          }
          status={
            <span
              className={`paper-reader-sync${dirty || annotationError ? ' needs-attention' : !busy && workspace ? ' is-synced' : ''}`}
              role="status"
              title={syncMessage}
            >
              <ReaderIcon
                name={
                  busy
                    ? 'clock'
                    : dirty || annotationError
                      ? 'alert'
                      : !workspace
                        ? 'clock'
                        : 'check'
                }
              />
              <span className="reader-sr-only">{syncMessage}</span>
            </span>
          }
          tools={[
            inkToggle(ink.open, readerViewMode === 'parsed', ink.toggle),
            {
              label: areaMode ? '恢复文字选择' : '框选区域',
              title: '拖框保存图表或扫描区域',
              icon: <ReaderIcon name="region" />,
              pressed: areaMode,
              disabled: !workspace || busy || conflict,
              onClick: () => {
                ink.close();
                setAreaMode((value) => !value);
                setExcerpt(null);
                window.getSelection()?.removeAllRanges();
              },
            },
          ]}
          actions={
            <>
              <ReaderSidebarButton
                paperId={paperId}
                open={notesOpen}
                onToggle={() => setNotesOpen((open) => !open)}
              />
              <PdfTextSearch
                pdf={pdf}
                active={active}
                machineEnabled={machineEnabled}
                textLayerMode={textLayerMode}
                machineLoading={machineLoading && machineEnabled}
                machineLayout={machineLayout}
                machineError={machineError}
                onNavigate={changePage}
              />
            </>
          }
          immersive={immersive}
          onToggleImmersive={onToggleImmersive}
          menu={(close) => (
            <PdfToolsMenu
              paperId={paperId}
              page={page}
              dirty={dirty}
              busy={busy}
              conflict={conflict}
              hasWorkspace={!!workspace}
              textLayerMode={textLayerMode}
              onTextLayerModeChange={setTextLayerMode}
              onSave={() => void saveAnnotations().catch(() => {})}
              onDownloadDraft={downloadDraft}
              onReadLatest={() => void readLatest()}
              close={close}
            />
          )}
          exportNote="含页码、原话引文与已保存的批注/框架（不含 PDF 原件）。"
        />
      }
      banners={
        <>
          {machineNotice && !machineNoticeDismissed && !immersive && (
            <div className="machine-text-notice" role="status">
              <span>{machineNotice}</span>
              <button
                type="button"
                className="machine-text-notice-close"
                aria-label="隐藏识别文字提示"
                title="隐藏提示"
                onClick={() => setMachineNoticeDismissed(true)}
              >
                <ReaderIcon name="close" />
              </button>
            </div>
          )}
          {ink.readError && !ink.open && (
            <InkUnreadNotice error={ink.readError} onReload={ink.reload} />
          )}
          {annotationError && (
            <p className="error" role="alert">
              {annotationError}
              {conflict && ' 本地草稿保持不变，可下载并与最新版本比较。'}
            </p>
          )}
          {storageError && (
            <p className="error" role="alert">
              {storageError}
            </p>
          )}
          {comparison && latest && (
            <AnnotationConflictPanel
              comparison={comparison}
              choices={choices}
              busy={busy}
              onChoose={(id, choice) => setChoices({ ...choices, [id]: choice })}
              onConfirm={confirmMerge}
            />
          )}
          {progressNotice && (
            <p className="muted" role="status">
              {progressNotice}
            </p>
          )}
        </>
      }
      sidebar={
        <ReadingGuide
          paperId={paperId}
          sourceSha256={sourceSha256}
          title={title}
          pageCount={pageCount}
          page={page}
          tab={readingTab}
          onTabChange={setReadingTab}
          onClose={() => setNotesOpen(false)}
          onProtectionChange={setGuideBlocked}
          selectedAnnotation={selected}
          annotations={visible}
          annotationCount={visible.length}
          conversationCount={kept.length}
          pdf={pdf}
          incomingAnnotationClaim={incomingAnnotationClaim}
          incomingWebSource={incomingSource}
          outline={
            <PdfOutlinePanel
              pdf={pdf}
              currentPage={page}
              pageCount={pageCount}
              annotations={visible}
              onNavigate={(nextPage, fraction = 0) => {
                changePage(nextPage, fraction);
                closeSidebarOnNarrow(() => setNotesOpen(false));
              }}
            />
          }
          materialsPanel={
            <DocumentMaterialsPanel
              paperId={paperId}
              items={pdfMaterials}
              loading={pdfMaterialsLoading}
              currentPage={page}
              sourceMode={materialsSourceMode}
              parsedCount={pdfParsedMaterialCount}
              heuristicCount={pdfHeuristicMaterialCount}
              onSourceModeChange={handleMaterialsSourceChange}
              activeItemId={!selectedId && !historical ? materialFocus?.id || null : null}
              capturingKind={materialCapture?.mode === 'add' ? materialCapture.kind : null}
              reboxingItemId={materialCapture?.mode === 'rebox' ? materialCapture.itemId : null}
              incomingCustom={incomingCustomMaterial}
              incomingPatch={incomingMaterialPatch}
              onStartPdfCapture={(kind, suggestedLabel) =>
                startMaterialCapture('materials', kind, suggestedLabel)
              }
              onStartPdfRebox={startPdfReboxForItem}
              onCancelPdfCapture={cancelMaterialCapture}
              onAiRefine={async (item) => {
                await runMaterialAiRefine(item);
              }}
              refiningItemId={refiningMaterialId}
              companionHtml={companionHtml}
              canSyncCompanionHtml={canSyncCompanionHtml}
              syncingCompanionHtml={syncingCompanionHtml}
              onSyncCompanionHtml={onSyncCompanionHtml}
              emptyHint="暂未从当前 PDF 识别到图、表或编号公式。点击文献列表中的「解析文档」或同步 arXiv HTML 可获取精确图表与 LaTeX 公式。"
              onJump={handleJumpPdfMaterial}
              onInspectImage={(item) => openMaterialImage(item, 'inspect')}
              onEditImage={(item) => openMaterialImage(item, 'edit')}
              onSendToGuide={(item) => sendSourceToGuide(item.source)}
            />
          }
          materialCount={mergedPdfMaterials.length}
          materials={mergedPdfMaterials}
          incomingCanvasMaterial={incomingCanvasMaterial}
          objectStreamComponent={ObjectStreamPanel}
          infiniteCanvasComponent={InfiniteObjectCanvas}
          onJumpMaterial={handleJumpPdfMaterial}
          onStartCaptureMaterial={(kind) =>
            startMaterialCapture(
              'synthesis',
              kind,
              suggestNextMaterialLabel(kind, mergedPdfMaterials),
            )
          }
          annotationsPanel={
            <section aria-label="PDF 高亮">
              <KeptConversations
                paperId={paperId}
                items={kept}
                selectedHighlightId={selectedId}
                onJumpHighlight={(id) => void selectAnnotation(id)}
                onJumpPage={(next) => {
                  closeSidebarOnNarrow(() => setNotesOpen(false));
                  changePage(next);
                }}
              />
              <AnnotationFilterBar
                annotations={visible}
                filter={markFilter}
                onFilterChange={setMarkFilter}
              />
              {gloss && glossInNotes && (
                <GlossCard
                  gloss={gloss}
                  keepDisabled={!workspace || busy || conflict}
                  onKeep={keepGloss}
                  onLookupTerm={lookupExcerpt}
                  onJump={jumpToLookupHit}
                  onDismiss={dismissGloss}
                />
              )}
              {excerpt && !(gloss && glossInNotes) && (
                <SelectionExcerptCard
                  excerpt={excerpt}
                  saveDisabled={!workspace || busy}
                  updateDisabled={!workspace || busy || conflict}
                  canUpdateRange={canUpdateRange}
                  onSave={() => createHighlight(HIGHLIGHT_COLORS[0].color)}
                  onUpdateRange={updateSelectedHighlightRange}
                  onDismiss={() => setExcerpt(null)}
                />
              )}
              <AnnotationSidebarList
                annotations={filterAnnotations(visible, markFilter)}
                selectedId={selectedId}
                active={notesOpen && readingTab === 'annotations'}
                busy={(busy && !pendingSave.current) || conflict}
                onSelect={(annotation) => {
                  void selectAnnotation(annotation.id);
                }}
                onClearSelection={() => {
                  void selectAnnotation(null);
                }}
                extra={(annotation) => (
                  <ConversationMentions items={kept} highlightId={annotation.id} />
                )}
              />
              <CritiquePanel
                paperId={paperId}
                critique={critique}
                error={critiqueError}
                focusRequest={focusRequest}
                onJump={(id) => void selectAnnotation(id)}
                review={review}
                onOpenSource={openReadingSource}
                saveHighlight={saveCandidateHighlight}
              />
              {selected?.xuntu_text_source ? (
                <p className="machine-text-notice">
                  机器解析文字 · 整段框定位 · 未核验；请对照原文。
                </p>
              ) : null}
              {selected && selectedPolicy && (
                <>
                  <HighlightEditor
                    commentRef={commentInput}
                    annotation={selected}
                    busy={busy}
                    conflict={conflict}
                    {...selectedPolicy}
                    onChange={editHighlight}
                    onDelete={deleteHighlight}
                    onBlur={() => {
                      void saveAnnotations().catch(() => {});
                    }}
                  />
                  <AnnotationSynthesisBridge
                    disabled={busy || conflict}
                    onPromoteToClaim={() => claimFromAnnotations([selected])}
                    onOpenTab={(tab) => sendSourceToGuide(sourceFromAnnotation(selected), tab)}
                    onSendToCanvas={(from) => sendToCanvas(from, selected)}
                  />
                </>
              )}
            </section>
          }
          onOpenSource={openReadingSource}
        />
      }
      overlays={
        figureEditor && (
          <Suspense fallback={null}>
            <FigureEditorDialog
              paperId={paperId}
              target={figureEditor.target}
              onSendToCanvas={figureEditorSend(figureEditor)}
              onClose={() => setFigureEditor(null)}
              onAdjustPdfBox={
                figureEditor.materialItem
                  ? () => {
                      const targetItem = figureEditor.materialItem!;
                      setFigureEditor(null);
                      startPdfReboxForItem(targetItem);
                    }
                  : undefined
              }
              onAiRefinePdfBox={
                figureEditor.materialItem
                  ? () => runMaterialAiRefine(figureEditor.materialItem!)
                  : undefined
              }
              onSendToGuide={(summary) => {
                sendSourceToGuide({ ...figureEditor.source, quote: summary });
                setFigureEditor(null);
              }}
            />
          </Suspense>
        )
      }
    >
      <section
        className={`paper-reader-document${
          hasCanonicalParse && readerViewMode === 'split'
            ? ' is-view-split'
            : hasCanonicalParse && readerViewMode === 'parsed'
              ? ' is-view-parsed'
              : ''
        }`}
        aria-label="PDF 原文"
      >
        <div
          className="paper-reader-canvas"
          ref={pane}
          tabIndex={0}
          aria-label="PDF 阅读区"
          onPointerDown={focusReaderPane}
          onContextMenu={openContextMenu}
        >
          {ink.open && readerViewMode !== 'parsed' && (
            <div className="pdf-ink-sticky-slot">
              <PdfInkToolbar
                className="pdf-ink-toolbar"
                {...ink.toolbarProps(currentPdfInkSurface)}
              />
            </div>
          )}
          {pdfError ? (
            <p className="error" role="alert">
              {pdfError}。仍可在右上角「⋯」里打开原始 PDF。
            </p>
          ) : (
            <Document
              file={`/api/papers/${encodeURIComponent(paperId)}/pdf?sha256=${sourceSha256}`}
              loading={<p className="empty">正在打开 PDF…</p>}
              onLoadSuccess={(document) => {
                if (document.numPages !== pageCount) setPdfError('PDF 页数与保存的文献身份不一致');
                else setPdf(document);
              }}
              onLoadError={(error) => setPdfError(error.message)}
              onItemClick={({ pageNumber }) => changePage(pageNumber)}
            >
              {pdf && placed && (
                <ContinuousPdfPages
                  pdf={pdf}
                  width={renderedWidth}
                  active={active}
                  currentPage={page}
                  navigation={navigation}
                  scrollElement={pane}
                  pageElement={pageElement}
                  selectionPageRegistry={selectionPageRegistry}
                  onCurrentPageChange={setPage}
                  onReadingPosition={onReadingPosition}
                  onTextLayerReady={textLayerRendered}
                  onPageInteraction={captureSelection}
                  machineLayout={machineLayout}
                  textLayerMode={textLayerMode}
                  machineLoading={machineLoading && machineEnabled}
                  areaMode={
                    (areaMode ||
                      altAreaHeld ||
                      materialCapture?.mode === 'add' ||
                      (materialCapture?.mode === 'rebox' &&
                        (materialCapture.redraw || !materialCapture.rect))) &&
                    !busy &&
                    !conflict
                  }
                  onAreaSelected={handleAreaSelected}
                  renderHighlights={(pageNumber, viewport) => {
                    const selectedAreaRect =
                      selected && selected.type === 'image' && !areaMode && !altAreaHeld
                        ? annotationRects(selected, pageNumber)[0] || null
                        : null;
                    const reboxingHere =
                      materialCapture?.mode === 'rebox' &&
                      !materialCapture.redraw &&
                      materialCapture.rect &&
                      materialCapture.page === pageNumber;
                    const focusRect =
                      !selectedId &&
                      !historical &&
                      !reboxingHere &&
                      materialFocus &&
                      materialFocus.page === pageNumber
                        ? materialFocus.rects[0] || null
                        : null;
                    const focusBox = focusRect ? viewportRect(focusRect, viewport) : null;
                    return (
                      <>
                        <PdfPageMarks
                          visible={visible}
                          selectedId={selectedId}
                          historical={historical}
                          materialFocus={materialFocus}
                          reboxingHere={Boolean(reboxingHere)}
                          pageNumber={pageNumber}
                          viewport={viewport}
                          annotationRects={annotationRects}
                          problems={problemMarks}
                          candidates={review.candidates ?? undefined}
                        />
                        {focusBox && materialFocus?.item && (
                          <button
                            type="button"
                            className="pdf-material-focus-pill"
                            style={{
                              left: Math.min(
                                viewport.width - 6,
                                Math.max(116, focusBox.left + focusBox.width),
                              ),
                              top: Math.max(24, focusBox.top),
                            }}
                            onPointerDown={(event) => event.stopPropagation()}
                            onClick={() => startPdfReboxForItem(materialFocus.item!)}
                          >
                            调整 {materialFocus.label} 框选
                          </button>
                        )}
                        {reboxingHere &&
                          materialCapture?.mode === 'rebox' &&
                          materialCapture.rect && (
                            <PdfMaterialBoxEditor
                              label={materialCapture.label}
                              rect={materialCapture.rect}
                              initialRect={materialCapture.initialRect}
                              viewport={viewport}
                              refining={Boolean(materialCapture.refining)}
                              saving={Boolean(materialCapture.saving)}
                              {...reboxEditorHandlers(materialCapture, pageNumber)}
                            />
                          )}
                        {selected && selectedAreaRect && (
                          <PdfAreaHandles
                            annotation={selected}
                            rect={selectedAreaRect}
                            viewport={viewport}
                            editable={!selectedPolicy?.readOnlyReason}
                            disabled={busy || conflict}
                            onResizeRect={resizeAreaAnnotation}
                            onEditImage={(ann, rect) =>
                              openPdfRegionEditor({
                                targetKey: `ann:${ann.id}`,
                                page: pageNumber,
                                rect,
                                title: ann.comment?.trim() || `第 ${pageNumber} 页框选区域`,
                                subtitle: `p.${pageNumber} 高清 3x 裁切 · 非破坏性矢量标注`,
                                source: sourceFromAnnotation(ann),
                              })
                            }
                            onSendToGuide={(ann) => sendSourceToGuide(sourceFromAnnotation(ann))}
                            onSendToCanvas={(from, ann) => sendToCanvas(from, ann)}
                          />
                        )}
                        <PdfInkPageOverlay
                          {...ink.overlayProps(
                            { kind: 'pdf_page', page: pageNumber },
                            viewport.width,
                            viewport.height,
                          )}
                        />
                      </>
                    );
                  }}
                />
              )}
            </Document>
          )}
        </div>
        {hitPicker.menu && (
          <AnnotationHitPicker
            menu={hitPicker.menu}
            selectedId={selectedId}
            disabled={conflict || (busy && !pendingSave.current)}
            onDismiss={hitPicker.dismiss}
            onSelect={(id) => {
              hitPicker.choose(id, (choice) => void selectAnnotation(choice, 'pdf'));
            }}
          />
        )}
        {pdf && <CitationHover pdf={pdf} pane={pane} />}
        {contextMenu && (
          <PdfContextMenu
            menu={contextMenu}
            onMarkProblem={(annotation, severity) => {
              // The mark lands on the highlight; its note takes the cursor only if already on screen.
              mark(annotation.id, severity, notesOpen && readingTab === 'annotations').catch(
                (failure: Error) => setMessage(failure.message),
              );
            }}
            document={workspace?.document || null}
            disabled={!workspace || busy || conflict}
            onSelectActiveAnnotation={(id) => {
              setSelectedId(id);
              setContextMenu((prev) =>
                prev && prev.kind === 'annotation' ? { ...prev, activeId: id } : prev,
              );
            }}
            onCreateHighlight={(color, openComment) => {
              if (openComment) commentSelection();
              else createHighlight(color);
            }}
            onUpdateHighlightRange={(targetId, targetExcerpt) =>
              updateHighlightRangeById(targetId, targetExcerpt)
            }
            onClaimSelection={claimSelection}
            onCopySelectionText={(text) => {
              void copyTextToClipboard(text).then((copied) => {
                setMessage(
                  copied ? '已复制选区纯净文字。' : '浏览器剪贴板不可用，请按 Ctrl/⌘ + C 复制。',
                );
              });
            }}
            onPatchAnnotation={(id, patch) => editHighlight(id, patch)}
            onLinkAnnotation={(annotation) => sendSourceToGuide(sourceFromAnnotation(annotation))}
            onClaimAnnotation={(annotation) => claimFromAnnotations([annotation])}
            onFocusAnnotationComment={(annotation) => {
              setSelectedId(annotation.id);
              openNote(annotation.id, new DOMRect(contextMenu.point.x, contextMenu.point.y));
            }}
            onDeleteAnnotation={(id) => deleteHighlight(id)}
            onSendToCanvas={(from, annotation) => sendToCanvas(from, annotation)}
            onDismiss={() => setContextMenu(null)}
          />
        )}
        {excerpt && !contextMenu && (
          <PdfSelectionPill
            excerpt={excerpt}
            selectionPlacement={selectionPlacement}
            disabled={!workspace || busy || conflict}
            canUpdateRange={canUpdateRange}
            onCreateHighlight={(color) => createHighlight(color)}
            onComment={commentSelection}
            onUpdateRange={updateSelectedHighlightRange}
            onCopy={() => {
              const text = excerpt.map((part) => part.text).join('\n');
              void copyTextToClipboard(text).then((copied) => {
                setMessage(copied ? '已复制选区文本。' : '浏览器阻止了剪贴板写入。');
              });
            }}
            onTranslate={translateExcerpt}
            onLookup={() => lookupExcerpt()}
            onDismiss={() => setExcerpt(null)}
            gloss={
              gloss &&
              !glossInNotes &&
              gloss.quote === excerptQuote && (
                <PillGloss
                  gloss={gloss}
                  keepDisabled={!workspace || busy || conflict}
                  onKeep={keepGloss}
                  onLookupTerm={lookupExcerpt}
                  onJump={jumpToLookupHit}
                />
              )
            }
          />
        )}
        {note && (
          <PdfNoteBox
            key={note.id}
            placement={note.placement}
            comment={annotations.find((item) => item.id === note.id)?.comment || ''}
            onDraft={(comment) => editHighlight(note.id, { comment })}
            onClose={(comment, byKey) => void closeNote(note.id, comment, byKey)}
          />
        )}
        {(areaMode || materialCapture || message) && (
          <p className="paper-reader-hint" role="status">
            {materialCapture
              ? materialCapture.mode === 'rebox'
                ? materialCapture.redraw || !materialCapture.rect
                  ? `正在重画「${materialCapture.label}」（按 Esc 取消）`
                  : `正在微调「${materialCapture.label}」（拖拽四边或点校准）`
                : `正在框选「${materialCapture.suggestedLabel}」（按 Esc 取消）`
              : areaMode
                ? '拖拽框选原文区域（按 Esc 取消）'
                : message}
          </p>
        )}
        {historical && (
          <blockquote className="fixed-excerpt">
            固定历史摘录：{historical.text || '没有文字摘录'}
            {'xuntu_text_source' in historical && historical.xuntu_text_source ? (
              <small> · 机器文字，整段框定位，未核验</small>
            ) : null}
          </blockquote>
        )}
        {hasCanonicalParse && readerViewMode !== 'pdf' && (
          <div className="parsed-doc-pane">
            <ParsedDocumentView
              paperId={paperId}
              parseVersion={machineTextVersion}
              currentPage={page}
              compact={readerViewMode === 'split'}
              onJumpToPage={(targetPage, rect, label) => {
                if (readerViewMode === 'parsed') {
                  setReaderViewMode('split');
                }
                setSelectedId(null);
                setHistorical(null);
                setMaterialFocus(
                  rect
                    ? {
                        id: `parsed-${targetPage}-${rect.join(',')}`,
                        page: targetPage,
                        rects: [rect],
                        label: label || `第 ${targetPage} 页`,
                      }
                    : null,
                );
                changePage(targetPage, 0);
              }}
            />
          </div>
        )}
      </section>
    </ReaderShell>
  );
}
