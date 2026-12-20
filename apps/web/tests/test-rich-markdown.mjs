import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const richMdRaw = readFileSync(new URL('../src/ui/RichMarkdownView.tsx', import.meta.url), 'utf8');
const mathViewRaw = readFileSync(new URL('../src/ui/MathView.tsx', import.meta.url), 'utf8');
const latexValidateRaw = readFileSync(
  new URL('../src/ui/latex-validate.ts', import.meta.url),
  'utf8',
);
const piAgentRaw = readFileSync(new URL('../src/agent/PiAgentDrawer.tsx', import.meta.url), 'utf8');
const uiIndexRaw = readFileSync(new URL('../src/ui/index.ts', import.meta.url), 'utf8');

// Zero-trust & code quality static invariants
assert.equal(
  richMdRaw.includes('dangerouslySetInnerHTML'),
  false,
  'RichMarkdownView must never use dangerouslySetInnerHTML',
);
assert.equal(
  richMdRaw.includes('@ts-ignore'),
  false,
  'RichMarkdownView must not suppress TypeScript checks with @ts-ignore',
);
assert.equal(piAgentRaw.includes('@ts-ignore'), false, 'PiAgentDrawer must not use @ts-ignore');
assert.ok(
  uiIndexRaw.includes('RichMarkdownView') &&
    uiIndexRaw.includes('parseRichMarkdownBlocks') &&
    uiIndexRaw.includes('parseRichInlineTokens'),
  'ui/index.ts must re-export RichMarkdownView and pure AST parsers',
);

function transpileCjs(sourceText, isTsx = true) {
  return ts.transpileModule(sourceText, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      ...(isTsx ? { jsx: ts.JsxEmit.ReactJSX } : {}),
    },
  }).outputText;
}

const jsx = (type, props, key) => ({ type, props, key });
const reactMock = {
  useMemo: (fn) => fn(),
  useEffect: () => {},
  useRef: () => ({ current: null }),
};
const jsxRuntimeMock = {
  jsx,
  jsxs: jsx,
  Fragment: 'fragment',
};

function loadModule(compiledCode, requireFn) {
  const modExports = {};
  const moduleObj = { exports: modExports };
  const runner = new Function('exports', 'module', 'require', compiledCode);
  runner(modExports, moduleObj, requireFn);
  return moduleObj.exports;
}

const latexValidateExports = loadModule(transpileCjs(latexValidateRaw, false), () => ({}));

const mathViewExports = loadModule(transpileCjs(mathViewRaw, true), (spec) => {
  if (spec === 'react') return reactMock;
  if (spec === 'react/jsx-runtime') return jsxRuntimeMock;
  if (spec === 'katex') return { default: { render: () => {} }, render: () => {} };
  if (spec === 'katex/dist/katex.min.css') return {};
  if (spec === './latex-validate') return latexValidateExports;
  if (spec === './latex-macros') return { useLatexMacros: () => latexValidateExports.KATEX_MACROS };
  throw new Error(`Unexpected import in MathView: ${spec}`);
});

function MathViewStub(props) {
  return { type: 'MathView', props };
}

const richMdExports = loadModule(transpileCjs(richMdRaw, true), (spec) => {
  if (spec === 'react') return reactMock;
  if (spec === 'react/jsx-runtime') return jsxRuntimeMock;
  if (spec === './MathView') {
    return {
      MathView: MathViewStub,
      tokenizeInlineMath: mathViewExports.tokenizeInlineMath,
    };
  }
  if (spec === './rich-markdown.css') return {};
  throw new Error(`Unexpected import in RichMarkdownView: ${spec}`);
});

const { RichMarkdownView, parseRichMarkdownBlocks, parseRichInlineTokens, sanitizeMarkdownHref } =
  richMdExports;

function collectElements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(collectElements);
  const resolved = typeof node.type === 'function' ? node.type(node.props) : node;
  if (resolved !== node) return collectElements(resolved);
  return [node, ...collectElements(node.props?.children)];
}

function textContent(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (Array.isArray(node)) return node.map(textContent).join('');
  if (typeof node !== 'object') return String(node);
  if (typeof node.type === 'function') return textContent(node.type(node.props));
  return textContent(node.props?.children);
}

// 1. Headings (# to ####) & horizontal rules
const headingBlocks = parseRichMarkdownBlocks(
  '# 一级标题\n## 二级 **加粗**\n### 三级标题\n#### 四级标题\n##### 五级降级为四级\n\n---\n\n正文段落',
);
assert.equal(headingBlocks[0].type, 'heading');
assert.equal(headingBlocks[0].level, 1);
assert.equal(headingBlocks[1].level, 2);
assert.equal(headingBlocks[1].tokens[1].type, 'bold');
assert.equal(headingBlocks[2].level, 3);
assert.equal(headingBlocks[3].level, 4);
assert.equal(headingBlocks[4].level, 4);
assert.equal(headingBlocks[5].type, 'hr');
assert.equal(headingBlocks[6].type, 'paragraph');

// 2. Unordered & ordered lists with nested items up to 2 levels + loose list continuity
const listMd = [
  '- 顶层条目一',
  '  - 二级子项 A',
  '    1. 三级有序子项 1',
  '    2. 三级有序子项 2',
  '  - 二级子项 B',
  '',
  '- 顶层条目二',
  '',
  '3. 有序起点三',
  '4. 有序起点四',
].join('\n');
const listBlocks = parseRichMarkdownBlocks(listMd);
assert.equal(listBlocks.length, 2);
assert.equal(listBlocks[0].type, 'list');
assert.equal(listBlocks[0].ordered, false);
assert.equal(listBlocks[0].items.length, 2, 'loose unordered items remain in one list');
assert.equal(listBlocks[0].items[0].children.length, 1);
assert.equal(listBlocks[0].items[0].children[0].items.length, 2);
const level2List = listBlocks[0].items[0].children[0].items[0].children[0];
assert.equal(level2List.ordered, true);
assert.equal(level2List.items.length, 2);
assert.equal(listBlocks[1].type, 'list');
assert.equal(listBlocks[1].ordered, true);
assert.equal(listBlocks[1].start, 3);

// 3. Blockquotes
const quoteBlocks = parseRichMarkdownBlocks('> 核心假设：参考 [p.6]\n> - 条件一\n> - 条件二');
assert.equal(quoteBlocks.length, 1);
assert.equal(quoteBlocks[0].type, 'blockquote');
assert.equal(quoteBlocks[0].blocks[0].type, 'paragraph');
assert.equal(quoteBlocks[0].blocks[1].type, 'list');

// 4. Fenced code blocks: closed & unclosed streaming fences
const closedFence = parseRichMarkdownBlocks('```python\ndef solve(x):\n    return x + 1\n```');
assert.deepEqual(closedFence, [
  {
    type: 'code_block',
    language: 'python',
    code: 'def solve(x):\n    return x + 1',
    closed: true,
  },
]);

const streamingFence = parseRichMarkdownBlocks(
  'Here is code:\n```typescript\nconst a = 42;\nconst b =',
);
assert.equal(streamingFence.length, 2);
assert.deepEqual(streamingFence[1], {
  type: 'code_block',
  language: 'typescript',
  code: 'const a = 42;\nconst b =',
  closed: false,
});
const streamingTree = RichMarkdownView({ content: '```ts\nconst streaming = true;' });
const streamingEls = collectElements(streamingTree);
assert.ok(
  streamingEls.some((el) => el.props?.className === 'rich-md-code-streaming'),
  'unclosed streaming code block should indicate active streaming without crashing',
);

// 5. Display & inline math tokens + currency exclusion
const mathBlocks = parseRichMarkdownBlocks(
  '$$\n\\mathcal{L}(\\theta) = \\sum_{i=1}^{N} x_i^2\n$$\n\n\\[ E = mc^2 \\]',
);
assert.equal(mathBlocks.length, 2);
assert.deepEqual(mathBlocks[0], {
  type: 'math_block',
  tex: '\\mathcal{L}(\\theta) = \\sum_{i=1}^{N} x_i^2',
  closed: true,
});
assert.deepEqual(mathBlocks[1], {
  type: 'math_block',
  tex: 'E = mc^2',
  closed: true,
});

const inlineMathTokens = parseRichInlineTokens(
  '预算为 $50 或 $100，但误差满足 $\\epsilon < 10^{-3}$ 且 \\(a + b = c\\)，标识 paper_id 保持原样。',
);
const extractedMath = inlineMathTokens.filter((t) => t.type === 'math');
assert.deepEqual(extractedMath, [
  { type: 'math', tex: '\\epsilon < 10^{-3}' },
  { type: 'math', tex: 'a + b = c' },
]);
assert.ok(
  inlineMathTokens.some((t) => t.type === 'text' && t.value.includes('$50 或 $100')),
  'plain currency values like $50 and $100 must not be parsed as LaTeX math',
);
assert.ok(
  inlineMathTokens.some((t) => t.type === 'text' && t.value.includes('paper_id')),
  'snake_case identifiers like paper_id must not be mangled',
);

// 6. GFM pipe tables (including inline formatting, code pipes, and alignment)
const tableMd = [
  '| 模型 | 参数量 | 核心指标 |',
  '| :--- | :---: | ---: |',
  '| **Baseline** | `a | b` | $91.2\\%$ [Table 2] |',
  '| Ours | 7B | 94.8% [p.6] |',
].join('\n');
const tableBlocks = parseRichMarkdownBlocks(tableMd);
assert.equal(tableBlocks.length, 1);
assert.equal(tableBlocks[0].type, 'table');
assert.deepEqual(tableBlocks[0].alignments, ['left', 'center', 'right']);
assert.equal(tableBlocks[0].headers.length, 3);
assert.equal(tableBlocks[0].rows.length, 2);
assert.equal(tableBlocks[0].rows[0][1][0].type, 'code');
assert.equal(tableBlocks[0].rows[0][1][0].value, 'a | b');

const tableTree = RichMarkdownView({ content: tableMd });
const tableEls = collectElements(tableTree);
assert.ok(tableEls.some((el) => el.type === 'div' && el.props?.className === 'rich-md-table-wrap'));
assert.ok(tableEls.some((el) => el.type === 'table'));
assert.equal(tableEls.filter((el) => el.type === 'th').length, 3);
assert.equal(tableEls.filter((el) => el.type === 'td').length, 6);

// 7. XSS & unsafe URL scheme rejection
for (const unsafe of [
  'javascript:alert(1)',
  'JAVASCRIPT:alert(document.cookie)',
  '  javascript:void(0)  ',
  'java\nscript:alert(1)',
  'data:text/html,<script>alert(1)</script>',
  'vbscript:msgbox(1)',
  'file:///etc/passwd',
  '//evil.example.com/payload',
]) {
  assert.equal(sanitizeMarkdownHref(unsafe), null, `must reject unsafe href: ${unsafe}`);
}
assert.equal(
  sanitizeMarkdownHref('https://arxiv.org/abs/2501.00001'),
  'https://arxiv.org/abs/2501.00001',
);
assert.equal(sanitizeMarkdownHref('http://example.com/paper'), 'http://example.com/paper');

const xssMd =
  '安全链接 [arXiv 原文](https://arxiv.org/abs/2401.12345) 与恶意链接 [点击执行](javascript:alert(1)) 及 [数据注入](data:text/html,<h1>x</h1>)';
const xssTree = RichMarkdownView({ content: xssMd });
const anchors = collectElements(xssTree).filter((el) => el.type === 'a');
assert.equal(anchors.length, 1, 'only http/https links may render as <a>');
assert.equal(anchors[0].props.href, 'https://arxiv.org/abs/2401.12345');
assert.equal(anchors[0].props.target, '_blank');
assert.equal(anchors[0].props.rel, 'noopener noreferrer');
assert.ok(
  textContent(xssTree).includes('点击执行') && !textContent(xssTree).includes('javascript:'),
  'unsafe links degrade cleanly to harmless label text',
);

// 7b. Autolinks <https://…> pass the same sanitizer; other schemes stay literal text
const autoTree = RichMarkdownView({
  content:
    '- **官网**：<https://moxunzhi.com>。\n\n不执行 <javascript:alert(1)>，也不认 <ftp://x.org>',
});
const autoAnchors = collectElements(autoTree).filter((el) => el.type === 'a');
assert.equal(autoAnchors.length, 1, 'only the http(s) autolink renders as <a>');
assert.equal(autoAnchors[0].props.href, 'https://moxunzhi.com/');
assert.equal(autoAnchors[0].props.rel, 'noopener noreferrer');
assert.equal(textContent(autoAnchors[0]), 'https://moxunzhi.com', 'shown without angle brackets');
assert.ok(textContent(autoTree).includes('官网：https://moxunzhi.com。'));
assert.ok(textContent(autoTree).includes('<javascript:alert(1)>'));
assert.ok(textContent(autoTree).includes('<ftp://x.org>'));
assert.deepEqual(
  parseRichInlineTokens('<https://a.org/x_y*z*>'),
  [
    {
      type: 'link',
      label: 'https://a.org/x_y*z*',
      href: 'https://a.org/x_y*z*',
      children: [{ type: 'text', value: 'https://a.org/x_y*z*' }],
    },
  ],
  'the URL text is not parsed as emphasis',
);
assert.deepEqual(parseRichInlineTokens('<https://a.org/ b>'), [
  { type: 'text', value: '<https://a.org/ b>' },
]);
assert.deepEqual(
  parseRichInlineTokens('**<https://a.org/a**b>**'),
  [
    {
      type: 'bold',
      children: [
        {
          type: 'link',
          label: 'https://a.org/a**b',
          href: 'https://a.org/a**b',
          children: [{ type: 'text', value: 'https://a.org/a**b' }],
        },
      ],
    },
  ],
  'a delimiter inside an autolink does not close the emphasis around it',
);
assert.deepEqual(
  parseRichInlineTokens('\\<https://a.org>'),
  [{ type: 'text', value: '<https://a.org>' }],
  'an escaped < keeps the autolink literal',
);

// 8. Interactive Citation & Material Reference Chips
const citeMd =
  '参见 [p.6]、[P.6]、[p. 6-8]、[第6页]，以及 [Table 2]、[Fig. 3]、[Figure 1]、[Eq. 4]、[表 2]、[图 3]、[公式 4] 与 @Table2 / @Fig3（邮箱 contact@fig3.org 不触发）。';
const citeTokens = parseRichInlineTokens(citeMd).filter((t) => t.type === 'citation');
assert.deepEqual(
  citeTokens,
  [
    { type: 'citation', kind: 'page', page: 6, label: 'p.6' },
    { type: 'citation', kind: 'page', page: 6, label: 'P.6' },
    { type: 'citation', kind: 'page', page: 6, label: 'p. 6-8' },
    { type: 'citation', kind: 'page', page: 6, label: '第6页' },
    { type: 'citation', kind: 'material', label: 'Table 2' },
    { type: 'citation', kind: 'material', label: 'Fig. 3' },
    { type: 'citation', kind: 'material', label: 'Figure 1' },
    { type: 'citation', kind: 'material', label: 'Eq. 4' },
    { type: 'citation', kind: 'material', label: '表 2' },
    { type: 'citation', kind: 'material', label: '图 3' },
    { type: 'citation', kind: 'material', label: '公式 4' },
    { type: 'citation', kind: 'material', label: 'Table2' },
    { type: 'citation', kind: 'material', label: 'Fig3' },
  ],
  'all English/Chinese page and figure/table/equation citations should parse accurately without matching emails',
);

// Without onCitationClick -> semantic <span>
const passiveCiteTree = RichMarkdownView({ content: '证据在 [p.6] 与 [Table 2]。' });
const passiveChips = collectElements(passiveCiteTree).filter((el) =>
  String(el.props?.className || '').includes('rich-md-cite-chip'),
);
assert.equal(passiveChips.length, 2);
assert.ok(passiveChips.every((el) => el.type === 'span'));

// With onCitationClick -> semantic <button type="button">
const clickedCitations = [];
const activeCiteTree = RichMarkdownView({
  content: '证据在 [p.6] 与 [Table 2]。',
  onCitationClick: (cite) => clickedCitations.push(cite),
});
const activeChips = collectElements(activeCiteTree).filter((el) =>
  String(el.props?.className || '').includes('rich-md-cite-chip'),
);
assert.equal(activeChips.length, 2);
assert.ok(activeChips.every((el) => el.type === 'button' && el.props.type === 'button'));
activeChips[0].props.onClick();
activeChips[1].props.onClick();
assert.deepEqual(clickedCitations, [
  { kind: 'page', page: 6, label: 'p.6' },
  { kind: 'material', label: 'Table 2' },
]);

// 9. Inline emphasis nesting (**bold *italic* ~~strike~~**)
const emphasisTokens = parseRichInlineTokens(
  '这是 **加粗含 *斜体* 与 ~~删除线~~ 及 $x * y$** 文本',
);
assert.equal(emphasisTokens[1].type, 'bold');
assert.ok(emphasisTokens[1].children.some((c) => c.type === 'italic'));
assert.ok(emphasisTokens[1].children.some((c) => c.type === 'strike'));
assert.ok(emphasisTokens[1].children.some((c) => c.type === 'math' && c.tex === 'x * y'));

// 10. PiAgentDrawer wiring contracts
assert.ok(
  piAgentRaw.includes('<RichMarkdownView') && piAgentRaw.includes('onCitationClick='),
  'PiAgentDrawer must render assistant replies through RichMarkdownView with citation handling',
);
assert.ok(
  piAgentRaw.includes("res.proposal.action_type === 'build_object_canvas'") &&
    piAgentRaw.includes("new CustomEvent('xuntu:reading-guide-updated'"),
  'PiAgentDrawer confirmProposal must dispatch xuntu:reading-guide-updated when object canvas or paper guide updates',
);

console.log(
  'RichMarkdownView AST, streaming fences, GFM tables, KaTeX tokens, XSS link rejection & citation chips passed.',
);
