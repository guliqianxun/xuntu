// #36 S3: a late answer never overwrites a newer one, and nothing is written after unmount.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as themePalette from '../src/app/theme-palette.ts';
import * as xunzhiGrowth from '../src/app/xunzhi-growth.ts';

// --- A React stand-in: hooks keep slots per mount, effects honour their deps ------------------
let active = null;
const react = {
  useState: (initial) => active.useState(initial),
  useRef: (initial) => active.useRef(initial),
  useMemo: (factory, deps) => active.useMemo(factory, deps),
  useCallback: (callback, deps) => active.useMemo(() => callback, deps),
  useEffect: (effect, deps) => active.useEffect(effect, deps),
  useSyncExternalStore: (_subscribe, snapshot) => snapshot(),
};
const jsx = (type, props, key) => ({ type, props, key });
const changed = (before, after) =>
  !before || !after || after.some((value, index) => !Object.is(value, before[index]));

function mount(component, props) {
  const slots = [];
  const effects = new Set();
  const late = [];
  let queued = [];
  let cursor = 0;
  let mounted = true;
  const hooks = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [
        slots[index],
        (value) => {
          if (!mounted) return void late.push(index);
          slots[index] = typeof value === 'function' ? value(slots[index]) : value;
        },
      ];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
    useMemo(factory, deps) {
      const index = cursor++;
      if (!slots[index] || changed(slots[index].deps, deps)) {
        slots[index] = { deps, value: factory() };
      }
      return slots[index].value;
    },
    useEffect(effect, deps) {
      const index = cursor++;
      const before = slots[index];
      if (before && !changed(before.deps, deps)) return;
      effects.add(index);
      slots[index] = { deps, cleanup: before?.cleanup };
      queued.push(() => {
        slots[index].cleanup?.();
        slots[index].cleanup = effect();
      });
    },
  };
  return {
    props,
    /** State set after unmount, by slot. */
    late,
    render() {
      active = hooks;
      cursor = 0;
      const output = component(this.props);
      active = null;
      const run = queued;
      queued = [];
      for (const effect of run) effect();
      return output;
    },
    unmount() {
      mounted = false;
      for (const index of effects) slots[index].cleanup?.();
    },
  };
}

function load(file, deps) {
  const url = new URL(file, import.meta.url);
  const { outputText } = ts.transpileModule(readFileSync(url, 'utf8'), {
    fileName: url.pathname,
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  });
  const module = { exports: {} };
  runInNewContext(outputText, {
    module,
    exports: module.exports,
    console,
    window: globalThis.window,
    URLSearchParams,
    require: (name) => {
      if (name === 'react') return react;
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
      if (name in deps) return deps[name];
      throw new Error(`Unexpected dependency ${name} in ${file}`);
    },
  });
  return module.exports;
}

function elements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(elements);
  return [node, ...elements(node.props?.children)];
}
const settle = () => new Promise((resolve) => setImmediate(resolve));
/** Requests answered by hand, in any order. */
function requests() {
  const pending = [];
  const ask = (...args) =>
    new Promise((resolve, reject) => pending.push({ args, resolve, reject }));
  return { pending, ask };
}
const plain = (value) => JSON.parse(JSON.stringify(value));

globalThis.window = Object.assign(new EventTarget(), {
  matchMedia: () => ({ matches: false }),
  setTimeout,
  clearTimeout,
});
const gates = load('../src/ui/async-latest.ts', {});

// --- 1. The gate -------------------------------------------------------------------------------
{
  const gate = gates.createLatestGate();
  const older = gate.take();
  const newer = gate.take();
  assert.equal(older(), false, 'a newer request makes the older one stale');
  assert.equal(newer(), true);
  const a = gate.take('a');
  const b = gate.take('b');
  assert.ok(a() && b() && newer(), 'keys race separately');
  gate.close();
  assert.ok(!a() && !b() && !newer(), 'nothing lands after close');
  gate.open();
  assert.equal(newer(), false, 'a request from before the close stays stale after reopening');
  assert.equal(gate.take()(), true);
  const before = gate.take('p1');
  gate.reset();
  assert.equal(before(), false, 'reset makes every request so far stale');
  assert.equal(gate.take('p1')(), true, 'and leaves the gate open');
}

// --- 2. Settings → background: the wallpaper list -----------------------------------------------
{
  const lists = requests();
  const reconciled = [];
  const wallpapers = { add: async () => undefined, remove: async () => undefined };
  const { AppearanceSettings } = load('../src/app/AppearanceSettings.tsx', {
    '../ui': { ChoiceCardGroup: 'choice-card-group', SectionBlock: 'section-block' },
    './BrandMarks': { XuntuBrandMark: 'brand-mark' },
    './app-preferences': {
      missingImagesVersion: () => 0,
      shownBackground: () => ({ kind: 'image' }),
      subscribeMissingImages: () => () => undefined,
    },
    './appearance-backgrounds': {
      listBackgrounds: lists.ask,
      addWallpaper: (...args) => wallpapers.add(...args),
      removeWallpaper: (...args) => wallpapers.remove(...args),
      reconcileWallpapers: (library) => reconciled.push(library.items.map((item) => item.id)),
    },
    '../ui/async-latest': gates,
    './theme-palette': themePalette,
  });
  const theme = {
    ...themePalette.DEFAULT_THEME_SPEC,
    backgroundMode: 'image',
    backgroundImageId: 'new',
  };
  const shell = mount(AppearanceSettings, { theme, onChange: () => undefined });
  const sectionOf = (tree) => elements(tree).find((node) => node.type.name === 'BackgroundSection');
  const library = (over = {}) => ({ items: [], max_count: 12, ...over });
  const wallpaper = (id) => ({ id, url: `/api/backgrounds/${id}`, size: 1, created_at: '' });
  const shown = (nodes) =>
    elements(nodes)
      .filter((node) => node.props?.className === 'appearance-wallpaper')
      .map((node) => node.key);

  // A slow first list, then an upload: its list comes back first, the old one after.
  const section = mount(sectionOf(shell.render()).type, sectionOf(shell.render()).props);
  section.render();
  assert.equal(lists.pending.length, 1, 'the list loads on open');
  const upload = elements(section.render()).find((node) => node.props?.type === 'file');
  upload.props.onChange({ target: { files: [{ name: 'new.png' }], value: 'x' } });
  await settle();
  assert.equal(lists.pending.length, 2, 'an upload reads the list again');
  lists.pending[1].resolve(library({ items: [wallpaper('new')] }));
  await settle();
  assert.deepEqual(shown(section.render()), ['new']);
  lists.pending[0].resolve(library());
  await settle();
  assert.deepEqual(shown(section.render()), ['new'], 'the late, older list is dropped');
  assert.deepEqual(
    plain(reconciled),
    [['new']],
    'the older list never marks the new wallpaper missing',
  );

  // Closing settings while the list is still on its way.
  const closing = mount(sectionOf(shell.render()).type, sectionOf(shell.render()).props);
  closing.render();
  closing.unmount();
  lists.pending.at(-1).resolve(library({ items: [wallpaper('later')] }));
  await settle();
  assert.deepEqual(closing.late, [], 'nothing is set after the section closes');
  assert.equal(reconciled.length, 1, 'nor is a closed dialog reconciled');

  // Closing settings while an upload or a removal is on its way: nothing is set, nothing re-read.
  const fileInput = (nodes) => elements(nodes).find((node) => node.props?.type === 'file');
  const byClass = (nodes, name) =>
    elements(nodes).find((node) => node.props?.className?.split(' ').includes(name));
  const actions = [
    ['an upload', 'add', (s) => fileInput(s.render()).props.onChange({ target: { files: [{}] } })],
    [
      'a removal',
      'remove',
      (s) => {
        byClass(s.render(), 'appearance-wallpaper-remove').props.onClick();
        byClass(s.render(), 'is-confirm').props.onClick();
      },
    ],
  ];
  for (const [what, kind, start] of actions) {
    for (const outcome of ['resolve', 'reject']) {
      const mutation = requests();
      wallpapers[kind] = mutation.ask;
      const s = mount(sectionOf(shell.render()).type, sectionOf(shell.render()).props);
      s.render();
      lists.pending.at(-1).resolve(library({ items: [wallpaper('w1')] }));
      await settle();
      const reads = lists.pending.length;
      start(s);
      assert.equal(mutation.pending.length, 1, `${what} started`);
      s.unmount();
      if (outcome === 'resolve') mutation.pending[0].resolve();
      else mutation.pending[0].reject(new Error('failed'));
      await settle();
      assert.deepEqual(s.late, [], `${what} that ${outcome}s after close sets nothing`);
      assert.equal(lists.pending.length, reads, `${what} after close does not read the list again`);
    }
  }
}

// --- 3. Library: the organization, the subscription summary and a paper's assets -------------
{
  const calls = requests();
  const data = load('../src/library/useLibraryData.ts', {
    '../app/api': { api: calls.ask },
    '../ui/async-latest': gates,
    './library-state': {
      getCachedOrganization: () => null,
      setCachedOrganization: () => undefined,
    },
    './rss-types': { RSS_CHANGED_EVENT: 'xuntu:rss-changed' },
  });
  const answer = async (path, value) => {
    const index = calls.pending.findIndex((item) => item.args[0] === path && !item.done);
    assert.ok(index >= 0, `a request for ${path}`);
    calls.pending[index].done = true;
    calls.pending[index].resolve(value);
    await settle();
  };
  const older = (path) => calls.pending.find((item) => item.args[0] === path && !item.done);

  // The organization: a refresh, then another (a new refresh key); the second answers first.
  const errors = [];
  const onError = (message) => errors.push(message);
  const org = mount((props) => data.useOrganization(props.refreshKey, onError), { refreshKey: 0 });
  org.render();
  org.props = { refreshKey: 1 };
  org.render();
  const first = older('/organization');
  first.done = true;
  await answer('/organization', { version: 2, collections: [], memberships: [] });
  first.resolve({ version: 1, collections: [], memberships: [] });
  await settle();
  assert.equal(org.render().organization.version, 2, 'the late, older organization is dropped');
  // A saved organization outranks a refresh that was already on its way.
  org.props = { refreshKey: 2 };
  org.render();
  org.render().saveOrganization({ version: 5, collections: [], memberships: [] });
  await answer('/organization', { version: 3, collections: [], memberships: [] });
  assert.equal(org.render().organization.version, 5, 'a stale refresh does not undo a save');
  org.props = { refreshKey: 3 };
  org.render();
  org.unmount();
  calls.pending
    .find((item) => item.args[0] === '/organization' && !item.done)
    .reject(new Error('offline'));
  await settle();
  assert.deepEqual(org.late, [], 'nothing is set after the library closes');
  assert.ok(!errors.includes('offline'), 'nor is a closed library told of the failure');
  const saved = mount(() => data.useOrganization(0, onError), {});
  const save = saved.render().saveOrganization;
  saved.unmount();
  errors.length = 0;
  save({ version: 9, collections: [], memberships: [] }); // a batch filing that ends after close
  assert.deepEqual(saved.late, [], 'a save that lands after close sets nothing');
  assert.deepEqual(errors, [], "nor clears a closed library's error");

  // The subscription summary: two reads answer out of order.
  const rss = mount(() => data.useRssSummary(), {});
  rss.render();
  rss.render().refreshRssFeeds();
  const firstFeeds = older('/rss/feeds');
  firstFeeds.done = true;
  await answer('/rss/feeds', { feeds: [{ id: 'b' }], total_unread: 2 });
  firstFeeds.resolve({ feeds: [{ id: 'a' }], total_unread: 1 });
  await settle();
  assert.equal(rss.render().rssSummary.total_unread, 2, 'the late, older summary is dropped');
  rss.unmount();
  window.dispatchEvent(new Event('xuntu:rss-changed'));
  assert.equal(older('/rss/feeds'), undefined, 'a closed library stops listening');

  // A paper's assets: two reads of one paper answer out of order; another paper is not held up.
  const ids = new Set(['p1', 'p2']);
  const assets = mount(() => data.usePaperAssets(ids), {});
  assets.render().fetchAssetsTree('p1');
  assets.render().fetchAssetsTree('p1');
  assets.render().fetchAssetsTree('p2');
  const p1 = '/papers/p1/assets-tree';
  const staleTree = older(p1);
  staleTree.done = true;
  await answer(p1, { total: 'new' });
  await answer('/papers/p2/assets-tree', { total: 'p2' });
  staleTree.resolve({ total: 'old' });
  await settle();
  assert.deepEqual(
    plain(assets.render().assetsByPaper),
    { p1: { total: 'new' }, p2: { total: 'p2' } },
    'the late, older tree is dropped; each paper keeps its own',
  );
  assert.equal(assets.render().loadingAssets.size, 0);
  // A deletion clears the trees: one already on its way (with the deleted child) is dropped too.
  assets.render().fetchAssetsTree('p1');
  assets.render().clearAssets();
  await answer(p1, { total: 'with the deleted child' });
  assert.deepEqual(
    plain(assets.render().assetsByPaper),
    {},
    'a tree from before a deletion is dropped',
  );
  assert.equal(assets.render().loadingAssets.size, 0, 'and its row stops loading');
  assets.render().fetchAssetsTree('p1');
  assets.unmount();
  await answer(p1, { total: 'after' });
  assert.deepEqual(assets.late, [], 'nothing is set after the library closes');

  // The documents themselves: refreshes overlap (a parse poll every 2.5 s, a change in between).
  const papers = mount(() => data.usePapers(onError), {});
  papers.render();
  papers.render().refresh();
  const firstPapers = older('/papers');
  firstPapers.done = true;
  await answer('/papers', [{ id: 'new' }]);
  firstPapers.resolve([{ id: 'old' }]);
  await settle();
  const listed = papers.render();
  assert.deepEqual(plain(listed.papers), [{ id: 'new' }], 'the late, older list is dropped');
  assert.equal(listed.papersLoaded, true);
  papers.render().refresh();
  papers.unmount();
  await answer('/papers', [{ id: 'after' }]);
  assert.deepEqual(papers.late, [], 'nothing is set after close');
}

// --- 4. Footprints: 寻之's recall ----------------------------------------------------------------
{
  const calls = requests();
  const footprints = { load: () => new Promise(() => undefined) };
  const { FootprintsPane } = load('../src/library/FootprintsPane.tsx', {
    '../app/api': { api: calls.ask },
    './XunzhiRecall': { RecallCard: 'recall-card' },
    '../app/BrandMarks': { BrandLoadingBlock: 'loading' },
    '../app/XunzhiFigure': { XunzhiCart: 'cart' },
    '../app/i18n': { currentLocale: () => 'zh' },
    '../app/useXunzhiGrowth': { loadFootprints: () => footprints.load() },
    '../app/xunzhi-growth': xunzhiGrowth,
    '../ui/async-latest': gates,
    '../reader/reading-time': { IDLE_LIMIT_MS: 1 },
    '../ui': { SegmentedTabs: 'tabs' },
    './footprints.css': {},
  });
  const quote = (key) => ({ key, paper_id: key, zotero: false });
  const recall = (key) => ({ quotes: [quote(key)], counts: { native: 1, zotero: 0 } });
  const pane = mount(FootprintsPane, {
    preferences: { showXunzhiGrowth: true, recallQuotes: true, recallZotero: true },
    onPreferencesChange: () => undefined,
    onOpenPaper: () => undefined,
    onClose: () => undefined,
    refreshKey: 0,
  });
  pane.render();
  pane.props = { ...pane.props, refreshKey: 1 }; // 「刷新」
  pane.render();
  const reads = calls.pending.filter((item) => item.args[0].startsWith('/analytics/recall?'));
  assert.equal(reads.length, 2);
  reads[1].resolve(recall('newer'));
  await settle();
  pane.render();
  reads[0].resolve(recall('older'));
  await settle();
  pane.render();
  const mentioned = calls.pending
    .filter((item) => item.args[0] === '/analytics/recall/mention')
    .map((item) => JSON.parse(item.args[1].body).key);
  assert.deepEqual(mentioned, ['newer'], 'a late, older recall is neither shown nor recorded');
  pane.props = { ...pane.props, refreshKey: 2 };
  pane.render();
  pane.unmount();
  calls.pending.at(-1).resolve(recall('closed'));
  await settle();
  assert.deepEqual(pane.late, [], 'nothing is set after the pane closes');

  // 「清空它的记性」 answered after the pane closed: the recall is not read again.
  footprints.load = async () => ({
    today: '2026-12-20',
    cart: { size: 'cart', books: 0, depths: { read: 0, noted: 0, judged: 0 } },
    books: [],
    shelves: [],
    road: { days: [], read_days: 0 },
    this_week: { read_days: 0, seconds: 0 },
    timed_since: null,
    weeks: [],
    resting: false,
  });
  const forgetting = mount(FootprintsPane, { ...pane.props, refreshKey: 0 });
  forgetting.render();
  calls.pending.at(-1).resolve(recall('shown'));
  await settle();
  const forget = elements(forgetting.render()).find(
    (node) => node.props?.onClick?.name === 'forgetAll',
  );
  assert.ok(forget, 'the pane offers 清空它的记性');
  forget.props.onClick();
  forgetting.unmount();
  const readsBefore = calls.pending.filter((item) => item.args[0].startsWith('/analytics/recall?'));
  calls.pending.find((item) => item.args[1]?.method === 'DELETE').resolve();
  await settle();
  const readsAfter = calls.pending.filter((item) => item.args[0].startsWith('/analytics/recall?'));
  assert.equal(
    readsAfter.length,
    readsBefore.length,
    'a closed pane does not read the recall again',
  );
}

console.log('Async latest-only guards passed');
