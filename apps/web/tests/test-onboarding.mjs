import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import ts from 'typescript';

const sourcePath = path.resolve(import.meta.dirname, '../src/app/onboarding.ts');
const transpiled = ts.transpileModule(fs.readFileSync(sourcePath, 'utf8'), {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;

const mod = { exports: {} };
vm.runInNewContext(transpiled, { module: mod, exports: mod.exports }, { filename: sourcePath });

const {
  ONBOARDING_SEEN_KEY,
  ONBOARDING_SHORTCUTS,
  ONBOARDING_STEPS,
  hasSeenOnboarding,
  markOnboardingSeen,
  shouldAutoOpenOnboarding,
} = mod.exports;

// 1. Steps and shortcuts invariants.
assert.equal(ONBOARDING_STEPS.length, 4);
const validActions = new Set([
  'open_rss',
  'open_batch_import',
  'open_zotero',
  'open_models',
  'open_usage',
]);
for (const step of ONBOARDING_STEPS) {
  assert.ok(step.id && step.shortLabel && step.title && step.summary);
  assert.ok(step.points.length >= 2);
  for (const act of step.actions) {
    assert.ok(validActions.has(act.id), `Unexpected onboarding action: ${act.id}`);
  }
}
assert.ok(ONBOARDING_SHORTCUTS.length >= 4);

// 2. Storage persistence and resilient error handling.
const store = new Map();
const fakeStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
};
assert.equal(hasSeenOnboarding(fakeStorage), false);
markOnboardingSeen(fakeStorage);
assert.equal(store.get(ONBOARDING_SEEN_KEY), '1');
assert.equal(hasSeenOnboarding(fakeStorage), true);

const brokenStorage = {
  getItem: () => {
    throw new Error('blocked');
  },
  setItem: () => {
    throw new Error('quota');
  },
};
assert.equal(hasSeenOnboarding(brokenStorage), false);
assert.doesNotThrow(() => markOnboardingSeen(brokenStorage));

// 3. Auto-open triggers ONLY for first-time visitors with an empty library.
assert.equal(shouldAutoOpenOnboarding({ papersLoaded: false, paperCount: 0, seen: false }), false);
assert.equal(shouldAutoOpenOnboarding({ papersLoaded: true, paperCount: 12, seen: false }), false);
assert.equal(shouldAutoOpenOnboarding({ papersLoaded: true, paperCount: 0, seen: true }), false);
assert.equal(shouldAutoOpenOnboarding({ papersLoaded: true, paperCount: 0, seen: false }), true);

console.log('onboarding tests passed');
