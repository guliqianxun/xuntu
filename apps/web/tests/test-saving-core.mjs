// The rules of the saving layer (#80), on a canvas: answers that never come, changes made elsewhere,
// refusals, closing the page. The S-numbers are the rows of #80. Runs on the stand-in server, or on
// the real one: SAVE_SERVER=<python with xuntu> node tests/test-saving-core.mjs
import assert from 'node:assert/strict';
import { topicKind } from '../src/canvas/topic-saving.ts';
import {
  both,
  drop,
  finish,
  frame,
  line,
  lines,
  note,
  put,
  quiet,
  sameContent,
  set,
  telling,
  text,
  told,
  world,
  write,
} from './saving-bench.mjs';

const PARTING = 60_000;
/** As the page asks, for one canvas. */
const asks = (page) => page.mustAsk() || page.partingBytes() > PARTING;
const two = { items: [note('n1'), note('n2')] };
const joined = { ...two, edges: [line('e', 'n1', 'n2')] };
const framed = { items: [note('n1', { frame_id: 'f' })], frames: [frame('f')] };
const equalMaps = (a, b) => topicKind.request(a, b) === null;
const back = (p) => {
  p.show();
  p.watch(true);
};

const cases = {
  // --- A save written, its answer lost -----------------------------------------------------------

  async 'S23 written, no answer, edited again'() {
    const w = await world();
    const p = await w.open();
    w.net.next = ['lose'];
    p.change(write('一'));
    await p.flush();
    assert.equal(p.state, 'offline');
    w.net.down = true;
    p.change(write('二'));
    await p.flush();
    w.net.down = false;
    await p.flush();
    assert.equal(text(await w.stored()), '二');
    assert.equal(text(p.local), '二');
    assert.deepEqual(p.news, []);
    assert.equal(p.state, 'saved');
  },
  async 'S24 lost twice in a row, each time edited since'() {
    const w = await world();
    const p = await w.open();
    w.net.next = ['lose', 'ok', 'lose']; // the save, the question, the next save
    for (const words of ['一', '二', '三']) {
      p.change(write(words));
      await p.flush();
    }
    assert.equal(text(await w.stored()), '三');
    assert.deepEqual(p.news, []);
  },
  async 'S24 lost, then in focus again, then edited'() {
    const w = await world();
    const p = await w.open();
    w.net.next = ['lose'];
    p.change(write('一'));
    await p.flush();
    await p.refresh();
    assert.equal(p.state, 'saved');
    p.change(write('二'));
    await p.flush();
    assert.equal(text(await w.stored()), '二');
    assert.deepEqual(p.news, []);
  },
  async 'S25 a new note, and a card with its line deleted: both can be undone'() {
    const w = await world(joined);
    const p = await w.open();
    let was = p.local;
    w.net.next = ['lose'];
    p.change(put('i:new', note('new')));
    await p.flush();
    p.change(() => was);
    await p.flush();
    await p.refresh();
    assert.equal((await w.stored()).has('i:new'), false);
    assert.equal(p.local.has('i:new'), false);
    was = p.local;
    w.net.next = ['lose'];
    p.change(drop('i:n2'));
    await p.flush();
    assert.equal((await w.stored()).has('i:n2'), false);
    p.change(() => was);
    await p.flush();
    await p.refresh();
    sameContent(await w.stored(), was);
    sameContent(p.local, was);
    assert.deepEqual(p.news, []);
  },
  async 'S26 lost, left inside the app offline, back again'() {
    const w = await world();
    const p = await w.open();
    const was = p.local;
    w.net.next = ['lose'];
    p.change(put('i:new', note('new')));
    await p.flush();
    w.net.down = true;
    p.change(() => was);
    p.change(write('二'));
    await p.leave();
    assert.equal(p.state, 'offline', 'still here, in this page');
    assert.ok(asks(p));
    w.net.down = false;
    p.watch(true);
    await p.refresh();
    const stored = await w.stored();
    assert.equal(text(stored), '二');
    assert.equal(stored.has('i:new'), false);
    assert.deepEqual(p.news, []);
  },
  async 'S27 the same frame deleted in two pages, then a card of it moved'() {
    for (const focus of [true, false]) {
      const w = await world(framed);
      const p = await w.open();
      p.change(drop('f:f'));
      await w.elsewhere({ frames: { delete: ['f'] } });
      if (focus) await p.refresh();
      await p.flush();
      p.change(set('i:n1', { x: 77 }));
      await p.flush();
      assert.equal((await w.stored()).get('i:n1').x, 77);
      assert.deepEqual(told(p), []);
    }
  },
  async 'S33 a new note whose answer was lost, written in elsewhere'() {
    for (const undo of [false, true]) {
      const w = await world();
      const p = await w.open();
      const was = p.local;
      w.net.next = ['lose'];
      p.change(put('i:new', note('new')));
      await p.flush();
      await w.theirs('i:new', { body_markdown: '重要' });
      if (undo) p.change(() => was);
      await p.flush();
      assert.equal(text(await w.stored(), 'i:new'), '重要');
      assert.equal(text(p.local, 'i:new'), '重要');
      assert.deepEqual(told(p), undo ? [telling({ undeleted: ['i:new'] })] : []);
    }
  },
  async 'S34 a deletion that never came, undone: not done again, however late it comes'() {
    for (const fate of ['down', 'late']) {
      const w = await world(two);
      const p = await w.open();
      const was = p.local;
      w.net.next = [fate];
      p.change(drop('i:n2'));
      await p.flush();
      p.change(() => was);
      await w.elsewhere({ edges: { upsert: [line('x', 'n1', 'n2')] } });
      await p.flush();
      for (const arrive of w.net.late) await arrive();
      await p.refresh();
      assert.ok((await w.stored()).has('e:x'));
      assert.ok(p.local.has('e:x') && p.local.has('i:n2'));
      assert.deepEqual(told(p), []);
    }
  },
  async 'the lost save itself had met a real conflict'() {
    const w = await world();
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    w.net.next = ['lose'];
    p.change(write('这边'));
    await p.flush();
    await p.flush();
    assert.equal(text(p.local), '那边');
    assert.deepEqual(told(p), [telling({ changed: ['i:n1'] })]);
  },
  async 'a card written in a frame that is gone elsewhere, its answer lost or not'() {
    for (const lost of [true, false]) {
      const w = await world(framed);
      const p = await w.open();
      p.change(put('i:new', note('new', { frame_id: 'f', body_markdown: '一' })));
      await w.elsewhere({ frames: { delete: ['f'] } });
      if (lost) w.net.next = ['lose'];
      const saving = p.flush();
      if (lost) await saving;
      p.change(write('一二', 'i:new'));
      await saving;
      await p.flush();
      assert.equal(text(await w.stored(), 'i:new'), '一二');
      assert.deepEqual(told(p), []);
    }
  },

  // --- Really changed elsewhere --------------------------------------------------------------------

  async 'a plain conflict, no answer lost'() {
    const w = await world();
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    p.change(write('这边'));
    await p.flush();
    assert.equal(text(await w.stored()), '那边');
    assert.equal(text(p.local), '那边');
    assert.deepEqual(told(p), [telling({ changed: ['i:n1'] })]);
    assert.equal(p.state, 'saved');
  },
  async 'S30 told as before after a lost answer and a read'() {
    for (const key of ['i:n1', 'i:n2']) {
      const w = await world(two);
      const p = await w.open();
      w.net.next = ['lose'];
      p.change(write('一'));
      await p.flush();
      await w.theirs(key, { body_markdown: '那边' });
      p.change(write('这边', key));
      await p.refresh();
      await p.flush();
      assert.equal(text(await w.stored(), key), '那边');
      assert.equal(text(p.local, key), '那边');
      assert.deepEqual(told(p), [telling({ changed: [key] })]);
    }
  },
  async 'S30 put away while a save is out, another card changed on both sides'() {
    const w = await world(two);
    const p = await w.open();
    w.net.next = ['hold', 'lose'];
    p.change(write('一'));
    void p.flush();
    await quiet();
    await w.theirs('i:n2', { body_markdown: '那边' });
    p.change(write('这边', 'i:n2'));
    p.hide();
    await quiet();
    for (const answer of w.net.held) answer();
    back(p);
    await p.refresh();
    await p.flush();
    assert.equal(text(await w.stored(), 'i:n2'), '那边');
    assert.equal(text(p.local, 'i:n2'), '那边');
    assert.deepEqual(told(p), [telling({ changed: ['i:n2'] })]);
  },
  async 'S31 changed and changed back, deleted and restored elsewhere: left alone'() {
    const w = await world({ items: [note('n1'), note('a')] });
    const p = await w.open();
    w.net.next = ['lose'];
    p.change(both(write('乙'), set('i:a', { x: 5 })));
    await p.flush();
    await p.refresh();
    const sent = w.net.bodies.length;
    await w.elsewhere({ title: '新' });
    await w.theirs('i:n1', { body_markdown: '丙' });
    await w.elsewhere({ items: { delete: ['a'] } });
    await p.refresh();
    await w.elsewhere({ title: '画布' });
    await w.theirs('i:n1', { body_markdown: '乙' });
    await w.elsewhere({ items: { upsert: [note('a', { x: 5 })] } });
    await p.refresh();
    await p.flush();
    assert.equal(w.net.bodies.length, sent, 'nothing of ours was written again');
    sameContent(p.local, await w.stored());
    assert.ok(p.local.has('i:a'));
  },
  async 'S32 changed and changed back, edited here too: the words here stay'() {
    for (const again of ['乙', '']) {
      for (const read of [false, true]) {
        const w = await world();
        const p = await w.open();
        w.net.next = ['lose'];
        p.change(write('乙'));
        await p.flush();
        p.change(write('丙'));
        await w.theirs('i:n1', { body_markdown: '丁' });
        await w.theirs('i:n1', { body_markdown: again });
        if (read) await p.refresh();
        await p.flush();
        assert.equal(text(await w.stored()), '丙');
        assert.equal(text(p.local), '丙');
        assert.deepEqual(p.news, []);
      }
    }
  },
  async 'S35 a card, a frame and a line: each told once'() {
    const w = await world({ ...joined, frames: [frame('f')] });
    const p = await w.open();
    const all = (words) =>
      both(write(words), set('f:f', { title: words }), set('e:e', { label: words }));
    w.net.next = ['lose'];
    p.change(all('一'));
    await p.flush();
    await w.theirs('i:n1', { body_markdown: '那边' });
    await w.theirs('f:f', { title: '那边' });
    await w.elsewhere({ edges: { delete: ['e'] } });
    p.change(all('二'));
    await p.flush();
    assert.equal(p.news.length, 1);
    assert.deepEqual(p.news[0].changed.sort(), ['f:f', 'i:n1']);
    assert.deepEqual(p.news[0].deleted, ['e:e']);
    sameContent(p.local, await w.stored());
  },
  async 'S39 deleted here on an old copy: it stays, and is told'() {
    const w = await world();
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    p.change(drop('i:n1'));
    await p.flush();
    assert.equal(text(await w.stored()), '那边');
    assert.equal(text(p.local), '那边');
    assert.deepEqual(told(p), [telling({ undeleted: ['i:n1'] })]);
  },
  async 'S40 the title changed on both sides'() {
    const w = await world();
    const p = await w.open();
    await w.elsewhere({ title: '那边' });
    p.change(set('title', { id: '这边' }));
    await p.flush();
    assert.equal((await w.stored()).get('title').id, '那边');
    assert.equal(p.local.get('title').id, '那边');
    assert.deepEqual(told(p), [telling({ changed: ['title'] })]);
  },
  async 'a line whose other end is gone'() {
    const w = await world(two);
    const p = await w.open();
    await w.elsewhere({ items: { delete: ['n2'] } });
    p.change(put('e:e', line('e', 'n1', 'n2')));
    await p.flush();
    assert.deepEqual(lines(p.local), [], 'kept, and does not show');
    assert.ok((await w.stored()).has('e:e'));
    assert.deepEqual(told(p), [telling({ hidden: ['e:e'] })]);
    assert.equal(p.state, 'saved');
  },
  async 'the frame was not deleted, its card was written in meanwhile'() {
    const w = await world(framed);
    const p = await w.open();
    await w.theirs('f:f', { title: '那边' });
    p.change(drop('f:f'));
    const saving = p.flush();
    p.change(write('途中写的'));
    await saving;
    await p.flush();
    assert.equal(text(await w.stored()), '途中写的');
    assert.deepEqual(told(p), [telling({ undeleted: ['f:f'] })]);
  },
  async 'a card changed elsewhere and then let go with my frame is not mine'() {
    const w = await world(framed);
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    w.net.next = ['lose'];
    p.change(drop('f:f'));
    await p.flush();
    p.change(write('这边'));
    await p.flush();
    assert.equal(text(await w.stored()), '那边');
    assert.deepEqual(told(p), [telling({ changed: ['i:n1'] })]);
  },
  async 'the program was updated: a column the page does not know is no conflict'() {
    const w = await world();
    const p = await w.open();
    p.base = new Map(
      [...p.base].map(([key, row]) => {
        const older = { ...row };
        delete older.color; // as a page from before the column has it
        return [key, older];
      }),
    );
    p.local = p.base;
    p.change(write('这边'));
    await p.refresh();
    assert.deepEqual(told(p), []);
    assert.equal(text(p.local), '这边');
    await p.flush();
    assert.equal(text(await w.stored()), '这边');
  },

  // --- Requests ------------------------------------------------------------------------------------

  async 'S36 no more requests than saves'() {
    const w = await world();
    const p = await w.open();
    const was = p.local;
    const before = { ...w.net.count };
    p.change(set('i:n1', { x: 1 }));
    await p.flush();
    p.change(set('i:n1', { x: 2 }));
    await p.flush();
    p.change(() => was);
    await p.flush();
    await p.flush();
    const { patch, read, settle } = w.net.count;
    assert.deepEqual([patch - before.patch, read - before.read, settle - before.settle], [3, 0, 0]);
  },
  async 'a copy asked for before a save is too old to take in'() {
    const w = await world();
    const p = await w.open();
    w.net.next = ['hold', 'lose'];
    w.net.holdReads = true;
    const reading = p.refresh();
    await quiet();
    w.net.holdReads = false;
    w.net.next = ['lose'];
    p.change(write('一'));
    await p.flush();
    p.change(write('一二'));
    for (const answer of w.net.held) answer();
    assert.equal(await reading, false);
    assert.equal(text(p.local), '一二');
    await p.flush();
    assert.equal(text(await w.stored()), '一二');
    assert.deepEqual(p.news, []);
  },
  async 'while something is dragged, a copy waits'() {
    const w = await world();
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    p.held = true;
    const { read } = w.net.count;
    assert.equal(await p.refresh(), false);
    assert.equal(w.net.count.read, read, 'not even asked for');
    p.held = false;
    w.net.holdReads = true;
    const reading = p.refresh();
    await quiet();
    p.held = true; // the drag began while the copy was on its way
    w.net.holdReads = false;
    for (const answer of w.net.held) answer();
    assert.equal(await reading, false);
    assert.equal(text(p.local), '');
    p.held = false;
    assert.equal(await p.refresh(), true);
    assert.equal(text(p.local), '那边');
  },
  async 'papers put on it: what is out is waited for or asked about, then it is read'() {
    for (const fate of ['ok', 'lose', 'late', 'hold']) {
      const w = await world();
      const p = await w.open();
      w.net.next = [fate];
      p.change(write('一'));
      const saving = p.flush();
      await quiet();
      await w.elsewhere({ items: { upsert: [note('paper')] } });
      const reading = p.reread();
      await quiet();
      for (const answer of w.net.held) answer();
      await saving;
      assert.equal(await reading, true, fate);
      assert.ok(p.local.has('i:paper'), fate);
      await p.flush();
      assert.equal(text(await w.stored()), '一', fate);
      assert.deepEqual(told(p), [], fate);
    }
    const w = await world();
    const p = await w.open();
    await w.elsewhere({ items: { upsert: [note('paper')] } });
    w.net.down = true;
    assert.equal(await p.reread(), false, 'not reached: it says so');
    assert.equal(p.local.has('i:paper'), false);
    p.change(write('断网时写的'));
    await p.flush();
    assert.equal(await p.reread(), false, 'nor with a save unanswered');
    w.net.down = false;
    assert.equal(await p.refresh(), true);
    assert.ok(p.local.has('i:paper'));
  },
  async 'not read yet, or not read at all: nothing can be written'() {
    const w = await world();
    const p = w.make();
    p.change(write('空白上写的'));
    await p.flush();
    w.net.down = true;
    const q = w.make();
    await assert.rejects(q.open());
    q.change(put('i:z', note('z')));
    w.net.down = false;
    await q.flush();
    q.hide();
    assert.equal(w.net.count.patch, 0);
    assert.equal(q.local, null);
  },

  // --- A 409 ---------------------------------------------------------------------------------------

  async 'a 409 (this page saved since) is taken for no answer: the words stay, and closing asks'() {
    // It cannot come with one save out at a time; two pages under one name are made to give it.
    const w = await world();
    const p = await w.open(() => 'one-name');
    w.net.next = ['lose'];
    p.change(write('一'));
    await p.flush();
    await w.namesake('one-name', { title: '别的页面存的' });
    await p.flush();
    assert.equal(p.state, 'offline');
    assert.equal(text(p.local), '一');
    assert.equal(asks(p), true);
  },
  async 'an answer of 200 that says it was not written is not taken for a save'() {
    const w = await world();
    const p = await w.open(() => 'one-name');
    await w.server.request('POST', `${w.path}/saves/settle`, { page: 'one-name', n: 1 });
    p.change(write('一'));
    await p.flush();
    assert.equal(w.net.count.patch, 2, 'the closed number, then the next');
    assert.equal(text(await w.stored()), '一');
    assert.equal(p.state, 'saved');
    assert.deepEqual(p.news, []);
  },
  // --- Refused ---------------------------------------------------------------------------------------

  async 'S8 S9 one or two refused, the rest saved'() {
    const items = [note('n1'), note('n2'), note('n3')];
    const w = await world({ items, edges: [line('a', 'n1', 'n2'), line('b', 'n2', 'n3')] });
    const p = await w.open();
    const unseen = { kind: '反​驳' };
    p.change(both(set('i:n1', { x: 9 }), set('e:a', unseen), set('e:b', unseen)));
    await p.flush();
    assert.equal((await w.stored()).get('i:n1').x, 9);
    assert.deepEqual([...p.refused.keys()].sort(), ['e:a', 'e:b']);
    assert.match(p.refused.get('e:a').why, /看不见的字符/);
    assert.equal(p.state, 'refused');
    p.change(set('title', { id: '新标题' }));
    await p.flush();
    assert.equal((await w.stored()).get('title').id, '新标题');
    assert.equal(p.state, 'refused');
    p.change(set('e:a', { kind: '好' }));
    await p.flush();
    assert.equal((await w.stored()).get('e:a').kind, '好');
    assert.deepEqual([...p.refused.keys()], ['e:b']);
  },
  async 'S10 no room for a card with a line on it'() {
    const w = await world({ ...two, limits: { items: 2 } });
    const p = await w.open();
    p.change(both(put('i:new', note('new')), put('e:e', line('e', 'n1', 'new'))));
    p.change(set('i:n1', { x: 4 }));
    await p.flush();
    assert.equal((await w.stored()).get('i:n1').x, 4);
    assert.ok(p.local.has('i:new') && p.local.has('e:e'));
    assert.deepEqual(p.news, []);
    assert.equal(p.state, 'refused');
    await w.elsewhere({ items: { delete: ['n2'] } });
    await p.refresh();
    await p.flush();
    const stored = await w.stored();
    assert.ok(stored.has('i:new') && stored.has('e:e'));
    assert.equal(p.state, 'saved');
  },
  async 'room for two, three new cards: two are saved'() {
    const w = await world({ ...two, limits: { items: 4 } });
    const p = await w.open();
    p.change(both(...['a', 'b', 'c'].map((id) => put(`i:${id}`, note(id)))));
    await p.flush();
    assert.equal((await w.stored()).size, 1 + 4);
    assert.equal(p.refused.size, 1);
  },
  async 'a refusal that names nothing it was sent does not go round and round'() {
    const w = await world(two);
    const p = await w.open();
    const rows = { items: [{ id: 'n2', message: '不行' }] };
    w.net.always = { status: 422, body: { detail: '不行', rows } };
    const before = w.net.count.patch;
    p.change(write('一'));
    await p.flush();
    assert.equal(w.net.count.patch - before, 1);
    assert.equal(p.state, 'refused');
    assert.deepEqual([...p.refused.keys()], ['i:n1']);
  },
  async 'refused whole, with no row named: all of it waits'() {
    const w = await world(two);
    const p = await w.open();
    w.net.always = { status: 422, body: { detail: '画布内容不对（items）：同一批里有重复的 id' } };
    p.change(both(write('一'), write('二', 'i:n2')));
    await p.flush();
    assert.equal(p.state, 'refused');
    assert.deepEqual([...p.refused.keys()].sort(), ['i:n1', 'i:n2']);
    assert.equal(p.reason, '画布内容不对（items）：同一批里有重复的 id');
    w.net.always = null;
    p.change(write('一一'));
    await p.flush();
    assert.equal(text(await w.stored()), '一一');
    assert.equal(p.state, 'refused', 'the other still waits');
  },
  async 'busy is no refusal: tried again'() {
    for (const status of [408, 429, 500, 503]) {
      const w = await world();
      const p = await w.open();
      w.net.always = { status, body: { detail: '忙' } };
      p.change(write('一'));
      await p.flush();
      assert.equal(p.state, 'offline');
      w.net.always = null;
      await p.refresh();
      assert.equal(text(await w.stored()), '一');
    }
  },
  async 'S18 S19 the canvas is gone; a server not reached is not that'() {
    const w = await world();
    const p = await w.open();
    w.net.down = true;
    await p.refresh();
    assert.equal(p.state, 'saved');
    w.net.down = false;
    p.change(write('一'));
    await w.gone();
    await p.flush();
    assert.equal(p.state, 'gone');
    assert.equal(p.reason, '专题画布不存在');
    assert.equal(asks(p), false, 'there is nowhere left to save it');
  },
  async 'a mistake in the program is not taken for a failed request'() {
    const w = await world();
    const p = await w.open();
    p.onStart = () => {
      throw new TypeError('ours');
    };
    p.change(write('一'));
    await assert.rejects(p.flush(), /ours/);
  },

  // --- Nobody there ------------------------------------------------------------------------------------

  async 'S38 in the background a conflict waits; told when looked at again'() {
    for (const fate of ['ok', 'lose']) {
      const w = await world(two);
      const p = await w.open();
      await w.theirs('i:n1', { body_markdown: '那边' });
      p.change(write('这边'));
      p.watch(false);
      w.net.next = [fate];
      await p.flush();
      await p.flush();
      assert.equal(text(p.local), '这边', 'still on the screen');
      assert.deepEqual(p.news, []);
      assert.ok(p.waiting);
      assert.equal(asks(p), true);
      const asked = w.net.count.settle;
      await p.flush();
      await p.refresh();
      assert.equal(w.net.count.settle, asked, 'and not asked about over and over');
      p.change(set('i:n2', { x: 8 }));
      p.watch(true);
      await p.refresh();
      await p.flush();
      assert.deepEqual(told(p), [telling({ changed: ['i:n1'] })]);
      assert.equal(text(p.local), '那边');
      assert.equal((await w.stored()).get('i:n2').x, 8);
    }
  },
  async 'S38 a conflict that a read brings waits too'() {
    const w = await world();
    const p = await w.open();
    p.change(write('这边'));
    await w.theirs('i:n1', { body_markdown: '那边' });
    p.watch(false);
    assert.equal(await p.refresh(), false);
    assert.equal(text(p.local), '这边');
    assert.deepEqual(p.news, []);
    p.watch(true);
    await p.refresh();
    assert.deepEqual(told(p), [telling({ changed: ['i:n1'] })]);
  },
  async 'left inside the app, and a field commits just after'() {
    const w = await world();
    const p = await w.open();
    const gone = p.leave();
    p.change(write('最后的字'));
    const again = p.leave();
    await gone;
    await again;
    assert.equal(p.state, 'saved');
    assert.equal(text(await w.stored()), '最后的字');
  },

  async 'left inside the app while the page is on its way out: it ends'() {
    const w = await world();
    const p = await w.open();
    p.change(write('一'));
    p.hide();
    await p.leave();
    await quiet();
    assert.equal(text(await w.stored()), '一');
  },

  // --- Closing the page --------------------------------------------------------------------------------
  // A page has one save at most whose end it does not know, closing too. What goes with a closing page
  // goes without asking; what would need more is asked about, and a reader who goes all the same
  // gives it up. `gone` says the page does not come back.

  async 'asked and gone, whether the page may come back or not: nothing more goes; back, the rest is saved'() {
    const w = await world(two);
    const p = await w.open();
    w.net.next = ['hold'];
    p.change(write('一'));
    void p.flush();
    await quiet();
    p.change(write('二', 'i:n2'));
    assert.equal(asks(p), true);
    const before = w.net.count.patch;
    p.hide();
    await quiet();
    assert.equal(w.net.count.patch, before, 'nothing more goes');
    assert.notEqual(text(await w.stored(), 'i:n2'), '二');
    back(p);
    for (const answer of w.net.held) answer();
    await p.refresh();
    await p.flush();
    assert.deepEqual([text(await w.stored()), text(await w.stored(), 'i:n2')], ['一', '二']);
    assert.deepEqual(told(p), []);
  },
  async 'closing with nothing unsaved: nothing asked, nothing sent'() {
    const w = await world();
    const p = await w.open();
    assert.equal(asks(p), false);
    p.hide();
    assert.equal(w.net.count.patch, 0);
  },
  async 'S7 closing with a save out, nothing changed since: not asked, sent once more, written once'() {
    for (const fate of ['hold', 'down', 'late']) {
      const w = await world(two);
      const p = await w.open();
      w.net.next = [fate];
      p.change(both(write('一'), put('i:new', note('new')), drop('i:n2')));
      const want = p.local;
      void p.flush();
      if (fate === 'hold') await quiet();
      assert.equal(asks(p), false, fate);
      p.hide();
      await quiet();
      const [first, again] = w.net.bodies;
      assert.deepEqual(again, first, 'the very same, by the same number');
      const stored = await w.stored();
      sameContent(stored, want, fate);
      const time = stored.get('i:n1').updated_at;
      for (const arrive of w.net.late) await arrive();
      assert.equal((await w.stored()).get('i:n1').updated_at, time, 'and never a second time');
    }
  },
  async 'S29 closing with a save out, changed since: asked; staying, all of it is saved'() {
    for (const [since, key] of [
      [write('二'), 'i:n1'],
      [write('二', 'i:n2'), 'i:n2'],
      [(m) => put('i:n1', { ...m.get('i:n1'), body_markdown: '' })(m), 'i:n1'], // taken back
    ]) {
      const w = await world(two);
      const p = await w.open();
      w.net.next = ['hold'];
      p.change(write('一'));
      const saving = p.flush();
      await quiet();
      p.change(since);
      const want = p.local;
      assert.equal(asks(p), true);
      for (const answer of w.net.held) answer();
      await saving;
      await p.flush();
      assert.equal(asks(p), false);
      sameContent(await w.stored(), want, key);
      assert.deepEqual(told(p), []);
    }
  },
  async 'closing: whatever became of the last save, whatever was done since'() {
    const start = {
      items: [note('n1'), note('n2'), note('n3', { frame_id: 'f' })],
      frames: [frame('f')],
      edges: [line('e', 'n1', 'n2')],
    };
    const first = {
      change: write('一'),
      create: put('i:new', note('new', { body_markdown: '一' })),
      delete: drop('i:n2'),
      title: set('title', { id: '一' }),
      frame: drop('f:f'),
    };
    const again = {
      change: write('二'),
      create: write('二', 'i:new'),
      delete: set('i:n1', { x: 3 }),
      title: set('title', { id: '二' }),
      frame: set('i:n3', { x: 3 }),
    };
    const then = {
      nothing: (m) => m,
      'the same again': (m, was, what) => again[what](m),
      'another card': set('i:n3', { x: 9 }),
      undo: (m, was) => was,
      'undo and another card': (m, was) => set('i:n3', { x: 9 })(was),
      'delete it': (m, was, what) => drop(what === 'create' ? 'i:new' : 'i:n1')(m),
      'a line to it': (m, was, what) =>
        put('e:l', line('l', what === 'create' ? 'new' : 'n1', 'n3', { label: '新线' }))(m),
    };
    const equal = (a, b) => (a && b ? topicKind.same(a, b) : !a && !b);
    let runs = 0;
    for (const [what, change] of Object.entries(first)) {
      for (const [since, next] of Object.entries(then)) {
        for (const fate of ['lose', 'down', 'late']) {
          for (const gone of [true, false]) {
            const name = `${what} / ${since} / ${fate} / ${gone ? 'gone' : 'may come back'}`;
            const w = await world(start);
            const p = await w.open();
            const was = p.local;
            w.net.next = [fate];
            p.change(change);
            const sent = p.local;
            await p.flush();
            p.change((m) => next(m, was, what));
            const want = p.local;
            const before = w.net.count.patch;
            assert.equal(asks(p), true, `${name}: asked`);
            p.hide();
            await quiet();
            // Nothing since: the same save once more, as it was. Else nothing more goes.
            const again = equalMaps(sent, want) ? 1 : 0;
            assert.equal(w.net.count.patch - before, again, `${name}: what goes`);
            for (const arrive of w.net.late) await arrive();
            const stored = await w.stored();
            if (gone) {
              // Each row is as the reader left it, as the save out had it, or as it was before.
              for (const key of new Set([...stored.keys(), ...want.keys()])) {
                if (equal(stored.get(key), want.get(key))) continue;
                const ok =
                  equal(stored.get(key), sent.get(key)) || equal(stored.get(key), was.get(key));
                assert.ok(ok, `${name}: ${key}`);
              }
            } else {
              back(p);
              await p.refresh();
              await p.flush();
              sameContent(await w.stored(), want, name);
              sameContent(p.local, want, name);
              assert.deepEqual(told(p), [], `${name}: back again, nothing to tell`);
              assert.equal(p.state, 'saved', name);
            }
            runs += 1;
          }
        }
      }
    }
    assert.equal(runs, 210);
  },
  async 'asked about already, a save is not sent once more: it would not be taken'() {
    // The question closes a number the server has not got. Sent again after that, nothing is written.
    const w = await world();
    const p = await w.open();
    w.net.next = ['down', 'hold'];
    p.change(write('一'));
    await p.flush();
    void p.flush(); // the question is out
    await quiet();
    assert.equal(asks(p), true);
    const before = w.net.count.patch;
    p.hide();
    await quiet();
    assert.equal(w.net.count.patch, before, 'nothing goes, if the reader goes');
    assert.notEqual(text(await w.stored()), '一');
    // Back from the cache: what was out is asked about again, and then it is saved.
    back(p);
    for (const answer of w.net.held) answer();
    await p.refresh();
    await p.flush();
    assert.equal(text(await w.stored()), '一');
    assert.equal(p.state, 'saved');
  },
  async 'S37 failed, the server is back, closed before the next try: asked; gone, neither is saved; back, both are'() {
    for (const gone of [true, false]) {
      const w = await world(two);
      const p = await w.open();
      const was = p.local;
      w.net.next = ['down'];
      p.change(set('i:n1', { x: 5 }));
      await p.flush();
      p.change(set('i:n2', { x: 7 }));
      const want = p.local;
      assert.equal(asks(p), true);
      p.hide();
      await quiet();
      sameContent(await w.stored(), was, 'nothing more went');
      if (gone) continue;
      back(p);
      await p.refresh();
      await p.flush();
      sameContent(await w.stored(), want, 'back');
    }
  },
  async 'S34 closing: a deletion that never came, undone; the line drawn to it stays'() {
    const w = await world(two);
    const p = await w.open();
    const was = p.local;
    w.net.next = ['late'];
    p.change(drop('i:n2'));
    await p.flush();
    p.change(both(() => was, set('i:n1', { x: 5 })));
    await w.elsewhere({ edges: { upsert: [line('theirs', 'n1', 'n2')] } });
    assert.equal(asks(p), true);
    p.hide();
    await quiet();
    // Asked and gone: the deletion may still come, and the undoing does not go (#80).
    for (const arrive of w.net.late) await arrive();
    assert.ok((await w.stored()).has('e:theirs'));
  },

  // What others wrote is not written over, whatever became of the last save. The first five are holes
  // the review found, and one a shuffled run did, in an earlier way of closing that sent two answers.

  async 'closing: what others wrote is not written over'() {
    for (const fate of ['lose', 'down']) {
      for (const key of ['i:n1', 'i:n2']) {
        for (const gone of [true, false]) {
          const w = await world(two);
          const p = await w.open();
          w.net.next = [fate];
          p.change(write('一'));
          await p.flush();
          await w.theirs(key, { body_markdown: '那边' });
          p.change(write('这边', key));
          p.hide();
          await quiet();
          assert.equal(text(await w.stored(), key), '那边', fate + key);
          if (gone) continue;
          back(p);
          await p.refresh();
          await p.flush();
          assert.equal(told(p).length, 1, `${fate} ${key}: told on coming back`);
          assert.equal(text(p.local, key), '那边');
        }
      }
    }
  },
  async 'closing: a new note others wrote in since is not written over'() {
    const w = await world();
    const p = await w.open();
    w.net.next = ['lose'];
    p.change(put('i:new', note('new', { body_markdown: '一' })));
    await p.flush();
    await w.theirs('i:new', { body_markdown: '那边' });
    p.change(both(write('二', 'i:new'), put('e:l', line('l', 'n1', 'new'))));
    p.hide();
    await quiet();
    assert.equal(text(await w.stored(), 'i:new'), '那边');
  },
  async 'closing: a deletion that met a conflict, undone: its line is as others left it'() {
    for (const theirs of ['changed', 'deleted']) {
      const w = await world({ ...two, edges: [line('e', 'n1', 'n2', { label: '原来' })] });
      const p = await w.open();
      const was = p.local;
      await w.theirs('i:n1', { body_markdown: '那边' });
      if (theirs === 'changed') await w.theirs('e:e', { label: '那边' });
      else await w.elsewhere({ edges: { delete: ['e'] } });
      w.net.next = ['lose'];
      p.change(drop('i:n1'));
      await p.flush();
      p.change(() => was);
      p.hide();
      await quiet();
      const stored = await w.stored();
      assert.equal(text(stored), '那边');
      assert.equal(stored.get('e:e')?.label, theirs === 'changed' ? '那边' : undefined, theirs);
    }
  },
  async 'closing: a card changed elsewhere, then let go with my frame, is not written over'() {
    for (const first of [drop('f:f'), both(write('这边'), drop('f:f'))]) {
      const w = await world(framed);
      const p = await w.open();
      await w.theirs('i:n1', { body_markdown: '那边' });
      w.net.next = ['lose'];
      p.change(first);
      await p.flush();
      p.change(write('这边接着写'));
      p.hide();
      await quiet();
      assert.equal(text(await w.stored()), '那边');
    }
  },
  async 'closing: the title met a conflict, and is then what I had wanted: not written over'() {
    for (const undone of [false, true]) {
      const w = await world();
      const p = await w.open();
      await w.elsewhere({ title: '那边' });
      w.net.next = ['lose'];
      p.change(set('title', { id: '一' }));
      await p.flush();
      await w.elsewhere({ title: '一' });
      p.change(set('title', { id: undone ? '画布' : '二' }));
      p.hide();
      await quiet();
      assert.equal((await w.stored()).get('title').id, '一');
    }
  },
  // Back from the back/forward cache.

  async 'back: a row the server tidied up is still mine, written on before anything was heard'() {
    const lines = { ...two, edges: [line('e', 'n1', 'n2', { kind: '自己的', label: '原来' })] };
    // Nothing out: with a save out and changed since, the reader is asked, and nothing more goes.
    for (const kind of [' 自己的 ', ' 别的 ']) {
      for (const out of [false]) {
        const name = `${kind}, ${out ? 'a save out' : 'nothing out'}`;
        const w = await world(lines);
        const p = await w.open();
        p.change(set('e:e', { kind }));
        p.hide();
        await quiet();
        back(p);
        p.change(set('e:e', { label: '回来接着改的' }));
        await p.refresh();
        await p.flush();
        const stored = (await w.stored()).get('e:e');
        assert.deepEqual([stored.label, stored.kind], ['回来接着改的', kind.trim()], name);
        assert.equal(p.local.get('e:e').label, '回来接着改的', name);
        assert.deepEqual(told(p), [], name);
      }
    }
  },
  async 'back: a conflict the last save met is told, and what was done since is saved'() {
    const w = await world(two);
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    w.net.next = ['lose'];
    p.change(both(write('这边'), write('二', 'i:n2')));
    await p.flush();
    p.hide(); // one save to ask about, sent once more as it was
    await quiet();
    back(p);
    p.change(write('二二', 'i:n2'));
    await p.refresh();
    await p.flush();
    assert.equal(text(p.local), '那边');
    assert.equal(text(await w.stored(), 'i:n2'), '二二');
    assert.deepEqual(told(p), [telling({ changed: ['i:n1'] })]);
    // Changed since, and asked: nothing more goes. What the save out had stays (#80).
    const v = await world(two);
    const q = await v.open();
    v.net.next = ['lose'];
    q.change(write('二', 'i:n2'));
    await q.flush();
    q.change(write('二二', 'i:n2'));
    assert.equal(asks(q), true);
    q.hide();
    await quiet();
    assert.equal(text(await v.stored(), 'i:n2'), '二');
  },
  async 'back: a card changed elsewhere before my last send let it go'() {
    const w = await world(framed);
    const p = await w.open();
    await w.theirs('i:n1', { body_markdown: '那边' });
    p.change(drop('f:f'));
    p.hide();
    await quiet();
    back(p);
    p.change(write('这边'));
    await p.refresh();
    await p.flush();
    assert.equal(text(await w.stored()), '那边');
    assert.equal(told(p).length, 1);
  },
  async 'S28 back from the cache, and written on at once'() {
    for (const fate of ['lose', 'down', 'late']) {
      const w = await world();
      const p = await w.open();
      p.change(write('一'));
      w.net.next = [fate];
      p.hide();
      await quiet();
      back(p);
      p.change(write('一二'));
      await p.flush();
      for (const arrive of w.net.late) await arrive();
      assert.equal(text(await w.stored()), '一二', fate);
      assert.deepEqual(p.news, []);
    }
  },
  async 'once the page goes, no question of its own closes the number of its last send'() {
    const w = await world();
    const p = await w.open();
    p.change(write('最后的字'));
    w.net.next = ['late'];
    p.hide();
    await p.flush();
    await p.refresh();
    assert.equal(w.net.count.settle, 0);
    for (const arrive of w.net.late) await arrive();
    assert.equal(text(await w.stored()), '最后的字');
  },
  async 'S1 S11 closing: too large to go along, refused, or a conflict waiting: asked'() {
    const w = await world({ limits: { items: 1 } });
    const p = await w.open();
    p.change(write('字'.repeat(19_000)));
    assert.equal(asks(p), false, '57 KB goes');
    p.change(put('i:b', note('b', { body_markdown: '字'.repeat(3_000) })));
    assert.equal(asks(p), true, '66 KB does not');
    await p.flush();
    assert.equal(p.state, 'refused');
    assert.equal(asks(p), true);
    p.change(drop('i:b'));
    await p.flush();
    assert.equal(asks(p), false);
    // A save out that would not fit is not sent once more without asking either.
    w.net.next = ['hold'];
    p.change(write('页'.repeat(21_000)));
    void p.flush();
    await quiet();
    assert.equal(asks(p), true);
  },

  // --- A page's own doing, with no closing -------------------------------------------------------------

  async 'a card that was not deleted after all: its line is as others left it'() {
    for (const theirs of ['changed', 'deleted', 'nothing']) {
      const w = await world({ ...two, edges: [line('e', 'n1', 'n2', { label: '原来' })] });
      const p = await w.open();
      const was = p.local;
      await w.theirs('i:n1', { body_markdown: '那边' });
      if (theirs === 'changed') await w.theirs('e:e', { label: '那边' });
      if (theirs === 'deleted') await w.elsewhere({ edges: { delete: ['e'] } });
      w.net.next = ['hold'];
      p.change(drop('i:n1'));
      const saving = p.flush();
      await quiet();
      p.change(() => was); // taken back before the answer
      for (const answer of w.net.held) answer();
      await saving;
      await p.flush();
      const label = { changed: '那边', deleted: undefined, nothing: '原来' }[theirs];
      assert.equal((await w.stored()).get('e:e')?.label, label, theirs);
      assert.equal(p.local.get('e:e')?.label, label, theirs);
      assert.equal(text(p.local), '那边');
    }
  },
  async 'a line that no longer shows is told once, also when it was written on since'() {
    const w = await world(two);
    const p = await w.open();
    await w.elsewhere({ items: { delete: ['n2'] } });
    w.net.next = ['hold'];
    p.change(put('e:e', line('e', 'n1', 'n2')));
    const saving = p.flush();
    await quiet();
    p.change(set('e:e', { label: '途中写的' }));
    for (const answer of w.net.held) answer();
    await saving;
    await p.flush();
    assert.deepEqual(lines(p.local), []);
    assert.equal((await w.stored()).get('e:e').label, '途中写的');
    assert.deepEqual(told(p), [telling({ hidden: ['e:e'] })]);
  },
};

const only = process.argv[2] ?? '';
const failed = [];
for (const [name, run] of Object.entries(cases)) {
  if (!name.startsWith(only)) continue;
  try {
    await run();
  } catch (error) {
    failed.push(name);
    console.log(`FAILED ${name}\n  ${error.stack.split('\n').slice(0, 12).join('\n  ')}`);
  }
}
finish();
assert.deepEqual(failed, []);
console.log(`saving core tests passed (${Object.keys(cases).length} cases)`);
