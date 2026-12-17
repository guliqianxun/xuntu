import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { transform } from '../i18n/transform.ts';
import {
  installCatalogs,
  localizeResponse,
  resolveLocale,
  serverText,
  t,
  x,
} from '../src/app/i18n.ts';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
const compiled = (source) => transform(source, 'a.tsx').code ?? source;

// Every Chinese text in the source has a translation, and nothing else is in the catalogs.
const used = new Map();
for (const file of readdirSync(new URL('../src', import.meta.url), { recursive: true })) {
  if (!/\.tsx?$/.test(file)) continue;
  const source = read(`../src/${file.replaceAll('\\', '/')}`);
  const { code, messages } = transform(source, file);
  for (const { message, line } of messages) used.set(message, `${file}:${line}`);
  if (code) assert.equal(code.split('\n').length, source.split('\n').length, `${file} lines moved`);
}
const placeholders = (text) =>
  [...new Set([...text.matchAll(/\{(\d+)(?::[^{}]*)?\}/g)].map((match) => match[1]))].sort();
for (const language of ['en', 'ja']) {
  const catalog = JSON.parse(read(`../src/locales/${language}.json`));
  const missing = [...used].filter(([message]) => !catalog[message]);
  assert.equal(
    missing.length,
    0,
    `add to src/locales/${language}.json:\n${missing.map(([message, at]) => `  ${JSON.stringify(message)}: "",  // ${at}`).join('\n')}`,
  );
  const unused = Object.keys(catalog).filter((message) => !used.has(message));
  assert.deepEqual(unused, [], `remove from src/locales/${language}.json`);
  for (const [message, translation] of Object.entries(catalog)) {
    assert.deepEqual(placeholders(translation), placeholders(message), `${language}: ${message}`);
  }
}

// What the build does to a literal, and what it leaves alone.
assert.equal(compiled("return '已保存';"), 'return __t("已保存");');
assert.equal(compiled('f(`共 ${n + 1} 篇`)'), 'f(__t("共 {0} 篇", n + 1))');
assert.equal(
  compiled('<b title="关">共 <i>{n}</i> 篇</b>'),
  '<b title={__t("关")}>{__x("共 {0} 篇", <i>{n}</i>)}</b>',
);
assert.equal(
  compiled('<p>\n  长句\n  换行{" "}\n  {a}\n</p>'),
  '<p>{__x("长句 换行 {0}", a)}\n\n\n\n</p>',
);
for (const data of [
  "if (kind === '表') go();",
  "const a = { '表': 1 };",
  "text.startsWith('续');",
  "type A = '表' | '图';",
  "// i18n-ignore\nconst a = '表';",
]) {
  assert.equal(compiled(data), data, 'compared, matched, keyed or marked text is data');
}

// Chinese needs no catalog.
assert.equal(t('共 {0} 篇', 2), '共 2 篇');
assert.equal(serverText('论文不存在'), '论文不存在');

installCatalogs(
  'en',
  { '共 {0} 篇': '{0} {0:paper|papers}', '{0} 的 {1}': '{1} of {0}', '，': ', ', 图: 'Figure' },
  {
    论文不存在: 'The paper does not exist',
    '第 {0} 页失败：{1}': 'Page {0} failed: {1}',
    '提交 {0} 个任务': 'Submit {0} tasks',
    '（其中 {0} 个重复）': ' ({0} duplicates)',
  },
);
assert.equal(t('共 {0} 篇', 1), '1 paper');
assert.equal(t('共 {0} 篇', 3), '3 papers');
assert.equal(t('没有翻译 {0}', 'x'), '没有翻译 x');
assert.equal(x('共 {0} 篇', 3), '3 papers', 'text alone stays a string');
assert.equal(x('共 {0} 篇', false), ' papers', 'what React does not draw is not written out');
const element = x('{0} 的 {1}', { type: 'b' }, '标题');
assert.deepEqual(element.props.children, ['', '标题', ' of ', { type: 'b' }, '']);

assert.equal(serverText('第 3 页失败：论文不存在'), 'Page 3 failed: The paper does not exist');
assert.equal(serverText('提交 2 个任务（其中 1 个重复）'), 'Submit 2 tasks (1 duplicates)');
assert.equal(serverText('论文不存在，论文不存在').split(', ').length, 2);
assert.equal(serverText('从未见过的消息'), '从未见过的消息');
assert.deepEqual(
  localizeResponse({
    title: '论文不存在',
    error: '论文不存在',
    jobs: [{ warnings: ['论文不存在'] }],
  }),
  {
    title: '论文不存在',
    error: 'The paper does not exist',
    jobs: [{ warnings: ['The paper does not exist'] }],
  },
  'only fields that carry server messages are translated; a title is the user’s',
);

assert.equal(resolveLocale('ja', ['zh-CN']), 'ja');
assert.equal(resolveLocale('system', ['fr-FR', 'zh-TW']), 'zh');
assert.equal(resolveLocale('system', ['fr-FR']), 'en');

console.log(`Interface language passed: ${used.size} texts in English and Japanese`);
