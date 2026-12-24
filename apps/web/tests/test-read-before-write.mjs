// #85: until what is saved has been read, nothing may be written over it. A read that failed or has
// not come back yet is "not known", never "empty": the claims, board and notes of a document, and
// its ink strokes, are both saved as a whole, so one stroke on a blank copy wiped the rest.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as guideModule from '../src/guide/reading-guide.ts';
import * as exampleModule from '../src/guide/reading-guide-example.ts';
import * as graphModule from '../src/guide/reading-graph.ts';
import { drawn, load, mount, plain, settle } from './react-stand-in.mjs';

const { emptyGuide, blankClaim, createInboxItem, GUIDE_DRAFT_PREFIX, LEGACY_GUIDE_PREFIX } =
  guideModule;

const failures = [];
async function criterion(name, check) {
  try {
    await check();
  } catch (error) {
    failures.push(`${name}: ${error.message.split('\n').slice(0, 12).join('\n')}`);
  }
}
const rest = async () => {
  for (let i = 0; i < 12; i += 1) await settle();
};
const words = (node) => {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(words).join('');
  return words(node.props?.children);
};
/** What is on screen: nothing under a `hidden` parent. */
const shown = (node) => {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(shown);
  if (node.props?.hidden) return [];
  return [node, ...shown(node.props?.children)];
};
const target = () => {
  const handlers = new Map();
  return {
    visibilityState: 'visible',
    addEventListener: (type, fn) =>
      handlers.set(type, (handlers.get(type) ?? new Set()).add(fn)) && undefined,
    removeEventListener: (type, fn) => void handlers.get(type)?.delete(fn),
    fire: (type, event = {}) => [...(handlers.get(type) ?? [])].forEach((fn) => fn(event)),
  };
};
function memory(entries = {}) {
  const map = new Map(Object.entries(entries));
  const size = () => [...map].reduce((sum, [key, value]) => sum + key.length + value.length, 0);
  return {
    /** Characters it holds before it refuses, as a full browser store does. */
    limit: Infinity,
    size,
    map,
    get length() {
      return map.size;
    },
    key: (index) => [...map.keys()][index] ?? null,
    getItem: (key) => map.get(key) ?? null,
    setItem(key, value) {
      const before = map.has(key) ? key.length + map.get(key).length : 0;
      if (size() - before + key.length + String(value).length > this.limit)
        throw new Error('QuotaExceededError');
      map.set(key, String(value));
    },
    removeItem: (key) => void map.delete(key),
  };
}

// --- Claims, board, notes -----------------------------------------------------------------------
const SHA = 'sha-1';
const DRAFT = `${GUIDE_DRAFT_PREFIX}paper-1:${SHA}`;

/** A document that has been worked on: two claims, a board with a line, a note, a judgement. */
function workedOn() {
  const claims = [1, 2].map((n) => ({ ...blankClaim(1), id: `claim-${n}`, title: `Claim ${n}` }));
  const node = { kind: 'note', x: 0, y: 0, width: 280, height: 160, markdown: '', color: 'teal' };
  return {
    ...emptyGuide(SHA),
    claims,
    recall: 'saved judgement',
    inbox: [{ ...createInboxItem({ kind: 'observation', body: 'saved note' }), id: 'note-1' }],
    objectCanvas: {
      version: 1,
      viewport: { panX: 0, panY: 0, zoom: 1 },
      nodes: [
        { ...node, id: 'card-1', title: 'Card 1' },
        { ...node, id: 'card-2', title: 'Card 2' },
      ],
      edges: [{ id: 'edge-1', fromNode: 'card-1', toNode: 'card-2', kind: 'supports', label: '' }],
    },
  };
}
const holds = (guide) => ({
  claims: guide.claims.map((c) => c.id).filter((id) => /^claim-\d$/.test(id)),
  cards: (guide.objectCanvas?.nodes ?? []).map((n) => n.id).filter((id) => /^card-/.test(id)),
  edges: guide.objectCanvas?.edges.length ?? 0,
  recall: guide.recall,
  savedNote: (guide.inbox ?? []).some((item) => item.id === 'note-1'),
});
const ALL = holds(workedOn());

/** The same content with its keys in another order, as the server gives it back. */
const reordered = (value) =>
  Array.isArray(value)
    ? value.map(reordered)
    : value && typeof value === 'object'
      ? Object.fromEntries(
          Object.entries(value)
            .reverse()
            .map(([key, item]) => [key, reordered(item)]),
        )
      : value;

/** The panel over a server whose reads are answered by hand. */
function openGuide({ saved = null, storage = memory(), server = null } = {}) {
  // Handed in: another tab over the same library.
  server ??= {
    version: saved ? 1 : 0,
    guide: saved,
    puts: [],
    reads: [],
    migrated: [],
    down: false,
    /** What becomes of the answer to a save that did get through: 'late' or 'lost'. */
    answers: 'arrive',
  };
  const answer = (status, body) => ({
    ok: status < 400,
    status,
    statusText: '',
    json: async () => structuredClone(body),
  });
  const envelope = () => ({
    exists: server.guide !== null,
    version: server.version,
    updated_at: null,
    guide: reordered(server.guide),
  });
  const window = {
    ...target(),
    fetch: async (url, init = {}) => {
      if (url === '/api/reading-guides/migrate') {
        server.migrated.push(...JSON.parse(init.body).items.map((item) => item.paper_id));
        return answer(200, { migrated: [], already_exists: [], skipped: [] });
      }
      assert.equal(url, '/api/papers/paper-1/reading-guide');
      if ((init.method || 'GET') === 'GET')
        return new Promise((resolve, reject) =>
          server.reads.push({
            ok: () => resolve(answer(200, envelope())),
            fail: () => resolve(answer(503, { detail: 'synthetic outage' })),
            drop: () => reject(new TypeError('Failed to fetch')),
          }),
        );
      const body = JSON.parse(init.body);
      server.puts.push(body);
      if (server.down) return answer(503, { detail: 'synthetic outage' });
      if (body.base_version !== server.version) return answer(409, { detail: 'conflict' });
      server.version += 1;
      server.guide = body.guide;
      if (server.answers === 'late') return new Promise(() => {});
      if (server.answers === 'lost') {
        server.answers = 'arrive';
        return answer(502, { detail: 'synthetic gateway' });
      }
      return answer(200, envelope());
    },
  };
  const downloads = [];
  const document = {
    ...target(),
    createElement: () => ({
      click() {
        downloads.push({ name: this.download, text: this.href });
      },
    }),
  };
  const { ReadingGuide } = load(
    '../src/guide/ReadingGuide.tsx',
    {
      './reading-guide': guideModule,
      './reading-guide-example': exampleModule,
      './reading-graph': graphModule,
      './ReadingSourcePreview': { ReadingSourcePreview: 'source-preview' },
      './ArrangeMenu': { ArrangeMenu: 'arrange-menu' },
      './FrameworkReview': { FrameworkReview: 'framework-review' },
      './ReadingRelationGraph': { ReadingRelationGraph: 'relation-graph' },
      '../reader/ReaderIcon': { ReaderIcon: 'icon' },
      '../app/usage': { track: () => {} },
      '../app/SendToCanvas': { askSendToCanvas: () => {} },
    },
    {
      window,
      document,
      localStorage: storage,
      structuredClone,
      AbortController,
      crypto,
      Error,
      Blob: class {
        constructor(parts) {
          this.text = parts.join('');
        }
      },
      URL: { createObjectURL: (blob) => blob.text, revokeObjectURL() {} },
      setTimeout,
    },
  );
  const protections = [];
  const panel = mount(ReadingGuide, {
    paperId: 'paper-1',
    sourceSha256: SHA,
    title: 'Synthetic',
    pageCount: 4,
    page: 1,
    tab: 'framework',
    onTabChange() {},
    onClose() {},
    onOpenSource() {},
    onProtectionChange: (blocked) => protections.push(blocked),
    pdf: null,
    outline: 'chapters',
    objectStreamComponent: 'object-stream',
    infiniteCanvasComponent: 'object-canvas',
  });
  panel.render();
  /** Draws until nothing changes any more. */
  const draw = async () => {
    for (let i = 0; i < 6; i += 1) {
      await rest();
      panel.refresh();
    }
  };
  return {
    server,
    storage,
    window,
    document,
    protections,
    downloads,
    draw,
    unmount: () => panel.unmount(),
    async send(props) {
      panel.props = { ...panel.props, ...props };
      panel.render();
      await draw();
    },
    /** Types into 综合判断, whether or not it is on screen: the way in itself must be shut. */
    write(text) {
      const field = drawn(panel.last).find(
        (node) => node.type === 'textarea' && /综合判断/.test(node.props['aria-label']),
      );
      field.props.onChange({ target: { value: text } });
      panel.refresh();
    },
    note(body) {
      const item = { ...createInboxItem({ kind: 'observation', body }), id: `note-${body}` };
      const { notes, onNotesChange } = this.stream().props;
      onNotesChange([item, ...(notes ?? [])]);
      panel.refresh();
    },
    claim: (text) =>
      draw().then(() => {
        panel.props = {
          ...panel.props,
          incomingAnnotationClaim: { id: `ask-${text}`, annotations: [highlight('h', text)] },
        };
        panel.render();
        return draw();
      }),
    banner: () =>
      words(
        shown(panel.last).find((node) => node.props?.className === 'reading-legacy-banner') ?? null,
      ),
    banners: () =>
      shown(panel.last).filter((node) => node.props?.className === 'reading-legacy-banner').length,
    stream: () => shown(panel.last).find((node) => node.type === 'object-stream'),
    text: () =>
      shown(panel.last)
        .filter((n) => typeof n.type === 'string')
        .map((n) => n.props?.children)
        .map(words)
        .join(' '),
    button: (name) =>
      shown(panel.last).find((node) => node.type === 'button' && words(node).includes(name)),
  };
}
const drafts = (storage) => [...storage.map.keys()].filter((key) => key.startsWith(DRAFT));
const highlight = (id, text) => ({
  id,
  type: 'highlight',
  text,
  color: '#ffd400',
  sortIndex: '0',
  position: { pageIndex: 0, rects: [[1, 2, 30, 40]] },
});

for (const how of ['fail', 'drop']) {
  await criterion(`B1 guide read ${how}s`, async () => {
    const at = openGuide({ saved: workedOn() });
    await at.draw();
    at.server.reads[0][how]();
    await at.draw();
    at.write('written on a blank copy');
    await at.draw();
    assert.deepEqual(at.server.puts, [], 'nothing is saved');
    assert.deepEqual(drafts(at.storage), [], 'and no draft is left behind');
    assert.match(at.text(), /没读到/, 'it says the notes were not read');
    assert.match(at.text(), how === 'fail' ? /synthetic outage/ : /Failed to fetch/, 'and why');
    assert.equal(at.stream(), undefined, 'the empty notes list is not shown');

    at.button('重新读取').props.onClick();
    await at.draw();
    assert.match(at.text(), /正在读取/);
    at.server.reads[1].ok();
    await at.draw();
    assert.doesNotMatch(at.text(), /没读到|正在读取/);
    assert.ok(at.stream(), 'the notes are back');
    at.write('now it is known');
    await at.draw();
    assert.equal(at.server.puts.length, 1);
    assert.deepEqual(holds(at.server.guide), { ...ALL, recall: 'now it is known' });
  });
}

await criterion('B1 back in the window reads again', async () => {
  const at = openGuide({ saved: workedOn() });
  await at.draw();
  at.window.fire('focus');
  await at.draw();
  assert.equal(at.server.reads.length, 1, 'not while a read is on its way');
  at.server.reads[0].fail();
  await at.draw();
  at.document.visibilityState = 'hidden';
  at.document.fire('visibilitychange');
  await at.draw();
  assert.equal(at.server.reads.length, 1, 'not on the way out');
  at.document.visibilityState = 'visible';
  at.document.fire('visibilitychange');
  await at.draw();
  assert.equal(at.server.reads.length, 2);
  at.server.reads[1].fail();
  await at.draw();
  at.window.fire('focus');
  await at.draw();
  assert.equal(at.server.reads.length, 3);
  at.server.reads[2].ok();
  await at.draw();
  at.window.fire('focus');
  await at.draw();
  assert.equal(at.server.reads.length, 3, 'nor once it has been read');
});

await criterion(
  'B1 an outside change while unread reads again, and is not half-applied',
  async () => {
    const at = openGuide({ saved: workedOn() });
    await at.draw();
    at.server.reads[0].fail();
    await at.draw();
    at.window.fire('xuntu:reading-guide-updated', { detail: { paperId: 'paper-1' } });
    await at.draw();
    assert.equal(at.server.reads.length, 2);
    at.server.reads[1].ok();
    await at.draw();
    at.write('after');
    await at.draw();
    assert.deepEqual(holds(at.server.guide), { ...ALL, recall: 'after' });
  },
);

await criterion('B2 guide read is late', async () => {
  const at = openGuide({ saved: workedOn() });
  await at.draw();
  const before = { text: at.text(), stream: at.stream() };
  at.write('written too early');
  // From the page, one after another: the props only ever hold the last one of each kind.
  for (const [id, quote] of [
    ['r1', 'first passage'],
    ['r2', 'second passage'],
  ])
    await at.send({ incomingAnnotationClaim: { id, annotations: [highlight(id, quote)] } });
  await at.send({
    incomingWebSource: {
      id: 'w1',
      autoCreateClaim: true,
      source: { page: 1, quote: 'web passage', kind: 'text', origin: 'selection' },
    },
  });
  await at.send({
    incomingCanvasMaterial: {
      id: 'm1',
      item: { id: 'fig-1', kind: 'figure', label: 'Fig. 1', title: 'Framed', source: { page: 1 } },
    },
  });
  assert.deepEqual(at.server.puts, []);
  assert.deepEqual(drafts(at.storage), []);
  assert.equal(at.protections.at(-1), true, 'leaving now would lose what the page sent');

  at.server.reads[0].ok();
  await at.draw();
  assert.ok(at.server.puts.length > 0);
  for (const put of at.server.puts)
    assert.deepEqual(holds(plain(put.guide)), ALL, 'no save without what was there');
  const { claims, objectCanvas } = at.server.guide;
  assert.deepEqual(
    claims.slice(2).map((c) => c.statement),
    ['first passage', 'second passage', 'web passage'],
  );
  assert.deepEqual(
    objectCanvas.nodes.filter((n) => n.kind === 'material').map((n) => n.materialId),
    ['fig-1'],
  );
  assert.deepEqual(drafts(at.storage), []);
  assert.equal(at.protections.at(-1), false);
  assert.match(before.text, /正在读取/, 'it says it is still reading');
  assert.equal(before.stream, undefined, 'the empty notes list is not shown');
});

await criterion(
  'B2 what the page sent survives a failed read, or is given up by hand',
  async () => {
    for (const giveUp of [false, true]) {
      const at = openGuide({ saved: workedOn() });
      await at.draw();
      await at.send({
        incomingAnnotationClaim: { id: 'r1', annotations: [highlight('r1', 'a passage')] },
      });
      at.server.reads[0].fail();
      await at.draw();
      assert.equal(at.protections.at(-1), true);
      if (giveUp) at.button('不加了').props.onClick();
      await at.draw();
      if (giveUp) assert.equal(at.protections.at(-1), false, 'the way out is open again');
      at.button('重新读取').props.onClick();
      await at.draw();
      at.server.reads[1].ok();
      await at.draw();
      assert.deepEqual(holds(at.server.guide), ALL);
      assert.equal(at.server.guide.claims.length, giveUp ? 2 : 3);
    }
  },
);

for (const base of ['0', null]) {
  await criterion(
    `B3 a draft written unread (base ${base}) does not replace the saved`,
    async () => {
      const bad = {
        ...emptyGuide(SHA),
        claims: [{ ...blankClaim(1), id: 'blank-claim', title: 'On a blank copy' }],
        inbox: [{ ...createInboxItem({ kind: 'observation', body: 'kept' }), id: 'note-new' }],
      };
      const storage = memory({
        [DRAFT]: JSON.stringify(bad),
        ...(base === null ? {} : { [`${DRAFT}:base`]: base }),
      });
      const at = openGuide({ saved: workedOn(), storage });
      await at.draw();
      at.server.reads[0].ok();
      await at.draw();
      const { guide } = at.server;
      assert.deepEqual(holds(guide), ALL);
      assert.deepEqual(guide.claims.length, 2);
      assert.deepEqual(
        guide.inbox.map((item) => item.id),
        ['note-new', 'note-1'],
        'its notes are brought in',
      );
      const kept = () => [...storage.map.values()].some((raw) => raw.includes('On a blank copy'));
      assert.ok(kept(), 'the draft is still in the browser');
      at.write('and going on');
      await at.draw();
      assert.deepEqual(holds(at.server.guide), { ...ALL, recall: 'and going on' });
      assert.ok(kept(), 'after a save too');
      at.unmount();

      // Next time it is still offered, and changes nothing by itself.
      const again = openGuide({ saved: at.server.guide, storage });
      await again.draw();
      again.server.reads[0].ok();
      await again.draw();
      assert.deepEqual(again.server.puts, []);
      again.button('不要这份草稿').props.onClick();
      await again.draw();
      assert.ok(!kept(), 'gone only when the reader says so');
      assert.deepEqual(again.server.puts, []);
    },
  );
}

await criterion('B3 a full browser store does not turn that draft into a trusted one', async () => {
  for (const notes of [1, 0]) {
    const bad = {
      ...emptyGuide(SHA),
      claims: [{ ...blankClaim(1), id: 'blank-claim', title: 'On a blank copy' }],
      inbox: [{ ...createInboxItem({ kind: 'observation', body: 'kept' }), id: 'note-new' }].slice(
        0,
        notes,
      ),
    };
    const storage = memory({ [DRAFT]: JSON.stringify(bad), [`${DRAFT}:base`]: '0' });
    storage.limit = storage.size() + 20;
    const at = openGuide({ saved: workedOn(), storage });
    await at.draw();
    at.server.down = true;
    at.server.reads[0].ok();
    await at.draw();
    at.write('not saved, and no room for a draft either');
    await at.draw();
    at.unmount();

    const again = openGuide({ saved: at.server.guide, storage });
    await again.draw();
    again.server.reads[0].ok();
    await again.draw();
    assert.deepEqual(holds(again.server.guide), ALL);
    again.button('不要这份草稿').props.onClick();
    await again.draw();
    assert.deepEqual(drafts(storage), [], 'given up is gone');
  }
});

await criterion(
  'B3 a stale draft is not given a newer base when a later one does not fit',
  async () => {
    const stale = { ...workedOn(), claims: [], recall: 'stale' };
    const storage = memory();
    const at = openGuide({ saved: workedOn(), storage });
    await at.draw();
    at.server.reads[0].ok();
    await at.draw();
    // Another tab still running the old version leaves a draft of its own, and the store is full.
    storage.map.set(DRAFT, JSON.stringify(stale));
    storage.map.set(`${DRAFT}:base`, '0');
    storage.limit = storage.size() + 20;
    at.server.down = true;
    at.write('does not fit');
    await at.draw();
    assert.equal(storage.map.get(`${DRAFT}:base`), '0');
  },
);

await criterion(
  'B3 a store that refuses to be read leaves it unread, not open for writing',
  async () => {
    const storage = memory({
      [DRAFT]: JSON.stringify({ ...emptyGuide(SHA), recall: 'blank copy' }),
      [`${DRAFT}:base`]: '0',
    });
    const at = openGuide({ saved: workedOn(), storage });
    await at.draw();
    const { getItem } = storage;
    storage.getItem = (key) => {
      if (key.endsWith(':base')) throw new Error('refused');
      return getItem(key);
    };
    at.server.reads[0].ok();
    await at.draw();
    at.write('on a blank copy');
    await at.draw();
    assert.deepEqual(at.server.puts, []);
    assert.match(at.text(), /没读到.*refused/s);
  },
);

/** Opens a document that has been worked on, with a draft written while it was unread. */
async function openOver(draft, base = '0') {
  const storage = memory({
    [DRAFT]: JSON.stringify(draft),
    ...(base === null ? {} : { [`${DRAFT}:base`]: base }),
  });
  const at = openGuide({ saved: workedOn(), storage });
  await at.draw();
  at.server.reads[0].ok();
  await at.draw();
  return at;
}
const noteNew = { ...createInboxItem({ kind: 'observation', body: 'kept' }), id: 'note-new' };

/** The banner says the same of every such draft: what is in it is not looked into. */
const SET_ASIDE =
  '浏览器里有一份草稿，是没读到已保存的内容时写的。只把里面新记的笔记补了进来，其余没有放进来，可以下载留底。下载草稿不要这份草稿';
const inBrowser = (storage, text) => [...storage.map.values()].some((raw) => raw.includes(text));

// Whatever such a draft holds, it is set aside and offered once; nothing decides that it can go.
const attached = (field) => ({ ...workedOn(), sources: { [field]: [{ page: 1, quote: 'mine' }] } });
const blankWith = (parts) => ({ ...emptyGuide(SHA), ...parts });
for (const [name, draft] of [
  ['only notes', blankWith({ inbox: [noteNew] })],
  ['a claim', blankWith({ claims: [{ ...blankClaim(1), id: 'blank-claim', title: 'mine' }] })],
  ['nothing at all', blankWith({})],
  ['the same as the saved', workedOn()],
  ['a source for a field of a saved claim', attached('claim:claim-1:detail')],
  ['a second source for a saved claim', attached('claim:claim-1:statement')],
  ['a source for a saved supplement', attached('argument-note:an-1')],
  ['a source for the framework', attached('framework:problem')],
])
  for (const base of ['0', null])
    await criterion(
      `B3 a draft with ${name} (base ${base}) is set aside, and offered`,
      async () => {
        const at = await openOver(draft, base);
        assert.equal(at.banner(), SET_ASIDE);
        assert.deepEqual(holds(at.server.guide), ALL);
        assert.equal(at.server.guide.sources?.['claim:claim-1:detail'], undefined);
        assert.equal(at.server.guide.inbox.length, draft.inbox?.includes(noteNew) ? 2 : 1);
        assert.equal(at.button('换成草稿'), undefined, 'nothing here replaces what is saved');
        at.unmount();

        // The next time as well, until the reader has done with it.
        const again = openGuide({ saved: at.server.guide, storage: at.storage });
        await again.draw();
        again.server.reads[0].ok();
        await again.draw();
        assert.equal(again.banner(), SET_ASIDE);
        again.button('下载草稿').props.onClick();
        assert.deepEqual(JSON.parse(again.downloads[0].text), plain(draft));
        assert.equal(again.banner(), SET_ASIDE, 'downloading it does not throw it away');
        again.button('不要这份草稿').props.onClick();
        await again.draw();
        assert.equal(again.banner(), '');
        assert.deepEqual(drafts(again.storage), []);
        assert.deepEqual(again.server.puts, []);
      },
    );

await criterion('B3 a note brought in and then deleted does not come back', async () => {
  const at = await openOver(blankWith({ inbox: [noteNew] }));
  const { notes, onNotesChange } = at.stream().props;
  assert.equal(notes.length, 2);
  onNotesChange(notes.filter((item) => item.id !== 'note-new'));
  await at.draw();
  at.unmount();
  const again = openGuide({ saved: at.server.guide, storage: at.storage });
  await again.draw();
  again.server.reads[0].ok();
  await again.draw();
  assert.deepEqual(plain(again.server.guide.inbox.map((item) => item.id)), ['note-1']);
  assert.deepEqual(again.server.puts, []);
});

await criterion('B3 notes whose save fails are still in the browser', async () => {
  for (const full of [false, true]) {
    const storage = memory({
      [DRAFT]: JSON.stringify(blankWith({ inbox: [noteNew] })),
      [`${DRAFT}:base`]: '0',
    });
    if (full) storage.limit = storage.size() + 20;
    const at = openGuide({ saved: workedOn(), storage });
    await at.draw();
    at.server.down = true;
    at.server.reads[0].ok();
    await at.draw();
    at.unmount();
    const again = openGuide({ saved: workedOn(), storage });
    await again.draw();
    again.server.reads[0].ok();
    await again.draw();
    assert.deepEqual(holds(again.server.guide), ALL);
    assert.equal(again.banner(), SET_ASIDE);
    assert.ok(inBrowser(storage, '"note-new"'));
    // With room for it, the note is on its way again by itself; without, it is in the draft only.
    assert.equal(
      again.server.guide.inbox.some((item) => item.id === 'note-new'),
      !full,
    );
  }
});

await criterion('B3 a draft set aside earlier is not written over by the next', async () => {
  const earlier = blankWith({ recall: 'the earlier draft' });
  const later = blankWith({ recall: 'the later draft', inbox: [noteNew] });
  const at = await openOver(earlier);
  at.unmount();
  // An older version of the program, still open somewhere, leaves another.
  at.storage.setItem(DRAFT, JSON.stringify(later));
  at.storage.setItem(`${DRAFT}:base`, '0');
  const again = openGuide({ saved: at.server.guide, storage: at.storage });
  await again.draw();
  again.server.reads[0].ok();
  await again.draw();
  assert.equal(again.banner(), SET_ASIDE);
  assert.equal(again.banners(), 2, 'each is offered');
  assert.deepEqual(holds(again.server.guide), ALL);
  again.unmount();

  const third = openGuide({ saved: again.server.guide, storage: again.storage });
  await third.draw();
  third.server.reads[0].ok();
  await third.draw();
  assert.equal(third.banners(), 2, 'the next time too');
  third.button('不要这份草稿').props.onClick();
  await third.draw();
  assert.equal(third.banners(), 1);
  assert.ok(!inBrowser(third.storage, 'the earlier draft'), 'the one that was given up is gone');
  assert.ok(inBrowser(third.storage, 'the later draft'), 'the other one stays');
  third.button('不要这份草稿').props.onClick();
  await third.draw();
  assert.equal(third.banners(), 0);
  assert.deepEqual(drafts(third.storage), []);
});

// Two tabs of the same document share the drafts in the browser: by the time one of them has read
// the library, the other may have dealt with the draft that was there when both were opened.
async function openTwice(draft, base) {
  const storage = memory({ [DRAFT]: JSON.stringify(draft), [`${DRAFT}:base`]: base });
  const first = openGuide({ saved: workedOn(), storage });
  const second = openGuide({ storage, server: first.server });
  await first.draw();
  await second.draw();
  const [readFirst, readSecond] = first.server.reads;
  return { storage, server: first.server, first, second, readFirst, readSecond };
}
async function openLater({ storage, server }) {
  const reads = server.reads.length;
  const at = openGuide({ storage, server });
  await at.draw();
  server.reads[reads].ok();
  await at.draw();
  return at;
}
const unread = blankWith({ recall: 'written on a blank copy', inbox: [noteNew] });

await criterion('B3 two tabs: the later one does not take a bad draft for a good one', async () => {
  const tabs = await openTwice(unread, '0');
  const { server, storage, first, second, readFirst, readSecond } = tabs;
  // Both read the same version; the first brings the note in, and has no answer yet.
  readFirst.ok();
  readSecond.ok();
  server.answers = 'late';
  await first.draw();
  await second.draw();
  for (const put of server.puts) assert.deepEqual(holds(plain(put.guide)), ALL, 'none is blank');
  server.answers = 'arrive';
  second.note('kept writing');
  await second.draw();
  first.unmount();
  second.unmount();

  const again = await openLater(tabs);
  assert.deepEqual(holds(server.guide), ALL);
  const notes = server.guide.inbox.map((item) => item.id);
  assert.deepEqual(plain(notes).sort(), ['note-1', 'note-kept writing', 'note-new']);
  assert.equal(again.banners(), 1, 'one draft, one banner');
  assert.equal(JSON.parse(storage.getItem(`${DRAFT}:aside`)).length, 1);
});

await criterion(
  'B3 two tabs: a draft the other has dealt with is not dealt with again',
  async () => {
    const tabs = await openTwice(unread, '0');
    const { server, storage, first, second, readFirst, readSecond } = tabs;
    readFirst.ok();
    await first.draw();
    const { notes, onNotesChange } = first.stream().props;
    onNotesChange(notes.filter((item) => item.id !== 'note-new'));
    await first.draw();
    const puts = server.puts.length;
    readSecond.ok();
    await second.draw();
    assert.deepEqual(plain(server.guide.inbox.map((item) => item.id)), ['note-1']);
    assert.equal(server.puts.length, puts, 'it has nothing to save');
    assert.equal(JSON.parse(storage.getItem(`${DRAFT}:aside`)).length, 1);
    assert.deepEqual(holds(server.guide), ALL);
  },
);

for (const how of ['is late', 'failed at first'])
  await criterion(`B4 two tabs and a good draft: the one whose read ${how}`, async () => {
    const good = { ...workedOn(), recall: 'not saved yet' };
    const tabs = await openTwice(good, '1');
    const { server, storage, first, second, readFirst, readSecond } = tabs;
    if (how === 'failed at first') {
      readSecond.fail();
      await second.draw();
    }
    readFirst.ok();
    await first.draw();
    assert.equal(server.guide.recall, 'not saved yet', 'the first restores it');
    await first.claim('written later in the first tab');
    const [puts, reads] = [server.puts.length, server.reads.length];
    if (how === 'failed at first') {
      second.window.fire('focus');
      await second.draw();
      server.reads[reads].ok();
    } else readSecond.ok();
    await second.draw();
    assert.ok(server.guide.claims.some((c) => c.statement === 'written later in the first tab'));
    assert.equal(server.guide.recall, 'not saved yet');
    assert.equal(server.puts.length, puts, 'the second has nothing to save');
    assert.equal(second.banners(), 0);
    assert.deepEqual(drafts(storage), []);
  });

// A new document: the first save gets through, but the page is gone, or told otherwise, before it
// knows. Its draft was written after reading that there was nothing, so it is simply restored.
for (const [name, answers, withClaim] of [
  ['reloaded at once', 'never sent', false],
  ['the answer is late', 'late', false],
  ['the answer is late, and a claim followed', 'late', true],
  ['the answer is lost, then 409', 'lost', true],
])
  await criterion(`B4 (M2) a new document, ${name}`, async () => {
    const storage = memory();
    const at = openGuide({ storage });
    await at.draw();
    at.server.reads[0].ok();
    await at.draw();
    if (answers === 'never sent') at.server.down = true;
    else at.server.answers = answers;
    at.note('first');
    await at.draw();
    if (withClaim) await at.claim('right after');
    at.unmount();

    const again = openGuide({ saved: at.server.guide, storage });
    await again.draw();
    again.server.reads[0].ok();
    await again.draw();
    assert.equal(again.banner(), '', 'nothing is asked');
    const { claims, inbox } = again.server.guide;
    assert.deepEqual(plain(inbox.map((item) => item.body)), ['first']);
    assert.deepEqual(plain(claims.map((c) => c.statement)), withClaim ? ['right after'] : []);
    assert.deepEqual(drafts(storage), []);
  });

await criterion(
  'B3 beside a damaged local record, that draft is not offered, nor lost',
  async () => {
    const kept = JSON.stringify({ ...emptyGuide(SHA), recall: 'draft judgement' });
    const storage = memory({ [`${DRAFT}:aside`]: kept, [DRAFT]: '{broken' });
    const at = openGuide({ saved: workedOn(), storage });
    await at.draw();
    assert.equal(storage.map.get(`${DRAFT}:aside`), kept);
    assert.equal(at.button('不要这份草稿'), undefined);
  },
);

await criterion('B4 nothing saved: writing works at once, and saves', async () => {
  const at = openGuide();
  await at.draw();
  at.server.reads[0].ok();
  await at.draw();
  assert.ok(at.stream());
  at.write('first words');
  await at.draw();
  assert.equal(at.server.guide.recall, 'first words');
  assert.equal(at.server.puts[0].base_version, 0);
});

await criterion('B4 a local record of the old kind still moves in', async () => {
  const legacy = { ...emptyGuide(SHA), recall: 'from the browser' };
  const storage = memory({ [`${LEGACY_GUIDE_PREFIX}paper-1:${SHA}`]: JSON.stringify(legacy) });
  const at = openGuide({ storage });
  await at.draw();
  assert.deepEqual(at.server.migrated, ['paper-1']);
  at.server.reads[0].ok();
  await at.draw();
  assert.equal(at.server.guide.recall, 'from the browser');
  assert.equal(storage.map.size, 0);
});

await criterion(
  'B4 an unsaved draft of a new document, or of the saved version, is restored',
  async () => {
    const draft = { ...workedOn(), recall: 'not saved yet' };
    for (const [saved, base] of [
      [null, '0'],
      [workedOn(), '1'],
    ]) {
      const storage = memory({ [DRAFT]: JSON.stringify(draft), [`${DRAFT}:base`]: base });
      const at = openGuide({ saved, storage });
      await at.draw();
      at.server.reads[0].ok();
      await at.draw();
      assert.equal(at.server.guide.recall, 'not saved yet');
      assert.deepEqual(drafts(storage), []);
    }
  },
);

// --- Ink strokes --------------------------------------------------------------------------------
const stroke = (id, page = 1) => ({
  id,
  page,
  tool: 'pen',
  color: '#dc2626',
  width: 2.8,
  opacity: 1,
  points: [
    [0.1, 0.1],
    [0.2, 0.2],
  ],
});
function openInk() {
  const calls = { reads: [], puts: [], saves: [] };
  const timers = new Map();
  let id = 0;
  const window = {
    ...target(),
    setTimeout: (fn) => (timers.set(++id, fn), id),
    clearTimeout: (at) => timers.delete(at),
  };
  const document = target();
  const { useReaderInk, PdfInkToolbar, PdfInkPageOverlay } = load(
    '../src/reader/PdfInkLayer.tsx',
    {
      '../app/api': {
        api: (path, init) => {
          assert.equal(path, '/papers/paper-1/ink-strokes');
          if (init?.method === 'PUT') {
            calls.puts.push(JSON.parse(init.body).strokes.map((s) => s.id));
            if (!calls.hold) return Promise.resolve({});
            return new Promise((resolve, reject) => calls.saves.push({ resolve, reject }));
          }
          return new Promise((resolve, reject) => calls.reads.push({ resolve, reject }));
        },
      },
      './pdf-ink.css': {},
    },
    { window, document, crypto },
  );
  const hook = mount(useReaderInk, { paperId: 'paper-1' });
  hook.render();
  const surface = { kind: 'pdf_page', page: 1 };
  const bar = () => PdfInkToolbar(hook.last.toolbarProps(surface));
  return {
    ...calls,
    /** Saves are answered by hand from now on. */
    holdSaves: () => (calls.hold = true),
    window,
    document,
    ink: () => hook.last,
    step: () => hook.refresh(),
    draw: async () => {
      for (let i = 0; i < 4; i += 1) {
        await rest();
        hook.refresh();
      }
    },
    /** One stroke, the way a pointer makes it, and the wait before it is saved. */
    async stroke(name) {
      hook.last.addStroke(stroke(name));
      hook.refresh();
      for (const [at, fn] of [...timers]) timers.delete(at) && fn();
      await rest();
      hook.refresh();
    },
    overlay: () => mount(PdfInkPageOverlay, hook.last.overlayProps(surface, 600, 800)),
    status: () => words(bar()),
    button: (name) => drawn(bar()).find((n) => n.type === 'button' && words(n).includes(name)),
  };
}

await criterion('B5 ink read fails', async () => {
  const at = openInk();
  at.ink().toggle();
  at.reads[0].reject(new Error('synthetic outage'));
  await at.draw();
  await at.stroke('early');
  assert.deepEqual(at.puts, [], 'nothing is saved');
  assert.equal(at.ink().strokes.length, 0, 'nor drawn');
  assert.match(at.status(), /没读到.*synthetic outage/s);
  assert.doesNotMatch(at.status(), /自动保存/);
  at.button('重新读取').props.onClick();
  await at.draw();
  assert.match(at.status(), /正在读取/);
  at.reads[1].resolve({ strokes: [stroke('old-1'), stroke('old-2', 3)] });
  await at.draw();
  assert.match(at.status(), /自动保存/);
  await at.stroke('new');
  assert.deepEqual(at.puts, [['old-1', 'old-2', 'new']]);
});

await criterion('B5 ink read is late', async () => {
  const at = openInk();
  at.ink().toggle();
  await at.draw();
  await at.stroke('early');
  assert.deepEqual(at.puts, []);
  assert.match(at.status(), /正在读取/);

  // A pointer put down before the read came back does not become a stroke either.
  const overlay = at.overlay();
  const svg = overlay.render();
  const pointer = (clientX) => ({
    button: 0,
    pointerId: 1,
    clientX,
    clientY: 10,
    preventDefault() {},
    stopPropagation() {},
    currentTarget: {
      setPointerCapture() {},
      hasPointerCapture: () => false,
      releasePointerCapture() {},
    },
  });
  svg.props.ref.current = {
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 600, height: 800 }),
  };
  svg.props.onPointerDown(pointer(10));
  svg.props.onPointerMove(pointer(60));
  assert.equal(overlay.refresh().props.children[1], null, 'no line follows the pointer');

  at.reads[0].resolve({ strokes: [stroke('old-1')] });
  await at.draw();
  assert.deepEqual(plain(at.ink().strokes.map((s) => s.id)), ['old-1']);
  await at.stroke('new');
  assert.deepEqual(at.puts, [['old-1', 'new']]);
});

await criterion('B5 ink: back in the window reads again; no strokes is not an error', async () => {
  const at = openInk();
  at.reads[0].reject(new Error('synthetic outage'));
  await at.draw();
  at.window.fire('focus');
  await at.draw();
  assert.equal(at.reads.length, 2);
  at.reads[1].resolve({ strokes: [] });
  await at.draw();
  assert.equal(at.ink().readError, '');
  await at.stroke('first');
  assert.deepEqual(at.puts, [['first']]);
});

await criterion('B5 ink: reloading does not drop a stroke that is not saved yet', async () => {
  const at = openInk();
  at.reads[0].resolve({ strokes: [stroke('old-1')] });
  await at.draw();
  at.ink().addStroke(stroke('new'));
  at.ink().reload();
  await at.draw();
  assert.equal(at.reads.length, 1);
  await at.stroke('newer');
  assert.deepEqual(at.puts, [['old-1', 'new', 'newer']]);
  await at.draw();
  at.ink().reload();
  await at.draw();
  assert.equal(at.reads.length, 2, 'once saved, it reads again');
});

await criterion(
  'B5 ink: reloading waits for a save on its way, and for one that failed',
  async () => {
    const at = openInk();
    at.reads[0].resolve({ strokes: [stroke('old-1'), stroke('old-2', 2)] });
    await at.draw();
    at.holdSaves();
    const { clearPage, reload } = at.ink();
    clearPage(1);
    reload();
    await at.draw();
    assert.equal(at.reads.length, 1, 'before the screen even says it is saving');
    at.saves[0].reject(new Error('not saved'));
    await at.draw();
    at.ink().reload();
    await at.draw();
    assert.equal(at.reads.length, 1);
    assert.equal(at.ink().saveError, 'not saved');
    assert.deepEqual(plain(at.ink().strokes.map((s) => s.id)), ['old-2']);
    await at.stroke('new');
    at.saves[1].resolve({});
    await at.draw();
    at.ink().reload();
    await at.draw();
    assert.equal(at.reads.length, 2);
  },
);

await criterion(
  'B5 ink: between the answer and the next drawing, nothing blank is saved',
  async () => {
    const at = openInk();
    at.reads[0].resolve({ strokes: [stroke('old-1')] });
    await rest();
    await at.stroke('new');
    assert.deepEqual(at.puts, [['old-1', 'new']]);
    await at.draw();
    const { undo, reload } = at.ink();
    reload();
    at.step();
    undo();
    assert.equal(at.puts.length, 1, 'nor by an undo from before the reload');
  },
);

await criterion(
  'B5 ink: coming back to the tab reads again too, and both readers offer it',
  async () => {
    const at = openInk();
    at.reads[0].reject(new Error('synthetic outage'));
    await at.draw();
    at.document.visibilityState = 'hidden';
    at.document.fire('visibilitychange');
    await at.draw();
    assert.equal(at.reads.length, 1);
    at.document.visibilityState = 'visible';
    at.document.fire('visibilitychange');
    await at.draw();
    assert.equal(at.reads.length, 2);
    const source = (file) =>
      readFileSync(new URL(`../src/reader/${file}`, import.meta.url), 'utf8');
    for (const file of ['PaperReader.tsx', 'WebArticleReader.tsx'])
      assert.match(source(file), /ink\.readError && !ink\.open && \(\s*<InkUnreadNotice/);
    assert.match(source('WebArticleReader.tsx'), /void loadAll\(\);\s*ink\.reload\(\);/);
  },
);

assert.deepEqual(failures, [], `\n${failures.join('\n\n')}`);
console.log('Read before write (#85): claims, board, notes and ink strokes passed.');
