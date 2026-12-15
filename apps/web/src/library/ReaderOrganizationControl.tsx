import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '../app/api';
import { PaperCollectionsEditor } from './LibraryDialogs';
import {
  collectionOptions,
  getCachedOrganization,
  setCachedOrganization,
  type LibraryPaper,
  type Organization,
} from './library-state';

export function ReaderOrganizationControl({
  paper,
  organizationRefreshKey = 0,
  onOrganizationChanged,
}: {
  paper: LibraryPaper;
  organizationRefreshKey?: number;
  onOrganizationChanged?: () => void;
}) {
  const [organization, setOrganization] = useState<Organization | null>(() =>
    getCachedOrganization(),
  );
  const [editing, setEditing] = useState(false);

  const refresh = useCallback(() => {
    api<Organization>('/organization')
      .then((value) => {
        setCachedOrganization(value);
        setOrganization(value);
      })
      .catch(() => {
        // Non-blocking in reader header
      });
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh, organizationRefreshKey]);

  const badges = useMemo(() => {
    if (!organization) return [];
    const options = new Map(
      collectionOptions(organization.collections).map((item) => [item.id, item]),
    );
    const matches: { id: string; name: string; path: string; source: 'local' | 'zotero' }[] = [];
    for (const membership of organization.memberships) {
      if (membership.paper_id !== paper.id) continue;
      const col = options.get(membership.collection_id);
      if (!col) continue;
      if (col.source === 'local' || col.parent_id) {
        matches.push({ id: col.id, name: col.name, path: col.path, source: col.source });
      }
    }
    return matches.sort((a, b) => {
      if (a.source !== b.source) return a.source === 'local' ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
  }, [organization, paper.id]);

  return (
    <>
      <div className="reader-org-control">
        {badges.length > 0 && (
          <div className="reader-org-badges" title={badges.map((b) => b.path).join('；')}>
            {badges.slice(0, 2).map((item) => (
              <span
                key={item.id}
                className={item.source === 'zotero' ? 'source-badge' : 'local-badge'}
              >
                {item.name}
              </span>
            ))}
            {badges.length > 2 && <span className="source-badge">+{badges.length - 2}</span>}
          </div>
        )}
        <button
          type="button"
          className="button small reader-organize-btn"
          disabled={!organization}
          title="在阅读时直接将当前文献归入「我的分类」或新建分类"
          onClick={() => setEditing(true)}
        >
          {badges.some((b) => b.source === 'local') ? '修改分类' : '整理分类'}
        </button>
      </div>
      {editing && organization && (
        <PaperCollectionsEditor
          paper={paper}
          organization={organization}
          onSaved={(value) => {
            setCachedOrganization(value);
            setOrganization(value);
            onOrganizationChanged?.();
          }}
          onConflict={refresh}
          onClose={() => setEditing(false)}
        />
      )}
    </>
  );
}
