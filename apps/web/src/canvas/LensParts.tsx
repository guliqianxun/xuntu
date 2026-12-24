/**
 * What a lens frame (#55) draws besides its cards: the axes, its own lanes, the tray of cards with
 * no value, the lines from a pushed-aside card to where its values put it, and a word when a drag
 * could not change a value. And the one menu every frame's 「底面 ▾」 opens.
 */
import { useState, type CSSProperties, type KeyboardEvent } from 'react';
import type { CanvasBox } from '../ui/canvas-geometry';
import {
  CHIP,
  fieldLabel,
  lanesOfBinding,
  lensOf,
  type AxisField,
  type AxisLayout,
  type AxisSpec,
  type FrameLayout,
} from './lens';
import type { TopicFrame } from '../app/topic-spaces';
import { useDraft } from './TopicFields';

export type LensActions = {
  toggleTray: (frameId: string) => void;
  scrollTray: (frameId: string, rows: number) => void;
  addLane: (frameId: string, label: string) => void;
  removeLane: (frameId: string, laneId: string) => void;
};

const yearText = (value: number) => (value < 0 ? `公元前 ${-value}` : String(value));
const numberText = (value: number) => String(Number(value.toPrecision(6)));

function tickText(axis: AxisLayout, value: number) {
  return axis.kind === 'continuous' && axis.time ? yearText(value) : numberText(value);
}

/** The axis drawn along a side of the plot: its ticks or its lanes, and the grid across the plot. */
function AxisMarks({
  axis,
  plot,
  frame,
  readOnly,
  ownLanes,
  actions,
}: {
  axis: AxisLayout;
  plot: CanvasBox;
  frame: TopicFrame;
  readOnly: boolean;
  ownLanes: boolean;
  actions: LensActions;
}) {
  const [adding, setAdding] = useState(false);
  const horizontal = axis.dir === 'x';
  const labelStyle = (at: number, size: number): CSSProperties =>
    horizontal
      ? { left: at - size / 2, top: plot.y + plot.height + 2, width: size }
      : { left: plot.x - 100, top: at - size / 2, width: 96, height: size };
  const marks =
    axis.kind === 'continuous'
      ? axis.ticks.map((tick) => {
          const at = axis.toWorld(tick);
          return (
            <span
              key={tick}
              className="topic-lens-tick"
              style={labelStyle(at, horizontal ? 64 : 20)}
            >
              {tickText(axis, tick)}
            </span>
          );
        })
      : axis.lanes.map((lane, i) => {
          const [a, b] = axis.bands[i];
          return (
            <span
              key={lane.id}
              className="topic-lens-lane"
              style={labelStyle((a + b) / 2, Math.max(24, b - a))}
              title={lane.label}
            >
              <span className="topic-lens-lane-text">{lane.label}</span>
              {ownLanes && !readOnly && (
                <button
                  type="button"
                  className="topic-mini-btn"
                  aria-label={`删除这一栏 ${lane.label}`}
                  title="删除这一栏（卡上记的这一栏留着，撤销可以找回）"
                  onPointerDown={(event) => event.stopPropagation()}
                  onClick={() => actions.removeLane(frame.id, lane.id)}
                >
                  ×
                </button>
              )}
            </span>
          );
        });
  const end =
    axis.kind === 'lanes' && axis.bands.length
      ? axis.bands[axis.bands.length - 1][1]
      : horizontal
        ? plot.x
        : plot.y;
  const addAt: CSSProperties = horizontal
    ? { left: Math.min(end - 40, plot.x + plot.width - 96), top: plot.y + plot.height + 2 }
    : { left: plot.x - 100, top: Math.min(end - 26, plot.y + plot.height - 26) };
  return (
    <>
      {marks}
      {ownLanes && !readOnly && (
        <span className="topic-lens-add" style={addAt}>
          {adding ? (
            <NewLaneField
              onCommit={(label) => actions.addLane(frame.id, label)}
              onClose={() => setAdding(false)}
            />
          ) : (
            <button
              type="button"
              className="object-canvas-btn topic-lens-add-btn"
              onPointerDown={(event) => event.stopPropagation()}
              onClick={() => setAdding(true)}
            >
              + 加一栏
            </button>
          )}
        </span>
      )}
    </>
  );
}

function NewLaneField({
  onCommit,
  onClose,
}: {
  onCommit: (label: string) => void;
  onClose: () => void;
}) {
  const draft = useDraft('', onCommit, (d) => d.trim().slice(0, 40) || null);
  const keys = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter') event.currentTarget.blur();
    else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      draft.drop();
      onClose();
    }
  };
  return (
    <input
      autoFocus
      className="topic-lens-lane-input"
      aria-label="新的一栏叫什么"
      placeholder="这一栏叫什么"
      maxLength={40}
      value={draft.shown}
      onPointerDown={(event) => event.stopPropagation()}
      onChange={(event) => draft.type(event.target.value)}
      onBlur={() => {
        draft.commit();
        onClose();
      }}
      onKeyDown={keys}
    />
  );
}

/** The lines of the grid across the plot. */
function Lines({ layout }: { layout: FrameLayout }) {
  const { frame, plot } = layout;
  const lines: { x1: number; y1: number; x2: number; y2: number }[] = [];
  for (const axis of [layout.x, layout.y]) {
    if (!axis) continue;
    const at =
      axis.kind === 'continuous'
        ? axis.ticks.map((t) => axis.toWorld(t))
        : axis.bands.slice(1).map(([a]) => a);
    for (const p of at) {
      if (axis.dir === 'x') lines.push({ x1: p, y1: plot.y, x2: p, y2: plot.y + plot.height });
      else lines.push({ x1: plot.x, y1: p, x2: plot.x + plot.width, y2: p });
    }
  }
  return (
    <svg
      className="topic-lens-lines"
      style={{ left: frame.x, top: frame.y, width: frame.width, height: frame.height }}
      viewBox={`${frame.x} ${frame.y} ${frame.width} ${frame.height}`}
      aria-hidden="true"
    >
      {lines.map((ends, i) => (
        <line key={i} {...ends} />
      ))}
    </svg>
  );
}

/** A frame's axes, its tray and its note, drawn under its cards. */
export function LensOverlay({
  layout,
  fields,
  note,
  readOnly,
  actions,
}: {
  layout: FrameLayout;
  fields: readonly AxisField[];
  note: string | null;
  readOnly: boolean;
  actions: LensActions;
}) {
  const { frame, plot, tray, lens } = layout;
  const missing = [lens.x, lens.y].flatMap((axis) =>
    axis && axis.kind !== 'time' && axis.field && !fields.some((f) => f.key === axis.field)
      ? [axis.field]
      : [],
  );
  return (
    <>
      <Lines layout={layout} />
      {/* An open tray covers the row of the axis across: the whole row goes, not half of it. */}
      {layout.x && !layout.open && (
        <AxisMarks
          axis={layout.x}
          plot={plot}
          frame={frame}
          readOnly={readOnly}
          ownLanes={lens.x?.kind === 'lanes' && !lens.x.field}
          actions={actions}
        />
      )}
      {layout.y && (
        <AxisMarks
          axis={layout.y}
          plot={plot}
          frame={frame}
          readOnly={readOnly}
          ownLanes={lens.y?.kind === 'lanes' && !lens.y.field}
          actions={actions}
        />
      )}
      {missing.length > 0 && (
        <p
          className="topic-lens-missing"
          style={{ left: plot.x, top: plot.y + 8, width: plot.width }}
        >
          {`这个框绑的字段已不在文献库里（${missing.join('、')}），卡都在下面的托盘里。`}
        </p>
      )}
      {note && (
        <p
          className="topic-lens-note"
          role="status"
          style={{ left: plot.x, top: frame.y + 38, width: plot.width }}
        >
          {note}
        </p>
      )}
      <div
        className={`topic-lens-tray${layout.open ? ' is-open' : ''}`}
        data-canvas-own-wheel={layout.open ? '' : undefined}
        style={{ left: tray.x, top: tray.y, width: tray.width, height: tray.height }}
        onWheel={(event) => {
          if (layout.open) actions.scrollTray(frame.id, Math.sign(event.deltaY));
        }}
      >
        <span className="topic-lens-tray-label">{`未落位 · ${layout.trayCount} 张`}</span>
      </div>
      {layout.more && (
        <button
          type="button"
          className="object-canvas-btn topic-lens-more"
          data-tray-of={frame.id}
          style={{
            left: layout.more.x,
            top: layout.more.y,
            width: layout.more.width,
            height: CHIP.height,
          }}
          onPointerDown={(event) => event.stopPropagation()}
          onClick={() => actions.toggleTray(frame.id)}
        >
          {layout.open ? '收起' : `还有 ${layout.trayHidden} 张`}
        </button>
      )}
    </>
  );
}

// --- The menu of a frame's base -----------------------------------------------------------------

const axisKey = (axis: AxisSpec | null | undefined): string =>
  !axis
    ? ''
    : axis.kind === 'time'
      ? 'time'
      : axis.kind === 'number'
        ? `number:${axis.field}`
        : `lanes:${axis.field ?? ''}`;

function axisFrom(key: string, before: unknown): AxisSpec | null {
  if (!key) return null;
  const [kind, field] = key.split(':');
  const was = before && typeof before === 'object' ? (before as Record<string, unknown>) : {};
  if (kind === 'time') return { kind: 'time', ...(was.kind === 'time' ? keepEnds(was) : {}) };
  if (kind === 'number')
    return {
      kind: 'number',
      field,
      ...(was.kind === 'number' && was.field === field ? keepEnds(was) : {}),
    };
  return field ? { kind: 'lanes', field } : { kind: 'lanes' };
}

function keepEnds(axis: Record<string, unknown>) {
  return {
    ...(typeof axis.from === 'number' ? { from: axis.from } : {}),
    ...(typeof axis.to === 'number' ? { to: axis.to } : {}),
  };
}

/** The start or the end of a time or number axis; empty is 「自动」. */
function EndField({
  label,
  value,
  time,
  onCommit,
}: {
  label: string;
  value: number | undefined;
  time: boolean;
  onCommit: (value: number | undefined) => void;
}) {
  const shown = value === undefined ? '' : String(value);
  const draft = useDraft(
    shown,
    (text) => onCommit(text === '' ? undefined : Number(text)),
    (d) => {
      const text = d.trim();
      if (!text) return '';
      const n = Number(text);
      // What the server takes: whole years within ±100 000, numbers a browser reads as written.
      const limit = time ? 100_000 : 2 ** 53;
      return Number.isFinite(n) && Math.abs(n) <= limit ? String(time ? Math.round(n) : n) : null;
    },
  );
  return (
    <label className="topic-lens-end">
      <span>{label}</span>
      <input
        type="number"
        inputMode="decimal"
        placeholder="自动"
        value={draft.shown}
        onChange={(event) => draft.type(event.target.value)}
        onBlur={draft.commit}
        onKeyDown={(event) => {
          if (event.key === 'Enter') event.currentTarget.blur();
        }}
      />
    </label>
  );
}

/**
 * The menu of a frame's 「底面 ▾」: free, or two axes, each bound to the time, a number field or a
 * single-select field of the library, or to the frame's own lanes. Only the frame's binding
 * changes; the library's fields are read here, never written (the coordinator's call): their
 * options are added to in the library's 「管理字段…」.
 */
export function LensMenu({
  frame,
  fields,
  onChange,
}: {
  frame: TopicFrame | null;
  fields: readonly AxisField[];
  onChange: (
    frameId: string,
    change: (binding: Record<string, unknown>) => Record<string, unknown>,
  ) => void;
}) {
  if (!frame) return null;
  const binding = frame.binding ?? {};
  const bound = lensOf(frame) !== null;
  const numbers = fields.filter((f) => f.type === 'number');
  const selects = fields.filter((f) => f.type === 'single_select');
  const set = (change: (b: Record<string, unknown>) => Record<string, unknown>) =>
    onChange(frame.id, change);
  const axisRow = (dir: 'x' | 'y', label: string) => {
    const axis = lensOf({ ...frame, binding: { ...binding, base: 'axes' } })?.[dir] ?? null;
    const continuous = axis && axis.kind !== 'lanes' ? axis : null;
    const fieldLanes = axis?.kind === 'lanes' && axis.field ? fieldLabel(axis, fields) : null;
    return (
      <div className="topic-lens-axis">
        <label>
          <span>{label}</span>
          <select
            value={axisKey(axis)}
            onChange={(event) => {
              const next = axisFrom(event.target.value, binding[dir]);
              set((b) => {
                const out = { ...b, base: 'axes' };
                if (next) Object.assign(out, { [dir]: next });
                else delete (out as Record<string, unknown>)[dir];
                if (!lensOf({ ...frame, binding: out })) out.base = 'free';
                return out;
              });
            }}
          >
            <option value="">不绑（这个方向照常手摆）</option>
            <option value="time">时间（发表年份，或卡自己记的年份）</option>
            {numbers.map((f) => (
              <option key={f.key} value={`number:${f.key}`}>{`数字 · ${f.label}`}</option>
            ))}
            {selects.map((f) => (
              <option key={f.key} value={`lanes:${f.key}`}>{`分栏 · ${f.label}`}</option>
            ))}
            <option value="lanes:">分栏 · 这个框自己的栏</option>
          </select>
        </label>
        {continuous && (
          <div className="topic-lens-ends">
            <EndField
              label="起"
              time={continuous.kind === 'time'}
              value={continuous.from}
              onCommit={(from) => set((b) => ({ ...b, [dir]: withEnd(b[dir], 'from', from) }))}
            />
            <EndField
              label="止"
              time={continuous.kind === 'time'}
              value={continuous.to}
              onCommit={(to) => set((b) => ({ ...b, [dir]: withEnd(b[dir], 'to', to) }))}
            />
          </div>
        )}
        {fieldLanes && (
          <p className="topic-lens-hint">
            {`栏就是字段「${fieldLanes}」的选项。要加一栏，到文献库「筛选 ▾ → 管理字段…」里给它加选项，画布跟着变。`}
          </p>
        )}
      </div>
    );
  };
  return (
    <>
      <div className="topic-lens-base" role="radiogroup" aria-label="底面">
        <label>
          <input
            type="radio"
            name="topic-lens-base"
            checked={!bound}
            onChange={() => set((b) => ({ ...b, base: 'free' }))}
          />
          <span>自由</span>
        </label>
        <label>
          <input
            type="radio"
            name="topic-lens-base"
            checked={bound}
            onChange={() =>
              set((b) => {
                const out = { ...b, base: 'axes' };
                if (!lensOf({ ...frame, binding: out }))
                  Object.assign(out, { x: { kind: 'time' } });
                return out;
              })
            }
          />
          <span>坐标轴</span>
        </label>
      </div>
      {bound && axisRow('x', '横轴')}
      {bound && axisRow('y', '纵轴')}
      {bound && !fields.length && (
        <p className="topic-lens-hint">
          数字轴和分栏轴绑的是文献库的自定义字段，在「筛选 ▾ → 管理字段…」里建。
        </p>
      )}
      {bound && (
        <p className="topic-lens-hint">在框里拖动只改卡自己记的值；文献的年份和字段不会被改。</p>
      )}
      {lanesOfBinding(binding).length > 0 && !bound && (
        <p className="topic-lens-hint">这个框自己的栏和卡上记的值都留着，换回坐标轴就回来。</p>
      )}
    </>
  );
}

function withEnd(axis: unknown, end: 'from' | 'to', value: number | undefined) {
  const out = { ...(axis && typeof axis === 'object' ? (axis as Record<string, unknown>) : {}) };
  if (value === undefined) delete out[end];
  else out[end] = value;
  // A range that would run backwards is not kept: the other end gives way.
  const other = end === 'from' ? 'to' : 'from';
  if (value !== undefined && typeof out[other] === 'number') {
    if (
      (end === 'from' && value >= (out.to as number)) ||
      (end === 'to' && value <= (out.from as number))
    )
      delete out[other];
  }
  return out;
}
