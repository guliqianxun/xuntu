/**
 * 引用悬停: what an in-document link points at, read from the PDF's own text. Nothing is looked up
 * or generated: the preview is the bibliography entry as printed, so it can be wrong only in where
 * it starts and stops, never in what it says.
 */

/** The part of a pdf.js text item this needs; `transform` is [a, b, c, d, x, y] in PDF points. */
export type PdfTextItem = { str: string; transform: number[]; width: number; height: number };

export type CitationPreview = {
  /** 1-based page the entry is printed on. */
  page: number;
  /** The entry as printed, lines joined. */
  text: string;
  /** The stretch of `text` that is the cited work's title, when the entry's style gives it away. */
  title: string | null;
};

type Segment = { x0: number; x1: number; y: number; height: number; text: string };

// hyperref names each anchor after what it marks. These are not bibliography entries, and the text
// at a figure or an equation is no use as a preview.
const NOT_A_CITATION =
  /^(section|subsection|subsubsection|paragraph|chapter|part|appendix|figure|subfigure|table|equation|AMS|Hfootnote|footnote|page|Item|theorem|lemma|proposition|corollary|definition|algorithm|ALC|lstlisting|lstnumber|Doc-Start)\b/i;

/** Whether a link destination can be a bibliography entry at all. */
export function mayBeCitation(dest: unknown): boolean {
  if (Array.isArray(dest)) return true;
  return typeof dest === 'string' && !NOT_A_CITATION.test(dest);
}

/** hyperref's own name for a bibliography entry: no need to check what the text looks like. */
export const isNamedCitation = (dest: unknown) => typeof dest === 'string' && /^cite\./.test(dest);

/**
 * Text items → the line pieces a reader sees. On a two-column page each line is cut at the gutter,
 * so the two columns of a reference list never run into each other.
 *
 * ponytail: the gutter is looked for at the middle of the text block only, and only when most
 * lines that cross the middle leave a gap there. Three columns, or columns of unequal width, read
 * as one; cluster the gaps by x if such layouts matter.
 */
export function textSegments(items: readonly PdfTextItem[]): Segment[] {
  const upright = items
    .filter((item) => Math.abs(item.transform[1]) < 0.01 && Math.abs(item.transform[2]) < 0.01)
    .map((item) => ({
      x0: item.transform[4],
      x1: item.transform[4] + item.width,
      y: item.transform[5],
      height: item.height || Math.abs(item.transform[3]),
      str: item.str,
    }))
    .sort((a, b) => b.y - a.y);
  const lines: (typeof upright)[] = [];
  for (let start = 0; start < upright.length;) {
    const tolerance = Math.max(2, upright[start].height * 0.35);
    let end = start + 1;
    while (end < upright.length && upright[start].y - upright[end].y <= tolerance) end++;
    lines.push(upright.slice(start, end).sort((a, b) => a.x0 - b.x0));
    start = end;
  }
  const inked = upright.filter((item) => item.str.trim());
  const middle =
    (Math.min(...inked.map((item) => item.x0)) + Math.max(...inked.map((item) => item.x1))) / 2;
  /** Where this line leaves the middle of the page empty: the index of the first item past it. */
  const gutterAt = (line: typeof upright) => {
    const words = line.filter((item) => item.str.trim());
    const right = words.findIndex((item) => item.x0 > middle - 6);
    if (right <= 0) return -1;
    const leftEdge = Math.max(...words.slice(0, right).map((item) => item.x1));
    return leftEdge < middle + 6 && words[right].x0 - leftEdge >= 8
      ? line.indexOf(words[right])
      : -1;
  };
  const crossing = lines.filter((line) => {
    const words = line.filter((item) => item.str.trim());
    return words.some((item) => item.x1 < middle) && words.some((item) => item.x0 > middle);
  });
  const twoColumns =
    crossing.length >= 3 &&
    crossing.filter((line) => gutterAt(line) >= 0).length >= crossing.length * 0.6;

  const segments: Segment[] = [];
  for (const line of lines) {
    const cut = twoColumns ? gutterAt(line) : -1;
    for (const part of cut > 0 ? [line.slice(0, cut), line.slice(cut)] : [line]) {
      let piece: Segment | null = null;
      for (const item of part) {
        if (!item.str.trim()) {
          // A space item only separates words; it never starts a piece or stretches one.
          if (piece && !piece.text.endsWith(' ')) piece.text += ' ';
          continue;
        }
        if (!piece) {
          piece = { x0: item.x0, x1: item.x1, y: item.y, height: item.height, text: item.str };
          segments.push(piece);
          continue;
        }
        const spaced = piece.text.endsWith(' ') || item.str.startsWith(' ');
        if (item.x0 - piece.x1 > item.height * 0.3 && !spaced) piece.text += ' ';
        piece.text += item.str;
        piece.x1 = Math.max(piece.x1, item.x1);
      }
    }
  }
  return segments;
}

const LABEL = /^\s*(\[[^\]]{1,24}\]|\(?\d{1,3}[.)])\s/;

/**
 * The entry that starts at a link's target (`left`, `top` in PDF points, `left` when the target
 * gives one) and runs to where the next entry begins.
 *
 * ponytail: line geometry only. It stops at the next label, at a line back at the entry's left
 * edge after indented ones, at a wider-than-usual line gap, or after 30 lines; an entry that
 * continues in the next column or on the next page is cut there. Parsed references from the
 * server would replace this if the cut proves wrong too often.
 */
export function entryAt(segments: readonly Segment[], left: number | null, top: number): string {
  const below = segments.filter((segment) => segment.y <= top - 1);
  const inColumn = (segment: Segment) =>
    left === null || (segment.x0 - 30 <= left && left <= segment.x1);
  const first =
    below.filter(inColumn).sort((a, b) => b.y - a.y || a.x0 - b.x0)[0] ??
    below.sort((a, b) => b.y - a.y || a.x0 - b.x0)[0];
  if (!first) return '';
  const column = below
    .filter(
      (segment) =>
        segment !== first &&
        segment.y < first.y &&
        // A later line never starts left of the entry's first: that would be the next column over.
        segment.x0 >= first.x0 - 3 &&
        segment.x0 < first.x1,
    )
    .sort((a, b) => b.y - a.y);
  const labelled = LABEL.test(first.text);
  const lines = [first];
  let pitch = 0;
  let indented = false;
  for (const segment of column) {
    const previous = lines[lines.length - 1];
    const gap = previous.y - segment.y;
    if (lines.length >= 30) break;
    if (pitch ? gap > pitch * 1.45 : gap > previous.height * 2.2) break;
    if (labelled && LABEL.test(segment.text)) break;
    const atEdge = segment.x0 <= first.x0 + 1.5;
    if (atEdge && indented) break;
    if (!atEdge) indented = true;
    pitch ||= gap;
    lines.push(segment);
  }
  return joinLines(lines.map((line) => line.text));
}

/** Lines → running text; a word hyphenated across a line break is put back together. */
function joinLines(lines: readonly string[]): string {
  let text = '';
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) continue;
    // ponytail: a compound that happens to break at its own hyphen ("self-\nsupervised") loses
    // the hyphen too. Keep the hyphen if titles come out worse than they would with it.
    if (/[A-Za-z]-$/.test(text) && /^[a-z]/.test(line)) text = text.slice(0, -1) + line;
    // Before a capital the hyphen is the word's own: "Le-" / "Cun", "Decision-" / "Making".
    else if (/[A-Za-z]-$/.test(text) && /^\p{Lu}/u.test(line)) text += line;
    else text += (text ? ' ' : '') + line;
  }
  return text.replace(/\s+/g, ' ').trim();
}

/** A year, and no caption or heading word in front: good enough to call the text a reference. */
export function looksLikeReference(text: string): boolean {
  return (
    text.length > 30 &&
    /\b(1[89]|20)\d{2}[a-z]?\b/.test(text) &&
    !/^\W*(fig(ure)?|table|tab|algorithm|listing|appendix|section|sec|equation|eq|theorem|lemma)\b/i.test(
      text,
    )
  );
}

const PARTICLES = new Set([
  'van',
  'von',
  'der',
  'den',
  'de',
  'del',
  'della',
  'di',
  'da',
  'dos',
  'du',
  'la',
  'le',
  'ten',
  'ter',
  'bin',
  'al',
  'el',
]);
// A dot after an initial, "et al" or "vs" is not the end; "?" ends a title only before a capital.
const SENTENCE_END =
  /(?<=[\p{L}\p{N})\]’'”"]{2})(?<!\b(?:et al|vs))\.\s+|(?<=[?!])\s+(?=\p{Lu}|arXiv\b|https?:)/u;

/** After an author's initial: does what follows read as a title, not as the rest of a name? */
function startsTitle(chunk: string, endsWithComma: boolean): boolean {
  if (/(?:^|\s)(?:and|&)\s+\p{Lu}/u.test(chunk)) return false;
  const words = chunk.trim().split(/\s+/);
  if (words.some((word) => /^\p{Ll}/u.test(word) && !PARTICLES.has(word.toLowerCase())))
    return true;
  return words.length >= 4 || (!endsWithComma && words.length >= 2);
}

/** Everything after the author list, or null when no place reads as its end. */
function afterAuthors(body: string): string | null {
  for (const dot of body.matchAll(/\.\s+/g)) {
    const before = body.slice(0, dot.index);
    const after = body.slice(dot.index + dot[0].length);
    // "J. Smith" and "Smith, J." both put a dot after an initial; only a word's dot ends a list.
    if (!/(?:^|[\s.(-])\p{Lu}$/u.test(before)) return after;
    const stop = after.search(/[,.?!]/);
    const chunk = stop < 0 ? after : after.slice(0, stop);
    if (startsTitle(chunk, after[stop] === ',')) return after;
  }
  return null;
}

/**
 * The title inside an entry, for the styles that mark it: quoted (IEEE), after a parenthesised
 * year (APA), or the sentence after the author list. Null when none of these fits.
 *
 * ponytail: punctuation and capitals only, so a style that separates authors and title some other
 * way (a colon, a line break) gets no title, and an odd author list can get the wrong sentence.
 * The card shows what it would copy, and the whole entry stays copyable.
 */
export function guessTitle(entry: string): string | null {
  const body = entry.replace(LABEL, '');
  const quoted = /[“"]([^”"]{12,300})[”"]/.exec(body);
  const year = /\(\s*(?:1[89]|20)\d{2}[a-z]?\s*\)[.,:]?\s+/.exec(body);
  const rest = quoted
    ? quoted[1]
    : year
      ? body.slice(year.index + year[0].length)
      : afterAuthors(body);
  const title = rest
    ?.split(SENTENCE_END)[0]
    .replace(/[.,;]+$/, '')
    // "…vision algorithms, 2008": a year with no sentence of its own is not part of the title.
    .replace(/,\s*(?:1[89]|20)\d{2}[a-z]?$/, '')
    .trim();
  // A venue, a year or a link where the title should be means the guess landed on the wrong sentence.
  const plausible =
    !!title &&
    title.length >= 4 &&
    title.length <= 300 &&
    /\p{L}{3}/u.test(title) &&
    !/^(in\s|proceedings\b|arxiv\b|https?:|www\.|corr\b)/i.test(title);
  return plausible ? title : null;
}

/** The slice of pdf.js this reads, so a test can stand in for a real document. */
type PdfSource = {
  numPages: number;
  getPage(pageNumber: number): Promise<{
    getAnnotations(): Promise<{ id: string; subtype: string; dest?: unknown }[]>;
    getTextContent(): Promise<{ items: unknown[] }>;
  }>;
  getDestination(id: string): Promise<unknown[] | null>;
  getPageIndex(ref: never): Promise<number>;
};

const cache = new WeakMap<object, Map<string, Promise<CitationPreview | null>>>();

/** The preview for one link annotation on one page, or null when the link is not a citation. */
export function citationPreview(
  pdf: PdfSource,
  pageNumber: number,
  annotationId: string,
): Promise<CitationPreview | null> {
  const previews = cache.get(pdf) ?? new Map<string, Promise<CitationPreview | null>>();
  cache.set(pdf, previews);
  const key = `${pageNumber}:${annotationId}`;
  const known = previews.get(key);
  if (known) return known;
  const preview = readPreview(pdf, pageNumber, annotationId).catch(() => null);
  previews.set(key, preview);
  return preview;
}

async function readPreview(
  pdf: PdfSource,
  pageNumber: number,
  annotationId: string,
): Promise<CitationPreview | null> {
  const annotations = await (await pdf.getPage(pageNumber)).getAnnotations();
  const dest = annotations.find(
    (item) => item.id === annotationId && item.subtype === 'Link',
  )?.dest;
  if (!mayBeCitation(dest)) return null;
  const explicit = typeof dest === 'string' ? await pdf.getDestination(dest) : (dest as unknown[]);
  if (!explicit?.length) return null;
  const ref = explicit[0];
  const pageIndex = typeof ref === 'number' ? ref : ref ? await pdf.getPageIndex(ref as never) : -1;
  if (!Number.isInteger(pageIndex) || pageIndex < 0 || pageIndex >= pdf.numPages) return null;
  // [page, /XYZ left top zoom], [page, /FitH top], [page, /FitR left bottom right top].
  const kind = (explicit[1] as { name?: string } | undefined)?.name;
  const number = (value: unknown) =>
    typeof value === 'number' && Number.isFinite(value) ? value : null;
  const left = kind === 'XYZ' || kind === 'FitR' ? number(explicit[2]) : null;
  const top =
    kind === 'XYZ'
      ? number(explicit[3])
      : kind === 'FitH' || kind === 'FitBH'
        ? number(explicit[2])
        : kind === 'FitR'
          ? number(explicit[5])
          : null;
  // A target that is a whole page says nothing about which entry was meant.
  if (top === null) return null;
  const content = await (await pdf.getPage(pageIndex + 1)).getTextContent();
  const items = content.items.filter(
    (item): item is PdfTextItem => typeof (item as PdfTextItem).str === 'string',
  );
  const text = entryAt(textSegments(items), left, top);
  if (!text || !(isNamedCitation(dest) || looksLikeReference(text))) return null;
  return { page: pageIndex + 1, text, title: guessTitle(text) };
}
