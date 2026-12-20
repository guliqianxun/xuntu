import { useEffect, useState } from 'react';

/**
 * Lets only the newest of overlapping requests land. `take(key)` starts a request and returns its
 * check: true until a newer request starts under the same key, or the gate closes. Requests under
 * different keys (one per paper, say) do not outdate each other.
 */
export type LatestGate = {
  take: (key?: string) => () => boolean;
  /** Makes every request so far stale, as after a change that outdates them all. */
  reset: () => void;
  open: () => void;
  close: () => void;
};

export function createLatestGate(): LatestGate {
  let open = true;
  let counter = 0; // never reused, so a ticket from before a close stays stale after reopening
  const latest = new Map<string, number>();
  return {
    take(key = '') {
      const ticket = ++counter;
      latest.set(key, ticket);
      return () => open && latest.get(key) === ticket;
    },
    reset() {
      latest.clear();
    },
    open() {
      open = true;
    },
    close() {
      open = false;
      latest.clear();
    },
  };
}

/** A gate that is open while the component is mounted: nothing lands after unmount. */
export function useLatestGate(): LatestGate {
  const [gate] = useState(createLatestGate);
  useEffect(() => {
    gate.open(); // a remount (StrictMode) reopens what the unmount closed
    return gate.close;
  }, [gate]);
  return gate;
}
