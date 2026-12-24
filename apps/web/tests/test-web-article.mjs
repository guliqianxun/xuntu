import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { load, mount } from './react-stand-in.mjs';
import {
  blockAtTop,
  blockPlainText,
  buildWebOutline,
  codeLineTextRanges,
  findCodeLineHighlight,
  listItemTextRanges,
  mergeMathTokensWithHighlights,
  resolveBlockSelectionOffsets,
  searchWebSnapshotBlocks,
  segmentBlockTextWithHighlights,
  sliceHighlightsForSubrange,
  tableCellTextRanges,
  webHighlightToReadingSource,
  webSelectionToReadingSource,
} from '../src/reader/web-article-state.ts';
import {
  classifyPdfMaterialLine,
  detectPdfHeuristicMaterials,
  extractPdfParsedMaterials,
  extractWebMaterials,
  mergePdfMaterials,
  suggestNextMaterialLabel,
} from '../src/reader/document-materials.ts';
import {
  KATEX_MACROS,
  unknownCommandMacros,
  validateAndCleanLatex,
} from '../src/ui/latex-validate.ts';
import {
  buildPdfCropUrl,
  emptyOverlay,
  nextBadgeNumber,
  normalizeDragRect,
  rotateOverlay90,
  svgViewBoxForAspect,
} from '../src/reader/figure-editor-state.ts';
import {
  addAreaAnnotation,
  updateAreaAnnotationRect,
} from '../src/reader/highlight-editor-state.ts';
import { blankClaim, emptyGuide, readGuide } from '../src/guide/reading-guide.ts';

const blocks = [
  { block_id: 'b-0001', kind: 'heading', level: 1, text: 'FlashAttention Notes' },
  {
    block_id: 'b-0002',
    kind: 'paragraph',
    text: 'FlashAttention uses tiling to prevent materializing the N x N matrix in HBM.',
  },
  { block_id: 'b-0003', kind: 'heading', level: 2, text: 'Tiling Kernel' },
  {
    block_id: 'b-0004',
    kind: 'code_block',
    language: 'python',
    code: 'for j in range(Tc):\n    load_kv(j)',
    lines: ['for j in range(Tc):', '    load_kv(j)'],
  },
];

const highlights = [
  {
    id: 'whl-1',
    blockId: 'b-0002',
    start: 15,
    end: 26,
    quote: 'uses tiling',
    color: '#ffd400',
    comment: 'Key mechanism',
  },
  {
    id: 'whl-2',
    blockId: 'b-0004',
    start: 0,
    end: 19,
    quote: 'for j in range(Tc):',
    color: '#a2e0b4',
    comment: '',
    lineRange: [1, 1],
  },
];

// Outline extraction counts highlights per heading section
const outline = buildWebOutline(blocks, highlights);
assert.equal(outline.length, 2);
assert.equal(outline[0].title, 'FlashAttention Notes');
assert.equal(outline[0].highlightCount, 2);
assert.equal(outline[1].title, 'Tiling Kernel');
assert.equal(outline[1].highlightCount, 1);
// A parent counts its subsections' highlights, but each highlight hangs under its own section
assert.deepEqual(
  outline.map((entry) => entry.marks.map((hl) => hl.id)),
  [['whl-1'], ['whl-2']],
);

// Inline text segmentation splits cleanly without losing characters
const segments = segmentBlockTextWithHighlights(blockPlainText(blocks[1]), [highlights[0]]);
assert.equal(segments.length, 3);
assert.equal(segments[0].text, 'FlashAttention ');
assert.equal(segments[1].text, 'uses tiling');
assert.equal(segments[1].highlight.id, 'whl-1');
assert.equal(segments.map((s) => s.text).join(''), blockPlainText(blocks[1]));

// ReadingSource conversion and validation support web_block draft & confirmed anchors
const draftSrc = webSelectionToReadingSource({
  blockId: 'b-0004',
  start: 0,
  end: 19,
  fullText: blockPlainText(blocks[3]),
  lineRange: [1, 1],
});
assert.equal(draftSrc.webAnchor.blockId, 'b-0004');
assert.deepEqual(draftSrc.webAnchor.lineRange, [1, 1]);
assert.equal(draftSrc.webAnchor.selector.exact, 'for j in range(Tc):');

const confirmedSrc = {
  ...webHighlightToReadingSource(highlights[0]),
  evidenceState: 'confirmed',
  anchorId: 'anchor:' + 'a'.repeat(64),
  pinnedAt: 1700000800,
};
const claim = blankClaim(1);
claim.source = confirmedSrc;
const guide = { ...emptyGuide('web-sha'), claims: [claim] };
assert.doesNotThrow(() => readGuide(JSON.stringify(guide), 'web-sha', 1));

// Invalid webAnchor offsets or inverted line ranges are rejected
const badClaim = blankClaim(1);
badClaim.source = {
  page: 1,
  quote: 'bad',
  webAnchor: { blockId: 'b-0002', start: 20, end: 5 },
};
assert.throws(() =>
  readGuide(JSON.stringify({ ...emptyGuide('web-sha'), claims: [badClaim] }), 'web-sha', 1),
);

// Unified Figures / Tables / Equations materials directory extraction
const materialSnapshot = {
  schema: 'web-snapshot@1',
  source_format: 'latex',
  title: 'PiMMNet',
  origin_url: '',
  source_sha256: 'a'.repeat(64),
  blocks: [
    { block_id: 'b-0001', kind: 'heading', level: 1, text: 'Method' },
    {
      block_id: 'b-0002',
      kind: 'figure',
      src: '',
      alt: 'arch',
      caption: 'Figure 1: Physics-informed multimodal architecture.',
      asset_filename: 'f'.repeat(64) + '.png',
    },
    {
      block_id: 'b-0003',
      kind: 'math_block',
      tex: '\\partial_t \\rho + \\nabla \\cdot (\\rho v) = 0',
    },
    {
      block_id: 'b-0004',
      kind: 'table',
      caption: 'Table 1: Quantitative three-hour forecast benchmark.',
      headers: ['Method', 'CSI'],
      rows: [
        ['DGMR', '0.41'],
        ['PiMMNet', '0.54'],
      ],
    },
  ],
};
const webMaterials = extractWebMaterials(materialSnapshot, 'web-123');
assert.equal(webMaterials.length, 3);
assert.equal(webMaterials[0].kind, 'figure');
assert.equal(webMaterials[0].label, '图 1');
assert.ok(webMaterials[0].imageSrc.includes('/api/papers/web-123/assets/'));
assert.equal(webMaterials[1].kind, 'equation');
assert.equal(webMaterials[1].label, '式 1');
assert.equal(webMaterials[1].source.kind, 'equation');
assert.equal(webMaterials[2].kind, 'table');
assert.equal(webMaterials[2].label, '表 1');
assert.equal(webMaterials[2].tablePreview.rows.length, 2);

// PDF parsed materials bbox -> bottom-left PdfPosition + heuristic line classifier & merge
const parsedPdfMats = extractPdfParsedMaterials([
  {
    id: 'p1-fig-1',
    kind: 'figure',
    page: 1,
    page_width: 600,
    page_height: 800,
    bbox: [0.1, 0.2, 0.9, 0.5],
    caption: 'Figure 1: Overall pipeline.',
  },
  {
    id: 'p8-tbl-2',
    kind: 'table',
    page: 8,
    page_width: 612,
    page_height: 792,
    bbox: { x0: 316.77, y0: 114.39, x1: 559.38, y1: 246.57 },
    text: 'Table 2: The analysis of base prediction.\n\n| Task | Arch |\n| --- | --- |\n| SEVIR | Ours |',
    rows: [
      ['Task', 'Arch'],
      ['SEVIR', 'Ours'],
    ],
    total_rows: 2,
  },
]);
assert.equal(parsedPdfMats.length, 2);
assert.equal(parsedPdfMats[0].label, '图 1');
assert.deepEqual(parsedPdfMats[0].source.position, {
  pageIndex: 0,
  rects: [[60, 400, 540, 640]],
});
assert.equal(parsedPdfMats[1].label, '表 2');
assert.equal(parsedPdfMats[1].title, 'The analysis of base prediction.');

assert.equal(classifyPdfMaterialLine('Figure 2: Velocity field comparison.')?.label, '图 2');
assert.equal(classifyPdfMaterialLine('Table 1: Ablation results')?.label, '表 1');
assert.equal(classifyPdfMaterialLine('续图 6')?.label, '续图 6');
assert.equal(classifyPdfMaterialLine('Fig. 6 Continued')?.label, '续图 6');
assert.equal(classifyPdfMaterialLine('图 4 f 可见，试验结果优于基线'), null);
assert.equal(classifyPdfMaterialLine('Figure 2 shows improved recall.'), null);
assert.equal(classifyPdfMaterialLine('u_t + div(v u) = D Δu (3)')?.label, '式 (3)');

// Verify spatial overlap deduplication & generic fallback metadata enrichment in mergePdfMaterials.
const genericParsed = extractPdfParsedMaterials([
  {
    id: 'p10-figure-0',
    kind: 'figure',
    label: '续图 6',
    page: 10,
    page_width: 600,
    page_height: 800,
    bbox: [0.1, 0.1, 0.9, 0.45],
    caption: '续图 6\nFig. 6 Continued',
  },
  {
    id: 'p10-figure-1',
    kind: 'figure',
    page: 10,
    page_width: 600,
    page_height: 800,
    bbox: [0.1, 0.5, 0.9, 0.8],
    text: '图 1',
  },
]);
const dedupedBySpace = mergePdfMaterials(genericParsed, [
  {
    id: 'h-cont6',
    kind: 'figure',
    label: '续图 6',
    title: 'Fig. 6 Continued',
    locationLabel: 'p.10',
    page: 10,
    cropRect: [60, 440, 540, 720],
    excerpt: '续图 6',
    source: { page: 10, quote: '续图 6', kind: 'figure' },
  },
  {
    id: 'h-fig7',
    kind: 'figure',
    label: '图 7',
    title: 'TS time series comparison',
    locationLabel: 'p.10',
    page: 10,
    cropRect: [60, 160, 540, 400],
    excerpt: '图 7: TS time series comparison',
    source: { page: 10, quote: '图 7: TS time series comparison', kind: 'figure' },
  },
]);
assert.equal(dedupedBySpace.length, 2);
assert.equal(dedupedBySpace[0].label, '续图 6');
assert.equal(dedupedBySpace[1].label, '图 7');
assert.equal(dedupedBySpace[1].title, 'TS time series comparison');

const mergedPdfMats = mergePdfMaterials(parsedPdfMats, [
  {
    id: 'h-dup',
    kind: 'figure',
    label: '图 1',
    title: 'Duplicate from page 1',
    locationLabel: 'p.1',
    page: 1,
    fraction: 0.3,
    excerpt: 'Figure 1',
    source: { page: 1, quote: 'Figure 1', kind: 'figure' },
  },
  {
    id: 'h-p4-tbl',
    kind: 'table',
    label: '表 1',
    title: 'Ablation on page 4',
    locationLabel: 'p.4',
    page: 4,
    fraction: 0.25,
    excerpt: 'Table 1',
    source: { page: 4, quote: 'Table 1', kind: 'table' },
  },
]);
assert.equal(mergedPdfMats.length, 3);
assert.equal(mergedPdfMats[0].id, 'p1-fig-1');
assert.equal(mergedPdfMats[1].id, 'h-p4-tbl');
assert.equal(mergedPdfMats[2].id, 'p8-tbl-2');

// Smart selection offset alignment across KaTeX / list / table DOMs
const mathPara = 'Velocity field $v(x,t)$ governs precipitation advection cleanly.';
const aligned = resolveBlockSelectionOffsets(
  mathPara,
  { start: 35, end: 58 },
  'precipitation advection',
);
assert.ok(aligned);
assert.equal(mathPara.slice(aligned.start, aligned.end), 'precipitation advection');

const tableText = 'Model | CSI\nDGMR | 0.41\nPiMMNet | 0.54';
const alignedCell = resolveBlockSelectionOffsets(tableText, null, 'PiMMNet');
assert.ok(alignedCell);
assert.equal(tableText.slice(alignedCell.start, alignedCell.end), 'PiMMNet');

// Resizable PDF area annotation state
const areaDoc = {
  schema_version: 2,
  source_sha256: 'a'.repeat(64),
  configuration: {
    current_annotator: 'human-1',
    annotators: [{ id: 'human-1', kind: 'human', name: 'Alice' }],
  },
  annotations: [],
  entities: [],
};
const withArea = addAreaAnnotation(
  areaDoc,
  0,
  [10, 20, 110, 120],
  'area-1',
  '2026-12-01T00:00:00Z',
);
const resizedArea = updateAreaAnnotationRect(
  withArea,
  'area-1',
  [15, 25, 160, 180],
  '2026-12-01T00:01:00Z',
);
assert.deepEqual(resizedArea.annotations[0].position.rects, [[15, 25, 160, 180]]);

// Non-destructive figure editor pure state helpers
const baseOv = rotateOverlay90(emptyOverlay());
assert.equal(baseOv.rotation, 90);
assert.equal(
  nextBadgeNumber([{ id: 'b1', kind: 'badge', color: '#e53935', strokeWidth: 3, number: 2 }]),
  3,
);
assert.deepEqual(normalizeDragRect(0.6, 0.7, 0.1, 0.2), { x: 0.1, y: 0.2, w: 0.5, h: 0.5 });
assert.equal(normalizeDragRect(0.1, 0.1, 0.102, 0.102), null);
assert.ok(
  buildPdfCropUrl('paper-1', 2, [10, 20, 300, 400], 3).includes(
    'page=2&x0=10&y0=20&x1=300&y1=400&scale=3',
  ),
);
assert.deepEqual(svgViewBoxForAspect(1600, 900), { width: 1000, height: 563 });
assert.deepEqual(svgViewBoxForAspect(600, 1200), { width: 1000, height: 2000 });
assert.deepEqual(svgViewBoxForAspect(10000, 100), { width: 1000, height: 100 });
assert.deepEqual(svgViewBoxForAspect(0, 800), { width: 1000, height: 1000 });
assert.deepEqual(svgViewBoxForAspect(Number.NaN, 800), { width: 1000, height: 1000 });

// KaTeX validation & truncation checks
const validEq = validateAndCleanLatex(
  '\\frac{\\partial x}{\\partial t} = -(\\mathbf{v} \\cdot \\nabla)x + s, \\qquad (2)',
);
assert.equal(validEq.status, 'valid');
assert.equal(
  validEq.cleanTex,
  '\\frac{\\partial x}{\\partial t} = -(\\mathbf{v} \\cdot \\nabla)x + s',
);
// arXiv HTML writes bold upright Greek with the upgreek package, which KaTeX does not know.
for (const tex of [
  '\\pi_{\\bm{\\mathrm{\\uptheta}}}',
  '\\mathcal{L}_{\\mathrm{aux}}^{+}(\\bm{\\mathrm{\\upphi}}_{+})',
  '\\Upgamma + \\upvarepsilon',
])
  assert.equal(validateAndCleanLatex(tex).status, 'valid', tex);
assert.equal(validateAndCleanLatex('\\notacommand x').status, 'error');
// A paper's own macro is unknown to KaTeX: the renderer shows it by name instead of failing.
assert.deepEqual(
  Object.entries(unknownCommandMacros('\\TV(p_{\\uptheta},q)\\leq\\sg[x]_\\TV', false)).filter(
    ([name]) => !(name in KATEX_MACROS),
  ),
  [
    ['\\TV', '{\\operatorname{TV}}'],
    ['\\sg', '{\\operatorname{sg}}'],
  ],
);
assert.equal(unknownCommandMacros('x + 1', false), null);
// The user's macro library makes an author macro render with its real definition.
assert.equal(validateAndCleanLatex('\\TV(p,q)').status, 'error');
assert.equal(
  validateAndCleanLatex('\\TV(p,q)', { ...KATEX_MACROS, '\\TV': '\\operatorname{TV}' }).status,
  'valid',
);
// Commands author macros commonly wrap, which KaTeX lacks, are built in.
for (const tex of ['\\ensuremath{\\mathds{R}}\\xspace', '\\mathbbm{1}', '\\textsc{Adam}'])
  assert.equal(validateAndCleanLatex(tex).status, 'valid', tex);
// KaTeX writes \gdef into the macros object; validation must not leak it into the shared table.
validateAndCleanLatex('\\gdef\\leaked{1}\\leaked');
assert.equal('\\leaked' in KATEX_MACROS, false);
assert.equal(unknownCommandMacros('\\TV\\frac{a}{', true), null);

const truncatedFrac = validateAndCleanLatex('\\frac{\\partial x}{');
assert.equal(truncatedFrac.status, 'error');
assert.ok(truncatedFrac.reason && truncatedFrac.reason.includes('花括号'));

const danglingOp = validateAndCleanLatex('x^{1:K} =');
assert.equal(danglingOp.status, 'suspect');
assert.ok(danglingOp.reason && danglingOp.reason.includes('悬空'));

const unbalancedLeft = validateAndCleanLatex('\\left( a + b');
assert.equal(unbalancedLeft.status, 'error');

const strayBrace = validateAndCleanLatex(
  '\\begin{aligned}\\mathcal{L} &= \\lambda \\|\\nabla\\mathbf{v}\\|}^2\\end{aligned}',
);
assert.equal(strayBrace.status, 'valid');
assert.ok(!strayBrace.cleanTex.includes('\\|}^2'));

// 2D heuristic PDF detection: captions + multi-line fraction/split/standalone equations + crop rects
const makeItem = (str, x, y, width = 80, height = 10) => ({
  str,
  width,
  height,
  transform: [1, 0, 0, height, x, y],
});
const fakePdf = {
  numPages: 1,
  async getPage() {
    return {
      getViewport() {
        return { width: 612, height: 792 };
      },
      async getTextContent() {
        return {
          items: [
            // Left column prose above Figure 2
            makeItem(
              'This paragraph introduces the architecture before the figure below.',
              50,
              720,
              240,
              10,
            ),
            // Figure 2 caption below graphic space (y=520)
            makeItem('Figure 2: Overall multi-modal architecture pipeline.', 50, 520, 220, 9),
            // Equation (2): fraction numerator above denominator line
            makeItem('∂x', 80, 442, 16, 9),
            makeItem('∂t = -(v·∇)x + s, (2)', 80, 428, 210, 10),
            // Equation (4): split line without '=' on the trailing "(4)" line
            makeItem('x = Warp(v_i, x_{i-1},', 65, 368, 170, 10),
            makeItem('x_0 ), (4)', 110, 354, 180, 10),
            // Equation (6): standalone right-aligned "(6)" tag
            makeItem('L = E || x - y ||_2', 70, 292, 140, 10),
            makeItem('(6)', 275, 290, 16, 10),
            // Right column Table 1 caption + prose year (2025) that must NOT be misclassified
            makeItem('Table 1: Quantitative benchmark comparison.', 320, 680, 220, 9),
            makeItem('Previous works published in ACM MM (2025)', 320, 420, 230, 10),
          ],
        };
      },
    };
  },
};

const scanned = await detectPdfHeuristicMaterials(fakePdf);
const scannedLabels = scanned.map((i) => i.label);
assert.ok(scannedLabels.includes('图 2'), `missing 图 2 in ${scannedLabels}`);
assert.ok(scannedLabels.includes('表 1'), `missing 表 1 in ${scannedLabels}`);
assert.ok(scannedLabels.includes('式 (2)'), `missing 式 (2) in ${scannedLabels}`);
assert.ok(scannedLabels.includes('式 (4)'), `missing 式 (4) in ${scannedLabels}`);
assert.ok(scannedLabels.includes('式 (6)'), `missing 式 (6) in ${scannedLabels}`);
assert.ok(!scannedLabels.includes('式 (2025)'), 'year (2025) must not be classified as equation');

const fig2 = scanned.find((i) => i.label === '图 2');
assert.ok(fig2.source.position?.rects?.length === 1);
assert.ok(fig2.cropRect && fig2.cropRect[3] > fig2.source.position.rects[0][3] + 50);

const eq2 = scanned.find((i) => i.label === '式 (2)');
assert.ok(eq2.title.includes('∂x'), 'fraction numerator ∂x must be merged without truncation');
assert.ok(eq2.source.position.rects[0][3] >= 450, '2D eq rect must cover numerator baseline');

const eq6 = scanned.find((i) => i.label === '式 (6)');
assert.ok(eq6.title.includes('L = E'), 'standalone (6) must cluster with adjacent math line');

assert.equal(suggestNextMaterialLabel('figure', scanned), '图 3');
assert.equal(suggestNextMaterialLabel('table', scanned), '表 2');
assert.equal(suggestNextMaterialLabel('equation', scanned), '式 (7)');

// Short banner figure near running header at top of page must still crop ABOVE its caption (never flip downward)
const topBannerPdf = {
  numPages: 1,
  async getPage() {
    return {
      getViewport() {
        return { width: 612, height: 792 };
      },
      async getTextContent() {
        return {
          items: [
            makeItem('Demin Yu et al.', 220, 745, 70, 8),
            makeItem(
              'Figure 5: Qualitative interpolation results for satellite frames.',
              50,
              668,
              220,
              9,
            ),
            makeItem('above limitations by learning separate velocity fields.', 50, 650, 230, 10),
          ],
        };
      },
    };
  },
};
const bannerItems = await detectPdfHeuristicMaterials(topBannerPdf);
const fig5 = bannerItems.find((i) => i.label === '图 5');
assert.ok(fig5 && fig5.cropRect, 'Figure 5 must be detected with cropRect');
assert.ok(
  fig5.cropRect[3] > 720 && fig5.cropRect[1] >= 660,
  `Figure 5 near top header must crop above caption, got ${JSON.stringify(fig5.cropRect)}`,
);
assert.ok(
  !fig5.title.includes('above limitations'),
  `Caption must not swallow next body paragraph: ${fig5.title}`,
);

// Web full-text search across paragraphs, code blocks, math blocks, and tables (case & whitespace normalized)
const searchBlocks = [
  {
    block_id: 'b-1',
    kind: 'paragraph',
    text: 'Designing an Always-On  Agent for literature workflows.',
  },
  {
    block_id: 'b-2',
    kind: 'code_block',
    language: 'python',
    code: 'async def run(): pass',
    lines: ['async def run(): pass'],
  },
  {
    block_id: 'b-3',
    kind: 'table',
    caption: 'Table 2: Ablation results',
    headers: ['Model', 'Score'],
    rows: [['Ours', '0.99']],
  },
  { block_id: 'b-4', kind: 'math_block', tex: 'E = mc^2' },
];
const searchRes = searchWebSnapshotBlocks(searchBlocks, '  always-on   AGENT  ');
assert.equal(searchRes.totalMatches, 1);
assert.equal(searchRes.matches[0].blockId, 'b-1');
assert.ok(searchRes.matches[0].text.toLowerCase().includes('always-on  agent'));
const codeSearchRes = searchWebSnapshotBlocks(searchBlocks, 'async def run');
assert.equal(codeSearchRes.totalMatches, 1);
assert.equal(codeSearchRes.matches[0].blockId, 'b-2');
assert.equal(codeSearchRes.matches[0].blockKind, 'code_block');
const tblCapSearchRes = searchWebSnapshotBlocks(searchBlocks, 'ablation RESULTS');
assert.equal(tblCapSearchRes.totalMatches, 1);
assert.equal(tblCapSearchRes.matches[0].blockId, 'b-3');

// List item highlight projection (matches multi-item b-0020 & first-item b-0025 behavior)
const listBlock = {
  block_id: 'b-0020',
  kind: 'list',
  ordered: false,
  items: [
    'A durable list of events, usually a database table;',
    'A handler, usually an HTTP endpoint, that writes events to the list; and',
    'A worker, usually a background service, that reads from the list.',
  ],
};
const listFull = blockPlainText(listBlock);
const listRanges = listItemTextRanges(listBlock.items);
assert.equal(listRanges.length, 3);
assert.equal(listFull.slice(listRanges[1].start, listRanges[1].end), listBlock.items[1]);
const multiItemHl = {
  id: 'list-hl-1',
  blockId: 'b-0020',
  start: 2,
  end: listFull.length,
  quote: listFull.slice(2),
  color: '#ffd400',
  comment: 'Cross-item note',
};
const item0Proj = sliceHighlightsForSubrange([multiItemHl], listRanges[0].start, listRanges[0].end);
const item1Proj = sliceHighlightsForSubrange([multiItemHl], listRanges[1].start, listRanges[1].end);
assert.equal(item0Proj.length, 1);
assert.equal(
  listBlock.items[0].slice(item0Proj[0].start, item0Proj[0].end),
  'durable list of events, usually a database table;',
);
assert.equal(item1Proj.length, 1);
assert.equal(listBlock.items[1].slice(item1Proj[0].start, item1Proj[0].end), listBlock.items[1]);

// Table cell projection matches headers.join(' | ') + '\n' + rows
const tblHeaders = ['Metric', 'Baseline'];
const tblRows = [
  ['Acc', '0.88'],
  ['Latency', '12ms'],
];
const tblFull = blockPlainText({
  block_id: 'tbl-1',
  kind: 'table',
  headers: tblHeaders,
  rows: tblRows,
});
const { headerRanges, rowRanges } = tableCellTextRanges(tblHeaders, tblRows);
assert.equal(tblFull.slice(headerRanges[1].start, headerRanges[1].end), 'Baseline');
assert.equal(tblFull.slice(rowRanges[1][1].start, rowRanges[1][1].end), '12ms');
const cellHlStart = rowRanges[1][1].start;
const cellHlEnd = rowRanges[1][1].end;
const tblProj = sliceHighlightsForSubrange(
  [
    {
      id: 't1',
      blockId: 'tbl-1',
      start: cellHlStart,
      end: cellHlEnd,
      quote: '12ms',
      color: '#78d28d',
      comment: '',
    },
  ],
  rowRanges[1][1].start,
  rowRanges[1][1].end,
);
assert.equal(tblProj.length, 1);
assert.equal(tblRows[1][1].slice(tblProj[0].start, tblProj[0].end), '12ms');

// Code line highlight matching (lineRange and char offsets)
const codeLines = ['def f():', '    return 42', '    # end'];
const cRanges = codeLineTextRanges(codeLines);
assert.equal(cRanges[1].lineNo, 2);
assert.equal(codeLines.join('\n').slice(cRanges[1].start, cRanges[1].end), '    return 42');
const hlByRange = {
  id: 'c1',
  blockId: 'cb-1',
  start: 0,
  end: 8,
  quote: 'def f():',
  color: '#7cc4fa',
  comment: '',
  lineRange: [2, 2],
};
assert.equal(findCodeLineHighlight([hlByRange], 1, cRanges[0].start, cRanges[0].end), null);
assert.equal(findCodeLineHighlight([hlByRange], 2, cRanges[1].start, cRanges[1].end)?.id, 'c1');

// Merging inline KaTeX math tokens with overlapping highlights never loses text or strips formulas
const mathSentence = 'Let $E = mc^2$ denote energy.';
const mathTokens = [
  { kind: 'text', value: 'Let ', start: 0, end: 4 },
  { kind: 'math', tex: 'E = mc^2', display: false, start: 4, end: 14 },
  { kind: 'text', value: ' denote energy.', start: 14, end: mathSentence.length },
];
const mathHl = {
  id: 'mhl-1',
  blockId: 'p-1',
  start: 0,
  end: 21,
  quote: mathSentence.slice(0, 21),
  color: '#ffd400',
  comment: 'Mass-energy',
};
const mergedFrags = mergeMathTokensWithHighlights(mathSentence, [mathHl], mathTokens);
assert.equal(mergedFrags.length, 4);
assert.equal(mergedFrags[0].kind, 'text');
assert.equal(mergedFrags[0].text, 'Let ');
assert.equal(mergedFrags[0].highlight?.id, 'mhl-1');
assert.equal(mergedFrags[1].kind, 'math');
assert.equal(mergedFrags[1].tex, 'E = mc^2');
assert.equal(mergedFrags[1].highlight?.id, 'mhl-1');
assert.equal(mergedFrags[2].text, ' denote');
assert.equal(mergedFrags[2].highlight?.id, 'mhl-1');
assert.equal(mergedFrags[3].text, ' energy.');
assert.equal(mergedFrags[3].highlight, undefined);

// Companion HTML + PDF cross-modal fusion: \tag stripping, Roman numerals, and heuristic location enrichment
const tagValidation = validateAndCleanLatex(String.raw`W_{t+1} = \Phi(W_t) \tag{1}`);
assert.equal(tagValidation.status, 'valid');
assert.equal(tagValidation.cleanTex, String.raw`W_{t+1} = \Phi(W_t)`);

const companionExtracted = extractPdfParsedMaterials([
  {
    id: 'b-0010',
    kind: 'figure',
    label: '图 1',
    page: 2,
    bbox: { x0: 60, y0: 90, x1: 520, y1: 280 },
    page_width: 612,
    page_height: 792,
    caption: 'Figure 1: Dual-domain fusion overview.',
    image_url: '/api/papers/demo/assets/' + 'a'.repeat(64) + '.png',
    companion_block_id: 'b-0010',
    source_origin: 'companion_html',
    shared_from_html: true,
    page_anchored: true,
  },
  {
    id: 'b-0012',
    kind: 'table',
    label: '表 1',
    page: 3,
    page_width: 612,
    page_height: 792,
    caption: 'TABLE I: Main benchmark.',
    rows: [
      ['Method', 'Score'],
      ['Xuntu', '96.4'],
    ],
    total_rows: 2,
    companion_block_id: 'b-0012',
    source_origin: 'companion_html',
    shared_from_html: true,
    page_anchored: true,
  },
  {
    id: 'b-0015',
    kind: 'equation',
    page: 1,
    page_width: 612,
    page_height: 792,
    text: String.raw`E = mc^2 \tag{3.1}`,
    companion_block_id: 'b-0015',
    source_origin: 'companion_html',
    shared_from_html: true,
    page_anchored: false,
  },
]);
assert.equal(companionExtracted.length, 3);
assert.equal(companionExtracted[0].sharedFromHtml, true);
assert.equal(companionExtracted[0].imageSrc, '/api/papers/demo/assets/' + 'a'.repeat(64) + '.png');
assert.deepEqual(companionExtracted[1].tableFull?.headers, ['Method', 'Score']);
assert.deepEqual(companionExtracted[1].tableFull?.rows, [['Xuntu', '96.4']]);
assert.equal(companionExtracted[2].label, '式 (3.1)');
assert.equal(companionExtracted[2].pageAnchored, false);

const fusedWithPdfHeuristic = mergePdfMaterials(companionExtracted, [
  {
    id: 'pdf-scan-3-table-roman',
    kind: 'table',
    label: 'Table I (Cont.)',
    title: 'Main benchmark',
    locationLabel: 'p.3',
    page: 3,
    fraction: 0.25,
    cropRect: [72, 420, 540, 640],
    excerpt: 'TABLE I: Main benchmark.',
    source: {
      page: 3,
      quote: 'TABLE I: Main benchmark.',
      kind: 'table',
      origin: 'selection',
      position: { pageIndex: 2, rects: [[72, 420, 540, 640]] },
    },
  },
  {
    id: 'pdf-scan-3-table-dup',
    kind: 'table',
    label: 'TABLE I: Main benchmark.',
    title: 'Main benchmark.',
    locationLabel: 'p.3',
    page: 3,
    fraction: 0.2,
    cropRect: [72, 420, 540, 640],
    excerpt: 'TABLE I: Main benchmark.',
    source: {
      page: 3,
      quote: 'TABLE I: Main benchmark.',
      kind: 'table',
      origin: 'selection',
      position: { pageIndex: 2, rects: [[72, 420, 540, 640]] },
    },
  },
  {
    id: 'pdf-scan-5-eq-3-1',
    kind: 'equation',
    label: '式 (3.1)',
    title: 'E = m c^2',
    locationLabel: 'p.5',
    page: 5,
    fraction: 0.4,
    cropRect: [90, 310, 480, 355],
    excerpt: '式 (3.1): E = mc^2',
    source: {
      page: 5,
      quote: '式 (3.1)',
      kind: 'equation',
      origin: 'selection',
      position: { pageIndex: 4, rects: [[90, 310, 480, 355]] },
    },
  },
]);
const fusedEq = fusedWithPdfHeuristic.find((item) => item.id === 'b-0015');
assert.ok(fusedEq);
assert.equal(fusedEq.page, 5);
assert.equal(fusedEq.locationLabel, 'p.5');
assert.deepEqual(fusedEq.cropRect, [90, 310, 480, 355]);
assert.equal(fusedEq.tex, String.raw`E = mc^2 \tag{3.1}`);
assert.equal(fusedEq.sharedFromHtml, true);
assert.equal(fusedEq.pageAnchored, true);
// Ensure duplicate TABLE I from heuristic didn't spawn a second table card when Table 1 exists
assert.equal(
  fusedWithPdfHeuristic.filter(
    (item) => item.kind === 'table' && item.id === 'pdf-scan-3-table-dup',
  ).length,
  0,
);

// Where a flowing document is read: the block at the top of the pane and how far into it.
{
  const boxes = {
    a: { top: -300, height: 200 },
    b: { top: -100, height: 200 },
    c: { top: 100, height: 50 },
  };
  const ids = ['a', 'b', 'c'];
  assert.deepEqual(
    blockAtTop(ids, (id) => boxes[id], 0),
    { block: 'b', offset: 100, fraction: 0.5 },
  );
  assert.deepEqual(
    blockAtTop(ids, (id) => boxes[id], -300),
    { block: 'a', offset: 0, fraction: 0 },
  );
  assert.deepEqual(
    blockAtTop(ids, (id) => boxes[id], -500),
    { block: 'a', offset: -200, fraction: 0 },
    'above the first block: its top',
  );
  assert.equal(
    blockAtTop(ids, (id) => boxes[id], 150),
    null,
    'below the last block: nothing',
  );
  assert.equal(
    blockAtTop([], () => undefined, 0),
    null,
  );
  assert.deepEqual(
    blockAtTop(['a', 'x', 'c'], (id) => boxes[id], 120),
    { block: 'c', offset: 20, fraction: 0.4 },
    'a block that is not on the page is passed over',
  );
  // …also when it lies at or after the top: what is below it does not hide what is above.
  assert.equal(blockAtTop(['a', 'x', 'c'], (id) => boxes[id], -150)?.block, 'a');
  const four = {
    a: { top: -200, height: 100 },
    b: { top: -100, height: 160 },
    d: { top: 60, height: 80 },
  };
  assert.equal(blockAtTop(['a', 'b', 'x', 'd'], (id) => four[id], 0)?.block, 'b');
  assert.equal(
    blockAtTop(['a', 'b', 'x', 'y'], (id) => four[id], 70),
    null,
  );
  assert.equal(blockAtTop(['x', 'y', 'd'], (id) => four[id], 0)?.block, 'd');
  // …and when the blocks after it are missing too.
  assert.equal(blockAtTop(['a', 'x'], (id) => boxes[id], -150)?.block, 'a');
  assert.equal(blockAtTop(['a', 'x', 'y'], (id) => boxes[id], -150)?.block, 'a');
  assert.equal(blockAtTop(['a', 'b', 'x', 'y'], (id) => four[id], 0)?.block, 'b');
  const six = { ...four, c: { top: 60, height: 40 } };
  assert.equal(blockAtTop(['a', 'b', 'c', 'x', 'y', 'z'], (id) => six[id], 70)?.block, 'c');
  assert.deepEqual(
    blockAtTop(['z'], () => ({ top: 10, height: 0 }), 0),
    { block: 'z', offset: -10, fraction: 0 },
    'an empty block below the top: its top',
  );
  // A long book: the pane's top is found without measuring every block.
  const many = Array.from({ length: 4096 }, (_, index) => `b-${index}`);
  let measured = 0;
  const at = blockAtTop(
    many,
    (id) => {
      measured += 1;
      return { top: Number(id.slice(2)) * 40 - 100_000, height: 40 };
    },
    0,
  );
  assert.deepEqual(at, { block: 'b-2500', offset: 0, fraction: 0 });
  assert.ok(measured <= 14, `measured ${measured} blocks`);
}

// The web reader keeps its place like a PDF: one progress engine, and an old jump on reopening
// does not win over where reading went on.
{
  const reader = readFileSync(
    new URL('../src/reader/WebArticleReader.tsx', import.meta.url),
    'utf8',
  );
  const wired = (pattern, what) => assert.ok(pattern.test(reader), what);
  wired(/\{ paperId, sourceSha256, pageCount: 1, blocks: true \}/, 'its places are blocks');
  wired(/useReadingProgress\(identity, true\)/, 'one progress engine with the PDF');
  wired(/useReadingPlace\(\{[^]*?resumes: true,[^]*?\}\);/, 'an old jump does not win');
  wired(/^(?![^]*const \[zoom, setZoom\] = useState)/, 'zoom is kept with the place');
}

// The reader's side of keeping its place, run as a hook against a pane and its blocks.
{
  const frames = [];
  const cancelled = [];
  const { useFlowPlace } = load(
    '../src/reader/useFlowPlace.ts',
    { './web-article-state': { blockAtTop } },
    {
      requestAnimationFrame: (fn) => frames.push(fn),
      cancelAnimationFrame: (id) => cancelled.push(id),
    },
  );
  // The pane's top is 100 px down the window; the title takes 80 px before the first block.
  let scale = 1;
  const heights = { b0: 50, b1: 100, b2: 200, b3: 100, b4: 300 };
  const ids = Object.keys(heights);
  const docTop = (id) => {
    let y = 80;
    for (const other of ids) {
      if (other === id) return y * scale;
      y += heights[other];
    }
  };
  const pane = {
    scrollTop: 0,
    listeners: new Map(),
    getBoundingClientRect: () => ({ top: 100 }),
    addEventListener(type, fn) {
      this.listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (this.listeners.get(type) === fn) this.listeners.delete(type);
    },
  };
  const blocks = new Map(
    ids.map((id) => [
      id,
      {
        getBoundingClientRect: () => ({
          top: 100 + docTop(id) - pane.scrollTop,
          height: heights[id] * scale,
        }),
      },
    ]),
  );
  const reported = [];
  const shown = [];
  let began = 0;
  const flow = mount(useFlowPlace, {
    pane: { current: pane },
    blocks: { current: blocks },
    ids,
    zoom: 1,
    navigation: { block: 'b2', fraction: 0.5, request: 0 },
    onReadingPosition: (position) => reported.push(position),
    beginReading: () => (began += 1),
    showBlock: (block) => shown.push(block),
  });
  const last = () => {
    const { block, anchor, navigationRequest } = reported.at(-1);
    return [block, Math.round(anchor.fraction * 100) / 100, navigationRequest];
  };
  const rerender = (change) => {
    flow.props = { ...flow.props, ...change };
    return flow.render();
  };

  let api = flow.render();
  assert.equal(pane.scrollTop, 330, 'opens halfway into the kept block');
  assert.deepEqual(last(), ['b2', 0.5, 0], 'and says so, as where it came to rest');
  rerender({});
  assert.equal(pane.scrollTop, 330);
  pane.scrollTop = 500;
  pane.listeners.get('scroll')();
  pane.listeners.get('scroll')();
  assert.equal(frames.length, 1, 'one measurement per frame');
  frames.shift()();
  assert.deepEqual(last(), ['b3', 0.7, 0]);

  // A new zoom: where reading is, said again at once, so the place is kept with the new zoom.
  const before = reported.length;
  rerender({ zoom: 1.3 });
  assert.equal(reported.length, before + 1);
  assert.deepEqual(last(), ['b3', 0.7, 0]);

  // The library's later place, after the document is on screen.
  rerender({ zoom: 1, navigation: { block: 'b4', fraction: 0.25, request: 1 } });
  assert.equal(pane.scrollTop, 605);
  assert.deepEqual(last(), ['b4', 0.25, 1]);
  rerender({ navigation: { block: 'gone', fraction: 0.5, request: 2 } });
  assert.equal(pane.scrollTop, 605, 'a block this document does not have: stays');
  rerender({ navigation: { block: 'b0', fraction: 0, request: 3 } });
  assert.equal(pane.scrollTop, 0, 'the start of the first block is the top, title and all');

  // The library's place comes with another zoom while the text is on screen: the text eases to its
  // new size after the place is taken (web-article-reader.css), so the place is taken again then.
  rerender({ zoom: 1.3, navigation: { block: 'b2', fraction: 0.5, request: 4 } });
  assert.equal(pane.scrollTop, 330, 'measured at the size the text still has');
  scale = 1.3;
  pane.listeners.get('transitionend')({ propertyName: 'max-width' });
  assert.equal(pane.scrollTop, 330, 'the width easing is not the text');
  pane.listeners.get('transitionend')({ propertyName: 'font-size' });
  assert.equal(pane.scrollTop, 429, 'halfway into the block at its new size');
  scale = 1;
  rerender({ zoom: 1 });
  assert.equal(pane.listeners.has('transitionend'), false, 'the next zoom is the reader’s own');
  rerender({ navigation: { block: 'b0', fraction: 0, request: 5 } });
  assert.equal(pane.listeners.has('transitionend'), false, 'a place at the same zoom: at once');

  // The way back goes to blocks only, and a jump counts as reading.
  assert.equal(api.go({ page: 2, fraction: 0 }), false);
  assert.equal(api.go({ block: 'gone' }), false);
  assert.equal(began, 0);
  api = flow.render();
  assert.equal(api.go({ block: 'b1' }), true);
  assert.deepEqual([began, shown], [1, ['b1']]);
  assert.equal(api.go({ block: 'b1', offset: 20 }), true);
  assert.equal(pane.scrollTop, 150);
  assert.deepEqual(api.placeAtTop(), { block: 'b1', offset: 20, fraction: 0.2 });

  pane.listeners.get('scroll')();
  flow.unmount();
  assert.equal(pane.listeners.size, 0, 'the listener goes with the reader');
  assert.deepEqual(cancelled.at(-1), 1, 'and so does a measurement still to come');
}

// One reader per document identity: a web version synced again starts its own place.
{
  const reader = readFileSync(
    new URL('../src/reader/WebArticleReader.tsx', import.meta.url),
    'utf8',
  );
  assert.ok(reader.includes('<WebArticleDocument key={`${props.paperId}:${props.sourceSha256}`}'));
}

console.log(
  'Web article reader state: outline counts, web search, list/table/code/math highlight projection, materials index extraction/merge, 2D equation clustering, KaTeX validation, companion HTML fusion, selection alignment, area resize, and figure editor helpers passed.',
);
