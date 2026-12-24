import type { PDFDocumentProxy } from 'pdfjs-dist';
import { api } from '../app/api.ts';
import type { ReadingSource } from '../guide/reading-guide.ts';
import type { PdfPosition, PdfRect } from './paper-reader-state.ts';
import { extractPdfPageLines, type PdfPageLine } from './pdf-outline.ts';
import {
  blockPlainText,
  webSelectionToReadingSource,
  type WebSnapshot,
} from './web-article-state.ts';

export type MaterialKind = 'figure' | 'table' | 'equation';

export type DocumentMaterialItem = {
  id: string;
  kind: MaterialKind;
  label: string;
  title: string;
  locationLabel: string;
  page: number;
  fraction?: number;
  blockId?: string;
  imageSrc?: string;
  highResImageSrc?: string;
  cropRect?: PdfRect;
  cropEstimated?: boolean;
  tex?: string;
  tablePreview?: {
    headers: string[];
    rows: string[][];
    totalRows: number;
  };
  tableFull?: {
    headers: string[];
    rows: string[][];
  };
  excerpt: string;
  source: ReadingSource;
  fromParsed?: boolean;
  fromCustom?: boolean;
  companionBlockId?: string;
  sharedFromHtml?: boolean;
  pageAnchored?: boolean;
};

export function suggestNextMaterialLabel(
  kind: MaterialKind,
  existing: Pick<DocumentMaterialItem, 'kind' | 'label'>[],
): string {
  let maxNum = 0;
  for (const item of existing) {
    if (item.kind !== kind) continue;
    const match = item.label.match(/(\d+)/);
    if (match) {
      const n = Number(match[1]);
      if (Number.isFinite(n) && n > maxNum) maxNum = n;
    }
  }
  const next = maxNum + 1;
  if (kind === 'figure') return `图 ${next}`;
  if (kind === 'table') return `表 ${next}`;
  return `式 (${next})`;
}

export type PdfParsedMaterialPayload = {
  id: string;
  kind: MaterialKind;
  label?: string;
  page: number;
  page_width?: number;
  page_height?: number;
  bbox?: number[] | { x0: number; y0: number; x1: number; y1: number } | null;
  caption?: string;
  rows?: string[][];
  total_rows?: number;
  text?: string;
  image_url?: string;
  companion_image_url?: string;
  companion_block_id?: string;
  source_origin?: string;
  shared_from_html?: boolean;
  page_anchored?: boolean;
};

const ROMAN_MAP: Record<string, string> = {
  I: '1',
  II: '2',
  III: '3',
  IV: '4',
  V: '5',
  VI: '6',
  VII: '7',
  VIII: '8',
  IX: '9',
  X: '10',
  XI: '11',
  XII: '12',
  XIII: '13',
  XIV: '14',
  XV: '15',
  XVI: '16',
  XVII: '17',
  XVIII: '18',
  XIX: '19',
  XX: '20',
};

function normalizeNumToken(token: string): string {
  const clean = token.trim();
  return ROMAN_MAP[clean.toUpperCase()] ?? clean.toLowerCase();
}

const FIGURE_CAPTION_RE =
  /^(?:Figure|Fig\.?)\s*(\d+[a-zA-Z]?(?:\.\d+)?|[IVXL]+(?:\.\d+)?)\s*(?:(Continued|\(cont\.?\))|[:.：—–-])?\s*(.*)$/i;
const ZH_FIGURE_CAPTION_RE = /^(续\s*图|图|図)\s*(\d+[a-zA-Z]?(?:\.\d+)?)\s*[:.：—–-]?\s*(.*)$/;
const TABLE_CAPTION_RE =
  /^(?:Table|Tab\.?)\s*(\d+[a-zA-Z]?(?:\.\d+)?|[IVXL]+(?:\.\d+)?)\s*(?:(Continued|\(cont\.?\))|[:.：—–-])?\s*(.*)$/i;
const ZH_TABLE_CAPTION_RE = /^(续\s*表|表)\s*(\d+[a-zA-Z]?(?:\.\d+)?)\s*[:.：—–-]?\s*(.*)$/;
const EQUATION_TAG_RE = /\\tag\*?\{([^{}]{1,24})\}/;
const EQUATION_NUM_RE = /\((\d+(?:\.\d+)?|[A-Za-z]\.\d+)\)\s*$/;
const GENERIC_FALLBACK_LABEL_RE = /^(?:图|図|表|Figure|Table)\s*\d+$/i;
const GENERIC_FALLBACK_TITLE_RE = /^(?:插图|图|図|表格|表|Figure|Table)\s*\d+$/i;
const INLINE_CAPTION_PROSE_RE =
  /^(?:图|図|表|Figure|Fig\.?|Table|Tab\.?)\s*\d+[a-zA-Z]?(?:\.\d+)?(?:\s*[a-zA-Z])?\s*(?:[:.：])?\s*(?:(?:表明|可见|显示|给出|对比|说明|展示|证明|可知|总结|列出|反映|中|和|与|及|均|分别|对应|是|为|把|将|从|[）)】，,。；;])|(?:shows?|illustrates?|presents?|demonstrates?|depicts?|summarizes?|lists?|compares?|displays?|reports?|provides?)\b)/i;

export function materialSemanticKey(kind: MaterialKind, label: string): string {
  const clean = label.trim();
  if (kind === 'figure' || kind === 'table') {
    const isCont = clean.startsWith('续') || /\(cont\.?\)|\bcontinued\b/i.test(clean);
    const numM = clean.match(/(\d+[a-z]?(?:\.\d+)?|\b[IVXL]{1,5}\b)/i);
    if (numM) {
      return `${kind}:${normalizeNumToken(numM[1])}${isCont ? '-cont' : ''}`;
    }
  }
  if (kind === 'equation') {
    const tagM = clean.match(EQUATION_TAG_RE);
    if (tagM) {
      return `equation:${tagM[1].trim().toLowerCase()}`;
    }
    const parenM = clean.match(/\((\d+(?:\.\d+)?|[A-Za-z]\.\d+)\)/);
    if (parenM) {
      return `equation:${parenM[1].toLowerCase()}`;
    }
  }
  return `${kind}:${clean.toLowerCase()}`;
}

function detectExplicitLabel(
  kind: MaterialKind,
  text: string,
  fallbackIndex: number,
  explicitLabel?: string,
): { label: string; cleanTitle: string } {
  const trimmed = text.trim();
  const lines = trimmed
    .split(/\r?\n/)
    .map((ln) => ln.trim())
    .filter((ln) => Boolean(ln) && !ln.startsWith('|'));
  const firstLine = lines[0] || '';
  const tailLines = lines.slice(1).join(' ');
  if (kind === 'figure') {
    const zh = firstLine.match(ZH_FIGURE_CAPTION_RE);
    if (zh) {
      const prefix = zh[1].replace(/\s+/g, '');
      const label = explicitLabel?.trim() || `${prefix} ${zh[2]}`;
      return {
        label,
        cleanTitle: (zh[3] || '').trim() || tailLines || firstLine,
      };
    }
    const en = firstLine.match(FIGURE_CAPTION_RE);
    if (en) {
      const isCont = Boolean(en[2]);
      const normNum = normalizeNumToken(en[1]);
      const label =
        explicitLabel?.trim() || (isCont ? `Figure ${normNum} (Cont.)` : `图 ${normNum}`);
      return {
        label,
        cleanTitle: (en[3] || '').trim() || tailLines || firstLine,
      };
    }
    return {
      label: explicitLabel?.trim() || `图 ${fallbackIndex}`,
      cleanTitle: trimmed || `插图 ${fallbackIndex}`,
    };
  }
  if (kind === 'table') {
    const zh = firstLine.match(ZH_TABLE_CAPTION_RE);
    if (zh) {
      const prefix = zh[1].replace(/\s+/g, '');
      const label = explicitLabel?.trim() || `${prefix} ${zh[2]}`;
      return {
        label,
        cleanTitle: (zh[3] || '').trim() || tailLines || firstLine,
      };
    }
    const en = firstLine.match(TABLE_CAPTION_RE);
    if (en) {
      const isCont = Boolean(en[2]);
      const normNum = normalizeNumToken(en[1]);
      const label =
        explicitLabel?.trim() || (isCont ? `Table ${normNum} (Cont.)` : `表 ${normNum}`);
      return {
        label,
        cleanTitle: (en[3] || '').trim() || tailLines || firstLine,
      };
    }
    return {
      label: explicitLabel?.trim() || `表 ${fallbackIndex}`,
      cleanTitle: trimmed || `表格 ${fallbackIndex}`,
    };
  }
  const tagM = trimmed.match(EQUATION_TAG_RE);
  if (tagM) {
    return {
      label: explicitLabel?.trim() || `式 (${tagM[1].trim()})`,
      cleanTitle: trimmed.replace(EQUATION_TAG_RE, '').replace(/\s+/g, ' ').trim().slice(0, 120),
    };
  }
  const m = trimmed.match(EQUATION_NUM_RE);
  return {
    label: explicitLabel?.trim() || (m ? `式 (${m[1]})` : `式 ${fallbackIndex}`),
    cleanTitle: trimmed.replace(/\s+/g, ' ').slice(0, 120),
  };
}

function bboxToPdfPosition(
  bbox: PdfParsedMaterialPayload['bbox'],
  page: number,
  pageWidth: number,
  pageHeight: number,
): { position?: PdfPosition; fraction: number } {
  if (!bbox) return { fraction: 0 };
  let x0: number;
  let y0: number;
  let x1: number;
  let y1: number;
  if (Array.isArray(bbox) && bbox.length === 4) {
    [x0, y0, x1, y1] = bbox.map(Number);
  } else if (!Array.isArray(bbox) && typeof bbox === 'object') {
    x0 = Number(bbox.x0);
    y0 = Number(bbox.y0);
    x1 = Number(bbox.x1);
    y1 = Number(bbox.y1);
  } else {
    return { fraction: 0 };
  }
  if (![x0, y0, x1, y1].every(Number.isFinite)) return { fraction: 0 };

  // Handle normalized [0,1] top-left coords vs absolute top-left PDF points.
  const isNormalized = x0 >= 0 && y0 >= 0 && x1 <= 1.001 && y1 <= 1.001 && x1 > x0 && y1 > y0;
  const px0 = isNormalized ? x0 * pageWidth : x0;
  const px1 = isNormalized ? x1 * pageWidth : x1;
  const pyTop = isNormalized ? y0 * pageHeight : y0;
  const pyBottom = isNormalized ? y1 * pageHeight : y1;
  if (px1 <= px0 || pyBottom <= pyTop) return { fraction: 0 };

  const pdfY0 = Math.max(0, Math.round((pageHeight - pyBottom) * 100) / 100);
  const pdfY1 = Math.min(pageHeight, Math.round((pageHeight - pyTop) * 100) / 100);
  if (pdfY1 <= pdfY0) return { fraction: 0 };

  const fraction = Math.max(0, Math.min(0.92, (pyTop - 16) / Math.max(pageHeight, 1)));
  return {
    fraction,
    position: {
      pageIndex: Math.max(0, page - 1),
      rects: [[Math.round(px0 * 100) / 100, pdfY0, Math.round(px1 * 100) / 100, pdfY1]],
    },
  };
}

export function extractWebMaterials(
  snapshot: WebSnapshot,
  paperId: string,
): DocumentMaterialItem[] {
  const counts = { figure: 0, table: 0, equation: 0 };
  const items: DocumentMaterialItem[] = [];

  for (const block of snapshot.blocks) {
    if (block.kind === 'figure') {
      counts.figure += 1;
      const caption = (block.caption || block.alt || '').trim();
      const { label, cleanTitle } = detectExplicitLabel('figure', caption, counts.figure);
      const safeExternal = /^https?:\/\//i.test(block.src) ? block.src : '';
      const imageSrc = block.asset_filename
        ? `/api/papers/${encodeURIComponent(paperId)}/assets/${encodeURIComponent(block.asset_filename)}`
        : safeExternal || undefined;
      const fullText = blockPlainText(block);
      items.push({
        id: block.block_id,
        kind: 'figure',
        label,
        title: cleanTitle,
        locationLabel: block.block_id,
        page: 1,
        blockId: block.block_id,
        imageSrc,
        excerpt: fullText || label,
        source: webSelectionToReadingSource({
          blockId: block.block_id,
          start: 0,
          end: fullText.length,
          fullText,
          kind: 'figure',
        }),
      });
    } else if (block.kind === 'table') {
      counts.table += 1;
      const fullText = blockPlainText(block);
      const caption = (block.caption || '').trim();
      const fallbackTitle =
        caption ||
        (block.headers.length
          ? `${block.headers.slice(0, 4).join(' · ')}（${block.rows.length} 行）`
          : `表格（${block.rows.length} 行）`);
      const { label, cleanTitle } = detectExplicitLabel('table', fallbackTitle, counts.table);
      items.push({
        id: block.block_id,
        kind: 'table',
        label,
        title: cleanTitle,
        locationLabel: block.block_id,
        page: 1,
        blockId: block.block_id,
        tablePreview: {
          headers: block.headers,
          rows: block.rows.slice(0, 3),
          totalRows: block.rows.length,
        },
        tableFull: {
          headers: block.headers,
          rows: block.rows.slice(0, 60),
        },
        excerpt: fullText,
        source: webSelectionToReadingSource({
          blockId: block.block_id,
          start: 0,
          end: fullText.length,
          fullText,
          kind: 'table',
        }),
      });
    } else if (block.kind === 'math_block') {
      counts.equation += 1;
      const { label, cleanTitle } = detectExplicitLabel('equation', block.tex, counts.equation);
      items.push({
        id: block.block_id,
        kind: 'equation',
        label,
        title: cleanTitle,
        locationLabel: block.block_id,
        page: 1,
        blockId: block.block_id,
        tex: block.tex,
        excerpt: block.tex,
        source: webSelectionToReadingSource({
          blockId: block.block_id,
          start: 0,
          end: block.tex.length,
          fullText: block.tex,
          kind: 'equation',
        }),
      });
    }
  }
  return items;
}

export function extractPdfParsedMaterials(
  payloads: PdfParsedMaterialPayload[],
): DocumentMaterialItem[] {
  const counts = { figure: 0, table: 0, equation: 0 };
  const items: DocumentMaterialItem[] = [];

  for (const item of payloads) {
    const kind = item.kind;
    counts[kind] += 1;
    const rawText = (item.caption || item.text || '').trim();
    const { label, cleanTitle } = detectExplicitLabel(kind, rawText, counts[kind], item.label);
    const page = Math.max(1, Number(item.page || 1));
    const pw = Number(item.page_width || 612);
    const ph = Number(item.page_height || 792);
    const { position, fraction } = bboxToPdfPosition(item.bbox, page, pw, ph);

    const rows = item.rows || [];
    const tableHeaders = rows.length > 1 ? rows[0] : [];
    const tableBodyRows = rows.length > 1 ? rows.slice(1) : rows;
    const tablePreview =
      kind === 'table' && rows.length > 0
        ? {
            headers: tableHeaders,
            rows: tableBodyRows.slice(0, 3),
            totalRows: Math.max(0, (item.total_rows ?? rows.length) - (rows.length > 1 ? 1 : 0)),
          }
        : undefined;
    const tableFull =
      kind === 'table' && rows.length > 0
        ? {
            headers: tableHeaders,
            rows: tableBodyRows.slice(0, 60),
          }
        : undefined;

    const quote = (item.text || item.caption || label).slice(0, 400);
    const companionImg = item.image_url || item.companion_image_url;
    items.push({
      id: item.id,
      kind,
      label,
      title: cleanTitle,
      locationLabel: `p.${page}`,
      page,
      fraction,
      blockId: item.companion_block_id || undefined,
      imageSrc: companionImg || undefined,
      highResImageSrc: companionImg || undefined,
      cropRect: position?.rects?.[0],
      cropEstimated: false,
      tex: kind === 'equation' ? rawText : undefined,
      tablePreview,
      tableFull,
      excerpt: quote,
      fromParsed: true,
      companionBlockId: item.companion_block_id || undefined,
      sharedFromHtml: Boolean(item.shared_from_html || item.source_origin === 'companion_html'),
      pageAnchored: item.page_anchored !== false,
      source: {
        page,
        quote,
        kind,
        origin: 'selection',
        ...(position ? { position } : {}),
      },
    });
  }
  return items;
}

const MATH_SYMBOL_RE = /[=≈≤≥≠≡∑∫∂∇∈∉→←↔±×÷∞·<>∥‖√∝∀∃^_]|[\u{1D400}-\u{1D7FF}]|[\u0391-\u03C9]/u;
const TRAILING_EQ_TAG_RE = /(?:^|\s)\((\d+(?:\.\d+)?|[A-Z]\.\d+)\)\s*$/;
const PROSE_STARTER_RE =
  /^(?:where|here|note\s+that|in\s+which|figure|fig\.|table|tab\.|section|chapter|appendix|algorithm|theorem|lemma|proof|proposition|ref|references|其中|如图|如表|式中)\b/i;

type ColumnSlot = 'left' | 'right' | 'full';

function lineColumn(line: PdfPageLine, pageWidth: number): ColumnSlot {
  const mid = pageWidth * 0.5;
  if (line.x < mid - 14 && line.x1 > mid + 14) return 'full';
  return (line.x + line.x1) * 0.5 < mid ? 'left' : 'right';
}

function columnBounds(col: ColumnSlot, pageWidth: number): [number, number] {
  const leftMargin = Math.max(20, Math.round(pageWidth * 0.06));
  const rightMargin = Math.min(pageWidth - 20, Math.round(pageWidth * 0.94));
  const mid = Math.round(pageWidth * 0.5);
  if (col === 'left') return [leftMargin, Math.max(leftMargin + 80, mid - 6)];
  if (col === 'right') return [Math.min(rightMargin - 80, mid + 6), rightMargin];
  return [leftMargin, rightMargin];
}

function columnsCompatible(a: ColumnSlot, b: ColumnSlot): boolean {
  return a === b || a === 'full' || b === 'full';
}

function lineTextOf(line: PdfPageLine): string {
  return line.parts.join(' ').replace(/\s+/g, ' ').trim();
}

function isLikelyProseLine(text: string): boolean {
  if (!text) return false;
  if (PROSE_STARTER_RE.test(text)) return true;
  const engWords = text.match(/\b[a-zA-Z]{3,}\b/g) || [];
  const cjkChars = text.match(/[\u4e00-\u9fff]/g) || [];
  if (engWords.length >= 6 || cjkChars.length >= 12) return true;
  if (engWords.length >= 4 && !MATH_SYMBOL_RE.test(text)) return true;
  return false;
}

function isLikelyMathLine(text: string): boolean {
  if (!text || text.length > 180) return false;
  if (classifyPdfMaterialLine(text)?.kind === 'figure') return false;
  if (classifyPdfMaterialLine(text)?.kind === 'table') return false;
  if (isLikelyProseLine(text)) return false;
  if (MATH_SYMBOL_RE.test(text)) return true;
  // Short numerator/denominator/subscript fragments such as "dx", "dt", "1:K", "t_0", "i", "Warp(...)".
  if (text.length <= 28 && !/[.?!]\s+[A-Z]/.test(text)) {
    const plainWords = text.match(/\b[a-zA-Z]{4,}\b/g) || [];
    if (plainWords.length <= 2) return true;
  }
  return false;
}

function parseTrailingEquationTag(text: string): { num: string; body: string } | null {
  const m = text.match(TRAILING_EQ_TAG_RE);
  if (!m || m.index === undefined) return null;
  const num = m[1];
  const numericVal = Number(num);
  // Reject publication years like (2024), (1998) or implausibly large numbers.
  if (Number.isFinite(numericVal) && (numericVal >= 1900 || numericVal > 999)) return null;
  const body = text.slice(0, m.index).trim();
  return { num, body };
}

function clampRect(
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  pageWidth: number,
  pageHeight: number,
): PdfRect | undefined {
  const cx0 = Math.max(0, Math.round(x0 * 100) / 100);
  const cy0 = Math.max(0, Math.round(y0 * 100) / 100);
  const cx1 = Math.min(Math.max(pageWidth, cx0 + 24), Math.round(x1 * 100) / 100);
  const cy1 = Math.min(Math.max(pageHeight, cy0 + 12), Math.round(y1 * 100) / 100);
  if (cx1 <= cx0 || cy1 <= cy0) return undefined;
  return [cx0, cy0, cx1, cy1];
}

export function classifyPdfMaterialLine(lineText: string): {
  kind: MaterialKind;
  label: string;
  cleanTitle: string;
} | null {
  const text = lineText.replace(/\s+/g, ' ').trim();
  if (text.length < 3 || text.length > 260) return null;
  if (INLINE_CAPTION_PROSE_RE.test(text)) return null;

  const zhFig = text.match(ZH_FIGURE_CAPTION_RE);
  if (zhFig) {
    const prefix = zhFig[1].replace(/\s+/g, '');
    const rest = (zhFig[3] || '').trim();
    if (
      prefix === '续图' ||
      /^[图図]\s*\d+[a-zA-Z]?(?:\.\d+)?\s*(?:[:.：—–-]|\s+\S|$)/.test(text)
    ) {
      return { kind: 'figure', label: `${prefix} ${zhFig[2]}`, cleanTitle: rest || text };
    }
  }

  const enFig = text.match(FIGURE_CAPTION_RE);
  if (enFig) {
    const isCont = Boolean(enFig[2]);
    const rest = (enFig[3] || '').trim();
    if (isCont || /^(?:Figure|Fig\.?)\s*\d+[a-zA-Z]?(?:\.\d+)?\s*[:.：—–-]/i.test(text)) {
      return {
        kind: 'figure',
        label: isCont ? `续图 ${enFig[1]}` : `图 ${enFig[1]}`,
        cleanTitle: rest || text,
      };
    }
  }

  const zhTbl = text.match(ZH_TABLE_CAPTION_RE);
  if (zhTbl) {
    const prefix = zhTbl[1].replace(/\s+/g, '');
    const rest = (zhTbl[3] || '').trim();
    if (prefix === '续表' || /^表\s*\d+[a-zA-Z]?(?:\.\d+)?\s*(?:[:.：—–-]|\s+\S|$)/.test(text)) {
      return { kind: 'table', label: `${prefix} ${zhTbl[2]}`, cleanTitle: rest || text };
    }
  }

  const enTbl = text.match(TABLE_CAPTION_RE);
  if (enTbl) {
    const isCont = Boolean(enTbl[2]);
    const rest = (enTbl[3] || '').trim();
    if (isCont || /^(?:Table|Tab\.?)\s*\d+[a-zA-Z]?(?:\.\d+)?\s*[:.：—–-]/i.test(text)) {
      return {
        kind: 'table',
        label: isCont ? `续表 ${enTbl[1]}` : `表 ${enTbl[1]}`,
        cleanTitle: rest || text,
      };
    }
  }

  // Numbered equation line ending with (1), (2), (3.1), (A.1) containing mathematical operators/symbols.
  const eqTag = parseTrailingEquationTag(text);
  if (
    eqTag &&
    eqTag.body.length >= 3 &&
    text.length <= 180 &&
    MATH_SYMBOL_RE.test(eqTag.body) &&
    !PROSE_STARTER_RE.test(text)
  ) {
    return { kind: 'equation', label: `式 (${eqTag.num})`, cleanTitle: eqTag.body };
  }

  return null;
}

const pdfMaterialsCache = new WeakMap<PDFDocumentProxy, Promise<DocumentMaterialItem[]>>();

export function detectPdfHeuristicMaterials(
  pdf: PDFDocumentProxy,
): Promise<DocumentMaterialItem[]> {
  const cached = pdfMaterialsCache.get(pdf);
  if (cached) return cached;

  const task = (async (): Promise<DocumentMaterialItem[]> => {
    const maxPages = Math.min(pdf.numPages, 60);
    const items: DocumentMaterialItem[] = [];
    const seen = new Set<string>();

    for (let pageNum = 1; pageNum <= maxPages; pageNum += 1) {
      try {
        const page = await pdf.getPage(pageNum);
        const { lines, viewportWidth, viewportHeight } = await extractPdfPageLines(page, 320);

        const enriched = lines.map((line, origIdx) => ({
          line,
          origIdx,
          text: lineTextOf(line),
          col: lineColumn(line, viewportWidth),
          top: line.y + Math.max(line.height, 10),
        }));
        const usedLineIndices = new Set<number>();

        // 1. Detect Figures and Tables (with multi-line caption merge & column-aware preview crop box).
        for (let idx = 0; idx < enriched.length; idx += 1) {
          const entry = enriched[idx];
          const hit = classifyPdfMaterialLine(entry.text);
          if (!hit || hit.kind === 'equation') continue;

          const dedupeKey = materialSemanticKey(hit.kind, hit.label);
          if (seen.has(dedupeKey)) continue;
          seen.add(dedupeKey);
          usedLineIndices.add(idx);

          let fullCaption = hit.cleanTitle;
          let boxX0 = entry.line.x;
          let boxX1 = entry.line.x1;
          let boxY0 = entry.line.y - 2;
          const boxY1 = entry.top + 3;

          if (fullCaption.length < 180) {
            for (let step = 1; step <= 3 && idx + step < enriched.length; step += 1) {
              const prevEntry = enriched[idx + step - 1];
              const prevLine = prevEntry.line;
              const nextEntry = enriched[idx + step];
              const dy = prevLine.y - nextEntry.line.y;
              if (dy <= 0 || dy > Math.max(14, prevLine.height * 1.55)) break;
              if (/[.。!?]$/.test(prevEntry.text) && dy > prevLine.height * 1.2) break;
              if (!columnsCompatible(entry.col, nextEntry.col)) break;
              if (Math.abs(nextEntry.line.x - entry.line.x) > 90) break;
              if (!nextEntry.text || classifyPdfMaterialLine(nextEntry.text)) break;
              fullCaption = `${fullCaption} ${nextEntry.text}`.trim();
              boxX0 = Math.min(boxX0, nextEntry.line.x);
              boxX1 = Math.max(boxX1, nextEntry.line.x1);
              boxY0 = Math.min(boxY0, nextEntry.line.y - 2);
              usedLineIndices.add(idx + step);
            }
          }

          const captionRect = clampRect(
            boxX0 - 3,
            boxY0,
            Math.max(boxX1, boxX0 + 40) + 3,
            boxY1,
            viewportWidth,
            viewportHeight,
          );
          const [colX0, colX1] = columnBounds(entry.col, viewportWidth);
          const cropX0 = Math.min(colX0, boxX0 - 4);
          const cropX1 = Math.max(colX1, boxX1 + 4);
          const colW = Math.max(120, cropX1 - cropX0);

          // Estimate visual crop region around the caption so users can inspect thumbnails & zoom even before VLM parsing.
          let cropRect: PdfRect | undefined;
          if (hit.kind === 'figure') {
            // Figures almost always sit ABOVE their caption; stop at the nearest body-prose line or top running header above.
            let figTop = Math.min(
              viewportHeight - 40,
              boxY1 + Math.min(320, viewportHeight * 0.42),
            );
            let blockedImmediatelyByBody = false;
            for (const other of enriched) {
              if (other.line.y <= boxY1 + 4) continue;
              if (!columnsCompatible(entry.col, other.col)) continue;
              const otherW = other.line.x1 - other.line.x;
              const isRunningHeader = other.line.y >= viewportHeight - 62;
              const isBodyOrCaption =
                (otherW >= colW * 0.62 && isLikelyProseLine(other.text)) ||
                classifyPdfMaterialLine(other.text) !== null;
              if ((isBodyOrCaption || isRunningHeader) && other.line.y < figTop) {
                const gapAbove = other.line.y - boxY1;
                if (isBodyOrCaption && !isRunningHeader && gapAbove < 26) {
                  blockedImmediatelyByBody = true;
                }
                figTop = Math.max(boxY1 + 36, other.line.y - 4);
              }
            }
            if (blockedImmediatelyByBody && boxY0 > 130) {
              // Genuine top-captioned figure (body prose touches directly above caption): extend downward instead.
              cropRect = clampRect(
                cropX0,
                Math.max(44, boxY0 - Math.min(260, viewportHeight * 0.32)),
                cropX1,
                boxY1 + 4,
                viewportWidth,
                viewportHeight,
              );
            } else {
              cropRect = clampRect(
                cropX0,
                Math.max(32, boxY0 - 2),
                cropX1,
                figTop,
                viewportWidth,
                viewportHeight,
              );
            }
          } else {
            // Tables usually sit BELOW their caption; stop at the nearest body-prose line below.
            let tblBottom = Math.max(46, boxY0 - Math.min(280, viewportHeight * 0.36));
            for (const other of enriched) {
              if (other.top >= boxY0 - 10) continue;
              if (!columnsCompatible(entry.col, other.col)) continue;
              const otherW = other.line.x1 - other.line.x;
              const isBody =
                (otherW >= colW * 0.62 && isLikelyProseLine(other.text)) ||
                classifyPdfMaterialLine(other.text) !== null;
              if (isBody && other.top > tblBottom) {
                tblBottom = Math.min(boxY0 - 44, other.top + 6);
              }
            }
            cropRect = clampRect(
              cropX0,
              tblBottom,
              cropX1,
              Math.min(viewportHeight - 24, boxY1 + 4),
              viewportWidth,
              viewportHeight,
            );
          }

          const position: PdfPosition | undefined = captionRect
            ? { pageIndex: pageNum - 1, rects: [captionRect] }
            : undefined;
          const focusTopY = hit.kind === 'figure' && cropRect ? cropRect[3] : boxY1;
          const fraction =
            viewportHeight > 0
              ? Math.max(0, Math.min(0.92, (viewportHeight - focusTopY - 24) / viewportHeight))
              : 0;
          const quote = `${hit.label}: ${fullCaption}`.slice(0, 320);

          items.push({
            id: `pdf-scan-${pageNum}-${hit.kind}-${idx}`,
            kind: hit.kind,
            label: hit.label,
            title: fullCaption,
            locationLabel: `p.${pageNum}`,
            page: pageNum,
            fraction,
            cropRect: cropRect ?? captionRect,
            cropEstimated: true,
            excerpt: quote,
            fromParsed: false,
            source: {
              page: pageNum,
              quote,
              kind: hit.kind,
              origin: 'selection',
              ...(position ? { position } : {}),
            },
          });
        }

        // 2. Detect ALL numbered display equations with column-aware 2D vertical clustering
        //    so fractions, subscripts, multi-line aligns, and standalone "(6)" tags are never missed or truncated.
        const sortedByVisualOrder = [...enriched].sort(
          (a, b) => b.line.y - a.line.y || a.line.x - b.line.x,
        );

        for (const anchor of sortedByVisualOrder) {
          if (usedLineIndices.has(anchor.origIdx)) continue;
          const tag = parseTrailingEquationTag(anchor.text);
          if (!tag) continue;
          if (PROSE_STARTER_RE.test(anchor.text)) continue;

          // i18n-ignore
          const dedupeKey = `equation:式 (${tag.num.toLowerCase()})`;
          if (seen.has(dedupeKey)) continue;

          const [colX0, colX1] = columnBounds(anchor.col, viewportWidth);
          const nearColRight =
            anchor.line.x1 >= colX1 - 56 || anchor.line.x >= (colX0 + colX1) * 0.5;

          // Collect same-column lines sorted visually top-to-bottom for 2D neighbor lookup.
          const colLines = sortedByVisualOrder.filter(
            (cand) => columnsCompatible(anchor.col, cand.col) && !usedLineIndices.has(cand.origIdx),
          );
          const anchorPos = colLines.findIndex((c) => c.origIdx === anchor.origIdx);
          if (anchorPos < 0) continue;

          // Verify math evidence on either the anchor itself or an immediately adjacent line (for standalone "(6)" or split lines).
          const anchorHasMath = tag.body.length >= 2 && MATH_SYMBOL_RE.test(tag.body);
          let neighborHasMath = false;
          if (!anchorHasMath) {
            if (!nearColRight) continue;
            for (const cand of colLines) {
              if (cand.origIdx === anchor.origIdx) continue;
              const vDist = Math.min(
                Math.abs(cand.line.y - anchor.top),
                Math.abs(anchor.line.y - cand.top),
                Math.abs(cand.line.y - anchor.line.y),
              );
              if (vDist <= 28 && !isLikelyProseLine(cand.text) && MATH_SYMBOL_RE.test(cand.text)) {
                neighborHasMath = true;
                break;
              }
            }
            if (!neighborHasMath) continue;
          } else if (isLikelyProseLine(tag.body) && !/[=≈≤≥∑∫∂∇]/.test(tag.body)) {
            continue;
          }

          // Expand cluster UP and DOWN within the column to capture numerators, denominators, subscripts & multi-line terms.
          const cluster = [anchor];
          let clusterTop = anchor.top;
          let clusterBottom = anchor.line.y;

          // Walk UP (indices < anchorPos in top-to-bottom sorted colLines)
          let addedUp = 0;
          for (let k = anchorPos - 1; k >= 0 && addedUp < 5; k -= 1) {
            const cand = colLines[k];
            const gap = cand.line.y - clusterTop;
            if (gap > 22) break;
            if (parseTrailingEquationTag(cand.text)) break;
            if (!isLikelyMathLine(cand.text)) {
              // Stop immediately on prose lines.
              break;
            }
            cluster.unshift(cand);
            clusterTop = Math.max(clusterTop, cand.top);
            clusterBottom = Math.min(clusterBottom, cand.line.y);
            addedUp += 1;
          }

          // Walk DOWN (indices > anchorPos)
          let addedDown = 0;
          for (let k = anchorPos + 1; k < colLines.length && addedDown < 3; k += 1) {
            const cand = colLines[k];
            const gap = clusterBottom - cand.top;
            if (gap > 20) break;
            if (parseTrailingEquationTag(cand.text)) break;
            if (!isLikelyMathLine(cand.text)) break;
            cluster.push(cand);
            clusterTop = Math.max(clusterTop, cand.top);
            clusterBottom = Math.min(clusterBottom, cand.line.y);
            addedDown += 1;
          }

          // Also absorb any same-baseline split fragments on the left of a standalone right-aligned "(6)" tag.
          for (const cand of colLines) {
            if (cluster.some((c) => c.origIdx === cand.origIdx)) continue;
            const yOverlap = cand.top >= clusterBottom - 6 && cand.line.y <= clusterTop + 6;
            if (yOverlap && !isLikelyProseLine(cand.text) && isLikelyMathLine(cand.text)) {
              cluster.push(cand);
              clusterTop = Math.max(clusterTop, cand.top);
              clusterBottom = Math.min(clusterBottom, cand.line.y);
            }
          }

          // Sort cluster top-to-bottom, left-to-right for readable text.
          cluster.sort((a, b) => {
            if (Math.abs(a.line.y - b.line.y) > 4) return b.line.y - a.line.y;
            return a.line.x - b.line.x;
          });

          let minX0 = Infinity;
          let maxX1 = -Infinity;
          let minY0 = Infinity;
          let maxY1 = -Infinity;
          for (const item of cluster) {
            usedLineIndices.add(item.origIdx);
            minX0 = Math.min(minX0, item.line.x);
            maxX1 = Math.max(maxX1, item.line.x1);
            minY0 = Math.min(minY0, item.line.y);
            maxY1 = Math.max(maxY1, item.top);
          }

          // Clamp vertical padding cleanly so neighboring prose lines above/below never bleed into the formula crop.
          const clusterIds = new Set(cluster.map((c) => c.origIdx));
          let nearestAboveY = viewportHeight;
          let nearestBelowTop = 0;
          for (const other of enriched) {
            if (clusterIds.has(other.origIdx)) continue;
            if (!columnsCompatible(anchor.col, other.col)) continue;
            if (other.line.y >= maxY1 - 2 && other.line.y < nearestAboveY) {
              nearestAboveY = other.line.y;
            }
            if (other.top <= minY0 + 2 && other.top > nearestBelowTop) {
              nearestBelowTop = other.top;
            }
          }
          const paddedTop = Math.min(maxY1 + 4, Math.max(maxY1 + 1, nearestAboveY - 2));
          const paddedBottom = Math.max(minY0 - 4, Math.min(minY0 - 1, nearestBelowTop + 2));

          const eqRect = clampRect(
            Math.max(colX0 - 4, minX0 - 8),
            paddedBottom,
            Math.min(colX1 + 4, Math.max(maxX1 + 8, colX1 - 2)),
            paddedTop,
            viewportWidth,
            viewportHeight,
          );
          if (!eqRect) continue;

          seen.add(dedupeKey);
          const combinedText = cluster
            .map((c) => c.text)
            .join(' ')
            .replace(TRAILING_EQ_TAG_RE, '')
            .replace(/\s+/g, ' ')
            .trim();
          const label = `式 (${tag.num})`;
          const title = combinedText || label;
          const fraction =
            viewportHeight > 0
              ? Math.max(0, Math.min(0.92, (viewportHeight - eqRect[3] - 28) / viewportHeight))
              : 0;
          const quote = `${label}: ${title}`.slice(0, 320);

          items.push({
            id: `pdf-scan-${pageNum}-equation-${anchor.origIdx}`,
            kind: 'equation',
            label,
            title,
            locationLabel: `p.${pageNum}`,
            page: pageNum,
            fraction,
            cropRect: eqRect,
            cropEstimated: false,
            excerpt: quote,
            fromParsed: false,
            source: {
              page: pageNum,
              quote,
              kind: 'equation',
              origin: 'selection',
              position: {
                pageIndex: pageNum - 1,
                rects: [eqRect],
              },
            },
          });
        }
      } catch {
        // Skip unreadable pages cleanly.
      }
    }
    return items;
  })();

  pdfMaterialsCache.set(pdf, task);
  return task;
}

function rectSpatialMatch(a?: PdfRect, b?: PdfRect): boolean {
  if (!a || !b) return false;
  const ix0 = Math.max(a[0], b[0]);
  const iy0 = Math.max(a[1], b[1]);
  const ix1 = Math.min(a[2], b[2]);
  const iy1 = Math.min(a[3], b[3]);
  if (ix1 <= ix0 || iy1 <= iy0) return false;
  const inter = (ix1 - ix0) * (iy1 - iy0);
  const areaA = Math.max(1, (a[2] - a[0]) * (a[3] - a[1]));
  const areaB = Math.max(1, (b[2] - b[0]) * (b[3] - b[1]));
  const iou = inter / Math.max(1, areaA + areaB - inter);
  const contain = inter / Math.min(areaA, areaB);
  return iou >= 0.42 || contain >= 0.72;
}

function isGenericMaterialMeta(item: DocumentMaterialItem): boolean {
  return (
    GENERIC_FALLBACK_LABEL_RE.test(item.label.trim()) &&
    (!item.title.trim() || GENERIC_FALLBACK_TITLE_RE.test(item.title.trim()))
  );
}

export function mergePdfMaterials(
  parsed: DocumentMaterialItem[],
  heuristic: DocumentMaterialItem[],
): DocumentMaterialItem[] {
  const merged = parsed.map((item) => ({ ...item }));
  const keyToIndex = new Map<string, number>();
  merged.forEach((item, idx) => {
    const k = materialSemanticKey(item.kind, item.label);
    if (!keyToIndex.has(k)) keyToIndex.set(k, idx);
  });

  for (const hItem of heuristic) {
    const labelKey = materialSemanticKey(hItem.kind, hItem.label);
    const existingIdx = keyToIndex.get(labelKey);
    if (existingIdx !== undefined) {
      const target = merged[existingIdx];
      const needsLocation = !target.cropRect || target.pageAnchored === false;
      const needsRichMeta = isGenericMaterialMeta(target) && !isGenericMaterialMeta(hItem);
      if (needsLocation || needsRichMeta) {
        merged[existingIdx] = {
          ...target,
          ...(needsRichMeta
            ? {
                label: hItem.label,
                title: hItem.title,
                excerpt: hItem.excerpt || target.excerpt,
              }
            : {}),
          ...(needsLocation
            ? {
                page: hItem.page,
                locationLabel: hItem.locationLabel,
                fraction: hItem.fraction,
                cropRect: hItem.cropRect ?? target.cropRect,
                cropEstimated: hItem.cropRect ? hItem.cropEstimated : target.cropEstimated,
                pageAnchored: true,
                source: {
                  ...target.source,
                  page: hItem.page,
                  ...(hItem.source.position ? { position: hItem.source.position } : {}),
                },
              }
            : {}),
        };
      }
      continue;
    }

    // Also match against any parsed item on the same page sharing significant spatial overlap
    // (prevents duplicate cards when a VLM item had generic "图 1" / stripped caption).
    const spatialIdx = merged.findIndex(
      (pItem) =>
        pItem.kind === hItem.kind &&
        pItem.page === hItem.page &&
        rectSpatialMatch(
          pItem.cropRect || pItem.source.position?.rects?.[0],
          hItem.cropRect || hItem.source.position?.rects?.[0],
        ),
    );
    if (spatialIdx >= 0) {
      const target = merged[spatialIdx];
      if (isGenericMaterialMeta(target) && !isGenericMaterialMeta(hItem)) {
        merged[spatialIdx] = {
          ...target,
          label: hItem.label,
          title: hItem.title,
          excerpt: hItem.excerpt || target.excerpt,
        };
      }
      keyToIndex.set(labelKey, spatialIdx);
      continue;
    }

    keyToIndex.set(labelKey, merged.length);
    merged.push(hItem);
  }

  return merged.sort((a, b) => a.page - b.page || (a.fraction ?? 0) - (b.fraction ?? 0));
}

/**
 * A figure, table or formula as the reader's own entry, for a card on a topic canvas to point at
 * (#54). Only the reader's own entries have an id that lasts: a parsed one's changes when the paper
 * is parsed again, a scanned one's each time the page is scanned. So one that is not the reader's is
 * kept as theirs first, on the same page and box with the same label; the found one stays listed.
 */
export function materialToKeep(item: DocumentMaterialItem) {
  const rect = item.cropRect ?? item.source.position?.rects?.[0];
  return {
    kind: item.kind,
    label: (item.label.trim() || item.kind).slice(0, 80).trim(),
    title: item.title.slice(0, 600).trim(),
    page: Math.max(1, Math.round(item.page || 1)),
    ...(rect && rect[2] > rect[0] && rect[3] > rect[1] ? { rect } : {}),
    ...(item.blockId ? { block_id: item.blockId.slice(0, 120) } : {}),
    ...(item.tex ? { tex: item.tex.slice(0, 4000) } : {}),
    excerpt: item.excerpt.slice(0, 1000).trim(),
  };
}

/**
 * Found items kept while this page is open: the item exactly as it was found (id, page, box,
 * words) -> the entry kept for it. Only in memory, gone on a reload. A found item's id alone does
 * not last (parsed again, it may name another figure), so all of it has to be the same.
 */
const keptThisVisit = new Map<string, string>();

/** The id of the reader's own entry for this item: itself; the one kept for this same item while
 *  the page is open, if it is still there; or one kept now. */
export async function keptMaterialId(paperId: string, item: DocumentMaterialItem) {
  if (item.fromCustom) return item.id;
  const body = materialToKeep(item);
  const key = JSON.stringify([paperId, item.id, body]);
  const path = `/papers/${encodeURIComponent(paperId)}/materials-curation`;
  const earlier = keptThisVisit.get(key);
  if (earlier) {
    // Deleted or changed since (moved to another box, renamed): kept again, as if it never had
    // been, so that the figure pressed is the one sent.
    const { added = [] } = await api<{ added?: Record<string, unknown>[] }>(path);
    const entry = added.find((kept) => kept.id === earlier);
    const fields = ['kind', 'label', 'title', 'page', 'rect', 'block_id'] as const;
    const same = (a: unknown, b: unknown) =>
      JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
    const sent = body as Record<string, unknown>;
    if (entry && fields.every((field) => same(entry[field], sent[field]))) return earlier;
  }
  const kept = await api<{ id: string }>(path, { method: 'POST', body: JSON.stringify(body) });
  keptThisVisit.set(key, kept.id);
  return kept.id;
}
