import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createProgressWriter,
  loadLibraryProgress,
  progressAtPosition,
  readReadingProgress,
  samePlace,
  saveBrowserProgress,
  saveLibraryProgress,
  type ReadingIdentity,
  type ReadingPosition,
  type ReadingProgress,
} from './reading-progress';

/** How long a browser that has no place of its own waits for the library's before showing page 1. */
const LIBRARY_WAIT_MS = 1000;

/**
 * Where a document is read, kept and handed back. A PDF moves to `navigation`'s page; a flowing
 * document (`identity.blocks`) moves to its `block`, and reports where it is with that block.
 */
// Each reader mounts a separate instance for each document identity, including these timers/refs.
export function useReadingProgress(identity: ReadingIdentity, active: boolean) {
  const [opened] = useState(identity);
  const [initial] = useState(() => readReadingProgress(identity));
  const [unavailable, setUnavailable] = useState(initial.unavailable);
  const [writers] = useState(() => [
    createProgressWriter(
      identity,
      (value) => {
        try {
          saveBrowserProgress(identity, value);
        } catch {
          setUnavailable(true);
        }
      },
      200,
    ),
    createProgressWriter(identity, (value) => saveLibraryProgress(identity, value), 2000),
  ]);
  const [zoom, showZoom] = useState(initial.progress?.zoom ?? 1);
  const [page, setPage] = useState((initial.progress?.page_index ?? 0) + 1);
  const [navigation, setNavigation] = useState({
    page,
    fraction: initial.progress?.fraction ?? 0,
    block: initial.progress?.block_id ?? '',
    request: 0,
  });
  // False only while the first place to show is still being asked for.
  const [placed, setPlaced] = useState(initial.progress !== null);
  // Until the reader does something, the library's place may still move the page.
  const reading = useRef(false);
  // The last place known to have been read. Coming to rest on a saved place, or laying the page out
  // again hours later, is not reading it: a new time on it would beat what was read elsewhere since.
  const known = useRef<ReadingProgress | null>(null);
  // Where the page is now: the target of a jump until the page reports where it came to rest.
  const here = useRef({ page, fraction: navigation.fraction });
  const current = useRef({ active, zoom, navigationRequest: navigation.request });
  current.current = { active, zoom, navigationRequest: navigation.request };
  const moveTo = useCallback((next: number, fraction: number, block = '') => {
    const request = ++current.current.navigationRequest;
    here.current = { page: next, fraction };
    setPage(next);
    setNavigation({ page: next, fraction, block, request });
    setPlaced(true);
  }, []);
  /** The reader moved on their own (a jump the reader makes itself): the library's place is late. */
  const beginReading = useCallback(() => {
    reading.current = true;
  }, []);
  const navigate = useCallback(
    (target: number, fraction = 0) => {
      reading.current = true;
      moveTo(Math.max(1, Math.min(identity.pageCount, target)), fraction);
    },
    [identity.pageCount, moveTo],
  );
  const setZoom = useCallback((next: number) => {
    reading.current = true;
    showZoom(next);
  }, []);
  const onReadingPosition = useCallback(
    (position: ReadingPosition) => {
      const value = progressAtPosition(identity, position, current.current);
      if (!value) return;
      here.current = { page: value.page_index + 1, fraction: value.fraction };
      // A flowing document is laid out again on its own (images, fonts, widths): until the reader
      // does something, the place it came to rest at stays the one a move is measured from. A PDF
      // keeps its layout, so a move there is reading.
      if (identity.blocks && !reading.current) {
        known.current ??= value;
        return;
      }
      const moved = known.current ? !samePlace(known.current, value) : reading.current;
      if (moved || !known.current) known.current = value;
      if (!moved) return;
      reading.current = true;
      writers.forEach((writer) => writer.record(value));
    },
    [identity, writers],
  );
  useEffect(() => {
    const local = initial.progress;
    let open = true;
    const wait = setTimeout(() => setPlaced(true), LIBRARY_WAIT_MS);
    loadLibraryProgress(opened)
      .then((stored) => {
        if (local && !(stored && stored.updated_at >= local.updated_at))
          return saveLibraryProgress(opened, local);
        if (!open || !stored || reading.current) return;
        if (!local || !samePlace(local, stored)) {
          known.current = null;
          showZoom(stored.zoom);
          moveTo(stored.page_index + 1, stored.fraction, stored.block_id);
        }
        saveBrowserProgress(opened, stored);
      })
      // Without the library, or without room in this browser, reading goes on from what is here.
      .catch(() => undefined)
      .finally(() => {
        clearTimeout(wait);
        if (open) setPlaced(true);
      });
    return () => {
      open = false;
      clearTimeout(wait);
    };
  }, [initial, moveTo, opened]);
  useEffect(() => {
    const flush = () => writers.forEach((writer) => writer.flush());
    // Input counts once there is something to read: the PDF's pages, or the article.
    const onInput = (event: Event) => {
      const pane =
        event.target instanceof Element &&
        event.target.closest('.paper-reader-canvas, .web-reader-scroll');
      if (pane && pane.querySelector('.continuous-pdf-pages, .web-article-canvas'))
        reading.current = true;
    };
    const inputs = ['wheel', 'touchmove', 'pointerdown', 'keydown'] as const;
    for (const type of inputs)
      window.addEventListener(type, onInput, { capture: true, passive: true });
    window.addEventListener('pagehide', flush);
    window.addEventListener('visibilitychange', flush);
    return () => {
      for (const type of inputs) window.removeEventListener(type, onInput, { capture: true });
      window.removeEventListener('pagehide', flush);
      window.removeEventListener('visibilitychange', flush);
      flush();
    };
  }, [writers]);
  return {
    page,
    setPage,
    navigation,
    navigate,
    here,
    zoom,
    setZoom,
    placed,
    onReadingPosition,
    beginReading,
    progressNotice: unavailable ? '本次阅读位置无法保存在此浏览器' : '',
  };
}
