// Local usage statistics for actions that never reach the server (switching views, opening
// panels). Server-side actions are counted by the backend itself. Batched, sent every 30 s
// and when the page is hidden; the backend drops everything when statistics are off.

const queue: { feature: string; ts: number }[] = [];
let timer: number | undefined;

/** Count one use of a UI feature. `feature` is a fixed key such as `reader.view`, never content. */
export function track(feature: string): void {
  queue.push({ feature: `ui:${feature}`, ts: Date.now() / 1000 });
  if (queue.length >= 50) flushUsage();
  else timer ??= window.setTimeout(flushUsage, 30_000);
}

export function flushUsage(): void {
  window.clearTimeout(timer);
  timer = undefined;
  if (queue.length === 0) return;
  const body = JSON.stringify({ events: queue.splice(0, 200) });
  const sent = navigator.sendBeacon?.(
    '/api/usage/events',
    new Blob([body], { type: 'application/json' }),
  );
  if (!sent) {
    void fetch('/api/usage/events', {
      method: 'POST',
      body,
      headers: { 'Content-Type': 'application/json' },
      keepalive: true,
    }).catch(() => undefined);
  }
}

export type ClientRuntime = 'desktop' | 'web';

/** Detect whether the UI is hosted inside the Electron desktop shell or a regular browser. */
export function detectClientRuntime(): ClientRuntime {
  if (typeof window !== 'undefined' && '__XUNTU_DESKTOP__' in window) {
    return 'desktop';
  }
  return 'web';
}

if (typeof window !== 'undefined') window.addEventListener('pagehide', flushUsage);
