import { useState } from 'react';
import { createSpace, listSpaces, openTopicCanvas } from '../app/topic-spaces';
import type { Collection } from './library-state';

/**
 * 「画布」 after 找文献: one press opens the category's canvas, making it the first time. With several,
 * the one changed last opens; the canvas page switches to the others.
 */
export function CollectionCanvasButton({
  collection,
  onError,
}: {
  collection: Collection;
  onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);

  async function go() {
    setBusy(true);
    try {
      // The list comes newest first.
      const [latest] = await listSpaces(collection.id);
      openTopicCanvas(
        latest?.id ?? (await createSpace(collection.name.slice(0, 200), collection.id)).id,
      );
    } catch (failure) {
      onError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <button
      type="button"
      className="button small"
      disabled={busy}
      title="打开这个分类的专题画布，没有就新建一块"
      onClick={() => void go()}
    >
      画布
    </button>
  );
}
