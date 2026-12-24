import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { ChoiceCardGroup, NoticeBanner } from '../ui';
import { LibraryDialog } from './LibraryDialog';
import {
  collectionOptions,
  descendantIds,
  localMemberships,
  type Collection,
  type LibraryPaper,
  type Organization,
} from './library-state';
import './library-dialogs.css';

export { LibraryDialog };

export function CollectionEditor({
  collection,
  parentId,
  organization,
  onSaved,
  onClose,
  onConflict,
}: {
  collection?: Collection;
  parentId: string | null;
  organization: Organization;
  onSaved: (value: Organization) => void;
  onClose: () => void;
  onConflict: () => void;
}) {
  const [name, setName] = useState(collection?.name || '');
  const [parent, setParent] = useState(collection?.parent_id || parentId || '');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [baseVersion, setBaseVersion] = useState(organization.version);
  const stale = organization.version !== baseVersion;
  const excluded = collection
    ? descendantIds(organization.collections, collection.id)
    : new Set<string>();
  const options = collectionOptions(organization.collections).filter(
    (item) => item.source === 'local' && !excluded.has(item.id),
  );
  const hasChildren =
    collection && organization.collections.some((item) => item.parent_id === collection.id);
  function reload() {
    if (collection) {
      const current = organization.collections.find((item) => item.id === collection.id);
      if (!current) {
        onClose();
        return;
      }
      setName(current.name);
      setParent(current.parent_id || '');
    } else if (parent && !organization.collections.some((item) => item.id === parent)) {
      setParent('');
    }
    setBaseVersion(organization.version);
    setDeleting(false);
    setError('');
  }
  async function save(remove = false) {
    if (busy || stale) return;
    setBusy(true);
    setError('');
    try {
      const path = collection
        ? `/collections/${encodeURIComponent(collection.id)}`
        : '/collections';
      const value = await api<Organization>(remove ? `${path}?base_version=${baseVersion}` : path, {
        method: remove ? 'DELETE' : collection ? 'PUT' : 'POST',
        ...(remove
          ? {}
          : {
              body: JSON.stringify({
                base_version: baseVersion,
                name: name.trim(),
                parent_id: parent || null,
              }),
            }),
      });
      onSaved(value);
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
      onConflict();
    } finally {
      setBusy(false);
    }
  }
  return (
    <LibraryDialog title={collection ? '编辑分类' : '新建分类'} busy={busy} onClose={onClose}>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <label>
          分类名称
          <input
            autoFocus
            required
            maxLength={120}
            value={name}
            disabled={busy}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label>
          上级分类
          <select
            value={parent}
            disabled={busy}
            onChange={(event) => setParent(event.target.value)}
          >
            <option value="">我的分类（顶层）</option>
            {options.map((item) => (
              <option key={item.id} value={item.id}>
                {item.path}
              </option>
            ))}
          </select>
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {stale && (
          <div className="organization-reload">
            <p>分类已更新。重新载入会替换当前编辑内容，请核对后再保存。</p>
            <button className="button" type="button" disabled={busy} onClick={reload}>
              重新载入分类
            </button>
          </div>
        )}
        {deleting && <p>删除这个分类后，文档及阅读记录仍保留在文献库中。</p>}
        {hasChildren && <p className="muted">删除前请先移动或删除子分类。</p>}
        <footer>
          {collection && (
            <button
              className="button danger"
              type="button"
              disabled={busy || stale || !!hasChildren}
              onClick={() => {
                if (deleting) void save(true);
                else setDeleting(true);
              }}
            >
              {deleting ? '确认删除分类' : '删除分类'}
            </button>
          )}
          <button className="button" type="button" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button className="button primary" disabled={busy || stale || !name.trim()}>
            {busy ? '保存中…' : '保存'}
          </button>
        </footer>
      </form>
    </LibraryDialog>
  );
}

export function PaperCollectionsEditor({
  paper,
  organization,
  onSaved,
  onClose,
  onConflict,
}: {
  paper: LibraryPaper;
  organization: Organization;
  onSaved: (value: Organization) => void;
  onClose: () => void;
  onConflict: () => void;
}) {
  const [orgSnapshot, setOrgSnapshot] = useState(organization);
  const [selected, setSelected] = useState(new Set(localMemberships(organization, paper.id)));
  const [baseVersion, setBaseVersion] = useState(organization.version);
  const stale = orgSnapshot.version !== baseVersion;
  const [filterText, setFilterText] = useState('');
  const [newColName, setNewColName] = useState('');
  const [newColParent, setNewColParent] = useState('');
  const [creatingCol, setCreatingCol] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setOrgSnapshot(organization);
  }, [organization]);

  const options = collectionOptions(orgSnapshot.collections);
  const local = options.filter((item) => item.source === 'local');
  const loweredFilter = filterText.trim().toLocaleLowerCase();
  const visibleLocal = loweredFilter
    ? local.filter((item) => item.path.toLocaleLowerCase().includes(loweredFilter))
    : local;
  const sourceIds = new Set(
    orgSnapshot.memberships
      .filter((item) => item.paper_id === paper.id)
      .map((item) => item.collection_id),
  );
  const source = options.filter(
    (item) => item.source === 'zotero' && item.parent_id && sourceIds.has(item.id),
  );

  async function createQuickCollection() {
    const cleanName = newColName.trim();
    if (!cleanName || busy || creatingCol || stale) return;
    setCreatingCol(true);
    setError('');
    try {
      const prevIds = new Set(local.map((item) => item.id));
      const nextOrg = await api<Organization>('/collections', {
        method: 'POST',
        body: JSON.stringify({
          base_version: baseVersion,
          name: cleanName,
          parent_id: newColParent || null,
        }),
      });
      setOrgSnapshot(nextOrg);
      setBaseVersion(nextOrg.version);
      onSaved(nextOrg);
      const added = nextOrg.collections.find(
        (item) => item.source === 'local' && !prevIds.has(item.id),
      );
      if (added) {
        setSelected((prev) => new Set(prev).add(added.id));
      }
      setNewColName('');
      setFilterText('');
    } catch (failure) {
      setError((failure as Error).message);
      onConflict();
    } finally {
      setCreatingCol(false);
    }
  }

  async function save() {
    if (busy || creatingCol || stale) return;
    setBusy(true);
    setError('');
    try {
      const value = await api<Organization>(`/papers/${paper.id}/collections`, {
        method: 'PUT',
        body: JSON.stringify({ base_version: baseVersion, collection_ids: [...selected] }),
      });
      onSaved(value);
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
      onConflict();
    } finally {
      setBusy(false);
    }
  }
  return (
    <LibraryDialog title="整理分类" busy={busy || creatingCol} onClose={onClose}>
      <p className="organize-paper-title">{paper.title}</p>
      {!!source.length && (
        <div className="source-classifications">
          <strong>Zotero 分类</strong>
          {source.map((item) => (
            <p key={item.id}>{item.path}</p>
          ))}
        </div>
      )}
      <div className="quick-create-collection-row">
        <input
          type="text"
          maxLength={120}
          placeholder="快速新建分类名称…"
          aria-label="快速新建分类名称"
          value={newColName}
          disabled={busy || creatingCol || stale}
          onChange={(event) => setNewColName(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              void createQuickCollection();
            }
          }}
        />
        {local.length > 0 && (
          <select
            aria-label="新建分类的上级分类"
            value={newColParent}
            disabled={busy || creatingCol || stale}
            onChange={(event) => setNewColParent(event.target.value)}
          >
            <option value="">顶层分类</option>
            {local.map((item) => (
              <option key={item.id} value={item.id}>
                {item.path}
              </option>
            ))}
          </select>
        )}
        <button
          type="button"
          className="button small"
          disabled={busy || creatingCol || stale || !newColName.trim()}
          onClick={() => void createQuickCollection()}
        >
          {creatingCol ? '创建中…' : '＋ 新建并勾选'}
        </button>
      </div>
      {local.length > 6 && (
        <input
          type="search"
          className="collection-filter-input"
          placeholder="筛选我的分类…"
          aria-label="筛选我的分类"
          value={filterText}
          disabled={busy || creatingCol}
          onChange={(event) => setFilterText(event.target.value)}
        />
      )}
      {!local.length && <p className="muted">暂无个人分类，可在上方输入名称直接创建。</p>}
      <div className="membership-options">
        {visibleLocal.map((item) => (
          <label key={item.id}>
            <input
              type="checkbox"
              disabled={busy || creatingCol}
              checked={selected.has(item.id)}
              onChange={(event) => {
                const next = new Set(selected);
                if (event.target.checked) next.add(item.id);
                else next.delete(item.id);
                setSelected(next);
              }}
            />
            <span>{item.path}</span>
          </label>
        ))}
        {local.length > 0 && visibleLocal.length === 0 && (
          <p className="muted">没有匹配的分类，可直接在上方创建「{filterText.trim()}」。</p>
        )}
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {stale && (
        <div className="organization-reload">
          <p>分类已更新。重新载入会替换当前勾选，请核对后再保存。</p>
          <button
            className="button"
            disabled={busy || creatingCol}
            onClick={() => {
              setSelected(new Set(localMemberships(orgSnapshot, paper.id)));
              setBaseVersion(orgSnapshot.version);
              setError('');
            }}
          >
            重新载入分类
          </button>
        </div>
      )}
      <footer>
        <button className="button" disabled={busy || creatingCol} onClick={onClose}>
          取消
        </button>
        <button
          className="button primary"
          disabled={busy || creatingCol || stale || !local.length}
          onClick={() => void save()}
        >
          {busy ? '保存中…' : '保存分类'}
        </button>
      </footer>
    </LibraryDialog>
  );
}

export function AttachPaperDialog({
  paper,
  candidates,
  onAttached,
  onClose,
}: {
  paper: LibraryPaper;
  candidates: LibraryPaper[];
  onAttached: (targetParentId: string) => void;
  onClose: () => void;
}) {
  const [targetId, setTargetId] = useState(candidates[0]?.id || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!targetId || busy) return;
    setBusy(true);
    setError('');
    try {
      const res = await api<{ parent_paper_id: string }>(
        `/papers/${encodeURIComponent(paper.id)}/attach`,
        {
          method: 'POST',
          body: JSON.stringify({ target_parent_id: targetId }),
        },
      );
      onAttached(res.parent_paper_id || targetId);
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <LibraryDialog title="合并到主体文献" busy={busy} onClose={onClose}>
      <form onSubmit={(event) => void submit(event)}>
        <p className="organize-paper-title">{paper.title}</p>
        {candidates.length === 0 ? (
          <p className="muted">暂无其他可合并的主体文献。</p>
        ) : (
          <label>
            选择目标主体文献
            <select
              value={targetId}
              disabled={busy}
              onChange={(event) => setTargetId(event.target.value)}
            >
              {candidates.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title}（{item.media_kind === 'web' ? '网页/文档' : 'PDF'} · {item.filename}
                  ）
                </option>
              ))}
            </select>
          </label>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <footer>
          <button type="button" className="button" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button
            type="submit"
            className="button primary"
            disabled={busy || !targetId || candidates.length === 0}
          >
            {busy ? '合并中…' : '确认合并'}
          </button>
        </footer>
      </form>
    </LibraryDialog>
  );
}

export function DeletePaperDialog({
  paper,
  childCount,
  onDeleted,
  onClose,
}: {
  paper: LibraryPaper;
  childCount: number;
  onDeleted: () => void;
  onClose: () => void;
}) {
  const [cascade, setCascade] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function confirmDelete() {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await api(`/papers/${encodeURIComponent(paper.id)}?cascade=${cascade ? 'true' : 'false'}`, {
        method: 'DELETE',
      });
      onDeleted();
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <LibraryDialog title="删除文献" busy={busy} onClose={onClose} size="sm">
      <p className="organize-paper-title">{paper.title}</p>
      <NoticeBanner tone="danger">
        将彻底移除条目及其快照、高亮、笔记与解析记录（无法撤销）。
      </NoticeBanner>
      {childCount > 0 && (
        <label className="web-import-checkbox" style={{ marginTop: 12 }}>
          <input
            type="checkbox"
            checked={cascade}
            disabled={busy}
            onChange={(event) => setCascade(event.target.checked)}
          />
          同时删除挂载的 {childCount} 个子附件
        </label>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <footer>
        <button type="button" className="button" disabled={busy} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="button danger-solid"
          disabled={busy}
          onClick={() => void confirmDelete()}
        >
          {busy ? '删除中…' : '确认彻底删除'}
        </button>
      </footer>
    </LibraryDialog>
  );
}

export function BatchCollectionsDialog({
  papers,
  organization,
  onSaved,
  onConflict,
  onClose,
}: {
  papers: LibraryPaper[];
  organization: Organization;
  onSaved: (value: Organization) => void;
  onConflict: () => void;
  onClose: () => void;
}) {
  const [selectedCollections, setSelectedCollections] = useState<Set<string>>(() => new Set());
  const [mode, setMode] = useState<'add' | 'replace' | 'remove'>('add');
  const [baseVersion, setBaseVersion] = useState(organization.version);
  const stale = organization.version !== baseVersion;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const localOptions = collectionOptions(organization.collections).filter(
    (item) => item.source === 'local',
  );

  async function save() {
    if (busy || stale) return;
    setBusy(true);
    setError('');
    try {
      const value = await api<Organization>('/organization/batch-memberships', {
        method: 'POST',
        body: JSON.stringify({
          base_version: baseVersion,
          paper_ids: papers.map((item) => item.id),
          collection_ids: [...selectedCollections],
          mode,
        }),
      });
      onSaved(value);
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
      onConflict();
    } finally {
      setBusy(false);
    }
  }

  return (
    <LibraryDialog title={`批量整理分类（已选 ${papers.length} 篇）`} busy={busy} onClose={onClose}>
      <div style={{ marginBottom: 12 }}>
        <ChoiceCardGroup
          ariaLabel="批量归类方式"
          variant="compact"
          columns={3}
          disabled={busy}
          options={[
            { value: 'add', label: '追加加入' },
            { value: 'replace', label: '覆盖替换' },
            { value: 'remove', label: '从所选移出' },
          ]}
          value={mode}
          onChange={(nextMode) => setMode(nextMode)}
        />
      </div>
      {!localOptions.length ? (
        <p className="muted">请先在左侧「我的分类」中新建分类。</p>
      ) : (
        <div className="membership-options">
          {localOptions.map((item) => (
            <label key={item.id}>
              <input
                type="checkbox"
                disabled={busy}
                checked={selectedCollections.has(item.id)}
                onChange={(event) => {
                  const next = new Set(selectedCollections);
                  if (event.target.checked) next.add(item.id);
                  else next.delete(item.id);
                  setSelectedCollections(next);
                }}
              />
              <span>{item.path}</span>
            </label>
          ))}
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {stale && (
        <div className="organization-reload">
          <p>分类已更新。点击重新同步版本后再提交批量更改。</p>
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => {
              setBaseVersion(organization.version);
              setError('');
            }}
          >
            同步最新分类版本
          </button>
        </div>
      )}
      <footer>
        <button type="button" className="button" disabled={busy} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="button primary"
          disabled={
            busy ||
            stale ||
            !localOptions.length ||
            (mode !== 'replace' && selectedCollections.size === 0)
          }
          onClick={() => void save()}
        >
          {busy ? '保存中…' : '应用到所选文献'}
        </button>
      </footer>
    </LibraryDialog>
  );
}

export function BatchDeletePapersDialog({
  papers,
  onDeleted,
  onClose,
}: {
  papers: LibraryPaper[];
  onDeleted: () => void;
  onClose: () => void;
}) {
  const [cascade, setCascade] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function confirmDelete() {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await api('/papers/batch/delete', {
        method: 'POST',
        body: JSON.stringify({
          paper_ids: papers.map((item) => item.id),
          cascade,
        }),
      });
      onDeleted();
      onClose();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <LibraryDialog
      title={`批量删除文献（${papers.length} 篇）`}
      busy={busy}
      onClose={onClose}
      size="sm"
    >
      <NoticeBanner tone="danger">
        将彻底移除所选 {papers.length} 篇文献及其快照、标注与笔记（无法撤销）。
      </NoticeBanner>
      <ul className="batch-delete-preview">
        {papers.slice(0, 6).map((item) => (
          <li key={item.id}>{item.title}</li>
        ))}
        {papers.length > 6 && <li>……等共 {papers.length} 篇</li>}
      </ul>
      <label className="web-import-checkbox" style={{ marginTop: 12 }}>
        <input
          type="checkbox"
          checked={cascade}
          disabled={busy}
          onChange={(event) => setCascade(event.target.checked)}
        />
        同时删除挂载的子附件
      </label>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <footer>
        <button type="button" className="button" disabled={busy} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="button danger-solid"
          disabled={busy}
          onClick={() => void confirmDelete()}
        >
          {busy ? '删除中…' : `确认彻底删除 ${papers.length} 篇`}
        </button>
      </footer>
    </LibraryDialog>
  );
}
