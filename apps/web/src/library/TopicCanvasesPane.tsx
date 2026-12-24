import { useCallback, useEffect, useState } from 'react';
import { api } from '../app/api';
import {
  createSpace,
  deleteSpace,
  listSpaces,
  openTopicCanvas,
  renameSpace,
  type TopicSpaceSummary,
} from '../app/topic-spaces';
import type { Organization } from './library-state';

/** 馆藏中心 · 专题画布: every canvas, to open, make, rename or delete. Opening leaves the dialog. */
export function TopicCanvasesPane() {
  const [spaces, setSpaces] = useState<TopicSpaceSummary[] | null>(null);
  const [names, setNames] = useState<Map<string, string>>(new Map());
  const [error, setError] = useState('');
  const [newTitle, setNewTitle] = useState('');
  const [renaming, setRenaming] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setSpaces(await listSpaces());
    } catch (failure) {
      setError((failure as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
    void api<Organization>('/organization')
      .then((org) => setNames(new Map(org.collections.map((c) => [c.id, c.name]))))
      .catch(() => undefined);
  }, [load]);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError('');
    try {
      await action();
      await load();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="analytics-pane topic-canvases-pane" role="tabpanel">
      <p className="muted">
        一块画布放得下多篇文献、自己的便签和框，卡片之间可以连线。点文献卡的题名回到原文，Alt + ←
        回到画布。
      </p>
      <form
        className="topic-canvases-new"
        onSubmit={(event) => {
          event.preventDefault();
          const title = newTitle.trim();
          if (!title) return;
          void run(async () => {
            const made = await createSpace(title);
            setNewTitle('');
            openTopicCanvas(made.id);
          });
        }}
      >
        <input
          aria-label="新画布的名字"
          placeholder="新画布的名字"
          value={newTitle}
          maxLength={200}
          onChange={(event) => setNewTitle(event.target.value)}
        />
        <button type="submit" className="button small" disabled={busy || !newTitle.trim()}>
          新建画布
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {spaces === null && !error && <p className="muted">正在读取画布…</p>}
      {spaces?.length === 0 && (
        <p className="muted">还没有画布。在分类页点「画布」，或在文献列表的「⋯」里送入一篇。</p>
      )}
      {spaces && spaces.length > 0 && (
        <ul className="topic-canvases-list">
          {spaces.map((space) => (
            <li key={space.id} className="topic-canvases-row">
              {renaming === space.id ? (
                <input
                  autoFocus
                  aria-label="画布的名字"
                  defaultValue={space.title}
                  maxLength={200}
                  onBlur={(event) => {
                    const title = event.currentTarget.value.trim();
                    setRenaming(null);
                    if (title && title !== space.title)
                      void run(() => renameSpace(space.id, title));
                  }}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') event.currentTarget.blur();
                    if (event.key === 'Escape') setRenaming(null);
                  }}
                />
              ) : (
                <button
                  type="button"
                  className="topic-canvases-open"
                  onClick={() => openTopicCanvas(space.id)}
                >
                  <strong>{space.title}</strong>
                  <small>
                    {space.collection_id && names.get(space.collection_id)
                      ? `分类「${names.get(space.collection_id)}」`
                      : '不属于分类'}
                    {` · ${space.item_count} 张卡 · `}
                    {new Date(space.updated_at * 1000).toLocaleString()}
                  </small>
                </button>
              )}
              {confirming === space.id ? (
                <span className="topic-canvases-confirm" role="group" aria-label="确认删除">
                  <span>删掉这块画布和上面的卡、框、线？文献本身不受影响。</span>
                  <button
                    type="button"
                    className="button small paper-delete-btn"
                    disabled={busy}
                    onClick={() => {
                      setConfirming(null);
                      void run(() => deleteSpace(space.id));
                    }}
                  >
                    删除
                  </button>
                  <button type="button" className="text-button" onClick={() => setConfirming(null)}>
                    取消
                  </button>
                </span>
              ) : (
                <span className="topic-canvases-actions">
                  <button
                    type="button"
                    className="text-button"
                    disabled={busy}
                    onClick={() => setRenaming(space.id)}
                  >
                    改名
                  </button>
                  <button
                    type="button"
                    className="text-button is-danger"
                    disabled={busy}
                    onClick={() => setConfirming(space.id)}
                  >
                    删除…
                  </button>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
