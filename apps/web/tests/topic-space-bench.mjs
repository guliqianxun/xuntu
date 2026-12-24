// `useTopicSpace` in Node: a window whose timers and events the test fires, and for each canvas a
// server that judges as the real one does (`save-server.mjs`) behind a network that can fail.
import { load, mount, settle } from './react-stand-in.mjs';
import { asResponse, pathOf, StandIn } from './save-server.mjs';

export const timers = new Map();
let nextTimer = 1;
const timer = (kind) => (fn, ms) => {
  const id = nextTimer++;
  timers.set(id, { fn, ms, kind });
  return id;
};
const handlers = { window: new Map(), document: new Map() };
const on = (where) => ({
  addEventListener(type, fn) {
    if (!handlers[where].has(type)) handlers[where].set(type, new Set());
    handlers[where].get(type).add(fn);
  },
  removeEventListener(type, fn) {
    handlers[where].get(type)?.delete(fn);
  },
});
/** How often the page was loaded again. */
export const loads = { again: 0 };
globalThis.window = {
  location: { reload: () => (loads.again += 1) },
  setTimeout: timer('timeout'),
  clearTimeout: (id) => timers.delete(id),
  setInterval: timer('interval'),
  clearInterval: (id) => timers.delete(id),
  ...on('window'),
};
globalThis.document = { visibilityState: 'visible', ...on('document') };

export const steps = async (n = 6) => {
  for (let i = 0; i < n; i += 1) await settle();
};
/** As the browser sends it: what listens on the document hears of `visibilitychange` first. */
export async function fire(type, event = {}) {
  let prevented = false;
  const sent = { type, preventDefault: () => (prevented = true), ...event };
  for (const where of ['document', 'window']) {
    if (where === 'document' && type !== 'visibilitychange') continue;
    for (const fn of [...(handlers[where].get(type) ?? [])]) fn(sent);
  }
  await steps();
  return prevented;
}
export async function look(state) {
  globalThis.document.visibilityState = state;
  await fire('visibilitychange');
}
export const timeouts = () =>
  [...timers.values()].filter(({ kind }) => kind === 'timeout').map(({ ms }) => ms);
export async function fireTimer(kind = 'timeout') {
  const found = [...timers.entries()].find(([, entry]) => entry.kind === kind);
  if (!found) return false;
  const [id, entry] = found;
  if (kind === 'timeout') timers.delete(id);
  entry.fn();
  await steps();
  return true;
}

export const canvas = await import('../src/canvas/topic-canvas.ts');
const { useTopicSpace } = load(
  '../src/canvas/useTopicSpace.ts',
  {
    '../app/i18n': await import('../src/app/i18n.ts'),
    '../app/saving': await import('../src/app/saving.ts'),
    '../app/topic-spaces': await import('../src/app/topic-spaces.ts'),
    './topic-saving': await import('../src/canvas/topic-saving.ts'),
  },
  { document: globalThis.document },
);

export const note = (id, x = 0, extra = {}) => ({
  id,
  kind: 'free',
  ref_paper_id: null,
  ref_object_id: null,
  label: '',
  title: '便签',
  body_markdown: '正文',
  x,
  y: 0,
  width: null,
  height: null,
  color: null,
  frame_id: null,
  attrs: {},
  ...extra,
});
export const frameRow = (id, extra = {}) => ({
  id,
  title: '框',
  x: 0,
  y: 0,
  width: 520,
  height: 360,
  color: null,
  binding: {},
  ...extra,
});
export const edgeRow = (id, from, to, extra = {}) => ({
  id,
  from_item_id: from,
  to_item_id: to,
  from_side: null,
  to_side: null,
  kind: 'supports',
  label: '',
  attrs: {},
  ...extra,
});

/** As `fetch` does: rejects when the request is given up. */
const ended = (signal) =>
  new Promise((_, reject) => signal?.addEventListener('abort', () => reject(signal.reason)));

const nets = new Map();
const failed = () => new TypeError('Failed to fetch');
globalThis.fetch = async (url, init = {}) => {
  const path = pathOf(url);
  const id = path.split('/')[2];
  const asked = id ? [nets.get(id)] : [...nets.values()].filter((net) => net.open);
  const net = asked[0];
  if (!net) throw failed(); // a canvas of an earlier case
  return net.fetch(init.method ?? 'GET', path, init.body && JSON.parse(init.body), init);
};

/** A canvas on its own server. `rows`: its items, frames, edges. */
export function serve(id, rows, more = {}) {
  timers.clear();
  const server = new StandIn().put({ id, title: '画布', ...rows, ...more }, more.limits);
  const path = `/topic-spaces/${id}`;
  const net = {
    server,
    open: true,
    patches: [],
    /** The requests that went out, in order: get, patch, settle, list. */
    asked: [],
    /** Written, and the answer lost: how many saves. */
    lose: 0,
    down: false,
    /** Called with 'get', 'patch', 'settle' or 'list' before it arrives; may wait or throw. */
    before: async () => {},
    /** What is answered instead, for what `before` is called with. */
    instead: {},
    get space() {
      return server.spaces.get(id);
    },
    row: (key = 'n1', table = 'items') =>
      server.spaces.get(id)[table].find((row) => row.id === key),
    async fetch(method, at, body, init) {
      const what =
        method === 'PATCH' ? 'patch' : method === 'POST' ? 'settle' : at === path ? 'get' : 'list';
      net.asked.push(what);
      if (what === 'patch') net.patches.push({ ...body, keepalive: Boolean(init.keepalive) });
      if (net.down) throw failed();
      await Promise.race([net.before(what), ended(init.signal)]);
      if (net.instead[what]) return asResponse(net.instead[what]);
      const answer = asResponse(await server.request(method, at, body));
      if (what === 'patch' && net.lose > 0) {
        net.lose -= 1;
        throw failed();
      }
      return answer;
    },
    /** As another page would, on the versions there are. */
    async elsewhere(body) {
      const { status, body: answer } = await server.request('PATCH', path, body);
      if (status !== 200) throw new Error(JSON.stringify(answer));
      return answer;
    },
    /** Lets nothing of this kind arrive until the returned function is called. */
    hold(what) {
      let go;
      const wait = new Promise((resolve) => (go = resolve));
      net.before = (asked) => (asked === what ? wait : undefined);
      return () => {
        net.before = async () => {};
        go();
      };
    },
    close: () => void (net.open = false),
  };
  for (const other of nets.values()) other.close();
  nets.set(id, net);
  return net;
}

/** The page with this canvas on it. */
export async function open(id) {
  const host = mount(({ spaceId }) => useTopicSpace(spaceId), { spaceId: id });
  host.render();
  await steps();
  return {
    unmount: () => host.unmount(),
    /** What the page shows now, once its effects have run. */
    now() {
      host.render();
      return host.render();
    },
    change: (update) => host.render().change(update),
    async save() {
      await host.render().saveNow();
      await steps();
      return this.now();
    },
    /** The timers, until nothing waits. */
    async calm() {
      for (let i = 0; i < 10 && timeouts().length; i += 1) await fireTimer();
      return this.now();
    },
  };
}
