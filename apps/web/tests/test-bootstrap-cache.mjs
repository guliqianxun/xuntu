// #50: the library home's first state comes in one read (S1), and the list a page last showed
// opens at once, but only for the library it came from (S2).
import assert from 'node:assert/strict';
import { load, mount, plain, requests, settle } from './react-stand-in.mjs';

globalThis.window = Object.assign(new EventTarget(), { setTimeout, clearTimeout });
const gates = load('../src/ui/async-latest.ts', {});
const KEY = 'xuntu:library-snapshot@1';

/** localStorage with an optional quota (characters), so a full store can be shown. */
function storage(quota = Infinity) {
  const items = new Map();
  return {
    items,
    getItem: (key) => (items.has(key) ? items.get(key) : null),
    setItem(key, value) {
      if (String(value).length > quota) throw new Error('QuotaExceededError');
      items.set(key, String(value));
    },
    removeItem: (key) => void items.delete(key),
  };
}

/** A page whose head names the library that served it, as the server writes it ('' = no tag). */
const page = (served) => ({
  querySelector: (selector) =>
    selector === 'meta[name="xuntu-instance"]' && served ? { content: served } : null,
});

/** A fresh copy of the module (its state is per page), reading through `calls`. */
function bootstrapModule(calls, { served = '', store = storage(), localized = new Set() } = {}) {
  const module = load(
    '../src/library/bootstrap.ts',
    {
      '../app/api.ts': { apiRaw: calls.ask },
      '../app/i18n.ts': { localizeResponse: (value) => (localized.add(value), value) },
    },
    { document: page(served), localStorage: store },
  );
  return module;
}
const kept = (instance, papers) => JSON.stringify({ instance, papers });

const answer = async (calls, path, value) => {
  const request = calls.pending.find((item) => item.args[0] === path && !item.done);
  assert.ok(request, `a request for ${path}`);
  request.done = true;
  request.resolve(value);
  await settle();
};
const asked = (calls) => calls.pending.map((item) => item.args[0]);
const fail = async (calls, path) => {
  const request = calls.pending.find((item) => item.args[0] === path && !item.done);
  request.done = true;
  request.reject(new Error('Service Unavailable'));
  await settle();
};

const everything = (instance = 'lib-a') => ({
  instance_id: instance,
  papers: [{ id: 'p1', title: 'Radar', abstract: 'long text' }],
  organization: { version: 3, collections: [{ id: 'c1' }], memberships: [] },
  custom_fields: { version: 2, groups: [], fields: [{ key: 'tags', label: '我的标签' }] },
  rss_summary: { feeds: [{ id: 'f1' }], total_unread: 4 },
  latex_macros: { '\\R': '\\mathbb{R}' },
});
const PARTS = ['papers', 'organization', 'custom_fields', 'rss_summary', 'latex_macros'];

// --- 1. S1: the first read of each part is one shared /api/bootstrap -------------------------
{
  const calls = requests();
  const localized = new Set();
  const boot = bootstrapModule(calls, { localized });
  const own = [];
  const reads = PARTS.map((part) =>
    boot.firstRead(part, () => (own.push(part), Promise.resolve(`own ${part}`))),
  );
  assert.deepEqual(asked(calls), ['/bootstrap'], 'five parts, one request');
  const all = everything();
  await answer(calls, '/bootstrap', all);
  assert.deepEqual(
    await Promise.all(reads),
    PARTS.map((part) => all[part]),
  );
  assert.deepEqual(own, [], 'no part read its own endpoint');
  assert.ok(!localized.has(all.custom_fields), 'field labels are user data: read raw');
  for (const part of PARTS.filter((part) => part !== 'custom_fields')) {
    assert.ok(localized.has(all[part]), `${part} is translated as its own endpoint would be`);
  }
  // After it landed, the bootstrap is stale: every read goes to the part's own endpoint.
  assert.equal(await boot.firstRead('papers', async () => 'fresh'), 'fresh', 'a second read');
  assert.deepEqual(asked(calls), ['/bootstrap'], 'and nothing is read again from the bootstrap');
}
{
  // A part first read only after the bootstrap landed (a library opened later) reads its own.
  const calls = requests();
  const boot = bootstrapModule(calls);
  const papers = boot.firstRead('papers', async () => 'own papers');
  assert.equal(
    await boot.firstRead('papers', async () => 'own again'),
    'own again',
    'a second read',
  );
  await answer(calls, '/bootstrap', everything());
  assert.deepEqual(plain(await papers), everything().papers);
  const late = await boot.firstRead('organization', async () => 'own organization');
  assert.equal(late, 'own organization', 'a first read after the bootstrap landed');
  assert.deepEqual(asked(calls), ['/bootstrap']);
}
{
  // The bootstrap failing (an older server, a restart): each part falls back to its own endpoint.
  const calls = requests();
  const boot = bootstrapModule(calls);
  const reads = PARTS.map((part) => boot.firstRead(part, async () => `own ${part}`));
  calls.pending[0].reject(new Error('Not Found'));
  assert.deepEqual(
    await Promise.all(reads),
    PARTS.map((part) => `own ${part}`),
  );
}

// --- 2. S2: the kept list, bound to its library ------------------------------------------------
{
  // Which library a list came from unknown (no tag, no bootstrap): none is kept, nor an older one.
  const store = storage();
  store.setItem(KEY, kept('lib-a', [{ id: 'stale' }]));
  bootstrapModule(requests(), { store }).keepPapers([{ id: 'p0' }]);
  assert.equal(store.items.size, 0, 'an older list that can no longer be kept current is dropped');
}
{
  const calls = requests();
  const store = storage();
  const boot = bootstrapModule(calls, { served: 'lib-a', store });
  boot.keepPapers([{ id: 'p0' }]);
  assert.equal(kept('lib-a', [{ id: 'p0' }]), store.getItem(KEY), 'the page names the library');
  const papers = boot.firstRead('papers', async () => []);
  await answer(calls, '/bootstrap', everything('lib-a'));
  boot.keepPapers(await papers);
  assert.deepEqual(JSON.parse(store.getItem(KEY)), {
    instance: 'lib-a',
    papers: [{ id: 'p1', title: 'Radar' }],
  });
  assert.deepEqual(plain(boot.savedPapers()), [{ id: 'p1', title: 'Radar' }], 'kept light');
  assert.equal(boot.savedPapers('lib-b'), null, 'another library never sees it');
  assert.equal(store.items.size, 0, 'and it is dropped at once');
  boot.keepPapers([{ id: 'p1' }]);
  assert.equal(
    boot.savedPapers(''),
    null,
    'an unknown library (a page without the tag) is not trusted',
  );
  // Only the row's own abstract is left out: a field the user named "abstract" stays.
  const field = { custom_fields: { abstract: { value: 'mine', source: 'manual' } } };
  boot.keepPapers([{ id: 'p3', abstract: 'long text', ...field }]);
  assert.deepEqual(JSON.parse(store.getItem(KEY)).papers, [{ id: 'p3', ...field }]);

  // Too large, or no room: skipped, and an older list is dropped rather than shown.
  boot.keepPapers([{ id: 'p1' }]);
  boot.keepPapers([{ id: 'p1', title: 'x'.repeat(boot.SNAPSHOT_LIMIT) }]);
  assert.equal(store.items.size, 0, 'a list over the limit is not kept');
}
{
  const calls = requests();
  const full = storage(200);
  full.items.set(KEY, JSON.stringify({ instance: 'lib-a', papers: [] }));
  const boot = bootstrapModule(calls, { store: full });
  const papers = boot.firstRead('papers', async () => []);
  await answer(calls, '/bootstrap', everything('lib-a'));
  boot.keepPapers([...(await papers), { id: 'p2', title: 'y'.repeat(300) }]);
  assert.equal(full.items.size, 0, 'a full store drops the older list');
  // No storage at all (blocked by the browser): the page opens without a kept list.
  const blocked = load(
    '../src/library/bootstrap.ts',
    { '../app/api.ts': { apiRaw: calls.ask }, '../app/i18n.ts': { localizeResponse: (v) => v } },
    {
      document: page('lib-a'),
      get localStorage() {
        throw new Error('SecurityError');
      },
    },
  );
  assert.equal(blocked.savedPapers(), null);
  blocked.keepPapers([{ id: 'p1' }]);
  // A store that refuses every write, even removing: keeping fails quietly, the page goes on.
  const refuse = () => {
    throw new Error('SecurityError');
  };
  const readOnly = { getItem: () => null, setItem: refuse, removeItem: refuse };
  const strict = bootstrapModule(requests(), { served: 'lib-a', store: readOnly });
  assert.doesNotThrow(() => strict.keepPapers([{ id: 'p1' }]));
}

// --- 3. The library hooks: the kept list first, then one read for all of them -----------------
function library({ served, store }) {
  const calls = requests();
  const boot = bootstrapModule(calls, { served, store });
  const data = load('../src/library/useLibraryData.ts', {
    '../app/api': { api: calls.ask },
    '../ui/async-latest': gates,
    './bootstrap': boot,
    './library-state': { getCachedOrganization: () => null, setCachedOrganization: () => {} },
    './rss-types': { RSS_CHANGED_EVENT: 'xuntu:rss-changed' },
  });
  const fields = load('../src/library/custom-fields.ts', {
    '../app/api.ts': { apiRaw: calls.ask },
    './bootstrap.ts': boot,
    './library-state.ts': { DATA_MIGRATION_EVENT: 'xuntu:data-migration', numericYear: () => null },
  });
  return { calls, data, fields };
}
const quiet = () => {}; // one function, so `refresh` keeps its identity across renders
{
  const store = storage();
  store.setItem(KEY, kept('lib-a', [{ id: 'kept' }]));
  const { calls, data, fields } = library({ served: 'lib-a', store });
  const papers = mount(() => data.usePapers(quiet), {});
  const shown = papers.render();
  assert.deepEqual(plain(shown.papers), [{ id: 'kept' }], 'the kept list shows before any answer');
  assert.equal(shown.papersLoaded, false, 'but it is not yet the library as it is now');
  const org = mount(() => data.useOrganization(0, quiet), {});
  org.render();
  const rss = mount(() => data.useRssSummary(), {});
  rss.render();
  const schema = mount(() => fields.useCustomFieldSchema(), {});
  schema.render();
  assert.deepEqual(asked(calls), ['/bootstrap'], 'the library home opens with one read');

  const all = everything('lib-a');
  await answer(calls, '/bootstrap', all);
  const now = papers.render();
  assert.deepEqual(plain(now.papers), plain(all.papers), 'the answer replaces the kept list');
  assert.equal(now.papersLoaded, true);
  assert.equal(org.render().organization.version, 3);
  assert.equal(rss.render().rssSummary.total_unread, 4);
  assert.equal(schema.render().version, 2);
  assert.deepEqual(JSON.parse(store.getItem(KEY)).papers, [{ id: 'p1', title: 'Radar' }]);

  // Refreshing reads each part's own endpoint again.
  void papers.render().refresh();
  assert.equal(asked(calls).at(-1), '/papers');
  papers.unmount();
  org.unmount();
  rss.unmount();
  schema.unmount();
}
{
  // S2: another data directory behind the same address: its kept list never shows.
  const store = storage();
  store.setItem(KEY, kept('lib-a', [{ id: 'from-a' }]));
  const { calls, data } = library({ served: 'lib-b', store });
  const papers = mount(() => data.usePapers(quiet), {});
  assert.deepEqual(plain(papers.render().papers), [], "library A's list is not shown for B");
  assert.equal(store.getItem(KEY), null, 'and is dropped at once');
  await answer(calls, '/bootstrap', everything('lib-b'));
  assert.equal(JSON.parse(store.getItem(KEY)).instance, 'lib-b');
  papers.unmount();
}
{
  // A refresh while the bootstrap is on its way: the newer answer stays, the late one is dropped.
  const store = storage();
  const { calls, data } = library({ served: 'lib-a', store });
  const papers = mount(() => data.usePapers(quiet), {});
  papers.render();
  void papers.render().refresh();
  await answer(calls, '/papers', [{ id: 'newer' }]);
  await answer(calls, '/bootstrap', everything('lib-a'));
  assert.deepEqual(
    plain(papers.render().papers),
    [{ id: 'newer' }],
    'the late bootstrap is dropped',
  );
  assert.deepEqual(
    JSON.parse(store.getItem(KEY)).papers,
    [{ id: 'newer' }],
    'and the newer is kept',
  );
  papers.unmount();
}
{
  // The bootstrap failing: the list each own read returns is still kept, under the page's library.
  const store = storage();
  store.setItem(KEY, kept('lib-a', [{ id: 'deleted since' }]));
  const { calls, data } = library({ served: 'lib-a', store });
  const papers = mount(() => data.usePapers(quiet), {});
  papers.render();
  await fail(calls, '/bootstrap');
  await answer(calls, '/papers', [{ id: 'now' }]);
  assert.deepEqual(plain(papers.render().papers), [{ id: 'now' }]);
  assert.equal(store.getItem(KEY), kept('lib-a', [{ id: 'now' }]), 'the deleted paper is not kept');
  void papers.render().refresh();
  await answer(calls, '/papers', [{ id: 'now' }, { id: 'added' }]);
  assert.equal(JSON.parse(store.getItem(KEY)).papers.length, 2, 'nor is a later refresh lost');
  papers.unmount();
}

console.log('Bootstrap and kept-list checks passed');
