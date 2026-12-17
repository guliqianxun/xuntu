import assert from 'node:assert/strict';
import {
  glossComment,
  glossInSidebar,
  startGloss,
  startLookup,
  translateSelection,
} from '../src/reader/selection-gloss.ts';

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });

// The request carries the quote and at most 2000 characters of context.
const sent = [];
const result = await translateSelection('p/1', 'verifier', 'x'.repeat(2500), async (url, init) => {
  sent.push({ url, body: JSON.parse(init.body) });
  return reply(200, { translation: '验证器', terms: [], provider: 'x' });
});
assert.deepEqual(result, { translation: '验证器', terms: [] });
assert.equal(sent[0].url, '/api/papers/p%2F1/translate-selection');
assert.equal(sent[0].body.quote, 'verifier');
assert.equal(sent[0].body.context.length, 2000);
assert.equal(
  'target' in sent[0].body,
  false,
  'follows the interface language unless one is chosen',
);
globalThis.localStorage = { getItem: () => JSON.stringify({ version: 1, translateTo: 'ja' }) };
await translateSelection('p', 'verifier', '', async (url, init) => {
  sent.push({ url, body: JSON.parse(init.body) });
  return reply(200, { translation: '検証器', terms: [] });
});
delete globalThis.localStorage;
assert.equal(sent[1].body.target, 'ja');

// The server's reason reaches the reader: a local-only document, an unconfigured model.
await assert.rejects(
  translateSelection('p', 'q', '', async () =>
    reply(409, { detail: '这篇文档仅限本地，选区不发给模型' }),
  ),
  /仅限本地/,
);
await assert.rejects(
  translateSelection('p', 'q', '', async () => ({
    ok: false,
    status: 502,
    json: async () => {
      throw new Error('not json');
    },
  })),
  /翻译失败 \(502\)/,
);

// A slow answer never replaces a newer selection's state.
let state = null;
const setState = (update) => {
  state = update(state);
};
let releaseFirst;
const first = startGloss(
  { paperId: 'p', quote: 'old', context: '', anchor: 'a1' },
  setState,
  () =>
    new Promise((resolve) => {
      releaseFirst = () => resolve(reply(200, { translation: '旧', terms: [] }));
    }),
);
assert.deepEqual(state, { quote: 'old', anchor: 'a1', translation: { status: 'loading' } });
const second = startGloss(
  { paperId: 'p', quote: 'new', context: '', anchor: 'a2' },
  setState,
  async () =>
    reply(200, { translation: '新', terms: [{ term: 'new', sense: '新的', is_name: false }] }),
);
await second;
releaseFirst();
await first;
assert.equal(state.quote, 'new');
assert.equal(state.translation.status, 'done');
assert.equal(state.translation.result.translation, '新');

// 查 on the same selection keeps the translation beside it; a word of the selection can be the term.
const found = { term: 'new', here_indexed: true, here_count: 1, here: [], library: [], kept: [] };
const lookups = [];
await startLookup(
  { paperId: 'p/1', quote: 'new', anchor: 'a3', term: 'new' },
  setState,
  async (url, init) => {
    lookups.push({ url, body: JSON.parse(init.body) });
    return reply(200, found);
  },
);
assert.equal(lookups[0].url, '/api/papers/p%2F1/lookup-selection');
assert.deepEqual(lookups[0].body, { term: 'new' });
assert.equal(state.translation.result.translation, '新');
assert.equal(state.anchor, 'a3');
assert.deepEqual(state.lookup, { status: 'done', result: found, term: 'new' });
// The PDF reader's own search replaces the server's 本文 part; if it fails the server's stays.
const own = {
  here_indexed: true,
  here_count: 5,
  here: [{ page: 3, block_id: null, snippet: 's' }],
};
await startLookup(
  { paperId: 'p', quote: 'new', anchor: 'a3', here: async () => own },
  setState,
  async () =>
    reply(200, { ...found, here_indexed: false, here_count: 0, library: [{ paper_id: 'x' }] }),
);
assert.equal(state.lookup.result.here_count, 5);
assert.equal(state.lookup.result.here[0].page, 3);
assert.deepEqual(state.lookup.result.library, [{ paper_id: 'x' }]);
await startLookup(
  {
    paperId: 'p',
    quote: 'new',
    anchor: 'a3',
    here: async () => {
      throw new Error('scanned');
    },
  },
  setState,
  async () => reply(200, found),
);
assert.equal(state.lookup.result.here_count, 1);

// 查 on a different selection starts over: the old translation does not follow it.
await startLookup({ paperId: 'p', quote: 'other', anchor: 'a4' }, setState, async () =>
  reply(200, { ...found, term: 'other' }),
);
assert.equal(state.quote, 'other');
assert.equal(state.translation, undefined);
assert.equal(state.lookup.term, 'other');

// A failure lands as an error for the same selection, and a dismissed one stays dismissed.
state = null;
await startGloss({ paperId: 'p', quote: 'q', context: '', anchor: 'a' }, setState, async () =>
  reply(422, { detail: '尚未配置模型' }),
);
assert.deepEqual(state.translation, { status: 'error', message: '尚未配置模型' });
const dismissed = startLookup({ paperId: 'p', quote: 'q', anchor: 'a' }, setState, async () =>
  reply(200, found),
);
state = null;
await dismissed;
assert.equal(state, null);

// 「留」: a word keeps its meaning beside it; a sentence keeps the translation alone.
assert.equal(glossComment(' verifier ', { translation: '验证器', terms: [] }), 'verifier：验证器');
assert.equal(
  glossComment('The benchmark is built upon the Harbor framework.', {
    translation: '译文',
    terms: [],
  }),
  '译文',
);

// The result goes where the reader already looks: asking never opens the sidebar or its tab.
assert.equal(glossInSidebar(1280, true, 'annotations'), true);
assert.equal(glossInSidebar(1280, false, 'annotations'), false, 'a closed sidebar stays closed');
assert.equal(glossInSidebar(1280, true, 'outline'), false, 'another tab is left alone');
// Below 900px the sidebar covers the page, so the result stays under the selection.
assert.equal(glossInSidebar(900, true, 'annotations'), false);

console.log('selection gloss tests passed');
