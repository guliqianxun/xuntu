export const MOBILE_CHROME_MEDIA = '(max-width: 720px)';
const SCROLL_HIDE_THRESHOLD = 44;
const SCROLL_SHOW_THRESHOLD = 28;
const SCROLL_TOP_REVEAL = 24;
const SCROLL_MIN_HIDE_Y = 56;
const SCROLL_TOGGLE_COOLDOWN_MS = 260;

export type ScrollChromeState = {
  hidden: boolean;
  lastY: number;
  anchorY: number;
  lastToggleAt: number;
};

export function initialScrollChromeState(): ScrollChromeState {
  return {
    hidden: false,
    lastY: 0,
    anchorY: 0,
    lastToggleAt: -Infinity,
  };
}

/**
 * Pure scroll direction state machine for hiding mobile reading chrome while scrolling down
 * and revealing it on upward scroll. Uses hysteresis + cooldown so collapsing top bars never
 * triggers a layout-shift feedback loop, and clamps negative overscroll on iOS Safari.
 */
export function stepScrollChrome(
  prev: ScrollChromeState,
  rawScrollTop: number,
  nowMs: number,
  options: { maxScrollTop?: number; blocked?: boolean } = {},
): ScrollChromeState {
  const maxY =
    typeof options.maxScrollTop === 'number' && Number.isFinite(options.maxScrollTop)
      ? Math.max(0, options.maxScrollTop)
      : Number.POSITIVE_INFINITY;
  const y = Math.max(0, Math.min(rawScrollTop, maxY));

  if (options.blocked) {
    return prev.hidden
      ? { hidden: false, lastY: y, anchorY: y, lastToggleAt: nowMs }
      : { ...prev, lastY: y, anchorY: y };
  }

  if (y <= SCROLL_TOP_REVEAL) {
    return prev.hidden
      ? { hidden: false, lastY: y, anchorY: y, lastToggleAt: nowMs }
      : { ...prev, lastY: y, anchorY: y };
  }

  const delta = y - prev.lastY;
  if (delta === 0) return prev;

  // Reset travel anchor when scroll direction flips.
  const movingDown = delta > 0;
  const prevMovingDown = prev.lastY >= prev.anchorY;
  const anchorY = movingDown !== prevMovingDown ? prev.lastY : prev.anchorY;
  const cooling = nowMs - prev.lastToggleAt < SCROLL_TOGGLE_COOLDOWN_MS;

  if (!prev.hidden && movingDown && !cooling && y > SCROLL_MIN_HIDE_Y) {
    if (y - anchorY >= SCROLL_HIDE_THRESHOLD) {
      return { hidden: true, lastY: y, anchorY: y, lastToggleAt: nowMs };
    }
  } else if (prev.hidden && !movingDown && !cooling) {
    if (anchorY - y >= SCROLL_SHOW_THRESHOLD) {
      return { hidden: false, lastY: y, anchorY: y, lastToggleAt: nowMs };
    }
  }

  return { ...prev, lastY: y, anchorY };
}

export type FullscreenKeyContext = {
  key: string;
  ctrl: boolean;
  meta: boolean;
  alt: boolean;
  shift: boolean;
  repeat: boolean;
  composing: boolean;
  prevented: boolean;
  reading: boolean;
  immersive: boolean;
  editing: boolean;
  hasOpenDialog: boolean;
  hasOpenPopover: boolean;
};

/** Keyboard shortcut decision for reader fullscreen: Shift+F toggles, Escape exits. */
export function fullscreenShortcutAction(ctx: FullscreenKeyContext): 'toggle' | 'exit' | null {
  if (!ctx.reading || ctx.repeat || ctx.composing || ctx.prevented || ctx.hasOpenDialog) {
    return null;
  }
  if (ctx.editing) return null;
  if (
    ctx.key === 'Escape' &&
    ctx.immersive &&
    !ctx.ctrl &&
    !ctx.meta &&
    !ctx.alt &&
    !ctx.shift &&
    !ctx.hasOpenPopover
  ) {
    return 'exit';
  }
  if (ctx.shift && !ctx.ctrl && !ctx.meta && !ctx.alt && ctx.key.toLowerCase() === 'f') {
    return 'toggle';
  }
  return null;
}
