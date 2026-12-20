import { useCallback, useState } from 'react';
import { ApiError } from '../app/api';
import { SegmentedTabs } from '../ui';
import { CUSTOM_FIELDS_CHANGED, type CustomFieldSchema } from './custom-fields';
import { FieldsTab } from './custom-fields/FieldsTab';
import { PackTab } from './custom-fields/PackTab';
import type { TabProps } from './custom-fields/shared';
import { VenuesTab } from './custom-fields/VenuesTab';
import { LibraryDialog } from './LibraryDialog';
import type { LibraryPaper } from './library-state';
import './custom-fields.css';

export type CustomFieldsTab = 'fields' | 'venues' | 'pack';

const TABS = [
  { id: 'fields', label: '字段与分组' },
  { id: 'venues', label: '期刊关联与未匹配归并' },
  { id: 'pack', label: '导出与导入分享包' },
] as const;

/**
 * 管理字段: fields and groups, venue rules and aliases, share packs. Schema changes announce
 * themselves (CUSTOM_FIELDS_CHANGED); `onPapersChanged` asks the caller to refetch papers after
 * anything that changes their projected values (rules, aliases, pack import, field edits).
 */
export function CustomFieldsDialog({
  schema: given,
  papers,
  onClose,
  onPapersChanged,
  initialTab = 'fields',
}: {
  schema: CustomFieldSchema;
  papers: LibraryPaper[];
  onClose: () => void;
  onPapersChanged: () => void;
  initialTab?: CustomFieldsTab;
}) {
  const [tab, setTab] = useState<CustomFieldsTab>(initialTab);
  // The last mutation's schema stands in until the reloaded one (same or newer) arrives.
  const [saved, setSaved] = useState(given);
  const schema = given.version >= saved.version ? given : saved;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const fail = useCallback((failure: unknown) => {
    setNotice('');
    setError((failure as Error).message);
  }, []);
  const say = useCallback((text: string) => {
    setError('');
    setNotice(text);
  }, []);

  async function mutate<T>(action: (version: number) => Promise<T>, papersChanged = true) {
    setBusy(true);
    say('');
    try {
      const result = await action(schema.version);
      const version = (result as { version?: unknown } | undefined)?.version;
      if (typeof version === 'number') {
        setSaved(
          'groups' in (result as object) ? (result as CustomFieldSchema) : { ...schema, version },
        );
      }
      if (papersChanged) onPapersChanged();
      return result;
    } catch (failure) {
      // Someone else changed the schema: load theirs, keep the server's message.
      if (failure instanceof ApiError && failure.status === 409) {
        window.dispatchEvent(new Event(CUSTOM_FIELDS_CHANGED));
      }
      fail(failure);
      return undefined;
    } finally {
      setBusy(false);
    }
  }

  const props: TabProps = { schema, busy, mutate, fail, say };
  return (
    <LibraryDialog
      title="管理字段"
      size="xl"
      busy={busy}
      onClose={onClose}
      className="custom-fields-dialog"
    >
      <SegmentedTabs
        items={TABS}
        value={tab}
        onChange={(next) => {
          say('');
          setTab(next);
        }}
        aria-label="管理字段"
        idPrefix="custom-fields"
      />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="custom-fields-notice" role="status">
          {notice}
        </p>
      )}
      <div
        role="tabpanel"
        id={`custom-fields-panel-${tab}`}
        aria-labelledby={`custom-fields-tab-${tab}`}
      >
        {tab === 'fields' ? (
          <FieldsTab {...props} papers={papers} />
        ) : tab === 'venues' ? (
          <VenuesTab {...props} />
        ) : (
          <PackTab {...props} />
        )}
      </div>
    </LibraryDialog>
  );
}
