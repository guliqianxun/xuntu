// Lens frames (#55): a frame bound to axes places its cards by their values, where no two cover each
// other, crowded ones piled; a drag in it changes a card's own value or its hand-placed position,
// never what the card points at. Pure functions; the canvas page calls them.
import assert from 'node:assert/strict';

const lens = await import('../src/canvas/lens.ts');
const canvas = await import('../src/canvas/topic-canvas.ts');
const { firstView } = await import('../src/canvas/canvas-place.ts');
const { edgeRoute, previewRoute } = await import('../src/ui/canvas-board.ts');
const { fitCanvasBounds } = await import('../src/ui/canvas-geometry.ts');
const { lensOf, valueOn, layoutLens, dropCard, resizeFrame, bindFrame, LENS_CARD } = lens;
const { itemBox, moveFrame, updateFrame } = canvas;

const FIELDS = [
  { key: 'score', label: '评分', type: 'number', options: [] },
  {
    key: 'zone',
    label: '分区',
    type: 'single_select',
    options: [
      { key: 'q1', label: '一区' },
      { key: 'q2', label: '二区' },
    ],
  },
];

const frame = (id, binding, extra = {}) => ({
  id,
  title: id,
  x: 0,
  y: 0,
  width: 1200,
  height: 700,
  color: null,
  binding,
  ...extra,
});
const TIME = { base: 'axes', x: { kind: 'time', from: 1980, to: 2030 } };
const TIME_ZONES = { base: 'axes', x: { kind: 'time' }, y: { kind: 'lanes', field: 'zone' } };
const OWN_LANES = {
  base: 'axes',
  y: { kind: 'lanes' },
  lanes: [
    { id: 'l1', label: '船测' },
    { id: 'l2', label: '岸基' },
  ],
};

let n = 0;
function card(kind, extra = {}) {
  n += 1;
  const paper = kind === 'free' ? null : (extra.paper ?? 'p1');
  const values = extra.values ?? { year: 2005, fields: { zone: 'q1', score: 3 } };
  return {
    id: extra.id ?? `c${n}`,
    kind,
    ref_paper_id: paper,
    ref_object_id: kind === 'paper' || kind === 'free' ? null : `o${n}`,
    label: '',
    title: '',
    body_markdown: '',
    x: extra.x ?? 100,
    y: extra.y ?? 100,
    width: null,
    height: null,
    color: null,
    frame_id: 'frame_id' in extra ? extra.frame_id : 'f1',
    attrs: extra.attrs ?? {},
    ref: kind === 'free' ? undefined : { state: 'ok', paper_values: values },
  };
}
const content = (frames, items) => ({ title: 't', frames, items, edges: [] });
const center = (box) => ({ x: box.x + box.width / 2, y: box.y + box.height / 2 });
const at = (point, size = LENS_CARD) => ({
  x: point.x - size.width / 2,
  y: point.y - size.height / 2,
});
/** Where a card is drawn, and the frame's axes, now. */
function view(c) {
  return layoutLens(c.frames, c.items, FIELDS, new Map());
}
/** Let go of a card with its middle at `point`. */
function drop(c, id, point) {
  return dropCard(c, id, at(point, view(c).placed.get(id).drawn), view(c), FIELDS);
}
const item = (c, id) => c.items.find((i) => i.id === id);

// --- Which frames are lenses -------------------------------------------------------------------

assert.equal(lensOf(frame('f', {})), null, 'a new frame is free');
assert.equal(lensOf(frame('f', { base: 'free', x: { kind: 'time' } })), null, 'unbound: free');
assert.equal(lensOf(frame('f', { base: 'geo' })), null, 'a base this version does not know: free');
assert.equal(lensOf(frame('f', { base: 'axes', x: { kind: 'observed' } })), null, 'no known axis');
assert.deepEqual(lensOf(frame('f', TIME_ZONES)).x, { kind: 'time' });
assert.deepEqual(lensOf(frame('f', TIME)).x, { kind: 'time', from: 1980, to: 2030 });

// --- Where a card's value comes from -----------------------------------------------------------

{
  const f = frame('f1', TIME_ZONES);
  const x = lensOf(f).x;
  const y = lensOf(f).y;
  assert.deepEqual(valueOn(card('paper'), x, f, FIELDS), { value: 2005, source: 'fact' });
  assert.deepEqual(valueOn(card('highlight'), x, f, FIELDS), { value: 2005, source: 'inherited' });
  assert.deepEqual(valueOn(card('paper'), y, f, FIELDS), { value: 'q1', source: 'fact' });
  const own = card('highlight', { attrs: { slices: { time: { from: 1998, to: 1998 } } } });
  assert.deepEqual(valueOn(own, x, f, FIELDS), { value: 1998, source: 'own' });
  const sourced = card('free', {
    attrs: {
      slices: {
        time: {
          from: 1927,
          to: 1927,
          sources: [{ kind: 'highlight', paper_id: 'p1', object_id: 'h1' }],
        },
      },
    },
  });
  assert.deepEqual(valueOn(sourced, x, f, FIELDS), { value: 1927, source: 'sourced' });
  assert.equal(valueOn(card('free'), x, f, FIELDS).source, 'none', 'a note has no paper');
  const noYear = card('paper', { values: { year: null, fields: {} } });
  assert.equal(valueOn(noYear, x, f, FIELDS).source, 'none');
  const goneOption = card('paper', { values: { year: 2005, fields: { zone: 'q9' } } });
  const gone = valueOn(goneOption, y, f, FIELDS);
  assert.equal(gone.source, 'none');
  assert.ok(gone.why, 'an option no longer there says so');
  const f2 = frame('f1', OWN_LANES);
  const lanes = lensOf(f2).y;
  const inLane = card('free', { attrs: { slices: { 'frame:f1': { lane: 'l2' } } } });
  assert.deepEqual(valueOn(inLane, lanes, f2, FIELDS), { value: 'l2', source: 'own' });
  const laneGone = card('free', { attrs: { slices: { 'frame:f1': { lane: 'l7' } } } });
  assert.equal(valueOn(laneGone, lanes, f2, FIELDS).source, 'none');
  assert.ok(valueOn(laneGone, lanes, f2, FIELDS).why);
  // A frame's own lanes are this frame's: a value kept for another frame is not one here.
  const other = card('free', { attrs: { slices: { 'frame:f9': { lane: 'l1' } } } });
  assert.equal(valueOn(other, lanes, f2, FIELDS).source, 'none');
}

// --- Placing ------------------------------------------------------------------------------------

{
  const early = card('paper', { id: 'early', values: { year: 1990, fields: {} } });
  const late = card('paper', { id: 'late', values: { year: 2020, fields: {} } });
  const none = card('free', { id: 'none' });
  const outside = card('free', { id: 'outside', frame_id: null, x: 5000, y: 5000 });
  const c = content([frame('f1', TIME)], [early, late, none, outside]);
  const { placed, frames } = view(c);
  const layout = frames.get('f1');
  assert.ok(center(placed.get('early').drawn).x < center(placed.get('late').drawn).x, 'by year');
  assert.equal(placed.get('none').tray, true, 'no value: the tray');
  assert.equal(placed.get('outside').drawn, itemBox(outside), 'in no lens frame: where it was put');
  assert.deepEqual(
    [...placed.keys()],
    ['early', 'late', 'none', 'outside'],
    'every card, in order',
  );
  // The tray is no cell: it is below every cell, so the smallest cell has none of its cards.
  const tray = layout.tray;
  assert.ok(tray.y >= layout.plot.y + layout.plot.height, 'the tray is below the cells');
  const chip = placed.get('none').drawn;
  assert.ok(chip.y >= tray.y && chip.y + chip.height <= tray.y + tray.height + 0.01);
  assert.equal(layout.trayCount, 1);
  // Cards of a lens frame stay inside it.
  for (const id of ['early', 'late', 'none']) {
    const box = placed.get(id).drawn;
    assert.ok(box.x >= 0 && box.x + box.width <= 1200 && box.y >= 0 && box.y + box.height <= 700);
  }
}

{
  // Two cards of one cell are spread out when drawn, the same way every time, and nothing is kept.
  const a = card('paper', { id: 'a', values: { year: 2000, fields: {} } });
  const b = card('paper', { id: 'b', values: { year: 2000, fields: {} } });
  const c = content([frame('f1', TIME)], [a, b]);
  const one = view(c).placed;
  const two = view(c).placed;
  assert.notDeepEqual(one.get('a').drawn, one.get('b').drawn);
  assert.deepEqual(one.get('a').drawn, two.get('a').drawn);
  assert.deepEqual(a.attrs, {});
}

{
  // The range the reader set: a value outside it waits at the end of the axis, marked; not in the
  // tray, which is for no value.
  const f = frame('f1', { base: 'axes', x: { kind: 'time', from: 2000, to: 2010 } });
  const old = card('paper', { id: 'old', values: { year: 1950, fields: {} } });
  const { placed, frames } = view(content([f], [old]));
  assert.equal(placed.get('old').tray, false);
  assert.equal(placed.get('old').beyond, 'before');
  assert.ok(center(placed.get('old').drawn).x <= frames.get('f1').plot.x + LENS_CARD.width);
}

{
  // Lanes from a single-select field, in the field's order; a frame's own lanes, in its order.
  const c = content(
    [frame('f1', TIME_ZONES)],
    [
      card('paper', { id: 'one', values: { year: 2005, fields: { zone: 'q1' } } }),
      card('paper', { id: 'two', values: { year: 2005, fields: { zone: 'q2' } } }),
    ],
  );
  const { placed, frames } = view(c);
  assert.deepEqual(
    frames.get('f1').y.lanes.map((l) => l.label),
    ['一区', '二区'],
  );
  assert.ok(center(placed.get('one').drawn).y < center(placed.get('two').drawn).y);
}

// --- Dragging: the table of the issue, row by row ----------------------------------------------

/** The middle of the cell a value has on the frame's x axis, at the card's row. */
function onYear(c, id, year) {
  const layout = view(c).frames.get('f1');
  return { x: layout.x.toWorld(year), y: center(view(c).placed.get(id).drawn).y };
}

{
  // A paper card, its value the paper's own.
  const paper = card('paper', { id: 'paper' });
  const c = content([frame('f1', TIME)], [paper]);
  const elsewhere = drop(c, 'paper', onYear(c, 'paper', 1992));
  assert.equal(elsewhere.content, c, 'dropped in another cell: nothing changes');
  assert.match(elsewhere.note.text, /文献库/, 'and it says why, and where to change it');
  assert.equal(elsewhere.note.frameId, 'f1');
  const truth = center(view(c).placed.get('paper').drawn);
  const within = drop(c, 'paper', { x: truth.x + 6, y: truth.y });
  assert.equal(within.content, c, 'inside its own cell: nothing changes, nothing kept');
  assert.equal(within.note, undefined, 'and nothing to say');
  const tray = view(c).frames.get('f1').tray;
  const toTray = drop(c, 'paper', center(tray));
  assert.equal(toTray.content, c);
  assert.ok(toTray.note);
  const out = drop(c, 'paper', { x: 3000, y: 3000 });
  const left = item(out.content, 'paper');
  assert.equal(left.frame_id, null);
  assert.deepEqual(center(itemBox(left)), { x: 3000, y: 3000 }, 'out of the frame: where let go');
  assert.equal(left.attrs, paper.attrs, 'its values stay with it');
}

{
  // A card inside a paper, its value the paper's: a drag gives it its own.
  const hl = card('highlight', { id: 'hl' });
  const c = content([frame('f1', TIME)], [hl]);
  const moved = drop(c, 'hl', onYear(c, 'hl', 1992));
  assert.deepEqual(item(moved.content, 'hl').attrs.slices.time, { from: 1992, to: 1992 });
  assert.equal(item(moved.content, 'hl').x, hl.x, 'no hand placement');
  assert.equal(moved.note, undefined);
  const toTray = drop(c, 'hl', center(view(c).frames.get('f1').tray));
  assert.equal(toTray.content, c, 'nothing of its own to clear');
  assert.match(toTray.note.text, /所属文献/);
}

{
  // A card inside a paper with a value of its own.
  const own = card('highlight', {
    id: 'own',
    attrs: { slices: { time: { from: 1998, to: 1998 } } },
  });
  const c = content([frame('f1', TIME)], [own]);
  const moved = drop(c, 'own', onYear(c, 'own', 2015));
  assert.deepEqual(item(moved.content, 'own').attrs.slices.time, { from: 2015, to: 2015 });
  const cleared = drop(c, 'own', center(view(c).frames.get('f1').tray));
  assert.equal(item(cleared.content, 'own').attrs.slices?.time, undefined, 'cleared');
  // Back to the paper's year, not into the tray: the paper still has one.
  assert.equal(view(cleared.content).placed.get('own').tray, false);
}

{
  // A note with a value; and one without.
  const valued = card('free', {
    id: 'valued',
    attrs: { slices: { time: { from: 2001, to: 2001 } } },
  });
  const bare = card('free', { id: 'bare' });
  const c = content([frame('f1', TIME)], [valued, bare]);
  const cleared = drop(c, 'valued', center(view(c).frames.get('f1').tray));
  assert.equal(view(cleared.content).placed.get('valued').tray, true);
  const fromTray = drop(c, 'bare', onYear(c, 'valued', 1998));
  assert.deepEqual(item(fromTray.content, 'bare').attrs.slices.time, { from: 1998, to: 1998 });
}

{
  // From outside into a lens frame.
  const bare = card('free', { id: 'bare', frame_id: null, x: 3000, y: 100 });
  const valued = card('free', {
    id: 'valued',
    frame_id: null,
    x: 3000,
    y: 400,
    attrs: { slices: { time: { from: 2001, to: 2001 } } },
  });
  const c = content([frame('f1', TIME)], [bare, valued]);
  const layout = view(c).frames.get('f1');
  const spot = { x: layout.x.toWorld(1995), y: 300 };
  const landed = item(drop(c, 'bare', spot).content, 'bare');
  assert.equal(landed.frame_id, 'f1');
  assert.deepEqual(center(itemBox(landed)), spot, 'hand placement: where let go');
  assert.deepEqual(
    landed.attrs.slices.time,
    { from: 1995, to: 1995 },
    'no value: the cell let go in',
  );
  const kept = item(drop(c, 'valued', spot).content, 'valued');
  assert.deepEqual(kept.attrs.slices.time, { from: 2001, to: 2001 }, 'a value: kept, not the drop');
  const intoTray = item(drop(c, 'bare', center(layout.tray)).content, 'bare');
  assert.equal(intoTray.frame_id, 'f1');
  assert.equal(intoTray.attrs.slices, undefined, 'let go on the tray: no value');
}

{
  // Two axes, judged one by one: the paper's year goes back, its lane of its own moves.
  const p = card('paper', { id: 'p', values: { year: 2005, fields: {} } });
  const c = content(
    [frame('f1', { base: 'axes', x: TIME.x, y: { kind: 'lanes' }, lanes: OWN_LANES.lanes })],
    [p],
  );
  const layout = view(c).frames.get('f1');
  const spot = { x: layout.x.toWorld(1991), y: layout.y.toWorld('l2') };
  const done = drop(c, 'p', spot);
  const after = item(done.content, 'p');
  assert.deepEqual(after.attrs.slices, { 'frame:f1': { lane: 'l2' } });
  assert.ok(done.note, 'and the year going back is said');
}

{
  // An axis not bound is the hand's: a drag along it moves the hand placement.
  const p = card('paper', { id: 'p', values: { year: 2005, fields: {} } });
  const c = content([frame('f1', TIME)], [p]);
  const truth = center(view(c).placed.get('p').drawn);
  const done = item(drop(c, 'p', { x: truth.x, y: truth.y + 120 }).content, 'p');
  assert.equal(done.x, p.x);
  assert.equal(done.y, p.y + 120);
  assert.deepEqual(done.attrs, p.attrs, 'no value along a free direction');
}

{
  // A card drawn away from its hand placement (it made room for another) dragged straight across:
  // its hand placement along the free direction stays.
  const a = card('paper', { id: 'a', y: 100, values: { year: 2000, fields: {} } });
  const b = card('paper', { id: 'b', y: 100, values: { year: 2000, fields: {} } });
  const c = content([frame('f1', TIME)], [a, b]);
  const shown = view(c).placed;
  const moved = shown.get('b').drawn.y !== shown.get('a').drawn.y ? 'b' : 'a';
  const middle = center(shown.get(moved).drawn);
  const done = drop(c, moved, { x: middle.x + 3, y: middle.y });
  assert.equal(item(done.content, moved).y, 100, 'across only: the hand placement is not moved');
}

// --- What the self-review of !65 found (round 1) ---------------------------------------------

{
  // A drag straight down does not change the value across: not for a card drawn at the end of the
  // range (its value at or past an end), nor one whose value the axis rounds.
  const ranged = {
    base: 'axes',
    x: { kind: 'time', from: 2000, to: 2010 },
    y: { kind: 'lanes' },
    lanes: OWN_LANES.lanes,
  };
  const atEnd = card('free', {
    id: 'atEnd',
    attrs: { slices: { time: { from: 2000, to: 2000 }, 'frame:f1': { lane: 'l1' } } },
  });
  const past = card('free', {
    id: 'past',
    attrs: { slices: { time: { from: 1950, to: 1950 }, 'frame:f1': { lane: 'l1' } } },
  });
  const span = card('free', {
    id: 'span',
    attrs: { slices: { time: { from: 2003, to: 2007 }, 'frame:f1': { lane: 'l1' } } },
  });
  const c = content([frame('f1', ranged)], [atEnd, past, span]);
  const layout = view(c).frames.get('f1');
  for (const id of ['atEnd', 'past', 'span']) {
    const middle = center(view(c).placed.get(id).drawn);
    const done = item(drop(c, id, { x: middle.x, y: layout.y.toWorld('l2') }).content, id);
    assert.deepEqual(
      done.attrs.slices.time,
      item(c, id).attrs.slices.time,
      `${id}: the year stays`,
    );
    assert.deepEqual(done.attrs.slices['frame:f1'], { lane: 'l2' }, `${id}: the lane moves`);
  }
  const numbers = {
    base: 'axes',
    x: { kind: 'number', field: 'score', from: 0, to: 50 },
    y: { kind: 'lanes', field: 'zone' },
  };
  const hl = card('highlight', {
    id: 'hl',
    values: { year: 2005, fields: { score: 23.27, zone: 'q1' } },
  });
  const n = content([frame('f1', numbers)], [hl]);
  const middle = center(view(n).placed.get('hl').drawn);
  const moved = item(
    drop(n, 'hl', { x: middle.x, y: view(n).frames.get('f1').y.toWorld('q2') }).content,
    'hl',
  );
  assert.equal(moved.attrs.slices['field:score'], undefined, 'the rounded number is not written');
  assert.deepEqual(moved.attrs.slices['field:zone'], { option: 'q2' });
}

{
  // Lanes narrower than a little drag: let go in the next lane, the card is in it.
  const lanes = Array.from({ length: 50 }, (_, i) => ({ id: `l${i}`, label: `L${i}` }));
  const f = frame('f1', { base: 'axes', y: { kind: 'lanes' }, lanes }, { width: 600, height: 380 });
  const n = card('free', { id: 'n', attrs: { slices: { 'frame:f1': { lane: 'l10' } } } });
  const c = content([f], [n]);
  const middle = center(view(c).placed.get('n').drawn);
  const next = view(c).frames.get('f1').y.toWorld('l11');
  assert.ok(Math.abs(next - middle.y) < 6, 'a drag shorter than the still zone');
  const done = item(drop(c, 'n', { x: middle.x, y: next }).content, 'n');
  assert.deepEqual(done.attrs.slices['frame:f1'], { lane: 'l11' });
}

{
  // A number range the server takes, near 2^53: the axis is drawn, its ticks counted, no loop.
  const big = {
    base: 'axes',
    x: { kind: 'number', field: 'score', from: 2 ** 53 - 2, to: 2 ** 53 },
  };
  const started = performance.now();
  const { frames } = layoutLens([frame('f1', big)], [], FIELDS, new Map());
  assert.ok(performance.now() - started < 500, 'drawn at once');
  assert.ok(frames.get('f1').x.ticks.length <= 201);
  // A narrow range set by hand has ticks inside it; one of no width, and one the cards decide, too.
  for (const [from, to] of [
    [1001, 1005],
    [298, 300],
    [1.5, 1.52],
    [7, 7],
    [undefined, undefined],
  ]) {
    const x = { kind: 'number', field: 'score', from, to };
    const ticks = layoutLens([frame('f1', { base: 'axes', x })], [], FIELDS, new Map()).frames.get(
      'f1',
    ).x.ticks;
    assert.ok(ticks.length >= 1, `[${from}, ${to}]: ticks`);
    if (from !== to) assert.ok(ticks.length >= 2, `[${from}, ${to}]: more than one tick`);
  }
  // One end set alone is kept.
  const one = layoutLens(
    [frame('f1', { base: 'axes', x: { kind: 'time', from: 1950 } })],
    [card('paper', { id: 'p', values: { year: 2005, fields: {} } })],
    FIELDS,
    new Map(),
  ).frames.get('f1').x;
  assert.equal(one.lo, 1950);
  assert.ok(one.hi > 2005);
}

{
  // Dragged up past where the hand put it, a card's hand placement stays inside its frame.
  const cards = Array.from({ length: 10 }, (_, i) =>
    card('paper', { id: `q${i}`, y: 20, values: { year: 2000, fields: {} } }),
  );
  const c = content([frame('f1', TIME)], cards);
  const low = [...view(c).placed.entries()].sort((a, b) => b[1].drawn.y - a[1].drawn.y)[0][0];
  const middle = center(view(c).placed.get(low).drawn);
  const done = item(drop(c, low, { x: middle.x, y: 80 }).content, low);
  const hand = center(itemBox(done));
  assert.ok(hand.y >= 0 && hand.y <= 700, `its hand placement is in the frame (${hand.y})`);
}

{
  // A frame with room enough for two cards has them both whole (the far end of the range counts).
  const f = frame('f1', TIME, { height: 220 });
  const two = ['a', 'b'].map((id) => card('paper', { id, values: { year: 2000, fields: {} } }));
  const { placed } = layoutLens([f], two, FIELDS, new Map());
  assert.equal([...placed.values()].filter((p) => p.under).length, 0);
}

{
  // A big frame free in one direction, lanes in the other, 600 cards with values: quick enough to
  // draw while a frame is dragged.
  const f = frame(
    'f1',
    { base: 'axes', y: { kind: 'lanes' }, lanes: OWN_LANES.lanes },
    { width: 2400, height: 1800 },
  );
  const many = Array.from({ length: 600 }, (_, i) =>
    card('free', {
      id: `m${i}`,
      x: (i * 37) % 2200,
      y: (i * 53) % 1600,
      attrs: { slices: { 'frame:f1': { lane: i % 2 ? 'l1' : 'l2' } } },
    }),
  );
  const times = [];
  for (let run = 0; run < 7; run += 1) {
    const start = performance.now();
    layoutLens([f], many, FIELDS, new Map());
    times.push(performance.now() - start);
  }
  times.sort((a, b) => a - b);
  console.log(
    `layoutLens, 600 cards in a 2400 × 1800 frame of lanes: median ${times[3].toFixed(1)} ms`,
  );
  assert.ok(times[3] < 100, 'well under the 350 ms the review measured');
}

// --- The frame itself: moved, resized, unbound, bound again -------------------------------------

{
  const p = card('paper', { id: 'p' });
  const c = content([frame('f1', TIME)], [p]);
  const moved = moveFrame(c, 'f1', { x: 50, y: 70 });
  assert.deepEqual([item(moved, 'p').x, item(moved, 'p').y], [p.x + 50, p.y + 70]);
  assert.equal(item(moved, 'p').attrs, p.attrs);

  const nudged = { ...p, attrs: { slices: { 'frame:f1': { lane: 'l1' } } } };
  const bound = content([frame('f1', OWN_LANES)], [nudged]);
  const free = updateFrame(bound, 'f1', { binding: { ...OWN_LANES, base: 'free' } });
  assert.equal(item(free, 'p'), nudged, 'unbinding changes no card');
  assert.equal(lensOf(free.frames[0]), null);
  const again = updateFrame(free, 'f1', { binding: OWN_LANES });
  assert.deepEqual(
    view(again).placed.get('p'),
    view(bound).placed.get('p'),
    'bound again: the same',
  );
}

{
  // Resizing a lens frame: what it now covers comes in, by value; a member's hand placement left
  // outside is brought inside, so that unbinding never leaves a card out of its frame.
  const member = card('paper', { id: 'member', x: 1000, y: 500 });
  const near = card('paper', { id: 'near', frame_id: null, x: 1300, y: 200 });
  const c = content([frame('f1', TIME)], [member, near]);
  const bigger = resizeFrame(c, 'f1', { width: 1700, height: 700 });
  assert.equal(item(bigger, 'near').frame_id, 'f1');
  assert.equal(item(bigger, 'near').x, near.x, 'it comes in where it is');
  const smaller = resizeFrame(c, 'f1', { width: 600, height: 400 });
  const kept = item(smaller, 'member');
  assert.equal(kept.frame_id, 'f1', 'still a member');
  const middle = center(itemBox(kept));
  assert.ok(middle.x <= 600 && middle.y <= 400, 'its hand placement is inside the frame');
  // A free frame resized: as before (#81).
  const freeC = content([frame('f1', {})], [member]);
  assert.equal(
    item(resizeFrame(freeC, 'f1', { width: 600, height: 400 }), 'member').frame_id,
    null,
  );
}

// --- Room: no two cards drawn whole cover each other; where it is crowded, a pile ------------

const overlap = (a, b) =>
  a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
/** The cards drawn whole: none of them covers another. */
function noneCovered(placedMap, label) {
  const whole = [...placedMap.values()].filter((p) => p.visible && !p.under);
  for (let i = 0; i < whole.length; i += 1)
    for (let j = i + 1; j < whole.length; j += 1)
      assert.ok(!overlap(whole[i].drawn, whole[j].drawn), `${label}: two cards cover each other`);
}

{
  // Only one axis bound, cards close in time: rows, as near as there is room to where the hand put
  // each; a frame of lanes, a frame of its own lanes, the tray open.
  const dense = (frameId, binding, count, extra = () => ({})) => {
    const cards = Array.from({ length: count }, (_, i) =>
      card('paper', {
        id: `${frameId}-${i}`,
        frame_id: frameId,
        y: 60 + ((i * 53) % 480),
        values: { year: 1990 + ((i * 7) % 25), fields: { zone: i % 3 ? 'q1' : 'q2' } },
        ...extra(i),
      }),
    );
    return { frame: frame(frameId, binding, { width: 1600, height: 800 }), cards };
  };
  const time = dense('t', { base: 'axes', x: { kind: 'time' } }, 60);
  // Two lanes share the height: fewer cards, the same crowding per lane.
  const tier = dense('z', TIME_ZONES, 36);
  const own = dense('o', { ...OWN_LANES, x: { kind: 'time' } }, 9, (i) => ({
    attrs: { slices: { 'frame:o': { lane: i % 2 ? 'l1' : 'l2' } } },
  }));
  for (const { frame: f, cards } of [time, tier, own]) {
    const { placed } = layoutLens([f], cards, FIELDS, new Map());
    noneCovered(placed, f.id);
    assert.equal([...placed.values()].filter((p) => p.under).length, 0, `${f.id}: room for all`);
  }
  const open = layoutLens(
    [time.frame],
    time.cards,
    FIELDS,
    new Map([['t', { open: true, scroll: 0 }]]),
  );
  noneCovered(open.placed, 'tray open');
  const trayTop = open.frames.get('t').tray.y;
  for (const p of open.placed.values())
    if (!p.tray) assert.ok(p.drawn.y + p.drawn.height <= trayTop, 'above the open tray');
  // The hand's direction is followed where there is room: a lone card stays at its height.
  const lone = card('paper', { id: 'lone', frame_id: 't', y: 300 });
  const alone = layoutLens([time.frame], [lone], FIELDS, new Map()).placed.get('lone');
  assert.equal(center(alone.drawn).y, center(itemBox(lone)).y);
}

{
  // No room: a pile under the card where it wanted to be, its top whole, the rest an edge each.
  const f = frame('f1', TIME, { width: 420, height: 260 });
  const cards = Array.from({ length: 40 }, (_, i) =>
    card('paper', { id: `p${i}`, values: { year: 2000, fields: {} } }),
  );
  const { placed } = layoutLens([f], cards, FIELDS, new Map());
  noneCovered(placed, 'small frame');
  const under = [...placed.values()].filter((p) => p.under);
  assert.ok(under.length > 0, 'some go under');
  const tops = [...placed.values()].filter((p) => p.pile > 0);
  assert.equal(
    tops.reduce((sum, p) => sum + p.pile, 0),
    under.length,
    'each top counts the cards under it',
  );
  for (const p of under) {
    const top = tops.find((t) => overlap(t.drawn, p.drawn));
    assert.ok(top, 'under a top');
    const dx = p.drawn.x - top.drawn.x;
    const dy = p.drawn.y - top.drawn.y;
    assert.ok(dx > 0 && dx <= 6 && dy > 0 && dy <= 6, 'only an edge shows');
  }
  // A bigger frame has room for them all.
  const big = layoutLens([{ ...f, width: 2400, height: 2600 }], cards, FIELDS, new Map());
  assert.equal([...big.placed.values()].filter((p) => p.under).length, 0);
}

// --- Saving: a drag in a lens frame is one card's row, through the saving layer -------------------

{
  const { topicKind, toRegions } = await import('../src/canvas/topic-saving.ts');
  const hl = card('highlight', { id: 'hl', updated_at: 5 });
  const other = card('free', { id: 'other' });
  const c = content([frame('f1', TIME)], [hl, other]);
  const moved = drop(c, 'hl', onYear(c, 'hl', 1992)).content;
  const sent = topicKind.request(toRegions(c), toRegions(moved));
  assert.deepEqual(Object.keys(sent.body), ['items']);
  assert.equal(sent.body.items.upsert.length, 1, 'only the card that was moved');
  assert.deepEqual(sent.body.items.upsert[0].attrs, { slices: { time: { from: 1992, to: 1992 } } });
  assert.equal('ref' in sent.body.items.upsert[0], false, 'what the server reads is not sent');
  const bound = bindFrame(c, 'f1', (b) => ({ ...b, base: 'free' }));
  const unbound = topicKind.request(toRegions(c), toRegions(bound));
  assert.deepEqual(Object.keys(unbound.body), ['frames'], 'unbinding is the frame row alone');
}

// --- A line between two cards that are drawn the other way round than they are stored ------------

{
  const early = card('paper', { id: 'early', x: 900, values: { year: 1990, fields: {} } });
  const late = card('paper', { id: 'late', x: 100, values: { year: 2020, fields: {} } });
  const c = content([frame('f1', TIME)], [early, late]);
  const now = view(c);
  const from = now.placed.get('early');
  const to = now.placed.get('late');
  assert.ok(from.stored.x > to.stored.x && from.drawn.x < to.drawn.x, 'the other way round');
  const line = { id: 'e1', from: 'early', to: 'late', fromSide: 'right' };
  const [edge] = lens.connectCards(c, now, line).edges;
  assert.equal(
    edgeRoute(from.drawn, to.drawn, edge.from_side, edge.to_side).path,
    previewRoute(from.drawn, 'right', to.drawn, center(to.drawn)),
    'the line kept is the one shown while it was drawn',
  );
  assert.equal(edge.to_side, 'left', 'it ends on the side it comes from');

  // Folded away in the tray, a card's lines end at 「还有 M 张」: the side goes by that too.
  const away = Array.from({ length: 12 }, (_, i) => card('free', { id: `away${i}` }));
  const folded = content(c.frames, [early, ...away]);
  const tray = view(folded);
  const hidden = away
    .map(({ id }) => id)
    .find((id) => !tray.placed.get(id).visible && tray.placed.get(id).drawn.x < 200);
  const button = lens.lineEnd(tray, hidden);
  const [kept] = lens.connectCards(folded, tray, { ...line, to: hidden }).edges;
  assert.equal(
    edgeRoute(from.drawn, button, kept.from_side, kept.to_side).path,
    previewRoute(from.drawn, 'right', button, center(button)),
  );
}

// --- What a canvas opens on, with no viewport kept ------------------------------------------------

{
  // Let go near the frame's right side: kept half outside it, drawn inside, at its year.
  const old = card('paper', { id: 'old', x: 1000, values: { year: 1985, fields: {} } });
  const c = content([frame('f1', TIME)], [old]);
  const { stored, drawn } = view(c).placed.get('old');
  assert.ok(stored.x + stored.width > 1200 && drawn.x + drawn.width <= 1200);
  assert.deepEqual(
    firstView(c.frames, view(c).placed.values(), false, 900, 600),
    fitCanvasBounds([...c.frames, drawn], 900, 600),
    'it goes by where the cards are drawn, as 「适应全部」 does',
  );

  // Cards folded away in the tray of a narrow frame would stick out of it: they are not in view.
  const away = Array.from({ length: 5 }, (_, i) => card('free', { id: `out${i}` }));
  const narrow = content([frame('f1', TIME, { width: 180 })], away);
  const { placed } = view(narrow);
  assert.ok([...placed.values()].every((p) => !p.visible && p.drawn.x + p.drawn.width > 180));
  assert.deepEqual(
    firstView(narrow.frames, placed.values(), false, 900, 600),
    fitCanvasBounds(narrow.frames, 900, 600),
  );
}

// --- The tray, with many cards -----------------------------------------------------------------

{
  const many = Array.from({ length: 210 }, (_, i) => card('free', { id: `t${i}` }));
  const valued = Array.from({ length: 20 }, (_, i) =>
    card('paper', { id: `v${i}`, values: { year: 1990 + i, fields: {} } }),
  );
  const c = content([frame('f1', TIME)], [...many, ...valued]);
  const folded = view(c);
  const layout = folded.frames.get('f1');
  assert.equal(layout.trayCount, 210);
  const drawn = many.filter((m) => folded.placed.get(m.id)?.visible).length;
  assert.ok(drawn > 0 && drawn < 210);
  assert.equal(layout.trayHidden, 210 - drawn, '「还有 M 张」');
  // Opened: every one can be scrolled to, and only the ones scrolled to are drawn.
  const seen = new Set();
  for (let scroll = 0; scroll <= 400; scroll += 1) {
    const open = layoutLens(c.frames, c.items, FIELDS, new Map([['f1', { open: true, scroll }]]));
    for (const m of many) if (open.placed.get(m.id)?.visible) seen.add(m.id);
    if (open.frames.get('f1').trayEnd) break;
  }
  assert.equal(seen.size, 210, 'every card in the tray can be reached');
}

// --- A thousand cards ---------------------------------------------------------------------------

{
  const frames = [frame('f1', TIME_ZONES), frame('f2', OWN_LANES, { x: 1400 })];
  const items = Array.from({ length: 1000 }, (_, i) =>
    card(i % 3 ? 'highlight' : 'paper', {
      id: `k${i}`,
      frame_id: i < 600 ? (i % 2 ? 'f1' : 'f2') : null,
      values: { year: 1950 + (i % 70), fields: { zone: i % 2 ? 'q1' : 'q2' } },
      attrs: i % 5 ? {} : { slices: { 'frame:f2': { lane: 'l1' } } },
    }),
  );
  const times = [];
  for (let run = 0; run < 50; run += 1) {
    const start = performance.now();
    layoutLens(frames, items, FIELDS, new Map());
    times.push(performance.now() - start);
  }
  times.sort((a, b) => a - b);
  console.log(`layoutLens, 1000 cards: median ${times[25].toFixed(2)} ms`);
}

console.log('topic lens: all assertions passed');
