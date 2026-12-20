import { useState, type SyntheticEvent } from 'react';
import { Badge, type BadgeTone } from '../../ui';
import {
  deleteField,
  deleteGroup,
  facetValues,
  fieldLabel,
  movePositions,
  rowBudgetExceeded,
  saveField,
  saveGroup,
  type CustomFieldSchema,
  type FieldDefinition,
  type FieldDisplayMode,
  type FieldOption,
  type FieldRuleMode,
  type FieldValueType,
} from '../custom-fields';
import type { LibraryPaper } from '../library-state';
import { groupOf, type TabProps } from './shared';

const TYPE_LABEL: Record<FieldValueType, string> = {
  single_select: '单选',
  multi_select: '多选',
  text: '文本',
  number: '数字',
};
const DISPLAY_LABEL: Record<FieldDisplayMode, string> = {
  hidden: '隐藏',
  detail_only: '仅在详情中显示',
  row_meta: '行内文字（接在刊名后）',
  row_badge: '行内徽章',
};
const TONE_LABEL: Record<BadgeTone, string> = {
  neutral: '灰',
  accent: '主色',
  ok: '绿',
  warn: '黄',
  danger: '红',
  info: '蓝',
  purple: '紫',
};

/** The server takes positions up to 100000; past that, new items share the last place. */
const nextPosition = (items: readonly { position: number }[]) =>
  Math.min(Math.max(-1, ...items.map((item) => item.position)) + 1, 100_000);

export function FieldsTab({
  schema,
  papers,
  busy,
  mutate,
  say,
}: TabProps & { papers: LibraryPaper[] }) {
  const { groups, fields, limits } = schema;
  const known = new Set(groups.map((group) => group.key));
  const custom = fields.filter((field) => !field.is_system).length;
  const [newGroup, setNewGroup] = useState('');
  const [deleting, setDeleting] = useState<string | null>(null);
  /** The field whose editor is open; '' = the new-field form. Closed editors are not rendered. */
  const [open, setOpen] = useState<string | null>(null);
  const toggle = (key: string) => (event: SyntheticEvent<HTMLDetailsElement>) => {
    const isOpen = event.currentTarget.open;
    setOpen((current) => (isOpen ? key : current === key ? null : current));
  };
  const editGroup = (group: CustomFieldSchema['groups'][number], change: object) =>
    mutate((version) => saveGroup(version, { ...group, ...change }, group.key), false);
  /** Saves `items` one after another, each on the version the previous save returned. */
  const saveInTurn = <T,>(
    items: T[],
    save: (version: number, item: T) => Promise<CustomFieldSchema>,
  ) =>
    mutate(async (version) => {
      let next: CustomFieldSchema | undefined;
      for (const item of items) next = await save(next?.version ?? version, item);
      return next;
    }, false);
  const move = (index: number, delta: number) =>
    saveInTurn(movePositions(groups, index, delta), (version, group) =>
      saveGroup(version, group, group.key),
    );
  // Fields swap with their neighbour in the group; positions are renumbered over all fields.
  const moveField = (field: FieldDefinition, neighbour: FieldDefinition) => {
    const from = fields.indexOf(field);
    return saveInTurn(
      movePositions(fields, from, fields.indexOf(neighbour) - from),
      (version, item) => saveField(version, item, item.key),
    );
  };
  const editor = (field: FieldDefinition | null) => (
    <FieldEditor
      key={schema.version}
      field={field}
      schema={schema}
      papers={papers}
      busy={busy}
      mutate={mutate}
      say={say}
    />
  );

  const fieldItem = (field: FieldDefinition, index: number, siblings: FieldDefinition[]) => (
    <div key={field.key} className="custom-field-row">
      <details
        name="custom-field-editor"
        className="custom-field-item"
        onToggle={toggle(field.key)}
      >
        <summary>
          <strong>{fieldLabel(field)}</strong>
          <Badge tone={field.is_system ? 'info' : 'neutral'}>{TYPE_LABEL[field.value_type]}</Badge>
          <small>
            {[
              DISPLAY_LABEL[field.display_mode],
              field.rule_mode === 'lookup_with_override' ? `期刊映射 ${field.rule_count} 条` : '',
              field.value_count ? `手动值 ${field.value_count} 篇` : '',
            ]
              .filter(Boolean)
              .join(' · ')}
          </small>
          {field.archived && <Badge tone="warn">已归档</Badge>}
        </summary>
        {open === field.key && editor(field)}
      </details>
      <span className="custom-field-moves">
        <button
          type="button"
          className="text-button"
          aria-label={`上移字段「${fieldLabel(field)}」`}
          disabled={busy || index === 0}
          onClick={() => void moveField(field, siblings[index - 1])}
        >
          ↑
        </button>
        <button
          type="button"
          className="text-button"
          aria-label={`下移字段「${fieldLabel(field)}」`}
          disabled={busy || index === siblings.length - 1}
          onClick={() => void moveField(field, siblings[index + 1])}
        >
          ↓
        </button>
      </span>
    </div>
  );

  return (
    <div className="custom-fields-pane">
      <section className="custom-fields-section">
        <h3 className="custom-fields-group-title">未分组</h3>
        {fields.filter((field) => !groupOf(field, known)).map(fieldItem)}
      </section>
      {groups.map((group, index) => (
        <section key={group.key} className="custom-fields-section">
          <div className="custom-fields-group-head">
            <input
              key={group.name}
              className="custom-fields-group-name"
              aria-label={`分组「${group.name}」的名称`}
              defaultValue={group.name}
              maxLength={60}
              disabled={busy}
              onKeyDown={(event) => event.key === 'Enter' && event.currentTarget.blur()}
              onBlur={async (event) => {
                const input = event.currentTarget;
                const name = input.value.trim();
                if (name === group.name) return;
                if (!name || !(await editGroup(group, { name }))) input.value = group.name;
              }}
            />
            <button
              type="button"
              className="text-button"
              aria-label={`上移分组「${group.name}」`}
              disabled={busy || index === 0}
              onClick={() => void move(index, -1)}
            >
              ↑
            </button>
            <button
              type="button"
              className="text-button"
              aria-label={`下移分组「${group.name}」`}
              disabled={busy || index === groups.length - 1}
              onClick={() => void move(index, 1)}
            >
              ↓
            </button>
            <label className="custom-fields-check">
              <input
                type="checkbox"
                aria-label={`默认折叠分组「${group.name}」`}
                checked={group.collapsed_default}
                disabled={busy}
                onChange={(event) =>
                  void editGroup(group, { collapsed_default: event.target.checked })
                }
              />
              默认折叠
            </label>
            <button
              type="button"
              className="text-button custom-fields-end"
              disabled={busy}
              title="分组里的字段会移到「未分组」"
              aria-label={
                deleting === group.key
                  ? `确认删除分组「${group.name}」`
                  : `删除分组「${group.name}」`
              }
              onClick={() => {
                if (deleting !== group.key) return setDeleting(group.key);
                void mutate((version) => deleteGroup(version, group.key), false);
              }}
            >
              {deleting === group.key ? '确认删除分组' : '删除分组'}
            </button>
          </div>
          {fields.filter((field) => groupOf(field, known) === group.key).map(fieldItem)}
        </section>
      ))}
      <form
        className="custom-fields-bar"
        onSubmit={async (event) => {
          event.preventDefault();
          const name = newGroup.trim();
          const created = await mutate(
            (version) => saveGroup(version, { name, position: nextPosition(groups) }),
            false,
          );
          if (created) setNewGroup('');
        }}
      >
        <input
          className="custom-fields-group-name"
          aria-label="新分组名称"
          placeholder="新分组名称"
          maxLength={60}
          value={newGroup}
          disabled={busy || groups.length >= limits.max_groups}
          onChange={(event) => setNewGroup(event.target.value)}
        />
        <button
          className="button small"
          disabled={busy || !newGroup.trim() || groups.length >= limits.max_groups}
        >
          新建分组
        </button>
        <small className="custom-fields-end">
          分组 {groups.length} / {limits.max_groups} · 字段 {custom} / {limits.max_fields}
        </small>
      </form>
      {custom < limits.max_fields ? (
        <details
          name="custom-field-editor"
          className="custom-field-item is-new"
          onToggle={toggle('')}
        >
          <summary>＋ 新建字段</summary>
          {open === '' && editor(null)}
        </details>
      ) : (
        <p className="muted">
          已达 {limits.max_fields} 个字段的上限（含已归档），请先删除不用的字段。
        </p>
      )}
    </div>
  );
}

type OptionDraft = FieldOption & { id: string };
type FieldDraft = Omit<FieldDefinition, 'key' | 'options'> & { options: OptionDraft[] };
const NEW_FIELD: Omit<FieldDefinition, 'key'> = {
  label: '',
  group_key: null,
  value_type: 'single_select',
  allow_custom_values: false,
  options: [],
  display_mode: 'detail_only',
  sortable: false,
  filterable: true,
  rule_mode: 'manual',
  source_field: 'venue',
  is_system: false,
  position: 0,
  archived: false,
  rule_count: 0,
  value_count: 0,
};

/** One field's form; `field` null = a new one. Keyed by the schema version, so it resets after saves. */
function FieldEditor({
  field,
  schema,
  papers,
  busy,
  mutate,
  say,
}: Omit<TabProps, 'fail'> & { field: FieldDefinition | null; papers: LibraryPaper[] }) {
  const system = !!field?.is_system;
  const [draft, setDraft] = useState<FieldDraft>(() => {
    const base = field ?? NEW_FIELD;
    return { ...base, options: base.options.map((option) => ({ ...option, id: option.key })) };
  });
  const [deleting, setDeleting] = useState(false);
  const edit = (change: Partial<FieldDraft>) => setDraft((current) => ({ ...current, ...change }));
  const setOptions = (options: OptionDraft[]) => edit({ options });
  const moveOption = (index: number, delta: number) => {
    const options = [...draft.options];
    [options[index], options[index + delta]] = [options[index + delta], options[index]];
    setOptions(options);
  };
  const isSelect = draft.value_type === 'single_select' || draft.value_type === 'multi_select';
  const canSort = draft.value_type === 'single_select' || draft.value_type === 'number';
  // Archived fields do not count toward the row budget (the server agrees).
  const overBudget =
    !draft.archived && rowBudgetExceeded(schema.fields, field?.key ?? '', draft.display_mode);
  const usage = new Map(
    field ? facetValues(field, papers).map((facet) => [facet.key, facet.count]) : [],
  );
  const ready =
    !!draft.label.trim() &&
    (!isSelect || draft.options.every((option) => option.label.trim())) &&
    !overBudget;

  const save = () =>
    mutate(async (version) => {
      const label = draft.label.trim();
      const next = await saveField(
        version,
        {
          ...draft,
          label,
          sortable: canSort && draft.sortable,
          allow_custom_values: draft.value_type === 'multi_select' && draft.allow_custom_values,
          options: isSelect
            ? draft.options.map((option, order) => ({
                key: option.key,
                label: option.label.trim(),
                order,
                tone: option.tone,
              }))
            : [],
          position: field ? field.position : nextPosition(schema.fields),
        },
        field?.key,
      );
      const shown = field?.is_system ? fieldLabel(field) : label;
      say(field ? `已保存字段「${shown}」` : `已新建字段「${label}」`);
      return next;
    });

  return (
    <form
      className="custom-field-editor"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <label>
        名称
        <input
          required
          maxLength={60}
          value={system && field ? fieldLabel(field) : draft.label}
          disabled={busy || system}
          onChange={(event) => edit({ label: event.target.value })}
        />
      </label>
      <label>
        分组
        <select
          value={draft.group_key ?? ''}
          disabled={busy}
          onChange={(event) => edit({ group_key: event.target.value || null })}
        >
          <option value="">未分组</option>
          {schema.groups.map((group) => (
            <option key={group.key} value={group.key}>
              {group.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        类型
        <select
          value={draft.value_type}
          disabled={busy || !!field}
          title={field ? '字段建好后不能改类型' : undefined}
          onChange={(event) => edit({ value_type: event.target.value as FieldValueType })}
        >
          {Object.entries(TYPE_LABEL).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {!system && (
        <label>
          填写方式
          <select
            value={draft.rule_mode}
            disabled={busy}
            onChange={(event) => edit({ rule_mode: event.target.value as FieldRuleMode })}
          >
            <option value="manual">手动填写</option>
            <option value="lookup_with_override">期刊映射 + 可手动覆写</option>
          </select>
        </label>
      )}
      <label>
        显示位置
        <select
          value={draft.display_mode}
          disabled={busy}
          onChange={(event) => edit({ display_mode: event.target.value as FieldDisplayMode })}
        >
          {Object.entries(DISPLAY_LABEL).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        {draft.display_mode === 'hidden' && <small>不出现在列表、筛选、分组与排序中</small>}
      </label>
      {overBudget && (
        <p className="custom-fields-warn">
          行内最多显示 {schema.limits.max_row_fields}{' '}
          个字段（含「文献标签」），请先把其他字段改为仅在详情中显示
        </p>
      )}
      <div className="custom-fields-checks">
        {canSort && !system && (
          <label className="custom-fields-check">
            <input
              type="checkbox"
              checked={draft.sortable}
              disabled={busy}
              onChange={(event) => edit({ sortable: event.target.checked })}
            />
            可用于排序
          </label>
        )}
        <label className="custom-fields-check">
          <input
            type="checkbox"
            checked={draft.filterable}
            disabled={busy}
            onChange={(event) => edit({ filterable: event.target.checked })}
          />
          可用于筛选
        </label>
        {draft.value_type === 'multi_select' && !system && (
          <label className="custom-fields-check">
            <input
              type="checkbox"
              checked={draft.allow_custom_values}
              disabled={busy}
              onChange={(event) => edit({ allow_custom_values: event.target.checked })}
            />
            允许填写选项以外的值
          </label>
        )}
      </div>
      {isSelect && !system && (
        <fieldset className="custom-field-options" disabled={busy}>
          <legend>选项</legend>
          {/* An option without a name yet is called by its place in the list. */}
          <ol>
            {draft.options.map((option, index) => (
              <li key={option.id}>
                <input
                  aria-label={
                    option.label.trim()
                      ? `选项「${option.label}」的名称`
                      : `选项 ${index + 1} 的名称`
                  }
                  placeholder="选项名称"
                  required
                  maxLength={60}
                  value={option.label}
                  onChange={(event) =>
                    setOptions(
                      draft.options.map((item) =>
                        item.id === option.id ? { ...item, label: event.target.value } : item,
                      ),
                    )
                  }
                />
                <select
                  aria-label={
                    option.label.trim()
                      ? `选项「${option.label}」的颜色`
                      : `选项 ${index + 1} 的颜色`
                  }
                  value={option.tone}
                  onChange={(event) =>
                    setOptions(
                      draft.options.map((item) =>
                        item.id === option.id
                          ? { ...item, tone: event.target.value as BadgeTone }
                          : item,
                      ),
                    )
                  }
                >
                  {Object.entries(TONE_LABEL).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                <small>{usage.get(option.key) ? `${usage.get(option.key)} 篇` : ''}</small>
                <button
                  type="button"
                  className="text-button"
                  aria-label={
                    option.label.trim() ? `上移选项「${option.label}」` : `上移选项 ${index + 1}`
                  }
                  disabled={index === 0}
                  onClick={() => moveOption(index, -1)}
                >
                  ↑
                </button>
                <button
                  type="button"
                  className="text-button"
                  aria-label={
                    option.label.trim() ? `下移选项「${option.label}」` : `下移选项 ${index + 1}`
                  }
                  disabled={index === draft.options.length - 1}
                  onClick={() => moveOption(index, 1)}
                >
                  ↓
                </button>
                <button
                  type="button"
                  className="text-button"
                  aria-label={
                    option.label.trim() ? `删除选项「${option.label}」` : `删除选项 ${index + 1}`
                  }
                  onClick={() => setOptions(draft.options.filter((item) => item.id !== option.id))}
                >
                  ×
                </button>
              </li>
            ))}
          </ol>
          {draft.options.length < 200 && (
            <button
              type="button"
              className="text-button"
              onClick={() =>
                setOptions([
                  ...draft.options,
                  {
                    id: crypto.randomUUID(),
                    key: '',
                    label: '',
                    order: draft.options.length,
                    tone: 'neutral',
                  },
                ])
              }
            >
              ＋ 添加选项
            </button>
          )}
        </fieldset>
      )}
      {deleting && field && (
        <p className="custom-fields-warn">
          删除后，{field.value_count} 篇文献里的手动值和 {field.rule_count}{' '}
          条映射规则会一并删除，无法恢复。
        </p>
      )}
      <footer>
        {field && !system && (
          <button
            type="button"
            className="button danger"
            disabled={busy}
            onClick={() =>
              deleting
                ? void mutate((version) => deleteField(version, field.key))
                : setDeleting(true)
            }
          >
            {deleting ? '确认删除字段' : '删除字段…'}
          </button>
        )}
        {field && !system && (
          <button
            type="button"
            className="button"
            disabled={busy}
            title={field.archived ? undefined : '归档后字段从文献库隐藏，已填的值保留'}
            onClick={() =>
              void mutate((version) =>
                saveField(version, { ...field, archived: !field.archived }, field.key),
              )
            }
          >
            {field.archived ? '取消归档' : '归档'}
          </button>
        )}
        <button className="button primary" disabled={busy || !ready}>
          {field ? '保存字段' : '新建字段'}
        </button>
      </footer>
    </form>
  );
}
