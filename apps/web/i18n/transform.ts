/**
 * The interface is written in Chinese, and the Chinese text is its own catalog key. This wraps
 * every Chinese literal in a lookup when the code is built, so the source stays readable and
 * a string added tomorrow needs a catalog line, not a call. `tests/test-i18n.mjs` prints the
 * lines that are missing.
 *
 *   "已保存"                 -> __t("已保存")
 *   `共 ${n} 篇`             -> __t("共 {0} 篇", n)
 *   <p>共 <b>{n}</b> 篇</p>  -> <p>{__x("共 {0} 篇", <b>{n}</b>)}</p>
 *
 * A literal that is compared, matched or used as a key is data, and is left alone. Any other
 * literal that must stay Chinese sits under a comment holding `i18n-ignore`.
 */
import ts from 'typescript';
import type { Plugin } from 'vite';

export type Message = { message: string; line: number };

const CHINESE = /[\p{Script=Han}\u3001-\u303f\uff01-\uff65]/u;
const MATCHERS = new Set(
  'includes startsWith endsWith indexOf lastIndexOf split replace replaceAll match has get'.split(
    ' ',
  ),
);
const COMPARISONS = new Set<ts.SyntaxKind>([
  ts.SyntaxKind.EqualsEqualsEqualsToken,
  ts.SyntaxKind.ExclamationEqualsEqualsToken,
  ts.SyntaxKind.EqualsEqualsToken,
  ts.SyntaxKind.ExclamationEqualsToken,
]);

function isData(node: ts.Expression): boolean {
  const { parent } = node;
  return (
    (ts.isBinaryExpression(parent) && COMPARISONS.has(parent.operatorToken.kind)) ||
    (ts.isCaseClause(parent) && parent.expression === node) ||
    ts.isElementAccessExpression(parent) ||
    ts.isLiteralTypeNode(parent) ||
    ts.isTaggedTemplateExpression(parent) ||
    ts.isImportDeclaration(parent) ||
    (ts.isPropertyAssignment(parent) && parent.name === (node as ts.Node)) ||
    (ts.isCallExpression(parent) &&
      ts.isPropertyAccessExpression(parent.expression) &&
      MATCHERS.has(parent.expression.name.text))
  );
}

/** JSX text as React sees it: lines trimmed, blank ones dropped, the rest joined by a space. */
function jsxText(text: string): string {
  const lines = text.split(/\r?\n/);
  return lines
    .map((line, i) => {
      let out = line.replace(/\t/g, ' ');
      if (i > 0) out = out.replace(/^ +/, '');
      if (i < lines.length - 1) out = out.replace(/ +$/, '');
      return out;
    })
    .filter(Boolean)
    .join(' ');
}

/** Pads `out` to the lines of `original`, so an error still points at the line it came from. */
function keepLines(out: string, original: string): string {
  return out + '\n'.repeat(Math.max(0, original.split('\n').length - out.split('\n').length));
}

/** The module with its Chinese wrapped, and the messages it uses; `null` code if it has none. */
export function transform(
  code: string,
  fileName: string,
): { code: string | null; messages: Message[] } {
  const messages: Message[] = [];
  if (!CHINESE.test(code)) return { code: null, messages };
  const source = ts.createSourceFile(
    fileName,
    code,
    ts.ScriptTarget.Latest,
    true,
    fileName.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  const call = (fn: '__t' | '__x', message: string, args: string[], node: ts.Node) => {
    messages.push({
      message,
      line: source.getLineAndCharacterOfPosition(node.getStart()).line + 1,
    });
    return `${fn}(${[JSON.stringify(message), ...args].join(', ')})`;
  };

  function jsxChildren(children: ts.NodeArray<ts.JsxChild>): string {
    let message = '';
    const args: string[] = [];
    for (const child of children) {
      if (ts.isJsxText(child)) message += jsxText(child.text);
      else if (ts.isJsxExpression(child)) {
        if (!child.expression) continue;
        if (ts.isStringLiteral(child.expression)) message += child.expression.text;
        else message += `{${args.push(render(child.expression).trim()) - 1}}`;
      } else message += `{${args.push(render(child).trim()) - 1}}`;
    }
    return `{${call('__x', message, args, children[0])}}`;
  }

  function translated(node: ts.Node): string | null {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      if (!CHINESE.test(node.text) || isData(node)) return null;
      const out = call('__t', node.text, [], node);
      return ts.isJsxAttribute(node.parent) ? `{${out}}` : out;
    }
    if (ts.isTemplateExpression(node)) {
      const texts = [node.head.text, ...node.templateSpans.map((span) => span.literal.text)];
      if (!texts.some((text) => CHINESE.test(text)) || isData(node)) return null;
      const message = texts.map((text, i) => (i ? `{${i - 1}}` : '') + text).join('');
      return call(
        '__t',
        message,
        node.templateSpans.map((span) => render(span.expression).trim()),
        node,
      );
    }
    return null;
  }

  function render(node: ts.Node): string {
    const before = code.slice(node.pos, node.getStart(source));
    if (before.includes('i18n-ignore')) return code.slice(node.pos, node.end);
    const own = translated(node);
    if (own !== null) return before + keepLines(own, code.slice(node.getStart(source), node.end));
    if (
      (ts.isJsxElement(node) || ts.isJsxFragment(node)) &&
      node.children.some((child) => ts.isJsxText(child) && CHINESE.test(child.text))
    ) {
      const [open, close] = ts.isJsxElement(node)
        ? [node.openingElement, node.closingElement]
        : [node.openingFragment, node.closingFragment];
      const body = keepLines(jsxChildren(node.children), code.slice(open.end, close.pos));
      return before + render(open).trimStart() + body + code.slice(close.pos, close.end);
    }
    let out = '';
    let at = node.pos;
    ts.forEachChild(node, (child) => {
      out += code.slice(at, child.pos) + render(child);
      at = child.end;
    });
    return out + code.slice(at, node.end);
  }

  const out = render(source);
  return { code: messages.length ? out : null, messages };
}

export default function i18n(): Plugin {
  return {
    name: 'xuntu-i18n',
    enforce: 'pre',
    transform(code, id) {
      const [file] = id.split('?');
      if (!/\/src\/.*\.tsx?$/.test(file)) return null;
      const result = transform(code, file);
      if (!result.code) return null;
      return {
        code: `import { t as __t, x as __x } from '/src/app/i18n.ts'; ${result.code}`,
        map: null,
      };
    },
  };
}
