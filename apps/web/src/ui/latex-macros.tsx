import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { createLatestGate } from './async-latest';
import { KATEX_MACROS } from './latex-validate';

/** Fired after the personal macro library changes, so open formulas render again. */
export const LATEX_MACROS_CHANGED = 'xuntu:latex-macros-changed';

const LatexMacrosContext = createContext<Record<string, string>>(KATEX_MACROS);

/** The macros formulas render with: built-in, then the user's global, then the paper's own. */
export function useLatexMacros(): Record<string, string> {
  return useContext(LatexMacrosContext);
}

export function LatexMacrosProvider({
  paperId,
  load,
  children,
}: {
  paperId: string | null;
  /** The user's and the paper's own macros. Handed in, so this primitive knows no API. */
  load: (paperId: string | null) => Promise<Record<string, string>>;
  children: ReactNode;
}) {
  const [loaded, setLoaded] = useState<{ paperId: string | null; macros: Record<string, string> }>({
    paperId: null,
    macros: KATEX_MACROS,
  });
  useEffect(() => {
    const gate = createLatestGate(); // closed with this paper: its answers are dropped
    const reload = () => {
      const current = gate.take();
      load(paperId)
        .then((macros) => {
          if (current()) setLoaded({ paperId, macros: { ...KATEX_MACROS, ...macros } });
        })
        .catch((failure: unknown) => console.warn('公式宏库加载失败，使用内置宏', failure));
    };
    reload();
    window.addEventListener(LATEX_MACROS_CHANGED, reload);
    return () => {
      gate.close();
      window.removeEventListener(LATEX_MACROS_CHANGED, reload);
    };
  }, [paperId, load]);
  // Another paper's macros never apply here, even while this paper's are loading.
  const macros = loaded.paperId === paperId ? loaded.macros : KATEX_MACROS;
  return <LatexMacrosContext.Provider value={macros}>{children}</LatexMacrosContext.Provider>;
}
