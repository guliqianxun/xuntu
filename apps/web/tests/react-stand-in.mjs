// A React stand-in for hook and component tests: hooks keep slots per mount, effects honour
// their deps, and a source file is loaded with its imports handed in by name.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

let active = null;
const react = {
  useState: (initial) => active.useState(initial),
  useRef: (initial) => active.useRef(initial),
  useMemo: (factory, deps) => active.useMemo(factory, deps),
  useCallback: (callback, deps) => active.useMemo(() => callback, deps),
  useEffect: (effect, deps) => active.useEffect(effect, deps),
  useLayoutEffect: (effect, deps) => active.useEffect(effect, deps, true),
  useId: () => active.useId(),
  useSyncExternalStore: (subscribe, snapshot) => active.useSyncExternalStore(subscribe, snapshot),
  // Memoising changes when a component draws, not what: here it draws every time.
  memo: (component) => component,
};
const jsx = (type, props, key) => ({ type, props, key });
const changed = (before, after) =>
  !before || !after || after.some((value, index) => !Object.is(value, before[index]));

export function mount(component, props) {
  const slots = [];
  const effects = new Set();
  const late = [];
  let queued = [];
  let layoutQueued = [];
  let cursor = 0;
  let mounted = true;
  /** A state changed since the last render (React draws again only then). */
  let stale = false;
  const hooks = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [
        slots[index],
        (value) => {
          if (!mounted) return void late.push(index);
          const next = typeof value === 'function' ? value(slots[index]) : value;
          // The same state again: React does not draw again (and a controlled input shows what
          // it showed before), so neither does this.
          if (Object.is(next, slots[index])) return;
          slots[index] = next;
          stale = true;
        },
      ];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
    useMemo(factory, deps) {
      const index = cursor++;
      if (!slots[index] || changed(slots[index].deps, deps)) {
        slots[index] = { deps, value: factory() };
      }
      return slots[index].value;
    },
    /** Subscribes after the render and unsubscribes on unmount, as React does; no re-render. */
    useSyncExternalStore(subscribe, snapshot) {
      hooks.useEffect(() => subscribe(() => {}), [subscribe]);
      return snapshot();
    },
    useId() {
      const index = cursor++;
      if (!(index in slots)) slots[index] = `:r${index}:`;
      return slots[index];
    },
    /** `layout`: run before every passive effect of the same render, as React commits them. */
    useEffect(effect, deps, layout = false) {
      const index = cursor++;
      const before = slots[index];
      if (before && !changed(before.deps, deps)) return;
      effects.add(index);
      slots[index] = { deps, cleanup: before?.cleanup };
      (layout ? layoutQueued : queued).push(() => {
        slots[index].cleanup?.();
        slots[index].cleanup = effect();
      });
    },
  };
  return {
    props,
    /** State set after unmount, by slot. */
    late,
    render() {
      stale = false;
      active = hooks;
      cursor = 0;
      const output = component(this.props);
      active = null;
      const run = [...layoutQueued, ...queued];
      layoutQueued = [];
      queued = [];
      for (const effect of run) effect();
      this.last = output;
      return output;
    },
    /** Draws again only if a state changed, as React would; else what was drawn last. */
    refresh() {
      if (stale) this.last = this.render();
      return this.last;
    },
    unmount() {
      mounted = false;
      for (const index of effects) slots[index].cleanup?.();
    },
  };
}

export function load(file, deps, globals = {}) {
  const url = new URL(file, import.meta.url);
  const { outputText } = ts.transpileModule(readFileSync(url, 'utf8'), {
    fileName: url.pathname,
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  });
  const module = { exports: {} };
  const context = {
    module,
    exports: module.exports,
    console,
    window: globalThis.window,
    URLSearchParams,
    require: (name) => {
      if (name === 'react') return react;
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
      if (name in deps) return deps[name];
      throw new Error(`Unexpected dependency ${name} in ${file}`);
    },
  };
  // Descriptors, not values: a getter (storage the browser refuses) runs only when read.
  runInNewContext(
    outputText,
    Object.defineProperties(context, Object.getOwnPropertyDescriptors(globals)),
  );
  return module.exports;
}

export function elements(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(elements);
  return [node, ...elements(node.props?.children)];
}
/** `elements`, with function components that use no hooks drawn in place. */
export function drawn(node) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(drawn);
  if (typeof node.type === 'function') return drawn(node.type(node.props));
  return [node, ...drawn(node.props?.children)];
}
export const settle = () => new Promise((resolve) => setImmediate(resolve));
/** Requests answered by hand, in any order. */
export function requests() {
  const pending = [];
  const ask = (...args) =>
    new Promise((resolve, reject) => pending.push({ args, resolve, reject }));
  return { pending, ask };
}
export const plain = (value) => JSON.parse(JSON.stringify(value));
