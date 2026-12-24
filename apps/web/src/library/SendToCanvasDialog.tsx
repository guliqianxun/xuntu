import { useEffect, useState } from 'react';
import {
  createSpace,
  listSpaces,
  openTopicCanvas,
  sendNotice,
  sendPapers,
  type TopicSpaceSummary,
} from '../app/topic-spaces';
import { LibraryDialog } from './LibraryDialog';
import type { Collection } from './library-state';

/**
 * 「送入专题画布…」 from a row's ⋯ menu or the batch bar: pick a canvas, or make one, and the papers
 * go onto it as cards. The reader stays in the list; what happened is told where they are, with the
 * way to the canvas. A batch the canvas has no room for is refused whole, and says how much room
 * is left.
 */
export function SendToCanvasDialog({
  paperIds,
  collections,
  currentCollection,
  onSent,
  onClose,
}: {
  paperIds: string[];
  collections: Collection[];
  /** The category on screen: a new canvas is made in it. */
  currentCollection: Collection | null;
  onSent: (notice: string, open: () => void) => void;
  onClose: () => void;
}) {
  const [spaces, setSpaces] = useState<TopicSpaceSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [newTitle, setNewTitle] = useState('');
  const [made, setMade] = useState<{ id: string; title: string } | null>(null);

  useEffect(() => {
    let alive = true;
    listSpaces()
      .then((all) => alive && setSpaces(all))
      .catch((failure: Error) => alive && setError(failure.message));
    return () => {
      alive = false;
    };
  }, []);

  async function send(target: { id: string; title: string } | null) {
    setBusy(true);
    setError('');
    try {
      // A canvas made on a try whose sending failed is used again, not made twice.
      const space = target ?? made ?? (await createSpace(newTitle.trim(), currentCollection?.id));
      if (!target) setMade(space);
      const sent = await sendPapers(space.id, paperIds);
      onSent(sendNotice(sent.title, sent.added.length, sent.existing.length), () =>
        openTopicCanvas(space.id),
      );
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
      setBusy(false);
    }
  }

  const nameOf = (id: string | null) => collections.find((c) => c.id === id)?.name;

  return (
    <LibraryDialog
      title={paperIds.length > 1 ? `把 ${paperIds.length} 篇送入专题画布` : '送入专题画布'}
      size="sm"
      busy={busy}
      onClose={onClose}
    >
      <div className="send-canvas">
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {spaces === null && !error && <p className="muted">正在读取画布…</p>}
        {spaces && spaces.length > 0 && (
          <ul className="send-canvas-list" aria-label="选一块画布">
            {spaces.map((space) => (
              <li key={space.id}>
                <button
                  type="button"
                  className="send-canvas-choice"
                  disabled={busy}
                  onClick={() => void send(space)}
                >
                  <strong>{space.title}</strong>
                  <small>
                    {nameOf(space.collection_id) && `分类「${nameOf(space.collection_id)}」 · `}
                    {`${space.item_count} 张卡`}
                  </small>
                </button>
              </li>
            ))}
          </ul>
        )}
        <form
          className="send-canvas-new"
          onSubmit={(event) => {
            event.preventDefault();
            if (newTitle.trim()) void send(null);
          }}
        >
          <label>
            <span>{spaces?.length ? '或者新建一块' : '新建一块画布'}</span>
            {currentCollection && <small>{`放在分类「${currentCollection.name}」里`}</small>}
            <input
              value={newTitle}
              maxLength={200}
              placeholder="新画布的名字"
              onChange={(event) => {
                setNewTitle(event.target.value);
                setMade(null); // a new name is a new canvas
              }}
            />
          </label>
          <button type="submit" className="button small" disabled={busy || !newTitle.trim()}>
            新建并送入
          </button>
        </form>
      </div>
    </LibraryDialog>
  );
}
