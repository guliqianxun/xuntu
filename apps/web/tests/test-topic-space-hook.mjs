// useTopicSpace (#53) on the saving layer (#80): what one canvas's page shows and sends through undo,
// refusals, lost answers, leaving and coming back. The rules of saving are tried one by one in
// `test-saving-core.mjs`; here they are met through the page, its timers and its events.
import assert from 'node:assert/strict';
import {
  canvas,
  edgeRow,
  fire,
  fireTimer,
  frameRow,
  loads,
  look,
  note,
  open,
  serve,
  steps,
  timeouts,
  timers,
} from './topic-space-bench.mjs';
import { TOPIC_CANVAS_DELETED_EVENT as TOPIC_CANVAS_DELETED } from '../src/app/topic-spaces.ts';

const cardOf = (content, id = 'n1') => content.items.find((item) => item.id === id);
const edit =
  (body_markdown, id = 'n1') =>
  (c) =>
    canvas.updateItem(c, id, { body_markdown });
const move =
  (x, id = 'n1') =>
  (c) =>
    canvas.moveItem(c, id, { x, y: 0 });
const POLL = 'interval';

const cases = {
  async '「知道了」 is one save of every card with that change, and one step to undo (#56)'() {
    const digest = (c) => c.repeat(12);
    const lit = (id, now = digest('a')) =>
      note(id, 0, {
        kind: 'highlight',
        ref_paper_id: 'p',
        ref_object_id: 'o',
        attrs: { seen: { seal: digest('1') } },
        ref: { state: 'ok', paper_title: '', year: null, now: { seal: now } },
      });
    const net = serve('put-away', { items: [lit('h1'), lit('h2'), lit('h3', digest('b'))] });
    const page = await open('put-away');
    const seen = (id) => net.space.items.find((row) => row.id === id).attrs.seen.seal;
    page.change((c) => canvas.putAway(c, 'h1'));
    let s = await page.save();
    assert.equal(net.patches.length, 1, 'one save');
    assert.deepEqual([seen('h1'), seen('h2'), seen('h3')], [digest('a'), digest('a'), digest('1')]);
    assert.deepEqual(
      s.content.items.map((item) => canvas.changedParts(item).length),
      [0, 0, 1],
    );
    s.undo();
    s = await page.save();
    assert.deepEqual([seen('h1'), seen('h2')], [digest('1'), digest('1')], 'one step back');
    assert.deepEqual(
      s.content.items.map((item) => canvas.changedParts(item).length),
      [1, 1, 1],
    );
    s.redo();
    s = await page.save();
    assert.deepEqual([seen('h1'), seen('h2')], [digest('a'), digest('a')]);
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'an undo and a redo after a save go on the version the server has now'() {
    const net = serve('undo', { items: [note('n1')] });
    const page = await open('undo');
    page.change(move(100));
    assert.equal(cardOf((await page.save()).content).x, 100);
    page.now().undo();
    let s = await page.save();
    assert.equal(net.row().x, 0, 'the undo was written');
    assert.equal(cardOf(s.content).x, 0, 'and not turned back');
    assert.equal(s.notice, '', 'no conflict with our own save');
    s.redo();
    s = await page.save();
    assert.equal(net.row().x, 100);
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'undo and redo bring back the columns of the reader, not old ones of the server'() {
    const paper = (state) => note('p', 0, { kind: 'paper', ref_paper_id: 'x', ref: { state } });
    const net = serve('undo-ref', { items: [paper('missing_paper'), note('n1')] });
    const page = await open('undo-ref');
    page.change(move(40));
    page.change(move(50, 'p'));
    await page.save();
    // The paper has come to this machine since: only the server says so.
    net.space.items = net.space.items.map((row) =>
      row.id === 'p' ? { ...row, ref: { state: 'ok', title: '题名' } } : row,
    );
    await fire('focus');
    assert.equal(cardOf(page.now().content, 'p').ref.state, 'ok');
    page.now().undo();
    let p = cardOf(page.now().content, 'p');
    assert.equal(p.x, 0);
    assert.equal(p.ref.state, 'ok', 'a card the undo changed');
    page.now().undo();
    p = cardOf(page.now().content, 'p');
    assert.equal(p.ref.state, 'ok', 'a card it did not');
    page.now().redo();
    page.now().redo();
    p = cardOf(page.now().content, 'p');
    assert.deepEqual([p.x, p.ref.state], [50, 'ok']);
    const s = await page.save();
    assert.equal(s.notice, '');
    assert.equal(s.saveState, 'saved');
    page.unmount();
  },
  async 'a save the server refuses waits for the next change'() {
    const net = serve('refused', { items: [note('n1')] });
    const refusal = { status: 422, body: { detail: '这块画布最多 1000 张卡，还能放 0 张' } };
    net.instead.patch = refusal;
    const page = await open('refused');
    page.change(move(50));
    let s = await page.save();
    assert.equal(s.saveState, 'refused');
    assert.equal(s.saveError, '这块画布最多 1000 张卡，还能放 0 张');
    assert.deepEqual(timeouts(), [], 'nothing scheduled after a refusal');
    assert.equal(net.patches.length, 1);
    page.change(move(60));
    assert.deepEqual(timeouts(), [700], 'the next change tries again');
    s = page.now();
    assert.equal(s.saveState, 'pending');
    assert.equal(s.saveError, '', 'and the old refusal is not shown');
    net.instead = {};
    net.down = true;
    s = await page.save();
    assert.equal(s.saveState, 'offline');
    assert.equal(s.saveError, '');
    net.down = false;
    await page.calm();
    assert.equal(net.row().x, 60);
    page.unmount();
    await steps();
  },
  async 'left while the server cannot be reached: no timer, one try, and it is here on coming back'() {
    const net = serve('offline', { items: [note('n1')] });
    const page = await open('offline');
    page.change(move(88));
    net.down = true;
    page.unmount();
    page.change(move(89)); // a field committing as it goes
    await steps();
    assert.deepEqual(timeouts(), [], 'no retry timer after the page is gone');
    assert.equal(net.patches.length, 1, 'one try for the whole way out');
    await fire('focus');
    assert.deepEqual(timeouts(), [], 'nor after a look at the window');
    net.down = false;
    const again = await open('offline');
    const s = await again.calm();
    assert.equal(cardOf(s.content).x, 89);
    assert.equal(net.row().x, 89, 'and saved');
    assert.equal(s.saveState, 'saved');
    again.unmount();
    await steps();
  },
  async 'an answer that does not come in half a minute is no answer: asked, and sent if need be'() {
    const net = serve('never', { items: [note('n1')] });
    const page = await open('never');
    const real = AbortSignal.timeout;
    const limits = [];
    AbortSignal.timeout = (ms) => {
      const control = new AbortController();
      limits.push({ ms, end: () => control.abort(new DOMException('', 'TimeoutError')) });
      return control.signal;
    };
    try {
      net.hold('patch');
      page.change(move(1));
      void page.now().saveNow();
      await steps();
      assert.equal(page.now().saveState, 'saving');
      assert.equal(limits.at(-1).ms, 30_000);
      limits.at(-1).end();
      await steps();
      assert.equal(page.now().saveState, 'offline');
    } finally {
      AbortSignal.timeout = real;
    }
    net.before = async () => {};
    assert.equal((await page.calm()).saveState, 'saved');
    assert.equal(net.row().x, 1);
    page.unmount();
    await steps();
  },
  async 'left offline, saved later by a look at the window: then it is let go of'() {
    const net = serve('let-go', { items: [note('n1')] });
    const page = await open('let-go');
    net.down = true;
    page.change(move(7));
    page.unmount();
    await steps();
    net.down = false;
    await fire('focus');
    assert.equal(net.row().x, 7, 'saved, with nobody on the canvas');
    net.asked.length = 0;
    await fire('focus');
    assert.deepEqual(net.asked, [], 'and not read again at every look');
    assert.equal(await fire('beforeunload'), false);
  },
  async 'offline, changed again: it still says so'() {
    const net = serve('still-offline', { items: [note('n1')] });
    const page = await open('still-offline');
    net.down = true;
    page.change(move(1));
    assert.equal((await page.save()).saveState, 'offline');
    page.change(move(2));
    assert.equal(page.now().saveState, 'offline');
    net.down = false;
    assert.equal((await page.calm()).saveState, 'saved');
    page.unmount();
  },
  async 'changed while a save is out, left, opened again: shown at once, written in order'() {
    const net = serve('inflight', { items: [note('n1')] });
    const page = await open('inflight');
    const release = net.hold('patch');
    page.change(move(100));
    void page.now().saveNow();
    await steps();
    page.change(move(200));
    page.unmount();
    const next = await open('inflight');
    assert.equal(cardOf(next.now().content).x, 200, 'nothing to wait for');
    release();
    await steps();
    const s = await next.calm();
    assert.deepEqual(
      net.patches.map((patch) => patch.items.upsert[0].x),
      [100, 200],
      'the first save first',
    );
    assert.equal(net.row().x, 200);
    assert.equal(cardOf(s.content).x, 200);
    assert.equal(s.notice, '');
    next.unmount();
    await steps();
    assert.deepEqual(timeouts(), []);
  },
  async 'a short visit in between changes nothing'() {
    const net = serve('chain', { items: [note('n1')] });
    const page = await open('chain');
    const release = net.hold('patch');
    page.change(move(111));
    page.unmount(); // its save is on its way
    await steps();
    (await open('chain')).unmount();
    const third = await open('chain');
    assert.equal(cardOf(third.now().content).x, 111);
    release();
    await steps();
    assert.equal(net.row().x, 111);
    assert.equal((await third.calm()).saveState, 'saved');
    assert.equal(net.patches.length, 1);
    third.unmount();
    await steps();
    assert.deepEqual(timeouts(), []);
  },
  async 'a refused change is kept over a visit, still said to be refused'() {
    const net = serve('refused-left', { items: [note('n1')] });
    net.instead.patch = { status: 413, body: { detail: '一次提交不能超过 16 MB' } };
    const page = await open('refused-left');
    page.change(move(5));
    await page.save();
    page.unmount();
    await steps();
    assert.equal(net.patches.length, 1, 'not sent again on leaving');
    const again = await open('refused-left');
    const s = again.now();
    assert.equal(cardOf(s.content).x, 5);
    assert.equal(s.saveState, 'refused');
    assert.equal(s.saveError, '一次提交不能超过 16 MB');
    assert.deepEqual(timeouts(), [], 'and not sent again by itself');
    net.instead = {};
    again.change(move(6));
    await again.calm();
    assert.equal(net.row().x, 6);
    again.unmount();
    await steps();
  },
  async 'S35 deleted elsewhere: the same words however it is found out'() {
    const says = '有 1 处在别处删掉了，这里的改动没有保存';
    // By a save.
    let net = serve('deleted-1', { items: [note('n1'), note('n2')] });
    let page = await open('deleted-1');
    await net.elsewhere({ items: { delete: ['n1'] } });
    page.change(move(30));
    let s = await page.save();
    assert.equal(s.notice, says);
    assert.equal(cardOf(s.content), undefined);
    page.unmount();
    // By reading.
    net = serve('deleted-2', { items: [note('n1'), note('n2')] });
    page = await open('deleted-2');
    page.change(move(30));
    await net.elsewhere({ items: { delete: ['n1'] } });
    await fire('focus');
    assert.equal(page.now().notice, says);
    page.unmount();
    // On the next visit, changed offline on the last.
    net = serve('deleted-3', { items: [note('n1'), note('n2')] });
    page = await open('deleted-3');
    net.down = true;
    page.change(move(30));
    page.unmount();
    await steps();
    await net.elsewhere({ items: { delete: ['n1'] } });
    net.down = false;
    page = await open('deleted-3');
    s = await page.calm();
    assert.equal(s.notice, says);
    page.unmount();
    await steps();
  },
  async 'S39 S40 what is told when a deletion or a title meets a change elsewhere'() {
    const net = serve('undeleted', { items: [note('n1')] });
    const page = await open('undeleted');
    await net.elsewhere({ title: '那边', items: { upsert: [{ ...net.row(), title: '那边' }] } });
    page.change((c) => ({ ...canvas.deleteItem(c, 'n1'), title: '这边' }));
    const s = await page.save();
    assert.equal(s.notice, '有 1 处在别处改过，已换成那边的内容；有 1 处别处刚改过，没有删掉');
    assert.equal(s.content.title, '那边');
    assert.ok(s.flashed.has('i:n1'));
    page.unmount();
  },
  async 'the canvas is gone: said, the page stays, nothing is asked on closing'() {
    const net = serve('gone', { items: [note('n1')] });
    const page = await open('gone');
    net.server.spaces.delete('gone');
    page.change(move(1));
    const s = await page.save();
    assert.equal(s.saveState, 'gone');
    assert.equal(s.gone, true);
    assert.equal(s.saveError, '', 'the page says it, not the bar');
    assert.deepEqual(timeouts(), [], 'and not tried over and over');
    assert.equal(s.loadError, '');
    assert.equal(cardOf(s.content).x, 1);
    assert.equal(await fire('beforeunload'), false);
    assert.equal(s.leaving(), null, 'nor on leaving inside the app');
    page.unmount();
    await steps();
  },
  async 'S18 deleted elsewhere while open: the next poll finds it missing and says so'() {
    const net = serve('gone-poll', { items: [note('n1')] });
    const page = await open('gone-poll');
    net.server.spaces.delete('gone-poll');
    net.asked.length = 0;
    await fireTimer(POLL);
    assert.deepEqual(net.asked, ['list', 'get']);
    const s = page.now();
    assert.equal(s.gone, true);
    assert.deepEqual(timeouts(), []);
    page.unmount();
    await steps();
  },
  async 'S19 not reached is not deleted: a poll that fails changes nothing'() {
    serve('gone-not', { items: [note('n1')] }).down = true;
    const page = await open('gone-not');
    await fireTimer(POLL);
    await fireTimer(POLL);
    assert.equal(page.now().gone, false);
    page.unmount();
    await steps();
  },
  async 'S17 deleted on this page: the open canvas hears of it at once'() {
    const net = serve('gone-here', { items: [note('n1')] });
    const page = await open('gone-here');
    net.server.spaces.delete('gone-here');
    await fire(TOPIC_CANVAS_DELETED, { detail: { id: 'other' } });
    assert.equal(page.now().gone, false, 'another canvas is no news');
    await fire(TOPIC_CANVAS_DELETED, { detail: { id: 'gone-here' } });
    assert.equal(page.now().gone, true);
    page.unmount();
    await steps();
  },
  async 'gone stays gone: the background, a poll, a look at the window, leaving with something refused or waiting'() {
    for (const left of ['refused', 'pending']) {
      const net = serve(`gone-stays-${left}`, { items: [note('n1')] });
      const page = await open(`gone-stays-${left}`);
      if (left === 'refused') {
        net.instead.patch = {
          status: 422,
          body: { detail: '这块画布最多 1000 张卡，还能放 0 张' },
        };
        page.change(move(1));
        await page.save();
        net.instead = {};
      } else page.change(move(2)); // not saved yet
      net.server.spaces.delete(`gone-stays-${left}`);
      await fire(TOPIC_CANVAS_DELETED, { detail: { id: `gone-stays-${left}` } });
      assert.equal(page.now().gone, true, left);
      net.asked.length = 0;
      await look('hidden');
      await look('visible');
      await fireTimer(POLL);
      await fire('focus');
      assert.equal(page.now().gone, true, `${left}: still gone`);
      assert.equal(page.now().leaving(), null, `${left}: nothing to ask on leaving`);
      page.unmount();
      await steps();
      assert.deepEqual(net.asked, [], `${left}: nothing more is sent or read`);
      assert.equal(await fire('beforeunload'), false, `${left}: nor asked on closing`);
    }
  },
  async 'S17 deleted here while a save is out: told once the save is back'() {
    const net = serve('gone-saving', { items: [note('n1')] });
    const page = await open('gone-saving');
    const real = net.fetch.bind(net);
    let release;
    const held = new Promise((go) => (release = go));
    let first = true;
    // Written, and its answer held while the canvas is deleted (the DELETE overtakes it).
    net.fetch = async (...request) => {
      const answer = await real(...request);
      if (request[0] === 'PATCH' && first) {
        first = false;
        await held;
      }
      return answer;
    };
    page.change(move(3));
    void page.now().saveNow();
    await steps();
    net.server.spaces.delete('gone-saving');
    await fire(TOPIC_CANVAS_DELETED, { detail: { id: 'gone-saving' } });
    release();
    await steps();
    assert.equal(page.now().gone, true);
    page.unmount();
    await steps();
  },
  async 'not read yet: it does not say saved'() {
    const net = serve('reading', { items: [note('n1')] });
    const release = net.hold('get');
    const page = await open('reading');
    assert.equal(page.now().saveState, 'reading');
    release();
    await steps();
    assert.equal(page.now().saveState, 'saved');
    page.unmount();
    await steps();
  },
  async 'S8 a refused line is marked in words a reader reads, no field path; the rest is saved'() {
    const net = serve('s8', { items: [note('n1'), note('n2')], edges: [edgeRow('e', 'n1', 'n2')] });
    const page = await open('s8');
    const why = '连线类型不能含控制字符或看不见的字符';
    net.instead.patch = {
      status: 422,
      body: {
        detail: `画布内容不对（edges.upsert.0.kind）：${why}`,
        rows: { edges: [{ id: 'e', message: why }] },
      },
    };
    page.change((c) => canvas.updateEdge(c, 'e', { kind: '因\u200b果' }));
    let s = await page.save();
    assert.equal(s.saveState, 'refused');
    assert.deepEqual(Object.fromEntries(s.refused), { e: why });
    assert.equal(s.saveError, why);
    net.instead = {};
    page.change(move(5, 'n2'));
    page.change((c) => ({ ...c, title: '新标题' }));
    s = await page.calm();
    assert.deepEqual([net.row('n2').x, net.space.title], [5, '新标题'], 'the rest is saved');
    assert.equal(s.saveState, 'refused', 'and the bar does not say saved');
    assert.deepEqual([...s.refused.keys()], ['e']);
    page.change((c) => canvas.updateEdge(c, 'e', { kind: '因果' }));
    s = await page.calm();
    assert.deepEqual(
      [s.saveState, s.refused.size, net.row('e', 'edges').kind],
      ['saved', 0, '因果'],
    );
    page.unmount();
    await steps();
  },
  async 'S9 two refused lines: each marked, and the one put right is saved alone'() {
    const net = serve('s9', {
      items: [note('n1'), note('n2'), note('n3')],
      edges: [edgeRow('a', 'n1', 'n2'), edgeRow('b', 'n2', 'n3')],
    });
    const page = await open('s9');
    const why = '连线类型不能含控制字符或看不见的字符';
    net.instead.patch = {
      status: 422,
      body: {
        detail: why,
        rows: {
          edges: [
            { id: 'a', message: why },
            { id: 'b', message: why },
          ],
        },
      },
    };
    page.change((c) =>
      canvas.updateEdge(canvas.updateEdge(c, 'a', { kind: 'x\u200b' }), 'b', { kind: 'y\u200b' }),
    );
    let s = await page.save();
    assert.deepEqual([...s.refused.keys()].sort(), ['a', 'b']);
    assert.equal(s.saveError, '有 2 处没存下，已在画布上标出');
    net.instead = {};
    page.change(move(7, 'n1'));
    page.change((c) => canvas.updateEdge(c, 'a', { kind: '甲' }));
    s = await page.calm();
    assert.deepEqual([...s.refused.keys()], ['b']);
    assert.deepEqual([net.row('a', 'edges').kind, net.row('n1').x], ['甲', 7]);
    page.change((c) => canvas.updateEdge(c, 'b', { kind: '乙' }));
    s = await page.calm();
    assert.deepEqual([s.saveState, s.refused.size], ['saved', 0]);
    page.unmount();
    await steps();
  },
  async 'a refusal the server words in its own way is said as what was refused'() {
    for (const [rows, detail] of [
      [
        {
          items: [
            { id: 'n1', message: "Input should be 'teal', 'amber', 'rose', 'slate' or 'violet'" },
          ],
        },
        '画布内容不对（items.upsert.0.color）：Input should be …',
      ],
      [
        undefined,
        "画布内容不对（items.upsert.0.color）：Input should be 'teal', 'amber', 'rose', 'slate' or 'violet'",
      ],
    ]) {
      const net = serve(`own-words-${Boolean(rows)}`, { items: [note('n1')] });
      const page = await open(`own-words-${Boolean(rows)}`);
      net.instead.patch = { status: 422, body: { detail, ...(rows ? { rows } : {}) } };
      page.change(move(3));
      const s = await page.save();
      assert.deepEqual(Object.fromEntries(s.refused), { 'i:n1': '这张卡的内容不合要求，没有存下' });
      assert.equal(s.saveError, '这张卡的内容不合要求，没有存下');
      net.instead = {};
      page.change(move(4));
      assert.equal((await page.calm()).saveState, 'saved');
      page.unmount();
      await steps();
    }
  },
  async 'S10 a refused new card with a line on it: both stay, no word of a card deleted elsewhere'() {
    const net = serve('s10', { items: [note('n1'), note('n2')] }, { limits: { items: 3 } });
    const page = await open('s10');
    await net.elsewhere({ items: { upsert: [note('n3')] } }); // the canvas is full now
    page.change((c) =>
      canvas.connect(canvas.addNote(c, { x: 400, y: 0 }, 'new'), {
        from: 'n1',
        to: 'new',
        id: 'l',
      }),
    );
    let s = await page.calm();
    assert.deepEqual([...s.refused.keys()], ['i:new']);
    assert.ok(/3 张卡/.test(s.refused.get('i:new')), s.refused.get('i:new'));
    assert.ok(cardOf(s.content, 'new') && s.content.edges.some((e) => e.id === 'l'), 'both stay');
    assert.ok(!/看不见/.test(s.notice), s.notice);
    await net.elsewhere({ save: { page: 'other', n: 1 }, items: { delete: ['n2'] } });
    await fireTimer(POLL);
    s = await page.calm();
    assert.deepEqual(
      [s.refused.size, Boolean(net.row('new')), Boolean(net.row('l', 'edges'))],
      [0, true, true],
    );
    page.unmount();
    await steps();
  },
  async 'S4 S11 leaving inside the app asks only what it cannot finish: offline or refused'() {
    const net = serve('leaving', { items: [note('n1')] });
    const page = await open('leaving');
    assert.equal(page.now().leaving(), null, 'all saved');
    page.change(move(1));
    assert.equal(page.now().leaving(), null, 'a change goes on being saved after leaving');
    await page.save();
    net.down = true;
    page.change(move(2));
    await page.save();
    assert.equal(page.now().leaving(), '连不上服务，有改动还没存下');
    net.down = false;
    await page.calm();
    assert.equal(page.now().leaving(), null);
    net.instead.patch = { status: 422, body: { detail: '这块画布最多 1000 张卡，还能放 0 张' } };
    page.change(move(3));
    await page.save();
    assert.equal(page.now().leaving(), '有 1 处没存下，已在画布上标出');
    net.instead = {};
    page.change(move(4));
    await page.calm();
    assert.equal(page.now().leaving(), null);
    page.unmount();
    await steps();
  },
  async 'a canvas that cannot be read says why; opened again it is read'() {
    const net = serve('unread', { items: [note('n1')] });
    net.instead.get = { status: 500, body: { detail: '读取失败' } };
    let page = await open('unread');
    assert.equal(page.now().loadError, '读取失败');
    page.change(move(1));
    assert.deepEqual(timeouts(), []);
    page.unmount();
    await steps();
    net.instead = {};
    net.down = true;
    page = await open('unread');
    assert.ok(page.now().loadError);
    page.unmount();
    await steps();
    net.down = false;
    page = await open('unread');
    assert.equal(page.now().loadError, '');
    assert.equal(cardOf(page.now().content).x, 0);
    assert.equal(net.patches.length, 0);
    page.unmount();
    await steps();
  },
  async 'the category stays known over a visit left with unsaved changes'() {
    const net = serve('category', { items: [note('n1')] }, { collection_id: 'k' });
    const page = await open('category');
    assert.equal(page.now().collectionId, 'k');
    net.down = true;
    page.change(move(1));
    page.unmount();
    await steps();
    const again = await open('category');
    assert.equal(again.now().collectionId, 'k', 'with nothing read again yet');
    net.down = false;
    await again.calm();
    again.unmount();
    await steps();
  },
  async 'the last visit finishes saving after the page is drawn and before it takes hold'() {
    // React draws a page and runs its effects a moment later; the saving of the last visit can end
    // in between, and lets go of what it held.
    const net = serve('between', { items: [note('n1')] });
    const page = await open('between');
    const release = net.hold('patch');
    page.change(move(1));
    page.unmount();
    await steps();
    const { openSession } = await import('../src/app/saving.ts');
    const drawn = openSession('topic-space:between', null, null);
    release();
    await steps();
    const leave = drawn.attach();
    await steps();
    drawn.change((m) => new Map(m).set('i:n1', { ...m.get('i:n1'), x: 2 }));
    net.patches.length = 0;
    await fire('pagehide');
    assert.equal(net.patches.length, 1, 'the closing page knows of it');
    assert.equal(net.row().x, 2);
    await fire('pageshow', { persisted: true });
    leave();
    await steps();
  },
  async 'left in the middle of a drag: the next visit reads as any other'() {
    const net = serve('dragged', { items: [note('n1')] });
    let page = await open('dragged');
    net.down = true;
    page.change(move(1));
    page.now().hold(true);
    page.unmount();
    await steps();
    net.down = false;
    page = await open('dragged');
    await page.calm();
    assert.equal(net.row().x, 1);
    await net.elsewhere({ items: { upsert: [note('theirs')] } });
    await fire('focus');
    assert.ok(cardOf(page.now().content, 'theirs'), 'nothing is being dragged now');
    page.unmount();
    await steps();
  },

  // --- Looking for changes elsewhere -------------------------------------------------------------

  async 'the list is asked every 20 seconds, and the canvas read only when it says something new'() {
    const net = serve('poll', {
      items: [note('n1'), note('n2')],
      edges: [edgeRow('e', 'n1', 'n2')],
    });
    const page = await open('poll');
    const poll = async () => {
      net.asked.length = 0;
      await fireTimer(POLL);
      return net.asked;
    };
    assert.deepEqual(await poll(), ['list'], 'nothing new');
    // Saves of its own, one of which only deletes, bring no reading about.
    page.change(move(5));
    await page.save();
    assert.deepEqual(await poll(), ['list']);
    page.change((c) => canvas.deleteEdge(c, 'e'));
    await page.save();
    assert.deepEqual(await poll(), ['list']);
    // Someone else deletes, which leaves no row with a newer time (S14): read once, not for ever.
    await net.elsewhere({ save: { page: 'other', n: 1 }, items: { delete: ['n2'] } });
    assert.deepEqual(await poll(), ['list', 'get']);
    assert.equal(page.now().content.items.length, 1);
    assert.deepEqual(await poll(), ['list']);
    await net.elsewhere({ items: { upsert: [note('n3')] } });
    assert.deepEqual(await poll(), ['list', 'get']);
    assert.deepEqual(await poll(), ['list']);
    // Its own save after that, and a look at the window, are not news either.
    page.change(move(6));
    await page.save();
    await fire('focus');
    assert.deepEqual(await poll(), ['list']);
    // A save that met only a conflict changed nothing, and the list does not move for it.
    const row = net.row('n3');
    await net.elsewhere({ items: { upsert: [{ ...row, body_markdown: '那边' }] } });
    page.change(move(9, 'n3'));
    await page.save();
    assert.ok(page.now().notice);
    assert.deepEqual(await poll(), ['list']);
    // Read in vain, it is not taken for read.
    await net.elsewhere({ save: { page: 'other', n: 2 }, items: { delete: ['n3'] } });
    net.instead.get = { status: 500, body: { detail: '忙' } };
    assert.deepEqual(await poll(), ['list', 'get']);
    net.instead = {};
    assert.deepEqual(await poll(), ['list', 'get']);
    assert.equal(page.now().content.items.length, 1);
    page.unmount();
    await steps();
  },
  async 'the list is not asked during a drag, a save, or out of view'() {
    const net = serve('no-poll', { items: [note('n1')] });
    const page = await open('no-poll');
    net.asked.length = 0;
    page.now().hold(true);
    await fireTimer(POLL);
    page.now().hold(false);
    globalThis.document.visibilityState = 'hidden';
    await fireTimer(POLL);
    globalThis.document.visibilityState = 'visible';
    assert.deepEqual(net.asked, []);
    const release = net.hold('patch');
    page.change(move(5));
    void page.now().saveNow();
    await steps();
    await fireTimer(POLL);
    assert.deepEqual(net.asked, ['patch']);
    release();
    await page.calm();
    page.unmount();
    await steps();
  },
  async 'S36 no more requests than saves'() {
    const net = serve('quiet', { items: [note('n1')] });
    const page = await open('quiet');
    net.asked.length = 0;
    page.change(move(1));
    await page.calm();
    page.change(move(2));
    await page.calm();
    page.now().undo();
    await page.calm();
    page.unmount();
    await steps();
    assert.deepEqual(net.asked, ['patch', 'patch', 'patch']);
  },

  // --- Papers sent in from the page ----------------------------------------------------------------

  async 'papers sent in: here once it says so; not reached, it says that'() {
    const net = serve('papers', { items: [note('n1')] });
    const page = await open('papers');
    page.change(move(5));
    net.lose = 1;
    await page.save(); // written, and nobody told the page
    await net.elsewhere({ items: { upsert: [note('paper')] } });
    assert.equal(await page.now().adopt(), true);
    let s = page.now();
    assert.ok(cardOf(s.content, 'paper'));
    assert.equal(s.notice, '');
    await net.elsewhere({ items: { upsert: [note('paper-2')] } });
    net.down = true;
    assert.equal(await page.now().adopt(), false);
    s = page.now();
    assert.equal(cardOf(s.content, 'paper-2'), undefined);
    assert.equal(s.notice, '文献已送入，但还没能读回来；连上服务后会自己出现');
    net.down = false;
    await fireTimer(POLL);
    assert.ok(cardOf(page.now().content, 'paper-2'), 'and it does');
    page.unmount();
    await steps();
  },

  // --- Nobody there, and closing ---------------------------------------------------------------------

  async 'S38 in the background: the words here stay until someone looks, then they are told'() {
    const net = serve('background', { items: [note('n1')] });
    const page = await open('background');
    await net.elsewhere({ items: { upsert: [{ ...net.row(), body_markdown: '那边' }] } });
    page.change(edit('这边'));
    await look('hidden');
    let s = page.now();
    assert.equal(cardOf(s.content).body_markdown, '这边');
    assert.equal(s.notice, '');
    assert.deepEqual(timeouts(), []);
    assert.equal(await fire('beforeunload'), true, 'closed there, it asks');
    await look('visible');
    s = page.now();
    assert.equal(cardOf(s.content).body_markdown, '那边');
    assert.equal(s.notice, '有 1 处在别处改过，已换成那边的内容');
    page.unmount();
    await steps();
  },
  async 'gone to the background: what a field held goes in the save'() {
    const net = serve('hidden-field', { items: [note('n1')] });
    const page = await open('hidden-field');
    const commit = () => page.change(edit('还在打的字'));
    globalThis.document.addEventListener('visibilitychange', commit);
    await look('hidden');
    globalThis.document.removeEventListener('visibilitychange', commit);
    assert.equal(net.row().body_markdown, '还在打的字', 'at once: timers may not run there');
    await look('visible');
    page.unmount();
    await steps();
  },
  async 'S7 closing right after a change, or with a save out: not asked, saved once'() {
    const net = serve('closing', { items: [note('n1'), note('n2')] });
    const page = await open('closing');
    page.change(move(1));
    assert.equal(await fire('beforeunload'), false);
    await fire('pagehide', { persisted: true });
    assert.deepEqual([net.patches.length, net.patches[0].keepalive, net.row().x], [1, true, 1]);
    await fire('pageshow', { persisted: true });
    await page.calm();
    const release = net.hold('patch');
    page.change(move(2));
    void page.now().saveNow();
    await steps();
    assert.equal(await fire('beforeunload'), false);
    await fire('pagehide', { persisted: false });
    release();
    await steps();
    assert.equal(net.row().x, 2);
    const [first, again] = net.patches.slice(-2);
    assert.deepEqual([first.keepalive, again.keepalive], [false, true]);
    assert.deepEqual(again.save, first.save, 'the same save once more');
    await fire('pageshow', { persisted: true });
    assert.equal((await page.calm()).saveState, 'saved');
    page.unmount();
    await steps();
  },
  async 'S29 closing with a save out and something changed since: asked'() {
    // Whether the page may come back or not: the reader was asked, and nothing more goes. Back, it is
    // the same page, and the rest is saved.
    for (const [name, persisted] of [
      ['for good', false],
      ['may come back', true],
    ]) {
      const net = serve(`since ${name}`, { items: [note('n1'), note('n2')] });
      const page = await open(`since ${name}`);
      const release = net.hold('patch');
      page.change(move(2));
      void page.now().saveNow();
      await steps();
      page.change(move(3, 'n2'));
      assert.equal(await fire('beforeunload'), true, name);
      const before = net.patches.length;
      await fire('pagehide', { persisted }); // the reader goes, or was never shown the question
      assert.equal(net.patches.length - before, 0, name);
      release();
      await steps();
      assert.equal(net.row().x, 2, `${name}: the save out came`);
      const again = loads.again;
      await fire('pageshow', { persisted: true });
      assert.equal(loads.again - again, 0, `${name}: the same page`);
      await page.calm();
      assert.equal(net.row('n2').x, 3, `${name}: back, the rest is saved`);
      page.unmount();
      await steps();
    }
  },
  async 'not asked, left, the closing save meets a change made elsewhere, back: it is told'() {
    const net = serve('back-told', { items: [note('n1'), note('n2')] });
    const page = await open('back-told');
    await net.elsewhere({ items: { upsert: [{ ...net.row(), body_markdown: '别处写的' }] } });
    page.change(edit('我写的'));
    assert.equal(await fire('beforeunload'), false, 'nothing to ask about');
    await fire('pagehide', { persisted: true });
    const again = loads.again;
    await fire('pageshow', { persisted: true });
    const s = await page.calm();
    assert.equal(loads.again, again, 'the same page, as it was');
    assert.equal(s.notice, '有 1 处在别处改过，已换成那边的内容');
    assert.equal(net.row().body_markdown, '别处写的');
    page.unmount();
    await steps();
  },
  async 'S3 closing while the server cannot be reached: asked; staying, it is saved by itself'() {
    const net = serve('closing-offline', { items: [note('n1')] });
    const page = await open('closing-offline');
    net.down = true;
    page.change(move(1));
    await page.save();
    assert.equal(await fire('beforeunload'), true);
    net.down = false;
    await page.calm();
    assert.equal(net.row().x, 1);
    assert.equal(await fire('beforeunload'), false);
    page.unmount();
    await steps();
  },
  async 'S6 closing with a field still open: what it holds is saved, or asked about'() {
    const net = serve('closing-field', { items: [note('n1')] });
    const page = await open('closing-field');
    globalThis.document.activeElement = { blur: () => page.change(edit('还在打的字')) };
    assert.equal(await fire('beforeunload'), false);
    await fire('pagehide');
    assert.equal(net.patches.length, 1, 'one send');
    assert.equal(net.row().body_markdown, '还在打的字');
    await fire('pageshow', { persisted: true });
    net.down = true;
    page.change(move(1));
    await page.save();
    globalThis.document.activeElement = { blur: () => page.change(edit('断网时打的')) };
    assert.equal(await fire('beforeunload'), true);
    delete globalThis.document.activeElement;
    assert.equal(cardOf(page.now().content).body_markdown, '断网时打的', 'the words are there');
    net.down = false;
    await page.calm();
    assert.equal(net.row().body_markdown, '断网时打的');
    page.unmount();
    await steps();
  },
  async 'S1 closing with more than a closing page can send: asked'() {
    const items = Array.from({ length: 300 }, (_, i) => note(`n${i}`, i, { frame_id: 'f' }));
    const net = serve('closing-large', { items, frames: [frameRow('f')] });
    const page = await open('closing-large');
    page.change((c) => canvas.moveFrame(c, 'f', { x: 50, y: 60 }));
    assert.equal(await fire('beforeunload'), true);
    await page.calm();
    assert.equal(net.patches.length, 1, 'the frame and its cards in one save');
    assert.ok(net.space.items.every((item) => item.y === 60));
    assert.equal(await fire('beforeunload'), false);
    page.unmount();
    await steps();
  },
  async 'S1 two canvases, each under what a closing page can send, together over it: asked'() {
    const frame = (n) => ({
      items: Array.from({ length: n }, (_, i) => note(`n${i}`, i, { frame_id: 'f' })),
      frames: [frameRow('f')],
    });
    for (const [cards, asked] of [
      [100, false],
      [200, true],
    ]) {
      // The first is left with its save unanswered, the second has its change still to send.
      const first = serve(`two-a-${cards}`, frame(cards));
      const one = await open(`two-a-${cards}`);
      one.change((c) => canvas.moveFrame(c, 'f', { x: 50, y: 60 }));
      const answer = first.hold('patch');
      one.unmount();
      await steps();
      serve(`two-b-${cards}`, frame(cards));
      const other = await open(`two-b-${cards}`);
      other.change((c) => canvas.moveFrame(c, 'f', { x: 50, y: 60 }));
      assert.equal(await fire('beforeunload'), asked, `${cards} cards each`);
      other.unmount();
      answer();
      await steps();
      assert.equal(await fire('beforeunload'), false, 'both saved');
    }
  },
  async 'a canvas left inside the app with unsaved changes still asks on closing'() {
    const net = serve('left-asks', { items: [note('n1')] });
    let page = await open('left-asks');
    net.down = true;
    page.change(move(1));
    page.unmount();
    await steps();
    assert.equal(await fire('beforeunload'), true);
    net.down = false;
    page = await open('left-asks');
    await page.calm();
    page.unmount();
    await steps();
    assert.equal(await fire('beforeunload'), false);
  },
  async 'every page has a name of its own, in memory and nowhere else'() {
    const net = serve('names', { items: [note('n1')] });
    const names = new Set();
    for (let visit = 1; visit <= 3; visit += 1) {
      const page = await open('names');
      page.change(move(visit));
      await page.calm();
      page.unmount();
      await steps();
    }
    for (const { save } of net.patches) {
      assert.match(save.page, /^[0-9a-f]{32}$/);
      names.add(save.page);
    }
    assert.equal(names.size, 3);
    const { readFileSync } = await import('node:fs');
    for (const file of ['saving.ts', 'saving-core.ts']) {
      const source = readFileSync(new URL(`../src/app/${file}`, import.meta.url), 'utf8');
      assert.doesNotMatch(
        source,
        /(local|session)Storage|location(?!\.reload\(\))|history|indexedDB/,
      );
    }
  },

  // --- A save the server wrote whose answer never came (B1 of MR !47, #80 S23–S28) ------------------

  async 'lost: edited again before the retry'() {
    const net = serve('lost-edit', { items: [note('n1')] });
    const page = await open('lost-edit');
    net.lose = 1;
    page.change(edit('第一版'));
    let s = await page.save();
    assert.equal(net.row().body_markdown, '第一版', 'the server has it');
    assert.equal(s.saveState, 'offline');
    page.change(edit('接着写的一大段'));
    s = await page.calm();
    assert.equal(net.row().body_markdown, '接着写的一大段');
    assert.equal(cardOf(s.content).body_markdown, '接着写的一大段');
    assert.equal(s.notice, '');
    assert.equal(s.saveState, 'saved');
    assert.equal(s.canUndo, true, 'the undo steps are still there');
    s.undo();
    s = await page.calm();
    assert.equal(net.row().body_markdown, '第一版', 'and go back one step');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'lost: nothing done since'() {
    const net = serve('lost-only', { items: [note('n1')] });
    const page = await open('lost-only');
    net.lose = 1;
    page.change(edit('第一版'));
    await page.save();
    let s = await page.calm();
    assert.equal(s.notice, '', 'its own save is not news');
    assert.equal(s.saveState, 'saved');
    assert.deepEqual(timeouts(), []);
    page.change(edit('第二版'));
    s = await page.calm();
    assert.equal(net.row().body_markdown, '第二版');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'lost: read again before the next edit'() {
    const net = serve('lost-focus', { items: [note('n1')] });
    const page = await open('lost-focus');
    net.lose = 1;
    page.change(edit('第一版'));
    await page.save();
    await fire('focus');
    page.change(edit('第二版'));
    const s = await page.calm();
    assert.equal(net.row().body_markdown, '第二版');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'lost: two answers in a row'() {
    const net = serve('lost-twice', { items: [note('n1')] });
    const page = await open('lost-twice');
    net.lose = 2;
    for (const words of ['一', '二']) {
      page.change(edit(words));
      await page.save();
    }
    page.change(edit('三'));
    const s = await page.calm();
    assert.equal(net.row().body_markdown, '三');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'lost: a new note, then undone'() {
    const net = serve('lost-new', { items: [note('n1')] });
    const page = await open('lost-new');
    net.lose = 1;
    page.change((c) => canvas.addNote(c, { x: 500, y: 0 }, 'new'));
    await page.save();
    assert.equal(net.space.items.length, 2);
    page.now().undo();
    await page.calm();
    await fire('focus');
    const s = page.now();
    assert.equal(s.content.items.length, 1, 'does not come back');
    assert.equal(net.space.items.length, 1, 'and is gone from the server');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'lost: a card deleted, then undone'() {
    const net = serve('lost-delete', { items: [note('n1'), note('n2')] });
    const page = await open('lost-delete');
    net.lose = 1;
    page.change((c) => canvas.deleteItem(c, 'n2'));
    await page.save();
    assert.equal(net.space.items.length, 1);
    page.now().undo();
    await page.calm();
    await fire('focus');
    const s = page.now();
    assert.equal(s.content.items.length, 2, 'the card is back');
    assert.equal(net.space.items.length, 2, 'on the server too');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'lost: the title, then undone'() {
    const net = serve('lost-title', { items: [note('n1')] });
    const page = await open('lost-title');
    net.lose = 1;
    page.change((c) => ({ ...c, title: '改过' }));
    await page.save();
    page.now().undo();
    await page.calm();
    assert.equal(net.space.title, '画布');
    page.unmount();
  },
  async 'lost: the page left before the retry, edited since'() {
    const net = serve('lost-left', { items: [note('n1')] });
    const page = await open('lost-left');
    net.lose = 1;
    page.change(edit('第一版'));
    await page.save();
    net.down = true;
    page.change(edit('接着写的'));
    page.unmount();
    await steps();
    net.down = false;
    const again = await open('lost-left');
    assert.equal(cardOf(again.now().content).body_markdown, '接着写的');
    const s = await again.calm();
    assert.equal(net.row().body_markdown, '接着写的');
    assert.equal(s.notice, '');
    again.unmount();
  },
  async 'lost: a new note undone, then the page left'() {
    const net = serve('lost-new-left', { items: [note('n1')] });
    const page = await open('lost-new-left');
    net.lose = 1;
    page.change((c) => canvas.addNote(c, { x: 500, y: 0 }, 'new'));
    await page.save();
    page.now().undo();
    page.unmount();
    await steps();
    const again = await open('lost-new-left');
    const s = await again.calm();
    assert.equal(s.content.items.length, 1);
    assert.equal(net.space.items.length, 1);
    again.unmount();
  },
  async 'lost: the page hidden and back (back/forward cache)'() {
    const net = serve('lost-hide', { items: [note('n1')] });
    const page = await open('lost-hide');
    page.change(edit('第一段'));
    net.lose = 1; // the last send is written; the frozen page never hears of it
    await fire('pagehide');
    assert.equal(net.row().body_markdown, '第一段');
    await fire('pageshow', { persisted: true });
    page.change(edit('第一段，第二段'));
    const s = await page.calm();
    assert.equal(net.row().body_markdown, '第一段，第二段');
    assert.equal(s.notice, '');
    page.unmount();
  },
  async 'the same frame deleted in two tabs, then a card of it moved'() {
    const net = serve('both-delete', {
      items: [note('n1', 0, { frame_id: 'f' })],
      frames: [frameRow('f')],
    });
    const page = await open('both-delete');
    page.change((c) => canvas.deleteFrame(c, 'f'));
    await net.elsewhere({ frames: { delete: ['f'] } });
    await fire('focus');
    await page.calm();
    page.change(move(77));
    const s = await page.calm();
    assert.equal(net.row().x, 77);
    assert.equal(cardOf(s.content).x, 77);
    assert.equal(s.notice, '');
    page.unmount();
  },

  /* Changes really made elsewhere: these passed before B1 was mended and stay as they were. */

  async 'real: changed elsewhere after the lost answer'() {
    const net = serve('real-changed', { items: [note('n1'), note('n2')] });
    const page = await open('real-changed');
    net.lose = 1;
    page.change(edit('第一版'));
    await page.save();
    await net.elsewhere({ items: { upsert: [{ ...net.row(), body_markdown: '那边写的' }] } });
    page.change(edit('这边写的'));
    page.change(edit('没人动过', 'n2'));
    const s = await page.calm();
    assert.equal(net.row().body_markdown, '那边写的');
    assert.equal(cardOf(s.content).body_markdown, '那边写的');
    assert.equal(net.row('n2').body_markdown, '没人动过');
    assert.equal(s.notice, '有 1 处在别处改过，已换成那边的内容');
    assert.deepEqual([...s.flashed], ['i:n1']);
    assert.equal(s.canUndo, false, 'an undo would take their words back too');
    page.unmount();
  },
  async 'real: deleted elsewhere after the lost answer'() {
    const net = serve('real-deleted', { items: [note('n1'), note('n2')] });
    const page = await open('real-deleted');
    net.lose = 1;
    page.change(edit('第一版'));
    await page.save();
    await net.elsewhere({ items: { delete: ['n1'] } });
    page.change(edit('这边写的'));
    const s = await page.calm();
    assert.equal(net.space.items.length, 1);
    assert.equal(s.content.items.length, 1);
    assert.equal(s.notice, '有 1 处在别处删掉了，这里的改动没有保存');
    page.unmount();
  },
};

const only = process.argv[2] ?? '';
const failed = [];
for (const [name, run] of Object.entries(cases)) {
  if (!name.startsWith(only)) continue;
  try {
    await run();
    await steps();
  } catch (error) {
    failed.push(name);
    console.log(`FAILED ${name}\n  ${error.stack.split('\n').slice(0, 14).join('\n  ')}`);
  }
  timers.clear();
}
assert.deepEqual(failed, []);
console.log(`topic canvas saving tests passed (${Object.keys(cases).length} cases)`);
