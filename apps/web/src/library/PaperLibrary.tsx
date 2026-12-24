import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type DragEvent,
  type ReactNode,
} from 'react';
import { attachMissingPdfFile } from '../app/DataMigrationPanel';
import { OPEN_SETTINGS_EVENT } from '../app/ServerSettings';
import { OPEN_LIBRARY_ACTION_EVENT, OPEN_ONBOARDING_EVENT } from '../app/onboarding';
import { api } from '../app/api';
import { copyPaperBibtex } from './copy-bibtex';
import { track } from '../app/usage';
import { runViewTransition } from '../ui/view-transition';
import { EmptyState, NoticeBanner } from '../ui';
import type { LibraryHealthFilter } from './AnalyticsCenterDialog';
import { CollectionEditor, DeletePaperDialog } from './LibraryDialogs';
import { UploadPaper } from './UploadPaper';
import { RssFeedView } from './RssFeedView';
import { RssHeaderActions } from './RssHeaderActions';
import { CollectionRecommendActions } from './CollectionRecommendActions';
import { CollectionCanvasButton } from './CollectionCanvasButton';
import { SendToCanvasDialog } from './SendToCanvasDialog';
import { keepInboxPlace } from './inbox-place';
import { recommendFeedOf } from './recommend';
import { RssManageDialog } from './RssManageDialog';
import { emitRssChanged, type RssFeed } from './rss-types';
import { useFormatPlugins } from './useFormatPlugins';
import type { WebImportJob } from './WebImportDialog';
import {
  XUNTU_PAPER_DRAG_MIME,
  hasCritique,
  type Collection,
  type LibraryPaper,
  type Organization,
} from './library-state';
import { useVerdictGrades } from '../critique/critique';
import { FALLBACK_FIELDS, useCustomFieldSchema } from './custom-fields';
import { CustomFieldsDialog } from './CustomFieldsDialog';
import { LibraryBatchBar } from './LibraryBatchBar';
import { LibraryFilterBar } from './LibraryFilterBar';
import { LibraryImportDialogs } from './LibraryImportDialogs';
import { LibrarySidebar } from './LibrarySidebar';
import { PaperList } from './PaperList';
import { PaperRowMenu, useRowMenu, type RowMenuTarget } from './PaperRowMenu';
import { syncInboxPopoverPosition } from './popover-position';
import { useOrganization, usePaperAssets, useRssSummary } from './useLibraryData';
import { useLibraryView } from './useLibraryView';
import { WebJobsBanner } from './WebJobsBanner';
import './paper-library.css';

const EMPTY_WEB_JOBS: WebImportJob[] = [];
const EMPTY_STRING_SET = new Set<string>();

export function PaperLibrary({
  topNotice,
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
  /** One line above everything, such as 寻之's growth notice. */
  topNotice?: ReactNode;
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
  const { plugins: formatPlugins } = useFormatPlugins();
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  /** A notice may lead somewhere: 「已送入《…》」 opens that canvas. */
  const [noticeAction, setNoticeAction] = useState<(() => void) | null>(null);
  const [sendingToCanvas, setSendingToCanvas] = useState<string[] | null>(null);
  const { organization, refresh, saveOrganization } = useOrganization(
    organizationRefreshKey,
    setError,
  );
  const verdictGrades = useVerdictGrades();
  const fieldSchema = useCustomFieldSchema();
  const fields = fieldSchema?.fields ?? FALLBACK_FIELDS;
  const {
    query,
    setQuery,
    selected,
    setSelected,
    setSortBy,
    zoteroExpanded,
    setZoteroExpanded,
    fieldsView,
    setFieldsView,
    effectiveShowZoteroSidebar,
    lastPaperSelectionRef,
    localCollections,
    zoteroCollections,
    current,
    activeSelection,
    paths,
    labelsByPaper,
    topLevelPapers,
    childrenByParent,
    topLevelById,
    zoteroPaperIds,
    unfiled,
    recentReadCount,
    groupBy,
    groupFieldKey,
    sortableFields,
    sortMode,
    activeFieldFilters,
    clearFieldFilter,
    scopedPapers,
    filtered,
    collapsedKeys,
    toggleGroup,
    listItems,
    counts,
  } = useLibraryView({
    papers,
    organization,
    fields,
    fieldSchema,
    verdictGrades,
    healthFilter,
    showZoteroSidebar,
    externalQuery,
    onClearExternalQuery,
  });
  const [selectedPaperIds, setSelectedPaperIds] = useState<Set<string>>(() => new Set());
  const [draggingPaperIds, setDraggingPaperIds] = useState<string[]>([]);
  const lastCheckedIdRef = useRef<string | null>(null);
  const noticeTimerRef = useRef<number | null>(null);
  const copiedBibTimerRef = useRef<number | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [rescueDismissed, setRescueDismissed] = useState(false);
  const [pendingScrollPaperId, setPendingScrollPaperId] = useState<string | null>(null);
  const hasRestoredScrollRef = useRef(false);
  const { rssSummary, rssAnswered, refreshRssFeeds } = useRssSummary();
  const [rssCollectTick, setRssCollectTick] = useState(0);
  const [rssActionError, setRssActionError] = useState('');
  const [showRssManage, setShowRssManage] = useState(false);
  const rssFeeds = rssSummary.feeds;
  const rssTotalUnread = rssSummary.total_unread;
  const paperIds = useMemo(() => new Set(papers.map((item) => item.id)), [papers]);
  const {
    expandedItems,
    assetsByPaper,
    loadingAssets,
    fetchAssetsTree,
    toggleExpandItem,
    expandItem,
    clearAssets,
  } = usePaperAssets(paperIds);
  const [editor, setEditor] = useState<{ collection?: Collection; parentId: string | null } | null>(
    null,
  );
  const [showFieldManager, setShowFieldManager] = useState(false);
  const [deletingPaper, setDeletingPaper] = useState<RowMenuTarget | null>(null);
  const [detachingIds, setDetachingIds] = useState<Set<string>>(() => new Set());
  const [attachingMissingId, setAttachingMissingId] = useState<string | null>(null);
  const [copiedBibId, setCopiedBibId] = useState<string | null>(null);
  const { menuTarget, rowPopoverRef, openRowMenu, hideRowMenu } = useRowMenu();

  const relinkTargetIdRef = useRef<string | null>(null);
  const relinkInputRef = useRef<HTMLInputElement>(null);
  const importPopoverRef = useRef<HTMLDivElement>(null);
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
    const onLibraryAction = (event: Event) => {
      const action = (event as CustomEvent<{ action?: 'rss' | 'batch_import' }>).detail?.action;
      if (action === 'rss') setSelected('rss');
    };
    window.addEventListener(OPEN_LIBRARY_ACTION_EVENT, onLibraryAction);
    return () => window.removeEventListener(OPEN_LIBRARY_ACTION_EVENT, onLibraryAction);
  }, [setSelected]);

  const flashNotice = useCallback((text: string, action?: () => void) => {
    setNotice(text);
    setNoticeAction(() => action ?? null);
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
    }
    noticeTimerRef.current = window.setTimeout(
      () => {
        noticeTimerRef.current = null;
        setNotice('');
        setNoticeAction(null);
      },
      action ? 6000 : 2800,
    );
  }, []);

  useEffect(
    () => () => {
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
      if (copiedBibTimerRef.current !== null) {
        window.clearTimeout(copiedBibTimerRef.current);
      }
    },
    [],
  );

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

  useEffect(() => {
    setRescueDismissed(false);
  }, [lastReadPaperId]);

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

  const activeSelectedIds = useMemo(
    () => new Set([...selectedPaperIds].filter((id) => topLevelById.has(id))),
    [selectedPaperIds, topLevelById],
  );
  const selectedTopPapers = useMemo(
    () => topLevelPapers.filter((item) => activeSelectedIds.has(item.id)),
    [topLevelPapers, activeSelectedIds],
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

  /** Select freshly imported papers, so they can be filed right away. */
  const selectImported = useCallback((ids: string[]) => {
    setSelectedPaperIds(new Set(ids));
    lastCheckedIdRef.current = ids[ids.length - 1] ?? null;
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

  const handleRssCollected = useCallback(() => {
    setRssCollectTick((prev) => prev + 1);
  }, []);

  const showBatchBar = activeSelection !== 'rss' && activeSelectedIds.size > 0;

  return (
    <>
      <main
        className={`library-home${showBatchBar ? ' has-batch-bar' : ''}`}
        data-view-surface="workbench"
      >
        {topNotice}
        <div className="library-workspace-bar">
          <h1 className="sr-only">{activeSelection === 'rss' ? '订阅信箱' : '精读文献库'}</h1>
          <div className="library-domain-bar" role="tablist" aria-label="工作区切换">
            <button
              type="button"
              role="tab"
              className="library-domain-tab"
              aria-selected={activeSelection !== 'rss'}
              onClick={() => {
                if (activeSelection === 'rss') {
                  track('library.view.papers');
                  setRssActionError('');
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

          {activeSelection === 'rss' ? (
            <RssHeaderActions
              rssSummary={rssSummary}
              onFeedsChanged={refreshRssFeeds}
              onCollected={handleRssCollected}
              onNotice={flashNotice}
              onError={setRssActionError}
              onOpenManage={() => setShowRssManage(true)}
            />
          ) : (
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
                  selectImported(importedIds);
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
                  syncInboxPopoverPosition(importPopoverRef.current, event.currentTarget, 210, 230)
                }
              >
                导入 ▾
              </button>
            </div>
          )}
        </div>

        <WebJobsBanner
          visibleWebJobs={visibleWebJobs}
          fadingJobs={fadingJobs}
          cancellingJobIds={cancellingJobIds}
          onCancelWebJob={onCancelWebJob}
          onAcknowledgeWebJob={onAcknowledgeWebJob}
          onOpen={onOpen}
          onOpenTaskCenter={onOpenTaskCenter}
        />

        {activeSelection === 'rss' ? (
          <>
            {rssActionError && (
              <p className="error" role="alert">
                {rssActionError}
              </p>
            )}
            <RssFeedView
              rssSummary={rssSummary}
              refreshTick={rssCollectTick}
              onFeedsChanged={refreshRssFeeds}
              onOpenPaper={onOpen}
              onPapersChanged={onPapersChanged}
              onWebJobQueued={onWebJobQueued}
              onOpenManage={() => setShowRssManage(true)}
            />
          </>
        ) : (
          <>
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
              <LibrarySidebar
                organization={organization}
                error={error}
                activeSelection={activeSelection}
                current={current}
                filteredCount={filtered.length}
                topLevelCount={topLevelPapers.length}
                recentReadCount={recentReadCount}
                unfiledCount={unfiled.size}
                flaggedCount={topLevelPapers.filter(hasCritique).length}
                setSelected={setSelected}
                onNewCollection={() => setEditor({ parentId: null })}
                draggingPaperIds={draggingPaperIds}
                localCollections={localCollections}
                zoteroCollections={zoteroCollections}
                counts={counts}
                handleDropPapersToCollection={handleDropPapersToCollection}
                effectiveShowZoteroSidebar={effectiveShowZoteroSidebar}
                zoteroExpanded={zoteroExpanded}
                setZoteroExpanded={setZoteroExpanded}
                zoteroPaperCount={zoteroPaperIds.size}
                mobileNavOpen={mobileNavOpen}
                setMobileNavOpen={setMobileNavOpen}
              />
              <section className="organized-papers" aria-label="文档列表">
                <LibraryFilterBar
                  current={current}
                  paths={paths}
                  activeSelection={activeSelection}
                  filteredCount={filtered.length}
                  sortMode={sortMode}
                  setSortBy={setSortBy}
                  sortableFields={sortableFields}
                  fields={fields}
                  fieldSchema={fieldSchema}
                  scopedPapers={scopedPapers}
                  fieldsView={fieldsView}
                  setFieldsView={setFieldsView}
                  groupBy={groupBy}
                  setShowFieldManager={setShowFieldManager}
                  query={query}
                  setQuery={setQuery}
                  onClearExternalQuery={onClearExternalQuery}
                  searchInputRef={searchInputRef}
                  healthFilter={healthFilter}
                  onClearHealthFilter={onClearHealthFilter}
                  activeFieldFilters={activeFieldFilters}
                  clearFieldFilter={clearFieldFilter}
                />
                {/* All at once, when the sources have answered: 推荐 and 脉络 stand before 画布, and a
                    button on screen does not move. Asked but not known, 找文献 waits: asking anew
                    would drop the source's keywords. */}
                {current && rssAnswered && (
                  <div className="collection-actions">
                    {rssSummary.scheduler ? (
                      <CollectionRecommendActions
                        key={current.id}
                        collectionId={current.id}
                        feed={recommendFeedOf(rssFeeds, current.id)}
                        onOpen={openRecommendations}
                      />
                    ) : (
                      <button
                        type="button"
                        className="button small"
                        disabled
                        title="订阅没有读取到，刷新页面再试"
                      >
                        找文献
                      </button>
                    )}
                    <CollectionCanvasButton
                      key={`canvas-${current.id}`}
                      collection={current}
                      onError={setError}
                    />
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
                          setFieldsView((view) => ({ ...view, filters: {} }));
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
                <PaperList
                  listItems={listItems}
                  collapsedKeys={collapsedKeys}
                  toggleGroup={toggleGroup}
                  childrenByParent={childrenByParent}
                  labelsByPaper={labelsByPaper}
                  formatPlugins={formatPlugins}
                  fields={fields}
                  groupFieldKey={groupFieldKey}
                  expandedItems={expandedItems}
                  assetsByPaper={assetsByPaper}
                  loadingAssets={loadingAssets}
                  activeSelectedIds={activeSelectedIds}
                  lastReadTopPaper={lastReadTopPaper}
                  copiedBibId={copiedBibId}
                  attachingMissingId={attachingMissingId}
                  detachingIds={detachingIds}
                  menuPaperId={menuTarget?.paper.id}
                  draggable={Boolean(organization)}
                  draggingPaperIds={draggingPaperIds}
                  startPaperDrag={startPaperDrag}
                  setDraggingPaperIds={setDraggingPaperIds}
                  lastCheckedIdRef={lastCheckedIdRef}
                  setSelectedPaperIds={setSelectedPaperIds}
                  onOpen={onOpen}
                  onPapersChanged={onPapersChanged}
                  triggerAttachMissingPdf={triggerAttachMissingPdf}
                  openRowMenu={openRowMenu}
                  toggleExpandItem={toggleExpandItem}
                  detachChild={detachChild}
                  setDeletingPaper={setDeletingPaper}
                />
                {!filtered.length && (
                  <EmptyState
                    title={
                      query || healthFilter || activeFieldFilters.length
                        ? '没有匹配的文献'
                        : '当前分类暂无文档'
                    }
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

      <PaperRowMenu
        menuTarget={menuTarget}
        rowPopoverRef={rowPopoverRef}
        hideRowMenu={hideRowMenu}
        copiedBibId={copiedBibId}
        copyBibtex={copyBibtex}
        organization={organization}
        fieldSchema={fieldSchema}
        verdictGrades={verdictGrades}
        topLevelPapers={topLevelPapers}
        setError={setError}
        setDeletingPaper={setDeletingPaper}
        flashNotice={flashNotice}
        onPapersChanged={onPapersChanged}
        refresh={refresh}
        saveOrganization={saveOrganization}
        expandItem={expandItem}
        onSendToCanvas={setSendingToCanvas}
      />

      {notice && (
        <div
          className={`library-toast${showBatchBar ? ' is-above-batch-bar' : ''}`}
          role="status"
          aria-live="polite"
        >
          <span className="library-toast-check" aria-hidden="true">
            ✓
          </span>
          {noticeAction ? (
            <button
              type="button"
              className="library-toast-action"
              title="打开这块画布"
              onClick={() => {
                const go = noticeAction;
                setNotice('');
                setNoticeAction(null);
                go();
              }}
            >
              {notice}
            </button>
          ) : (
            <span>{notice}</span>
          )}
        </div>
      )}
      {sendingToCanvas && (
        <SendToCanvasDialog
          paperIds={sendingToCanvas}
          collections={organization?.collections ?? []}
          currentCollection={current ?? null}
          onSent={flashNotice}
          onClose={() => setSendingToCanvas(null)}
        />
      )}

      <LibraryBatchBar
        showBatchBar={showBatchBar}
        organization={organization}
        fieldSchema={fieldSchema}
        topLevelPapers={topLevelPapers}
        selectedTopPapers={selectedTopPapers}
        activeSelectedIds={activeSelectedIds}
        filtered={filtered}
        setSelectedPaperIds={setSelectedPaperIds}
        startPaperDrag={startPaperDrag}
        setDraggingPaperIds={setDraggingPaperIds}
        onOpenComparison={onOpenComparison}
        onOpen={onOpen}
        onPapersChanged={onPapersChanged}
        refresh={refresh}
        saveOrganization={saveOrganization}
        clearAssets={clearAssets}
        flashNotice={flashNotice}
        setError={setError}
        onSendToCanvas={setSendingToCanvas}
      />

      {editor && organization && (
        <CollectionEditor
          {...editor}
          organization={organization}
          onSaved={saveOrganization}
          onConflict={refresh}
          onClose={() => setEditor(null)}
        />
      )}
      {showFieldManager && fieldSchema && (
        <CustomFieldsDialog
          schema={fieldSchema}
          papers={papers}
          onPapersChanged={onPapersChanged}
          onClose={() => setShowFieldManager(false)}
        />
      )}
      {deletingPaper && (
        <DeletePaperDialog
          paper={deletingPaper.paper}
          childCount={deletingPaper.childCount}
          onDeleted={() => {
            onPapersChanged();
            refresh();
            clearAssets();
            emitRssChanged();
          }}
          onClose={() => setDeletingPaper(null)}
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
      <LibraryImportDialogs
        importPopoverRef={importPopoverRef}
        showMenu={activeSelection !== 'rss'}
        defaultImportMode={defaultImportMode}
        organization={organization}
        selected={selected}
        setSelected={setSelected}
        onSelectImported={selectImported}
        onManageRss={() => setShowRssManage(true)}
        onImported={onImported}
        onPapersChanged={onPapersChanged}
        onWebJobQueued={onWebJobQueued}
        refresh={refresh}
        flashNotice={flashNotice}
      />
    </>
  );
}
