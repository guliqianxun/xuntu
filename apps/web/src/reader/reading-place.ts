/**
 * The way back from a jump, kept in the browser's own history. The place being left is written on the
 * entry being left and the place jumped to becomes a new entry, so 「回到第 7 页」, Alt+← and the
 * mouse's back button are one and the same step, inside a document and between documents.
 */

/** A page of a PDF or a block of a web article. Without `offset` the block is shown centred. */
export type ReadingPlace = { page: number; fraction: number } | { block: string; offset?: number };

export type PlaceEntry = {
  /** Where to put the reader the next time this entry comes on screen. Used once. */
  next?: ReadingPlace;
  /** Where this entry last put the reader. */
  at?: ReadingPlace;
  /** The place the previous entry was left at, for 「回到…」 to name. */
  back?: { paperId: string; title: string; where: string };
};

type OpenReader = {
  paperId: string;
  title: () => string;
  /** Where the reader is now; null while nothing is on screen yet. */
  here: () => ReadingPlace | null;
  /** A place in words, such as 第 7 页. */
  where: (place: ReadingPlace) => string;
  /** Move to what the current entry says. */
  arrive: () => void;
};

let reader: OpenReader | null = null;
/** False from a jump until the reader does something on the page it led to. */
let settled = true;

export const placeEntry = (): PlaceEntry => (history.state?.reader as PlaceEntry) ?? {};
export const paperInUrl = () => new URLSearchParams(location.search).get('paper');

export function rewritePlaceEntry(entry: PlaceEntry, url?: string) {
  history.replaceState({ ...history.state, reader: entry }, '', url);
}

/** The reader on screen. Returns how to take it off. */
export function attachReader(next: OpenReader): () => void {
  reader = next;
  return () => {
    if (reader === next) reader = null;
  };
}

/** Something was done on the page, so this is now a place to come back to. */
export function settleHere() {
  settled = true;
}

/** Go to a document (null: the library), or to a place in one, leaving a way back. */
export function goTo(paperId: string | null, place?: ReadingPlace) {
  const url = paperId ? `?paper=${encodeURIComponent(paperId)}` : location.pathname;
  if (place && !settled) {
    // Only passed through: the next search hit, the next line of a list. The way back stays the same.
    rewritePlaceEntry({ ...placeEntry(), next: place }, url);
  } else {
    const here = reader?.here() ?? null;
    const back =
      here && reader && paperId
        ? { paperId: reader.paperId, title: reader.title(), where: reader.where(here) }
        : undefined;
    if (here) rewritePlaceEntry({ ...placeEntry(), next: here });
    history.pushState(place || back ? { reader: { next: place, back } } : {}, '', url);
  }
  settled = !place;
  if (reader && reader.paperId === paperId) reader.arrive();
}
