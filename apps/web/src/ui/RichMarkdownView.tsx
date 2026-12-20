import { useMemo, type CSSProperties, type ReactNode } from 'react';
import { MathView, tokenizeInlineMath } from './MathView';
import './rich-markdown.css';

export type RichCitationRef = {
  kind: 'page' | 'material';
  page?: number;
  label: string;
};

export type RichTableAlignment = 'left' | 'center' | 'right' | null;

export type RichInlineToken =
  | { type: 'text'; value: string }
  | { type: 'bold'; children: RichInlineToken[] }
  | { type: 'italic'; children: RichInlineToken[] }
  | { type: 'strike'; children: RichInlineToken[] }
  | { type: 'code'; value: string }
  | { type: 'math'; tex: string; display?: boolean }
  | { type: 'link'; label: string; href: string; children: RichInlineToken[] }
  | ({ type: 'citation' } & RichCitationRef);

export type RichListItem = {
  tokens: RichInlineToken[];
  children: RichListBlock[];
};

export type RichListBlock = {
  type: 'list';
  ordered: boolean;
  start?: number;
  items: RichListItem[];
};

export type RichMarkdownBlock =
  | { type: 'heading'; level: 1 | 2 | 3 | 4; tokens: RichInlineToken[] }
  | { type: 'paragraph'; tokens: RichInlineToken[] }
  | { type: 'blockquote'; blocks: RichMarkdownBlock[] }
  | { type: 'code_block'; language: string; code: string; closed: boolean }
  | { type: 'math_block'; tex: string; closed: boolean }
  | {
      type: 'table';
      headers: RichInlineToken[][];
      alignments: RichTableAlignment[];
      rows: RichInlineToken[][][];
    }
  | RichListBlock
  | { type: 'hr' };

export type RichMarkdownViewProps = {
  content: string;
  className?: string;
  onCitationClick?: (cite: RichCitationRef) => void;
};

const HEADING_RE = /^\s{0,3}(#{1,6})\s+(.+?)(?:\s+#+)?\s*$/;
const FENCE_OPEN_RE = /^\s{0,3}(`{3,}|~{3,})([^\n`]*)$/;
const HR_RE = /^\s{0,3}(?:-\s*-\s*-[-\s]*|\*\s*\*\s*\*[* \t]*|_\s*_\s*_[_\s]*)$/;
const BLOCKQUOTE_RE = /^\s{0,3}>\s?(.*)$/;
const LIST_ITEM_RE = /^([ \t]*)([-*+]|\d+[.)])\s+(.*)$/;
const SINGLE_LINE_DOLLAR_MATH_RE = /^\s*\$\$(.+?)\$\$\s*$/;
const SINGLE_LINE_BRACKET_MATH_RE = /^\s*\\\[(.+?)\\\]\s*$/;
const OPEN_DOLLAR_MATH_RE = /^\s*\$\$(.*)$/;
const OPEN_BRACKET_MATH_RE = /^\s*\\\[(.*)$/;

function hasAsciiControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

const BRACKET_PAGE_EN_RE = /^(?:pp?\.?|pages?)\s*(\d+)(?:\s*[-–—~至,，]\s*\d+)*$/i;
const BRACKET_PAGE_ZH_RE = /^第\s*(\d+)(?:\s*[-–—~至,，]\s*\d+)?\s*页$/;
const BRACKET_MATERIAL_EN_RE =
  /^(?:Tables?|Tabs?\.?|Figures?|Figs?\.?|Equations?|Eqs?\.?|Algorithms?|Algs?\.?)\s*\(?[A-Za-z]?\d+[A-Za-z0-9.\-–]*\)?$/i;
const BRACKET_MATERIAL_ZH_RE =
  /^(?:表|图|図|公式|数式|式|算法)\s*\(?[A-Za-z]?\d+[A-Za-z0-9.\-–]*\)?$/;
const AT_CITATION_RE =
  /^@((?:Table|Tab\.?|Figure|Fig\.?|Equation|Eq\.?|Algorithm|Alg\.?|表|图|図|公式|数式|算法)[_.\s]?[A-Za-z]?\d+[A-Za-z0-9]*)/i;
const AT_PAGE_RE = /^@(?:p\.?|P\.?|page_?)(\d+)\b/;
const AUTOLINK_RE = /^<(https?:\/\/[^\s<>]+)>/i;

export function sanitizeMarkdownHref(rawHref: string): string | null {
  const trimmed = rawHref.trim();
  if (!trimmed || hasAsciiControlChar(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null;
    }
    return parsed.href;
  } catch {
    return null;
  }
}

function classifyBracketCitation(innerRaw: string): RichCitationRef | null {
  const inner = innerRaw.trim();
  if (!inner || inner.length > 48) return null;

  const pageEn = BRACKET_PAGE_EN_RE.exec(inner);
  if (pageEn) {
    const page = Number(pageEn[1]);
    if (Number.isInteger(page) && page >= 1) {
      return { kind: 'page', page, label: inner };
    }
  }

  const pageZh = BRACKET_PAGE_ZH_RE.exec(inner);
  if (pageZh) {
    const page = Number(pageZh[1]);
    if (Number.isInteger(page) && page >= 1) {
      return { kind: 'page', page, label: inner };
    }
  }

  if (BRACKET_MATERIAL_EN_RE.test(inner) || BRACKET_MATERIAL_ZH_RE.test(inner)) {
    return { kind: 'material', label: inner };
  }

  return null;
}

function isPlainCurrencyExpr(expr: string): boolean {
  return /^\d[\d,.]*(?:\s*(?:USD|CNY|RMB|EUR|GBP|JPY|k|m|b|K|M|B|%))?$/.test(expr.trim());
}

function tryReadInlineCode(
  text: string,
  start: number,
): { value: string; nextIndex: number } | null {
  let tickLen = 0;
  while (start + tickLen < text.length && text[start + tickLen] === '`') {
    tickLen += 1;
  }
  if (tickLen === 0) return null;
  const fence = '`'.repeat(tickLen);
  let searchFrom = start + tickLen;
  while (searchFrom < text.length) {
    const closeIdx = text.indexOf(fence, searchFrom);
    if (closeIdx === -1) return null;
    const afterClose = closeIdx + tickLen;
    if (afterClose < text.length && text[afterClose] === '`') {
      let runEnd = afterClose;
      while (runEnd < text.length && text[runEnd] === '`') runEnd += 1;
      searchFrom = runEnd;
      continue;
    }
    let raw = text.slice(start + tickLen, closeIdx);
    if (raw.length >= 2 && raw.startsWith(' ') && raw.endsWith(' ') && raw.trim().length > 0) {
      raw = raw.slice(1, -1);
    }
    return { value: raw, nextIndex: afterClose };
  }
  return null;
}

function tryReadInlineMath(
  text: string,
  start: number,
): { tex: string; display: boolean; nextIndex: number } | null {
  if (start > 0 && text[start - 1] === '\\') return null;

  if (text.startsWith('$$', start)) {
    let idx = start + 2;
    while (idx < text.length) {
      const closeIdx = text.indexOf('$$', idx);
      if (closeIdx === -1) return null;
      if (text[closeIdx - 1] === '\\') {
        idx = closeIdx + 2;
        continue;
      }
      const expr = text.slice(start + 2, closeIdx).trim();
      if (!expr) return null;
      return { tex: expr, display: true, nextIndex: closeIdx + 2 };
    }
    return null;
  }

  if (text.startsWith('\\[', start)) {
    const closeIdx = text.indexOf('\\]', start + 2);
    if (closeIdx === -1) return null;
    const expr = text.slice(start + 2, closeIdx).trim();
    if (!expr) return null;
    return { tex: expr, display: true, nextIndex: closeIdx + 2 };
  }

  if (text.startsWith('\\(', start)) {
    const closeIdx = text.indexOf('\\)', start + 2);
    if (closeIdx === -1) return null;
    const expr = text.slice(start + 2, closeIdx).trim();
    if (!expr) return null;
    return { tex: expr, display: false, nextIndex: closeIdx + 2 };
  }

  if (text[start] === '$') {
    const nextChar = text[start + 1];
    if (!nextChar || nextChar === '$' || /\s/.test(nextChar)) return null;
    let idx = start + 1;
    while (idx < text.length) {
      const ch = text[idx];
      if (ch === '\n') return null;
      if (ch === '$' && text[idx - 1] !== '\\') {
        const prevChar = text[idx - 1];
        const afterChar = text[idx + 1] || '';
        if (/\s/.test(prevChar) || /\d/.test(afterChar)) {
          return null;
        }
        const rawExpr = text.slice(start + 1, idx);
        if (isPlainCurrencyExpr(rawExpr)) return null;
        // Cross-check with shared reader inline math tokenizer for consistency
        const verified = tokenizeInlineMath(`$${rawExpr}$`);
        const mathTok = verified.find((t) => t.kind === 'math');
        const tex = mathTok && mathTok.kind === 'math' ? mathTok.tex : rawExpr.trim();
        if (!tex) return null;
        return { tex, display: false, nextIndex: idx + 1 };
      }
      idx += 1;
    }
  }

  return null;
}

function tryReadBracketLinkOrCitation(
  text: string,
  start: number,
  allowLinksAndCitations: boolean,
):
  | { kind: 'link'; label: string; href: string | null; raw: string; nextIndex: number }
  | { kind: 'citation'; cite: RichCitationRef; nextIndex: number }
  | null {
  if (!allowLinksAndCitations || text[start] !== '[') return null;
  if (start > 0 && text[start - 1] === '\\') return null;

  let depth = 0;
  let closeBracket = -1;
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i];
    if (ch === '\n') return null;
    if (ch === '\\') {
      i += 1;
      continue;
    }
    if (ch === '`') {
      const code = tryReadInlineCode(text, i);
      if (code) {
        i = code.nextIndex - 1;
        continue;
      }
    }
    if (ch === '[') depth += 1;
    else if (ch === ']') {
      depth -= 1;
      if (depth === 0) {
        closeBracket = i;
        break;
      }
    }
  }

  if (closeBracket === -1) return null;
  const label = text.slice(start + 1, closeBracket);

  // Markdown link: [label](href)
  if (text[closeBracket + 1] === '(') {
    let parenDepth = 0;
    let closeParen = -1;
    for (let j = closeBracket + 1; j < text.length; j += 1) {
      const ch = text[j];
      if (ch === '\n') break;
      if (ch === '\\') {
        j += 1;
        continue;
      }
      if (ch === '(') parenDepth += 1;
      else if (ch === ')') {
        parenDepth -= 1;
        if (parenDepth === 0) {
          closeParen = j;
          break;
        }
      }
    }
    if (closeParen !== -1) {
      let hrefPart = text.slice(closeBracket + 2, closeParen).trim();
      // Strip optional markdown link title: [label](https://example.com "title")
      const titleMatch = /^(\S+)\s+(?:"[^"]*"|'[^']*')$/.exec(hrefPart);
      if (titleMatch) {
        hrefPart = titleMatch[1];
      }
      if (hrefPart.startsWith('<') && hrefPart.endsWith('>')) {
        hrefPart = hrefPart.slice(1, -1).trim();
      }
      const safeHref = sanitizeMarkdownHref(hrefPart);
      return {
        kind: 'link',
        label,
        href: safeHref,
        raw: text.slice(start, closeParen + 1),
        nextIndex: closeParen + 1,
      };
    }
  }

  const cite = classifyBracketCitation(label);
  if (cite) {
    return {
      kind: 'citation',
      cite,
      nextIndex: closeBracket + 1,
    };
  }

  return null;
}

function findClosingDelimiter(text: string, from: number, delimiter: '**' | '*' | '~~'): number {
  let i = from;
  while (i < text.length) {
    const ch = text[i];
    if (ch === '$' || (ch === '\\' && (text[i + 1] === '(' || text[i + 1] === '['))) {
      const math = tryReadInlineMath(text, i);
      if (math) {
        i = math.nextIndex;
        continue;
      }
    }
    if (ch === '\\') {
      i += 2;
      continue;
    }
    if (ch === '`') {
      const code = tryReadInlineCode(text, i);
      if (code) {
        i = code.nextIndex;
        continue;
      }
    }
    if (ch === '<') {
      const auto = AUTOLINK_RE.exec(text.slice(i));
      if (auto && sanitizeMarkdownHref(auto[1])) {
        i += auto[0].length;
        continue;
      }
    }
    if (delimiter === '*') {
      if (text.startsWith('**', i)) {
        const innerBoldClose = findClosingDelimiter(text, i + 2, '**');
        if (innerBoldClose !== -1) {
          i = innerBoldClose + 2;
          continue;
        }
        i += 2;
        continue;
      }
      if (ch === '*' && !/\s/.test(text[i - 1] || '')) {
        return i;
      }
    } else if (text.startsWith(delimiter, i) && !/\s/.test(text[i - 1] || '')) {
      return i;
    }
    i += 1;
  }
  return -1;
}

function pushPlainText(tokens: RichInlineToken[], chunk: string): void {
  if (!chunk) return;
  const last = tokens[tokens.length - 1];
  if (last && last.type === 'text') {
    last.value += chunk;
  } else {
    tokens.push({ type: 'text', value: chunk });
  }
}

export function parseRichInlineTokens(
  text: string,
  options?: { allowLinksAndCitations?: boolean },
): RichInlineToken[] {
  if (!text) return [];
  const allowLinksAndCitations = options?.allowLinksAndCitations !== false;
  const tokens: RichInlineToken[] = [];
  let i = 0;

  while (i < text.length) {
    const ch = text[i];

    // Escaped markdown punctuation (except \( and \[ which are math delimiters)
    if (
      ch === '\\' &&
      i + 1 < text.length &&
      text[i + 1] !== '(' &&
      text[i + 1] !== '[' &&
      text[i + 1] !== ')' &&
      text[i + 1] !== ']' &&
      /[\\`*_{}[\]()#+\-.!~|$@<>]/.test(text[i + 1])
    ) {
      pushPlainText(tokens, text[i + 1]);
      i += 2;
      continue;
    }

    // 1. Inline code span
    if (ch === '`') {
      const code = tryReadInlineCode(text, i);
      if (code) {
        tokens.push({ type: 'code', value: code.value });
        i = code.nextIndex;
        continue;
      }
    }

    // 2. Inline / display math
    if (ch === '$' || (ch === '\\' && (text[i + 1] === '(' || text[i + 1] === '['))) {
      const math = tryReadInlineMath(text, i);
      if (math) {
        tokens.push({
          type: 'math',
          tex: math.tex,
          ...(math.display ? { display: true } : {}),
        });
        i = math.nextIndex;
        continue;
      }
    }

    // 3. Links & bracketed citations
    if (ch === '[' && allowLinksAndCitations) {
      const bracketToken = tryReadBracketLinkOrCitation(text, i, allowLinksAndCitations);
      if (bracketToken) {
        if (bracketToken.kind === 'citation') {
          tokens.push({ type: 'citation', ...bracketToken.cite });
        } else if (bracketToken.href) {
          tokens.push({
            type: 'link',
            label: bracketToken.label,
            href: bracketToken.href,
            children: parseRichInlineTokens(bracketToken.label, {
              allowLinksAndCitations: false,
            }),
          });
        } else {
          pushPlainText(tokens, bracketToken.label || bracketToken.raw);
        }
        i = bracketToken.nextIndex;
        continue;
      }
    }

    // 3b. Autolinks <https://…>; other schemes stay literal text
    if (ch === '<' && allowLinksAndCitations) {
      const auto = AUTOLINK_RE.exec(text.slice(i));
      const href = auto && sanitizeMarkdownHref(auto[1]);
      if (auto && href) {
        tokens.push({
          type: 'link',
          label: auto[1],
          href,
          children: [{ type: 'text', value: auto[1] }],
        });
        i += auto[0].length;
        continue;
      }
    }

    // 4. @Table2 / @Fig3 / @p6 citations
    if (ch === '@' && allowLinksAndCitations) {
      const prev = i > 0 ? text[i - 1] : '';
      if (!prev || !/[A-Za-z0-9._+-]/.test(prev)) {
        const rest = text.slice(i);
        const atPage = AT_PAGE_RE.exec(rest);
        if (atPage) {
          const page = Number(atPage[1]);
          if (Number.isInteger(page) && page >= 1) {
            tokens.push({
              type: 'citation',
              kind: 'page',
              page,
              label: `p.${page}`,
            });
            i += atPage[0].length;
            continue;
          }
        }
        const atMat = AT_CITATION_RE.exec(rest);
        if (atMat) {
          tokens.push({
            type: 'citation',
            kind: 'material',
            label: atMat[1].trim(),
          });
          i += atMat[0].length;
          continue;
        }
      }
    }

    // 5. Bold **...**
    if (text.startsWith('**', i) && text[i + 2] && !/\s/.test(text[i + 2])) {
      const closeIdx = findClosingDelimiter(text, i + 2, '**');
      if (closeIdx !== -1 && closeIdx > i + 2) {
        const inner = text.slice(i + 2, closeIdx);
        tokens.push({
          type: 'bold',
          children: parseRichInlineTokens(inner, { allowLinksAndCitations }),
        });
        i = closeIdx + 2;
        continue;
      }
    }

    // 6. Strikethrough ~~...~~
    if (text.startsWith('~~', i) && text[i + 2] && !/\s/.test(text[i + 2])) {
      const closeIdx = findClosingDelimiter(text, i + 2, '~~');
      if (closeIdx !== -1 && closeIdx > i + 2) {
        const inner = text.slice(i + 2, closeIdx);
        tokens.push({
          type: 'strike',
          children: parseRichInlineTokens(inner, { allowLinksAndCitations }),
        });
        i = closeIdx + 2;
        continue;
      }
    }

    // 7. Italic *...*
    if (ch === '*' && text[i + 1] && text[i + 1] !== '*' && !/\s/.test(text[i + 1])) {
      const closeIdx = findClosingDelimiter(text, i + 1, '*');
      if (closeIdx !== -1 && closeIdx > i + 1) {
        const inner = text.slice(i + 1, closeIdx);
        tokens.push({
          type: 'italic',
          children: parseRichInlineTokens(inner, { allowLinksAndCitations }),
        });
        i = closeIdx + 1;
        continue;
      }
    }

    pushPlainText(tokens, ch);
    i += 1;
  }

  return tokens;
}

function splitGfmTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
  if (trimmed.endsWith('|') && !trimmed.endsWith('\\|')) trimmed = trimmed.slice(0, -1);

  const cells: string[] = [];
  let current = '';
  let inCodeTicks = 0;
  let inDollarMath = false;

  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (ch === '\\' && i + 1 < trimmed.length) {
      if (trimmed[i + 1] === '|') {
        current += '|';
        i += 1;
        continue;
      }
      current += ch + trimmed[i + 1];
      i += 1;
      continue;
    }
    if (ch === '`') {
      let run = 1;
      while (i + run < trimmed.length && trimmed[i + run] === '`') run += 1;
      if (inCodeTicks === 0) inCodeTicks = run;
      else if (inCodeTicks === run) inCodeTicks = 0;
      current += '`'.repeat(run);
      i += run - 1;
      continue;
    }
    if (inCodeTicks === 0 && ch === '$') {
      inDollarMath = !inDollarMath;
      current += ch;
      continue;
    }
    if (inCodeTicks === 0 && !inDollarMath && ch === '|') {
      cells.push(current.trim());
      current = '';
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());
  return cells;
}

function parseTableAlignments(
  delimiterLine: string,
  expectedCols: number,
): RichTableAlignment[] | null {
  if (!delimiterLine.includes('|')) return null;
  const cells = splitGfmTableRow(delimiterLine);
  if (cells.length === 0 || cells.length !== expectedCols) return null;
  let hasMultiDash = false;
  const alignments: RichTableAlignment[] = [];
  for (const raw of cells) {
    const cell = raw.trim();
    if (!/^:?-+:?$/.test(cell)) return null;
    const dashCount = cell.replace(/:/g, '').length;
    if (dashCount >= 2 || cell.includes(':')) hasMultiDash = true;
    const starts = cell.startsWith(':');
    const ends = cell.endsWith(':');
    if (starts && ends) alignments.push('center');
    else if (ends) alignments.push('right');
    else if (starts) alignments.push('left');
    else alignments.push(null);
  }
  return hasMultiDash ? alignments : null;
}

function isGfmTableStart(lines: string[], index: number): boolean {
  if (index + 1 >= lines.length) return false;
  const headerLine = lines[index];
  if (!headerLine.includes('|') || BLOCKQUOTE_RE.test(headerLine)) return false;
  const headerCells = splitGfmTableRow(headerLine);
  if (headerCells.length === 0) return false;
  return parseTableAlignments(lines[index + 1], headerCells.length) !== null;
}

function indentWidth(indent: string): number {
  return indent.replace(/\t/g, '  ').length;
}

function isBlockStarter(lines: string[], index: number): boolean {
  const line = lines[index];
  if (!line || !line.trim()) return true;
  if (FENCE_OPEN_RE.test(line)) return true;
  if (HEADING_RE.test(line)) return true;
  if (SINGLE_LINE_DOLLAR_MATH_RE.test(line) || SINGLE_LINE_BRACKET_MATH_RE.test(line)) return true;
  if (OPEN_DOLLAR_MATH_RE.test(line) || OPEN_BRACKET_MATH_RE.test(line)) return true;
  if (HR_RE.test(line)) return true;
  if (BLOCKQUOTE_RE.test(line)) return true;
  if (LIST_ITEM_RE.test(line)) return true;
  if (isGfmTableStart(lines, index)) return true;
  return false;
}

type RawListItemNode = {
  rawLines: string[];
  children: RawListGroup[];
};

type RawListGroup = {
  ordered: boolean;
  start?: number;
  items: RawListItemNode[];
};

function appendNestedListItem(
  rootGroup: RawListGroup,
  level: 0 | 1 | 2,
  ordered: boolean,
  startNum: number | undefined,
  firstLine: string,
): RawListItemNode {
  const newNode: RawListItemNode = { rawLines: [firstLine], children: [] };
  if (level === 0 || rootGroup.items.length === 0) {
    rootGroup.items.push(newNode);
    return newNode;
  }

  const level0Item = rootGroup.items[rootGroup.items.length - 1];
  let level1Group = level0Item.children[level0Item.children.length - 1];
  if (level === 1) {
    if (!level1Group || level1Group.ordered !== ordered) {
      level1Group = { ordered, ...(ordered && startNum ? { start: startNum } : {}), items: [] };
      level0Item.children.push(level1Group);
    }
    level1Group.items.push(newNode);
    return newNode;
  }

  // Level 2 (clamped max nesting depth = 2)
  if (!level1Group || level1Group.items.length === 0) {
    if (!level1Group || level1Group.ordered !== ordered) {
      level1Group = { ordered, ...(ordered && startNum ? { start: startNum } : {}), items: [] };
      level0Item.children.push(level1Group);
    }
    level1Group.items.push(newNode);
    return newNode;
  }

  const level1Item = level1Group.items[level1Group.items.length - 1];
  let level2Group = level1Item.children[level1Item.children.length - 1];
  if (!level2Group || level2Group.ordered !== ordered) {
    level2Group = { ordered, ...(ordered && startNum ? { start: startNum } : {}), items: [] };
    level1Item.children.push(level2Group);
  }
  level2Group.items.push(newNode);
  return newNode;
}

function finalizeListGroup(group: RawListGroup): RichListBlock {
  return {
    type: 'list',
    ordered: group.ordered,
    ...(group.ordered && group.start !== undefined && group.start !== 1
      ? { start: group.start }
      : {}),
    items: group.items.map((item) => ({
      tokens: parseRichInlineTokens(item.rawLines.join('\n')),
      children: item.children.map(finalizeListGroup),
    })),
  };
}

export function parseRichMarkdownBlocks(markdown: string, depth = 0): RichMarkdownBlock[] {
  if (!markdown) return [];
  const normalized = markdown.replace(/\r\n?/g, '\n');
  if (!normalized.trim()) return [];

  const lines = normalized.split('\n');
  const blocks: RichMarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // 1. Fenced code block (gracefully handles unclosed streaming fences)
    const fenceOpen = FENCE_OPEN_RE.exec(line);
    if (fenceOpen) {
      const fenceChars = fenceOpen[1];
      const fenceChar = fenceChars[0];
      const minLen = fenceChars.length;
      const language = fenceOpen[2].trim().split(/\s+/)[0] || '';
      const codeLines: string[] = [];
      let closed = false;
      i += 1;
      while (i < lines.length) {
        const candidate = lines[i];
        const closeRe = new RegExp(`^\\s{0,3}${fenceChar}{${minLen},}\\s*$`);
        if (closeRe.test(candidate)) {
          closed = true;
          i += 1;
          break;
        }
        codeLines.push(candidate);
        i += 1;
      }
      blocks.push({
        type: 'code_block',
        language,
        code: codeLines.join('\n'),
        closed,
      });
      continue;
    }

    // 2. Display math blocks ($$ ... $$ or \[ ... \])
    const singleDollarMath = SINGLE_LINE_DOLLAR_MATH_RE.exec(line);
    if (singleDollarMath) {
      blocks.push({ type: 'math_block', tex: singleDollarMath[1].trim(), closed: true });
      i += 1;
      continue;
    }
    const singleBracketMath = SINGLE_LINE_BRACKET_MATH_RE.exec(line);
    if (singleBracketMath) {
      blocks.push({ type: 'math_block', tex: singleBracketMath[1].trim(), closed: true });
      i += 1;
      continue;
    }
    const openDollarMath = OPEN_DOLLAR_MATH_RE.exec(line);
    if (openDollarMath && !openDollarMath[1].includes('$$')) {
      const mathLines: string[] = [];
      if (openDollarMath[1].trim()) mathLines.push(openDollarMath[1]);
      let closed = false;
      i += 1;
      while (i < lines.length) {
        const cur = lines[i];
        const closeMatch = /^(.*)\$\$\s*$/.exec(cur);
        if (closeMatch && !cur.endsWith('\\$$')) {
          if (closeMatch[1].trim()) mathLines.push(closeMatch[1]);
          closed = true;
          i += 1;
          break;
        }
        mathLines.push(cur);
        i += 1;
      }
      blocks.push({ type: 'math_block', tex: mathLines.join('\n').trim(), closed });
      continue;
    }
    const openBracketMath = OPEN_BRACKET_MATH_RE.exec(line);
    if (openBracketMath && !openBracketMath[1].includes('\\]')) {
      const mathLines: string[] = [];
      if (openBracketMath[1].trim()) mathLines.push(openBracketMath[1]);
      let closed = false;
      i += 1;
      while (i < lines.length) {
        const cur = lines[i];
        const closeMatch = /^(.*)\\\]\s*$/.exec(cur);
        if (closeMatch) {
          if (closeMatch[1].trim()) mathLines.push(closeMatch[1]);
          closed = true;
          i += 1;
          break;
        }
        mathLines.push(cur);
        i += 1;
      }
      blocks.push({ type: 'math_block', tex: mathLines.join('\n').trim(), closed });
      continue;
    }

    // 3. GFM pipe table
    if (isGfmTableStart(lines, i)) {
      const headerCells = splitGfmTableRow(lines[i]);
      const alignments =
        parseTableAlignments(lines[i + 1], headerCells.length) ||
        headerCells.map(() => null as RichTableAlignment);
      const headers = headerCells.map((cell) => parseRichInlineTokens(cell));
      const rows: RichInlineToken[][][] = [];
      i += 2;
      while (i < lines.length) {
        const rowLine = lines[i];
        if (
          !rowLine.trim() ||
          !rowLine.includes('|') ||
          FENCE_OPEN_RE.test(rowLine) ||
          HEADING_RE.test(rowLine) ||
          HR_RE.test(rowLine) ||
          BLOCKQUOTE_RE.test(rowLine)
        ) {
          break;
        }
        const rawCells = splitGfmTableRow(rowLine);
        const normalizedRow: RichInlineToken[][] = [];
        for (let col = 0; col < headers.length; col += 1) {
          normalizedRow.push(parseRichInlineTokens(rawCells[col] ?? ''));
        }
        rows.push(normalizedRow);
        i += 1;
      }
      blocks.push({ type: 'table', headers, alignments, rows });
      continue;
    }

    // 4. Horizontal rule
    if (HR_RE.test(line)) {
      blocks.push({ type: 'hr' });
      i += 1;
      continue;
    }

    // 5. Heading (# to ####)
    const headingMatch = HEADING_RE.exec(line);
    if (headingMatch) {
      const level = Math.min(4, headingMatch[1].length) as 1 | 2 | 3 | 4;
      blocks.push({
        type: 'heading',
        level,
        tokens: parseRichInlineTokens(headingMatch[2].trim()),
      });
      i += 1;
      continue;
    }

    // 6. Blockquote (> ...)
    if (BLOCKQUOTE_RE.test(line)) {
      const quoteLines: string[] = [];
      while (i < lines.length) {
        const qMatch = BLOCKQUOTE_RE.exec(lines[i]);
        if (!qMatch) break;
        quoteLines.push(qMatch[1]);
        i += 1;
      }
      const innerText = quoteLines.join('\n');
      const innerBlocks =
        depth < 4
          ? parseRichMarkdownBlocks(innerText, depth + 1)
          : [{ type: 'paragraph' as const, tokens: parseRichInlineTokens(innerText) }];
      blocks.push({ type: 'blockquote', blocks: innerBlocks });
      continue;
    }

    // 7. Unordered & ordered lists (with nested items up to 2 levels)
    const firstListMatch = LIST_ITEM_RE.exec(line);
    if (firstListMatch) {
      const baseIndent = indentWidth(firstListMatch[1]);
      const rootOrdered = /^\d/.test(firstListMatch[2]);
      const rootStart = rootOrdered ? Number.parseInt(firstListMatch[2], 10) : undefined;
      const rootGroup: RawListGroup = {
        ordered: rootOrdered,
        ...(rootOrdered && rootStart ? { start: rootStart } : {}),
        items: [],
      };
      let activeItem = appendNestedListItem(
        rootGroup,
        0,
        rootOrdered,
        rootStart,
        firstListMatch[3],
      );
      i += 1;

      while (i < lines.length) {
        const cur = lines[i];

        if (!cur.trim()) {
          const nextLine = lines[i + 1];
          const nextListMatch = nextLine ? LIST_ITEM_RE.exec(nextLine) : null;
          if (nextListMatch) {
            const nextIndent = indentWidth(nextListMatch[1]);
            const nextOrdered = /^\d/.test(nextListMatch[2]);
            if (nextIndent >= baseIndent + 2 || nextOrdered === rootOrdered) {
              i += 1;
              continue;
            }
          }
          break;
        }

        if (HR_RE.test(cur) || FENCE_OPEN_RE.test(cur) || HEADING_RE.test(cur)) {
          break;
        }

        const itemMatch = LIST_ITEM_RE.exec(cur);
        if (itemMatch) {
          const itemIndent = indentWidth(itemMatch[1]);
          const itemOrdered = /^\d/.test(itemMatch[2]);
          const itemStart = itemOrdered ? Number.parseInt(itemMatch[2], 10) : undefined;
          const relIndent = itemIndent - baseIndent;
          const level: 0 | 1 | 2 = relIndent >= 4 ? 2 : relIndent >= 2 ? 1 : 0;
          if (level === 0 && itemOrdered !== rootOrdered) {
            break;
          }
          activeItem = appendNestedListItem(rootGroup, level, itemOrdered, itemStart, itemMatch[3]);
          i += 1;
          continue;
        }

        // Indented continuation line inside current list item
        const leadingSpaces = indentWidth((/^([ \t]*)/.exec(cur) || ['', ''])[1]);
        if (leadingSpaces >= baseIndent + 2 && !isBlockStarter(lines, i)) {
          activeItem.rawLines.push(cur.trim());
          i += 1;
          continue;
        }

        break;
      }

      blocks.push(finalizeListGroup(rootGroup));
      continue;
    }

    // 8. Paragraph
    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length && !isBlockStarter(lines, i)) {
      paraLines.push(lines[i]);
      i += 1;
    }
    blocks.push({
      type: 'paragraph',
      tokens: parseRichInlineTokens(paraLines.join('\n')),
    });
  }

  return blocks;
}

function renderInlineTokens(
  tokens: RichInlineToken[],
  onCitationClick?: (cite: RichCitationRef) => void,
): ReactNode {
  return tokens.map((tok, idx) => {
    switch (tok.type) {
      case 'text':
        return tok.value;
      case 'bold':
        return <strong key={idx}>{renderInlineTokens(tok.children, onCitationClick)}</strong>;
      case 'italic':
        return <em key={idx}>{renderInlineTokens(tok.children, onCitationClick)}</em>;
      case 'strike':
        return <del key={idx}>{renderInlineTokens(tok.children, onCitationClick)}</del>;
      case 'code':
        return (
          <code key={idx} className="rich-md-inline-code">
            {tok.value}
          </code>
        );
      case 'math':
        return (
          <MathView
            key={idx}
            tex={tok.tex}
            displayMode={Boolean(tok.display)}
            className={tok.display ? 'rich-md-math-inline-display' : 'rich-md-math-inline'}
          />
        );
      case 'link':
        return (
          <a
            key={idx}
            href={tok.href}
            target="_blank"
            rel="noopener noreferrer"
            className="rich-md-link"
          >
            {renderInlineTokens(tok.children, onCitationClick)}
          </a>
        );
      case 'citation': {
        const citePayload: RichCitationRef = {
          kind: tok.kind,
          ...(tok.page !== undefined ? { page: tok.page } : {}),
          label: tok.label,
        };
        const chipClass = `rich-md-cite-chip is-${tok.kind}`;
        if (onCitationClick) {
          return (
            <button
              key={idx}
              type="button"
              className={chipClass}
              title={
                tok.kind === 'page' && tok.page !== undefined
                  ? `定位到第 ${tok.page} 页`
                  : `定位图表或公式：${tok.label}`
              }
              onClick={() => onCitationClick(citePayload)}
            >
              {tok.label}
            </button>
          );
        }
        return (
          <span key={idx} className={chipClass}>
            {tok.label}
          </span>
        );
      }
    }
  });
}

function renderListBlock(
  list: RichListBlock,
  key: number | string,
  onCitationClick?: (cite: RichCitationRef) => void,
): ReactNode {
  const items = list.items.map((item, idx) => (
    <li key={idx}>
      <span className="rich-md-list-item-text">
        {renderInlineTokens(item.tokens, onCitationClick)}
      </span>
      {item.children.map((sub, subIdx) => renderListBlock(sub, subIdx, onCitationClick))}
    </li>
  ));
  if (list.ordered) {
    return (
      <ol key={key} className="rich-md-list" start={list.start}>
        {items}
      </ol>
    );
  }
  return (
    <ul key={key} className="rich-md-list">
      {items}
    </ul>
  );
}

function renderMarkdownBlocks(
  blocks: RichMarkdownBlock[],
  onCitationClick?: (cite: RichCitationRef) => void,
): ReactNode {
  return blocks.map((block, idx) => {
    switch (block.type) {
      case 'heading': {
        const content = renderInlineTokens(block.tokens, onCitationClick);
        if (block.level === 1) {
          return (
            <h1 key={idx} className="rich-md-heading rich-md-h1">
              {content}
            </h1>
          );
        }
        if (block.level === 2) {
          return (
            <h2 key={idx} className="rich-md-heading rich-md-h2">
              {content}
            </h2>
          );
        }
        if (block.level === 3) {
          return (
            <h3 key={idx} className="rich-md-heading rich-md-h3">
              {content}
            </h3>
          );
        }
        return (
          <h4 key={idx} className="rich-md-heading rich-md-h4">
            {content}
          </h4>
        );
      }
      case 'paragraph':
        return (
          <p key={idx} className="rich-md-p">
            {renderInlineTokens(block.tokens, onCitationClick)}
          </p>
        );
      case 'blockquote':
        return (
          <blockquote key={idx} className="rich-md-blockquote">
            {renderMarkdownBlocks(block.blocks, onCitationClick)}
          </blockquote>
        );
      case 'code_block':
        return (
          <div key={idx} className="rich-md-code-block">
            {(block.language || !block.closed) && (
              <div className="rich-md-code-head">
                <span>{block.language || 'code'}</span>
                {!block.closed && <span className="rich-md-code-streaming">输出中…</span>}
              </div>
            )}
            <pre>
              <code className={block.language ? `language-${block.language}` : undefined}>
                {block.code}
              </code>
            </pre>
          </div>
        );
      case 'math_block':
        return (
          <div key={idx} className="rich-md-math-block">
            <MathView displayMode tex={block.tex} />
          </div>
        );
      case 'table':
        return (
          <div key={idx} className="rich-md-table-wrap">
            <table>
              <thead>
                <tr>
                  {block.headers.map((cellTokens, colIdx) => {
                    const align = block.alignments[colIdx];
                    const style: CSSProperties | undefined = align
                      ? { textAlign: align }
                      : undefined;
                    return (
                      <th key={colIdx} style={style}>
                        {renderInlineTokens(cellTokens, onCitationClick)}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {block.rows.map((row, rowIdx) => (
                  <tr key={rowIdx}>
                    {row.map((cellTokens, colIdx) => {
                      const align = block.alignments[colIdx];
                      const style: CSSProperties | undefined = align
                        ? { textAlign: align }
                        : undefined;
                      return (
                        <td key={colIdx} style={style}>
                          {renderInlineTokens(cellTokens, onCitationClick)}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      case 'list':
        return renderListBlock(block, idx, onCitationClick);
      case 'hr':
        return <hr key={idx} className="rich-md-hr" />;
    }
  });
}

export function RichMarkdownView({ content, className, onCitationClick }: RichMarkdownViewProps) {
  const blocks = useMemo(() => parseRichMarkdownBlocks(content), [content]);
  if (blocks.length === 0) return null;
  const classes = ['rich-md', className].filter(Boolean).join(' ');
  return <div className={classes}>{renderMarkdownBlocks(blocks, onCitationClick)}</div>;
}
