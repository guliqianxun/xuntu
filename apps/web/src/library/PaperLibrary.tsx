import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type DragEvent,
} from 'react';
import { BrandLoadingBlock } from '../app/BrandMarks';
import { attachMissingPdfFile } from '../app/DataMigrationPanel';
import { OPEN_SETTINGS_EVENT } from '../app/ServerSettings';
import { OPEN_LIBRARY_ACTION_EVENT, OPEN_ONBOARDING_EVENT } from '../app/onboarding';
import { api } from '../app/api';
import { copyAsyncTextToClipboard } from '../app/clipboard';
import { copyPaperBibtex } from './copy-bibtex';
import { track } from '../app/usage';
import {
  APP_PREFERENCES_EVENT,
  OPEN_ZOTERO_IMPORT_EVENT,
  loadAppPreferences,
  type AppPreferences,
} from '../app/app-preferences';
import { runViewTransition } from '../app/view-transition';
import {
  Badge,
  EmptyState,
  EntityRowCard,
  FormatBadge,
  NoticeBanner,
  formatPaperExpandLabel,
  isRedundantFilename,
} from '../ui';
import type { LibraryHealthFilter } from './AnalyticsCenterDialog';
import { PaperParsing } from './PaperParsing';
import { CollectionNavigation } from './CollectionNavigation';
import {
  AttachPaperDialog,
  BatchCollectionsDialog,
  BatchDeletePapersDialog,
  CollectionEditor,
  DeletePaperDialog,
  PaperCollectionsEditor,
} from './LibraryDialogs';
import { BatchImportDialog } from './BatchImportDialog';
import { UploadPaper } from './UploadPaper';
import { PaperComparisonDialog } from './PaperComparisonDialog';
import { RssFeedView } from './RssFeedView';
import { CollectionRecommendActions } from './CollectionRecommendActions';
import { keepInboxPlace } from './inbox-place';
import { recommendFeedOf } from './recommend';
import { RssManageDialog } from './RssManageDialog';
import {
  RSS_CHANGED_EVENT,
  emitRssChanged,
  type RssFeed,
  type RssFeedsResponse,
} from './rss-types';
import { useFormatPlugins } from './useFormatPlugins';
import { WebImportDialog, type WebImportJob } from './WebImportDialog';
import { ZoteroImport } from './ZoteroImport';
import {
  XUNTU_PAPER_DRAG_MIME,
  applySelectionToggle,
  collectionOptions,
  collectionPaperIds,
  familyLastOpenedAt,
  formatBadgeInfo,
  formatRelativeReadTime,
  getCachedOrganization,
  groupPapersByParent,
  hasCritique,
  isIncompleteMetadata,
  resolveDraggedPaperIds,
  setCachedOrganization,
  sortLibraryPapers,
  type Collection,
  type LibraryPaper,
  type LibrarySortMode,
  type Organization,
  type PaperAssetsTree,
  type SinglePaperAssets,
} from './library-state';
import { Seal } from '../critique/Seal';
import { saveVerdict, useVerdictGrades } from '../critique/critique';
import { VerdictGradesDialog } from './VerdictGradesDialog';
import './paper-library.css';

const EMPTY_WEB_JOBS: WebImportJob[] = [];
const EMPTY_STRING_SET = new Set<string>();
const LIBRARY_SESSION_KEY = 'xuntu:library-session@1';
const LIBRARY_SORT_KEY = 'xuntu:library-sort@1';
const VALID_SORT_MODES = new Set<LibrarySortMode>([
  'recent_read',
  'created_desc',
  'year_desc',
  'year_asc',
  'title_asc',
]);

function loadLibrarySessionState(): {
  selected: string;
  query: string;
  zoteroExpanded: boolean;
} {
  try {
    const raw = window.sessionStorage.getItem(LIBRARY_SESSION_KEY);
    if (!raw) return { selected: 'all', query: '', zoteroExpanded: false };
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    return {
      selected: typeof parsed.selected === 'string' ? parsed.selected : 'all',
      query: typeof parsed.query === 'string' ? parsed.query : '',
      zoteroExpanded: Boolean(parsed.zoteroExpanded),
    };
  } catch {
    return { selected: 'all', query: '', zoteroExpanded: false };
  }
}

function loadLibrarySortMode(): LibrarySortMode {
  try {
    const raw = window.localStorage.getItem(LIBRARY_SORT_KEY) as LibrarySortMode | null;
    if (raw && VALID_SORT_MODES.has(raw)) return raw;
  } catch {
    // Ignore storage access errors
  }
  return 'recent_read';
}

const HEALTH_FILTER_LABELS: Record<LibraryHealthFilter, string> = {
  unfiled: '未加入我的分类',
  missing_pdf: '缺失本地 PDF 原文',
  incomplete_metadata: '待补全题录（缺作者 / 年份 / DOI）',
};

const ROW_PSEUDO_TAG_PATTERNS: readonly RegExp[] = [
  /^[_⛔⚠❌❗/]/u,
  /no\s+doi/i,
  /doi\s+not\s+found/i,
  /missing\s+(doi|pdf)/i,
  /corrupt\s+pdf/i,
  /^(todo|unread|read|in[\s_-]?progress)$/i,
  /^zotero\b/i,
];

function isCleanPaperTag(rawTag: string): boolean {
  const trimmed = rawTag.trim();
  if (!trimmed) return false;
  return !ROW_PSEUDO_TAG_PATTERNS.some((pattern) => pattern.test(trimmed));
}

const TEX_SYMBOL_REPLACEMENTS: readonly [RegExp, string][] = [
  [/\\sum\b/g, '∑'],
  [/\\prod\b/g, '∏'],
  [/\\int\b/g, '∫'],
  [/\\infty\b/g, '∞'],
  [/\\approx\b/g, '≈'],
  [/\\neq\b|\\ne\b/g, '≠'],
  [/\\leq\b|\\le\b/g, '≤'],
  [/\\geq\b|\\ge\b/g, '≥'],
  [/\\times\b/g, '×'],
  [/\\cdot\b/g, '·'],
  [/\\pm\b/g, '±'],
  [/\\in\b/g, '∈'],
  [/\\notin\b/g, '∉'],
  [/\\subset\b/g, '⊂'],
  [/\\subseteq\b/g, '⊆'],
  [/\\to\b|\\rightarrow\b/g, '→'],
  [/\\leftarrow\b/g, '←'],
  [/\\Rightarrow\b/g, '⇒'],
  [/\\nabla\b/g, '∇'],
  [/\\partial\b/g, '∂'],
  [/\\alpha\b/g, 'α'],
  [/\\beta\b/g, 'β'],
  [/\\gamma\b/g, 'γ'],
  [/\\delta\b/g, 'δ'],
  [/\\varepsilon\b|\\epsilon\b/g, 'ε'],
  [/\\theta\b/g, 'θ'],
  [/\\lambda\b/g, 'λ'],
  [/\\mu\b/g, 'μ'],
  [/\\sigma\b/g, 'σ'],
  [/\\tau\b/g, 'τ'],
  [/\\omega\b/g, 'ω'],
  [/\\Delta\b/g, 'Δ'],
  [/\\Omega\b/g, 'Ω'],
  [/\\ell\b/g, 'ℓ'],
];

function formatAssetMaterialPreview(
  kind: string,
  rawTitle: string | null | undefined,
  fallbackLabel: string,
): string {
  const trimmed = (rawTitle || '').trim();
  if (!trimmed) return fallbackLabel;
  if (kind !== 'equation' && !trimmed.includes('\\') && !trimmed.includes('$')) {
    return trimmed;
  }
  let text = trimmed
    .replace(/^\$\$+|\$\$+$/g, '')
    .replace(/^\$|\$$/g, '')
    .replace(/^\\\[|\\\]$/g, '')
    .replace(/^\\\(|\\\)$/g, '')
    .replace(/\\begin\{[a-zA-Z*]+\}|\\end\{[a-zA-Z*]+\}/g, ' ')
    .replace(/\\(?:tag|label)\{[^{}]*\}/g, '')
    .replace(
      /\\(?:displaystyle|textstyle|scriptstyle|scriptscriptstyle|limits|nolimits|left|right|[bB]ig+[lr]?|quad|qquad)\b/g,
      ' ',
    )
    .replace(/\\[,;!:]/g, ' ');
  for (let pass = 0; pass < 3; pass += 1) {
    text = text.replace(
      /\\(?:text|textbf|textit|textrm|mathrm|mathbf|mathcal|mathbb|mathsf|mathtt|operatorname|mbox|hbox|bm|boldsymbol)\{([^{}]*)\}/g,
      '$1',
    );
    text = text.replace(/\\frac\{([^{}]+)\}\{([^{}]+)\}/g, '($1)/($2)');
    text = text.replace(/\\sqrt\{([^{}]+)\}/g, '√($1)');
  }
  for (const [pattern, sym] of TEX_SYMBOL_REPLACEMENTS) {
    text = text.replace(pattern, sym);
  }
  text = text
    .replace(/\\\\/g, ' ')
    .replace(/&/g, ' ')
    .replace(/\\([a-zA-Z]+)/g, '$1')
    .replace(/[{}]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return text || fallbackLabel;
}

function syncAbovePopoverFallbackPosition(
  popoverEl: HTMLElement | null,
  triggerEl: HTMLElement | null,
): void {
  if (!popoverEl || !triggerEl) return;
  const rect = triggerEl.getBoundingClientRect();
  const estWidth = 188;
  const estHeight = 96;
  const maxLeft = Math.max(8, window.innerWidth - estWidth - 8);
  const left = Math.max(8, Math.min(rect.right - estWidth, maxLeft));
  const top = Math.max(8, rect.top - estHeight - 8);
  popoverEl.style.setProperty('--popover-left', `${Math.round(left)}px`);
  popoverEl.style.setProperty('--popover-top', `${Math.round(top)}px`);
}

function syncPopoverFallbackPosition(
  popoverEl: HTMLElement | null,
  triggerEl: HTMLElement | null,
): void {
  if (!popoverEl || !triggerEl) return;
  const rect = triggerEl.getBoundingClientRect();
  const estWidth = Math.min(210, Math.max(160, window.innerWidth - 16));
  const estHeight = 230;
  const maxLeft = Math.max(8, window.innerWidth - estWidth - 8);
  const left = Math.max(8, Math.min(rect.right - estWidth, maxLeft));
  const preferBottom = rect.bottom + 6;
  const top =
    preferBottom + estHeight <= window.innerHeight - 8
      ? preferBottom
      : Math.max(8, rect.top - estHeight - 6);
  popoverEl.style.setProperty('--popover-left', `${Math.round(left)}px`);
  popoverEl.style.setProperty('--popover-top', `${Math.round(top)}px`);
}

export function PaperLibrary({
  defaultImportMode = 'directory',
  showZoteroSidebar,
  papers,
  onOpen,
  onImported,
  onPapersChanged,
  organizationRefreshKey = 0,
  visibleWebJobs = EMPTY_WEB_JOBS,
  fadingJobs = EMPTY_STRING_SET,
  cancellingJobIds = EMPTY_STRING_SET,
  onCancelWebJob,
  onAcknowledgeWebJob,
  onWebJobQueued,
  onOpenTaskCenter,
  healthFilter = null,
  onClearHealthFilter,
  externalQuery = null,
  onClearExternalQuery,
  onOpenComparison,
  lastReadPaperId = null,
  initialScrollY = 0,
  onConsumeScrollRestore,
}: {
  defaultImportMode?: 'directory' | 'server';
  showZoteroSidebar?: boolean;
  papers: LibraryPaper[];
  onOpen: (id: string) => void;
  onImported: (paper: { id: string }) => void;
  onPapersChanged: () => void;
  organizationRefreshKey?: number;
  visibleWebJobs?: WebImportJob[];
  fadingJobs?: Set<string>;
  cancellingJobIds?: Set<string>;
  onCancelWebJob?: (jobId: string) => void;
  onAcknowledgeWebJob?: (jobId: string) => void;
  onWebJobQueued?: (job: WebImportJob) => void;
  onOpenTaskCenter?: () => void;
  healthFilter?: LibraryHealthFilter | null;
  onClearHealthFilter?: () => void;
  externalQuery?: string | null;
  onClearExternalQuery?: () => void;
  onOpenComparison?: (paperIds: string[]) => void;
  lastReadPaperId?: string | null;
  initialScrollY?: number;
  onConsumeScrollRestore?: () => void;
}) {
  const initialSession = useRef(loadLibrarySessionState());
  const [organization, setOrganization] = useState<Organization | null>(() =>
    getCachedOrganization(),
  );
  const { plugins: formatPlugins } = useFormatPlugins();
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [query, setQuery] = useState(initialSession.current.query);
  const [selected, setSelected] = useState(initialSession.current.selected);
  const [sortBy, setSortBy] = useState<LibrarySortMode>(loadLibrarySortMode);
  const [showImport, setShowImport] = useState(false);
  const [importModeOverride, setImportModeOverride] = useState<'directory' | 'server' | null>(null);
  const [prefShowZoteroSidebar, setPrefShowZoteroSidebar] = useState(
    () => loadAppPreferences().showZoteroSidebar,
  );
  const effectiveShowZoteroSidebar = showZoteroSidebar ?? prefShowZoteroSidebar;
  const [showWebImport, setShowWebImport] = useState(false);
  const [showBatchImport, setShowBatchImport] = useState(false);
  const [showFallbackComparison, setShowFallbackComparison] = useState(false);
  const [selectedPaperIds, setSelectedPaperIds] = useState<Set<string>>(() => new Set());
  const [draggingPaperIds, setDraggingPaperIds] = useState<string[]>([]);
  const lastCheckedIdRef = useRef<string | null>(null);
  const [showBatchCollections, setShowBatchCollections] = useState(false);
  const [showBatchDelete, setShowBatchDelete] = useState(false);
  const [batchMetaProgress, setBatchMetaProgress] = useState<{
    done: number;
    total: number;
  } | null>(null);
  const [batchBibBusy, setBatchBibBusy] = useState(false);
  const [batchBibCopied, setBatchBibCopied] = useState(false);
  const noticeTimerRef = useRef<number | null>(null);
  const batchBibCopiedTimerRef = useRef<number | null>(null);
  const copiedBibTimerRef = useRef<number | null>(null);
  const [zoteroExpanded, setZoteroExpanded] = useState(initialSession.current.zoteroExpanded);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [rescueDismissed, setRescueDismissed] = useState(false);
  const [pendingScrollPaperId, setPendingScrollPaperId] = useState<string | null>(null);
  const hasRestoredScrollRef = useRef(false);
  const lastPaperSelectionRef = useRef<string>(
    initialSession.current.selected === 'rss' ? 'all' : initialSession.current.selected,
  );
  const [rssSummary, setRssSummary] = useState<RssFeedsResponse>({
    feeds: [],
    total_unread: 0,
  });
  const [showRssManage, setShowRssManage] = useState(false);
  const rssFeeds = rssSummary.feeds;
  const rssTotalUnread = rssSummary.total_unread;
  const validPaperIdsRef = useRef<Set<string>>(new Set());
  validPaperIdsRef.current = new Set(papers.map((item) => item.id));
  const [editor, setEditor] = useState<{ collection?: Collection; parentId: string | null } | null>(
    null,
  );
  const [editingPaper, setEditingPaper] = useState<LibraryPaper | null>(null);
  const [attachingPaper, setAttachingPaper] = useState<LibraryPaper | null>(null);
  const verdictGrades = useVerdictGrades();
  const [editingGrades, setEditingGrades] = useState(false);
  const [deletingPaper, setDeletingPaper] = useState<{
    paper: LibraryPaper;
    childCount: number;
  } | null>(null);
  const [expandedItems, setExpandedItems] = useState<Set<string>>(() => new Set());
  const [assetsByPaper, setAssetsByPaper] = useState<Record<string, PaperAssetsTree>>({});
  const [loadingAssets, setLoadingAssets] = useState<Set<string>>(() => new Set());
  const [detachingIds, setDetachingIds] = useState<Set<string>>(() => new Set());
  const [attachingMissingId, setAttachingMissingId] = useState<string | null>(null);
  const [extractingMetaId, setExtractingMetaId] = useState<string | null>(null);
  const [copiedBibId, setCopiedBibId] = useState<string | null>(null);
  const [menuTarget, setMenuTarget] = useState<{
    paper: LibraryPaper;
    childCount: number;
  } | null>(null);

  const relinkTargetIdRef = useRef<string | null>(null);
  const relinkInputRef = useRef<HTMLInputElement>(null);
  const importPopoverRef = useRef<HTMLDivElement>(null);
  const rowPopoverRef = useRef<HTMLDivElement>(null);
  const batchBibPopoverRef = useRef<HTMLDivElement>(null);
  const activeRowTriggerRef = useRef<HTMLButtonElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (selected === 'rss' || event.defaultPrevented || document.querySelector('dialog[open]')) {
        return;
      }
      const target = event.target instanceof Element ? event.target : null;
      const inEditable = Boolean(
        target?.closest('input, textarea, select, [contenteditable="true"]'),
      );
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
        if (event.key.toLowerCase() === 'k') {
          event.preventDefault();
          searchInputRef.current?.focus();
          searchInputRef.current?.select();
        }
        return;
      }
      if (event.altKey || event.shiftKey) return;
      if (event.key === '/' && !inEditable) {
        event.preventDefault();
        searchInputRef.current?.focus();
      } else if (event.key === 'Escape' && !inEditable && selectedPaperIds.size > 0) {
        setSelectedPaperIds(new Set());
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selected, selectedPaperIds.size]);

  useEffect(() => {
    if (healthFilter && selected === 'rss') {
      setSelected(lastPaperSelectionRef.current || 'all');
    }
  }, [healthFilter, selected]);

  useEffect(() => {
    if (externalQuery !== null && externalQuery !== undefined) {
      setQuery(externalQuery);
      setSelected('all');
      onClearExternalQuery?.();
    }
  }, [externalQuery, onClearExternalQuery]);

  useEffect(() => {
    const pop = rowPopoverRef.current;
    if (!pop) return;
    const onToggle = (event: Event) => {
      const toggleEvent = event as ToggleEvent;
      if (toggleEvent.newState === 'closed') {
        activeRowTriggerRef.current?.style.removeProperty('anchor-name');
        activeRowTriggerRef.current = null;
        setMenuTarget(null);
      }
    };
    pop.addEventListener('toggle', onToggle);
    return () => pop.removeEventListener('toggle', onToggle);
  }, []);

  const flashNotice = useCallback((text: string) => {
    setNotice(text);
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
    }
    noticeTimerRef.current = window.setTimeout(() => {
      noticeTimerRef.current = null;
      setNotice('');
    }, 2800);
  }, []);

  useEffect(
    () => () => {
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
      if (batchBibCopiedTimerRef.current !== null) {
        window.clearTimeout(batchBibCopiedTimerRef.current);
      }
      if (copiedBibTimerRef.current !== null) {
        window.clearTimeout(copiedBibTimerRef.current);
      }
    },
    [],
  );

  const openRowMenu = useCallback(
    (targetPaper: LibraryPaper, childCount: number, triggerBtn: HTMLButtonElement) => {
      const pop = rowPopoverRef.current;
      if (!pop) return;
      if (menuTarget?.paper.id === targetPaper.id && pop.matches(':popover-open')) {
        pop.hidePopover();
        return;
      }
      activeRowTriggerRef.current?.style.removeProperty('anchor-name');
      triggerBtn.style.setProperty('anchor-name', '--paper-row-active');
      activeRowTriggerRef.current = triggerBtn;
      syncPopoverFallbackPosition(pop, triggerBtn);
      setMenuTarget({ paper: targetPaper, childCount });
      pop.showPopover();
    },
    [menuTarget],
  );

  const hideRowMenu = useCallback(() => {
    try {
      rowPopoverRef.current?.hidePopover();
    } catch {
      // Ignore if already closed
    }
  }, []);

  const hideImportPopover = useCallback(() => {
    try {
      importPopoverRef.current?.hidePopover();
    } catch {
      // Ignore if already closed
    }
  }, []);

  const triggerAttachMissingPdf = useCallback((targetPaperId: string) => {
    relinkTargetIdRef.current = targetPaperId;
    relinkInputRef.current?.click();
  }, []);

  const handleAttachMissingFile = useCallback(
    async (file: File) => {
      const targetId = relinkTargetIdRef.current;
      relinkTargetIdRef.current = null;
      if (!targetId) return;
      setAttachingMissingId(targetId);
      setError('');
      try {
        await attachMissingPdfFile(file, targetId);
        onPapersChanged();
      } catch (failure) {
        setError((failure as Error).message);
      } finally {
        setAttachingMissingId(null);
        if (relinkInputRef.current) relinkInputRef.current.value = '';
      }
    },
    [onPapersChanged],
  );

  const missingPdfCount = useMemo(
    () => papers.filter((item) => item.media_kind !== 'web' && item.readable === false).length,
    [papers],
  );

  const refresh = useCallback(() => {
    api<Organization>('/organization')
      .then((value) => {
        setCachedOrganization(value);
        setOrganization(value);
        setError('');
      })
      .catch((failure) => setError((failure as Error).message));
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh, organizationRefreshKey]);

  useEffect(() => {
    try {
      window.sessionStorage.setItem(
        LIBRARY_SESSION_KEY,
        JSON.stringify({ selected, query, zoteroExpanded }),
      );
    } catch {
      // Ignore storage failures
    }
  }, [selected, query, zoteroExpanded]);

  useEffect(() => {
    try {
      window.localStorage.setItem(LIBRARY_SORT_KEY, sortBy);
    } catch {
      // Ignore storage failures
    }
  }, [sortBy]);

  useEffect(() => {
    setRescueDismissed(false);
  }, [lastReadPaperId]);

  const refreshRssFeeds = useCallback(() => {
    api<RssFeedsResponse>('/rss/feeds')
      .then((value) => {
        setRssSummary({
          ...value,
          feeds: value.feeds || [],
          total_unread: value.total_unread || 0,
        });
      })
      .catch(() => {
        // Ignore transient RSS fetch failure during startup.
      });
  }, []);

  /** To the inbox, opened at a collection's recommendations or their map. */
  function openRecommendations(feed: RssFeed, map: boolean) {
    track(map ? 'library.open_map' : 'library.open_recommendations');
    keepInboxPlace({
      feedId: feed.id,
      isRecommended: true,
      category: '',
      view: feed.unread_count > 0 ? 'unread' : 'all',
      query: '',
      map,
      inSight: [],
    });
    setSelected('rss');
  }

  useEffect(() => {
    refreshRssFeeds();
    window.addEventListener(RSS_CHANGED_EVENT, refreshRssFeeds);
    return () => window.removeEventListener(RSS_CHANGED_EVENT, refreshRssFeeds);
  }, [refreshRssFeeds]);

  useEffect(() => {
    const syncPrefs = (event?: Event) => {
      const detail = (event as CustomEvent<AppPreferences> | undefined)?.detail;
      if (detail && typeof detail.showZoteroSidebar === 'boolean') {
        setPrefShowZoteroSidebar(detail.showZoteroSidebar);
      } else {
        setPrefShowZoteroSidebar(loadAppPreferences().showZoteroSidebar);
      }
    };
    window.addEventListener(APP_PREFERENCES_EVENT, syncPrefs);
    window.addEventListener('storage', syncPrefs);
    return () => {
      window.removeEventListener(APP_PREFERENCES_EVENT, syncPrefs);
      window.removeEventListener('storage', syncPrefs);
    };
  }, []);

  useEffect(() => {
    const onOpenZotero = (event: Event) => {
      const mode = (event as CustomEvent<{ mode?: 'directory' | 'server' }>).detail?.mode;
      setImportModeOverride(mode === 'directory' || mode === 'server' ? mode : null);
      setShowImport(true);
    };
    const onLibraryAction = (event: Event) => {
      const action = (event as CustomEvent<{ action?: 'rss' | 'batch_import' }>).detail?.action;
      if (action === 'rss') {
        setSelected('rss');
      } else if (action === 'batch_import') {
        setSelected((prev) => (prev === 'rss' ? 'all' : prev));
        track('library.batch_import');
        setShowBatchImport(true);
      }
    };
    window.addEventListener(OPEN_ZOTERO_IMPORT_EVENT, onOpenZotero);
    window.addEventListener(OPEN_LIBRARY_ACTION_EVENT, onLibraryAction);
    return () => {
      window.removeEventListener(OPEN_ZOTERO_IMPORT_EVENT, onOpenZotero);
      window.removeEventListener(OPEN_LIBRARY_ACTION_EVENT, onLibraryAction);
    };
  }, []);

  const collections = useMemo(() => organization?.collections ?? [], [organization]);
  const localCollections = useMemo(
    () => collections.filter((item) => item.source === 'local'),
    [collections],
  );
  const zoteroCollections = useMemo(
    () => collections.filter((item) => item.source === 'zotero'),
    [collections],
  );
  const rawCurrent = collections.find((item) => item.id === selected);
  const current =
    rawCurrent && (rawCurrent.source !== 'zotero' || effectiveShowZoteroSidebar)
      ? rawCurrent
      : undefined;
  const activeSelection =
    selected === 'rss' ||
    selected === 'recent' ||
    selected === 'unfiled' ||
    selected === 'flagged' ||
    (selected === 'zotero' && effectiveShowZoteroSidebar && zoteroCollections.length > 0) ||
    current
      ? selected
      : 'all';

  useEffect(() => {
    if (
      !effectiveShowZoteroSidebar &&
      (selected === 'zotero' || (rawCurrent && rawCurrent.source === 'zotero'))
    ) {
      setSelected('all');
    }
  }, [effectiveShowZoteroSidebar, selected, rawCurrent]);

  useEffect(() => {
    if (activeSelection !== 'rss') {
      lastPaperSelectionRef.current = activeSelection;
    }
  }, [activeSelection]);

  const { paths, idsByCollection, locallyFiled, labelsByPaper } = useMemo(() => {
    const options = collectionOptions(organization?.collections || []);
    const byId = new Map(options.map((item) => [item.id, item]));
    const locallyFiled = new Set<string>();
    const labelsByPaper = new Map<string, typeof options>();
    for (const membership of organization?.memberships || []) {
      const item = byId.get(membership.collection_id);
      if (!item) continue;
      if (item.source === 'local') locallyFiled.add(membership.paper_id);
      if (item.source === 'local' || item.parent_id) {
        const labels = labelsByPaper.get(membership.paper_id) || [];
        labels.push(item);
        labelsByPaper.set(membership.paper_id, labels);
      }
    }
    return {
      paths: new Map(options.map((item) => [item.id, item.path])),
      idsByCollection: organization
        ? collectionPaperIds(organization)
        : new Map<string, Set<string>>(),
      locallyFiled,
      labelsByPaper,
    };
  }, [organization]);

  const { parents: topLevelPapers, childrenByParent } = useMemo(
    () => groupPapersByParent(papers),
    [papers],
  );
  const topLevelById = useMemo(
    () => new Map(topLevelPapers.map((item) => [item.id, item])),
    [topLevelPapers],
  );

  const activeSelectedIds = useMemo(
    () => new Set([...selectedPaperIds].filter((id) => topLevelById.has(id))),
    [selectedPaperIds, topLevelById],
  );
  const selectedTopPapers = useMemo(
    () => topLevelPapers.filter((item) => activeSelectedIds.has(item.id)),
    [topLevelPapers, activeSelectedIds],
  );

  const fetchAssetsTree = useCallback((paperId: string) => {
    setLoadingAssets((prev) => new Set(prev).add(paperId));
    api<PaperAssetsTree>(`/papers/${encodeURIComponent(paperId)}/assets-tree`)
      .then((tree) => {
        if (!validPaperIdsRef.current.has(paperId)) return;
        setAssetsByPaper((prev) => ({ ...prev, [paperId]: tree }));
      })
      .catch(() => {
        // Ignore transient asset-tree fetch errors.
      })
      .finally(() => {
        setLoadingAssets((prev) => {
          const next = new Set(prev);
          next.delete(paperId);
          return next;
        });
      });
  }, []);

  const toggleExpandItem = useCallback(
    (paperId: string) => {
      setExpandedItems((prev) => {
        const next = new Set(prev);
        if (next.has(paperId)) {
          next.delete(paperId);
        } else {
          next.add(paperId);
          fetchAssetsTree(paperId);
        }
        return next;
      });
    },
    [fetchAssetsTree],
  );

  const detachChild = useCallback(
    async (childId: string, parentId: string) => {
      setDetachingIds((prev) => new Set(prev).add(childId));
      try {
        await api(`/papers/${encodeURIComponent(childId)}/detach`, { method: 'POST' });
        onPapersChanged();
        refresh();
        if (expandedItems.has(parentId)) fetchAssetsTree(parentId);
      } catch (failure) {
        setError((failure as Error).message);
      } finally {
        setDetachingIds((prev) => {
          const next = new Set(prev);
          next.delete(childId);
          return next;
        });
      }
    },
    [expandedItems, fetchAssetsTree, onPapersChanged, refresh],
  );

  const extractPaperMetadata = useCallback(
    async (paperId: string) => {
      setExtractingMetaId(paperId);
      setError('');
      try {
        await api(`/papers/${encodeURIComponent(paperId)}/metadata/extract`, { method: 'POST' });
        onPapersChanged();
        flashNotice('已更新文献题录信息。');
      } catch (failure) {
        setError((failure as Error).message);
      } finally {
        setExtractingMetaId((prev) => (prev === paperId ? null : prev));
      }
    },
    [flashNotice, onPapersChanged],
  );

  const copyBibtex = useCallback(
    async (paperId: string) => {
      setError('');
      try {
        await copyPaperBibtex(paperId);
        setCopiedBibId(paperId);
        flashNotice('已复制 BibTeX 引用条目。');
        if (copiedBibTimerRef.current !== null) {
          window.clearTimeout(copiedBibTimerRef.current);
        }
        copiedBibTimerRef.current = window.setTimeout(() => {
          copiedBibTimerRef.current = null;
          setCopiedBibId((prev) => (prev === paperId ? null : prev));
        }, 2200);
      } catch (failure) {
        setError((failure as Error).message);
      }
    },
    [flashNotice],
  );

  const zoteroPaperIds = useMemo(() => {
    const ids = new Set<string>();
    for (const item of zoteroCollections) {
      const set = idsByCollection.get(item.id);
      if (set) set.forEach((id) => ids.add(id));
    }
    return ids;
  }, [zoteroCollections, idsByCollection]);

  const selectedPapers =
    activeSelection === 'zotero'
      ? zoteroPaperIds
      : current
        ? idsByCollection.get(current.id)
        : null;

  const unfiled = useMemo(
    () =>
      new Set(
        organization
          ? topLevelPapers
              .filter((paper) => {
                const kids = childrenByParent.get(paper.id) || [];
                return (
                  !locallyFiled.has(paper.id) && !kids.some((child) => locallyFiled.has(child.id))
                );
              })
              .map((paper) => paper.id)
          : [],
      ),
    [organization, topLevelPapers, childrenByParent, locallyFiled],
  );

  const recentReadCount = useMemo(
    () => topLevelPapers.filter((paper) => familyLastOpenedAt(paper, childrenByParent) > 0).length,
    [topLevelPapers, childrenByParent],
  );

  const loweredQuery = query.toLocaleLowerCase();
  const matched = topLevelPapers.filter((paper) => {
    const family = [paper, ...(childrenByParent.get(paper.id) || [])];
    const matchesQuery = family.some((item) =>
      `${item.title} ${item.filename} ${item.author || ''} ${item.venue || ''} ${item.doi || ''} ${item.citation_key || ''} ${(item.tags || []).join(' ')}`
        .toLocaleLowerCase()
        .includes(loweredQuery),
    );
    const matchesCollection =
      activeSelection === 'recent'
        ? familyLastOpenedAt(paper, childrenByParent) > 0
        : activeSelection === 'unfiled'
          ? unfiled.has(paper.id)
          : activeSelection === 'flagged'
            ? hasCritique(paper)
            : !selectedPapers || family.some((item) => selectedPapers.has(item.id));
    let matchesHealth = true;
    if (healthFilter === 'unfiled') {
      matchesHealth = unfiled.has(paper.id);
    } else if (healthFilter === 'missing_pdf') {
      matchesHealth = paper.media_kind !== 'web' && paper.readable === false;
    } else if (healthFilter === 'incomplete_metadata') {
      matchesHealth = isIncompleteMetadata(paper);
    }
    return matchesQuery && matchesCollection && matchesHealth;
  });
  const filtered = useMemo(
    () =>
      sortLibraryPapers(
        matched,
        activeSelection === 'recent' ? 'recent_read' : sortBy,
        childrenByParent,
      ),
    [matched, activeSelection, sortBy, childrenByParent],
  );

  const lastReadTopPaper = useMemo(() => {
    if (!lastReadPaperId) return null;
    for (const paper of topLevelPapers) {
      if (paper.id === lastReadPaperId) return paper;
      if ((childrenByParent.get(paper.id) || []).some((child) => child.id === lastReadPaperId)) {
        return paper;
      }
    }
    return null;
  }, [lastReadPaperId, topLevelPapers, childrenByParent]);

  const isLastReadVisible = Boolean(
    lastReadTopPaper && filtered.some((item) => item.id === lastReadTopPaper.id),
  );

  useEffect(() => {
    if (hasRestoredScrollRef.current) return;
    if (!topLevelPapers.length) return;
    const needsOrg = selected !== 'all' && selected !== 'recent' && selected !== 'rss';
    if (needsOrg && !organization) return;
    hasRestoredScrollRef.current = true;
    window.requestAnimationFrame(() => {
      if (initialScrollY > 0) {
        window.scrollTo({ top: initialScrollY, behavior: 'auto' });
      }
      onConsumeScrollRestore?.();
      if (lastReadTopPaper && isLastReadVisible && activeSelection !== 'rss') {
        const el = document.querySelector<HTMLElement>(
          `[data-paper-id="${CSS.escape(lastReadTopPaper.id)}"]`,
        );
        if (el) {
          const rect = el.getBoundingClientRect();
          if (rect.top < 72 || rect.bottom > window.innerHeight - 36) {
            el.scrollIntoView({ block: 'center' });
          }
        }
      }
    });
  }, [
    topLevelPapers.length,
    selected,
    organization,
    initialScrollY,
    onConsumeScrollRestore,
    lastReadTopPaper,
    isLastReadVisible,
    activeSelection,
  ]);

  useEffect(() => {
    if (!pendingScrollPaperId) return;
    window.requestAnimationFrame(() => {
      const el = document.querySelector<HTMLElement>(
        `[data-paper-id="${CSS.escape(pendingScrollPaperId)}"]`,
      );
      if (el) {
        el.scrollIntoView({ block: 'center', behavior: 'smooth' });
        setPendingScrollPaperId(null);
      }
    });
  }, [pendingScrollPaperId, filtered]);

  const allFilteredSelected =
    filtered.length > 0 && filtered.every((paper) => activeSelectedIds.has(paper.id));

  const counts = new Map(
    collections.map((item) => [item.id, idsByCollection.get(item.id)?.size || 0]),
  );

  const saveOrganization = useCallback((value: Organization) => {
    setCachedOrganization(value);
    setOrganization(value);
    setError('');
  }, []);

  const filePapersIntoCollection = useCallback(
    async (
      collectionId: string,
      paperIds: string[],
      options?: { clearSelection?: boolean; silentNotice?: boolean },
    ): Promise<boolean> => {
      const uniqueIds = [...new Set(paperIds.filter(Boolean))];
      if (!collectionId || uniqueIds.length === 0) return false;
      setError('');
      try {
        const freshOrg = await api<Organization>('/organization');
        const updated = await api<Organization>('/organization/batch-memberships', {
          method: 'POST',
          body: JSON.stringify({
            base_version: freshOrg.version,
            paper_ids: uniqueIds,
            collection_ids: [collectionId],
            mode: 'add',
          }),
        });
        saveOrganization(updated);
        onPapersChanged();
        if (options?.clearSelection) {
          setSelectedPaperIds(new Set());
        }
        if (!options?.silentNotice) {
          const targetName =
            updated.collections.find((item) => item.id === collectionId)?.name || '目标分类';
          flashNotice(`已将 ${uniqueIds.length} 篇文献归入「${targetName}」。`);
        }
        return true;
      } catch (failure) {
        setError((failure as Error).message);
        return false;
      }
    },
    [flashNotice, onPapersChanged, saveOrganization],
  );

  const startPaperDrag = useCallback(
    (event: DragEvent<HTMLElement>, ids: string[], singleTitle?: string) => {
      if (ids.length === 0) {
        event.preventDefault();
        return;
      }
      event.dataTransfer.setData(XUNTU_PAPER_DRAG_MIME, JSON.stringify(ids));
      event.dataTransfer.setData(
        'text/plain',
        ids.length === 1 && singleTitle ? singleTitle : `${ids.length} 篇文献`,
      );
      event.dataTransfer.effectAllowed = 'copy';
      if (ids.length > 1 && event.dataTransfer.setDragImage) {
        const ghost = document.createElement('div');
        ghost.className = 'library-drag-ghost';
        ghost.textContent = `归入 ${ids.length} 篇文献`;
        document.body.appendChild(ghost);
        event.dataTransfer.setDragImage(ghost, 16, 16);
        window.requestAnimationFrame(() => {
          ghost.remove();
        });
      }
      setDraggingPaperIds(ids);
    },
    [],
  );

  const handleDropPapersToCollection = useCallback(
    (collectionId: string, paperIds: string[]) => {
      setDraggingPaperIds([]);
      if (paperIds.length === 0) return;
      track('library.drag_to_collection');
      const shouldClearSelection =
        activeSelectedIds.size > 0 && paperIds.every((id) => activeSelectedIds.has(id));
      void filePapersIntoCollection(collectionId, paperIds, {
        clearSelection: shouldClearSelection,
      });
    },
    [activeSelectedIds, filePapersIntoCollection],
  );

  async function runBatchExtractMetadata() {
    if (batchMetaProgress) return;
    const candidates = selectedTopPapers.filter(
      (item) => item.media_kind !== 'web' && item.readable !== false,
    );
    if (candidates.length === 0) {
      setError('所选条目中没有可自动提取题录的本地 PDF。');
      return;
    }
    setError('');
    setBatchMetaProgress({ done: 0, total: candidates.length });
    let failed = 0;
    for (let i = 0; i < candidates.length; i += 1) {
      try {
        await api(`/papers/${encodeURIComponent(candidates[i].id)}/metadata/extract`, {
          method: 'POST',
        });
      } catch {
        failed += 1;
      }
      setBatchMetaProgress({ done: i + 1, total: candidates.length });
    }
    setBatchMetaProgress(null);
    onPapersChanged();
    flashNotice(
      failed > 0
        ? `已完成题录提取（成功 ${candidates.length - failed} 篇，失败 ${failed} 篇）。`
        : `已为 ${candidates.length} 篇 PDF 更新题录信息。`,
    );
  }

  async function runBatchExportBibtex(downloadFile: boolean) {
    if (batchBibBusy || selectedTopPapers.length === 0) return;
    const paperIds = selectedTopPapers.map((item) => item.id);
    setBatchBibBusy(true);
    setError('');
    try {
      if (downloadFile) {
        const data = await api<{ count: number; bibtex: string }>('/papers/batch/bibtex', {
          method: 'POST',
          body: JSON.stringify({ paper_ids: paperIds }),
        });
        const blob = new Blob([data.bibtex], { type: 'application/x-bibtex;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = `xuntu-${data.count}-papers.bib`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        flashNotice(`已下载 ${data.count} 篇文献的 .bib 文件。`);
      } else {
        let exportedCount = paperIds.length;
        const { copied, text } = await copyAsyncTextToClipboard(async () => {
          const data = await api<{ count: number; bibtex: string }>('/papers/batch/bibtex', {
            method: 'POST',
            body: JSON.stringify({ paper_ids: paperIds }),
          });
          exportedCount = data.count;
          return data.bibtex;
        });
        if (!text.trim()) {
          throw new Error('所选文献未生成有效的 BibTeX 内容。');
        }
        if (!copied) {
          throw new Error('浏览器阻止了剪贴板写入（非 HTTPS 页面常见），请改点「下载 .bib」。');
        }
        setBatchBibCopied(true);
        if (batchBibCopiedTimerRef.current !== null) {
          window.clearTimeout(batchBibCopiedTimerRef.current);
        }
        batchBibCopiedTimerRef.current = window.setTimeout(() => {
          batchBibCopiedTimerRef.current = null;
          setBatchBibCopied(false);
        }, 2200);
        flashNotice(`已复制 ${exportedCount} 篇文献的 BibTeX 到剪贴板。`);
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBatchBibBusy(false);
    }
  }

  const menuMissingPdf = menuTarget
    ? menuTarget.paper.media_kind !== 'web' && menuTarget.paper.readable === false
    : false;
  const showBatchBar = activeSelection !== 'rss' && activeSelectedIds.size > 0;

  return (
    <>
      <main className={`library-home${showBatchBar ? ' has-batch-bar' : ''}`}>
        <div className="library-domain-bar" role="tablist" aria-label="工作区切换">
          <button
            type="button"
            role="tab"
            className="library-domain-tab"
            aria-selected={activeSelection !== 'rss'}
            onClick={() => {
              if (activeSelection === 'rss') {
                track('library.view.papers');
                runViewTransition(() => setSelected(lastPaperSelectionRef.current || 'all'));
              }
            }}
          >
            <span>精读文献库</span>
            <small>{topLevelPapers.length}</small>
          </button>
          <button
            type="button"
            role="tab"
            className="library-domain-tab"
            aria-selected={activeSelection === 'rss'}
            onClick={() => {
              if (activeSelection !== 'rss') {
                track('library.view.rss');
                runViewTransition(() => setSelected('rss'));
              }
            }}
          >
            <span>订阅信箱</span>
            {rssTotalUnread > 0 ? (
              <span className="rss-unread-badge">{rssTotalUnread}</span>
            ) : (
              <small>{rssFeeds.length}</small>
            )}
            {Boolean(rssSummary.due_follow_up_count) && (
              <span
                className="inbox-due-dot"
                title={`有 ${rssSummary.due_follow_up_count} 条待跟进信件已到期`}
              >
                到期 {rssSummary.due_follow_up_count}
              </span>
            )}
          </button>
        </div>

        {visibleWebJobs.length > 0 && (
          <section className="web-jobs-banner" aria-label="后台抓取与导入任务">
            {visibleWebJobs.slice(0, 4).map((job) => {
              const active = ['queued', 'fetching', 'archiving_images', 'saving'].includes(
                job.status,
              );
              const fading = fadingJobs.has(job.job_id);
              const badgeLabel =
                job.job_kind === 'doi_import'
                  ? 'DOI'
                  : job.job_kind === 'pdf_url' || job.job_kind === 'arxiv_pdf_companion'
                    ? 'PDF'
                    : 'WEB';
              return (
                <div
                  key={job.job_id}
                  className={`web-job-row is-${job.status}${fading ? ' is-fading' : ''}`}
                  role="status"
                >
                  <span className={`paper-icon is-mini${badgeLabel === 'WEB' ? ' is-web' : ''}`}>
                    {badgeLabel}
                  </span>
                  <div className="web-job-info">
                    <strong>{job.title || job.url}</strong>
                    <small>
                      {job.error || job.progress}
                      {!active ? ' · 稍后自动收起至馆藏中心' : ''}
                    </small>
                  </div>
                  <div className="web-job-actions">
                    {job.status === 'completed' && job.paper && job.paper.readable !== false && (
                      <button
                        type="button"
                        className="button small primary"
                        onClick={() => {
                          onAcknowledgeWebJob?.(job.job_id);
                          onOpen(job.paper!.id);
                        }}
                      >
                        打开阅读
                      </button>
                    )}
                    {active && (
                      <button
                        type="button"
                        className="button small"
                        disabled={cancellingJobIds.has(job.job_id)}
                        onClick={() => onCancelWebJob?.(job.job_id)}
                      >
                        {cancellingJobIds.has(job.job_id) ? '取消中…' : '取消'}
                      </button>
                    )}
                    {!active && (
                      <button
                        type="button"
                        className="button small"
                        aria-label="收起到馆藏中心"
                        title="收起提示（可在馆藏中心 → 后台任务查看或清理）"
                        onClick={() => onAcknowledgeWebJob?.(job.job_id)}
                      >
                        ×
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
            {visibleWebJobs.length > 4 && (
              <div className="web-job-row web-job-overflow" role="status">
                <span className="muted">
                  还有 {visibleWebJobs.length - 4} 个批量抓取任务在队列中运行
                </span>
                {onOpenTaskCenter && (
                  <button type="button" className="button small" onClick={onOpenTaskCenter}>
                    查看全部任务 →
                  </button>
                )}
              </div>
            )}
          </section>
        )}

        {activeSelection === 'rss' ? (
          <RssFeedView
            rssSummary={rssSummary}
            onFeedsChanged={refreshRssFeeds}
            onOpenPaper={onOpen}
            onPapersChanged={onPapersChanged}
            onWebJobQueued={onWebJobQueued}
            onOpenManage={() => setShowRssManage(true)}
          />
        ) : (
          <>
            <div className="library-intro is-compact">
              <div className="library-hero-lead">
                <h2>文献库</h2>
                <Badge tone="accent" size="sm">
                  {topLevelPapers.length} 篇
                </Badge>
              </div>
              <div className="library-actions">
                <UploadPaper
                  onMetadata={onPapersChanged}
                  onImported={(paper) => {
                    if (activeSelection.startsWith('local:')) {
                      void filePapersIntoCollection(activeSelection, [paper.id], {
                        silentNotice: true,
                      }).finally(() => onImported(paper));
                      return;
                    }
                    onImported(paper);
                  }}
                  onBatchImported={({ importedIds, failed }) => {
                    onPapersChanged();
                    refresh();
                    if (importedIds.length === 0) return;
                    if (activeSelection.startsWith('local:')) {
                      void filePapersIntoCollection(activeSelection, importedIds, {
                        silentNotice: true,
                      }).then((ok) => {
                        const targetName =
                          localCollections.find((item) => item.id === activeSelection)?.name ||
                          '当前分类';
                        const suffix = failed.length > 0 ? `，${failed.length} 篇失败` : '';
                        flashNotice(
                          ok
                            ? `已批量导入 ${importedIds.length} 篇并自动归入「${targetName}」${suffix}。`
                            : `已批量导入 ${importedIds.length} 篇本地文档${suffix}。`,
                        );
                      });
                      return;
                    }
                    setSelectedPaperIds(new Set(importedIds));
                    lastCheckedIdRef.current = importedIds[importedIds.length - 1] ?? null;
                    flashNotice(
                      failed.length > 0
                        ? `已导入 ${importedIds.length} 篇并自动选中（${failed.length} 篇失败），可拖入左侧「我的分类」或点底部「批量整理分类」。`
                        : `已批量导入 ${importedIds.length} 篇并自动选中，可直接拖入左侧「我的分类」或点底部「批量整理分类」。`,
                    );
                  }}
                />
                <button
                  type="button"
                  className="library-import-trigger"
                  popoverTarget="library-import-popover"
                  aria-haspopup="menu"
                  style={{ anchorName: '--library-import-trigger' } as CSSProperties}
                  onClick={(event) =>
                    syncPopoverFallbackPosition(importPopoverRef.current, event.currentTarget)
                  }
                >
                  导入 ▾
                </button>
              </div>
            </div>

            <div
              id="library-import-popover"
              ref={importPopoverRef}
              popover="auto"
              className="anchored-popover library-import-popover"
              role="menu"
              aria-label="更多入库方式"
            >
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                onClick={() => {
                  hideImportPopover();
                  track('library.batch_import');
                  setShowBatchImport(true);
                }}
              >
                <strong>批量导入（PDF + 链接 / DOI）</strong>
              </button>
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                onClick={() => {
                  hideImportPopover();
                  setShowWebImport(true);
                }}
              >
                <strong>导入单篇网页 / Markdown / 文档</strong>
              </button>
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                onClick={() => {
                  hideImportPopover();
                  setShowRssManage(true);
                }}
              >
                <strong>管理订阅与热榜（HF / GitHub / RSS）</strong>
              </button>
              <hr className="popover-divider" />
              <button
                type="button"
                className="popover-menu-item is-secondary"
                role="menuitem"
                onClick={() => {
                  hideImportPopover();
                  window.dispatchEvent(
                    new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'import' } }),
                  );
                }}
              >
                <span>更多文献导入（设置 → 文献导入）</span>
              </button>
            </div>

            {error && (
              <p className="error" role="alert">
                {error}
                <button className="button small" onClick={refresh}>
                  重试
                </button>
              </p>
            )}
            <input
              ref={relinkInputRef}
              type="file"
              accept=".pdf,application/pdf"
              aria-label="选择缺失的 PDF 原文"
              hidden
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void handleAttachMissingFile(file);
              }}
            />
            {missingPdfCount > 0 && (
              <NoticeBanner
                tone="warn"
                className="missing-pdf-banner"
                action={
                  <button
                    type="button"
                    className="button small"
                    onClick={() =>
                      window.dispatchEvent(
                        new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'migration' } }),
                      )
                    }
                  >
                    批量补齐 PDF →
                  </button>
                }
              >
                有 <strong>{missingPdfCount}</strong> 篇迁移文献尚未关联本地 PDF 源文件
              </NoticeBanner>
            )}
            <div className="organized-library">
              <button
                type="button"
                className="mobile-sidebar-toggle"
                aria-expanded={mobileNavOpen}
                onClick={() => setMobileNavOpen((prev) => !prev)}
              >
                <span className="mobile-sidebar-toggle-lead">
                  <span className="mobile-sidebar-toggle-kicker">分类筛选</span>
                  <strong>
                    {current?.name ||
                      (activeSelection === 'recent'
                        ? '最近阅读'
                        : activeSelection === 'zotero'
                          ? 'Zotero'
                          : activeSelection === 'unfiled'
                            ? '未加入我的分类'
                            : activeSelection === 'flagged'
                              ? '问题文献'
                              : '全部文档')}
                  </strong>
                  <small>{filtered.length} 篇</small>
                </span>
                <span className="mobile-sidebar-toggle-caret" aria-hidden="true">
                  {mobileNavOpen ? '收起 ▴' : '展开 ▾'}
                </span>
              </button>
              <aside
                className={`library-sidebar${mobileNavOpen ? ' is-mobile-open' : ''}`}
                aria-label="文献分类"
              >
                <button
                  className="collection-choice"
                  aria-current={activeSelection === 'all' ? 'true' : undefined}
                  onClick={() => {
                    setSelected('all');
                    setMobileNavOpen(false);
                  }}
                >
                  <span>全部文档</span>
                  <small>{topLevelPapers.length}</small>
                </button>
                <button
                  className="collection-choice"
                  aria-current={activeSelection === 'recent' ? 'true' : undefined}
                  onClick={() => {
                    setSelected('recent');
                    setMobileNavOpen(false);
                  }}
                >
                  <span>最近阅读</span>
                  <small>{recentReadCount}</small>
                </button>
                <button
                  className="collection-choice"
                  disabled={!organization}
                  aria-current={activeSelection === 'unfiled' ? 'true' : undefined}
                  onClick={() => {
                    setSelected('unfiled');
                    setMobileNavOpen(false);
                  }}
                >
                  <span>未加入我的分类</span>
                  <small>{unfiled.size}</small>
                </button>
                <button
                  className="collection-choice"
                  aria-current={activeSelection === 'flagged' ? 'true' : undefined}
                  title="判定为「问题」等级，或标出过问题的文献"
                  onClick={() => {
                    setSelected('flagged');
                    setMobileNavOpen(false);
                  }}
                >
                  <span>问题文献</span>
                  <small>{topLevelPapers.filter(hasCritique).length}</small>
                </button>
                <section
                  className={draggingPaperIds.length > 0 ? 'is-drop-zone-active' : undefined}
                >
                  <header>
                    <h3>我的分类</h3>
                    <button
                      className="button small"
                      disabled={!organization}
                      onClick={() => setEditor({ parentId: null })}
                      aria-label="新建分类"
                    >
                      ＋ 新建
                    </button>
                  </header>
                  {draggingPaperIds.length > 0 && (
                    <p className="collection-drop-hint" role="status">
                      松开即可将 {draggingPaperIds.length} 篇文献归入目标分类
                    </p>
                  )}
                  <CollectionNavigation
                    collections={localCollections}
                    selected={activeSelection}
                    onSelect={(id) => {
                      setSelected(id);
                      setMobileNavOpen(false);
                    }}
                    counts={counts}
                    canDrop={Boolean(organization)}
                    dragCount={draggingPaperIds.length}
                    onDropPapers={handleDropPapersToCollection}
                  />
                  {effectiveShowZoteroSidebar && zoteroCollections.length > 0 && (
                    <div className="zotero-subcollection-group">
                      <div className="zotero-subcollection-row">
                        <button
                          type="button"
                          className="collection-disclosure"
                          aria-label={`${zoteroExpanded ? '收起' : '展开'} Zotero 子分类`}
                          aria-expanded={zoteroExpanded}
                          onClick={() => setZoteroExpanded((open) => !open)}
                        >
                          {zoteroExpanded ? '▾' : '▸'}
                        </button>
                        <button
                          type="button"
                          className="collection-choice"
                          aria-current={activeSelection === 'zotero' ? 'true' : undefined}
                          title="Zotero 来源分类（已归入我的分类子级）"
                          onClick={() => {
                            setSelected('zotero');
                            setZoteroExpanded(true);
                            setMobileNavOpen(false);
                          }}
                        >
                          <span>Zotero</span>
                          <span className="source-badge">来源</span>
                          <small>{zoteroPaperIds.size}</small>
                        </button>
                      </div>
                      {zoteroExpanded && (
                        <div className="zotero-subcollection-tree">
                          <CollectionNavigation
                            collections={zoteroCollections}
                            selected={activeSelection}
                            onSelect={(id) => {
                              setSelected(id);
                              setMobileNavOpen(false);
                            }}
                            counts={counts}
                          />
                        </div>
                      )}
                    </div>
                  )}
                  {organization &&
                    localCollections.length === 0 &&
                    (!effectiveShowZoteroSidebar || zoteroCollections.length === 0) && (
                      <p className="muted">暂无个人分类</p>
                    )}
                </section>
                {!organization && !error && <BrandLoadingBlock label="正在读取分类…" />}
              </aside>
              <section className="organized-papers" aria-label="文档列表">
                <div className="library-filter">
                  <div className="library-filter-heading">
                    <div className="library-filter-title-row">
                      <h2>
                        {current?.name ||
                          (activeSelection === 'recent'
                            ? '最近阅读'
                            : activeSelection === 'zotero'
                              ? 'Zotero'
                              : activeSelection === 'unfiled'
                                ? '未分类'
                                : activeSelection === 'flagged'
                                  ? '问题文献'
                                  : '全部文档')}
                      </h2>
                      <Badge tone="neutral">{filtered.length} 篇</Badge>
                    </div>
                    {current && paths.get(current.id) && paths.get(current.id) !== current.name && (
                      <p className="muted">{paths.get(current.id)}</p>
                    )}
                  </div>
                  <div className="library-filter-controls">
                    {activeSelection !== 'recent' && (
                      <select
                        className="library-sort-select"
                        aria-label="文档排序方式"
                        value={sortBy}
                        onChange={(event) => setSortBy(event.target.value as LibrarySortMode)}
                      >
                        <option value="recent_read">排序：最近阅读优先</option>
                        <option value="created_desc">排序：最近导入</option>
                        <option value="year_desc">排序：发表年份（新→旧）</option>
                        <option value="year_asc">排序：发表年份（旧→新）</option>
                        <option value="title_asc">排序：标题 A→Z</option>
                      </select>
                    )}
                    <div className="library-search-box">
                      <input
                        ref={searchInputRef}
                        aria-label="搜索已导入文档"
                        placeholder="搜索标题、作者、期刊或标签"
                        value={query}
                        onChange={(event) => {
                          setQuery(event.target.value);
                          if (!event.target.value) onClearExternalQuery?.();
                        }}
                        onKeyDown={(event) => {
                          if (event.key === 'Escape') {
                            event.stopPropagation();
                            if (query) {
                              setQuery('');
                              onClearExternalQuery?.();
                            } else {
                              searchInputRef.current?.blur();
                            }
                          }
                        }}
                      />
                      {query ? (
                        <button
                          type="button"
                          className="library-search-clear"
                          aria-label="清空搜索"
                          onClick={() => {
                            setQuery('');
                            onClearExternalQuery?.();
                            searchInputRef.current?.focus();
                          }}
                        >
                          ×
                        </button>
                      ) : (
                        <kbd className="library-search-kbd" aria-hidden="true">
                          /
                        </kbd>
                      )}
                    </div>
                  </div>
                </div>
                {(healthFilter || query) && (
                  <div className="active-filter-strip">
                    {healthFilter && (
                      <span className="active-filter-chip">
                        <span>体检筛选：{HEALTH_FILTER_LABELS[healthFilter]}</span>
                        <button
                          type="button"
                          aria-label="清除体检筛选"
                          onClick={() => onClearHealthFilter?.()}
                        >
                          ×
                        </button>
                      </span>
                    )}
                    {query && (
                      <span className="active-filter-chip">
                        <span>关键词：{query}</span>
                        <button
                          type="button"
                          aria-label="清除搜索关键词"
                          onClick={() => {
                            setQuery('');
                            onClearExternalQuery?.();
                          }}
                        >
                          ×
                        </button>
                      </span>
                    )}
                  </div>
                )}
                {current && (
                  <div className="collection-actions">
                    {/* Not before the sources are known: asking anew would drop its keywords. */}
                    {rssSummary.scheduler && (
                      <CollectionRecommendActions
                        key={current.id}
                        collectionId={current.id}
                        feed={recommendFeedOf(rssFeeds, current.id)}
                        onOpen={openRecommendations}
                      />
                    )}
                    {current.source === 'local' && (
                      <>
                        <button
                          className="button small"
                          onClick={() =>
                            setEditor({ collection: current, parentId: current.parent_id })
                          }
                        >
                          编辑分类
                        </button>
                        <button
                          className="button small"
                          onClick={() => setEditor({ parentId: current.id })}
                        >
                          新建子分类
                        </button>
                      </>
                    )}
                  </div>
                )}
                {lastReadTopPaper && !rescueDismissed && !isLastReadVisible && (
                  <div className="last-read-rescue-banner" role="status">
                    <span>
                      刚刚阅读的《<strong>{lastReadTopPaper.title}</strong>
                      》不在当前筛选视野中（可能已归入新分类或被筛选排除）。
                    </span>
                    <div className="last-read-rescue-actions">
                      <button
                        type="button"
                        className="button small primary"
                        onClick={() => {
                          setPendingScrollPaperId(lastReadTopPaper.id);
                          setSelected('all');
                          setQuery('');
                          onClearHealthFilter?.();
                          onClearExternalQuery?.();
                        }}
                      >
                        切到全部并定位
                      </button>
                      <button
                        type="button"
                        className="button small"
                        onClick={() => onOpen(lastReadPaperId || lastReadTopPaper.id)}
                      >
                        继续阅读
                      </button>
                      <button
                        type="button"
                        className="button small"
                        aria-label="关闭提示"
                        onClick={() => setRescueDismissed(true)}
                      >
                        ×
                      </button>
                    </div>
                  </div>
                )}
                <div className={`paper-list${activeSelectedIds.size > 0 ? ' has-selection' : ''}`}>
                  {filtered.map((paper) => {
                    const children = childrenByParent.get(paper.id) || [];
                    const labels = labelsByPaper.get(paper.id) || [];
                    const badge = formatBadgeInfo(paper, formatPlugins);
                    const missingPdf = paper.media_kind !== 'web' && paper.readable === false;
                    const expandLabel = formatPaperExpandLabel(
                      children.length,
                      paper.state === 'ready',
                    );
                    const expanded = Boolean(expandLabel) && expandedItems.has(paper.id);
                    const tree = assetsByPaper[paper.id];
                    const isLoadingTree = loadingAssets.has(paper.id);
                    const isChecked = activeSelectedIds.has(paper.id);
                    const isJustRead = Boolean(
                      lastReadTopPaper && lastReadTopPaper.id === paper.id,
                    );
                    const openedTs = familyLastOpenedAt(paper, childrenByParent);
                    const readAgo = isJustRead ? '刚刚阅读' : formatRelativeReadTime(openedTs);
                    const bibMeta = [
                      paper.author || (paper.authors || []).slice(0, 3).join('; '),
                      paper.year,
                      paper.venue,
                      paper.citation_key ? `[${paper.citation_key}]` : '',
                    ]
                      .filter(Boolean)
                      .join(' · ');
                    const metaParts = [
                      !isRedundantFilename(paper.title, paper.filename) ? paper.filename : '',
                      paper.media_kind === 'web'
                        ? `${paper.block_count || 1} 个语义块`
                        : `${paper.page_count} 页`,
                      children.length > 0 ? `${children.length} 个挂接附件` : '',
                      readAgo && !isJustRead ? readAgo : '',
                    ].filter(Boolean);
                    const cleanTags = (paper.tags || []).filter(isCleanPaperTag);
                    const rowChips: {
                      key: string;
                      label: string;
                      tooltip: string;
                      tone: 'accent' | 'neutral' | 'info';
                    }[] = [
                      ...labels.map((item) => ({
                        key: `col:${item.id}`,
                        label: item.name,
                        tooltip: `${item.source === 'zotero' ? 'Zotero' : '我的分类'} / ${item.path}`,
                        tone: (item.source === 'zotero' ? 'neutral' : 'accent') as
                          'neutral' | 'accent',
                      })),
                      ...cleanTags.map((tag) => ({
                        key: `tag:${tag}`,
                        label: `#${tag}`,
                        tooltip: `#${tag}`,
                        tone: 'info' as const,
                      })),
                    ];
                    const visibleRowChips = rowChips.slice(0, 2);
                    const overflowChipCount = rowChips.length - visibleRowChips.length;
                    const allChipsTooltip = rowChips.map((chip) => chip.tooltip).join(' · ');
                    const showTagsRow = Boolean(
                      expandLabel ||
                      isJustRead ||
                      missingPdf ||
                      copiedBibId === paper.id ||
                      paper.critique ||
                      rowChips.length > 0,
                    );
                    const renderAssetChips = (assets: SinglePaperAssets, targetPaperId: string) => {
                      const hasAny =
                        assets.has_canonical_parse ||
                        assets.counts.figures > 0 ||
                        assets.counts.tables > 0 ||
                        assets.counts.equations > 0 ||
                        assets.counts.highlights > 0 ||
                        assets.counts.ink_strokes > 0;
                      if (!hasAny) {
                        return <p className="paper-tree-empty">暂无已解析图表或标注素材。</p>;
                      }
                      return (
                        <div className="paper-tree-assets">
                          <div className="paper-tree-summary">
                            {assets.has_canonical_parse && (
                              <Badge tone="ok">
                                {assets.parser_provider === 'local_vlm' ? 'VLM 解析' : '云端解析'}
                              </Badge>
                            )}
                            {assets.counts.figures > 0 && (
                              <Badge tone="neutral">图 {assets.counts.figures}</Badge>
                            )}
                            {assets.counts.tables > 0 && (
                              <Badge tone="neutral">表 {assets.counts.tables}</Badge>
                            )}
                            {assets.counts.equations > 0 && (
                              <Badge tone="neutral">公式 {assets.counts.equations}</Badge>
                            )}
                            {assets.counts.highlights > 0 && (
                              <Badge tone="neutral">标注 {assets.counts.highlights}</Badge>
                            )}
                            {assets.counts.ink_strokes > 0 && (
                              <Badge tone="neutral">画笔 {assets.counts.ink_strokes}</Badge>
                            )}
                          </div>
                          {assets.materials.length > 0 && (
                            <ul className="paper-tree-materials">
                              {assets.materials.slice(0, 12).map((mat) => {
                                const previewText = formatAssetMaterialPreview(
                                  mat.kind,
                                  mat.title,
                                  mat.label,
                                );
                                return (
                                  <li key={`${targetPaperId}:${mat.id}`}>
                                    <button
                                      type="button"
                                      className="paper-tree-material-btn"
                                      onClick={() => onOpen(targetPaperId)}
                                      title={`打开查看：${mat.label} ${previewText}`}
                                    >
                                      <span className={`asset-kind-tag is-${mat.kind}`}>
                                        {mat.label}
                                      </span>
                                      <span className="asset-material-title">{previewText}</span>
                                      <small>{mat.location}</small>
                                    </button>
                                  </li>
                                );
                              })}
                              {assets.total_materials > 12 && (
                                <li className="paper-tree-more">
                                  <button
                                    type="button"
                                    className="text-button"
                                    onClick={() => onOpen(targetPaperId)}
                                  >
                                    在阅读器中查看全部 {assets.total_materials} 项图表公式 →
                                  </button>
                                </li>
                              )}
                            </ul>
                          )}
                        </div>
                      );
                    };

                    return (
                      <EntityRowCard
                        as="article"
                        key={paper.id}
                        data-paper-id={paper.id}
                        selected={isChecked}
                        expanded={expanded}
                        highlighted={isJustRead}
                        draggable={Boolean(organization)}
                        onDragStart={(event) => {
                          const ids = resolveDraggedPaperIds(paper.id, activeSelectedIds);
                          startPaperDrag(event, ids, paper.title);
                        }}
                        onDragEnd={() => setDraggingPaperIds([])}
                        className={`organized-paper-item${isJustRead ? ' is-last-read' : ''}${
                          draggingPaperIds.includes(paper.id) ? ' is-dragging' : ''
                        }`}
                        checkboxAriaLabel={`选择文献：${paper.title}`}
                        checkboxTitle="勾选批量整理、对比或导出（按住 Shift 可连选，选中后可拖入左侧分类）"
                        checked={isChecked}
                        onToggleCheck={(shiftKey) => {
                          const orderedIds = filtered.map((item) => item.id);
                          setSelectedPaperIds((prev) =>
                            applySelectionToggle(
                              orderedIds,
                              prev,
                              lastCheckedIdRef.current,
                              paper.id,
                              Boolean(shiftKey),
                            ),
                          );
                          lastCheckedIdRef.current = paper.id;
                        }}
                        badge={<FormatBadge label={badge.label} kindClassName={badge.className} />}
                        actions={
                          <>
                            {missingPdf ? (
                              <button
                                type="button"
                                className="button small paper-relink-btn"
                                disabled={attachingMissingId === paper.id}
                                onClick={() => triggerAttachMissingPdf(paper.id)}
                              >
                                {attachingMissingId === paper.id ? '校验中…' : '补齐 PDF'}
                              </button>
                            ) : (
                              paper.media_kind !== 'web' && (
                                <PaperParsing paper={paper} onChanged={onPapersChanged} />
                              )
                            )}
                            <button
                              type="button"
                              className="button small paper-more-btn"
                              aria-haspopup="menu"
                              aria-expanded={menuTarget?.paper.id === paper.id}
                              aria-label={`更多操作：${paper.title}`}
                              title="更多操作（BibTeX、题录、分类、合并、删除）"
                              onClick={(event) =>
                                openRowMenu(paper, children.length, event.currentTarget)
                              }
                            >
                              ⋯
                            </button>
                          </>
                        }
                        expandedContent={
                          <>
                            {isLoadingTree && !tree && (
                              <p className="paper-tree-empty">正在读取解析素材与挂载附件…</p>
                            )}
                            {tree && renderAssetChips(tree.primary, paper.id)}
                            {children.length > 0 && (
                              <div className="paper-tree-attachments">
                                <div className="paper-tree-section-label">
                                  挂接附件（{children.length}）
                                </div>
                                {children.map((child) => {
                                  const childBadge = formatBadgeInfo(child, formatPlugins);
                                  const childAssetEntry = tree?.attachments.find(
                                    (item) => item.paper.id === child.id,
                                  );
                                  return (
                                    <div key={child.id} className="paper-child-node">
                                      <div className="paper-child-row">
                                        <button
                                          type="button"
                                          className="paper-child-open"
                                          onClick={() => onOpen(child.id)}
                                        >
                                          <FormatBadge
                                            label={childBadge.label}
                                            kindClassName={childBadge.className}
                                            mini
                                          />
                                          <span className="paper-child-meta">
                                            <strong>{child.title}</strong>
                                            <small>
                                              {child.media_kind === 'web'
                                                ? `${child.block_count || 1} 个语义块`
                                                : `${child.page_count} 页`}
                                              {!isRedundantFilename(child.title, child.filename)
                                                ? ` · ${child.filename}`
                                                : ''}
                                            </small>
                                          </span>
                                        </button>
                                        <div className="paper-child-actions">
                                          {child.media_kind !== 'web' &&
                                          child.readable === false ? (
                                            <button
                                              type="button"
                                              className="button small paper-relink-btn"
                                              disabled={attachingMissingId === child.id}
                                              onClick={() => triggerAttachMissingPdf(child.id)}
                                            >
                                              {attachingMissingId === child.id
                                                ? '校验中…'
                                                : '补齐 PDF'}
                                            </button>
                                          ) : (
                                            child.media_kind !== 'web' && (
                                              <PaperParsing
                                                paper={child}
                                                onChanged={onPapersChanged}
                                              />
                                            )
                                          )}
                                          <button
                                            type="button"
                                            className="button small"
                                            disabled={detachingIds.has(child.id)}
                                            title="移出当前主体，恢复为独立顶层文献"
                                            onClick={() => void detachChild(child.id, paper.id)}
                                          >
                                            独立
                                          </button>
                                          <button
                                            type="button"
                                            className="button small paper-delete-btn"
                                            onClick={() =>
                                              setDeletingPaper({ paper: child, childCount: 0 })
                                            }
                                          >
                                            删除
                                          </button>
                                        </div>
                                      </div>
                                      {childAssetEntry &&
                                        renderAssetChips(childAssetEntry.assets, child.id)}
                                    </div>
                                  );
                                })}
                              </div>
                            )}
                          </>
                        }
                      >
                        <button
                          type="button"
                          className="ui-entity-primary"
                          onClick={() => onOpen(paper.id)}
                        >
                          <strong className="ui-entity-title">{paper.title}</strong>
                          {bibMeta && <small className="ui-entity-subline">{bibMeta}</small>}
                          {metaParts.length > 0 && (
                            <small className="ui-entity-meta">{metaParts.join(' · ')}</small>
                          )}
                        </button>
                        {showTagsRow && (
                          <div className="ui-entity-tags">
                            {expandLabel && (
                              <button
                                type="button"
                                className="ui-expand-pill"
                                aria-expanded={expanded}
                                aria-label={
                                  expanded
                                    ? `收起${expandLabel}：${paper.title}`
                                    : `展开${expandLabel}：${paper.title}`
                                }
                                onClick={() => toggleExpandItem(paper.id)}
                              >
                                {expandLabel} {expanded ? '▴' : '▾'}
                              </button>
                            )}
                            {isJustRead && <Badge tone="accent">刚刚阅读</Badge>}
                            {copiedBibId === paper.id && <Badge tone="ok">✓ 已复制 BibTeX</Badge>}
                            {missingPdf && <Badge tone="warn">待补齐 PDF</Badge>}
                            {paper.critique?.grade && (
                              <Seal grade={paper.critique.grade} reason={paper.critique.reason} />
                            )}
                            {Boolean(paper.critique?.problem_count) && (
                              <small className="zhu-ink">
                                朱批 {paper.critique?.problem_count}
                              </small>
                            )}
                            {visibleRowChips.map((chip) => (
                              <Badge key={chip.key} tone={chip.tone} title={chip.tooltip}>
                                {chip.label}
                              </Badge>
                            ))}
                            {overflowChipCount > 0 && (
                              <span className="paper-tag-overflow" title={allChipsTooltip}>
                                +{overflowChipCount}
                              </span>
                            )}
                          </div>
                        )}
                      </EntityRowCard>
                    );
                  })}
                </div>
                {!filtered.length && (
                  <EmptyState
                    title={query || healthFilter ? '没有匹配的文献' : '当前分类暂无文档'}
                    action={
                      !query && !healthFilter && topLevelPapers.length === 0 ? (
                        <button
                          type="button"
                          className="button small"
                          onClick={() =>
                            window.dispatchEvent(new CustomEvent(OPEN_ONBOARDING_EVENT))
                          }
                        >
                          查看新手教程（60 秒上手）
                        </button>
                      ) : undefined
                    }
                  />
                )}
              </section>
            </div>
          </>
        )}
      </main>

      <div
        id="paper-row-popover"
        ref={rowPopoverRef}
        popover="auto"
        className="anchored-popover paper-row-popover"
        role="menu"
        aria-label="单篇文献操作菜单"
      >
        {menuTarget && (
          <>
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              onClick={() => {
                const pid = menuTarget.paper.id;
                void copyBibtex(pid);
                hideRowMenu();
              }}
            >
              <span>{copiedBibId === menuTarget.paper.id ? '✓ 已复制 BibTeX' : '复制 BibTeX'}</span>
            </button>
            {menuTarget.paper.media_kind !== 'web' && !menuMissingPdf && (
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                disabled={extractingMetaId === menuTarget.paper.id}
                onClick={() => {
                  const pid = menuTarget.paper.id;
                  hideRowMenu();
                  void extractPaperMetadata(pid);
                }}
              >
                <span>
                  {extractingMetaId === menuTarget.paper.id ? '题录识别中…' : '自动补全题录'}
                </span>
              </button>
            )}
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              disabled={!organization}
              onClick={() => {
                const targetPaper = menuTarget.paper;
                hideRowMenu();
                setEditingPaper(targetPaper);
              }}
            >
              <span>整理分类…</span>
            </button>
            {topLevelPapers.length > 1 && (
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                onClick={() => {
                  const targetPaper = menuTarget.paper;
                  hideRowMenu();
                  setAttachingPaper(targetPaper);
                }}
              >
                <span>合并为其他文献的子附件…</span>
              </button>
            )}
            <div className="popover-menu-item critique-menu-seals" role="group" aria-label="判定">
              <span>判定</span>
              {(() => {
                // A grade no longer offered stays on the document it was stamped on.
                const current = menuTarget.paper.critique;
                const stamped = current?.grade;
                const offered =
                  stamped && !verdictGrades.some((grade) => grade.key === stamped.key)
                    ? [...verdictGrades, stamped]
                    : verdictGrades;
                return offered.map((grade) => {
                  const pressed = current?.verdict === grade.key;
                  return (
                    <button
                      key={grade.key}
                      type="button"
                      role="menuitemcheckbox"
                      aria-checked={pressed}
                      className="critique-seal-button"
                      title={pressed ? `撤销「${grade.label}」` : grade.label}
                      onClick={() => {
                        hideRowMenu();
                        saveVerdict(menuTarget.paper.id, {
                          verdict: pressed ? null : grade.key,
                        }).catch((failure: Error) => setError(failure.message));
                      }}
                    >
                      <Seal grade={grade} />
                    </button>
                  );
                });
              })()}
              <button
                type="button"
                role="menuitem"
                className="critique-grades-edit"
                title="自定义判定等级"
                aria-label="自定义判定等级"
                onClick={() => {
                  hideRowMenu();
                  setEditingGrades(true);
                }}
              >
                ✎
              </button>
            </div>
            <hr className="popover-divider" />
            <button
              type="button"
              className="popover-menu-item is-danger"
              role="menuitem"
              onClick={() => {
                const target = menuTarget;
                hideRowMenu();
                setDeletingPaper(target);
              }}
            >
              <span>删除文献…</span>
            </button>
          </>
        )}
      </div>

      {notice && (
        <div
          className={`library-toast${showBatchBar ? ' is-above-batch-bar' : ''}`}
          role="status"
          aria-live="polite"
        >
          <span className="library-toast-check" aria-hidden="true">
            ✓
          </span>
          <span>{notice}</span>
        </div>
      )}

      {showBatchBar && (
        <div className="library-batch-bar" role="toolbar" aria-label="文献批量操作工具条">
          <div className="library-batch-summary">
            <strong
              className={organization ? 'library-batch-drag-handle' : undefined}
              draggable={Boolean(organization) || undefined}
              title={organization ? '按住拖入左侧「我的分类」可直接归类' : undefined}
              onDragStart={(event) => startPaperDrag(event, [...activeSelectedIds])}
              onDragEnd={() => setDraggingPaperIds([])}
            >
              {organization && (
                <span className="library-drag-grip" aria-hidden="true">
                  ⋮⋮
                </span>
              )}
              已选 {activeSelectedIds.size} 篇
            </strong>
            <button
              type="button"
              className="text-button"
              onClick={() => {
                if (allFilteredSelected) {
                  setSelectedPaperIds((prev) => {
                    const next = new Set(prev);
                    filtered.forEach((p) => next.delete(p.id));
                    return next;
                  });
                } else {
                  setSelectedPaperIds((prev) => {
                    const next = new Set(prev);
                    filtered.forEach((p) => next.add(p.id));
                    return next;
                  });
                }
              }}
            >
              {allFilteredSelected ? '取消全选当前页' : `全选当前列表 (${filtered.length})`}
            </button>
          </div>
          <div className="library-batch-actions">
            <button
              type="button"
              className="button small primary"
              disabled={selectedTopPapers.length < 2}
              title={
                selectedTopPapers.length < 2
                  ? '请至少选择 2 篇文献以生成对比矩阵'
                  : '在「馆藏中心 → 多篇对比矩阵」中并排分析所选文献'
              }
              onClick={() => {
                const ids = selectedTopPapers.map((item) => item.id);
                if (onOpenComparison) onOpenComparison(ids);
                else setShowFallbackComparison(true);
              }}
            >
              送入多篇对比
            </button>
            <button
              type="button"
              className="button small batch-secondary-btn"
              disabled={!organization}
              onClick={() => setShowBatchCollections(true)}
            >
              批量整理分类
            </button>
            <button
              type="button"
              className="button small batch-secondary-btn"
              disabled={Boolean(batchMetaProgress)}
              onClick={() => void runBatchExtractMetadata()}
            >
              {batchMetaProgress
                ? `补全题录 ${batchMetaProgress.done}/${batchMetaProgress.total}…`
                : '批量补全题录'}
            </button>
            <button
              type="button"
              className={`button small batch-secondary-btn${batchBibCopied ? ' is-copied' : ''}`}
              disabled={batchBibBusy}
              popoverTarget="batch-bibtex-popover"
              aria-haspopup="menu"
              style={{ anchorName: '--batch-bibtex-trigger' } as CSSProperties}
              onClick={(event) =>
                syncAbovePopoverFallbackPosition(batchBibPopoverRef.current, event.currentTarget)
              }
            >
              {batchBibBusy ? '导出中…' : batchBibCopied ? '✓ 已复制 BibTeX' : '导出 BibTeX ▾'}
            </button>
            <button
              type="button"
              className="button small paper-delete-btn"
              onClick={() => setShowBatchDelete(true)}
            >
              批量删除
            </button>
            <button
              type="button"
              className="text-button batch-cancel-btn"
              aria-label="取消全部选择"
              onClick={() => setSelectedPaperIds(new Set())}
            >
              取消选择
            </button>
          </div>
        </div>
      )}

      <div
        id="batch-bibtex-popover"
        ref={batchBibPopoverRef}
        popover="auto"
        className="anchored-popover batch-bibtex-popover"
        role="menu"
        aria-label="批量导出 BibTeX 方式"
      >
        <button
          type="button"
          className="popover-menu-item"
          role="menuitem"
          disabled={batchBibBusy}
          onClick={() => {
            void runBatchExportBibtex(false);
            batchBibPopoverRef.current?.hidePopover?.();
          }}
        >
          <span>复制 BibTeX</span>
        </button>
        <button
          type="button"
          className="popover-menu-item"
          role="menuitem"
          disabled={batchBibBusy}
          onClick={() => {
            batchBibPopoverRef.current?.hidePopover?.();
            void runBatchExportBibtex(true);
          }}
        >
          <span>下载 .bib</span>
        </button>
      </div>

      {showBatchImport && (
        <BatchImportDialog
          organization={organization}
          defaultCollectionId={selected.startsWith('local:') ? selected : null}
          onClose={() => setShowBatchImport(false)}
          onMetadata={onPapersChanged}
          onJobsQueued={(jobs) => {
            for (const job of jobs) onWebJobQueued?.(job);
          }}
          onCompleted={(summary) => {
            onPapersChanged();
            refresh();
            if (summary.collectionId && selected !== summary.collectionId) {
              setSelected(summary.collectionId);
            } else if (!summary.collectionId && summary.uploadedIds.length > 0) {
              setSelectedPaperIds(new Set(summary.uploadedIds));
              lastCheckedIdRef.current =
                summary.uploadedIds[summary.uploadedIds.length - 1] ?? null;
            }
            const parts: string[] = [];
            if (summary.uploadedCount > 0) parts.push(`本地入库 ${summary.uploadedCount} 篇`);
            if (summary.queuedCount > 0) parts.push(`后台抓取 ${summary.queuedCount} 条`);
            if (summary.collectionName) parts.push(`归入「${summary.collectionName}」`);
            else if (summary.uploadedIds.length > 0) parts.push('已自动选中，可拖入左侧分类');
            if (parts.length > 0) {
              flashNotice(`批量导入已开始：${parts.join(' · ')}。`);
            }
          }}
        />
      )}
      {showWebImport && (
        <WebImportDialog
          onClose={() => setShowWebImport(false)}
          onImported={(material) => {
            setShowWebImport(false);
            onImported(material);
          }}
          onJobQueued={(job) => {
            setShowWebImport(false);
            onWebJobQueued?.(job);
          }}
        />
      )}
      {showImport && (
        <ZoteroImport
          defaultMode={importModeOverride ?? defaultImportMode}
          onClose={() => {
            setShowImport(false);
            setImportModeOverride(null);
          }}
          onRefreshed={() => {
            refresh();
            onPapersChanged();
          }}
          onImported={(paper) => {
            setShowImport(false);
            setImportModeOverride(null);
            onImported(paper);
          }}
        />
      )}
      {editor && organization && (
        <CollectionEditor
          {...editor}
          organization={organization}
          onSaved={saveOrganization}
          onConflict={refresh}
          onClose={() => setEditor(null)}
        />
      )}
      {editingPaper && organization && (
        <PaperCollectionsEditor
          paper={editingPaper}
          organization={organization}
          onSaved={saveOrganization}
          onConflict={refresh}
          onClose={() => setEditingPaper(null)}
        />
      )}
      {editingGrades && (
        <VerdictGradesDialog grades={verdictGrades} onClose={() => setEditingGrades(false)} />
      )}
      {attachingPaper && (
        <AttachPaperDialog
          paper={attachingPaper}
          candidates={topLevelPapers.filter((item) => item.id !== attachingPaper.id)}
          onAttached={(targetParentId) => {
            onPapersChanged();
            refresh();
            setExpandedItems((prev) => new Set(prev).add(targetParentId));
            fetchAssetsTree(targetParentId);
          }}
          onClose={() => setAttachingPaper(null)}
        />
      )}
      {deletingPaper && (
        <DeletePaperDialog
          paper={deletingPaper.paper}
          childCount={deletingPaper.childCount}
          onDeleted={() => {
            onPapersChanged();
            refresh();
            setAssetsByPaper({});
            emitRssChanged();
          }}
          onClose={() => setDeletingPaper(null)}
        />
      )}
      {showBatchCollections && organization && (
        <BatchCollectionsDialog
          papers={selectedTopPapers}
          organization={organization}
          onSaved={(value) => {
            saveOrganization(value);
            flashNotice(`已批量更新 ${selectedTopPapers.length} 篇文献的分类归属。`);
          }}
          onConflict={refresh}
          onClose={() => setShowBatchCollections(false)}
        />
      )}
      {showBatchDelete && (
        <BatchDeletePapersDialog
          papers={selectedTopPapers}
          onDeleted={() => {
            setSelectedPaperIds(new Set());
            onPapersChanged();
            refresh();
            setAssetsByPaper({});
            emitRssChanged();
            flashNotice('已批量删除所选文献。');
          }}
          onClose={() => setShowBatchDelete(false)}
        />
      )}
      {showFallbackComparison && (
        <PaperComparisonDialog
          papers={topLevelPapers}
          initialSelectedIds={
            selectedTopPapers.length >= 2
              ? selectedTopPapers.map((item) => item.id)
              : filtered
                  .filter((item) => !item.critique?.grade?.negative)
                  .slice(0, 4)
                  .map((item) => item.id)
          }
          onOpenPaper={onOpen}
          onClose={() => setShowFallbackComparison(false)}
        />
      )}
      {showRssManage && (
        <RssManageDialog
          feeds={rssFeeds}
          scheduler={rssSummary.scheduler}
          onChanged={refreshRssFeeds}
          onClose={() => setShowRssManage(false)}
        />
      )}
    </>
  );
}
