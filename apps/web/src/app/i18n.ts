/**
 * Interface language. The source is written in Chinese and the Chinese text is the catalog key;
 * the build wraps every literal in `t` / `x` (see i18n/transform.ts), so code here and in the
 * components stays plain. The catalog is loaded before any other module, because constants read
 * it as they are defined: changing the language reloads the page.
 */
import { createElement, Fragment, type ReactNode } from 'react';

export type Locale = 'zh' | 'en' | 'ja';
export type LocaleSetting = Locale | 'system';

/** Each language in its own name, so it can be found from any other. */
export const LOCALE_NAMES: Record<Locale, string> = {
  // i18n-ignore
  zh: '简体中文',
  en: 'English',
  // i18n-ignore
  ja: '日本語',
};

type Catalog = Record<string, string>;

let locale: Locale = 'zh';
let catalog: Catalog = {};
let serverCatalog: Catalog = {};
let serverPatterns: { pattern: RegExp; translation: string; names: boolean[] }[] = [];

/** Names in 「」 that are the interface's own: the system field (see fieldLabel), and the name a
 *  frame without a title goes by in what 寻之 says about it (#57). */
// i18n-ignore
const OWN_NAMES = new Set(['文献标签', '未命名的框']);

export const currentLocale = () => locale;
export const languageTag = (value: Locale = locale) => (value === 'zh' ? 'zh-CN' : value);

export function resolveLocale(
  setting: LocaleSetting,
  languages: readonly string[] = typeof navigator === 'undefined' ? [] : navigator.languages,
): Locale {
  if (setting !== 'system') return setting;
  for (const language of languages) {
    const code = language.slice(0, 2).toLowerCase();
    if (code === 'zh' || code === 'en' || code === 'ja') return code;
  }
  return 'en';
}

/** `{0}` is the first value; `{0:paper|papers}` is a word chosen by whether it is one. */
const PLACEHOLDER = /\{(\d+)(?::([^{}|]*)\|([^{}]*))?\}/g;

function fill(message: string, values: readonly unknown[]): string {
  return message.replace(PLACEHOLDER, (_match, index, one, many) => {
    const value = values[Number(index)];
    return many === undefined ? String(value) : Number(value) === 1 ? one : many;
  });
}

export function t(message: string, ...values: unknown[]): string {
  const text = catalog[message] ?? message;
  return values.length ? fill(text, values) : text;
}

/** A message with elements in it; a plain string when it has none, as `<option>` needs. */
export function x(message: string, ...values: ReactNode[]): ReactNode {
  const shown = values.map((value) => (value == null || typeof value === 'boolean' ? '' : value));
  if (shown.every((value) => typeof value === 'string' || typeof value === 'number')) {
    return t(message, ...shown);
  }
  const text = catalog[message] ?? message;
  const parts: ReactNode[] = [];
  let at = 0;
  for (const match of text.matchAll(PLACEHOLDER)) {
    parts.push(text.slice(at, match.index));
    parts.push(match[3] === undefined ? shown[Number(match[1])] : fill(match[0], shown));
    at = match.index + match[0].length;
  }
  return createElement(Fragment, null, ...parts, text.slice(at));
}

/**
 * Text the server wrote: errors, task progress. It is stored in Chinese, so a task that failed
 * last week reads in today's language. Anything the server catalog does not know stays as it is.
 */
export function serverText(text: string): string {
  return locale === 'zh' || !/\p{Script=Han}/u.test(text) ? text : (translated(text) ?? text);
}

function translated(text: string): string | undefined {
  const known = serverCatalog[text] ?? catalog[text];
  if (known !== undefined) return known;
  // Clauses the server put together: each is in the catalog on its own. Never inside a name.
  for (const { 0: mark, index } of text.matchAll(/[，；]|(?=（)/g)) {
    const head = text.slice(0, index);
    if (head.split('「').length > head.split('」').length) continue;
    const before = index ? translated(text.slice(0, index)) : undefined;
    const after = before && translated(text.slice(index + mark.length));
    if (after) return before + (mark && t(mark)) + after;
  }
  for (const { pattern, translation, names } of serverPatterns) {
    const match = pattern.exec(text);
    if (match)
      return fill(
        translation,
        match
          .slice(1)
          .map((value, index) =>
            names[index] && !OWN_NAMES.has(value) ? value : serverText(value),
          ),
      );
  }
  return undefined;
}

/** Response fields that hold such text. Names, notes and other content the user owns are not here. */
const SERVER_TEXT_FIELDS = new Set([
  'detail',
  'error',
  'last_error',
  'message',
  'progress',
  'warning',
  'warnings',
  'why',
  'label',
  'plan_label',
  'seal',
  'look_for',
  'description',
  'paste_placeholder',
]);

export function localizeResponse<T>(value: T): T {
  if (locale === 'zh') return value;
  const walk = (node: unknown, translate: boolean): unknown => {
    if (typeof node === 'string') return translate ? serverText(node) : node;
    if (Array.isArray(node)) return node.map((item) => walk(item, translate));
    if (!node || typeof node !== 'object') return node;
    return Object.fromEntries(
      Object.entries(node).map(([key, item]) => [
        key,
        // A document format plugin is the one named thing whose name is ours.
        walk(item, SERVER_TEXT_FIELDS.has(key) || (key === 'name' && 'mime_types' in node)),
      ]),
    );
  };
  return walk(value, false) as T;
}

const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

export function installCatalogs(next: Locale, messages: Catalog, server: Catalog = {}) {
  locale = next;
  catalog = messages;
  serverCatalog = server;
  serverPatterns = Object.entries(server)
    .filter(([message]) => message.includes('{0}'))
    // The most specific wording first: 「A（{0}）」 before 「{0}」-heavy ones that also match it.
    .sort(([a], [b]) => b.replace(/\{\d+\}/g, '').length - a.replace(/\{\d+\}/g, '').length)
    .map(([message, translation]) => {
      const parts = message.split(/\{\d+\}/);
      return {
        pattern: new RegExp(`^${parts.map(escaped).join('([\\s\\S]*?)')}$`),
        translation,
        // 「{0}」 holds a name someone gave (a field, a collection, a query): shown as written,
        // even when it is also a word of the interface.
        names: parts
          .slice(1)
          .map((after, index) => parts[index].endsWith('「') && after.startsWith('」')),
      };
    });
}

const CATALOGS: Record<Exclude<Locale, 'zh'>, () => Promise<{ default: Catalog }>> = {
  en: () => import('../locales/en.json'),
  ja: () => import('../locales/ja.json'),
};

/** Runs before the app is imported. Without a catalog the interface is simply Chinese. */
export async function startLocale(setting: LocaleSetting): Promise<void> {
  const next = resolveLocale(setting);
  if (next !== 'zh') {
    try {
      const [messages, server] = await Promise.all([
        CATALOGS[next](),
        fetch(`/api/locales/${next}`)
          .then((response) => (response.ok ? response.json() : {}))
          .catch(() => ({})),
      ]);
      installCatalogs(next, messages.default, server);
    } catch (error) {
      console.error('Interface language could not be loaded', error);
    }
  }
  document.documentElement.lang = languageTag();
  // The server writes exports and asks models for answers in the same language.
  document.cookie = `xuntu_locale=${locale}; path=/; max-age=31536000; samesite=lax`;
}
