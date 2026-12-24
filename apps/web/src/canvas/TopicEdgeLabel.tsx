import { useState } from 'react';
import type { TopicEdge } from '../app/topic-spaces';
import { edgeKindLabel, isBuiltInKind, kindChoices } from './topic-canvas';
import { EdgeLabelField, OwnKindField } from './TopicFields';
import { RefusedNote } from './TopicParts';

/** The picker's entry for writing a kind of one's own; no kind can be this (no control chars). */
const WRITE_OWN = '\u0000own';

export function EdgeLabel({
  edge,
  selected,
  readOnly,
  flashed,
  refused,
  written,
  onSelect,
  onChange,
  onDelete,
}: {
  edge: TopicEdge;
  selected: boolean;
  readOnly: boolean;
  flashed: boolean;
  /** Why the server would not save it, if it would not. */
  refused?: string;
  /** The kinds readers wrote before, on any canvas. */
  written: readonly string[];
  onSelect: () => void;
  onChange: (patch: Partial<TopicEdge>) => void;
  onDelete: () => void;
}) {
  const [writing, setWriting] = useState(false);
  return (
    <>
      <button
        type="button"
        className={`topic-edge-pill${selected ? ' is-selected' : ''}${flashed ? ' is-flashed' : ''}${refused ? ' is-refused' : ''}`}
        onClick={(event) => {
          event.stopPropagation();
          onSelect();
        }}
      >
        <span>{edgeKindLabel(edge.kind)}</span>
        {edge.label.trim() && <span>· {edge.label.trim()}</span>}
      </button>
      {refused && <RefusedNote why={refused} />}
      {selected && !readOnly && (
        <div className="topic-edge-editor">
          {writing ? (
            <OwnKindField
              value={isBuiltInKind(edge.kind) ? '' : edge.kind}
              onCommit={(kind) => kind !== edge.kind && onChange({ kind })}
              onClose={() => setWriting(false)}
            />
          ) : (
            <select
              aria-label="连线类型"
              value={edge.kind}
              onChange={(event) => {
                if (event.target.value === WRITE_OWN) setWriting(true);
                else onChange({ kind: event.target.value });
              }}
            >
              {kindChoices(written, edge.kind).map((kind) => (
                <option key={kind} value={kind}>
                  {edgeKindLabel(kind)}
                </option>
              ))}
              <option value={WRITE_OWN}>自己写一个…</option>
            </select>
          )}
          <EdgeLabelField value={edge.label} onCommit={(label) => onChange({ label })} />
          <button type="button" aria-label="删除连线" title="删除连线" onClick={onDelete}>
            ×
          </button>
        </div>
      )}
    </>
  );
}
