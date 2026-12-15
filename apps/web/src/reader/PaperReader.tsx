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
import { ReaderSplitLayout } from './ReaderSplitLayout';
import { ReadingGuide } from '../guide/ReadingGuide';
import { ObjectStreamPanel } from '../guide/ObjectStreamPanel';
import { InfiniteObjectCanvas } from '../guide/InfiniteObjectCanvas';
import {
  isSynthesisTab,
  sourceFromAnnotation,
  type ReadingSource,
  type ReadingTab,
} from '../guide/reading-guide';
import { PdfOutlinePanel } from './PdfOutlinePanel';
import { DocumentMaterialsPanel } from './DocumentMaterialsPanel';
import { suggestNextMaterialLabel } from './document-materials';
import { PdfMaterialBoxEditor } from './PdfMaterialBoxEditor';
import { usePdfMaterialCapture } from './usePdfMaterialCapture';
import { useAnnotationWorkspace } from './useAnnotationWorkspace';
import { useMachineTextLayout } from './useMachineTextLayout';
import { usePdfGuideBridge } from './usePdfGuideBridge';
import { pdfAnnotationCommands } from './pdf-annotation-commands';
import { useAltKeyHeld, useTouchSelectionCapture } from './usePdfReaderInput';
import {
  ReaderPageControls,
  ReaderToolsPopover,
  ReaderViewSwitcher,
  type ReaderViewMode,
} from './PaperReaderToolbar';
import { PdfSelectionPill, SelectionExcerptCard } from './PaperReaderSelection';
import { GLOSS_COLOR, GlossCard, PillGloss } from './SelectionGloss';
import { searchPdfText } from './pdf-text-search';
import {
  glossComment,
  glossInSidebar,
  startGloss,
  startLookup,
  type Gloss,
  type GlossPlacement,
  type LookupHit,
} from './selection-gloss';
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
import { useReadingProgress } from './useReadingProgress';
import {
  HIGHLIGHTER_WIDTHS,
  PEN_WIDTHS,
  PdfInkPageOverlay,
  PdfInkToolbar,
  usePdfInkStrokes,
  type InkTool,
} from './PdfInkLayer';
import { positionPages } from './pdf-positions.mjs';
import { HighlightEditor } from './HighlightEditor';
import { readerShortcutAction } from './reader-shortcuts';
import { AnnotationSidebarList } from './AnnotationSidebarList';
import { AnnotationHitPicker, useAnnotationHitPicker } from './AnnotationHitPicker';
import { annotationsAtPoint, annotationHitIdentity } from './annotation-hit-state';
import { PdfContextMenu } from './PdfContextMenu';
import { resolveRangeUpdateTarget, type PdfContextMenuModel } from './pdf-context-menu-state';
import { HIGHLIGHT_COLORS, annotationEditPolicy, updateHighlight } from './highlight-editor-state';
import { Document, pdfjs } from 'react-pdf';
import { ContinuousPdfPages, type PdfPageInteraction } from './ContinuousPdfPages';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import {
  mountNoteGraph,
  type NoteGraphAnchor,
  type NoteGraphStatus,
} from '../knowledge/note-graph.js';
import { resolveAnchorNavigation } from './pdf-anchor-policy.mjs';
import {
  addHighlights,
  annotationDraftNeedsProtection,
  viewportRect,
  type NativeAnnotation,
  type PdfRect,
  type SelectionExcerpt,
} from './paper-reader-state';
import 'react-pdf/dist/Page/TextLayer.css';
import 'react-pdf/dist/Page/AnnotationLayer.css';
import { useCritique, type ProblemSeverity } from '../critique/critique';
import { CritiquePanel } from '../critique/CritiquePanel';
import { useReview, type ReviewCandidate } from '../critique/review';
import './paper-reader.css';
import '../guide/reading-guide.css';
import '../guide/object-canvas.css';

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url,
).toString();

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
  requestedJumpPage?: { page: number; nonce: string } | null;
  onJumpToCompanionBlock?: (blockId: string) => void;
  onNavigationBlockedChange?: (blocked: boolean) => void;
  glossPlacement?: GlossPlacement;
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
  requestedJumpPage,
  onJumpToCompanionBlock,
  onNavigationBlockedChange,
  glossPlacement = 'sidebar',
}: Props) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [excerpt, setExcerpt] = useState<SelectionExcerpt[] | null>(null);
  // 译: the anchor is the selection as captured, so 「留」 still works after the live range is gone.
  const [gloss, setGloss] = useState<Gloss<SelectionExcerpt[]> | null>(null);
  const excerptQuote = excerpt?.map((part) => part.text).join(' ') ?? null;
  useEffect(() => {
    // A different selection replaces the one a result was for; losing the selection does not.
    if (excerptQuote !== null)
      setGloss((current) => (current && current.quote !== excerptQuote ? null : current));
  }, [excerptQuote]);
  const capturedSelection = useRef<Pick<
    Range,
    'startContainer' | 'startOffset' | 'endContainer' | 'endOffset'
  > | null>(null);
  const { page, setPage, navigation, navigate, zoom, setZoom, onReadingPosition, progressNotice } =
    useReadingProgress({ paperId, sourceSha256, pageCount }, active);
  const [selectionPlacement, setSelectionPlacement] = useState<{
    left: number;
    top: number;
  } | null>(null);
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [notesOpen, setNotesOpen] = useState(() => window.innerWidth > 900);
  const [contextMenu, setContextMenu] = useState<PdfContextMenuModel | null>(null);
  const [readingTab, setReadingTab] = useState<ReadingTab>('outline');
  const [markFilter, setMarkFilter] = useState<string>('all');
  const { critique, error: critiqueError, mark, focusRequest } = useCritique(paperId);
  const review = useReview(paperId);
  const problemMarks = useMemo(
    () =>
      new Map<string, ProblemSeverity>(
        (critique?.problems ?? []).map((problem) => [problem.highlight_id, problem.severity]),
      ),
    [critique],
  );
  const prevSelectedIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (selectedId && selectedId !== prevSelectedIdRef.current && readingTab === 'outline') {
      setReadingTab('annotations');
    }
    prevSelectedIdRef.current = selectedId;
  }, [selectedId, readingTab]);
  const [guideBlocked, setGuideBlocked] = useState(false);
  const commentInput = useRef<HTMLTextAreaElement>(null);
  const [focusComment, setFocusComment] = useState(false);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- runs after every render until the pending focus lands; it clears its own flag, so it settles
  useLayoutEffect(() => {
    if (focusComment && notesOpen && commentInput.current) {
      // Creating a highlight starts a save that briefly disables the editor, and a disabled
      // textarea ignores focus(): keep the request until that save settles.
      if (commentInput.current.disabled && pendingSave.current) return;
      commentInput.current.focus();
      setFocusComment(false);
    }
  });
  const [areaMode, setAreaMode] = useState(false);
  const altAreaHeld = useAltKeyHeld(active);
  const [message, setMessage] = useState('');
  const [historical, setHistorical] = useState<NoteGraphAnchor | null>(null);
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
  const [inkOpen, setInkOpen] = useState(false);
  const [inkTool, setInkTool] = useState<InkTool>('pen');
  const [penColor, setPenColor] = useState('#dc2626');
  const [penWidth, setPenWidth] = useState<number>(PEN_WIDTHS[1]);
  const [hlColor, setHlColor] = useState('#facc15');
  const [hlWidth, setHlWidth] = useState<number>(HIGHLIGHTER_WIDTHS[1]);
  const ink = usePdfInkStrokes(paperId);
  const activeInkColor = inkTool === 'highlighter' ? hlColor : penColor;
  const activeInkWidth = inkTool === 'highlighter' ? hlWidth : penWidth;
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
  const [noteStatus, setNoteStatus] = useState<NoteGraphStatus>({
    busy: false,
    error: '',
    navigationBlocked: false,
  });
  const pane = useRef<HTMLDivElement>(null);
  const pageElement = useRef<HTMLDivElement>(null);
  const notesElement = useRef<HTMLDivElement>(null);
  const baseWidth = !notesOpen ? Math.min(width, 980) : width;
  const renderedWidth = Math.round(baseWidth * zoom);
  // Preview geometry and manual selection share the same rendered-page registry.
  // Replacing its identity prevents old pages surviving PDF, mode or layout changes.
  const selectionPageRegistry = useMemo(
    () => ({ current: new Map<number, SelectablePdfPage>() }),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the dependency list replaces the registry when the PDF, mode or layout changes (see comment above)
    [paperId, sourceSha256, machineTextVersion, renderedWidth, textLayerMode],
  );
  const {
    guideSelection,
    incomingAnnotationClaim,
    incomingInboxCapture,
    incomingMaterialSource,
    sendSelectionToSynthesis,
    captureSelectionToInbox,
    captureToInbox,
    sendSourceToGuide,
    promoteAnnotationToClaim,
  } = usePdfGuideBridge({
    excerpt,
    setExcerpt,
    selectionPageRegistry,
    machineLayout,
    readingTab,
    setReadingTab,
    setNotesOpen,
    setMessage,
    setAnnotationError,
  });
  const navigationBlocked =
    busy ||
    guideBlocked ||
    noteStatus.navigationBlocked ||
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

  useLayoutEffect(() => {
    onNavigationBlockedChange?.(navigationBlocked);
    return () => onNavigationBlockedChange?.(false);
  }, [navigationBlocked, onNavigationBlockedChange]);

  async function selectAnnotation(id: string | null, origin: 'sidebar' | 'pdf' = 'sidebar') {
    if (noteStatus.busy || conflict || (busy && !pendingSave.current)) return;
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
      if (target && origin === 'pdf') {
        setNotesOpen(true);
        setMessage(
          target.type === 'image'
            ? '已选中原文区域；未生成文字摘录，可写批注或关联笔记。'
            : '已选中原文高亮，可修改颜色或批注，并关联到笔记。',
        );
      }
    } catch (error) {
      if (request === selectionRequest.current) setAnnotationError((error as Error).message);
    }
  }

  function changePage(next: number, fraction = 0) {
    setExcerpt(null);
    const target = Math.max(1, Math.min(pageCount, next));
    navigate(target, fraction);
  }

  useEffect(() => {
    if (!requestedJumpPage) return;
    setExcerpt(null);
    const target = Math.max(1, Math.min(pageCount, requestedJumpPage.page));
    navigate(target, 0);
  }, [requestedJumpPage, pageCount, navigate]);

  function navigateAnchor(_id: string | null, anchor: NoteGraphAnchor | null | undefined): string {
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
    // The note graph treats returned text as an error; reading status stays here.
    return '';
  }

  const noteCallbacks = useRef({ saveAnnotations, navigateAnchor, selectedId });
  noteCallbacks.current = { saveAnnotations, navigateAnchor, selectedId };
  useEffect(() => {
    const root = notesElement.current;
    if (!root) return;
    const graph = mountNoteGraph(root, {
      api: `/api/papers/${encodeURIComponent(paperId)}`,
      lightweight: true,
      project: paperId,
      actor: () => ({
        id: workspaceRef.current?.document.configuration.current_annotator || 'local',
        kind: 'human',
      }),
      anchor: () => noteCallbacks.current.selectedId,
      anchorSnapshot: (id) => {
        const annotation = workspaceRef.current?.document.annotations.find(
          (item) => item.id === id,
        );
        return annotation ? { ...annotation, source_sha256: sourceSha256 } : null;
      },
      annotationRevision: () => workspaceRef.current?.base.revision || '',
      beforeAnchor: () => noteCallbacks.current.saveAnnotations(),
      navigate: (id, anchor) => noteCallbacks.current.navigateAnchor(id, anchor),
      onStatus: setNoteStatus,
    });
    return () => graph.destroy();
  }, [paperId, sourceSha256, workspaceRef]);

  function captureSelection({ pageNumber, element, viewport, point, pages }: PdfPageInteraction) {
    hitPicker.dismiss();
    if (noteStatus.busy || conflict) return;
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
      const half = Math.min(150, Math.max(105, Math.floor((documentBounds.width - 16) / 2)));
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
    { captureSelection, areaMode, inkOpen, inkTool },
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
  });

  const glossInNotes = glossInSidebar(glossPlacement, window.innerWidth);

  function translateExcerpt() {
    if (!excerpt || excerptQuote === null) return;
    if (glossInNotes) {
      setNotesOpen(true);
      setReadingTab('annotations');
    }
    void startGloss(
      { paperId, quote: excerptQuote, context: '', anchor: structuredClone(excerpt) },
      setGloss,
    );
  }

  /** 查: the whole selection, or one word of it the translation named. */
  function lookupExcerpt(term?: string) {
    const quote = gloss && term ? gloss.quote : excerptQuote;
    const anchor = gloss && term ? gloss.anchor : excerpt && structuredClone(excerpt);
    if (quote === null || !anchor) return;
    if (glossInNotes) {
      setNotesOpen(true);
      setReadingTab('annotations');
    }
    void startLookup({ paperId, quote, anchor, term, here: pdf ? hereInPdf : undefined }, setGloss);
  }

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

  function jumpToLookupHit(hit: LookupHit) {
    if (hit.page) {
      track('reader.gloss.jump');
      changePage(hit.page);
    }
  }

  /** 留: the selection becomes a purple highlight whose note is the translation. */
  function keepGloss() {
    const current = workspaceRef.current;
    const translation = gloss?.translation;
    if (!current || !gloss || translation?.status !== 'done') return;
    if (busy || pendingSave.current || noteStatus.busy || conflict) return;
    try {
      const ids = gloss.anchor.map(() => crypto.randomUUID());
      const now = new Date().toISOString();
      const document = updateHighlight(
        addHighlights(current.document, gloss.anchor, ids, now, GLOSS_COLOR),
        ids[0],
        { comment: glossComment(gloss.quote, translation.result) },
        now,
      );
      store.replaceWorkspace({ ...current, document });
      track('reader.gloss.keep');
      setSelectedId(ids[0]);
      setGloss(null);
      setExcerpt(null);
      window.getSelection()?.removeAllRanges();
      setMessage('已留成紫色高亮，译文在批注里。');
      void saveAnnotations().catch(() => {});
    } catch (error) {
      setAnnotationError((error as Error).message);
    }
  }

  /** 审读: the highlight an adopted candidate is written on (the parsed block's box). */
  async function saveCandidateHighlight(candidate: ReviewCandidate) {
    const current = workspaceRef.current;
    const position = candidate.source.position;
    if (!current || !position || busy || pendingSave.current || noteStatus.busy || conflict)
      return null;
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
    if (window.innerWidth <= 900) setNotesOpen(false);
    if (source.position) {
      const live = source.annotationId
        ? workspaceRef.current?.document.annotations.find((item) => item.id === source.annotationId)
        : undefined;
      const inferredType =
        source.kind === 'figure' && !source.quote ? 'image' : live?.type || 'highlight';
      const error = navigateAnchor(null, {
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
    if (!selected) return;
    updateHighlightRangeById(selected.id);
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
    if (event.shiftKey || areaMode || conflict || noteStatus.busy) return;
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
    annotation: NativeAnnotation | NoteGraphAnchor,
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
    <section
      className="paper-reader"
      aria-label="原文阅读与个人笔记"
      onKeyDown={(event) => {
        const target = event.target instanceof HTMLElement ? event.target : null;
        const selection = window.getSelection();
        const hasTextSelection = !!selection && !selection.isCollapsed;
        const blocked = busy || !!pendingSave.current || noteStatus.busy || conflict;
        const action = readerShortcutAction({
          key: event.key,
          ctrl: event.ctrlKey,
          meta: event.metaKey,
          alt: event.altKey,
          shift: event.shiftKey,
          repeat: event.repeat,
          composing: event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229,
          prevented: event.defaultPrevented,
          active,
          inReader: !!target && event.currentTarget.contains(target),
          editing: !!target?.closest(
            'input, textarea, select, [contenteditable]:not([contenteditable="false"])',
          ),
          interactive: !!target?.closest('button, a, [role="button"], [role="separator"], summary'),
          canSave: !!workspace && !blocked,
          canHighlight: !!workspace && !!excerpt && hasTextSelection && !blocked,
          canEdit: !!selected && !!selectedPolicy && !selectedPolicy.readOnlyReason && !blocked,
          canDelete:
            !!selected &&
            !!selectedPolicy &&
            !selectedPolicy.readOnlyReason &&
            !selectedPolicy.deleteDisabledReason &&
            !blocked,
          hasTextSelection,
          canTranslate: !!excerpt && hasTextSelection,
          canKeepGloss: gloss?.translation?.status === 'done' && !blocked,
          canCancel:
            areaMode ||
            !!materialCapture ||
            !!excerpt ||
            (hasTextSelection && !!pane.current?.contains(selection?.anchorNode ?? null)),
        });
        if (!action) return;
        event.preventDefault();
        if (action === 'save') void saveAnnotations().catch(() => {});
        if (action === 'highlight') createHighlight(HIGHLIGHT_COLORS[0].color);
        if (action.startsWith('highlight-')) {
          const color = HIGHLIGHT_COLORS[Number(action.slice(-1)) - 1]?.color;
          if (color) createHighlight(color);
        }
        if (action === 'toggle-notes') setNotesOpen(!notesOpen);
        if (action === 'translate') translateExcerpt();
        if (action === 'lookup') lookupExcerpt();
        if (action === 'keep-gloss') keepGloss();
        if (action === 'edit') {
          setNotesOpen(true);
          setReadingTab('annotations');
          setFocusComment(true);
        }
        if (action === 'delete' && selected) deleteHighlight(selected.id);
        if (action === 'cancel') {
          setAreaMode(false);
          cancelMaterialCapture();
          setExcerpt(null);
          setSelectionPlacement(null);
          if (pane.current?.contains(selection?.anchorNode ?? null)) selection?.removeAllRanges();
          setMessage('已取消选区，恢复文字阅读。');
        }
      }}
    >
      <div className="paper-reader-toolbar" role="toolbar" aria-label="PDF 阅读工具">
        <div className="paper-reader-pages">
          <ReaderPageControls
            page={page}
            pageCount={pageCount}
            zoom={zoom}
            onChangePage={changePage}
            onZoomChange={applyZoom}
          />
          {hasCanonicalParse && (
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
          )}
        </div>
        <div className="paper-reader-actions">
          <span
            className={`paper-reader-sync ${dirty || annotationError ? 'needs-attention' : ''}`}
            role="status"
            title={syncMessage}
          >
            <ReaderIcon
              name={
                busy ? 'clock' : dirty || annotationError ? 'alert' : !workspace ? 'clock' : 'check'
              }
            />
            <span className="reader-sr-only">{syncMessage}</span>
          </span>
          <button
            type="button"
            className="reader-icon-button"
            aria-label={inkOpen ? '关闭画笔标注' : '画笔标注'}
            aria-pressed={inkOpen}
            disabled={readerViewMode === 'parsed'}
            title={inkOpen ? '关闭画笔标注栏' : '画笔与荧光笔标注'}
            onClick={() => {
              setInkOpen((open) => {
                const next = !open;
                if (next) {
                  setAreaMode(false);
                  cancelMaterialCapture();
                  setExcerpt(null);
                  window.getSelection()?.removeAllRanges();
                  setInkTool((cur) => (cur === 'select' ? 'pen' : cur));
                }
                return next;
              });
            }}
          >
            <svg viewBox="0 0 18 18" width="16" height="16" aria-hidden="true" fill="none">
              <path
                d="M12.6 2.8L15.2 5.4L6.3 14.3L3 15L3.7 11.7L12.6 2.8Z"
                stroke="currentColor"
                strokeWidth="1.45"
                strokeLinejoin="round"
              />
            </svg>
          </button>
          <button
            className="reader-icon-button"
            aria-label={areaMode ? '恢复文字选择' : '框选区域'}
            aria-pressed={areaMode}
            disabled={!workspace || busy || noteStatus.busy || conflict}
            title="拖框保存图表或扫描区域"
            onClick={() => {
              setInkOpen(false);
              setAreaMode((value) => !value);
              setExcerpt(null);
              window.getSelection()?.removeAllRanges();
            }}
          >
            <ReaderIcon name="region" />
          </button>
          <button
            className={`reader-icon-button ${noteStatus.error ? 'needs-attention' : ''}`}
            aria-label={notesOpen ? '收起阅读侧栏' : '打开文档研读与笔记'}
            aria-expanded={notesOpen}
            aria-controls={`paper-notes-${paperId}`}
            title={noteStatus.error || (notesOpen ? '收起阅读侧栏' : '打开文档研读与笔记')}
            onClick={() => setNotesOpen((open) => !open)}
          >
            <ReaderIcon name="notes" />
          </button>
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
          <ReaderToolsPopover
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
          />
        </div>
      </div>
      {machineNotice && (
        <p className="machine-text-notice" role="status">
          {machineNotice}
        </p>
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
      <ReaderSplitLayout
        open={notesOpen}
        panelId={`paper-notes-${paperId}`}
        onClose={() => setNotesOpen(false)}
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
            onPointerDown={(event) => {
              if (event.button !== undefined && event.button !== 0) return;
              const target = event.target instanceof HTMLElement ? event.target : null;
              if (
                target?.closest(
                  'input, textarea, select, button, a, [contenteditable]:not([contenteditable="false"])',
                )
              )
                return;
              // Focus before selection starts; focusing after pointerup could destroy the new range.
              event.currentTarget.focus({ preventScroll: true });
            }}
            onContextMenu={openContextMenu}
          >
            {inkOpen && readerViewMode !== 'parsed' && (
              <div className="pdf-ink-sticky-slot">
                <PdfInkToolbar
                  className="pdf-ink-toolbar"
                  tool={inkTool}
                  onToolChange={setInkTool}
                  color={activeInkColor}
                  onColorChange={(nextColor) => {
                    if (inkTool === 'highlighter') setHlColor(nextColor);
                    else setPenColor(nextColor);
                  }}
                  width={activeInkWidth}
                  onWidthChange={(nextWidth) => {
                    if (inkTool === 'highlighter') setHlWidth(nextWidth);
                    else setPenWidth(nextWidth);
                  }}
                  currentPage={page}
                  pageStrokeCount={ink.strokes.filter((s) => s.page === page).length}
                  canUndo={ink.canUndo}
                  canRedo={ink.canRedo}
                  saving={ink.saving}
                  saveError={ink.saveError}
                  onUndo={ink.undo}
                  onRedo={ink.redo}
                  onClearPage={() => ink.clearPage(page)}
                  onClose={() => setInkOpen(false)}
                />
              </div>
            )}
            {pdfError ? (
              <p className="error" role="alert">
                {pdfError}。仍可通过上方链接打开原文并保留自由笔记。
              </p>
            ) : (
              <Document
                file={`/api/papers/${encodeURIComponent(paperId)}/pdf?sha256=${sourceSha256}`}
                loading={<p className="empty">正在打开 PDF…</p>}
                onLoadSuccess={(document) => {
                  if (document.numPages !== pageCount)
                    setPdfError('PDF 页数与保存的文献身份不一致');
                  else setPdf(document);
                }}
                onLoadError={(error) => setPdfError(error.message)}
                onItemClick={({ pageNumber }) => changePage(pageNumber)}
              >
                {pdf && (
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
                      !noteStatus.busy &&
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
                              disabled={busy || noteStatus.busy || conflict}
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
                              onCaptureInbox={(ann) =>
                                captureToInbox(
                                  sourceFromAnnotation(ann),
                                  ann.comment?.trim() || `第 ${pageNumber} 页图表框选`,
                                  ann.comment || `p.${pageNumber} 框选区域`,
                                  '已将框选区域收入 L0 原子收件箱。',
                                )
                              }
                              onSendToGuide={(ann) =>
                                sendSourceToGuide(sourceFromAnnotation(ann), true)
                              }
                            />
                          )}
                          <PdfInkPageOverlay
                            pageNumber={pageNumber}
                            width={viewport.width}
                            height={viewport.height}
                            strokes={ink.strokes}
                            activeTool={inkOpen ? inkTool : null}
                            color={activeInkColor}
                            strokeWidth={activeInkWidth}
                            onAddStroke={ink.addStroke}
                            onEraseStrokeIds={ink.eraseStrokeIds}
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
              disabled={noteStatus.busy || conflict || (busy && !pendingSave.current)}
              onDismiss={hitPicker.dismiss}
              onSelect={(id) => {
                hitPicker.choose(id, (choice) => void selectAnnotation(choice, 'pdf'));
              }}
            />
          )}
          {contextMenu && (
            <PdfContextMenu
              menu={contextMenu}
              onMarkProblem={(annotation, severity) => {
                setNotesOpen(true);
                setReadingTab('annotations');
                mark(annotation.id, severity).catch((failure: Error) =>
                  setMessage(failure.message),
                );
              }}
              document={workspace?.document || null}
              disabled={!workspace || busy || noteStatus.busy || conflict}
              onSelectActiveAnnotation={(id) => {
                setSelectedId(id);
                setContextMenu((prev) =>
                  prev && prev.kind === 'annotation' ? { ...prev, activeId: id } : prev,
                );
              }}
              onCreateHighlight={(color, openComment) => {
                if (createHighlight(color, openComment) && openComment) setFocusComment(true);
              }}
              onUpdateHighlightRange={(targetId, targetExcerpt) =>
                updateHighlightRangeById(targetId, targetExcerpt)
              }
              onLinkSelectionToGuide={(createClaim) =>
                sendSelectionToSynthesis(Boolean(createClaim))
              }
              onCaptureSelectionToInbox={captureSelectionToInbox}
              onCopySelectionText={(text) => {
                void copyTextToClipboard(text).then((copied) => {
                  setMessage(
                    copied ? '已复制选区纯净文字。' : '浏览器剪贴板不可用，请按 Ctrl/⌘ + C 复制。',
                  );
                });
              }}
              onPatchAnnotation={(id, patch) => editHighlight(id, patch)}
              onLinkAnnotationToGuide={(annotation, createClaim) => {
                setSelectedId(annotation.id);
                setNotesOpen(true);
                if (createClaim) {
                  promoteAnnotationToClaim(annotation);
                } else {
                  if (!isSynthesisTab(readingTab)) {
                    setReadingTab('framework');
                  }
                  setMessage('已选中该标注并展开梳理面板；可在任意字段点击「＋ 关联当前原文」。');
                }
              }}
              onCaptureAnnotationToInbox={(annotation) =>
                captureToInbox(
                  sourceFromAnnotation(annotation),
                  annotation.comment?.trim() || undefined,
                  annotation.text || annotation.comment || '',
                  '已将该标注收入 L0 原子收件箱（可在「梳理 → 框架」查看或升格）。',
                )
              }
              onFocusAnnotationComment={(annotation) => {
                setSelectedId(annotation.id);
                setNotesOpen(true);
                setReadingTab('annotations');
                setFocusComment(true);
              }}
              onDeleteAnnotation={(id) => deleteHighlight(id)}
              onDismiss={() => setContextMenu(null)}
            />
          )}
          {excerpt && !contextMenu && (
            <PdfSelectionPill
              excerpt={excerpt}
              selectionPlacement={selectionPlacement}
              disabled={!workspace || busy || noteStatus.busy || conflict}
              canUpdateRange={canUpdateRange}
              onCreateHighlight={(color) => createHighlight(color)}
              onComment={() => {
                if (createHighlight(HIGHLIGHT_COLORS[0].color, true)) setFocusComment(true);
              }}
              onUpdateRange={updateSelectedHighlightRange}
              onCopy={() => {
                const text = excerpt.map((part) => part.text).join('\n');
                void copyTextToClipboard(text).then((copied) => {
                  setMessage(copied ? '已复制选区文本。' : '浏览器阻止了剪贴板写入。');
                });
              }}
              onTranslate={translateExcerpt}
              onLookup={() => lookupExcerpt()}
              onCaptureInbox={captureSelectionToInbox}
              onSendToSynthesis={() => sendSelectionToSynthesis()}
              onDismiss={() => setExcerpt(null)}
              gloss={
                gloss &&
                !glossInNotes &&
                gloss.quote === excerptQuote && (
                  <PillGloss
                    gloss={gloss}
                    keepDisabled={!workspace || busy || noteStatus.busy || conflict}
                    onKeep={keepGloss}
                    onLookupTerm={lookupExcerpt}
                    onJump={jumpToLookupHit}
                  />
                )
              }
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
        <aside
          id={`paper-notes-${paperId}`}
          className="paper-reader-notes reading-guide"
          hidden={!notesOpen}
          aria-label="文档研读与笔记侧栏"
        >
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
            pdf={pdf}
            incomingSelection={guideSelection}
            incomingAnnotationClaim={incomingAnnotationClaim}
            incomingInboxCapture={incomingInboxCapture}
            incomingWebSource={incomingMaterialSource}
            outline={
              <PdfOutlinePanel
                pdf={pdf}
                currentPage={page}
                pageCount={pageCount}
                annotations={visible}
                onNavigate={(nextPage, fraction = 0) => {
                  changePage(nextPage, fraction);
                  if (typeof window !== 'undefined' && window.innerWidth <= 900) {
                    setNotesOpen(false);
                  }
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
                onCaptureInbox={(item) =>
                  captureToInbox(
                    item.source,
                    item.label,
                    item.excerpt,
                    `已将 ${item.label} 收入 L0 原子收件箱。`,
                  )
                }
                onSendToGuide={(item) => sendSourceToGuide(item.source, false)}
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
                <AnnotationFilterBar
                  annotations={visible}
                  filter={markFilter}
                  onFilterChange={setMarkFilter}
                />
                {gloss && glossInNotes && (
                  <GlossCard
                    gloss={gloss}
                    keepDisabled={!workspace || busy || noteStatus.busy || conflict}
                    onKeep={keepGloss}
                    onLookupTerm={lookupExcerpt}
                    onJump={jumpToLookupHit}
                    onDismiss={() => setGloss(null)}
                  />
                )}
                {excerpt && !(gloss && glossInNotes) && (
                  <SelectionExcerptCard
                    excerpt={excerpt}
                    saveDisabled={!workspace || busy || noteStatus.busy}
                    updateDisabled={!workspace || busy || noteStatus.busy || conflict}
                    canUpdateRange={canUpdateRange}
                    onSave={() => createHighlight(HIGHLIGHT_COLORS[0].color)}
                    onUpdateRange={updateSelectedHighlightRange}
                    onSendToSynthesis={() => sendSelectionToSynthesis()}
                    onDismiss={() => setExcerpt(null)}
                  />
                )}
                <AnnotationSidebarList
                  annotations={filterAnnotations(visible, markFilter)}
                  selectedId={selectedId}
                  active={notesOpen && readingTab === 'annotations'}
                  busy={(busy && !pendingSave.current) || noteStatus.busy || conflict}
                  onSelect={(annotation) => {
                    void selectAnnotation(annotation.id);
                  }}
                  onClearSelection={() => {
                    void selectAnnotation(null);
                  }}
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
                      busy={busy || noteStatus.busy || conflict}
                      {...selectedPolicy}
                      onChange={editHighlight}
                      onDelete={deleteHighlight}
                      onBlur={() => {
                        void saveAnnotations().catch(() => {});
                      }}
                    />
                    <AnnotationSynthesisBridge
                      disabled={busy || noteStatus.busy || conflict}
                      onPromoteToClaim={() => promoteAnnotationToClaim(selected)}
                      onOpenTab={setReadingTab}
                    />
                  </>
                )}
                <details className="reading-free-notes">
                  <summary>随手自由笔记</summary>
                  <p className="muted">
                    可自由记录，也可关联当前高亮。原文摘录和你的解释分别保存。
                  </p>
                  <p role="status">
                    {noteStatus.busy
                      ? '正在处理笔记…'
                      : noteStatus.error
                        ? '笔记操作失败，编辑内容仍保留'
                        : '笔记每次保存均保留历史版本'}
                  </p>
                  <div className="paper-note-graph" ref={notesElement} data-active={active} />
                </details>
              </section>
            }
            onOpenSource={openReadingSource}
          >
            {null}
          </ReadingGuide>
        </aside>
      </ReaderSplitLayout>
      {figureEditor && (
        <Suspense fallback={null}>
          <FigureEditorDialog
            paperId={paperId}
            target={figureEditor.target}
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
            onCaptureInbox={(summary) =>
              captureToInbox(
                figureEditor.source,
                figureEditor.target.title,
                summary,
                '已将图片标注收入 L0 原子收件箱。',
              )
            }
            onSendToGuide={(summary) => {
              sendSourceToGuide({ ...figureEditor.source, quote: summary }, true);
              setFigureEditor(null);
            }}
          />
        </Suspense>
      )}
    </section>
  );
}
