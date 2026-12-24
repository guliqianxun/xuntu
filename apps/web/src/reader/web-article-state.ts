import type { ReadingSource } from '../guide/reading-guide.ts';

export type WebBlock =
  | { block_id: string; kind: 'heading'; level: number; text: string }
  | { block_id: string; kind: 'paragraph'; text: string }
  | { block_id: string; kind: 'blockquote'; text: string }
  | { block_id: string; kind: 'code_block'; language: string; code: string; lines: string[] }
  | { block_id: string; kind: 'math_block'; tex: string }
  | { block_id: string; kind: 'table'; headers: string[]; rows: string[][]; caption?: string }
  | { block_id: string; kind: 'list'; ordered: boolean; items: string[] }
  | {
      block_id: string;
      kind: 'figure';
      src: string;
      alt: string;
      caption: string;
      asset_sha256?: string;
      asset_filename?: string;
    };

export type WebSnapshot = {
  schema: 'web-snapshot@1';
  source_format?: string;
  title: string;
  origin_url: string;
  source_sha256: string;
  blocks: WebBlock[];
};

export type WebHighlight = {
  id: string;
  blockId: string;
  start: number;
  end: number;
  quote: string;
  color: string;
  comment: string;
  lineRange?: [number, number];
  selector?: { prefix: string; exact: string; suffix: string };
};

export type WebOutlineEntry = {
  blockId: string;
  title: string;
  level: number;
  highlightCount: number;
  /** Highlights whose nearest heading above is this one, in reading order. */
  marks: WebHighlight[];
};

export type TextSegment = {
  text: string;
  highlight?: WebHighlight;
};

export type TextSubrange = {
  start: number;
  end: number;
};

export type AnnotatedMathFragment =
  | { kind: 'text'; text: string; highlight?: WebHighlight }
  | { kind: 'math'; tex: string; display?: boolean; highlight?: WebHighlight };

export function sliceHighlightsForSubrange(
  highlights: WebHighlight[],
  rangeStart: number,
  rangeEnd: number,
): WebHighlight[] {
  if (rangeEnd <= rangeStart || !highlights.length) return [];
  const length = rangeEnd - rangeStart;
  const projected: WebHighlight[] = [];
  for (const hl of highlights) {
    if (hl.end <= rangeStart || hl.start >= rangeEnd) continue;
    const localStart = Math.max(0, hl.start - rangeStart);
    const localEnd = Math.min(length, hl.end - rangeStart);
    if (localEnd > localStart) {
      projected.push({
        ...hl,
        start: localStart,
        end: localEnd,
      });
    }
  }
  return projected;
}

export function listItemTextRanges(items: string[]): TextSubrange[] {
  const ranges: TextSubrange[] = [];
  let cursor = 0;
  for (const item of items) {
    const len = item.length;
    ranges.push({ start: cursor, end: cursor + len });
    cursor += len + 1;
  }
  return ranges;
}

export function tableCellTextRanges(
  headers: string[],
  rows: string[][],
): {
  headerRanges: TextSubrange[];
  rowRanges: TextSubrange[][];
} {
  let cursor = 0;
  const headerRanges: TextSubrange[] = [];
  if (headers.length > 0) {
    for (let i = 0; i < headers.length; i += 1) {
      const len = headers[i].length;
      headerRanges.push({ start: cursor, end: cursor + len });
      cursor += len + (i < headers.length - 1 ? 3 : 0);
    }
    if (rows.length > 0) cursor += 1;
  }
  const rowRanges: TextSubrange[][] = [];
  for (let r = 0; r < rows.length; r += 1) {
    const row = rows[r];
    const cells: TextSubrange[] = [];
    for (let c = 0; c < row.length; c += 1) {
      const len = row[c].length;
      cells.push({ start: cursor, end: cursor + len });
      cursor += len + (c < row.length - 1 ? 3 : 0);
    }
    rowRanges.push(cells);
    if (r < rows.length - 1) cursor += 1;
  }
  return { headerRanges, rowRanges };
}

export function codeLineTextRanges(
  lines: string[],
): Array<{ lineNo: number; start: number; end: number }> {
  const ranges: Array<{ lineNo: number; start: number; end: number }> = [];
  let cursor = 0;
  for (let idx = 0; idx < lines.length; idx += 1) {
    const len = lines[idx].length;
    ranges.push({ lineNo: idx + 1, start: cursor, end: cursor + len });
    cursor += len + 1;
  }
  return ranges;
}

export function findCodeLineHighlight(
  highlights: WebHighlight[],
  lineNo: number,
  lineStart: number,
  lineEnd: number,
): WebHighlight | null {
  if (!highlights.length) return null;
  const sorted = [...highlights].sort((a, b) => a.start - b.start || b.end - a.end);
  for (const hl of sorted) {
    if (hl.lineRange && hl.lineRange.length >= 2) {
      if (lineNo >= hl.lineRange[0] && lineNo <= hl.lineRange[1]) {
        return hl;
      }
    } else if (hl.start <= lineStart && hl.end >= lineEnd && lineEnd >= lineStart) {
      return hl;
    }
  }
  return null;
}

export function mergeMathTokensWithHighlights(
  text: string,
  highlights: WebHighlight[],
  tokens: Array<
    ({ kind: 'text'; value: string } | { kind: 'math'; tex: string; display?: boolean }) & {
      start: number;
      end: number;
    }
  >,
): AnnotatedMathFragment[] {
  if (!text || tokens.length === 0) return [];
  const valid = highlights
    .filter((hl) => hl.start >= 0 && hl.end > hl.start && hl.start < text.length)
    .map((hl) => ({ ...hl, end: Math.min(hl.end, text.length) }))
    .sort((a, b) => a.start - b.start || b.end - a.end);

  if (!valid.length) {
    return tokens.map((tok) =>
      tok.kind === 'text'
        ? { kind: 'text', text: tok.value }
        : { kind: 'math', tex: tok.tex, display: tok.display },
    );
  }

  const out: AnnotatedMathFragment[] = [];
  for (const tok of tokens) {
    if (tok.kind === 'text') {
      const subHls = sliceHighlightsForSubrange(valid, tok.start, tok.end);
      const segs = segmentBlockTextWithHighlights(tok.value, subHls);
      for (const seg of segs) {
        out.push({ kind: 'text', text: seg.text, highlight: seg.highlight });
      }
    } else {
      const overlapping = valid.find((hl) => hl.start < tok.end && hl.end > tok.start);
      out.push({
        kind: 'math',
        tex: tok.tex,
        display: tok.display,
        highlight: overlapping,
      });
    }
  }
  return out;
}

export function blockPlainText(block: WebBlock): string {
  switch (block.kind) {
    case 'heading':
    case 'paragraph':
    case 'blockquote':
      return block.text;
    case 'code_block':
      return block.code;
    case 'math_block':
      return block.tex;
    case 'list':
      return block.items.join('\n');
    case 'table': {
      const parts: string[] = [];
      if (block.headers.length) parts.push(block.headers.join(' | '));
      for (const row of block.rows) parts.push(row.join(' | '));
      return parts.join('\n');
    }
    case 'figure':
      return block.caption || block.alt || '';
  }
}

/**
 * The block at the top of the pane and how far into it the top is: in pixels, and as the share of
 * the block, which stays the same at another width or zoom. Blocks lie one under another, so the
 * search halves the list instead of measuring all of a long book. A block not on the page stands
 * for the next one that is.
 */
export function blockAtTop(
  ids: readonly string[],
  box: (id: string) => { top: number; height: number } | undefined,
  top: number,
): { block: string; offset: number; fraction: number } | null {
  const onPage = (from: number) => {
    for (let index = from; index < ids.length; index += 1) {
      const rect = box(ids[index]);
      if (rect) return { block: ids[index], rect };
    }
    return null;
  };
  let low = 0;
  let high = ids.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    const found = onPage(middle);
    // Nothing on the page from here on counts as below the top, so the halving stays in order.
    if (!found || found.rect.top + found.rect.height > top) high = middle;
    else low = middle + 1;
  }
  const found = onPage(low);
  if (!found) return null;
  const offset = top - found.rect.top; // < height: the block reaches below the top
  return {
    block: found.block,
    offset: Math.round(offset),
    fraction: Math.min(1, Math.max(0, offset / found.rect.height)),
  };
}

/**
 * Character-weighted whole-book reading progress index (#73 Phase 3).
 * Precomputes cumulative block weights once per snapshot so each scroll sample resolves in O(1)
 * without measuring off-screen `content-visibility: auto` blocks, while staying invariant across
 * font-size, line-height, page-width and screen-width reflows.
 */
export function createFlowProgressionIndex(blocks: readonly WebBlock[]) {
  const indexById = new Map<string, number>();
  const prefix = new Float64Array(blocks.length);
  const weights = new Float64Array(blocks.length);
  let total = 0;
  for (let i = 0; i < blocks.length; i += 1) {
    const block = blocks[i];
    indexById.set(block.block_id, i);
    prefix[i] = total;
    const weight = Math.max(16, blockPlainText(block).length);
    weights[i] = weight;
    total += weight;
  }
  return {
    total,
    indexOf: (blockId: string) => indexById.get(blockId),
    at(blockId: string, fraction: number, atBottom = false): number {
      if (!blocks.length) return 0;
      if (atBottom) return 1;
      const idx = indexById.get(blockId);
      if (idx === undefined || total <= 0) return 0;
      const clamped = Math.min(1, Math.max(0, Number.isFinite(fraction) ? fraction : 0));
      if (idx === 0 && clamped === 0) return 0;
      return Math.min(1, Math.max(0, (prefix[idx] + clamped * weights[idx]) / total));
    },
  };
}

/**
 * Binary-searches sorted heading block indices in O(log H) to find the active chapter without
 * scanning off-screen heading DOM rects (#73 Phase 3).
 */
export function activeHeadingIndex(
  headingBlockIndices: readonly number[],
  topBlockIndex: number,
  nextWithinLookahead = false,
): number {
  if (!headingBlockIndices.length) return 0;
  let low = 0;
  let high = headingBlockIndices.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (headingBlockIndices[mid] <= topBlockIndex) low = mid + 1;
    else high = mid;
  }
  const current = Math.max(0, low - 1);
  if (nextWithinLookahead && current + 1 < headingBlockIndices.length) {
    return current + 1;
  }
  return current;
}

/** O(1) intrinsic block height estimate for `contain-intrinsic-size` on deferred blocks. */
export function estimateWebBlockHeight(block: WebBlock): number {
  switch (block.kind) {
    case 'heading':
      return block.level <= 2 ? 58 : 44;
    case 'paragraph':
    case 'blockquote':
      return Math.max(44, Math.min(560, Math.ceil(Math.max(1, block.text.length) / 42) * 28 + 12));
    case 'code_block':
      return Math.max(68, Math.min(640, block.lines.length * 22 + 44));
    case 'list':
      return Math.max(52, Math.min(560, block.items.length * 30 + 16));
    case 'table':
      return Math.max(88, Math.min(600, (block.rows.length + 1) * 34 + 24));
    case 'math_block':
      return 76;
    case 'figure':
      return 260;
  }
}

export function buildWebOutline(blocks: WebBlock[], highlights: WebHighlight[]): WebOutlineEntry[] {
  const headings: { index: number; blockId: string; title: string; level: number }[] = [];
  blocks.forEach((block, index) => {
    if (block.kind === 'heading') {
      headings.push({
        index,
        blockId: block.block_id,
        title: block.text,
        level: block.level,
      });
    }
  });
  if (!headings.length) return [];

  const blockIndexById = new Map(blocks.map((block, index) => [block.block_id, index]));
  const hlIndices = highlights
    .map((hl) => blockIndexById.get(hl.blockId))
    .filter((idx): idx is number => idx !== undefined);

  const marks = headings.map((): WebHighlight[] => []);
  const located = highlights.flatMap((hl) => {
    const index = blockIndexById.get(hl.blockId);
    return index === undefined ? [] : [{ hl, index }];
  });
  located.sort((a, b) => a.index - b.index || a.hl.start - b.hl.start);
  for (const { hl, index } of located) {
    let at = 0; // marks above the first heading go to the first
    headings.forEach((entry, hIdx) => {
      if (entry.index <= index) at = hIdx;
    });
    marks[at].push(hl);
  }

  return headings.map((entry, hIdx) => {
    let endBlockIndex = blocks.length;
    for (let j = hIdx + 1; j < headings.length; j += 1) {
      if (headings[j].level <= entry.level) {
        endBlockIndex = headings[j].index;
        break;
      }
    }
    const count = hlIndices.filter((idx) => idx >= entry.index && idx < endBlockIndex).length;
    return {
      blockId: entry.blockId,
      title: entry.title,
      level: entry.level,
      highlightCount: count,
      marks: marks[hIdx],
    };
  });
}

export function segmentBlockTextWithHighlights(
  text: string,
  highlights: WebHighlight[],
): TextSegment[] {
  if (!text) return [];
  const valid = highlights
    .filter((hl) => hl.start >= 0 && hl.end > hl.start && hl.start < text.length)
    .map((hl) => ({ ...hl, end: Math.min(hl.end, text.length) }))
    .sort((a, b) => a.start - b.start || b.end - a.end);

  if (!valid.length) return [{ text }];

  const segments: TextSegment[] = [];
  let cursor = 0;
  for (const hl of valid) {
    if (hl.end <= cursor) continue;
    const segStart = Math.max(hl.start, cursor);
    if (segStart > cursor) {
      segments.push({ text: text.slice(cursor, segStart) });
    }
    segments.push({ text: text.slice(segStart, hl.end), highlight: hl });
    cursor = hl.end;
  }
  if (cursor < text.length) {
    segments.push({ text: text.slice(cursor) });
  }
  return segments;
}

export function buildSelector(
  fullText: string,
  start: number,
  end: number,
): { prefix: string; exact: string; suffix: string } {
  return {
    prefix: fullText.slice(Math.max(0, start - 32), start),
    exact: fullText.slice(start, end),
    suffix: fullText.slice(end, Math.min(fullText.length, end + 32)),
  };
}

/**
 * Resolve exact Unicode offsets inside `fullText` even when the rendered DOM contains
 * KaTeX inline-math spans or structured list/table separators that shift raw DOM offsets.
 */
export function resolveBlockSelectionOffsets(
  fullText: string,
  domOffsets: { start: number; end: number } | null,
  rawSelectedText: string,
): { start: number; end: number; quote: string } | null {
  const trimmed = rawSelectedText.trim();
  if (!trimmed || !fullText) return null;

  if (domOffsets && domOffsets.start >= 0 && domOffsets.end <= fullText.length) {
    const direct = fullText.slice(domOffsets.start, domOffsets.end);
    if (direct.trim() && (direct === rawSelectedText || direct.trim() === trimmed)) {
      return { start: domOffsets.start, end: domOffsets.end, quote: direct };
    }
  }

  // Fallback: locate the occurrence of trimmed text nearest to the approximate DOM offset.
  const approxStart = domOffsets ? Math.max(0, Math.min(fullText.length, domOffsets.start)) : 0;
  const searchCandidates = [rawSelectedText, trimmed, trimmed.replace(/\s+/g, ' ')];
  for (const needle of searchCandidates) {
    if (!needle) continue;
    let bestIdx = -1;
    let bestDist = Number.POSITIVE_INFINITY;
    let from = 0;
    while (from <= fullText.length) {
      const idx = fullText.indexOf(needle, from);
      if (idx === -1) break;
      const dist = Math.abs(idx - approxStart);
      if (dist < bestDist) {
        bestDist = dist;
        bestIdx = idx;
      }
      from = idx + 1;
    }
    if (bestIdx !== -1) {
      const end = bestIdx + needle.length;
      return { start: bestIdx, end, quote: fullText.slice(bestIdx, end) };
    }
  }

  // Final fallback for whitespace-normalized multi-cell or KaTeX selections: anchor first/last token.
  const tokens = trimmed.split(/\s+/).filter((tok) => tok.length >= 2);
  if (tokens.length >= 2) {
    const firstIdx = fullText.indexOf(tokens[0], Math.max(0, approxStart - 80));
    const startIdx = firstIdx !== -1 ? firstIdx : fullText.indexOf(tokens[0]);
    if (startIdx !== -1) {
      const lastTok = tokens[tokens.length - 1];
      const endIdx = fullText.indexOf(lastTok, startIdx);
      if (endIdx !== -1 && endIdx - startIdx <= trimmed.length * 3 + 64) {
        const end = endIdx + lastTok.length;
        return { start: startIdx, end, quote: fullText.slice(startIdx, end) };
      }
    }
  }

  return null;
}

export type WebSearchMatch = {
  id: string;
  blockId: string;
  blockKind: WebBlock['kind'];
  start: number;
  end: number;
  before: string;
  text: string;
  after: string;
};

export type WebSearchResult = {
  query: string;
  totalMatches: number;
  matches: WebSearchMatch[];
};

function foldTextWithOffsets(raw: string): {
  folded: string;
  origStarts: number[];
  origEnds: number[];
} {
  let folded = '';
  const origStarts: number[] = [];
  const origEnds: number[] = [];
  let inSpace = false;

  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (/\s/.test(ch)) {
      if (!inSpace && folded.length > 0) {
        folded += ' ';
        origStarts.push(i);
        origEnds.push(i + 1);
      } else if (inSpace && origEnds.length > 0) {
        origEnds[origEnds.length - 1] = i + 1;
      }
      inSpace = true;
    } else {
      folded += ch.toLowerCase();
      origStarts.push(i);
      origEnds.push(i + 1);
      inSpace = false;
    }
  }
  return { folded, origStarts, origEnds };
}

export function searchWebSnapshotBlocks(
  blocks: WebBlock[],
  rawQuery: string,
  limit = 200,
): WebSearchResult {
  const needle = rawQuery.trim().replace(/\s+/g, ' ').toLowerCase();
  if (!needle) {
    return { query: '', totalMatches: 0, matches: [] };
  }

  let totalMatches = 0;
  const matches: WebSearchMatch[] = [];

  for (const block of blocks) {
    const searchable =
      block.kind === 'table' && block.caption
        ? `${block.caption}\n${blockPlainText(block)}`
        : blockPlainText(block);
    if (!searchable) continue;

    const { folded, origStarts, origEnds } = foldTextWithOffsets(searchable);
    let from = 0;
    while (from <= folded.length) {
      const idx = folded.indexOf(needle, from);
      if (idx === -1) break;
      totalMatches += 1;
      if (matches.length < limit) {
        const start = origStarts[idx] ?? 0;
        const end = origEnds[idx + needle.length - 1] ?? start;
        const snippetStart = Math.max(0, start - 36);
        const snippetEnd = Math.min(searchable.length, end + 36);
        matches.push({
          id: `${block.block_id}:${totalMatches}`,
          blockId: block.block_id,
          blockKind: block.kind,
          start,
          end,
          before: (snippetStart > 0 ? '…' : '') + searchable.slice(snippetStart, start),
          text: searchable.slice(start, end),
          after: searchable.slice(end, snippetEnd) + (snippetEnd < searchable.length ? '…' : ''),
        });
      }
      from = idx + needle.length;
    }
  }

  return { query: needle, totalMatches, matches };
}

export function webSelectionToReadingSource(params: {
  blockId: string;
  start: number;
  end: number;
  fullText: string;
  kind?: ReadingSource['kind'];
  lineRange?: [number, number];
  annotationId?: string;
}): ReadingSource {
  const quote = params.fullText.slice(params.start, params.end);
  return {
    page: 1,
    quote,
    kind: params.kind || 'text',
    origin: params.annotationId ? 'annotation' : 'selection',
    ...(params.annotationId ? { annotationId: params.annotationId } : {}),
    webAnchor: {
      blockId: params.blockId,
      start: params.start,
      end: params.end,
      ...(params.lineRange ? { lineRange: params.lineRange } : {}),
      selector: buildSelector(params.fullText, params.start, params.end),
    },
  };
}

export function webHighlightToReadingSource(hl: WebHighlight): ReadingSource {
  return {
    page: 1,
    quote: hl.quote,
    kind: 'text',
    origin: 'annotation',
    annotationId: hl.id,
    webAnchor: {
      blockId: hl.blockId,
      start: hl.start,
      end: hl.end,
      ...(hl.lineRange ? { lineRange: hl.lineRange } : {}),
      ...(hl.selector ? { selector: structuredClone(hl.selector) } : {}),
    },
  };
}
