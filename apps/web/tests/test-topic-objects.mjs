// Cards that point at one thing inside a paper (#54): what the canvas page draws from what the server
// read, and how the reader picks a canvas to send one to. Pure functions; the components call them.
import assert from 'node:assert/strict';

const canvas = await import('../src/canvas/topic-canvas.ts');
const spaces = await import('../src/app/topic-spaces.ts');
const { OBJECT_CARD, OBJECT_KINDS, NOT_THERE, itemBox, objectFace, placeholderText, isObjectCard } =
  canvas;
const { canvasChoices, rememberCanvas, sendObject, MAX_ITEMS } = spaces;

const card = (kind, ref, extra = {}) => ({
  id: `k-${kind}`,
  kind,
  ref_paper_id: 'p1',
  ref_object_id: 'o1',
  label: '合成文献甲：一个很长很长很长很长很长很长的题名',
  title: '',
  body_markdown: '',
  x: 10,
  y: 20,
  width: null,
  height: null,
  color: null,
  frame_id: null,
  attrs: {},
  ref,
  ...extra,
});
const ok = (more) => ({ state: 'ok', paper_title: '合成文献甲', year: '2019', ...more });

// Six kinds, one size, and the paper and note cards stay as they were.
assert.deepEqual(OBJECT_KINDS, ['claim', 'highlight', 'anchor', 'material', 'problem', 'note']);
for (const kind of OBJECT_KINDS) {
  const item = card(kind, ok({}));
  assert.ok(isObjectCard(item), kind);
  const box = itemBox(item);
  assert.deepEqual([box.width, box.height], [OBJECT_CARD.width, OBJECT_CARD.height], kind);
}
assert.equal(isObjectCard(card('paper', { state: 'ok' })), false);
assert.equal(isObjectCard(card('free', undefined)), false);

// What each kind shows: its kind, its words from the source, and the paper in the corner.
{
  const face = objectFace(
    card(
      'claim',
      ok({ heading: '夜间误判更多', text: '合成论点 🌙', place: { page: 1, fraction: 0.2 } }),
    ),
  );
  assert.equal(face.kind, '论点');
  assert.equal(face.heading, '夜间误判更多');
  assert.equal(face.text, '合成论点 🌙');
  assert.equal(face.paper, '合成文献甲 · 2019');
  assert.deepEqual(face.place, { page: 1, fraction: 0.2 });
  assert.equal(face.where, '第 1 页');
  assert.equal(objectFace(card('highlight', ok({ place: { block: 'b-1' } }))).where, undefined);
  assert.equal(face.missing, null);
}
{
  const face = objectFace(
    card('problem', ok({ tag: 'wrong', heading: 'method', text: '原话', comment: '评语' })),
  );
  assert.equal(face.kind, '朱批');
  assert.equal(face.mark, '错');
  assert.equal(face.heading, '方法缺陷');
  assert.equal(face.comment, '评语');
  assert.equal(objectFace(card('problem', ok({ tag: 'doubtful' }))).mark, '疑');
}
assert.equal(
  objectFace(card('note', ok({ tag: 'question', heading: 'h', text: 't' }))).mark,
  '疑问 / 假设',
);
{
  const face = objectFace(card('material', ok({ tag: 'table', heading: '表 2' })));
  assert.equal(face.kind, '表');
  assert.equal(face.mark, undefined);
  assert.equal(objectFace(card('material', ok({ tag: 'equation' }))).kind, '公式');
}
assert.equal(objectFace(card('anchor', ok({ text: '锁定的原话' }))).kind, '锁定的出处');
// A long title is cut in the corner; the whole title is the card's tooltip.
{
  const long = 'A very long English title, 中文也很长，日本語のタイトルも長い、そして絵文字 🌊🌊🌊';
  const face = objectFace(card('highlight', ok({ paper_title: long, year: null, text: 'q' })));
  assert.ok(face.paper.length <= 33, face.paper);
  assert.ok(face.paper.endsWith('…'));
  assert.equal(face.paperTitle, long);
}

// Gone from the paper: the kind, 「原处已不在」, and still which paper.
{
  const face = objectFace(
    card('highlight', { state: 'missing_object', paper_title: '合成文献甲', year: '2019' }),
  );
  assert.equal(face.missing, 'object');
  assert.equal(face.text, NOT_THERE);
  assert.equal(NOT_THERE, '原处已不在');
  assert.equal(face.paper, '合成文献甲 · 2019');
  assert.equal(face.place, null);
}
// The paper not here: a placeholder with the title it was placed under, none of its words.
{
  const item = card('claim', { state: 'missing_paper' });
  const face = objectFace(item);
  assert.equal(face.missing, 'paper');
  assert.equal(face.paper, item.label);
  assert.equal(face.text, '');
  assert.equal(placeholderText(item), item.label);
  assert.equal(
    placeholderText(card('claim', { state: 'missing_paper' }, { label: '' })),
    '一篇不在本机的文献',
  );
  assert.equal(placeholderText(card('claim', ok({}))), null);
}

// The reader's picker: the canvas sent to last comes first; a full one says so.
{
  const list = [
    { id: 'a', title: 'A', collection_id: null, item_count: 3, updated_at: 3 },
    { id: 'b', title: 'B', collection_id: null, item_count: MAX_ITEMS, updated_at: 2 },
    { id: 'c', title: 'C', collection_id: null, item_count: 0, updated_at: 1 },
  ];
  const store = new Map();
  globalThis.localStorage = {
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => store.set(key, String(value)),
    removeItem: (key) => store.delete(key),
  };
  assert.deepEqual(
    canvasChoices(list).map((c) => [c.id, c.last, c.full]),
    [
      ['a', false, false],
      ['b', false, true],
      ['c', false, false],
    ],
  );
  rememberCanvas('c');
  assert.deepEqual(
    canvasChoices(list).map((c) => [c.id, c.last]),
    [
      ['c', true],
      ['a', false],
      ['b', false],
    ],
  );
  rememberCanvas('gone'); // a canvas deleted since: the list as it is
  assert.deepEqual(
    canvasChoices(list).map((c) => c.id),
    ['a', 'b', 'c'],
  );
}

// Sending one object is one card with its pointer and nothing of its words.
{
  const sent = [];
  globalThis.fetch = async (url, init) => {
    sent.push([url, init]);
    return new Response(JSON.stringify({ title: 'T', added: ['x'], existing: [], items: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  await sendObject('s1', { kind: 'highlight', paperId: 'p1', objectId: 'h1' });
  const [url, init] = sent[0];
  assert.match(String(url), /\/api\/topic-spaces\/s1\/items$/);
  assert.equal(init.method, 'POST');
  assert.deepEqual(JSON.parse(init.body), {
    items: [{ kind: 'highlight', ref_paper_id: 'p1', ref_object_id: 'h1' }],
  });
}

// The words for a problem's and a note's kinds are the critique's and the reading guide's own.
{
  const { KIND_LABELS } = await import('../src/critique/critique.ts');
  const { ATOMIC_INBOX_KINDS } = await import('../src/guide/reading-guide.ts');
  assert.deepEqual(canvas.PROBLEM_KINDS, KIND_LABELS);
  assert.deepEqual(canvas.NOTE_KINDS, ATOMIC_INBOX_KINDS);
}

// A detected figure kept once is not kept again while the page is open: the same item (id, page,
// box, words) is the same entry, while that entry is still there. Nothing of this is stored.
{
  const { keptMaterialId } = await import('../src/reader/document-materials.ts');
  const posts = [];
  let entries = [];
  globalThis.fetch = async (url, init = {}) => {
    if (init.method === 'POST') {
      const id = `custom-figure-${posts.length + 1}`;
      posts.push(JSON.parse(init.body));
      entries.push({ id, ...JSON.parse(init.body) }); // as the server lists it back
      return Response.json({ id }, { status: 201 });
    }
    return Response.json({ added: entries, hidden: [], overrides: {} });
  };
  const found = {
    id: 'pdf-scan-2-figure-0',
    kind: 'figure',
    label: '图 2',
    title: '合成示意',
    locationLabel: 'p.2',
    page: 2,
    cropRect: [40, 100, 300, 300],
    excerpt: '图 2: 合成示意',
    source: { page: 2 },
  };
  const first = await keptMaterialId('p1', found);
  assert.equal(await keptMaterialId('p1', found), first, 'the same item twice is one entry');
  assert.equal(posts.length, 1);
  // The same id naming another figure (parsed again): another entry, never the first one.
  const other = await keptMaterialId('p1', { ...found, cropRect: [40, 400, 300, 600] });
  assert.notEqual(other, first);
  assert.equal(posts.length, 2);
  // Another paper with the same id: its own entry.
  assert.notEqual(await keptMaterialId('p2', found), first);
  // The reader deleted the kept entry: kept again, as if it had never been.
  entries = entries.filter((entry) => entry.id !== first);
  const again = await keptMaterialId('p1', found);
  assert.notEqual(again, first);
  assert.equal(await keptMaterialId('p1', found), again);
  // The reader's own entry is sent as it is.
  assert.equal(
    await keptMaterialId('p1', { ...found, id: 'custom-x', fromCustom: true }),
    'custom-x',
  );
}

// Review round 1: a paper with only cards inside it on the canvas still can be put on as a paper.
{
  const { papersOnCanvas } = canvas;
  const on = papersOnCanvas([
    card('highlight', ok({}), { ref_paper_id: 'p-inside' }),
    { ...card('paper', { state: 'ok' }), ref_paper_id: 'p-paper', ref_object_id: null },
  ]);
  assert.deepEqual([...on], ['p-paper']);
}

// Review round 1: the reader edited the entry kept for a found figure; the found one is kept anew,
// never sent as the edited one.
{
  const { keptMaterialId } = await import('../src/reader/document-materials.ts');
  let entries = [];
  let made = 0;
  globalThis.fetch = async (url, init = {}) => {
    if (init.method === 'POST') {
      const id = `custom-edited-${++made}`;
      entries.push({ id, ...JSON.parse(init.body) });
      return Response.json({ id }, { status: 201 });
    }
    return Response.json({ added: entries, hidden: [], overrides: {} });
  };
  const found = {
    id: 'pdf-scan-5-figure-0',
    kind: 'figure',
    label: '图 5',
    title: '合成',
    locationLabel: 'p.5',
    page: 5,
    cropRect: [40, 100, 300, 300],
    excerpt: '图 5',
    source: { page: 5 },
  };
  const first = await keptMaterialId('p9', found);
  entries = entries.map((entry) => ({ ...entry, page: 7, label: '图 9', rect: [10, 10, 50, 50] }));
  const again = await keptMaterialId('p9', found);
  assert.notEqual(again, first, 'an edited kept entry is not the found figure any more');
}

// Review round 1: a send still on its way when the popover is opened for something else does not
// tell the new one it was sent, nor keep its choices disabled.
{
  const { load, mount, elements, settle, requests } = await import('./react-stand-in.mjs');
  const win = new EventTarget();
  win.innerWidth = 1440;
  win.innerHeight = 900;
  const listing = requests();
  const sending = requests();
  const spacesStub = {
    canvasChoices: (list) => list.map((s) => ({ ...s, last: false, full: false })),
    createSpace: async () => ({ id: 'new' }),
    listSpaces: listing.ask,
    openTopicCanvas: () => {},
    rememberCanvas: () => {},
    sendNotice: (title) => `sent ${title}`,
    sendObject: sending.ask,
  };
  const { SendToCanvasHost, askSendToCanvas } = load(
    '../src/app/SendToCanvas.tsx',
    { './topic-spaces': spacesStub, '../ui/popover.css': {}, './send-to-canvas.css': {} },
    { window: win, CustomEvent, Element: class {} },
  );
  const host = mount(SendToCanvasHost, {});
  host.render();
  const space = { id: 's1', title: 'T', collection_id: null, item_count: 0, updated_at: 1 };
  const choices = () =>
    elements(host.refresh()).filter((e) => e.props?.className === 'popover-menu-item');
  askSendToCanvas({ x: 10, y: 10 }, async () => ({ kind: 'note', paperId: 'p', objectId: 'A' }));
  host.refresh();
  listing.pending[0].resolve([space]);
  await settle();
  choices()[0].props.onClick();
  await settle();
  assert.equal(sending.pending.length, 1, 'A is on its way');
  askSendToCanvas({ x: 10, y: 10 }, async () => ({ kind: 'note', paperId: 'p', objectId: 'B' }));
  host.refresh();
  listing.pending[1].resolve([space]);
  await settle();
  sending.pending[0].resolve({ title: 'T', added: ['x'], existing: [] });
  await settle();
  const after = elements(host.refresh());
  assert.ok(!after.some((e) => e.props?.className === 'send-canvas-done'), 'B was not sent');
  assert.ok(
    choices().every((button) => !button.props.disabled),
    'B can be sent',
  );
  host.unmount();
}

// Review round 2: what is kept is cut first and trimmed after, as the server keeps it, so the same
// found figure is found again.
{
  const { materialToKeep } = await import('../src/reader/document-materials.ts');
  const kept = materialToKeep({
    id: 'pdf-scan-1-figure-0',
    kind: 'figure',
    label: `${'图'.repeat(79)} x`,
    title: `${'a'.repeat(599)} tail`,
    locationLabel: 'p.1',
    page: 1,
    excerpt: `${'b'.repeat(999)} more`,
    source: { page: 1 },
  });
  assert.equal(kept.title, 'a'.repeat(599));
  assert.equal(kept.label, '图'.repeat(79));
  assert.equal(kept.excerpt, 'b'.repeat(999));
}

// #56: a card shows that its source changed when what it saw and what the source is now differ, in
// a part both have, written as the server writes them; 「知道了」 puts away that change on every card
// that has it.
{
  const { changedParts, changeLines, putAway, sameChange, changedCount } = canvas;
  const d = (c) => c.repeat(12);
  const now = { seal: d('a'), marks: d('b'), self: d('c') };
  const seen = (more) => ({ seen: { ...now, ...more } });
  const lit = (id, kind, attrs, ref = {}) =>
    card(kind, ok({ now, ...ref }), { id, attrs: { kept: 1, ...attrs } });

  // Nothing changed, nothing seen yet (a card from before #56), or the source is not there.
  assert.deepEqual(changedParts(lit('a', 'highlight', seen({}))), []);
  assert.deepEqual(changedParts(lit('b', 'highlight', {})), []);
  assert.deepEqual(
    changedParts(card('highlight', { state: 'missing_object', paper_title: '甲', year: null })),
    [],
  );
  // A part changed; only parts both sides have, as twelve hex digits, are compared.
  assert.deepEqual(changedParts(lit('c', 'highlight', seen({ marks: d('0') }))), ['marks']);
  // A part only inherited, or on a list, is not one the card saw (review round 1).
  const listed = Object.assign([], { seal: d('0') });
  assert.deepEqual(
    changedParts(lit('i', 'highlight', { seen: Object.create({ seal: d('0') }) })),
    [],
  );
  assert.deepEqual(changedParts(lit('j', 'highlight', { seen: listed })), []);
  // Nor is a part the source has in no form the server writes.
  assert.deepEqual(
    changedParts(
      card('highlight', ok({ now: { seal: undefined, marks: 'not-hex' } }), {
        attrs: { seen: { seal: d('1'), marks: d('2') } },
      }),
    ),
    [],
  );
  for (const odd of [{ seen: [1] }, { seen: 'x' }, { seen: null }])
    assert.deepEqual(changedParts(lit('d', 'highlight', odd)), [], JSON.stringify(odd));
  assert.deepEqual(
    changedParts(lit('e', 'highlight', seen({ marks: 'not-a-digest', crop2: d('9') }))),
    [],
  );
  const noSeal = { marks: now.marks, self: now.self };
  assert.deepEqual(changedParts(lit('f', 'highlight', { seen: noSeal })), []);
  // A paper card compares the same way.
  const paperCard = card(
    'paper',
    { state: 'ok', title: '甲', authors: [], year: null, now: { seal: d('a'), marks: d('e') } },
    { id: 'p', attrs: { seen: { seal: d('1'), marks: d('e') } } },
  );
  assert.deepEqual(changedParts(paperCard), ['seal']);

  // What the badge says: which kind of change, and the seal there is now; nothing of before.
  assert.deepEqual(changeLines(paperCard), ['这篇文献的判语印章撤掉了。']);
  assert.deepEqual(changeLines({ ...paperCard, ref: { ...paperCard.ref, verdict: '废' } }), [
    '这篇文献的判语印章变了，现在是「废」。',
  ]);
  assert.deepEqual(changeLines(lit('g', 'anchor', seen({ marks: d('0') }))), [
    '这一处的朱批有增删或改动。',
    '锁定的原话不变。',
  ]);
  for (const [kind, line] of [
    ['highlight', '原话或批注改了，卡上已是新的。'],
    ['claim', '论点改了，卡上已是新的。'],
    ['note', '笔记改了，卡上已是新的。'],
    ['material', '图表条目改了，卡上已是新的。'],
    ['problem', '这条朱批改了，卡上已是新的。'],
  ])
    assert.deepEqual(changeLines(lit('h', kind, seen({ self: d('0') }))), [line], kind);

  // 「知道了」 on one card puts away the same change on every card that has it, and only that.
  const items = [
    lit('one', 'highlight', seen({ seal: d('1'), self: d('2') })),
    lit('two', 'claim', seen({ seal: d('1') })),
    lit('three', 'note', seen({ seal: d('3') })), // saw another seal: the same seal now, put away too
    // Another object's words (its own digest, as the server's has the object id in it): stays.
    lit('four', 'claim', seen({ self: d('4') }), { now: { ...now, self: d('d') } }),
    card('highlight', ok({ now: { ...now, seal: d('f') } }), {
      id: 'five', // another paper's seal: another value, stays
      attrs: { seen: { ...now, seal: d('1') } },
    }),
  ];
  const content = { title: '画布', frames: [], edges: [], items };
  assert.equal(changedCount(content.items), 5);
  assert.deepEqual(
    sameChange(content.items, 'one').map((i) => i.id),
    ['two', 'three'],
  );
  const after = putAway(content, 'one');
  const byId = Object.fromEntries(after.items.map((i) => [i.id, i]));
  assert.deepEqual(changedParts(byId.one), []);
  assert.deepEqual(byId.one.attrs, { kept: 1, seen: now });
  assert.deepEqual(changedParts(byId.two), []);
  assert.deepEqual(changedParts(byId.three), []);
  assert.deepEqual(changedParts(byId.four), ['self']);
  assert.deepEqual(changedParts(byId.five), ['seal']);
  assert.equal(byId.four, items[3], 'a card not put away is the same object, so it is not saved');
  assert.equal(byId.five, items[4]);
  assert.equal(changedCount(after.items), 2);
  // Undo is the step back: the content before is the content as it was.
  assert.equal(putAway(content, 'missing'), content);
  assert.equal(putAway(after, 'one'), after, 'nothing to put away: no change, no save');
}

console.log('topic object cards: ok');
