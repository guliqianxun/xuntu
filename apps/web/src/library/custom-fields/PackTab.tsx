import { useRef, useState } from 'react';
import { serverText } from '../../app/i18n';
import {
  PACK_CLIPBOARD_LIMIT,
  displayValue,
  exportPack,
  fitsClipboard,
  importPack,
  packDiffSummary,
  previewPack,
  type CustomFieldSchema,
  type FieldPack,
  type PackDiff,
  type RuleResolution,
} from '../custom-fields';
import { opMark, RuleLines } from './RuleDiff';
import { groupOf, type TabProps } from './shared';

type Incoming = { pack: FieldPack; diff: PackDiff };

export function PackTab({ schema, busy, mutate, fail, say }: TabProps) {
  const { groups } = schema;
  const known = new Set(groups.map((group) => group.key));
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(new Set());
  const [includeAliases, setIncludeAliases] = useState(true);
  const [includeRules, setIncludeRules] = useState(true);
  const [name, setName] = useState('');
  const [exporting, setExporting] = useState(false);
  const [incoming, setIncoming] = useState<Incoming | null>(null);
  const [resolution, setResolution] = useState<Record<string, RuleResolution>>({});
  const [pasted, setPasted] = useState('');
  const [dragActive, setDragActive] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const latest = useRef(0);
  const previewed = useRef('');

  const fieldKeys = schema.fields
    .filter((field) => !field.is_system && !field.archived && !skipped.has(groupOf(field, known)))
    .map((field) => field.key);
  const canExport = !!name.trim() && (fieldKeys.length > 0 || includeAliases) && !exporting;
  const flip = (key: string) =>
    setSkipped((current) => {
      const next = new Set(current);
      if (!next.delete(key)) next.add(key);
      return next;
    });

  async function build() {
    setExporting(true);
    say('');
    try {
      const pack = await exportPack({
        group_keys: groups.filter((group) => !skipped.has(group.key)).map((group) => group.key),
        field_keys: fieldKeys,
        include_aliases: includeAliases,
        include_rules: includeRules,
        meta: { name: name.trim() },
      });
      return JSON.stringify(pack, null, 2);
    } catch (failure) {
      fail(failure);
      return null;
    } finally {
      setExporting(false);
    }
  }
  async function download() {
    const text = await build();
    if (text === null) return;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
    link.download = `${name.trim()}.xuntu-fields.json`;
    link.click();
    URL.revokeObjectURL(link.href);
  }
  async function copy() {
    const text = await build();
    if (text === null) return;
    if (!fitsClipboard(text)) {
      fail(new Error(`分享包超过 ${PACK_CLIPBOARD_LIMIT / 1024} KB，请下载文件分享`));
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      say('已复制分享包 JSON');
    } catch (failure) {
      fail(failure);
    }
  }

  async function preview(raw: string) {
    const text = raw.replace(/^\uFEFF/, '').trim();
    if (!text) return;
    const ticket = ++latest.current;
    previewed.current = text;
    setIncoming(null);
    say('');
    try {
      const diff = await previewPack(text);
      if (ticket !== latest.current) return;
      setIncoming({ pack: JSON.parse(text) as FieldPack, diff });
      setResolution(
        Object.fromEntries(
          diff.rules
            .filter((table) => table.conflict)
            .map((table) => [table.field_key, 'keep_local']),
        ),
      );
    } catch (failure) {
      if (ticket === latest.current) fail(failure);
    }
  }
  const previewFile = (file: File | undefined) => {
    if (!file) return;
    setPasted('');
    file.text().then(preview, fail);
  };
  async function runImport() {
    if (!incoming) return;
    const result = await mutate((version) => importPack(version, incoming.pack, resolution));
    if (!result) return;
    const outcomes = Object.values(result.rules);
    const taken = outcomes.filter((item) => item === 'added' || item === 'replaced').length;
    const kept = outcomes.filter((item) => item === 'kept').length;
    setIncoming(null);
    setPasted('');
    say(
      `已导入：新增 ${result.groups_added} 个分组、${result.fields_added} 个字段，更新 ${result.fields_updated} 个字段，新增 ${result.aliases_added} 条期刊别名；采用传入规则表 ${taken} 个，保留本地 ${kept} 个`,
    );
  }

  return (
    <div className="custom-fields-pack">
      <section className="custom-fields-pane">
        <h3>导出</h3>
        <label className="custom-fields-labelled">
          分享包名称
          <input
            value={name}
            maxLength={60}
            placeholder="例如：遥感期刊分区"
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <div className="custom-fields-checks" role="group" aria-label="导出哪些分组">
          <label className="custom-fields-check">
            <input type="checkbox" checked={!skipped.has('')} onChange={() => flip('')} />
            未分组字段
          </label>
          {groups.map((group) => (
            <label key={group.key} className="custom-fields-check">
              <input
                type="checkbox"
                checked={!skipped.has(group.key)}
                onChange={() => flip(group.key)}
              />
              {group.name}
            </label>
          ))}
        </div>
        <div className="custom-fields-checks">
          <label className="custom-fields-check">
            <input
              type="checkbox"
              checked={includeAliases}
              onChange={(event) => setIncludeAliases(event.target.checked)}
            />
            包含期刊别名（{schema.alias_count} 条）
          </label>
          <label className="custom-fields-check">
            <input
              type="checkbox"
              checked={includeRules}
              onChange={(event) => setIncludeRules(event.target.checked)}
            />
            包含映射规则
          </label>
        </div>
        <small className="muted">
          分享包只含字段、选项、期刊别名与映射规则，不含任何文献、笔记或设置。
        </small>
        <div className="custom-fields-bar">
          <button
            type="button"
            className="button"
            disabled={!canExport}
            onClick={() => void download()}
          >
            下载 .xuntu-fields.json
          </button>
          <button
            type="button"
            className="button"
            disabled={!canExport}
            title={`不超过 ${PACK_CLIPBOARD_LIMIT / 1024} KB 时可复制`}
            onClick={() => void copy()}
          >
            复制 JSON
          </button>
        </div>
      </section>
      <section className="custom-fields-pane">
        <h3>导入</h3>
        <input
          ref={fileInput}
          type="file"
          accept=".json,application/json"
          hidden
          onChange={(event) => {
            previewFile(event.target.files?.[0]);
            event.target.value = '';
          }}
        />
        <div
          className={`custom-fields-drop${dragActive ? ' is-drag-active' : ''}`}
          onDragOver={(event) => {
            event.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragActive(false);
            previewFile(event.dataTransfer.files?.[0]);
          }}
        >
          <button
            type="button"
            className="button small"
            disabled={busy}
            onClick={() => fileInput.current?.click()}
          >
            选择文件
          </button>
          <button
            type="button"
            className="button small"
            disabled={busy}
            onClick={() =>
              navigator.clipboard.readText().then(
                (text) => {
                  setPasted(text);
                  void preview(text);
                },
                () => fail(new Error('无法读取剪贴板，请把 JSON 直接粘贴到下方')),
              )
            }
          >
            从剪贴板导入
          </button>
          <small>或把 .xuntu-fields.json 拖到这里</small>
        </div>
        <textarea
          rows={3}
          aria-label="粘贴分享包 JSON"
          placeholder="也可以把分享包 JSON 粘贴到这里"
          value={pasted}
          onChange={(event) => setPasted(event.target.value)}
          onPaste={(event) => {
            // Into an empty box the paste is the whole pack: preview it at once.
            if (!pasted.trim()) void preview(event.clipboardData.getData('text'));
          }}
          onBlur={() => {
            if (pasted.trim() && pasted.trim() !== previewed.current) void preview(pasted);
          }}
        />
        {incoming && (
          <PackDiffView
            incoming={incoming}
            schema={schema}
            resolution={resolution}
            onResolve={(key, value) => setResolution((current) => ({ ...current, [key]: value }))}
          />
        )}
        {incoming && (
          <footer>
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={() => {
                latest.current += 1;
                setIncoming(null);
              }}
            >
              取消
            </button>
            <button
              type="button"
              className="button primary"
              disabled={busy || incoming.diff.errors.length > 0}
              onClick={() => void runImport()}
            >
              导入
            </button>
          </footer>
        )}
      </section>
    </div>
  );
}

/** `exported_at` as a date: the server passes an ISO string or a Unix time through unchecked. */
function exportedOn(value: unknown): string {
  if (typeof value === 'string') return value.slice(0, 10);
  if (typeof value !== 'number') return '';
  const date = new Date(value * 1000);
  return Number.isNaN(date.getTime()) ? '' : date.toISOString().slice(0, 10);
}

function PackDiffView({
  incoming: { pack, diff },
  schema,
  resolution,
  onResolve,
}: {
  incoming: Incoming;
  schema: CustomFieldSchema;
  resolution: Record<string, RuleResolution>;
  onResolve: (fieldKey: string, value: RuleResolution) => void;
}) {
  const summary = packDiffSummary(diff);
  // Rules name the pack's option keys; fall back to the local field, then the raw value.
  const valueText = (fieldKey: string, value: unknown) => {
    const field = [...pack.fields, ...schema.fields].find((item) => item.key === fieldKey);
    return field ? displayValue(field, value) : String(value);
  };
  const changedGroups = diff.groups.filter((group) => group.op !== '=');
  const changedFields = diff.fields.filter((field) => field.op !== '=');
  return (
    <div className="custom-fields-preview custom-fields-diff">
      <p>
        <strong>{diff.meta.name}</strong>
        {[diff.meta.author, diff.meta.pack_version, exportedOn(diff.meta.exported_at)]
          .filter(Boolean)
          .map((item) => ` · ${item}`)
          .join('')}
      </p>
      {diff.meta.description && <p className="muted">{diff.meta.description}</p>}
      {diff.meta.license_note && <small>{diff.meta.license_note}</small>}
      {diff.errors.length > 0 && (
        <div className="error" role="alert">
          {diff.errors.map((item) => (
            <p key={item}>{serverText(item)}</p>
          ))}
        </div>
      )}
      <h4>
        分组{' '}
        <small>
          新增 {summary.groups.add} · 改动 {summary.groups.change} · 相同 {summary.groups.same}
        </small>
      </h4>
      {changedGroups.length > 0 && (
        <ul className="custom-fields-diff-lines">
          {changedGroups.map((group) => (
            <li key={group.key}>
              {opMark(group.op)}
              {group.name}
              {group.local_name && group.local_name !== group.name && (
                <small>本地叫「{group.local_name}」</small>
              )}
            </li>
          ))}
        </ul>
      )}
      <h4>
        字段{' '}
        <small>
          新增 {summary.fields.add} · 改动 {summary.fields.change} · 相同 {summary.fields.same}
        </small>
      </h4>
      {changedFields.length > 0 && (
        <ul className="custom-fields-diff-lines">
          {changedFields.map((field) => (
            <li key={field.key}>
              {opMark(field.op)}
              {field.label}
              {field.changes.length > 0 && (
                <small>{field.changes.map(serverText).join('；')}</small>
              )}
            </li>
          ))}
        </ul>
      )}
      <h4>
        期刊别名{' '}
        <small>
          新增 {diff.aliases.add} · 相同 {diff.aliases.same} · 与本地不同 {diff.aliases.differ}
          （保留本地）
        </small>
      </h4>
      {diff.aliases.lines.length > 0 && (
        <details>
          <summary>查看 {diff.aliases.lines.length} 行</summary>
          <ul className="custom-fields-diff-lines">
            {diff.aliases.lines.map((line, index) => (
              <li key={index}>
                {opMark(line.op)}
                {line.alias} → {line.canonical_venue}
                {line.local_canonical_venue && <small>本地：{line.local_canonical_venue}</small>}
              </li>
            ))}
          </ul>
        </details>
      )}
      <h4>映射规则</h4>
      {diff.rules.length === 0 && <p className="muted">分享包不含映射规则。</p>}
      {diff.rules.map((table) => {
        const estimate = diff.estimated_matches[table.field_key] ?? 0;
        return (
          <div key={table.field_key} className="custom-fields-rule-table">
            <p>
              <strong>{table.label}</strong>{' '}
              <small>
                {[
                  `本地 ${table.local_count} 条 → 传入 ${table.incoming_count} 条`,
                  `新增 ${table.add} · 改动 ${table.change} · 删除 ${table.remove}`,
                  table.conflict ? '' : `预计命中 ${estimate} 篇`,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </small>
            </p>
            {table.conflict && (
              <div
                className="custom-fields-checks"
                role="radiogroup"
                aria-label={`「${table.label}」的规则表`}
              >
                <label className="custom-fields-check">
                  <input
                    type="radio"
                    name={`custom-fields-rules-${table.field_key}`}
                    checked={resolution[table.field_key] !== 'use_incoming'}
                    onChange={() => onResolve(table.field_key, 'keep_local')}
                  />
                  保留本地规则表
                </label>
                <label className="custom-fields-check">
                  <input
                    type="radio"
                    name={`custom-fields-rules-${table.field_key}`}
                    checked={resolution[table.field_key] === 'use_incoming'}
                    onChange={() => onResolve(table.field_key, 'use_incoming')}
                  />
                  采用传入规则表（预计命中 {estimate} 篇）
                </label>
              </div>
            )}
            <RuleLines
              lines={table.lines}
              valueText={(value) => valueText(table.field_key, value)}
            />
          </div>
        );
      })}
    </div>
  );
}
