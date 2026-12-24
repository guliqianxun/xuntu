/**
 * Leaving what is on screen without leaving the page (#80): back to the library, to a paper, to
 * another canvas, or Back. What is on screen may have changes it cannot finish saving once it is
 * left; it says which, and the app asks the reader before it goes.
 */
type Check = () => string | null;

let check: Check | null = null;

/** What is on screen says what to ask before it is left; null: nothing. Returns how to stop. */
export function askBeforeLeaving(next: Check): () => void {
  check = next;
  return () => {
    if (check === next) check = null;
  };
}

/** What to ask before leaving what is on screen; null: go. */
export const whyStay = (): string | null => check?.() ?? null;
