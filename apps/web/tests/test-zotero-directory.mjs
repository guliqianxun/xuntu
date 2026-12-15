import assert from 'node:assert/strict';
import { planZoteroUpload, selectZoteroDirectory } from '../src/library/zotero-directory.ts';

const file = (path, size = 100) => ({
  name: path.split('/').at(-1),
  size,
  webkitRelativePath: path,
});
const db = file('Zotero/zotero.sqlite');
const first = file('Zotero/storage/AAAAAAAA/同名.pdf');
const second = file('Zotero/storage/BBBBBBBB/同名.pdf');
const unrelated = file('Zotero/other/unrelated.pdf');
const selection = selectZoteroDirectory([db, first, second, unrelated]);
assert.equal(selection.database, db);
assert.equal(selection.name, 'Zotero');
const attachment = (id, path) => ({
  attachment_id: id,
  relative_path: path,
  title: id,
  collection_ids: [],
});
const preview = {
  session_id: 'test',
  source_id: 'source',
  collections: [],
  attachments: [
    attachment('first', 'storage/AAAAAAAA/同名.pdf'),
    attachment('second', 'storage/BBBBBBBB/同名.pdf'),
    attachment('missing', 'storage/CCCCCCCC/同名.pdf'),
    attachment('linked', null),
  ],
};
const plan = planZoteroUpload(preview, selection.files);
assert.equal(plan[0].file, first, 'match exact attachment directory, never a filename alone');
assert.equal(plan[1].file, second);
assert.equal(plan[0].reason, '');
assert.match(plan[2].reason, /本机没有/);
assert.match(plan[3].reason, /链接附件/);
assert(!plan.some((item) => item.file === unrelated), 'only metadata-listed PDFs are sent');
assert.throws(() => selectZoteroDirectory([file('storage/AAAAAAAA/a.pdf')]), /直接包含/);
assert.throws(() => selectZoteroDirectory([file('parent/Zotero/zotero.sqlite')]), /直接包含/);
assert.throws(() => selectZoteroDirectory([db, file('Zotero/zotero.sqlite-wal', 1)]), /正常关闭/);
assert.throws(
  () => selectZoteroDirectory([db, file('Zotero/zotero.sqlite-journal', 1)]),
  /正常关闭/,
);
assert.equal(selectZoteroDirectory([db, file('Zotero/zotero.sqlite-wal', 0)]).database, db);
assert.throws(
  () => selectZoteroDirectory([file('Zotero/zotero.sqlite', 256 * 1024 * 1024 + 1)]),
  /256 MB/,
);
const bounded = planZoteroUpload(
  preview,
  new Map([
    ['storage/AAAAAAAA/同名.pdf', file('Zotero/storage/AAAAAAAA/同名.pdf', 80 * 1024 * 1024 + 1)],
    ['storage/BBBBBBBB/同名.pdf', file('Zotero/storage/BBBBBBBB/同名.pdf', 0)],
  ]),
);
assert.match(bounded[0].reason, /80 MB/);
assert.match(bounded[1].reason, /空文件/);
console.log('Zotero directory selection, WAL checks, exact attachment matching and limits passed');
