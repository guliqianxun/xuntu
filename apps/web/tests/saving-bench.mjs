// A canvas, pages open on it and a network between them that can fail in every way the saving layer
// has to stand: the bench for `test-saving-core.mjs` and `test-saving-shuffled.mjs`.
import assert from 'node:assert/strict';
import { wired } from '../src/app/saving.ts';
import { Saving } from '../src/app/saving-core.ts';
import { topicKind, topicRequests, toRegions } from '../src/canvas/topic-saving.ts';
import { asResponse, pathOf, RealServer, StandIn } from './save-server.mjs';

const real = process.env.SAVE_SERVER ? new RealServer(process.env.SAVE_SERVER) : null;
export const finish = () => real?.stop();

const nets = new Map();
globalThis.fetch = (url, init = {}) => {
  const path = pathOf(url);
  const body = init.body && JSON.parse(init.body);
  return nets.get(path.split('/')[2])(init.method ?? 'GET', path, body, Boolean(init.keepalive));
};

export const note = (id, more = {}) => ({
  id,
  kind: 'free',
  ref_paper_id: null,
  ref_object_id: null,
  label: '',
  title: '便签',
  body_markdown: '',
  x: 0,
  y: 0,
  width: null,
  height: null,
  color: null,
  frame_id: null,
  attrs: {},
  ...more,
});
export const frame = (id, more = {}) => ({
  id,
  title: '框',
  x: 0,
  y: 0,
  width: 900,
  height: 900,
  color: null,
  binding: {},
  ...more,
});
export const line = (id, from, to, more = {}) => ({
  id,
  from_item_id: from,
  to_item_id: to,
  from_side: null,
  to_side: null,
  kind: 'supports',
  label: '',
  attrs: {},
  ...more,
});

// What a reader does, on the regions.
export const set = (key, patch) => (m) => new Map(m).set(key, { ...m.get(key), ...patch });
export const put = (key, row) => (m) => new Map(m).set(key, row);
export const both =
  (...changes) =>
  (m) =>
    changes.reduce((now, change) => change(now), m);
export const write = (text, key = 'i:n1') => set(key, { body_markdown: text });
/** Nothing goes with it: a line whose card is gone does not show, a card keeps its frame's id. */
export const drop = (key) => (m) => new Map([...m].filter(([k]) => k !== key));
/** The lines that show, as on the board. */
export const lines = (m) =>
  [...m.keys()].filter((key) => key.startsWith('e:') && topicKind.shows(m.get(key), m));
export const text = (m, key = 'i:n1') => m.get(key)?.body_markdown;

/** The same rows saying the same; the server's columns aside. */
export function sameContent(a, b, message = '') {
  assert.deepEqual([...a.keys()].sort(), [...b.keys()].sort(), message);
  for (const [key, row] of a) {
    assert.ok(topicKind.same(row, b.get(key)), `${message} ${key}`);
  }
}

let worlds = 0;
let pages = 0;
export const pageName = () => `page${++pages}`;

/** `items` defaults to one note, n1. */
export async function world({ items = [note('n1')], frames = [], edges = [], limits = {} } = {}) {
  const id = `s${++worlds}`;
  const server = real ?? new StandIn();
  await server.put({ id, title: '画布', items, frames, edges }, limits);
  const net = {
    /** What becomes of the next requests, in turn; then 'ok'.
     *  lose: written, no answer. down: never arrives. late: no answer, and arrives when `arrive`d.
     *  hold: written, and answered when `answer`ed. */
    next: [],
    /** Of all requests, until it is changed back. */
    down: false,
    /** Answered so, without asking the server. */
    always: null,
    holdReads: false,
    count: { read: 0, patch: 0, settle: 0 },
    bodies: [],
    late: [],
    held: [],
  };
  const failed = () => new TypeError('Failed to fetch');
  const ask = async (...request) => asResponse(await server.request(...request));
  nets.set(id, async (method, path, body) => {
    if (net.down) throw failed();
    const what = method === 'PATCH' ? 'patch' : method === 'POST' ? 'settle' : 'read';
    net.count[what] += 1;
    if (what === 'patch') net.bodies.push(body);
    if (net.always) return asResponse(net.always);
    const reads = net.holdReads ? 'hold' : 'ok';
    const fate = what === 'read' ? reads : (net.next.shift() ?? 'ok');
    if (fate === 'down') throw failed();
    if (fate === 'late') {
      net.late.push(() => ask(method, path, body));
      throw failed();
    }
    const answer = await ask(method, path, body);
    if (fate === 'lose') throw failed();
    if (fate === 'hold') await new Promise((go) => net.held.push(go));
    return answer;
  });
  const path = `/topic-spaces/${id}`;
  /** Straight to the server, as another page would be. */
  const elsewhere = async (body) => {
    const { status, body: answer } = await server.request('PATCH', path, body);
    assert.equal(status, 200, JSON.stringify(answer));
    return answer;
  };
  const stored = async () => toRegions((await server.request('GET', path)).body);
  const make = (name = pageName) => new Saving(topicKind, wired(topicRequests(id)), name);
  return {
    id,
    net,
    server,
    path,
    elsewhere,
    stored,
    make,
    async open(name) {
      const page = make(name);
      await page.open();
      return page;
    },
    /** A row changed elsewhere, on the version it has. */
    async theirs(key, patch) {
      const table = { f: 'frames', i: 'items', e: 'edges' }[key[0]];
      const row = { ...(await stored()).get(key), ...patch };
      delete row.created_at;
      delete row.ref;
      await elsewhere({ [table]: { upsert: [row] } });
    },
    /** Another page by the same name saves a few times, the last of them this. */
    async namesake(page, body) {
      for (let n = 1; n < 7; n += 1) await elsewhere({ save: { page, n } });
      await elsewhere({ save: { page, n: 7 }, ...body });
    },
    gone: () => server.request('DELETE', path),
  };
}

/** What the reader is told, in short: nothing when only undo is cleared. */
export const told = (page) =>
  page.news
    .map(({ changed, deleted, undeleted, hidden }) => ({ changed, deleted, undeleted, hidden }))
    .filter((one) => Object.values(one).some((keys) => keys.length));
export const telling = (one) => ({
  changed: [],
  deleted: [],
  undeleted: [],
  hidden: [],
  ...one,
});
/** Everything on its way has got where it goes. */
export const quiet = async () => {
  for (let i = 0; i < 12; i += 1) await new Promise(setImmediate);
  await real?.queue;
  for (let i = 0; i < 12; i += 1) await new Promise(setImmediate);
};
