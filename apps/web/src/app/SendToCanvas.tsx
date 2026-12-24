import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import '../ui/popover.css';
import './send-to-canvas.css';
import {
  canvasChoices,
  createSpace,
  listSpaces,
  openTopicCanvas,
  rememberCanvas,
  sendNotice,
  sendObject,
  type ObjectKind,
  type TopicSpaceSummary,
} from './topic-spaces';

/** One thing inside a paper, as it goes onto a canvas: a pointer, never its words (#54). */
export type ObjectToSend = { kind: ObjectKind; paperId: string; objectId: string };
/** Where to open: under `top`, or, without room there, ending above `above`. */
type Ask = { take: () => Promise<ObjectToSend>; left: number; top: number; above: number };

const ASK = 'xuntu:send-to-canvas';
const WIDTH = 300;

/**
 * 「送入专题画布…」 from anywhere in the reader: one popover for the whole page, so a menu that closes
 * on the press does not take it along. It opens under the button pressed, or, from a right-click
 * menu, at the point the menu was opened at: next to what was clicked, not rows below it. `take`
 * runs once a canvas is chosen; it is where what is not kept yet is kept first (a selection becomes
 * a highlight).
 */
export function askSendToCanvas(
  from: Element | { x: number; y: number } | null,
  take: () => Promise<ObjectToSend>,
) {
  const rect = from instanceof Element ? from.getBoundingClientRect() : null;
  const point = from instanceof Element ? null : (from ?? { x: 120, y: 120 });
  const detail = rect
    ? { take, left: rect.left, top: rect.bottom + 6, above: rect.top - 6 }
    : { take, left: point!.x, top: point!.y + 6, above: point!.y - 6 };
  window.dispatchEvent(new CustomEvent(ASK, { detail }));
}

/** Mounted once, beside the reader. Nothing in the reader moves or opens while it is used. */
export function SendToCanvasHost() {
  const ref = useRef<HTMLDivElement>(null);
  const [ask, setAsk] = useState<Ask | null>(null);
  const [spaces, setSpaces] = useState<TopicSpaceSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState<{ notice: string; id: string } | null>(null);
  const [newTitle, setNewTitle] = useState('');
  /** Which opening this is: what an earlier one still has on its way does not touch a later one. */
  const opening = useRef(0);

  useEffect(() => {
    let alive = true;
    function onAsk(event: Event) {
      const next = (event as CustomEvent<Ask>).detail;
      const mine = ++opening.current;
      setBusy(false);
      setAsk({ ...next, left: Math.max(8, Math.min(next.left, window.innerWidth - WIDTH - 8)) });
      setSpaces(null);
      setError('');
      setDone(null);
      setNewTitle('');
      listSpaces()
        .then((all) => alive && mine === opening.current && setSpaces(all))
        .catch((failure: Error) => alive && mine === opening.current && setError(failure.message));
    }
    window.addEventListener(ASK, onAsk);
    return () => {
      alive = false;
      window.removeEventListener(ASK, onAsk);
    };
  }, []);

  // Open, then measure: closed, it has no height. Under the point while it fits; else above it;
  // else as low as the window lets it be.
  useLayoutEffect(() => {
    const pop = ref.current;
    if (!ask || !pop) return;
    if (!pop.matches(':popover-open')) pop.showPopover?.();
    const height = pop.offsetHeight;
    const room = window.innerHeight - 8;
    const top =
      ask.top + height <= room
        ? ask.top
        : ask.above - height >= 8
          ? ask.above - height
          : Math.max(8, room - height);
    pop.style.top = `${Math.round(top)}px`;
  });

  async function send(target: { id: string } | null) {
    if (!ask) return;
    const mine = opening.current;
    const still = () => mine === opening.current;
    setBusy(true);
    setError('');
    try {
      const object = await ask.take();
      const space = target ?? (await createSpace(newTitle.trim()));
      const sent = await sendObject(space.id, object);
      rememberCanvas(space.id);
      if (!still()) return; // it went in; the popover is about something else now
      setDone({
        notice: sendNotice(sent.title, sent.added.length, sent.existing.length),
        id: space.id,
      });
    } catch (failure) {
      if (still()) setError((failure as Error).message);
    } finally {
      if (still()) setBusy(false);
    }
  }

  const choices = spaces ? canvasChoices(spaces) : [];
  return (
    <div
      ref={ref}
      popover="auto"
      className="send-canvas-popover"
      role="dialog"
      aria-label="送入专题画布"
      aria-busy={busy}
      style={ask ? { left: ask.left } : undefined}
      onToggle={(event) => {
        if ((event as unknown as ToggleEvent).newState === 'closed') setAsk(null);
      }}
    >
      {done ? (
        <div className="send-canvas-done" role="status">
          <p>{done.notice}</p>
          <button
            type="button"
            className="button small"
            onClick={() => {
              ref.current?.hidePopover();
              openTopicCanvas(done.id);
            }}
          >
            打开画布
          </button>
        </div>
      ) : (
        <>
          <p className="send-canvas-head">送入专题画布</p>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          {spaces === null && !error && <p className="muted">正在读取画布…</p>}
          {choices.length > 0 && (
            <ul className="send-canvas-choices" aria-label="选一块画布">
              {choices.map((space) => (
                <li key={space.id}>
                  <button
                    type="button"
                    className="popover-menu-item"
                    disabled={busy || space.full}
                    title={space.full ? '这块画布已经放满了' : undefined}
                    onClick={() => void send(space)}
                  >
                    <strong>{space.title}</strong>
                    <small>
                      {space.full
                        ? '已满'
                        : space.last
                          ? `上次送入 · ${space.item_count} 张卡`
                          : `${space.item_count} 张卡`}
                    </small>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {spaces && (
            <form
              className="send-canvas-new"
              onSubmit={(event) => {
                event.preventDefault();
                if (newTitle.trim()) void send(null);
              }}
            >
              <input
                value={newTitle}
                maxLength={200}
                aria-label="新画布的名字"
                placeholder={choices.length ? '或者新建一块' : '新画布的名字'}
                onChange={(event) => setNewTitle(event.target.value)}
              />
              <button type="submit" className="button small" disabled={busy || !newTitle.trim()}>
                新建并送入
              </button>
            </form>
          )}
        </>
      )}
    </div>
  );
}
