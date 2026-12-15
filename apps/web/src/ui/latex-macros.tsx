import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { api } from '../app/api';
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
  children,
}: {
  paperId: string | null;
  children: ReactNode;
}) {
  const [loaded, setLoaded] = useState<{ paperId: string | null; macros: Record<string, string> }>({
    paperId: null,
    macros: KATEX_MACROS,
  });
  useEffect(() => {
    let latest = 0;
    const load = () => {
      const request = ++latest;
      api<{ macros: Record<string, string> }>(
        `/latex-macros/effective?paper_id=${encodeURIComponent(paperId ?? '')}`,
      )
        .then((res) => {
          if (request === latest)
            setLoaded({ paperId, macros: { ...KATEX_MACROS, ...res.macros } });
        })
        .catch((failure: unknown) => console.warn('公式宏库加载失败，使用内置宏', failure));
    };
    load();
    window.addEventListener(LATEX_MACROS_CHANGED, load);
    return () => {
      latest = -1; // drop responses that arrive after this paper is closed
      window.removeEventListener(LATEX_MACROS_CHANGED, load);
    };
  }, [paperId]);
  // Another paper's macros never apply here, even while this paper's are loading.
  const macros = loaded.paperId === paperId ? loaded.macros : KATEX_MACROS;
  return <LatexMacrosContext.Provider value={macros}>{children}</LatexMacrosContext.Provider>;
}
