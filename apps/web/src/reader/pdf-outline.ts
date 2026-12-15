import type { PDFDocumentProxy } from 'pdfjs-dist';
import { positionPages } from './pdf-positions.mjs';
import type { NativeAnnotation } from './paper-reader-state.ts';

export type PdfOutlineNode = {
  id: string;
  title: string;
  page: number;
  fraction: number;
  level: number;
  children: PdfOutlineNode[];
};

export type PdfOutlineResult = {
  source: 'embedded' | 'detected' | 'empty';
  nodes: PdfOutlineNode[];
};

type RawOutlineItem = {
  title?: string;
  dest?: string | unknown[] | null;
  items?: RawOutlineItem[];
};

const STANDALONE_HEADINGS =
  /^(?:abstract|introduction|background|preliminar(?:y|ies)|related\s+works?|method(?:s|ology)?|approach|experiments?|evaluation|results?|discussion|limitations?|conclusion(?:s)?|acknowledg(?:e)?ments?|references|bibliography|appendix|supplementary|摘要|引言|相关工作|方法|实验|讨论|结论|致谢|参考文献|附录)$/i;

const NUMBERED_HEADING =
  /^(?:([1-9]\d?(?:\.[1-9]\d?){0,2})\.?|[IVX]{1,4}\.|[A-D](?:\.\d+)?\.|[一二三四五六七八九十]+、)\s+\S+/;

export function normalizeOutlineTitle(raw: string): string {
  return raw.replace(/\s+/g, ' ').trim();
}

export function classifyHeadingLine(
  text: string,
  fontHeight: number,
  medianHeight: number,
): number | null {
  const cleaned = normalizeOutlineTitle(text);
  if (!cleaned || cleaned.length > 110) return null;
  if (/^(?:figure|fig\.|table|tab\.|algorithm|eq\.)\s*\d+/i.test(cleaned)) return null;
  if (/[.;:,]$/.test(cleaned) && cleaned.length > 45) return null;

  if (STANDALONE_HEADINGS.test(cleaned)) {
    return fontHeight >= medianHeight * 0.98 ? 0 : null;
  }

  const numbered = cleaned.match(NUMBERED_HEADING);
  if (!numbered) return null;
  const wordCount = cleaned.split(/\s+/).length;
  if (wordCount > 16) return null;
  if (fontHeight < medianHeight * 0.96) return null;

  const numToken = numbered[1];
  if (!numToken) return 0;
  const depth = numToken.split('.').length - 1;
  return Math.min(2, depth);
}

export function buildTreeFromFlatHeadings(
  flat: { title: string; page: number; fraction: number; level: number }[],
): PdfOutlineNode[] {
  const roots: PdfOutlineNode[] = [];
  const stack: PdfOutlineNode[] = [];

  flat.forEach((entry, index) => {
    const node: PdfOutlineNode = {
      id: `sec-${index + 1}`,
      title: entry.title,
      page: entry.page,
      fraction: entry.fraction,
      level: entry.level,
      children: [],
    };
    while (stack.length > 0 && stack[stack.length - 1].level >= node.level) {
      stack.pop();
    }
    if (stack.length === 0) {
      roots.push(node);
    } else {
      stack[stack.length - 1].children.push(node);
    }
    stack.push(node);
  });

  return roots;
}

export function flattenOutline(nodes: PdfOutlineNode[]): PdfOutlineNode[] {
  const out: PdfOutlineNode[] = [];
  const walk = (list: PdfOutlineNode[]) => {
    for (const item of list) {
      out.push(item);
      if (item.children.length) walk(item.children);
    }
  };
  walk(nodes);
  return out;
}

export function activeOutlineId(nodes: PdfOutlineNode[], currentPage: number): string | null {
  const flat = flattenOutline(nodes);
  let best: PdfOutlineNode | null = null;
  for (const item of flat) {
    if (item.page <= currentPage) {
      if (!best || item.page >= best.page) {
        best = item;
      }
    }
  }
  return best?.id || flat[0]?.id || null;
}

export function sectionAnnotationCounts(
  nodes: PdfOutlineNode[],
  annotations: NativeAnnotation[],
  pageCount: number,
): Map<string, number> {
  const counts = new Map<string, number>();
  if (!nodes.length || !annotations.length) return counts;

  const flat = flattenOutline(nodes);
  const annPages = annotations.map((ann) => {
    const pages = positionPages(ann.position);
    return pages.length ? pages[0].pageIndex + 1 : ann.position.pageIndex + 1;
  });

  for (let i = 0; i < flat.length; i += 1) {
    const current = flat[i];
    let endPage = pageCount + 1;
    for (let j = i + 1; j < flat.length; j += 1) {
      if (flat[j].level <= current.level && flat[j].page > current.page) {
        endPage = flat[j].page;
        break;
      }
    }
    let total = 0;
    for (const p of annPages) {
      if (endPage > current.page ? p >= current.page && p < endPage : p === current.page) {
        total += 1;
      }
    }
    if (total > 0) counts.set(current.id, total);
  }
  return counts;
}

/** The reader's marks under the section they fall in, in reading order. */
export function sectionMarks(
  nodes: PdfOutlineNode[],
  annotations: NativeAnnotation[],
): Map<string, NativeAnnotation[]> {
  const pageOf = (ann: NativeAnnotation) =>
    (positionPages(ann.position)[0]?.pageIndex ?? ann.position.pageIndex) + 1;
  const marks = new Map<string, NativeAnnotation[]>();
  const ordered = [...annotations].sort(
    (a, b) => pageOf(a) - pageOf(b) || a.sortIndex.localeCompare(b.sortIndex),
  );
  for (const ann of ordered) {
    // ponytail: page-level — a mark above a heading on that heading's own page is filed under it,
    // and marks before the first heading go to the first. Compare y (per column) if it misfiles.
    const id = activeOutlineId(nodes, pageOf(ann));
    if (id) marks.set(id, [...(marks.get(id) ?? []), ann]);
  }
  return marks;
}

async function resolveOutlineDestination(
  pdf: PDFDocumentProxy,
  dest: string | unknown[] | null | undefined,
  pageHeights: Map<number, number>,
): Promise<{ page: number; fraction: number } | null> {
  if (!dest) return null;
  let explicit: unknown[] | null = null;
  if (typeof dest === 'string') {
    try {
      explicit = await pdf.getDestination(dest);
    } catch {
      return null;
    }
  } else if (Array.isArray(dest)) {
    explicit = dest;
  }
  if (!explicit || !explicit.length) return null;

  const ref = explicit[0];
  let pageIndex: number | null = null;
  if (typeof ref === 'number' && Number.isInteger(ref)) {
    pageIndex = ref;
  } else if (ref && typeof ref === 'object') {
    try {
      pageIndex = await pdf.getPageIndex(ref as Parameters<PDFDocumentProxy['getPageIndex']>[0]);
    } catch {
      return null;
    }
  }
  if (pageIndex === null || pageIndex < 0 || pageIndex >= pdf.numPages) return null;

  const pageNumber = pageIndex + 1;
  let fraction = 0;
  const kindObj = explicit[1] as { name?: string } | undefined;
  const rawTop = explicit[3];
  if (kindObj?.name === 'XYZ' && typeof rawTop === 'number' && Number.isFinite(rawTop)) {
    let pageHeight = pageHeights.get(pageNumber);
    if (pageHeight === undefined) {
      try {
        const page = await pdf.getPage(pageNumber);
        pageHeight = page.getViewport({ scale: 1 }).height;
        pageHeights.set(pageNumber, pageHeight);
      } catch {
        pageHeight = 0;
      }
    }
    if (pageHeight > 0) {
      fraction = Math.max(0, Math.min(0.92, (pageHeight - rawTop - 16) / pageHeight));
    }
  }
  return { page: pageNumber, fraction };
}

async function convertEmbeddedOutline(
  pdf: PDFDocumentProxy,
  items: RawOutlineItem[],
  level: number,
  counter: { value: number },
  pageHeights: Map<number, number>,
): Promise<PdfOutlineNode[]> {
  const result: PdfOutlineNode[] = [];
  for (const item of items) {
    const title = normalizeOutlineTitle(item.title || '');
    const resolved = await resolveOutlineDestination(pdf, item.dest, pageHeights);
    const children = item.items?.length
      ? await convertEmbeddedOutline(pdf, item.items, level + 1, counter, pageHeights)
      : [];
    if (!title && !children.length) continue;
    const page = resolved?.page ?? children[0]?.page;
    const fraction = resolved?.fraction ?? children[0]?.fraction ?? 0;
    if (!page) continue;
    counter.value += 1;
    result.push({
      id: `bm-${counter.value}`,
      title: title || `第 ${page} 页章节`,
      page,
      fraction,
      level,
      children,
    });
  }
  return result;
}

export type PdfPageLine = { y: number; x: number; x1: number; height: number; parts: string[] };

export async function extractPdfPageLines(
  page: Awaited<ReturnType<PDFDocumentProxy['getPage']>>,
  maxGapPx = 260,
): Promise<{
  lines: PdfPageLine[];
  heights: number[];
  viewportWidth: number;
  viewportHeight: number;
}> {
  const viewport = page.getViewport({ scale: 1 });
  const content = await page.getTextContent();
  const lines: PdfPageLine[] = [];
  const heights: number[] = [];

  for (const raw of content.items) {
    if (!('str' in raw) || typeof raw.str !== 'string') continue;
    const text = raw.str;
    if (!text.trim()) continue;
    const tx = raw.transform as number[];
    const x = Number(tx?.[4] ?? 0);
    const y = Number(tx?.[5] ?? 0);
    const h = Math.abs(Number(raw.height || tx?.[3] || 10));
    const itemW = Math.abs(Number(('width' in raw ? raw.width : 0) || text.length * h * 0.5));
    const right = x + Math.max(itemW, h * 0.5);
    heights.push(h);
    const prev = lines.at(-1);
    if (prev && Math.abs(prev.y - y) <= Math.max(2.5, h * 0.4) && Math.abs(x - prev.x) < maxGapPx) {
      prev.parts.push(text);
      prev.x = Math.min(prev.x, x);
      prev.x1 = Math.max(prev.x1, right);
      prev.height = Math.max(prev.height, h);
    } else {
      lines.push({ y, x, x1: right, height: h, parts: [text] });
    }
  }
  return {
    lines,
    heights,
    viewportWidth: viewport.width,
    viewportHeight: viewport.height,
  };
}

async function detectHeuristicOutline(pdf: PDFDocumentProxy): Promise<PdfOutlineNode[]> {
  const maxScanPages = Math.min(pdf.numPages, 50);
  const candidates: { title: string; page: number; fraction: number; level: number }[] = [];
  const seenTitles = new Set<string>();

  for (let pageNum = 1; pageNum <= maxScanPages; pageNum += 1) {
    try {
      const page = await pdf.getPage(pageNum);
      const { lines, heights, viewportHeight } = await extractPdfPageLines(page, 260);
      if (!heights.length) continue;
      const sortedH = [...heights].sort((a, b) => a - b);
      const medianH = sortedH[Math.floor(sortedH.length / 2)] || 10;

      for (const line of lines) {
        const lineText = normalizeOutlineTitle(line.parts.join(' '));
        const level = classifyHeadingLine(lineText, line.height, medianH);
        if (level === null) continue;
        const dedupeKey = lineText.toLowerCase();
        if (seenTitles.has(dedupeKey)) continue;
        seenTitles.add(dedupeKey);
        const fraction =
          viewportHeight > 0
            ? Math.max(0, Math.min(0.92, (viewportHeight - line.y - 18) / viewportHeight))
            : 0;
        candidates.push({ title: lineText, page: pageNum, fraction, level });
      }
    } catch {
      // Ignore individual unreadable pages during heuristic heading scan.
    }
  }

  return buildTreeFromFlatHeadings(candidates);
}

const outlineCache = new WeakMap<PDFDocumentProxy, Promise<PdfOutlineResult>>();

export function readPdfOutline(pdf: PDFDocumentProxy): Promise<PdfOutlineResult> {
  const existing = outlineCache.get(pdf);
  if (existing) return existing;

  const task = (async (): Promise<PdfOutlineResult> => {
    try {
      const rawOutline = (await pdf.getOutline()) as RawOutlineItem[] | null;
      if (rawOutline && rawOutline.length > 0) {
        const nodes = await convertEmbeddedOutline(
          pdf,
          rawOutline,
          0,
          { value: 0 },
          new Map<number, number>(),
        );
        if (nodes.length > 0) {
          return { source: 'embedded', nodes };
        }
      }
    } catch {
      // Fall back to heuristic heading detection below.
    }

    const detected = await detectHeuristicOutline(pdf);
    if (detected.length > 0) {
      return { source: 'detected', nodes: detected };
    }
    return { source: 'empty', nodes: [] };
  })();

  outlineCache.set(pdf, task);
  return task;
}
