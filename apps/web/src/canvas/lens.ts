/**
 * Lens frames (#55): a frame bound to axes draws its cards by their values. The rule the rest
 * follows: a frame is a projection. It decides where a card is drawn, not what the card points at
 * nor where the reader put it by hand. So a card has two things of its own, and a drag in a lens
 * frame changes one of them:
 *
 *   - where the hand put it: `x / y`, as in a free frame;
 *   - its own values: `attrs.slices`, {axis: value} (the owner's choice of 2026-12-23: in the card's
 *     row, no table of their own).
 *
 * A value a card points at, the paper's year or field (`ref.paper_values`) on a paper card, or a
 * value with a source, is a fact: a drag cannot move it to another cell. Anything else a drag
 * changes is the card's own value. Nothing here writes to the library. Where a card is drawn is
 * worked out each time, so that cards do not cover each other (`pack`); nothing of it is kept.
 */
import type { TopicFrame, TopicItem } from '../app/topic-spaces.ts';
import { bestPortSides, type TransientPatch } from '../ui/canvas-board.ts';
import type { CanvasBox, CanvasPoint, CanvasPortSide } from '../ui/canvas-geometry.ts';
import {
  connect,
  frameUnder,
  itemBox,
  moveItem,
  resizeFrame as resizeFreeFrame,
} from './topic-canvas.ts';
import type { TopicContent } from './topic-canvas.ts';

export type Lane = { id: string; label: string };
export type AxisSpec =
  | { kind: 'time'; from?: number; to?: number }
  | { kind: 'number'; field: string; from?: number; to?: number }
  | { kind: 'lanes'; field?: string };
export type Lens = { x: AxisSpec | null; y: AxisSpec | null; lanes: Lane[] };
/** A custom field an axis can be bound to: a number, or one of the options of a single select. */
export type AxisField = {
  key: string;
  label: string;
  type: 'number' | 'single_select';
  options: { key: string; label: string }[];
};
export type Source = 'fact' | 'sourced' | 'inherited' | 'own' | 'none';
export type OnAxis = { value: number | string | null; source: Source; why?: string };
type Dir = 'x' | 'y';
const DIRS: Dir[] = ['x', 'y'];

/** How a card is drawn inside a lens frame, and a card of its tray. */
export const LENS_CARD = { width: 168, height: 48 };
export const CHIP = { width: 150, height: 28 };
/** A frame's own lanes, at most; the server holds the same (`topic_spaces.MAX_LANES`). */
export const MAX_LANES = 50;
const HEAD = 36;
const PAD = 8;
const X_LABELS = 24;
const Y_LABELS = 104;
const TRAY = 44;
const TRAY_LABEL = 104;
const GAP = 6;
const ROW_GAP = 4;
const MAX_TICKS = 200;
/** The order cards wait in the tray: papers first, then what is inside them, notes last. */
const KIND_ORDER = ['paper', 'claim', 'highlight', 'anchor', 'material', 'problem', 'note', 'free'];

const record = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
const finite = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value);
const whole = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && Math.abs(value) <= 100_000;

function axisOf(raw: unknown): AxisSpec | null {
  const axis = record(raw);
  if (!axis) return null;
  const ends = (fits: (v: unknown) => v is number) => ({
    ...(fits(axis.from) ? { from: axis.from } : {}),
    ...(fits(axis.to) ? { to: axis.to } : {}),
  });
  if (axis.kind === 'time') return { kind: 'time', ...ends(whole) };
  if (axis.kind === 'number' && typeof axis.field === 'string')
    return { kind: 'number', field: axis.field, ...ends(finite) };
  if (axis.kind === 'lanes')
    return typeof axis.field === 'string'
      ? { kind: 'lanes', field: axis.field }
      : { kind: 'lanes' };
  return null;
}

/** The frame's axes, or null for a free frame: one not bound, or bound to nothing this version
 *  knows (a later version's map or backdrop shows as a free frame here). */
export function lensOf(frame: TopicFrame): Lens | null {
  const binding = record(frame.binding);
  if (!binding || binding.base !== 'axes') return null;
  const x = axisOf(binding.x);
  const y = axisOf(binding.y);
  if (!x && !y) return null;
  return { x, y, lanes: lanesOfBinding(binding) };
}

/** The frame's own lanes, as kept: they stay while the frame is free, for when it is bound again. */
export function lanesOfBinding(binding: Record<string, unknown>): Lane[] {
  const lanes = Array.isArray(binding.lanes) ? binding.lanes : [];
  return lanes.flatMap((lane) => {
    const l = record(lane);
    return l && typeof l.id === 'string' && typeof l.label === 'string'
      ? [{ id: l.id, label: l.label }]
      : [];
  });
}

/** Where on a card its value for this axis is kept. */
export function dimOf(axis: AxisSpec, frameId: string): string {
  if (axis.kind === 'time') return 'time';
  if (axis.kind === 'number' || axis.field) return `field:${axis.field}`;
  return `frame:${frameId}`;
}

/** The lanes of a lanes axis: the field's options in its order, or the frame's own. */
export function lanesOf(axis: AxisSpec, lens: Lens, fields: readonly AxisField[]): Lane[] {
  if (axis.kind !== 'lanes') return [];
  if (!axis.field) return lens.lanes;
  const field = fields.find((f) => f.key === axis.field && f.type === 'single_select');
  return field ? field.options.map((o) => ({ id: o.key, label: o.label })) : [];
}

export function fieldLabel(axis: AxisSpec, fields: readonly AxisField[]): string | null {
  if (axis.kind === 'time') return null;
  return fields.find((f) => f.key === axis.field)?.label ?? null;
}

const slicesOf = (item: TopicItem) => record(record(item.attrs)?.slices) ?? {};

function paperValues(item: TopicItem) {
  const ref = item.ref;
  if (!ref || ref.state === 'missing_paper') return null;
  return 'paper_values' in ref ? (ref.paper_values ?? null) : null;
}

/** A card's value on one axis of a frame, and where it comes from. */
export function valueOn(
  item: TopicItem,
  axis: AxisSpec,
  frame: TopicFrame,
  fields: readonly AxisField[],
): OnAxis {
  const lens = lensOf(frame) ?? {
    x: null,
    y: null,
    lanes: lanesOfBinding(record(frame.binding) ?? {}),
  };
  const lanes =
    axis.kind === 'lanes' ? new Set(lanesOf(axis, lens, fields).map((l) => l.id)) : null;
  const own = record(slicesOf(item)[dimOf(axis, frame.id)]);
  if (own) {
    const sourced = Array.isArray(own.sources) && own.sources.length > 0;
    const source: Source = sourced ? 'sourced' : 'own';
    if (axis.kind === 'time' && whole(own.from)) return { value: own.from, source };
    if (axis.kind === 'number' && finite(own.number)) return { value: own.number, source };
    const key = axis.kind === 'lanes' ? (axis.field ? own.option : own.lane) : undefined;
    if (axis.kind === 'lanes' && typeof key === 'string') {
      if (lanes?.has(key)) return { value: key, source };
      return { value: null, source: 'none', why: axis.field ? '这个选项已删除' : '这一栏已删除' };
    }
  }
  const paper = axis.kind === 'lanes' && !axis.field ? null : paperValues(item);
  if (paper) {
    const source: Source = item.kind === 'paper' ? 'fact' : 'inherited';
    if (axis.kind === 'time') {
      if (whole(paper.year)) return { value: paper.year, source };
    } else {
      const value = paper.fields?.[axis.field ?? ''];
      if (axis.kind === 'number' && finite(value)) return { value, source };
      if (axis.kind === 'lanes' && typeof value === 'string') {
        if (lanes?.has(value)) return { value, source };
        return { value: null, source: 'none', why: '文献的这个选项已删除' };
      }
    }
  }
  return { value: null, source: 'none' };
}

// --- Axes ---------------------------------------------------------------------------------------

export type ContinuousAxis = {
  kind: 'continuous';
  dir: Dir;
  lo: number;
  hi: number;
  step: number;
  ticks: number[];
  time: boolean;
  toWorld: (value: number) => number;
  fromWorld: (at: number) => number;
  cell: (value: number) => number;
};
export type LanesAxis = {
  kind: 'lanes';
  dir: Dir;
  lanes: Lane[];
  /** Where each lane starts and ends along the axis. */
  bands: [number, number][];
  toWorld: (lane: string) => number;
  fromWorld: (at: number) => string | null;
  cell: (lane: string) => number;
};
export type AxisLayout = ContinuousAxis | LanesAxis;

function niceStep(raw: number, time: boolean): number {
  const power = 10 ** Math.floor(Math.log10(raw));
  const m = raw / power;
  const step = (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * power;
  return time ? Math.max(1, Math.round(step)) : step;
}

const rounded = (value: number, unit: number) => {
  const digits = Math.max(0, Math.min(12, -Math.floor(Math.log10(unit))));
  return Number((Math.round(value / unit) * unit).toFixed(digits));
};

function continuousAxis(
  axis: Extract<AxisSpec, { kind: 'time' | 'number' }>,
  dir: Dir,
  plot: CanvasBox,
  values: number[],
): ContinuousAxis {
  const time = axis.kind === 'time';
  const length = dir === 'x' ? plot.width : plot.height;
  const target = Math.max(2, Math.floor(length / 84));
  // The ends the reader set; an end not set follows the cards (one set alone is kept too).
  const min = values.length ? Math.min(...values) : time ? 2000 : 0;
  const max = values.length ? Math.max(...values) : time ? 2030 : 10;
  const lowSet = axis.from !== undefined;
  const highSet = axis.to !== undefined;
  let low = axis.from ?? min;
  let high = axis.to ?? max;
  if (high < low) {
    if (lowSet && !highSet) high = low;
    else if (highSet && !lowSet) low = high;
  }
  let step = niceStep(
    (high > low ? high - low : time ? 1 : Math.abs(high) / 10 || 1) / target,
    time,
  );
  // Widened by a cell at an end the cards decide, so the first and the last are not on the edge.
  const lo = lowSet ? low : Math.floor(low / step) * step - step;
  let hi = highSet ? high : Math.ceil(high / step) * step + step;
  if (!(hi > lo)) hi = lo + step;
  // Past 2^52 a small step adds nothing: steps are made as large as the numbers can tell apart.
  while (lo + step === lo || hi - step === hi) step *= 2;
  while ((hi - lo) / step > MAX_TICKS) step *= 2;
  const ticks: number[] = [];
  const first = Math.ceil(lo / step);
  const count = Math.min(MAX_TICKS, Math.floor(hi / step) - first);
  for (let i = 0; i <= count; i += 1) ticks.push(rounded((first + i) * step, step / 100));
  const span = hi - lo;
  const start = dir === 'x' ? plot.x : plot.y;
  const toWorld = (value: number) =>
    dir === 'x'
      ? start + ((value - lo) / span) * length
      : start + length - ((value - lo) / span) * length;
  const unit = time ? 1 : step / 10;
  const fromWorld = (at: number) => {
    const share = dir === 'x' ? (at - start) / length : (start + length - at) / length;
    return rounded(Math.min(hi, Math.max(lo, lo + share * span)), unit);
  };
  const cell = (value: number) => Math.floor((Math.min(hi, Math.max(lo, value)) - lo) / step);
  return { kind: 'continuous', dir, lo, hi, step, ticks, time, toWorld, fromWorld, cell };
}

function lanesAxis(dir: Dir, plot: CanvasBox, lanes: Lane[]): LanesAxis {
  const start = dir === 'x' ? plot.x : plot.y;
  const length = dir === 'x' ? plot.width : plot.height;
  const size = length / Math.max(1, lanes.length);
  const bands = lanes.map((_, i) => [start + i * size, start + (i + 1) * size] as [number, number]);
  const index = new Map(lanes.map((lane, i) => [lane.id, i]));
  return {
    kind: 'lanes',
    dir,
    lanes,
    bands,
    toWorld: (lane) => start + ((index.get(lane) ?? 0) + 0.5) * size,
    fromWorld: (at) =>
      lanes.length
        ? lanes[Math.min(lanes.length - 1, Math.max(0, Math.floor((at - start) / size)))].id
        : null,
    cell: (lane) => index.get(lane) ?? -1,
  };
}

// --- Placing ------------------------------------------------------------------------------------

export type TrayView = { open: boolean; scroll: number };
/**
 * A card with both its places (#94): where the hand put it, which is what is kept, and where it is
 * drawn. They differ in a lens frame. What the reader points at, draws a line to or brings into
 * view goes by `drawn`, which itself is never kept: `dropCard` works out what a drag keeps, from
 * where the card was let go and where it was kept before.
 */
export type PlacedCard = {
  item: TopicItem;
  stored: CanvasBox;
  drawn: CanvasBox;
  /** The lens frame that draws it by its values; null: it is drawn where the hand put it. */
  frameId: string | null;
  /** In the frame's tray: no value on one of its axes. */
  tray: boolean;
  /** Drawn: a card of a folded tray may be among the 「还有 M 张」. */
  visible: boolean;
  /** Drawn under another card that has no room of its own: only its edge shows. */
  under: boolean;
  /** On top of a pile: how many cards are under it. */
  pile: number;
  /** A card with a paper that keeps a value of its own here, not its paper's: marked 「自记」. */
  own: boolean;
  /** A value outside the range the reader set: drawn at that end of the axis. */
  beyond?: 'before' | 'after';
  /** Why a card is in the tray although it had a value. */
  why?: string;
};
export type FrameLayout = {
  frame: TopicFrame;
  lens: Lens;
  plot: CanvasBox;
  tray: CanvasBox;
  open: boolean;
  trayCount: number;
  trayHidden: number;
  /** The tray's last row is in sight. */
  trayEnd: boolean;
  x: AxisLayout | null;
  y: AxisLayout | null;
  /** Where the 「还有 M 张」 / 「收起」 button sits. */
  more: CanvasBox | null;
};
/** Every card, in the order of the canvas's rows, and the layout of every lens frame. */
export type LensView = { placed: Map<string, PlacedCard>; frames: Map<string, FrameLayout> };

const handPlaced = new WeakMap<TopicItem, PlacedCard>();

/** A card of a free frame or of none. A row keeps this object as it keeps its box (`itemBox`), so
 *  a card that did not change is not drawn again. */
function asPut(item: TopicItem): PlacedCard {
  let card = handPlaced.get(item);
  if (!card) {
    const box = itemBox(item);
    card = {
      item,
      stored: box,
      drawn: box,
      frameId: null,
      tray: false,
      visible: true,
      under: false,
      pile: 0,
      own: false,
    };
    handPlaced.set(item, card);
  }
  return card;
}

const middleOf = (box: CanvasBox): CanvasPoint => ({
  x: box.x + box.width / 2,
  y: box.y + box.height / 2,
});
const inBox = (p: CanvasPoint, b: CanvasBox) =>
  p.x >= b.x && p.x <= b.x + b.width && p.y >= b.y && p.y <= b.y + b.height;
const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));

function areas(frame: TopicFrame, lens: Lens, open: boolean) {
  const left = frame.x + PAD + (lens.y ? Y_LABELS : 0);
  const top = frame.y + HEAD;
  const right = frame.x + frame.width - PAD;
  const bottom = frame.y + frame.height - PAD - TRAY - PAD - (lens.x ? X_LABELS : 0);
  const plot = {
    x: left,
    y: top,
    width: Math.max(40, right - left),
    height: Math.max(40, bottom - top),
  };
  const trayTop = open
    ? frame.y + HEAD + (frame.height - HEAD) / 2
    : frame.y + frame.height - PAD - TRAY;
  const tray = {
    x: frame.x + PAD,
    y: trayTop,
    width: Math.max(CHIP.width, frame.width - 2 * PAD),
    height: Math.max(TRAY, frame.y + frame.height - PAD - trayTop),
  };
  return { plot, tray };
}

/**
 * Where every card is drawn: by its values in a lens frame, where the hand put it anywhere else.
 * What is computed here is drawing only: the spreading out of cards of one cell, the tray's order
 * and its folding are never kept.
 */
export function layoutLens(
  frames: readonly TopicFrame[],
  items: readonly TopicItem[],
  fields: readonly AxisField[],
  trays: ReadonlyMap<string, TrayView>,
): LensView {
  const placed = new Map<string, PlacedCard>();
  const layouts = new Map<string, FrameLayout>();
  const members = new Map<string, TopicItem[]>();
  for (const item of items) {
    if (!item.frame_id) continue;
    const list = members.get(item.frame_id);
    if (list) list.push(item);
    else members.set(item.frame_id, [item]);
  }
  for (const frame of frames) {
    const lens = lensOf(frame);
    if (!lens) continue;
    const tv = trays.get(frame.id);
    const open = tv?.open ?? false;
    const { plot, tray } = areas(frame, lens, open);
    const cards = members.get(frame.id) ?? [];
    const values = new Map<string, Record<Dir, OnAxis | null>>();
    for (const card of cards) {
      values.set(card.id, {
        x: lens.x && valueOn(card, lens.x, frame, fields),
        y: lens.y && valueOn(card, lens.y, frame, fields),
      });
    }
    const axes: Record<Dir, AxisLayout | null> = { x: null, y: null };
    for (const dir of DIRS) {
      const axis = lens[dir];
      if (!axis) continue;
      if (axis.kind === 'lanes') axes[dir] = lanesAxis(dir, plot, lanesOf(axis, lens, fields));
      else {
        const found = cards.flatMap((card) => {
          const v = values.get(card.id)?.[dir]?.value;
          return typeof v === 'number' ? [v] : [];
        });
        axes[dir] = continuousAxis(axis, dir, plot, found);
      }
    }

    const waiting: TopicItem[] = [];
    const wanted: Wanted[] = [];
    // Where a card's middle may go: the plot, above the tray (an open tray covers what it covers).
    const bottom = Math.min(plot.y + plot.height, tray.y - PAD);
    const bounds: Record<Dir, [number, number]> = {
      x: span(plot.x + LENS_CARD.width / 2, plot.x + plot.width - LENS_CARD.width / 2),
      y: span(plot.y + LENS_CARD.height / 2, bottom - LENS_CARD.height / 2),
    };
    cards.forEach((card, index) => {
      const v = values.get(card.id)!;
      if (DIRS.some((dir) => lens[dir] && v[dir]?.source === 'none')) {
        waiting.push(card);
        return;
      }
      const hand = middleOf(itemBox(card));
      const range = {} as Record<Dir, [number, number]>;
      const desired = { ...hand };
      let beyond: 'before' | 'after' | undefined;
      for (const dir of DIRS) {
        const axis = axes[dir];
        const value = v[dir]?.value;
        const [lo, hi] = bounds[dir];
        if (axis?.kind === 'continuous' && typeof value === 'number') {
          if (value < axis.lo) beyond = dir === 'x' ? 'before' : 'after';
          if (value > axis.hi) beyond = dir === 'x' ? 'after' : 'before';
          const at = clamp(axis.toWorld(Math.min(axis.hi, Math.max(axis.lo, value))), lo, hi);
          range[dir] = [at, at];
          desired[dir] = at;
        } else if (axis?.kind === 'lanes' && typeof value === 'string') {
          const [a, b] = axis.bands[axis.cell(value)] ?? [lo, hi];
          const half = dir === 'x' ? LENS_CARD.width / 2 : LENS_CARD.height / 2;
          range[dir] = span(clamp(a + half, lo, hi), clamp(b - half, lo, hi));
          desired[dir] = range[dir][0]; // a lane fills from its start
        } else {
          // Along an axis not bound the hand decides, inside the frame.
          range[dir] = [lo, hi];
          desired[dir] = clamp(hand[dir], lo, hi);
        }
      }
      // 「自记」 only where the paper could have given a value: a frame's own lanes are all own.
      const own =
        card.kind !== 'free' &&
        DIRS.some((dir) => {
          const axis = lens[dir];
          return axis && !(axis.kind === 'lanes' && !axis.field) && v[dir]?.source === 'own';
        });
      wanted.push({ item: card, index, range, desired, own, beyond });
    });
    const spots = pack(wanted);
    for (const { item } of wanted) {
      const { box: drawn, ...spot } = spots.get(item.id)!;
      const stored = itemBox(item);
      const how = { ...spot, frameId: frame.id, tray: false, visible: true };
      placed.set(item.id, { item, stored, drawn, ...how });
    }

    // The tray: in a fixed order, one row folded; opened, as many rows as fit, scrolled.
    const order = (item: TopicItem) => KIND_ORDER.indexOf(item.kind);
    waiting.sort((a, b) => order(a) - order(b));
    const rowsLeft = tray.x + TRAY_LABEL;
    const perRow = Math.max(
      1,
      Math.floor((tray.x + tray.width - rowsLeft - PAD + GAP) / (CHIP.width + GAP)),
    );
    const rowsInSight = open
      ? Math.max(1, Math.floor((tray.height - 2 * ROW_GAP) / (CHIP.height + ROW_GAP)))
      : 1;
    const rows = Math.ceil(waiting.length / perRow);
    const first = open ? Math.max(0, Math.min(Math.floor(tv?.scroll ?? 0), rows - rowsInSight)) : 0;
    const folded = !open && waiting.length > perRow;
    const shown = folded ? perRow - 1 : waiting.length;
    let hidden = 0;
    waiting.forEach((card, i) => {
      const row = Math.floor(i / perRow);
      const column = i % perRow;
      const inSight = i < shown && row >= first && row < first + rowsInSight;
      if (!inSight) hidden += 1;
      const drawn = {
        x: rowsLeft + column * (CHIP.width + GAP),
        y: tray.y + ROW_GAP + (Math.max(0, row - first) % rowsInSight) * (CHIP.height + ROW_GAP),
        ...CHIP,
      };
      const v = values.get(card.id)!;
      const why = DIRS.map((dir) => v[dir]?.why).find(Boolean);
      placed.set(card.id, {
        item: card,
        stored: itemBox(card),
        drawn,
        frameId: frame.id,
        tray: true,
        visible: inSight,
        under: false,
        pile: 0,
        own: false,
        ...(why ? { why } : {}),
      });
    });
    const moreAt = folded
      ? { x: rowsLeft + (perRow - 1) * (CHIP.width + GAP), y: tray.y + ROW_GAP, ...CHIP }
      : open
        ? {
            x: tray.x + PAD,
            y: tray.y + tray.height - CHIP.height - ROW_GAP,
            width: TRAY_LABEL - 2 * PAD,
            height: CHIP.height,
          }
        : null;
    layouts.set(frame.id, {
      frame,
      lens,
      plot,
      tray,
      open,
      trayCount: waiting.length,
      trayHidden: folded ? waiting.length - shown : open ? hidden : 0,
      trayEnd: first + rowsInSight >= rows,
      x: axes.x,
      y: axes.y,
      more: moreAt,
    });
  }
  return {
    placed: new Map(items.map((item) => [item.id, placed.get(item.id) ?? asPut(item)])),
    frames: layouts,
  };
}

/** One card where it is drawn while the board drags or resizes it; the others stay as they are. */
export function withDragged(view: LensView, { id: key, ...box }: TransientPatch): LensView {
  const id = key.slice(2);
  const card = view.placed.get(id);
  if (!card) return view;
  const dragged = { ...card, drawn: { ...card.drawn, ...box } };
  return { ...view, placed: new Map(view.placed).set(id, dragged) };
}

/** Where a card's lines end: on it, or, folded away in its tray, at the tray's button or the tray. */
export function lineEnd(view: LensView, id: string): CanvasBox | undefined {
  const card = view.placed.get(id);
  if (!card || card.visible) return card?.drawn;
  const layout = view.frames.get(card.frameId ?? '');
  return layout?.more ?? layout?.tray ?? card.drawn;
}

/** A line let go on a card, from the side of a card it was drawn out of. */
export function connectCards(
  c: TopicContent,
  view: LensView,
  line: { id: string; from: string; to: string; fromSide: CanvasPortSide },
): TopicContent {
  const from = lineEnd(view, line.from);
  const to = lineEnd(view, line.to);
  const toSide = from && to ? bestPortSides(from, to).toSide : undefined;
  return connect(c, { ...line, toSide });
}

type Wanted = {
  item: TopicItem;
  index: number;
  /** Where its middle may go along each axis; one point along an axis of numbers or years. */
  range: Record<Dir, [number, number]>;
  /** Where it would go first: its value, its lane's start, or where the hand put it. */
  desired: CanvasPoint;
  own: boolean;
  beyond?: 'before' | 'after';
};
type Spot = {
  box: CanvasBox;
  own: boolean;
  under: boolean;
  pile: number;
  beyond?: 'before' | 'after';
};

const span = (lo: number, hi: number): [number, number] =>
  lo <= hi ? [lo, hi] : [(lo + hi) / 2, (lo + hi) / 2];
const PITCH = { x: LENS_CARD.width + GAP, y: LENS_CARD.height + GAP };
/** How far under a pile's top a card shows its edge, at most three deep. */
const EDGE = 2;
/** The places to try along an axis, nearest first; few enough to try them all. */
function steps(range: [number, number], desired: number, pitch: number): number[] {
  const out = [desired];
  for (let k = 1; out.length < 240; k += 1) {
    const up = desired + k * pitch;
    const down = desired - k * pitch;
    const inUp = up <= range[1] + 0.01;
    const inDown = down >= range[0] - 0.01;
    if (!inUp && !inDown) break;
    if (inUp) out.push(up);
    if (inDown) out.push(down);
  }
  // The ends themselves, which the steps may pass over.
  for (const end of range) if (!out.some((v) => Math.abs(v - end) < 0.5)) out.push(end);
  return out.sort((a, b) => Math.abs(a - desired) - Math.abs(b - desired));
}

/**
 * Where each card of a lens frame is drawn: where its values put it, and where there is room
 * there, so that no two cover each other. In the order of where they want to be, each takes the
 * nearest free place in its range (rows across an axis of years or numbers, the lane it is in,
 * along an axis not bound near where the hand put it), a whole card apart at a time. A card that
 * finds no place there goes under the card where it wanted to be: a pile, its top card whole and
 * the others showing only an edge. Room left between places is not looked for, so a crowded frame
 * may pile cards while some room is left; a bigger frame has room for them.
 */
function pack(wanted: Wanted[]): Map<string, Spot> {
  const spots = new Map<string, Spot>();
  const piles = new Map<string, string[]>();
  const taken = new Map<string, { id: string; box: CanvasBox }[]>();
  const CELL = 256;
  const keys = (box: CanvasBox) => {
    const out: string[] = [];
    for (let x = Math.floor(box.x / CELL); x <= Math.floor((box.x + box.width) / CELL); x += 1)
      for (let y = Math.floor(box.y / CELL); y <= Math.floor((box.y + box.height) / CELL); y += 1)
        out.push(`${x}:${y}`);
    return out;
  };
  const hit = (box: CanvasBox) => {
    for (const key of keys(box))
      for (const other of taken.get(key) ?? [])
        if (
          box.x < other.box.x + other.box.width &&
          other.box.x < box.x + box.width &&
          box.y < other.box.y + other.box.height &&
          other.box.y < box.y + box.height
        )
          return other.id;
    return null;
  };
  const boxAt = (p: CanvasPoint): CanvasBox => ({
    x: p.x - LENS_CARD.width / 2,
    y: p.y - LENS_CARD.height / 2,
    ...LENS_CARD,
  });
  const order = [...wanted].sort(
    (a, b) => a.desired.x - b.desired.x || a.desired.y - b.desired.y || a.index - b.index,
  );
  for (const card of order) {
    const xs = steps(card.range.x, card.desired.x, PITCH.x);
    const ys = steps(card.range.y, card.desired.y, PITCH.y);
    const tries = xs
      .flatMap((x) => ys.map((y) => ({ x, y })))
      .sort(
        (a, b) =>
          ((a.x - card.desired.x) / PITCH.x) ** 2 +
            ((a.y - card.desired.y) / PITCH.y) ** 2 -
            (((b.x - card.desired.x) / PITCH.x) ** 2 + ((b.y - card.desired.y) / PITCH.y) ** 2) ||
          a.y - b.y ||
          a.x - b.x,
      );
    const free = tries.find((p) => hit(boxAt(p)) === null);
    const base = { own: card.own, ...(card.beyond ? { beyond: card.beyond } : {}) };
    if (free) {
      const box = boxAt(free);
      spots.set(card.item.id, { box, under: false, pile: 0, ...base });
      for (const key of keys(box)) {
        const list = taken.get(key);
        if (list) list.push({ id: card.item.id, box });
        else taken.set(key, [{ id: card.item.id, box }]);
      }
      continue;
    }
    // No room: under the card where it wanted to be (every place tried is taken, that one too).
    const top = hit(boxAt(tries[0]))!;
    const pile = piles.get(top) ?? [];
    pile.push(card.item.id);
    piles.set(top, pile);
    const topBox = spots.get(top)!.box;
    const depth = Math.min(pile.length, 3) * EDGE;
    spots.set(card.item.id, {
      box: { ...topBox, x: topBox.x + depth, y: topBox.y + depth },
      under: true,
      pile: 0,
      ...base,
    });
  }
  for (const [top, under] of piles) spots.set(top, { ...spots.get(top)!, pile: under.length });
  return spots;
}

// --- Dragging -----------------------------------------------------------------------------------

export type Dropped = { content: TopicContent; note?: { frameId: string; text: string } };

function valueFor(axis: AxisSpec, value: number | string): Record<string, unknown> {
  if (axis.kind === 'time') return { from: value, to: value };
  if (axis.kind === 'number') return { number: value };
  return axis.field ? { option: value } : { lane: value };
}

function factNote(axis: AxisSpec, source: Source, fields: readonly AxisField[]): string {
  if (source === 'sourced') return '这个值有出处，不能在画布上改';
  if (source === 'inherited') return '这个值来自所属文献';
  const label = fieldLabel(axis, fields);
  return label
    ? `「${label}」是这篇文献自己的，要改请到文献库`
    : '年份是这篇文献自己的，要改请到文献库';
}

function withSlices(item: TopicItem, slices: Record<string, unknown>) {
  const attrs: Record<string, unknown> = { ...item.attrs };
  if (Object.keys(slices).length) attrs.slices = slices;
  else delete attrs.slices;
  return attrs;
}

const sameJson = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
/** A drag shorter than this along an axis of years or numbers did not move the card along it. */
const STILL = 6;

/**
 * A card let go with its box's corner at `at`. Into, inside and out of a lens frame, each axis on
 * its own, by the table of the issue:
 *
 *   - a value that is a fact stays: back to its cell from any other, with a word on why;
 *   - any other value is the card's own: the cell it is let go in, the tray clears it;
 *   - coming in from outside, a card with a value keeps it, one without takes the cell let go in;
 *   - along an axis not bound, and in and out of frames, the hand placement is where it was let go.
 */
export function dropCard(
  c: TopicContent,
  id: string,
  at: CanvasPoint,
  view: LensView,
  fields: readonly AxisField[],
): Dropped {
  const item = c.items.find((i) => i.id === id);
  const card = view.placed.get(id);
  if (!item || !card) return { content: c };
  const middle = { x: at.x + card.drawn.width / 2, y: at.y + card.drawn.height / 2 };
  const target = frameUnder(c.frames, {
    x: middle.x - 0.5,
    y: middle.y - 0.5,
    width: 1,
    height: 1,
  });
  const layout = target ? view.frames.get(target.id) : undefined;
  const from = item.frame_id ? view.frames.get(item.frame_id) : undefined;
  if (!layout && !from) return { content: moveItem(c, id, at) }; // free frames only: as ever

  const own = itemBox(item);
  const hand = { x: middle.x - own.width / 2, y: middle.y - own.height / 2 };
  const slices = { ...slicesOf(item) };
  const replace = (next: TopicItem) => ({
    ...c,
    items: c.items.map((i) => (i.id === id ? next : i)),
  });

  if (!layout || !target) {
    // Out of a lens frame: to where it was let go; its values stay for coming back.
    return { content: replace({ ...item, ...hand, frame_id: target?.id ?? null }) };
  }

  const inTray = inBox(middle, layout.tray);
  if (item.frame_id !== target.id) {
    for (const dir of DIRS) {
      const axis = layout.lens[dir];
      const axisLayout = layout[dir];
      if (!axis || !axisLayout || inTray) continue;
      if (valueOn(item, axis, target, fields).source !== 'none') continue;
      const value = axisLayout.fromWorld(middle[dir]);
      if (value !== null) slices[dimOf(axis, target.id)] = valueFor(axis, value);
    }
    return {
      content: replace({
        ...item,
        ...hand,
        frame_id: target.id,
        attrs: withSlices(item, slices),
      }),
    };
  }

  // Inside its own lens frame.
  let note: string | undefined;
  let next: TopicItem = item;
  for (const dir of DIRS) {
    const axis = layout.lens[dir];
    const axisLayout = layout[dir];
    if (!axis || !axisLayout) {
      // The hand's direction, unless let go on the tray: moved by as much as the drag moved it.
      // A card is not always drawn where the hand put it (cards make room for each other), so a
      // drag across keeps its hand placement along. One out of the tray goes where it was let go.
      const was = card.tray ? null : middleOf(card.drawn)[dir];
      const size = own[dir === 'x' ? 'width' : 'height'];
      const edge = target[dir];
      const length = target[dir === 'x' ? 'width' : 'height'];
      // Kept inside the frame, as resizing keeps it: unbound, a card never lands outside.
      const moved = was === null ? hand[dir] : item[dir] + (middle[dir] - was);
      const to = clamp(moved + size / 2, edge, edge + length) - size / 2;
      if (!inTray && Math.abs(to - item[dir]) > 0.5) next = { ...next, [dir]: to };
      continue;
    }
    const dim = dimOf(axis, target.id);
    const now = valueOn(item, axis, target, fields);
    // Not moved along an axis of years or numbers: its value stays, wherever the card was drawn
    // (at an end of the axis, its value rounded, or past the range the reader set). A lane is
    // where the card is let go, however little it moved.
    const along = card.tray ? null : middleOf(card.drawn)[dir];
    const still = axisLayout.kind !== 'lanes' && along !== null;
    if (!inTray && still && Math.abs(middle[dir] - along) < STILL) continue;
    if (inTray) {
      if (now.source === 'own') delete slices[dim];
      else if (now.source !== 'none') note = factNote(axis, now.source, fields);
      continue;
    }
    const value = axisLayout.fromWorld(middle[dir]);
    if (value === null || value === now.value) continue;
    const fact = now.source === 'fact' || now.source === 'sourced';
    if (!fact) {
      slices[dim] = valueFor(axis, value);
      continue;
    }
    // A fact goes back where it is; said only when it was taken to another cell.
    const otherCell =
      axisLayout.kind === 'continuous'
        ? axisLayout.cell(value as number) !== axisLayout.cell(now.value as number)
        : true;
    if (otherCell) note = factNote(axis, now.source, fields);
  }
  const attrs = withSlices(item, slices);
  if (!sameJson(attrs, item.attrs)) next = { ...next, attrs };
  const content = next === item ? c : replace(next);
  return note ? { content, note: { frameId: target.id, text: note } } : { content };
}

/**
 * A frame let go at a new size (#81). A free frame as before. A lens frame keeps its cards, as
 * they are drawn by value: what it now covers comes in (drawn by value from then on), and a card
 * whose hand placement the frame no longer covers has it brought inside, in the same change, so
 * that a card is never left outside its frame when the frame is unbound.
 */
export function resizeFrame(
  c: TopicContent,
  id: string,
  size: { width: number; height: number },
): TopicContent {
  const found = c.frames.find((f) => f.id === id);
  if (!found || !lensOf(found)) return resizeFreeFrame(c, id, size);
  const frame = { ...found, ...size };
  const others = new Set(c.frames.map((f) => f.id).filter((other) => other !== id));
  return {
    ...c,
    frames: c.frames.map((f) => (f.id === id ? frame : f)),
    items: c.items.map((item) => {
      const box = itemBox(item);
      const middle = middleOf(box);
      const covered = inBox(middle, frame);
      if (item.frame_id === id) {
        if (covered) return item;
        const x = clamp(middle.x, frame.x, frame.x + frame.width) - box.width / 2;
        const y = clamp(middle.y, frame.y, frame.y + frame.height) - box.height / 2;
        return { ...item, x, y };
      }
      if (covered && !(item.frame_id !== null && others.has(item.frame_id))) {
        return { ...item, frame_id: id };
      }
      return item;
    }),
  };
}

/** The frame bound, unbound or bound otherwise: only its binding changes, never a card. */
export function bindFrame(
  c: TopicContent,
  id: string,
  change: (binding: Record<string, unknown>) => Record<string, unknown>,
): TopicContent {
  if (!c.frames.some((f) => f.id === id)) return c;
  return {
    ...c,
    frames: c.frames.map((f) => (f.id === id ? { ...f, binding: change({ ...f.binding }) } : f)),
  };
}
