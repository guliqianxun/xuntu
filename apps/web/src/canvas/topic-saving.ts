/**
 * A canvas as the saving layer sees it (#80): one region for the title, and one for each frame,
 * card and line, by its id on the board. The server judges each row by the `updated_at` it was read
 * with (#71).
 */
import type { Requests } from '../app/saving.ts';
import type { Answer, Kind, Regions } from '../app/saving-core.ts';
import { serverText } from '../app/i18n.ts';
import { patchSpace, readSpace, settleSave } from '../app/topic-spaces.ts';
import type { SavedSpace } from '../app/topic-spaces.ts';
import { shows as lineShows } from './topic-canvas.ts';
import type { TopicContent } from './topic-canvas.ts';

/** Of a frame, card or line, only what saving looks at; all of it goes along. */
export type TopicRow = {
  id: string;
  updated_at?: number;
  frame_id?: string | null;
  from_item_id?: string;
  to_item_id?: string;
  /** Of the title's row only: the category the canvas is in. */
  collection_id?: string | null;
};

const TITLE = 'title';
const TABLES = { frames: 'f:', items: 'i:', edges: 'e:' } as const;
type Table = keyof typeof TABLES;
const tables = Object.entries(TABLES) as [Table, string][];

/** The columns that are the server's: the reader does not change them, a save does not send them
 *  as content, two rows that differ only in them say the same, and undo does not bring old ones
 *  back. `updated_at` goes with a save as the version it was made on. */
const SERVERS = ['created_at', 'updated_at', 'ref', 'collection_id'];

const readers = (row: TopicRow) => Object.entries(row).filter(([key]) => !SERVERS.includes(key));
const content = (row: TopicRow) =>
  JSON.stringify(readers(row).sort(([a], [b]) => (a < b ? -1 : 1)));
/** A column only one of them has came with a new version while the page was open: not a change. */
const shared = (a: TopicRow, b: TopicRow) =>
  Object.fromEntries(Object.entries(a).filter(([key]) => key in b)) as TopicRow;
const same = (a: TopicRow, b: TopicRow) =>
  content(a) === content(b) || content(shared(a, b)) === content(shared(b, a));

export function toRegions(
  space: TopicContent & { updated_at?: number; collection_id?: string | null },
): Regions<TopicRow> {
  const { title, updated_at, collection_id } = space;
  const regions = new Map<string, TopicRow>([[TITLE, { id: title, updated_at, collection_id }]]);
  for (const [table, prefix] of tables)
    for (const row of space[table]) regions.set(prefix + row.id, row);
  return regions;
}

export function toContent(regions: Regions<TopicRow>): TopicContent {
  const rows = (prefix: string) =>
    [...regions].filter(([key]) => key.startsWith(prefix)).map(([, row]) => row);
  return {
    title: regions.get(TITLE)?.id ?? '',
    frames: rows(TABLES.frames) as TopicContent['frames'],
    items: rows(TABLES.items) as TopicContent['items'],
    edges: rows(TABLES.edges) as unknown as TopicContent['edges'],
  };
}

/** `change` on the regions; the rows it leaves alone stay the same objects. */
export function changed(regions: Regions<TopicRow>, next: TopicContent): Regions<TopicRow> {
  return toRegions({ ...regions.get(TITLE), ...next });
}

const shows = ({ from_item_id, to_item_id }: TopicRow, all: Regions<TopicRow>) =>
  !from_item_id ||
  !to_item_id ||
  lineShows({ from_item_id, to_item_id }, (id) => all.has(TABLES.items + id));

/** An undo or redo step on what the server has now: the reader's columns of the step, the server's
 *  of the copy last read. A line that does not show, `now` or in the step, stays as it is now, there
 *  or not: what became of it elsewhere was no news, so the step does not know. One that shows in the
 *  step comes back with its card, also when it was deleted elsewhere meanwhile: gone from here, it
 *  cannot be told from one the reader deleted. */
export function onServersCopy(
  step: Regions<TopicRow>,
  base: Regions<TopicRow>,
  now: Regions<TopicRow>,
): Regions<TopicRow> {
  const hidden = new Set(
    [step, now].flatMap((all) =>
      [...all].filter(([, row]) => !shows(row, all)).map(([key]) => key),
    ),
  );
  const next = new Map<string, TopicRow>();
  for (const [key, row] of step) {
    if (hidden.has(key)) continue;
    const read = base.get(key);
    if (!read) next.set(key, row);
    else if (same(read, row)) next.set(key, read);
    else {
      const theirs = Object.entries(read).filter(([column]) => SERVERS.includes(column));
      next.set(key, {
        ...Object.fromEntries(readers(row)),
        ...Object.fromEntries(theirs),
      } as TopicRow);
    }
  }
  return new Map([...next, ...[...now].filter(([key]) => hidden.has(key))]);
}

/** Whether going from `now` to `next` brings a hidden line back otherwise than the `step` has it: a
 *  change made elsewhere that comes onto the screen only now. Other steps do not know of it. */
export function bringsNews(
  step: Regions<TopicRow>,
  now: Regions<TopicRow>,
  next: Regions<TopicRow>,
): boolean {
  return [...now].some(([key, row]) => {
    if (shows(row, now) || !shows(row, next)) return false;
    const known = step.get(key);
    return !known || !same(known, row);
  });
}

/** The id the board knows a region by. */
/**
 * Why a region was refused, in words a reader reads (#80 §2): the server's own sentence without the
 * path into the request it may come with; one it did not word itself (a check of the request's
 * shape, in English), as what was refused.
 */
export function refusalText(key: string, why: string): string {
  const said = why.replace(/^画布内容不对（[^）]*）：/, '');
  if (/\p{Script=Han}/u.test(said)) return serverText(said);
  if (key.startsWith(TABLES.items)) return '这张卡的内容不合要求，没有存下';
  if (key.startsWith(TABLES.edges)) return '这条线的内容不合要求，没有存下';
  if (key.startsWith(TABLES.frames)) return '这个框的内容不合要求，没有存下';
  return '画布标题不合要求，没有存下';
}

export const boardId = (key: string) =>
  key.startsWith(TABLES.edges) ? key.slice(TABLES.edges.length) : key;

const keyOf = (table: string, id: string) =>
  table in TABLES ? TABLES[table as Table] + id : TITLE;

export const topicKind: Kind<TopicRow> = {
  same,
  stamp: (row) => row.updated_at,
  shows,
  request(base, view) {
    const body: Record<string, unknown> = {};
    const keys: string[] = [];
    for (const [table, prefix] of tables) {
      const upsert: object[] = [];
      const remove: object[] = [];
      for (const [key, row] of view) {
        if (!key.startsWith(prefix)) continue;
        const read = base.get(key);
        if (read && (read === row || same(read, row))) continue;
        keys.push(key);
        const version = read && { updated_at: read.updated_at };
        upsert.push({ ...Object.fromEntries(readers(row)), ...version });
      }
      for (const [key, row] of base) {
        if (!key.startsWith(prefix) || view.has(key)) continue;
        keys.push(key);
        remove.push({ id: row.id, updated_at: row.updated_at });
      }
      if (upsert.length || remove.length) body[table] = { upsert, delete: remove };
    }
    const title = view.get(TITLE)?.id;
    const titleWas = base.get(TITLE)?.id;
    if (title !== titleWas) {
      Object.assign(body, { title, title_was: titleWas });
      keys.push(TITLE);
    }
    return keys.length ? { body, keys } : null;
  },
};

function answer(space: SavedSpace): Answer<TopicRow> {
  const skipped = Object.entries(space.conflicts).flatMap(([table, rows]) =>
    rows.map((row) => keyOf(table, row.id)),
  );
  return {
    server: toRegions(space),
    at: space.written_at,
    skipped: new Set(skipped),
  };
}

export const topicRequests = (id: string): Requests<TopicRow> => ({
  keyOf,
  read: async (signal) => toRegions(await readSpace(id, signal)),
  patch: async (page, n, body, leaving, signal) =>
    answer(await patchSpace(id, { ...body, save: { page, n } }, leaving, signal)),
  settle: async (page, n, signal) => answer(await settleSave(id, { page, n }, signal)),
});

/** What the list says of a canvas when nothing is newer than this copy: the latest time on it (or
 *  of a save of this page, which may only have deleted) and how many cards it has. */
export function listed(regions: Regions<TopicRow>, saved: number): string {
  let newest = saved;
  let cards = 0;
  for (const [key, row] of regions) {
    newest = Math.max(newest, row.updated_at ?? 0);
    if (key.startsWith(TABLES.items)) cards += 1;
  }
  return `${newest}:${cards}`;
}
