import { useState, useSyncExternalStore } from 'react';
import { track } from '../app/usage';
import type { ReadingPlace } from './reading-place';
import {
  glossComment,
  glossInSidebar,
  placeOfHit,
  startGloss,
  startLookup,
  type Gloss,
  type HereLookup,
  type ShowHit,
} from './selection-gloss';

export type GlossSelectionInput<Anchor> = {
  quote: string;
  context: string;
  anchor: Anchor;
};

function subscribeViewportWidth(onChange: () => void) {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => {};
  }
  window.addEventListener('resize', onChange);
  return () => window.removeEventListener('resize', onChange);
}

function getViewportWidthSnapshot() {
  return typeof window !== 'undefined' && typeof window.innerWidth === 'number'
    ? window.innerWidth
    : 1280;
}

/**
 * Shared selection -> 译 / 查 / 留 state machine for both PDF and flowing readers (#73 Phase 2).
 * Keeps the anchor captured when asked so 「留」 and term lookup continue working even after the
 * live DOM range is cleared, while any newly selected passage replaces an older result at once.
 */
export function useSelectionGloss<Anchor>({
  paperId,
  selection,
  notesOpen,
  readingTab,
  keepDisabled,
  keepEvent,
  jumpEvent,
  here,
  fetcher,
  onKeep,
  onJumpHere,
  onOpenPaper,
}: {
  paperId: string;
  selection: GlossSelectionInput<Anchor> | null;
  notesOpen: boolean;
  readingTab: string;
  keepDisabled: boolean;
  keepEvent: string;
  jumpEvent: string;
  here?: HereLookup;
  fetcher?: (input: string, init?: RequestInit) => Promise<Response>;
  onKeep: (anchor: Anchor, comment: string, quote: string) => void;
  /** Returns false when a hit belongs to the paper's companion surface rather than this viewport. */
  onJumpHere: (hit: { page: number | null; block_id: string | null }) => boolean | void;
  onOpenPaper?: (paperId: string, place?: ReadingPlace) => void;
}) {
  const [rawGloss, setGloss] = useState<Gloss<Anchor> | null>(null);
  const [ownerPaperId, setOwnerPaperId] = useState(paperId);

  if (ownerPaperId !== paperId) {
    setOwnerPaperId(paperId);
    if (rawGloss !== null) setGloss(null);
  }
  const staleSelection =
    selection !== null &&
    rawGloss !== null &&
    (rawGloss.quote !== selection.quote || !Object.is(rawGloss.anchor, selection.anchor));
  if (staleSelection) {
    setGloss(null);
  }
  const gloss = ownerPaperId !== paperId || staleSelection ? null : rawGloss;

  const viewportWidth = useSyncExternalStore(
    subscribeViewportWidth,
    getViewportWidthSnapshot,
    () => 1280,
  );
  const inSidebar = glossInSidebar(viewportWidth, notesOpen, readingTab);
  const canKeep = gloss?.translation?.status === 'done' && !keepDisabled;

  function translate() {
    if (!selection) return;
    void startGloss(
      {
        paperId,
        quote: selection.quote,
        context: selection.context,
        anchor: selection.anchor,
      },
      setGloss,
      fetcher,
    );
  }

  function lookup(term?: string) {
    const quote = gloss && term ? gloss.quote : (selection?.quote ?? null);
    const anchor = gloss && term ? gloss.anchor : selection?.anchor;
    if (quote === null || anchor === undefined) return;
    void startLookup({ paperId, quote, anchor, term, here }, setGloss, fetcher);
  }

  function keep() {
    const translation = gloss?.translation;
    if (!gloss || translation?.status !== 'done' || keepDisabled) return;
    const { anchor, quote } = gloss;
    const comment = glossComment(quote, translation.result);
    setGloss(null);
    track(keepEvent);
    onKeep(anchor, comment, quote);
  }

  const jumpToHit: ShowHit = (hit, inPaper = paperId) => {
    if (inPaper === paperId && onJumpHere(hit) !== false) {
      track(jumpEvent);
      return;
    }
    track('reader.gloss.open');
    onOpenPaper?.(inPaper, placeOfHit(hit));
  };

  return {
    gloss,
    setGloss,
    dismiss: () => setGloss(null),
    translate,
    lookup,
    keep,
    canKeep,
    inSidebar,
    jumpToHit,
  };
}
