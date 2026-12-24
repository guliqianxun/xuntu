import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from 'react';
import type { ReadingPlace } from './reading-place';
import type { ReadingPosition } from './reading-progress';
import { blockAtTop } from './web-article-state';

export type FlowTopPlace = {
  block: string;
  offset: number;
  fraction: number;
  atBottom: boolean;
};

/**
 * A flowing document's side of keeping its place (the PDF's is ContinuousPdfPages): where the top
 * of the pane is, opening at the kept place, live re-anchoring across font-size / typography /
 * viewport-width reflows (#73 Phase 3), saying where reading is after each scroll and zoom, and
 * going to a place the way back names.
 */
export function useFlowPlace({
  pane,
  blocks,
  ids,
  zoom,
  layoutKey = '',
  navigation,
  onReadingPosition,
  onTopPlaceChange,
  beginReading,
  showBlock,
}: {
  pane: RefObject<HTMLElement | null>;
  blocks: RefObject<Map<string, HTMLElement>>;
  /** The blocks in reading order; empty until the document is on screen. */
  ids: readonly string[];
  /** A new zoom is a new place to keep, while keeping the current block pinned on screen. */
  zoom: number;
  /** Flow typography key (lineHeight:pageWidth): reflows text and re-anchors without changing zoom. */
  layoutKey?: string;
  /** Where to be: the kept place on opening, or the library's when it is later and comes first. */
  navigation: { block: string; fraction: number; request: number };
  onReadingPosition: (position: ReadingPosition) => void;
  /** Optional rAF-throttled top-block observer for section counter & whole-book progress %. */
  onTopPlaceChange?: (place: FlowTopPlace | null) => void;
  /** The reader moved on their own: a place the library sends late must not undo it. */
  beginReading: () => void;
  /** A jump to a block without a place in it, shown as the reader shows it. */
  showBlock: (block: string) => void;
}) {
  const onTopPlaceChangeRef = useRef(onTopPlaceChange);
  onTopPlaceChangeRef.current = onTopPlaceChange;

  const anchorRef = useRef<{ block: string; fraction: number } | null>(null);
  const cancelTransitionRef = useRef<(() => void) | null>(null);
  const pinnedCvRef = useRef<{ el: HTMLElement; prev: string } | null>(null);

  const releasePinnedCv = useCallback((except?: HTMLElement) => {
    const cur = pinnedCvRef.current;
    if (!cur || cur.el === except) return;
    cur.el.style.contentVisibility = cur.prev;
    pinnedCvRef.current = null;
  }, []);

  const placeAtTop = useCallback(
    () =>
      blockAtTop(
        ids,
        (id) => blocks.current.get(id)?.getBoundingClientRect(),
        pane.current?.getBoundingClientRect().top ?? 0,
      ),
    [ids, blocks, pane],
  );

  /** Puts the top of the pane `offset(height of the block)` px into it; false when it is not here. */
  const scrollTo = useCallback(
    (block: string, offset: (height: number) => number) => {
      const scroll = pane.current;
      const el = blocks.current.get(block);
      if (!scroll || !el) return false;
      const style = (el as HTMLElement & { style?: CSSStyleDeclaration }).style;
      const hasCv = Boolean(
        style &&
        'contentVisibility' in style &&
        (!el.classList || el.classList.contains('is-deferred-block')),
      );
      if (hasCv) {
        releasePinnedCv(el);
        if (!pinnedCvRef.current) {
          pinnedCvRef.current = { el, prev: style.contentVisibility };
          style.contentVisibility = 'visible';
        }
      } else {
        releasePinnedCv();
      }
      const box = el.getBoundingClientRect();
      if (!box) {
        if (hasCv) releasePinnedCv();
        return false;
      }
      const paneTop = scroll.getBoundingClientRect().top;
      scroll.scrollTop += box.top - paneTop + offset(box.height);
      if (hasCv) {
        // Now that `scrollTop` is at the destination (while `el` stays `content-visibility: visible`
        // so ResizeObserver / post-layout jumps never re-lock the active top paragraph before paint),
        // re-measure once so newly-activated margin blocks above `el` are accounted for to the pixel.
        const settled = el.getBoundingClientRect();
        if (settled) {
          const delta = settled.top - scroll.getBoundingClientRect().top + offset(settled.height);
          if (Math.abs(delta) >= 1) scroll.scrollTop += delta;
        }
      }
      return true;
    },
    [blocks, pane, releasePinnedCv],
  );

  /** That share of the way into the block. The start of the first block is the top, title and all. */
  const showPlace = useCallback(
    (block: string, fraction: number) => {
      if (block === ids[0] && fraction === 0 && pane.current) {
        releasePinnedCv();
        pane.current.scrollTop = 0;
        return true;
      }
      return scrollTo(block, (height) => fraction * height);
    },
    [ids, pane, releasePinnedCv, scrollTo],
  );

  const armTransitionReanchor = useCallback(
    (scroll: HTMLElement, block: string, fraction: number) => {
      cancelTransitionRef.current?.();
      const eased = (event: TransitionEvent) => {
        if (event.propertyName !== 'font-size') return;
        const blockEl = blocks.current.get(block);
        if (
          event.target &&
          typeof Node !== 'undefined' &&
          event.target instanceof Node &&
          (!blockEl || !event.target.contains(blockEl))
        ) {
          return;
        }
        cleanup();
        anchorRef.current = { block, fraction };
        showPlace(block, fraction);
      };
      const onUserInput = () => cleanup();
      const cleanup = () => {
        scroll.removeEventListener('transitionend', eased);
        scroll.removeEventListener('wheel', onUserInput);
        scroll.removeEventListener('touchstart', onUserInput);
        scroll.removeEventListener('pointerdown', onUserInput);
        if (cancelTransitionRef.current === cleanup) cancelTransitionRef.current = null;
      };
      cancelTransitionRef.current = cleanup;
      scroll.addEventListener('transitionend', eased);
      scroll.addEventListener('wheel', onUserInput, { passive: true });
      scroll.addEventListener('touchstart', onUserInput, { passive: true });
      scroll.addEventListener('pointerdown', onUserInput, { passive: true });
      return cleanup;
    },
    [blocks, showPlace],
  );

  // The layout state the text was last measured at.
  const laidOutAt = useRef({ zoom, layoutKey });
  const restored = useRef(-1);

  useLayoutEffect(() => {
    const prevLayout = laidOutAt.current;
    laidOutAt.current = { zoom, layoutKey };
    const layoutChanged = prevLayout.zoom !== zoom || prevLayout.layoutKey !== layoutKey;
    const scroll = pane.current;
    if (!ids.length || !scroll) return;
    if (restored.current !== navigation.request) {
      restored.current = navigation.request;
      cancelTransitionRef.current?.();
      const { block, fraction } = navigation;
      if (!block) return;
      if (blocks.current.has(block)) anchorRef.current = { block, fraction };
      showPlace(block, fraction);
      if (!layoutChanged) return;
      return armTransitionReanchor(scroll, block, fraction);
    }
    // Live re-anchoring (#73 Phase 3): changing font-size zoom, line-height or page-width keeps
    // the reader on the exact paragraph & fraction instead of drifting chapters away.
    if (layoutChanged) {
      cancelTransitionRef.current?.();
      const target = anchorRef.current;
      if (target) showPlace(target.block, target.fraction);
    }
  }, [ids, navigation, showPlace, zoom, layoutKey, pane, blocks, armTransitionReanchor]);

  // Live re-anchoring on viewport / split-pane width resize (e.g. rotating screen or toggling sidebar).
  // Never calls `beginReading()`, so unprompted window resizes never write a fresh timestamp.
  useEffect(() => {
    const scroll = pane.current;
    if (!scroll || !ids.length || typeof ResizeObserver === 'undefined') return;
    let lastWidth = scroll.clientWidth;
    const observer = new ResizeObserver(() => {
      const nextWidth = scroll.clientWidth;
      if (!nextWidth || nextWidth === lastWidth) return;
      lastWidth = nextWidth;
      const target = anchorRef.current;
      if (target) showPlace(target.block, target.fraction);
    });
    observer.observe(scroll);
    return () => observer.disconnect();
  }, [pane, ids, showPlace]);

  // What is read is kept: the block at the top of the pane, after scrolling and after layout changes.
  useEffect(() => {
    const scroll = pane.current;
    if (!scroll) return;
    let frame = 0;
    const sample = () => {
      frame = 0;
      const at = placeAtTop();
      const atBottom =
        scroll.scrollTop > 0 &&
        scroll.scrollHeight > scroll.clientHeight &&
        scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 2;
      onTopPlaceChangeRef.current?.(at ? { ...at, atBottom } : null);
      if (!at) return;
      anchorRef.current = { block: at.block, fraction: at.fraction };
      onReadingPosition({
        anchor: { index: 0, fraction: at.fraction },
        block: at.block,
        navigationRequest: navigation.request,
      });
    };
    const onScroll = () => {
      frame ||= requestAnimationFrame(sample);
    };
    sample();
    scroll.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      scroll.removeEventListener('scroll', onScroll);
      cancelAnimationFrame(frame);
    };
  }, [pane, placeAtTop, onReadingPosition, navigation.request, zoom, layoutKey]);

  useEffect(
    () => () => {
      cancelTransitionRef.current?.();
      releasePinnedCv();
    },
    [releasePinnedCv],
  );

  /** For useReadingPlace: whether the place is a block here, and if so, go there. */
  function go(place: ReadingPlace): boolean {
    if (!('block' in place) || !pane.current || !blocks.current.has(place.block)) return false;
    cancelTransitionRef.current?.();
    beginReading();
    const { block, offset } = place;
    if (offset === undefined) {
      showBlock(block);
      anchorRef.current = { block, fraction: 0 };
    } else {
      scrollTo(block, () => offset);
      const at = placeAtTop();
      if (at) anchorRef.current = { block: at.block, fraction: at.fraction };
    }
    return true;
  }

  return { placeAtTop, go };
}
