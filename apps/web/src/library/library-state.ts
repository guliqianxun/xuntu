import type { CritiqueSummary } from '../critique/critique.ts';

export type ParseProgress = {
  phase?: string;
  backend?: string;
  done?: number;
  total?: number;
  chunk?: number;
  total_chunks?: number;
  resumed?: number;
  detail?: string;
  queue_position?: number;
  elapsed_s?: number;
  timeout_s?: number | null;
};

export type FormatPluginInfo = {
  id: string;
  name: string;
  badge: string;
  description: string;
  extensions: string[];
  mime_types?: string[];
  default_enabled?: boolean;
  is_binary?: boolean;
  supports_paste?: boolean;
  paste_placeholder?: string;
  enabled: boolean;
};

export const FORMAT_PLUGINS_EVENT = 'xuntu:format-plugins-changed';
export const DATA_MIGRATION_EVENT = 'xuntu:data-migrated';

export type CompanionHtmlInfo = {
  status: 'queued' | 'fetching' | 'ready' | 'unavailable' | 'failed';
  url?: string;
  sha256?: string | null;
  title?: string;
  block_count?: number;
  figure_count?: number;
  table_count?: number;
  equation_count?: number;
  fetched_at?: number | null;
  error?: string | null;
  job_id?: string | null;
};

export type LibraryPaper = {
  id: string;
  /** The user's verdict and problem count; null when the paper has neither. */
  critique?: CritiqueSummary | null;
  media_kind?: 'pdf' | 'web';
  readable?: boolean;
  pdf_detached?: boolean;
  companion_html?: CompanionHtmlInfo | null;
  source_format?: string;
  parent_paper_id?: string | null;
  origin_url?: string;
  block_count?: number;
  source_count?: number;
  title: string;
  filename: string;
  year: string | null;
  author?: string | null;
  authors?: string[];
  venue?: string | null;
  doi?: string | null;
  arxiv_id?: string | null;
  citation_key?: string | null;
  abstract?: string | null;
  tags?: string[];
  state: string;
  page_count: number;
  sha256: string;
  created_at?: number;
  updated_at?: number;
  last_opened_at?: number | null;
  error?: string | null;
  parse_uncertain?: boolean;
  parse_service_url?: string;
  parser_provider?: string | null;
  parse_progress?: ParseProgress | null;
  parse_provenance?: {
    archive_sha256?: string;
    artifact_sha256?: string;
    structure_sha256?: string;
    protocol?: string;
    provider?: string;
    backend?: string;
    service_url?: string;
  } | null;
};

export type PaperAssetItem = {
  id: string;
  kind: 'figure' | 'table' | 'equation';
  label: string;
  title: string;
  location: string;
};

export type SinglePaperAssets = {
  paper_id: string;
  media_kind: string;
  has_canonical_parse: boolean;
  parser_provider?: string | null;
  counts: {
    figures: number;
    tables: number;
    equations: number;
    highlights: number;
    ink_strokes: number;
  };
  materials: PaperAssetItem[];
  total_materials: number;
};

export type PaperAssetsTree = {
  paper_id: string;
  primary: SinglePaperAssets;
  attachments: {
    paper: LibraryPaper;
    assets: SinglePaperAssets;
  }[];
};

export function groupPapersByParent(papers: LibraryPaper[]): {
  parents: LibraryPaper[];
  childrenByParent: Map<string, LibraryPaper[]>;
} {
  const byId = new Map(papers.map((paper) => [paper.id, paper]));
  const childrenByParent = new Map<string, LibraryPaper[]>();
  const parents: LibraryPaper[] = [];
  for (const paper of papers) {
    const pid = paper.parent_paper_id || null;
    if (pid && pid !== paper.id && byId.has(pid)) {
      const list = childrenByParent.get(pid) || [];
      list.push(paper);
      childrenByParent.set(pid, list);
    } else {
      parents.push(paper);
    }
  }
  return { parents, childrenByParent };
}

const FALLBACK_FORMAT_BADGES: Record<string, string> = {
  markdown: 'MD',
  latex: 'TEX',
  html: 'HTML',
  epub: 'EPUB',
  docx: 'DOCX',
};

export function formatBadgeInfo(
  paper: {
    media_kind?: string;
    source_format?: string;
    filename?: string;
  },
  plugins?: FormatPluginInfo[],
): { label: string; className: string } {
  if (paper.media_kind !== 'web') {
    return { label: 'PDF', className: '' };
  }
  const fmt = (paper.source_format || '').toLowerCase();
  const lowerName = (paper.filename || '').toLowerCase();
  const matched = plugins?.find(
    (plugin) =>
      (fmt && plugin.id.toLowerCase() === fmt) ||
      plugin.extensions.some((ext) => lowerName.endsWith(ext.toLowerCase())),
  );
  if (matched) {
    return { label: matched.badge, className: `is-web is-format-${matched.id}` };
  }
  if (fmt) {
    const label = FALLBACK_FORMAT_BADGES[fmt] || fmt.toUpperCase().slice(0, 4);
    return { label, className: `is-web is-format-${fmt}` };
  }
  return { label: 'WEB', className: 'is-web' };
}

export type Collection = {
  id: string;
  name: string;
  parent_id: string | null;
  source: 'local' | 'zotero';
  source_id: string | null;
};
export type Organization = {
  version: number;
  collections: Collection[];
  memberships: { paper_id: string; collection_id: string }[];
};
export type CollectionOption = Collection & { depth: number; path: string; ancestors: string[] };

export function collectionOptions(collections: Collection[]): CollectionOption[] {
  const children = new Map<string | null, Collection[]>();
  for (const collection of collections) {
    const siblings = children.get(collection.parent_id) || [];
    siblings.push(collection);
    children.set(collection.parent_id, siblings);
  }
  for (const siblings of children.values()) {
    siblings.sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
  }
  const result: CollectionOption[] = [];
  const seen = new Set<string>();
  const visit = (parent: string | null, ancestors: string[], path: string) => {
    for (const collection of children.get(parent) || []) {
      if (seen.has(collection.id)) continue;
      seen.add(collection.id);
      const fullPath = path ? `${path} / ${collection.name}` : collection.name;
      result.push({ ...collection, depth: ancestors.length, path: fullPath, ancestors });
      visit(collection.id, [...ancestors, collection.id], fullPath);
    }
  };
  visit(null, [], '');
  return result;
}

export function descendantIds(collections: Collection[], id: string): Set<string> {
  return new Set(
    collectionOptions(collections)
      .filter((item) => item.id === id || item.ancestors.includes(id))
      .map((item) => item.id),
  );
}

export function papersInCollection(organization: Organization, id: string): Set<string> {
  const ids = descendantIds(organization.collections, id);
  return new Set(
    organization.memberships
      .filter((item) => ids.has(item.collection_id))
      .map((item) => item.paper_id),
  );
}

export function collectionPaperIds(organization: Organization): Map<string, Set<string>> {
  const options = new Map(
    collectionOptions(organization.collections).map((item) => [item.id, item]),
  );
  const result = new Map(organization.collections.map((item) => [item.id, new Set<string>()]));
  for (const membership of organization.memberships) {
    const collection = options.get(membership.collection_id);
    if (!collection) continue;
    for (const id of [...collection.ancestors, collection.id]) {
      result.get(id)?.add(membership.paper_id);
    }
  }
  return result;
}

export function isIncompleteMetadata(paper: {
  media_kind?: string;
  author?: string | null;
  authors?: string[];
  year?: string | null;
  doi?: string | null;
  arxiv_id?: string | null;
}): boolean {
  const hasAuthor = Boolean(
    (paper.author || '').trim() || (paper.authors || []).some((author) => Boolean(author.trim())),
  );
  const hasYear = Boolean((paper.year || '').trim());
  if (paper.media_kind === 'web') {
    return !(hasAuthor && hasYear);
  }
  const hasIdent = Boolean((paper.doi || '').trim() || (paper.arxiv_id || '').trim());
  return !(hasAuthor && hasYear && hasIdent);
}

export type LibrarySortMode =
  'recent_read' | 'created_desc' | 'year_desc' | 'year_asc' | 'title_asc';

let cachedOrganization: Organization | null = null;

export function getCachedOrganization(): Organization | null {
  return cachedOrganization;
}

export function setCachedOrganization(org: Organization | null): void {
  cachedOrganization = org;
}

export function familyLastOpenedAt(
  paper: LibraryPaper,
  childrenByParent?: Map<string, LibraryPaper[]>,
): number {
  let latest = Number(paper.last_opened_at || 0);
  if (childrenByParent) {
    for (const child of childrenByParent.get(paper.id) || []) {
      const childTs = Number(child.last_opened_at || 0);
      if (childTs > latest) latest = childTs;
    }
  }
  return Number.isFinite(latest) ? latest : 0;
}

function numericYear(year: string | number | null | undefined): number | null {
  if (typeof year === 'number' && Number.isFinite(year)) return year;
  if (typeof year === 'string') {
    const match = /\b(1\d{3}|2\d{3})\b/.exec(year.trim());
    if (match) return Number.parseInt(match[1], 10);
  }
  return null;
}

export function sortLibraryPapers(
  papers: LibraryPaper[],
  sortBy: LibrarySortMode,
  childrenByParent?: Map<string, LibraryPaper[]>,
): LibraryPaper[] {
  const items = [...papers];
  items.sort((a, b) => {
    if (sortBy === 'recent_read') {
      const aOpened = familyLastOpenedAt(a, childrenByParent);
      const bOpened = familyLastOpenedAt(b, childrenByParent);
      if (aOpened > 0 !== bOpened > 0) return aOpened > 0 ? -1 : 1;
      if (aOpened !== bOpened) return bOpened - aOpened;
    } else if (sortBy === 'year_desc' || sortBy === 'year_asc') {
      const ay = numericYear(a.year);
      const by = numericYear(b.year);
      if (ay !== null && by !== null && ay !== by) {
        return sortBy === 'year_desc' ? by - ay : ay - by;
      }
      if ((ay !== null) !== (by !== null)) return ay !== null ? -1 : 1;
    } else if (sortBy === 'title_asc') {
      const titleCmp = a.title.localeCompare(b.title);
      if (titleCmp !== 0) return titleCmp;
    }
    const createdDiff = Number(b.created_at || 0) - Number(a.created_at || 0);
    if (createdDiff !== 0) return createdDiff;
    return a.title.localeCompare(b.title);
  });
  return items;
}

export function formatRelativeReadTime(
  timestampSeconds: number | null | undefined,
  nowMs = Date.now(),
): string | null {
  if (!timestampSeconds || !Number.isFinite(timestampSeconds) || timestampSeconds <= 0) {
    return null;
  }
  const diffSeconds = Math.max(0, Math.floor(nowMs / 1000 - timestampSeconds));
  if (diffSeconds < 60) return '刚刚读过';
  if (diffSeconds < 3600) return `${Math.floor(diffSeconds / 60)} 分钟前读过`;
  if (diffSeconds < 86400) return `${Math.floor(diffSeconds / 3600)} 小时前读过`;
  if (diffSeconds < 7 * 86400) return `${Math.floor(diffSeconds / 86400)} 天前读过`;
  return `${new Date(timestampSeconds * 1000).toISOString().slice(0, 10)} 读过`;
}

export function localMemberships(organization: Organization, paperId: string): string[] {
  const local = new Set(
    organization.collections.filter((item) => item.source === 'local').map((item) => item.id),
  );
  return organization.memberships
    .filter((item) => item.paper_id === paperId && local.has(item.collection_id))
    .map((item) => item.collection_id);
}

/** Given a problem grade, or with problems marked: the library's 「问题文献」 view. */
export function hasCritique(paper: LibraryPaper): boolean {
  return Boolean(paper.critique?.grade?.negative || paper.critique?.problem_count);
}

export const XUNTU_PAPER_DRAG_MIME = 'application/x-xuntu-paper-ids';

/** Dragging a checked row carries the whole selection; dragging an unchecked row carries only itself. */
export function resolveDraggedPaperIds(
  draggedId: string,
  selectedIds: ReadonlySet<string>,
): string[] {
  if (selectedIds.has(draggedId) && selectedIds.size > 0) {
    return [...selectedIds];
  }
  return [draggedId];
}

export function parseDraggedPaperIds(raw: string): string[] {
  if (!raw) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const ids: string[] = [];
    for (const item of parsed) {
      if (typeof item === 'string' && item.trim() && !seen.has(item)) {
        seen.add(item);
        ids.push(item);
      }
    }
    return ids;
  } catch {
    return [];
  }
}

/** Toggle a paper checkbox, or select the contiguous visible slice on Shift+Click. */
export function applySelectionToggle(
  orderedIds: readonly string[],
  current: ReadonlySet<string>,
  anchorId: string | null,
  targetId: string,
  shiftKey: boolean,
): Set<string> {
  const next = new Set(current);
  if (shiftKey && anchorId) {
    const startIdx = orderedIds.indexOf(anchorId);
    const endIdx = orderedIds.indexOf(targetId);
    if (startIdx >= 0 && endIdx >= 0) {
      const lo = Math.min(startIdx, endIdx);
      const hi = Math.max(startIdx, endIdx);
      for (let idx = lo; idx <= hi; idx += 1) {
        next.add(orderedIds[idx]);
      }
      return next;
    }
  }
  if (next.has(targetId)) next.delete(targetId);
  else next.add(targetId);
  return next;
}
