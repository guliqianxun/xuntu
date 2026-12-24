// 寻之填框 (#57): the entry on a frame's head, the proposal card's rows, and when 「放进框里」 can
// be pressed. Pure functions; the canvas page and the 寻之 drawer call them.
import assert from 'node:assert/strict';

const { fillEntry, fillPrompt } = await import('../src/app/xunzhi-fill.ts');
const { candidateRows, fillConfirm, keepList } = await import('../src/agent/topic-fill.ts');

// --- The entry (S7) ---------------------------------------------------------------------------

assert.deepEqual(fillEntry(true), {
  disabled: false,
  title: '让寻之从文献里找摘录，填进这个框',
});
for (const unknownOrNot of [false, null]) {
  const entry = fillEntry(unknownOrNot);
  assert.equal(entry.disabled, true);
  assert.equal(entry.title, '还没配模型，寻之用不了。到「设置 → 模型与助手」配好再来');
}
assert.equal(fillPrompt('仪器演进'), '从文献里找能放进「仪器演进」的摘录：');

// --- The proposal card's rows ------------------------------------------------------------------

const payload = {
  space_id: 's1',
  space_title: '海雾观测',
  frame_id: 'f1',
  frame_title: '仪器演进',
  dropped: 2,
  candidates: [
    {
      id: 'c1',
      paper_id: 'p1',
      paper_title: '雾的雷达',
      page: 3,
      block_id: 'b1',
      quote: 'The first radar came in 1998.',
      note: '雷达',
      year_from: 1998,
      year_to: 1998,
    },
    {
      id: 'c2',
      paper_id: 'p1',
      paper_title: '雾的雷达',
      page: 4,
      block_id: 'b2',
      quote: 'Between 2003 and 2009 the network grew.',
      note: '',
      year_from: 2003,
      year_to: 2009,
    },
    {
      id: 'c3',
      paper_id: 'w1',
      paper_title: '卫星笔记',
      page: null,
      block_id: 'b-0001',
      quote: 'A second instrument flew later.',
      note: '第二台',
      year_from: null,
      year_to: null,
    },
  ],
};

assert.deepEqual(
  candidateRows(payload).map(({ id, where, when, note }) => ({ id, where, when, note })),
  [
    { id: 'c1', where: '雾的雷达 · p.3', when: '1998 年', note: '雷达' },
    { id: 'c2', where: '雾的雷达 · p.4', when: '2003–2009 年', note: '' },
    {
      id: 'c3',
      where: '卫星笔记 · 网页',
      when: '摘录里没有写明年份：按文献的发表年份放，文献也没有年份就进未落位托盘',
      note: '第二台',
    },
  ],
);
// A payload from an older or broken proposal still shows, with nothing in it.
assert.deepEqual(candidateRows({}), []);
assert.deepEqual(candidateRows({ candidates: [null, 3, { id: 'x' }] }).length, 1);

// --- When the button can be pressed (S10, S17) -------------------------------------------------

const all = new Set(['c1', 'c2', 'c3']);
assert.deepEqual(fillConfirm(payload, 's1', all), {
  disabled: false,
  label: '放进框里（3 条）',
  reason: '',
});
// Somewhere else than this canvas, the reader's view of the source may be old (S17).
assert.deepEqual(fillConfirm(payload, null, all), {
  disabled: true,
  label: '放进框里（3 条）',
  reason: '回到画布「海雾观测」再放',
});
assert.equal(fillConfirm(payload, 'another', all).disabled, true);
// Two taken off.
assert.deepEqual(fillConfirm(payload, 's1', new Set(['c3'])), {
  disabled: false,
  label: '放进框里（1 条）',
  reason: '',
});
assert.deepEqual(fillConfirm(payload, 's1', new Set()), {
  disabled: true,
  label: '放进框里（0 条）',
  reason: '一条都没勾',
});

// What the confirmation sends: nothing when every one stays, else the ones kept, in order.
assert.equal(keepList(payload, all), undefined);
assert.deepEqual(keepList(payload, new Set(['c3', 'c1'])), ['c1', 'c3']);

console.log('topic fill: ok');
