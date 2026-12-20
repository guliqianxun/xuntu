import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import ts from 'typescript';

const sourcePath = path.resolve(import.meta.dirname, '../src/reader/reading-time.ts');
const transpiled = ts.transpileModule(fs.readFileSync(sourcePath, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const mod = { exports: {} };
vm.runInNewContext(transpiled, { module: mod, exports: mod.exports }, { filename: sourcePath });
const {
  IDLE_LIMIT_MS,
  MAX_BACKLOG_MS,
  addBacklog,
  countReadingByDay,
  countReadingMs,
  localDate,
  settle,
  startClock,
  step,
} = mod.exports;

const S = 1000;
const MIN = 60 * S;
const input = (at) => ({ at, kind: 'input' });
assert.equal(IDLE_LIMIT_MS, 5 * MIN);

// Actions never more than five minutes apart: all of it counts.
const steady = Array.from({ length: 10 }, (_, i) => input((i + 1) * 4 * MIN));
assert.equal(countReadingMs(0, true, steady, 40 * MIN), 40 * MIN);

// Ten minutes without an action: five of them count, then the clock waits.
assert.equal(countReadingMs(0, true, [input(10 * MIN)], 10 * MIN), 5 * MIN);
assert.equal(countReadingMs(0, true, [input(10 * MIN)], 12 * MIN), 7 * MIN);
assert.equal(countReadingMs(0, true, [], 3 * 60 * MIN), 5 * MIN, 'left open, counted 5 minutes');

// In the background nothing counts, however long; coming back is an action.
const away = [input(1 * MIN), { at: 2 * MIN, kind: 'hidden' }, { at: 60 * MIN, kind: 'visible' }];
assert.equal(countReadingMs(0, true, away, 61 * MIN), 2 * MIN + 1 * MIN);
assert.equal(countReadingMs(0, false, [], 30 * MIN), 0, 'opened in the background');
assert.equal(countReadingMs(0, false, [{ at: 5 * MIN, kind: 'visible' }], 6 * MIN), 1 * MIN);

// The clock jumps an hour (a machine asleep, a timer held back): five minutes, not sixty.
let clock = startClock(0, true);
let [next, gained] = settle(clock, 60 * MIN);
assert.equal(gained, 5 * MIN);
[next, gained] = settle(next, 61 * MIN);
assert.equal(gained, 0, 'what was counted is not counted again');
[next, gained] = step(next, input(62 * MIN));
assert.equal(gained, 0);
[, gained] = settle(next, 63 * MIN);
assert.equal(gained, 1 * MIN);

// A clock set back never counts less than nothing.
clock = startClock(10 * MIN, true);
[, gained] = settle(clock, 5 * MIN);
assert.equal(gained, 0);

// Reports settle as they go: counting in pieces is counting once.
clock = startClock(0, true);
let total = 0;
for (let at = 30 * S; at <= 8 * MIN; at += 30 * S) {
  [clock, gained] = settle(clock, at);
  total += gained;
}
assert.equal(total, 5 * MIN);

// What waits to be sent is kept up to ten minutes; the rest is let go.
assert.equal(MAX_BACKLOG_MS, 10 * MIN);
assert.equal(addBacklog(0, 30 * S), 30 * S);
assert.equal(addBacklog(9 * MIN, 30 * S), 9.5 * MIN);
assert.equal(addBacklog(9.9 * MIN, 5 * MIN), 10 * MIN);

// Which day a stretch belongs to: the day of the action that began it, in the reader's time zone.
const CST = -480; // getTimezoneOffset() in China
const at = (iso) => Date.parse(`${iso}+08:00`);
assert.equal(localDate(at('2026-12-16T23:59:59'), CST), '2026-12-16');
assert.equal(localDate(at('2026-12-17T00:00:00'), CST), '2026-12-17');
assert.equal(localDate(at('2026-12-17T07:59:00'), 0), '2026-12-16', 'in UTC still the 16th');
const byDay = (start, events, until) =>
  plain(
    countReadingByDay(
      at(start),
      true,
      events.map((iso) => input(at(iso))),
      at(until),
      CST,
    ),
  );
const plain = (value) => JSON.parse(JSON.stringify(value));
// Last action at 23:58, page left open: the five minutes after it are the 16th's, past midnight
// too, so the 17th has nothing; sent the next morning, it is still the 16th's.
assert.deepEqual(byDay('2026-12-16T23:50:00', ['2026-12-16T23:58:00'], '2026-12-17T08:00:00'), {
  '2026-12-16': 10 * MIN, // 23:50–23:55 and 23:58–00:03
});
// An action after midnight begins the 17th's part.
assert.deepEqual(
  byDay(
    '2026-12-16T23:55:00',
    ['2026-12-16T23:59:00', '2026-12-17T00:02:00'],
    '2026-12-17T00:04:00',
  ),
  { '2026-12-16': 7 * MIN, '2026-12-17': 2 * MIN },
);
// settle names the action, step the one before it.
clock = startClock(at('2026-12-16T23:58:00'), true);
let since;
[clock, , since] = settle(clock, at('2026-12-17T00:01:00'));
assert.equal(localDate(since, CST), '2026-12-16');
[, , since] = step(clock, input(at('2026-12-17T00:02:00')));
assert.equal(localDate(since, CST), '2026-12-16');
assert.equal(settle(startClock(0, false), 10 * MIN)[2], null, 'in the background: no action');

console.log('Reading time passed');
