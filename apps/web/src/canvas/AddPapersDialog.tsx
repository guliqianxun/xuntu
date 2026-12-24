import { useState } from 'react';
import { sendPapers } from '../app/topic-spaces';
import type { CanvasBox } from '../ui/canvas-geometry';
import { ModalDialog } from '../ui/ModalDialog';
import { itemBox, MAX_ITEMS } from './topic-canvas';

/** A paper of the library, as the 「+ 文献」 list shows it. */
export type LibraryPaperLine = { id: string; title: string; year?: string | number | null };

/**
 * 「+ 文献」: the category's papers, the ones already on this canvas marked and not offered again,
 * ticked and sent in at once (the server's limit and de-duplication still apply).
 */
export function AddPapersDialog({
  spaceId,
  collectionName,
  candidates,
  onCanvas,
  room,
  beforeSend,
  onAdded,
  onClose,
}: {
  spaceId: string;
  collectionName: string;
  candidates: LibraryPaperLine[];
  onCanvas: ReadonlySet<string | null>;
  /** How many more cards fit: no more are sent, or the server would refuse them all (#80 S13). */
  room: number;
  beforeSend: () => Promise<void>;
  /** Where the new cards are: outside every frame, so drawn where they were put. */
  onAdded: (boxes: CanvasBox[]) => void;
  onClose: () => void;
}) {
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function send() {
    setBusy(true);
    setError('');
    try {
      // What is not saved yet goes first: the canvas sent back is then the newest there is.
      await beforeSend();
      const server = await sendPapers(spaceId, [...chosen]);
      const added = new Set(server.added);
      onAdded(server.items.filter((item) => added.has(item.id)).map(itemBox));
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
      setBusy(false);
    }
  }
  return (
    <ModalDialog
      title={`从分类「${collectionName}」放文献`}
      size="sm"
      busy={busy}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="button small" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className="button small primary"
            disabled={busy || chosen.size === 0 || chosen.size > room}
            onClick={() => void send()}
          >
            {chosen.size ? `放上 ${chosen.size} 篇` : '放上画布'}
          </button>
        </>
      }
    >
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {chosen.size > room && (
        <p className="error" role="alert">
          {`这块画布最多 ${MAX_ITEMS} 张卡，还能放 ${room} 张`}
        </p>
      )}
      {candidates.length === 0 ? (
        <p className="muted">这个分类里还没有文献。</p>
      ) : (
        <ul className="topic-add-papers">
          {candidates.map((paper) => (
            <li key={paper.id}>
              <label>
                <input
                  type="checkbox"
                  disabled={onCanvas.has(paper.id)}
                  checked={onCanvas.has(paper.id) || chosen.has(paper.id)}
                  onChange={(event) => {
                    const next = new Set(chosen);
                    if (event.target.checked) next.add(paper.id);
                    else next.delete(paper.id);
                    setChosen(next);
                  }}
                />
                <span>{paper.title}</span>
                {onCanvas.has(paper.id) ? (
                  <small>已在画布上</small>
                ) : (
                  paper.year && <small>{String(paper.year)}</small>
                )}
              </label>
            </li>
          ))}
        </ul>
      )}
    </ModalDialog>
  );
}
