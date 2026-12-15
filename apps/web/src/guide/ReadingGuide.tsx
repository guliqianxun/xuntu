import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentType,
  type ReactNode,
} from 'react';
import { track } from '../app/usage';
import {
  addInboxItem,
  appendSources,
  attachInboxItemToClaim,
  collectLegacyLocalGuides,
  createInboxItem,
  fetchRemoteReadingGuide,
  GUIDE_DRAFT_PREFIX,
  guideMarkdown,
  isSynthesisTab,
  isValidCanvasImageSrc,
  LEGACY_GUIDE_PREFIX,
  migrateLegacyReadingGuides,
  pinInboxItemSource,
  pinRemoteReadingAnchor,
  pinSourceAtField,
  promoteInboxItemToClaim,
  readGuide,
  RELATIONS,
  removeInboxItem,
  saveRemoteReadingGuide,
  sourceFromAnnotation,
  sourcesFromSelection,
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
import type { NativeAnnotation, SelectionExcerpt } from '../reader/paper-reader-state';
import type { DocumentMaterialItem, MaterialKind } from '../reader/document-materials';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { ReadingSourcePreview } from './ReadingSourcePreview';
import { AtomicInboxPanel } from './AtomicInboxPanel';
import { FrameworkReview } from './FrameworkReview';
import { ReadingRelationGraph } from './ReadingRelationGraph';
import { cleanArgumentGraph } from './reading-graph';
import { ReaderIcon } from '../reader/ReaderIcon';
import type { ObjectStreamPanelProps } from './ObjectStreamPanel';
import type { StreamHighlightItem } from './object-canvas';
import type { InfiniteObjectCanvasProps } from './InfiniteObjectCanvas';

const TABS = [
  { id: 'framework', label: '框架', question: '作者的论证如何成立？' },
  { id: 'relations', label: '关系', question: '论点由什么支撑？' },
  { id: 'details', label: '细节', question: '我能解释其中的推理吗？' },
] as const;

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
  incomingSelection: { id: string; parts: SelectionExcerpt[]; autoCreateClaim?: boolean } | null;
  incomingAnnotationClaim?: { id: string; annotation: NativeAnnotation } | null;
  incomingInboxCapture?: {
    id: string;
    source: ReadingSource;
    title?: string;
    body?: string;
  } | null;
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
  children: ReactNode;
};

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
  incomingSelection,
  incomingAnnotationClaim,
  incomingInboxCapture,
  incomingWebSource,
  outline,
  materialsPanel,
  materialCount = 0,
  annotationsPanel,
  annotationCount = 0,
  materials,
  highlightItems,
  onJumpMaterial,
  onStartCaptureMaterial,
  incomingCanvasMaterial,
  objectStreamComponent: ObjectStreamView,
  infiniteCanvasComponent: InfiniteCanvasView,
  children,
}: Props) {
  const hasObjectWorkspace = Boolean(ObjectStreamView && InfiniteCanvasView);
  const [synthesisMode, setSynthesisMode] = useState<'stream' | 'canvas' | 'classic'>(() =>
    ObjectStreamView && InfiniteCanvasView ? 'stream' : 'classic',
  );
  const effectiveSynthesisMode = hasObjectWorkspace ? synthesisMode : 'classic';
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
  const remoteFetcher =
    typeof window !== 'undefined' && typeof window.fetch === 'function'
      ? window.fetch.bind(window)
      : null;
  const remoteEnabled = remoteFetcher !== null;
  const storageKey = `${LEGACY_GUIDE_PREFIX}${paperId}:${sourceSha256}`;
  const draftKey = `${GUIDE_DRAFT_PREFIX}${paperId}:${sourceSha256}`;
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
        error: error instanceof Error ? error.message : '无法读取浏览器中的阅读记录。',
      };
    }
  });
  const [guide, setGuide] = useState<Guide>(loaded.guide);
  const guideRef = useRef<Guide>(guide);
  guideRef.current = guide;
  const [remoteHydrated, setRemoteHydrated] = useState(!remoteEnabled);
  const remoteHydratedRef = useRef(!remoteEnabled);
  const [selectedId, setSelectedId] = useState(loaded.guide.claims[0]?.id || '');
  const [relationId, setRelationId] = useState('');
  const [saveError, setSaveError] = useState('');
  const [unsaved, setUnsaved] = useState(false);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [synthesizing, setSynthesizing] = useState(false);
  const [pinning, setPinning] = useState(false);
  const [legacyBackup, setLegacyBackup] = useState<Guide | null>(null);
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
  const importInputRef = useRef<HTMLInputElement>(null);
  const handledClaimReqRef = useRef('');
  const handledInboxReqRef = useRef('');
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
    if (incomingSelection) {
      setSourceMode('selection');
      setSourceKind('text');
      if (
        incomingSelection.autoCreateClaim &&
        handledClaimReqRef.current !== incomingSelection.id
      ) {
        handledClaimReqRef.current = incomingSelection.id;
        const srcs = sourcesFromSelection(incomingSelection.parts);
        if (srcs.length && !loaded.error) {
          const current = guideRef.current;
          const next = blankClaim(srcs[0].page);
          next.statement = srcs.map((s) => s.quote || '').join('\n');
          next.source = srcs[0];
          update({
            ...current,
            claims: [...current.claims, next],
            sources: { ...current.sources, [`claim:${next.id}:statement`]: srcs },
          });
          setSelectedId(next.id);
          setSynthesisMode('classic');
          if (tab !== 'framework') onTabChange('details');
          setNotice('已由所选原文直接创建新论点。');
        }
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingSelection]);
  useEffect(() => {
    if (incomingAnnotationClaim && handledClaimReqRef.current !== incomingAnnotationClaim.id) {
      handledClaimReqRef.current = incomingAnnotationClaim.id;
      const src = sourceFromAnnotation(incomingAnnotationClaim.annotation);
      if (!loaded.error) {
        const current = guideRef.current;
        const next = blankClaim(src.page);
        next.statement = src.quote || '';
        next.source = src;
        update({
          ...current,
          claims: [...current.claims, next],
          sources: { ...current.sources, [`claim:${next.id}:statement`]: [src] },
        });
        setSelectedId(next.id);
        setSynthesisMode('classic');
        if (tab !== 'framework') onTabChange('details');
        setNotice('已由该标注直接创建新论点。');
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingAnnotationClaim]);
  useEffect(() => {
    if (incomingInboxCapture && handledInboxReqRef.current !== incomingInboxCapture.id) {
      handledInboxReqRef.current = incomingInboxCapture.id;
      if (!loaded.error) {
        const item = createInboxItem({
          kind: 'snippet',
          title: incomingInboxCapture.title,
          body: incomingInboxCapture.body ?? incomingInboxCapture.source.quote ?? '',
          attribution: 'paper',
          source: incomingInboxCapture.source,
        });
        update(addInboxItem(guideRef.current, item));
        setNotice('已收入 L0 原子收件箱，可随时升格为论点或挂入细节。');
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingInboxCapture]);
  useEffect(() => {
    if (incomingWebSource && handledWebReqRef.current !== incomingWebSource.id) {
      handledWebReqRef.current = incomingWebSource.id;
      const src = structuredClone(incomingWebSource.source);
      setCapturedWebSource(src);
      setSourceMode('selection');
      setSourceKind(src.kind || 'text');
      if (incomingWebSource.autoCreateClaim && !loaded.error) {
        const current = guideRef.current;
        const next = blankClaim(src.page);
        next.statement = src.quote || '';
        next.source = src;
        update({
          ...current,
          claims: [...current.claims, next],
          sources: { ...current.sources, [`claim:${next.id}:statement`]: [src] },
        });
        setSelectedId(next.id);
        setSynthesisMode('classic');
        if (tab !== 'framework') onTabChange('details');
        setNotice('已由网页选文直接创建新论点。');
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
      sourceMode === 'selection' && incomingSelection
        ? sourcesFromSelection(incomingSelection.parts)
        : sourceMode === 'selection' && capturedWebSource
          ? [capturedWebSource]
          : capturedAnnotation
            ? [sourceFromAnnotation(capturedAnnotation)]
            : capturedWebSource
              ? [capturedWebSource]
              : [];
    return values.map((source) => ({ ...source, kind: sourceKind }));
  }, [sourceMode, incomingSelection, capturedAnnotation, capturedWebSource, sourceKind]);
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
  const blocked = !!saveError && unsaved;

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
    setSaving(true);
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
            clearStorageKey(storageKey);
            setSaveError('');
            setUnsaved(false);
            setSaved(true);
          }
        } catch (error) {
          setSaveError(
            error instanceof Error
              ? error.message
              : '无法保存到本机数据库。请先下载记录或检查服务状态。',
          );
          setUnsaved(true);
          setSaved(false);
          break;
        }
      }
    } finally {
      inFlightRef.current = false;
      setSaving(false);
    }
  }

  function queueRemoteSave(target: Guide) {
    const normalized: Guide = target.example ? { ...target, example: false } : target;
    try {
      localStorage.setItem(draftKey, JSON.stringify(normalized));
    } catch {
      // Remote SQLite save remains primary even if browser localStorage is full.
    }
    queuedGuideRef.current = normalized;
    if (remoteHydratedRef.current) {
      void flushRemoteQueue();
    }
  }

  useEffect(() => {
    if (!remoteFetcher || loaded.error) return;
    let active = true;
    remoteHydratedRef.current = false;
    setRemoteHydrated(false);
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
          baseVersionRef.current = remote.version;
          remoteHydratedRef.current = true;
          setRemoteHydrated(true);
          if (queuedGuideRef.current !== null) {
            void flushRemoteQueue();
            return;
          }
          if (loaded.fromDraft && JSON.stringify(loaded.guide) !== JSON.stringify(remoteGuide)) {
            queueRemoteSave(loaded.guide);
            return;
          }
          clearStorageKey(draftKey);
          guideRef.current = remoteGuide;
          setGuide(remoteGuide);
          setSelectedId((prev) =>
            remoteGuide.claims.some((c) => c.id === prev) ? prev : remoteGuide.claims[0]?.id || '',
          );
          setSaved(true);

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
        remoteHydratedRef.current = true;
        setRemoteHydrated(true);
        setSaveError(error instanceof Error ? error.message : '无法连接本机数据库读取研读框架。');
      }
    })();
    return () => {
      active = false;
      controller?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [paperId, sourceSha256, pageCount]);

  useEffect(() => {
    if (
      !incomingCanvasMaterial ||
      handledCanvasMatRef.current === incomingCanvasMaterial.id ||
      loaded.error
    ) {
      return;
    }
    handledCanvasMatRef.current = incomingCanvasMaterial.id;
    const item = incomingCanvasMaterial.item;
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
      if (incomingCanvasMaterial.openCanvas) {
        setSynthesisMode('canvas');
        setCanvasFocusReq({ nodeId: newNode.id, nonce: incomingCanvasMaterial.id });
      }
      setNotice(`已将新框选的「${item.label}」同步加入对象流与白板。`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per incoming request/load; update/tab/loaded are read at that moment, and update is recreated every render
  }, [incomingCanvasMaterial]);

  useEffect(() => {
    if (!remoteFetcher || loaded.error || typeof window === 'undefined') return;
    let active = true;
    let reloadController: AbortController | null = null;

    const reloadFromBackend = async () => {
      if (!active || !remoteFetcher) return;
      if (
        midStrokeDragRef.current ||
        inFlightRef.current ||
        queuedGuideRef.current !== null ||
        unsaved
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
        setSaveError('');
        setUnsaved(false);
        setSaved(true);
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
  }, [paperId, sourceSha256, pageCount, unsaved]);

  useLayoutEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0;
  }, [activeTab]);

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
    setSaveError('');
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
      setNotice('已锁定为不可变证据锚点；后续删改页面高亮不会影响此证据。');
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : '证据锁定失败，请重试。');
    } finally {
      setPinning(false);
    }
  }

  async function confirmPinInboxSource(itemId: string, target: ReadingSource) {
    if (loaded.error || pinning || (!target.position && !target.webAnchor)) return;
    setPinning(true);
    setSaveError('');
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
      update(pinInboxItemSource(guideRef.current, itemId, pinned));
      setNotice('已锁定此条收件箱证据为不可变锚点。');
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : '证据锁定失败，请重试。');
    } finally {
      setPinning(false);
    }
  }

  function update(next: Guide, record = true) {
    if (loaded.error) return;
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
      setSaveError('');
      setUnsaved(false);
      setSaved(true);
    } catch {
      setSaveError('浏览器无法保存。请下载阅读记录后再离开。');
      setUnsaved(true);
      setSaved(false);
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
    if (!remoteFetcher || synthesizing || saving || loaded.error) return;
    setSynthesizing(true);
    setSaveError('');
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
        setUnsaved(false);
        setSaved(true);
        if (
          nextGuide.claims.length &&
          (!selectedId || !nextGuide.claims.some((c) => c.id === selectedId))
        ) {
          setSelectedId(nextGuide.claims[0].id);
        }
        onTabChange('relations');
        const stats = result.stats;
        const prefix = mode === 'highlights_only' ? '基于高亮' : 'AI ';
        setNotice(
          stats
            ? `${prefix}已梳理 ${stats.claims_added ?? 0} 个论点、${stats.relations_added ?? 0} 条证据关系与 ${stats.inbox_added ?? 0} 条收件箱（草稿态，点击证据可跳回原文核对）。`
            : `${prefix}已完成知识图谱梳理（草稿态，点击证据可跳回原文核对）。`,
        );
      }
    } catch (failure) {
      setSaveError(
        failure instanceof Error ? failure.message : 'AI 图谱梳理失败，请检查解析状态与模型设置。',
      );
    } finally {
      setSynthesizing(false);
    }
  }

  async function runSelectionSuggest() {
    const primarySource = pendingSources[0];
    const quote = primarySource?.quote?.trim() || '';
    if (!remoteFetcher || !quote || selectionSuggesting || loaded.error) return;
    setSelectionSuggesting(true);
    setSaveError('');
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
      setSaveError(
        failure instanceof Error ? failure.message : 'AI 选区分析失败，请检查模型设置。',
      );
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
    const item = createInboxItem({
      kind: selectionSuggestion.inbox_kind,
      title: selectionSuggestion.title,
      body: selectionSuggestion.statement,
      attribution: selectionSuggestion.attribution,
      source: pendingSources[0],
    });
    update(addInboxItem(guideRef.current, item));
    setNotice(`已按 AI 建议收入收件箱「${item.title}」。`);
  }

  function renderSelectionAssistBar() {
    if (!remoteEnabled || !pendingSources.length || !(pendingSources[0]?.quote || '').trim()) {
      return null;
    }
    const targetLabels: Record<SelectionSuggestionResponse['recommended_target'], string> = {
      claim: '新论点',
      evidence: '论点证据',
      inbox: '原子收件箱',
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
                + 收入收件箱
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

  const synthesisBadgeCount =
    (guide.example ? 0 : guide.claims.length) +
    (guide.inbox?.length || 0) +
    (guide.objectCanvas?.nodes.length || 0);

  function selectTab(nextTab: ReadingTab) {
    track(`guide.tab.${nextTab}`);
    onTabChange(nextTab);
  }

  function switchSynthesisMode(nextMode: 'stream' | 'canvas' | 'classic') {
    track(`guide.mode.${nextMode}`);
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
            <div className="reading-tabs" role="tablist" aria-label="阅读与标注">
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
                  {annotationCount > 0 && (
                    <span className="reading-primary-pill">{annotationCount}</span>
                  )}
                </button>
              )}
            </div>
            <button
              type="button"
              className="reading-synthesis-toggle"
              aria-expanded={inSynthesis}
              title={
                inSynthesis
                  ? '收起深度梳理，回到纯阅读与标注视图'
                  : '展开框架、论证关系图与细节等梳理工具'
              }
              onClick={() => {
                if (inSynthesis) {
                  selectTab(hasAnnotationsPanel ? 'annotations' : 'outline');
                } else {
                  selectTab(lastSynthesisTabRef.current);
                }
              }}
            >
              梳理
              {synthesisBadgeCount > 0 && (
                <span className="reading-primary-pill">{synthesisBadgeCount}</span>
              )}
              <span aria-hidden="true">{inSynthesis ? '▴' : '▾'}</span>
            </button>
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
        {renderClaimPicker(hasReadingSurface, !hasReadingSurface)}
        <button
          className="reader-icon-button"
          onClick={onClose}
          aria-label="收起阅读侧栏"
          title="收起阅读侧栏"
        >
          <ReaderIcon name="close" />
        </button>
      </div>
      {hasReadingSurface && inSynthesis && (
        <div className="reading-synthesis-bar">
          {hasObjectWorkspace && (
            <div className="reading-synthesis-mode-switch" role="group" aria-label="梳理工作区视图">
              <button
                type="button"
                aria-pressed={effectiveSynthesisMode === 'stream'}
                onClick={() => switchSynthesisMode('stream')}
              >
                对象流
              </button>
              <button
                type="button"
                aria-pressed={effectiveSynthesisMode === 'canvas'}
                onClick={() => switchSynthesisMode('canvas')}
              >
                无限白板
              </button>
              <button
                type="button"
                aria-pressed={effectiveSynthesisMode === 'classic'}
                title="经典三层框架（框架 / 关系 / 细节）"
                onClick={() => switchSynthesisMode('classic')}
              >
                经典框架
              </button>
            </div>
          )}
          {effectiveSynthesisMode === 'classic' && (
            <div className="reading-synthesis-tabs" role="tablist" aria-label="梳理形式">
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
                    disabled={synthesizing || saving || !!loaded.error}
                    title="基于高亮与已解析正文（或网页快照 / 未解析 PDF 的高亮锚点）生成带原文坐标的框架与关系图谱（不覆盖已有手写笔记）"
                    onClick={() => void runAiSynthesize('auto')}
                  >
                    {synthesizing ? '梳理中…' : 'AI 梳理图谱'}
                  </button>
                  {(annotationCount > 0 || (annotations && annotations.length > 0)) && (
                    <button
                      type="button"
                      className="reading-ai-synth-button is-secondary"
                      disabled={synthesizing || saving || !!loaded.error}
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
        {!inReadingView && effectiveSynthesisMode === 'stream' && ObjectStreamView && (
          <ObjectStreamView
            canvas={guide.objectCanvas}
            materials={materials}
            annotations={annotations}
            highlightItems={highlightItems}
            pendingSource={pendingSources[0]}
            currentPage={page}
            disabled={!!loaded.error}
            onCanvasChange={(nextCanvas) =>
              update({ ...guideRef.current, objectCanvas: nextCanvas })
            }
            onOpenSource={onOpenSource}
            onJumpMaterial={onJumpMaterial}
            onStartCaptureMaterial={onStartCaptureMaterial}
            onOpenInfiniteCanvas={(focusNodeId) => {
              setSynthesisMode('canvas');
              setCanvasFullscreenOpen(true);
              setCanvasFocusReq({ nodeId: focusNodeId, nonce: crypto.randomUUID() });
            }}
          />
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
            onInteractionActiveChange={(active) => {
              midStrokeDragRef.current = active;
              if (!active && pendingExternalReloadRef.current && typeof window !== 'undefined') {
                pendingExternalReloadRef.current = false;
                window.dispatchEvent(
                  new CustomEvent('xuntu:reading-guide-updated', { detail: { paperId } }),
                );
              }
            }}
            onCanvasChange={(nextCanvas) =>
              update({ ...guideRef.current, objectCanvas: nextCanvas })
            }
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
        {(loaded.error || saveError) && (
          <p role="alert" className="error">
            {loaded.error || saveError}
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
                : `待关联原文 · ${pendingSources.length} 段 · p. ${pendingSources[0].page}`
              : '关联原文'}
          </summary>
          <p>选中文字后点击「关联到阅读」，或点击已有高亮 / 框选；再在下方选择要关联的字段。</p>
          {!!(incomingSelection || capturedAnnotation) && (
            <div className="reading-source-options">
              <label>
                原文来源
                <select
                  aria-label="待关联原文来源"
                  value={sourceMode}
                  onChange={(event) =>
                    setSourceMode(event.target.value as 'selection' | 'annotation')
                  }
                >
                  {incomingSelection && <option value="selection">刚才的选文</option>}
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
          <AtomicInboxPanel
            items={guide.inbox || []}
            activeClaim={claim}
            pendingSource={pendingSources[0]}
            pdf={pdf}
            disabled={!!loaded.error}
            pinBusy={pinning}
            annotationIdSet={annotations ? annotationIdSet : undefined}
            onAdd={(item) => {
              update(addInboxItem(guideRef.current, item));
              setNotice('已收入 L0 原子收件箱。');
            }}
            onRemove={(id) => {
              update(removeInboxItem(guideRef.current, id));
            }}
            onPromoteToClaim={(id) => {
              const promoted = promoteInboxItemToClaim(guideRef.current, id, page);
              update(promoted.guide);
              setSelectedId(promoted.claimId);
              onTabChange('details');
              setNotice('已将原子条目升格为新论点。');
            }}
            onAttachToClaim={(id, claimId) => {
              const attached = attachInboxItemToClaim(guideRef.current, id, claimId);
              update(attached.guide);
              setNotice('已将该原子条目挂入当前论点的论证补充。');
            }}
            onPinSource={(itemId, src) => void confirmPinInboxSource(itemId, src)}
            onOpenSource={onOpenSource}
          />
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
          <div className="reading-original-notes">{children}</div>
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
        hidden={hideManualSynthesisChrome || effectiveSynthesisMode === 'canvas'}
      >
        <span role="status">
          {saveError
            ? '尚未保存'
            : loaded.error
              ? '读取失败'
              : saving
                ? '保存中…'
                : saved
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
                  setSaveError(
                    error instanceof Error ? error.message : '导入的阅读记录 JSON 无效。',
                  );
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
              setUnsaved(false);
            }}
          >
            下载记录
          </button>
        </div>
      </footer>
    </>
  );
}
