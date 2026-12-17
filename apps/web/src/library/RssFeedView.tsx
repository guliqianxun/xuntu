import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from 'react';
import { BrandLoadingBlock } from '../app/BrandMarks';
import { api } from '../app/api';
import { track } from '../app/usage';
import { runViewTransition } from '../app/view-transition';
import {
  Badge,
  EmptyState,
  EntityRowCard,
  FormatBadge,
  RichMarkdownView,
  SegmentedTabs,
} from '../ui';
import {
  DEFAULT_SORTS,
  keepInboxPlace,
  keepMapPlace,
  recallInboxPlace,
  sortContextOf,
  type InboxSortMode,
  type InboxViewMode,
} from './inbox-place';
import { PaperLabelMenu, usePaperLabels } from './PaperLabelMenu';
import { syncInboxPopoverPosition } from './popover-position';
import {
  SCHEDULER_INTERVAL_OPTIONS,
  computeFollowUpPreset,
  entryBadgeInfo,
  entryDownloadHint,
  entryMetricPills,
  extractEntrySummaryParts,
  formatCompactTimestamp,
  formatCountdown,
  formatFullTimestamp,
  formatIntervalShort,
  formatSourceTimestamp,
  groupEntriesByFeed,
  groupFeedsByCategory,
  readmeForDisplay,
  shortFeedSidebarTitle,
  type RssEntryFeedGroup,
} from './rss-inbox-state';
import {
  RSS_CHANGED_EVENT,
  emitRssChanged,
  type RssEntriesResponse,
  type RssEntry,
  type RssEntryDetail,
  type RssFeed,
  type RssFeedsResponse,
  type RssMap,
} from './rss-types';
import type { WebImportJob } from './WebImportDialog';

type InboxLayoutMode = 'grouped' | 'flat';

type SaveEntryMode = 'auto' | 'arxiv_html' | 'pdf' | 'web' | 'github_repo' | 'page_pdf';

const RecommendMap = lazy(() => import('./RecommendMap'));

const RSS_LAYOUT_STORAGE_KEY = 'xuntu:rss-layout-mode';
function CheckReadIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3.2 8.4l3 3.1 6.6-6.8"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function safePublicHref(url: string | null | undefined): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  return /^https?:\/\//i.test(trimmed) ? trimmed : null;
}

/** Mirrors the backend repo-root rule: only `github.com/<owner>/<repo>` has a README to save. */
function isGithubRepoLink(url: string | null | undefined): boolean {
  return /^https:\/\/(www\.)?github\.com\/[^/?#]+\/[^/?#]+\/?$/.test(url ?? '');
}

function TimerClockIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8.5" r="5.5" stroke="currentColor" strokeWidth="1.4" />
      <path
        d="M8 5.5v3.2l2.1 1.3M6.2 1.8h3.6"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function StarOutlineIcon({ filled }: { filled: boolean }) {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
      <path
        d="M8 1.6l1.95 3.96 4.37.63-3.16 3.08.75 4.35L8 11.56l-3.91 2.06.75-4.35L1.68 6.19l4.37-.63L8 1.6z"
        fill={filled ? 'currentColor' : 'none'}
        stroke="currentColor"
        strokeWidth="1.3"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function RssFeedView({
  rssSummary,
  onFeedsChanged,
  onOpenPaper,
  onPapersChanged,
  onWebJobQueued,
  onOpenManage,
}: {
  rssSummary: RssFeedsResponse;
  onFeedsChanged: () => void;
  onOpenPaper: (paperId: string) => void;
  onPapersChanged: () => void;
  onWebJobQueued?: (job: WebImportJob) => void;
  onOpenManage: () => void;
}) {
  const feeds = rssSummary.feeds;
  const scheduler = rssSummary.scheduler;

  const [place] = useState(recallInboxPlace);
  const [viewMode, setViewMode] = useState(place.view);
  const [sorts, setSorts] = useState(place.sorts);
  const [layoutMode, setLayoutMode] = useState<InboxLayoutMode>(() => {
    try {
      return typeof window !== 'undefined' &&
        window.localStorage.getItem(RSS_LAYOUT_STORAGE_KEY) === 'flat'
        ? 'flat'
        : 'grouped';
    } catch {
      return 'grouped';
    }
  });
  const { labels: paperLabels, toggle: togglePaperLabel } = usePaperLabels();
  const [mapWanted, setMapWanted] = useState(place.map);
  const [loadedMap, setLoadedMap] = useState<{ feedId: string; map: RssMap } | null>(null);
  const [selectedCategory, setSelectedCategory] = useState(place.category);
  const [selectedFeedId, setSelectedFeedId] = useState(place.feedId);
  const [query, setQuery] = useState(place.query);
  const [refreshingFeed, setRefreshingFeed] = useState(false);
  const [entries, setEntries] = useState<RssEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [runningCollect, setRunningCollect] = useState(false);
  const [schedulerBusy, setSchedulerBusy] = useState(false);
  const [savingEntryId, setSavingEntryId] = useState<string | null>(null);
  // Pro add-on: print the page to PDF in a sandboxed browser. Absent (404) on community builds.
  const [pagePdfAvailable, setPagePdfAvailable] = useState(false);
  useEffect(() => {
    api<{ page_pdf?: { licensed: boolean; browser: boolean } }>('/pro/capabilities')
      .then((caps) =>
        setPagePdfAvailable(Boolean(caps.page_pdf?.licensed && caps.page_pdf.browser)),
      )
      .catch(() => setPagePdfAvailable(false));
  }, []);
  const [sweepingFeedId, setSweepingFeedId] = useState<string | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [selectedEntryIds, setSelectedEntryIds] = useState<Set<string>>(new Set());
  const [expandedEntryIds, setExpandedEntryIds] = useState<Set<string>>(new Set());
  // Model cards / READMEs kept with the entry; `markdown` here is already display-ready.
  const [entryDetails, setEntryDetails] = useState<
    Record<string, RssEntryDetail | { error: string } | 'loading'>
  >({});
  const [collapsedFeedIds, setCollapsedFeedIds] = useState<Set<string>>(new Set());
  const [activeMenuEntryId, setActiveMenuEntryId] = useState<string | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const timerPopoverRef = useRef<HTMLDivElement | null>(null);
  const rowMenuRef = useRef<HTMLDivElement | null>(null);
  const skipNextSelfRefreshRef = useRef(false);

  useEffect(() => {
    const id = window.setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  useEffect(() => {
    if (selectedFeedId && feeds.length > 0 && !feeds.some((f) => f.id === selectedFeedId)) {
      setSelectedFeedId('');
    }
  }, [feeds, selectedFeedId]);

  const selectedFeed = useMemo(
    () => feeds.find((item) => item.id === selectedFeedId) || null,
    [feeds, selectedFeedId],
  );
  const isRecommendFeed = selectedFeed
    ? selectedFeed.source_kind === 'openalex'
    : selectedFeedId !== '' && selectedFeedId === place.feedId && place.isRecommended;
  const sortContext = sortContextOf(viewMode, isRecommendFeed);
  const sortMode = sorts[sortContext] ?? DEFAULT_SORTS[sortContext];
  const showMap = mapWanted && isRecommendFeed;
  // Only ever the map of the source in view. A reload of the same one leaves it standing.
  const recommendMap = loadedMap?.feedId === selectedFeedId ? loadedMap.map : null;
  const activeView = showMap ? null : viewMode;
  function chooseView(next: InboxViewMode) {
    setMapWanted(false);
    setViewMode(next);
  }

  useEffect(() => {
    keepInboxPlace({
      feedId: selectedFeedId,
      isRecommended: isRecommendFeed,
      category: selectedCategory,
      view: viewMode,
      query,
      map: mapWanted,
      sorts,
    });
  }, [selectedFeedId, isRecommendFeed, selectedCategory, viewMode, query, mapWanted, sorts]);

  // By what was on screen, not by pixels: rows out of view are only guessed at in height.
  useLayoutEffect(
    () => () => {
      const inSight = [...document.querySelectorAll<HTMLElement>('.inbox-entry-item')]
        .filter((row) => !row.closest('.recommend-map'))
        .map((row) => ({ entryId: row.id, rect: row.getBoundingClientRect() }))
        .filter(({ rect }) => rect.bottom > 0 && rect.top < window.innerHeight)
        .map(({ entryId, rect }) => ({ entryId, top: rect.top }));
      // Left before the list had come: what was kept the last time still holds.
      if (inSight.length > 0) keepInboxPlace({ inSight });
    },
    [],
  );
  const toRestore = useRef(place.inSight);
  useLayoutEffect(() => {
    if (loading || toRestore.current.length === 0) return;
    const inSight = toRestore.current;
    toRestore.current = [];
    // What was opened may have been read since and gone from the list; its neighbours have not.
    for (const { entryId, top } of inSight) {
      const row = document.getElementById(entryId);
      if (!row) continue;
      row.scrollIntoView({ block: 'start' });
      window.scrollBy(0, row.getBoundingClientRect().top - top);
      return;
    }
  }, [loading]);

  // The last request asked is the one that counts, whichever answers last.
  const loadTicket = useRef(0);
  const loadEntries = useCallback(async () => {
    const ticket = ++loadTicket.current;
    const superseded = () => ticket !== loadTicket.current;
    setLoading(true);
    setError('');
    try {
      if (showMap) {
        const data = await api<RssMap & { entries: RssEntry[] }>(
          `/rss/feeds/${encodeURIComponent(selectedFeedId)}/map`,
        );
        if (superseded()) return;
        setLoadedMap({ feedId: selectedFeedId, map: data });
        setEntries(data.entries);
        setTotal(data.nodes.length);
        return;
      }
      const params = new URLSearchParams();
      if (selectedFeedId) params.set('feed_id', selectedFeedId);
      else if (selectedCategory) params.set('category', selectedCategory);
      params.set('view', viewMode);
      params.set('sort', sortMode);
      if (query.trim()) params.set('q', query.trim());
      params.set('limit', '200');
      const data = await api<RssEntriesResponse>(`/rss/entries?${params.toString()}`);
      if (superseded()) return;
      setEntries(data.items || []);
      setTotal(data.total || 0);
    } catch (failure) {
      if (!superseded()) setError((failure as Error).message);
    } finally {
      if (!superseded()) setLoading(false);
    }
  }, [showMap, selectedFeedId, selectedCategory, viewMode, sortMode, query]);

  useEffect(() => {
    void loadEntries();
  }, [loadEntries]);

  useEffect(() => {
    const handler = () => {
      if (skipNextSelfRefreshRef.current) {
        skipNextSelfRefreshRef.current = false;
        return;
      }
      void loadEntries();
    };
    window.addEventListener(RSS_CHANGED_EVENT, handler);
    return () => window.removeEventListener(RSS_CHANGED_EVENT, handler);
  }, [loadEntries]);

  useEffect(() => {
    const validIds = new Set(entries.map((item) => item.id));
    setSelectedEntryIds((prev) => {
      const next = new Set(Array.from(prev).filter((id) => validIds.has(id)));
      return next.size === prev.size ? prev : next;
    });
    setExpandedEntryIds((prev) => {
      const next = new Set(Array.from(prev).filter((id) => validIds.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [entries]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (document.querySelector('dialog[open]')) return;
      const target = event.target as HTMLElement | null;
      const isEditable =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        target?.isContentEditable;
      if ((event.key === 'k' || event.key === 'K') && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        searchInputRef.current?.focus();
        searchInputRef.current?.select();
        return;
      }
      if (event.key === '/' && !isEditable) {
        event.preventDefault();
        searchInputRef.current?.focus();
        return;
      }
      if (event.key === 'Escape' && selectedEntryIds.size > 0) {
        if (!document.querySelector('[popover]:popover-open')) {
          setSelectedEntryIds(new Set());
        }
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [selectedEntryIds.size]);

  const feedGroups = useMemo(() => groupFeedsByCategory(feeds), [feeds]);
  const entryFeedGroups = useMemo(() => groupEntriesByFeed(entries, feeds), [entries, feeds]);
  const showFeedGroups = layoutMode === 'grouped' && !selectedFeedId;
  const activeMenuEntry = useMemo(
    () => entries.find((item) => item.id === activeMenuEntryId) || null,
    [entries, activeMenuEntryId],
  );

  const dueCount = rssSummary.due_follow_up_count || 0;
  const pendingFollowUpCount = rssSummary.pending_follow_up_count || 0;
  const starredCount = rssSummary.starred_count || 0;
  const savedCount = rssSummary.saved_count || 0;
  const totalEntriesCount = rssSummary.total_entries || 0;
  const globalMinutes = scheduler?.default_interval_minutes ?? 360;

  async function updateSchedulerConfig(patch: {
    enabled?: boolean;
    default_interval_minutes?: number;
  }) {
    if (schedulerBusy) return;
    setSchedulerBusy(true);
    setError('');
    try {
      await api<RssFeedsResponse>('/rss/scheduler', {
        method: 'PUT',
        body: JSON.stringify(patch),
      });
      setNotice('已更新后台定时搜集配置与时间戳。');
      emitRssChanged();
      onFeedsChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSchedulerBusy(false);
    }
  }

  async function runCollectNow(forceAll: boolean) {
    if (runningCollect) return;
    setRunningCollect(true);
    setError('');
    setNotice('');
    try {
      const res = await api<{
        ran_feeds: number;
        added_entries: number;
        errors?: { title: string; error: string }[];
      }>('/rss/scheduler/run', {
        method: 'POST',
        body: JSON.stringify({ force_all: forceAll }),
      });
      const errNote =
        res.errors && res.errors.length > 0
          ? `（${res.errors.length} 个源异常：${res.errors[0].title}）`
          : '';
      if (forceAll) {
        setNotice(
          `全量搜集完成：共拉取 ${res.ran_feeds} 个订阅源，新增 ${res.added_entries} 条动态${errNote}。`,
        );
      } else {
        setNotice(
          res.ran_feeds > 0
            ? `到期搜集完成：同步 ${res.ran_feeds} 个源，新增 ${res.added_entries} 条动态${errNote}。`
            : '当前没有到期需要搜集的订阅源。',
        );
      }
      timerPopoverRef.current?.hidePopover?.();
      emitRssChanged();
      onFeedsChanged();
      await loadEntries();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setRunningCollect(false);
    }
  }

  async function refreshSelectedFeed(feed: RssFeed) {
    setRefreshingFeed(true);
    setError('');
    setNotice('');
    try {
      const { added_entries: added } = await api<{ added_entries: number }>(
        `/rss/feeds/${encodeURIComponent(feed.id)}/refresh`,
        { method: 'POST' },
      );
      setNotice(added > 0 ? `「${feed.title}」新到 ${added} 条。` : `「${feed.title}」没有新的。`);
      emitRssChanged();
    } catch (failure) {
      setError((failure as Error).message);
      // The sidebar marks the source; a reload of the list would take the message away.
      onFeedsChanged();
    } finally {
      setRefreshingFeed(false);
    }
  }

  async function markAllRead() {
    setError('');
    try {
      await api('/rss/entries/mark-all-read', {
        method: 'POST',
        body: JSON.stringify({ feed_id: selectedFeedId || null }),
      });
      setNotice(
        selectedFeed ? `已将「${selectedFeed.title}」未读全部标为已读。` : '已将未读信件标为已读。',
      );
      emitRssChanged();
      onFeedsChanged();
      await loadEntries();
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  async function patchEntry(
    entry: RssEntry,
    patch: {
      is_read?: boolean;
      is_starred?: boolean;
      follow_up_at?: number | null;
      clear_follow_up?: boolean;
      follow_up_note?: string;
    },
    successNotice?: string,
    dismissInUnread = false,
  ) {
    setError('');
    try {
      const updated = await api<RssEntry>(`/rss/entries/${encodeURIComponent(entry.id)}`, {
        method: 'PATCH',
        body: JSON.stringify(patch),
      });
      if (dismissInUnread && !showMap && viewMode === 'unread' && patch.is_read === true) {
        runViewTransition(() => {
          setEntries((prev) => prev.filter((item) => item.id !== entry.id));
          setTotal((prev) => Math.max(0, prev - 1));
          setSelectedEntryIds((prev) => {
            if (!prev.has(entry.id)) return prev;
            const next = new Set(prev);
            next.delete(entry.id);
            return next;
          });
        });
      } else {
        setEntries((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      }
      if (successNotice) setNotice(successNotice);
      skipNextSelfRefreshRef.current = true;
      emitRssChanged();
      onFeedsChanged();
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  function changeLayoutMode(nextMode: InboxLayoutMode) {
    track(`rss.layout.${nextMode}`);
    try {
      window.localStorage.setItem(RSS_LAYOUT_STORAGE_KEY, nextMode);
    } catch {
      // Ignore storage errors
    }
    runViewTransition(() => setLayoutMode(nextMode));
  }

  function toggleCollapseFeedGroup(feedId: string) {
    setCollapsedFeedIds((prev) => {
      const next = new Set(prev);
      if (next.has(feedId)) next.delete(feedId);
      else next.add(feedId);
      return next;
    });
  }

  function toggleSelectGroup(group: RssEntryFeedGroup) {
    const groupIds = group.entries.map((item) => item.id);
    const allSelected =
      groupIds.length > 0 && groupIds.every((entryId) => selectedEntryIds.has(entryId));
    setSelectedEntryIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        groupIds.forEach((entryId) => next.delete(entryId));
      } else {
        groupIds.forEach((entryId) => next.add(entryId));
      }
      return next;
    });
  }

  async function markFeedGroupRead(group: RssEntryFeedGroup) {
    if (sweepingFeedId) return;
    setSweepingFeedId(group.feedId);
    setError('');
    setNotice('');
    try {
      const useWholeFeedEndpoint = !query.trim() && viewMode === 'unread';
      if (useWholeFeedEndpoint) {
        await api('/rss/entries/mark-all-read', {
          method: 'POST',
          body: JSON.stringify({ feed_id: group.feedId }),
        });
      } else {
        const unreadIds = group.entries.filter((item) => !item.is_read).map((item) => item.id);
        if (unreadIds.length > 0) {
          await api('/rss/entries/batch', {
            method: 'POST',
            body: JSON.stringify({
              entry_ids: unreadIds,
              action: 'mark_read',
            }),
          });
        }
      }
      const groupIdSet = new Set(group.entries.map((item) => item.id));
      runViewTransition(() => {
        if (viewMode === 'unread') {
          setEntries((prev) => prev.filter((item) => item.feed_id !== group.feedId));
          setTotal((prev) => Math.max(0, prev - group.entries.length));
        } else {
          setEntries((prev) =>
            prev.map((item) => (item.feed_id === group.feedId ? { ...item, is_read: true } : item)),
          );
        }
        setSelectedEntryIds((prev) => {
          const next = new Set(Array.from(prev).filter((id) => !groupIdSet.has(id)));
          return next.size === prev.size ? prev : next;
        });
      });
      setNotice(`已将「${group.feedTitle}」全部标为已读。`);
      emitRssChanged();
      onFeedsChanged();
      await loadEntries();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSweepingFeedId(null);
    }
  }

  async function saveEntry(entry: RssEntry, mode: SaveEntryMode = 'auto') {
    setSavingEntryId(entry.id);
    setError('');
    setNotice('');
    try {
      const res = await api<
        | { kind: 'paper'; paper: { id: string; title: string } }
        | { kind: 'web_job'; job: WebImportJob }
      >(
        mode === 'page_pdf' ? '/pro/page-pdf' : `/rss/entries/${encodeURIComponent(entry.id)}/save`,
        {
          method: 'POST',
          body: JSON.stringify(mode === 'page_pdf' ? { rss_entry_id: entry.id } : { mode }),
        },
      );
      const nowUnix = Math.floor(Date.now() / 1000);
      if (res.kind === 'paper') {
        setEntries((prev) =>
          prev.map((item) =>
            item.id === entry.id
              ? {
                  ...item,
                  is_read: true,
                  saved_paper_id: res.paper.id,
                  library_paper_id: res.paper.id,
                  already_in_library: true,
                  follow_up_at: null,
                  follow_up_due: false,
                  curated_at: nowUnix,
                }
              : item,
          ),
        );
        setNotice(`已转存「${res.paper.title || entry.title}」至精读文献库。`);
        onPapersChanged();
      } else {
        setEntries((prev) =>
          prev.map((item) =>
            item.id === entry.id
              ? {
                  ...item,
                  is_read: true,
                  saved_web_job_id: res.job.job_id,
                  follow_up_at: null,
                  follow_up_due: false,
                  curated_at: nowUnix,
                }
              : item,
          ),
        );
        setNotice(
          mode === 'github_repo' || entry.link_only
            ? '已提交 GitHub 仓库 README 快照抓取任务，可在任务队列查看进度。'
            : '已提交网页快照抓取任务，可在顶部任务队列查看进度。',
        );
        onWebJobQueued?.(res.job);
      }
      skipNextSelfRefreshRef.current = true;
      emitRssChanged();
      onFeedsChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSavingEntryId(null);
    }
  }

  async function loadEntryDetail(entry: RssEntry, refresh = false) {
    setEntryDetails((prev) => ({ ...prev, [entry.id]: 'loading' }));
    try {
      const detail = await api<RssEntryDetail>(
        `/rss/entries/${encodeURIComponent(entry.id)}/detail${refresh ? '?refresh=true' : ''}`,
        { method: 'POST' },
      );
      setEntryDetails((prev) => ({
        ...prev,
        [entry.id]: { ...detail, markdown: readmeForDisplay(detail.markdown) },
      }));
      setEntries((prev) =>
        prev.map((item) => (item.id === entry.id ? { ...item, has_detail: true } : item)),
      );
    } catch (failure) {
      setEntryDetails((prev) => ({ ...prev, [entry.id]: { error: (failure as Error).message } }));
    }
  }

  function toggleExpandEntry(entry: RssEntry) {
    const expanding = !expandedEntryIds.has(entry.id);
    if (expanding && entry.can_detail && !entryDetails[entry.id]) void loadEntryDetail(entry);
    setExpandedEntryIds((prev) => {
      const next = new Set(prev);
      if (expanding) next.add(entry.id);
      else next.delete(entry.id);
      return next;
    });
    if (expanding && !entry.is_read) {
      void patchEntry(entry, { is_read: true });
    }
  }

  async function runBatchAction(
    action: 'mark_read' | 'set_follow_up' | 'clear_follow_up',
    followUpAt?: number,
  ) {
    const ids = Array.from(selectedEntryIds);
    if (ids.length === 0 || batchBusy) return;
    setBatchBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api<{ updated_count: number }>('/rss/entries/batch', {
        method: 'POST',
        body: JSON.stringify({
          entry_ids: ids,
          action,
          ...(followUpAt !== undefined ? { follow_up_at: followUpAt } : {}),
        }),
      });
      const label =
        action === 'set_follow_up'
          ? '设为明天跟进'
          : action === 'clear_follow_up'
            ? '清除跟进提醒'
            : '标为已读';
      setNotice(`已批量将 ${res.updated_count} 封信件${label}。`);
      setSelectedEntryIds(new Set());
      emitRssChanged();
      onFeedsChanged();
      await loadEntries();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBatchBusy(false);
    }
  }

  async function runBatchSave() {
    const targets = entries.filter(
      (entry) =>
        selectedEntryIds.has(entry.id) &&
        !entry.link_only &&
        !entry.saved_paper_id &&
        !entry.library_paper_id &&
        !entry.saved_web_job_id,
    );
    const linkOnlyCount = entries.filter(
      (entry) => selectedEntryIds.has(entry.id) && entry.link_only,
    ).length;
    const linkOnlyNote =
      linkOnlyCount > 0
        ? `已跳过 ${linkOnlyCount} 个仓库 / 模型页（不做网页快照，请用收藏）。`
        : '';
    if (batchBusy) return;
    if (targets.length === 0) {
      if (linkOnlyNote) setNotice(linkOnlyNote);
      return;
    }
    setBatchBusy(true);
    setError('');
    setNotice('');
    let paperCount = 0;
    let jobCount = 0;
    let failedCount = 0;
    for (const entry of targets) {
      try {
        const res = await api<
          | { kind: 'paper'; paper: { id: string; title: string } }
          | { kind: 'web_job'; job: WebImportJob }
        >(`/rss/entries/${encodeURIComponent(entry.id)}/save`, {
          method: 'POST',
          body: JSON.stringify({ mode: 'auto' }),
        });
        if (res.kind === 'paper') paperCount += 1;
        else {
          jobCount += 1;
          onWebJobQueued?.(res.job);
        }
      } catch {
        failedCount += 1;
      }
    }
    if (paperCount > 0) onPapersChanged();
    emitRssChanged();
    onFeedsChanged();
    await loadEntries();
    setSelectedEntryIds(new Set());
    setBatchBusy(false);
    setNotice(
      `批量转存完成：直接入库论文 ${paperCount} 篇，提交网页/仓库快照 ${jobCount} 个${
        failedCount > 0 ? `，失败 ${failedCount} 项` : ''
      }。${linkOnlyNote}`,
    );
  }

  function toggleSelectEntry(entryId: string) {
    setSelectedEntryIds((prev) => {
      const next = new Set(prev);
      if (next.has(entryId)) next.delete(entryId);
      else next.add(entryId);
      return next;
    });
  }

  const allVisibleSelected =
    entries.length > 0 && entries.every((entry) => selectedEntryIds.has(entry.id));

  function toggleSelectAllVisible() {
    if (allVisibleSelected) {
      setSelectedEntryIds(new Set());
      return;
    }
    setSelectedEntryIds(new Set(entries.map((entry) => entry.id)));
  }

  const countdownLabel = scheduler?.enabled
    ? formatCountdown(scheduler.next_due_at, nowSec)
    : '已暂停';
  const viewModeLabel =
    viewMode === 'unread'
      ? '未读信件'
      : viewMode === 'follow_up'
        ? '待跟进'
        : viewMode === 'follow_up_due'
          ? '已到期提醒'
          : viewMode === 'starred'
            ? '已收藏'
            : viewMode === 'saved'
              ? '已入库精读'
              : '全部信件';
  const mobileInboxLabel = selectedFeed
    ? `${viewModeLabel} · ${selectedFeed.title}`
    : selectedCategory
      ? `${viewModeLabel} · ${selectedCategory === '__uncategorized__' ? '未分组源' : selectedCategory}`
      : viewModeLabel;

  function renderEntryItem(entry: RssEntry, hideSourceLabel: boolean) {
    const badge = entryBadgeInfo(entry);
    const pills = entryMetricPills(entry, paperLabels);
    const { takeaway, body } = extractEntrySummaryParts(entry);
    const savedPaperId = entry.saved_paper_id || entry.library_paper_id;
    const externalHref = safePublicHref(entry.link);
    const isDue = entry.follow_up_at != null && entry.follow_up_at <= nowSec;
    const isSelected = selectedEntryIds.has(entry.id);
    const isExpanded = expandedEntryIds.has(entry.id);
    const isMenuTarget = activeMenuEntryId === entry.id;
    const showLastSeen = entry.last_seen_at != null && entry.last_seen_at > entry.created_at + 60;
    // Model / repo entries often carry none of these: an empty bordered box is worse than nothing.
    const hasExpandedMeta = Boolean(
      entry.arxiv_id || entry.doi || entry.metrics?.github_repo || entry.follow_up_note,
    );
    const canExpand =
      Boolean(entry.can_detail) ||
      (Boolean(body) && (body.length > 140 || Boolean(takeaway) || entry.authors.length > 5));
    const detail = entryDetails[entry.id];
    const detailName = entry.link.includes('huggingface.co') ? '模型卡' : 'README';
    const download = isExpanded && entry.can_detail ? entryDownloadHint(entry) : null;
    const showTopline =
      !hideSourceLabel ||
      pills.length > 0 ||
      Boolean(savedPaperId) ||
      Boolean(entry.metrics?.retracted) ||
      entry.follow_up_at != null;

    return (
      <EntityRowCard
        as="li"
        key={entry.id}
        id={entry.id}
        selected={isSelected}
        muted={entry.is_read}
        warn={isDue}
        expanded={isExpanded}
        className="inbox-entry-item"
        checkboxAriaLabel={`选择信件 ${entry.title}`}
        checked={isSelected}
        onToggleCheck={() => toggleSelectEntry(entry.id)}
        badge={<FormatBadge label={badge.label} kindClassName={badge.className} />}
        actions={
          <>
            <button
              type="button"
              className={`button small inbox-icon-action${entry.is_read ? ' is-read-done' : ''}`}
              aria-pressed={entry.is_read}
              aria-label={entry.is_read ? '标为未读' : '标为已读'}
              title={entry.is_read ? '标为未读' : '扫过略过（标为已读）'}
              onClick={() =>
                void patchEntry(entry, { is_read: !entry.is_read }, undefined, !entry.is_read)
              }
            >
              <CheckReadIcon />
            </button>

            <button
              type="button"
              className={`button small inbox-star-action${entry.is_starred ? ' is-active' : ''}`}
              aria-pressed={entry.is_starred}
              aria-label={entry.is_starred ? '取消收藏' : '加入收藏'}
              title={entry.is_starred ? '取消收藏' : '加入收藏'}
              onClick={() => {
                // Starring keeps a local copy of the card, so a later upstream edit loses nothing.
                if (!entry.is_starred && entry.can_detail && !entry.has_detail) {
                  void loadEntryDetail(entry);
                }
                void patchEntry(entry, { is_starred: !entry.is_starred });
              }}
            >
              <StarOutlineIcon filled={entry.is_starred} />
            </button>

            {savedPaperId ? (
              <button
                type="button"
                className="button small"
                onClick={() => {
                  track('rss.open_saved_paper');
                  onOpenPaper(savedPaperId);
                }}
              >
                打开精读
              </button>
            ) : entry.saved_web_job_id ? (
              <button type="button" className="button small" disabled>
                抓取中
              </button>
            ) : entry.link_only ? (
              pagePdfAvailable && (
                <button
                  type="button"
                  className="button small inbox-save-action"
                  disabled={savingEntryId === entry.id}
                  title="用无头浏览器把网页原样打印成 PDF 存入精读库"
                  onClick={() => void saveEntry(entry, 'page_pdf')}
                >
                  {savingEntryId === entry.id ? '打印中…' : '存为 PDF'}
                </button>
              )
            ) : (
              <button
                type="button"
                className="button small inbox-save-action"
                disabled={savingEntryId === entry.id}
                onClick={() => void saveEntry(entry, 'auto')}
              >
                {savingEntryId === entry.id ? '转存中…' : '入库精读'}
              </button>
            )}

            <button
              type="button"
              className="button small paper-more-btn"
              aria-label={`更多操作：${entry.title}`}
              popoverTarget="inbox-row-menu"
              style={
                isMenuTarget ? ({ anchorName: '--inbox-row-active' } as CSSProperties) : undefined
              }
              onClick={(event) => {
                setActiveMenuEntryId(entry.id);
                syncInboxPopoverPosition(rowMenuRef.current, event.currentTarget, 232, 340);
              }}
            >
              ⋯
            </button>
          </>
        }
      >
        {showTopline && (
          <div className="inbox-entry-topline">
            {(!hideSourceLabel || pills.length > 0) && (
              <span className="inbox-entry-metrics-line">
                {!hideSourceLabel && <span className="inbox-source-name">{entry.feed_title}</span>}
                {!hideSourceLabel && pills.length > 0 && (
                  <span className="inbox-meta-sep" aria-hidden="true">
                    ·
                  </span>
                )}
                {pills.length > 0 && <span>{pills.join(' · ')}</span>}
              </span>
            )}
            {entry.metrics?.retracted && <Badge tone="warn">已撤稿</Badge>}
            {savedPaperId && <Badge tone="ok">已存精读库</Badge>}
            {entry.follow_up_at != null && (
              <Badge
                tone={isDue ? 'warn' : 'info'}
                title={
                  entry.follow_up_note
                    ? `${formatFullTimestamp(entry.follow_up_at)} · ${entry.follow_up_note}`
                    : formatFullTimestamp(entry.follow_up_at)
                }
              >
                {isDue ? '跟进已到期' : `待跟进 · ${formatCompactTimestamp(entry.follow_up_at)}`}
              </Badge>
            )}
          </div>
        )}

        <h4 className="inbox-entry-title">
          {savedPaperId ? (
            <button
              type="button"
              className="inbox-title-button"
              onClick={() => {
                track('rss.open_saved_paper');
                onOpenPaper(savedPaperId);
              }}
            >
              {entry.title}
            </button>
          ) : (
            <button
              type="button"
              className="inbox-title-button"
              aria-expanded={isExpanded}
              onClick={() => toggleExpandEntry(entry)}
            >
              {entry.title}
            </button>
          )}
        </h4>

        {entry.authors.length > 0 && (
          <p className="inbox-entry-authors">
            {isExpanded
              ? entry.authors.join(' · ')
              : `${entry.authors.slice(0, 5).join(' · ')}${
                  entry.authors.length > 5 ? ` 等 ${entry.authors.length} 位作者` : ''
                }`}
          </p>
        )}

        {entry.metrics?.why && (
          <p className="inbox-entry-takeaway">
            <strong>为什么</strong>
            <span>{entry.metrics.why}</span>
          </p>
        )}

        {takeaway && (
          <p className="inbox-entry-takeaway">
            <strong>要点</strong>
            <span>{takeaway}</span>
          </p>
        )}

        {body && <p className={`inbox-entry-summary${isExpanded ? ' is-expanded' : ''}`}>{body}</p>}

        {isExpanded && hasExpandedMeta && (
          <div className="inbox-expanded-meta">
            {entry.arxiv_id && <span>arXiv: {entry.arxiv_id}</span>}
            {entry.doi && <span>DOI: {entry.doi}</span>}
            {entry.metrics?.github_repo && (
              <a
                href={safePublicHref(entry.metrics.github_repo) ?? '#'}
                target="_blank"
                rel="noreferrer"
              >
                关联仓库: {entry.metrics.github_repo}
              </a>
            )}
            {entry.follow_up_note && <span>跟进备注: {entry.follow_up_note}</span>}
          </div>
        )}

        {isExpanded && entry.can_detail && (
          <div className="inbox-entry-detail">
            {download && (
              <p className="inbox-entry-download">
                <span>获取</span>
                <code>{download.command}</code>
                {download.note && <span>{download.note}</span>}
              </p>
            )}
            {detail === undefined || detail === 'loading' ? (
              <p className="inbox-expanded-hint">正在获取{detailName}…</p>
            ) : 'error' in detail ? (
              <p className="inbox-expanded-hint">
                {detail.error}{' '}
                <button
                  type="button"
                  className="inbox-inline-link"
                  onClick={() => void loadEntryDetail(entry)}
                >
                  重试
                </button>
              </p>
            ) : (
              <>
                <RichMarkdownView className="inbox-entry-detail-body" content={detail.markdown} />
                <p className="inbox-expanded-hint">
                  {detailName}原文已于 {formatFullTimestamp(detail.fetched_at)}{' '}
                  保存在本地，原页面删改不影响这份副本；图片以链接保留。{' '}
                  <button
                    type="button"
                    className="inbox-inline-link"
                    title="重新抓取并覆盖本地保存的这一份"
                    onClick={() => void loadEntryDetail(entry, true)}
                  >
                    用最新版覆盖
                  </button>
                </p>
              </>
            )}
          </div>
        )}

        <div className="inbox-card-footer">
          <div className="inbox-timestamps">
            <span
              title={`信息源发生时间：${
                entry.published_ts
                  ? formatFullTimestamp(entry.published_ts)
                  : entry.published_at || '未知'
              }`}
            >
              源发生 {formatSourceTimestamp(entry.published_at, entry.published_ts)}
            </span>
            <span
              title={
                showLastSeen
                  ? `首次收录：${formatFullTimestamp(entry.created_at)} · 最近重现：${formatFullTimestamp(entry.last_seen_at)}`
                  : `本地收录时间：${formatFullTimestamp(entry.created_at)}`
              }
            >
              本地收录 {formatCompactTimestamp(entry.created_at)}
            </span>
            {entry.curated_at && (
              <span title={`整理时间：${formatFullTimestamp(entry.curated_at)}`}>
                已整理 {formatCompactTimestamp(entry.curated_at)}
              </span>
            )}
          </div>

          <div className="inbox-card-links">
            {canExpand && (
              <button
                type="button"
                className="inbox-inline-link"
                onClick={() => toggleExpandEntry(entry)}
              >
                {isExpanded
                  ? '收起详情 ▴'
                  : entry.can_detail
                    ? `${detailName}${entry.has_detail ? '（已保存）' : ''} ▾`
                    : '展开全文 ▾'}
              </button>
            )}
            {externalHref && (
              <a
                className="inbox-inline-link"
                href={externalHref}
                target="_blank"
                rel="noreferrer"
                onClick={() => {
                  if (!entry.is_read) {
                    void patchEntry(entry, { is_read: true });
                  }
                }}
              >
                源网页 ↗
              </a>
            )}
          </div>
        </div>
      </EntityRowCard>
    );
  }

  const feedback = (
    <>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="comparison-notice" role="status">
          {notice}
        </p>
      )}
    </>
  );

  return (
    <>
      <div className="library-intro inbox-hero is-compact">
        <div className="library-hero-lead">
          <h2>订阅信箱</h2>
          <Badge tone="accent" size="sm">
            未读 {rssSummary.total_unread}
          </Badge>
          {dueCount > 0 && (
            <Badge tone="warn" size="sm">
              到期 {dueCount}
            </Badge>
          )}
        </div>
        <div className="library-actions inbox-actions">
          <button
            type="button"
            className={`button inbox-timer-trigger${dueCount > 0 ? ' has-due' : ''}`}
            style={{ anchorName: '--rss-timer-trigger' } as CSSProperties}
            popoverTarget="rss-timer-popover"
            onClick={(event) =>
              syncInboxPopoverPosition(timerPopoverRef.current, event.currentTarget, 316, 300)
            }
          >
            <TimerClockIcon />
            <span>{scheduler?.enabled ? '定时搜集' : '定时已暂停'}</span>
            <strong className="inbox-timer-countdown">{countdownLabel}</strong>
            {dueCount > 0 && <span className="inbox-timer-due-pill">到期跟进 {dueCount}</span>}
          </button>

          <button type="button" className="button primary" onClick={onOpenManage}>
            管理订阅与热榜
          </button>
        </div>
      </div>

      <div
        id="rss-timer-popover"
        ref={timerPopoverRef}
        popover="auto"
        className="anchored-popover inbox-timer-popover"
        aria-label="订阅信箱内置定时器"
      >
        <div className="inbox-timer-popover-head">
          <strong>内置搜集定时器（Scheduler）</strong>
          <span>{scheduler?.enabled ? '自动运行中' : '已暂停'}</span>
        </div>

        <label className="inbox-timer-switch">
          <input
            type="checkbox"
            checked={Boolean(scheduler?.enabled)}
            disabled={schedulerBusy}
            onChange={(event) => void updateSchedulerConfig({ enabled: event.target.checked })}
          />
          <span>启用后台自动定时搜集</span>
        </label>

        <label className="app-field">
          <span>全局默认搜集周期</span>
          <select
            value={globalMinutes}
            disabled={schedulerBusy}
            onChange={(event) =>
              void updateSchedulerConfig({ default_interval_minutes: Number(event.target.value) })
            }
          >
            {SCHEDULER_INTERVAL_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        <dl className="inbox-timer-facts">
          <div>
            <dt>上次搜集</dt>
            <dd title={formatFullTimestamp(scheduler?.last_run_at)}>
              {formatCompactTimestamp(scheduler?.last_run_at)} · 新增{' '}
              {scheduler?.last_run_added ?? 0} 条
            </dd>
          </div>
          <div>
            <dt>下次触发</dt>
            <dd title={formatFullTimestamp(scheduler?.next_due_at)}>
              {scheduler?.enabled
                ? `${formatCompactTimestamp(scheduler?.next_due_at)}（${countdownLabel}）`
                : '已暂停'}
            </dd>
          </div>
          <div>
            <dt>整理配置</dt>
            <dd title={formatFullTimestamp(scheduler?.configured_at)}>
              {formatCompactTimestamp(scheduler?.configured_at)}
            </dd>
          </div>
        </dl>

        <div className="inbox-timer-popover-actions">
          <button
            type="button"
            className="button small primary"
            disabled={runningCollect}
            onClick={() => void runCollectNow(false)}
          >
            {runningCollect ? '搜集中…' : '立即搜集到期源'}
          </button>
          <button
            type="button"
            className="button small"
            disabled={runningCollect}
            onClick={() => void runCollectNow(true)}
          >
            全量刷新全部源
          </button>
        </div>
      </div>

      {feedback}

      <div className="organized-library inbox-layout">
        <button
          type="button"
          className="mobile-sidebar-toggle"
          aria-expanded={mobileNavOpen}
          onClick={() => setMobileNavOpen((prev) => !prev)}
        >
          <span className="mobile-sidebar-toggle-lead">
            <span className="mobile-sidebar-toggle-kicker">视图与信源</span>
            <strong>{mobileInboxLabel}</strong>
            <small>{total} 条</small>
            {dueCount > 0 && <span className="inbox-due-dot">到期 {dueCount}</span>}
          </span>
          <span className="mobile-sidebar-toggle-caret" aria-hidden="true">
            {mobileNavOpen ? '收起 ▴' : '展开 ▾'}
          </span>
        </button>
        <aside
          className={`library-sidebar${mobileNavOpen ? ' is-mobile-open' : ''}`}
          aria-label="信箱视图与订阅源"
        >
          <button
            type="button"
            className="collection-choice"
            aria-current={activeView === 'unread' ? 'true' : undefined}
            onClick={() => {
              track('rss.view.unread');
              chooseView('unread');
              setMobileNavOpen(false);
            }}
          >
            <span>未读信件</span>
            {rssSummary.total_unread > 0 ? (
              <span className="rss-unread-badge">{rssSummary.total_unread}</span>
            ) : (
              <small>0</small>
            )}
          </button>

          <button
            type="button"
            className="collection-choice"
            aria-current={activeView === 'follow_up' ? 'true' : undefined}
            onClick={() => {
              track('rss.view.follow_up');
              chooseView('follow_up');
              setMobileNavOpen(false);
            }}
          >
            <span>待跟进</span>
            <small className="inbox-sidebar-count-group">
              {dueCount > 0 && <span className="inbox-due-dot">到期 {dueCount}</span>}
              <span>{pendingFollowUpCount}</span>
            </small>
          </button>

          {dueCount > 0 && (
            <button
              type="button"
              className="collection-choice"
              aria-current={activeView === 'follow_up_due' ? 'true' : undefined}
              onClick={() => {
                track('rss.view.follow_up_due');
                chooseView('follow_up_due');
                setMobileNavOpen(false);
              }}
            >
              <span>已到期提醒</span>
              <span className="inbox-due-dot">{dueCount}</span>
            </button>
          )}

          <button
            type="button"
            className="collection-choice"
            aria-current={activeView === 'starred' ? 'true' : undefined}
            onClick={() => {
              track('rss.view.starred');
              chooseView('starred');
              setMobileNavOpen(false);
            }}
          >
            <span>已收藏</span>
            <small>{starredCount}</small>
          </button>

          <button
            type="button"
            className="collection-choice"
            aria-current={activeView === 'saved' ? 'true' : undefined}
            onClick={() => {
              track('rss.view.saved');
              chooseView('saved');
              setMobileNavOpen(false);
            }}
          >
            <span>已入库精读</span>
            <small>{savedCount}</small>
          </button>

          <button
            type="button"
            className="collection-choice"
            aria-current={activeView === 'all' ? 'true' : undefined}
            onClick={() => {
              track('rss.view.all');
              chooseView('all');
              setMobileNavOpen(false);
            }}
          >
            <span>全部信件</span>
            <small>{totalEntriesCount}</small>
          </button>

          <div className="inbox-sidebar-divider" />
          <div className="inbox-sidebar-header">
            <span className="inbox-sidebar-section-label">信息源分组（{feeds.length}）</span>
            {(selectedCategory || selectedFeedId) && (
              <button
                type="button"
                className="text-button"
                onClick={() => {
                  setSelectedCategory('');
                  setSelectedFeedId('');
                  setMobileNavOpen(false);
                }}
              >
                全部源
              </button>
            )}
          </div>

          {feeds.length === 0 ? (
            <p className="inbox-sidebar-empty">暂无订阅源，点击右上角「管理订阅与热榜」添加。</p>
          ) : (
            <div className="inbox-feed-tree">
              {feedGroups.map((group) => {
                const isGroupSelected = !selectedFeedId && selectedCategory === group.category;
                return (
                  <div key={group.category} className="inbox-category-group">
                    <button
                      type="button"
                      className="collection-choice inbox-category-head"
                      aria-current={isGroupSelected ? 'true' : undefined}
                      onClick={() => {
                        setSelectedFeedId('');
                        setSelectedCategory(isGroupSelected ? '' : group.category);
                        setMobileNavOpen(false);
                      }}
                    >
                      <span>{group.label}</span>
                      <small>{group.unread > 0 ? group.unread : group.feeds.length}</small>
                    </button>

                    <div className="inbox-category-children">
                      {group.feeds.map((feed) => {
                        const isFeedSelected = selectedFeedId === feed.id;
                        const shortTitle = shortFeedSidebarTitle(feed, group.category);
                        return (
                          <button
                            key={feed.id}
                            type="button"
                            className="collection-choice inbox-feed-choice"
                            aria-current={isFeedSelected ? 'true' : undefined}
                            title={`${feed.title}\n上次搜集：${formatFullTimestamp(feed.last_checked_at)}${
                              feed.last_error ? `\n最近异常：${feed.last_error}` : ''
                            }`}
                            onClick={() => {
                              setSelectedCategory('');
                              setSelectedFeedId(isFeedSelected ? '' : feed.id);
                              setMobileNavOpen(false);
                            }}
                          >
                            <span className="inbox-feed-title">{shortTitle}</span>
                            <span className="inbox-feed-meta">
                              <span className="inbox-interval-tag">
                                {formatIntervalShort(feed.refresh_interval_minutes, globalMinutes)}
                              </span>
                              {feed.last_error ? (
                                <span className="inbox-error-pill" title={feed.last_error}>
                                  异常
                                </span>
                              ) : feed.unread_count > 0 ? (
                                <span className="inbox-feed-count-pill">{feed.unread_count}</span>
                              ) : (
                                <small>{feed.total_count}</small>
                              )}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </aside>

        <section className="organized-papers" aria-label="订阅信件列表">
          <div className="collection-toolbar">
            <div className="toolbar-lead">
              <h3>
                {selectedFeed
                  ? selectedFeed.title
                  : selectedCategory
                    ? selectedCategory === '__uncategorized__'
                      ? '未分组源'
                      : selectedCategory
                    : '全部订阅源'}
                <span>
                  {!showMap ? `${total} 条` : recommendMap && `${recommendMap.nodes.length} 篇`}
                </span>
              </h3>
              <label className="select-all-visible" hidden={showMap}>
                <input
                  type="checkbox"
                  checked={allVisibleSelected}
                  onChange={toggleSelectAllVisible}
                  disabled={entries.length === 0}
                />
                <span>全选本页</span>
              </label>
            </div>

            <div className="rss-toolbar-controls">
              {!selectedFeedId && (
                <SegmentedTabs
                  items={[
                    { id: 'grouped', label: '按源分组' },
                    { id: 'flat', label: '时间流' },
                  ]}
                  value={layoutMode}
                  onChange={changeLayoutMode}
                  variant="segmented"
                  roleType="group"
                  aria-label="信箱列表排布"
                />
              )}

              {isRecommendFeed && (
                <SegmentedTabs
                  items={[
                    { id: 'list', label: '列表' },
                    { id: 'map', label: '脉络' },
                  ]}
                  value={mapWanted ? 'map' : 'list'}
                  onChange={(next) => {
                    track(`rss.recommend.${next}`);
                    setLoading(true);
                    setMapWanted(next === 'map');
                  }}
                  variant="segmented"
                  roleType="group"
                  aria-label="推荐的展示方式"
                />
              )}

              {selectedFeed && (
                <button
                  type="button"
                  className="button small"
                  disabled={refreshingFeed}
                  onClick={() => void refreshSelectedFeed(selectedFeed)}
                >
                  {refreshingFeed ? '正在查询…' : '刷新'}
                </button>
              )}

              {entries.some((entry) => entry.metrics?.lane) && (
                <PaperLabelMenu labels={paperLabels} onToggle={togglePaperLabel} />
              )}

              <div className="library-search" hidden={showMap}>
                <input
                  ref={searchInputRef}
                  type="search"
                  placeholder="搜索标题、摘要、作者… (/ 或 Ctrl+K)"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
                {query && (
                  <button
                    type="button"
                    aria-label="清空搜索"
                    onClick={() => {
                      setQuery('');
                      searchInputRef.current?.focus();
                    }}
                  >
                    ×
                  </button>
                )}
              </div>

              <select
                className="inbox-sort-select"
                aria-label="排序方式"
                hidden={showMap}
                value={sortMode}
                onChange={(event) =>
                  setSorts({ ...sorts, [sortContext]: event.target.value as InboxSortMode })
                }
              >
                <option value="source_desc">按信息源发生时间</option>
                <option value="ingested_desc">按信箱收录时间</option>
                <option value="follow_up_asc">按待跟进到期时间</option>
                <option value="curated_desc">按整理配置时间</option>
                <option value="hot_desc">按相关度 / 榜单热度</option>
              </select>

              <button
                type="button"
                className="button small"
                hidden={showMap}
                disabled={entries.length === 0}
                onClick={() => void markAllRead()}
              >
                全部已读
              </button>
            </div>
          </div>

          {(selectedFeed || selectedCategory || query.trim()) && (
            <div className="active-filter-strip">
              {selectedFeed && (
                <span className="active-filter-chip">
                  订阅源：{selectedFeed.title}
                  <button
                    type="button"
                    aria-label="取消订阅源筛选"
                    onClick={() => setSelectedFeedId('')}
                  >
                    ×
                  </button>
                </span>
              )}
              {selectedCategory && !selectedFeed && (
                <span className="active-filter-chip">
                  分组：{selectedCategory === '__uncategorized__' ? '未分组源' : selectedCategory}
                  <button
                    type="button"
                    aria-label="取消分组筛选"
                    onClick={() => setSelectedCategory('')}
                  >
                    ×
                  </button>
                </span>
              )}
              {query.trim() && !showMap && (
                <span className="active-filter-chip">
                  关键词：{query.trim()}
                  <button type="button" aria-label="清除关键词" onClick={() => setQuery('')}>
                    ×
                  </button>
                </span>
              )}
            </div>
          )}

          {showMap ? (
            !recommendMap ? (
              loading ? (
                <BrandLoadingBlock label="正在铺开脉络…" />
              ) : (
                <EmptyState
                  title="还没有这个源的脉络图"
                  action={
                    <button type="button" className="button" onClick={() => void loadEntries()}>
                      再取一次
                    </button>
                  }
                />
              )
            ) : recommendMap.nodes.length === 0 ? (
              <EmptyState title="这次没有找到可以画进脉络的文献" />
            ) : (
              <Suspense fallback={<BrandLoadingBlock label="正在铺开脉络…" />}>
                <RecommendMap
                  key={selectedFeedId}
                  map={recommendMap}
                  entries={entries}
                  feedback={feedback}
                  place={recallInboxPlace().maps[selectedFeedId]}
                  renderEntry={(entry) => renderEntryItem(entry, true)}
                  onOpenPaper={onOpenPaper}
                  onLeave={(left) => keepMapPlace(selectedFeedId, left)}
                />
              </Suspense>
            )
          ) : loading ? (
            <BrandLoadingBlock label="正在同步订阅信箱…" />
          ) : entries.length === 0 && feeds.length === 0 ? (
            <EmptyState
              title="订阅信箱尚未配置信息源"
              action={
                <button type="button" className="button inbox-save-action" onClick={onOpenManage}>
                  配置订阅源与热榜
                </button>
              }
            />
          ) : entries.length === 0 ? (
            <EmptyState
              title="当前视图暂无信件"
              action={
                <div className="inbox-empty-actions">
                  {viewMode !== 'all' && (
                    <button type="button" className="button" onClick={() => setViewMode('all')}>
                      查看全部信件
                    </button>
                  )}
                  <button
                    type="button"
                    className="button inbox-save-action"
                    disabled={runningCollect}
                    onClick={() => void runCollectNow(true)}
                  >
                    {runningCollect ? '全量刷新中…' : '立即拉取更新'}
                  </button>
                </div>
              }
            />
          ) : showFeedGroups ? (
            <div
              className={`inbox-feed-groups${selectedEntryIds.size > 0 ? ' has-selection' : ''}`}
            >
              {entryFeedGroups.map((group) => {
                const isCollapsed = collapsedFeedIds.has(group.feedId);
                const groupSelectedCount = group.entries.filter((e) =>
                  selectedEntryIds.has(e.id),
                ).length;
                const allGroupSelected =
                  group.entries.length > 0 && groupSelectedCount === group.entries.length;
                const someGroupSelected =
                  groupSelectedCount > 0 && groupSelectedCount < group.entries.length;
                const canSweepFeed =
                  group.unreadInGroup > 0 ||
                  (viewMode === 'unread' && !query.trim() && group.totalUnreadInFeed > 0);
                const sweepLabel =
                  sweepingFeedId === group.feedId
                    ? '处理中…'
                    : viewMode === 'unread'
                      ? `本源已读 (${
                          !query.trim() && group.totalUnreadInFeed > group.entries.length
                            ? group.totalUnreadInFeed
                            : group.entries.length
                        })`
                      : `本组已读 (${group.unreadInGroup})`;

                return (
                  <section key={group.feedId} className="inbox-feed-group">
                    <header className="inbox-feed-group-head">
                      <div className="inbox-feed-group-lead">
                        <input
                          type="checkbox"
                          className="paper-compare-checkbox inbox-group-check"
                          aria-label={`全选订阅源：${group.feedTitle}`}
                          checked={allGroupSelected}
                          ref={(el) => {
                            if (el) el.indeterminate = someGroupSelected;
                          }}
                          onChange={() => toggleSelectGroup(group)}
                        />
                        <button
                          type="button"
                          className="inbox-feed-group-toggle"
                          aria-expanded={!isCollapsed}
                          onClick={() => toggleCollapseFeedGroup(group.feedId)}
                        >
                          <span className="inbox-feed-group-caret" aria-hidden="true">
                            {isCollapsed ? '▸' : '▾'}
                          </span>
                          <FormatBadge
                            label={group.badge.label}
                            kindClassName={group.badge.className}
                            mini
                          />
                          <strong>{group.feedTitle}</strong>
                          <Badge tone="neutral">{group.entries.length} 条</Badge>
                          {viewMode !== 'unread' && group.unreadInGroup > 0 && (
                            <Badge tone="accent">未读 {group.unreadInGroup}</Badge>
                          )}
                        </button>
                      </div>
                      <div className="inbox-feed-group-actions">
                        {canSweepFeed && (
                          <button
                            type="button"
                            className="button small inbox-group-sweep-btn"
                            disabled={sweepingFeedId !== null}
                            onClick={() => void markFeedGroupRead(group)}
                          >
                            {sweepLabel}
                          </button>
                        )}
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => setSelectedFeedId(group.feedId)}
                        >
                          仅看此源
                        </button>
                      </div>
                    </header>
                    {!isCollapsed && (
                      <ul className="paper-list">
                        {group.entries.map((entry) => renderEntryItem(entry, true))}
                      </ul>
                    )}
                  </section>
                );
              })}
            </div>
          ) : (
            <ul className={`paper-list${selectedEntryIds.size > 0 ? ' has-selection' : ''}`}>
              {entries.map((entry) => renderEntryItem(entry, Boolean(selectedFeedId)))}
            </ul>
          )}
        </section>
      </div>

      <div
        id="inbox-row-menu"
        ref={rowMenuRef}
        popover="auto"
        className="anchored-popover inbox-row-popover"
        aria-label="信件跟进与转存操作"
      >
        {activeMenuEntry && (
          <>
            <button
              type="button"
              className="popover-menu-item"
              onClick={() => {
                rowMenuRef.current?.hidePopover?.();
                void patchEntry(
                  activeMenuEntry,
                  { follow_up_at: computeFollowUpPreset('4h') },
                  '已设为 4 小时后跟进提醒。',
                );
              }}
            >
              <strong>4 小时后跟进</strong>
            </button>
            <button
              type="button"
              className="popover-menu-item"
              onClick={() => {
                rowMenuRef.current?.hidePopover?.();
                void patchEntry(
                  activeMenuEntry,
                  { follow_up_at: computeFollowUpPreset('tomorrow') },
                  '已设为明天此时跟进提醒。',
                );
              }}
            >
              <strong>明天此时跟进</strong>
            </button>
            <button
              type="button"
              className="popover-menu-item"
              onClick={() => {
                rowMenuRef.current?.hidePopover?.();
                void patchEntry(
                  activeMenuEntry,
                  { follow_up_at: computeFollowUpPreset('3d') },
                  '已设为 3 天后跟进提醒。',
                );
              }}
            >
              <strong>3 天后跟进</strong>
            </button>
            <button
              type="button"
              className="popover-menu-item"
              onClick={() => {
                rowMenuRef.current?.hidePopover?.();
                void patchEntry(
                  activeMenuEntry,
                  { follow_up_at: computeFollowUpPreset('next_week') },
                  '已设为下周跟进提醒。',
                );
              }}
            >
              <strong>下周跟进</strong>
            </button>
            {activeMenuEntry.follow_up_at != null && (
              <button
                type="button"
                className="popover-menu-item is-danger"
                onClick={() => {
                  rowMenuRef.current?.hidePopover?.();
                  void patchEntry(
                    activeMenuEntry,
                    { clear_follow_up: true, follow_up_note: '' },
                    '已清除跟进提醒。',
                  );
                }}
              >
                <strong>清除跟进提醒</strong>
              </button>
            )}

            <hr className="popover-divider" />

            {!(activeMenuEntry.saved_paper_id || activeMenuEntry.library_paper_id) && (
              <>
                {!activeMenuEntry.link_only && (
                  <button
                    type="button"
                    className="popover-menu-item"
                    onClick={() => {
                      rowMenuRef.current?.hidePopover?.();
                      void saveEntry(activeMenuEntry, 'auto');
                    }}
                  >
                    <strong>自动转存精读库</strong>
                  </button>
                )}
                {(activeMenuEntry.arxiv_id || activeMenuEntry.html_url) && (
                  <button
                    type="button"
                    className="popover-menu-item"
                    onClick={() => {
                      rowMenuRef.current?.hidePopover?.();
                      void saveEntry(activeMenuEntry, 'arxiv_html');
                    }}
                  >
                    <strong>仅抓取 arXiv HTML 快照</strong>
                  </button>
                )}
                {(activeMenuEntry.pdf_url || activeMenuEntry.arxiv_id) && (
                  <button
                    type="button"
                    className="popover-menu-item"
                    onClick={() => {
                      rowMenuRef.current?.hidePopover?.();
                      void saveEntry(activeMenuEntry, 'pdf');
                    }}
                  >
                    <strong>直接导入 PDF 原文（同步伴随 HTML）</strong>
                  </button>
                )}
                {activeMenuEntry.metrics?.github_repo && (
                  <button
                    type="button"
                    className="popover-menu-item"
                    onClick={() => {
                      rowMenuRef.current?.hidePopover?.();
                      void saveEntry(activeMenuEntry, 'github_repo');
                    }}
                  >
                    <strong>抓取关联 GitHub 仓库 README</strong>
                    <small>{activeMenuEntry.metrics.github_repo}</small>
                  </button>
                )}
                {(!activeMenuEntry.link_only || isGithubRepoLink(activeMenuEntry.link)) && (
                  <button
                    type="button"
                    className="popover-menu-item"
                    onClick={() => {
                      rowMenuRef.current?.hidePopover?.();
                      void saveEntry(activeMenuEntry, 'web');
                    }}
                  >
                    <strong>
                      {activeMenuEntry.link_only ? '保存 README 原文到精读库' : '抓取网页快照'}
                    </strong>
                  </button>
                )}
                {pagePdfAvailable && activeMenuEntry.link.startsWith('https://') && (
                  <button
                    type="button"
                    className="popover-menu-item"
                    onClick={() => {
                      rowMenuRef.current?.hidePopover?.();
                      void saveEntry(activeMenuEntry, 'page_pdf');
                    }}
                  >
                    <strong>网页原样存为 PDF</strong>
                    <small>Pro · 无头浏览器打印，图文完整</small>
                  </button>
                )}
                {(!activeMenuEntry.link_only ||
                  pagePdfAvailable ||
                  isGithubRepoLink(activeMenuEntry.link) ||
                  activeMenuEntry.metrics?.github_repo) && <hr className="popover-divider" />}
              </>
            )}

            <button
              type="button"
              className="popover-menu-item"
              onClick={() => {
                rowMenuRef.current?.hidePopover?.();
                void patchEntry(activeMenuEntry, { is_read: !activeMenuEntry.is_read });
              }}
            >
              <strong>{activeMenuEntry.is_read ? '标为未读' : '标为已读'}</strong>
            </button>
            <button
              type="button"
              className="popover-menu-item"
              onClick={() => {
                rowMenuRef.current?.hidePopover?.();
                void patchEntry(activeMenuEntry, { is_starred: !activeMenuEntry.is_starred });
              }}
            >
              <strong>{activeMenuEntry.is_starred ? '取消收藏' : '加入收藏'}</strong>
            </button>
            {safePublicHref(activeMenuEntry.link) && (
              <a
                className="popover-menu-item"
                href={safePublicHref(activeMenuEntry.link) ?? '#'}
                target="_blank"
                rel="noreferrer"
                onClick={() => rowMenuRef.current?.hidePopover?.()}
              >
                <strong>在新标签页打开原文</strong>
              </a>
            )}
          </>
        )}
      </div>

      {selectedEntryIds.size > 0 && (
        <div className="library-batch-bar" role="region" aria-label="订阅信箱批量操作">
          <div className="library-batch-summary">
            <strong>已选 {selectedEntryIds.size} 封信件</strong>
          </div>
          <div className="library-batch-actions">
            <button
              type="button"
              className="button small primary"
              disabled={batchBusy}
              onClick={() => void runBatchSave()}
            >
              {batchBusy ? '处理中…' : '批量入库精读'}
            </button>
            <button
              type="button"
              className="button small"
              disabled={batchBusy}
              onClick={() =>
                void runBatchAction('set_follow_up', computeFollowUpPreset('tomorrow'))
              }
            >
              批量明天跟进
            </button>
            <button
              type="button"
              className="button small"
              disabled={batchBusy}
              onClick={() => void runBatchAction('clear_follow_up')}
            >
              批量清除跟进
            </button>
            <button
              type="button"
              className="button small"
              disabled={batchBusy}
              onClick={() => void runBatchAction('mark_read')}
            >
              批量标为已读
            </button>
            <button
              type="button"
              className="button small"
              disabled={batchBusy}
              onClick={() => setSelectedEntryIds(new Set())}
            >
              取消选择
            </button>
          </div>
        </div>
      )}
    </>
  );
}
