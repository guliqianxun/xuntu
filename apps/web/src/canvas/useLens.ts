import { useEffect, useMemo, useRef, useState } from 'react';
import { readAxisFields, type TopicFrame, type TopicItem } from '../app/topic-spaces';
import {
  bindFrame,
  lanesOfBinding,
  layoutLens,
  MAX_LANES,
  type AxisField,
  type Dropped,
  type TrayView,
} from './lens';
import { newId } from './topic-canvas';
import { syncPopover, type Actions } from './TopicParts';
import type { OpenTopicSpace } from './useTopicSpace';

/**
 * What a canvas page keeps for its lens frames (#55), none of it saved: the library's fields their
 * axes can be bound to, the trays, the word a frame says, whose menu is open; and where every card
 * is drawn.
 */
export function useLens(topic: OpenTopicSpace, frames: TopicFrame[], items: TopicItem[]) {
  // Read again as the page comes back to the front: a field or option added in the library shows
  // here then.
  const [fields, setFields] = useState<AxisField[]>([]);
  useEffect(() => {
    let alive = true;
    const read = () =>
      void readAxisFields()
        .then((now) => alive && setFields(now))
        .catch(() => undefined);
    const onVisible = () => document.visibilityState === 'visible' && read();
    read();
    window.addEventListener('focus', read);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      alive = false;
      window.removeEventListener('focus', read);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, []);
  /** Which trays are opened and how far scrolled: this page's only, never kept. */
  const [trays, setTrays] = useState<ReadonlyMap<string, TrayView>>(() => new Map());
  /** The word a lens frame says when a drag could not change a value, for a moment. */
  const [note, setNote] = useState<Dropped['note'] | null>(null);
  useEffect(() => {
    if (!note) return;
    const timer = window.setTimeout(() => setNote(null), 4000);
    return () => window.clearTimeout(timer);
  }, [note]);
  const [menuFrame, setMenuFrame] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLElement | null>(null);

  /** Where every card is drawn, as saved; the page lays a drag over it. */
  const view = useMemo(
    () => layoutLens(frames, items, fields, trays),
    [frames, items, fields, trays],
  );

  const live = useRef({ topic, view });
  live.current = { topic, view };
  // The same object every render, as the page's own.
  const actions = useMemo<Pick<Actions, 'openLensMenu' | 'sayInFrame' | 'lens'>>(
    () => ({
      sayInFrame: (frameId, text) => setNote({ frameId, text }),
      openLensMenu: (frameId, button) => {
        trigger.current?.style.removeProperty('anchor-name');
        button.style.setProperty('anchor-name', '--topic-lens-trigger');
        trigger.current = button;
        setMenuFrame(frameId);
        const menu = menuRef.current;
        syncPopover(menu, button, 380, 360);
        if (menu && !menu.matches(':popover-open')) menu.showPopover();
      },
      lens: {
        toggleTray: (frameId) =>
          setTrays((all) =>
            new Map(all).set(frameId, { open: !all.get(frameId)?.open, scroll: 0 }),
          ),
        scrollTray: (frameId, rows) =>
          setTrays((all) => {
            const now = all.get(frameId);
            if (!now?.open || !rows) return all;
            const end = live.current.view.frames.get(frameId)?.trayEnd ?? true;
            const scroll = Math.max(0, now.scroll + (rows > 0 && end ? 0 : rows));
            return scroll === now.scroll ? all : new Map(all).set(frameId, { open: true, scroll });
          }),
        addLane: (frameId, label) => {
          const frame = live.current.topic.content?.frames.find((f) => f.id === frameId);
          const lanes = lanesOfBinding(frame?.binding ?? {});
          const name = label.trim().toLocaleLowerCase();
          const said = lanes.some((l) => l.label.trim().toLocaleLowerCase() === name)
            ? '这个框已经有这一栏了'
            : lanes.length >= MAX_LANES
              ? `一个框最多 ${MAX_LANES} 栏`
              : null;
          if (said) return setNote({ frameId, text: said });
          live.current.topic.change((c) =>
            bindFrame(c, frameId, (b) => ({
              ...b,
              lanes: [...lanesOfBinding(b), { id: newId(), label }],
            })),
          );
        },
        removeLane: (frameId, laneId) =>
          live.current.topic.change((c) =>
            bindFrame(c, frameId, (b) => ({
              ...b,
              lanes: lanesOfBinding(b).filter((lane) => lane.id !== laneId),
            })),
          ),
      },
    }),
    [],
  );
  // The menu says which frame it is for; closed, for none.
  useEffect(() => {
    const menu = menuRef.current;
    if (!menu) return;
    const onToggle = (event: Event) => {
      if ((event as ToggleEvent).newState === 'closed') setMenuFrame(null);
    };
    menu.addEventListener('toggle', onToggle);
    return () => menu.removeEventListener('toggle', onToggle);
  }, [topic.gone, topic.loadError]);

  return { view, fields, trays, note, setNote, menuFrame, menuRef, actions };
}
