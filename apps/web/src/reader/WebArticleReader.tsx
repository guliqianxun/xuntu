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
import type { CSSProperties } from 'react';
import { api } from '../app/api';
import { copyTextToClipboard } from '../app/clipboard';
import { track } from '../app/usage';
import { formatBadgeInfo } from '../library/library-state';
import { useFormatPlugins } from '../library/useFormatPlugins';
import { ReaderSplitLayout } from './ReaderSplitLayout';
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
import { WebBlockView, WebInlineNotes } from './WebArticleBlocks';
import { WebHighlightsPanel, WebOutlinePanel } from './WebArticlePanels';
import { WebArticleToolbar } from './WebArticleToolbar';
import { webFigureTargetKey } from './WebInlineFigure';
import { WebContextMenu, WebSelectionPopover } from './WebSelectionMenus';
import { GLOSS_COLOR, PillGloss } from './SelectionGloss';
import {
  glossComment,
  placeOfHit,
  startGloss,
  startLookup,
  type Gloss,
  type ShowHit,
} from './selection-gloss';
import { goTo, settleHere, type ReadingPlace } from './reading-place';
import { useReadingPlace } from './useReadingPlace';
import type { WebSelectionDraft } from './web-article-selection';
import { useWebSelection } from './useWebSelection';
import { useReaderSidebar } from './useReaderSidebar';
import { ConversationMentions, KeptConversations } from '../agent/KeptConversations';
import { useKeptConversations } from '../agent/kept-conversations';
import {
  HIGHLIGHTER_WIDTHS,
  INK_COLORS,
  PEN_WIDTHS,
  PdfInkPageOverlay,
  PdfInkToolbar,
  usePdfInkStrokes,
  type InkTool,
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
  blockPlainText,
  buildSelector,
  buildWebOutline,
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

export function WebArticleReader({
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
}: {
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
}) {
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
  const [zoom, setZoom] = useState(1);
  const [currentSectionIdx, setCurrentSectionIdx] = useState(0);
  const [rawMathBlocks, setRawMathBlocks] = useState<Set<string>>(() => new Set());
  const [incomingWebSource, setIncomingWebSource] = useState<{
    id: string;
    source: ReadingSource;
    autoCreateClaim?: boolean;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => setMessage(''), 3500);
    return () => window.clearTimeout(timer);
  }, [message]);
  const [guideBlocked, setGuideBlocked] = useState(false);
  const [imageOverlays, setImageOverlays] = useState<Record<string, ImageAnnotationOverlay>>({});
  const [figureEditor, setFigureEditor] = useState<{
    target: FigureEditorTarget;
    source: ReadingSource;
  } | null>(null);

  // Freehand ink annotation state shared with PaperReader.
  const [inkOpen, setInkOpen] = useState(false);
  const [inkTool, setInkTool] = useState<InkTool>('pen');
  const [penColor, setPenColor] = useState<string>(INK_COLORS[1].color);
  const [hlInkColor, setHlInkColor] = useState<string>(INK_COLORS[4].color);
  const [penWidth, setPenWidth] = useState<number>(PEN_WIDTHS[1]);
  const [hlInkWidth, setHlInkWidth] = useState<number>(HIGHLIGHTER_WIDTHS[1]);
  const ink = usePdfInkStrokes(paperId);
  const webInkPage = hasCompanionPdf ? 0 : 1;
  const activeInkColor = inkTool === 'highlighter' ? hlInkColor : penColor;
  const activeInkWidth = inkTool === 'highlighter' ? hlInkWidth : penWidth;

  const scrollRef = useRef<HTMLDivElement>(null);
  const articleRef = useRef<HTMLElement>(null);
  const [canvasSize, setCanvasSize] = useState({ width: 780, height: 1000 });
  const blockElsRef = useRef<Map<string, HTMLElement>>(new Map());
  const commentRefs = useRef<Map<string, HTMLTextAreaElement>>(new Map());
  const inlineTextareaRef = useRef<HTMLTextAreaElement>(null);
  const skipInlineBlurSaveRef = useRef(false);
  const savedCommentsRef = useRef<Map<string, string>>(new Map());
  const flashTimerRef = useRef<number | null>(null);
  const hlVersionRef = useRef(0);
  const persistBusyRef = useRef(false);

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
  useLayoutEffect(() => {
    onNavigationBlockedChange?.(navBlocked);
    return () => onNavigationBlockedChange?.(false);
  }, [navBlocked, onNavigationBlockedChange]);

  useEffect(() => {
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
  }, [snapshot, zoom, renderMath, rawMathBlocks]);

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
    if (!inlineEditingHlId || busy) return;
    const el = inlineTextareaRef.current;
    if (el) {
      el.focus({ preventScroll: true });
      const end = el.value.length;
      el.setSelectionRange(end, end);
    }
  }, [inlineEditingHlId, busy, highlights]);

  async function persistHighlights(
    next: WebHighlight[],
    noticeText?: string,
    /** Highlights kept from 译 (留): the translation is the machine's, not the reader's words. */
    glossIds: string[] = [],
  ): Promise<boolean> {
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
  }

  function startInlineEdit(hl: WebHighlight) {
    setSelectedHlId(hl.id);
    setInlineDraftComment(hl.comment);
    setInlineEditingHlId(hl.id);
  }

  async function commitInlineComment(hlId: string, nextComment: string) {
    if (inlineEditingHlId !== hlId) return;
    setInlineEditingHlId(null);
    const current = highlights.find((item) => item.id === hlId);
    if (!current || current.comment === nextComment) return;
    const next = highlights.map((item) =>
      item.id === hlId ? { ...item, comment: nextComment } : item,
    );
    await persistHighlights(next, '已保存页内批注。');
  }

  function showBlock(blockId: string) {
    const el = blockElsRef.current.get(blockId);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setFlashingHlId(null);
    setFlashingBlockId(blockId);
    if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    flashTimerRef.current = window.setTimeout(() => setFlashingBlockId(null), 1600);
  }

  const backTo = useReadingPlace({
    paperId,
    title,
    pane: scrollRef,
    ready: Boolean(snapshot),
    here: () => {
      const top = scrollRef.current?.getBoundingClientRect().top ?? 0;
      for (const { block_id } of snapshot?.blocks ?? []) {
        const box = blockElsRef.current.get(block_id)?.getBoundingClientRect();
        if (box && box.bottom > top) return { block: block_id, offset: Math.round(top - box.top) };
      }
      return null;
    },
    go: (place) => {
      const scroll = scrollRef.current;
      const el = 'block' in place ? blockElsRef.current.get(place.block) : undefined;
      if (!('block' in place) || !scroll || !el) return false;
      if (place.offset === undefined) showBlock(place.block);
      else
        scroll.scrollTop +=
          el.getBoundingClientRect().top - scroll.getBoundingClientRect().top + place.offset;
      return true;
    },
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
        if (typeof window !== 'undefined' && window.innerWidth <= 900) {
          setNotesOpen(false);
        }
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
      if (typeof window !== 'undefined' && window.innerWidth <= 900) {
        setNotesOpen(false);
      }
      setMessage(
        source.evidenceState === 'confirmed'
          ? `已定位到锁定的出处（${source.webAnchor.blockId}）。`
          : `已定位到原文段落（${source.webAnchor.blockId}）。`,
      );
      return;
    }
    if (onJumpToPdfPage && source.page >= 1) {
      if (typeof window !== 'undefined' && window.innerWidth <= 900) {
        setNotesOpen(false);
      }
      onJumpToPdfPage(source.page);
    }
  }

  const {
    selection,
    setSelection,
    contextMenu,
    setContextMenu,
    setCodeLineAnchor,
    handleTextMouseUp,
    handleContextMenu,
    handleCodeLineClick,
    selectBlockAnchor,
  } = useWebSelection({
    snapshot,
    highlights,
    inkOpen,
    inkTool,
    shortcutsSuspended: Boolean(figureEditor),
    scrollRef,
    blockElsRef,
    onSelectHighlight: setSelectedHlId,
    onCreateHighlight: createHighlightFromSelection,
    onTranslate: translateWebSelection,
    onLookup: () => lookupWebSelection(),
    onKeepGloss: () => void keepGloss(),
  });
  // 译: the anchor is the selection draft itself, so a result is only shown for the draft it answers.
  const [gloss, setGloss] = useState<Gloss<WebSelectionDraft> | null>(null);

  function translateWebSelection() {
    if (!selection) return;
    const context = selection.fullText.slice(
      Math.max(0, selection.start - 600),
      selection.end + 600,
    );
    void startGloss({ paperId, quote: selection.quote, context, anchor: selection }, setGloss);
  }

  /** 查: the whole selection, or one word of it the translation named. */
  function lookupWebSelection(term?: string) {
    if (!selection) return;
    void startLookup({ paperId, quote: selection.quote, anchor: selection, term }, setGloss);
  }

  const jumpToLookupHit: ShowHit = (hit, inPaper = paperId) => {
    if (inPaper === paperId && hit.block_id) {
      track('web.gloss.jump');
      jumpToBlock(hit.block_id);
    } else {
      track('reader.gloss.open');
      onOpenPaper?.(inPaper, placeOfHit(hit));
    }
  };

  /** 留: the selection becomes a purple highlight whose note is the translation. */
  async function keepGloss() {
    const translation = gloss?.translation;
    if (!gloss || translation?.status !== 'done' || busy || persistBusyRef.current) return;
    const draft = gloss.anchor;
    const kept: WebHighlight = {
      id: crypto.randomUUID(),
      blockId: draft.blockId,
      start: draft.start,
      end: draft.end,
      quote: draft.quote,
      color: GLOSS_COLOR,
      comment: glossComment(gloss.quote, translation.result),
      ...(draft.lineRange ? { lineRange: draft.lineRange } : {}),
      selector: buildSelector(draft.fullText, draft.start, draft.end),
    };
    setGloss(null);
    setSelection(null);
    setContextMenu(null);
    window.getSelection()?.removeAllRanges();
    setSelectedHlId(kept.id);
    track('web.gloss.keep');
    await persistHighlights([...highlights, kept], '已留成紫色高亮，译文在批注里。', [kept.id]);
  }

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
    setSelection(null);
    setContextMenu(null);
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
    // The quote was copied from this block; if the rendered text differs, take the block.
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

  function updateHighlightColor(id: string, color: string) {
    const next = highlights.map((item) => (item.id === id ? { ...item, color } : item));
    void persistHighlights(next, '已更新高亮颜色。');
  }

  /** A passage goes to the guide as what is kept of it: a highlight, a figure, a table, a formula. */
  function sendSourceToGuide(
    source: ReadingSource,
    tab: ReadingTab = 'framework',
    autoCreateClaim = false,
  ) {
    setIncomingWebSource({ id: crypto.randomUUID(), source, autoCreateClaim });
    setNotesOpen(true);
    setReadingTab(tab);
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

  function deleteHighlight(id: string) {
    if (selectedHlId === id) setSelectedHlId(null);
    void persistHighlights(
      highlights.filter((item) => item.id !== id),
      '已删除高亮（已锁定的出处不受影响）。',
    );
  }

  const highlightsByBlock = useMemo(() => {
    const map = new Map<string, WebHighlight[]>();
    for (const hl of highlights) {
      const list = map.get(hl.blockId) || [];
      list.push(hl);
      map.set(hl.blockId, list);
    }
    return map;
  }, [highlights]);

  const outlineEntries = useMemo(
    () => (snapshot ? buildWebOutline(snapshot.blocks, highlights) : []),
    [snapshot, highlights],
  );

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
        if (typeof window !== 'undefined' && window.innerWidth <= 900) {
          setNotesOpen(false);
        }
        setMessage(`已定位到 ${item.label}（${item.locationLabel}）。`);
      } else if (onJumpToPdfPage && item.page) {
        if (typeof window !== 'undefined' && window.innerWidth <= 900) {
          setNotesOpen(false);
        }
        onJumpToPdfPage(item.page);
      }
    },
    [snapshot, jumpToBlock, onJumpToPdfPage, setNotesOpen],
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
    [hasCompanionPdf, onJumpToPdfPage, setReadingTab],
  );

  const contextHighlight = useMemo(() => {
    if (contextMenu?.kind !== 'annotation') return null;
    return highlights.find((item) => item.id === contextMenu.highlightId) || null;
  }, [contextMenu, highlights]);

  useEffect(() => {
    const container = scrollRef.current;
    if (!container || outlineEntries.length === 0) return;
    const updateActiveHeading = () => {
      const topLine = container.getBoundingClientRect().top + 88;
      let activeIdx = 0;
      outlineEntries.forEach((entry, idx) => {
        const el = blockElsRef.current.get(entry.blockId);
        if (el && el.getBoundingClientRect().top <= topLine) {
          activeIdx = idx;
        }
      });
      setCurrentSectionIdx(activeIdx);
    };
    updateActiveHeading();
    container.addEventListener('scroll', updateActiveHeading, { passive: true });
    return () => container.removeEventListener('scroll', updateActiveHeading);
  }, [outlineEntries]);

  function navigateSection(direction: -1 | 1) {
    if (!outlineEntries.length) return;
    const nextIdx = Math.max(0, Math.min(outlineEntries.length - 1, currentSectionIdx + direction));
    setCurrentSectionIdx(nextIdx);
    settleHere();
    showBlock(outlineEntries[nextIdx].blockId);
  }

  function openFigureBlockEditor(
    block: Extract<WebBlock, { kind: 'figure' }>,
    imgSrc: string,
    initialMode: 'inspect' | 'edit' = 'edit',
  ) {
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
  }

  function toggleRawMathBlock(blockId: string) {
    setRawMathBlocks((prev) => {
      const next = new Set(prev);
      if (next.has(blockId)) next.delete(blockId);
      else next.add(blockId);
      return next;
    });
  }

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

  function toggleInk() {
    setInkOpen((open) => {
      const next = !open;
      if (next) {
        setSelection(null);
        setContextMenu(null);
        window.getSelection()?.removeAllRanges();
        setInkTool((cur) => (cur === 'select' ? 'pen' : cur));
      }
      return next;
    });
  }

  const outlinePanel = (
    <WebOutlinePanel
      outlineEntries={outlineEntries}
      currentSectionIdx={currentSectionIdx}
      onJump={(idx, blockId) => {
        setCurrentSectionIdx(idx);
        jumpToBlock(blockId);
        if (typeof window !== 'undefined' && window.innerWidth <= 900) {
          setNotesOpen(false);
        }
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
            if (window.innerWidth <= 900) setNotesOpen(false);
            onJumpToPdfPage(next);
          })
        }
      />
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

  return (
    <section
      className="paper-reader web-reader"
      data-view-surface="reading"
      aria-label="文档与网页阅读器"
      onKeyDown={(event) => {
        const target = event.target as HTMLElement | null;
        if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
        if (event.key === 'Escape' && inkOpen) {
          event.preventDefault();
          setInkOpen(false);
        }
      }}
    >
      <WebArticleToolbar
        paperId={paperId}
        snapshot={snapshot}
        outlineCount={outlineEntries.length}
        currentSectionIdx={currentSectionIdx}
        currentSectionTitle={currentSectionTitle}
        backTo={backTo}
        zoom={zoom}
        formatBadge={formatBadge}
        busy={busy}
        saving={busy || ink.saving}
        syncError={error || ink.saveError}
        showInlineNotes={showInlineNotes}
        inkOpen={inkOpen}
        notesOpen={notesOpen}
        immersive={immersive}
        searchActive={!figureEditor}
        onNavigateSection={navigateSection}
        onZoomChange={setZoom}
        onToggleInlineNotes={() => setShowInlineNotes((prev) => !prev)}
        onToggleInk={toggleInk}
        onToggleNotes={() => setNotesOpen((prev) => !prev)}
        onToggleImmersive={onToggleImmersive}
        onSearchNavigate={jumpToBlock}
        onReload={() => void loadAll()}
      />

      {inkOpen && snapshot && (
        <PdfInkToolbar
          tool={inkTool}
          onToolChange={setInkTool}
          color={activeInkColor}
          onColorChange={(nextColor) => {
            if (inkTool === 'highlighter') setHlInkColor(nextColor);
            else setPenColor(nextColor);
          }}
          width={activeInkWidth}
          onWidthChange={(nextWidth) => {
            if (inkTool === 'highlighter') setHlInkWidth(nextWidth);
            else setPenWidth(nextWidth);
          }}
          currentPage={webInkPage}
          pageStrokeCount={ink.strokes.filter((s) => s.page === webInkPage).length}
          canUndo={ink.canUndo}
          canRedo={ink.canRedo}
          saving={ink.saving}
          saveError={ink.saveError}
          onUndo={ink.undo}
          onRedo={ink.redo}
          onClearPage={() => ink.clearPage(webInkPage)}
          onClose={() => setInkOpen(false)}
        />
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

      <ReaderSplitLayout
        open={notesOpen}
        panelId={`paper-notes-${paperId}`}
        onClose={() => setNotesOpen(false)}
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
                gloss?.anchor === selection && (
                  <PillGloss
                    gloss={gloss}
                    keepDisabled={busy}
                    onKeep={() => void keepGloss()}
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
                // The mark lands on the highlight; its note takes the cursor only if already on screen.
                mark(hl.id, severity, notesOpen && readingTab === 'annotations').catch(
                  (failure: Error) => setError(failure.message),
                );
              }}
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
            className="web-reader-scroll"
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
                !el?.closest('[data-web-annotation-ui]') &&
                (!domSel || domSel.isCollapsed)
              ) {
                setSelection(null);
              }
            }}
          >
            {snapshot ? (
              <article
                ref={articleRef}
                className="web-article-canvas"
                style={{ '--web-zoom': zoom } as CSSProperties}
              >
                <PdfInkPageOverlay
                  pageNumber={webInkPage}
                  width={canvasSize.width}
                  height={canvasSize.height}
                  strokes={ink.strokes}
                  activeTool={inkOpen ? inkTool : null}
                  color={activeInkColor}
                  strokeWidth={activeInkWidth}
                  onAddStroke={ink.addStroke}
                  onEraseStrokeIds={ink.eraseStrokeIds}
                />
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
                {snapshot.blocks.map((block) => {
                  const blockHighlights = highlightsByBlock.get(block.block_id) || [];
                  return (
                    <WebBlockView
                      key={block.block_id}
                      block={block}
                      paperId={paperId}
                      renderMath={renderMath}
                      blockHighlights={blockHighlights}
                      flashing={flashingBlockId === block.block_id}
                      selection={selection}
                      selectedHlId={selectedHlId}
                      flashingHlId={flashingHlId}
                      rawMath={rawMathBlocks.has(block.block_id)}
                      imageOverlays={imageOverlays}
                      blockElsRef={blockElsRef}
                      onSelectHighlight={setSelectedHlId}
                      onCodeLineClick={handleCodeLineClick}
                      onSelectAnchor={selectBlockAnchor}
                      onToggleRawMath={toggleRawMathBlock}
                      onOpenFigureEditor={openFigureBlockEditor}
                      inlineNotes={
                        <WebInlineNotes
                          block={block}
                          blockHighlights={blockHighlights}
                          showInlineNotes={showInlineNotes}
                          selectedHlId={selectedHlId}
                          inlineEditingHlId={inlineEditingHlId}
                          flashingHlId={flashingHlId}
                          inlineDraftComment={inlineDraftComment}
                          busy={busy}
                          renderMath={renderMath}
                          inlineTextareaRef={inlineTextareaRef}
                          skipInlineBlurSaveRef={skipInlineBlurSaveRef}
                          onSelectHighlight={setSelectedHlId}
                          onDraftChange={setInlineDraftComment}
                          onStopEditing={() => setInlineEditingHlId(null)}
                          onCommit={commitInlineComment}
                          onStartEdit={startInlineEdit}
                          onUpdateColor={updateHighlightColor}
                          onSendToFramework={(hl) =>
                            sendSourceToGuide(webHighlightToReadingSource(hl))
                          }
                          onDelete={deleteHighlight}
                        />
                      }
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

        <aside
          id={`paper-notes-${paperId}`}
          className="paper-reader-notes reading-guide"
          hidden={!notesOpen}
          aria-label="网页研读与笔记侧栏"
        >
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
        </aside>
      </ReaderSplitLayout>

      {figureEditor && (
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
      )}
    </section>
  );
}
