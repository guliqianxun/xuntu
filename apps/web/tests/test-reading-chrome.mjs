import assert from 'node:assert/strict';
import {
  fullscreenShortcutAction,
  initialScrollChromeState,
  stepScrollChrome,
} from '../src/reader/reading-chrome.ts';

// 1. Mobile scroll-to-hide chrome state machine
let state = initialScrollChromeState();
assert.equal(state.hidden, false);

// Small downward scrolls near the top never hide chrome
state = stepScrollChrome(state, 18, 100, { maxScrollTop: 1200 });
assert.equal(state.hidden, false);
state = stepScrollChrome(state, 50, 150, { maxScrollTop: 1200 });
assert.equal(state.hidden, false);

// Sustained downward scroll past threshold hides chrome
state = stepScrollChrome(state, 110, 200, { maxScrollTop: 1200 });
assert.equal(state.hidden, true);

// Immediate upward bounce during cooldown (e.g. layout height change) does not flip chrome back
state = stepScrollChrome(state, 60, 280, { maxScrollTop: 1200 });
assert.equal(state.hidden, true);

// Deliberate upward scroll after cooldown reveals chrome
state = stepScrollChrome(state, 140, 500, { maxScrollTop: 1200 });
state = stepScrollChrome(state, 100, 600, { maxScrollTop: 1200 });
assert.equal(state.hidden, false);

// iOS rubber-band overscroll at bottom or negative scrollTop stays clamped & safe
state = stepScrollChrome(state, 100, 900, { maxScrollTop: 500 });
state = stepScrollChrome(state, 200, 1000, { maxScrollTop: 500 });
assert.equal(state.hidden, true);
state = stepScrollChrome(state, 560, 1400, { maxScrollTop: 500 });
assert.equal(state.lastY, 500);
state = stepScrollChrome(state, -30, 1800, { maxScrollTop: 500 });
assert.equal(state.hidden, false, 'Returning near the top always reveals chrome');
assert.equal(state.lastY, 0);

// Blocked state (open notes/menu/dialog) forces chrome visible
state = stepScrollChrome(initialScrollChromeState(), 120, 2000, { maxScrollTop: 1200 });
assert.equal(state.hidden, true);
state = stepScrollChrome(state, 180, 2100, { maxScrollTop: 1200, blocked: true });
assert.equal(state.hidden, false);

// 2. Fullscreen keyboard shortcut rules
const baseKey = {
  key: 'F',
  ctrl: false,
  meta: false,
  alt: false,
  shift: true,
  repeat: false,
  composing: false,
  prevented: false,
  reading: true,
  immersive: false,
  editing: false,
  hasOpenDialog: false,
  hasOpenPopover: false,
};

assert.equal(fullscreenShortcutAction(baseKey), 'toggle');
assert.equal(fullscreenShortcutAction({ ...baseKey, key: 'f' }), 'toggle');
assert.equal(fullscreenShortcutAction({ ...baseKey, shift: false }), null);
assert.equal(fullscreenShortcutAction({ ...baseKey, ctrl: true }), null);
assert.equal(fullscreenShortcutAction({ ...baseKey, reading: false }), null);
assert.equal(fullscreenShortcutAction({ ...baseKey, editing: true }), null);
assert.equal(fullscreenShortcutAction({ ...baseKey, hasOpenDialog: true }), null);
assert.equal(fullscreenShortcutAction({ ...baseKey, prevented: true }), null);

// Escape exits only when immersive and nothing else (dialog / popover / prevented) owns Escape
assert.equal(
  fullscreenShortcutAction({ ...baseKey, key: 'Escape', shift: false, immersive: true }),
  'exit',
);
assert.equal(
  fullscreenShortcutAction({ ...baseKey, key: 'Escape', shift: false, immersive: false }),
  null,
);
assert.equal(
  fullscreenShortcutAction({
    ...baseKey,
    key: 'Escape',
    shift: false,
    immersive: true,
    hasOpenPopover: true,
  }),
  null,
);
assert.equal(
  fullscreenShortcutAction({
    ...baseKey,
    key: 'Escape',
    shift: false,
    immersive: true,
    prevented: true,
  }),
  null,
);

console.log('Reading fullscreen & mobile scroll chrome contracts passed.');
