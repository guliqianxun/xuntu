/**
 * What the app shell (settings, data migration, sync, carry) shares with the library: event names
 * and the plain shapes both read. It sits here so the shell never imports the library; the library
 * re-exports it (tests/test-layering.mjs).
 */

export type FormatPluginInfo = {
  id: string;
  name: string;
  badge: string;
  description: string;
  extensions: string[];
  mime_types?: string[];
  default_enabled?: boolean;
  is_binary?: boolean;
  supports_paste?: boolean;
  paste_placeholder?: string;
  enabled: boolean;
};

export const FORMAT_PLUGINS_EVENT = 'xuntu:format-plugins-changed';
export const DATA_MIGRATION_EVENT = 'xuntu:data-migrated';
export const RSS_CHANGED_EVENT = 'xuntu:rss-changed';

export function emitRssChanged(): void {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(RSS_CHANGED_EVENT));
  }
}

export type Collection = {
  id: string;
  name: string;
  parent_id: string | null;
  source: 'local' | 'zotero';
  source_id: string | null;
};
export type Organization = {
  version: number;
  collections: Collection[];
  memberships: { paper_id: string; collection_id: string }[];
};
export type CollectionOption = Collection & { depth: number; path: string; ancestors: string[] };

export function collectionOptions(collections: Collection[]): CollectionOption[] {
  const children = new Map<string | null, Collection[]>();
  for (const collection of collections) {
    const siblings = children.get(collection.parent_id) || [];
    siblings.push(collection);
    children.set(collection.parent_id, siblings);
  }
  for (const siblings of children.values()) {
    siblings.sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
  }
  const result: CollectionOption[] = [];
  const seen = new Set<string>();
  const visit = (parent: string | null, ancestors: string[], path: string) => {
    for (const collection of children.get(parent) || []) {
      if (seen.has(collection.id)) continue;
      seen.add(collection.id);
      const fullPath = path ? `${path} / ${collection.name}` : collection.name;
      result.push({ ...collection, depth: ancestors.length, path: fullPath, ancestors });
      visit(collection.id, [...ancestors, collection.id], fullPath);
    }
  };
  visit(null, [], '');
  return result;
}

export function collectionPaperIds(organization: Organization): Map<string, Set<string>> {
  const options = new Map(
    collectionOptions(organization.collections).map((item) => [item.id, item]),
  );
  const result = new Map(organization.collections.map((item) => [item.id, new Set<string>()]));
  for (const membership of organization.memberships) {
    const collection = options.get(membership.collection_id);
    if (!collection) continue;
    for (const id of [...collection.ancestors, collection.id]) {
      result.get(id)?.add(membership.paper_id);
    }
  }
  return result;
}

// Custom-field lookup rules as backup import and sync report them.
export type MatchKind = 'issn' | 'venue_norm';
export type LookupRuleInput = { match_kind: MatchKind; pattern: string; value: unknown };
/** One row of what taking another rule table would do, against the table here. */
export type RuleLine = {
  op: '+' | '~' | '-';
  match_kind: MatchKind;
  pattern: string;
  value: unknown;
  local_value?: unknown;
};
/** A rule table that differs after a backup import or a sync; see _merge_custom_fields_in_tx. */
export type RuleConflict = {
  field_key: string;
  field_label: string;
  local_count: number;
  incoming_count: number;
  add: number;
  change: number;
  remove: number;
  lines: RuleLine[];
  /** Their whole table, as the rules API takes it. */
  rules: LookupRuleInput[];
};
