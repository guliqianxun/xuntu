import type { ReactNode } from 'react';
import { ReaderIcon } from '../reader/ReaderIcon';
import {
  ARGUMENT_NOTE_KINDS,
  COMPARISON_FIELDS,
  FRAMEWORK_ATTRIBUTIONS,
  type ArgumentNote,
  type FrameworkComparison,
  type FrameworkAttribution,
  type ReadingGuide,
  type ReadingSource,
} from './reading-guide';
import { updateArgumentNote, updateArgumentComparison } from './reading-graph';

type Props = {
  guide: ReadingGuide;
  note?: ArgumentNote;
  comparison?: FrameworkComparison;
  disabled: boolean;
  onChange: (guide: ReadingGuide) => void;
  onOpenFramework: () => void;
  sourceLinks: (key: string, fallback?: ReadingSource[], label?: string) => ReactNode;
};
export function ArgumentGraphInspector({
  guide,
  note,
  comparison,
  disabled,
  onChange,
  onOpenFramework,
  sourceLinks,
}: Props) {
  const item = note || comparison;
  if (!item) return null;
  function attribution(value: FrameworkAttribution) {
    if (note) onChange(updateArgumentNote(guide, note.id, { attribution: value }));
    else if (comparison)
      onChange(updateArgumentComparison(guide, comparison.id, { attribution: value }));
  }
  return (
    <div className="argument-graph-inspector">
      <div className="reading-section-heading">
        <h4>
          {note
            ? ARGUMENT_NOTE_KINDS[note.kind]
            : `比较 · ${comparison?.dimension || '未命名比较'}`}
        </h4>
        <button
          className="reader-icon-button"
          aria-label="在框架中查看"
          title="在框架中查看"
          onClick={onOpenFramework}
        >
          <ReaderIcon name="previous" />
        </button>
      </div>
      <label>
        判断性质
        <select
          aria-label="论证判断性质"
          value={item.attribution}
          disabled={disabled}
          onChange={(e) => attribution(e.target.value as FrameworkAttribution)}
        >
          {Object.entries(FRAMEWORK_ATTRIBUTIONS).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {note && (
        <>
          <label>
            论证作用
            <select
              aria-label="论证作用"
              value={note.kind}
              disabled={disabled}
              onChange={(e) =>
                onChange(
                  updateArgumentNote(guide, note.id, {
                    kind: e.target.value as ArgumentNote['kind'],
                  }),
                )
              }
            >
              {Object.entries(ARGUMENT_NOTE_KINDS).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            论证内容
            <textarea
              aria-label="图中论证内容"
              value={note.text}
              disabled={disabled}
              onChange={(e) =>
                onChange(updateArgumentNote(guide, note.id, { text: e.target.value }))
              }
            />
          </label>
          {sourceLinks(`argument-note:${note.id}`, [], ARGUMENT_NOTE_KINDS[note.kind])}
        </>
      )}
      {comparison && (
        <>
          <label>
            比较维度
            <input
              aria-label="图中比较维度"
              value={comparison.dimension}
              disabled={disabled}
              onChange={(e) =>
                onChange(
                  updateArgumentComparison(guide, comparison.id, { dimension: e.target.value }),
                )
              }
            />
          </label>
          {sourceLinks(`framework-compare:${comparison.id}`, [], '比较依据')}
          {COMPARISON_FIELDS.map(({ key, label, hint }) => (
            <div key={key}>
              <label>
                {label}
                <textarea
                  aria-label={`图中${label}`}
                  placeholder={hint}
                  value={comparison[key]}
                  disabled={disabled}
                  onChange={(e) =>
                    onChange(
                      updateArgumentComparison(guide, comparison.id, { [key]: e.target.value }),
                    )
                  }
                />
              </label>
              {sourceLinks(
                `framework-compare:${comparison.id}:${key}`,
                [],
                `${comparison.dimension} · ${label}`,
              )}
            </div>
          ))}
        </>
      )}
      <button
        className="reading-link"
        disabled={disabled}
        onClick={() => {
          if (note) onChange(updateArgumentNote(guide, note.id, { claimId: undefined }));
          else if (comparison)
            onChange(updateArgumentComparison(guide, comparison.id, { claimId: undefined }));
        }}
      >
        解除论点关联
      </button>
    </div>
  );
}
