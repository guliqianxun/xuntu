import { useEffect, useMemo, useState } from 'react';
import {
  collectionOptions,
  collectionPaperIds,
  DATA_MIGRATION_EVENT,
  type CollectionOption,
  type Organization,
} from '../library/library-state';
import { SurfaceCard } from '../ui';
import { api } from './api';
import {
  branchState,
  readCarrySelection,
  saveCarrySelection,
  selectionParams,
  toggleBranch,
  type CarrySelection,
} from './carry-selection';

type Preview = {
  paper_count: number;
  metadata_bytes: number;
  files_bytes: number;
  /** Papers whose PDFs the other machine was last seen to have. */
  held_count: number;
  held_bytes: number;
  max_bytes: number;
};

const GROUPS = [
  { source: 'local', label: '我的分类' },
  { source: 'zotero', label: 'Zotero 分类' },
] as const;

/**
 * 按分类带走: part of the library in one bundle, to work on elsewhere and bring back the same way.
 * Loading is the ordinary import below, on either side.
 */
export function CarryPanel({
  busy,
  exporting,
  formatBytes,
  onExport,
}: {
  busy: boolean;
  exporting: boolean;
  formatBytes: (bytes: number) => string;
  onExport: (params: URLSearchParams) => void;
}) {
  const [organization, setOrganization] = useState<Organization | null>(null);
  const [selection, setSelection] = useState<CarrySelection>(readCarrySelection);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [skipHeld, setSkipHeld] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    const load = () =>
      api<Organization>('/organization').then(
        (next) => {
          if (!live) return;
          setOrganization(next);
          const known = new Set(next.collections.map((item) => item.id));
          setSelection((current) => ({
            ...current,
            ids: new Set([...current.ids].filter((id) => known.has(id))),
          }));
        },
        (failure: Error) => live && setError(failure.message),
      );
    void load();
    window.addEventListener(DATA_MIGRATION_EVENT, load);
    return () => {
      live = false;
      window.removeEventListener(DATA_MIGRATION_EVENT, load);
    };
  }, []);

  const options = useMemo(
    () => (organization ? collectionOptions(organization.collections) : []),
    [organization],
  );
  const counts = useMemo(
    () => (organization ? collectionPaperIds(organization) : new Map<string, Set<string>>()),
    [organization],
  );
  const nothing = selection.ids.size === 0 && !selection.unfiled;

  useEffect(() => {
    if (nothing || !organization) return;
    const controller = new AbortController();
    api<Preview>(`/migration/selection?${selectionParams(selection)}`, {
      signal: controller.signal,
    }).then(
      (next) => {
        setError('');
        setPreview(next);
      },
      (failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message);
      },
    );
    return () => controller.abort();
  }, [selection, nothing, organization]);

  function change(next: CarrySelection) {
    setSelection(next);
    setPreview(null);
    saveCarrySelection(next);
  }

  const shown = nothing ? null : preview;
  const skipping = skipHeld && !!shown?.held_count;
  const bytes = shown
    ? shown.metadata_bytes + shown.files_bytes - (skipping ? shown.held_bytes : 0)
    : 0;
  const tooBig = !!shown && bytes > shown.max_bytes;
  const everything = options.length > 0 && selection.ids.size === options.length;

  return (
    <SurfaceCard as="section" padding="md" className="migration-card">
      <div className="migration-card-head">
        <h3>按分类带走</h3>
        <button
          type="button"
          className="text-button"
          disabled={busy || !organization}
          onClick={() =>
            change(
              everything && selection.unfiled
                ? { ids: new Set(), unfiled: false }
                : { ids: new Set(options.map((item) => item.id)), unfiled: true },
            )
          }
        >
          {everything && selection.unfiled ? '全不选' : '全选'}
        </button>
      </div>
      <p className="muted">
        勾好分类，导出成一个包，到另一台机器的「导入迁移包」里加载。在那边读完，用同样的办法带回来：两边新写的、改过的会合到一起；删掉的不会跟着删。
      </p>

      <div className="carry-tree">
        {GROUPS.map(({ source, label }) => {
          const group = options.filter((item) => item.source === source);
          if (!group.length) return null;
          return (
            <details key={source} open={source === 'local' || undefined}>
              <summary>
                {label} <small className="muted">{group.length}</small>
              </summary>
              {group.map((item) => (
                <CategoryRow
                  key={item.id}
                  item={item}
                  state={branchState(options, selection.ids, item.id)}
                  count={counts.get(item.id)?.size ?? 0}
                  disabled={busy}
                  onToggle={() =>
                    change({ ...selection, ids: toggleBranch(options, selection.ids, item.id) })
                  }
                />
              ))}
            </details>
          );
        })}
        <label>
          <input
            type="checkbox"
            checked={selection.unfiled}
            disabled={busy || !organization}
            onChange={(event) => change({ ...selection, unfiled: event.target.checked })}
          />
          <span>未分类的文档</span>
        </label>
      </div>

      {!!shown?.held_count && (
        <div className="migration-checks">
          <label>
            <input
              type="checkbox"
              checked={skipHeld}
              disabled={busy}
              onChange={(event) => setSkipHeld(event.target.checked)}
            />
            <span>
              那边已经有的 {shown.held_count} 篇不重复带 PDF（省 {formatBytes(shown.held_bytes)}）
            </span>
          </label>
        </div>
      )}

      <div className="migration-card-actions">
        <span className={tooBig || error ? 'error' : 'muted'} role="status">
          {error ||
            (nothing
              ? '还没有选分类'
              : !shown
                ? '正在统计…'
                : tooBig
                  ? `${shown.paper_count} 篇 · 约 ${formatBytes(bytes)}，超过 ${formatBytes(shown.max_bytes)}，另一台收不下，请少选几个分类`
                  : `${shown.paper_count} 篇 · ${bytes ? `约 ${formatBytes(bytes)}` : '只带笔记与标注'}`)}
        </span>
        <button
          type="button"
          className="button"
          disabled={busy || !shown?.paper_count || tooBig}
          onClick={() => {
            const params = selectionParams(selection);
            params.set('scope', 'full');
            params.set('skip_held_files', String(skipping));
            onExport(params);
          }}
        >
          {exporting ? '正在打包…' : '导出选中的分类'}
        </button>
      </div>
    </SurfaceCard>
  );
}

function CategoryRow({
  item,
  state,
  count,
  disabled,
  onToggle,
}: {
  item: CollectionOption;
  state: 'all' | 'some' | 'none';
  count: number;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <label style={{ paddingInlineStart: `${item.depth * 18}px` }}>
      <input
        type="checkbox"
        ref={(box) => {
          if (box) box.indeterminate = state === 'some';
        }}
        checked={state === 'all'}
        disabled={disabled}
        onChange={onToggle}
      />
      <span title={item.path}>{item.name}</span>
      <small className="muted">{count} 篇</small>
    </label>
  );
}
