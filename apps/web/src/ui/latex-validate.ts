import katex from 'katex';

export type LatexValidationStatus = 'valid' | 'suspect' | 'error';

export type LatexValidationResult = {
  cleanTex: string;
  status: LatexValidationStatus;
  reason?: string;
};

const GREEK =
  'alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega';
const GREEK_CAPITALS = 'Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega';

/**
 * Macros KaTeX lacks but arXiv HTML and parsers emit. The `upgreek` package's upright Greek
 * (`\upphi`, `\Upgamma`) has no upright glyph in KaTeX's fonts, so it maps to the ordinary
 * letter: same symbol, italic instead of upright. Pass this to every KaTeX call.
 */
export const KATEX_MACROS: Record<string, string> = Object.fromEntries([
  ...GREEK.split(' ').map((name) => [`\\up${name}`, `\\${name}`]),
  ...GREEK_CAPITALS.split(' ').map((name) => [`\\Up${name.toLowerCase()}`, `\\${name}`]),
  // Commands author macros lean on that KaTeX lacks (`\newcommand{\R}{\ensuremath{\mathds{R}}\xspace}`).
  ['\\ensuremath', '#1'],
  ['\\xspace', ''],
  ['\\mathds', '\\mathbb{#1}'],
  ['\\mathbbm', '\\mathbb{#1}'],
  ['\\textsc', '\\text{#1}'],
]);

/**
 * KaTeX has a fixed command set: it cannot load LaTeX packages or a paper's own `\newcommand`s,
 * so one author macro that arXiv left unexpanded (`\TV`, `\sg`) turns the whole formula red.
 * Returns macros that typeset each undefined command as its upright name so the rest of the
 * formula renders, or null when nothing is undefined or that still does not make it parse.
 */
export function unknownCommandMacros(
  tex: string,
  displayMode: boolean,
  base: Record<string, string> = KATEX_MACROS,
): Record<string, string> | null {
  const macros = { ...base };
  // ponytail: the macro's real definition and arguments are unknown, so `\norm{x}` shows as
  // "norm x". Reading the paper's own \newcommand list needs its TeX source, not the HTML.
  for (let found = 0; found <= 12; found += 1) {
    try {
      katex.renderToString(tex, {
        displayMode,
        throwOnError: true,
        trust: false,
        strict: false,
        macros,
      });
      return found ? macros : null;
    } catch (err) {
      const name = /Undefined control sequence: (\\[A-Za-z]+)/.exec(
        err instanceof Error ? err.message : '',
      )?.[1];
      if (!name || name in macros) return null;
      // Braced so it is also a valid sub/superscript (`x_\TV`).
      macros[name] = `{\\operatorname{${name.slice(1)}}}`;
    }
  }
  return null;
}

/**
 * Strip common outer display-math delimiters and trailing equation numbers (`\qquad (2)`, `\tag{2}`)
 * so KaTeX renders clean display formulas without duplicate labels.
 */
export function normalizeDisplayLatex(raw: string): string {
  let tex = raw.trim();
  if (!tex) return '';

  // Strip paired outer $$...$$, \[...\], or \begin{equation[*]}...\end{equation[*]}
  if (tex.startsWith('$$') && tex.endsWith('$$') && tex.length > 4) {
    tex = tex.slice(2, -2).trim();
  } else if (tex.startsWith('\\[') && tex.endsWith('\\]') && tex.length > 4) {
    tex = tex.slice(2, -2).trim();
  } else {
    const envMatch = tex.match(/^\\begin\{(equation\*?)\}([\s\S]*)\\end\{\1\}$/);
    if (envMatch) {
      tex = envMatch[2].trim();
    }
  }

  // Strip explicit equation tags (\tag{...}) and trailing equation numbers already shown on the card badge.
  tex = tex.replace(/\s*\\tag\*?\{[^{}]*\}\s*/g, ' ').trim();
  tex = tex
    .replace(/(?:,?\s*(?:\\qquad|\\quad)\s*|\s+)\((?:\d+(?:\.\d+)?|[A-Z]\.\d+)\)\s*$/, '')
    .trim();
  tex = tex.replace(/[,.;]\s*$/, '').trim();
  return tex;
}

/**
 * Conservatively repair non-truncating VLM LaTeX typos (stray extra `}` at brace depth 0,
 * unsupported align/eqnarray environments, `\bm`/`\mbox`) without masking genuinely
 * truncated formulas (unclosed `{` or unpaired `\left`).
 */
export function repairCommonVlmLatex(raw: string): string {
  let tex = raw.trim();
  if (!tex) return '';

  // Map common LaTeX environments/macros not directly supported in KaTeX display/inline mode.
  tex = tex
    .replace(/\\begin\{(align\*?|eqnarray\*?|multline\*?|gather\*?)\}/g, '\\begin{aligned}')
    .replace(/\\end\{(align\*?|eqnarray\*?|multline\*?|gather\*?)\}/g, '\\end{aligned}')
    .replace(/\\mbox\{/g, '\\text{')
    .replace(/\\bm\{/g, '\\boldsymbol{');

  // Remove stray extra `}` when brace depth is already 0 (e.g. `\|\nabla\mathbf{v}\|}\^2`).
  // Never synthesize missing `}` when depth > 0 at the end, since that signals real truncation.
  let depth = 0;
  let balanced = '';
  for (let i = 0; i < tex.length; i += 1) {
    const ch = tex[i];
    if (ch === '\\' && i + 1 < tex.length) {
      balanced += ch + tex[i + 1];
      i += 1;
      continue;
    }
    if (ch === '{') {
      depth += 1;
      balanced += ch;
    } else if (ch === '}') {
      if (depth > 0) {
        depth -= 1;
        balanced += ch;
      }
      // else drop stray unmatched `}`
    } else {
      balanced += ch;
    }
  }
  if (depth !== 0) {
    return raw.trim();
  }

  return balanced.trim();
}

function hasUnbalancedBraces(tex: string): boolean {
  let depth = 0;
  for (let i = 0; i < tex.length; i += 1) {
    const ch = tex[i];
    if (ch === '\\') {
      i += 1; // skip escaped char such as \{ or \}
      continue;
    }
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth < 0) return true;
    }
  }
  return depth !== 0;
}

function hasUnbalancedLeftRight(tex: string): boolean {
  const lefts = (tex.match(/\\left(?![a-zA-Z])/g) || []).length;
  const rights = (tex.match(/\\right(?![a-zA-Z])/g) || []).length;
  return lefts !== rights;
}

function looksTruncatedLatex(tex: string): string | null {
  if (tex.length < 2) return '公式内容过短';
  if (hasUnbalancedBraces(tex)) return '花括号未闭合，疑似截断';
  if (hasUnbalancedLeftRight(tex)) return '\\left / \\right 未配对，疑似截断';
  if (/(?:\\frac|\\tfrac|\\dfrac)\s*(?:\{[^{}]*\}?)?$/.test(tex)) {
    return '分式参数不完整，疑似截断';
  }
  if (/(?:=|\+|-|\\cdot|\\times|\\to|\\rightarrow|\\approx|\\leq|\\geq|\\in)\s*$/.test(tex)) {
    return '末尾存在悬空运算符，疑似截断';
  }
  if (/^\s*(?:=|\+|\\cdot|\\times|\\approx|\\leq|\\geq)/.test(tex)) {
    return '缺少公式左侧表达式，疑似截断';
  }
  return null;
}

/**
 * Validate LaTeX syntax via KaTeX strict parsing (`throwOnError: true`) plus
 * structural truncation checks so broken or partial extractions are caught reliably.
 */
export function validateAndCleanLatex(
  raw: string,
  macros: Record<string, string> = KATEX_MACROS,
): LatexValidationResult {
  const cleanTex = normalizeDisplayLatex(raw);
  if (!cleanTex) {
    return { cleanTex: '', status: 'error', reason: '公式文本为空' };
  }

  const truncationReason = looksTruncatedLatex(cleanTex);
  try {
    katex.renderToString(cleanTex, {
      displayMode: true,
      throwOnError: true,
      trust: false,
      strict: false,
      macros: { ...macros }, // a copy: KaTeX writes gdef results into it
    });
  } catch (err) {
    const repaired = repairCommonVlmLatex(cleanTex);
    if (repaired && repaired !== cleanTex) {
      try {
        katex.renderToString(repaired, {
          displayMode: true,
          throwOnError: true,
          trust: false,
          strict: false,
          macros: { ...macros }, // a copy: KaTeX writes gdef results into it
        });
        const repairedTruncation = looksTruncatedLatex(repaired);
        return {
          cleanTex: repaired,
          status: repairedTruncation ? 'suspect' : 'valid',
          ...(repairedTruncation ? { reason: repairedTruncation } : {}),
        };
      } catch {
        // Fall through and report original KaTeX error.
      }
    }
    const msg =
      err instanceof Error ? err.message.replace(/^KaTeX parse error:\s*/i, '') : '语法错误';
    return {
      cleanTex,
      status: 'error',
      reason: truncationReason || `KaTeX 校验失败：${msg.slice(0, 80)}`,
    };
  }

  if (truncationReason) {
    return { cleanTex, status: 'suspect', reason: truncationReason };
  }
  return { cleanTex, status: 'valid' };
}
