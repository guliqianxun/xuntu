import { useState } from 'react';
import { api } from '../app/api';
import { Badge } from '../ui';
import { LibraryDialog } from './LibraryDialog';
import { RecommendSourceForm } from './RecommendSourceForm';
import { parseRecommendUrl } from './recommend';
import {
  ARXIV_PRESETS,
  FEED_INTERVAL_OPTIONS,
  GITHUB_TRENDING_LANGUAGES,
  HF_PRESETS,
  buildGithubTrendingTitle,
  buildGithubTrendingUrl,
  formatCompactTimestamp,
  formatFullTimestamp,
  formatIntervalShort,
} from './rss-inbox-state';
import {
  emitRssChanged,
  type RssFeed,
  type RssFeedsResponse,
  type RssSchedulerStatus,
} from './rss-types';

export function RssManageDialog({
  feeds,
  scheduler,
  onChanged,
  onClose,
}: {
  feeds: RssFeed[];
  scheduler?: RssSchedulerStatus;
  onChanged: () => void;
  onClose: () => void;
}) {
  const [feedUrl, setFeedUrl] = useState('');
  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('');
  const [intervalMinutes, setIntervalMinutes] = useState<number>(0);

  const [githubLang, setGithubLang] = useState<string>('python');
  const [customGithubLang, setCustomGithubLang] = useState<string>('');

  const [opmlXml, setOpmlXml] = useState('');
  const [busy, setBusy] = useState(false);
  const [refreshingId, setRefreshingId] = useState<string | null>(null);
  const [updatingFeedId, setUpdatingFeedId] = useState<string | null>(null);
  const [confirmUnsubId, setConfirmUnsubId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const effectiveGithubLang = customGithubLang.trim() || githubLang;
  const githubDailyUrl = buildGithubTrendingUrl(effectiveGithubLang, 'daily');
  const githubWeeklyUrl = buildGithubTrendingUrl(effectiveGithubLang, 'weekly');
  const githubDailySubscribed = feeds.some((item) => item.feed_url === githubDailyUrl);
  const githubWeeklySubscribed = feeds.some((item) => item.feed_url === githubWeeklyUrl);

  async function subscribe(
    targetUrl: string,
    targetTitle = '',
    targetCategory = '',
    targetIntervalMinutes = intervalMinutes,
  ) {
    const clean = targetUrl.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api<{ feed: RssFeed; added_entries: number }>('/rss/feeds', {
        method: 'POST',
        body: JSON.stringify({
          feed_url: clean,
          title: targetTitle.trim(),
          category: targetCategory.trim(),
          refresh_interval_minutes: targetIntervalMinutes,
          fetch_now: true,
        }),
      });
      setFeedUrl('');
      setTitle('');
      setCategory('');
      setNotice(
        `已订阅「${res.feed?.title || clean}」，本次拉取 ${res.added_entries || 0} 条最新动态。`,
      );
      emitRssChanged();
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function updateFeedInterval(feedId: string, nextMinutes: number) {
    setUpdatingFeedId(feedId);
    setError('');
    setNotice('');
    try {
      await api<RssFeedsResponse>(`/rss/feeds/${encodeURIComponent(feedId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ refresh_interval_minutes: nextMinutes }),
      });
      setNotice('已更新该订阅源的定时搜集周期与配置时间戳。');
      emitRssChanged();
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setUpdatingFeedId(null);
    }
  }

  async function refreshOne(feedId: string) {
    setRefreshingId(feedId);
    setError('');
    setNotice('');
    try {
      const res = await api<{ not_modified?: boolean; added_entries: number }>(
        `/rss/feeds/${encodeURIComponent(feedId)}/refresh`,
        { method: 'POST' },
      );
      setNotice(
        res.not_modified
          ? '订阅源暂无更新（HTTP 304）。'
          : `已同步 ${res.added_entries} 条新动态。`,
      );
      emitRssChanged();
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setRefreshingId(null);
    }
  }

  async function unsubscribe(feed: RssFeed) {
    const feedId = feed.id;
    const curated = feed.curated_count ?? 0;
    setNotice('');
    // Entries are deleted with their feed: starred / follow-up items need a second click.
    if (curated > 0 && confirmUnsubId !== feedId) {
      setConfirmUnsubId(feedId);
      setError(
        `该订阅源下有 ${curated} 条收藏 / 待跟进动态，退订会一并删除。如需保留，请把搜集周期改为「仅手动刷新」；仍要退订请再点一次「确认退订」。`,
      );
      return;
    }
    setConfirmUnsubId(null);
    setBusy(true);
    setError('');
    try {
      await api<RssFeedsResponse>(
        `/rss/feeds/${encodeURIComponent(feedId)}${curated > 0 ? '?force=true' : ''}`,
        { method: 'DELETE' },
      );
      setNotice('已取消该订阅源（已转存至精读库的文献仍完整保留）。');
      emitRssChanged();
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function importOpml() {
    if (!opmlXml.trim() || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api<{ imported_count: number; skipped_count: number }>('/rss/opml/import', {
        method: 'POST',
        body: JSON.stringify({ opml_xml: opmlXml, fetch_now: false }),
      });
      setOpmlXml('');
      setNotice(
        `OPML 导入完成：新增 ${res.imported_count} 个订阅源（跳过 ${res.skipped_count} 个无效或非公网地址）。`,
      );
      emitRssChanged();
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function exportOpml() {
    setError('');
    try {
      const resp = await fetch('/api/rss/opml/export');
      if (!resp.ok) throw new Error(`导出 OPML 失败 (${resp.status})`);
      const xml = await resp.text();
      const url = URL.createObjectURL(new Blob([xml], { type: 'application/xml;charset=utf-8' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = 'xuntu-rss-feeds.opml';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  const globalMinutes = scheduler?.default_interval_minutes ?? 360;

  return (
    <LibraryDialog
      title="管理推荐、订阅源与热榜"
      size="xl"
      busy={busy}
      onClose={onClose}
      className="paper-discovery-dialog rss-manage-dialog"
    >
      {scheduler && (
        <div className="rss-manage-status-strip">
          <Badge tone={scheduler.enabled ? 'ok' : 'neutral'} size="sm">
            {scheduler.enabled
              ? `后台定时已启用（${formatIntervalShort(globalMinutes, globalMinutes)}）`
              : '后台定时已暂停'}
          </Badge>
          <Badge tone="neutral" size="sm">
            共 {feeds.length} 个订阅源
          </Badge>
        </div>
      )}

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="comparison-notice" role="status">
          {notice}
        </p>
      )}

      <RecommendSourceForm
        feeds={feeds}
        busy={busy}
        onSubmit={(url, minutes) => void subscribe(url, '', '', minutes)}
      />

      <form
        className="rss-add-form"
        onSubmit={(event) => {
          event.preventDefault();
          void subscribe(feedUrl, title, category, intervalMinutes);
        }}
      >
        <div className="comparison-inputs">
          <label className="app-field">
            <span>订阅源地址（RSS / Atom / JSON / HF / GitHub）</span>
            <input
              type="url"
              required
              placeholder="例如：https://rss.arxiv.org/rss/cs.CV"
              value={feedUrl}
              disabled={busy}
              onChange={(event) => setFeedUrl(event.target.value)}
            />
          </label>
          <label className="app-field">
            <span>自定义名称（可选）</span>
            <input
              placeholder="留空自动识别热榜或订阅标题"
              value={title}
              disabled={busy}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <label className="app-field">
            <span>主题分组（可选）</span>
            <input
              placeholder="例如：Hugging Face / GitHub Trending"
              value={category}
              disabled={busy}
              onChange={(event) => setCategory(event.target.value)}
            />
          </label>
          <label className="app-field">
            <span>定时搜集频率</span>
            <select
              value={intervalMinutes}
              disabled={busy}
              onChange={(event) => setIntervalMinutes(Number(event.target.value))}
            >
              {FEED_INTERVAL_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="rss-form-actions">
          <button type="submit" className="button primary" disabled={busy || !feedUrl.trim()}>
            {busy ? '订阅并拉取中…' : '添加订阅源'}
          </button>
        </div>
      </form>

      <details className="rss-presets-box" name="rss-manage-acc" open={feeds.length === 0}>
        <summary>按领域预设（Hugging Face / GitHub Trending / arXiv）</summary>
        <div className="rss-presets">
          <section className="rss-preset-card" aria-label="Hugging Face 热榜订阅">
            <div className="rss-preset-head">
              <strong>Hugging Face 论文与模型热榜</strong>
            </div>
            <div className="analytics-chip-cloud">
              {HF_PRESETS.map((preset) => {
                const exists = feeds.some((item) => item.feed_url === preset.url);
                return (
                  <button
                    key={preset.id}
                    type="button"
                    className="text-button"
                    disabled={busy || exists}
                    onClick={() =>
                      void subscribe(
                        preset.url,
                        preset.label,
                        preset.category,
                        preset.intervalMinutes,
                      )
                    }
                  >
                    {exists ? `已订阅 · ${preset.code}` : `订阅 · ${preset.code}`}
                  </button>
                );
              })}
            </div>
          </section>

          <section className="rss-preset-card" aria-label="GitHub Trending 开源热榜">
            <div className="rss-preset-head">
              <strong>GitHub Trending 开源热榜</strong>
            </div>
            <div className="rss-github-builder">
              <select
                aria-label="选择编程语言"
                value={githubLang}
                disabled={busy}
                onChange={(event) => setGithubLang(event.target.value)}
              >
                {GITHUB_TRENDING_LANGUAGES.map((lang) => (
                  <option key={lang.value} value={lang.value}>
                    {lang.label}
                  </option>
                ))}
              </select>
              <input
                type="text"
                aria-label="自定义语言 slug"
                placeholder="或输入其它语言 slug，如 zig / swift"
                value={customGithubLang}
                disabled={busy}
                onChange={(event) => setCustomGithubLang(event.target.value)}
              />
              <button
                type="button"
                className="button small"
                disabled={busy || githubDailySubscribed}
                onClick={() =>
                  void subscribe(
                    githubDailyUrl,
                    buildGithubTrendingTitle(effectiveGithubLang, 'daily'),
                    'GitHub Trending',
                    360,
                  )
                }
              >
                {githubDailySubscribed ? '已订阅日榜' : '订阅日榜'}
              </button>
              <button
                type="button"
                className="button small"
                disabled={busy || githubWeeklySubscribed}
                onClick={() =>
                  void subscribe(
                    githubWeeklyUrl,
                    buildGithubTrendingTitle(effectiveGithubLang, 'weekly'),
                    'GitHub Trending',
                    1440,
                  )
                }
              >
                {githubWeeklySubscribed ? '已订阅周榜' : '订阅周榜'}
              </button>
            </div>
          </section>

          <section className="rss-preset-card" aria-label="arXiv 学科订阅">
            <div className="rss-preset-head">
              <strong>arXiv 学科订阅</strong>
            </div>
            <div className="analytics-chip-cloud">
              {ARXIV_PRESETS.map((preset) => {
                const exists = feeds.some((item) => item.feed_url === preset.url);
                return (
                  <button
                    key={preset.code}
                    type="button"
                    className="text-button"
                    disabled={busy || exists}
                    onClick={() => void subscribe(preset.url, preset.label, 'arXiv', 360)}
                  >
                    {exists ? `已订阅 · ${preset.code}` : `订阅 · ${preset.code}`}
                  </button>
                );
              })}
            </div>
          </section>
        </div>
      </details>

      <details className="rss-opml-box" name="rss-manage-acc">
        <summary>OPML 导入导出（{feeds.length} 个订阅源）</summary>
        <div className="rss-opml-body">
          <div className="rss-opml-tools">
            <label className="button small">
              选择 .opml 文件
              <input
                type="file"
                accept=".opml,.xml,text/xml,application/xml"
                hidden
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (!file) return;
                  void file.text().then(setOpmlXml);
                  event.target.value = '';
                }}
              />
            </label>
            <button type="button" className="button small" onClick={() => void exportOpml()}>
              导出当前 OPML
            </button>
          </div>
          <textarea
            rows={4}
            placeholder='或直接粘贴 <opml version="2.0">...</opml> 内容'
            value={opmlXml}
            disabled={busy}
            onChange={(event) => setOpmlXml(event.target.value)}
          />
          <button
            type="button"
            className="button small inbox-save-action"
            disabled={busy || !opmlXml.trim()}
            onClick={() => void importOpml()}
          >
            导入 OPML 订阅列表
          </button>
        </div>
      </details>

      <details className="rss-feeds-section" name="rss-manage-acc" open={feeds.length > 0}>
        <summary>已订阅列表（{feeds.length}）</summary>
        {feeds.length === 0 ? (
          <p className="muted">暂未订阅任何热榜或 RSS 源，可从上方快速订阅或输入地址。</p>
        ) : (
          <ul className="rss-manage-list">
            {feeds.map((feed) => {
              const configTs = feed.config_updated_at || feed.updated_at;
              return (
                <li key={feed.id} className="rss-manage-item">
                  <div className="rss-manage-meta">
                    <strong>
                      {feed.title}
                      {feed.category && <Badge tone="accent">{feed.category}</Badge>}
                    </strong>
                    <small>
                      {feed.source_kind === 'openalex'
                        ? `OpenAlex · 关键词：${parseRecommendUrl(feed.feed_url).keywords || '无'}`
                        : feed.feed_url}
                    </small>
                    <small className="rss-manage-timestamps">
                      <span>
                        未读 {feed.unread_count} / {feed.total_count}
                      </span>
                      <span
                        title={`上次搜集完整时间：${formatFullTimestamp(feed.last_checked_at)}`}
                      >
                        上次搜集 {formatCompactTimestamp(feed.last_checked_at)}
                      </span>
                      <span
                        title={
                          feed.refresh_interval_minutes === -1
                            ? '当前设为仅手动刷新'
                            : `下次触发完整时间：${formatFullTimestamp(feed.next_refresh_at)}`
                        }
                      >
                        下次触发{' '}
                        {feed.refresh_interval_minutes === -1
                          ? '手动'
                          : formatCompactTimestamp(feed.next_refresh_at)}
                      </span>
                      <span title={`配置更新完整时间：${formatFullTimestamp(configTs)}`}>
                        配置更新 {formatCompactTimestamp(configTs)}
                      </span>
                    </small>
                    {feed.last_error && (
                      <small className="rss-manage-error">最近错误：{feed.last_error}</small>
                    )}
                  </div>
                  <div className="rss-manage-actions">
                    <select
                      className="rss-manage-interval"
                      aria-label={`${feed.title} 定时搜集频率`}
                      value={feed.refresh_interval_minutes ?? 0}
                      disabled={busy || updatingFeedId === feed.id}
                      onChange={(event) =>
                        void updateFeedInterval(feed.id, Number(event.target.value))
                      }
                    >
                      {FEED_INTERVAL_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="button small"
                      disabled={busy || refreshingId === feed.id}
                      onClick={() => void refreshOne(feed.id)}
                    >
                      {refreshingId === feed.id ? '刷新中…' : '刷新'}
                    </button>
                    <button
                      type="button"
                      className="button small paper-delete-btn"
                      disabled={busy}
                      onClick={() => void unsubscribe(feed)}
                    >
                      {confirmUnsubId === feed.id ? '确认退订' : '退订'}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </details>
    </LibraryDialog>
  );
}
