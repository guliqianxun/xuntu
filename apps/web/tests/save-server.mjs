// The server as the saving layer meets it (#71, #80): canvases kept row by row, receipts for the
// saves a page numbers. It judges as `knowledge/topic_spaces.py` does. `test-saving-core.mjs` runs on
// either one: set SAVE_SERVER to a Python that has xuntu installed and the same tests go through the
// real `save`, `settle` and `read_space` (`save-server.py`).
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const TABLES = ['frames', 'items', 'edges'];
const TOO_MANY = {
  frames: '这块画布最多 {0} 个框，还能放 {1} 个',
  items: '这块画布最多 {0} 张卡，还能放 {1} 张',
  edges: '这块画布最多 {0} 条线，还能连 {1} 条',
};
const DEFAULTS = {
  frames: { title: '', color: null, binding: {} },
  items: {
    ref_paper_id: null,
    ref_object_id: null,
    label: '',
    title: '',
    body_markdown: '',
    width: null,
    height: null,
    color: null,
    frame_id: null,
    attrs: {},
  },
  edges: { from_side: null, to_side: null, label: '', attrs: {} },
};
/** Not the reader's: how a row was sent, and what the server adds. */
const OWN = new Set(['created_at', 'updated_at', 'ref']);

class No extends Error {
  constructor(status, detail, rows) {
    super(detail);
    this.answer = { status, body: { detail, ...(rows && { rows }) } };
  }
}

export class StandIn {
  limits = { frames: 200, items: 1000, edges: 2000 };
  spaces = new Map();
  receipts = new Map();
  /** Every save gets a time of its own; a real clock would do as well. */
  clock = 100;

  /** A canvas as given; its rows keep the times they come with, if any. */
  put(space, limits = {}) {
    Object.assign(this.limits, limits);
    const rows = (table) => {
      const times = { created_at: 1, updated_at: 1 };
      return (space[table] ?? []).map((row) => ({ ...DEFAULTS[table], ...times, ...row }));
    };
    this.spaces.set(space.id, {
      collection_id: null,
      attrs: {},
      created_at: 1,
      updated_at: 1,
      ...space,
      ...Object.fromEntries(TABLES.map((table) => [table, rows(table)])),
    });
    return this;
  }

  space(id) {
    const space = this.spaces.get(id);
    if (!space) throw new No(404, '专题画布不存在');
    return space;
  }

  /** All or nothing, as a transaction. */
  write(id, body) {
    const before = structuredClone([this.spaces, this.receipts]);
    try {
      return this.save(id, structuredClone(body));
    } catch (failure) {
      [this.spaces, this.receipts] = before;
      throw failure;
    }
  }

  check(body) {
    const why = '连线类型不能含控制字符或看不见的字符';
    const unseen = (changes) =>
      (changes?.edges?.upsert ?? []).filter((row) => /\p{Cf}/u.test(row.kind));
    const rows = unseen(body).map(({ id }) => ({ id, message: why }));
    if (rows.length) throw new No(422, `画布内容不对：${why}`, { edges: rows });
  }

  /** `last`: the page's row, as it is after what was just done with it. */
  said(id, { n }, last) {
    if (last.n > n) throw new No(409, '这个页面后来又保存过，说不清这一次的结果');
    const { conflicts = { frames: [], items: [], edges: [] } } = last.said;
    return { ...this.space(id), written_at: last.at, conflicts };
  }

  /** One row for each page: its latest number, when that was written (null: closed), what was said;
   *  `changed`: when a save of it last changed something. */
  row(id, page) {
    return this.receipts.get(`${id}/${page}`);
  }

  settle(id, ref) {
    this.space(id);
    const last = this.row(id, ref.page);
    if (!last || last.n < ref.n) {
      this.record(id, ref, { at: null, said: {} });
    }
    return this.said(id, ref, this.row(id, ref.page));
  }

  record(id, { page, n }, row) {
    this.receipts.set(`${id}/${page}`, { changed: this.row(id, page)?.changed ?? null, ...row, n });
  }

  save(id, body) {
    this.check(body);
    const ref = body.save;
    const last = ref && this.row(id, ref.page);
    if (last && last.n >= ref.n) return this.said(id, ref, last);
    const space = this.space(id);
    const was = JSON.stringify(space);
    const { at, ...said } = this.apply(space, body);
    const changed = JSON.stringify(space) !== was && { changed: at };
    if (ref) this.record(id, ref, { at, said, ...changed });
    return { ...space, written_at: at, ...said };
  }

  apply(space, changes) {
    this.clock += 1;
    const at = this.clock;
    const conflicts = { frames: [], items: [], edges: [] };
    const taken = {};
    for (const table of TABLES) {
      const here = new Map(space[table].map((row) => [row.id, row]));
      const judged = ({ id, updated_at }, deletes) => {
        if (updated_at === undefined || updated_at === null) return true;
        if (here.get(id)?.updated_at === updated_at) return true;
        if (deletes && !here.has(id)) return true; // gone already: what the page wanted
        conflicts[table].push({ id, reason: here.has(id) ? 'changed' : 'deleted' });
        return false;
      };
      taken[table] = {
        upsert: (changes[table]?.upsert ?? []).filter((row) => judged(row, false)),
        delete: (changes[table]?.delete ?? [])
          .map((row) => (typeof row === 'string' ? { id: row } : row))
          .filter((row) => judged(row, true))
          .map((row) => row.id),
      };
    }
    const settled = changes.title_was !== undefined && changes.title === space.title;
    if (changes.title !== undefined && !settled) {
      if ((changes.title_was ?? space.title) === space.title) {
        space.title = changes.title;
        space.updated_at = at;
      } else conflicts.title = [{ id: 'title', reason: 'changed' }];
    }
    for (const table of TABLES) {
      const gone = new Set(taken[table].delete);
      space[table] = space[table].filter((row) => !gone.has(row.id));
    }
    this.upsert(space, 'frames', taken.frames.upsert, at);
    this.upsert(space, 'items', taken.items.upsert, at);
    this.upsert(space, 'edges', taken.edges.upsert, at);
    return { at, conflicts };
  }

  upsert(space, table, rows, at) {
    const have = new Map(space[table].map((row) => [row.id, row]));
    // A line whose card is not there is kept and does not show: it takes no room.
    const cards = new Set(space.items.map((item) => item.id));
    const shows = (row) =>
      table !== 'edges' || (cards.has(row.from_item_id) && cards.has(row.to_item_id));
    const counted = new Set(space[table].filter(shows).map((row) => row.id));
    const room = Math.max(this.limits[table] - counted.size, 0);
    const adding = rows.filter((row) => shows(row) && !counted.has(row.id));
    if (adding.length > room) {
      const message = TOO_MANY[table].replace('{0}', this.limits[table]).replace('{1}', room);
      const named = adding.slice(room).map(({ id }) => ({ id, message }));
      throw new No(422, message, { [table]: named });
    }
    const reader = (row) =>
      JSON.stringify(
        Object.entries(row)
          .filter(([key]) => !OWN.has(key))
          .sort(),
      );
    for (const sent of rows) {
      const row = { ...DEFAULTS[table], ...sent };
      if (table === 'edges') row.kind = row.kind.trim();
      const old = have.get(row.id);
      if (old && reader(old) === reader(row)) continue; // nothing new: it keeps its time
      have.set(row.id, { ...old, ...row, created_at: old?.created_at ?? at, updated_at: at });
    }
    space[table] = [...have.values()];
  }

  list() {
    const items = [...this.spaces.values()].map((space) => {
      const times = TABLES.flatMap((table) => space[table].map((row) => row.updated_at));
      const saved = [...this.receipts].filter(([key]) => key.startsWith(`${space.id}/`));
      return {
        id: space.id,
        title: space.title,
        collection_id: space.collection_id,
        item_count: space.items.length,
        updated_at: Math.max(space.updated_at, ...times, ...saved.map(([, r]) => r.changed ?? 0)),
      };
    });
    return { items };
  }

  /** One request: its status and body. */
  async request(method, path, body) {
    const [, id, more] = path.match(/^\/topic-spaces(?:\/([^/]+))?(?:\/(.+))?$/);
    try {
      const done = () => {
        if (!id) return this.list();
        if (method === 'PATCH') return this.write(id, body);
        if (more === 'saves/settle') return this.settle(id, body);
        if (method === 'DELETE') {
          for (const key of this.receipts.keys())
            if (key.startsWith(`${id}/`)) this.receipts.delete(key);
          return { deleted: this.spaces.delete(this.space(id).id) };
        }
        return this.space(id);
      };
      return { status: 200, body: structuredClone(done()) };
    } catch (failure) {
      if (failure instanceof No) return failure.answer;
      throw failure;
    }
  }
}

/** The real one, a line of JSON for each request. */
export class RealServer {
  constructor(python) {
    const script = fileURLToPath(new URL('./save-server.py', import.meta.url));
    this.process = spawn(python, [script], { stdio: ['pipe', 'pipe', 'inherit'] });
    this.lines = createInterface({ input: this.process.stdout })[Symbol.asyncIterator]();
    this.queue = Promise.resolve();
  }

  ask(...request) {
    this.queue = this.queue.then(async () => {
      this.process.stdin.write(`${JSON.stringify(request)}\n`);
      return JSON.parse((await this.lines.next()).value);
    });
    return this.queue;
  }

  async put(space, limits = {}) {
    await this.ask('put', space, limits);
    return this;
  }

  request(method, path, body) {
    return this.ask(method, path, body ?? null);
  }

  stop() {
    this.process.kill();
  }
}

/** What `fetch` is to `app/api.ts`. */
export const asResponse = ({ status, body }) => ({
  ok: status < 300,
  status,
  json: async () => body,
});
export const pathOf = (url) => decodeURIComponent(String(url).replace(/^\/api/, ''));
