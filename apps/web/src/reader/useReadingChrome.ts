import { useCallback, useEffect, useRef, useState } from 'react';
import { track } from '../app/usage';
import {
  MOBILE_CHROME_MEDIA,
  fullscreenShortcutAction,
  initialScrollChromeState,
  stepScrollChrome,
  type ScrollChromeState,
} from './reading-chrome';

type FullscreenDoc = Document & {
  webkitFullscreenElement?: Element | null;
  webkitExitFullscreen?: () => Promise<void> | void;
};

type FullscreenEl = HTMLElement & {
  webkitRequestFullscreen?: () => Promise<void> | void;
};

function currentFullscreenElement(): Element | null {
  if (typeof document === 'undefined') return null;
  const doc = document as FullscreenDoc;
  return doc.fullscreenElement ?? doc.webkitFullscreenElement ?? null;
}

async function requestNativeFullscreen(): Promise<boolean> {
  if (typeof document === 'undefined') return false;
  const root = document.documentElement as FullscreenEl;
  const fn = root.requestFullscreen ?? root.webkitRequestFullscreen;
  if (typeof fn !== 'function') return false;
  try {
    await fn.call(root);
    return Boolean(currentFullscreenElement());
  } catch {
    // iOS Safari, restricted iframes, or non-gesture invocations fall back to viewport immersive mode.
    return false;
  }
}

async function exitNativeFullscreen(): Promise<void> {
  if (typeof document === 'undefined' || !currentFullscreenElement()) return;
  const doc = document as FullscreenDoc;
  const fn = doc.exitFullscreen ?? doc.webkitExitFullscreen;
  if (typeof fn !== 'function') return;
  try {
    await fn.call(doc);
  } catch {
    // Ignore exit errors if the browser already exited fullscreen.
  }
}

function hasOpenPopover(): boolean {
  if (typeof document === 'undefined') return false;
  try {
    return Boolean(document.querySelector('[popover]:popover-open'));
  } catch {
    return false;
  }
}

/**
 * Hybrid one-click fullscreen reading hook:
 * - Always enables full-viewport immersive mode (100dvh, hides app & reader chrome).
 * - Progressively invokes the browser Fullscreen API where supported (Desktop & Android),
 *   syncing state cleanly if the user exits native fullscreen externally.
 * - Falls back seamlessly on iOS Safari / WebViews where Fullscreen API is unavailable.
 */
export function useReadingFullscreen(reading: boolean) {
  const [immersive, setImmersive] = useState(false);
  const immersiveRef = useRef(false);
  const ownedNativeRef = useRef(false);

  const enter = useCallback(() => {
    track('reader.fullscreen.enter');
    immersiveRef.current = true;
    setImmersive(true);
    void requestNativeFullscreen().then((entered) => {
      if (!entered) return;
      if (immersiveRef.current) {
        ownedNativeRef.current = true;
      } else {
        void exitNativeFullscreen();
      }
    });
  }, []);

  const exit = useCallback(() => {
    track('reader.fullscreen.exit');
    immersiveRef.current = false;
    ownedNativeRef.current = false;
    setImmersive(false);
    void exitNativeFullscreen();
  }, []);

  const toggle = useCallback(() => {
    if (immersiveRef.current) exit();
    else enter();
  }, [enter, exit]);

  // Leave fullscreen cleanly when returning to the library.
  useEffect(() => {
    if (reading) return;
    immersiveRef.current = false;
    setImmersive(false);
    if (ownedNativeRef.current) {
      ownedNativeRef.current = false;
      void exitNativeFullscreen();
    }
  }, [reading]);

  // Sync when the user exits native browser fullscreen externally (Esc / OS gesture).
  useEffect(() => {
    const onFullscreenChange = () => {
      if (!currentFullscreenElement() && ownedNativeRef.current) {
        immersiveRef.current = false;
        ownedNativeRef.current = false;
        setImmersive(false);
      }
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    document.addEventListener('webkitfullscreenchange', onFullscreenChange);
    return () => {
      document.removeEventListener('fullscreenchange', onFullscreenChange);
      document.removeEventListener('webkitfullscreenchange', onFullscreenChange);
    };
  }, []);

  // Keyboard shortcuts: Shift+F toggles fullscreen, Escape exits if nothing else handled it.
  useEffect(() => {
    if (!reading) return;
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target instanceof HTMLElement ? event.target : null;
      const editing = Boolean(
        target?.closest(
          'input, textarea, select, [contenteditable]:not([contenteditable="false"])',
        ),
      );
      const action = fullscreenShortcutAction({
        key: event.key,
        ctrl: event.ctrlKey,
        meta: event.metaKey,
        alt: event.altKey,
        shift: event.shiftKey,
        repeat: event.repeat,
        composing: event.isComposing,
        prevented: event.defaultPrevented,
        reading,
        immersive,
        editing,
        hasOpenDialog: Boolean(document.querySelector('dialog[open]')),
        hasOpenPopover: hasOpenPopover(),
      });
      if (!action) return;
      event.preventDefault();
      if (action === 'exit') exit();
      else toggle();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [reading, immersive, exit, toggle]);

  // Clean up native fullscreen on unmount if owned.
  useEffect(() => {
    return () => {
      if (ownedNativeRef.current) {
        ownedNativeRef.current = false;
        void exitNativeFullscreen();
      }
    };
  }, []);

  return { immersive, enter, exit, toggle };
}

const READER_SCROLL_SELECTOR = '.paper-reader-canvas, .web-reader-scroll, .parsed-doc-scroll';

/**
 * Automatically collapses mobile reading chrome (<= 720px) when scrolling down the main reading
 * surface, and reveals it as soon as the user scrolls back up or opens any interactive overlay.
 */
export function useMobileScrollChrome({
  active,
  blocked,
  workspaceRef,
  resetKey,
}: {
  active: boolean;
  blocked: boolean;
  workspaceRef: React.RefObject<HTMLElement | null>;
  resetKey: string;
}) {
  const [chromeHidden, setChromeHidden] = useState(false);
  const stateRef = useRef<ScrollChromeState>(initialScrollChromeState());

  const reset = useCallback(() => {
    stateRef.current = initialScrollChromeState();
    setChromeHidden(false);
  }, []);

  useEffect(() => {
    reset();
  }, [reset, active, resetKey]);

  useEffect(() => {
    if (blocked && stateRef.current.hidden) {
      reset();
    }
  }, [blocked, reset]);

  useEffect(() => {
    if (!active) return;
    const workspace = workspaceRef.current;
    if (!workspace) return;
    const media =
      typeof window.matchMedia === 'function' ? window.matchMedia(MOBILE_CHROME_MEDIA) : null;
    const isMobileViewport = () => (media ? media.matches : window.innerWidth <= 720);

    const onMediaChange = () => {
      if (!isMobileViewport()) reset();
    };
    media?.addEventListener('change', onMediaChange);

    const onScroll = (event: Event) => {
      if (!isMobileViewport()) return;
      const target = event.target;
      if (!(target instanceof HTMLElement) || !target.matches(READER_SCROLL_SELECTOR)) return;

      const hasOpenNotes = Boolean(workspace.querySelector('.paper-reader-notes:not([hidden])'));
      const hasOpenSearch = Boolean(workspace.querySelector('.pdf-text-search-panel'));
      const hasOpenInk = Boolean(workspace.querySelector('.pdf-ink-bar'));
      const hasSelectionUi = Boolean(
        workspace.querySelector('.paper-reader-selection, .paper-reader-note'),
      );
      const hasDialog = Boolean(document.querySelector('dialog[open]'));
      const maxScrollTop = Math.max(0, target.scrollHeight - target.clientHeight);
      const next = stepScrollChrome(stateRef.current, target.scrollTop, performance.now(), {
        maxScrollTop,
        blocked:
          blocked ||
          hasOpenNotes ||
          hasOpenSearch ||
          hasOpenInk ||
          hasSelectionUi ||
          hasDialog ||
          hasOpenPopover(),
      });
      stateRef.current = next;
      setChromeHidden((prev) => (prev === next.hidden ? prev : next.hidden));
    };

    workspace.addEventListener('scroll', onScroll, { passive: true, capture: true });
    return () => {
      media?.removeEventListener('change', onMediaChange);
      workspace.removeEventListener('scroll', onScroll, true);
    };
  }, [active, blocked, workspaceRef, reset]);

  return { chromeHidden, showChrome: reset };
}
