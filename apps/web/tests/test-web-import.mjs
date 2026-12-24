// The prompt for an address the library already has (#103): what replacing deletes, in each
// language, and which button Enter presses.
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { transform } from '../i18n/transform.ts';
import * as i18n from '../src/app/i18n.ts';
import { drawn, load, mount, requests, settle } from './react-stand-in.mjs';

// Compiled as the build does, so that the texts go through the catalogs.
const work = mkdtempSync(join(tmpdir(), 'xuntu-web-import-'));
function built(name) {
  const source = readFileSync(new URL(`../src/library/${name}`, import.meta.url), 'utf8');
  const file = join(work, name);
  writeFileSync(
    file,
    `import { t as __t, x as __x } from '#i18n';\n${transform(source, name).code ?? source}`,
  );
  return new URL(`file:///${file.replaceAll('\\', '/')}`).href;
}
const deps = { '#i18n': i18n, '../app/i18n': i18n };
const prompt = load(built('DuplicatePrompt.tsx'), deps, { Intl });
const { DuplicatePrompt, overwriteWarning } = prompt;

const loss = (changes = {}) => ({
  highlights: 0,
  comments: 0,
  ink: 0,
  problems: 0,
  verdict: 0,
  conversations: 0,
  figure_edits: 0,
  guide: 0,
  ...changes,
});
const everything = loss({
  highlights: 3,
  comments: 2,
  ink: 2,
  problems: 1,
  verdict: 1,
  conversations: 1,
  figure_edits: 4,
  guide: 1,
});
const catalog = (language) =>
  JSON.parse(readFileSync(new URL(`../src/locales/${language}.json`, import.meta.url), 'utf8'));
const said = {
  zh: [
    '覆盖会删掉原文章上的这些：3 条高亮、2 条批注、2 笔手写笔迹、1 条朱批、1 个整篇判定、1 段留下的对话、4 处图表公式的改动和阅读指南（含笔记、论点框架和白板）。删掉后找不回来。',
    '覆盖会删掉原文章上的这些：1 条高亮。删掉后找不回来。',
  ],
  en: [
    'Replacing deletes the following from the existing article: 3 highlights, 2 notes on highlights, 2 ink strokes, 1 critique, the overall verdict, 1 kept conversation, 4 figure or formula edits, and the reading guide (notes, argument outline and whiteboard). What is deleted cannot be recovered.',
    'Replacing deletes the following from the existing article: 1 highlight. What is deleted cannot be recovered.',
  ],
  ja: [
    '置き換えると、元の記事から次のものが削除されます：ハイライト 3 件、コメント 2 件、手書きの線 2 本、朱筆 1 件、文書全体の判定、残した会話 1 件、図表・数式の変更 4 件、読解ガイド（ノート・主張の整理・ホワイトボードを含む）。元に戻せません。',
    '置き換えると、元の記事から次のものが削除されます：ハイライト 1 件。元に戻せません。',
  ],
};
for (const language of ['zh', 'en', 'ja']) {
  i18n.installCatalogs(language, language === 'zh' ? {} : catalog(language));
  assert.equal(overwriteWarning(everything), said[language][0]);
  assert.equal(overwriteWarning(loss({ highlights: 1 })), said[language][1]);
  assert.equal(overwriteWarning(loss()), '', `${language}: nothing to lose, nothing said`);
}
i18n.installCatalogs('zh', {});

// The prompt itself: keeping both is the one primary button and takes the focus.
const pressed = [];
const show = (overwrite_loss) =>
  drawn(
    DuplicatePrompt({
      match: { id: 'web-1', title: 'T', filename: 'f', overwrite_loss },
      busy: false,
      onKeepBoth: () => pressed.push('keep'),
      onReplace: () => pressed.push('replace'),
      onCancel: () => pressed.push('cancel'),
    }),
  );
const buttons = show(everything).filter((node) => node.type === 'button');
assert.deepEqual(
  buttons.map((node) => node.props.children),
  ['保留两者', '覆盖更新原文章', '取消'],
);
assert.deepEqual(
  buttons.map((node) => [
    node.props.className.includes('primary'),
    Boolean(node.props.autoFocus),
    node.props.type,
  ]),
  [
    [true, true, 'button'],
    [false, false, 'button'],
    [false, false, 'button'],
  ],
);
for (const button of buttons) button.props.onClick();
assert.deepEqual(pressed, ['keep', 'replace', 'cancel']);
const warnings = (node) => node.filter((item) => item.props?.className === 'web-duplicate-loss');
assert.equal(warnings(show(everything)).length, 1);
assert.equal(warnings(show(loss())).length, 0);

// In the dialog: Enter in the address field asks again and never replaces.
const { pending, ask } = requests();
const { WebImportDialog } = load(
  built('WebImportDialog.tsx'),
  {
    ...deps,
    '../app/api': { api: ask },
    '../ui': { SegmentedTabs: 'tabs' },
    './LibraryDialog': { LibraryDialog: 'dialog' },
    './DuplicatePrompt': prompt,
    './useFormatPlugins': { useFormatPlugins: () => ({ plugins: [] }) },
  },
  { Intl },
);
const dialog = mount(WebImportDialog, { onClose() {}, onImported() {}, onJobQueued() {} });
const find = (type) => drawn(dialog.refresh()).find(({ type: t }) => t === type);
dialog.render();
find('input').props.onChange({ target: { value: 'https://blog.example.org/post' } });
const enter = async () => {
  find('form').props.onSubmit({ preventDefault() {} });
  assert.match(pending.at(-1).args[0], /^\/web\/check-duplicate\?/);
  assert.equal(
    drawn(dialog.refresh()).filter((node) => node.props?.autoFocus).length,
    0,
    'the prompt goes while the address is looked up, so that it takes the focus again',
  );
  pending.at(-1).resolve({
    duplicates: [{ id: 'web-1', title: 'T', filename: 'f', overwrite_loss: everything }],
  });
  await settle();
};
await enter();
await enter();
assert.equal(pending.length, 2, 'both times only looked up');
const primary = drawn(dialog.refresh()).filter((node) =>
  node.props?.className?.split(' ').includes('primary'),
);
assert.deepEqual(
  primary.map((node) => node.props.children),
  ['保留两者'],
  'one primary button while the prompt is there',
);
primary[0].props.onClick();
assert.equal(JSON.parse(pending.at(-1).args[1].body).replace_paper_id, null);

rmSync(work, { recursive: true, force: true });
console.log('Web import prompt passed');
