/**
 * Reading time, counted from timestamps only. A stretch counts while a document is open in a
 * reader, the page is in front and the reader did something in the last `IDLE_LIMIT_MS`: after
 * the last action, at most that much more, then the clock waits for the next one. A machine
 * asleep or a timer the browser held back never adds time, since nothing counts the ticks.
 * `useReadingTime` feeds the actions in and sends what was counted (`/reading-time`).
 */

/** How long after the last action the reader is still taken to be reading. */
export const IDLE_LIMIT_MS = 5 * 60_000;
/** How often what was counted is sent. */
export const REPORT_EVERY_MS = 30_000;
/** The most kept while sending fails: the server takes no more in one report. */
export const MAX_BACKLOG_MS = 10 * 60_000;

export type ReadingClock = {
  /** The last action while the page was in front; null while it is in the background. */
  lastInput: number | null;
  /** Counted up to here. */
  countedTo: number;
};

export type ClockEvent = { at: number; kind: 'input' | 'visible' | 'hidden' };

export function startClock(at: number, visible: boolean): ReadingClock {
  return { lastInput: visible ? at : null, countedTo: at };
}

/**
 * Count up to `at`: the clock after, what is gained, and the action it belongs to. A stretch is
 * counted to the action that began it: the minutes after the last action are that action's,
 * past midnight too, so a day gets a hoofprint only if something was done on it.
 */
export function settle(clock: ReadingClock, at: number): [ReadingClock, number, number | null] {
  if (clock.lastInput === null) return [clock, 0, null];
  const end = Math.min(at, clock.lastInput + IDLE_LIMIT_MS);
  const gained = Math.max(0, end - clock.countedTo);
  return [{ ...clock, countedTo: Math.max(clock.countedTo, end) }, gained, clock.lastInput];
}

/** An action, coming back to the page (also an action), or the page going to the background. */
export function step(
  clock: ReadingClock,
  event: ClockEvent,
): [ReadingClock, number, number | null] {
  const [, gained, since] = settle(clock, event.at);
  if (event.kind === 'hidden') return [{ lastInput: null, countedTo: event.at }, gained, since];
  return [{ lastInput: event.at, countedTo: event.at }, gained, since];
}

/** The reader's date of a moment, `tzOffset` as `getTimezoneOffset()` gives it then. */
export function localDate(at: number, tzOffset = new Date(at).getTimezoneOffset()): string {
  return new Date(at - tzOffset * 60_000).toISOString().slice(0, 10);
}

/** The milliseconds counted from `start` to `until`, by the reader's date of the action each
 * stretch belongs to. */
export function countReadingByDay(
  start: number,
  visible: boolean,
  events: ClockEvent[],
  until: number,
  tzOffset?: number,
): Record<string, number> {
  const days: Record<string, number> = {};
  const add = ([, gained, since]: [ReadingClock, number, number | null]) => {
    if (gained > 0 && since !== null) {
      const day = localDate(since, tzOffset);
      days[day] = (days[day] ?? 0) + gained;
    }
  };
  let clock = startClock(start, visible);
  for (const event of events) {
    const result = step(clock, event);
    add(result);
    clock = result[0];
  }
  add(settle(clock, until));
  return days;
}

/** The milliseconds counted from `start` to `until`, given the actions and switches between. */
export function countReadingMs(
  start: number,
  visible: boolean,
  events: ClockEvent[],
  until: number,
): number {
  const days = countReadingByDay(start, visible, events, until);
  return Object.values(days).reduce((total, ms) => total + ms, 0);
}

/** What waits to be sent, never more than `MAX_BACKLOG_MS`: the rest is let go. */
export function addBacklog(backlogMs: number, gainedMs: number): number {
  return Math.min(MAX_BACKLOG_MS, backlogMs + gainedMs);
}
