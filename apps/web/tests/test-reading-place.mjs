import assert from 'node:assert/strict';

// A browser tab's history, as far as the way back uses it.
let entries = [{ state: null, url: '/' }];
let at = 0;
const resolve = (url) =>
  url === undefined ? entries[at].url : url.startsWith('?') ? `/${url}` : url;
globalThis.history = {
  get state() {
    return entries[at].state;
  },
  pushState(state, _title, url) {
    entries = [...entries.slice(0, at + 1), { state: structuredClone(state), url: resolve(url) }];
    at += 1;
  },
  replaceState(state, _title, url) {
    entries[at] = { state: structuredClone(state), url: resolve(url) };
  },
};
globalThis.location = {
  pathname: '/',
  get search() {
    return entries[at].url.slice(1);
  },
};
const { attachReader, goTo, paperInUrl, placeEntry, rewritePlaceEntry, settleHere } =
  await import('../src/reader/reading-place.ts');

/** A reader as useReadingPlace connects it, without React. */
function openReader(paperId, page) {
  const reader = { page };
  const arrive = () => {
    const { next, at: last, back } = placeEntry();
    const place = next ?? last;
    if (!place) return;
    reader.page = place.page;
    rewritePlaceEntry({ at: place, back });
  };
  reader.close = attachReader({
    paperId,
    here: () => ({ page: reader.page, fraction: 0 }),
    title: () => paperId,
    where: (place) => `第 ${place.page} 页`,
    arrive,
  });
  reader.arrive = arrive;
  return reader;
}
function step(delta, reader) {
  at += delta;
  settleHere();
  if (paperInUrl() === reader?.id) reader.arrive();
}
const jump = (paper, page) => goTo(paper, { page, fraction: 0 });
/** What 「回到…」 says in the document now in the address. */
const backTo = () => {
  const { back } = placeEntry();
  return back && `${back.paperId === paperInUrl() ? '' : `《${back.title}》`}${back.where}`;
};

// From the library, a document opens without a way back other than the library itself.
goTo('A');
assert.equal(paperInUrl(), 'A');
assert.equal(backTo(), undefined);
let a = Object.assign(openReader('A', 7), { id: 'A' });

// A citation on page 7 leads to page 11, and Back returns to page 7, not to the library.
jump('A', 11);
assert.equal(a.page, 11);
assert.equal(backTo(), '第 7 页');
assert.equal(entries.length, 3);
step(-1, a);
assert.equal(a.page, 7);
assert.equal(backTo(), undefined);
step(1, a);
assert.equal(a.page, 11, 'Forward goes to the jump target again');
step(-1, a);
assert.equal(a.page, 7, 'and Back still knows page 7 the second time');

// Walking down a list of hits without reading any of them is one jump, not four.
for (const page of [2, 9, 12, 20]) jump('A', page);
assert.equal(a.page, 20);
assert.equal(entries.length, 3);
assert.equal(backTo(), '第 7 页');
// Reading there makes it a place of its own.
settleHere();
a.page = 21;
jump('A', 30);
assert.equal(backTo(), '第 21 页');
step(-1, a);
assert.equal(a.page, 21);
step(-1, a);
assert.equal(a.page, 7);

// Into another document and back, by the same step.
jump('B', 4);
assert.equal(paperInUrl(), 'B');
assert.equal(backTo(), '《A》第 7 页');
assert.equal(a.page, 7, 'the document being left does not move');
a.close();
const b = Object.assign(openReader('B', 1), { id: 'B' });
b.arrive();
assert.equal(b.page, 4);
at -= 1;
assert.equal(paperInUrl(), 'A');
assert.deepEqual(placeEntry().next, { page: 7, fraction: 0 }, 'A opens where it was left');
b.close();

// Passing through A into B without touching either: the way back is A's page 7, and says so.
a = Object.assign(openReader('A', 7), { id: 'A' });
a.arrive();
settleHere();
jump('A', 15);
assert.equal(backTo(), '第 7 页');
jump('B', 2);
assert.equal(paperInUrl(), 'B');
assert.equal(backTo(), '《A》第 7 页');
a.close();
at -= 1;
settleHere();
assert.equal(paperInUrl(), 'A');

// Back to the library leaves no label behind, and the next document opens clean.
a = Object.assign(openReader('A', 7), { id: 'A' });
goTo(null);
assert.equal(paperInUrl(), null);
assert.equal(backTo(), undefined);
a.close();
goTo('B');
assert.equal(backTo(), undefined);

console.log(
  'Reading place: jumps return, lists count once, other documents lead back, the library stays clean',
);
