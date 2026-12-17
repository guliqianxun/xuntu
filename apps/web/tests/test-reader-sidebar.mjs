import assert from 'node:assert/strict';
import {
  READER_SIDEBAR_KEY,
  readReaderSidebar,
  saveReaderSidebar,
} from '../src/reader/reader-split.ts';

const store = new Map();
const storage = () => ({
  getItem: (key) => store.get(key) ?? null,
  setItem: (key, value) => store.set(key, value),
});

// Nothing stored: a first document opens on its own text, with 「章节」 waiting in the sidebar.
assert.deepEqual(readReaderSidebar(storage), { open: false, tab: 'outline' });

// A sidebar the reader opened is there again for the next document.
saveReaderSidebar({ open: true, tab: 'outline' }, storage);
assert.deepEqual(readReaderSidebar(storage), { open: true, tab: 'outline' });

// A sidebar the reader closed stays closed for the next document, on the tab it was left on.
saveReaderSidebar({ open: false, tab: 'annotations' }, storage);
assert.deepEqual(readReaderSidebar(storage), { open: false, tab: 'annotations' });

// A tab that no longer exists, or a damaged entry, falls back instead of breaking the reader.
store.set(READER_SIDEBAR_KEY, JSON.stringify({ open: false, tab: 'gone' }));
assert.deepEqual(readReaderSidebar(storage), { open: false, tab: 'outline' });
for (const damaged of ['{not json', 'null', '[]', '{"open":"yes"}']) {
  store.set(READER_SIDEBAR_KEY, damaged);
  assert.deepEqual(readReaderSidebar(storage), { open: false, tab: 'outline' });
}

// Unavailable storage (private mode, quota) is not an error: the state just is not remembered.
const broken = () => {
  throw new Error('blocked');
};
assert.deepEqual(readReaderSidebar(broken), { open: false, tab: 'outline' });
assert.doesNotThrow(() => saveReaderSidebar({ open: false, tab: 'outline' }, broken));

console.log('reader sidebar state tests passed');
