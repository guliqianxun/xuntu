import { useEffect, useRef, useState } from 'react';
import { serverText } from '../../app/i18n';
import {
  deleteAlias,
  displayValue,
  fetchAliases,
  fetchRules,
  fieldLabel,
  previewRules,
  rulesFileChange,
  saveAliases,
  saveRules,
  type LookupRule,
  type MatchKind,
  type RulesPreview,
  type VenueAlias,
} from '../custom-fields';
import { formatIssn, importAliasesCsv, type TabProps } from './shared';

const ALIAS_SOURCE: Record<VenueAlias['source'], string> = {
  manual: '手动',
  pack: '分享包',
  import: '导入',
};
const ALIAS_PAGE = 200;
const ruleText = (rule: LookupRule) =>
  rule.match_kind === 'issn' ? `ISSN ${formatIssn(rule.match_key_norm)}` : rule.pattern;

type RuleFile = { name: string; text: string };
type RuleMode = 'upsert' | 'replace';

export function VenuesTab({ schema, busy, mutate, fail, say }: TabProps) {
  const lookups = schema.fields.filter(
    (field) => !field.archived && field.rule_mode === 'lookup_with_override',
  );
  const [chosen, setChosen] = useState('');
  const field = lookups.find((item) => item.key === chosen) ?? lookups[0];
  const fieldKey = field?.key ?? '';
  const [current, setCurrent] = useState<{ key: string; preview: RulesPreview } | null>(null);
  const [file, setFile] = useState<RuleFile | null>(null);
  const [mode, setMode] = useState<RuleMode>('upsert');
  const [candidate, setCandidate] = useState<RulesPreview | null>(null);
  const [merging, setMerging] = useState<string | null>(null);
  const [aliasesOpen, setAliasesOpen] = useState(false);
  const [aliases, setAliases] = useState<VenueAlias[] | null>(null);
  const [aliasQuery, setAliasQuery] = useState('');
  const [rulesOpen, setRulesOpen] = useState(false);
  const [rules, setRules] = useState<{ key: string; rules: LookupRule[] } | null>(null);
  const [ruleQuery, setRuleQuery] = useState('');
  const fileInput = useRef<HTMLInputElement>(null);
  const aliasFile = useRef<HTMLInputElement>(null);
  const latest = useRef(0);

  // The current table's reach and its unmatched venues, again after every schema change.
  useEffect(() => {
    if (!fieldKey) return;
    let live = true;
    previewRules(fieldKey, { mode: 'upsert' }).then(
      (preview) => live && setCurrent({ key: fieldKey, preview }),
      (failure) => live && fail(failure),
    );
    return () => {
      live = false;
    };
  }, [fieldKey, schema.version, fail]);

  useEffect(() => {
    if (!rulesOpen || !fieldKey) return;
    let live = true;
    fetchRules(fieldKey).then(
      (result) => live && setRules({ key: fieldKey, rules: result.rules }),
      (failure) => live && fail(failure),
    );
    return () => {
      live = false;
    };
  }, [rulesOpen, fieldKey, schema.version, fail]);

  useEffect(() => {
    if (!aliasesOpen) return;
    let live = true;
    fetchAliases().then(
      (result) => live && setAliases(result.aliases),
      (failure) => live && fail(failure),
    );
    return () => {
      live = false;
    };
  }, [aliasesOpen, schema.version, fail]);

  async function previewFile(next: RuleFile, nextMode: RuleMode) {
    const ticket = ++latest.current;
    setFile(next);
    setMode(nextMode);
    setCandidate(null);
    say('');
    try {
      const preview = await previewRules(fieldKey, rulesFileChange(next.name, next.text, nextMode));
      if (ticket === latest.current) setCandidate(preview);
    } catch (failure) {
      if (ticket !== latest.current) return;
      setFile(null);
      fail(failure);
    }
  }
  const dropFile = () => {
    latest.current += 1;
    setFile(null);
    setCandidate(null);
  };
  async function apply() {
    if (!file) return;
    const result = await mutate((version) =>
      saveRules(version, fieldKey, rulesFileChange(file.name, file.text, mode)),
    );
    if (!result) return;
    dropFile();
    say(`规则表已更新，共 ${result.count} 条`);
  }
  async function merge(venue: string, canonical: string, issn: string) {
    const result = await mutate((version) =>
      saveAliases(version, [{ alias: venue, canonical_venue: canonical, issn: issn || undefined }]),
    );
    if (!result) return;
    setMerging(null);
    say(`已把「${venue}」归并到「${canonical}」`);
  }
  const changeRule = (mode: 'upsert' | 'delete', rule: Omit<LookupRule, 'match_key_norm'>) =>
    mutate((version) =>
      saveRules(version, fieldKey, {
        mode,
        rules: [{ match_kind: rule.match_kind, pattern: rule.pattern, value: rule.value }],
      }),
    );
  async function importAliases(text: string) {
    const result = await mutate((version) => importAliasesCsv(version, text));
    if (result) say(`期刊别名表已更新，共 ${result.count} 条`);
  }

  const preview = current?.key === fieldKey ? current.preview : null;
  const query = aliasQuery.trim().toLowerCase();
  const foundAliases = (aliases ?? []).filter(
    (alias) =>
      !query ||
      `${alias.alias_norm} ${alias.canonical_venue} ${alias.issn} ${formatIssn(alias.issn)}`
        .toLowerCase()
        .includes(query),
  );
  const shownRules = rules?.key === fieldKey ? rules.rules : null;
  const ruleNeedle = ruleQuery.trim().toLowerCase();
  const foundRules = (shownRules ?? []).filter(
    (rule) =>
      !ruleNeedle ||
      `${rule.pattern} ${ruleText(rule)} ${field ? displayValue(field, rule.value) : ''}`
        .toLowerCase()
        .includes(ruleNeedle),
  );

  return (
    <div className="custom-fields-pane">
      {field ? (
        <>
          <div className="custom-fields-bar">
            <label className="custom-fields-inline">
              映射字段
              <select
                value={fieldKey}
                disabled={busy}
                onChange={(event) => {
                  setChosen(event.target.value);
                  setMerging(null);
                  dropFile();
                }}
              >
                {lookups.map((item) => (
                  <option key={item.key} value={item.key}>
                    {fieldLabel(item)}
                  </option>
                ))}
              </select>
            </label>
            <small>
              {[
                `规则 ${field.rule_count} 条`,
                preview ? `当前命中 ${preview.matched} / ${preview.total_papers} 篇` : '',
              ]
                .filter(Boolean)
                .join(' · ')}
            </small>
            <input
              ref={fileInput}
              type="file"
              accept=".csv,.json,text/csv,application/json"
              hidden
              onChange={async (event) => {
                const chosenFile = event.target.files?.[0];
                event.target.value = '';
                if (chosenFile) {
                  void previewFile({ name: chosenFile.name, text: await chosenFile.text() }, mode);
                }
              }}
            />
            <button
              type="button"
              className="button small custom-fields-end"
              disabled={busy}
              onClick={() => fileInput.current?.click()}
            >
              导入规则表…
            </button>
          </div>
          <p className="muted">
            CSV 要有表头：issn / eissn、venue（或「刊名」「期刊」）与 value（或「分区」）；JSON 为{' '}
            <code>{'{"rules": [...]}'}</code> 或规则列表。导入前先预览，确认后才写入。
          </p>
          {file && (
            <div className="custom-fields-preview">
              <div className="custom-fields-bar">
                <strong>{file.name}</strong>
                {(['upsert', 'replace'] as const).map((value) => (
                  <label key={value} className="custom-fields-check">
                    <input
                      type="radio"
                      name="custom-fields-rule-mode"
                      checked={mode === value}
                      disabled={busy}
                      onChange={() => void previewFile(file, value)}
                    />
                    {value === 'upsert' ? '合并到规则表' : '替换规则表'}
                  </label>
                ))}
              </div>
              {candidate ? (
                <>
                  <p>
                    命中 {candidate.matched} 篇 · 变化 {candidate.changed} 篇 · 手动覆写跳过{' '}
                    {candidate.manual_skipped} 篇 · 规则表将有 {candidate.rule_count} 条
                  </p>
                  {candidate.invalid.length > 0 && (
                    <div className="error" role="alert">
                      <p>有 {candidate.invalid.length} 行无法识别，请修正文件后重新导入：</p>
                      <ul>
                        {candidate.invalid.slice(0, 50).map((row) => (
                          <li key={row.line}>
                            第 {row.line} 行：{serverText(row.reason)}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  <footer>
                    <button type="button" className="button" disabled={busy} onClick={dropFile}>
                      取消
                    </button>
                    <button
                      type="button"
                      className="button primary"
                      disabled={busy || candidate.invalid.length > 0}
                      onClick={() => void apply()}
                    >
                      {mode === 'replace' ? '替换规则表' : '合并到规则表'}
                    </button>
                  </footer>
                </>
              ) : (
                <p className="muted">正在预览…</p>
              )}
            </div>
          )}
          <details
            className="custom-fields-aliases"
            onToggle={(event) => setRulesOpen(event.currentTarget.open)}
          >
            <summary>当前规则表 · {field.rule_count} 条</summary>
            <form
              className="custom-fields-merge custom-fields-rule-add"
              onSubmit={(event) => {
                event.preventDefault();
                const form = event.currentTarget;
                const data = new FormData(form);
                const text = String(data.get('value') ?? '').trim();
                void changeRule('upsert', {
                  match_kind: String(data.get('kind')) as MatchKind,
                  pattern: String(data.get('pattern')).trim(),
                  value:
                    field.value_type === 'multi_select'
                      ? text
                          .split(/[;；]/)
                          .map((item) => item.trim())
                          .filter(Boolean)
                      : text,
                }).then((result) => result && form.reset());
              }}
            >
              <select name="kind" aria-label="按什么匹配" defaultValue="issn">
                <option value="issn">ISSN</option>
                <option value="venue_norm">刊名</option>
              </select>
              <input
                name="pattern"
                aria-label="ISSN 或刊名"
                placeholder="ISSN 或刊名"
                required
                maxLength={300}
              />
              {field.value_type === 'single_select' ? (
                <select name="value" aria-label="值" required>
                  {field.options.map((option) => (
                    <option key={option.key} value={option.key}>
                      {option.label}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  name="value"
                  aria-label="值"
                  placeholder={field.value_type === 'multi_select' ? '值（多个用 ; 分隔）' : '值'}
                  required
                  maxLength={2000}
                />
              )}
              <button className="button small" disabled={busy}>
                添加规则
              </button>
            </form>
            <input
              type="search"
              aria-label="筛选规则"
              placeholder="筛选 ISSN、刊名或值"
              value={ruleQuery}
              onChange={(event) => setRuleQuery(event.target.value)}
            />
            {shownRules === null ? (
              <p className="muted">正在载入…</p>
            ) : (
              <ul className="custom-fields-rows">
                {foundRules.slice(0, ALIAS_PAGE).map((rule) => (
                  <li key={`${rule.match_kind}:${rule.match_key_norm}`}>
                    <span className="custom-fields-venue">{ruleText(rule)}</span>
                    <span>→ {displayValue(field, rule.value)}</span>
                    <button
                      type="button"
                      className="text-button"
                      aria-label={`删除规则「${ruleText(rule)}」`}
                      disabled={busy}
                      onClick={() => void changeRule('delete', rule)}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {foundRules.length > ALIAS_PAGE && (
              <small>只列出前 {ALIAS_PAGE} 条，用上方筛选缩小范围。</small>
            )}
          </details>
          <h3>未匹配的期刊</h3>
          {!preview ? (
            <p className="muted">正在统计…</p>
          ) : preview.unmatched.length === 0 ? (
            <p className="muted">有刊名或 ISSN 的文献都已匹配。</p>
          ) : (
            <ul className="custom-fields-rows">
              {preview.unmatched.map((item) => (
                <li key={item.venue}>
                  <span className="custom-fields-venue">{item.venue || '（无刊名）'}</span>
                  <small>
                    {[
                      `${item.count} 篇`,
                      item.issn.length ? `ISSN ${item.issn.map(formatIssn).join(', ')}` : '',
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </small>
                  {item.venue ? (
                    <button
                      type="button"
                      className="text-button"
                      disabled={busy}
                      onClick={() => setMerging(merging === item.venue ? null : item.venue)}
                    >
                      归并…
                    </button>
                  ) : (
                    <small>没有刊名，无法归并；请在「当前规则表」里按 ISSN 添加规则</small>
                  )}
                  {merging === item.venue && (
                    <form
                      className="custom-fields-merge"
                      onSubmit={(event) => {
                        event.preventDefault();
                        const data = new FormData(event.currentTarget);
                        void merge(
                          item.venue,
                          String(data.get('canonical')).trim(),
                          String(data.get('issn')).trim(),
                        );
                      }}
                    >
                      <input
                        name="canonical"
                        aria-label="标准刊名"
                        placeholder="标准刊名（与规则表里的写法一致）"
                        required
                        maxLength={300}
                        autoFocus
                      />
                      <input
                        name="issn"
                        aria-label="ISSN"
                        placeholder="ISSN（可选）"
                        maxLength={9}
                      />
                      <button className="button small" disabled={busy}>
                        归并
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => setMerging(null)}
                      >
                        取消
                      </button>
                    </form>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <p className="muted">
          还没有按期刊映射的字段。在「字段与分组」里把字段的填写方式设为「期刊映射 +
          可手动覆写」，再回来导入规则表。
        </p>
      )}
      <details
        className="custom-fields-aliases"
        onToggle={(event) => setAliasesOpen(event.currentTarget.open)}
      >
        <summary>期刊别名 · {schema.alias_count} 条</summary>
        <div className="custom-fields-bar">
          <small>
            CSV 要有表头：alias（或「别名」）、canonical_venue（或「标准刊名」）与可选的 issn
          </small>
          <input
            ref={aliasFile}
            type="file"
            accept=".csv,text/csv"
            hidden
            onChange={async (event) => {
              const chosenFile = event.target.files?.[0];
              event.target.value = '';
              if (chosenFile) void importAliases(await chosenFile.text());
            }}
          />
          <button
            type="button"
            className="button small custom-fields-end"
            disabled={busy}
            onClick={() => aliasFile.current?.click()}
          >
            导入别名表…
          </button>
        </div>
        <input
          type="search"
          aria-label="筛选期刊别名"
          placeholder="筛选别名、标准刊名或 ISSN"
          value={aliasQuery}
          onChange={(event) => setAliasQuery(event.target.value)}
        />
        {aliases === null ? (
          <p className="muted">正在载入…</p>
        ) : (
          <ul className="custom-fields-rows">
            {foundAliases.slice(0, ALIAS_PAGE).map((alias) => (
              <li key={alias.alias_norm}>
                <span className="custom-fields-venue">{alias.alias_norm}</span>
                <span>
                  → {alias.canonical_venue}
                  {alias.issn && ` · ${formatIssn(alias.issn)}`}
                </span>
                <small>{ALIAS_SOURCE[alias.source]}</small>
                <button
                  type="button"
                  className="text-button"
                  aria-label={`删除别名「${alias.alias_norm}」`}
                  disabled={busy}
                  onClick={() => void mutate((version) => deleteAlias(version, alias.alias_norm))}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}
        {foundAliases.length > ALIAS_PAGE && (
          <small>只列出前 {ALIAS_PAGE} 条，用上方筛选缩小范围。</small>
        )}
      </details>
    </div>
  );
}
