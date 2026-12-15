import { useState, type DragEvent } from 'react';
import {
  collectionOptions,
  parseDraggedPaperIds,
  XUNTU_PAPER_DRAG_MIME,
  type Collection,
} from './library-state';

export function CollectionNavigation({
  collections,
  selected,
  onSelect,
  counts,
  canDrop = false,
  dragCount = 0,
  onDropPapers,
}: {
  collections: Collection[];
  selected: string;
  onSelect: (id: string) => void;
  counts?: Map<string, number>;
  canDrop?: boolean;
  dragCount?: number;
  onDropPapers?: (collectionId: string, paperIds: string[]) => void;
}) {
  const [collapsed, setCollapsed] = useState(new Set<string>());
  const [dropTargetId, setDropTargetId] = useState<string | null>(null);
  const parents = new Set(collections.map((item) => item.parent_id));

  function hasPaperPayload(event: DragEvent): boolean {
    if (!canDrop || !onDropPapers) return false;
    return Array.from(event.dataTransfer.types || []).includes(XUNTU_PAPER_DRAG_MIME);
  }

  return (
    <ul className="collection-tree">
      {collectionOptions(collections)
        .filter((item) => !item.ancestors.some((id) => collapsed.has(id)))
        .map((item) => {
          const isDropTarget = dropTargetId === item.id;
          return (
            <li key={item.id} style={{ paddingLeft: `${item.depth * 14}px` }}>
              {parents.has(item.id) ? (
                <button
                  className="collection-disclosure"
                  aria-label={`${collapsed.has(item.id) ? '展开' : '收起'} ${item.name}`}
                  aria-expanded={!collapsed.has(item.id)}
                  onClick={() => {
                    const next = new Set(collapsed);
                    if (next.has(item.id)) next.delete(item.id);
                    else next.add(item.id);
                    setCollapsed(next);
                  }}
                >
                  {collapsed.has(item.id) ? '▸' : '▾'}
                </button>
              ) : (
                <span className="collection-leaf" aria-hidden="true">
                  ·
                </span>
              )}
              <button
                className={`collection-choice${isDropTarget ? ' is-drop-target' : ''}`}
                aria-current={selected === item.id ? 'true' : undefined}
                onClick={() => onSelect(item.id)}
                title={canDrop ? `${item.path}（可将文献拖拽至此归入分类）` : item.path}
                onDragOver={(event) => {
                  if (!hasPaperPayload(event)) return;
                  event.preventDefault();
                  event.dataTransfer.dropEffect = 'copy';
                  if (dropTargetId !== item.id) setDropTargetId(item.id);
                }}
                onDragLeave={(event) => {
                  if (
                    dropTargetId === item.id &&
                    !event.currentTarget.contains(event.relatedTarget as Node | null)
                  ) {
                    setDropTargetId(null);
                  }
                }}
                onDrop={(event) => {
                  if (!hasPaperPayload(event)) return;
                  event.preventDefault();
                  setDropTargetId(null);
                  const ids = parseDraggedPaperIds(
                    event.dataTransfer.getData(XUNTU_PAPER_DRAG_MIME),
                  );
                  if (ids.length > 0) onDropPapers?.(item.id, ids);
                }}
              >
                <span>{item.name}</span>
                {isDropTarget && dragCount > 0 ? (
                  <small className="collection-drop-badge">+{dragCount}</small>
                ) : (
                  counts && <small>{counts.get(item.id) || 0}</small>
                )}
              </button>
            </li>
          );
        })}
    </ul>
  );
}
