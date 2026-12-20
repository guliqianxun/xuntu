/**
 * 寻之 pulls a cart, and the documents the reader has read are the books on it. No points, no
 * levels: the cart grows with the books. The numbers come from `/api/analytics/footprints`.
 * Whether to show 寻之 and its cart is an app preference (`showXunzhiGrowth`); which cart the
 * library home last announced stays in this browser.
 */

export const SEEN_CART_KEY = 'xuntu:xunzhi-seen-cart@1';

export type CartSize = 'small' | 'large' | 'library';
export type BookDepth = 'read' | 'noted' | 'synthesized';
export type EventCounts = {
  /** Local days it was opened (once a day each). */
  open: number;
  highlight: number;
  note: number;
  anchor: number;
  synthesis: number;
  grade: number;
};

export type Book = {
  id: string;
  title: string;
  first_at: number;
  last_at: number;
  counts: EventCounts;
  /** The local days anything about it was recorded. */
  days: number;
  depth: BookDepth;
  /** Seconds of real reading, every machine's added (`reader/reading-time.ts`). */
  seconds: number;
};

/** A category: `total` counts its subcategories (as the sidebar does); `books` were filed in it. */
export type Shelf = {
  id: string | null;
  parent_id: string | null;
  name: string;
  path: string;
  total: number;
  books: string[];
};

export type Footprints = {
  today: string;
  cart: { size: CartSize; books: number; depths: Record<BookDepth, number> };
  books: Book[];
  shelves: Shelf[];
  road: { days: RoadDay[]; read_days: number };
  this_week: { read_days: number; seconds: number };
  /** The first local day reading time was counted; null before it ever was. */
  timed_since: string | null;
  weeks: {
    start: string;
    end: string;
    read_days: number;
    papers: { id: string; title: string; counts: EventCounts; days: number }[];
  }[];
  resting: boolean;
};

export type RoadDay = { date: string; read: boolean; seconds: number };

const CART_ORDER: readonly CartSize[] = ['small', 'large', 'library'];

type Store = Pick<Storage, 'getItem' | 'setItem'>;

export function seenCart(storage: Store): CartSize | null {
  try {
    const raw = storage.getItem(SEEN_CART_KEY);
    return CART_ORDER.includes(raw as CartSize) ? (raw as CartSize) : null;
  } catch {
    return null;
  }
}

export function markCartSeen(storage: Store, cart: CartSize) {
  try {
    storage.setItem(SEEN_CART_KEY, cart);
  } catch {
    // Not kept: the notice comes back once more.
  }
}

/** The one line the library home shows, or nothing: once at first, once per bigger cart. */
export function cartNotice(seen: CartSize | null, cart: CartSize): string | null {
  if (seen === null) return '寻之拉着一辆车，你读过的文献会一本本装上去。';
  if (CART_ORDER.indexOf(cart) <= CART_ORDER.indexOf(seen)) return null;
  return cart === 'library'
    ? '车上装不下了，寻之给书搭了一座带檐的书库。'
    : '车上的书多起来了，寻之换了一辆大些的车。';
}

/** The line under the road. Closed eyes and a dim lantern go with the last kind only. With no
 * time counted this week, no 「0 分钟」 either. */
export function weekLine(data: Pick<Footprints, 'resting' | 'this_week'>): string {
  if (data.resting) return '有一阵没读了，寻之在歇着。';
  if (data.this_week.read_days === 0) return '这周还没开始读。';
  const { read_days: days, seconds } = data.this_week;
  if (seconds >= 60) return `这周读了 ${days} 天，共 ${readingDuration(seconds)}。`;
  if (seconds > 0) return `这周读了 ${days} 天，共不到 1 分钟。`;
  return `这周读了 ${days} 天。`;
}

/** How long, as a person says it: 不到 1 分钟, N 分钟, H 小时, H 小时 M 分. */
export function readingDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return '不到 1 分钟';
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${hours} 小时 ${minutes % 60} 分` : `${hours} 小时`;
}

/** Where a hoofprint turns from light to middling, and from middling to deep, in seconds read. */
export const HOOF_MIDDLE_FROM = 10 * 60;
export const HOOF_DEEP_FROM = 45 * 60;
export type HoofTier = 'light' | 'middle' | 'deep';

/** How dark a day's hoofprint is, once time is counted: light under 10 minutes, even none. */
export function hoofTier(seconds: number): HoofTier {
  if (seconds >= HOOF_DEEP_FROM) return 'deep';
  return seconds >= HOOF_MIDDLE_FROM ? 'middle' : 'light';
}

/** What a hoofprint says: the day, and how long it was read if that was counted. */
export function hoofLabel(day: RoadDay, dayText: string, timedSince: string | null): string {
  if (day.seconds >= 60) return `${dayText} · 读了 ${readingDuration(day.seconds)}`;
  if (day.seconds > 0 || (timedSince !== null && day.date >= timedSince))
    return `${dayText} · 读了不到 1 分钟`;
  return `${dayText} · 读过，那时还没记时长`;
}

/** 寻之's one line at the top of the assistant: the cart, then this week or its rest. */
export function cartLine(data: Pick<Footprints, 'cart' | 'resting' | 'this_week'>): string {
  if (data.cart.books === 0) return '车还空着，打开一篇读读就装上。';
  if (data.resting) return `车上 ${data.cart.books} 本 · 寻之在歇着`;
  if (data.this_week.read_days === 0) return `车上 ${data.cart.books} 本 · 这周还没开始读`;
  return `车上 ${data.cart.books} 本 · 这周读了 ${data.this_week.read_days} 天`;
}

/** Days a month label needs on the road before the next one. */
const MONTH_ROOM = 10;

export type RoadMark = {
  date: string;
  state: 'read' | 'unread' | 'ahead';
  /** How long it was read, only on a day read since time was counted: before that the hoofprint
   * is drawn as it always was, since how long is not known and never guessed. */
  tier?: HoofTier;
  /** The month this day starts (1–12), where the month changes along the road. */
  month?: number;
};

/** The days behind the cart: a hoofprint where read, a faint dot where not, nothing ahead. */
export function roadMarks(
  days: RoadDay[],
  today: string,
  timedSince: string | null = null,
): RoadMark[] {
  const monthOf = (index: number) => days[index].date.slice(0, 7);
  // The first day is labelled too, unless the next month starts too soon to leave it room.
  const firstTurn = days.findIndex((_, index) => index > 0 && monthOf(index) !== monthOf(0));
  return days.map((day, index) => {
    const month = Number(day.date.slice(5, 7));
    const turns =
      index === 0
        ? firstTurn === -1 || firstTurn >= MONTH_ROOM
        : monthOf(index) !== monthOf(index - 1);
    const state = day.date > today ? 'ahead' : day.read ? 'read' : 'unread';
    const timed = state === 'read' && timedSince !== null && day.date >= timedSince;
    return {
      date: day.date,
      state,
      ...(timed ? { tier: hoofTier(day.seconds) } : {}),
      ...(turns ? { month } : {}),
    };
  });
}

/** The read day nearest to where the road was tapped (`at`, a day's index), the later of two
 * as near; -1 when none was read. A day is a few pixels wide on a phone: the tap need not hit
 * the hoofprint itself. */
export function nearestReadDay(marks: Pick<RoadMark, 'state'>[], at: number): number {
  let best = -1;
  marks.forEach((mark, index) => {
    if (mark.state !== 'read') return;
    if (best === -1 || Math.abs(index - at) <= Math.abs(best - at)) best = index;
  });
  return best;
}

/** The read day before (`step` -1) or after (+1) `from`, for the arrow keys; `from` itself when
 * there is none further. */
export function nextReadDay(marks: Pick<RoadMark, 'state'>[], from: number, step: 1 | -1): number {
  for (let index = from + step; index >= 0 && index < marks.length; index += step) {
    if (marks[index].state === 'read') return index;
  }
  return from;
}

/** What was done in a document, as one line: 读了 4 天 · 25 分钟 · 综合判断 · 锁定出处 3 条 · … */
export function bookEvidence(counts: EventCounts, days?: number, seconds?: number): string {
  const parts: string[] = [];
  if (days) parts.push(`读了 ${days} 天`);
  if (seconds) parts.push(readingDuration(seconds));
  if (counts.synthesis) parts.push('综合判断');
  if (counts.anchor) parts.push(`锁定出处 ${counts.anchor} 条`);
  if (counts.note) parts.push(`笔记 ${counts.note} 条`);
  if (counts.highlight) parts.push(`高亮 ${counts.highlight} 条`);
  if (counts.grade) parts.push('下了评级');
  return parts.join(' · ');
}

export type ShelfRow = {
  shelf: Shelf;
  /** How deep in the sidebar's tree: 0 for a top-level category. */
  depth: number;
  /** Books read in it and its subcategories, each once. */
  read: number;
};

/**
 * The sidebar's tree of categories, keeping those with books read in them or below: a parent
 * first, its subcategories indented under it, siblings read most recently first. The ones with
 * nothing read yet are listed apart, a whole unread branch by its top category only.
 */
export function arrangeShelves(data: Pick<Footprints, 'books' | 'shelves'>) {
  const lastRead = new Map(data.books.map((book) => [book.id, book.last_at]));
  const children = new Map<string | null, Shelf[]>();
  const known = new Set(data.shelves.map((shelf) => shelf.id));
  for (const shelf of data.shelves) {
    const parent = shelf.parent_id !== null && known.has(shelf.parent_id) ? shelf.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), shelf]);
  }
  const below = new Map<Shelf, Set<string>>();
  const booksBelow = (shelf: Shelf, seen = new Set<Shelf>()): Set<string> => {
    const cached = below.get(shelf);
    if (cached) return cached;
    const ids = new Set(shelf.books);
    seen.add(shelf);
    if (shelf.id !== null) {
      for (const child of children.get(shelf.id) ?? []) {
        if (!seen.has(child)) booksBelow(child, seen).forEach((id) => ids.add(id));
      }
    }
    below.set(shelf, ids);
    return ids;
  };
  // Once per shelf, not per comparison; a loop, so a large shelf never spreads into Math.max.
  const latestOf = new Map<Shelf, number>();
  const latest = (shelf: Shelf) => {
    let at = latestOf.get(shelf);
    if (at === undefined) {
      at = 0;
      for (const id of booksBelow(shelf)) at = Math.max(at, lastRead.get(id) ?? 0);
      latestOf.set(shelf, at);
    }
    return at;
  };
  const read: ShelfRow[] = [];
  const unread: Shelf[] = [];
  const visit = (parent: string | null, depth: number, seen: Set<string | null>) => {
    if (seen.has(parent)) return;
    seen.add(parent);
    const siblings = [...(children.get(parent) ?? [])];
    siblings.sort((a, b) => latest(b) - latest(a));
    for (const shelf of siblings) {
      const count = booksBelow(shelf).size;
      if (count === 0) {
        if (shelf.total > 0) unread.push(shelf);
        continue;
      }
      read.push({ shelf, depth, read: count });
      if (shelf.id !== null) visit(shelf.id, depth + 1, seen);
    }
  };
  visit(null, 0, new Set());
  return { read, unread };
}

/** The spines on the cart, most recently read first, as the figure draws them. */
export function spines(books: Pick<Book, 'depth'>[]): BookDepth[] {
  return books.map((book) => book.depth);
}

/** Something the reader once wrote, brought back word for word (`/api/analytics/recall`). */
export type RecallQuote = {
  key: string;
  source: 'note' | 'synthesis' | 'comment' | 'problem' | 'verdict';
  zotero: boolean;
  paper_id: string;
  title: string;
  text: string;
  written_at: number;
  page: number | null;
  block: string | null;
};

export type Recall = { quotes: RecallQuote[]; counts: { native: number; zotero: number } };

/** Where 「回到原处」 goes: the page of a PDF, the block of a web page, else the document. */
export function quotePlace(
  quote: Pick<RecallQuote, 'page' | 'block'>,
): { page: number; fraction: number } | { block: string } | undefined {
  if (quote.page !== null && quote.page >= 1) return { page: quote.page, fraction: 0 };
  if (quote.block) return { block: quote.block };
  return undefined;
}

/** How long ago, in the unit a person would say it: days, then weeks, months, years. */
export function writtenAgo(writtenAt: number, now: number, locale: string): string {
  const days = Math.max(0, Math.round((now - writtenAt) / 86400));
  const say = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  if (days < 14) return say.format(-days, 'day');
  if (days < 60) return say.format(-Math.round(days / 7), 'week');
  if (days < 730) return say.format(-Math.round(days / 30), 'month');
  return say.format(-Math.round(days / 365), 'year');
}
