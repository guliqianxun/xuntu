import assert from 'node:assert/strict';
import {
  branchState,
  readCarrySelection,
  saveCarrySelection,
  selectionParams,
  toggleBranch,
} from '../src/app/carry-selection.ts';
import { collectionOptions } from '../src/library/library-state.ts';

const options = collectionOptions(
  [
    ['radar', null],
    ['nowcast', 'radar'],
    ['deep', 'nowcast'],
    ['other', null],
  ].map(([id, parent_id]) => ({ id, name: id, parent_id, source: 'local', source_id: null })),
);

// Taking a category takes its branches; one branch can then be left behind.
const all = toggleBranch(options, new Set(), 'radar');
assert.deepEqual([...all].sort(), ['deep', 'nowcast', 'radar']);
assert.equal(branchState(options, all, 'radar'), 'all');
const some = toggleBranch(options, all, 'nowcast');
assert.deepEqual([...some], ['radar'], 'its own papers, without the branch');
assert.equal(branchState(options, some, 'radar'), 'some');
assert.equal(branchState(options, some, 'other'), 'none');
// A half-taken category fills up first, and only then lets go.
assert.deepEqual([...toggleBranch(options, some, 'radar')].sort(), ['deep', 'nowcast', 'radar']);
assert.equal(toggleBranch(options, all, 'radar').size, 0);

assert.equal(
  selectionParams({ ids: new Set(['a b', 'c']), unfiled: true }).toString(),
  'collection_id=a+b&collection_id=c&unfiled=true',
);

const store = new Map();
const storage = () => ({
  getItem: (k) => store.get(k) ?? null,
  setItem: (k, v) => store.set(k, v),
});
saveCarrySelection({ ids: some, unfiled: true }, storage);
assert.deepEqual(readCarrySelection(storage), { ids: new Set(['radar']), unfiled: true });
store.set('xuntu:carry:v1', '{broken');
assert.deepEqual(readCarrySelection(storage), { ids: new Set(), unfiled: false });

console.log('carry selection tests passed');
