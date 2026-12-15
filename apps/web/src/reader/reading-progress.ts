import type { PageAnchor } from './continuous-pdf-state';

export type ReadingIdentity = { paperId: string; sourceSha256: string; pageCount: number };
export type ReadingProgress = {
  schema: 'xuntu-reading-progress@1';
  paper_id: string;
  source_sha256: string;
  page_count: number;
  page_index: number;
  fraction: number;
  zoom: number;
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
    item.schema === 'xuntu-reading-progress@1' &&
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
    (READER_ZOOM_LEVELS as readonly number[]).includes(item.zoom)
  );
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
      value = JSON.parse(raw);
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
    schema: 'xuntu-reading-progress@1',
    paper_id: identity.paperId,
    source_sha256: identity.sourceSha256,
    page_count: identity.pageCount,
    page_index: position.anchor.index,
    fraction: position.anchor.fraction,
    zoom: gate.zoom,
  };
  return validReadingProgress(value, identity) ? value : null;
}
// A writer belongs to one PDF identity. Cleanup flushes only its last accepted sample.
export function createProgressWriter(
  identity: ReadingIdentity,
  onUnavailable: () => void,
  storage = browserProgressStorage,
  delay = 200,
) {
  let pending: string | null = null;
  let written: string | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const flush = () => {
    clearTimeout(timer);
    timer = undefined;
    if (pending === null || pending === written) return;
    try {
      storage().setItem(readingProgressKey(identity), pending);
      written = pending;
    } catch {
      onUnavailable();
    }
  };
  return {
    record(value: ReadingProgress) {
      if (!validReadingProgress(value, identity)) return;
      pending = JSON.stringify(value);
      if (timer === undefined && pending !== written) timer = setTimeout(flush, delay);
    },
    flush,
  };
}
