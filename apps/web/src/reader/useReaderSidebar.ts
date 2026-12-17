import { useEffect, useState } from 'react';
import type { ReadingTab } from '../guide/reading-guide';
import { readReaderSidebar, saveReaderSidebar } from './reader-split';

/** Below 900px the sidebar covers the page instead of sitting beside it. */
const besidePage = () => window.innerWidth > 900;

/**
 * Whether the sidebar is open and which tab it shows, kept across documents: the layout is the
 * reader's to set, so a new document opens the way the last one was left.
 */
export function useReaderSidebar() {
  const [stored] = useState(() => readReaderSidebar());
  // A covering sidebar always starts closed, so a document opens on its own text.
  const [notesOpen, setNotesOpen] = useState(() => besidePage() && stored.open);
  const [readingTab, setReadingTab] = useState<ReadingTab>(stored.tab);
  useEffect(() => {
    // A covering sidebar closes itself to show the text it jumped to; that is not a preference.
    saveReaderSidebar({ open: besidePage() ? notesOpen : stored.open, tab: readingTab });
  }, [notesOpen, readingTab, stored.open]);
  return { notesOpen, setNotesOpen, readingTab, setReadingTab };
}
