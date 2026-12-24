import './app/crypto-compat';
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api } from './app/api';
import { currentLocale, resolveLocale } from './app/i18n';
import { track } from './app/usage';
import { CRITIQUE_CHANGED, type CritiqueChangedDetail } from './critique/critique';
import { Seal } from './critique/Seal';
import { OPEN_TOPIC_CANVAS_EVENT } from './app/topic-spaces';
import { LatexMacrosProvider } from './ui/latex-macros';
// Ahead of the toolbar, so custom-fields.css keeps its place in the bundle (before app-toolbar.css).
import { RuleConflicts } from './library/custom-fields/RuleDiff';
import { AppToolbar } from './app/AppToolbar';
import { RuleConflictsView } from './app/rule-conflicts';
import { useXunzhiGrowth } from './app/useXunzhiGrowth';
import { whyStay } from './app/leaving';
import { LeavingDialog } from './app/LeavingDialog';
import { SendToCanvasHost } from './app/SendToCanvas';
import { onAskToFill, type FillFrame } from './app/xunzhi-fill';
import { useReadingTime } from './reader/useReadingTime';
import { NoticeBanner } from './ui';
import {
  OPEN_ZOTERO_IMPORT_EVENT,
  applyThemeToDocument,
  loadPreferences,
  nextQuickThemeMode,
  resolveThemeMode,
  savePreferences,
  type AppPreferences,
} from './app/app-preferences';
import { runViewTransition } from './ui/view-transition';
import {
  OPEN_LIBRARY_ACTION_EVENT,
  OPEN_ONBOARDING_EVENT,
  hasSeenOnboarding,
  markOnboardingSeen,
  shouldAutoOpenOnboarding,
  type OnboardingAction,
} from './app/onboarding';
import { OPEN_SETTINGS_EVENT } from './app/ServerSettings';
import { MissingPdfRecoveryPane } from './app/DataMigrationPanel';
import { PaperParsing } from './library/PaperParsing';
import { PaperLibrary } from './library/PaperLibrary';
import { ReaderOrganizationControl } from './library/ReaderOrganizationControl';
import { PaperFieldsButton } from './library/PaperFieldsDialog';
import type { AnalyticsTab, LibraryHealthFilter } from './library/AnalyticsCenterDialog';
import type { WebImportJob } from './library/WebImportDialog';
import { useWebImportJobs } from './library/useWebImportJobs';
import { usePapers } from './library/useLibraryData';
import { firstRead } from './library/bootstrap';
import { DATA_MIGRATION_EVENT } from './library/library-state';
import {
  goTo,
  paperInUrl,
  placeEntry,
  settleHere,
  type ReadingPlace,
} from './reader/reading-place';
import { ReaderIcon } from './reader/ReaderIcon';
import { useMobileScrollChrome, useReadingFullscreen } from './reader/useReadingChrome';
import './style.css';
import './app/app-backdrop.css';

/** The user's global and the paper's own formula macros, as the server merges them. */
const loadLatexMacros = (paperId: string | null) => {
  const own = () =>
    api<{ macros: Record<string, string> }>(
      `/latex-macros/effective?paper_id=${encodeURIComponent(paperId ?? '')}`,
    ).then((res) => res.macros);
  // The library home's come with its first read; a paper's own come with the paper.
  return paperId ? own() : firstRead('latex_macros', own);
};

/** Which side of a PDF with an HTML companion shows a place: pages are the PDF's, blocks the HTML's. */
const companionViewOf = (place?: ReadingPlace) => (place && 'block' in place ? 'html' : 'pdf');

const PaperReader = lazy(() =>
  import('./reader/PaperReader').then((mod) => ({ default: mod.PaperReader })),
);
const WebArticleReader = lazy(() =>
  import('./reader/WebArticleReader').then((mod) => ({ default: mod.WebArticleReader })),
);
const AnalyticsCenterDialog = lazy(() =>
  import('./library/AnalyticsCenterDialog').then((mod) => ({
    default: mod.AnalyticsCenterDialog,
  })),
);
const PiAgentDrawer = lazy(() =>
  import('./agent/PiAgentDrawer').then((mod) => ({ default: mod.PiAgentDrawer })),
);
const TopicCanvasPage = lazy(() =>
  import('./canvas/TopicCanvasPage').then((mod) => ({ default: mod.TopicCanvasPage })),
);
const canvasInUrl = () => new URLSearchParams(location.search).get('canvas');
const OnboardingGuideDialog = lazy(() =>
  import('./app/OnboardingGuideDialog').then((mod) => ({ default: mod.OnboardingGuideDialog })),
);

function App() {
  const [preferences, setPreferences] = useState(loadPreferences);
  function updatePreferences(value: AppPreferences) {
    const saved = savePreferences(localStorage, value);
    setPreferences(saved);
    if (resolveLocale(saved.locale) !== currentLocale()) location.reload();
  }
  const { themeMode, pdfPageTone, theme } = preferences;
  useEffect(() => {
    applyThemeToDocument({ themeMode, pdfPageTone, theme });
    if (themeMode !== 'system' || typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const syncSystemTheme = () => applyThemeToDocument({ themeMode, pdfPageTone, theme });
    media.addEventListener('change', syncSystemTheme);
    return () => media.removeEventListener('change', syncSystemTheme);
  }, [themeMode, pdfPageTone, theme]);
  const [showOnboarding, setShowOnboarding] = useState(false);
  const autoOnboardingCheckedRef = useRef(false);
  const [paperId, setPaperId] = useState(new URLSearchParams(location.search).get('paper'));
  /** A topic canvas on screen (#53): its own address, so Back from a paper comes back to it. */
  const [canvasId, setCanvasId] = useState(() => (paperInUrl() ? null : canvasInUrl()));
  const [returnFocusPaperId, setReturnFocusPaperId] = useState<string | null>(() =>
    new URLSearchParams(location.search).get('paper'),
  );
  const savedScrollYRef = useRef<number>(0);
  const [error, setError] = useState('');
  const [navigationBlocked, setNavigationBlocked] = useState(false);
  /** Leaving the canvas inside the app, held up by a question for the reader (#80 S4). */
  const [leavingAsk, setLeavingAsk] = useState<{ why: string; go: () => void } | null>(null);
  /** Back already answered with 「离开」: this once it is not asked again. */
  const leftByBackRef = useRef(false);
  const [showAgent, setShowAgent] = useState(false);
  useEffect(() => {
    if (showAgent) track('agent.open');
  }, [showAgent]);
  /** The canvas frame 寻之 is asked to fill from (#57); its drawer keeps it until the reader drops it. */
  const [fillFrame, setFillFrame] = useState<FillFrame | null>(null);
  useEffect(
    () =>
      onAskToFill((frame) => {
        setFillFrame(frame);
        setShowAgent(true);
      }),
    [],
  );
  const [analyticsState, setAnalyticsState] = useState<{
    open: boolean;
    tab: AnalyticsTab;
    comparisonIds: string[];
  }>({ open: false, tab: 'overview', comparisonIds: [] });
  // Shown on the library home only: the reader and dialogs never show 寻之 growing.
  const growth = useXunzhiGrowth(!paperId && !analyticsState.open, preferences.showXunzhiGrowth);
  /** 足迹, from the home notice and from the assistant's cart alike. */
  function openFootprints() {
    growth.acknowledge();
    track('analytics.open');
    setAnalyticsState({ open: true, tab: 'footprints', comparisonIds: [] });
  }
  const [healthFilter, setHealthFilter] = useState<LibraryHealthFilter | null>(null);
  const [externalQuery, setExternalQuery] = useState<string | null>(null);
  const [organizationRefreshKey, setOrganizationRefreshKey] = useState(0);
  const { papers, setPapers, papersLoaded, refresh } = usePapers(setError);
  useEffect(() => {
    if (autoOnboardingCheckedRef.current || !papersLoaded) return;
    autoOnboardingCheckedRef.current = true;
    if (
      !paperId &&
      shouldAutoOpenOnboarding({
        papersLoaded,
        paperCount: papers.length,
        seen: hasSeenOnboarding(localStorage),
      })
    ) {
      setShowOnboarding(true);
    }
  }, [papersLoaded, papers.length, paperId]);
  useEffect(() => {
    const onOpenGuide = () => setShowOnboarding(true);
    window.addEventListener(OPEN_ONBOARDING_EVENT, onOpenGuide);
    return () => window.removeEventListener(OPEN_ONBOARDING_EVENT, onOpenGuide);
  }, []);
  useEffect(() => {
    const onMigrated = () => {
      void refresh();
      setOrganizationRefreshKey((k) => k + 1);
    };
    window.addEventListener(DATA_MIGRATION_EVENT, onMigrated);
    return () => window.removeEventListener(DATA_MIGRATION_EVENT, onMigrated);
  }, [refresh]);
  useEffect(() => {
    // Seals, 朱批 counts and the 「问题文献」 filter read the paper list; note edits don't.
    const onCritique = (event: Event) => {
      if ((event as CustomEvent<CritiqueChangedDetail>).detail.list) void refresh();
    };
    window.addEventListener(CRITIQUE_CHANGED, onCritique);
    return () => window.removeEventListener(CRITIQUE_CHANGED, onCritique);
  }, [refresh]);
  const handleWebJobCompleted = useCallback(() => {
    void refresh();
    setOrganizationRefreshKey((k) => k + 1);
  }, [refresh]);
  const webJobState = useWebImportJobs(handleWebJobCompleted);
  const activeParsePapers = useMemo(
    () =>
      papers.filter((paper) => ['queued', 'uploading', 'parsing', 'failed'].includes(paper.state)),
    [papers],
  );
  const runningTaskCount =
    webJobState.runningWebJobCount +
    activeParsePapers.filter((paper) => ['queued', 'uploading', 'parsing'].includes(paper.state))
      .length;
  const totalTaskCount = webJobState.webJobs.length + activeParsePapers.length;
  const hasActiveParse = papers.some(
    (paper) =>
      ['queued', 'uploading', 'parsing'].includes(paper.state) ||
      paper.companion_html?.status === 'queued' ||
      paper.companion_html?.status === 'fetching',
  );
  useEffect(() => {
    if (!hasActiveParse) return;
    const timer = window.setInterval(() => void refresh(), 2500);
    return () => window.clearInterval(timer);
  }, [hasActiveParse, refresh]);
  const [companionViewMode, setCompanionViewMode] = useState<'pdf' | 'html'>('pdf');
  const [syncingCompanionId, setSyncingCompanionId] = useState<string | null>(null);
  const handleSyncCompanionHtml = useCallback(
    async (targetPaperId: string) => {
      setSyncingCompanionId(targetPaperId);
      setError('');
      try {
        const res = await api<{ job?: WebImportJob }>(
          `/papers/${encodeURIComponent(targetPaperId)}/companion-html/sync`,
          {
            method: 'POST',
            body: JSON.stringify({}),
          },
        );
        if (res.job) webJobState.prependWebJob(res.job);
        await refresh();
      } catch (failure) {
        setError((failure as Error).message);
      } finally {
        setSyncingCompanionId(null);
      }
    },
    [refresh, webJobState],
  );
  const switchCompanionView = useCallback(
    (mode: 'pdf' | 'html') => {
      if (navigationBlocked) return;
      track(`reader.companion.${mode}`);
      const reduced =
        typeof window !== 'undefined' &&
        window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      const doc = document as Document & {
        startViewTransition?: (cb: () => void) => void;
      };
      if (doc.startViewTransition && !reduced) {
        doc.startViewTransition(() => setCompanionViewMode(mode));
      } else {
        setCompanionViewMode(mode);
      }
    },
    [navigationBlocked],
  );
  const recordPaperOpened = useCallback(
    (id: string) => {
      const nowSec = Date.now() / 1000;
      setReturnFocusPaperId(id);
      setPapers((prev) =>
        prev.map((item) => (item.id === id ? { ...item, last_opened_at: nowSec } : item)),
      );
      // The time zone decides which day of the reader's this opening counts for (寻之's cart).
      const tzOffset = new Date().getTimezoneOffset();
      void api(`/papers/${encodeURIComponent(id)}/touch?tz_offset=${tzOffset}`, {
        method: 'POST',
      }).catch(() => undefined);
    },
    [setPapers],
  );
  useEffect(() => {
    const initialId = new URLSearchParams(location.search).get('paper');
    if (initialId) {
      recordPaperOpened(initialId);
    }
  }, [recordPaperOpened]);
  useEffect(() => {
    const onPop = () => {
      // Back or Forward off the canvas, with something it cannot finish saving: back to the canvas
      // first, and the reader is asked (#80 S4).
      const offCanvas = canvasId && !paperId && (paperInUrl() || canvasInUrl() !== canvasId);
      const why = offCanvas && !leftByBackRef.current ? whyStay() : null;
      leftByBackRef.current = false;
      if (why && canvasId) {
        history.pushState({}, '', `?canvas=${encodeURIComponent(canvasId)}`);
        setLeavingAsk({
          why,
          go: () => {
            leftByBackRef.current = true;
            history.back();
          },
        });
        return;
      }
      setLeavingAsk(null); // a question left open over this one is no longer the reader's
      // Coming back is staying, also to or from a document with no reader on screen.
      settleHere();
      if (navigationBlocked) return;
      const nextId = paperInUrl();
      if (nextId && !paperId) savedScrollYRef.current = window.scrollY;
      if (nextId && nextId !== paperId) recordPaperOpened(nextId);
      const { next, at } = placeEntry();
      const place = next ?? at;
      if (place || nextId !== paperId) setCompanionViewMode(companionViewOf(place));
      setPaperId(nextId);
      setCanvasId(nextId ? null : canvasInUrl());
    };
    // Back pressed while a save held the page: follow it as soon as the save is done.
    if (paperInUrl() !== paperId) onPop();
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [canvasId, navigationBlocked, paperId, recordPaperOpened]);
  const consumeScrollRestore = useCallback(() => {
    savedScrollYRef.current = 0;
  }, []);
  /** Leaving the canvas on screen: asked first if it has changes it cannot finish saving (#80). */
  function leaveCanvasFirst(go: () => void) {
    const why = canvasId && !paperId ? whyStay() : null;
    if (why) setLeavingAsk({ why, go });
    else go();
  }
  /** Open a document (null: the library), at a place in it if given; Back returns to this one. */
  function open(id: string | null, place?: ReadingPlace) {
    leaveCanvasFirst(() => openNow(id, place));
  }
  function openNow(id: string | null, place?: ReadingPlace) {
    if (id === null && canvasId && !paperId) {
      leaveCanvasNow();
      return;
    }
    if (id === paperId && !place) return;
    const view = companionViewOf(place);
    const changesView = Boolean(place) && hasReadyCompanionHtml && view !== companionViewMode;
    if (navigationBlocked && (id !== paperId || changesView)) return;
    if (id && !paperId) {
      savedScrollYRef.current = window.scrollY;
    }
    if (id && id !== paperId) recordPaperOpened(id);
    goTo(id, place);
    setPaperId(id);
    setCanvasId(null);
    if (id !== paperId) setCompanionViewMode(view);
    else if (changesView) switchCompanionView(view);
  }
  function openCanvas(id: string) {
    if (navigationBlocked) return;
    if (id === canvasId && !paperId) return;
    leaveCanvasFirst(() => openCanvasNow(id));
  }
  function openCanvasNow(id: string) {
    track('topic_canvas.open');
    history.pushState({}, '', `?canvas=${encodeURIComponent(id)}`);
    setPaperId(null);
    setCanvasId(id);
    setAnalyticsState((prev) => ({ ...prev, open: false }));
  }
  function leaveCanvas() {
    leaveCanvasFirst(leaveCanvasNow);
  }
  function leaveCanvasNow() {
    goTo(null);
    setCanvasId(null);
  }
  const openCanvasRef = useRef(openCanvas);
  openCanvasRef.current = openCanvas;
  useEffect(() => {
    const onOpenCanvas = (event: Event) =>
      openCanvasRef.current((event as CustomEvent<{ id: string }>).detail.id);
    window.addEventListener(OPEN_TOPIC_CANVAS_EVENT, onOpenCanvas);
    return () => window.removeEventListener(OPEN_TOPIC_CANVAS_EVENT, onOpenCanvas);
  }, []);
  useEffect(() => {
    const onGlobalKeyDown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.repeat ||
        event.isComposing ||
        event.altKey ||
        event.shiftKey ||
        event.ctrlKey === event.metaKey ||
        event.key.toLowerCase() !== 'j'
      ) {
        return;
      }
      if (document.querySelector('dialog[open]')) return;
      event.preventDefault();
      setShowAgent((prev) => !prev);
    };
    window.addEventListener('keydown', onGlobalKeyDown);
    return () => window.removeEventListener('keydown', onGlobalKeyDown);
  }, []);
  useEffect(() => {
    const preload = () => {
      void import('./agent/PiAgentDrawer').then((mod) => mod.warmAgentRuntime());
    };
    const w = window as Window & {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof w.requestIdleCallback === 'function') {
      const id = w.requestIdleCallback(preload, { timeout: 2500 });
      return () => w.cancelIdleCallback?.(id);
    }
    const timer = window.setTimeout(preload, 1200);
    return () => window.clearTimeout(timer);
  }, []);
  const activePaper = papers.find((paper) => paper.id === paperId);
  const isReading = Boolean(paperId && activePaper);
  const readerWorkspaceRef = useRef<HTMLElement>(null);
  const [mobileHeadMenuOpen, setMobileHeadMenuOpen] = useState(false);
  const fullscreen = useReadingFullscreen(isReading);
  // Reading time counts only while a reader shows the document, not its missing-PDF notice.
  useReadingTime(activePaper && activePaper.readable !== false ? activePaper.id : null);
  const canSyncCompanion = Boolean(
    activePaper &&
    activePaper.media_kind !== 'web' &&
    (activePaper.arxiv_id || /arxiv\.org\//i.test(activePaper.origin_url || '')),
  );
  const hasReadyCompanionHtml = Boolean(
    activePaper &&
    activePaper.media_kind !== 'web' &&
    activePaper.companion_html?.status === 'ready' &&
    activePaper.companion_html?.sha256,
  );
  const effectiveCompanionView = hasReadyCompanionHtml ? companionViewMode : 'pdf';
  const { chromeHidden, showChrome } = useMobileScrollChrome({
    active: isReading && !fullscreen.immersive,
    blocked: mobileHeadMenuOpen || showAgent || analyticsState.open || showOnboarding,
    workspaceRef: readerWorkspaceRef,
    resetKey: `${paperId || ''}:${effectiveCompanionView}`,
  });
  useEffect(() => {
    setMobileHeadMenuOpen(false);
  }, [paperId, fullscreen.immersive]);
  useEffect(() => {
    if (!mobileHeadMenuOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
      event.preventDefault();
      setMobileHeadMenuOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [mobileHeadMenuOpen]);
  const topLevelPapersForAnalytics = useMemo(() => {
    const byId = new Set(papers.map((item) => item.id));
    return papers.filter((item) => !item.parent_paper_id || !byId.has(item.parent_paper_id));
  }, [papers]);
  function cycleReadingTheme() {
    const prefersDark =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-color-scheme: dark)').matches;
    const resolved = resolveThemeMode(preferences.themeMode, prefersDark);
    const nextPrefs = { ...preferences, themeMode: nextQuickThemeMode(resolved) };
    runViewTransition(() => {
      applyThemeToDocument(nextPrefs);
      updatePreferences(nextPrefs);
    });
  }
  return (
    <LatexMacrosProvider paperId={paperId} load={loadLatexMacros}>
      <RuleConflictsView.Provider value={RuleConflicts}>
        <div
          className={`app-shell${isReading ? ' is-reading' : ''}${fullscreen.immersive ? ' is-immersive' : ''}${chromeHidden && !fullscreen.immersive ? ' is-chrome-hidden' : ''}`}
        >
          <div className="app-backdrop" aria-hidden="true" />
          <AppToolbar
            preferences={preferences}
            onSave={updatePreferences}
            onHome={() => open(null)}
            navigationBlocked={navigationBlocked}
            runningTaskCount={runningTaskCount}
            totalTaskCount={totalTaskCount}
            onOpenAnalytics={() => {
              track('analytics.open');
              setAnalyticsState({
                open: true,
                tab: runningTaskCount > 0 ? 'tasks' : 'overview',
                comparisonIds: [],
              });
            }}
            onOpenOnboarding={() => setShowOnboarding(true)}
            agentOpen={showAgent}
            xunzhiShown={preferences.showXunzhiGrowth}
            onToggleAgent={() => setShowAgent((prev) => !prev)}
          />
          {paperId && activePaper ? (
            <>
              <header className="reader-head">
                <button
                  type="button"
                  className="back-button"
                  disabled={navigationBlocked}
                  aria-label="返回文献库"
                  onClick={() => open(null)}
                >
                  <span aria-hidden="true">←</span>
                  <span className="back-button-label">文献库</span>
                </button>
                <div className="reader-title">
                  <h1 title={activePaper.title}>{activePaper.title}</h1>
                  <small>
                    {activePaper.media_kind === 'web'
                      ? `网页文章 · ${activePaper.block_count || 1} 个语义块`
                      : `${activePaper.year || '文档'} · ${activePaper.page_count} 页`}
                  </small>
                </div>
                <button
                  type="button"
                  className="reader-head-menu-btn"
                  aria-label={mobileHeadMenuOpen ? '收起文献与全局菜单' : '展开文献与全局菜单'}
                  aria-expanded={mobileHeadMenuOpen}
                  onClick={() => setMobileHeadMenuOpen((prev) => !prev)}
                >
                  <ReaderIcon name={mobileHeadMenuOpen ? 'close' : 'more'} />
                </button>
                {mobileHeadMenuOpen && (
                  <div
                    className="reader-head-menu-backdrop"
                    aria-hidden="true"
                    onClick={() => setMobileHeadMenuOpen(false)}
                  />
                )}
                <div className={`reader-head-extras${mobileHeadMenuOpen ? ' is-open' : ''}`}>
                  <div className="reader-head-doc-actions">
                    <ReaderOrganizationControl
                      paper={activePaper}
                      organizationRefreshKey={organizationRefreshKey}
                      onOrganizationChanged={() => setOrganizationRefreshKey((k) => k + 1)}
                    />
                    <PaperFieldsButton paper={activePaper} onSaved={() => void refresh()} />
                    {hasReadyCompanionHtml && (
                      <div
                        className="reader-companion-switch"
                        role="group"
                        aria-label="原文与同目录 HTML 视图切换"
                      >
                        <button
                          type="button"
                          disabled={navigationBlocked}
                          aria-pressed={effectiveCompanionView === 'pdf'}
                          onClick={() => {
                            setMobileHeadMenuOpen(false);
                            switchCompanionView('pdf');
                          }}
                        >
                          PDF 原文
                        </button>
                        <button
                          type="button"
                          disabled={navigationBlocked}
                          aria-pressed={effectiveCompanionView === 'html'}
                          onClick={() => {
                            setMobileHeadMenuOpen(false);
                            switchCompanionView('html');
                          }}
                        >
                          同目录 HTML
                        </button>
                      </div>
                    )}
                    {activePaper.media_kind !== 'web' && activePaper.readable !== false && (
                      <PaperParsing paper={activePaper} onChanged={() => void refresh()} />
                    )}
                  </div>
                  <div className="reader-head-mobile-nav" role="group" aria-label="快捷入口">
                    <button
                      type="button"
                      className={`button small${showAgent ? ' is-active' : ''}`}
                      onClick={() => {
                        setMobileHeadMenuOpen(false);
                        setShowAgent((prev) => !prev);
                      }}
                    >
                      寻之助手
                    </button>
                    <button
                      type="button"
                      className="button small"
                      onClick={() => {
                        setMobileHeadMenuOpen(false);
                        track('analytics.open');
                        setAnalyticsState({
                          open: true,
                          tab: runningTaskCount > 0 ? 'tasks' : 'overview',
                          comparisonIds: [],
                        });
                      }}
                    >
                      馆藏中心
                    </button>
                    <button
                      type="button"
                      className="button small"
                      onClick={() => {
                        setMobileHeadMenuOpen(false);
                        window.dispatchEvent(
                          new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'reading' } }),
                        );
                      }}
                    >
                      设置
                    </button>
                    <button
                      type="button"
                      className="button small"
                      onClick={() => {
                        setMobileHeadMenuOpen(false);
                        cycleReadingTheme();
                      }}
                    >
                      切换主题
                    </button>
                  </div>
                </div>
              </header>
              <main
                className="reader-workspace"
                data-view-surface="reading"
                ref={readerWorkspaceRef}
              >
                <div className="workspace-pane">
                  <Suspense
                    fallback={
                      <div className="workspace-loading" role="status">
                        正在加载视图…
                      </div>
                    }
                  >
                    {activePaper.media_kind === 'web' ? (
                      <WebArticleReader
                        key={activePaper.id}
                        paperId={activePaper.id}
                        title={activePaper.title}
                        sourceSha256={activePaper.sha256}
                        renderMath={preferences.renderMath}
                        onOpenPaper={open}
                        onNavigationBlockedChange={setNavigationBlocked}
                        immersive={fullscreen.immersive}
                        onToggleImmersive={fullscreen.toggle}
                      />
                    ) : activePaper.readable === false ? (
                      <MissingPdfRecoveryPane
                        paper={activePaper}
                        onRestored={() => void refresh()}
                      />
                    ) : effectiveCompanionView === 'html' ? (
                      <WebArticleReader
                        key={activePaper.id}
                        paperId={activePaper.id}
                        title={activePaper.title}
                        sourceSha256={activePaper.companion_html!.sha256!}
                        guideSourceSha256={activePaper.sha256}
                        guidePageCount={activePaper.page_count}
                        renderMath={preferences.renderMath}
                        hasCompanionPdf
                        onJumpToPdfPage={(page) => open(activePaper.id, { page, fraction: 0 })}
                        onOpenPaper={open}
                        onNavigationBlockedChange={setNavigationBlocked}
                        immersive={fullscreen.immersive}
                        onToggleImmersive={fullscreen.toggle}
                      />
                    ) : (
                      <PaperReader
                        defaultTextLayerMode={preferences.textLayerMode}
                        paperId={activePaper.id}
                        title={activePaper.title}
                        sourceSha256={activePaper.sha256}
                        pageCount={activePaper.page_count}
                        active
                        machineTextVersion={`${activePaper.state}:${activePaper.parser_provider || ''}:${activePaper.parse_provenance?.structure_sha256 || activePaper.parse_provenance?.artifact_sha256 || activePaper.parse_provenance?.archive_sha256 || ''}:${activePaper.companion_html?.status || ''}:${activePaper.companion_html?.sha256 || ''}`}
                        companionHtml={activePaper.companion_html}
                        canSyncCompanionHtml={canSyncCompanion}
                        syncingCompanionHtml={syncingCompanionId === activePaper.id}
                        onSyncCompanionHtml={() => void handleSyncCompanionHtml(activePaper.id)}
                        onJumpToCompanionBlock={
                          hasReadyCompanionHtml
                            ? (block) => open(activePaper.id, { block })
                            : undefined
                        }
                        onOpenPaper={open}
                        onNavigationBlockedChange={setNavigationBlocked}
                        immersive={fullscreen.immersive}
                        onToggleImmersive={fullscreen.toggle}
                      />
                    )}
                  </Suspense>
                </div>
                {fullscreen.immersive ? (
                  <div
                    className="reader-immersive-controls"
                    role="region"
                    aria-label="全屏阅读控制"
                  >
                    <button
                      type="button"
                      className="reader-immersive-exit"
                      aria-label="退出全屏阅读"
                      title="退出全屏阅读（Esc / Shift + F）"
                      onClick={fullscreen.exit}
                    >
                      <ReaderIcon name="collapse" />
                      <span>退出全屏</span>
                    </button>
                  </div>
                ) : chromeHidden ? (
                  <button
                    type="button"
                    className="reader-chrome-restore"
                    aria-label="显示阅读工具栏"
                    title="显示阅读工具栏"
                    onClick={showChrome}
                  >
                    <ReaderIcon name="more" />
                  </button>
                ) : null}
              </main>
            </>
          ) : canvasId ? (
            <main className="topic-canvas-main">
              <Suspense
                fallback={
                  <div className="workspace-loading" role="status">
                    正在加载视图…
                  </div>
                }
              >
                <TopicCanvasPage
                  key={canvasId}
                  spaceId={canvasId}
                  onOpenPaper={(id, place) => open(id, place)}
                  papers={papers}
                  onBack={leaveCanvas}
                  onShowAllCanvases={() =>
                    setAnalyticsState({ open: true, tab: 'canvases', comparisonIds: [] })
                  }
                  renderPaperMark={(id) => {
                    const critique = papers.find((item) => item.id === id)?.critique;
                    return critique?.grade ? (
                      <Seal grade={critique.grade} reason={critique.reason} />
                    ) : null;
                  }}
                />
              </Suspense>
            </main>
          ) : (
            <>
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              <PaperLibrary
                topNotice={
                  growth.notice && (
                    <NoticeBanner
                      className="xunzhi-growth-notice"
                      action={
                        <>
                          <button type="button" className="button small" onClick={openFootprints}>
                            看足迹
                          </button>
                          <button
                            type="button"
                            className="button small"
                            onClick={growth.acknowledge}
                          >
                            关闭
                          </button>
                        </>
                      }
                    >
                      {growth.notice}
                    </NoticeBanner>
                  )
                }
                defaultImportMode={preferences.importMode}
                showZoteroSidebar={preferences.showZoteroSidebar}
                papers={papers}
                onPapersChanged={() => void refresh()}
                organizationRefreshKey={organizationRefreshKey}
                onOpen={open}
                onImported={(paper) => {
                  void refresh();
                  open(paper.id);
                }}
                visibleWebJobs={webJobState.visibleWebJobs}
                fadingJobs={webJobState.fadingJobs}
                cancellingJobIds={webJobState.cancellingJobIds}
                onCancelWebJob={(id) => void webJobState.cancelWebJob(id)}
                onAcknowledgeWebJob={webJobState.acknowledgeJob}
                onWebJobQueued={webJobState.prependWebJob}
                onOpenTaskCenter={() =>
                  setAnalyticsState({ open: true, tab: 'tasks', comparisonIds: [] })
                }
                healthFilter={healthFilter}
                onClearHealthFilter={() => setHealthFilter(null)}
                externalQuery={externalQuery}
                onClearExternalQuery={() => setExternalQuery(null)}
                onOpenComparison={(paperIds) =>
                  setAnalyticsState({ open: true, tab: 'comparison', comparisonIds: paperIds })
                }
                lastReadPaperId={returnFocusPaperId}
                initialScrollY={savedScrollYRef.current}
                onConsumeScrollRestore={consumeScrollRestore}
              />
            </>
          )}
          {analyticsState.open && (
            <Suspense fallback={null}>
              <AnalyticsCenterDialog
                papers={topLevelPapersForAnalytics}
                initialTab={analyticsState.tab}
                initialComparisonIds={analyticsState.comparisonIds}
                webJobs={webJobState.webJobs}
                parsePapers={activeParsePapers}
                cancellingJobIds={webJobState.cancellingJobIds}
                onCancelWebJob={(id) => void webJobState.cancelWebJob(id)}
                onRemoveWebJob={(id) => void webJobState.removeWebJob(id)}
                onClearFinishedWebJobs={() => void webJobState.clearFinishedWebJobs()}
                footprintPreferences={preferences}
                onFootprintPreferencesChange={(patch) =>
                  updatePreferences({ ...preferences, ...patch })
                }
                onOpenPaper={(id, place) => open(id, place)}
                onSelectHealthFilter={(filter) => {
                  if (!navigationBlocked && paperId) open(null);
                  setExternalQuery(null);
                  setHealthFilter(filter);
                }}
                onSearchLibrary={(q) => {
                  if (!navigationBlocked && paperId) open(null);
                  setHealthFilter(null);
                  setExternalQuery(q);
                }}
                onClose={() => setAnalyticsState((prev) => ({ ...prev, open: false }))}
              />
            </Suspense>
          )}
          {showAgent && (
            <Suspense fallback={null}>
              <PiAgentDrawer
                currentPaperId={paperId}
                currentPaperTitle={papers.find((item) => item.id === paperId)?.title ?? null}
                onOpenPaper={(id) => open(id)}
                onJumpToCitation={(targetId, cite) => {
                  const target = papers.find((item) => item.id === targetId);
                  const place =
                    cite.page !== undefined && target?.media_kind !== 'web'
                      ? { page: cite.page, fraction: 0 }
                      : undefined;
                  if (place || targetId !== paperId) open(targetId, place);
                }}
                onOrganizationChanged={() => setOrganizationRefreshKey((k) => k + 1)}
                onPapersChanged={() => void refresh()}
                onWebJobQueued={webJobState.prependWebJob}
                onClose={() => setShowAgent(false)}
                fillFrame={fillFrame}
                onDropFillFrame={() => setFillFrame(null)}
                canvasOnScreen={paperId && activePaper ? null : canvasId}
                xunzhiShown={preferences.showXunzhiGrowth}
                onOpenFootprints={openFootprints}
              />
            </Suspense>
          )}
          <SendToCanvasHost />
          {leavingAsk && (
            <LeavingDialog
              why={leavingAsk.why}
              onStay={() => setLeavingAsk(null)}
              onLeave={() => {
                setLeavingAsk(null);
                leavingAsk.go();
              }}
            />
          )}
          {showOnboarding && (
            <Suspense fallback={null}>
              <OnboardingGuideDialog
                onClose={() => {
                  markOnboardingSeen(localStorage);
                  setShowOnboarding(false);
                }}
                onAction={(action: OnboardingAction) => {
                  if (action === 'open_models') {
                    window.dispatchEvent(
                      new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'models' } }),
                    );
                    return;
                  }
                  if (action === 'open_usage') {
                    track('analytics.open');
                    setAnalyticsState({ open: true, tab: 'usage', comparisonIds: [] });
                    return;
                  }
                  if (!navigationBlocked && paperId) {
                    open(null);
                  }
                  window.requestAnimationFrame(() => {
                    if (action === 'open_zotero') {
                      window.dispatchEvent(
                        new CustomEvent(OPEN_ZOTERO_IMPORT_EVENT, { detail: {} }),
                      );
                    } else if (action === 'open_rss') {
                      window.dispatchEvent(
                        new CustomEvent(OPEN_LIBRARY_ACTION_EVENT, { detail: { action: 'rss' } }),
                      );
                    } else if (action === 'open_batch_import') {
                      window.dispatchEvent(
                        new CustomEvent(OPEN_LIBRARY_ACTION_EVENT, {
                          detail: { action: 'batch_import' },
                        }),
                      );
                    }
                  });
                }}
              />
            </Suspense>
          )}
        </div>
      </RuleConflictsView.Provider>
    </LatexMacrosProvider>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
