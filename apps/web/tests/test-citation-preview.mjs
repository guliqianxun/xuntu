import assert from 'node:assert/strict';
import {
  citationPreview,
  entryAt,
  guessTitle,
  mayBeCitation,
  textSegments,
} from '../src/reader/citation-preview.ts';

// hyperref names say what a link marks: only a bibliography entry is worth a preview.
assert.equal(mayBeCitation('cite.vaswani2017'), true);
assert.equal(mayBeCitation([{ num: 3, gen: 0 }, { name: 'XYZ' }, 72, 700, null]), true);
for (const dest of ['figure.3', 'section.2', 'equation.4.1', 'Hfootnote.2', 'table.1', null])
  assert.equal(mayBeCitation(dest), false, String(dest));

// The title, in the styles that mark it. Each entry is quoted as printed in a public paper.
const titles = [
  [
    '[13] Sepp Hochreiter and Jürgen Schmidhuber. Long short-term memory. Neural computation, 9(8):1735–1780, 1997.',
    'Long short-term memory',
  ],
  // Initials are not sentence ends, and a two-letter surname is not an initial.
  [
    '[3] Denny Britz, Anna Goldie, Minh-Thang Luong, and Quoc V. Le. Massive exploration of neural machine translation architectures. CoRR, abs/1703.03906, 2017.',
    'Massive exploration of neural machine translation architectures',
  ],
  [
    '[41] K. Simonyan and A. Zisserman. Very deep convolutional networks for large-scale image recognition. In ICLR, 2015.',
    'Very deep convolutional networks for large-scale image recognition',
  ],
  // 「姓, 名缩写」: the last initial is followed by the title, not by another name.
  [
    'Bahdanau, D., Cho, K., and Bengio, Y. Neural machine translation by jointly learning to align and translate. In ICLR, 2015.',
    'Neural machine translation by jointly learning to align and translate',
  ],
  // APA: the title follows the year in parentheses.
  [
    'Kingma, D. P., & Ba, J. (2015). Adam: A method for stochastic optimization. arXiv preprint arXiv:1412.6980.',
    'Adam: A method for stochastic optimization',
  ],
  // IEEE: the title is the quoted part.
  [
    '[7] A. Vaswani et al., “Attention is all you need,” in Proc. NeurIPS, 2017, pp. 5998–6008.',
    'Attention is all you need',
  ],
  // "vs." and a question mark inside a title do not end it; the venue after "?" does.
  [
    '[45] Max Lamparth and Harold Trinkunas. Human vs. Machine: Behavioral Differences in Wargame Simulations. In Proceedings of AIES, 2024.',
    'Human vs. Machine: Behavioral Differences in Wargame Simulations',
  ],
  [
    '[63] Alexander Pan and Dan Hendrycks. Do the rewards justify the means? measuring trade-offs between rewards and ethical behavior. In ICML, 2023.',
    'Do the rewards justify the means? measuring trade-offs between rewards and ethical behavior',
  ],
  [
    '[27] Michael Feffer and Hoda Heidari. Red-Teaming for Generative AI: Silver Bullet or Security Theater? arXiv preprint arXiv:2401.15897, 2024.',
    'Red-Teaming for Generative AI: Silver Bullet or Security Theater?',
  ],
  [
    '[48] A. Vedaldi and B. Fulkerson. VLFeat: An open library of algorithms, 2008.',
    'VLFeat: An open library of algorithms',
  ],
  ['[82] UK AI Safety Institute. Inspect. https://example.org/inspect_ai/, 2024.', 'Inspect'],
];
for (const [entry, title] of titles) assert.equal(guessTitle(entry), title, entry);
// No sentence after the authors: better no title than the venue passed off as one.
assert.equal(guessTitle('[9] Some Author. In Proceedings of Something, 2020.'), null);
assert.equal(guessTitle('Anonymous'), null);

// Geometry. One text item per line: [x, baseline y, text], 10pt type, 5pt per character.
const item = (x, y, str) => ({
  str,
  transform: [10, 0, 0, 10, x, y],
  width: str.length * 5,
  height: 10,
});
const twoColumns = [
  // Left column, x 50–290. Right column, x 310–550: its baselines sit between the left ones.
  item(50, 700, '[1] A. Left. A title in the left column that'),
  item(68, 690, 'runs on. In Venue, 2019.'),
  item(50, 680, '[2] B. Left. Another left title. 2018.'),
  item(310, 700, '[7] C. Right. A title in the right column'),
  item(328, 690, 'that wraps onto a second line for cer-'),
  item(328, 680, 'tain. In Venue, 2020.'),
  item(310, 670, '[8] D. Right. The next entry. 2021.'),
  item(50, 670, '[3] E. Left. Third. 2017.'),
  // A full-width running head does not hide the gutter the other lines leave.
  item(
    50,
    760,
    'A running head that spans the whole page from the left edge all the way to the right edge',
  ),
];
const segments = textSegments(twoColumns);
assert.equal(
  entryAt(segments, 310, 708),
  '[7] C. Right. A title in the right column that wraps onto a second line for certain. In Venue, 2020.',
  'An entry stays in its column, stops at the next label, and rejoins a hyphenated word',
);
assert.equal(
  entryAt(segments, 50, 708),
  '[1] A. Left. A title in the left column that runs on. In Venue, 2019.',
);

// Author–year lists have no labels: the next entry is the line back at the left edge.
const authorYear = [
  item(72, 500, 'Kingma, D. P. and Ba, J. Adam: A method for'),
  item(90, 490, 'stochastic optimization. In ICLR, 2015.'),
  item(72, 480, 'LeCun, Y., Bengio, Y., and Hinton, G. Deep'),
  item(90, 470, 'learning. Nature, 2015.'),
];
assert.equal(
  entryAt(textSegments(authorYear), 72, 508),
  'Kingma, D. P. and Ba, J. Adam: A method for stochastic optimization. In ICLR, 2015.',
);
// A line stretched around a long link leaves wide gaps; on a one-column page it is still one line.
const stretched = [
  { ...item(72, 300, '[28] GitHub.'), width: 60 },
  item(250, 300, 'Adding a workflow status badge.'),
  item(90, 290, 'https://example.org/a-very-long-link, 2024.'),
  item(72, 280, '[29] Next. Entry. 2023.'),
];
assert.equal(
  entryAt(textSegments(stretched), 72, 308),
  '[28] GitHub. Adding a workflow status badge. https://example.org/a-very-long-link, 2024.',
);

// End to end over a stand-in document: the link's own destination decides, nothing is looked up.
const fakePdf = (annotations, destinations) => ({
  numPages: 2,
  getPage: async (pageNumber) => ({
    getAnnotations: async () => (pageNumber === 1 ? annotations : []),
    getTextContent: async () => ({ items: pageNumber === 2 ? authorYear : [] }),
  }),
  getDestination: async (name) => destinations[name] ?? null,
  getPageIndex: async () => 1,
});
const pdf = fakePdf(
  [
    { id: '5R', subtype: 'Link', dest: 'cite.kingma2015' },
    { id: '6R', subtype: 'Link', dest: 'section.3' },
    { id: '7R', subtype: 'Link', dest: 'cite.whole-page' },
    { id: '8R', subtype: 'Link', url: 'https://example.org' },
  ],
  {
    'cite.kingma2015': [{ num: 9, gen: 0 }, { name: 'XYZ' }, 72, 508, null],
    'cite.whole-page': [{ num: 9, gen: 0 }, { name: 'Fit' }],
  },
);
assert.deepEqual(await citationPreview(pdf, 1, '5R'), {
  page: 2,
  text: 'Kingma, D. P. and Ba, J. Adam: A method for stochastic optimization. In ICLR, 2015.',
  title: 'Adam: A method for stochastic optimization',
});
assert.equal(await citationPreview(pdf, 1, '6R'), null, 'a section link is not a citation');
assert.equal(await citationPreview(pdf, 1, '7R'), null, 'a whole-page target names no entry');
assert.equal(await citationPreview(pdf, 1, '8R'), null, 'an external link has no destination');
assert.equal(await citationPreview(pdf, 1, 'missing'), null);

console.log('citation preview tests passed');
