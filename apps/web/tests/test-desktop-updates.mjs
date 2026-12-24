import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import ts from 'typescript';
import * as desktop from '../src/app/desktop-updates.ts';

const { updateToolbarLabel } = desktop;

const state = { mode: 'auto', phase: 'idle', version: '1.0.0', percent: 40, error: null };
assert.equal(updateToolbarLabel(null), null, 'nothing in a browser');
for (const phase of ['idle', 'checking', 'latest', 'error']) {
  assert.equal(updateToolbarLabel({ ...state, phase }), null, `${phase} stays quiet`);
}
assert.equal(updateToolbarLabel({ ...state, phase: 'available' }), '有新版本');
assert.equal(updateToolbarLabel({ ...state, phase: 'downloading' }), '下载中 40%');

// The panel, rendered with the real Markdown view and stand-ins for the layout pieces.
const require = createRequire(import.meta.url);
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
function load(path, modules) {
  const code = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const module = { exports: {} };
  const resolve = (name) => (name.endsWith('.css') ? {} : (modules[name] ?? require(name)));
  new Function('exports', 'module', 'require', code)(module.exports, module, resolve);
  return module.exports;
}
const { RichMarkdownView } = load('../src/ui/RichMarkdownView.tsx', {
  './MathView': {
    MathView: () => null,
    tokenizeInlineMath: (value) => [{ kind: 'text', value }],
  },
});
let action = null;
const box = ({ children, title, action: shownAction }) => {
  if (shownAction) action = shownAction;
  return React.createElement('div', null, title, shownAction, children);
};
let shown = state;
const installs = [];
const { UpdatePanel } = load('../src/app/UpdatePanel.tsx', {
  '../ui': { NoticeBanner: box, SectionBlock: box, SurfaceCard: box, RichMarkdownView },
  './desktop-updates': {
    ...desktop,
    desktopUpdates: () => ({ install: async () => installs.push('install') }),
    useDesktopUpdate: () => shown,
  },
});
const render = (patch) => {
  shown = { ...state, ...patch };
  return renderToStaticMarkup(React.createElement(UpdatePanel));
};

const notes =
  '### 新增\n- **在线更新**：先看说明再下载\n\n<img src=x onerror=alert(1)> [坏](javascript:alert(1)) [好](https://moxunzhi.com)';
for (const mode of ['auto', 'manual']) {
  for (const phase of ['available', 'downloading', 'ready']) {
    const markup = render({ mode, phase, releaseNotes: notes });
    assert.ok(markup.includes('更新说明'), `${mode} ${phase} shows the notes`);
    assert.match(markup, /<h3[^>]*>新增<\/h3>/);
    assert.match(markup, /<li[^>]*>.*<strong[^>]*>在线更新<\/strong>/s);
    assert.ok(!/<img|<script/i.test(markup) && markup.includes('&lt;img'), 'raw HTML stays text');
    assert.ok(!markup.includes('href="javascript:'), 'a javascript: link is never a link');
    assert.ok(markup.includes('href="https://moxunzhi.com/"'));
  }
}
for (const phase of ['idle', 'checking', 'latest', 'installing', 'error']) {
  assert.ok(!render({ phase, releaseNotes: notes }).includes('更新说明'), `${phase} has no notes`);
}
for (const releaseNotes of [null, undefined, '', '  \n ']) {
  const markup = render({ phase: 'available', releaseNotes });
  assert.ok(markup.includes('已发布'), 'the panel itself is still there');
  assert.ok(
    !markup.includes('更新说明'),
    `an old feed without notes (${releaseNotes}) adds nothing`,
  );
}
// The desktop shell asks “stay / leave” when a page has changes it could not save; the panel itself
// does not ask first (#90).
globalThis.window = new EventTarget();
window.addEventListener('beforeunload', (event) => event.preventDefault());
render({ phase: 'ready' });
assert.equal(action.props.children, '重启并安装');
action.props.onClick();
assert.deepEqual(installs, ['install'], 'a page with unsaved changes still gets to the shell');

console.log('Desktop update checks passed');
