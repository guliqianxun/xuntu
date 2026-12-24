import { api } from '../app/api.ts';
import type { PageAnchor } from './continuous-pdf-state';

/**
 * Where the reader left off: a page of a PDF, or a block of a flowing document (EPUB, web page,
 * Markdown…), and how far into it. The library's database is the record; this browser's storage
 * is a copy, so a document opens in place without waiting for it. The later of the two wins.
 */

export type ReadingIdentity = {
  paperId: string;
  sourceSha256: string;
  pageCount: number;
  /** A flowing document: its places are blocks, on its one page. */
  blocks?: boolean;
};
export type ReadingProgress = {
  schema: typeof SCHEMA;
  paper_id: string;
  source_sha256: string;
  page_count: number;
  page_index: number;
  fraction: number;
  zoom: number;
  /** When the reader was there, in epoch seconds. 0: not known, so anything in the library wins. */
  updated_at: number;
  /** The block of a flowing document; '' in a PDF. */
  block_id: string;
};
/** Where the reader is: `block` in a flowing document, whose `anchor` is then on its one page. */
export type ReadingPosition = { anchor: PageAnchor; navigationRequest: number; block?: string };
const SCHEMA = 'xuntu-reading-progress@3';
/** As the library accepts it. Snapshots number their blocks `b-0001`. */
const BLOCK_ID = /^[A-Za-z0-9_.:-]{1,120}$/;
type ProgressStorage = Pick<Storage, 'getItem' | 'setItem'>;
const fields = [
  'schema',
  'paper_id',
  'source_sha256',
  'page_count',
  'page_index',
  'fraction',
  'zoom',
  'updated_at',
  'block_id',
];
export const browserProgressStorage = (): ProgressStorage => window.localStorage;
export function readingProgressKey(identity: ReadingIdentity): string {
  return `xuntu:reading-progress:${encodeURIComponent(identity.paperId)}:${identity.sourceSha256}`;
}
export const READER_ZOOM_LEVELS = [0.6, 0.75, 0.9, 1, 1.15, 1.25, 1.5, 1.75, 2, 2.5] as const;
/** A flowing document's text sizes. */
export const WEB_ZOOM_LEVELS = [0.85, 1, 1.15, 1.3, 1.5] as const;

export function validReadingProgress(
  value: unknown,
  identity: ReadingIdentity,
): value is ReadingProgress {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const item = value as Record<string, unknown>;
  return (
    Object.keys(item).length === fields.length &&
    fields.every((key) => Object.hasOwn(item, key)) &&
    item.schema === SCHEMA &&
    item.paper_id === identity.paperId &&
    item.source_sha256 === identity.sourceSha256 &&
    item.page_count === identity.pageCount &&
    Number.isInteger(item.page_count) &&
    identity.pageCount > 0 &&
    typeof item.page_index === 'number' &&
    Number.isInteger(item.page_index) &&
    item.page_index >= 0 &&
    item.page_index < identity.pageCount &&
    typeof item.fraction === 'number' &&
    Number.isFinite(item.fraction) &&
    item.fraction >= 0 &&
    item.fraction <= 1 &&
    typeof item.zoom === 'number' &&
    (identity.blocks ? WEB_ZOOM_LEVELS : (READER_ZOOM_LEVELS as readonly number[])).includes(
      item.zoom,
    ) &&
    typeof item.updated_at === 'number' &&
    Number.isFinite(item.updated_at) &&
    item.updated_at >= 0 &&
    typeof item.block_id === 'string' &&
    (identity.blocks ? item.page_index === 0 && BLOCK_ID.test(item.block_id) : !item.block_id)
  );
}
/**
 * `@1` had no time and `@2` no block: both were PDF pages. A time still to come is from a clock
 * that was wrong, and no better than none.
 */
function withKnownTime(value: unknown): unknown {
  if (!value || typeof value !== 'object') return value;
  const item = value as { schema?: unknown; updated_at?: unknown };
  if (item.schema === 'xuntu-reading-progress@1')
    return { ...item, schema: SCHEMA, updated_at: 0, block_id: '' };
  if (item.schema === 'xuntu-reading-progress@2')
    return withKnownTime({ ...item, schema: SCHEMA, block_id: '' });
  return Number(item.updated_at) > Date.now() / 1000 ? { ...item, updated_at: 0 } : item;
}
/** The fraction of a page that laying out the same place again, in another width, can shift it by. */
const LAYOUT_SLACK = 0.005;
export function samePlace(a: ReadingProgress, b: ReadingProgress): boolean {
  const apart = a.page_index + a.fraction - b.page_index - b.fraction;
  return a.block_id === b.block_id && a.zoom === b.zoom && Math.abs(apart) <= LAYOUT_SLACK;
}
export function readReadingProgress(
  identity: ReadingIdentity,
  storage = browserProgressStorage,
): {
  progress: ReadingProgress | null;
  unavailable: boolean;
} {
  try {
    const raw = storage().getItem(readingProgressKey(identity));
    if (!raw || raw.length > 1024) return { progress: null, unavailable: false };
    let value: unknown;
    try {
      value = withKnownTime(JSON.parse(raw));
    } catch {
      return { progress: null, unavailable: false };
    }
    return { progress: validReadingProgress(value, identity) ? value : null, unavailable: false };
  } catch {
    return { progress: null, unavailable: true };
  }
}
export function progressAtPosition(
  identity: ReadingIdentity,
  position: ReadingPosition,
  gate: {
    active: boolean;
    navigationRequest: number;
    zoom: number;
  },
): ReadingProgress | null {
  if (!gate.active || position.navigationRequest !== gate.navigationRequest) return null;
  const value: ReadingProgress = {
    schema: SCHEMA,
    paper_id: identity.paperId,
    source_sha256: identity.sourceSha256,
    page_count: identity.pageCount,
    page_index: position.anchor.index,
    fraction: position.anchor.fraction,
    zoom: gate.zoom,
    updated_at: Date.now() / 1000,
    block_id: position.block ?? '',
  };
  return validReadingProgress(value, identity) ? value : null;
}
const positionPath = (identity: ReadingIdentity) =>
  `/papers/${encodeURIComponent(identity.paperId)}/reading-position`;
export async function loadLibraryProgress(
  identity: ReadingIdentity,
): Promise<ReadingProgress | null> {
  const stored = await api<Record<string, unknown> | null>(
    `${positionPath(identity)}?source_sha256=${identity.sourceSha256}`,
  );
  // A library from before blocks sends neither: its places are PDF pages.
  const { locator_kind = 'pdf_page', ...place } = stored ?? {};
  const value = {
    block_id: '',
    ...place,
    schema: SCHEMA,
    paper_id: identity.paperId,
    page_count: identity.pageCount,
  };
  const kind = identity.blocks ? 'web_block' : 'pdf_page';
  return locator_kind === kind && validReadingProgress(value, identity) ? value : null;
}
export function saveLibraryProgress(identity: ReadingIdentity, value: ReadingProgress): void {
  const { source_sha256, page_index, fraction, zoom, updated_at, block_id } = value;
  // A page goes as before blocks, so a library that does not know blocks still takes it.
  const block = block_id ? { locator_kind: 'web_block', block_id } : {};
  // `keepalive` lets the last one out of a page that is closing. One that fails is not reported:
  // this browser still has the place, and hands it over the next time the document is opened.
  void api(positionPath(identity), {
    method: 'PUT',
    body: JSON.stringify({ source_sha256, page_index, fraction, zoom, updated_at, ...block }),
    keepalive: true,
  }).catch(() => undefined);
}
export function saveBrowserProgress(
  identity: ReadingIdentity,
  value: ReadingProgress,
  storage = browserProgressStorage,
): void {
  storage().setItem(readingProgressKey(identity), JSON.stringify(value));
}
// A writer belongs to one document identity. Cleanup flushes only its last accepted sample.
export function createProgressWriter(
  identity: ReadingIdentity,
  save: (value: ReadingProgress) => void,
  delay: number,
) {
  let pending: ReadingProgress | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const flush = () => {
    clearTimeout(timer);
    timer = undefined;
    if (pending === null) return;
    save(pending);
    pending = null;
  };
  return {
    record(value: ReadingProgress) {
      if (!validReadingProgress(value, identity)) return;
      pending = value;
      timer ??= setTimeout(flush, delay);
    },
    flush,
  };
}
