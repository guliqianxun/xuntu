import assert from 'node:assert/strict';
import { globSync, readFileSync } from 'node:fs';
import path from 'node:path';
import {
  formatPaperExpandLabel,
  isRedundantFilename,
  normalizeStem,
} from '../src/ui/entity-row-utils.ts';

assert.equal(
  normalizeStem('The wrong kind of AI? Artificial intelligence and the future of labour demand'),
  'thewrongkindofaiartificialintelligenceandthefutureoflabourdemand',
);

assert.equal(
  isRedundantFilename(
    'The wrong kind of AI? Artificial intelligence and the future of labour demand',
    'The wrong kind of AI Artificial intelligence and the future of labour demand.pdf',
  ),
  true,
  'filename repeating the full paper title should be detected as redundant',
);

assert.equal(
  isRedundantFilename(
    '基于深度学习的融合降水临近预报方法及其在中国东部地区的应用研究',
    '基于深度学习的融合降水临近预报方法及其在中国东部地区的应用研究.pdf',
  ),
  true,
  'CJK filename matching the title should be detected as redundant',
);

assert.equal(
  isRedundantFilename(
    'Self-Improvement Memory Enables Continual Recursive Self-Improvement',
    '2611.18856v1.pdf',
  ),
  false,
  'concise arXiv ID filenames convey extra information and must remain visible',
);

assert.equal(isRedundantFilename('Any title', ''), true);
assert.equal(isRedundantFilename('Any title', null), true);

assert.equal(formatPaperExpandLabel(0, false), null);
assert.equal(formatPaperExpandLabel(1, false), '1 附件');
assert.equal(formatPaperExpandLabel(0, true), '素材');
assert.equal(formatPaperExpandLabel(2, true), '2 附件 · 素材');

// Small text comes from --text-aux / --text-ui / --text-body (tokens.css), never from a number.
const src = path.resolve(import.meta.dirname, '../src');
const tooSmall = globSync('**/*.css', { cwd: src }).flatMap((file) =>
  [...readFileSync(path.join(src, file), 'utf8').matchAll(/font(?:-size)?:[^;{}]*?([\d.]+)px/g)]
    .filter((match) => Number(match[1]) < 14)
    .map((match) => `${file}: ${match[0]}`),
);
assert.deepEqual(tooSmall, []);

console.log('UI entity row utilities and text sizes passed.');
