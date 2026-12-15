import { useEffect, useMemo, useRef } from 'react';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import { useLatexMacros } from './latex-macros';
import { repairCommonVlmLatex, unknownCommandMacros } from './latex-validate';

/**
 * Zero-trust KaTeX renderer using KaTeX's DOM API directly (no dangerouslySetInnerHTML,
 * trust: false) with conservative auto-repair for common VLM brace/environment typos and
 * automatic plain-text fallback on malformed LaTeX.
 */
export function MathView({
  tex,
  displayMode = false,
  className,
  macros: macrosOverride,
}: {
  tex: string;
  displayMode?: boolean;
  className?: string;
  /** Render with these macros instead of the open paper's, e.g. to preview a proposal. */
  macros?: Record<string, string>;
}) {
  const hostRef = useRef<HTMLSpanElement>(null);
  const contextMacros = useLatexMacros();
  const macros = macrosOverride ?? contextMacros;

  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    delete el.dataset.undefinedCommands;
    el.removeAttribute('title');
    // Each render gets a copy: KaTeX writes `\gdef` results into the macros object.
    const opts = () => ({ displayMode, trust: false, strict: false, macros: { ...macros } });
    try {
      katex.render(tex, el, { ...opts(), throwOnError: true });
      return;
    } catch {
      const repaired = repairCommonVlmLatex(tex);
      if (repaired && repaired !== tex) {
        try {
          katex.render(repaired, el, { ...opts(), throwOnError: true });
          return;
        } catch {
          // Fall through to KaTeX non-throwing render.
        }
      }
      const source = repaired || tex;
      try {
        const fallback = unknownCommandMacros(source, displayMode, macros);
        katex.render(source, el, {
          ...opts(),
          macros: fallback ?? { ...macros },
          throwOnError: false,
        });
        // Not the author's definition: say so, so the reader can ask「寻之」for the real one.
        const unknown = fallback ? Object.keys(fallback).filter((name) => !(name in macros)) : [];
        if (unknown.length) {
          el.dataset.undefinedCommands = unknown.join(' ');
          el.title = `含未定义命令 ${unknown.join('、')}，按命令名显示；可让「寻之」从作者源码补全定义`;
        }
      } catch {
        el.textContent = tex;
      }
    }
  }, [tex, displayMode, macros]);

  return <span ref={hostRef} className={className} />;
}

type InlineToken =
  { kind: 'text'; value: string } | { kind: 'math'; tex: string; display?: boolean };

export type InlineMathTokenWithRange = InlineToken & {
  start: number;
  end: number;
};

const INLINE_MATH_RE =
  /(?<!\\)\$\$([\s\S]+?)(?<!\\)\$\$|\\\[([\s\S]+?)\\\]|(?<!\\)\$([^$\n]+?)(?<!\\)\$|\\\((.+?)\\\)/g;

const BARE_LATEX_RE =
  /(?:\\(?:uparrow|downarrow|Uparrow|Downarrow|leftrightarrow|rightarrow|leftarrow|Rightarrow|Leftarrow|to|mapsto|pm|mp|times|cdot|div|leq|geq|le|ge|neq|ne|approx|sim|simeq|equiv|propto|infty|nabla|partial|forall|exists|in|notin|subset|subseteq|cup|cap|ell|dots|ldots|cdots|alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|vartheta|iota|kappa|lambda|mu|nu|xi|pi|rho|sigma|tau|upsilon|phi|varphi|chi|psi|omega|Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Phi|Psi|Omega|mathbf|mathrm|mathcal|mathbb|boldsymbol|hat|tilde|bar|vec|overline|underline|sqrt|frac|text)(?:\s*\{[^{}]*\})*(?:[_^](?:\{[^{}]*\}|[A-Za-z0-9+-]+))*)|(?:\b([A-Za-z]+)([_^])(\{[^{}]+\}|\d+[A-Za-z]*))/g;

export function hasInlineMath(text: string): boolean {
  return text.includes('$') || text.includes('\\(') || text.includes('\\[');
}

export function tokenizeInlineMathWithRanges(text: string): InlineMathTokenWithRange[] {
  if (!text) return [];
  if (!hasInlineMath(text)) {
    return [{ kind: 'text', value: text, start: 0, end: text.length }];
  }
  const tokens: InlineMathTokenWithRange[] = [];
  let cursor = 0;
  for (const match of text.matchAll(INLINE_MATH_RE)) {
    const index = match.index ?? 0;
    const isDisplay = match[1] !== undefined || match[2] !== undefined;
    const expr = (match[1] ?? match[2] ?? match[3] ?? match[4] ?? '').trim();
    // Skip likely currency values like "$5" or "$100" when using single $.
    if (!expr || (match[3] !== undefined && /^\d[\d,.]*$/.test(expr))) {
      continue;
    }
    if (index > cursor) {
      tokens.push({
        kind: 'text',
        value: text.slice(cursor, index),
        start: cursor,
        end: index,
      });
    }
    const endIdx = index + match[0].length;
    tokens.push({ kind: 'math', tex: expr, display: isDisplay, start: index, end: endIdx });
    cursor = endIdx;
  }
  if (cursor < text.length) {
    tokens.push({
      kind: 'text',
      value: text.slice(cursor),
      start: cursor,
      end: text.length,
    });
  }
  return tokens.length ? tokens : [{ kind: 'text', value: text, start: 0, end: text.length }];
}

function tokenizeBareLatexSegment(segment: string): InlineToken[] {
  if (!segment.includes('\\') && !segment.includes('_') && !segment.includes('^')) {
    return [{ kind: 'text', value: segment }];
  }
  const tokens: InlineToken[] = [];
  let cursor = 0;
  for (const match of segment.matchAll(BARE_LATEX_RE)) {
    const index = match.index ?? 0;
    if (index > cursor) {
      tokens.push({ kind: 'text', value: segment.slice(cursor, index) });
    }
    const baseWord = match[1];
    const scriptOp = match[2];
    const scriptArg = match[3];
    if (baseWord && scriptOp && scriptArg) {
      const wrappedBase = baseWord.length > 1 ? `\\mathrm{${baseWord}}` : baseWord;
      const wrappedArg = scriptArg.startsWith('{') ? scriptArg : `{${scriptArg}}`;
      tokens.push({ kind: 'math', tex: `${wrappedBase}${scriptOp}${wrappedArg}` });
    } else {
      tokens.push({ kind: 'math', tex: match[0] });
    }
    cursor = index + match[0].length;
  }
  if (cursor < segment.length) {
    tokens.push({ kind: 'text', value: segment.slice(cursor) });
  }
  return tokens.length ? tokens : [{ kind: 'text', value: segment }];
}

export function tokenizeInlineMath(text: string, options?: { bareLatex?: boolean }): InlineToken[] {
  const bare = Boolean(options?.bareLatex);
  if (!hasInlineMath(text)) {
    return bare ? tokenizeBareLatexSegment(text) : [{ kind: 'text', value: text }];
  }
  const tokens: InlineToken[] = [];
  let cursor = 0;
  for (const match of text.matchAll(INLINE_MATH_RE)) {
    const index = match.index ?? 0;
    const isDisplay = match[1] !== undefined || match[2] !== undefined;
    const expr = (match[1] ?? match[2] ?? match[3] ?? match[4] ?? '').trim();
    // Skip likely currency values like "$5" or "$100 " when using single $.
    if (!expr || (match[3] !== undefined && /^\d[\d,.]*$/.test(expr))) {
      continue;
    }
    if (index > cursor) {
      const plain = text.slice(cursor, index);
      tokens.push(
        ...(bare ? tokenizeBareLatexSegment(plain) : [{ kind: 'text' as const, value: plain }]),
      );
    }
    tokens.push({ kind: 'math', tex: expr, display: isDisplay });
    cursor = index + match[0].length;
  }
  if (cursor < text.length) {
    const tail = text.slice(cursor);
    tokens.push(
      ...(bare ? tokenizeBareLatexSegment(tail) : [{ kind: 'text' as const, value: tail }]),
    );
  }
  return tokens.length ? tokens : [{ kind: 'text', value: text }];
}

export function InlineMathText({ text, bareLatex = false }: { text: string; bareLatex?: boolean }) {
  const tokens = useMemo(() => tokenizeInlineMath(text, { bareLatex }), [text, bareLatex]);
  if (tokens.length === 1 && tokens[0].kind === 'text') {
    return <>{text}</>;
  }
  return (
    <>
      {tokens.map((tok, idx) =>
        tok.kind === 'math' ? (
          <MathView
            key={idx}
            tex={tok.tex}
            displayMode={Boolean(tok.display)}
            className={tok.display ? 'xuntu-display-math' : 'xuntu-inline-math'}
          />
        ) : (
          <span key={idx}>{tok.value}</span>
        ),
      )}
    </>
  );
}
