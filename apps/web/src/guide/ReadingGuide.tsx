import { askSendToCanvas } from '../app/SendToCanvas';
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentType,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { track } from '../app/usage';
import {
  addInboxItem,
  appendSources,
  attachInboxItemToClaim,
  collectLegacyLocalGuides,
  createInboxItem,
  emptyGuide,
  fetchRemoteReadingGuide,
  GUIDE_DRAFT_PREFIX,
  guideContents,
  guideMarkdown,
  isSynthesisTab,
  isValidCanvasImageSrc,
  LEGACY_GUIDE_PREFIX,
  migrateLegacyReadingGuides,
  pinRemoteReadingAnchor,
  pinSourceAtField,
  keepGainedNotes,
  promoteInboxItemToClaim,
  withObjectCanvas,
  readGuide,
  RELATIONS,
  saveRemoteReadingGuide,
  sourceFromAnnotation,
  suggestReadingSelection,
  syncDraftSourcesWithAnnotations,
  synthesizeRemoteReadingGuide,
  blankClaim,
  type ObjectCanvasNode,
  type ObjectCanvasState,
  type ReadingClaim,
  type ReadingRelation,
  type ReadingGuide as Guide,
  type ReadingSource,
  type ReadingTab,
  type RelationKind,
  type SelectionSuggestionResponse,
} from './reading-guide';
import { initialGuide, enrichExampleSources } from './reading-guide-example';
import type { NativeAnnotation } from '../reader/paper-reader-state';
import type { DocumentMaterialItem, MaterialKind } from '../reader/document-materials';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { ReadingSourcePreview } from './ReadingSourcePreview';
import { FrameworkReview } from './FrameworkReview';
import { ReadingRelationGraph } from './ReadingRelationGraph';
import { cleanArgumentGraph } from './reading-graph';
import { ReaderIcon } from '../reader/ReaderIcon';
import { ArrangeMenu } from './ArrangeMenu';
import type { ObjectStreamPanelProps } from './ObjectStreamPanel';
import type { StreamHighlightItem } from './object-canvas';
import type { InfiniteObjectCanvasProps } from './InfiniteObjectCanvas';

const TABS = [
  { id: 'framework', label: '框架', question: '作者的论证如何成立？' },
  { id: 'relations', label: '关系', question: '论点由什么支撑？' },
  { id: 'details', label: '细节', question: '我能解释其中的推理吗？' },
] as const;

/** ← → Home End inside a tab list: only the selected tab is in the Tab order. */
function moveTabFocus(event: KeyboardEvent<HTMLElement>) {
  const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (!step && event.key !== 'Home' && event.key !== 'End') return;
  const tabs = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]')];
  const at = tabs.indexOf(event.target as HTMLElement);
  if (at < 0) return;
  event.preventDefault();
  const next = step ? (at + step + tabs.length) % tabs.length : event.key === 'Home' ? 0 : -1;
  tabs.at(next)?.focus();
  tabs.at(next)?.click();
}

type Props = {
  paperId: string;
  sourceSha256: string;
  title: string;
  pageCount: number;
  page: number;
  tab: ReadingTab;
  onTabChange: (tab: ReadingTab) => void;
  onClose: () => void;
  onOpenSource: (source: ReadingSource) => void;
  onProtectionChange: (blocked: boolean) => void;
  selectedAnnotation?: NativeAnnotation;
  annotations?: NativeAnnotation[];
  pdf: PDFDocumentProxy | null;
  incomingAnnotationClaim?: { id: string; annotations: NativeAnnotation[] } | null;
  incomingWebSource?: {
    id: string;
    source: ReadingSource;
    autoCreateClaim?: boolean;
  } | null;
  outline?: ReactNode;
  materialsPanel?: ReactNode;
  materialCount?: number;
  annotationsPanel?: ReactNode;
  annotationCount?: number;
  /** Exchanges with 「寻之」 kept on the document: they sit in the same tab as the annotations. */
  conversationCount?: number;
  materials?: DocumentMaterialItem[];
  highlightItems?: StreamHighlightItem[];
  onJumpMaterial?: (item: DocumentMaterialItem) => void;
  onStartCaptureMaterial?: (kind: MaterialKind) => void;
  incomingCanvasMaterial?: {
    id: string;
    item: DocumentMaterialItem;
    openCanvas?: boolean;
  } | null;
  objectStreamComponent?: ComponentType<ObjectStreamPanelProps>;
  infiniteCanvasComponent?: ComponentType<InfiniteObjectCanvasProps>;
};

/** Whether the last change is kept. `error` also says why a pin, an import or an AI request failed. */
const NOTHING_YET = { saving: false, saved: false, unsaved: false, error: '' };
const SAVED = { saved: true, unsaved: false, error: '' };
const notSaved = (error: string) => ({ saved: false, unsaved: true, error });
const messageOf = (error: unknown, otherwise: string) =>
  error instanceof Error ? error.message : otherwise;

function download(text: string, filename: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ReadingGuide({
  paperId,
  sourceSha256,
  title,
  pageCount,
  page,
  tab,
  onTabChange,
  onClose,
  onOpenSource,
  onProtectionChange,
  selectedAnnotation,
  annotations,
  pdf,
  incomingAnnotationClaim,
  incomingWebSource,
  outline,
  materialsPanel,
  materialCount = 0,
  annotationsPanel,
  annotationCount = 0,
  conversationCount = 0,
  materials,
  highlightItems,
  onJumpMaterial,
  onStartCaptureMaterial,
  incomingCanvasMaterial,
  objectStreamComponent: ObjectStreamView,
  infiniteCanvasComponent: InfiniteCanvasView,
}: Props) {
  const hasObjectWorkspace = Boolean(ObjectStreamView && InfiniteCanvasView);
  const [synthesisMode, setSynthesisMode] = useState<'stream' | 'canvas' | 'classic'>(() =>
    ObjectStreamView && InfiniteCanvasView ? 'stream' : 'classic',
  );
  const [canvasFullscreenOpen, setCanvasFullscreenOpen] = useState(false);
  const [canvasFocusReq, setCanvasFocusReq] = useState<{ nodeId?: string; nonce: string } | null>(
    null,
  );
  const midStrokeDragRef = useRef(false);
  const pendingExternalReloadRef = useRef(false);
  const handledCanvasMatRef = useRef('');
  const hasOutline = outline != null && typeof outline !== 'boolean';
  const hasMaterialsPanel = materialsPanel != null && typeof materialsPanel !== 'boolean';
  const hasAnnotationsPanel = annotationsPanel != null && typeof annotationsPanel !== 'boolean';
  const hasReadingSurface = hasOutline || hasMaterialsPanel || hasAnnotationsPanel;
  const availableTabs = TABS;
  const activeTab: ReadingTab =
    tab === 'outline' && hasOutline
      ? 'outline'
      : tab === 'materials' && hasMaterialsPanel
        ? 'materials'
        : tab === 'annotations' && hasAnnotationsPanel
          ? 'annotations'
          : availableTabs.some((item) => item.id === tab)
            ? tab
            : hasOutline
              ? 'outline'
              : hasMaterialsPanel
                ? 'materials'
                : hasAnnotationsPanel
                  ? 'annotations'
                  : 'framework';
  const inReadingView =
    activeTab === 'outline' || activeTab === 'materials' || activeTab === 'annotations';
  const inSynthesis = !inReadingView;
  const hideManualSynthesisChrome = inReadingView;
  const notesTab = useRef<HTMLButtonElement>(null);
  const notesScroll = useRef(0);
  const remoteFetcher =
    typeof window !== 'undefined' && typeof window.fetch === 'function'
      ? window.fetch.bind(window)
      : null;
  const remoteEnabled = remoteFetcher !== null;
  const storageKey = `${LEGACY_GUIDE_PREFIX}${paperId}:${sourceSha256}`;
  const draftKey = `${GUIDE_DRAFT_PREFIX}${paperId}:${sourceSha256}`;
  /**
   * The saved version the draft was made from: a later one holds things the draft never saw. 'new'
   * is a draft written after reading that nothing was saved. 0, or no base at all, comes from
   * before #85, when a draft could be written while the saved record had not been read.
   */
  const draftBaseKey = `${draftKey}:base`;
  /** Drafts written while the saved record had not been read, set aside until the reader decides. */
  const asideKey = `${draftKey}:aside`;
  function storedAsides(): unknown[] {
    try {
      return ([] as unknown[]).concat(JSON.parse(localStorage.getItem(asideKey) || '[]'));
    } catch {
      return [];
    }
  }
  const [loaded] = useState(() => {
    try {
      const draftRaw = remoteEnabled ? localStorage.getItem(draftKey) : null;
      const legacyRaw = localStorage.getItem(storageKey);
      const raw = draftRaw || legacyRaw;
      return {
        guide: raw
          ? enrichExampleSources(readGuide(raw, sourceSha256, pageCount), pageCount)
          : initialGuide(sourceSha256, pageCount),
        fromDraft: Boolean(draftRaw),
        fromLegacy: Boolean(!draftRaw && legacyRaw),
        error: '',
      };
    } catch (error) {
      return {
        guide: initialGuide(sourceSha256, pageCount),
        fromDraft: false,
        fromLegacy: false,
        error: messageOf(error, '无法读取浏览器中的阅读记录。'),
      };
    }
  });
  const [guide, setGuide] = useState<Guide>(loaded.guide);
  const guideRef = useRef<Guide>(guide);
  guideRef.current = guide;
  // Until the saved record has been read, what is in it is not known (#85): `guide` is then only a
  // blank, so it is neither shown nor written to, whether the read failed or is still on its way.
  const [remoteHydrated, setRemoteHydrated] = useState(!remoteEnabled);
  const remoteHydratedRef = useRef(!remoteEnabled);
  const [readError, setReadError] = useState('');
  const [readAttempt, setReadAttempt] = useState(0);
  const readAgain = () => setReadAttempt((attempt) => attempt + 1);
  /** What the page sent meanwhile, added once the saved record is here. */
  const [arrivals, setArrivals] = useState<(() => void)[]>([]);
  const unread = !remoteHydrated && !loaded.error;
  const effectiveSynthesisMode = unread ? 'unread' : hasObjectWorkspace ? synthesisMode : 'classic';
  const showNotes = inSynthesis && effectiveSynthesisMode === 'stream';
  // Once opened the list stays mounted, so a half-written note survives a look at another view.
  const notesOpened = useRef(false);
  if (showNotes) notesOpened.current = true;
  const [selectedId, setSelectedId] = useState(loaded.guide.claims[0]?.id || '');
  const [relationId, setRelationId] = useState('');
  const [save, setSave] = useState(NOTHING_YET);
  const noteSave = (change: Partial<typeof save>) => setSave((now) => ({ ...now, ...change }));
  const [synthesizing, setSynthesizing] = useState(false);
  const [pinning, setPinning] = useState(false);
  const [legacyBackup, setLegacyBackup] = useState<Guide | null>(null);
  const [asideDrafts, setAsideDrafts] = useState(storedAsides);
  const [kind, setKind] = useState<RelationKind>('supports');
  const [evidenceTitle, setEvidenceTitle] = useState('');
  const [reason, setReason] = useState('');
  const [notice, setNotice] = useState('');
  const [selectionSuggesting, setSelectionSuggesting] = useState(false);
  const [selectionSuggestion, setSelectionSuggestion] =
    useState<SelectionSuggestionResponse | null>(null);
  const baseVersionRef = useRef(0);
  const inFlightRef = useRef(false);
  const queuedGuideRef = useRef<Guide | null>(null);
  const draftStoredRef = useRef(false);
  const importInputRef = useRef<HTMLInputElement>(null);
  const handledClaimReqRef = useRef('');
  const handledWebReqRef = useRef('');
  const [capturedWebSource, setCapturedWebSource] = useState<ReadingSource | undefined>(undefined);
  const [capturedAnnotation, setCapturedAnnotation] = useState<NativeAnnotation | undefined>(
    selectedAnnotation,
  );
  useEffect(() => {
    if (selectedAnnotation) setCapturedAnnotation(structuredClone(selectedAnnotation));
  }, [selectedAnnotation]);
  const [sourceMode, setSourceMode] = useState<'selection' | 'annotation'>('annotation');
  const [sourceKind, setSourceKind] = useState<ReadingSource['kind']>('text');
  const [past, setPast] = useState<Guide[]>([]);
  const [future, setFuture] = useState<Guide[]>([]);
  useEffect(() => {
    if (incomingAnnotationClaim && handledClaimReqRef.current !== incomingAnnotationClaim.id) {
      handledClaimReqRef.current = incomingAnnotationClaim.id;
      const sources = incomingAnnotationClaim.annotations.map(sourceFromAnnotation);
      if (!loaded.error) {
        const next = blankClaim(sources[0].page);
        next.statement = sources.map((source) => source.quote || '').join('\n');
        next.source = sources[0];
        if (tab !== 'framework') onTabChange('details');
        whenRead(() => {
          const current = guideRef.current;
          update({
            ...current,
            claims: [...current.claims, next],
            sources: { ...current.sources, [`claim:${next.id}:statement`]: sources },
          });
          setSelectedId(next.id);
          setSynthesisMode('classic');
          setNotice('已由该标注直接创建新论点。');
        });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingAnnotationClaim]);
  useEffect(() => {
    if (incomingWebSource && handledWebReqRef.current !== incomingWebSource.id) {
      handledWebReqRef.current = incomingWebSource.id;
      const src = structuredClone(incomingWebSource.source);
      setCapturedWebSource(src);
      setSourceMode('selection');
      setSourceKind(src.kind || 'text');
      // It is asked for in the framework or the relation graph; the other views do not show it.
      setSynthesisMode('classic');
      if (incomingWebSource.autoCreateClaim && !loaded.error) {
        const next = blankClaim(src.page);
        next.statement = src.quote || '';
        next.source = src;
        if (tab !== 'framework') onTabChange('details');
        whenRead(() => {
          const current = guideRef.current;
          update({
            ...current,
            claims: [...current.claims, next],
            sources: { ...current.sources, [`claim:${next.id}:statement`]: [src] },
          });
          setSelectedId(next.id);
          setNotice('已由网页选文直接创建新论点。');
        });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingWebSource]);
  useEffect(() => {
    if (selectedAnnotation) {
      setSourceMode('annotation');
      setSourceKind(selectedAnnotation.type === 'image' ? 'figure' : 'text');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reacts to a different annotation, not to edits of the same one
  }, [selectedAnnotation?.id]);
  const pendingSources = useMemo(() => {
    const values =
      sourceMode === 'selection' && capturedWebSource
        ? [capturedWebSource]
        : capturedAnnotation
          ? [sourceFromAnnotation(capturedAnnotation)]
          : capturedWebSource
            ? [capturedWebSource]
            : [];
    return values.map((source) => ({ ...source, kind: sourceKind }));
  }, [sourceMode, capturedAnnotation, capturedWebSource, sourceKind]);
  const firstPendingQuote = pendingSources[0]?.quote || '';
  useEffect(() => {
    setSelectionSuggestion(null);
  }, [firstPendingQuote]);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const claimPicker = useRef<HTMLDetailsElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const claim = guide.claims.find((item) => item.id === selectedId) || guide.claims[0];
  const relation = claim?.relations.find((item) => item.id === relationId) || claim?.relations[0];
  const tabIndex = availableTabs.findIndex((item) => item.id === activeTab);
  const safeTabIndex = Math.max(0, tabIndex);
  const lastSynthesisTabRef = useRef<ReadingTab>('framework');
  if (isSynthesisTab(activeTab)) {
    lastSynthesisTabRef.current = activeTab;
  }
  const blocked = (!!save.error && save.unsaved) || arrivals.length > 0;

  function clearStorageKey(key: string) {
    try {
      if (typeof localStorage.removeItem === 'function') {
        localStorage.removeItem(key);
      }
    } catch {
      // Ignore storage cleanup failures.
    }
  }

  async function flushRemoteQueue() {
    if (inFlightRef.current || !remoteFetcher) return;
    inFlightRef.current = true;
    noteSave({ saving: true });
    try {
      while (queuedGuideRef.current !== null) {
        const currentTarget = queuedGuideRef.current;
        queuedGuideRef.current = null;
        try {
          const persisted = await saveRemoteReadingGuide(
            paperId,
            baseVersionRef.current,
            currentTarget,
            undefined,
            remoteFetcher,
          );
          baseVersionRef.current = persisted.version;
          if (queuedGuideRef.current === null) {
            clearStorageKey(draftKey);
            clearStorageKey(draftBaseKey);
            clearStorageKey(storageKey);
            noteSave(SAVED);
          } else rememberDraftBase();
        } catch (error) {
          noteSave(
            notSaved(messageOf(error, '无法保存到本机数据库。请先下载记录或检查服务状态。')),
          );
          break;
        }
      }
    } finally {
      inFlightRef.current = false;
      noteSave({ saving: false });
    }
  }

  function rememberDraftBase() {
    // An older draft still in its place keeps its own base: a newer one would make it trusted.
    if (!draftStoredRef.current) return;
    try {
      localStorage.setItem(draftBaseKey, String(baseVersionRef.current || 'new'));
    } catch {
      // Without it the draft only gets back notes it may have deleted.
    }
  }

  function queueRemoteSave(target: Guide) {
    const normalized: Guide = target.example ? { ...target, example: false } : target;
    try {
      localStorage.setItem(draftKey, JSON.stringify(normalized));
      draftStoredRef.current = true;
    } catch {
      draftStoredRef.current = false;
      // Remote SQLite save remains primary even if browser localStorage is full.
    }
    rememberDraftBase();
    queuedGuideRef.current = normalized;
    void flushRemoteQueue();
  }

  function dropAside(draft: unknown) {
    const others = (drafts: unknown[]) =>
      drafts.filter((item) => JSON.stringify(item) !== JSON.stringify(draft));
    setAsideDrafts(others);
    const left = others(storedAsides());
    if (!left.length) return clearStorageKey(asideKey);
    try {
      localStorage.setItem(asideKey, JSON.stringify(left));
    } catch {
      // It is offered again the next time.
    }
  }

  function whenRead(add: () => void) {
    if (remoteHydratedRef.current) add();
    else setArrivals((waiting) => [...waiting, add]);
  }
  useEffect(() => {
    if (!remoteHydrated || !arrivals.length) return;
    setArrivals([]);
    for (const add of arrivals) add();
  }, [remoteHydrated, arrivals]);

  // Back in the window, a read that failed is tried once more.
  useEffect(() => {
    if (!readError) return;
    const onReturn = () => {
      if (document.visibilityState !== 'hidden') readAgain();
    };
    window.addEventListener('focus', onReturn);
    document.addEventListener('visibilitychange', onReturn);
    return () => {
      window.removeEventListener('focus', onReturn);
      document.removeEventListener('visibilitychange', onReturn);
    };
  }, [readError]);

  useEffect(() => {
    if (!remoteFetcher || loaded.error) return;
    let active = true;
    remoteHydratedRef.current = false;
    setRemoteHydrated(false);
    setReadError('');
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const signal = controller?.signal;
    void (async () => {
      try {
        const legacyItems = collectLegacyLocalGuides(localStorage);
        if (legacyItems.length > 0) {
          try {
            const batch = await migrateLegacyReadingGuides(
              legacyItems.map((item) => ({ paper_id: item.paperId, guide: item.guide })),
              signal,
              remoteFetcher,
            );
            const migratedSet = new Set(batch.migrated);
            for (const item of legacyItems) {
              if (migratedSet.has(item.paperId) && item.paperId !== paperId) {
                clearStorageKey(item.key);
              }
            }
          } catch {
            // Individual current-paper migration still runs below via GET/PUT.
          }
        }

        const remote = await fetchRemoteReadingGuide(paperId, signal, remoteFetcher);
        if (!active) return;

        if (remote.exists && remote.guide) {
          const remoteGuide = enrichExampleSources(
            readGuide(JSON.stringify(remote.guide), sourceSha256, pageCount),
            pageCount,
          );
          // Read together, now: another tab may have dealt with the draft since this one opened.
          const draftRaw = localStorage.getItem(draftKey);
          const draftBase = localStorage.getItem(draftBaseKey);
          const stored = draftRaw
            ? enrichExampleSources(readGuide(draftRaw, sourceSha256, pageCount), pageCount)
            : null;
          const draft =
            queuedGuideRef.current ??
            (stored && JSON.stringify(stored) !== JSON.stringify(remoteGuide) ? stored : null);
          // Only now, with nothing left that can fail: open for writing means it has been read.
          baseVersionRef.current = remote.version;
          remoteHydratedRef.current = true;
          setRemoteHydrated(true);
          if (draft && !queuedGuideRef.current && (!draftBase || draftBase === '0')) {
            // Written while what is saved had not been read: its blanks are not deletions. The
            // saved record stays, the draft's new notes are added, the draft itself is set aside
            // whatever is in it.
            const kept = keepGainedNotes(remoteGuide, draft);
            let aside: unknown = draft;
            try {
              aside = JSON.parse(localStorage.getItem(draftKey) || JSON.stringify(draft));
              // Moved, not copied: a full store has no room for both.
              clearStorageKey(draftKey);
              clearStorageKey(draftBaseKey);
              localStorage.setItem(asideKey, JSON.stringify([...storedAsides(), aside]));
            } catch {
              // It is still offered while this page is open.
            }
            setAsideDrafts((earlier) => [...earlier, aside]);
            guideRef.current = kept;
            setGuide(kept);
            setSelectedId(kept.claims[0]?.id || '');
            if (kept !== remoteGuide) queueRemoteSave(kept);
            else noteSave({ saved: true });
            return;
          }
          if (draft) {
            const upToDate = draftBase === String(remote.version);
            const merged = upToDate ? draft : keepGainedNotes(draft, remoteGuide);
            guideRef.current = merged;
            setGuide(merged);
            queueRemoteSave(merged);
            return;
          }
          clearStorageKey(draftKey);
          clearStorageKey(draftBaseKey);
          guideRef.current = remoteGuide;
          setGuide(remoteGuide);
          setSelectedId((prev) =>
            remoteGuide.claims.some((c) => c.id === prev) ? prev : remoteGuide.claims[0]?.id || '',
          );
          noteSave({ saved: true });

          if (loaded.fromLegacy && !loaded.guide.example) {
            if (JSON.stringify(loaded.guide) === JSON.stringify(remoteGuide)) {
              clearStorageKey(storageKey);
            } else {
              setLegacyBackup(loaded.guide);
            }
          } else {
            clearStorageKey(storageKey);
          }
        } else {
          baseVersionRef.current = 0;
          remoteHydratedRef.current = true;
          setRemoteHydrated(true);
          if (queuedGuideRef.current !== null) {
            void flushRemoteQueue();
            return;
          }
          if ((loaded.fromDraft || loaded.fromLegacy) && !loaded.guide.example) {
            queueRemoteSave(loaded.guide);
            setNotice('已将浏览器本地阅读记录自动迁入本机数据库。');
          } else if (loaded.fromLegacy && loaded.guide.example) {
            clearStorageKey(storageKey);
          }
        }
      } catch (error) {
        if (!active || signal?.aborted) return;
        setReadError(messageOf(error, '无法连接本机数据库读取研读框架。'));
      }
    })();
    return () => {
      active = false;
      controller?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [paperId, sourceSha256, pageCount, readAttempt]);

  function addMaterial(incoming: NonNullable<Props['incomingCanvasMaterial']>) {
    const item = incoming.item;
    const current = guideRef.current;
    const currentCanvas: ObjectCanvasState = current.objectCanvas ?? {
      version: 1,
      viewport: { panX: 48, panY: 48, zoom: 1 },
      nodes: [],
      edges: [],
    };
    const alreadyExists = currentCanvas.nodes.some(
      (n) => n.kind === 'material' && n.materialId === item.id,
    );
    if (!alreadyExists) {
      const idx = currentCanvas.nodes.length;
      const safeImageSrc =
        item.imageSrc !== undefined && isValidCanvasImageSrc(item.imageSrc)
          ? item.imageSrc
          : undefined;
      const label = (item.label || '').trim();
      const rawTitle = (item.title || '').trim();
      const nodeTitle =
        label && rawTitle && !rawTitle.startsWith(label) && rawTitle !== label
          ? `${label}：${rawTitle}`
          : label || rawTitle || '框选截图素材';
      const newNode: ObjectCanvasNode = {
        id: crypto.randomUUID(),
        kind: 'material',
        x: (idx % 3) * 336,
        y: Math.floor(idx / 3) * 250,
        width: 300,
        height: safeImageSrc ? 240 : 180,
        title: nodeTitle,
        markdown: '',
        color: item.kind === 'figure' ? 'teal' : item.kind === 'table' ? 'amber' : 'violet',
        materialId: item.id,
        materialKind: item.kind,
        ...(safeImageSrc !== undefined ? { imageSrc: safeImageSrc } : {}),
        ...(item.tex !== undefined ? { tex: item.tex } : {}),
        ...(item.source ? { source: structuredClone(item.source) } : {}),
      };
      update({
        ...current,
        objectCanvas: {
          ...currentCanvas,
          version: 1,
          nodes: [...currentCanvas.nodes, newNode],
        },
      });
      if (incoming.openCanvas) {
        setSynthesisMode('canvas');
        setCanvasFocusReq({ nodeId: newNode.id, nonce: incoming.id });
      }
      setNotice(`已将新框选的「${item.label}」同步加入笔记与白板。`);
    }
  }
  useEffect(() => {
    if (
      !incomingCanvasMaterial ||
      handledCanvasMatRef.current === incomingCanvasMaterial.id ||
      loaded.error
    ) {
      return;
    }
    handledCanvasMatRef.current = incomingCanvasMaterial.id;
    whenRead(() => addMaterial(incomingCanvasMaterial));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingCanvasMaterial]);

  useEffect(() => {
    if (!remoteFetcher || loaded.error || typeof window === 'undefined') return;
    let active = true;
    let reloadController: AbortController | null = null;

    const reloadFromBackend = async () => {
      if (!active || !remoteFetcher) return;
      if (!remoteHydratedRef.current) {
        readAgain();
        return;
      }
      if (
        midStrokeDragRef.current ||
        inFlightRef.current ||
        queuedGuideRef.current !== null ||
        save.unsaved
      ) {
        pendingExternalReloadRef.current = true;
        return;
      }
      pendingExternalReloadRef.current = false;
      reloadController?.abort();
      reloadController = typeof AbortController === 'function' ? new AbortController() : null;
      try {
        const remote = await fetchRemoteReadingGuide(
          paperId,
          reloadController?.signal,
          remoteFetcher,
        );
        if (!active || !remote.exists || !remote.guide) return;
        if (midStrokeDragRef.current || inFlightRef.current || queuedGuideRef.current !== null) {
          pendingExternalReloadRef.current = true;
          return;
        }
        const remoteGuide = enrichExampleSources(
          readGuide(JSON.stringify(remote.guide), sourceSha256, pageCount),
          pageCount,
        );
        baseVersionRef.current = remote.version;
        guideRef.current = remoteGuide;
        setGuide(remoteGuide);
        setSelectedId((prev) =>
          remoteGuide.claims.some((c) => c.id === prev) ? prev : remoteGuide.claims[0]?.id || '',
        );
        noteSave(SAVED);
      } catch {
        // Keep current in-memory state untouched if background refresh fails.
      }
    };

    const onExternalGuideUpdated = (event: Event) => {
      const detail = (
        event as CustomEvent<{ paperId?: string; paper_id?: string; actionType?: string }>
      ).detail;
      const targetPaperId = detail?.paperId ?? detail?.paper_id;
      if (targetPaperId && targetPaperId !== paperId) return;
      if (detail?.actionType === 'build_object_canvas' && hasObjectWorkspace) {
        setSynthesisMode('canvas');
      }
      void reloadFromBackend();
    };

    window.addEventListener('xuntu:reading-guide-updated', onExternalGuideUpdated);
    return () => {
      active = false;
      reloadController?.abort();
      window.removeEventListener('xuntu:reading-guide-updated', onExternalGuideUpdated);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [paperId, sourceSha256, pageCount, save.unsaved]);

  useLayoutEffect(() => {
    if (scroll.current) scroll.current.scrollTop = showNotes ? notesScroll.current : 0;
  }, [activeTab, showNotes]);

  useEffect(() => {
    const dismiss = (event: PointerEvent) => {
      if (claimPicker.current && !claimPicker.current.contains(event.target as Node)) {
        claimPicker.current.open = false;
      }
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, []);

  useEffect(() => {
    onProtectionChange(blocked);
    const warn = (event: BeforeUnloadEvent) => {
      if (blocked) {
        event.preventDefault();
        event.returnValue = '';
      }
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [blocked, onProtectionChange]);

  const annotationIdSet = useMemo(
    () => new Set((annotations || []).map((item) => item.id)),
    [annotations],
  );

  useEffect(() => {
    if (!annotations?.length || loaded.error || !remoteHydrated) return;
    const current = guideRef.current;
    const synced = syncDraftSourcesWithAnnotations(current, annotations);
    if (synced !== current) {
      update(synced, false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [annotations, remoteHydrated]);

  async function confirmPinSource(
    fieldKey: string,
    index: number,
    fallback: ReadingSource[],
    target: ReadingSource,
  ) {
    if (loaded.error || pinning || (!target.position && !target.webAnchor)) return;
    setPinning(true);
    noteSave({ error: '' });
    try {
      let pinned: { anchor_id: string; pinned_at: number };
      if (remoteFetcher) {
        const res = await pinRemoteReadingAnchor(paperId, target, undefined, remoteFetcher);
        pinned = { anchor_id: res.anchor_id, pinned_at: res.pinned_at };
      } else {
        const fallbackHex = Array.from({ length: 64 }, (_, idx) =>
          ((target.page + idx) % 16).toString(16),
        ).join('');
        pinned = { anchor_id: `anchor:${fallbackHex}`, pinned_at: Date.now() / 1000 };
      }
      const frozen = pinSourceAtField(guideRef.current, fieldKey, index, fallback, pinned);
      update(frozen);
      setNotice('出处已锁定，之后删改页面高亮也不影响它。');
    } catch (error) {
      noteSave({ error: messageOf(error, '锁定出处失败，请重试。') });
    } finally {
      setPinning(false);
    }
  }

  function update(next: Guide, record = true) {
    if (loaded.error || !remoteHydratedRef.current) return;
    next = cleanArgumentGraph(next);
    if (next.example) {
      next = { ...next, example: false };
    }
    const previous = guideRef.current;
    if (record) {
      setPast((items) => [...items.slice(-29), previous]);
      setFuture([]);
    }
    guideRef.current = next;
    setGuide(next);
    setNotice('');
    if (remoteEnabled) {
      queueRemoteSave(next);
      return;
    }
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
      noteSave(SAVED);
    } catch {
      noteSave(notSaved('浏览器无法保存。请下载阅读记录后再离开。'));
    }
  }
  function undo() {
    if (!past.length) return;
    const previous = past.at(-1)!;
    setFuture((items) => [guide, ...items]);
    setPast(past.slice(0, -1));
    update(previous, false);
  }
  function redo() {
    if (!future.length) return;
    setPast((items) => [...items, guide]);
    setFuture(future.slice(1));
    update(future[0], false);
  }
  function patchClaim(patch: Partial<ReadingClaim>) {
    if (claim)
      update({
        ...guide,
        claims: guide.claims.map((item) => (item.id === claim.id ? { ...item, ...patch } : item)),
      });
  }
  function addClaim() {
    const next = blankClaim(page);
    if (pendingSources.length) {
      next.statement = pendingSources.map((source) => source.quote || '').join('\n');
      next.source = pendingSources[0];
    }
    update({
      ...guide,
      claims: [...guide.claims, next],
      sources: { ...guide.sources, [`claim:${next.id}:statement`]: pendingSources },
    });
    setSelectedId(next.id);
    if (!isSynthesisTab(activeTab) || activeTab !== 'framework') onTabChange('details');
  }
  function addSource(detached = false) {
    if (!claim || !pendingSources.length) return;
    const next: ReadingRelation = {
      id: crypto.randomUUID(),
      kind,
      title: evidenceTitle.trim() || `原文 · p. ${pendingSources[0].page}`,
      explanation: reason.trim(),
      source: pendingSources[0],
      origin: 'reader',
      detached,
    };
    update({
      ...guide,
      claims: guide.claims.map((item) =>
        item.id === claim.id ? { ...item, relations: [...item.relations, next] } : item,
      ),
      sources: { ...guide.sources, [`relation:${claim.id}:${next.id}`]: pendingSources },
    });
    setRelationId(next.id);
    setEvidenceTitle('');
    setReason('');
    setNotice(detached ? '已添加原文节点，可用「连线」建立关系。' : '已添加关联，原文片段已保留。');
  }
  function sourceLinks(
    key: string,
    fallback: ReadingSource[] = [],
    label = '此项',
    openSource = onOpenSource,
  ) {
    const items = guide.sources?.[key] || fallback;
    return (
      <div className="reading-field-sources" aria-label={`${label}的原文关联`}>
        <div className="reading-source-actions">
          <span>{items.length ? `${items.length} 处原文` : '尚未关联原文'}</span>
          <button
            disabled={!!loaded.error || !pendingSources.length}
            onClick={() => {
              const sources = appendSources(
                items.filter((source) => source.position || source.quote),
                pendingSources,
              );
              let claims = guide.claims;
              if (claim && key === `claim:${claim.id}:statement`)
                claims = claims.map((item) =>
                  item.id === claim.id ? { ...item, source: sources[0] } : item,
                );
              if (claim && relation && key === `relation:${claim.id}:${relation.id}`)
                claims = claims.map((item) =>
                  item.id === claim.id
                    ? {
                        ...item,
                        relations: item.relations.map((value) =>
                          value.id === relation.id ? { ...value, source: sources[0] } : value,
                        ),
                      }
                    : item,
                );
              update({ ...guide, claims, sources: { ...guide.sources, [key]: sources } });
            }}
          >
            ＋ 关联当前原文
          </button>
        </div>
        {items.map((source, index) => (
          <div className="reading-attached-source" key={index}>
            <ReadingSourcePreview
              source={source}
              pdf={pdf}
              onOpen={openSource}
              liveAnnotationExists={
                annotations && source.annotationId
                  ? annotationIdSet.has(source.annotationId)
                  : undefined
              }
              onConfirmPin={
                !loaded.error
                  ? (src) => void confirmPinSource(key, index, fallback, src)
                  : undefined
              }
              pinBusy={pinning}
              onSendToCanvas={(from, anchorId) =>
                askSendToCanvas(from, async () => ({ kind: 'anchor', paperId, objectId: anchorId }))
              }
            />
            <button
              className="reading-remove-source"
              aria-label={`解除${label}的第 ${index + 1} 处原文关联`}
              disabled={!!loaded.error}
              onClick={() => {
                const sources = items.filter((_, at) => at !== index);
                let claims = guide.claims;
                if (claim && key === `claim:${claim.id}:statement`)
                  claims = claims.map((item) =>
                    item.id === claim.id
                      ? { ...item, source: sources[0] || { page: item.source.page } }
                      : item,
                  );
                if (claim && relation && key === `relation:${claim.id}:${relation.id}`)
                  claims = claims.map((item) =>
                    item.id === claim.id
                      ? {
                          ...item,
                          relations: item.relations.map((value) =>
                            value.id === relation.id
                              ? { ...value, source: sources[0] || { page: value.source.page } }
                              : value,
                          ),
                        }
                      : item,
                  );
                update({ ...guide, claims, sources: { ...guide.sources, [key]: sources } });
              }}
            >
              解除关联
            </button>
          </div>
        ))}
      </div>
    );
  }
  function selectClaim(id: string) {
    setSelectedId(id);
    setRelationId('');
    if (tab === 'framework' && scroll.current) scroll.current.scrollTop = 0;
  }
  function closeClaimPicker() {
    if (!claimPicker.current) return;
    claimPicker.current.open = false;
    claimPicker.current.querySelector('summary')?.focus();
  }

  async function runAiSynthesize(mode: 'auto' | 'highlights_only' = 'auto') {
    if (!remoteFetcher || synthesizing || save.saving || loaded.error || unread) return;
    setSynthesizing(true);
    noteSave({ error: '' });
    setNotice('');
    try {
      const result = await synthesizeRemoteReadingGuide(paperId, undefined, remoteFetcher, mode);
      if (result.guide) {
        const nextGuide = result.guide;
        baseVersionRef.current = result.version;
        setPast((history) => [...history.slice(-19), guideRef.current]);
        setFuture([]);
        guideRef.current = nextGuide;
        setGuide(nextGuide);
        noteSave({ saved: true, unsaved: false });
        if (
          nextGuide.claims.length &&
          (!selectedId || !nextGuide.claims.some((c) => c.id === selectedId))
        ) {
          setSelectedId(nextGuide.claims[0].id);
        }
        // The answer arrives whenever the model is done: the notice says so, the tab stays put.
        const stats = result.stats;
        const prefix = mode === 'highlights_only' ? '基于高亮' : 'AI ';
        setNotice(
          stats
            ? `${prefix}已梳理 ${stats.claims_added ?? 0} 个论点、${stats.relations_added ?? 0} 条证据关系与 ${stats.inbox_added ?? 0} 条笔记（草稿态，点击证据可跳回原文核对）。`
            : `${prefix}已完成知识图谱梳理（草稿态，点击证据可跳回原文核对）。`,
        );
      }
    } catch (failure) {
      noteSave({ error: messageOf(failure, 'AI 图谱梳理失败，请检查解析状态与模型设置。') });
    } finally {
      setSynthesizing(false);
    }
  }

  async function runSelectionSuggest() {
    const primarySource = pendingSources[0];
    const quote = primarySource?.quote?.trim() || '';
    if (!remoteFetcher || !quote || selectionSuggesting || loaded.error) return;
    setSelectionSuggesting(true);
    noteSave({ error: '' });
    setNotice('');
    try {
      const suggestion = await suggestReadingSelection(
        paperId,
        {
          quote,
          page: primarySource.page,
          existing_claims: guide.claims.map((item) => item.title || item.statement || item.id),
        },
        undefined,
        remoteFetcher,
      );
      setSelectionSuggestion(suggestion);
      setEvidenceTitle(suggestion.title);
      setKind(suggestion.relation_kind);
      setReason(suggestion.statement);
      if (
        suggestion.matched_claim_index !== null &&
        suggestion.matched_claim_index >= 0 &&
        suggestion.matched_claim_index < guide.claims.length &&
        !selectedId
      ) {
        setSelectedId(guide.claims[suggestion.matched_claim_index].id);
      }
      setNotice('AI 已识别选区语义角色并预填字段，可直接保存或调整。');
    } catch (failure) {
      noteSave({ error: messageOf(failure, 'AI 选区分析失败，请检查模型设置。') });
    } finally {
      setSelectionSuggesting(false);
    }
  }

  function applySuggestedAsClaim() {
    if (!selectionSuggestion || !pendingSources.length || loaded.error) return;
    const next = blankClaim(pendingSources[0].page);
    next.title = selectionSuggestion.title;
    next.statement = selectionSuggestion.statement || pendingSources[0].quote || '';
    next.source = pendingSources[0];
    update({
      ...guideRef.current,
      claims: [...guideRef.current.claims, next],
      sources: {
        ...guideRef.current.sources,
        [`claim:${next.id}:statement`]: pendingSources,
      },
    });
    setSelectedId(next.id);
    if (!isSynthesisTab(activeTab) || activeTab !== 'framework') onTabChange('details');
    setNotice(`已按 AI 建议创建新论点「${next.title}」。`);
  }

  function applySuggestedAsInbox() {
    if (!selectionSuggestion || !pendingSources.length || loaded.error) return;
    const item = {
      ...createInboxItem({
        kind: selectionSuggestion.inbox_kind,
        title: selectionSuggestion.title,
        body: selectionSuggestion.statement,
        attribution: selectionSuggestion.attribution,
        source: pendingSources[0],
      }),
      // 寻之 drafted it: the server tells such notes by this prefix and does not count them.
      id: `ai-inbox-${crypto.randomUUID()}`,
    };
    update(addInboxItem(guideRef.current, item));
    setNotice(`已按 AI 建议记为笔记「${item.title}」。`);
  }

  function renderSelectionAssistBar() {
    if (!remoteEnabled || !pendingSources.length || !(pendingSources[0]?.quote || '').trim()) {
      return null;
    }
    const targetLabels: Record<SelectionSuggestionResponse['recommended_target'], string> = {
      claim: '新论点',
      evidence: '论点证据',
      inbox: '笔记',
    };
    return (
      <div className="reading-selection-assist">
        <div className="reading-selection-assist-actions">
          <button
            type="button"
            className="reading-ai-synth-button"
            disabled={selectionSuggesting || !!loaded.error}
            onClick={() => void runSelectionSuggest()}
          >
            {selectionSuggesting ? 'AI 分析中…' : 'AI 智能预填'}
          </button>
          {selectionSuggestion && (
            <>
              <button
                type="button"
                className="button small"
                disabled={!!loaded.error}
                onClick={applySuggestedAsClaim}
              >
                + 设为新论点
              </button>
              <button
                type="button"
                className="button small"
                disabled={!!loaded.error}
                onClick={applySuggestedAsInbox}
              >
                + 记为笔记
              </button>
            </>
          )}
        </div>
        {selectionSuggestion && (
          <p className="reading-selection-assist-summary">
            建议归类：<strong>{targetLabels[selectionSuggestion.recommended_target]}</strong> ·{' '}
            {RELATIONS[selectionSuggestion.relation_kind]} · {selectionSuggestion.title}
          </p>
        )}
      </div>
    );
  }

  const contents = guideContents(unread ? emptyGuide(sourceSha256) : guide);
  const contentsElsewhere = contents.board > 0 || contents.framework;

  function selectTab(nextTab: ReadingTab) {
    track(`guide.tab.${nextTab}`);
    onTabChange(nextTab);
  }

  function switchSynthesisMode(nextMode: 'stream' | 'canvas' | 'classic') {
    track(`guide.mode.${nextMode}`);
    // The control that was used goes away with its view.
    notesTab.current?.focus({ preventScroll: true });
    if (
      typeof document !== 'undefined' &&
      'startViewTransition' in document &&
      typeof document.startViewTransition === 'function' &&
      !window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches
    ) {
      document.startViewTransition(() => {
        setSynthesisMode(nextMode);
      });
    } else {
      setSynthesisMode(nextMode);
    }
  }

  function renderClaimPicker(hidden: boolean, attachRef: boolean) {
    return (
      <details
        className="reading-claim-picker"
        hidden={hidden}
        ref={attachRef ? claimPicker : undefined}
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.preventDefault();
            closeClaimPicker();
          }
        }}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) {
            event.currentTarget.open = false;
          }
        }}
      >
        <summary
          className="reader-icon-button"
          aria-label="切换论点"
          title={claim ? `切换论点 · ${claim.title}` : '切换论点'}
        >
          <ReaderIcon name="more" />
        </summary>
        <div
          className="reading-claim-options"
          role="group"
          aria-label="论点列表"
          onMouseDown={(event) => event.preventDefault()}
        >
          <div className="reading-claim-menu-list">
            {guide.claims.map((item) => (
              <button
                key={item.id}
                aria-pressed={claim?.id === item.id}
                onClick={() => {
                  selectClaim(item.id);
                  closeClaimPicker();
                }}
              >
                <span>{item.title || '未命名论点'}</span>
                {claim?.id === item.id && <ReaderIcon name="check" />}
              </button>
            ))}
          </div>
          <button
            className="reading-claim-add"
            disabled={!!loaded.error}
            onClick={() => {
              addClaim();
              closeClaimPicker();
            }}
          >
            <ReaderIcon name="plus" />
            添加论点
          </button>
        </div>
      </details>
    );
  }

  return (
    <>
      <div className="reading-navigation">
        {hasReadingSurface ? (
          <>
            <div
              className="reading-tabs"
              role="tablist"
              aria-label="阅读与标注"
              onKeyDown={moveTabFocus}
            >
              {hasOutline && (
                <button
                  role="tab"
                  id="reading-tab-outline"
                  aria-controls="reading-panel-outline"
                  aria-selected={activeTab === 'outline'}
                  tabIndex={activeTab === 'outline' ? 0 : -1}
                  onClick={() => selectTab('outline')}
                >
                  章节
                </button>
              )}
              {hasMaterialsPanel && (
                <button
                  role="tab"
                  id="reading-tab-materials"
                  aria-controls="reading-panel-materials"
                  aria-selected={activeTab === 'materials'}
                  tabIndex={activeTab === 'materials' ? 0 : -1}
                  onClick={() => selectTab('materials')}
                >
                  图表公式
                  {materialCount > 0 && (
                    <span className="reading-primary-pill">{materialCount}</span>
                  )}
                </button>
              )}
              {hasAnnotationsPanel && (
                <button
                  role="tab"
                  id="reading-tab-annotations"
                  aria-controls="reading-panel-annotations"
                  aria-selected={activeTab === 'annotations'}
                  tabIndex={activeTab === 'annotations' ? 0 : -1}
                  onClick={() => selectTab('annotations')}
                >
                  所有标注
                  {annotationCount + conversationCount > 0 && (
                    <span className="reading-primary-pill">
                      {annotationCount + conversationCount}
                    </span>
                  )}
                </button>
              )}
              <button
                ref={notesTab}
                role="tab"
                id="reading-tab-notes"
                aria-controls="reading-panel-notes"
                aria-selected={inSynthesis}
                tabIndex={inSynthesis ? 0 : -1}
                onClick={() => {
                  // From another tab it returns to the view that was left; from a view, to the notes.
                  if (!inSynthesis) selectTab(lastSynthesisTabRef.current);
                  else if (effectiveSynthesisMode !== 'stream') switchSynthesisMode('stream');
                }}
              >
                笔记
                {contents.notes > 0 ? (
                  <span className="reading-primary-pill">{contents.notes}</span>
                ) : (
                  contentsElsewhere && (
                    <span
                      className="reading-content-dot"
                      role="img"
                      aria-label="白板或论点框架里有内容"
                      title="白板或论点框架里有内容"
                    />
                  )
                )}
              </button>
            </div>
          </>
        ) : (
          <div className="reading-tabs" role="tablist" aria-label="阅读层次">
            {availableTabs.map((item, index) => (
              <button
                key={item.id}
                ref={(element) => {
                  tabs.current[index] = element;
                }}
                role="tab"
                id={`reading-tab-${item.id}`}
                aria-controls={`reading-panel-${item.id}`}
                aria-selected={activeTab === item.id}
                tabIndex={activeTab === item.id ? 0 : -1}
                onClick={() => selectTab(item.id)}
                onKeyDown={(event) => {
                  const next =
                    event.key === 'ArrowRight'
                      ? (index + 1) % availableTabs.length
                      : event.key === 'ArrowLeft'
                        ? (index + availableTabs.length - 1) % availableTabs.length
                        : event.key === 'Home'
                          ? 0
                          : event.key === 'End'
                            ? availableTabs.length - 1
                            : null;
                  if (next !== null) {
                    event.preventDefault();
                    selectTab(availableTabs[next].id);
                    tabs.current[next]?.focus();
                  }
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
        )}
        {renderClaimPicker(hasReadingSurface || unread, !hasReadingSurface)}
        <button
          className="reader-icon-button"
          onClick={onClose}
          aria-label="收起阅读侧栏"
          title="收起阅读侧栏"
        >
          <ReaderIcon name="close" />
        </button>
      </div>
      {hasReadingSurface && inSynthesis && !showNotes && !unread && (
        <div className="reading-synthesis-bar">
          {hasObjectWorkspace && (
            <div className="reading-view-head">
              <button
                type="button"
                className="reading-back-notes"
                onClick={() => switchSynthesisMode('stream')}
              >
                <span aria-hidden="true">←</span>
                返回笔记
              </button>
              <strong>{effectiveSynthesisMode === 'canvas' ? '白板' : '论点框架'}</strong>
              <ArrangeMenu
                current={effectiveSynthesisMode === 'canvas' ? 'canvas' : 'classic'}
                contents={contents}
                onSelect={switchSynthesisMode}
              />
            </div>
          )}
          {effectiveSynthesisMode === 'classic' && (
            <div
              className="reading-synthesis-tabs"
              role="tablist"
              aria-label="论点框架的视图"
              onKeyDown={moveTabFocus}
            >
              {availableTabs.map((item, index) => (
                <button
                  key={item.id}
                  ref={(element) => {
                    tabs.current[index] = element;
                  }}
                  role="tab"
                  id={`reading-tab-${item.id}`}
                  aria-controls={`reading-panel-${item.id}`}
                  aria-selected={activeTab === item.id}
                  tabIndex={activeTab === item.id ? 0 : -1}
                  onClick={() => selectTab(item.id)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          )}
          {effectiveSynthesisMode === 'classic' && (
            <div className="reading-synthesis-actions">
              {remoteEnabled && (
                <>
                  <button
                    type="button"
                    className="reading-ai-synth-button"
                    disabled={synthesizing || save.saving || !!loaded.error}
                    title="基于高亮与已解析正文（或网页快照 / 未解析 PDF 的高亮锚点）生成带原文坐标的框架与关系图谱（不覆盖已有手写笔记）"
                    onClick={() => void runAiSynthesize('auto')}
                  >
                    {synthesizing ? '梳理中…' : 'AI 梳理图谱'}
                  </button>
                  {(annotationCount > 0 || (annotations && annotations.length > 0)) && (
                    <button
                      type="button"
                      className="reading-ai-synth-button is-secondary"
                      disabled={synthesizing || save.saving || !!loaded.error}
                      title="仅基于当前文档中的读者高亮与批注锚点整理框架与论点关系（支持未解析 PDF）"
                      onClick={() => void runAiSynthesize('highlights_only')}
                    >
                      {synthesizing ? '整理中…' : '基于高亮整理'}
                    </button>
                  )}
                </>
              )}
              {renderClaimPicker(false, true)}
            </div>
          )}
        </div>
      )}
      {!hideManualSynthesisChrome &&
        effectiveSynthesisMode === 'classic' &&
        guide.claims.length > 0 && (
          <div className="reading-claim-strip" role="group" aria-label="快速切换论点">
            {guide.claims.map((item, idx) => (
              <button
                key={item.id}
                type="button"
                className={item.id === claim?.id ? 'is-active' : undefined}
                aria-pressed={item.id === claim?.id}
                title={item.title || `论点 ${idx + 1}`}
                onClick={() => selectClaim(item.id)}
              >
                <span className="reading-claim-strip-index">{idx + 1}</span>
                <span className="reading-claim-strip-title">{item.title || `论点 ${idx + 1}`}</span>
                {item.relations.length > 0 && (
                  <small className="reading-claim-strip-count">{item.relations.length}</small>
                )}
              </button>
            ))}
            <button
              type="button"
              className="reading-claim-strip-add"
              disabled={!!loaded.error}
              onClick={addClaim}
            >
              + 新论点
            </button>
          </div>
        )}
      <div
        className={`reading-guide-scroll ${inReadingView ? 'is-reading-list' : effectiveSynthesisMode === 'canvas' ? 'is-canvas-mode' : effectiveSynthesisMode === 'stream' ? 'is-stream-mode' : activeTab === 'framework' ? 'is-framework' : activeTab === 'relations' ? 'is-relations' : ''}`}
        ref={scroll}
        onScroll={() => {
          if (showNotes && scroll.current) notesScroll.current = scroll.current.scrollTop;
        }}
      >
        {hasOutline && (
          <div
            role="tabpanel"
            id="reading-panel-outline"
            aria-labelledby="reading-tab-outline"
            hidden={activeTab !== 'outline'}
          >
            {outline}
          </div>
        )}
        {hasMaterialsPanel && (
          <div
            role="tabpanel"
            id="reading-panel-materials"
            aria-labelledby="reading-tab-materials"
            hidden={activeTab !== 'materials'}
          >
            {materialsPanel}
          </div>
        )}
        {hasAnnotationsPanel && (
          <div
            role="tabpanel"
            id="reading-panel-annotations"
            aria-labelledby="reading-tab-annotations"
            hidden={activeTab !== 'annotations'}
          >
            {annotationsPanel}
          </div>
        )}
        {!unread &&
          !loaded.error &&
          !hideManualSynthesisChrome &&
          asideDrafts.map((draft, index) => (
            <div className="reading-legacy-banner" role="status" key={index}>
              <span>
                浏览器里有一份草稿，是没读到已保存的内容时写的。只把里面新记的笔记补了进来，其余没有放进来，可以下载留底。
              </span>
              <div className="reading-legacy-banner-actions">
                <button
                  className="button small"
                  onClick={() =>
                    download(
                      JSON.stringify(draft, null, 2),
                      `${paperId}-reading-draft.json`,
                      'application/json',
                    )
                  }
                >
                  下载草稿
                </button>
                <button className="button small" onClick={() => dropAside(draft)}>
                  不要这份草稿
                </button>
              </div>
            </div>
          ))}
        {notesOpened.current && ObjectStreamView && (
          <div
            role="tabpanel"
            id="reading-panel-notes"
            aria-labelledby="reading-tab-notes"
            hidden={!showNotes}
          >
            <ObjectStreamView
              paperId={paperId}
              canvas={guide.objectCanvas}
              materials={materials}
              annotations={annotations}
              highlightItems={highlightItems}
              notes={guide.inbox}
              activeClaim={claim}
              onNotesChange={(notes, nextCanvas) =>
                update({
                  ...guideRef.current,
                  inbox: notes,
                  ...(nextCanvas ? { objectCanvas: nextCanvas } : {}),
                })
              }
              onPromoteNote={(id) => {
                const promoted = promoteInboxItemToClaim(guideRef.current, id, page);
                update(promoted.guide);
                setSelectedId(promoted.claimId);
                setSynthesisMode('classic');
                onTabChange('details');
                setNotice('已把这条笔记升格为论点。');
              }}
              onAttachNote={(id, claimId) => {
                update(attachInboxItemToClaim(guideRef.current, id, claimId).guide);
                setNotice('已挂入论点的论证补充。');
              }}
              pendingSource={pendingSources[0]}
              currentPage={page}
              disabled={!!loaded.error}
              onCanvasChange={(nextCanvas) =>
                update(withObjectCanvas(guideRef.current, nextCanvas))
              }
              onOpenSource={onOpenSource}
              onJumpMaterial={onJumpMaterial}
              onStartCaptureMaterial={onStartCaptureMaterial}
              onOpenInfiniteCanvas={(focusNodeId) => {
                setSynthesisMode('canvas');
                setCanvasFullscreenOpen(true);
                setCanvasFocusReq({ nodeId: focusNodeId, nonce: crypto.randomUUID() });
              }}
              arrangeMenu={<ArrangeMenu contents={contents} onSelect={switchSynthesisMode} />}
            />
          </div>
        )}

        {!inReadingView && effectiveSynthesisMode === 'canvas' && InfiniteCanvasView && (
          <InfiniteCanvasView
            paperId={paperId}
            paperTitle={title}
            canvas={guide.objectCanvas}
            materials={materials}
            annotations={annotations}
            highlightItems={highlightItems}
            currentPage={page}
            disabled={!!loaded.error}
            focusNodeRequest={canvasFocusReq}
            fullscreenOpen={canvasFullscreenOpen}
            onFullscreenChange={setCanvasFullscreenOpen}
            onBackToNotes={() => {
              setCanvasFullscreenOpen(false);
              switchSynthesisMode('stream');
            }}
            onInteractionActiveChange={(active) => {
              midStrokeDragRef.current = active;
              if (!active && pendingExternalReloadRef.current && typeof window !== 'undefined') {
                pendingExternalReloadRef.current = false;
                window.dispatchEvent(
                  new CustomEvent('xuntu:reading-guide-updated', { detail: { paperId } }),
                );
              }
            }}
            onCanvasChange={(nextCanvas) => update(withObjectCanvas(guideRef.current, nextCanvas))}
            onOpenSource={onOpenSource}
            onJumpMaterial={onJumpMaterial}
            onStartCaptureMaterial={onStartCaptureMaterial}
            onUndo={undo}
            onRedo={redo}
            canUndo={!!past.length}
            canRedo={!!future.length}
          />
        )}

        <div
          className="reading-intro"
          hidden={hideManualSynthesisChrome || effectiveSynthesisMode !== 'classic'}
        >
          <span>PASS 0{safeTabIndex + 1}</span>
          <h3>{availableTabs[safeTabIndex].question}</h3>
        </div>
        {unread && (readError || inSynthesis || arrivals.length > 0) && (
          <div className="reading-unread" role={readError ? 'alert' : 'status'}>
            <strong>
              {readError ? '没读到已保存的笔记、白板和论点' : '正在读取已保存的笔记、白板和论点…'}
            </strong>
            {readError && <p>{readError}</p>}
            <p>读到之前不能写。</p>
            {arrivals.length > 0 && (
              <p>{`刚从页面送来的 ${arrivals.length} 条，读到以后会加上。`}</p>
            )}
            {(readError || arrivals.length > 0) && (
              <div className="reading-legacy-banner-actions">
                {readError && (
                  <button type="button" className="button small primary" onClick={readAgain}>
                    重新读取
                  </button>
                )}
                {arrivals.length > 0 && (
                  <button type="button" className="button small" onClick={() => setArrivals([])}>
                    不加了
                  </button>
                )}
              </div>
            )}
          </div>
        )}
        {(loaded.error || save.error) && (
          <p role="alert" className="error">
            {loaded.error || save.error}
          </p>
        )}
        {legacyBackup && !hideManualSynthesisChrome && (
          <div className="reading-legacy-banner" role="status">
            <span>检测到当前浏览器中还有一份旧版阅读缓存，是否导入替换？</span>
            <div className="reading-legacy-banner-actions">
              <button
                className="button small primary"
                onClick={() => {
                  const chosen = legacyBackup;
                  setLegacyBackup(null);
                  clearStorageKey(storageKey);
                  update(chosen);
                  setNotice('已采用浏览器旧版阅读记录并保存到本机数据库。');
                }}
              >
                导入替换
              </button>
              <button
                className="button small"
                onClick={() => {
                  setLegacyBackup(null);
                  clearStorageKey(storageKey);
                }}
              >
                保留数据库版
              </button>
            </div>
          </div>
        )}
        <details
          className="reading-source-tray"
          hidden={hideManualSynthesisChrome || effectiveSynthesisMode !== 'classic'}
          open={pendingSources.length && activeTab !== 'relations' ? true : undefined}
        >
          <summary>
            {pendingSources.length
              ? tab === 'relations'
                ? '原文来源与类型'
                : `待归入的原文 · ${pendingSources.length} 段 · p. ${pendingSources[0].page}`
              : '关联原文'}
          </summary>
          <p>先点中原文上的一条高亮或框选；再在下方要关联的字段点「＋ 关联当前原文」。</p>
          {!!(capturedWebSource || capturedAnnotation) && (
            <div className="reading-source-options">
              <label>
                原文来源
                <select
                  aria-label="待归入原文的来源"
                  value={sourceMode}
                  onChange={(event) =>
                    setSourceMode(event.target.value as 'selection' | 'annotation')
                  }
                >
                  {capturedWebSource && <option value="selection">刚送来的原文</option>}
                  {capturedAnnotation && <option value="annotation">最近选中的标注</option>}
                </select>
              </label>
              <label>
                内容类型
                <select
                  aria-label="原文内容类型"
                  value={sourceKind}
                  onChange={(event) => setSourceKind(event.target.value as ReadingSource['kind'])}
                >
                  <option value="text">文字摘录</option>
                  <option value="figure">图</option>
                  <option value="table">表</option>
                  <option value="equation">公式</option>
                </select>
              </label>
            </div>
          )}
          {pendingSources.length > 0 && tab !== 'relations' && (
            <>
              <ReadingSourcePreview source={pendingSources[0]} pdf={pdf} onOpen={onOpenSource} />
              {renderSelectionAssistBar()}
            </>
          )}
        </details>
        <div
          className="reading-history"
          hidden={hideManualSynthesisChrome || effectiveSynthesisMode !== 'classic'}
        >
          <button disabled={!past.length || !!loaded.error || synthesizing} onClick={undo}>
            撤销
          </button>
          <button disabled={!future.length || !!loaded.error || synthesizing} onClick={redo}>
            重做
          </button>
        </div>
        <div
          role="tabpanel"
          id="reading-panel-framework"
          aria-labelledby="reading-tab-framework"
          hidden={effectiveSynthesisMode !== 'classic' || activeTab !== 'framework'}
        >
          <FrameworkReview
            guide={guide}
            claim={claim}
            pdf={pdf}
            onOpenSource={onOpenSource}
            onAddClaim={addClaim}
            onExplore={() => onTabChange('relations')}
            disabled={!!loaded.error}
            onChange={update}
            sourceLinks={sourceLinks}
          />
          <label className="reading-reflection">
            综合判断：贡献、边界与比较
            <textarea
              aria-label="综合判断：贡献、边界与比较"
              value={guide.recall}
              placeholder="作者针对……提出……；相较于……，在……条件下……，但……仍需核验。"
              disabled={!!loaded.error}
              onChange={(event) => update({ ...guide, recall: event.target.value })}
            />
          </label>
          {sourceLinks('recall', [], '综合判断')}
        </div>

        <div
          role="tabpanel"
          id="reading-panel-relations"
          aria-labelledby="reading-tab-relations"
          hidden={effectiveSynthesisMode !== 'classic' || activeTab !== 'relations'}
        >
          {claim ? (
            <>
              <ReadingRelationGraph
                key={claim.id}
                claim={claim}
                guide={guide}
                onGuideChange={update}
                sourceLinks={sourceLinks}
                onOpenFramework={() => onTabChange('framework')}
                pdf={pdf}
                disabled={!!loaded.error}
                sources={pendingSources}
                onChange={(next) => patchClaim(next)}
                onOpenSource={onOpenSource}
                onSelectRelation={setRelationId}
                onUndo={undo}
                onRedo={redo}
                canUndo={!!past.length}
                canRedo={!!future.length}
              />
              {relation && (
                <details className="reading-add-evidence">
                  <summary>{relation.title} · 原文关联</summary>
                  {sourceLinks(
                    `relation:${claim.id}:${relation.id}`,
                    [relation.source],
                    relation.title,
                  )}
                </details>
              )}
              <details className="reading-add-evidence">
                <summary>＋ 用当前原文支持或解释论点</summary>
                {pendingSources.length ? (
                  <form
                    onSubmit={(event) => {
                      event.preventDefault();
                      addSource();
                    }}
                  >
                    {renderSelectionAssistBar()}
                    <label>
                      来源名称
                      <input
                        required
                        value={evidenceTitle}
                        placeholder="例如：表 2 的实验结果"
                        onChange={(event) => setEvidenceTitle(event.target.value)}
                      />
                    </label>
                    <label>
                      这个来源的作用
                      <select
                        value={kind}
                        onChange={(event) => setKind(event.target.value as RelationKind)}
                      >
                        {Object.entries(RELATIONS).map(([value, label]) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      为什么有关联？
                      <textarea
                        required
                        value={reason}
                        placeholder="解释它支持或限制论点的哪一部分。"
                        onChange={(event) => setReason(event.target.value)}
                      />
                    </label>
                    <button className="button small" disabled={!!loaded.error}>
                      保存关联
                    </button>
                  </form>
                ) : (
                  <p>请先选择文字或点击原文标注。</p>
                )}
              </details>
            </>
          ) : (
            <div className="reading-empty">
              <p>先确定一个论点，再追踪它与证据的关系。</p>
              <button className="button small" onClick={addClaim} disabled={!!loaded.error}>
                添加第一个论点
              </button>
            </div>
          )}
        </div>

        <div
          role="tabpanel"
          id="reading-panel-details"
          aria-labelledby="reading-tab-details"
          hidden={effectiveSynthesisMode !== 'classic' || activeTab !== 'details'}
        >
          {claim ? (
            <div className="reading-detail-fields">
              <div className="reading-claim-send">
                <button
                  type="button"
                  className="reading-pin-source"
                  disabled={!!loaded.error}
                  title="把这条论点送入专题画布；画布上只记它在哪，改了这里，卡片跟着变"
                  onClick={(event) =>
                    askSendToCanvas(event.currentTarget, async () => ({
                      kind: 'claim',
                      paperId,
                      objectId: claim.id,
                    }))
                  }
                >
                  送入专题画布…
                </button>
              </div>
              <label>
                论点名称
                <input
                  value={claim.title}
                  disabled={!!loaded.error}
                  onChange={(event) => patchClaim({ title: event.target.value })}
                />
              </label>
              <label>
                完整陈述
                <textarea
                  aria-label="完整陈述"
                  value={claim.statement}
                  disabled={!!loaded.error}
                  placeholder="保留条件、比较对象与适用范围。"
                  onChange={(event) => patchClaim({ statement: event.target.value })}
                />
              </label>
              {sourceLinks(`claim:${claim.id}:statement`, [claim.source], '完整陈述')}
              <label>
                关键公式 / 定义
                <textarea
                  aria-label="关键公式 / 定义"
                  className="reading-formula"
                  value={claim.formula}
                  disabled={!!loaded.error}
                  placeholder="写下公式或需要精确定义的概念。"
                  onChange={(event) => patchClaim({ formula: event.target.value })}
                />
              </label>
              {sourceLinks(`claim:${claim.id}:formula`, [], '关键公式')}
              <label>
                推理与解释
                <textarea
                  aria-label="推理与解释"
                  rows={5}
                  value={claim.detail}
                  disabled={!!loaded.error}
                  placeholder="一步步解释它如何成立。"
                  onChange={(event) => patchClaim({ detail: event.target.value })}
                />
              </label>
              {sourceLinks(`claim:${claim.id}:detail`, [], '推理与解释')}
              <label>
                待解释的问题
                <textarea
                  aria-label="待解释的问题"
                  value={claim.question}
                  disabled={!!loaded.error}
                  placeholder="哪个假设或步骤还不清楚？"
                  onChange={(event) => patchClaim({ question: event.target.value })}
                />
              </label>
              {sourceLinks(`claim:${claim.id}:question`, [], '待解释的问题')}
              <label className="reading-reflection">
                我的理解与疑问
                <textarea
                  aria-label="我的理解与疑问"
                  value={claim.reflection}
                  disabled={!!loaded.error}
                  placeholder="尝试解释，再回到原文检查。"
                  onChange={(event) => patchClaim({ reflection: event.target.value })}
                />
              </label>
              {sourceLinks(`claim:${claim.id}:reflection`, [], '我的理解')}
            </div>
          ) : (
            <div className="reading-empty">
              <p>把一个值得细读的陈述加入阅读记录。</p>
              <button className="button small" onClick={addClaim} disabled={!!loaded.error}>
                ＋ 添加论点
              </button>
            </div>
          )}
        </div>
        {notice && (
          <p role="status" className="reading-notice" hidden={hideManualSynthesisChrome}>
            {notice}
          </p>
        )}
        <footer
          className="reading-method"
          hidden={hideManualSynthesisChrome || effectiveSynthesisMode !== 'classic'}
        >
          阅读方法参考{' '}
          <a
            href="https://systems.cs.columbia.edu/ds2-class/papers/keshav-paper.pdf"
            target="_blank"
            rel="noreferrer"
          >
            S. Keshav · How to Read a Paper ↗
          </a>
        </footer>
      </div>
      <footer
        className="reading-guide-footer"
        hidden={hideManualSynthesisChrome || unread || effectiveSynthesisMode === 'canvas'}
      >
        <span role="status">
          {save.error
            ? '尚未保存'
            : loaded.error
              ? '读取失败'
              : save.saving
                ? '保存中…'
                : save.saved
                  ? remoteEnabled
                    ? '已存本机库'
                    : '已保存'
                  : '自动保存'}
        </span>
        <div>
          <input
            ref={importInputRef}
            type="file"
            accept=".json,application/json"
            hidden
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (!file) return;
              void file
                .text()
                .then((raw) => {
                  const imported = enrichExampleSources(
                    readGuide(raw, sourceSha256, pageCount),
                    pageCount,
                  );
                  update(imported);
                  setSelectedId(imported.claims[0]?.id || '');
                  setNotice('已导入阅读记录 JSON 并保存到本机数据库。');
                })
                .catch((error) => {
                  noteSave({ error: messageOf(error, '导入的阅读记录 JSON 无效。') });
                });
            }}
          />
          <button
            title="从本地 JSON 文件导入研读框架记录"
            disabled={!!loaded.error}
            onClick={() => importInputRef.current?.click()}
          >
            导入记录
          </button>
          <button
            onClick={() => {
              track('export.guide.summary');
              download(
                guideMarkdown(title, guide),
                `${paperId}-reading-summary.md`,
                'text/markdown;charset=utf-8',
              );
            }}
          >
            导出摘要 ↗
          </button>
          <button
            title="下载完整阅读记录 JSON"
            onClick={() => {
              track('export.guide.json');
              download(
                JSON.stringify(guide, null, 2),
                `${paperId}-reading-guide.json`,
                'application/json',
              );
              noteSave({ unsaved: false });
            }}
          >
            下载记录
          </button>
        </div>
      </footer>
    </>
  );
}
