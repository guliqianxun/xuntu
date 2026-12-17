import type { CanvasViewport } from '../ui/canvas-geometry';

export type InboxViewMode = 'unread' | 'follow_up' | 'follow_up_due' | 'starred' | 'saved' | 'all';
export type InboxSortMode =
  'source_desc' | 'ingested_desc' | 'follow_up_asc' | 'curated_desc' | 'hot_desc';

/** What is being sorted decides how it is sorted until the reader says otherwise. */
export type SortContext = 'follow_up' | 'recommended' | 'other';
export const DEFAULT_SORTS: Record<SortContext, InboxSortMode> = {
  follow_up: 'follow_up_asc',
  recommended: 'hot_desc',
  other: 'source_desc',
};
export function sortContextOf(view: InboxViewMode, isRecommended: boolean): SortContext {
  if (view === 'follow_up' || view === 'follow_up_due') return 'follow_up';
  return isRecommended ? 'recommended' : 'other';
}

export type MapPlace = {
  chosenUid: string | null;
  fullscreen: boolean;
  /** Null when the whole map was in view: it is fitted anew to whatever the window has become. */
  viewport: CanvasViewport | null;
};

export type InboxPlace = {
  feedId: string;
  /** Whether that source recommends: known here before the list of sources has come. */
  isRecommended: boolean;
  category: string;
  view: InboxViewMode;
  query: string;
  map: boolean;
  sorts: Partial<Record<SortContext, InboxSortMode>>;
  /** The entries that were on screen and how far down, topmost first. */
  inSight: { entryId: string; top: number }[];
  maps: Record<string, MapPlace>;
};

const KEY = 'xuntu:inbox-place@1';
const START: InboxPlace = {
  feedId: '',
  isRecommended: false,
  category: '',
  view: 'unread',
  query: '',
  map: false,
  sorts: {},
  inSight: [],
  maps: {},
};

/**
 * Where the reader was in the inbox, for as long as the tab lives: going off to read a document and
 * coming back is one movement, and must end where it began.
 */
export function recallInboxPlace(): InboxPlace {
  try {
    const kept = JSON.parse(sessionStorage.getItem(KEY) ?? '{}') as Partial<InboxPlace>;
    return { ...START, ...kept };
  } catch {
    // Unreadable storage: start from the beginning.
    return START;
  }
}

export function keepInboxPlace(change: Partial<InboxPlace>): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify({ ...recallInboxPlace(), ...change }));
  } catch {
    // Without storage the inbox opens at its beginning.
  }
}

export function keepMapPlace(feedId: string, place: MapPlace): void {
  keepInboxPlace({ maps: { ...recallInboxPlace().maps, [feedId]: place } });
}
