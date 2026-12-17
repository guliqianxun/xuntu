import { useEffect, useRef, useState, type RefObject } from 'react';
import {
  attachReader,
  paperInUrl,
  placeEntry,
  rewritePlaceEntry,
  settleHere,
  type ReadingPlace,
} from './reading-place';

/** Short enough for the page number after it to stay on the button. */
const shortTitle = (title: string) => (title.length > 24 ? `${title.slice(0, 23).trim()}…` : title);

function backLabel(paperId: string): string | null {
  const { back } = placeEntry();
  if (!back) return null;
  return back.paperId === paperId ? back.where : `《${shortTitle(back.title)}》${back.where}`;
}

/**
 * Connects one reader to the way back: it says where the reader is, goes where a history entry
 * says, and notices when something is done on the page. Returns what 「回到…」 should name.
 */
export function useReadingPlace({
  paperId,
  title,
  pane,
  ready = true,
  resumes = false,
  here,
  go,
  where,
}: {
  paperId: string;
  title: string;
  pane: RefObject<HTMLElement | null>;
  /** False while there is no text on screen to go to. */
  ready?: boolean;
  /** The reader opens where it was last read, so an old jump must not move it. */
  resumes?: boolean;
  here: () => ReadingPlace | null;
  /** Returns whether the place is one this reader can show. */
  go: (place: ReadingPlace) => boolean;
  where: (place: ReadingPlace) => string;
}): string | null {
  const [backTo, setBackTo] = useState(() => backLabel(paperId));
  const live = useRef({ title, here, go, where });
  live.current = { title, here, go, where };
  useEffect(() => {
    if (!ready) return;
    const arrive = (opening = false) => {
      const { next, at, back } = placeEntry();
      setBackTo(backLabel(paperId));
      const place = next ?? (opening && resumes ? undefined : at);
      if (place && live.current.go(place)) rewritePlaceEntry({ at: place, back });
    };
    const detach = attachReader({
      paperId,
      here: () => live.current.here(),
      title: () => live.current.title,
      where: (place) => live.current.where(place),
      arrive: () => arrive(),
    });
    const onPop = () => {
      if (paperInUrl() === paperId) arrive();
    };
    const onTouch = (event: Event) => {
      if (event.target instanceof Node && pane.current?.contains(event.target)) settleHere();
    };
    const touches = ['wheel', 'touchmove', 'pointerdown', 'keydown'] as const;
    window.addEventListener('popstate', onPop);
    for (const type of touches)
      window.addEventListener(type, onTouch, { capture: true, passive: true });
    arrive(true);
    return () => {
      detach();
      window.removeEventListener('popstate', onPop);
      for (const type of touches) window.removeEventListener(type, onTouch, { capture: true });
    };
  }, [paperId, pane, ready, resumes]);
  return backTo;
}
