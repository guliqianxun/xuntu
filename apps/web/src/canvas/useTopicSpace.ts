import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { serverText } from '../app/i18n';
import { openSession } from '../app/saving';
import type { Regions } from '../app/saving-core';
import { listSpaces, TOPIC_CANVAS_DELETED_EVENT } from '../app/topic-spaces';
import type { TopicContent } from './topic-canvas';
import {
  boardId,
  bringsNews,
  changed,
  listed,
  onServersCopy,
  refusalText,
  toContent,
  topicKind,
  topicRequests,
  type TopicRow,
} from './topic-saving';

/** Where the canvas stands against the server, as the reader is told. `reading`: not read yet. */
export type SaveState = 'reading' | 'saved' | 'pending' | 'saving' | 'offline' | 'refused' | 'gone';

const POLL_MS = 20_000;
const HISTORY = 100;

type History = { past: Regions<TopicRow>[]; future: Regions<TopicRow>[] };

/**
 * One canvas, kept in step with the server. The saving is `app/saving.ts`; what is the canvas's own
 * is here: undo, the words for what came from elsewhere, and asking the list every 20 seconds, while
 * the page is in view, whether anything changed.
 */
export function useTopicSpace(spaceId: string) {
  const session = useMemo(
    () => openSession(`topic-space:${spaceId}`, topicKind, topicRequests(spaceId)),
    [spaceId],
  );
  const version = useSyncExternalStore(session.subscribe, () => session.version);
  useEffect(() => session.attach(), [session]);
  const { core, local } = session;

  /** What came back changed from elsewhere, for the reader to read once. */
  const [notice, setNotice] = useState('');
  /** Board ids to mark for a moment: rows that now show what was saved elsewhere. */
  const [flashed, setFlashed] = useState<Set<string>>(new Set());
  const [history, setHistoryState] = useState<History>({ past: [], future: [] });
  const historyRef = useRef(history);
  const setHistory = useCallback((next: History) => {
    historyRef.current = next;
    setHistoryState(next);
  }, []);

  useEffect(() => {
    if (!core.news.length) return;
    const news = core.news.splice(0);
    const [hidden, edited, deleted, undeleted] = (
      ['hidden', 'changed', 'deleted', 'undeleted'] as const
    ).map((what) => news.flatMap((one) => one[what]));
    const told: string[] = [];
    if (hidden.length) told.push(`有 ${hidden.length} 条线看不见了：连着的卡已在别处删掉`);
    if (edited.length) told.push(`有 ${edited.length} 处在别处改过，已换成那边的内容`);
    if (deleted.length) told.push(`有 ${deleted.length} 处在别处删掉了，这里的改动没有保存`);
    if (undeleted.length) told.push(`有 ${undeleted.length} 处别处刚改过，没有删掉`);
    if (told.length) setNotice(told.join('；'));
    const marked = [...edited, ...undeleted].filter((key) => {
      const row = core.local?.get(key);
      return row && core.local && topicKind.shows(row, core.local);
    });
    if (marked.length) setFlashed(new Set(marked.map(boardId)));
    // Undo steps written before someone else's change would quietly undo it too.
    if (news.some((one) => one.external)) setHistory({ past: [], future: [] });
  }, [core, version, setHistory]);

  /** What the list said when the canvas was last read because of it. */
  const seenRef = useRef('');
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'visible' || session.busy || core.state === 'gone') return;
      void listSpaces()
        .then(async (all) => {
          const here = all.find((space) => space.id === spaceId);
          if (!core.base) return;
          // Gone from the list: read, and a canvas deleted elsewhere says so (S18).
          if (!here) return void (await session.refresh());
          const says = `${here.updated_at}:${here.item_count}`;
          if (says === seenRef.current || says === listed(core.base, core.at)) return;
          if (await session.refresh()) seenRef.current = says;
        })
        .catch(() => undefined);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [core, session, spaceId]);

  // Deleted on this page, in the list of canvases: said at once (S17).
  useEffect(() => {
    const onDeleted = (event: Event) => {
      // After a save out, if there is one: it may have come back saying "saved" just before.
      if ((event as CustomEvent<{ id: string }>).detail.id === spaceId) void session.reread();
    };
    window.addEventListener(TOPIC_CANVAS_DELETED_EVENT, onDeleted);
    return () => window.removeEventListener(TOPIC_CANVAS_DELETED_EVENT, onDeleted);
  }, [session, spaceId]);

  /** Every change the reader makes: on the screen at once, undoable, saved a moment later. */
  const change = useCallback(
    (update: (current: TopicContent) => TopicContent) => {
      const now = session.local;
      if (!now) return;
      const current = toContent(now);
      const next = update(current);
      if (next === current) return;
      const { past } = historyRef.current;
      setHistory({ past: [...past.slice(-HISTORY + 1), now], future: [] });
      session.change((regions) => changed(regions, next));
    },
    [session, setHistory],
  );

  const step = useCallback(
    (direction: 'undo' | 'redo') => {
      const now = session.local;
      const { past, future } = historyRef.current;
      const to = (direction === 'undo' ? past : future).at(-1);
      const base = session.core.base;
      if (!now || !base || !to) return;
      const next = onServersCopy(to, base, now);
      // As with any change from elsewhere: the steps before it would quietly undo it too.
      const kept = (steps: Regions<TopicRow>[]) => (bringsNews(to, now, next) ? [] : steps);
      setHistory(
        direction === 'undo'
          ? { past: kept(past.slice(0, -1)), future: [...kept(future), now] }
          : { past: [...kept(past), now], future: kept(future.slice(0, -1)) },
      );
      session.change(() => next);
    },
    [session, setHistory],
  );

  const content = useMemo(() => (local ? toContent(local) : null), [local]);
  /** What the server refused, by board id, and why, in the reader's words (S8). */
  const refused = useMemo(
    () => new Map([...core.refused].map(([key, { why }]) => [boardId(key), refusalText(key, why)])),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- read anew whenever there is news
    [core, version],
  );
  const { state } = core;
  const said =
    refused.size === 1 ? [...refused.values()][0] : `有 ${refused.size} 处没存下，已在画布上标出`;
  /** Leaving inside the app, what is asked first; null: nothing. Saving goes on after leaving, so
   *  only what it cannot finish is asked about (S4, S11). */
  const leaving = useCallback(() => {
    const { core: now } = session;
    if (now.state === 'gone') return null;
    if (now.state === 'offline') return '连不上服务，有改动还没存下';
    if (now.refused.size) return `有 ${now.refused.size} 处没存下，已在画布上标出`;
    return null;
  }, [session]);
  return {
    /** The canvas's category; null while it is read. */
    collectionId: local?.get('title')?.collection_id ?? null,
    content,
    loadError: local ? '' : serverText(session.loadError),
    saveState: (local || state === 'gone' ? state : 'reading') as SaveState,
    saveError: state === 'refused' ? said : '',
    /** The canvas was deleted, here or elsewhere: there is nowhere to save to (S17, S18). */
    gone: state === 'gone',
    refused,
    leaving,
    notice,
    /** Something to tell the reader once, as what came from elsewhere is. */
    tell: setNotice,
    dismissNotice: () => setNotice(''),
    flashed,
    clearFlashed: () => setFlashed(new Set()),
    change,
    undo: () => step('undo'),
    redo: () => step('redo'),
    canUndo: history.past.length > 0,
    canRedo: history.future.length > 0,
    saveNow: () => session.flush(),
    /** Papers were put on this canvas from this page: true once they are here. */
    adopt: async () => {
      const read = await session.reread();
      if (!read) setNotice('文献已送入，但还没能读回来；连上服务后会自己出现');
      return read;
    },
    /** While a drag is under way, what comes from elsewhere waits. */
    hold: (on: boolean) => session.hold(on),
  };
}

/** A canvas open on the page: what is on it, how it is saved, and what can be done with it. */
export type OpenTopicSpace = ReturnType<typeof useTopicSpace>;
