import assert from 'node:assert/strict';
import { parseBatchInputText, parseSingleBatchLine } from '../src/library/batch-import.ts';

// DOI formats: bare, prefixed, doi.org / dx.doi.org URLs, trailing punctuation.
assert.equal(parseSingleBatchLine('10.1038/s41586-023-06185-3.')?.kind, 'doi');
assert.equal(
  parseSingleBatchLine('doi: 10.1175/WAF-D-22-0123.1,')?.normalized,
  '10.1175/WAF-D-22-0123.1',
);
assert.equal(
  parseSingleBatchLine('https://dx.doi.org/10.1145/3581783.3612432')?.dedupeKey,
  'doi:10.1145/3581783.3612432',
);

// arXiv formats: bare, prefixed, URLs, Markdown links, list prefixes.
assert.equal(parseSingleBatchLine('1. 2307.09288v2')?.kind, 'arxiv');
assert.equal(parseSingleBatchLine('- arXiv:2307.09288')?.dedupeKey, 'arxiv:2307.09288');
assert.equal(
  parseSingleBatchLine('[Llama 2](https://arxiv.org/pdf/2307.09288.pdf)')?.dedupeKey,
  'arxiv:2307.09288',
);

// PDF URL vs Web URL vs invalid lines + deduplication.
const summary = parseBatchInputText(`
  # mixed list from thesis proposal notes
  1. 10.1038/s41586-023-06185-3
  2. https://doi.org/10.1038/s41586-023-06185-3
  - 2405.12345
  * https://arxiv.org/abs/2405.12345v1
  https://example.org/papers/nowcasting.pdf
  https://lilianweng.github.io/posts/2023-06-23-agent/
  not a valid link or doi
`);

assert.deepEqual(summary.counts, { doi: 1, arxiv: 1, pdf_url: 1, url: 1 });
assert.equal(summary.valid.length, 4);
assert.equal(summary.duplicateCount, 2);
assert.equal(summary.invalid.length, 2); // comment line + invalid line

console.log('Batch import parser checks passed.');
