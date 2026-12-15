/** Pure client-side parser for multi-line batch import lists (DOI, arXiv IDs, PDF/Web URLs). */

export type BatchInputKind = 'doi' | 'arxiv' | 'pdf_url' | 'url' | 'invalid';

export type ParsedBatchEntry = {
  raw: string;
  normalized: string;
  kind: BatchInputKind;
  dedupeKey: string;
  error?: string;
};

export type ParsedBatchSummary = {
  entries: ParsedBatchEntry[];
  valid: ParsedBatchEntry[];
  invalid: ParsedBatchEntry[];
  duplicateCount: number;
  counts: {
    doi: number;
    arxiv: number;
    pdf_url: number;
    url: number;
  };
};

const LIST_PREFIX_RE = /^(?:(?:\[\d+\]|\(?\d+\)?[.)、])\s+|[-*•·]\s+)/;
const MARKDOWN_LINK_RE = /^\[[^\]]+\]\((https?:\/\/[^)\s]+)\)$/i;
const DOI_URL_RE = /^https?:\/\/(?:dx\.)?doi\.org\/(10\.\d{4,9}\/\S+)$/i;
const DOI_PREFIX_RE = /^(?:doi\s*:\s*)?(10\.\d{4,9}\/\S+)$/i;
const BARE_ARXIV_RE = /^(?:arxiv\s*:\s*)?((?:\d{4}\.\d{4,5}|[a-z-]+\/\d{7})(?:v\d+)?)$/i;
const ARXIV_URL_RE =
  /^https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf|html)\/((?:\d{4}\.\d{4,5}|[a-z-]+\/\d{7})(?:v\d+)?)(?:\.pdf)?(?:[?#].*)?$/i;

function cleanDoi(raw: string): string {
  return raw.trim().replace(/[.,;)\]}>"']+$/, '');
}

function stripArxivVersion(id: string): string {
  return id.replace(/v\d+$/i, '');
}

function normalizeHttpUrl(raw: string): string | null {
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (!parsed.hostname) return null;
    return parsed.toString();
  } catch {
    return null;
  }
}

export function parseSingleBatchLine(rawLine: string): ParsedBatchEntry | null {
  let text = rawLine.trim().replace(LIST_PREFIX_RE, '').trim();
  if (!text) return null;

  const mdMatch = text.match(MARKDOWN_LINK_RE);
  if (mdMatch) {
    text = mdMatch[1].trim();
  }

  if (text.length >= 2 && '<"\'('.includes(text[0]) && '>"\')'.includes(text[text.length - 1])) {
    text = text.slice(1, -1).trim();
  }
  if (!text) return null;

  const doiUrl = text.match(DOI_URL_RE);
  if (doiUrl) {
    const doi = cleanDoi(doiUrl[1]);
    return {
      raw: rawLine.trim(),
      normalized: doi,
      kind: 'doi',
      dedupeKey: `doi:${doi.toLowerCase()}`,
    };
  }

  const doiBare = text.match(DOI_PREFIX_RE);
  if (doiBare) {
    const doi = cleanDoi(doiBare[1]);
    return {
      raw: rawLine.trim(),
      normalized: doi,
      kind: 'doi',
      dedupeKey: `doi:${doi.toLowerCase()}`,
    };
  }

  const arxivBare = text.match(BARE_ARXIV_RE);
  if (arxivBare) {
    const id = arxivBare[1];
    return {
      raw: rawLine.trim(),
      normalized: `arXiv:${id}`,
      kind: 'arxiv',
      dedupeKey: `arxiv:${stripArxivVersion(id).toLowerCase()}`,
    };
  }

  const arxivUrl = text.match(ARXIV_URL_RE);
  if (arxivUrl) {
    const id = arxivUrl[1];
    return {
      raw: rawLine.trim(),
      normalized: text,
      kind: 'arxiv',
      dedupeKey: `arxiv:${stripArxivVersion(id).toLowerCase()}`,
    };
  }

  if (/^https?:\/\//i.test(text)) {
    const normalizedUrl = normalizeHttpUrl(text);
    if (!normalizedUrl) {
      return {
        raw: rawLine.trim(),
        normalized: text,
        kind: 'invalid',
        dedupeKey: `invalid:${text}`,
        error: '网址格式无效',
      };
    }
    const parsed = new URL(normalizedUrl);
    const kind: BatchInputKind = parsed.pathname.toLowerCase().endsWith('.pdf') ? 'pdf_url' : 'url';
    const pathNoSlash = parsed.pathname.length > 1 ? parsed.pathname.replace(/\/+$/, '') : '';
    const dedupeUrl = `${parsed.protocol}//${parsed.host.toLowerCase()}${pathNoSlash}${parsed.search}`;
    return {
      raw: rawLine.trim(),
      normalized: normalizedUrl,
      kind,
      dedupeKey: `url:${dedupeUrl}`,
    };
  }

  return {
    raw: rawLine.trim(),
    normalized: text,
    kind: 'invalid',
    dedupeKey: `invalid:${text}`,
    error: '无法识别为链接、DOI 或 arXiv 编号',
  };
}

export function parseBatchInputText(text: string): ParsedBatchSummary {
  const entries: ParsedBatchEntry[] = [];
  const valid: ParsedBatchEntry[] = [];
  const invalid: ParsedBatchEntry[] = [];
  const seen = new Set<string>();
  let duplicateCount = 0;
  const counts = { doi: 0, arxiv: 0, pdf_url: 0, url: 0 };

  for (const line of text.split(/\r?\n/)) {
    const parsed = parseSingleBatchLine(line);
    if (!parsed) continue;
    if (parsed.kind === 'invalid') {
      entries.push(parsed);
      invalid.push(parsed);
      continue;
    }
    if (seen.has(parsed.dedupeKey)) {
      duplicateCount += 1;
      continue;
    }
    seen.add(parsed.dedupeKey);
    entries.push(parsed);
    valid.push(parsed);
    counts[parsed.kind] += 1;
  }

  return { entries, valid, invalid, duplicateCount, counts };
}
