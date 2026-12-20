import { useEffect } from 'react';
import { api, ApiError } from '../app/api';
import {
  addBacklog,
  localDate,
  REPORT_EVERY_MS,
  settle,
  startClock,
  step,
  type ReadingClock,
} from './reading-time';

// What could not be sent yet, by document and the reader's date it was read on (`day|paperId`):
// sent with the next report, whichever document is open then.
const backlog = new Map<string, number>();

function keep(paperId: string, [, gained, since]: [ReadingClock, number, number | null]): void {
  if (gained <= 0 || since === null) return;
  const key = `${localDate(since)}|${paperId}`;
  backlog.set(key, addBacklog(backlog.get(key) ?? 0, gained));
}

function send(): void {
  const now = Date.now();
  const tzOffset = new Date(now).getTimezoneOffset();
  // Only today and yesterday (the minutes after an action before midnight) can still gain time.
  const today = localDate(now);
  // The calendar day before, not 24 hours back: a day can be 23 or 25 hours long.
  const open = [today, new Date(Date.parse(today) - 86_400_000).toISOString().slice(0, 10)];
  for (const [key, ms] of backlog) {
    const [day, paperId] = [key.slice(0, 10), key.slice(11)];
    const seconds = Math.floor(ms / 1000);
    if (seconds < 1) {
      // Under a second left of a day that is over: nothing more will come to send with it.
      if (!open.includes(day)) backlog.delete(key);
      continue;
    }
    backlog.set(key, ms - seconds * 1000);
    const query = `tz_offset=${tzOffset}&day=${day}`;
    // `keepalive` lets the last one out of a page that is closing.
    void api(`/papers/${encodeURIComponent(paperId)}/reading-time?${query}`, {
      method: 'POST',
      body: JSON.stringify({ seconds }),
      keepalive: true,
    }).catch((failure: unknown) => {
      // Refused (the document is gone): let it go. Not reached: kept for the next one.
      if (failure instanceof ApiError && failure.status < 500) return;
      backlog.set(key, addBacklog(backlog.get(key) ?? 0, seconds * 1000));
    });
  }
}

const INPUTS = ['scroll', 'wheel', 'touchstart', 'touchmove', 'pointerdown', 'keydown'] as const;

/** Counts real reading in the document open in a reader (`reading-time.ts`); null: none open.
 * Anything done anywhere on the page counts, the notes and 寻之 beside the document too. */
export function useReadingTime(paperId: string | null): void {
  useEffect(() => {
    if (!paperId) return;
    let clock = startClock(Date.now(), document.visibilityState === 'visible');
    const take = (result: [ReadingClock, number, number | null]) => {
      clock = result[0];
      keep(paperId, result);
    };
    // Passive and cheap: a scroll only moves two numbers.
    const onInput = () => {
      if (document.visibilityState === 'visible')
        take(step(clock, { at: Date.now(), kind: 'input' }));
    };
    const report = () => {
      take(settle(clock, Date.now()));
      send();
    };
    const onVisibility = () => {
      const kind = document.visibilityState === 'visible' ? 'visible' : 'hidden';
      take(step(clock, { at: Date.now(), kind }));
      if (kind === 'hidden') send();
    };
    const options = { capture: true, passive: true } as const;
    for (const type of INPUTS) window.addEventListener(type, onInput, options);
    document.addEventListener('selectionchange', onInput, { passive: true });
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('pagehide', report);
    const timer = window.setInterval(report, REPORT_EVERY_MS);
    return () => {
      for (const type of INPUTS) window.removeEventListener(type, onInput, { capture: true });
      document.removeEventListener('selectionchange', onInput);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('pagehide', report);
      window.clearInterval(timer);
      report(); // Another document, or none: what this one had goes now.
    };
  }, [paperId]);
}
