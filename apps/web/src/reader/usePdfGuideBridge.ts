import { useState } from 'react';
import type { ReadingSource, ReadingTab } from '../guide/reading-guide';
import type { NativeAnnotation } from './paper-reader-state';

/**
 * What the PDF pane hands to the reading guide. A passage is kept once, as a highlight or a framed
 * area on the page, and the guide works from those: nothing is sent that is not already kept.
 */
export function usePdfGuideBridge({
  setReadingTab,
  setNotesOpen,
}: {
  setReadingTab: (tab: ReadingTab) => void;
  setNotesOpen: (open: boolean) => void;
}) {
  const [incomingAnnotationClaim, setIncomingAnnotationClaim] = useState<{
    id: string;
    annotations: NativeAnnotation[];
  } | null>(null);
  const [incomingSource, setIncomingSource] = useState<{
    id: string;
    source: ReadingSource;
  } | null>(null);

  function sendSourceToGuide(source: ReadingSource, tab: 'framework' | 'relations' = 'framework') {
    setIncomingSource({ id: crypto.randomUUID(), source });
    setNotesOpen(true);
    setReadingTab(tab);
  }

  function claimFromAnnotations(annotations: NativeAnnotation[]) {
    setIncomingAnnotationClaim({
      id: crypto.randomUUID(),
      annotations: structuredClone(annotations),
    });
    setNotesOpen(true);
    setReadingTab('details');
  }

  return { incomingAnnotationClaim, incomingSource, sendSourceToGuide, claimFromAnnotations };
}
