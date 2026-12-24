// The topic canvas (#53): what a page does to its own copy of a canvas, what a save of it sends, and
// how it takes in what the server returns (#80). Pure functions; the page and its hook call them.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const canvas = await import('../src/canvas/topic-canvas.ts');
const spaces = await import('../src/app/topic-spaces.ts');
const {
  TOPIC_EDGE_LABELS,
  addFrame,
  addNote,
  connect,
  deleteFrame,
  deleteItem,
  resizeFrame,
  shownEdges,
  frameUnder,
  itemBox,
  moveFrame,
  moveItem,
  placeholderText,
  shownItems,
  updateItem,
} = canvas;
const { takeIn } = await import('../src/app/saving-core.ts');
const saving = await import('../src/canvas/topic-saving.ts');
const { topicKind, toContent, toRegions } = saving;
const changesToSave = (base, local) =>
  topicKind.request(toRegions(base), toRegions(local))?.body ?? null;
/** The server's canvas taken in while nothing of the reader's is on its way. */
function mergeRemote(local, base, server) {
  const taken = takeIn(topicKind, {
    base: toRegions(base),
    view: toRegions(base),
    local: toRegions(local),
    server: toRegions(server),
  });
  return { ...taken, content: toContent(taken.local) };
}

const frame = (id, x, y, width = 400, height = 300, extra = {}) => ({
  id,
  title: id,
  x,
  y,
  width,
  height,
  color: null,
  binding: {},
  updated_at: 1,
  ...extra,
});
const paper = (id, paperId, x, y, extra = {}) => ({
  id,
  kind: 'paper',
  ref_paper_id: paperId,
  ref_object_id: null,
  label: `题 ${paperId}`,
  title: '',
  body_markdown: '',
  x,
  y,
  width: null,
  height: null,
  color: null,
  frame_id: null,
  attrs: {},
  updated_at: 1,
  ref: { state: 'ok', title: `题 ${paperId}`, authors: ['甲'], year: 2020 },
  ...extra,
});
const note = (id, x, y, extra = {}) => ({
  ...paper(id, null, x, y),
  kind: 'free',
  label: '',
  ref: undefined,
  title: '便签',
  ...extra,
});
const edge = (id, from, to, extra = {}) => ({
  id,
  from_item_id: from,
  to_item_id: to,
  from_side: null,
  to_side: null,
  kind: 'supports',
  label: '',
  attrs: {},
  updated_at: 1,
  ...extra,
});
const content = (extra = {}) => ({ title: '画布', frames: [], items: [], edges: [], ...extra });

// 1. Line kinds: seven built in (the whiteboard's six and 反驳), shown in the interface language;
// any other kind is the reader's own words, shown as written (#53).
{
  const { edgeKindLabel, kindChoices } = canvas;
  assert.deepEqual(Object.keys(TOPIC_EDGE_LABELS), [
    'supports',
    'illustrates',
    'limits',
    'compares',
    'questions',
    'refutes',
    'leads_to',
  ]);
  assert.equal(edgeKindLabel('refutes'), '反驳');
  assert.equal(edgeKindLabel('因果链'), '因果链');
  assert.equal(edgeKindLabel('supports'), '支撑');
  // The choices: the seven, then the kinds written before, the current one included once.
  assert.deepEqual(kindChoices(['因果链', '佐证'], 'supports').slice(7), ['因果链', '佐证']);
  assert.deepEqual(kindChoices(['因果链'], '新写的').slice(7), ['因果链', '新写的']);
  assert.deepEqual(kindChoices(['因果链'], '因果链').slice(7), ['因果链']);
  // The server takes short text, not a list: the page keeps no copy of the server's rules.
  const server = readFileSync(
    new URL('../../../src/xuntu/knowledge/topic_spaces.py', import.meta.url),
    'utf8',
  );
  assert.doesNotMatch(server, /^EdgeKind = Literal\[/m, 'the server has no fixed list of kinds');
}

// 2. Placeholder cards: the label, or a fixed line when there is none; ordinary cards have none.
{
  assert.equal(placeholderText(paper('c', 'p', 0, 0)), null);
  assert.equal(placeholderText(note('n', 0, 0)), null);
  assert.equal(placeholderText(paper('c', 'p', 0, 0, { ref: { state: 'missing_paper' } })), '题 p');
  assert.equal(
    placeholderText(paper('c', 'p', 0, 0, { label: '', ref: { state: 'missing_paper' } })),
    '一篇不在本机的文献',
  );
  // A card has a size even when none is stored.
  const box = itemBox(paper('c', 'p', 10, 20));
  assert.equal(box.x, 10);
  assert.ok(box.width > 0 && box.height > 0);
  assert.equal(itemBox(paper('c', 'p', 0, 0, { width: 300, height: 90 })).width, 300);
}

// 3. In and out of frames: a card belongs to the frame under its middle when it is let go.
{
  const frames = [frame('a', 0, 0), frame('b', 100, 100, 200, 200)];
  assert.equal(frameUnder(frames, { x: 150, y: 150, width: 20, height: 20 })?.id, 'b', 'topmost');
  assert.equal(frameUnder(frames, { x: 10, y: 10, width: 20, height: 20 })?.id, 'a');
  assert.equal(frameUnder(frames, { x: 900, y: 900, width: 20, height: 20 }), null);

  let c = content({ frames, items: [paper('c', 'p', 900, 900)] });
  c = moveItem(c, 'c', { x: 20, y: 20 });
  assert.equal(c.items[0].frame_id, 'a');
  assert.deepEqual([c.items[0].x, c.items[0].y], [20, 20]);
  c = moveItem(c, 'c', { x: 2000, y: 20 });
  assert.equal(c.items[0].frame_id, null, 'dragged out, it is in no frame');
}

// 4. Dragging a frame takes its cards along and nothing else; while dragged they follow.
{
  const c0 = content({
    frames: [frame('a', 0, 0)],
    items: [
      paper('in1', 'p1', 10, 10, { frame_id: 'a' }),
      note('in2', 200, 100, { frame_id: 'a' }),
      note('out', 50, 50), // over the frame but never dropped in it
    ],
  });
  const c1 = moveFrame(c0, 'a', { x: 100, y: -50 });
  assert.deepEqual([c1.frames[0].x, c1.frames[0].y], [100, -50]);
  const at = (c, id) => c.items.find((item) => item.id === id);
  assert.deepEqual([at(c1, 'in1').x, at(c1, 'in1').y], [110, -40]);
  assert.deepEqual([at(c1, 'in2').x, at(c1, 'in2').y], [300, 50]);
  assert.deepEqual([at(c1, 'out').x, at(c1, 'out').y], [50, 50]);

  // While the frame is dragged (the board's transient patch on it), its cards are drawn with it.
  const shown = shownItems(c0.items, c0.frames, { id: 'f:a', x: 30, y: 40 });
  assert.deepEqual(
    shown.map((item) => [item.id, item.x, item.y]),
    [
      ['in1', 40, 50],
      ['in2', 230, 140],
      ['out', 50, 50],
    ],
  );
  // A dragged card is drawn where it is dragged; nothing dragged, nothing changes.
  assert.equal(shownItems(c0.items, c0.frames, { id: 'i:out', x: 1, y: 2 })[2].x, 1);
  assert.equal(shownItems(c0.items, c0.frames, null), c0.items);

  // The whole move is one batch: the frame and each of its cards, nothing else.
  const patch = changesToSave(c0, c1);
  assert.deepEqual(
    patch.frames.upsert.map((f) => f.id),
    ['a'],
  );
  assert.deepEqual(patch.items.upsert.map((i) => i.id).sort(), ['in1', 'in2']);
}

// 5. Deleting a frame or a card changes nothing else (#80): its cards stay as they are, its lines are
// kept and are not drawn, and both hold again when it is back.
{
  const c0 = content({
    frames: [frame('a', 0, 0)],
    items: [paper('c', 'p', 10, 10, { frame_id: 'a' }), note('n', 500, 0)],
    edges: [edge('e', 'c', 'n')],
  });
  const c1 = deleteFrame(c0, 'a');
  assert.deepEqual(c1.frames, []);
  assert.equal(c1.items, c0.items);
  const c2 = deleteItem(c1, 'n');
  assert.equal(c2.edges, c0.edges);
  assert.deepEqual(shownEdges(c2), []);
  assert.deepEqual(shownEdges({ ...c2, items: c0.items }), c0.edges);
  assert.deepEqual(shownEdges(deleteItem(c0, 'c')), [], 'either end');
  assert.deepEqual(
    c2.items.map((i) => i.id),
    ['c'],
  );
  // The card is in no frame now: a frame drawn round it and sized takes it, another one's it leaves.
  const drawn = { ...c1, frames: [frame('b', 0, 0), frame('d', 0, 0)] };
  const size = { width: 900, height: 900 };
  const taken = resizeFrame(drawn, 'b', size);
  assert.deepEqual(
    taken.items.map((i) => i.frame_id),
    ['b', 'b'],
  );
  assert.equal(resizeFrame(taken, 'd', size).items[0].frame_id, 'b');
  const out = resizeFrame(
    { ...drawn, items: [note('far', 5000, 0, { frame_id: 'a' })] },
    'b',
    size,
  );
  assert.equal(out.items[0].frame_id, 'a', 'a card not in it is not written');
}

// 6. Lines: between any two cards, in frames or not; never to itself, to a frame, or twice.
{
  const c0 = content({
    frames: [frame('a', 0, 0)],
    items: [paper('c', 'p', 10, 10, { frame_id: 'a' }), note('n', 500, 0)],
  });
  const c1 = connect(c0, { from: 'c', to: 'n', fromSide: 'right', toSide: 'left', id: 'e1' });
  assert.deepEqual(
    c1.edges.map((e) => [e.id, e.from_item_id, e.to_item_id, e.kind, e.from_side, e.to_side]),
    [['e1', 'c', 'n', 'supports', 'right', 'left']],
  );
  assert.equal(connect(c1, { from: 'c', to: 'n', id: 'e2' }), c1, 'the same line twice');
  assert.equal(connect(c1, { from: 'c', to: 'c', id: 'e3' }), c1, 'a card to itself');
  assert.equal(connect(c1, { from: 'c', to: 'a', id: 'e4' }), c1, 'a card to a frame');
  assert.equal(connect(c1, { from: 'n', to: 'c', id: 'e5' }).edges.length, 2, 'the other way');
}

// 7. What a save sends: only the rows that changed or went, each with the time it was read at.
{
  const base = content({
    frames: [frame('a', 0, 0, 400, 300, { updated_at: 11 })],
    items: [
      paper('c', 'p', 10, 10, { updated_at: 12 }),
      note('n', 500, 0, { updated_at: 13 }),
      note('gone', 900, 0, { updated_at: 14 }),
    ],
    edges: [edge('e', 'c', 'n', { updated_at: 15 }), edge('e2', 'n', 'gone', { updated_at: 16 })],
  });
  assert.equal(changesToSave(base, base), null, 'nothing changed, nothing sent');

  let local = moveItem(base, 'n', { x: 520, y: 0 });
  local = deleteItem(local, 'gone');
  local = addNote(local, { x: 0, y: 400 }, 'new');
  local = { ...local, title: '新题' };
  const patch = changesToSave(base, local);
  assert.equal(patch.title, '新题');
  assert.equal(patch.title_was, base.title);
  assert.ok(!('frames' in patch), 'a table nothing changed in is not sent');
  assert.deepEqual(
    patch.items.upsert.map((row) => [row.id, row.updated_at]),
    [
      ['n', 13],
      ['new', undefined],
    ],
  );
  // A deletion says which version of the row was seen, as a change does.
  assert.deepEqual(patch.items.delete, [{ id: 'gone', updated_at: 14 }]);
  assert.ok(!('edges' in patch), 'the line goes with its card, on the server too');
  // What the server computes is not sent back.
  for (const row of patch.items.upsert) {
    assert.ok(!('ref' in row) && !('created_at' in row), `${row.id} carries only its content`);
  }
  // A new card has no read time; a changed paper card keeps its label.
  assert.ok(!('updated_at' in patch.items.upsert[1]));
  const relabelled = changesToSave(base, updateItem(base, 'c', { color: 'rose' }));
  assert.equal(relabelled.items.upsert[0].label, '题 p');
  assert.equal(relabelled.items.upsert[0].updated_at, 12);
}

// 8. Taking in the server's canvas: rows changed here and not yet saved stay; the rest is theirs.
{
  const base = content({
    items: [paper('c', 'p', 0, 0), note('n', 500, 0), note('m', 900, 0)],
    edges: [edge('e', 'c', 'n')],
  });
  const local = moveItem(base, 'n', { x: 555, y: 5 }); // not saved yet
  const server = content({
    title: '画布',
    items: [
      paper('c', 'p', 70, 70, { updated_at: 2 }), // moved elsewhere
      note('n', 500, 0),
      paper('sent', 'q', 0, 300, { updated_at: 2 }), // sent in from the reader
    ], // m deleted elsewhere
    edges: [edge('e', 'c', 'n')],
  });
  const { content: merged, external } = mergeRemote(local, base, server);
  const by = Object.fromEntries(merged.items.map((i) => [i.id, i]));
  assert.deepEqual(Object.keys(by).sort(), ['c', 'n', 'sent']);
  assert.deepEqual([by.c.x, by.c.updated_at], [70, 2]);
  assert.equal(by.n.x, 555, 'the unsaved move stays');
  assert.equal(external, true);
  // The move is still to be sent, now against the server's copy.
  assert.deepEqual(
    changesToSave(server, merged).items.upsert.map((i) => i.id),
    ['n'],
  );

  // A row deleted here and not yet saved stays deleted; one the server no longer has, goes.
  const gone = deleteItem(base, 'm');
  const again = mergeRemote(gone, base, { ...base, items: base.items });
  assert.ok(!again.content.items.some((i) => i.id === 'm'));
  assert.equal(again.external, false, 'the server had nothing new');

  // The server's answer to our own save, with new times only, is not news.
  const echoed = {
    ...local,
    items: local.items.map((i) => ({ ...i, updated_at: 9, created_at: 1 })),
  };
  const own = mergeRemote(local, local, echoed);
  assert.equal(own.external, false);
  assert.equal(own.content.items.find((i) => i.id === 'n').updated_at, 9);
}

// 8b. The read time a save sends is the one the reader's change was made on (#71 judges by it).
{
  const read = content({
    items: [note('x', 0, 0, { updated_at: 5 }), note('y', 0, 0, { updated_at: 5 })],
  });
  const local = moveItem(read, 'x', { x: 50, y: 0 });
  assert.equal(changesToSave(read, local).items.upsert[0].updated_at, 5);
  // Written elsewhere with nothing new in it: the move goes on top of that.
  const again = content({
    items: [note('x', 0, 0, { updated_at: 9 }), note('y', 0, 0, { updated_at: 9 })],
  });
  const own = mergeRemote(local, read, again);
  assert.equal(own.content.items[0].x, 50, 'the move stays');
  assert.deepEqual(own.changed, []);
  assert.equal(changesToSave(again, own.content).items.upsert[0].updated_at, 9);
  // Changed elsewhere: theirs, and it is told.
  const elsewhere = content({
    items: [note('x', 77, 0, { updated_at: 9 }), note('y', 0, 0, { updated_at: 9 })],
  });
  const theirs = mergeRemote(local, read, elsewhere);
  assert.equal(theirs.content.items[0].x, 77);
  assert.deepEqual([theirs.changed, theirs.external], [['i:x'], true]);

  // Undoing a delete puts the row back as new: no read time, or it would be refused as deleted.
  const gone = deleteItem(read, 'x');
  const back = changesToSave(gone, read);
  assert.ok(!('updated_at' in back.items.upsert[0]));
}

// 8c. Undo steps, and what goes along with something else.
{
  // An undo step put back on the canvas as the server has it now: the server's own columns are the
  // present ones; a row it no longer has goes as new.
  const step = content({
    items: [
      paper('a', 'p', 0, 0, { updated_at: 10, ref: { state: 'missing_paper' } }),
      paper('b', 'q', 0, 0, { updated_at: 10, ref: { state: 'missing_paper' } }),
      note('gone', 0, 0, { updated_at: 10 }),
    ],
  });
  const now = content({
    items: [paper('a', 'p', 50, 0, { updated_at: 20 }), paper('b', 'q', 0, 0, { updated_at: 20 })],
  });
  const back = saving.onServersCopy(toRegions(step), toRegions(now), toRegions(now));
  assert.deepEqual(
    ['i:a', 'i:b'].map((key) => [
      back.get(key).x,
      back.get(key).updated_at,
      back.get(key).ref.state,
    ]),
    [
      [0, 20, 'ok'],
      [0, 20, 'ok'],
    ],
  );
  assert.equal(back.get('i:b'), toRegions(now).get('i:b'), 'nothing to undo: the row there is');
  const sent = topicKind.request(toRegions(now), back).body;
  assert.deepEqual(
    sent.items.upsert.map((row) => [row.id, row.updated_at]),
    [
      ['a', 20],
      ['gone', undefined],
    ],
  );

  // Deleting a frame does not send its cards: nothing about them has changed.
  const framed = content({
    frames: [frame('f', 0, 0)],
    items: [paper('c', 'p', 10, 10, { frame_id: 'f' }), note('n', 20, 20, { frame_id: 'f' })],
  });
  const removed = changesToSave(framed, deleteFrame(framed, 'f'));
  assert.deepEqual(removed, {
    frames: { upsert: [], delete: [{ id: 'f', updated_at: 1 }] },
  });
  // A card moved as well still goes.
  const movedToo = changesToSave(
    framed,
    moveItem(deleteFrame(framed, 'f'), 'n', { x: 900, y: 900 }),
  );
  assert.deepEqual(
    movedToo.items.upsert.map((i) => i.id),
    ['n'],
  );

  // A change here to a row deleted elsewhere is not dropped without a word.
  const base = content({ items: [note('n', 0, 0), note('m', 0, 0)] });
  const mine = moveItem(base, 'n', { x: 5, y: 5 });
  const theirs = content({ items: [note('m', 0, 0)] });
  assert.deepEqual(mergeRemote(mine, base, theirs).deleted, ['i:n']);

  // Rows that come back in another order are not news.
  const swapped = { ...base, items: [...base.items].reverse() };
  assert.equal(mergeRemote(base, base, swapped).external, false);
}

// 8d. Review round 2: changing a row that is not there changes nothing; a kind named like an
// object property is the reader's, not built in.
{
  const { updateEdge, updateFrame, isBuiltInKind } = canvas;
  const c = content({ items: [note('n', 0, 0)] });
  assert.equal(updateEdge(c, 'gone', { label: 'x' }), c);
  assert.equal(updateItem(c, 'gone', { x: 1 }), c);
  assert.equal(updateFrame(c, 'gone', { x: 1 }), c);
  assert.equal(isBuiltInKind('toString'), false);
  assert.equal(isBuiltInKind('refutes'), true);
}

// 8e. Independent review (B1): a row that says here what it says on the server is the server's row,
// read time and all, also when both changed it (the same frame deleted in two tabs).
{
  const base = content({ items: [note('n', 0, 0, { updated_at: 1, frame_id: 'f' })] });
  const mine = updateItem(base, 'n', { frame_id: null });
  const server = content({ items: [note('n', 0, 0, { updated_at: 9, frame_id: null })] });
  const { content: merged, external } = mergeRemote(mine, base, server);
  assert.equal(merged.items[0].updated_at, 9);
  assert.equal(external, false);
  // Said differently, it is a change on the old copy still, and it is told.
  const moved = updateItem(mine, 'n', { x: 5 });
  assert.deepEqual(mergeRemote(moved, base, server).changed, ['i:n']);
}

// 9. The rows as the saving layer has them, and back; what the board and the server call them.
{
  const c = content({
    title: '题',
    frames: [frame('a', 0, 0)],
    items: [note('n', 0, 0), paper('c', 'p', 0, 0)],
    edges: [edge('e', 'c', 'n')],
  });
  const regions = toRegions({ ...c, updated_at: 7, collection_id: 'k' });
  assert.deepEqual([...regions.keys()], ['title', 'f:a', 'i:n', 'i:c', 'e:e']);
  assert.deepEqual(toContent(regions), c);
  assert.equal(regions.get('title').collection_id, 'k');
  const next = saving.changed(regions, moveItem(c, 'n', { x: 9, y: 9 }));
  assert.equal(next.get('i:c'), regions.get('i:c'), 'a row left alone is the same object');
  assert.deepEqual([next.get('title').updated_at, next.get('title').collection_id], [7, 'k']);
  assert.deepEqual(['f:a', 'i:n', 'e:e'].map(saving.boardId), ['f:a', 'i:n', 'e']);
  // A canvas put in another category elsewhere is no change of its title.
  const moved = new Map(regions).set('title', { ...regions.get('title'), collection_id: 'z' });
  assert.equal(topicKind.request(regions, moved), null);
  // What the list says of it: the latest time on it, or of a save that may only have deleted.
  assert.equal(saving.listed(regions, 0), '7:2');
  assert.equal(saving.listed(regions, 12), '12:2');
}

// 10. New things: a note and a frame where asked, with fresh ids.
{
  const c = addFrame(addNote(content(), { x: 5, y: 6 }, 'n1'), { x: 0, y: 0 }, 'f1');
  assert.equal(c.items[0].kind, 'free');
  assert.deepEqual([c.items[0].x, c.items[0].y], [5, 6]);
  assert.equal(c.frames[0].id, 'f1');
  assert.ok(c.frames[0].width > 0);
}

// 11. Sending from the list: what the reader is told.
{
  const { sendNotice } = spaces;
  assert.equal(sendNotice('读书', 1, 0), '已送入《读书》');
  assert.equal(sendNotice('读书', 0, 1), '已在《读书》上');
  assert.equal(sendNotice('读书', 2, 1), '已送入《读书》 2 篇，1 篇已在画布上');
}

// 12. A new frame looks for room (#81): the free place nearest to where it was asked for, in view if
// there is one there.
{
  const { emptySpot, NEW_FRAME } = canvas;
  const size = { width: 100, height: 60 };
  const touches = (at, boxes, room = 32) =>
    boxes.some(
      (b) =>
        at.x < b.x + b.width + room &&
        b.x < at.x + size.width + room &&
        at.y < b.y + b.height + room &&
        b.y < at.y + size.height + room,
    );
  const box = (x, y, width = 100, height = 60) => ({ x, y, width, height });
  assert.deepEqual(emptySpot([], size, { x: 5, y: 7 }), { x: 5, y: 7 }, 'free: where asked');
  // In the way: the shortest way out, here up (a wide box).
  assert.deepEqual(emptySpot([box(-500, 0, 1000, 200)], size, { x: 0, y: 20 }), { x: 0, y: -92 });
  // A gap exactly as large as is needed is found.
  const gap = [box(0, 0, 100, 300), box(264, 0, 100, 300)];
  assert.deepEqual(emptySpot(gap, size, { x: 120, y: 100 }), { x: 132, y: 100 });
  // The nearest free place is out of view, a farther one is in it: the one in view.
  const wall = [box(0, 0, 400, 300)];
  const view = { x: 0, y: 0, width: 400, height: 400 };
  assert.deepEqual(emptySpot(wall, size, { x: 150, y: 20 }), { x: 150, y: -92 });
  assert.deepEqual(emptySpot(wall, size, { x: 150, y: 20 }, view), { x: 150, y: 332 });
  // No room in view, or a view smaller than the frame: none there, and one somewhere.
  assert.equal(emptySpot([box(0, 0, 400, 400)], size, { x: 1, y: 1 }, view), null);
  assert.equal(emptySpot([], size, { x: 0, y: 0 }, { x: 0, y: 0, width: 99, height: 99 }), null);
  // Against the exhaustive answer, on boards made of whole numbers.
  let seed = 7;
  const random = (n) => {
    seed = (seed * 48271) % 2147483647;
    return seed % n;
  };
  for (let round = 0; round < 40; round += 1) {
    const boxes = Array.from({ length: 1 + random(7) }, () =>
      box(random(30) * 10, random(30) * 10, 20 + random(12) * 10, 20 + random(12) * 10),
    );
    const near = { x: random(300), y: random(300) };
    const at = emptySpot(boxes, size, near);
    assert.ok(!touches(at, boxes), `round ${round}: covers nothing`);
    const far = Math.hypot(at.x - near.x, at.y - near.y);
    for (let x = near.x - 300; x <= near.x + 300; x += 7) {
      for (let y = near.y - 300; y <= near.y + 300; y += 7) {
        if (Math.hypot(x - near.x, y - near.y) < far - 1e-6) {
          assert.ok(touches({ x, y }, boxes), `round ${round}: ${x},${y} is nearer than ${far}`);
        }
      }
    }
  }
  // A canvas full of cards all over each other.
  const many = Array.from({ length: 1000 }, (_, i) =>
    box((i * 37) % 9000, (i * 91) % 9000, 260, 124),
  );
  assert.ok(emptySpot(many, NEW_FRAME, { x: 4000, y: 4000 }));
}

// 13. Resizing a frame settles its cards, in the same change (#81): in when their middle is inside
// and they are in no other frame, out when it no longer is.
{
  const { resizeFrame } = canvas;
  const c0 = content({
    frames: [frame('a', 0, 0), frame('b', 900, 0)],
    items: [
      note('stays', 10, 10, { frame_id: 'a', width: 100, height: 100 }),
      note('leaves', 250, 10, { frame_id: 'a', width: 100, height: 100 }),
      note('free', 500, 10, { width: 100, height: 100 }),
      note('edge', 551, 10, { width: 100, height: 100 }), // its middle just outside 600
      note('others', 500, 150, { frame_id: 'b', width: 100, height: 100 }),
    ],
  });
  const frames = (c) => Object.fromEntries(c.items.map((i) => [i.id, i.frame_id]));
  const larger = resizeFrame(c0, 'a', { width: 600, height: 300 });
  assert.deepEqual([larger.frames[0].width, larger.frames[0].height], [600, 300]);
  assert.deepEqual(frames(larger), {
    stays: 'a',
    leaves: 'a',
    free: 'a',
    edge: null,
    others: 'b',
  });
  const smaller = resizeFrame(c0, 'a', { width: 200, height: 300 });
  assert.deepEqual(frames(smaller), {
    stays: 'a',
    leaves: null,
    free: null,
    edge: null,
    others: 'b',
  });
  // Only the cards that came in or went out are sent, in one save with the frame; none moved.
  const patch = changesToSave(c0, larger);
  assert.deepEqual(
    [patch.frames.upsert.map((f) => f.id), patch.items.upsert.map((i) => i.id)],
    [['a'], ['free']],
  );
  assert.deepEqual([larger.items[2].x, larger.items[2].y], [500, 10]);
  assert.equal(resizeFrame(c0, 'gone', { width: 1, height: 1 }), c0);
}

// 14. Sizes without a stored one (#81), and how many lines of a title a card of a height takes:
// at most three, and always one with the authors under it, at the board's smallest card too.
{
  const { titleLines, NOTE_CARD, PAPER_CARD } = canvas;
  assert.deepEqual(PAPER_CARD, { width: 260, height: 124 });
  assert.deepEqual(NOTE_CARD, { width: 272, height: 168 });
  assert.equal(titleLines(PAPER_CARD.height), 3);
  assert.equal(titleLines(2400), 3);
  assert.equal(titleLines(80), 1);
  assert.equal(titleLines(10), 1);
  assert.equal(titleLines(100), 2);
}

// 15. Deleting what is not there is no change: no empty undo step that would drop the redo ones,
// now that Delete works wherever the focus is (#81).
{
  const { deleteEdge } = canvas;
  const c = content({ frames: [frame('f', 0, 0)], items: [note('n', 0, 0)] });
  assert.equal(deleteItem(c, 'gone'), c);
  assert.equal(deleteFrame(c, 'gone'), c);
  assert.equal(deleteEdge(c, 'gone'), c);
}

// 16. S13 (#80): a canvas holds 1000 cards, as the server says. The page asks how many more fit
// before it makes one, so that nothing is made that cannot be saved.
{
  const { MAX_ITEMS, roomFor } = canvas;
  assert.equal(MAX_ITEMS, 1000);
  const many = (n) => content({ items: Array.from({ length: n }, (_, i) => note(`n${i}`, i, 0)) });
  assert.equal(roomFor(many(0)), 1000);
  assert.equal(roomFor(many(999)), 1);
  assert.equal(roomFor(many(1000)), 0);
  assert.equal(roomFor(many(1001)), 0, 'never below none');
}

console.log('topic canvas tests passed');
