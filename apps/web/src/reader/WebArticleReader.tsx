import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from 'react';
import { api } from '../app/api';
import { copyTextToClipboard } from '../app/clipboard';
import { formatBadgeInfo } from '../library/library-state';
import { useFormatPlugins } from '../library/useFormatPlugins';
import {
  ReaderShell,
  closeSidebarOnNarrow,
  focusReaderPane,
  useReaderMessage,
} from './ReaderShell';
import { ReadingGuide } from '../guide/ReadingGuide';
import { ObjectStreamPanel } from '../guide/ObjectStreamPanel';
import type { StreamHighlightItem } from '../guide/object-canvas';
import { InfiniteObjectCanvas } from '../guide/InfiniteObjectCanvas';
import type { ReadingSource, ReadingTab } from '../guide/reading-guide';
import { DocumentMaterialsPanel } from './DocumentMaterialsPanel';
import {
  extractPdfParsedMaterials,
  extractWebMaterials,
  materialSemanticKey,
  type DocumentMaterialItem,
  type MaterialKind,
  type PdfParsedMaterialPayload,
} from './document-materials';
import type { FigureEditorTarget } from './FigureEditorDialog';
import {
  buildPdfCropUrl,
  sanitizeTargetKey,
  type ImageAnnotationOverlay,
} from './figure-editor-state';
import { flowTypographyVars, useFlowTypography } from './flow-typography';
import { MemoWebBlockRow } from './WebArticleBlocks';
import { WebHighlightsPanel, WebOutlinePanel } from './WebArticlePanels';
import { WebArticleToolbar } from './WebArticleToolbar';
import { webFigureTargetKey } from './WebInlineFigure';
import { askSendToCanvas } from '../app/SendToCanvas';
import { WebContextMenu, WebSelectionPopover } from './WebSelectionMenus';
import { GLOSS_COLOR, GlossCard, PillGloss } from './SelectionGloss';
import { useSelectionGloss } from './useSelectionGloss';
import { goTo, settleHere, type ReadingPlace } from './reading-place';
import { useReadingPlace } from './useReadingPlace';
import { useReadingProgress } from './useReadingProgress';
import { useFlowPlace, type FlowTopPlace } from './useFlowPlace';
import { useWebSelection } from './useWebSelection';
import { useReaderSidebar } from './useReaderSidebar';
import { ConversationMentions, KeptConversations } from '../agent/KeptConversations';
import { useKeptConversations } from '../agent/kept-conversations';
import {
  InkUnreadNotice,
  PdfInkPageOverlay,
  PdfInkToolbar,
  useReaderInk,
  type InkSurface,
} from './PdfInkLayer';
import './paper-reader.css';
import './parsed-document-view.css';
import './pdf-context-menu.css';
import './pdf-text-search.css';
import './web-article-reader.css';
import { CritiqueMarks } from '../critique/CritiqueMarks';
import { useCritique } from '../critique/critique';
import { CritiquePanel } from '../critique/CritiquePanel';
import { useReview, type ReviewCandidate } from '../critique/review';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import '../guide/reading-guide.css';
import '../guide/object-canvas.css';
import {
  activeHeadingIndex,
  blockPlainText,
  buildSelector,
  buildWebOutline,
  createFlowProgressionIndex,
  resolveBlockSelectionOffsets,
  webHighlightToReadingSource,
  webSelectionToReadingSource,
  type WebBlock,
  type WebHighlight,
  type WebSnapshot,
} from './web-article-state';

const FigureEditorDialog = lazy(() =>
  import('./FigureEditorDialog').then((mod) => ({ default: mod.FigureEditorDialog })),
);

const EMPTY_HIGHLIGHTS: WebHighlight[] = [];
/** Blocks around the opening fold stay eager; blocks outside it use `content-visibility: auto`. */
const DEFER_THRESHOLD_BLOCKS = 40;
const INITIAL_FOLD_RADIUS = 14;

type Props = {
  paperId: string;
  title: string;
  sourceSha256: string;
  guideSourceSha256?: string;
  guidePageCount?: number;
  renderMath?: boolean;
  hasCompanionPdf?: boolean;
  onJumpToPdfPage?: (page: number) => void;
  onOpenPaper?: (paperId: string, place?: ReadingPlace) => void;
  onNavigationBlockedChange?: (blocked: boolean) => void;
  immersive?: boolean;
  onToggleImmersive?: () => void;
};

/** One reader per document identity: a web version synced again is another document to keep. */
export function WebArticleReader(props: Props) {
  return <WebArticleDocument key={`${props.paperId}:${props.sourceSha256}`} {...props} />;
}

function WebArticleDocument({
  paperId,
  title,
  sourceSha256,
  guideSourceSha256,
  guidePageCount,
  renderMath = true,
  hasCompanionPdf = false,
  onJumpToPdfPage,
  onOpenPaper,
  onNavigationBlockedChange,
  immersive = false,
  onToggleImmersive,
}: Props) {
  const [snapshot, setSnapshot] = useState<WebSnapshot | null>(null);
  const { critique, error: critiqueError, mark, focusRequest } = useCritique(paperId);
  const review = useReview(paperId);
  const kept = useKeptConversations(paperId);
  const [pdfSharedMaterials, setPdfSharedMaterials] = useState<DocumentMaterialItem[]>([]);
  const [highlights, setHighlights] = useState<WebHighlight[]>([]);
  const [selectedHlId, setSelectedHlId] = useState<string | null>(null);
  const [focusCommentId, setFocusCommentId] = useState<string | null>(null);
  const [inlineEditingHlId, setInlineEditingHlId] = useState<string | null>(null);
  const [inlineDraftComment, setInlineDraftComment] = useState('');
  const [showInlineNotes, setShowInlineNotes] = useState(true);
  const [flashingHlId, setFlashingHlId] = useState<string | null>(null);
  const [flashingBlockId, setFlashingBlockId] = useState<string | null>(null);
  const { notesOpen, setNotesOpen, readingTab, setReadingTab } = useReaderSidebar();

  // Where reading left off (block, how far into it, zoom), kept like a PDF's page.
  const identity = useMemo(
    () => ({ paperId, sourceSha256, pageCount: 1, blocks: true }),
    [paperId, sourceSha256],
  );
  const { zoom, setZoom, navigation, onReadingPosition, beginReading, progressNotice } =
    useReadingProgress(identity, true);
  const [typography, setTypography] = useFlowTypography();

  const [currentSectionIdx, setCurrentSectionIdx] = useState(0);
  const [progression, setProgression] = useState<number | null>(null);
  const [rawMathBlocks, setRawMathBlocks] = useState<Set<string>>(() => new Set());
  const [incomingWebSource, setIncomingWebSource] = useState<{
    id: string;
    source: ReadingSource;
    autoCreateClaim?: boolean;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useReaderMessage();
  const [guideBlocked, setGuideBlocked] = useState(false);
  const [imageOverlays, setImageOverlays] = useState<Record<string, ImageAnnotationOverlay>>({});
  const [figureEditor, setFigureEditor] = useState<{
    target: FigureEditorTarget;
    source: ReadingSource;
  } | null>(null);

  const scrollRef = useRef<HTMLDivElement>(null);
  const articleRef = useRef<HTMLElement>(null);
  const [canvasSize, setCanvasSize] = useState({ width: 780, height: 1000 });
  const blockElsRef = useRef<Map<string, HTMLElement>>(new Map());
  const commentRefs = useRef<Map<string, HTMLTextAreaElement>>(new Map());
  const inlineTextareaRef = useRef<HTMLTextAreaElement>(null);
  const skipInlineBlurSaveRef = useRef(false);
  /** The inline box that already got the caret when it opened. */
  const inlineOpenedRef = useRef<string | null>(null);
  const savedCommentsRef = useRef<Map<string, string>>(new Map());
  const flashTimerRef = useRef<number | null>(null);
  const hlVersionRef = useRef(0);
  const persistBusyRef = useRef(false);
  const clearSelectionRef = useRef<() => void>(() => {});

  const webInkSurface: InkSurface = useMemo(
    () => (hasCompanionPdf ? { kind: 'companion_web' } : { kind: 'web_document' }),
    [hasCompanionPdf],
  );
  const ink = useReaderInk({
    paperId,
    onOpen: () => {
      clearSelectionRef.current();
      window.getSelection()?.removeAllRanges();
    },
  });
  const hasWebInkStrokes = ink.hasStrokesOn(webInkSurface);
  const inkSurfaceActive = ink.open || hasWebInkStrokes;
  const layoutKey = `${typography.lineHeight}:${typography.pageWidth}:${inkSurfaceActive ? 'ink' : 'flow'}`;

  const loadAll = useCallback(async () => {
    setError('');
    try {
      const [snap, hlEnvelope, imgAnnEnvelope, sharedEnvelope] = await Promise.all([
        api<WebSnapshot>(`/papers/${encodeURIComponent(paperId)}/web-snapshot`),
        api<{ version: number; highlights: WebHighlight[] }>(
          `/papers/${encodeURIComponent(paperId)}/web-highlights`,
        ),
        api<{ items?: Record<string, { overlay: ImageAnnotationOverlay }> }>(
          `/papers/${encodeURIComponent(paperId)}/image-annotations`,
        ).catch((): { items?: Record<string, { overlay: ImageAnnotationOverlay }> } => ({
          items: {},
        })),
        hasCompanionPdf
          ? api<{ items?: PdfParsedMaterialPayload[] }>(
              `/papers/${encodeURIComponent(paperId)}/parse-result?format=materials`,
            ).catch((): { items?: PdfParsedMaterialPayload[] } => ({ items: [] }))
          : Promise.resolve<{ items?: PdfParsedMaterialPayload[] }>({ items: [] }),
      ]);
      setSnapshot(snap);
      setPdfSharedMaterials(
        hasCompanionPdf ? extractPdfParsedMaterials(sharedEnvelope?.items || []) : [],
      );
      setHighlights(hlEnvelope.highlights);
      savedCommentsRef.current = new Map(
        hlEnvelope.highlights.map((item) => [item.id, item.comment]),
      );
      hlVersionRef.current = hlEnvelope.version;
      const nextOverlays: Record<string, ImageAnnotationOverlay> = {};
      for (const [key, entry] of Object.entries(imgAnnEnvelope?.items || {})) {
        if (entry?.overlay) nextOverlays[key] = entry.overlay;
      }
      setImageOverlays(nextOverlays);
    } catch (failure) {
      setError((failure as Error).message);
    }
  }, [paperId, hasCompanionPdf]);

  useEffect(() => {
    void loadAll();
    return () => {
      if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    };
  }, [loadAll]);

  const navBlocked = guideBlocked || busy || ink.saving;

  // Measure the article SVG ink overlay only while ink is open or strokes exist on this surface,
  // so `content-visibility: auto` height unlocks never trigger full-book re-renders during scroll.
  useEffect(() => {
    if (!inkSurfaceActive) return;
    const el = articleRef.current;
    if (!el) return;
    const measure = () => {
      const w = Math.max(1, el.offsetWidth);
      const h = Math.max(1, el.offsetHeight);
      setCanvasSize((prev) =>
        prev.width === w && prev.height === h ? prev : { width: w, height: h },
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [inkSurfaceActive, snapshot, zoom, layoutKey, renderMath, rawMathBlocks]);

  useEffect(() => {
    if (!focusCommentId) return;
    const el = commentRefs.current.get(focusCommentId);
    if (el) {
      el.focus({ preventScroll: false });
      el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      setFocusCommentId(null);
    }
  }, [focusCommentId, highlights, notesOpen, readingTab]);

  useEffect(() => {
    if (!inlineEditingHlId) inlineOpenedRef.current = null;
    if (!inlineEditingHlId || busy) return;
    const el = inlineTextareaRef.current;
    if (!el) return;
    const opened = inlineOpenedRef.current !== inlineEditingHlId;
    inlineOpenedRef.current = inlineEditingHlId;
    // Back in after a save, but not when the reader is already writing, here or in another box.
    if (!opened && document.activeElement?.closest('input, textarea, select')) return;
    el.focus({ preventScroll: true });
    const end = el.value.length;
    el.setSelectionRange(end, end);
  }, [inlineEditingHlId, busy, highlights]);

  const persistHighlights = useCallback(
    async (
      next: WebHighlight[],
      noticeText?: string,
      /** Highlights kept from 译 (留): the translation is the machine's, not the reader's words. */
      glossIds: string[] = [],
    ): Promise<boolean> => {
      if (persistBusyRef.current) return false;
      persistBusyRef.current = true;
      setBusy(true);
      setError('');
      try {
        const saved = await api<{ version: number; highlights: WebHighlight[] }>(
          `/papers/${encodeURIComponent(paperId)}/web-highlights`,
          {
            method: 'PUT',
            body: JSON.stringify({
              base_version: hlVersionRef.current,
              highlights: next,
              ...(glossIds.length ? { gloss_ids: glossIds } : {}),
            }),
          },
        );
        setHighlights(saved.highlights);
        savedCommentsRef.current = new Map(saved.highlights.map((item) => [item.id, item.comment]));
        hlVersionRef.current = saved.version;
        if (noticeText) setMessage(noticeText);
        return true;
      } catch (failure) {
        setError((failure as Error).message);
        return false;
      } finally {
        persistBusyRef.current = false;
        setBusy(false);
      }
    },
    [paperId, setMessage],
  );

  const highlightsRef = useRef(highlights);
  highlightsRef.current = highlights;

  const startInlineEdit = useCallback((hl: WebHighlight) => {
    setSelectedHlId(hl.id);
    setInlineDraftComment(hl.comment);
    setInlineEditingHlId(hl.id);
  }, []);

  const stopInlineEdit = useCallback(() => setInlineEditingHlId(null), []);

  const commitInlineComment = useCallback(
    async (hlId: string, nextComment: string) => {
      setInlineEditingHlId((cur) => (cur === hlId ? null : cur));
      const current = highlightsRef.current.find((item) => item.id === hlId);
      if (!current || current.comment === nextComment) return;
      const next = highlightsRef.current.map((item) =>
        item.id === hlId ? { ...item, comment: nextComment } : item,
      );
      await persistHighlights(next, '已保存页内批注。');
    },
    [persistHighlights],
  );

  const showBlock = useCallback((blockId: string) => {
    const el = blockElsRef.current.get(blockId);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setFlashingHlId(null);
    setFlashingBlockId(blockId);
    if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    flashTimerRef.current = window.setTimeout(() => setFlashingBlockId(null), 1600);
  }, []);

  const blockIds = useMemo(() => snapshot?.blocks.map((b) => b.block_id) ?? [], [snapshot]);
  const progressionIndex = useMemo(
    () => createFlowProgressionIndex(snapshot?.blocks ?? []),
    [snapshot],
  );
  const outlineEntries = useMemo(
    () => (snapshot ? buildWebOutline(snapshot.blocks, highlights) : []),
    [snapshot, highlights],
  );
  const outlineBlockIndices = useMemo(
    () => outlineEntries.map((entry) => progressionIndex.indexOf(entry.blockId) ?? 0),
    [outlineEntries, progressionIndex],
  );

  // Latch the opening anchor index per snapshot in state so above-the-fold blocks stay eager on load.
  const [foldAnchor, setFoldAnchor] = useState<{ sha: string; index: number }>({
    sha: '',
    index: 0,
  });
  if (snapshot && foldAnchor.sha !== snapshot.source_sha256) {
    setFoldAnchor({
      sha: snapshot.source_sha256,
      index: navigation.block ? (progressionIndex.indexOf(navigation.block) ?? 0) : 0,
    });
  }
  const initialFoldCenter =
    snapshot && foldAnchor.sha === snapshot.source_sha256
      ? foldAnchor.index
      : navigation.block
        ? (progressionIndex.indexOf(navigation.block) ?? 0)
        : 0;

  const handleTopPlaceChange = useCallback(
    (at: FlowTopPlace | null) => {
      if (!snapshot) {
        setProgression(null);
        return;
      }
      setProgression(at ? progressionIndex.at(at.block, at.fraction, at.atBottom) : 0);
      if (!outlineBlockIndices.length) return;
      const topIdx = at ? (progressionIndex.indexOf(at.block) ?? 0) : 0;
      const baseIdx = activeHeadingIndex(outlineBlockIndices, topIdx, false);
      const nextEntry = outlineEntries[baseIdx + 1];
      const nextEl = nextEntry ? blockElsRef.current.get(nextEntry.blockId) : null;
      const topLine = (scrollRef.current?.getBoundingClientRect().top ?? 0) + 88;
      const nextWithin = Boolean(nextEl && nextEl.getBoundingClientRect().top <= topLine);
      setCurrentSectionIdx(activeHeadingIndex(outlineBlockIndices, topIdx, nextWithin));
    },
    [snapshot, progressionIndex, outlineBlockIndices, outlineEntries],
  );

  const { placeAtTop, go } = useFlowPlace({
    pane: scrollRef,
    blocks: blockElsRef,
    ids: blockIds,
    zoom,
    layoutKey,
    navigation,
    onReadingPosition,
    onTopPlaceChange: handleTopPlaceChange,
    beginReading,
    showBlock,
  });

  const backTo = useReadingPlace({
    paperId,
    title,
    pane: scrollRef,
    ready: Boolean(snapshot),
    // Opening goes where reading left off, not to the last jump made in this tab.
    resumes: true,
    here: () => {
      const at = placeAtTop();
      return at && { block: at.block, offset: at.offset };
    },
    go,
    where: () => '刚才读到的地方',
  });

  /** Every jump in the article goes through here, so every jump can be taken back. */
  const jumpToBlock = useCallback(
    (blockId: string) => {
      if (blockElsRef.current.has(blockId)) goTo(paperId, { block: blockId });
    },
    [paperId],
  );

  function jumpToHighlight(hl: WebHighlight) {
    setSelectedHlId(hl.id);
    jumpToBlock(hl.blockId);
    const escapedId = typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(hl.id) : hl.id;
    const markEl = articleRef.current?.querySelector<HTMLElement>(
      `[data-web-hl-id="${escapedId}"]`,
    );
    if (markEl) {
      markEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setFlashingBlockId(null);
      setFlashingHlId(hl.id);
      if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
      flashTimerRef.current = window.setTimeout(() => setFlashingHlId(null), 1800);
    }
  }

  function handleOpenSource(source: ReadingSource) {
    if (source.annotationId) {
      const targetHl = highlights.find((item) => item.id === source.annotationId);
      if (targetHl) {
        jumpToHighlight(targetHl);
        closeSidebarOnNarrow(() => setNotesOpen(false));
        setMessage(
          source.evidenceState === 'confirmed'
            ? `已定位到锁定的出处（${targetHl.blockId}）。`
            : `已定位到原文高亮（${targetHl.blockId}）。`,
        );
        return;
      }
    }
    if (source.webAnchor?.blockId) {
      jumpToBlock(source.webAnchor.blockId);
      closeSidebarOnNarrow(() => setNotesOpen(false));
      setMessage(
        source.evidenceState === 'confirmed'
          ? `已定位到锁定的出处（${source.webAnchor.blockId}）。`
          : `已定位到原文段落（${source.webAnchor.blockId}）。`,
      );
      return;
    }
    if (onJumpToPdfPage && source.page >= 1) {
      closeSidebarOnNarrow(() => setNotesOpen(false));
      onJumpToPdfPage(source.page);
    }
  }

  const {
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
  } = useWebSelection({
    snapshot,
    highlights,
    inkOpen: ink.open,
    inkTool: ink.tool,
    scrollRef,
    blockElsRef,
    onSelectHighlight: setSelectedHlId,
  });
  clearSelectionRef.current = clearSelection;

  const glossSelection = useMemo(
    () =>
      selection
        ? {
            quote: selection.quote,
            context: selection.fullText.slice(
              Math.max(0, selection.start - 600),
              selection.end + 600,
            ),
            anchor: selection,
          }
        : null,
    [selection],
  );
  const {
    gloss,
    dismiss: dismissGloss,
    translate: translateWebSelection,
    lookup: lookupWebSelection,
    keep: keepGloss,
    canKeep: canKeepGloss,
    inSidebar: glossInNotes,
    jumpToHit: jumpToLookupHit,
  } = useSelectionGloss({
    paperId,
    selection: glossSelection,
    notesOpen,
    readingTab,
    keepDisabled: busy || persistBusyRef.current,
    keepEvent: 'web.gloss.keep',
    jumpEvent: 'web.gloss.jump',
    onJumpHere: (hit) => {
      if (!hit.block_id) return false;
      jumpToBlock(hit.block_id);
      return true;
    },
    onOpenPaper,
    onKeep: (draft, comment) => {
      if (busy || persistBusyRef.current) return;
      const keptItem: WebHighlight = {
        id: crypto.randomUUID(),
        blockId: draft.blockId,
        start: draft.start,
        end: draft.end,
        quote: draft.quote,
        color: GLOSS_COLOR,
        comment,
        ...(draft.lineRange ? { lineRange: draft.lineRange } : {}),
        selector: buildSelector(draft.fullText, draft.start, draft.end),
      };
      clearSelection();
      window.getSelection()?.removeAllRanges();
      setSelectedHlId(keptItem.id);
      void persistHighlights(
        [...highlightsRef.current, keptItem],
        '已留成紫色高亮，译文在批注里。',
        [keptItem.id],
      );
    },
  });

  function copyQuote(text: string, label = '已复制选区纯净文字。') {
    if (!text) return;
    void copyTextToClipboard(text).then((copied) => {
      setMessage(copied ? label : '浏览器剪贴板不可用，请按 Ctrl/⌘ + C 复制。');
    });
  }

  /** Returns the highlight once it is saved. */
  async function createHighlightFromSelection(color: string, openComment = false) {
    if (!selection || busy || persistBusyRef.current) return null;
    const nextItem: WebHighlight = {
      id: crypto.randomUUID(),
      blockId: selection.blockId,
      start: selection.start,
      end: selection.end,
      quote: selection.quote,
      color,
      comment: '',
      ...(selection.lineRange ? { lineRange: selection.lineRange } : {}),
      selector: buildSelector(selection.fullText, selection.start, selection.end),
    };
    clearSelection();
    window.getSelection()?.removeAllRanges();
    setSelectedHlId(nextItem.id);
    const saved = await persistHighlights(
      [...highlights, nextItem],
      openComment ? '高亮已保存，可直接输入页内批注。' : '已保存高亮标注。',
    );
    if (saved && openComment) {
      setShowInlineNotes(true);
      setInlineDraftComment('');
      setInlineEditingHlId(nextItem.id);
    }
    return saved ? nextItem : null;
  }

  /** 审读: the highlight an adopted candidate is written on, at the passage it quotes. */
  async function saveCandidateHighlight(candidate: ReviewCandidate) {
    const blockId = candidate.source.webAnchor?.blockId;
    const block = snapshot?.blocks.find((item) => item.block_id === blockId);
    if (!block || !blockId) return null;
    const fullText = blockPlainText(block);
    const range = resolveBlockSelectionOffsets(fullText, null, candidate.quote) ?? {
      start: 0,
      end: fullText.length,
      quote: fullText,
    };
    const id = crypto.randomUUID();
    const saved = await persistHighlights(
      [
        ...highlights,
        {
          id,
          blockId,
          start: range.start,
          end: range.end,
          quote: range.quote,
          color: HIGHLIGHT_COLORS[0].color,
          comment: '',
          selector: buildSelector(fullText, range.start, range.end),
        },
      ],
      '已采纳：朱批落在原文上，批语可在右侧修改。',
    );
    return saved ? id : null;
  }

  const updateHighlightColor = useCallback(
    (id: string, color: string) => {
      const next = highlightsRef.current.map((item) =>
        item.id === id ? { ...item, color } : item,
      );
      void persistHighlights(next, '已更新高亮颜色。');
    },
    [persistHighlights],
  );

  /** A passage goes to the guide as what is kept of it: a highlight, a figure, a table, a formula. */
  const sendSourceToGuide = useCallback(
    (source: ReadingSource, tab: ReadingTab = 'framework', autoCreateClaim = false) => {
      setIncomingWebSource({ id: crypto.randomUUID(), source, autoCreateClaim });
      setNotesOpen(true);
      setReadingTab(tab);
    },
    [setNotesOpen, setReadingTab],
  );

  const sendHighlightToFramework = useCallback(
    (hl: WebHighlight) => sendSourceToGuide(webHighlightToReadingSource(hl)),
    [sendSourceToGuide],
  );

  /** 「送入专题画布…」 (#54): a highlight; a selection is kept as one first, as for a claim. */
  function sendToCanvas(from: Element | { x: number; y: number }, highlight: WebHighlight | null) {
    const made = highlight
      ? Promise.resolve(highlight)
      : createHighlightFromSelection(HIGHLIGHT_COLORS[0].color);
    askSendToCanvas(from, async () => {
      const kept = await made;
      if (!kept) throw new Error('这段原文没能留下，没有送入');
      return { kind: 'highlight', paperId, objectId: kept.id };
    });
  }

  /** The passage is highlighted first, so the claim rests on something that is kept on the page. */
  async function claimSelection() {
    const kind = selection?.kind;
    const made = await createHighlightFromSelection(HIGHLIGHT_COLORS[0].color);
    if (made)
      sendSourceToGuide(
        { ...webHighlightToReadingSource(made), kind: kind ?? 'text' },
        'details',
        true,
      );
  }

  const deleteHighlight = useCallback(
    (id: string) => {
      setSelectedHlId((cur) => (cur === id ? null : cur));
      void persistHighlights(
        highlightsRef.current.filter((item) => item.id !== id),
        '已删除高亮（已锁定的出处不受影响）。',
      );
    },
    [persistHighlights],
  );

  const highlightsByBlock = useMemo(() => {
    const map = new Map<string, WebHighlight[]>();
    for (const hl of highlights) {
      const list = map.get(hl.blockId) || [];
      list.push(hl);
      map.set(hl.blockId, list);
    }
    return map;
  }, [highlights]);

  const documentMaterials = useMemo(() => {
    const htmlItems = snapshot ? extractWebMaterials(snapshot, paperId) : [];
    if (!hasCompanionPdf || pdfSharedMaterials.length === 0) return htmlItems;
    const covered = new Set(htmlItems.map((i) => materialSemanticKey(i.kind, i.label)));
    const extras: DocumentMaterialItem[] = [];
    for (const pItem of pdfSharedMaterials) {
      const k = materialSemanticKey(pItem.kind, pItem.label);
      if (covered.has(k)) continue;
      covered.add(k);
      const rect = pItem.cropRect || pItem.source.position?.rects?.[0];
      extras.push({
        ...pItem,
        imageSrc:
          pItem.imageSrc ||
          (rect
            ? buildPdfCropUrl(paperId, pItem.page, rect, pItem.kind === 'equation' ? 2 : 1.4)
            : undefined),
        highResImageSrc:
          pItem.highResImageSrc ||
          (rect
            ? buildPdfCropUrl(paperId, pItem.page, rect, pItem.kind === 'equation' ? 3.5 : 3)
            : undefined),
      });
    }
    return [...htmlItems, ...extras];
  }, [snapshot, paperId, hasCompanionPdf, pdfSharedMaterials]);

  const webStreamHighlights = useMemo<StreamHighlightItem[]>(
    () =>
      highlights.map((hl) => ({
        id: hl.id,
        color: hl.color,
        quote: hl.quote,
        comment: hl.comment,
        page: 1,
        locationLabel: hl.lineRange
          ? `${hl.blockId} L${hl.lineRange[0]}-${hl.lineRange[1]}`
          : hl.blockId,
        source: webHighlightToReadingSource(hl),
      })),
    [highlights],
  );

  const jumpToWebMaterial = useCallback(
    (item: DocumentMaterialItem) => {
      const hasBlock =
        Boolean(item.blockId) && Boolean(snapshot?.blocks.some((b) => b.block_id === item.blockId));
      if (hasBlock && item.blockId) {
        jumpToBlock(item.blockId);
        closeSidebarOnNarrow(() => setNotesOpen(false));
        setMessage(`已定位到 ${item.label}（${item.locationLabel}）。`);
      } else if (onJumpToPdfPage && item.page) {
        closeSidebarOnNarrow(() => setNotesOpen(false));
        onJumpToPdfPage(item.page);
      }
    },
    [snapshot, jumpToBlock, onJumpToPdfPage, setNotesOpen, setMessage],
  );

  const handleStartWebCaptureMaterial = useCallback(
    (kind: MaterialKind) => {
      if (hasCompanionPdf && onJumpToPdfPage) {
        onJumpToPdfPage(1);
        setMessage('已切换至伴随 PDF 原文，可自由拖拽框选截图或图表区域。');
        return;
      }
      setReadingTab('materials');
      setMessage(
        `已打开「图表公式」面板，可手动录入${kind === 'equation' ? '公式' : kind === 'table' ? '表格' : '插图'}条目。`,
      );
    },
    [hasCompanionPdf, onJumpToPdfPage, setReadingTab, setMessage],
  );

  const contextHighlight = useMemo(() => {
    if (contextMenu?.kind !== 'annotation') return null;
    return highlights.find((item) => item.id === contextMenu.highlightId) || null;
  }, [contextMenu, highlights]);

  const selectedHighlight = useMemo(
    () => (selectedHlId ? (highlights.find((item) => item.id === selectedHlId) ?? null) : null),
    [highlights, selectedHlId],
  );

  function navigateSection(direction: -1 | 1) {
    if (!outlineEntries.length) return;
    const nextIdx = Math.max(0, Math.min(outlineEntries.length - 1, currentSectionIdx + direction));
    setCurrentSectionIdx(nextIdx);
    settleHere();
    go({ block: outlineEntries[nextIdx].blockId });
  }

  const openFigureBlockEditor = useCallback(
    (
      block: Extract<WebBlock, { kind: 'figure' }>,
      imgSrc: string,
      initialMode: 'inspect' | 'edit' = 'edit',
    ) => {
      if (!imgSrc) return;
      const fullText = blockPlainText(block);
      setFigureEditor({
        target: {
          targetKey: webFigureTargetKey(block),
          imageUrl: imgSrc,
          title: block.caption || block.alt || `插图 ${block.block_id}`,
          subtitle:
            initialMode === 'inspect'
              ? `原材块 ${block.block_id} · 放大预览`
              : `原材块 ${block.block_id} · 非破坏性标注`,
          initialMode,
        },
        source: webSelectionToReadingSource({
          blockId: block.block_id,
          start: 0,
          end: fullText.length,
          fullText,
          kind: 'figure',
        }),
      });
    },
    [],
  );

  const toggleRawMathBlock = useCallback((blockId: string) => {
    setRawMathBlocks((prev) => {
      const next = new Set(prev);
      if (next.has(blockId)) next.delete(blockId);
      else next.add(blockId);
      return next;
    });
  }, []);

  function openMaterialImage(item: DocumentMaterialItem, initialMode: 'inspect' | 'edit') {
    if (!item.imageSrc) return;
    const block = snapshot?.blocks.find(
      (b): b is Extract<WebBlock, { kind: 'figure' }> =>
        b.kind === 'figure' && b.block_id === item.blockId,
    );
    if (block) {
      openFigureBlockEditor(block, item.imageSrc, initialMode);
      return;
    }
    setFigureEditor({
      target: {
        targetKey: sanitizeTargetKey(`block:${item.blockId || item.id}`),
        imageUrl: item.imageSrc,
        title: `${item.label}：${item.title}`,
        subtitle: `原材块 ${item.locationLabel} · ${initialMode === 'inspect' ? '放大预览' : '非破坏性标注'}`,
        initialMode,
      },
      source: item.source,
    });
  }

  const outlinePanel = (
    <WebOutlinePanel
      outlineEntries={outlineEntries}
      currentSectionIdx={currentSectionIdx}
      onJump={(idx, blockId) => {
        setCurrentSectionIdx(idx);
        jumpToBlock(blockId);
        closeSidebarOnNarrow(() => setNotesOpen(false));
      }}
      onJumpMark={jumpToHighlight}
    />
  );

  const annotationsPanel = (
    <>
      <KeptConversations
        paperId={paperId}
        items={kept}
        selectedHighlightId={selectedHlId}
        onJumpHighlight={(id) => {
          const target = highlights.find((item) => item.id === id);
          if (target) jumpToHighlight(target);
        }}
        onJumpPage={
          onJumpToPdfPage &&
          ((next) => {
            closeSidebarOnNarrow(() => setNotesOpen(false));
            onJumpToPdfPage(next);
          })
        }
      />
      {gloss && glossInNotes && (
        <GlossCard
          gloss={gloss}
          keepDisabled={busy}
          onKeep={keepGloss}
          onLookupTerm={lookupWebSelection}
          onJump={jumpToLookupHit}
          onDismiss={dismissGloss}
        />
      )}
      <WebHighlightsPanel
        highlights={highlights}
        selectedHlId={selectedHlId}
        busy={busy}
        renderMath={renderMath}
        commentRefs={commentRefs}
        onSelectHighlight={setSelectedHlId}
        onJump={jumpToHighlight}
        onUpdateColor={updateHighlightColor}
        onCommentChange={(id, comment) =>
          setHighlights((prev) =>
            prev.map((item) => (item.id === id ? { ...item, comment } : item)),
          )
        }
        onCommentBlur={(hl) => {
          if (savedCommentsRef.current.get(hl.id) !== hl.comment) {
            void persistHighlights(highlights, '已保存批注。');
          }
        }}
        onSendToGuide={(hl, tab, autoCreateClaim) =>
          sendSourceToGuide(webHighlightToReadingSource(hl), tab, autoCreateClaim)
        }
        onSendToCanvas={sendToCanvas}
        onDelete={deleteHighlight}
        extra={(hl) => <ConversationMentions items={kept} highlightId={hl.id} />}
      />
      <CritiquePanel
        paperId={paperId}
        critique={critique}
        error={critiqueError}
        focusRequest={focusRequest}
        onJump={(id) => {
          const target = highlights.find((item) => item.id === id);
          if (target) jumpToHighlight(target);
        }}
        review={review}
        onOpenSource={handleOpenSource}
        saveHighlight={saveCandidateHighlight}
      />
    </>
  );

  const { plugins: formatPlugins } = useFormatPlugins();
  const formatBadge = formatBadgeInfo(
    {
      media_kind: 'web',
      source_format: snapshot?.source_format,
    },
    formatPlugins,
  );
  const currentSectionTitle = outlineEntries[currentSectionIdx]?.title || title;
  const articleStyle = useMemo(
    () =>
      ({
        '--web-zoom': zoom,
        ...flowTypographyVars(typography),
      }) as CSSProperties,
    [zoom, typography],
  );
  const shortcutBlocked = busy || persistBusyRef.current;

  return (
    <ReaderShell
      paperId={paperId}
      className="web-reader"
      label="文档与网页阅读器"
      sidebarLabel="网页研读与笔记侧栏"
      notesOpen={notesOpen}
      onCloseNotes={() => setNotesOpen(false)}
      navigationBlocked={navBlocked}
      onNavigationBlockedChange={onNavigationBlockedChange}
      shortcuts={{
        active: !figureEditor,
        hasSelection: Boolean(selection),
        yieldEnterToSelectionTrigger: Boolean(codeLineAnchor),
        canHighlight: Boolean(selection) && !shortcutBlocked,
        canEdit: Boolean(selectedHighlight) && !shortcutBlocked,
        canDelete: Boolean(selectedHighlight) && !shortcutBlocked,
        canTranslate: Boolean(selection),
        canKeepGloss: canKeepGloss && !shortcutBlocked,
        canCancel: Boolean(contextMenu || selection || ink.open),
        onHighlight: (color) => void createHighlightFromSelection(color),
        onToggleNotes: () => setNotesOpen(!notesOpen),
        onTranslate: translateWebSelection,
        onLookup: () => lookupWebSelection(),
        onKeepGloss: keepGloss,
        onComment: () => void createHighlightFromSelection(HIGHLIGHT_COLORS[0].color, true),
        onEdit: () => {
          if (selectedHighlight) {
            setShowInlineNotes(true);
            startInlineEdit(selectedHighlight);
          }
        },
        onDelete: () => {
          if (selectedHighlight) {
            if (inlineEditingHlId === selectedHighlight.id) {
              skipInlineBlurSaveRef.current = true;
              setInlineEditingHlId(null);
            }
            deleteHighlight(selectedHighlight.id);
          }
        },
        onCancel: () => {
          if (contextMenu) {
            setContextMenu(null);
          } else if (selection) {
            setSelection(null);
            setCodeLineAnchor(null);
            window.getSelection()?.removeAllRanges();
          } else if (ink.open) {
            ink.close();
          }
        },
      }}
      toolbar={
        <WebArticleToolbar
          paperId={paperId}
          snapshot={snapshot}
          outlineCount={outlineEntries.length}
          currentSectionIdx={currentSectionIdx}
          currentSectionTitle={currentSectionTitle}
          progression={snapshot ? progression : null}
          typography={typography}
          onTypographyChange={setTypography}
          backTo={backTo}
          zoom={zoom}
          formatBadge={formatBadge}
          busy={busy}
          saving={busy || ink.saving}
          syncError={error || ink.saveError}
          showInlineNotes={showInlineNotes}
          inkOpen={ink.open}
          notesOpen={notesOpen}
          immersive={immersive}
          searchActive={!figureEditor}
          onNavigateSection={navigateSection}
          onZoomChange={setZoom}
          onToggleInlineNotes={() => setShowInlineNotes((prev) => !prev)}
          onToggleInk={ink.toggle}
          onToggleNotes={() => setNotesOpen((prev) => !prev)}
          onToggleImmersive={onToggleImmersive}
          onSearchNavigate={jumpToBlock}
          onReload={() => {
            void loadAll();
            ink.reload();
          }}
        />
      }
      banners={
        <>
          {ink.open && snapshot && <PdfInkToolbar {...ink.toolbarProps(webInkSurface)} />}
          {ink.readError && !ink.open && (
            <InkUnreadNotice error={ink.readError} onReload={ink.reload} />
          )}
          {(error || ink.saveError) && (
            <p className="error" role="alert">
              {error || ink.saveError}
            </p>
          )}
          {message && (
            <p className="paper-reader-hint" role="status">
              {message}
            </p>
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
          sourceSha256={guideSourceSha256 || sourceSha256}
          title={title}
          pageCount={guidePageCount || 1}
          page={1}
          tab={readingTab}
          onTabChange={setReadingTab}
          onClose={() => setNotesOpen(false)}
          onOpenSource={handleOpenSource}
          onProtectionChange={setGuideBlocked}
          pdf={null}
          incomingWebSource={incomingWebSource}
          outline={outlinePanel}
          materialsPanel={
            <DocumentMaterialsPanel
              paperId={paperId}
              items={documentMaterials}
              activeItemId={flashingBlockId}
              onJump={jumpToWebMaterial}
              onInspectImage={(item) => openMaterialImage(item, 'inspect')}
              onEditImage={(item) => openMaterialImage(item, 'edit')}
              onSendToGuide={(item) => sendSourceToGuide(item.source)}
            />
          }
          materialCount={documentMaterials.length}
          materials={documentMaterials}
          highlightItems={webStreamHighlights}
          onJumpMaterial={jumpToWebMaterial}
          onStartCaptureMaterial={handleStartWebCaptureMaterial}
          objectStreamComponent={ObjectStreamPanel}
          infiniteCanvasComponent={InfiniteObjectCanvas}
          annotationsPanel={annotationsPanel}
          annotationCount={highlights.length}
          conversationCount={kept.length}
        />
      }
      overlays={
        figureEditor && (
          <Suspense fallback={null}>
            <FigureEditorDialog
              paperId={paperId}
              target={figureEditor.target}
              onClose={() => setFigureEditor(null)}
              onSendToGuide={(summary) => {
                sendSourceToGuide({ ...figureEditor.source, quote: summary });
                setFigureEditor(null);
              }}
              onSaved={(savedKey, overlay) => {
                setImageOverlays((prev) => {
                  if (
                    overlay.rotation === 0 &&
                    overlay.crop === null &&
                    overlay.shapes.length === 0
                  ) {
                    const next = { ...prev };
                    delete next[savedKey];
                    return next;
                  }
                  return { ...prev, [savedKey]: overlay };
                });
              }}
            />
          </Suspense>
        )
      }
    >
      <section className="web-reader-pane">
        {selection && !contextMenu && (
          <WebSelectionPopover
            selection={selection}
            busy={busy}
            onCreateHighlight={createHighlightFromSelection}
            onCopy={() => copyQuote(selection.quote)}
            onTranslate={translateWebSelection}
            onLookup={() => lookupWebSelection()}
            onDismiss={() => {
              setSelection(null);
              setCodeLineAnchor(null);
            }}
            gloss={
              gloss &&
              !glossInNotes &&
              Object.is(gloss.anchor, selection) && (
                <PillGloss
                  gloss={gloss}
                  keepDisabled={busy}
                  onKeep={keepGloss}
                  onLookupTerm={lookupWebSelection}
                  onJump={jumpToLookupHit}
                />
              )
            }
          />
        )}

        <CritiqueMarks
          problems={critique?.problems ?? []}
          candidates={review.candidates ?? undefined}
        />
        {contextMenu && (
          <WebContextMenu
            menu={contextMenu}
            highlight={contextHighlight}
            disabled={busy}
            onCreateHighlight={createHighlightFromSelection}
            onCopyText={() => {
              const txt =
                contextMenu.kind === 'selection'
                  ? selection?.quote || ''
                  : contextHighlight?.quote || '';
              copyQuote(
                txt,
                contextMenu.kind === 'selection' ? '已复制选区纯净文字。' : '已复制高亮文字。',
              );
            }}
            onLinkHighlight={(hl) => sendSourceToGuide(webHighlightToReadingSource(hl))}
            onClaim={() => {
              if (contextMenu.kind === 'selection') void claimSelection();
              else if (contextHighlight)
                sendSourceToGuide(webHighlightToReadingSource(contextHighlight), 'details', true);
            }}
            onUpdateColor={updateHighlightColor}
            onFocusComment={(id) => {
              const target = highlights.find((item) => item.id === id);
              if (target) {
                setShowInlineNotes(true);
                startInlineEdit(target);
              } else {
                setSelectedHlId(id);
                setNotesOpen(true);
                setReadingTab('annotations');
                setFocusCommentId(id);
              }
            }}
            onMarkProblem={(hl, severity) => {
              mark(hl.id, severity, notesOpen && readingTab === 'annotations').catch(
                (failure: Error) => setError(failure.message),
              );
            }}
            onSendToCanvas={sendToCanvas}
            onDeleteHighlight={(id) => {
              if (inlineEditingHlId === id) {
                skipInlineBlurSaveRef.current = true;
                setInlineEditingHlId(null);
              }
              deleteHighlight(id);
            }}
            onDismiss={() => setContextMenu(null)}
          />
        )}

        <div
          ref={scrollRef}
          tabIndex={0}
          className="web-reader-scroll"
          onPointerDown={focusReaderPane}
          onMouseUp={handleTextMouseUp}
          onTouchEnd={handleTextMouseUp}
          onContextMenu={handleContextMenu}
          onClick={(event) => {
            const el = event.target as HTMLElement | null;
            if (
              !inlineEditingHlId &&
              selectedHlId &&
              !el?.closest('[data-web-hl-id]') &&
              !el?.closest('[data-web-annotation-ui]')
            ) {
              setSelectedHlId(null);
            }
            const domSel = window.getSelection();
            if (
              selection &&
              !selection.lineRange &&
              !el?.closest('.web-code-lineno') &&
              !el?.closest('[data-web-selection-ignore]') &&
              !el?.closest('[data-web-annotation-ui]') &&
              (!domSel || domSel.isCollapsed)
            ) {
              setSelection(null);
            }
          }}
        >
          {snapshot ? (
            <article ref={articleRef} className="web-article-canvas" style={articleStyle}>
              {inkSurfaceActive && (
                <PdfInkPageOverlay
                  {...ink.overlayProps(webInkSurface, canvasSize.width, canvasSize.height)}
                />
              )}
              <header className="web-article-header">
                <h1>{snapshot.title || title}</h1>
                {snapshot.origin_url && (
                  <div className="web-article-meta">
                    <a href={snapshot.origin_url} target="_blank" rel="noreferrer">
                      {snapshot.origin_url} ↗
                    </a>
                  </div>
                )}
              </header>
              {snapshot.blocks.map((block, index) => {
                const blockHighlights = highlightsByBlock.get(block.block_id) || EMPTY_HIGHLIGHTS;
                const hasSelected =
                  selectedHlId !== null && blockHighlights.some((h) => h.id === selectedHlId);
                const hasFlashing =
                  flashingHlId !== null && blockHighlights.some((h) => h.id === flashingHlId);
                const hasInlineEditing =
                  inlineEditingHlId !== null &&
                  blockHighlights.some((h) => h.id === inlineEditingHlId);
                // Keep full eager layout whenever ink is active or saved strokes exist so whole-article
                // normalized `ny` ink coordinates always measure against true document height.
                const deferred =
                  !inkSurfaceActive &&
                  snapshot.blocks.length > DEFER_THRESHOLD_BLOCKS &&
                  Math.abs(index - initialFoldCenter) > INITIAL_FOLD_RADIUS;
                return (
                  <MemoWebBlockRow
                    key={block.block_id}
                    block={block}
                    paperId={paperId}
                    renderMath={renderMath}
                    blockHighlights={blockHighlights}
                    flashing={flashingBlockId === block.block_id}
                    blockSelection={selection?.blockId === block.block_id ? selection : null}
                    selectedHlId={hasSelected ? selectedHlId : null}
                    flashingHlId={hasFlashing ? flashingHlId : null}
                    inlineEditingHlId={hasInlineEditing ? inlineEditingHlId : null}
                    inlineDraftComment={hasInlineEditing ? inlineDraftComment : ''}
                    showInlineNotes={showInlineNotes}
                    busy={busy}
                    rawMath={rawMathBlocks.has(block.block_id)}
                    figureOverlay={
                      block.kind === 'figure' ? imageOverlays[webFigureTargetKey(block)] : undefined
                    }
                    deferred={deferred}
                    blockElsRef={blockElsRef}
                    inlineTextareaRef={inlineTextareaRef}
                    skipInlineBlurSaveRef={skipInlineBlurSaveRef}
                    onSelectHighlight={setSelectedHlId}
                    onCodeLineClick={handleCodeLineClick}
                    onSelectAnchor={selectBlockAnchor}
                    onToggleRawMath={toggleRawMathBlock}
                    onOpenFigureEditor={openFigureBlockEditor}
                    onDraftChange={setInlineDraftComment}
                    onStopEditing={stopInlineEdit}
                    onCommitInline={commitInlineComment}
                    onStartInlineEdit={startInlineEdit}
                    onUpdateColor={updateHighlightColor}
                    onSendToFramework={sendHighlightToFramework}
                    onSendToCanvas={sendToCanvas}
                    onDeleteHighlight={deleteHighlight}
                  />
                );
              })}
            </article>
          ) : !error ? (
            <p className="muted" style={{ textAlign: 'center', padding: '40px' }}>
              正在校验并加载本机网页快照…
            </p>
          ) : null}
        </div>
      </section>
    </ReaderShell>
  );
}
