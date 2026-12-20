import { apiRaw } from '../../app/api';
import {
  CUSTOM_FIELDS_CHANGED,
  type CustomFieldSchema,
  type FieldDefinition,
} from '../custom-fields';

/** Runs a change against `schema.version`; undefined when it failed (the message is shown). */
export type Mutate = <T>(
  action: (version: number) => Promise<T>,
  papersChanged?: boolean,
) => Promise<T | undefined>;

/** What CustomFieldsDialog hands each tab. `fail` / `say` set the dialog's one status line. */
export type TabProps = {
  schema: CustomFieldSchema;
  busy: boolean;
  mutate: Mutate;
  fail: (failure: unknown) => void;
  say: (text: string) => void;
};

/** A field whose group was deleted counts as ungrouped (''). */
export const groupOf = (field: FieldDefinition, known: ReadonlySet<string>) =>
  field.group_key && known.has(field.group_key) ? field.group_key : '';

/** ISSNs are stored without the hyphen ('0034425X'); people write them '0034-425X'. */
export function formatIssn(raw: string): string {
  const kept = raw.replace(/[^0-9Xx]/g, '').toUpperCase();
  return /^\d{7}[\dX]$/.test(kept) ? `${kept.slice(0, 4)}-${kept.slice(4)}` : raw;
}

/** An alias table file (CSV with a header row) upserted as is; the server lists bad rows (422). */
export const importAliasesCsv = (baseVersion: number, csv: string) =>
  apiRaw<{ count: number; version: number }>('/venue-aliases', {
    method: 'PUT',
    body: JSON.stringify({ base_version: baseVersion, csv, source: 'import' }),
  }).then((result) => {
    window.dispatchEvent(new Event(CUSTOM_FIELDS_CHANGED));
    return result;
  });
