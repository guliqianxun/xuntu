import './app/crypto-compat';
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api } from './app/api';
import { currentLocale, resolveLocale } from './app/i18n';
import { track } from './app/usage';
import { CRITIQUE_CHANGED, type CritiqueChangedDetail } from './critique/critique';
import { LatexMacrosProvider } from './ui/latex-macros';
import { AppToolbar } from './app/AppToolbar';
import {
  OPEN_ZOTERO_IMPORT_EVENT,
  applyThemeToDocument,
  loadPreferences,
  savePreferences,
  type AppPreferences,
} from './app/app-preferences';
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
import type { AnalyticsTab, LibraryHealthFilter } from './library/AnalyticsCenterDialog';
import type { WebImportJob } from './library/WebImportDialog';
import { useWebImportJobs } from './library/useWebImportJobs';
import { DATA_MIGRATION_EVENT, type LibraryPaper as Paper } from './library/library-state';
import {
  goTo,
  paperInUrl,
  placeEntry,
  settleHere,
  type ReadingPlace,
} from './reader/reading-place';
import './style.css';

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
  const { themeMode, pdfPageTone } = preferences;
  useEffect(() => {
    applyThemeToDocument({ themeMode, pdfPageTone });
    if (themeMode !== 'system' || typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const syncSystemTheme = () => applyThemeToDocument({ themeMode, pdfPageTone });
    media.addEventListener('change', syncSystemTheme);
    return () => media.removeEventListener('change', syncSystemTheme);
  }, [themeMode, pdfPageTone]);
  const [papers, setPapers] = useState<Paper[]>([]);
  const [papersLoaded, setPapersLoaded] = useState(false);
  const [showOnboarding, setShowOnboarding] = useState(false);
  const autoOnboardingCheckedRef = useRef(false);
  const [paperId, setPaperId] = useState(new URLSearchParams(location.search).get('paper'));
  const [returnFocusPaperId, setReturnFocusPaperId] = useState<string | null>(() =>
    new URLSearchParams(location.search).get('paper'),
  );
  const savedScrollYRef = useRef<number>(0);
  const [error, setError] = useState('');
  const [navigationBlocked, setNavigationBlocked] = useState(false);
  const [showAgent, setShowAgent] = useState(false);
  useEffect(() => {
    if (showAgent) track('agent.open');
  }, [showAgent]);
  const [analyticsState, setAnalyticsState] = useState<{
    open: boolean;
    tab: AnalyticsTab;
    comparisonIds: string[];
  }>({ open: false, tab: 'overview', comparisonIds: [] });
  const [healthFilter, setHealthFilter] = useState<LibraryHealthFilter | null>(null);
  const [externalQuery, setExternalQuery] = useState<string | null>(null);
  const [organizationRefreshKey, setOrganizationRefreshKey] = useState(0);
  const refresh = useCallback(
    () =>
      api<Paper[]>('/papers')
        .then((items) => {
          setPapers(items);
          setPapersLoaded(true);
        })
        .catch((failure) => setError((failure as Error).message)),
    [],
  );
  useEffect(() => {
    void refresh();
  }, [refresh]);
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
  const recordPaperOpened = useCallback((id: string) => {
    const nowSec = Date.now() / 1000;
    setReturnFocusPaperId(id);
    setPapers((prev) =>
      prev.map((item) => (item.id === id ? { ...item, last_opened_at: nowSec } : item)),
    );
    void api(`/papers/${encodeURIComponent(id)}/touch`, { method: 'POST' }).catch(() => undefined);
  }, []);
  useEffect(() => {
    const initialId = new URLSearchParams(location.search).get('paper');
    if (initialId) {
      recordPaperOpened(initialId);
    }
  }, [recordPaperOpened]);
  useEffect(() => {
    const onPop = () => {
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
    };
    // Back pressed while a save held the page: follow it as soon as the save is done.
    if (paperInUrl() !== paperId) onPop();
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [navigationBlocked, paperId, recordPaperOpened]);
  const consumeScrollRestore = useCallback(() => {
    savedScrollYRef.current = 0;
  }, []);
  /** Open a document (null: the library), at a place in it if given; Back returns to this one. */
  function open(id: string | null, place?: ReadingPlace) {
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
    if (id !== paperId) setCompanionViewMode(view);
    else if (changesView) switchCompanionView(view);
  }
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
  const topLevelPapersForAnalytics = useMemo(() => {
    const byId = new Set(papers.map((item) => item.id));
    return papers.filter((item) => !item.parent_paper_id || !byId.has(item.parent_paper_id));
  }, [papers]);
  return (
    <LatexMacrosProvider paperId={paperId}>
      <div className={`app-shell${paperId && activePaper ? ' is-reading' : ''}`}>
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
          onToggleAgent={() => setShowAgent((prev) => !prev)}
        />
        {paperId && activePaper ? (
          <>
            <header className="reader-head">
              <button
                className="back-button"
                disabled={navigationBlocked}
                onClick={() => open(null)}
              >
                ← 文献库
              </button>
              <div className="reader-title">
                <h1 title={activePaper.title}>{activePaper.title}</h1>
                <small>
                  {activePaper.media_kind === 'web'
                    ? `网页文章 · ${activePaper.block_count || 1} 个语义块`
                    : `${activePaper.year || '文档'} · ${activePaper.page_count} 页`}
                </small>
              </div>
              <ReaderOrganizationControl
                paper={activePaper}
                organizationRefreshKey={organizationRefreshKey}
                onOrganizationChanged={() => setOrganizationRefreshKey((k) => k + 1)}
              />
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
                    onClick={() => switchCompanionView('pdf')}
                  >
                    PDF 原文
                  </button>
                  <button
                    type="button"
                    disabled={navigationBlocked}
                    aria-pressed={effectiveCompanionView === 'html'}
                    onClick={() => switchCompanionView('html')}
                  >
                    同目录 HTML
                  </button>
                </div>
              )}
              {activePaper.media_kind !== 'web' && activePaper.readable !== false && (
                <PaperParsing paper={activePaper} onChanged={() => void refresh()} />
              )}
            </header>
            <main className="reader-workspace">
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
                    />
                  ) : activePaper.readable === false ? (
                    <MissingPdfRecoveryPane paper={activePaper} onRestored={() => void refresh()} />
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
                    />
                  )}
                </Suspense>
              </div>
            </main>
          </>
        ) : (
          <>
            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            <PaperLibrary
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
              onOpenPaper={(id) => open(id)}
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
            />
          </Suspense>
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
                    window.dispatchEvent(new CustomEvent(OPEN_ZOTERO_IMPORT_EVENT, { detail: {} }));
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
    </LatexMacrosProvider>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
