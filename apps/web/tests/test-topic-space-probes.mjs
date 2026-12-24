// The probes of the sixth review of MR !47 (#53), as the reviewer wrote them, against the hook here:
// lost answers, real conflicts after a lost answer, and what the withdrawn mending (6fe6812) broke.
import assert from 'node:assert/strict';
import * as bench from './topic-space-bench.mjs';

const { canvas, fireTimer: fireTimeout, steps: settle, timeouts, timers } = bench;
const at = (row, updated_at) => ({ ...row, created_at: 1, updated_at });
const note = (id, x, time, extra = {}) => at(bench.note(id, x, extra), time);
const frameRow = (id, time, extra = {}) => at(bench.frameRow(id, extra), time);
const edgeRow = (id, from, to, time, extra = {}) => at(bench.edgeRow(id, from, to, extra), time);
const space = (items, frames = [], edges = [], title = '画布') => ({ items, frames, edges, title });
const reply = (body, status = 200) => ({ status, body });

/** The probes' own names, on the shared bench. They were written against a page that reads the
 *  canvas before it tries again; this one asks what became of the save: that is held and failed. */
async function setup(id, { title, ...rows }) {
  const net = bench.serve(id, rows, { title });
  const knobs = { holdGet: null, holdPatch: null, failGet: null };
  net.before = async (what) => {
    if (what === 'patch') return knobs.holdPatch?.();
    if (what === 'list') return undefined;
    await knobs.holdGet?.();
    net.instead.settle = typeof knobs.failGet === 'function' ? knobs.failGet() : undefined;
    if (knobs.failGet instanceof Error) throw knobs.failGet;
    return undefined;
  };
  Object.defineProperty(knobs, 'losePatch', {
    set(n) {
      net.lose = n;
    },
  });
  const page = await bench.open(id);
  return {
    net: knobs,
    server: {
      get space() {
        return net.space;
      },
      set space(next) {
        net.server.spaces.set(id, next);
      },
      get gets() {
        return net.asked.filter((what) => what === 'get').length;
      },
      patches: net.patches,
    },
    host: { render: () => page.now(), unmount: () => page.unmount() },
    card: (key = 'n1') => net.row(key),
    change: page.change,
    save: () => page.save(),
    refocus: () => bench.fire('focus'),
    pagehide: () => bench.fire('pagehide'),
    back: () => bench.fire('pageshow', { persisted: true }),
    calm: async () => {
      await settle();
      return { state: await page.calm(), remainingTimers: timeouts() };
    },
    elsewhere: net.elsewhere,
  };
}

const results = [];
async function probe(name, fn) {
  try {
    const detail = await fn();
    results.push({ name, status: 'OK', detail });
    console.log(`[OK]   ${name}:`, detail ?? '');
  } catch (e) {
    results.push({ name, status: 'FINDING/FAIL', detail: e.message });
    console.log(`[FAIL] ${name}:`, e.message);
  }
  timers.clear();
}

// =====================================================================
// PROBE GROUP A: Real conflict silently overwritten after focus/read
// =====================================================================

async function runConflictWithRefocus(id) {
  const t = await setup(id, space([note('n1', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'A1' }));
  await t.save(); // server writes A1 (t=101), answer lost
  const at = t.card('n1').updated_at;
  // Tab B edits n1 to B1 (t=102)
  await t.elsewhere({ items: { upsert: [note('n1', 0, at, { body_markdown: 'B1' })] } });
  // Tab A edits n1 to A2 (still local updated_at=10)
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'A2' }));
  // Tab A gets focus before 700ms timer fires -> read() runs
  await t.refocus();
  // Now 700ms timer fires -> save()
  const { state: s } = await t.calm();
  const out = {
    serverBody: t.card('n1').body_markdown,
    localBody: s.content.items.find((i) => i.id === 'n1').body_markdown,
    notice: s.notice,
    flashed: [...s.flashed],
  };
  t.host.unmount();
  return out;
}

await probe('A1: 1-card real conflict after lost save + refocus', async () => {
  const newRes = await runConflictWithRefocus('a1');
  assert.deepEqual(newRes, {
    serverBody: 'B1',
    localBody: 'B1',
    notice: '有 1 处在别处改过，已换成那边的内容',
    flashed: ['i:n1'],
  });
  return newRes;
});

async function runTwoCardConflictWithRefocus(id) {
  const t = await setup(id, space([note('n1', 0, 10), note('n2', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'n1-A1' }));
  await t.save(); // n1 written, answer lost; unanswered=[n1]
  // Tab A edits n2 (untouched by lost save!)
  t.change((c) => canvas.updateItem(c, 'n2', { body_markdown: 'n2-A' }));
  // Tab B edits n2 on server
  await t.elsewhere({ items: { upsert: [note('n2', 0, 10, { body_markdown: 'n2-B' })] } });
  // Tab A focuses -> read() updates baseRef.n2 to n2-B (t=102), keeps local.n2=n2-A (t=10)
  await t.refocus();
  // Save timer fires
  const { state: s } = await t.calm();
  const out = {
    serverN2: t.card('n2').body_markdown,
    localN2: s.content.items.find((i) => i.id === 'n2').body_markdown,
    notice: s.notice,
    flashed: [...s.flashed],
  };
  t.host.unmount();
  return out;
}

await probe('A2: 2-card unrelated n2 conflict after n1 lost save + refocus', async () => {
  const newRes = await runTwoCardConflictWithRefocus('a2');
  assert.deepEqual(newRes, {
    serverN2: 'n2-B',
    localN2: 'n2-B',
    notice: '有 1 处在别处改过，已换成那边的内容',
    flashed: ['i:n2'],
  });
  return newRes;
});

await probe('A3: pagehide during in-flight save() + Tab B edits n2 (NO refocus!)', async () => {
  const t = await setup('a3-new', space([note('n1', 0, 10), note('n2', 0, 10)]));
  let releaseFirstPatch;
  let patchCalls = 0;
  t.net.holdPatch = () => {
    patchCalls += 1;
    if (patchCalls === 1) return new Promise((r) => (releaseFirstPatch = r));
  };
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'n1-A1' }));
  const savePromise = t.host.render().saveNow();
  await settle();
  // While save1 is in flight: Tab B edits n2, Tab A edits n2, then pagehide fires (keepalive dropped)
  await t.elsewhere({ items: { upsert: [note('n2', 0, 10, { body_markdown: 'n2-B' })] } });
  t.change((c) => canvas.updateItem(c, 'n2', { body_markdown: 'n2-A' }));
  t.net.losePatch = 1; // keepalive loses answer (or rejected by #71 on n2)
  await t.pagehide();
  // Now save1 completes!
  releaseFirstPatch();
  await savePromise;
  await t.back();
  for (let i = 0; i < 4; i++) await settle();
  // Calm fires the 700ms save
  const { state: s } = await t.calm();
  const out = {
    serverN2: t.card('n2').body_markdown,
    localN2: s.content.items.find((i) => i.id === 'n2').body_markdown,
    notice: s.notice,
    flashed: [...s.flashed],
  };
  t.host.unmount();
  assert.equal(out.serverN2, 'n2-B', `n2-B was silently overwritten! Got ${JSON.stringify(out)}`);
  return out;
});

// =====================================================================
// PROBE GROUP B: acknowledge() counterexamples
// =====================================================================

await probe(
  'B1-CE1: acknowledge() title bug — Tab A never touched title, overwrites Tab B revert',
  async () => {
    const t = await setup('ce1', space([note('n1', 0, 10)], [], [], '旧标题'));
    t.net.losePatch = 1;
    t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'A1' }));
    await t.save(); // unanswered has title='旧标题' -> '旧标题' (untouched!)
    await t.elsewhere({ title: '新标题' });
    await t.refocus(); // baseRef.title='新标题', localRef.title='新标题', unanswered still kept!
    assert.equal(t.host.render().content.title, '新标题');
    // Tab B reverts title back to '旧标题'
    await t.elsewhere({ title: '旧标题' });
    // Tab A's retry timer fires -> settle() -> save()
    const { state: s } = await t.calm();
    const out = { serverTitle: t.server.space.title, localTitle: s.content.title };
    t.host.unmount();
    assert.equal(out.serverTitle, '旧标题', `Tab A overwrote title back to ${out.serverTitle}!`);
    return out;
  },
);

await probe(
  'B1-CE2: acknowledge() deletes row that was deleted and restored elsewhere!',
  async () => {
    const t = await setup('ce2', space([note('n1', 0, 10), note('a', 0, 10)]));
    t.net.losePatch = 1;
    t.change((c) => canvas.moveItem(c, 'a', { x: 5, y: 0 }));
    await t.save(); // server writes a(x:5, t=101), answer lost
    // Tab B deletes 'a'
    await t.elsewhere({ items: { delete: ['a'] } });
    // Tab A focuses -> read() drops 'a' (notice shown), baseRef & localRef have no 'a', unanswered still kept!
    await t.refocus();
    assert.equal(
      t.host.render().content.items.some((i) => i.id === 'a'),
      false,
    );
    // Tab B undoes deleting 'a' (restores 'a' at x:5)
    await t.elsewhere({ items: { upsert: [note('a', 5, undefined)] } });
    assert.equal(
      t.server.space.items.some((i) => i.id === 'a'),
      true,
      'server has restored a',
    );
    // Tab A's retry timer fires -> settle() -> save()
    const { state: s } = await t.calm();
    const out = {
      serverHasA: t.server.space.items.some((i) => i.id === 'a'),
      localHasA: s.content.items.some((i) => i.id === 'a'),
      lastPatch: t.server.patches.at(-1),
    };
    t.host.unmount();
    assert.equal(out.serverHasA, true, `Tab A mistakenly deleted restored row 'a'!`);
    return out;
  },
);

await probe('B1-CE3: stale unanswered after focus reverts Tab B undo on a card!', async () => {
  const t = await setup('ce3', space([note('n1', 0, 10, { body_markdown: 'A' })]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'B' }));
  await t.save(); // server has B (t=101), answer lost
  await t.refocus(); // Tab A reads B (t=101), unanswered STILL has [A->B]
  let at = t.card('n1').updated_at;
  await t.elsewhere({ items: { upsert: [note('n1', 0, at, { body_markdown: 'C' })] } });
  await t.refocus(); // Tab A reads C (t=102), unanswered STILL has [A->B]
  assert.equal(t.host.render().content.items[0].body_markdown, 'C');
  at = t.card('n1').updated_at;
  // Tab B undoes back to B (t=103)
  await t.elsewhere({ items: { upsert: [note('n1', 0, at, { body_markdown: 'B' })] } });
  // Tab A focuses OR retry timer fires
  const { state: s } = await t.calm();
  const out = {
    serverBody: t.card('n1').body_markdown,
    localBody: s.content.items[0].body_markdown,
  };
  t.host.unmount();
  assert.equal(out.serverBody, 'B', `Tab A reverted Tab B's 'B' back to '${out.serverBody}'!`);
  return out;
});

await probe(
  'B1-CE4: new note added in lost save, Tab B edits it, Tab A undoes (must NOT delete Tab B note)',
  async () => {
    const t = await setup('ce4', space([note('n1', 0, 10)]));
    t.net.losePatch = 1;
    t.change((c) => canvas.addNote(c, { x: 500, y: 0 }, 'new'));
    await t.save(); // server has 'new' (body='')
    const at = t.card('new').updated_at;
    await t.elsewhere({
      items: { upsert: [note('new', 500, at, { title: '', body_markdown: '重要笔记' })] },
    });
    t.host.render().undo();
    await t.calm();
    const out = { serverHasNew: Boolean(t.card('new')), serverBody: t.card('new')?.body_markdown };
    t.host.unmount();
    assert.equal(out.serverHasNew, true);
    assert.equal(out.serverBody, '重要笔记');
    return JSON.stringify(out);
  },
);

// =====================================================================
// PROBE GROUP C: settle() edge cases (Prompt #2)
// =====================================================================

await probe('C1: reader edits again while settle() readSpace is in flight', async () => {
  const t = await setup('c1', space([note('n1', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
  await t.save();
  let releaseGet;
  t.net.holdGet = () => new Promise((r) => (releaseGet = r));
  const retry = fireTimeout();
  await settle();
  // Reader edits while settle() GET is in flight
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v2' }));
  t.net.holdGet = null;
  releaseGet();
  await retry;
  const { state: s, remainingTimers } = await t.calm();
  const out = {
    serverBody: t.card('n1').body_markdown,
    localBody: s.content.items[0].body_markdown,
    saveState: s.saveState,
    notice: s.notice,
    remainingTimers,
  };
  t.host.unmount();
  assert.equal(out.serverBody, 'v2');
  assert.equal(out.saveState, 'saved');
  assert.equal(out.notice, '');
  assert.deepEqual(out.remainingTimers, []);
  return JSON.stringify(out);
});

await probe('C2: settle() readSpace fails (network error then recovers; and 404)', async () => {
  const t = await setup('c2', space([note('n1', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
  await t.save();
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v2' }));
  // Network down during settle()
  t.net.failGet = new TypeError('Failed to fetch');
  await fireTimeout();
  assert.equal(t.host.render().saveState, 'offline');
  assert.ok(timeouts().length > 0, 'retry timer scheduled');
  // Network recovers
  t.net.failGet = null;
  const { state: s, remainingTimers } = await t.calm();
  assert.equal(t.card('n1').body_markdown, 'v2');
  assert.equal(s.saveState, 'saved');
  assert.deepEqual(remainingTimers, []);
  t.host.unmount();

  // Also check 404 during settle()
  const t2 = await setup('c2-404', space([note('n1', 0, 10)]));
  t2.net.losePatch = 1;
  t2.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
  await t2.save();
  t2.net.failGet = () => reply({ detail: '专题画布不存在' }, 404);
  await fireTimeout();
  const s2 = t2.host.render();
  const out = {
    saveState404: s2.saveState,
    saveError404: s2.saveError,
    timersAfter404: timeouts(),
  };
  t2.host.unmount();
  assert.equal(out.saveState404, 'gone'); // the page says the canvas is gone (#80 S17, S18)
  assert.deepEqual(out.timersAfter404, []);
  return JSON.stringify(out);
});

await probe(
  'C3: adopt() called while settle() readSpace is in flight (loop & state check)',
  async () => {
    const t = await setup('c3', space([note('n1', 0, 10)]));
    t.net.losePatch = 1;
    t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
    await t.save();
    const getsBefore = t.server.gets;
    let releaseGet;
    t.net.holdGet = () => new Promise((r) => (releaseGet = r));
    const retry = fireTimeout();
    await settle();
    // While settle() GET is in flight, adopt() brings in server copy with a new paper p1
    const withPaper = structuredClone(t.server.space);
    withPaper.items.push(
      note('p1', 200, 102, {
        kind: 'paper',
        ref_paper_id: 'paper-1',
        title: '',
        body_markdown: '',
        label: 'P1',
      }),
    );
    t.server.space = structuredClone(withPaper);
    t.host.render().adopt(withPaper);
    t.net.holdGet = null;
    releaseGet();
    await retry;
    const midState = t.host.render().saveState;
    const midTimers = timeouts();
    const { state: s, remainingTimers } = await t.calm(10);
    const out = {
      midState,
      midTimers,
      finalState: s.saveState,
      extraGets: t.server.gets - getsBefore,
      remainingTimers,
      itemCount: s.content.items.length,
    };
    t.host.unmount();
    assert.equal(out.finalState, 'saved');
    assert.deepEqual(out.remainingTimers, []);
    assert.equal(out.itemCount, 2);
    return JSON.stringify(out);
  },
);

await probe('C4: unmount while settle() readSpace is in flight (succeeds / fails)', async () => {
  // Subcase 1: readSpace succeeds after unmount -> leave() waits and saves v2 cleanly
  const t = await setup('c4-ok', space([note('n1', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
  await t.save();
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v2' }));
  let releaseGet;
  t.net.holdGet = () => new Promise((r) => (releaseGet = r));
  const retry = fireTimeout();
  await settle();
  t.host.unmount();
  t.net.holdGet = null;
  releaseGet();
  await retry;
  for (let i = 0; i < 6; i++) await settle();
  assert.equal(t.card('n1').body_markdown, 'v2', 'v2 saved after unmount during settle');

  // Subcase 2: readSpace fails after unmount -> unsaved preserves unanswered for next visit
  const t2 = await setup('c4-fail', space([note('n1', 0, 10)]));
  t2.net.losePatch = 1;
  t2.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
  await t2.save();
  t2.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v2' }));
  let releaseGet2;
  t2.net.holdGet = () => new Promise((r) => (releaseGet2 = r));
  t2.net.failGet = new TypeError('Failed to fetch');
  const retry2 = fireTimeout();
  await settle();
  t2.host.unmount();
  t2.net.holdGet = null;
  releaseGet2();
  await retry2;
  for (let i = 0; i < 6; i++) await settle();
  // Next visit opens after network recovers
  t2.net.failGet = null;
  const host2 = await bench.open('c4-fail');
  for (let i = 0; i < 6; i++) await settle();
  while (timeouts().length) await fireTimeout();
  const s2 = host2.now();
  const out = { serverBody: t2.card('n1').body_markdown, notice: s2.notice };
  host2.unmount();
  assert.equal(out.serverBody, 'v2');
  assert.equal(out.notice, '');
  return JSON.stringify(out);
});

await probe('C5: normal save (no dropped response) sends ZERO extra GET requests', async () => {
  const t = await setup('c5', space([note('n1', 0, 10)]));
  const getsAfterOpen = t.server.gets;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '一' }));
  await t.calm();
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '二' }));
  await t.calm();
  t.host.render().undo();
  await t.calm();
  const extraGets = t.server.gets - getsAfterOpen;
  t.host.unmount();
  assert.equal(extraGets, 0, `Expected 0 extra GETs, got ${extraGets}`);
  return `extraGets=${extraGets}, patches=${t.server.patches.length}`;
});

// =====================================================================
// PROBE GROUP D: B1's 4 manifestations comprehensive check
// =====================================================================

await probe('D-B1-M1: manifestation 1 (lost response, no edit vs edit again)', async () => {
  const t = await setup('b1-m1', space([note('n1', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v1' }));
  await t.save();
  assert.equal(t.host.render().saveState, 'offline');
  let { state: s } = await t.calm();
  assert.equal(s.notice, '');
  assert.equal(s.saveState, 'saved');
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v2' }));
  await t.save();
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'v3' }));
  ({ state: s } = await t.calm());
  assert.equal(t.card('n1').body_markdown, 'v3');
  assert.equal(s.notice, '');
  assert.equal(s.canUndo, true);
  t.host.unmount();
  return 'no false conflict, v3 kept, undo intact';
});

await probe('D-B1-M2: manifestation 2 (new note before lost response, then undo)', async () => {
  const t = await setup('b1-m2', space([note('n1', 0, 10)]));
  t.net.losePatch = 1;
  t.change((c) => canvas.addNote(c, { x: 400, y: 0 }, 'new1'));
  await t.save();
  assert.equal(t.server.space.items.length, 2);
  t.host.render().undo();
  const { state: s } = await t.calm();
  await t.refocus();
  assert.equal(t.server.space.items.length, 1);
  assert.equal(t.host.render().content.items.length, 1);
  assert.equal(s.notice, '');
  t.host.unmount();
  return 'new note deleted on server and does not come back';
});

await probe(
  'D-B1-M3: manifestation 3 (both tabs delete same frame, then move card — both with & without refocus)',
  async () => {
    // With refocus
    const t1 = await setup(
      'b1-m3a',
      space([note('n1', 0, 10, { frame_id: 'f' })], [frameRow('f', 10)]),
    );
    t1.change((c) => canvas.deleteFrame(c, 'f'));
    await t1.elsewhere({ frames: { delete: ['f'] } });
    await t1.refocus();
    await t1.calm();
    t1.change((c) => canvas.moveItem(c, 'n1', { x: 88, y: 0 }));
    const { state: s1 } = await t1.calm();
    assert.equal(t1.card('n1').x, 88);
    assert.equal(s1.notice, '');
    t1.host.unmount();

    // Without refocus (save directly)
    const t2 = await setup(
      'b1-m3b',
      space([note('n1', 0, 10, { frame_id: 'f' })], [frameRow('f', 10)]),
    );
    t2.change((c) => canvas.deleteFrame(c, 'f'));
    await t2.elsewhere({ frames: { delete: ['f'] } });
    await t2.calm();
    t2.change((c) => canvas.moveItem(c, 'n1', { x: 99, y: 0 }));
    const { state: s2 } = await t2.calm();
    assert.equal(t2.card('n1').x, 99);
    assert.equal(s2.notice, '');
    t2.host.unmount();
    return 'both with and without refocus: move persisted, notice=""';
  },
);

await probe(
  'D-B1-M4: manifestation 4 (pagehide + bfcache return, including activeElement blur first)',
  async () => {
    const t = await setup('b1-m4', space([note('n1', 0, 10)]));
    // Active input blurs on pagehide (Round 5 behavior + B1 M4)
    globalThis.document.activeElement = {
      blur: () => t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '离开前在打的字' })),
    };
    t.net.losePatch = 1; // keepalive answer not received by frozen page
    await t.pagehide();
    delete globalThis.document.activeElement;
    assert.equal(t.card('n1').body_markdown, '离开前在打的字');
    // Return from bfcache and edit immediately
    await t.back();
    t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '回来后接着写' }));
    const { state: s } = await t.calm();
    assert.equal(t.card('n1').body_markdown, '回来后接着写');
    assert.equal(s.notice, '');
    t.host.unmount();
    return 'blur->keepalive->bfcache->edit persisted, notice=""';
  },
);

// =====================================================================
// PROBE GROUP E: Real conflicts (frames, edges, items) without refocus
// =====================================================================

await probe(
  'E1: real conflicts on items/frames/edges after lost response (no refocus)',
  async () => {
    const run = async (id) => {
      const t = await setup(
        id,
        space(
          [note('n1', 0, 10), note('n2', 200, 10)],
          [frameRow('f1', 10)],
          [edgeRow('e1', 'n1', 'n2', 10)],
        ),
      );
      t.net.losePatch = 1;
      t.change((c) =>
        canvas.updateFrame(
          canvas.updateEdge(canvas.updateItem(c, 'n1', { body_markdown: 'A1' }), 'e1', {
            label: 'L1',
          }),
          'f1',
          { title: 'F1' },
        ),
      );
      await t.save();
      await t.elsewhere({
        items: { upsert: [note('n1', 0, t.card('n1').updated_at, { body_markdown: 'B-item' })] },
        frames: {
          upsert: [frameRow('f1', t.server.space.frames[0].updated_at, { title: 'B-frame' })],
        },
        edges: { delete: ['e1'] },
      });
      t.change((c) =>
        canvas.updateFrame(
          canvas.updateEdge(canvas.updateItem(c, 'n1', { body_markdown: 'A2' }), 'e1', {
            label: 'L2',
          }),
          'f1',
          { title: 'F2' },
        ),
      );
      const { state: s } = await t.calm();
      const out = {
        notice: s.notice,
        flashed: [...s.flashed].sort(),
        itemBody: s.content.items.find((i) => i.id === 'n1').body_markdown,
        frameTitle: s.content.frames.find((f) => f.id === 'f1').title,
        edgeCount: s.content.edges.length,
      };
      t.host.unmount();
      return out;
    };
    const n = await run('e1');
    assert.deepEqual(n, {
      notice: '有 2 处在别处改过，已换成那边的内容；有 1 处在别处删掉了，这里的改动没有保存',
      flashed: ['f:f1', 'i:n1'],
      itemBody: 'B-item',
      frameTitle: 'B-frame',
      edgeCount: 0,
    });
    return JSON.stringify(n);
  },
);

// =====================================================================
// PROBE GROUP F: adopt() conflict during settle()
// =====================================================================

await probe('F1: adopt() during settle() followed by conflict on revert', async () => {
  const t = await setup('f1', space([note('n1', 0, 10, { body_markdown: 'A' })]));
  t.net.losePatch = 1;
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'B' }));
  await t.save(); // server has B (t=101), unanswered=[A->B]
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: 'C' }));
  let releaseGet;
  t.net.holdGet = () => new Promise((r) => (releaseGet = r));
  const retry = fireTimeout();
  await settle();
  // adopt() called while settle() is awaiting readSpace
  const adopted = structuredClone(t.server.space);
  t.host.render().adopt(adopted); // baseRef=B(101), localRef=C(101), unanswered STILL=[A->B]!
  // Meanwhile Tab B edits B->D->B (so server has B at t=103!)
  let at = t.card('n1').updated_at;
  await t.elsewhere({ items: { upsert: [note('n1', 0, at, { body_markdown: 'D' })] } });
  at = t.card('n1').updated_at;
  await t.elsewhere({ items: { upsert: [note('n1', 0, at, { body_markdown: 'B' })] } });
  t.net.holdGet = null;
  releaseGet();
  await retry;
  // Wait for any follow-up timers
  const { state: s } = await t.calm();
  const out = {
    serverBody: t.card('n1').body_markdown,
    localBody: s.content.items[0].body_markdown,
    notice: s.notice,
  };
  t.host.unmount();
  // The reviewer asked for 'B' and a notice; #80 S32 has since settled on this one of the two.
  assert.deepEqual(out, { serverBody: 'C', localBody: 'C', notice: '' });
  return out;
});

// The reviewer's extra cases.

await probe('Extra1: a frame deleted, the answer lost, then its card moved', async () => {
  // deleteFrame lost save + move card before retry
  const t = await setup(
    'extra-frame',
    space([note('n1', 0, 10, { frame_id: 'f' })], [frameRow('f', 10)]),
  );
  t.net.losePatch = 1;
  t.change((c) => canvas.deleteFrame(c, 'f'));
  await t.save();
  t.change((c) => canvas.moveItem(c, 'n1', { x: 77, y: 0 }));
  const { state: s } = await t.calm();
  assert.equal(t.card('n1').x, 77);
  assert.equal(s.notice, '');
  t.host.unmount();
});

await probe('Extra2: a card with a line deleted, the answer lost, then undone', async () => {
  // deleteItem with edge lost save + undo
  const t = await setup(
    'extra-edge',
    space([note('n1', 0, 10), note('n2', 200, 10)], [], [edgeRow('e1', 'n1', 'n2', 10)]),
  );
  t.net.losePatch = 1;
  t.change((c) => canvas.deleteItem(c, 'n2'));
  await t.save();
  assert.equal(t.server.space.items.length, 1);
  assert.equal(t.server.space.edges.length, 1); // kept, and does not show
  t.host.render().undo();
  const { state: s } = await t.calm();
  assert.equal(t.server.space.items.length, 2);
  assert.equal(t.server.space.edges.length, 1);
  assert.equal(s.notice, '');
  t.host.unmount();
});

await probe('Extra3: put away and taken out twice', async () => {
  // double pagehide bfcache cycle
  const t = await setup('extra-2hide', space([note('n1', 0, 10)]));
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '1' }));
  t.net.losePatch = 1;
  await t.pagehide();
  await t.back();
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '2' }));
  t.net.losePatch = 1;
  // Asked about the first save, and changed since: the page would have asked the reader (#80), and
  // nothing more goes. Back, it is the same page, and the '2' is saved.
  const again = bench.loads.again;
  await t.pagehide();
  await t.back();
  assert.equal(bench.loads.again - again, 0);
  await t.calm();
  assert.equal(t.card('n1').body_markdown, '2');
  t.host.unmount();
});

await probe('Extra4: put away, back, nothing done since', async () => {
  // pagehide + bfcache + refocus WITHOUT further edit: check saveState and unanswered cleanup
  const t = await setup('extra-hide-focus-idle', space([note('n1', 0, 10)]));
  t.change((c) => canvas.updateItem(c, 'n1', { body_markdown: '1' }));
  t.net.losePatch = 1;
  await t.pagehide();
  await t.back();
  await t.refocus();
  const { state: s } = await t.calm();
  assert.equal(s.saveState, 'saved');
  t.host.unmount();
});

const failed = results.filter((r) => r.status !== 'OK').map((r) => `${r.name}: ${r.detail}`);
assert.deepEqual(failed, [], 'the probes of the sixth review of MR !47');
console.log('topic canvas saving probes passed');
