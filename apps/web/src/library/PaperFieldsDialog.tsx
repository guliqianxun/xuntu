import { useState, type KeyboardEvent, type ReactNode } from 'react';
import {
  batchSetFields,
  fieldLabel,
  fieldSections,
  fieldValue,
  savePaperFields,
  useCustomFieldSchema,
  type BatchFieldMode,
  type CustomFieldSchema,
  type FieldDefinition,
  type FieldValueState,
} from './custom-fields';
import { LibraryDialog } from './LibraryDialog';
import type { LibraryPaper } from './library-state';
import './paper-fields-dialog.css';

const blank = (value: unknown) =>
  value == null || value === '' || (Array.isArray(value) && value.length === 0);
/** Same value, ignoring the order of a list. */
const same = (a: unknown, b: unknown) => {
  const plain = (value: unknown) =>
    blank(value) ? null : Array.isArray(value) ? value.map(String).sort() : value;
  return JSON.stringify(plain(a)) === JSON.stringify(plain(b));
};
const isLookup = (field: FieldDefinition) => field.rule_mode === 'lookup_with_override';

function provenance(state: FieldValueState | undefined): string {
  if (!state) return '';
  if (state.source === 'manual') return '已手动覆写';
  if (state.source === 'manual_clear') return '已手动清空';
  if (state.matched_by === 'issn') return '来自 ISSN 匹配';
  return state.matched_by === 'venue_alias' ? '来自期刊别名' : '来自刊名匹配';
}

/** The input for one field's value; `null` = no value. Plain function: no hooks inside. */
function fieldInput(
  field: FieldDefinition,
  value: unknown,
  set: (next: unknown) => void,
  label: string,
): ReactNode {
  const choices = [...field.options].sort((a, b) => a.order - b.order);
  if (field.value_type === 'single_select') {
    return (
      <select
        aria-label={label}
        value={typeof value === 'string' ? value : ''}
        onChange={(event) => set(event.target.value || null)}
      >
        <option value="">（未设置）</option>
        {choices.map((option) => (
          <option key={option.key} value={option.key}>
            {option.label}
          </option>
        ))}
      </select>
    );
  }
  if (field.value_type === 'multi_select') {
    const list = Array.isArray(value) ? value.map(String) : [];
    const toggle = (item: string) => {
      const next = list.includes(item) ? list.filter((entry) => entry !== item) : [...list, item];
      set(next.length ? next : null);
    };
    const checks = choices.length > 0 && (
      <div className="paper-field-checks">
        {choices.map((option) => (
          <label key={option.key}>
            <input
              type="checkbox"
              checked={list.includes(option.key)}
              onChange={() => toggle(option.key)}
            />
            <span>{option.label}</span>
          </label>
        ))}
      </div>
    );
    if (!field.allow_custom_values) return checks;
    // Typing an option's label or key picks that option, as the server does.
    const asOption = (item: string) =>
      choices.find((option) =>
        [option.label, option.key].some((text) => text.toLowerCase() === item.toLowerCase()),
      )?.key ?? item;
    const add = (input: HTMLInputElement) => {
      const typed = input.value.split(/[,，]/).map((item) => item.trim());
      input.value = '';
      const next = [...new Set([...list, ...typed.filter(Boolean).map(asOption)])];
      if (next.length > list.length) set(next);
    };
    const isOption = (item: string) => choices.some((option) => option.key === item);
    return (
      <>
        {checks}
        <div className="paper-field-tags">
          {list
            .filter((item) => !isOption(item))
            .map((item) => (
              <span key={item} className="active-filter-chip">
                <span>{item}</span>
                <button type="button" aria-label={`移除「${item}」`} onClick={() => toggle(item)}>
                  ×
                </button>
              </span>
            ))}
          <input
            aria-label={label}
            placeholder="输入后按回车或逗号添加"
            onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
              // Enter also confirms an IME composition: that one is not a new value.
              if (event.nativeEvent.isComposing) return;
              if (event.key === 'Enter' || event.key === ',' || event.key === '，') {
                event.preventDefault();
                add(event.currentTarget);
              }
            }}
            onBlur={(event) => add(event.currentTarget)}
          />
        </div>
      </>
    );
  }
  if (field.value_type === 'number') {
    return (
      <input
        type="number"
        step="any"
        aria-label={label}
        value={typeof value === 'number' ? value : ''}
        onChange={(event) => set(event.target.value === '' ? null : Number(event.target.value))}
      />
    );
  }
  return (
    <textarea
      rows={2}
      aria-label={label}
      value={typeof value === 'string' ? value : ''}
      onChange={(event) => set(event.target.value.trim() ? event.target.value : null)}
    />
  );
}

/** One paper's field values. `onSaved` runs after a successful save; the caller refetches papers. */
export function PaperFieldsDialog({
  paper,
  schema,
  onClose,
  onSaved,
}: {
  paper: LibraryPaper;
  schema: CustomFieldSchema;
  onClose: () => void;
  onSaved: () => void;
}) {
  // Only touched fields: a new value (null = clear on purpose) or 'reset' = back to the rules.
  const [drafts, setDrafts] = useState<Record<string, { value: unknown } | 'reset'>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const live = schema.fields.filter((field) => !field.archived);
  const hidden = live.filter((field) => field.display_mode === 'hidden');
  const sections = [
    ...fieldSections(
      live.filter((field) => field.display_mode !== 'hidden'),
      schema.groups,
    ).map(({ group, fields }) => ({
      key: group?.key ?? '',
      name: group?.name ?? '未分组',
      collapsed: Boolean(group?.collapsed_default),
      fields,
    })),
    // Group keys start with a letter, so this one cannot clash.
    ...(hidden.length
      ? [{ key: '__hidden__', name: '已隐藏的字段', collapsed: true, fields: hidden }]
      : []),
  ];

  const draft = (key: string, next: { value: unknown } | 'reset') =>
    setDrafts((current) => ({ ...current, [key]: next }));

  async function save() {
    const values: Record<string, unknown> = {};
    const reset: string[] = [];
    for (const [key, next] of Object.entries(drafts)) {
      if (next === 'reset') reset.push(key);
      else if (!same(next.value, fieldValue(paper, key))) values[key] = next.value;
    }
    if (!reset.length && !Object.keys(values).length) {
      onClose();
      return;
    }
    setBusy(true);
    setError('');
    try {
      await savePaperFields(paper.id, { values, reset });
      onSaved();
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function renderField(field: FieldDefinition) {
    const label = fieldLabel(field);
    const saved = paper.custom_fields?.[field.key];
    const pending = drafts[field.key];
    const value =
      pending === 'reset' ? null : pending ? pending.value : fieldValue(paper, field.key);
    const overridden = saved?.source === 'manual' || saved?.source === 'manual_clear';
    const changed =
      pending && pending !== 'reset' && !same(pending.value, fieldValue(paper, field.key));
    const clearing = changed && blank(pending.value);
    return (
      <div key={field.key} className="paper-field" role="group" aria-label={label}>
        <span className="paper-field-label">{label}</span>
        {fieldInput(field, value, (next) => draft(field.key, { value: next }), label)}
        <p className="paper-field-source">
          {pending === 'reset'
            ? '保存后恢复自动匹配'
            : clearing
              ? '保存后清空'
              : isLookup(field) && (changed ? '保存后改为手动填写' : provenance(saved))}
          {isLookup(field) && overridden && pending !== 'reset' && (
            <button type="button" className="text-button" onClick={() => draft(field.key, 'reset')}>
              恢复自动匹配
            </button>
          )}
          {!blank(value) && (
            <button
              type="button"
              className="text-button"
              onClick={() => draft(field.key, { value: null })}
            >
              清空
            </button>
          )}
        </p>
      </div>
    );
  }

  return (
    <LibraryDialog title="编辑字段" busy={busy} onClose={onClose} className="paper-fields-dialog">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <p className="muted">{paper.title}</p>
        {sections.map((section) => (
          // Not an accordion: every section not marked 默认折叠 starts open.
          <details key={section.key} open={!section.collapsed} className="paper-fields-section">
            <summary>{section.name}</summary>
            {section.fields.map(renderField)}
          </details>
        ))}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <footer>
          <button type="button" className="button" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="button primary" disabled={busy}>
            {busy ? '保存中…' : '保存'}
          </button>
        </footer>
      </form>
    </LibraryDialog>
  );
}

const MODE_LABELS: Record<BatchFieldMode, string> = {
  set: '设为',
  add: '添加',
  remove: '移除',
  clear: '清空',
  reset: '恢复自动匹配',
};

function batchModes(field: FieldDefinition): BatchFieldMode[] {
  return [
    'set',
    ...(field.value_type === 'multi_select' ? (['add', 'remove'] as const) : []),
    'clear',
    ...(isLookup(field) ? (['reset'] as const) : []),
  ];
}

/** One field for many papers. `onSaved(updated)` gets the server's count of changed papers. */
export function BatchFieldsDialog({
  papers,
  schema,
  onClose,
  onSaved,
}: {
  papers: LibraryPaper[];
  schema: CustomFieldSchema;
  onClose: () => void;
  onSaved: (updated: number) => void;
}) {
  const live = schema.fields.filter((field) => !field.archived);
  const [fieldKey, setFieldKey] = useState(live[0]?.key ?? '');
  const [mode, setMode] = useState<BatchFieldMode>('set');
  const [value, setValue] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const field = live.find((item) => item.key === fieldKey);
  const needsValue = mode === 'set' || mode === 'add' || mode === 'remove';
  const ready = Boolean(field) && papers.length > 0 && !(needsValue && blank(value));

  async function apply() {
    if (!field) return;
    setBusy(true);
    setError('');
    let updated = 0;
    try {
      const ids = papers.map((paper) => paper.id);
      // The server takes at most `max_batch` papers per request.
      for (let at = 0; at < ids.length; at += schema.limits.max_batch) {
        const result = await batchSetFields({
          paper_ids: ids.slice(at, at + schema.limits.max_batch),
          field_key: field.key,
          mode,
          ...(needsValue ? { value } : {}),
        });
        updated += result.updated;
      }
      onSaved(updated);
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
      // Batches already sent did change papers: let the list show them.
      if (updated) onSaved(updated);
    } finally {
      setBusy(false);
    }
  }

  return (
    <LibraryDialog
      title="批量设置字段"
      busy={busy}
      onClose={onClose}
      className="paper-fields-dialog"
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void apply();
        }}
      >
        <p className="muted">已选 {papers.length} 篇文献</p>
        <label>
          字段
          <select
            value={fieldKey}
            onChange={(event) => {
              setFieldKey(event.target.value);
              setMode('set');
              setValue(null);
            }}
          >
            {live.map((item) => (
              <option key={item.key} value={item.key}>
                {fieldLabel(item)}
              </option>
            ))}
          </select>
        </label>
        {field && (
          <label>
            操作
            <select
              value={mode}
              onChange={(event) => setMode(event.target.value as BatchFieldMode)}
            >
              {batchModes(field).map((item) => (
                <option key={item} value={item}>
                  {MODE_LABELS[item]}
                </option>
              ))}
            </select>
          </label>
        )}
        {field && needsValue && (
          <div className="paper-field" role="group" aria-label="值">
            <span className="paper-field-label">值</span>
            {fieldInput(field, value, setValue, fieldLabel(field))}
          </div>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <footer>
          <button type="button" className="button" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="button primary" disabled={busy || !ready}>
            {busy ? '处理中…' : '应用'}
          </button>
        </footer>
      </form>
    </LibraryDialog>
  );
}

/** The reader's 「字段」 button: the open paper's fields, saved straight to the library. */
export function PaperFieldsButton({
  paper,
  onSaved,
}: {
  paper: LibraryPaper;
  onSaved: () => void;
}) {
  const schema = useCustomFieldSchema();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className="button small reader-organize-btn"
        disabled={!schema}
        onClick={() => setOpen(true)}
      >
        字段
      </button>
      {open && schema && (
        <PaperFieldsDialog
          paper={paper}
          schema={schema}
          onClose={() => setOpen(false)}
          onSaved={onSaved}
        />
      )}
    </>
  );
}
