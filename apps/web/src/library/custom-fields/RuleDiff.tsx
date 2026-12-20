import { useEffect, useState } from 'react';
import { ApiError } from '../../app/api';
import type { RuleConflict } from '../../app/library-contract';
import {
  displayValue,
  fetchCustomFieldSchema,
  saveRules,
  type CustomFieldSchema,
  type RuleLine,
} from '../custom-fields';
import '../custom-fields.css';
import { formatIssn } from './shared';

// The glyph is for the eye; screen readers hear the word.
export const opMark = (op: string) => (
  <>
    <span
      className={`custom-fields-op is-${op === '+' ? 'add' : op === '~' ? 'change' : 'remove'}`}
      aria-hidden="true"
    >
      {op === '-' ? '−' : op}
    </span>
    <span className="visually-hidden">
      {op === '+' ? '新增行' : op === '~' ? '修改行' : '删除行'}
    </span>
  </>
);

/** A rule table's + ~ - lines (what taking the other table would do), folded. */
export function RuleLines({
  lines,
  valueText,
}: {
  lines: RuleLine[];
  valueText: (value: unknown) => string;
}) {
  if (!lines.length) return null;
  return (
    <details>
      <summary>查看 {lines.length} 行</summary>
      <ul className="custom-fields-diff-lines">
        {lines.map((line, index) => (
          <li key={index}>
            {opMark(line.op)}
            {line.match_kind === 'issn'
              ? `ISSN「${formatIssn(line.pattern)}」`
              : `刊名「${line.pattern}」`}{' '}
            → {valueText(line.value)}
            {line.local_value !== undefined && <small>本地：{valueText(line.local_value)}</small>}
          </li>
        ))}
      </ul>
    </details>
  );
}

/**
 * The rule tables a backup import or a sync left as they were here because theirs differ:
 * each listed row by row, to keep or to swap whole for theirs. The swap is checked against the
 * version the merge left, so a table changed since is not overwritten; `onTaken` then reloads
 * the library, as the import or sync itself did.
 */
export function RuleConflicts({
  conflicts,
  version,
  onTaken,
}: {
  conflicts: RuleConflict[];
  version: number;
  onTaken: () => void;
}) {
  const [schema, setSchema] = useState<CustomFieldSchema | null>(null);
  const [shown, setShown] = useState(conflicts);
  const [base, setBase] = useState(version);
  const [chosen, setChosen] = useState<Record<string, 'local' | 'theirs'>>({});
  const [saving, setSaving] = useState('');
  const [error, setError] = useState('');
  if (shown !== conflicts) {
    // Another import or sync: its own tables, from its own version.
    setShown(conflicts);
    setBase(version);
    setChosen({});
    setError('');
  }

  useEffect(() => {
    // Only for showing option values by name (a new result may bring new options); without
    // it they show as stored.
    if (!conflicts.length) return;
    let current = true; // a late answer for an earlier result is dropped
    fetchCustomFieldSchema().then(
      (next) => current && setSchema(next),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [conflicts]);

  if (!conflicts.length) return null;

  async function takeTheirs(conflict: RuleConflict) {
    setSaving(conflict.field_key);
    setError('');
    try {
      const saved = await saveRules(base, conflict.field_key, {
        mode: 'replace',
        rules: conflict.rules,
      });
      setBase(saved.version);
      setChosen((current) => ({ ...current, [conflict.field_key]: 'theirs' }));
      onTaken();
    } catch (failure) {
      setError(
        failure instanceof ApiError && failure.status === 409
          ? '字段设置在这之后又改过，没有替换。重新导入或同步一次后再选。'
          : (failure as Error).message,
      );
    } finally {
      setSaving('');
    }
  }

  return (
    <div className="migration-result-box custom-fields-diff rule-conflicts">
      <strong>映射规则两边不同</strong>
      <p>先保留了本地的规则表。逐行看过后，可以整表换成对方的。</p>
      {conflicts.map((conflict) => {
        const field = schema?.fields.find((item) => item.key === conflict.field_key);
        const valueText = (value: unknown) => (field ? displayValue(field, value) : String(value));
        const done = chosen[conflict.field_key];
        return (
          <div
            key={conflict.field_key}
            className="custom-fields-rule-table"
            role="group"
            aria-label={`「${conflict.field_label}」的规则表`}
          >
            <p>
              <strong>{conflict.field_label}</strong>{' '}
              <small>
                本地 {conflict.local_count} 条 · 对方 {conflict.incoming_count} 条 · 新增{' '}
                {conflict.add} · 改动 {conflict.change} · 删除 {conflict.remove}
              </small>
            </p>
            <RuleLines lines={conflict.lines} valueText={valueText} />
            {done ? (
              <p>{done === 'theirs' ? '已换成对方的规则表' : '已保留本地的规则表'}</p>
            ) : (
              <div className="migration-card-actions">
                <button
                  type="button"
                  className="text-button"
                  disabled={!!saving}
                  onClick={() =>
                    setChosen((current) => ({ ...current, [conflict.field_key]: 'local' }))
                  }
                >
                  保留本地
                </button>
                <button
                  type="button"
                  className="text-button"
                  disabled={!!saving}
                  onClick={() => void takeTheirs(conflict)}
                >
                  {saving === conflict.field_key ? '正在替换…' : '换成对方的'}
                </button>
              </div>
            )}
          </div>
        );
      })}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
