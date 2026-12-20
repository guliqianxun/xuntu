import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import ts from 'typescript';

const sourcePath = path.resolve(import.meta.dirname, '../src/app/xunzhi-growth.ts');
const transpiled = ts.transpileModule(fs.readFileSync(sourcePath, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const mod = { exports: {} };
vm.runInNewContext(transpiled, { module: mod, exports: mod.exports }, { filename: sourcePath });
const {
  HOOF_DEEP_FROM,
  HOOF_MIDDLE_FROM,
  SEEN_CART_KEY,
  arrangeShelves,
  bookEvidence,
  hoofLabel,
  hoofTier,
  nearestReadDay,
  nextReadDay,
  readingDuration,
  cartLine,
  cartNotice,
  markCartSeen,
  roadMarks,
  seenCart,
  spines,
  weekLine,
} = mod.exports;

// Values made inside the module's own realm compare by their JSON.
const plain = (value) => JSON.parse(JSON.stringify(value));

function memoryStorage() {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
  };
}

// The notice: once at first, once when the cart becomes bigger, never when it shrinks.
assert.equal(cartNotice(null, 'small'), '寻之拉着一辆车，你读过的文献会一本本装上去。');
assert.equal(cartNotice(null, 'library'), '寻之拉着一辆车，你读过的文献会一本本装上去。');
assert.equal(cartNotice('small', 'small'), null);
assert.equal(cartNotice('small', 'large'), '车上的书多起来了，寻之换了一辆大些的车。');
assert.equal(cartNotice('large', 'library'), '车上装不下了，寻之给书搭了一座带檐的书库。');
assert.equal(cartNotice('small', 'library'), '车上装不下了，寻之给书搭了一座带檐的书库。');
assert.equal(cartNotice('library', 'large'), null);

// Which cart was announced stays in this browser; anything else reads as never announced.
const storage = memoryStorage();
assert.equal(seenCart(storage), null);
markCartSeen(storage, 'large');
assert.equal(storage.getItem(SEEN_CART_KEY), 'large');
assert.equal(seenCart(storage), 'large');
storage.setItem(SEEN_CART_KEY, '4');
assert.equal(seenCart(storage), null);
const broken = {
  getItem: () => {
    throw new Error('denied');
  },
  setItem: () => {
    throw new Error('denied');
  },
};
assert.equal(seenCart(broken), null);
markCartSeen(broken, 'small');

// The line under the road: read this week, not yet this week, or resting.
const week = (readDays) => ({ read_days: readDays });
assert.equal(weekLine({ resting: false, this_week: week(2) }), '这周读了 2 天。');
assert.equal(weekLine({ resting: false, this_week: week(0) }), '这周还没开始读。');
assert.equal(weekLine({ resting: true, this_week: week(0) }), '有一阵没读了，寻之在歇着。');

// The assistant's one line: the cart, then this week or the rest; an empty cart says how to start.
const cart = (books) => ({
  size: 'small',
  books,
  depths: { read: books, noted: 0, synthesized: 0 },
});
assert.equal(
  cartLine({ cart: cart(12), resting: false, this_week: week(3) }),
  '车上 12 本 · 这周读了 3 天',
);
assert.equal(
  cartLine({ cart: cart(12), resting: false, this_week: week(0) }),
  '车上 12 本 · 这周还没开始读',
);
assert.equal(
  cartLine({ cart: cart(12), resting: true, this_week: week(0) }),
  '车上 12 本 · 寻之在歇着',
);
assert.equal(
  cartLine({ cart: cart(0), resting: true, this_week: week(0) }),
  '车还空着，打开一篇读读就装上。',
);

// The road: hoofprints where read, faint dots where not, nothing ahead; months where they turn.
const days = [
  { date: '2026-11-29', read: true, seconds: 0 },
  { date: '2026-11-30', read: false, seconds: 0 },
  { date: '2026-12-01', read: true, seconds: 3000 },
  { date: '2026-12-02', read: false, seconds: 0 },
];
// Two days of November before December: too little room to label November.
assert.deepEqual(plain(roadMarks(days, '2026-12-01')), [
  { date: '2026-11-29', state: 'read' },
  { date: '2026-11-30', state: 'unread' },
  { date: '2026-12-01', state: 'read', month: 12 },
  { date: '2026-12-02', state: 'ahead' },
]);
// Time counted from Dec 1: only days read since then get a depth. Nov 29 is drawn as it always
// was, never as a short day; a day read since, with no time to speak of, is light.
assert.deepEqual(
  plain(roadMarks(days, '2026-12-01', '2026-12-01')).map((mark) => mark.tier),
  [undefined, undefined, 'deep', undefined],
);
assert.deepEqual(
  plain(roadMarks([{ date: '2026-12-01', read: true, seconds: 0 }], '2026-12-01', '2026-11-30')),
  [{ date: '2026-12-01', state: 'read', tier: 'light', month: 12 }],
);

// A tap anywhere on the road picks the nearest read day (the later of two as near); the arrows
// step from read day to read day and stop at the ends.
const road = ['read', 'unread', 'unread', 'read', 'read', 'unread', 'ahead'].map((state) => ({
  state,
}));
assert.equal(nearestReadDay(road, 0), 0);
assert.equal(nearestReadDay(road, 1), 0);
assert.equal(nearestReadDay(road, 2), 3, 'as near to 0 as to 3: the later');
assert.equal(nearestReadDay(road, 6), 4, 'past the last read day');
assert.equal(nearestReadDay([{ state: 'unread' }, { state: 'ahead' }], 0), -1, 'nothing read');
assert.equal(nextReadDay(road, 0, 1), 3);
assert.equal(nextReadDay(road, 3, 1), 4);
assert.equal(nextReadDay(road, 4, 1), 4, 'the last read day stays');
assert.equal(nextReadDay(road, 3, -1), 0);
assert.equal(nextReadDay(road, 0, -1), 0, 'the first read day stays');

// Reading time: how it is said, how dark a hoofprint is, and what the hoofprint says.
assert.equal(readingDuration(0), '不到 1 分钟');
assert.equal(readingDuration(59), '不到 1 分钟');
assert.equal(readingDuration(60), '1 分钟');
assert.equal(readingDuration(3599), '59 分钟');
assert.equal(readingDuration(3600), '1 小时');
assert.equal(readingDuration(3660), '1 小时 1 分');
assert.equal(readingDuration(12000), '3 小时 20 分');
assert.equal([HOOF_MIDDLE_FROM, HOOF_DEEP_FROM].join(), '600,2700');
assert.equal(hoofTier(0), 'light', 'read since time was counted, under a minute');
assert.equal(hoofTier(HOOF_MIDDLE_FROM - 1), 'light');
assert.equal(hoofTier(HOOF_MIDDLE_FROM), 'middle');
assert.equal(hoofTier(HOOF_DEEP_FROM - 1), 'middle');
assert.equal(hoofTier(HOOF_DEEP_FROM), 'deep');
const readOn = (date, seconds) => ({ date, read: true, seconds });
assert.equal(
  hoofLabel(readOn('2026-12-15', 1500), '12月15日', '2026-12-10'),
  '12月15日 · 读了 25 分钟',
);
assert.equal(
  hoofLabel(readOn('2026-12-15', 0), '12月15日', '2026-12-10'),
  '12月15日 · 读了不到 1 分钟',
);
assert.equal(
  hoofLabel(readOn('2026-12-01', 0), '12月1日', '2026-12-10'),
  '12月1日 · 读过，那时还没记时长',
);
assert.equal(hoofLabel(readOn('2026-12-01', 0), '12月1日', null), '12月1日 · 读过，那时还没记时长');
assert.equal(hoofLabel(readOn('2026-12-11', 40), '12月11日', null), '12月11日 · 读了不到 1 分钟');
// The week's total follows the days; never 「0 分钟」 before any time was counted.
const timed = (readDays, seconds) => ({ read_days: readDays, seconds });
assert.equal(
  weekLine({ resting: false, this_week: timed(6, 12000) }),
  '这周读了 6 天，共 3 小时 20 分。',
);
assert.equal(
  weekLine({ resting: false, this_week: timed(1, 30) }),
  '这周读了 1 天，共不到 1 分钟。',
);
assert.equal(weekLine({ resting: false, this_week: timed(2, 0) }), '这周读了 2 天。');
assert.equal(
  bookEvidence(
    { ...{ open: 2, highlight: 0, note: 0, anchor: 0, synthesis: 0, grade: 0 } },
    2,
    1500,
  ),
  '读了 2 天 · 25 分钟',
);

const long = Array.from({ length: 12 }, (_, i) => ({
  date: `2026-11-${String(19 + i).padStart(2, '0')}`.replace('2026-11-31', '2026-12-01'),
  read: false,
}));
assert.equal(roadMarks(long, '2026-12-31')[0].month, 11, 'room enough: the first day is labelled');

const counts = { open: 4, highlight: 5, note: 2, anchor: 3, synthesis: 1, grade: 1 };
assert.equal(bookEvidence(counts), '综合判断 · 锁定出处 3 条 · 笔记 2 条 · 高亮 5 条 · 下了评级');
assert.equal(bookEvidence({ ...counts, synthesis: 0, note: 0, anchor: 0, grade: 0 }), '高亮 5 条');
// The days it was read come first; opened only, they are all there is to say.
assert.equal(
  bookEvidence({ ...counts, note: 0, anchor: 0, synthesis: 0 }, 4),
  '读了 4 天 · 高亮 5 条 · 下了评级',
);
const opened = { open: 2, highlight: 0, note: 0, anchor: 0, synthesis: 0, grade: 0 };
assert.equal(bookEvidence(opened, 2), '读了 2 天');

// Shelves as the sidebar's tree: parents first, subcategories indented under them, siblings read
// most recently first; a parent's 读过 counts its subcategories' books once each.
const books = [
  { id: 'a', last_at: 300, depth: 'synthesized' },
  { id: 'b', last_at: 100, depth: 'read' },
  { id: 'c', last_at: 200, depth: 'noted' },
];
const shelf = (id, parent_id, total, ids) => ({
  id,
  parent_id,
  name: id,
  path: id,
  total,
  books: ids,
});
const arranged = arrangeShelves({
  books,
  shelves: [
    shelf('old', null, 4, ['b']),
    shelf('rs', null, 6, []),
    shelf('sat', 'rs', 4, ['a', 'b']),
    shelf('fog', 'sat', 2, ['a']),
    shelf('ice', 'rs', 2, []),
    shelf('none', null, 3, []),
    shelf('noneKid', 'none', 1, []),
    shelf('folder', null, 0, []),
    { id: null, parent_id: null, name: '未归类', path: '未归类', total: 2, books: ['c'] },
  ],
});
assert.deepEqual(plain(arranged.read.map((row) => [row.shelf.id, row.depth, row.read])), [
  ['rs', 0, 2],
  ['sat', 1, 2],
  ['fog', 2, 1],
  [null, 0, 1],
  ['old', 0, 1],
]);
assert.deepEqual(
  plain(arranged.unread.map((item) => item.id)),
  ['ice', 'none'],
  'an unread branch shows by its top category only; empty folders not at all',
);
assert.deepEqual(plain(spines(books)), ['synthesized', 'read', 'noted']);

console.log('xunzhi growth tests passed');

// 寻之 brings a passage back to where it was written, and says how long ago.
const { quotePlace, writtenAgo } = mod.exports;
assert.deepEqual(plain(quotePlace({ page: 12, block: null })), { page: 12, fraction: 0 });
assert.deepEqual(plain(quotePlace({ page: null, block: 'b-07' })), { block: 'b-07' });
assert.equal(quotePlace({ page: null, block: null }), undefined);
const day = 86400;
assert.equal(writtenAgo(0, 35 * day, 'zh'), '5周前');
assert.equal(writtenAgo(0, 8 * day, 'en'), '8 days ago');
assert.equal(writtenAgo(0, 90 * day, 'zh'), '3个月前');
assert.equal(writtenAgo(0, 800 * day, 'en'), '2 years ago');
console.log('xunzhi recall helpers passed');
