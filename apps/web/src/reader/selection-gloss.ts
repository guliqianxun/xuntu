/** 译 / 查 for the live selection. Shared by the PDF and web readers; no React, no DOM. */

import { loadPreferences } from '../app/app-preferences.ts';
import { serverText } from '../app/i18n.ts';
import type { ReadingPlace } from './reading-place';

export type GlossTerm = { term: string; sense: string; is_name: boolean };
export type SelectionTranslation = { translation: string; terms: GlossTerm[] };

/** A passage of original text: `page` for a PDF, `block_id` for a web snapshot. */
type HitPlace = { page: number | null; block_id: string | null };
export type LookupHit = HitPlace & { snippet: string };
/** Show a hit: in this document, or in the one `paperId` names. */
export type ShowHit = (hit: HitPlace, paperId?: string) => void;
/** What the reader can be asked to show for a hit; nothing when the index knows no place. */
export const placeOfHit = (hit: HitPlace): ReadingPlace | undefined =>
  hit.page ? { page: hit.page, fraction: 0 } : hit.block_id ? { block: hit.block_id } : undefined;
export type LookupResult = {
  term: string;
  /** False: this document's text is not indexed yet (an unparsed PDF), so `here` is empty. */
  here_indexed: boolean;
  here_count: number;
  here: LookupHit[];
  library: { paper_id: string; title: string; count: number; hits: LookupHit[] }[];
  kept: {
    paper_id: string;
    title: string;
    highlight_id: string;
    quote: string;
    comment: string;
    page: number | null;
    block_id: string | null;
    here: boolean;
  }[];
};

export type Pending<T> =
  { status: 'loading' } | { status: 'error'; message: string } | { status: 'done'; result: T };

/**
 * Everything asked about one selection. `anchor` is whatever the reader needs to put a highlight
 * back on it. 查 may be about the whole selection or about one word inside it (`lookup.term`).
 */
export type Gloss<Anchor> = {
  quote: string;
  anchor: Anchor;
  translation?: Pending<SelectionTranslation>;
  lookup?: Pending<LookupResult> & { term: string };
};

type GlossFetch = (input: string, init?: RequestInit) => Promise<Response>;
type SetGloss<Anchor> = (update: (current: Gloss<Anchor> | null) => Gloss<Anchor> | null) => void;

async function post<T>(url: string, payload: unknown, failure: string, fetcher: GlossFetch) {
  const response = await fetcher(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(payload),
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(
      typeof body?.detail === 'string'
        ? serverText(body.detail)
        : `${failure} (${response.status})`,
    );
  }
  return body as T;
}

export async function translateSelection(
  paperId: string,
  quote: string,
  context: string,
  fetcher: GlossFetch = fetch,
): Promise<SelectionTranslation> {
  const { translateTo } = loadPreferences();
  const body = await post<SelectionTranslation>(
    `/api/papers/${encodeURIComponent(paperId)}/translate-selection`,
    {
      quote,
      context: context.slice(0, 2000),
      ...(translateTo !== 'interface' && { target: translateTo }),
    },
    '翻译失败',
    fetcher,
  );
  return { translation: String(body.translation), terms: body.terms ?? [] };
}

export function lookupSelection(
  paperId: string,
  term: string,
  fetcher: GlossFetch = fetch,
): Promise<LookupResult> {
  return post<LookupResult>(
    `/api/papers/${encodeURIComponent(paperId)}/lookup-selection`,
    { term: term.slice(0, 200) },
    '查找失败',
    fetcher,
  );
}

/** Asking again about the same selection keeps what is already there; a new selection starts over. */
function forSelection<Anchor>(
  current: Gloss<Anchor> | null,
  quote: string,
  anchor: Anchor,
): Gloss<Anchor> {
  return { ...(current?.quote === quote ? current : {}), quote, anchor };
}

/**
 * Starts a translation and reports it through `setGloss`. A result only lands while the request
 * that asked for it is still the one on screen, so a slow answer never replaces a newer selection.
 */
export function startGloss<Anchor>(
  request: { paperId: string; quote: string; context: string; anchor: Anchor },
  setGloss: SetGloss<Anchor>,
  fetcher: GlossFetch = fetch,
): Promise<void> {
  const { paperId, quote, context, anchor } = request;
  const loading: Pending<SelectionTranslation> = { status: 'loading' };
  setGloss((current) => ({ ...forSelection(current, quote, anchor), translation: loading }));
  const settle = (translation: Pending<SelectionTranslation>) =>
    setGloss((current) =>
      current?.translation === loading ? { ...current, translation } : current,
    );
  return translateSelection(paperId, quote, context, fetcher).then(
    (result) => settle({ status: 'done', result }),
    (error: Error) => settle({ status: 'error', message: error.message }),
  );
}

/** What a reader can find in its own loaded document, in place of the server's index. */
export type HereLookup = (
  term: string,
) => Promise<Pick<LookupResult, 'here_indexed' | 'here_count' | 'here'>>;

/**
 * 查: the same guard as `startGloss`. `term` defaults to the whole selection. `here` lets the PDF
 * reader search the text it has loaded, so a document that was never parsed still answers.
 */
export function startLookup<Anchor>(
  request: { paperId: string; quote: string; anchor: Anchor; term?: string; here?: HereLookup },
  setGloss: SetGloss<Anchor>,
  fetcher: GlossFetch = fetch,
): Promise<void> {
  const { paperId, quote, anchor } = request;
  const term = request.term ?? quote;
  const loading: Gloss<Anchor>['lookup'] = { term, status: 'loading' };
  setGloss((current) => ({ ...forSelection(current, quote, anchor), lookup: loading }));
  const settle = (lookup: Pending<LookupResult>) =>
    setGloss((current) =>
      current?.lookup === loading ? { ...current, lookup: { ...lookup, term } } : current,
    );
  // The reader's own search failing (a scanned PDF, too many pages) leaves the server's answer.
  const own = request.here ? request.here(term).catch(() => null) : Promise.resolve(null);
  return Promise.all([lookupSelection(paperId, term, fetcher), own]).then(
    ([result, here]) => settle({ status: 'done', result: { ...result, ...here } }),
    (error: Error) => settle({ status: 'error', message: error.message }),
  );
}

/** What 「留」 writes into the highlight's note. A short selection keeps the word beside its meaning. */
export function glossComment(quote: string, result: SelectionTranslation): string {
  const short = quote.length <= 40 && quote.trim().split(/\s+/).length <= 3;
  return short ? `${quote.trim()}：${result.translation}` : result.translation;
}

/**
 * A result shows where the reader is already looking: the sidebar card only while the sidebar is
 * open on 「所有标注」, otherwise under the selection. Asking never opens the sidebar or switches
 * its tab. Below 900px the sidebar covers the page, so a result there would hide the text it
 * explains.
 */
export function glossInSidebar(viewportWidth: number, notesOpen: boolean, tab: string): boolean {
  return viewportWidth > 900 && notesOpen && tab === 'annotations';
}
