import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { SegmentedTabs } from '../ui';
import { CollectionNavigation } from './CollectionNavigation';
import { LibraryDialog } from './LibraryDialog';
import { ZoteroDirectoryImport } from './ZoteroDirectoryImport';
import { collectionOptions, type Collection, type LibraryPaper } from './library-state';
import './zotero-import.css';

type LibraryItem = {
  id: string;
  title: string;
  filename: string;
  year: string | null;
  collection_ids: string[];
};
type LibraryResult = {
  total: number;
  items: LibraryItem[];
  collections: Collection[];
  status: { mode: 'directory' | 'zotero'; error?: string; skipped?: number };
};
type AppInfoPaths = {
  paths: {
    library: string;
    zotero_database_available: boolean;
    detected_zotero_directory?: string;
    detected_zotero_database?: string;
  };
};
type SettingsResponse = {
  version: number;
  values: Record<string, unknown>;
};

export function ZoteroImport({
  defaultMode = 'directory',
  onImported,
  onClose,
  onRefreshed,
}: {
  defaultMode?: 'directory' | 'server';
  onImported: (paper: LibraryPaper) => void;
  onClose: () => void;
  onRefreshed: () => void;
}) {
  const [mode, setMode] = useState<'directory' | 'server'>(defaultMode);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState('');
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<LibraryResult | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [loading, setLoading] = useState(true);
  const [generation, setGeneration] = useState(0);
  const [detectedPath, setDetectedPath] = useState('');
  const [detectedDb, setDetectedDb] = useState('');
  const [zoteroConnected, setZoteroConnected] = useState(false);
  const [customPath, setCustomPath] = useState('');
  useEffect(() => {
    let active = true;
    api<AppInfoPaths>('/app-info')
      .then((info) => {
        if (!active) return;
        const connected = Boolean(info.paths.zotero_database_available);
        const detected = info.paths.detected_zotero_directory || '';
        const detectedDatabase = info.paths.detected_zotero_database || '';
        setZoteroConnected(connected);
        setDetectedPath(detected);
        setDetectedDb(detectedDatabase);
        if (connected) {
          setMode('server');
        } else if (detected) {
          setCustomPath(detected);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);
  async function connectLocalZotero(targetPath: string, targetDb = '') {
    const trimmed = targetPath.trim();
    if (!trimmed) return;
    setBusy('connect');
    setError('');
    try {
      const current = await api<SettingsResponse>('/settings');
      await api('/settings', {
        method: 'PUT',
        body: JSON.stringify({
          version: current.version,
          values: {
            ...current.values,
            library_path: trimmed,
            zotero_database: targetDb.trim(),
          },
        }),
      });
      setZoteroConnected(true);
      setMode('server');
      setSelected('');
      setOffset(0);
      setGeneration((value) => value + 1);
      onRefreshed();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy('');
    }
  }
  useEffect(() => {
    if (mode !== 'server') return;
    const controller = new AbortController();
    setLoading(true);
    const delay = query ? 200 : 0;
    const timer = setTimeout(() => {
      const params = new URLSearchParams({ q: query, limit: '30', offset: String(offset) });
      if (selected) params.set('collection_id', selected);
      api<LibraryResult>(`/library?${params}`, { signal: controller.signal })
        .then((value) => {
          setResult(value);
          setError('');
        })
        .catch((failure) => {
          if (!controller.signal.aborted) setError((failure as Error).message);
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
    }, delay);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, selected, offset, generation, mode]);
  async function refresh() {
    setBusy('refresh');
    setError('');
    try {
      await api('/library/refresh', { method: 'POST' });
      setSelected('');
      setOffset(0);
      setGeneration((value) => value + 1);
      onRefreshed();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy('');
    }
  }
  async function importItem(item: LibraryItem) {
    setBusy(item.id);
    setError('');
    try {
      onImported(
        await api<LibraryPaper>('/papers', {
          method: 'POST',
          body: JSON.stringify({ library_id: item.id, parse: false }),
        }),
      );
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy('');
    }
  }
  const paths = new Map(
    collectionOptions(result?.collections || []).map((item) => [item.id, item]),
  );
  return (
    <LibraryDialog
      title="从 Zotero 导入"
      size="lg"
      busy={!!busy}
      onClose={onClose}
      className="zotero-dialog"
    >
      <SegmentedTabs
        items={[
          { id: 'server', label: '本机 Zotero 直连', disabled: !!busy },
          { id: 'directory', label: '选择目录上传', disabled: !!busy },
        ]}
        value={mode}
        onChange={setMode}
        variant="pills"
        roleType="group"
        aria-label="选择导入方式"
        withViewTransition={false}
      />
      {detectedPath && !zoteroConnected && result?.status.mode !== 'zotero' && (
        <div className="zotero-quick-connect">
          <span>
            已检测到本机 Zotero 配置：附件目录 <code>{detectedPath}</code>
            {detectedDb ? (
              <>
                {' '}
                · 数据库 <code>{detectedDb}</code>
              </>
            ) : null}
            （无需关闭 Zotero）
          </span>
          <button
            className="button primary small"
            disabled={!!busy}
            onClick={() => void connectLocalZotero(detectedPath, detectedDb)}
          >
            {busy === 'connect' ? '正在连接…' : '一键直连读取'}
          </button>
        </div>
      )}
      {mode === 'directory' ? (
        <ZoteroDirectoryImport
          onBusy={(value) => setBusy(value ? 'directory' : '')}
          onRefreshed={onRefreshed}
        />
      ) : (
        <>
          <div className="import-toolbar">
            <input
              autoFocus
              aria-label="搜索 Zotero 文档"
              placeholder="搜索文档标题或文件名"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setOffset(0);
              }}
            />
            <button className="button" disabled={!!busy} onClick={() => void refresh()}>
              {busy === 'refresh' ? '刷新中…' : '刷新文献库'}
            </button>
          </div>
          {result?.status.mode === 'directory' && (
            <div className="zotero-manual-connect">
              <div className="zotero-manual-connect-row">
                <input
                  aria-label="本机 Zotero 数据目录路径"
                  placeholder="输入含 zotero.sqlite 的数据目录路径（例如 C:\Users\用户名\Zotero）"
                  value={customPath}
                  onChange={(event) => setCustomPath(event.target.value)}
                />
                <button
                  className="button primary"
                  disabled={!!busy || !customPath.trim()}
                  onClick={() => void connectLocalZotero(customPath)}
                >
                  {busy === 'connect' ? '连接中…' : '直连读取'}
                </button>
              </div>
            </div>
          )}
          {!!result?.status.skipped && (
            <p className="muted">
              {result.status.skipped} 个 PDF
              附件未列出：文件尚未下载、位于扫描目录之外，或使用了未支持的相对链接路径。
            </p>
          )}
          {(error || result?.status.error) && (
            <p className="error" role="alert">
              {error || result?.status.error}
            </p>
          )}
          <div className="import-browser">
            {!!result?.collections.length && (
              <nav className="import-collections" aria-label="导入来源分类">
                <button
                  className="collection-choice"
                  aria-current={!selected ? 'true' : undefined}
                  onClick={() => {
                    setSelected('');
                    setOffset(0);
                  }}
                >
                  全部可导入文档
                </button>
                <CollectionNavigation
                  collections={result.collections}
                  selected={selected}
                  onSelect={(id) => {
                    setSelected(id);
                    setOffset(0);
                  }}
                />
              </nav>
            )}
            <div className="import-results" aria-busy={loading}>
              {loading ? (
                <p className="muted" role="status">
                  正在读取文献库…
                </p>
              ) : (
                <div className="import-list">
                  {result?.items.map((item) => (
                    <button key={item.id} disabled={!!busy} onClick={() => void importItem(item)}>
                      <strong>{item.title}</strong>
                      <small>
                        {item.year || ''} · {item.filename}
                      </small>
                      <small className="import-memberships">
                        {item.collection_ids
                          .map((id) => paths.get(id))
                          .filter((value) => value?.parent_id)
                          .map((value) => value!.path)
                          .join('；')}
                      </small>
                      <span>{busy === item.id ? '导入中…' : '导入'}</span>
                    </button>
                  ))}
                </div>
              )}
              {!loading && !result?.items.length && !error && (
                <p className="muted">没有匹配的 PDF。</p>
              )}
            </div>
          </div>
          <footer className="import-pagination">
            <span className="muted">{result?.total || 0} 篇可导入文档</span>
            <button
              className="button"
              disabled={loading || !!busy || offset === 0}
              onClick={() => setOffset((value) => Math.max(0, value - 30))}
            >
              上一页
            </button>
            <button
              className="button"
              disabled={loading || !!busy || offset + 30 >= (result?.total || 0)}
              onClick={() => setOffset((value) => value + 30)}
            >
              下一页
            </button>
          </footer>
        </>
      )}
    </LibraryDialog>
  );
}
