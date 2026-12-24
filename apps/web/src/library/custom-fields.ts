/**
 * User-defined paper fields (backend: library/custom_fields.py): the schema, its API, and the
 * pure helpers the library uses to show, search, filter, group and sort by them. Field labels,
 * option names and share packs are user data, so every call goes through `apiRaw`.
 */
import { useEffect, useState } from 'react';
import { apiRaw } from '../app/api.ts';
import type { LookupRuleInput, RuleLine } from '../app/library-contract.ts';
import type { VerdictGrade } from '../critique/critique.ts';
import type { BadgeTone } from '../ui/Badge.tsx';
import { firstRead } from './bootstrap.ts';
import { DATA_MIGRATION_EVENT, numericYear, type LibraryPaper } from './library-state.ts';

export type FieldValueType = 'single_select' | 'multi_select' | 'text' | 'number';
export type FieldDisplayMode = 'hidden' | 'detail_only' | 'row_meta' | 'row_badge';
export type FieldRuleMode = 'manual' | 'lookup_with_override';
export type FieldOption = { key: string; label: string; order: number; tone: BadgeTone };

export type FieldDefinition = {
  key: string;
  label: string;
  group_key: string | null;
  value_type: FieldValueType;
  allow_custom_values: boolean;
  options: FieldOption[];
  display_mode: FieldDisplayMode;
  sortable: boolean;
  filterable: boolean;
  rule_mode: FieldRuleMode;
  source_field: string;
  is_system: boolean;
  position: number;
  archived: boolean;
  rule_count: number;
  value_count: number;
};

export type FieldGroup = {
  key: string;
  name: string;
  description: string;
  position: number;
  collapsed_default: boolean;
};

export type CustomFieldSchema = {
  version: number;
  groups: FieldGroup[];
  /** Ordered by position; the system 「文献标签」 field and archived fields included. */
  fields: FieldDefinition[];
  alias_count: number;
  limits: {
    max_fields: number;
    max_groups: number;
    max_row_fields: number;
    max_rules: number;
    max_upload_bytes: number;
    max_batch: number;
  };
};

/** A paper's value for one field; `manual_clear` = the user emptied it on purpose (value null). */
export type FieldValueState = {
  value: unknown;
  source: 'manual' | 'manual_clear' | 'rule';
  matched_by?: 'issn' | 'venue_exact' | 'venue_alias';
};

export type { LookupRuleInput, MatchKind, RuleLine } from '../app/library-contract.ts';
export type LookupRule = LookupRuleInput & { match_key_norm: string };
export type RulesChange = {
  mode: 'replace' | 'upsert' | 'delete';
  rules?: LookupRuleInput[];
  csv?: string;
};
export type RulesPreview = {
  total_papers: number;
  matched: number;
  changed: number;
  unchanged: number;
  manual_skipped: number;
  unmatched: { venue: string; count: number; issn: string[] }[];
  invalid: { line: number; reason: string }[];
  rule_count: number;
};

export type VenueAlias = {
  alias_norm: string;
  canonical_venue: string;
  issn: string;
  source: 'manual' | 'pack' | 'import';
  updated_at: number;
};
export type VenueAliasInput = { alias: string; canonical_venue: string; issn?: string };

export type FieldPackMeta = {
  name: string;
  description?: string;
  author?: string;
  pack_version?: string;
  exported_at?: string;
  includes_rules?: boolean;
  license_note?: string;
};
/** `xuntu-field-pack@1`, the share pack exactly as the server writes it. */
export type FieldPack = {
  schema: 'xuntu-field-pack@1';
  meta: FieldPackMeta;
  groups: (Omit<FieldGroup, 'description'> & { description?: string })[];
  fields: Omit<
    FieldDefinition,
    'is_system' | 'position' | 'archived' | 'rule_count' | 'value_count'
  >[];
  venue_aliases: { alias: string; canonical_venue: string; issn: string }[];
  lookup_rules: (LookupRuleInput & { field_key: string })[];
};
export type PackExportRequest = {
  group_keys: string[];
  field_keys?: string[];
  include_aliases: boolean;
  include_rules: boolean;
  meta: Omit<FieldPackMeta, 'exported_at' | 'includes_rules'>;
};

type PackOp = '+' | '~' | '=';
export type PackDiff = {
  meta: FieldPackMeta;
  groups: { op: PackOp; key: string; name: string; local_name?: string }[];
  fields: { op: PackOp; key: string; label: string; changes: string[] }[];
  aliases: {
    add: number;
    same: number;
    differ: number;
    lines: {
      op: '+' | '~';
      alias: string;
      canonical_venue: string;
      local_canonical_venue?: string;
    }[];
  };
  rules: {
    field_key: string;
    label: string;
    local_count: number;
    incoming_count: number;
    /** The local table is non-empty and the pack would change it: ask keep / use incoming. */
    conflict: boolean;
    add: number;
    change: number;
    remove: number;
    lines: RuleLine[];
  }[];
  estimated_matches: Record<string, number>;
  errors: string[];
};
export type RuleResolution = 'keep_local' | 'use_incoming';
export type PackImportResult = {
  version: number;
  groups_added: number;
  fields_added: number;
  fields_updated: number;
  aliases_added: number;
  rules: Record<string, 'added' | 'replaced' | 'kept' | 'unchanged'>;
};

/** Fired after any schema change (groups, fields, rules, aliases, pack import). */
export const CUSTOM_FIELDS_CHANGED = 'xuntu:custom-fields-changed';
/** Copying a pack to the clipboard is offered up to this size (bytes); bigger ones download only. */
export const PACK_CLIPBOARD_LIMIT = 128 * 1024;
export const MAX_ROW_FIELDS = 2;
/** Filter / group key for "no value"; `HAS_VALUE` = any value (text and number filters). */
export const NONE_GROUP = '__none__';
export const HAS_VALUE = '__has__';
const NONE_LABEL = '未设置 / 未匹配';
const TAGS = 'tags';

// --- API -------------------------------------------------------------------------------------

const announce = <T>(result: T): T => {
  window.dispatchEvent(new Event(CUSTOM_FIELDS_CHANGED));
  return result;
};
const send = (method: string, body: unknown): RequestInit => ({
  method,
  body: JSON.stringify(body),
});
const enc = encodeURIComponent;
/** Requests forbid unknown keys, so a whole FieldDefinition / FieldGroup can be passed in. */
const pick = (source: object, keys: readonly string[]) =>
  Object.fromEntries(Object.entries(source).filter(([key]) => keys.includes(key)));

const GROUP_UPDATE = ['name', 'description', 'position', 'collapsed_default'];
const GROUP_CREATE = ['key', ...GROUP_UPDATE];
const FIELD_COMMON = [
  'label',
  'group_key',
  'allow_custom_values',
  'options',
  'display_mode',
  'sortable',
  'filterable',
  'rule_mode',
  'position',
];
const FIELD_UPDATE = [...FIELD_COMMON, 'archived'];
const FIELD_CREATE = ['key', 'value_type', ...FIELD_COMMON];

export type GroupInput = Partial<FieldGroup> & { name: string };
/** An option with key '' gets one from the server. `value_type` is fixed once created. */
export type FieldInput = Partial<FieldDefinition> & { label: string; value_type: FieldValueType };

export const fetchCustomFieldSchema = () => apiRaw<CustomFieldSchema>('/custom-fields/schema');

/** Creates the group, or updates the one named by `key`. */
export const saveGroup = (baseVersion: number, group: GroupInput, key?: string) =>
  apiRaw<CustomFieldSchema>(
    key ? `/field-groups/${enc(key)}` : '/field-groups',
    send(key ? 'PUT' : 'POST', {
      base_version: baseVersion,
      ...pick(group, key ? GROUP_UPDATE : GROUP_CREATE),
    }),
  ).then(announce);

export const deleteGroup = (baseVersion: number, key: string) =>
  apiRaw<CustomFieldSchema>(`/field-groups/${enc(key)}?base_version=${baseVersion}`, {
    method: 'DELETE',
  }).then(announce);

/** Creates the field, or updates the one named by `key`. */
export const saveField = (baseVersion: number, field: FieldInput, key?: string) =>
  apiRaw<CustomFieldSchema>(
    key ? `/fields/${enc(key)}` : '/fields',
    send(key ? 'PUT' : 'POST', {
      base_version: baseVersion,
      ...pick(field, key ? FIELD_UPDATE : FIELD_CREATE),
    }),
  ).then(announce);

export const deleteField = (baseVersion: number, key: string) =>
  apiRaw<CustomFieldSchema>(`/fields/${enc(key)}?base_version=${baseVersion}`, {
    method: 'DELETE',
  }).then(announce);

/** `values[key] = null` clears on purpose; `reset` drops the manual value (back to the rules). */
export const savePaperFields = (
  paperId: string,
  change: { values?: Record<string, unknown>; reset?: string[] },
) =>
  apiRaw<{ paper_id: string; custom_fields: Record<string, FieldValueState>; tags: string[] }>(
    `/papers/${enc(paperId)}/fields`,
    send('PUT', change),
  );

export type BatchFieldMode = 'set' | 'clear' | 'reset' | 'add' | 'remove';
export const batchSetFields = (request: {
  paper_ids: string[];
  field_key: string;
  mode: BatchFieldMode;
  value?: unknown;
}) => apiRaw<{ updated: number }>('/papers/batch/fields', send('POST', request));

export const fetchRules = (fieldKey: string) =>
  apiRaw<{ field_key: string; rules: LookupRule[]; count: number }>(
    `/fields/${enc(fieldKey)}/lookup-rules`,
  );

export const saveRules = (baseVersion: number, fieldKey: string, change: RulesChange) =>
  apiRaw<{ count: number; version: number }>(
    `/fields/${enc(fieldKey)}/lookup-rules`,
    send('PUT', { base_version: baseVersion, ...change }),
  ).then(announce);

/** Without `rules` / `csv` this previews the current table. */
export const previewRules = (fieldKey: string, change: RulesChange) =>
  apiRaw<RulesPreview>(`/fields/${enc(fieldKey)}/lookup-rules/preview`, send('POST', change));

export const fetchAliases = () => apiRaw<{ aliases: VenueAlias[] }>('/venue-aliases');

export const saveAliases = (
  baseVersion: number,
  aliases: VenueAliasInput[],
  source?: 'manual' | 'import',
) =>
  apiRaw<{ count: number; version: number }>(
    '/venue-aliases',
    send('PUT', { base_version: baseVersion, aliases, source }),
  ).then(announce);

export const deleteAlias = (baseVersion: number, alias: string) =>
  apiRaw<{ count: number; version: number }>(
    `/venue-aliases?${new URLSearchParams({ alias, base_version: String(baseVersion) })}`,
    { method: 'DELETE' },
  ).then(announce);

export const exportPack = (request: PackExportRequest) =>
  apiRaw<FieldPack>('/custom-fields/pack/export', send('POST', request));

/** `packText` is sent as is: the server checks size, JSON and schema. */
export const previewPack = (packText: string) =>
  apiRaw<PackDiff>('/custom-fields/pack/preview', { method: 'POST', body: packText });

export const importPack = (
  baseVersion: number,
  pack: unknown,
  ruleResolution: Record<string, RuleResolution>,
) =>
  apiRaw<PackImportResult>(
    '/custom-fields/pack/import',
    send('POST', { base_version: baseVersion, pack, rule_resolution: ruleResolution }),
  ).then(announce);

// The last schema loaded: a remount (back from the reader) lays the list out with it at once.
let cachedSchema: CustomFieldSchema | null = null;

/**
 * The field schema (null until first loaded); reloads on every mount, after every schema change
 * and after a backup import or peer sync. A failed load keeps the schema it had (callers show
 * FALLBACK_FIELDS while there is none); the next mount or change tries again.
 */
export function useCustomFieldSchema(): CustomFieldSchema | null {
  const [schema, setSchema] = useState<CustomFieldSchema | null>(cachedSchema);
  useEffect(() => {
    let latest = 0;
    const load = () => {
      const request = ++latest;
      firstRead('custom_fields', fetchCustomFieldSchema).then(
        (next) => {
          if (request !== latest) return;
          cachedSchema = next;
          setSchema(next);
        },
        () => undefined,
      );
    };
    load();
    window.addEventListener(CUSTOM_FIELDS_CHANGED, load);
    window.addEventListener(DATA_MIGRATION_EVENT, load);
    return () => {
      latest = -1;
      window.removeEventListener(CUSTOM_FIELDS_CHANGED, load);
      window.removeEventListener(DATA_MIGRATION_EVENT, load);
    };
  }, []);
  return schema;
}

// --- Pure helpers ----------------------------------------------------------------------------

/** The system field is named by the interface (and translated); every other label is data. */
export const fieldLabel = (field: Pick<FieldDefinition, 'key' | 'label' | 'is_system'>) =>
  field.is_system && field.key === TAGS ? '文献标签' : field.label;

/** Until the schema loads (or when it cannot): the system field as the server creates it. */
export const FALLBACK_FIELDS: FieldDefinition[] = [
  {
    key: TAGS,
    label: TAGS,
    group_key: null,
    value_type: 'multi_select',
    allow_custom_values: true,
    options: [],
    display_mode: 'row_badge',
    sortable: false,
    filterable: true,
    rule_mode: 'manual',
    source_field: 'venue',
    is_system: true,
    position: 0,
    archived: false,
    rule_count: 0,
    value_count: 0,
  },
];

/** Offered in 筛选 ▾ and applied to the list; a 「不显示」 field is left out like an archived one. */
export const isFilterable = (field: FieldDefinition) =>
  field.filterable && !field.archived && field.display_mode !== 'hidden';

const isUnset = (value: unknown) =>
  value == null || value === '' || (Array.isArray(value) && value.length === 0);

/** The paper's value (null when unset); 「文献标签」 falls back to `paper.tags` on older payloads. */
export function fieldValue(paper: LibraryPaper, key: string): unknown {
  const state = paper.custom_fields?.[key];
  if (state) return state.value ?? null;
  return key === TAGS && paper.tags?.length ? paper.tags : null;
}

const optionLabel = (field: Pick<FieldDefinition, 'options'>, item: unknown) =>
  field.options.find((option) => option.key === item)?.label ?? String(item);

/** Only the options are read, so a share-pack field works too. */
export function displayValue(field: Pick<FieldDefinition, 'options'>, value: unknown): string {
  if (isUnset(value)) return '';
  return Array.isArray(value)
    ? value.map((item) => optionLabel(field, item)).join('、')
    : optionLabel(field, value);
}

/** Text the library search box matches against, so 「一区」 finds the papers ranked 一区. */
export const paperFieldSearchText = (paper: LibraryPaper, fields: readonly FieldDefinition[]) =>
  fields
    .filter((field) => !field.archived && field.display_mode !== 'hidden')
    .map((field) => displayValue(field, fieldValue(paper, field.key)))
    .filter(Boolean)
    .join(' ');

const ROW_PSEUDO_TAG_PATTERNS: readonly RegExp[] = [
  /^[_⛔⚠❌❗/]/u,
  /no\s+doi/i,
  /doi\s+not\s+found/i,
  /missing\s+(doi|pdf)/i,
  /corrupt\s+pdf/i,
  /^(todo|unread|read|in[\s_-]?progress)$/i,
  /^zotero\b/i,
];

/** False for workflow pseudo-tags (todo, zotero…, missing doi) that should not crowd a row. */
export function isCleanPaperTag(rawTag: string): boolean {
  const trimmed = rawTag.trim();
  if (!trimmed) return false;
  return !ROW_PSEUDO_TAG_PATTERNS.some((pattern) => pattern.test(trimmed));
}

export type RowFieldBadge = { key: string; label: string; tone: BadgeTone; title: string };

const isRowMode = (mode: FieldDisplayMode) => mode === 'row_meta' || mode === 'row_badge';

/**
 * What a library row shows: `meta` texts go after the venue in the bibliography line, `badges`
 * join the row chips. `groupByKey` = the field the list is grouped by, which the header shows.
 */
export function rowFieldDisplays(
  paper: LibraryPaper,
  fields: readonly FieldDefinition[],
  groupByKey?: string,
): { meta: string[]; badges: RowFieldBadge[] } {
  const meta: string[] = [];
  const badges: RowFieldBadge[] = [];
  for (const field of fields) {
    if (field.archived || field.key === groupByKey || !isRowMode(field.display_mode)) continue;
    const value = fieldValue(paper, field.key);
    if (isUnset(value)) continue;
    if (field.display_mode === 'row_meta') {
      const shown =
        field.key === TAGS && Array.isArray(value)
          ? value.map(String).filter(isCleanPaperTag)
          : value;
      if (!isUnset(shown)) meta.push(displayValue(field, shown));
      continue;
    }
    for (const item of Array.isArray(value) ? value : [value]) {
      const option = field.options.find((candidate) => candidate.key === item);
      const text = option?.label ?? String(item);
      if (field.key === TAGS) {
        if (isCleanPaperTag(text)) {
          badges.push({ key: `tags:${text}`, label: `#${text}`, tone: 'info', title: `#${text}` });
        }
        continue;
      }
      badges.push({
        key: `${field.key}:${String(item)}`,
        label: text,
        tone: option?.tone ?? 'neutral',
        title: `${fieldLabel(field)}：${text}`,
      });
    }
  }
  return { meta, badges };
}

export type GroupDimension = 'year' | 'venue' | 'verdict' | `field:${string}`;
export type PaperGroup = { key: string; label: string; papers: LibraryPaper[] };

/** Group-by choices: the three built-ins, then every live single-select field. */
export function groupableDimensions(
  fields: readonly FieldDefinition[],
): { id: GroupDimension; label: string }[] {
  return [
    { id: 'year', label: '年份' },
    { id: 'venue', label: '期刊' },
    { id: 'verdict', label: '判定' },
    ...fields
      .filter(
        (field) =>
          !field.archived &&
          field.display_mode !== 'hidden' &&
          field.value_type === 'single_select',
      )
      .map((field) => ({ id: `field:${field.key}` as const, label: fieldLabel(field) })),
  ];
}

const optionRanks = (field: FieldDefinition | undefined) =>
  new Map(
    [...(field?.options ?? [])]
      .sort((a, b) => a.order - b.order)
      .map((option, index) => [option.key, index]),
  );

/**
 * Splits already-sorted top-level papers into groups, keeping their order inside each: years
 * newest first, venues by count, verdicts in grade order, a field by option order. Papers without
 * a value end in a trailing 「未设置 / 未匹配」 group (an unknown field puts every paper there).
 * A group is named by its most common label (a venue's spellings differ), not by the sort.
 */
export function groupPapers(
  papers: readonly LibraryPaper[],
  dim: GroupDimension,
  fields: readonly FieldDefinition[],
  grades: readonly VerdictGrade[],
): PaperGroup[] {
  const field = fields.find((item) => `field:${item.key}` === dim);
  const fieldRank = optionRanks(field);
  const gradeRank = new Map(grades.map((grade, index) => [grade.key, index]));
  const keyOf = (paper: LibraryPaper): [string, string] | null => {
    if (dim === 'year') {
      const year = numericYear(paper.year);
      return year === null ? null : [String(year), String(year)];
    }
    if (dim === 'venue') {
      // The server's key folds spellings and journal aliases together; older servers send none.
      if (paper.venue_key != null) {
        return paper.venue_key ? [paper.venue_key, paper.venue_label || paper.venue_key] : null;
      }
      const venue = (paper.venue || '').trim().replace(/\s+/g, ' ');
      return venue ? [venue.toLowerCase(), venue] : null;
    }
    if (dim === 'verdict') {
      const grade = paper.critique?.grade;
      return grade ? [grade.key, grade.label] : null;
    }
    const value = field ? fieldValue(paper, field.key) : null;
    return field && !isUnset(value) ? [String(value), displayValue(field, value)] : null;
  };
  const groups = new Map<string, PaperGroup>();
  const labels = new Map<string, Map<string, number>>();
  const none: LibraryPaper[] = [];
  for (const paper of papers) {
    const hit = keyOf(paper);
    if (!hit) {
      none.push(paper);
      continue;
    }
    const group = groups.get(hit[0]);
    if (group) group.papers.push(paper);
    else groups.set(hit[0], { key: hit[0], label: hit[1], papers: [paper] });
    const counts = labels.get(hit[0]) ?? new Map<string, number>();
    labels.set(hit[0], counts.set(hit[1], (counts.get(hit[1]) ?? 0) + 1));
  }
  for (const group of groups.values()) {
    group.label = [...labels.get(group.key)!].sort(
      (a, b) => b[1] - a[1] || a[0].localeCompare(b[0]),
    )[0][0];
  }
  const rank = (group: PaperGroup) =>
    dim === 'year'
      ? -Number(group.key)
      : dim === 'venue'
        ? -group.papers.length
        : dim === 'verdict'
          ? (gradeRank.get(group.key) ?? gradeRank.size)
          : (fieldRank.get(group.key) ?? fieldRank.size);
  const sorted = [...groups.values()].sort(
    (a, b) => rank(a) - rank(b) || a.label.localeCompare(b.label),
  );
  if (none.length) sorted.push({ key: NONE_GROUP, label: NONE_LABEL, papers: none });
  return sorted;
}

/** The list on screen: each group header followed by its papers, unless the group is collapsed. */
export const flattenGroups = (
  groups: readonly PaperGroup[],
  collapsed: (group: PaperGroup) => boolean,
): (PaperGroup | LibraryPaper)[] =>
  groups.flatMap((group) => [group, ...(collapsed(group) ? [] : group.papers)]);

export type FieldSection = { group: FieldGroup | null; fields: FieldDefinition[] };

/** Fields by group: ungrouped ones (or in a deleted group) first, then the groups in order. */
export function fieldSections(
  fields: readonly FieldDefinition[],
  groups: readonly FieldGroup[],
): FieldSection[] {
  const known = new Set(groups.map((group) => group.key));
  return [
    {
      group: null,
      fields: fields.filter((field) => !field.group_key || !known.has(field.group_key)),
    },
    ...groups.map((group) => ({
      group,
      fields: fields.filter((field) => field.group_key === group.key),
    })),
  ].filter((section) => section.fields.length > 0);
}

/** Field key → chosen option keys (or values), `NONE_GROUP` or `HAS_VALUE`. */
export type FieldFilters = Record<string, string[]>;

/** OR within a field, AND across fields; filters on missing or not `isFilterable` fields are ignored. */
export function matchesFieldFilters(
  paper: LibraryPaper,
  filters: FieldFilters,
  fields: readonly FieldDefinition[],
): boolean {
  for (const [key, selected] of Object.entries(filters)) {
    if (!selected.length) continue;
    const field = fields.find((item) => item.key === key);
    if (!field || !isFilterable(field)) continue;
    const value = fieldValue(paper, key);
    const unset = isUnset(value);
    const hit = selected.some((choice) =>
      choice === NONE_GROUP
        ? unset
        : choice === HAS_VALUE
          ? !unset
          : Array.isArray(value)
            ? value.includes(choice)
            : value === choice,
    );
    if (!hit) return false;
  }
  return true;
}

export type FacetValue = { key: string; label: string; count: number };

/**
 * Choices for a field's filter, ending with 「未设置 / 未匹配」: a closed vocabulary lists its
 * options, an open one its 50 most used values, text and number just 「已填写」.
 */
export function facetValues(field: FieldDefinition, papers: readonly LibraryPaper[]): FacetValue[] {
  const scalar = field.value_type === 'text' || field.value_type === 'number';
  const counts = new Map<string, number>();
  let none = 0;
  for (const paper of papers) {
    const value = fieldValue(paper, field.key);
    if (isUnset(value)) {
      none += 1;
      continue;
    }
    const keys = scalar ? [HAS_VALUE] : Array.isArray(value) ? value.map(String) : [String(value)];
    for (const key of new Set(keys)) counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  const facets: FacetValue[] = scalar
    ? [{ key: HAS_VALUE, label: '已填写', count: counts.get(HAS_VALUE) ?? 0 }]
    : field.value_type === 'single_select' || !field.allow_custom_values
      ? [...field.options]
          .sort((a, b) => a.order - b.order)
          .map((option) => ({
            key: option.key,
            label: option.label,
            count: counts.get(option.key) ?? 0,
          }))
      : [...counts]
          .map(([key, count]) => ({ key, label: optionLabel(field, key), count }))
          .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
          .slice(0, 50);
  return [...facets, { key: NONE_GROUP, label: NONE_LABEL, count: none }];
}

/** Front-end mirror of the server's 422: would `candidateKey` in `mode` exceed the row budget? */
export function rowBudgetExceeded(
  fields: readonly FieldDefinition[],
  candidateKey: string,
  mode: FieldDisplayMode,
): boolean {
  if (!isRowMode(mode)) return false;
  const others = fields.filter(
    (field) => field.key !== candidateKey && !field.archived && isRowMode(field.display_mode),
  ).length;
  return others + 1 > MAX_ROW_FIELDS;
}

export function packDiffSummary(diff: PackDiff) {
  const ops = (items: readonly { op: string }[]) => ({
    add: items.filter((item) => item.op === '+').length,
    change: items.filter((item) => item.op === '~').length,
    same: items.filter((item) => item.op === '=').length,
  });
  return {
    groups: ops(diff.groups),
    fields: ops(diff.fields),
    aliases: { add: diff.aliases.add, same: diff.aliases.same, differ: diff.aliases.differ },
    rules: diff.rules.reduce(
      (sum, table) => ({
        add: sum.add + table.add,
        change: sum.change + table.change,
        remove: sum.remove + table.remove,
        conflicts: sum.conflicts + (table.conflict ? 1 : 0),
      }),
      { add: 0, change: 0, remove: 0, conflicts: 0 },
    ),
  };
}

/**
 * A rule file as the lookup-rules PUT / preview body: CSV goes to the server as is; JSON is
 * `{rules: [...]}` or a bare list, trimmed to the keys the server accepts (so a saved
 * GET lookup-rules response imports back).
 */
export function rulesFileChange(
  fileName: string,
  text: string,
  mode: 'replace' | 'upsert',
): RulesChange {
  if (!fileName.toLowerCase().endsWith('.json')) return { mode, csv: text };
  let parsed: unknown;
  try {
    parsed = JSON.parse(text.replace(/^\uFEFF/, ''));
  } catch {
    parsed = null;
  }
  const list = Array.isArray(parsed) ? parsed : (parsed as { rules?: unknown } | null)?.rules;
  if (!Array.isArray(list))
    throw new Error('规则文件应为 CSV，或 {"rules": [...]} / 列表形式的 JSON');
  const rules = list.map((item: Record<string, unknown>) =>
    item && typeof item === 'object'
      ? { match_kind: item.match_kind, pattern: item.pattern, value: item.value }
      : item,
  ) as LookupRuleInput[];
  return { mode, rules };
}

/** Copy-to-clipboard is offered up to PACK_CLIPBOARD_LIMIT bytes of UTF-8. */
export const fitsClipboard = (text: string) =>
  new TextEncoder().encode(text).length <= PACK_CLIPBOARD_LIMIT;

/**
 * Moves `items[index]` (sorted by position) by `delta` and renumbers 0..n-1: the items whose
 * position changes, with their new one, in the new order. Empty when the move falls off an end.
 */
export function movePositions<T extends { position: number }>(
  items: readonly T[],
  index: number,
  delta: number,
): T[] {
  const target = index + delta;
  if (target < 0 || target >= items.length) return [];
  const order = [...items];
  [order[index], order[target]] = [order[target], order[index]];
  return order.flatMap((item, position) =>
    item.position === position ? [] : [{ ...item, position }],
  );
}

// --- Library view (group-by + filters), remembered on this device ----------------------------

export const FIELDS_VIEW_KEY = 'xuntu:library-fields-view@1';
export type FieldsView = {
  groupBy: GroupDimension | null;
  filters: FieldFilters;
  /** Group-by dimension → the keys of its collapsed group headers. */
  collapsed: Record<string, string[]>;
};

/** Keeps the string lists of a stored `{key: string[]}` object; anything else is dropped. */
function stringLists(value: unknown): Record<string, string[]> {
  const clean: Record<string, string[]> = {};
  for (const [key, list] of Object.entries(value && typeof value === 'object' ? value : {})) {
    const items = Array.isArray(list) ? list.filter((item) => typeof item === 'string') : [];
    if (items.length) clean[key] = items;
  }
  return clean;
}

const isDimension = (value: unknown): value is GroupDimension =>
  value === 'year' ||
  value === 'venue' ||
  value === 'verdict' ||
  (typeof value === 'string' && value.startsWith('field:') && value.length > 6);

/** A stored `groupBy` may name a field deleted since: check it against `groupableDimensions`. */
export function loadFieldsView(): FieldsView {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(FIELDS_VIEW_KEY) ?? 'null');
    if (saved && typeof saved === 'object') {
      const { groupBy, filters, collapsed } = saved as Record<string, unknown>;
      return {
        groupBy: isDimension(groupBy) ? groupBy : null,
        filters: stringLists(filters),
        collapsed: stringLists(collapsed),
      };
    }
  } catch {
    // Unreadable storage starts from an ungrouped, unfiltered list.
  }
  return { groupBy: null, filters: {}, collapsed: {} };
}

export function saveFieldsView(view: FieldsView): void {
  try {
    localStorage.setItem(FIELDS_VIEW_KEY, JSON.stringify(view));
  } catch {
    // Kept for this visit only.
  }
}
