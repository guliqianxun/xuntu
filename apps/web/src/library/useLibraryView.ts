import { useEffect, useMemo, useRef, useState } from 'react';
import {
  APP_PREFERENCES_EVENT,
  loadAppPreferences,
  type AppPreferences,
} from '../app/app-preferences';
import type { LibraryHealthFilter } from './AnalyticsCenterDialog';
import {
  collectionOptions,
  collectionPaperIds,
  familyLastOpenedAt,
  groupPapersByParent,
  hasCritique,
  isIncompleteMetadata,
  sortLibraryPapers,
  type LibraryPaper,
  type LibrarySortMode,
  type Organization,
} from './library-state';
import {
  flattenGroups,
  groupPapers,
  groupableDimensions,
  isFilterable,
  loadFieldsView,
  matchesFieldFilters,
  paperFieldSearchText,
  saveFieldsView,
  type CustomFieldSchema,
  type FieldDefinition,
  type PaperGroup,
} from './custom-fields';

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
    // A field sort is checked against the schema once that loads.
    if (raw && (VALID_SORT_MODES.has(raw) || raw.startsWith('field:'))) return raw;
  } catch {
    // Ignore storage access errors
  }
  return 'recent_read';
}

/**
 * The library list's view: the collection, search, sort, field filters and grouping, kept across
 * the reader and a reload; and the rows that view shows.
 */
export function useLibraryView({
  papers,
  organization,
  fields,
  fieldSchema,
  verdictGrades,
  healthFilter,
  showZoteroSidebar,
  externalQuery,
  onClearExternalQuery,
}: {
  papers: LibraryPaper[];
  organization: Organization | null;
  fields: FieldDefinition[];
  fieldSchema: CustomFieldSchema | null;
  verdictGrades: Parameters<typeof groupPapers>[3];
  healthFilter: LibraryHealthFilter | null;
  showZoteroSidebar?: boolean;
  externalQuery: string | null;
  onClearExternalQuery?: () => void;
}) {
  const initialSession = useRef(loadLibrarySessionState());
  const [query, setQuery] = useState(initialSession.current.query);
  const [selected, setSelected] = useState(initialSession.current.selected);
  const [sortBy, setSortBy] = useState<LibrarySortMode>(loadLibrarySortMode);
  const [prefShowZoteroSidebar, setPrefShowZoteroSidebar] = useState(
    () => loadAppPreferences().showZoteroSidebar,
  );
  const effectiveShowZoteroSidebar = showZoteroSidebar ?? prefShowZoteroSidebar;
  const [zoteroExpanded, setZoteroExpanded] = useState(initialSession.current.zoteroExpanded);
  const lastPaperSelectionRef = useRef<string>(
    initialSession.current.selected === 'rss' ? 'all' : initialSession.current.selected,
  );
  const [fieldsView, setFieldsView] = useState(loadFieldsView);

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

  useEffect(() => saveFieldsView(fieldsView), [fieldsView]);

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

  // A stored group-by or sort may name a field deleted since; the stored view keeps it anyway.
  const groupBy = groupableDimensions(fields).some((item) => item.id === fieldsView.groupBy)
    ? fieldsView.groupBy
    : null;
  const groupFieldKey = groupBy?.startsWith('field:') ? groupBy.slice('field:'.length) : undefined;
  const sortableFields = fields.filter(
    (field) => field.sortable && !field.archived && field.display_mode !== 'hidden',
  );
  const sortMode =
    fieldSchema &&
    sortBy.startsWith('field:') &&
    !sortableFields.some((field) => `field:${field.key}` === sortBy)
      ? 'recent_read'
      : sortBy;
  const activeFieldFilters = fields.filter(
    (field) => isFilterable(field) && fieldsView.filters[field.key]?.length,
  );
  const clearFieldFilter = (key: string) =>
    setFieldsView((view) => {
      const filters = { ...view.filters };
      delete filters[key];
      return { ...view, filters };
    });

  const loweredQuery = query.toLocaleLowerCase();
  // The current scope (collection, health check, search): what the 筛选 ▾ counts describe.
  const scopedPapers = topLevelPapers.filter((paper) => {
    const family = [paper, ...(childrenByParent.get(paper.id) || [])];
    const matchesQuery =
      !loweredQuery ||
      family.some((item) =>
        `${item.title} ${item.filename} ${item.author || ''} ${item.venue_text ?? item.venue ?? ''} ${item.doi || ''} ${item.citation_key || ''} ${paperFieldSearchText(item, fields)}`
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
  const matched = scopedPapers.filter((paper) =>
    matchesFieldFilters(paper, fieldsView.filters, fields),
  );
  const filtered = useMemo(
    () =>
      sortLibraryPapers(
        matched,
        activeSelection === 'recent' ? 'recent_read' : sortMode,
        childrenByParent,
        fields,
      ),
    [matched, activeSelection, sortMode, childrenByParent, fields],
  );
  const paperGroups = useMemo(
    () => (groupBy ? groupPapers(filtered, groupBy, fields, verdictGrades) : null),
    [filtered, groupBy, fields, verdictGrades],
  );
  // Collapsed headers are remembered per group-by, so they survive the reader and a reload.
  const collapsedKeys = (groupBy && fieldsView.collapsed[groupBy]) || [];
  const toggleGroup = (key: string) =>
    setFieldsView((view) => {
      if (!groupBy) return view;
      const keys = view.collapsed[groupBy] ?? [];
      const next = keys.includes(key) ? keys.filter((item) => item !== key) : [...keys, key];
      return { ...view, collapsed: { ...view.collapsed, [groupBy]: next } };
    });
  // Group headers interleaved with the rows of open groups; attachments stay inside their row.
  const listItems: (PaperGroup | LibraryPaper)[] = paperGroups
    ? flattenGroups(paperGroups, (group) => collapsedKeys.includes(group.key))
    : filtered;

  const counts = new Map(
    collections.map((item) => [item.id, idsByCollection.get(item.id)?.size || 0]),
  );

  return {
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
  };
}
