import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import ts from 'typescript';

const sourcePath = path.resolve(import.meta.dirname, '../src/app/clipboard.ts');
const transpiled = ts.transpileModule(fs.readFileSync(sourcePath, 'utf8'), {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;

function loadClipboard(globals) {
  const mod = { exports: {} };
  const sandbox = {
    module: mod,
    exports: mod.exports,
    Blob,
    Promise,
    Error,
    ...globals,
  };
  vm.runInNewContext(transpiled, sandbox, { filename: sourcePath });
  return mod.exports;
}

function makeFakeDom({ openDialogs = [], execCopyResult = true } = {}) {
  let copiedValue = null;
  let lastMountedParent = null;
  const makeContainer = (name) => ({
    name,
    children: [],
    appendChild(el) {
      this.children.push(el);
      lastMountedParent = name;
      el._parent = this;
    },
  });
  const body = makeContainer('body');
  const dialogs = openDialogs.map((name) => makeContainer(name));

  const document = {
    body,
    activeElement: null,
    querySelectorAll(selector) {
      return selector === 'dialog[open]' ? dialogs : [];
    },
    createElement() {
      const el = {
        value: '',
        style: {},
        attrs: {},
        selected: false,
        setAttribute(k, v) {
          this.attrs[k] = v;
        },
        focus() {},
        select() {
          this.selected = true;
          copiedValue = this.value;
        },
        setSelectionRange() {},
        remove() {
          if (this._parent) {
            this._parent.children = this._parent.children.filter((c) => c !== this);
          }
        },
      };
      return el;
    },
    execCommand(cmd) {
      return cmd === 'copy' ? execCopyResult : false;
    },
  };
  return {
    document,
    getCopiedValue: () => copiedValue,
    getLastMountedParent: () => lastMountedParent,
    body,
    dialogs,
  };
}

// 1. Secure context uses navigator.clipboard.writeText.
{
  let written = '';
  const { copyTextToClipboard } = loadClipboard({
    navigator: {
      clipboard: {
        writeText: async (text) => {
          written = text;
        },
      },
    },
    document: makeFakeDom().document,
  });
  const ok = await copyTextToClipboard('@article{test2026}');
  assert.equal(ok, true);
  assert.equal(written, '@article{test2026}');
}

// 2. HTTP LAN origin (navigator.clipboard undefined) falls back to execCommand('copy').
{
  const dom = makeFakeDom({ execCopyResult: true });
  const { copyTextToClipboard } = loadClipboard({
    navigator: {},
    document: dom.document,
  });
  const ok = await copyTextToClipboard('@misc{lan2026,\n  title = {LAN Paper},\n}');
  assert.equal(ok, true);
  assert.equal(dom.getLastMountedParent(), 'body');
  assert.equal(dom.getCopiedValue(), '@misc{lan2026,\n  title = {LAN Paper},\n}');
  assert.equal(dom.body.children.length, 0);
}

// 3. Open modal <dialog> mounts fallback textarea inside topmost dialog to bypass inertness.
{
  const dom = makeFakeDom({ openDialogs: ['dialog-1', 'dialog-2'], execCopyResult: true });
  const { copyTextToClipboard } = loadClipboard({
    navigator: {},
    document: dom.document,
  });
  const ok = await copyTextToClipboard('inside modal');
  assert.equal(ok, true);
  assert.equal(dom.getLastMountedParent(), 'dialog-2');
  assert.equal(dom.dialogs[1].children.length, 0);
}

// 4. Async fetch-then-copy preserves gesture via ClipboardItem(Promise<Blob>) when supported.
{
  let wroteItem = null;
  class FakeClipboardItem {
    constructor(data) {
      this.data = data;
    }
  }
  const { copyAsyncTextToClipboard } = loadClipboard({
    ClipboardItem: FakeClipboardItem,
    navigator: {
      clipboard: {
        write: async (items) => {
          const blob = await items[0].data['text/plain'];
          wroteItem = await blob.text();
        },
      },
    },
    document: makeFakeDom().document,
  });
  const res = await copyAsyncTextToClipboard(async () => '@inproceedings{async2026}');
  assert.equal(res.copied, true);
  assert.equal(res.text, '@inproceedings{async2026}');
  assert.equal(wroteItem, '@inproceedings{async2026}');
}

// 5. Async fetch-then-copy on HTTP LAN falls back cleanly and surfaces real fetch errors.
{
  const dom = makeFakeDom({ execCopyResult: true });
  const { copyAsyncTextToClipboard } = loadClipboard({
    navigator: {},
    document: dom.document,
  });
  const res = await copyAsyncTextToClipboard(async () => '@article{lan_batch}');
  assert.equal(res.copied, true);
  assert.equal(dom.getCopiedValue(), '@article{lan_batch}');

  await assert.rejects(
    () =>
      copyAsyncTextToClipboard(async () => {
        throw new Error('导出 BibTeX 失败 (500)');
      }),
    /导出 BibTeX 失败 \(500\)/,
  );
}

// 6. Never lies when both Clipboard API and execCommand fail.
{
  const dom = makeFakeDom({ execCopyResult: false });
  const { copyTextToClipboard } = loadClipboard({
    navigator: {
      clipboard: {
        writeText: async () => {
          throw new Error('NotAllowedError');
        },
      },
    },
    document: dom.document,
  });
  const ok = await copyTextToClipboard('blocked');
  assert.equal(ok, false);
}

console.log('clipboard tests passed');
