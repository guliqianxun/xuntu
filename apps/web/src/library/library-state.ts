import {
  collectionOptions,
  type Collection,
  type FormatPluginInfo,
  type Organization,
} from '../app/library-contract.ts';
import type { CritiqueSummary } from '../critique/critique.ts';
import type { FieldDefinition, FieldValueState } from './custom-fields.ts';

// The shared shapes live with the app shell, which may not import the library.
export {
  DATA_MIGRATION_EVENT,
  FORMAT_PLUGINS_EVENT,
  collectionOptions,
  collectionPaperIds,
} from '../app/library-contract.ts';
export type {
  Collection,
  CollectionOption,
  FormatPluginInfo,
  Organization,
} from '../app/library-contract.ts';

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
  /** Group-by-journal key from the server: spellings and aliases folded ('' = no venue). */
  venue_key?: string;
  /** The journal's display name: its alias's canonical name, else the venue as written. */
  venue_label?: string;
  /** The venue as written, HTML entities decoded and spaces collapsed (no alias): for rows. */
  venue_text?: string;
  doi?: string | null;
  arxiv_id?: string | null;
  citation_key?: string | null;
  abstract?: string | null;
  /** Compat copy of the system 「文献标签」 field; `custom_fields.tags` is the source. */
  tags?: string[];
  /** Field key → value and where it came from (manual / rule); unset fields are absent. */
  custom_fields?: Record<string, FieldValueState>;
  issn?: string[];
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
  'recent_read' | 'created_desc' | 'year_desc' | 'year_asc' | 'title_asc' | `field:${string}`;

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

export function numericYear(year: string | number | null | undefined): number | null {
  if (typeof year === 'number' && Number.isFinite(year)) return year;
  if (typeof year === 'string') {
    const match = /\b(1\d{3}|2\d{3})\b/.exec(year.trim());
    if (match) return Number.parseInt(match[1], 10);
  }
  return null;
}

/** Ascending sort rank for `field:<key>`: single_select by option order, number descending. */
function fieldRank(field: FieldDefinition | undefined) {
  if (field?.value_type === 'number') {
    return (paper: LibraryPaper) => {
      const value = paper.custom_fields?.[field.key]?.value;
      return typeof value === 'number' && Number.isFinite(value) ? -value : null;
    };
  }
  if (field?.value_type === 'single_select') {
    const options = [...field.options].sort((a, b) => a.order - b.order);
    const rank = new Map(options.map((option, index) => [option.key, index]));
    return (paper: LibraryPaper) => {
      const value = paper.custom_fields?.[field.key]?.value;
      // A value whose option was removed sorts after the known ones.
      return typeof value === 'string' && value ? (rank.get(value) ?? rank.size) : null;
    };
  }
  return null;
}

export function sortLibraryPapers(
  papers: LibraryPaper[],
  sortBy: LibrarySortMode,
  childrenByParent?: Map<string, LibraryPaper[]>,
  fields: readonly FieldDefinition[] = [],
): LibraryPaper[] {
  const rankOf = sortBy.startsWith('field:')
    ? fieldRank(fields.find((field) => `field:${field.key}` === sortBy))
    : null;
  const ranks = rankOf && new Map(papers.map((paper) => [paper.id, rankOf(paper)]));
  const items = [...papers];
  items.sort((a, b) => {
    if (ranks) {
      const ar = ranks.get(a.id) ?? null;
      const br = ranks.get(b.id) ?? null;
      if ((ar === null) !== (br === null)) return ar === null ? 1 : -1;
      if (ar !== null && br !== null && ar !== br) return ar - br;
    } else if (sortBy === 'recent_read') {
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

/**
 * A row's checkbox click. The anchor is read here, not in the updater: React may run the updater
 * only after `anchorRef` has moved on to the clicked row, which made every Shift range one row.
 */
export function toggleRowSelection(
  anchorRef: { current: string | null },
  setSelected: (update: (current: Set<string>) => Set<string>) => void,
  orderedIds: readonly string[],
  targetId: string,
  shiftKey: boolean,
): void {
  const anchorId = anchorRef.current;
  setSelected((current) => applySelectionToggle(orderedIds, current, anchorId, targetId, shiftKey));
  anchorRef.current = targetId;
}
