import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const source = ts.transpileModule(
  readFileSync(new URL('../src/library/PaperParsing.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
const settle = () => new Promise((resolve) => setImmediate(resolve));
function elements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(elements);
  return [node, ...elements(node.props?.children)];
}
function content(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (Array.isArray(node)) return node.map(content).join('');
  if (typeof node !== 'object') return String(node);
  return content(node.props?.children);
}
function mountParsing(initialPaper, settingsOverrides = {}) {
  let paper = initialPaper;
  let cursor = 0;
  let effects = [];
  let changes = 0;
  const slots = [];
  const requests = [];
  const exports = {};
  const jsx = (type, props) => ({ type, props });
  runInNewContext(source, {
    exports,
    AbortController,
    require: (name) => {
      if (name === 'react')
        return {
          useState(initial) {
            const index = cursor++;
            if (!(index in slots)) slots[index] = initial;
            return [slots[index], (value) => (slots[index] = value)];
          },
          useEffect(effect, dependencies) {
            const index = cursor++;
            if (slots[index]?.dependencies.every((value, i) => Object.is(value, dependencies[i])))
              return;
            effects.push(() => {
              slots[index]?.cleanup?.();
              slots[index] = { dependencies, cleanup: effect() };
            });
          },
        };
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
      if (name === './LibraryDialog') return { LibraryDialog: 'dialog-stub' };
      if (name === '../app/api')
        return {
          api: async (path, options) => {
            requests.push({ path, ...options });
            return {
              values: {
                parser_mode: 'local_vlm',
                vlm_url: 'http://127.0.0.1:11434/v1',
                vlm_model: 'qwen2.5vl:7b',
                ...settingsOverrides,
              },
            };
          },
        };
      throw new Error(`Unexpected parsing dialog dependency ${name}`);
    },
  });
  return {
    requests,
    changes: () => changes,
    render(nextPaper = paper) {
      paper = nextPaper;
      cursor = 0;
      effects = [];
      const tree = exports.PaperParsing({ paper, onChanged: () => (changes += 1) });
      effects.forEach((effect) => effect());
      return elements(tree);
    },
    unmount() {
      slots.forEach((slot) => slot?.cleanup?.());
    },
  };
}
const ready = {
  id: 'paper-one',
  title: 'A parsed paper',
  page_count: 15,
  state: 'ready',
  parser_provider: 'metrail',
  parse_service_url: 'http://original-parser.test',
  parse_uncertain: false,
  error: null,
};
const button = (nodes, text) =>
  nodes.find((node) => node.type === 'button' && content(node) === text);
async function open(screen, entry) {
  button(screen.render(), entry).props.onClick();
  screen.render();
  await settle();
  return screen.render();
}

const screen = mountParsing(ready);
assert.equal(screen.requests.length, 0);
let nodes = await open(screen, '解析状态');
assert.equal(button(nodes, '解析状态').props['aria-label'], '解析状态：A parsed paper');
const dialog = nodes.find((node) => node.type === 'dialog-stub');
assert.equal(dialog.props.title, '文档解析');
assert.equal(dialog.props.className, 'paper-parse-dialog');
assert.match(content(dialog), /15 页 · 解析完成/);
assert.match(content(dialog), /http:\/\/original-parser.test/);
assert.doesNotMatch(content(dialog), /预览解析原文|新建抽取|发送文本并抽取|论文发现/);
assert.deepEqual(
  nodes.filter((node) => node.type === 'a').map((node) => node.props.href),
  [
    '/api/papers/paper-one/parse-result?format=markdown',
    '/api/papers/paper-one/parse-result?format=jsonl',
    '/api/papers/paper-one/parse-result?format=structure',
  ],
);
assert.deepEqual(
  screen.requests.map((request) => request.path),
  ['/settings'],
  'opening parsing status loads no source preview or extraction data',
);
assert.equal(
  nodes.some((node) => node.type === 'iframe' || node.type === 'canvas'),
  false,
);
screen.unmount();
assert.equal(screen.requests[0].signal.aborted, true);

const legacy = mountParsing({ ...ready, parser_provider: 'mineru' });
nodes = await open(legacy, '解析状态');
assert.equal(
  nodes.some((node) => node.type === 'a'),
  false,
  'downloads require metrail artifacts',
);
assert.match(content(nodes[0]), /mineru 解析结果/);
legacy.unmount();

const failed = {
  ...ready,
  parser_provider: 'local_vlm',
  state: 'error',
  error: 'Rate limited',
};
const retry = mountParsing(failed);
nodes = await open(retry, '解析失败');
assert.equal(button(nodes, '重试解析').props.disabled, false);
assert.ok(nodes.some((node) => node.props.role === 'alert' && /Rate limited/.test(content(node))));
button(nodes, '重试解析').props.onClick();
await settle();
const request = retry.requests.find((item) => item.method === 'POST');
assert.equal(request.path, '/papers/paper-one/parse');
assert.deepEqual(JSON.parse(request.body), { retry: true });
assert.equal(retry.changes(), 1);
nodes = retry.render({ ...failed, state: 'parsing', error: null });
assert.match(content(nodes[0]), /任务已保存，页面会自动更新状态/);
assert.equal(button(nodes, '重试解析'), undefined, 'active tasks cannot be resubmitted');
await settle();
retry.unmount();

const vlmReady = mountParsing({
  ...ready,
  parser_provider: 'local_vlm',
  parse_service_url: 'http://127.0.0.1:11434/v1',
  parse_provenance: { backend: 'qwen2.5vl:7b', protocol: 'metrail-source@1' },
});
nodes = await open(vlmReady, '解析状态');
assert.deepEqual(
  nodes.filter((node) => node.type === 'a').map((node) => node.props.href),
  [
    '/api/papers/paper-one/parse-result?format=markdown',
    '/api/papers/paper-one/parse-result?format=jsonl',
    '/api/papers/paper-one/parse-result?format=structure',
  ],
);
assert.match(content(nodes[0]), /VLM 视觉解析/);
button(nodes, '用当前配置重新解析').props.onClick();
await settle();
const forceReq = vlmReady.requests.find((item) => item.method === 'POST');
assert.deepEqual(JSON.parse(forceReq.body), { retry: false, force: true });
vlmReady.unmount();

const running = mountParsing({
  ...ready,
  state: 'parsing',
  parse_progress: { phase: 'vlm_parse', done: 4, total: 10 },
});
nodes = await open(running, '解析中 4/10');
assert.match(content(nodes[0]), /4 \/ 10 页/);
button(nodes, '取消解析').props.onClick();
await settle();
assert.ok(running.requests.some((item) => item.path === '/papers/paper-one/parse/cancel'));
running.unmount();

const cloudReady = mountParsing(
  {
    ...ready,
    parser_provider: 'cloud_parse',
    parse_service_url: 'https://cloud.example.com',
    parse_provenance: { backend: 'cloud_cache', protocol: 'metrail-source@1' },
  },
  {
    parser_mode: 'cloud_hybrid',
    cloud_parse_url: 'https://cloud.example.com',
    cloud_upload_on_miss: false,
  },
);
nodes = await open(cloudReady, '解析状态');
assert.match(content(nodes[0]), /云端哈希核验解析（cloud_cache）/);
assert.match(content(nodes[0]), /云端判重 \+ VLM/);
assert.deepEqual(
  nodes.filter((node) => node.type === 'a').map((node) => node.props.href),
  [
    '/api/papers/paper-one/parse-result?format=markdown',
    '/api/papers/paper-one/parse-result?format=jsonl',
    '/api/papers/paper-one/parse-result?format=structure',
  ],
);
cloudReady.unmount();

const cloudLookupActive = mountParsing(
  {
    ...ready,
    state: 'parsing',
    parser_provider: 'cloud_hybrid',
    parse_service_url: 'https://cloud.example.com',
    parse_progress: { phase: 'cloud_lookup', done: 0, total: 15 },
  },
  {
    parser_mode: 'cloud_hybrid',
    cloud_parse_url: 'https://cloud.example.com',
  },
);
nodes = await open(cloudLookupActive, '解析中 0/15');
assert.match(content(nodes[0]), /云端 SHA-256 缓存核对/);
assert.match(content(nodes[0]), /0 \/ 15 页/);
cloudLookupActive.unmount();

// Without a cloud address (#107): "cloud only" has nowhere to go; the other mode names the model.
const imported = { ...ready, state: 'imported', parser_provider: null, parse_service_url: null };
const nowhere = mountParsing(imported, { parser_mode: 'cloud_only' });
nodes = await open(nowhere, '解析文档');
assert.match(content(nodes[0]), /目标服务：尚未配置，请先打开顶部设置/);
assert.equal(button(nodes, '启动云端判重解析').props.disabled, true);
nowhere.unmount();
const modelOnly = mountParsing(imported, { parser_mode: 'cloud_hybrid' });
nodes = await open(modelOnly, '解析文档');
assert.match(content(nodes[0]), /目标服务：http:\/\/127\.0\.0\.1:11434\/v1 \(qwen2\.5vl:7b\)/);
assert.equal(button(nodes, '启动 VLM 视觉解析').props.disabled, false);
modelOnly.unmount();

console.log(
  'Parsing dialog: status-only surface, local_vlm, cloud_parse, cloud_lookup, cancel, progress and guarded retry preserved',
);
