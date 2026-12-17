import assert from 'node:assert/strict';
import { hasUnsavedWork, updateToolbarLabel } from '../src/app/desktop-updates.ts';

const state = { mode: 'auto', phase: 'idle', version: '1.0.0', percent: 40, error: null };
assert.equal(updateToolbarLabel(null), null, 'nothing in a browser');
for (const phase of ['idle', 'checking', 'latest', 'error']) {
  assert.equal(updateToolbarLabel({ ...state, phase }), null, `${phase} stays quiet`);
}
assert.equal(updateToolbarLabel({ ...state, phase: 'available' }), '有新版本');
assert.equal(updateToolbarLabel({ ...state, phase: 'downloading' }), '下载中 40%');

globalThis.window = new EventTarget();
assert.equal(hasUnsavedWork(), false);
const guard = (event) => event.preventDefault();
window.addEventListener('beforeunload', guard);
assert.equal(hasUnsavedWork(), true, 'a reader with unsaved marks blocks the install');
window.removeEventListener('beforeunload', guard);
assert.equal(hasUnsavedWork(), false);
console.log('Desktop update checks passed');
