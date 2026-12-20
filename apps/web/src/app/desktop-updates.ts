import { useEffect, useState } from 'react';

export type UpdateState = {
  /** auto: installs in place; manual: portable or unsigned copy, can only be told; off: from source */
  mode: 'auto' | 'manual' | 'off';
  phase:
    'idle' | 'checking' | 'latest' | 'available' | 'downloading' | 'ready' | 'installing' | 'error';
  version: string | null;
  /** Markdown from CHANGELOG.md for the offered version; null for an older feed without it. */
  releaseNotes?: string | null;
  percent: number;
  /** The step that failed; the panel has the words. */
  error: 'check' | 'download' | null;
};

export type DesktopUpdates = {
  getState: () => Promise<UpdateState>;
  check: () => Promise<void>;
  download: () => Promise<void>;
  install: () => Promise<void>;
  onChange: (listener: (state: UpdateState) => void) => () => void;
};

export const SITE_URL = 'https://moxunzhi.com';

/** Present only in the desktop shell; a browser (Docker, source) has no updater of its own. */
export function desktopUpdates(): DesktopUpdates | null {
  if (typeof window === 'undefined') return null;
  const shell = (window as { __XUNTU_DESKTOP__?: { updates?: DesktopUpdates } }).__XUNTU_DESKTOP__;
  return shell?.updates ?? null;
}

/**
 * Installing stops the backend before the window closes, which is too late to save.
 * Asks the same `beforeunload` guards that would stop the page from being closed.
 */
export function hasUnsavedWork(): boolean {
  return !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
}

export function useDesktopUpdate(): UpdateState | null {
  const [state, setState] = useState<UpdateState | null>(null);
  useEffect(() => {
    const updates = desktopUpdates();
    if (!updates) return;
    const unsubscribe = updates.onChange(setState);
    updates
      .getState()
      .then((initial) => setState((current) => current ?? initial))
      .catch(() => undefined);
    return unsubscribe;
  }, []);
  return state;
}

/** The toolbar stays quiet until there is something the user can act on. */
export function updateToolbarLabel(state: UpdateState | null): string | null {
  if (state?.phase === 'available') return '有新版本';
  if (state?.phase === 'downloading') return `下载中 ${state.percent}%`;
  if (state?.phase === 'ready') return '重启更新';
  return null;
}
