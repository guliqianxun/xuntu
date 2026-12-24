import { useRef, type ReactNode } from 'react';
import type { ObjectPlace, TopicColor, TopicFrame, TopicItem } from '../app/topic-spaces';
import type { useCanvasBoard } from '../ui/useCanvasBoard';
import type { LensActions } from './LensParts';
import type { TopicContent } from './topic-canvas';

// What the cards, the frames and the lines of a topic canvas have in common.

const COLORS: TopicColor[] = ['teal', 'amber', 'rose', 'slate', 'violet'];
const COLOR_LABELS: Record<TopicColor, string> = {
  teal: '青',
  amber: '琥珀',
  rose: '玫红',
  slate: '石板灰',
  violet: '紫',
};

/** The colour a frame or a card is drawn in; none chosen, slate, and teal for a note. */
export const toneOf = (row: TopicFrame | TopicItem): TopicColor =>
  row.color ?? ('kind' in row && row.kind === 'free' ? 'teal' : 'slate');

/** What a card or a frame can ask of the page; one stable object, so cards can be memoised. */
export type Actions = {
  board: {
    disabled: boolean;
    startConnect: ReturnType<typeof useCanvasBoard>['startConnect'];
    startResize: ReturnType<typeof useCanvasBoard>['startResize'];
  };
  press: (event: { button: number }, key: string) => void;
  startMove: (
    event: Parameters<ReturnType<typeof useCanvasBoard>['startMove']>[0],
    key: string,
  ) => void;
  openPaper: (paperId: string, place?: ObjectPlace) => void;
  renderMark: (paperId: string) => ReactNode;
  /** Opens what changed at a card's source (#56), under the badge pressed. */
  showChange: (id: string, trigger: HTMLElement) => void;
  change: (update: (c: TopicContent) => TopicContent) => void;
  select: (key: string | null) => void;
  setEditing: (key: string | null) => void;
  /** A frame's 「底面 ▾」 pressed: its menu opens under the button. */
  openLensMenu: (frameId: string, trigger: HTMLElement) => void;
  /** 「寻之填框…」 pressed (#57): 寻之's drawer opens for this frame. */
  askFill: (frameId: string) => void;
  /** A line said in a frame for a moment, as a lens frame says why a card went back. */
  sayInFrame: (frameId: string, text: string) => void;
  lens: LensActions;
};

/**
 * A double press on a title in a card's or frame's title bar. Not `onDoubleClick`: the first press
 * starts a drag on the title bar, which captures the pointer, so the clicks land on the board.
 * Only the main button counts, and not while Space pans or where the canvas cannot be changed.
 */
export function useSecondPress(off: boolean, within = 400) {
  const last = useRef(-Infinity);
  return (open: () => void) =>
    (event: {
      button: number;
      currentTarget: Element;
      timeStamp: number;
      stopPropagation(): void;
      preventDefault(): void;
    }) => {
      if (off || event.button !== 0 || event.currentTarget.closest('.is-panning')) return;
      if (event.timeStamp - last.current < within) {
        last.current = -Infinity;
        event.stopPropagation(); // not a drag
        event.preventDefault(); // nor a mousedown that would take the focus off the new field
        open();
      } else {
        last.current = event.timeStamp;
      }
    };
}

/** Where an anchored popover goes where CSS anchor positioning is missing: under its trigger. */
export function syncPopover(
  pop: HTMLElement | null,
  trigger: HTMLElement,
  width: number,
  height: number,
) {
  if (!pop) return;
  const rect = trigger.getBoundingClientRect();
  const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
  const top =
    rect.bottom + 6 + height <= window.innerHeight ? rect.bottom + 6 : rect.top - height - 6;
  pop.style.setProperty('--popover-left', `${Math.round(left)}px`);
  pop.style.setProperty('--popover-top', `${Math.round(Math.max(8, top))}px`);
}

export function ColorDots({
  current,
  onPick,
}: {
  /** The colour it is drawn in now, chosen or not. */
  current: TopicColor;
  onPick: (color: TopicColor) => void;
}) {
  return (
    <div
      className="topic-card-colors"
      role="group"
      aria-label="颜色"
      onPointerDown={(event) => event.stopPropagation()}
    >
      {COLORS.map((color) => (
        <button
          key={color}
          type="button"
          className={`topic-color-dot tone-${color}`}
          aria-label={`设为${COLOR_LABELS[color]}色`}
          aria-pressed={current === color}
          onClick={(event) => {
            event.stopPropagation();
            onPick(color);
          }}
        />
      ))}
    </div>
  );
}

/** What the server would not save, and why, next to it: gone once it is put right (#80 S8). */
export function RefusedNote({ why }: { why: string }) {
  return (
    <p className="topic-refused-note" role="note">
      没存下：{why}
    </p>
  );
}
