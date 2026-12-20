import { useEffect, useState } from 'react';
import { SurfaceCard } from '../ui';
import { api } from './api';
import type { RuleConflict } from './library-contract';
import { useRuleConflictsView } from './rule-conflicts';

type Peers = { enabled: boolean; peers: string[] };
type PeerCollection = { id: string; name: string; parent_id: string | null };
export type PullResult = {
  records_merged: number;
  files_fetched: number;
  files_failed: string[];
  bytes: number;
  conflict_count: number;
  /** Rows the custom-field merge changed (groups, fields, values, rules). */
  custom_fields_updated: number;
  rule_conflicts: RuleConflict[];
  rules_version: number;
  seconds: number;
  warnings: string[];
};

/**
 * 从另一台同步: pull one category from a peer named in XUNTU_SYNC_PEERS. Records and PDFs come
 * separately, so only what differs moves. Hidden until the server is set up for it.
 */
export function PeerSyncPanel({
  busy,
  formatBytes,
  onBusy,
  onSynced,
}: {
  busy: boolean;
  formatBytes: (bytes: number) => string;
  onBusy: (busy: boolean) => void;
  onSynced: () => void;
}) {
  const RuleConflicts = useRuleConflictsView();
  const [setup, setSetup] = useState<Peers | null>(null);
  const [peer, setPeer] = useState('');
  const [collections, setCollections] = useState<PeerCollection[] | null>(null);
  const [collection, setCollection] = useState('');
  const [pulling, setPulling] = useState(false);
  const [result, setResult] = useState<PullResult | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    api<Peers>('/sync/peers').then(
      (next) => {
        setSetup(next);
        if (next.enabled) setPeer(next.peers[0] ?? '');
      },
      () => setSetup(null),
    );
  }, []);

  useEffect(() => {
    if (!peer) return;
    const controller = new AbortController();
    setCollections(null);
    setCollection('');
    setError('');
    api<{ collections: PeerCollection[] }>(
      `/sync/peer-collections?${new URLSearchParams({ peer })}`,
      { signal: controller.signal },
    ).then(
      (next) => {
        setCollections(next.collections);
        setCollection((current) =>
          next.collections.some((item) => item.id === current)
            ? current
            : (next.collections[0]?.id ?? ''),
        );
      },
      (failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message);
      },
    );
    return () => controller.abort();
  }, [peer]);

  if (!setup?.enabled || !setup.peers.length) return null;

  async function runPull() {
    setPulling(true);
    onBusy(true);
    setError('');
    setResult(null);
    try {
      setResult(
        await api<PullResult>('/sync/pull', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ peer, collection_id: collection }),
        }),
      );
      onSynced();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setPulling(false);
      onBusy(false);
    }
  }

  return (
    <SurfaceCard as="section" padding="md" className="migration-card">
      <div className="migration-card-head">
        <h3>从另一台同步</h3>
      </div>
      <p className="muted">
        把对方这个分类里新写的、改过的拉过来，缺的 PDF
        一份份补上。只动有差别的；删掉的不会跟着删。要两边一致，在对方也拉一次。字段设置和映射规则跟着文献记录过来：只改了规则、文献都没变时，这一次不会比对。
      </p>
      <div className="migration-checks">
        <label>
          <span>对方</span>
          <select value={peer} disabled={busy} onChange={(event) => setPeer(event.target.value)}>
            {setup.peers.map((url) => (
              <option key={url} value={url}>
                {url}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>分类</span>
          <select
            value={collection}
            disabled={busy || !collections?.length}
            onChange={(event) => setCollection(event.target.value)}
          >
            {(collections ?? []).map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="migration-card-actions">
        <span className="muted">{collections?.length === 0 ? '对方没有分类' : ''}</span>
        <button
          type="button"
          className="button"
          disabled={busy || !collection || !collections?.length}
          onClick={() => void runPull()}
        >
          {pulling ? '正在同步…' : '同步'}
        </button>
      </div>
      {result && (
        <div className="migration-result-box" role="status">
          <strong>同步完成（{result.seconds} 秒）</strong>
          <p>
            记录 {result.records_merged} 篇 · 字段 {result.custom_fields_updated} · PDF{' '}
            {result.files_fetched} 份 · 共 {formatBytes(result.bytes)}
            {result.conflict_count > 0 ? ` · 两边都改过 ${result.conflict_count} 处` : ''}
            {result.files_failed.length > 0
              ? ` · ${result.files_failed.length} 份 PDF 没下完，再点一次会接着下`
              : ''}
          </p>
          {result.warnings.length > 0 && (
            <ul>
              {result.warnings.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {result && (
        <RuleConflicts
          conflicts={result.rule_conflicts}
          version={result.rules_version}
          onTaken={onSynced}
        />
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </SurfaceCard>
  );
}
