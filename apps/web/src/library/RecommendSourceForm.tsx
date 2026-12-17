import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { collectionOptions, type Organization } from './library-state';
import {
  RECOMMEND_INTERVAL_MINUTES,
  buildRecommendUrl,
  parseRecommendUrl,
  recommendFeedOf,
} from './recommend';
import type { RssFeed } from './rss-types';

/** Choose the collection that does the asking, and the words to ask with. */
export function RecommendSourceForm({
  feeds,
  busy,
  onSubmit,
}: {
  feeds: RssFeed[];
  busy: boolean;
  onSubmit: (feedUrl: string, intervalMinutes: number) => void;
}) {
  const [organization, setOrganization] = useState<Organization | null>(null);
  const [loadError, setLoadError] = useState('');
  const [collectionId, setCollectionId] = useState('');
  const [keywords, setKeywords] = useState('');

  useEffect(() => {
    let open = true;
    api<Organization>('/organization')
      .then((loaded) => open && setOrganization(loaded))
      .catch((failure: Error) => open && setLoadError(failure.message));
    return () => {
      open = false;
    };
  }, []);

  const paperCounts = new Map<string, number>();
  for (const { collection_id: id } of organization?.memberships ?? []) {
    paperCounts.set(id, (paperCounts.get(id) ?? 0) + 1);
  }
  const collections = collectionOptions(organization?.collections ?? []).filter((item) =>
    paperCounts.has(item.id),
  );
  const isZotero = collections.some((item) => item.id === collectionId && item.source === 'zotero');
  const feed = recommendFeedOf(feeds, collectionId);

  return (
    <form
      className="rss-add-form"
      aria-label="按分类推荐"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit(
          buildRecommendUrl(collectionId, keywords),
          feed?.refresh_interval_minutes ?? RECOMMEND_INTERVAL_MINUTES,
        );
      }}
    >
      <div className="comparison-inputs">
        <label className="app-field">
          <span>按分类推荐：拿哪个分类里的文献去找</span>
          <select
            required
            value={collectionId}
            disabled={busy || !organization}
            onChange={(event) => {
              const id = event.target.value;
              const subscribed = recommendFeedOf(feeds, id);
              setCollectionId(id);
              setKeywords(subscribed ? parseRecommendUrl(subscribed.feed_url).keywords : '');
            }}
          >
            <option value="" disabled>
              {organization ? '选择一个分类' : loadError ? '分类没有读取到' : '正在读取分类…'}
            </option>
            {(['local', 'zotero'] as const).map((source) => (
              <optgroup key={source} label={source === 'local' ? '我的分类' : 'Zotero'}>
                {collections
                  .filter((item) => item.source === source)
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {`${item.path}（${paperCounts.get(item.id)} 篇）`}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
        </label>
        <label className="app-field">
          <span>英文关键词（可选，支持 AND / OR / 引号）</span>
          <input
            maxLength={400}
            placeholder={'例如："sea fog" AND (satellite OR forecast)'}
            value={keywords}
            disabled={busy}
            onChange={(event) => setKeywords(event.target.value)}
          />
        </label>
      </div>
      {loadError && (
        <p className="error" role="alert">
          {loadError}
        </p>
      )}
      {isZotero && (
        <p className="muted">
          Zotero 分类在这里是只读的：从推荐里入库的文献不会归进去，也不参与下一次查找。
        </p>
      )}
      <OpenAlexKeyField />
      <div className="rss-form-actions">
        <button type="submit" className="button primary" disabled={busy || !collectionId}>
          {busy ? '正在查询…' : feed ? '更新关键词并刷新' : '开始推荐'}
        </button>
      </div>
    </form>
  );
}

type CredentialMasks = { credential_masks?: { openalex_api_key?: string } };

function OpenAlexKeyField() {
  const [mask, setMask] = useState('');
  const [key, setKey] = useState('');
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');

  useEffect(() => {
    let open = true;
    api<CredentialMasks>('/settings')
      .then((loaded) => open && setMask(loaded.credential_masks?.openalex_api_key ?? ''))
      .catch((failure: Error) => open && setMessage(failure.message));
    return () => {
      open = false;
    };
  }, []);

  async function save() {
    setSaving(true);
    setMessage('');
    try {
      const saved = await api<CredentialMasks>('/settings/credentials', {
        method: 'PUT',
        body: JSON.stringify({ openalex_api_key: key.trim() }),
      });
      const next = saved.credential_masks?.openalex_api_key ?? '';
      setMask(next);
      setKey('');
      setMessage(next ? '已保存，下次查找起使用。' : '已清除。');
    } catch (failure) {
      setMessage((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="rss-openalex-key">
      <summary>{mask ? `OpenAlex API Key：${mask}` : 'OpenAlex API Key（可不填）'}</summary>
      <div>
        <span>
          不填也能用：每个网络每天有 1000 点免费额度，查一次约 25 点，繁忙时会被限流几秒。
          {'填自己的 Key 就用自己的额度。'}
          <a href="https://openalex.org/settings/api" target="_blank" rel="noreferrer">
            免费申请 ↗
          </a>
        </span>
        <input
          type="password"
          autoComplete="off"
          aria-label="OpenAlex API Key"
          placeholder={mask ? '留空保存即清除' : '粘贴 Key'}
          value={key}
          disabled={saving}
          onChange={(event) => setKey(event.target.value)}
        />
        <button
          type="button"
          className="button small"
          disabled={saving || (!key.trim() && !mask)}
          onClick={() => void save()}
        >
          {mask && !key.trim() ? '清除' : '保存'}
        </button>
        {message && <span role="status">{message}</span>}
      </div>
    </details>
  );
}
