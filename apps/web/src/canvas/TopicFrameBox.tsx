import { memo, useState } from 'react';
import type { TopicFrame } from '../app/topic-spaces';
import { CanvasResizeHandle } from '../ui/CanvasEdgeLayer';
import { deleteFrame, frameKey, updateFrame } from './topic-canvas';
import { FrameTitleField } from './TopicFields';
import { type Actions, ColorDots, RefusedNote, toneOf, useSecondPress } from './TopicParts';

export const FrameBox = memo(function FrameBox({
  frame,
  bound,
  menuOpen,
  selected,
  flashed,
  refused,
  readOnly,
  fill,
  note,
  actions,
}: {
  frame: TopicFrame;
  /** A line said in this frame for a moment; a lens frame says it in its overlay instead. */
  note: string | null;
  /** Whether 「寻之填框…」 can be pressed, and what it says when hovered (#57). */
  fill: { disabled: boolean; title: string };
  /** Bound to axes (#55): its cards are drawn by their values. */
  bound: boolean;
  menuOpen: boolean;
  selected: boolean;
  flashed: boolean;
  /** Why the server would not save it, if it would not. */
  refused?: string;
  readOnly: boolean;
  actions: Actions;
}) {
  const key = frameKey(frame.id);
  const [renaming, setRenaming] = useState(false);
  const secondPress = useSecondPress(readOnly);
  // Only its title bar is a card to the board (it moves and selects the frame, and its buttons
  // are not a press on the board); the empty inside pans, takes a double click and a dropped
  // line like the empty board does.
  return (
    <section
      data-frame-id={frame.id}
      className={`topic-frame tone-${toneOf(frame)}${bound ? ' is-lens' : ''}${selected ? ' is-selected' : ''}${flashed ? ' is-flashed' : ''}${refused ? ' is-refused' : ''}`}
      style={{ left: frame.x, top: frame.y, width: frame.width, height: frame.height }}
      aria-label={frame.title || '框'}
    >
      <header
        className="topic-frame-head"
        data-canvas-handle
        data-canvas-node-id={key}
        onPointerDown={(event) => actions.startMove(event, key)}
      >
        {renaming ? (
          <FrameTitleField
            value={frame.title}
            onCommit={(title) => actions.change((c) => updateFrame(c, frame.id, { title }))}
            onClose={() => setRenaming(false)}
          />
        ) : (
          <span
            className="topic-frame-title"
            onPointerDown={secondPress(() => setRenaming(true))}
            title={readOnly ? undefined : '双击改标题'}
          >
            {frame.title || '未命名的框'}
          </span>
        )}
        {readOnly ? (
          bound && <span className="topic-lens-pill is-static">底面：坐标轴</span>
        ) : (
          <button
            type="button"
            className={`topic-lens-pill${bound ? ' is-bound' : ''}`}
            aria-haspopup="dialog"
            aria-expanded={menuOpen}
            title="选这个框的底面：自由摆放，或按时间、数字、分栏落位"
            onPointerDown={(event) => event.stopPropagation()}
            onClick={(event) => actions.openLensMenu(frame.id, event.currentTarget)}
          >
            {bound ? '底面：坐标轴 ▾' : '底面：自由 ▾'}
          </button>
        )}
        {!readOnly && (
          <button
            type="button"
            className="topic-fill-btn"
            aria-disabled={fill.disabled || undefined}
            title={fill.title}
            aria-label={`寻之填框：${fill.title}`}
            onPointerDown={(event) => event.stopPropagation()}
            onClick={() =>
              fill.disabled ? actions.sayInFrame(frame.id, fill.title) : actions.askFill(frame.id)
            }
          >
            寻之填框…
          </button>
        )}
        {!readOnly && (
          <button
            type="button"
            className="topic-mini-btn"
            aria-label={`删除框 ${frame.title}`}
            title="删除框（里面的卡留在原处）"
            onClick={() => actions.change((c) => deleteFrame(c, frame.id))}
          >
            ×
          </button>
        )}
      </header>
      {selected && !readOnly && (
        <ColorDots
          current={toneOf(frame)}
          onPick={(color) => actions.change((c) => updateFrame(c, frame.id, { color }))}
        />
      )}
      {refused && <RefusedNote why={refused} />}
      {note && (
        <p className="topic-lens-note" role="status" style={{ left: 8, right: 8, top: 38 }}>
          {note}
        </p>
      )}
      <CanvasResizeHandle
        board={actions.board}
        cardId={key}
        size={{ width: frame.width, height: frame.height }}
      />
    </section>
  );
});
