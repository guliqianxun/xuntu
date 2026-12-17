import { api } from '../app/api.ts';
import type { PageAnchor } from './continuous-pdf-state';

/**
 * Where the reader left off in a PDF. The library's database is the record; this browser's storage
 * is a copy, so a document opens in place without waiting for it. The later of the two wins.
 */

export type ReadingIdentity = { paperId: string; sourceSha256: string; pageCount: number };
export type ReadingProgress = {
  schema: 'xuntu-reading-progress@2';
  paper_id: string;
  source_sha256: string;
  page_count: number;
  page_index: number;
  fraction: number;
  zoom: number;
  /** When the reader was there, in epoch seconds. 0: not known, so anything in the library wins. */
  updated_at: number;
};
export type ReadingPosition = { anchor: PageAnchor; navigationRequest: number };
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
];
export const browserProgressStorage = (): ProgressStorage => window.localStorage;
export function readingProgressKey(identity: ReadingIdentity): string {
  return `xuntu:reading-progress:${encodeURIComponent(identity.paperId)}:${identity.sourceSha256}`;
}
export const READER_ZOOM_LEVELS = [0.6, 0.75, 0.9, 1, 1.15, 1.25, 1.5, 1.75, 2, 2.5] as const;

export function validReadingProgress(
  value: unknown,
  identity: ReadingIdentity,
): value is ReadingProgress {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const item = value as Record<string, unknown>;
  return (
    Object.keys(item).length === fields.length &&
    fields.every((key) => Object.hasOwn(item, key)) &&
    item.schema === 'xuntu-reading-progress@2' &&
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
    (READER_ZOOM_LEVELS as readonly number[]).includes(item.zoom) &&
    typeof item.updated_at === 'number' &&
    Number.isFinite(item.updated_at) &&
    item.updated_at >= 0
  );
}
/** `@1` had no time. A time still to come is from a clock that was wrong, and no better than none. */
function withKnownTime(value: unknown): unknown {
  if (!value || typeof value !== 'object') return value;
  const item = value as { schema?: unknown; updated_at?: unknown };
  if (item.schema === 'xuntu-reading-progress@1')
    return { ...item, schema: 'xuntu-reading-progress@2', updated_at: 0 };
  return Number(item.updated_at) > Date.now() / 1000 ? { ...item, updated_at: 0 } : item;
}
/** The fraction of a page that laying out the same place again, in another width, can shift it by. */
const LAYOUT_SLACK = 0.005;
export function samePlace(a: ReadingProgress, b: ReadingProgress): boolean {
  const apart = a.page_index + a.fraction - b.page_index - b.fraction;
  return a.zoom === b.zoom && Math.abs(apart) <= LAYOUT_SLACK;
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
    schema: 'xuntu-reading-progress@2',
    paper_id: identity.paperId,
    source_sha256: identity.sourceSha256,
    page_count: identity.pageCount,
    page_index: position.anchor.index,
    fraction: position.anchor.fraction,
    zoom: gate.zoom,
    updated_at: Date.now() / 1000,
  };
  return validReadingProgress(value, identity) ? value : null;
}
const positionPath = (identity: ReadingIdentity) =>
  `/papers/${encodeURIComponent(identity.paperId)}/reading-position`;
export async function loadLibraryProgress(
  identity: ReadingIdentity,
): Promise<ReadingProgress | null> {
  const stored = await api<object | null>(
    `${positionPath(identity)}?source_sha256=${identity.sourceSha256}`,
  );
  const value = {
    ...stored,
    schema: 'xuntu-reading-progress@2',
    paper_id: identity.paperId,
    page_count: identity.pageCount,
  };
  return validReadingProgress(value, identity) ? value : null;
}
export function saveLibraryProgress(identity: ReadingIdentity, value: ReadingProgress): void {
  const { source_sha256, page_index, fraction, zoom, updated_at } = value;
  // `keepalive` lets the last one out of a page that is closing. One that fails is not reported:
  // this browser still has the place, and hands it over the next time the document is opened.
  void api(positionPath(identity), {
    method: 'PUT',
    body: JSON.stringify({ source_sha256, page_index, fraction, zoom, updated_at }),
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
// A writer belongs to one PDF identity. Cleanup flushes only its last accepted sample.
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
