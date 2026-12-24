// What one row says of another on a canvas (#80): the cards at a line's ends, the frame a card is in.
// Either may be of something that is not there. Nothing is deleted or changed along with a card or a
// frame; a line whose card is gone is kept, does not show, and shows again when the card is back.
// Through the page's own hook, so that undo is what the reader has: `test-saving-core.mjs` has the rules.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  canvas,
  edgeRow,
  fire,
  frameRow,
  look,
  note,
  open,
  serve,
  steps,
} from './topic-space-bench.mjs';

const two = (extra = {}) => ({
  items: [note('n1'), note('n2', 300)],
  edges: [edgeRow('e', 'n1', 'n2', { label: '原来的字' })],
  ...extra,
});
/** What the board draws. */
const seen = ({ items, edges }) => {
  const cards = new Set(items.map((item) => item.id));
  const drawn = edges.filter((e) => cards.has(e.from_item_id) && cards.has(e.to_item_id));
  return [...cards, ...drawn.map((e) => `${e.id}:${e.label}`)].sort();
};
const whole = (label = '原来的字') => [`e:${label}`, 'n1', 'n2'];
const inLibrary = (net) => seen(net.space);
const reword = (label) => (c) => canvas.updateEdge(c, 'e', { label });
const write = (body_markdown, id) => (c) => canvas.updateItem(c, id, { body_markdown });
const elsewhere = (net, table, id, patch) =>
  net.elsewhere({ [table]: { upsert: [{ ...net.row(id, table), ref: undefined, ...patch }] } });
const lineTold = '有 1 条线看不见了：连着的卡已在别处删掉';

const cases = {
  // --- One window -------------------------------------------------------------------------------

  async 'a card with a line deleted, undone, deleted again, undone: each save names the card alone'() {
    const net = serve('rel-one', two());
    const page = await open('rel-one');
    const deleted = page.now().content;
    page.change((c) => canvas.deleteItem(c, 'n2'));
    assert.deepEqual(seen(page.now().content), ['n1']);
    await page.save();
    assert.deepEqual(inLibrary(net), ['n1']);
    for (const [go, want] of [
      ['undo', whole()],
      ['redo', ['n1']],
      ['undo', whole()],
    ]) {
      page.now()[go]();
      assert.deepEqual(seen(page.now().content), want, go);
      const s = await page.save();
      assert.deepEqual(seen(s.content), want, `${go}, saved`);
      assert.deepEqual(inLibrary(net), want, `${go}, in the library`);
      assert.equal(s.notice, '');
    }
    assert.equal(net.patches.length, 4);
    assert.deepEqual(
      net.patches.map((body) =>
        Object.keys(body)
          .filter((key) => key !== 'save')
          .sort(),
      ),
      Array(4).fill(['items', 'keepalive']),
    );
    assert.deepEqual(page.now().content.edges, deleted.edges);
    page.unmount();
  },
  async 'a line reworded, its card deleted, both undone one after the other'() {
    const net = serve('rel-steps', two());
    const page = await open('rel-steps');
    page.change(reword('改过的字'));
    await page.save();
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    page.now().undo();
    assert.deepEqual(seen((await page.save()).content), whole('改过的字'));
    page.now().undo();
    assert.deepEqual(seen((await page.save()).content), whole());
    assert.deepEqual(inLibrary(net), whole());
    page.now().redo();
    page.now().redo();
    assert.deepEqual(seen((await page.save()).content), ['n1']);
    page.unmount();
  },
  async 'a line deleted, then its card, both undone'() {
    const net = serve('rel-line', two());
    const page = await open('rel-line');
    page.change((c) => canvas.deleteEdge(c, 'e'));
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    page.now().undo();
    assert.deepEqual(seen((await page.save()).content), ['n1', 'n2']);
    page.now().undo();
    assert.deepEqual(seen((await page.save()).content), whole());
    assert.deepEqual(inLibrary(net), whole());
    page.unmount();
  },
  async 'a frame deleted and undone: its cards are in it again, and only the frame is sent'() {
    const net = serve('rel-frame', {
      items: [note('n1', 0, { frame_id: 'f' }), note('n2', 9, { frame_id: 'f' })],
      frames: [frameRow('f')],
    });
    const page = await open('rel-frame');
    page.change((c) => canvas.deleteFrame(c, 'f'));
    await page.save();
    page.now().undo();
    const s = await page.save();
    assert.equal(s.notice, '');
    assert.deepEqual(
      net.space.items.map((item) => item.frame_id),
      ['f', 'f'],
    );
    assert.deepEqual(
      net.patches.map((body) => Boolean(body.items)),
      [false, false],
    );
    const moved = canvas.moveFrame(s.content, 'f', { x: 10, y: 0 });
    assert.deepEqual(
      moved.items.map((item) => item.x),
      [10, 19],
      'they go with it',
    );
    page.unmount();
  },

  // --- With somebody else ------------------------------------------------------------------------

  async 'a card somebody has just written in, deleted here: it stays with its line, and that is told'() {
    const net = serve('rel-stays', two());
    const page = await open('rel-stays');
    await elsewhere(net, 'items', 'n2', { body_markdown: '别处写的' });
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    const s = await page.save();
    assert.deepEqual(seen(s.content), whole());
    assert.deepEqual(inLibrary(net), whole());
    assert.equal(s.notice, '有 1 处别处刚改过，没有删掉');
    page.unmount();
  },
  async 'a line reworded elsewhere, not seen here; its card deleted and brought back: their words'() {
    for (const [when, meanwhile] of [
      ['before the answer', 'hold'],
      ['after it', 'save'],
      ['after they were read', 'focus'],
    ]) {
      const net = serve(`rel-words-${meanwhile}`, two());
      const page = await open(`rel-words-${meanwhile}`);
      if (meanwhile !== 'focus') await elsewhere(net, 'edges', 'e', { label: '别处改的' });
      page.change((c) => canvas.deleteItem(c, 'n2'));
      const go = meanwhile === 'hold' ? net.hold('patch') : null;
      const saving = page.save();
      await steps();
      if (!go) await saving;
      if (meanwhile === 'focus') {
        await elsewhere(net, 'edges', 'e', { label: '别处改的' });
        await fire('focus');
      }
      assert.equal(page.now().canUndo, true, `${when}: what does not show is no news`);
      assert.equal(page.now().notice, '', when);
      page.now().undo();
      go?.();
      await saving;
      const s = await page.save();
      assert.deepEqual(seen(s.content), whole('别处改的'), when);
      assert.deepEqual(inLibrary(net), whole('别处改的'), `${when}: in the library`);
      page.unmount();
    }
  },
  async 'a line deleted here that stays, reworded elsewhere, and does not show: undoing its card keeps it'() {
    const net = serve('rel-kept', two());
    const page = await open('rel-kept');
    await elsewhere(net, 'edges', 'e', { label: '别处改的' });
    page.change((c) => canvas.deleteEdge(c, 'e'));
    const go = net.hold('patch');
    const saving = page.save();
    await steps();
    page.change((c) => canvas.deleteItem(c, 'n2'));
    go();
    await saving;
    let s = await page.save();
    assert.equal(s.notice, '有 1 处别处刚改过，没有删掉');
    assert.deepEqual(seen(s.content), ['n1']);
    s.undo();
    s = await page.save();
    assert.deepEqual(seen(s.content), whole('别处改的'));
    assert.deepEqual(inLibrary(net), whole('别处改的'));
    page.unmount();
  },
  async 'a card put on it elsewhere is news: an older step would delete it'() {
    const net = serve('rel-new', two());
    const page = await open('rel-new');
    page.change(write('这边', 'n1'));
    await page.save();
    assert.equal(page.now().canUndo, true);
    await net.elsewhere({ items: { upsert: [note('n3', 600)] } });
    await fire('focus');
    assert.deepEqual(seen(page.now().content), [...whole(), 'n3']);
    assert.equal(page.now().canUndo, false);
    page.unmount();
  },
  async 'their words come back with the card, and no older step takes them away again'() {
    const net = serve('rel-older', two());
    const page = await open('rel-older');
    page.change(write('一', 'n1'));
    await page.save();
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    await elsewhere(net, 'edges', 'e', { label: '别处改的' });
    await fire('focus');
    page.now().undo();
    let s = await page.save();
    assert.deepEqual(seen(s.content), whole('别处改的'));
    for (let i = 0; i < 3 && page.now().canUndo; i += 1) page.now().undo();
    s = await page.save();
    assert.deepEqual(seen(s.content), whole('别处改的'), 'undone as far as it goes');
    while (page.now().canRedo) page.now().redo();
    s = await page.save();
    assert.deepEqual(seen(s.content), ['n1'], 'and the deletion can be done again');
    assert.equal(net.row('e', 'edges').label, '别处改的');
    page.unmount();
  },
  async 'a hidden line deleted elsewhere: undoing something else does not put it back'() {
    const net = serve('rel-gone', { ...two(), items: [...two().items, note('n3', 600)] });
    const page = await open('rel-gone');
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    page.change(write('不相干的', 'n3'));
    await page.save();
    await net.elsewhere({ edges: { delete: ['e'] } });
    await fire('focus');
    page.now().undo();
    await page.save();
    assert.equal(net.row('n3').body_markdown, '正文', 'the one step is undone');
    assert.equal(net.row('e', 'edges'), undefined, 'and nothing else is written');
    page.now().redo();
    await page.save();
    assert.equal(net.row('e', 'edges'), undefined);
    page.unmount();
  },
  async 'the deletion done again: the line it hides is as the library has it'() {
    const net = serve('rel-again', two());
    const page = await open('rel-again');
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    await elsewhere(net, 'edges', 'e', { label: '别处改的' });
    await fire('focus');
    page.now().undo();
    await page.save();
    page.now().redo();
    await page.save();
    assert.equal(net.row('e', 'edges').label, '别处改的');
    assert.deepEqual(seen(page.now().content), ['n1']);
    page.now().undo();
    assert.deepEqual(seen((await page.save()).content), whole('别处改的'));
    page.unmount();
  },
  async 'a hidden line gone from the library: the undo is still there'() {
    const net = serve('rel-purged', two());
    const page = await open('rel-purged');
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    await net.elsewhere({ edges: { delete: ['e'] } });
    page.change(write('不相干的', 'n1'));
    const s = await page.save();
    assert.equal(s.canUndo, true);
    page.now().undo();
    page.now().undo();
    assert.ok(seen((await page.save()).content).includes('n2'));
    page.unmount();
  },
  async 'a frame and a card in it deleted together, the frame renamed elsewhere, undone before the answer'() {
    const net = serve('rel-both', {
      items: [note('n1', 0, { frame_id: 'f', body_markdown: '重要笔记' })],
      frames: [frameRow('f')],
    });
    const page = await open('rel-both');
    await elsewhere(net, 'frames', 'f', { title: '那边' });
    page.change((c) => canvas.deleteFrame(canvas.deleteItem(c, 'n1'), 'f'));
    const go = net.hold('patch');
    const saving = page.save();
    await steps();
    page.now().undo();
    go();
    await saving;
    const s = await page.save();
    assert.equal(s.content.items[0]?.body_markdown, '重要笔记');
    assert.equal(net.row()?.body_markdown, '重要笔记');
    page.unmount();
  },
  async 'words written in a card stay when its frame is deleted elsewhere'() {
    const net = serve('rel-writes', {
      items: [note('n1', 0, { frame_id: 'f' })],
      frames: [frameRow('f')],
    });
    const page = await open('rel-writes');
    page.change(write('我写的一大段', 'n1'));
    await net.elsewhere({ frames: { delete: ['f'] } });
    const s = await page.save();
    assert.equal(s.content.items[0].body_markdown, '我写的一大段');
    assert.equal(net.row().body_markdown, '我写的一大段');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'no room for a frame: the card in it and the line to that card are saved'() {
    const net = serve(
      'rel-room',
      { ...two(), frames: [frameRow('f0')] },
      { limits: { frames: 1 } },
    );
    const page = await open('rel-room');
    page.change((c) => ({
      ...c,
      frames: [...c.frames, frameRow('f1')],
      items: [...c.items, note('c1', 9, { frame_id: 'f1' })],
      edges: [...c.edges, edgeRow('e1', 'n1', 'c1', { label: '新线' })],
    }));
    const s = await page.save();
    assert.deepEqual(inLibrary(net), ['c1', 'e1:新线', ...whole()].sort());
    assert.deepEqual(seen(s.content), inLibrary(net));
    assert.equal(s.saveState, 'refused', 'the frame alone waits');
    assert.equal(s.content.frames.length, 2);
    assert.equal(s.notice, '');
    page.unmount();
  },

  // --- Saved, and no longer to be seen -------------------------------------------------------------

  async 'a line drawn or reworded here that no longer shows is told, once, and shows again with its card'() {
    for (const [what, act, label] of [
      ['reworded', reword('我改的字'), '我改的字'],
      [
        'of a kind the server tidies',
        (c) => canvas.updateEdge(c, 'e', { label: '我改的字', kind: ' 因果 ' }),
        '我改的字',
      ],
      [
        'drawn',
        (c) => ({ ...c, edges: [edgeRow('e', 'n1', 'n2', { label: '我画的' })] }),
        '我画的',
      ],
    ]) {
      const net = serve(`rel-told-${what}`, two(what === 'drawn' ? { edges: [] } : {}));
      const page = await open(`rel-told-${what}`);
      const card = net.row('n2');
      page.change(act);
      await net.elsewhere({ items: { delete: ['n2'] } });
      const s = await page.save();
      assert.equal(s.notice, lineTold, what);
      assert.deepEqual(seen(s.content), ['n1']);
      s.dismissNotice();
      page.change(write('接着写', 'n1'));
      await page.save();
      await fire('focus');
      assert.equal(page.now().notice, '', `${what}: told once`);
      await net.elsewhere({ items: { upsert: [{ ...card, updated_at: undefined }] } });
      await fire('focus');
      assert.deepEqual(seen(page.now().content), whole(label), `${what}: back with its card`);
      assert.equal(page.now().notice, '');
      page.unmount();
    }
  },
  async 'a line reworded on both sides, and its card deleted there: both are told, each of them true'() {
    const net = serve('rel-told-both', two());
    const page = await open('rel-told-both');
    page.change(reword('我改的字'));
    await elsewhere(net, 'edges', 'e', { label: '别处改的' });
    await net.elsewhere({ items: { delete: ['n2'] } });
    const s = await page.save();
    assert.equal(s.notice, `${lineTold}；有 1 处在别处改过，已换成那边的内容`);
    assert.deepEqual([...s.flashed], [], 'nothing to mark: it is not on the board');
    page.unmount();
  },
  async 'nothing is marked that is not on the board'() {
    for (const [what, act, notice] of [
      ['deleted', (c) => canvas.deleteEdge(c, 'e'), '有 1 处别处刚改过，没有删掉'],
      [
        'reworded',
        (c) => canvas.deleteItem(reword('我改的字')(c), 'n2'),
        '有 1 处在别处改过，已换成那边的内容',
      ],
    ]) {
      const net = serve(`rel-mark-${what}`, two());
      const page = await open(`rel-mark-${what}`);
      await elsewhere(net, 'edges', 'e', { label: '别处改的' });
      if (what === 'deleted') await net.elsewhere({ items: { delete: ['n2'] } });
      page.change(act);
      const s = await page.save();
      assert.equal(s.notice, notice, what);
      assert.deepEqual([...s.flashed], [], what);
      page.unmount();
    }
  },
  async 'both cards of a line reworded here deleted elsewhere: told once, and true'() {
    const net = serve('rel-told-ends', two());
    const page = await open('rel-told-ends');
    page.change(reword('我改的字'));
    await net.elsewhere({ items: { delete: ['n1', 'n2'] } });
    assert.equal((await page.save()).notice, lineTold);
    page.unmount();
  },
  async 'told also when the page reads of the deletion before its own save has gone'() {
    const net = serve('rel-told-read', two());
    const page = await open('rel-told-read');
    page.change(reword('我改的字'));
    await net.elsewhere({ items: { delete: ['n2'] } });
    await fire('focus');
    await page.save();
    assert.equal(page.now().notice, lineTold);
    assert.equal(net.row('e', 'edges').label, '我改的字');
    page.unmount();
  },
  async 'not told: a line nobody here has touched, or saved long since, or whose card the reader deleted'() {
    for (const [what, before, act] of [
      ['untouched', null, write('别的', 'n1')],
      ['saved before', reword('早就存了'), write('别的', 'n1')],
      ['undone', null, null],
    ]) {
      const net = serve(`rel-quiet-${what}`, two());
      const page = await open(`rel-quiet-${what}`);
      if (before) page.change(before);
      if (before) await page.save();
      await net.elsewhere({ items: { delete: ['n2'] } });
      if (act) page.change(act);
      else {
        page.change(reword('又不要了'));
        page.now().undo();
      }
      await page.save();
      await fire('focus');
      assert.equal(page.now().notice, '', what);
      assert.deepEqual(seen(page.now().content), ['n1'], what);
      page.unmount();
    }
    const net = serve('rel-quiet-mine', two());
    const page = await open('rel-quiet-mine');
    page.change(reword('改了又连卡一起删'));
    page.change((c) => canvas.deleteItem(c, 'n2'));
    assert.equal((await page.save()).notice, '', 'the reader deleted the card');
    assert.deepEqual(inLibrary(net), ['n1']);
    page.now().undo();
    assert.deepEqual(seen((await page.save()).content), whole('改了又连卡一起删'));
    page.unmount();
  },
  async 'a line to a card deleted elsewhere, taken back before the answer: nothing to tell'() {
    const net = serve('rel-took-back', two({ edges: [] }));
    const page = await open('rel-took-back');
    await net.elsewhere({ items: { delete: ['n2'] } });
    page.change((c) => ({ ...c, edges: [edgeRow('e', 'n1', 'n2')] }));
    const go = net.hold('patch');
    const saving = page.save();
    await steps();
    page.now().undo();
    go();
    await saving;
    assert.equal((await page.save()).notice, '');
    page.unmount();
  },
  async 'in the background it waits, and is told when somebody looks'() {
    const net = serve('rel-hidden', two());
    const page = await open('rel-hidden');
    page.change(reword('我改的字'));
    await net.elsewhere({ items: { delete: ['n2'] } });
    await look('hidden');
    await steps();
    assert.equal(page.now().notice, '');
    assert.deepEqual(
      seen(page.now().content),
      whole('我改的字'),
      'nothing goes while nobody looks',
    );
    await look('visible');
    await steps();
    assert.equal(page.now().notice, lineTold);
    page.unmount();
  },
};

// The page takes the lines from one place, for drawing, editing and the kinds offered alike.
const source = readFileSync(new URL('../src/canvas/TopicCanvasPage.tsx', import.meta.url), 'utf8');
assert.match(source, /shownEdges\(content\)/);
assert.doesNotMatch(source, /\bcontent\??\.edges\b/, 'these have the lines that do not show too');

const only = process.argv[2] ?? '';
const failed = [];
for (const [name, run] of Object.entries(cases)) {
  if (!name.startsWith(only)) continue;
  try {
    await run();
  } catch (error) {
    failed.push(name);
    console.log(`FAILED ${name}\n  ${error.stack.split('\n').slice(0, 10).join('\n  ')}`);
  }
}
assert.deepEqual(failed, []);
console.log(`topic canvas relations tests passed (${Object.keys(cases).length} cases)`);
process.exit(0);
