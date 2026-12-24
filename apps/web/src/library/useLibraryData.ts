import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../app/api';
import { useLatestGate } from '../ui/async-latest';
import { firstRead, keepPapers, savedPapers } from './bootstrap';
import {
  getCachedOrganization,
  setCachedOrganization,
  type LibraryPaper,
  type Organization,
  type PaperAssetsTree,
} from './library-state';
import { RSS_CHANGED_EVENT, type RssFeedsResponse } from './rss-types';

/**
 * The library's documents; `refresh` reads them again (a late, older read never lands). Until the
 * first read lands, the list this library's last page kept is shown, and `papersLoaded` is false.
 */
export function usePapers(onError: (message: string) => void) {
  const [papers, setPapers] = useState<LibraryPaper[]>(() => savedPapers() ?? []);
  const [papersLoaded, setPapersLoaded] = useState(false);
  const gate = useLatestGate();

  const refresh = useCallback(() => {
    const current = gate.take();
    return firstRead('papers', () => api<LibraryPaper[]>('/papers'))
      .then((items) => {
        if (!current()) return;
        setPapers(items);
        setPapersLoaded(true);
        keepPapers(items);
      })
      .catch((failure) => {
        if (current()) onError((failure as Error).message);
      });
  }, [gate, onError]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return { papers, setPapers, papersLoaded, refresh };
}

/** The collections and memberships, read again whenever `refreshKey` changes. */
export function useOrganization(refreshKey: number, onError: (message: string) => void) {
  const [organization, setOrganization] = useState<Organization | null>(() =>
    getCachedOrganization(),
  );
  const gate = useLatestGate();

  const refresh = useCallback(() => {
    const current = gate.take();
    firstRead('organization', () => api<Organization>('/organization'))
      .then((value) => {
        if (!current()) return;
        setCachedOrganization(value);
        setOrganization(value);
        onError('');
      })
      .catch((failure) => current() && onError((failure as Error).message));
  }, [gate, onError]);

  useEffect(() => {
    refresh();
  }, [refresh, refreshKey]);

  /** An organization a change returned: it is the newest there is, so a refresh on its way is not. */
  const saveOrganization = useCallback(
    (value: Organization) => {
      const current = gate.take();
      setCachedOrganization(value); // still the newest, for the next time the library opens
      if (!current()) return;
      setOrganization(value);
      onError('');
    },
    [gate, onError],
  );

  return { organization, refresh, saveOrganization };
}

/**
 * The subscriptions with their unread counts, read again whenever they change. `rssAnswered` once
 * the first read is over, also when it failed: then `rssSummary` has no `scheduler`.
 */
export function useRssSummary() {
  const [rssSummary, setRssSummary] = useState<RssFeedsResponse>({
    feeds: [],
    total_unread: 0,
  });
  const [rssAnswered, setRssAnswered] = useState(false);
  const gate = useLatestGate();

  const refreshRssFeeds = useCallback(() => {
    const current = gate.take();
    firstRead('rss_summary', () => api<RssFeedsResponse>('/rss/feeds'))
      .then((value) => {
        if (!current()) return;
        setRssSummary({
          ...value,
          feeds: value.feeds || [],
          total_unread: value.total_unread || 0,
        });
      })
      .catch(() => {
        // Ignore transient RSS fetch failure during startup.
      })
      .finally(() => current() && setRssAnswered(true));
  }, [gate]);

  useEffect(() => {
    refreshRssFeeds();
    window.addEventListener(RSS_CHANGED_EVENT, refreshRssFeeds);
    return () => window.removeEventListener(RSS_CHANGED_EVENT, refreshRssFeeds);
  }, [refreshRssFeeds]);

  return { rssSummary, rssAnswered, refreshRssFeeds };
}

/** Which rows are unfolded, and the parsed assets and attachments each unfolded row shows. */
export function usePaperAssets(paperIds: ReadonlySet<string>) {
  const [expandedItems, setExpandedItems] = useState<Set<string>>(() => new Set());
  const [assetsByPaper, setAssetsByPaper] = useState<Record<string, PaperAssetsTree>>({});
  const [loadingAssets, setLoadingAssets] = useState<Set<string>>(() => new Set());
  const validPaperIdsRef = useRef(paperIds);
  validPaperIdsRef.current = paperIds;
  const gate = useLatestGate();

  const fetchAssetsTree = useCallback(
    (paperId: string) => {
      const current = gate.take(paperId); // one paper's reads race only each other
      setLoadingAssets((prev) => new Set(prev).add(paperId));
      api<PaperAssetsTree>(`/papers/${encodeURIComponent(paperId)}/assets-tree`)
        .then((tree) => {
          if (!current() || !validPaperIdsRef.current.has(paperId)) return;
          setAssetsByPaper((prev) => ({ ...prev, [paperId]: tree }));
        })
        .catch(() => {
          // Ignore transient asset-tree fetch errors.
        })
        .finally(() => {
          if (!current()) return; // the newer read clears it
          setLoadingAssets((prev) => {
            const next = new Set(prev);
            next.delete(paperId);
            return next;
          });
        });
    },
    [gate],
  );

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

  /** Unfold a row and read its assets, as after attaching a document to it. */
  const expandItem = useCallback(
    (paperId: string) => {
      setExpandedItems((prev) => new Set(prev).add(paperId));
      fetchAssetsTree(paperId);
    },
    [fetchAssetsTree],
  );

  /** Forget every tree, as after a deletion; trees still on their way predate it and are dropped. */
  const clearAssets = useCallback(() => {
    gate.reset();
    setAssetsByPaper({});
    setLoadingAssets(new Set());
  }, [gate]);

  return {
    expandedItems,
    assetsByPaper,
    loadingAssets,
    fetchAssetsTree,
    toggleExpandItem,
    expandItem,
    clearAssets,
  };
}
