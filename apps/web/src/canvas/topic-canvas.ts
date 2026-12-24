/**
 * A topic canvas as the page holds it (#53): frames, cards and lines, and the changes a reader makes
 * to them. What a save sends is in `topic-saving.ts`.
 */
import type { TransientPatch } from '../ui/canvas-board.ts';
import type { CanvasBox, CanvasPoint, CanvasPortSide } from '../ui/canvas-geometry.ts';
import { MAX_ITEMS } from '../app/topic-spaces.ts';
import type {
  ObjectKind,
  ObjectPlace,
  ObjectRef,
  PaperRef,
  SourceNow,
  TopicEdge,
  TopicFrame,
  TopicItem,
  TopicSpace,
} from '../app/topic-spaces.ts';

/**
 * The kinds of line built in: the whiteboard's six and 反驳, kept by these keys and shown in the
 * interface language. Any other kind is the reader's own words, kept and shown as written (#53);
 * the server checks only that a kind is short text.
 */
export const TOPIC_EDGE_LABELS = {
  supports: '支撑',
  illustrates: '解释',
  limits: '限定',
  compares: '对比',
  questions: '质疑',
  refutes: '反驳',
  leads_to: '推演',
} as const;
export type TopicEdgeKind = keyof typeof TOPIC_EDGE_LABELS;
export const TOPIC_EDGE_KINDS = Object.keys(TOPIC_EDGE_LABELS) as TopicEdgeKind[];
export const MAX_KIND_CHARS = 20;

/** Whether a kind is one of the seven built in (an own key, so 「toString」 is the reader's). */
export const isBuiltInKind = (kind: string): kind is TopicEdgeKind =>
  Object.prototype.hasOwnProperty.call(TOPIC_EDGE_LABELS, kind);
const isBuiltIn = isBuiltInKind;

/** A line's kind as the reader reads it. */
export const edgeKindLabel = (kind: string): string =>
  isBuiltIn(kind) ? TOPIC_EDGE_LABELS[kind] : kind;

/** What the kind picker offers: the seven, the kinds written before, and the current one. */
export function kindChoices(written: readonly string[], current: string): string[] {
  const own = written.filter((kind) => !isBuiltIn(kind));
  if (!isBuiltIn(current) && !own.includes(current)) own.push(current);
  return [...TOPIC_EDGE_KINDS, ...own];
}

/** What is on a canvas, without what the server says about it. */
export type TopicContent = Pick<TopicSpace, 'title' | 'frames' | 'items' | 'edges'>;

/** Cards with no size stored; the server lays out by the same sizes (`CARD_SIZES`, tested). */
export const PAPER_CARD = { width: 260, height: 124 };
export const newId = () => crypto.randomUUID().replace(/-/g, '').slice(0, 16);
export const NOTE_CARD = { width: 272, height: 168 };
/** Every card that points at one thing inside a paper (#54). */
export const OBJECT_CARD = { width: 280, height: 176 };
export { MAX_ITEMS };

/** How many more cards fit: asked before one is made, so that none is made that cannot be saved. */
export const roomFor = (c: TopicContent) => Math.max(0, MAX_ITEMS - c.items.length);
export const NEW_FRAME = { width: 520, height: 360 };
export const MISSING_PAPER = '一篇不在本机的文献';

/** What a paper card needs besides its title, and a line of the title, in px (topic-canvas.css). */
const CARD_REST = 59;
const TITLE_LINE = 20;

/** How many lines of a title a paper card this high shows whole, with the authors under them. */
export const titleLines = (height: number): number =>
  Math.min(3, Math.max(1, Math.floor((height - CARD_REST) / TITLE_LINE)));

/** Cards and frames share the board; their ids come from two tables, so the board's are prefixed. */
export const frameKey = (id: string) => `f:${id}`;
export const itemKey = (id: string) => `i:${id}`;

const boxes = new WeakMap<TopicItem, CanvasBox>();

/** A card's box. Rows are never changed in place, so a row keeps its box object (the line layer
 *  then redraws only the lines of the cards that moved). */
export function itemBox(item: TopicItem): CanvasBox {
  let box = boxes.get(item);
  if (!box) {
    const size =
      item.kind === 'paper' ? PAPER_CARD : item.kind === 'free' ? NOTE_CARD : OBJECT_CARD;
    box = {
      x: item.x,
      y: item.y,
      width: item.width ?? size.width,
      height: item.height ?? size.height,
    };
    boxes.set(item, box);
  }
  return box;
}

/** The papers that have a paper card here: a card on something inside a paper is not one (#54). */
export const papersOnCanvas = (items: readonly TopicItem[]): Set<string> =>
  new Set(
    items.flatMap((item) =>
      item.kind === 'paper' && item.ref_paper_id ? [item.ref_paper_id] : [],
    ),
  );

/** What a card stands in with when its paper is not on this machine; null for any other card. */
export function placeholderText(item: TopicItem): string | null {
  if (item.kind === 'free' || item.ref?.state !== 'missing_paper') return null;
  return item.label.trim() || MISSING_PAPER;
}

export const OBJECT_KINDS: ObjectKind[] = [
  'claim',
  'highlight',
  'anchor',
  'material',
  'problem',
  'note',
];
export const OBJECT_LABELS: Record<ObjectKind, string> = {
  claim: '论点',
  highlight: '高亮',
  anchor: '锁定的出处',
  material: '图表',
  problem: '朱批',
  note: '笔记',
};
/** The critique's words for a problem's kind (`critique/critique.ts`; a test holds the two together). */
export const PROBLEM_KINDS = {
  factual: '事实或数据错误',
  method: '方法缺陷',
  overclaim: '结论夸大',
  logic: '逻辑漏洞',
  citation: '引用不实',
  irreproducible: '不可复现',
};
/** The reading guide's words for a note's kind (`guide/reading-guide.ts`; held together by a test). */
export const NOTE_KINDS = {
  term: '术语 / 概念',
  observation: '观察 / 数值',
  question: '疑问 / 假设',
  snippet: '原文摘记',
};
const SEVERITY: Record<string, string> = { wrong: '错', doubtful: '疑' };
const MATERIAL_KINDS: Record<string, string> = { figure: '图', table: '表', equation: '公式' };
/** What an object card says when what it points at is not in its paper on this machine. */
export const NOT_THERE = '原处已不在';
export const NOT_THERE_HINT =
  '在这台机器上找不到原处：可能已被删除，也可能还没从别的设备同步过来；回来以后会自动恢复。';
/** How much of a paper's title the corner of a card shows. */
const CORNER_CHARS = 24;

export const isObjectCard = (item: TopicItem): item is TopicItem & { kind: ObjectKind } =>
  (OBJECT_KINDS as string[]).includes(item.kind);

const own = <T extends object>(map: T, key: string | undefined): string | undefined =>
  key && Object.prototype.hasOwnProperty.call(map, key)
    ? (map as Record<string, string>)[key]
    : undefined;

/** What an object card shows, from what the server read. Only the paper's title when it is gone. */
export function objectFace(item: TopicItem & { kind: ObjectKind }) {
  const ref = item.ref as ObjectRef | PaperRef | undefined;
  const tagged = ref && 'tag' in ref ? ref.tag : undefined;
  // A figure says which: 图, 表 or 式.
  const kind =
    (item.kind === 'material' && own(MATERIAL_KINDS, tagged)) || OBJECT_LABELS[item.kind];
  if (!ref || ref.state === 'missing_paper' || !('paper_title' in ref)) {
    const paper = placeholderText(item) ?? item.label;
    return { kind, missing: 'paper' as const, paper, paperTitle: paper, text: '', place: null };
  }
  const title = ref.paper_title || item.label;
  const short = title.length > CORNER_CHARS ? `${title.slice(0, CORNER_CHARS - 1)}…` : title;
  const paper = ref.year ? `${short} · ${ref.year}` : short;
  if (ref.state === 'missing_object')
    return {
      kind,
      missing: 'object' as const,
      paper,
      paperTitle: title,
      text: NOT_THERE,
      place: null,
    };
  const tag = ref.tag;
  const mark =
    item.kind === 'problem'
      ? own(SEVERITY, tag)
      : item.kind === 'note'
        ? own(NOTE_KINDS, tag)
        : undefined;
  const heading = item.kind === 'problem' ? (own(PROBLEM_KINDS, ref.heading) ?? '') : ref.heading;
  return {
    kind,
    missing: null,
    paper,
    paperTitle: title,
    mark,
    heading: heading || undefined,
    text: ref.text ?? '',
    comment: ref.comment || undefined,
    color: ref.color,
    tex: ref.tex,
    region: ref.region,
    place: (ref.place ?? null) as ObjectPlace | null,
    /** Where in the paper, after its name on the card: a PDF's page. */
    where: ref.place && 'page' in ref.place ? `第 ${ref.place.page} 页` : undefined,
  };
}

/** A part of what a card saw, as the server writes one (#56). */
const DIGEST = /^[0-9a-f]{12}$/;

const nowOf = (item: TopicItem): SourceNow | undefined =>
  item.ref?.state === 'ok' && 'now' in item.ref ? item.ref.now : undefined;

/**
 * The parts of a card's source that changed since the card saw them (#56): only parts both have,
 * written as the server writes them. A card from before (nothing seen), a part one side lacks, one
 * written otherwise, or a source not there: no change shown.
 */
export function changedParts(item: TopicItem): string[] {
  const now = nowOf(item);
  const seen: unknown = item.attrs?.seen;
  if (!now || !seen || typeof seen !== 'object' || Array.isArray(seen)) return [];
  return Object.entries(now)
    .filter(([part, value]) => {
      const was = Object.prototype.hasOwnProperty.call(seen, part)
        ? (seen as Record<string, unknown>)[part]
        : undefined;
      return (
        typeof value === 'string' &&
        DIGEST.test(value) &&
        typeof was === 'string' &&
        DIGEST.test(was) &&
        value !== was
      );
    })
    .map(([part]) => part);
}

export const changedCount = (items: readonly TopicItem[]): number =>
  items.filter((item) => changedParts(item).length > 0).length;

const SELF_CHANGED: Record<string, string> = {
  highlight: '原话或批注改了，卡上已是新的。',
  claim: '论点改了，卡上已是新的。',
  note: '笔记改了，卡上已是新的。',
  material: '图表条目改了，卡上已是新的。',
  problem: '这条朱批改了，卡上已是新的。',
};

/** What a card's badge says changed: which kind, and the seal there is now. Nothing of before,
 *  which a card that keeps only pointers does not have. */
export function changeLines(item: TopicItem): string[] {
  const parts = changedParts(item);
  const verdict = item.ref?.state === 'ok' && 'verdict' in item.ref ? item.ref.verdict : undefined;
  const lines = parts.map((part) =>
    part === 'seal'
      ? verdict
        ? `这篇文献的判语印章变了，现在是「${verdict}」。`
        : '这篇文献的判语印章撤掉了。'
      : part === 'marks'
        ? item.kind === 'paper'
          ? '这篇文献的朱批有增删或改动。'
          : '这一处的朱批有增删或改动。'
        : (own(SELF_CHANGED, item.kind) ?? ''),
  );
  return item.kind === 'anchor' && lines.length ? [...lines, '锁定的原话不变。'] : lines;
}

/** The parts of `other` that are the change `item` shows: the same part, now the same value. */
function sharedParts(item: TopicItem, other: TopicItem): string[] {
  const mine = nowOf(item);
  const theirs = nowOf(other);
  const changed = changedParts(item);
  return changedParts(other).filter(
    (part) =>
      changed.includes(part) &&
      mine?.[part as keyof SourceNow] === theirs?.[part as keyof SourceNow],
  );
}

/** The other cards here showing the change this one shows, put away with it. */
export const sameChange = (items: readonly TopicItem[], id: string): TopicItem[] => {
  const item = items.find((i) => i.id === id);
  return item ? items.filter((other) => other.id !== id && sharedParts(item, other).length) : [];
};

/**
 * 「知道了」 (#56): the card, and every card here showing the same change, now saw their sources
 * as they are in those parts. One change of the content: one save, one step to undo.
 */
export function putAway(c: TopicContent, id: string): TopicContent {
  const item = c.items.find((i) => i.id === id);
  if (!item || !changedParts(item).length) return c;
  return {
    ...c,
    items: c.items.map((other) => {
      const parts = sharedParts(item, other);
      if (!parts.length) return other;
      const now = nowOf(other) ?? {};
      const seen = { ...(other.attrs.seen as Record<string, unknown>) };
      for (const part of parts) seen[part] = now[part as keyof SourceNow];
      return { ...other, attrs: { ...other.attrs, seen } };
    }),
  };
}

/** Whether a card counts as inside a frame: its middle is. */
function inside(f: CanvasBox, box: CanvasBox): boolean {
  const cx = box.x + box.width / 2;
  const cy = box.y + box.height / 2;
  return cx >= f.x && cx <= f.x + f.width && cy >= f.y && cy <= f.y + f.height;
}

/** The frame a card falls in: the topmost one under the card's middle. */
export const frameUnder = (frames: readonly TopicFrame[], box: CanvasBox): TopicFrame | null =>
  [...frames].reverse().find((f) => inside(f, box)) ?? null;

/** The least room a new frame keeps from what is there: its colour dots hang below it, and show. */
const ROOM = 32;

/**
 * Where a box of this size goes so that it covers none of `boxes` and is nearest to where it was
 * asked for, whole inside `view` when one is given (null when there is no such place). The nearest
 * place is straight above or below the place asked for, or it touches the side of a box, so those
 * columns are all there are to try.
 */
export function emptySpot(
  boxes: readonly CanvasBox[],
  { width, height }: { width: number; height: number },
  near: CanvasPoint,
  view?: CanvasBox,
): CanvasPoint | null {
  const [minX, maxX, minY, maxY] = view
    ? [view.x, view.x + view.width - width, view.y, view.y + view.height - height]
    : [-Infinity, Infinity, -Infinity, Infinity];
  if (minX > maxX || minY > maxY) return null;
  const wanted = {
    x: Math.min(maxX, Math.max(minX, near.x)),
    y: Math.min(maxY, Math.max(minY, near.y)),
  };
  const columns = new Set([wanted.x]);
  for (const b of boxes) columns.add(b.x - width - ROOM).add(b.x + b.width + ROOM);
  let best: CanvasPoint | null = null;
  let distance = Infinity;
  for (const x of columns) {
    if (x < minX || x > maxX) continue;
    // The heights each box in this column takes away; what is left nearest above and below.
    const taken = boxes
      .filter((b) => x < b.x + b.width + ROOM && b.x - ROOM < x + width)
      .map((b) => ({ from: b.y - height - ROOM, to: b.y + b.height + ROOM }));
    let below = wanted.y;
    for (const t of taken.sort((a, b) => a.from - b.from)) {
      if (t.from < below && below < t.to) below = t.to;
    }
    let above = wanted.y;
    for (const t of taken.sort((a, b) => b.to - a.to)) {
      if (t.from < above && above < t.to) above = t.from;
    }
    for (const y of [below, above]) {
      const d = Math.hypot(x - near.x, y - near.y);
      if (y >= minY && y <= maxY && d < distance) {
        best = { x, y };
        distance = d;
      }
    }
  }
  return best;
}

function replaceItem(c: TopicContent, id: string, change: (item: TopicItem) => TopicItem) {
  if (!c.items.some((item) => item.id === id)) return c; // gone meanwhile: nothing to change
  return { ...c, items: c.items.map((item) => (item.id === id ? change(item) : item)) };
}

export function updateItem(c: TopicContent, id: string, patch: Partial<TopicItem>): TopicContent {
  return replaceItem(c, id, (item) => ({ ...item, ...patch }));
}

export function updateFrame(c: TopicContent, id: string, patch: Partial<TopicFrame>): TopicContent {
  if (!c.frames.some((f) => f.id === id)) return c;
  return { ...c, frames: c.frames.map((f) => (f.id === id ? { ...f, ...patch } : f)) };
}

export function updateEdge(c: TopicContent, id: string, patch: Partial<TopicEdge>): TopicContent {
  if (!c.edges.some((e) => e.id === id)) return c;
  return { ...c, edges: c.edges.map((e) => (e.id === id ? { ...e, ...patch } : e)) };
}

/** A card let go somewhere: it now belongs to the frame under it, or to none. */
export function moveItem(c: TopicContent, id: string, at: CanvasPoint): TopicContent {
  return replaceItem(c, id, (item) => {
    const moved = { ...item, x: at.x, y: at.y };
    return { ...moved, frame_id: frameUnder(c.frames, itemBox(moved))?.id ?? null };
  });
}

/** A frame let go somewhere: its cards move by as much, in the same change. */
export function moveFrame(c: TopicContent, id: string, at: CanvasPoint): TopicContent {
  const frame = c.frames.find((f) => f.id === id);
  if (!frame) return c;
  const dx = at.x - frame.x;
  const dy = at.y - frame.y;
  return {
    ...updateFrame(c, id, { x: at.x, y: at.y }),
    items: c.items.map((item) =>
      item.frame_id === id ? { ...item, x: item.x + dx, y: item.y + dy } : item,
    ),
  };
}

/**
 * A frame let go at a new size settles its cards, in the same change (#81): a card in no frame
 * whose middle is inside now belongs to it, one of its own whose middle is not no longer does. In
 * no frame is also a card whose frame was deleted.
 */
export function resizeFrame(
  c: TopicContent,
  id: string,
  size: { width: number; height: number },
): TopicContent {
  const found = c.frames.find((f) => f.id === id);
  if (!found) return c;
  const frame = { ...found, ...size };
  const others = new Set(c.frames.map((f) => f.id).filter((other) => other !== id));
  return {
    ...updateFrame(c, id, size),
    items: c.items.map((item) => {
      if (item.frame_id !== null && others.has(item.frame_id)) return item;
      const isIn = inside(frame, itemBox(item));
      if (isIn === (item.frame_id === id)) return item;
      return { ...item, frame_id: isIn ? id : null };
    }),
  };
}

/** Cards as drawn while the board drags one of them, or a frame and the cards in it. */
export function shownItems(
  items: readonly TopicItem[],
  frames: readonly TopicFrame[],
  transient: TransientPatch | null,
): readonly TopicItem[] {
  if (!transient) return items;
  if (transient.id.startsWith('i:')) {
    const id = transient.id.slice(2);
    return items.map((item) => (item.id === id ? { ...item, ...transient, id } : item));
  }
  const frame = frames.find((f) => frameKey(f.id) === transient.id);
  if (!frame || transient.x === undefined || transient.y === undefined) return items;
  const dx = transient.x - frame.x;
  const dy = transient.y - frame.y;
  return items.map((item) =>
    item.frame_id === frame.id ? { ...item, x: item.x + dx, y: item.y + dy } : item,
  );
}

/** A line whose card at one end is not there is kept, and does not show: the board draws the rest. */
export const shows = (
  line: { from_item_id: string; to_item_id: string },
  card: (id: string) => boolean,
) => card(line.from_item_id) && card(line.to_item_id);

export function shownEdges({ items, edges }: Pick<TopicContent, 'items' | 'edges'>): TopicEdge[] {
  const cards = new Set(items.map((item) => item.id));
  return edges.filter((edge) => shows(edge, (id) => cards.has(id)));
}

/** A card. Its lines stay, and do not show until it is back. */
export function deleteItem(c: TopicContent, id: string): TopicContent {
  if (!c.items.some((item) => item.id === id)) return c;
  return {
    ...c,
    items: c.items.filter((item) => item.id !== id),
  };
}

/** A frame, not its cards: they stay as they are, and are in it again when it is back. */
export function deleteFrame(c: TopicContent, id: string): TopicContent {
  if (!c.frames.some((f) => f.id === id)) return c;
  return { ...c, frames: c.frames.filter((f) => f.id !== id) };
}

export function deleteEdge(c: TopicContent, id: string): TopicContent {
  if (!c.edges.some((e) => e.id === id)) return c;
  return { ...c, edges: c.edges.filter((e) => e.id !== id) };
}

export function addNote(c: TopicContent, at: CanvasPoint, id: string): TopicContent {
  const note: TopicItem = {
    id,
    kind: 'free',
    ref_paper_id: null,
    ref_object_id: null,
    label: '',
    title: '',
    body_markdown: '',
    x: at.x,
    y: at.y,
    width: null,
    height: null,
    color: null,
    frame_id: null,
    attrs: {},
  };
  return {
    ...c,
    items: [...c.items, { ...note, frame_id: frameUnder(c.frames, itemBox(note))?.id ?? null }],
  };
}

export function addFrame(c: TopicContent, at: CanvasPoint, id: string): TopicContent {
  const frame: TopicFrame = {
    id,
    title: '',
    x: at.x,
    y: at.y,
    ...NEW_FRAME,
    color: null,
    binding: {},
  };
  return { ...c, frames: [...c.frames, frame] };
}

/** A line between two cards: never a card to itself, to a frame, or the same line twice. */
export function connect(
  c: TopicContent,
  line: {
    from: string;
    to: string;
    id: string;
    fromSide?: CanvasPortSide;
    toSide?: CanvasPortSide;
  },
): TopicContent {
  const cards = new Set(c.items.map((item) => item.id));
  if (line.from === line.to || !cards.has(line.from) || !cards.has(line.to)) return c;
  if (c.edges.some((e) => e.from_item_id === line.from && e.to_item_id === line.to)) return c;
  const edge: TopicEdge = {
    id: line.id,
    from_item_id: line.from,
    to_item_id: line.to,
    from_side: line.fromSide ?? null,
    to_side: line.toSide ?? null,
    kind: 'supports',
    label: '',
    attrs: {},
  };
  return { ...c, edges: [...c.edges, edge] };
}
