import { needsMachineText, type TextLayerMode } from './automatic-text-layer.ts';
import type { TextContent } from 'pdfjs-dist/types/src/display/api';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import type { MachineTextLayout, MachineTextPage } from './machine-text-selection';

export const SEARCH_RESULT_LIMIT = 1000;
export type PdfTextMatch = {
  page: number;
  source: 'native' | 'machine';
  before: string;
  text: string;
  after: string;
};
export type PdfSearchProgress = {
  scanned: number;
  total: number;
  matches: number;
  failedPages: number[];
  emptyNativePages: number[];
  emptyMachinePages: number[];
};
export type PdfSearchResult = PdfSearchProgress & { results: PdfTextMatch[] };
type PageText = { text: string; content?: TextContent } | { error: true };

// Cache successful PDF.js reads for this loaded document only. An
// abandoned query may finish its current read, but cannot schedule another page.
type DocumentText = { pages: Map<number, Promise<PageText>>; pending: Promise<unknown> };
const nativeText = new WeakMap<PDFDocumentProxy, DocumentText>();

function normalizeWhitespace(text: string): string {
  return text.replace(/\s+/gu, ' ');
}

export function searchQuery(text: string): string {
  return normalizeWhitespace(text).trim();
}

function readNativePage(pdf: PDFDocumentProxy, page: number): Promise<PageText> {
  let document = nativeText.get(pdf);
  if (!document) {
    document = { pages: new Map(), pending: Promise.resolve() };
    nativeText.set(pdf, document);
  }
  let pending = document.pages.get(page);
  if (!pending) {
    // Keep a single extraction in flight even when mode changes leave an old
    // PDF.js promise running (getTextContent itself has no abort signal).
    pending = document.pending.then(async (): Promise<PageText> => {
      try {
        const content = await (await pdf.getPage(page)).getTextContent();
        // PDF.js may split a word across items. Only its explicit line endings
        // add whitespace; adding a space between every item breaks such words.
        const text = content.items
          .map((item) => ('str' in item ? item.str + (item.hasEOL ? '\n' : '') : ''))
          .join('');
        return { text: normalizeWhitespace(text), content };
      } catch {
        document.pages.delete(page);
        return { error: true };
      }
    });
    document.pending = pending;
    document.pages.set(page, pending);
  }
  return pending;
}

function machinePageText(page: MachineTextPage): string {
  let text = '',
    previousLine: string | null = null;
  for (const span of page.spans) {
    const pointer = span.provenance.json_pointer;
    const line = pointer.slice(0, pointer.lastIndexOf('/spans/'));
    // Same line-boundary contract as machineTextExcerpt; a span boundary is
    // not a word boundary, and searching must not invent spaces in words.
    if (previousLine !== null && line !== previousLine) text += '\n';
    text += span.text;
    previousLine = line;
  }
  return normalizeWhitespace(text);
}

/** Literal, case-insensitive search of complete pages; never a glyph locator. */
export async function searchPdfText(
  pdf: PDFDocumentProxy,
  query: string,
  options: {
    signal: AbortSignal;
    machineLayout?: MachineTextLayout | null;
    textLayerMode?: TextLayerMode;
    onProgress?: (progress: PdfSearchProgress) => void;
  },
): Promise<PdfSearchResult> {
  if (!Number.isInteger(pdf.numPages) || pdf.numPages < 1 || pdf.numPages > 400)
    throw new Error('正文查找支持 1–400 页的 PDF。');
  const needle = searchQuery(query);
  if (!needle) throw new Error('请输入查找文字。');
  const pattern = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu');
  const results: PdfTextMatch[] = [];
  const progress: PdfSearchProgress = {
    scanned: 0,
    total: pdf.numPages,
    matches: 0,
    failedPages: [],
    emptyNativePages: [],
    emptyMachinePages: [],
  };
  for (let page = 1; page <= pdf.numPages; page++) {
    options.signal.throwIfAborted();
    const machine = options.machineLayout?.pages[page - 1];
    const native = options.textLayerMode === 'auto' ? await readNativePage(pdf, page) : null;
    options.signal.throwIfAborted();
    const useMachine =
      machine?.status === 'supported' &&
      options.textLayerMode !== 'native' &&
      (options.textLayerMode !== 'auto' ||
        (!!native &&
          !('error' in native) &&
          !!native.content &&
          needsMachineText(native.content, machine)));
    const source = useMachine ? 'machine' : 'native';
    const content =
      source === 'machine'
        ? { text: machinePageText(machine!) }
        : (native ?? (await readNativePage(pdf, page)));
    options.signal.throwIfAborted();
    if ('error' in content) progress.failedPages.push(page);
    else {
      if (!content.text.trim())
        (source === 'native' ? progress.emptyNativePages : progress.emptyMachinePages).push(page);
      for (const match of content.text.matchAll(pattern)) {
        progress.matches++;
        if (results.length < SEARCH_RESULT_LIMIT)
          results.push({
            page,
            source,
            before: content.text.slice(Math.max(0, match.index - 45), match.index),
            text: match[0],
            after: content.text.slice(
              match.index + match[0].length,
              match.index + match[0].length + 65,
            ),
          });
      }
    }
    progress.scanned = page;
    options.onProgress?.({
      ...progress,
      failedPages: [...progress.failedPages],
      emptyNativePages: [...progress.emptyNativePages],
      emptyMachinePages: [...progress.emptyMachinePages],
    });
    // Machine pages and cached native pages must also yield to query changes.
    if (page % 8 === 0) await new Promise<void>((resolve) => setTimeout(resolve, 0));
  }
  options.signal.throwIfAborted();
  return { ...progress, results };
}
