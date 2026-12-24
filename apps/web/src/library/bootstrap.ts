/**
 * The library home's first state in one read (`GET /api/bootstrap`, #50), and the document list a
 * page last showed, kept so the next cold open draws it at once and then reads it again.
 */
import { apiRaw } from '../app/api.ts';
import { localizeResponse } from '../app/i18n.ts';
import type { CustomFieldSchema } from './custom-fields.ts';
import type { LibraryPaper, Organization } from './library-state.ts';
import type { RssFeedsResponse } from './rss-types.ts';

export type Bootstrap = {
  /** Random per library (data directory); the page names it too, in `<meta name="xuntu-instance">`. */
  instance_id: string;
  papers: LibraryPaper[];
  organization: Organization;
  custom_fields: CustomFieldSchema;
  rss_summary: RssFeedsResponse;
  /** The global macros only: a paper's own come with that paper. */
  latex_macros: Record<string, string>;
};
type Part = Exclude<keyof Bootstrap, 'instance_id'>;

let shared: Promise<Bootstrap> | null = null;
let landed = false;
let instance = '';
const taken = new Set<Part>();

/**
 * The first read of `part` while the page opens is a share of one `/api/bootstrap`. A second read
 * of it, or a first one after that answer landed (stale by then), goes to `own`, the part's own
 * endpoint; so does every read when the bootstrap fails.
 */
export function firstRead<K extends Part>(
  part: K,
  own: () => Promise<Bootstrap[K]>,
): Promise<Bootstrap[K]> {
  if (landed || taken.has(part)) return own();
  taken.add(part);
  shared ??= apiRaw<Bootstrap>('/bootstrap').then(
    (all) => {
      landed = true;
      instance = all.instance_id;
      return all;
    },
    (failure: unknown) => {
      landed = true;
      throw failure;
    },
  );
  // Field labels are user data, read raw (custom-fields.ts); the rest is read as `api` would.
  return shared.then(
    (all) => (part === 'custom_fields' ? all[part] : localizeResponse(all[part])),
    own,
  );
}

const SNAPSHOT_KEY = 'xuntu:library-snapshot@1';
/** Characters. A larger list is not kept: that library opens as before, without crowding storage. */
export const SNAPSHOT_LIMIT = 1_500_000;

/** The library that served this page, from its head; '' when unknown (the Vite dev server). */
const servedBy = () =>
  document.querySelector<HTMLMetaElement>('meta[name="xuntu-instance"]')?.content ?? '';

/** The list this library's last page showed, or null. Another library's list is dropped unseen. */
export function savedPapers(served?: string, storage?: Storage): LibraryPaper[] | null {
  try {
    const library = served ?? servedBy();
    const store = storage ?? localStorage;
    const saved = JSON.parse(store.getItem(SNAPSHOT_KEY) ?? 'null');
    if (library && saved?.instance === library && Array.isArray(saved.papers)) return saved.papers;
    store.removeItem(SNAPSHOT_KEY);
  } catch {
    // No storage, or an unreadable entry: open without it; the next keep replaces it.
  }
  return null;
}

/**
 * Keeps the list, without abstracts, for the next cold open of its library: the one the bootstrap
 * named, else the one that served the page (a read from a paper's own endpoint).
 */
export function keepPapers(papers: LibraryPaper[], storage?: Storage): void {
  let store: Storage | undefined;
  try {
    store = storage ?? localStorage;
    const library = instance || servedBy();
    if (!library) throw new Error('which library is unknown');
    const light = papers.map((paper) => ({ ...paper, abstract: undefined })); // JSON drops it
    const text = JSON.stringify({ instance: library, papers: light });
    if (text.length > SNAPSHOT_LIMIT) throw new RangeError('too large to keep');
    store.setItem(SNAPSHOT_KEY, text);
  } catch {
    // Unknown library, too large, or no room: an older list, never brought up to date, would mislead.
    try {
      store?.removeItem(SNAPSHOT_KEY);
    } catch {
      // A store that refuses even that keeps what it has; the list on screen is not affected.
    }
  }
}
