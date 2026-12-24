import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { serverText } from '../app/i18n';
import { Badge } from '../ui';
import { LibraryDialog } from './LibraryDialog';
import { RecommendSourceForm } from './RecommendSourceForm';
import { parseRecommendUrl } from './recommend';
import {
  ARXIV_PRESETS,
  FEED_INTERVAL_OPTIONS,
  GITHUB_TRENDING_LANGUAGES,
  HF_PRESETS,
  buildGithubOrgUrl,
  buildGithubTrendingTitle,
  buildGithubTrendingUrl,
  buildHfOrgUrl,
  formatCompactTimestamp,
  formatFullTimestamp,
  formatIntervalShort,
} from './rss-inbox-state';
import {
  emitRssChanged,
  type RssDiscoverCandidate,
  type RssDiscoverResponse,
  type RssFeed,
  type RssFeedsResponse,
  type RssFilterPreview,
  type RssSchedulerStatus,
} from './rss-types';
import './rss-manage.css';

const DISCOVER_REASON: Record<RssDiscoverCandidate['reason'], string> = {
  feed: '订阅源本身',
  link: '页面声明的订阅源',
  probe: '常见订阅路径',
  adapter: '内置热榜 / 机构源',
  github_org: 'GitHub 账号的新仓库',
  github_releases: 'GitHub 版本发布',
  github_commits: 'GitHub 提交记录',
  hf_org: 'Hugging Face 机构模型',
  rsshub: 'RSSHub 路由',
};

type SettingsResponse = { version: number; values: Record<string, unknown> };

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
  const [includeKeywords, setIncludeKeywords] = useState('');
  const [excludeKeywords, setExcludeKeywords] = useState('');
  const [discovered, setDiscovered] = useState<RssDiscoverResponse | null>(null);
  const [orgName, setOrgName] = useState('');
  const [filterFeedId, setFilterFeedId] = useState<string | null>(null);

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
    withFilters = false,
  ) {
    const clean = targetUrl.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await api<{ feed: RssFeed; added_entries: number; filtered_out?: number }>(
        '/rss/feeds',
        {
          method: 'POST',
          body: JSON.stringify({
            feed_url: clean,
            title: targetTitle.trim(),
            category: targetCategory.trim(),
            refresh_interval_minutes: targetIntervalMinutes,
            fetch_now: true,
            // Only the address form has keyword fields; presets and shortcuts subscribe unfiltered.
            include_keywords: withFilters ? includeKeywords.trim() : '',
            exclude_keywords: withFilters ? excludeKeywords.trim() : '',
          }),
        },
      );
      setFeedUrl('');
      setTitle('');
      setCategory('');
      setIncludeKeywords('');
      setExcludeKeywords('');
      setDiscovered(null);
      setNotice(
        res.filtered_out
          ? `已订阅「${res.feed?.title || clean}」，本次拉取 ${res.added_entries || 0} 条，按关键词过滤 ${res.filtered_out} 条。`
          : `已订阅「${res.feed?.title || clean}」，本次拉取 ${res.added_entries || 0} 条最新动态。`,
      );
      emitRssChanged();
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  /** A pasted page becomes candidates first; a URL that already is the feed is subscribed at once. */
  async function addFromInput() {
    const clean = feedUrl.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    setDiscovered(null);
    let res: RssDiscoverResponse;
    try {
      res = await api<RssDiscoverResponse>('/rss/discover', {
        method: 'POST',
        body: JSON.stringify({ url: clean }),
      });
    } catch (failure) {
      setError((failure as Error).message);
      return;
    } finally {
      setBusy(false);
    }
    const only = res.candidates.length === 1 ? res.candidates[0] : undefined;
    if (only && only.feed_url === res.input_url) {
      await subscribe(only.feed_url, title, category, intervalMinutes, true);
    } else {
      setDiscovered(res);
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
          void addFromInput();
        }}
      >
        <div className="comparison-inputs">
          <label className="app-field">
            <span>订阅源、网页或仓库地址（也可填 rsshub://路由）</span>
            <input
              type="url"
              required
              placeholder="例如：https://rss.arxiv.org/rss/cs.CV 或博客首页"
              value={feedUrl}
              disabled={busy}
              onChange={(event) => {
                setFeedUrl(event.target.value);
                setDiscovered(null);
              }}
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
          <label className="app-field">
            <span>只收含这些词的（可选）</span>
            <input
              placeholder="逗号分隔，如 DeepSeek, Anthropic"
              value={includeKeywords}
              maxLength={500}
              disabled={busy}
              onChange={(event) => setIncludeKeywords(event.target.value)}
            />
          </label>
          <label className="app-field">
            <span>排除含这些词的（可选）</span>
            <input
              placeholder="逗号分隔，如 survey"
              value={excludeKeywords}
              maxLength={500}
              disabled={busy}
              onChange={(event) => setExcludeKeywords(event.target.value)}
            />
          </label>
        </div>
        <div className="rss-form-actions">
          <button type="submit" className="button primary" disabled={busy || !feedUrl.trim()}>
            {busy ? '识别并订阅中…' : '添加订阅源'}
          </button>
        </div>
        {discovered && (
          <div className="rss-discover-result" role="status">
            {discovered.candidates.length === 0 ? (
              <p className="muted">{serverText(discovered.hint || '没有找到订阅源。')}</p>
            ) : (
              <>
                <p className="muted">这个地址本身不是订阅源，找到以下可订阅的：</p>
                <ul className="rss-discover-list">
                  {discovered.candidates.map((cand) => {
                    const exists = feeds.some((item) => item.feed_url === cand.feed_url);
                    return (
                      <li key={cand.feed_url}>
                        <div className="rss-manage-meta">
                          <strong>{cand.title}</strong>
                          <small>
                            {DISCOVER_REASON[cand.reason]} · {cand.feed_url}
                          </small>
                        </div>
                        <button
                          type="button"
                          className="button small"
                          disabled={busy || exists}
                          onClick={() =>
                            void subscribe(cand.feed_url, title, category, intervalMinutes, true)
                          }
                        >
                          {exists ? '已订阅' : '订阅'}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </>
            )}
          </div>
        )}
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

          <section className="rss-preset-card" aria-label="机构发布快捷订阅">
            <div className="rss-preset-head">
              <strong>机构发布（Hugging Face / GitHub）</strong>
            </div>
            <div className="rss-github-builder">
              <input
                type="text"
                aria-label="机构或账号名"
                placeholder="机构名或主页地址，如 deepseek-ai"
                value={orgName}
                disabled={busy}
                onChange={(event) => setOrgName(event.target.value)}
              />
              {(
                [
                  ['HF 模型', buildHfOrgUrl(orgName, 'models')],
                  ['HF Spaces', buildHfOrgUrl(orgName, 'spaces')],
                  ['GitHub 新仓库', buildGithubOrgUrl(orgName)],
                ] as const
              ).map(([label, url]) => {
                const exists = Boolean(url) && feeds.some((item) => item.feed_url === url);
                return (
                  <button
                    key={label}
                    type="button"
                    className="button small"
                    disabled={busy || !url || exists}
                    // GitHub's anonymous API allows 60 requests an hour per IP, 304s included.
                    onClick={() => void subscribe(url, '', '', 360)}
                  >
                    {exists ? `已订阅 ${label}` : `订阅 ${label}`}
                  </button>
                );
              })}
            </div>
          </section>

          <RsshubBaseForm />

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
                    {(feed.include_keywords || feed.exclude_keywords) && (
                      <small>
                        {feed.include_keywords && `只收：${feed.include_keywords}`}
                        {feed.include_keywords && feed.exclude_keywords && ' · '}
                        {feed.exclude_keywords && `排除：${feed.exclude_keywords}`}
                      </small>
                    )}
                    {feed.last_error && (
                      <small className="rss-manage-error">最近错误：{feed.last_error}</small>
                    )}
                    {filterFeedId === feed.id && (
                      <FeedFilterEditor
                        feed={feed}
                        onSaved={() => {
                          setFilterFeedId(null);
                          setNotice('已保存关键词过滤，下次搜集起生效（已有条目不删除）。');
                          emitRssChanged();
                          onChanged();
                        }}
                      />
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
                    {feed.source_kind !== 'openalex' && (
                      <button
                        type="button"
                        className="button small"
                        aria-expanded={filterFeedId === feed.id}
                        disabled={busy}
                        onClick={() =>
                          setFilterFeedId((current) => (current === feed.id ? null : feed.id))
                        }
                      >
                        过滤
                      </button>
                    )}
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

/** Keyword rules for one feed, tried against the entries it already holds before saving. */
function FeedFilterEditor({ feed, onSaved }: { feed: RssFeed; onSaved: () => void }) {
  const [include, setInclude] = useState(feed.include_keywords ?? '');
  const [exclude, setExclude] = useState(feed.exclude_keywords ?? '');
  const [preview, setPreview] = useState<RssFilterPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const path = `/rss/feeds/${encodeURIComponent(feed.id)}`;
  const body = () => JSON.stringify({ include_keywords: include, exclude_keywords: exclude });

  async function run(action: 'preview' | 'save') {
    setBusy(true);
    setError('');
    try {
      if (action === 'preview') {
        setPreview(
          await api<RssFilterPreview>(`${path}/filter-preview`, { method: 'POST', body: body() }),
        );
      } else {
        await api(path, { method: 'PATCH', body: body() });
        onSaved();
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rss-filter-editor">
      <label className="app-field">
        <span>只收含这些词的</span>
        <input
          value={include}
          maxLength={500}
          placeholder="逗号分隔；留空不限"
          disabled={busy}
          onChange={(event) => setInclude(event.target.value)}
        />
      </label>
      <label className="app-field">
        <span>排除含这些词的</span>
        <input
          value={exclude}
          maxLength={500}
          placeholder="逗号分隔；优先于上一栏"
          disabled={busy}
          onChange={(event) => setExclude(event.target.value)}
        />
      </label>
      <div className="rss-form-actions">
        <button
          type="button"
          className="button small"
          disabled={busy}
          onClick={() => void run('preview')}
        >
          试算
        </button>
        <button
          type="button"
          className="button small"
          disabled={busy}
          onClick={() => void run('save')}
        >
          保存
        </button>
      </div>
      {error && (
        <small className="rss-manage-error" role="alert">
          {error}
        </small>
      )}
      {preview && (
        <small role="status">
          已有 {preview.total} 条中保留 {preview.matched} 条、滤掉 {preview.excluded} 条
          {preview.sample_excluded.length > 0 &&
            `；滤掉的如：${preview.sample_excluded.map((item) => item.title).join(' / ')}`}
        </small>
      )}
    </div>
  );
}

/** The user's own RSSHub instance, the only place `rsshub://` routes are sent to. */
function RsshubBaseForm() {
  const [value, setValue] = useState('');
  const [saved, setSaved] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    api<SettingsResponse>('/settings', { signal: controller.signal })
      .then((res) => {
        const base = String(res.values.rsshub_base_url ?? '');
        setValue(base);
        setSaved(base);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, []);

  async function save() {
    setBusy(true);
    setMessage('');
    try {
      const current = await api<SettingsResponse>('/settings');
      const res = await api<SettingsResponse>('/settings', {
        method: 'PUT',
        body: JSON.stringify({
          version: current.version,
          values: { ...current.values, rsshub_base_url: value.trim() },
        }),
      });
      const base = String(res.values.rsshub_base_url ?? '');
      setValue(base);
      setSaved(base);
      setMessage(base ? '已保存，可以订阅 rsshub://路由 了。' : '已清除 RSSHub 实例地址。');
    } catch (failure) {
      setMessage((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rss-preset-card" aria-label="RSSHub 实例地址">
      <div className="rss-preset-head">
        <strong>没有 RSS 的站点：RSSHub 实例</strong>
      </div>
      <p className="muted">
        官网没有订阅源时，用{' '}
        <a href="https://docs.rsshub.app/" target="_blank" rel="noopener noreferrer">
          RSSHub
        </a>{' '}
        或{' '}
        <a href="https://changedetection.io/" target="_blank" rel="noopener noreferrer">
          changedetection.io
        </a>{' '}
        转成订阅源。填好自建或公共 RSSHub 地址后，用 rsshub://anthropic/news
        这样的路由订阅；只有这类路由会发往该地址，导出的 OPML 也只写路由。
      </p>
      <div className="rss-github-builder">
        <input
          type="url"
          aria-label="RSSHub 实例地址"
          placeholder="如 http://192.168.1.10:1200 或 https://rsshub.app"
          value={value}
          disabled={busy}
          onChange={(event) => setValue(event.target.value)}
        />
        <button
          type="button"
          className="button small"
          disabled={busy || value.trim().replace(/\/+$/, '') === saved}
          onClick={() => void save()}
        >
          保存
        </button>
      </div>
      {message && <small role="status">{message}</small>}
    </section>
  );
}
