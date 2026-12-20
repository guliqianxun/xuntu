import { DEFAULT_PAPER_LABELS, PAPER_LABELS } from './recommend.ts';
import type { RssEntry, RssFeed } from './rss-types';

export type TrendingPreset = {
  id: string;
  code: string;
  label: string;
  url: string;
  category: string;
  periodLabel: string;
  intervalMinutes: number;
};

export const HF_PRESETS: TrendingPreset[] = [
  {
    id: 'hf-papers-daily',
    code: 'HF Papers 日榜',
    label: 'HF Daily Papers（日榜）',
    url: 'https://huggingface.co/api/daily_papers?limit=40',
    category: 'Hugging Face',
    periodLabel: '日榜',
    intervalMinutes: 360,
  },
  {
    id: 'hf-papers-weekly',
    code: 'HF Papers 周榜',
    label: 'HF Daily Papers（周榜）',
    url: 'https://huggingface.co/api/daily_papers?period=weekly',
    category: 'Hugging Face',
    periodLabel: '周榜',
    intervalMinutes: 1440,
  },
  {
    id: 'hf-models-trending',
    code: 'HF Models 热门榜',
    label: 'HF Trending Models（热门）',
    url: 'https://huggingface.co/api/models?sort=trendingScore&limit=30',
    category: 'Hugging Face',
    periodLabel: '热门',
    intervalMinutes: 720,
  },
  {
    id: 'hf-spaces-trending',
    code: 'HF Spaces 热门榜',
    label: 'HF Trending Spaces（热门）',
    url: 'https://huggingface.co/api/spaces?sort=trendingScore&limit=30',
    category: 'Hugging Face',
    periodLabel: '热门',
    intervalMinutes: 720,
  },
];

export const GITHUB_TRENDING_LANGUAGES: Array<{ value: string; label: string }> = [
  { value: 'all', label: 'All（全部语言）' },
  { value: 'python', label: 'Python' },
  { value: 'typescript', label: 'TypeScript' },
  { value: 'rust', label: 'Rust' },
  { value: 'go', label: 'Go' },
  { value: 'c++', label: 'C++' },
  { value: 'jupyter-notebook', label: 'Jupyter Notebook' },
];

export const ARXIV_PRESETS: Array<{ code: string; label: string; url: string }> = [
  { code: 'cs.CV', label: 'arXiv cs.CV（计算机视觉）', url: 'https://rss.arxiv.org/rss/cs.CV' },
  { code: 'cs.CL', label: 'arXiv cs.CL（计算语言学）', url: 'https://rss.arxiv.org/rss/cs.CL' },
  { code: 'cs.LG', label: 'arXiv cs.LG（机器学习）', url: 'https://rss.arxiv.org/rss/cs.LG' },
  { code: 'cs.AI', label: 'arXiv cs.AI（人工智能）', url: 'https://rss.arxiv.org/rss/cs.AI' },
  {
    code: 'physics.ao-ph',
    label: 'arXiv physics.ao-ph（大气与海洋物理）',
    url: 'https://rss.arxiv.org/rss/physics.ao-ph',
  },
];

export const SCHEDULER_INTERVAL_OPTIONS: Array<{ value: number; label: string }> = [
  { value: 30, label: '每 30 分钟' },
  { value: 60, label: '每 1 小时' },
  { value: 180, label: '每 3 小时' },
  { value: 360, label: '每 6 小时' },
  { value: 720, label: '每 12 小时' },
  { value: 1440, label: '每 24 小时（每日）' },
];

export const FEED_INTERVAL_OPTIONS: Array<{ value: number; label: string }> = [
  { value: 0, label: '跟随全局定时' },
  { value: 60, label: '每 1 小时' },
  { value: 180, label: '每 3 小时' },
  { value: 360, label: '每 6 小时' },
  { value: 720, label: '每 12 小时' },
  { value: 1440, label: '每 24 小时（每日）' },
  { value: -1, label: '仅手动刷新' },
];

export function buildGithubTrendingUrl(language: string, since: 'daily' | 'weekly'): string {
  const cleanLang = language.trim().toLowerCase();
  const base =
    !cleanLang || cleanLang === 'all'
      ? 'https://github.com/trending'
      : `https://github.com/trending/${encodeURIComponent(cleanLang)}`;
  return `${base}?since=${since}`;
}

export function buildGithubTrendingTitle(language: string, since: 'daily' | 'weekly'): string {
  const cleanLang = language.trim();
  const langLabel = !cleanLang || cleanLang.toLowerCase() === 'all' ? 'All' : cleanLang;
  return `GitHub Trending · ${langLabel}（${since === 'weekly' ? '周榜' : '日榜'}）`;
}

/** An account name as GitHub / the Hub spell it, from a bare name or a pasted profile URL. */
export function normalizeOrgName(raw: string): string {
  const text = raw
    .trim()
    .replace(/^https?:\/\/(www\.)?(github\.com|huggingface\.co)\//i, '')
    .replace(/^(orgs|organizations)\//i, '');
  const name = text.split(/[/?#]/)[0] ?? '';
  return /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(name) ? name : '';
}

export function buildHfOrgUrl(org: string, kind: 'models' | 'spaces' = 'models'): string {
  const name = normalizeOrgName(org);
  if (!name) return '';
  return `https://huggingface.co/api/${kind}?author=${encodeURIComponent(name)}&sort=lastModified&direction=-1`;
}

export function buildGithubOrgUrl(org: string): string {
  const name = normalizeOrgName(org);
  // GitHub logins are letters, digits and single hyphens; the Hub also allows `.` and `_`.
  if (!/^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(name)) return '';
  return `https://api.github.com/users/${encodeURIComponent(name)}/repos?sort=created&direction=desc&per_page=30`;
}

export function formatIntervalShort(
  minutes: number | null | undefined,
  globalMinutes = 360,
): string {
  const value = minutes ?? 0;
  if (value === -1) return '手动';
  const effective = value > 0 ? value : globalMinutes;
  const suffix = value === 0 ? '·全' : '';
  if (effective < 60) return `${effective}m${suffix}`;
  if (effective % 1440 === 0) return `${effective / 1440}d${suffix}`;
  return `${Math.round(effective / 60)}h${suffix}`;
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

export function formatCompactTimestamp(
  unixSec: number | null | undefined,
  nowMs = Date.now(),
): string {
  if (unixSec == null || !Number.isFinite(unixSec) || unixSec <= 0) return '—';
  const dt = new Date(unixSec * 1000);
  const nowYear = new Date(nowMs).getFullYear();
  const datePart = `${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())} ${pad2(dt.getHours())}:${pad2(dt.getMinutes())}`;
  return dt.getFullYear() !== nowYear ? `${dt.getFullYear()}-${datePart}` : datePart;
}

export function formatFullTimestamp(unixSec: number | null | undefined): string {
  if (unixSec == null || !Number.isFinite(unixSec) || unixSec <= 0) return '—';
  const dt = new Date(unixSec * 1000);
  return `${dt.getFullYear()}-${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())} ${pad2(dt.getHours())}:${pad2(dt.getMinutes())}:${pad2(dt.getSeconds())}`;
}

export function formatSourceTimestamp(
  publishedAt: string | null | undefined,
  publishedTs: number | null | undefined,
  nowMs = Date.now(),
): string {
  if (publishedTs != null && Number.isFinite(publishedTs) && publishedTs > 0) {
    return formatCompactTimestamp(publishedTs, nowMs);
  }
  const clean = (publishedAt || '').trim();
  return clean || '未知';
}

export function formatCountdown(
  targetUnixSec: number | null | undefined,
  nowUnixSec: number,
): string {
  if (targetUnixSec == null || !Number.isFinite(targetUnixSec)) return '--:--:--';
  const diff = Math.floor(targetUnixSec - nowUnixSec);
  if (diff <= 0) return '即将触发';
  const days = Math.floor(diff / 86400);
  const hours = Math.floor((diff % 86400) / 3600);
  const mins = Math.floor((diff % 3600) / 60);
  const secs = diff % 60;
  if (days > 0) return `${days}d ${pad2(hours)}:${pad2(mins)}`;
  return `${pad2(hours)}:${pad2(mins)}:${pad2(secs)}`;
}

export function computeFollowUpPreset(
  kind: '4h' | 'tomorrow' | '3d' | 'next_week',
  nowMs = Date.now(),
): number {
  const baseSec = Math.floor(nowMs / 1000);
  if (kind === '4h') return baseSec + 4 * 3600;
  if (kind === 'tomorrow') return baseSec + 24 * 3600;
  if (kind === '3d') return baseSec + 3 * 24 * 3600;
  return baseSec + 7 * 24 * 3600;
}

export function entryBadgeInfo(entry: Pick<RssEntry, 'source_kind' | 'arxiv_id' | 'metrics'>): {
  label: string;
  className: string;
} {
  const kind = entry.source_kind || 'rss';
  if (kind === 'github_trending' || kind === 'github_org')
    return { label: 'GH', className: 'is-gh' };
  if (kind === 'hf_models') {
    return {
      label: entry.metrics?.kind === 'space' ? 'SPACE' : 'MODEL',
      className: 'is-hf-model',
    };
  }
  if (kind === 'openalex') return { label: '荐', className: 'is-rss' };
  if (kind === 'hf_papers') return { label: 'HF', className: 'is-hf' };
  if (entry.arxiv_id) return { label: 'ARXIV', className: 'is-arxiv' };
  return { label: 'RSS', className: 'is-rss' };
}

function formatCompactCount(val: number): string {
  if (val >= 1000) return `${(val / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  return String(val);
}

export function entryMetricPills(
  entry: Pick<RssEntry, 'feed_title' | 'metrics'>,
  paperLabels: string[] = DEFAULT_PAPER_LABELS,
): string[] {
  const m = entry.metrics;
  if (!m) return [];
  const pills: string[] = [];
  const feedTitle = entry.feed_title || '';
  const period = m.period === 'weekly' ? '周榜' : m.period === 'daily' ? '日榜' : '';
  if (period && !feedTitle.includes(period)) pills.push(period);

  if (m.lane) {
    for (const item of PAPER_LABELS) {
      const text = paperLabels.includes(item.id) && item.text(m);
      if (text) pills.push(text);
    }
  }
  if (typeof m.upvotes === 'number') pills.push(`Upvotes ${m.upvotes}`);
  if (typeof m.num_comments === 'number' && m.num_comments > 0) {
    pills.push(`讨论 ${m.num_comments}`);
  }
  if (typeof m.period_stars === 'number' && m.period_stars > 0) {
    pills.push(`+${m.period_stars} ${m.period === 'weekly' ? '本周' : '今日'}`);
  }
  if (m.language) pills.push(m.language);
  if (typeof m.total_stars === 'number' && m.total_stars > 0) {
    pills.push(`Stars ${formatCompactCount(m.total_stars)}`);
  }
  if (typeof m.likes === 'number' && m.likes > 0) pills.push(`Likes ${m.likes}`);
  if (typeof m.downloads === 'number' && m.downloads > 0) {
    pills.push(`下载 ${formatCompactCount(m.downloads)}`);
  }
  if (m.pipeline_tag) pills.push(m.pipeline_tag);
  if (m.github_repo) {
    pills.push(
      typeof m.github_stars === 'number' && m.github_stars > 0
        ? `关联代码 · Stars ${formatCompactCount(m.github_stars)}`
        : '关联代码',
    );
  }
  return pills;
}

export type RssFeedGroup = {
  category: string;
  label: string;
  unread: number;
  feeds: RssFeed[];
};

export function groupFeedsByCategory(feeds: RssFeed[]): RssFeedGroup[] {
  const map = new Map<string, RssFeed[]>();
  for (const feed of feeds) {
    const key = (feed.category || '').trim() || '__uncategorized__';
    const list = map.get(key) || [];
    list.push(feed);
    map.set(key, list);
  }
  const priority = new Map<string, number>([
    ['按分类推荐', -1],
    ['Hugging Face', 0],
    ['GitHub Trending', 1],
    ['arXiv', 2],
    ['__uncategorized__', 99],
  ]);
  return Array.from(map.entries())
    .sort(([a], [b]) => {
      const pa = priority.get(a) ?? 50;
      const pb = priority.get(b) ?? 50;
      if (pa !== pb) return pa - pb;
      return a.localeCompare(b, 'zh-CN');
    })
    .map(([category, groupFeeds]) => ({
      category,
      label: category === '__uncategorized__' ? '未分组源' : category,
      unread: groupFeeds.reduce((sum, item) => sum + (item.unread_count || 0), 0),
      feeds: groupFeeds,
    }));
}

export function shortFeedSidebarTitle(
  feed: Pick<RssFeed, 'title' | 'category'>,
  groupCategory: string,
): string {
  let text = (feed.title || '').trim();
  if (groupCategory === 'Hugging Face') {
    text = text.replace(/^(?:HF|Hugging\s*Face)\s+/i, '');
  } else if (groupCategory === 'GitHub Trending') {
    text = text.replace(/^GitHub\s*Trending\s*[·・:-]?\s*/i, '');
  }
  text = text
    .replace(/（热门）$/u, '')
    .replace(/（(日榜|周榜)）/gu, ' · $1')
    .trim();
  return text || feed.title;
}

// i18n-ignore: the server writes this prefix into stored summaries.
const TAKEAWAY_PREFIX = '[要点]';

export function extractEntrySummaryParts(entry: Pick<RssEntry, 'summary' | 'metrics'>): {
  takeaway: string;
  body: string;
} {
  let takeaway = (entry.metrics?.ai_summary || '').trim();
  let body = (entry.summary || '').trim();
  if (!takeaway && body.startsWith(TAKEAWAY_PREFIX)) {
    const afterPrefix = body.slice(TAKEAWAY_PREFIX.length).trim();
    if (!afterPrefix) {
      body = '';
    } else {
      const sentenceBreak = afterPrefix.search(/[.!?。！？]\s+(?=[A-Z\u4e00-\u9fa5])/);
      if (sentenceBreak > 24 && sentenceBreak < 420) {
        takeaway = afterPrefix.slice(0, sentenceBreak + 1).trim();
        body = afterPrefix.slice(sentenceBreak + 1).trim();
      }
    }
  }
  if (takeaway && takeaway === body) {
    takeaway = '';
  }
  return { takeaway, body };
}

/** How to get the model / repo an entry points at, derived from its link alone. */
export function entryDownloadHint(
  entry: Pick<RssEntry, 'link' | 'metrics'>,
): { command: string; note: string } | null {
  let url: URL;
  try {
    url = new URL(entry.link);
  } catch {
    return null;
  }
  const parts = url.pathname.split('/').filter(Boolean);
  const host = url.hostname.replace(/^www\./, '');
  if (host === 'github.com' && parts.length === 2) {
    return { command: `git clone https://github.com/${parts[0]}/${parts[1]}.git`, note: '' };
  }
  if (host !== 'huggingface.co') return null;
  if (parts[0] === 'spaces' && parts.length === 3) {
    return { command: `git clone https://huggingface.co/${parts.join('/')}`, note: '' };
  }
  if (parts.length !== 2) return null;
  const facts = [
    entry.metrics?.formats?.length ? `权重格式 ${entry.metrics.formats.join(' / ')}` : '',
    entry.metrics?.file_count ? `共 ${entry.metrics.file_count} 个文件` : '',
    entry.metrics?.gated ? '需先在模型页申请访问，并执行 hf auth login' : '',
  ];
  return { command: `hf download ${parts.join('/')}`, note: facts.filter(Boolean).join(' · ') };
}

const HTML_ENTITIES: Record<string, string> = {
  '&amp;': '&',
  '&lt;': '<',
  '&gt;': '>',
  '&quot;': '"',
  '&#39;': "'",
  '&nbsp;': ' ',
};

function htmlAttr(tag: string, name: string): string {
  return new RegExp(`\\b${name}\\s*=\\s*["']([^"']*)["']`, 'i').exec(tag)?.[1]?.trim() ?? '';
}

function htmlTableToPipeTable(table: string): string {
  // ponytail: rowspan / colspan are flattened; a merged header loses its span, not its text.
  const rows = [...table.matchAll(/<tr\b[\s\S]*?<\/tr>/gi)]
    .map((row) =>
      [...row[0].matchAll(/<t[hd]\b[^>]*>([\s\S]*?)<\/t[hd]>/gi)].map((cell) =>
        cell[1]
          .replace(/<[^>]+>/g, ' ')
          .replace(/\s+/g, ' ')
          .replace(/\|/g, '\\|')
          .trim(),
      ),
    )
    .filter((cells) => cells.length > 0);
  if (rows.length === 0) return '';
  const width = Math.max(...rows.map((cells) => cells.length));
  const line = (cells: string[]) =>
    `| ${Array.from({ length: width }, (_, i) => cells[i] ?? '').join(' | ')} |`;
  return `\n\n${[line(rows[0]), line(Array(width).fill('---')), ...rows.slice(1).map(line)].join('\n')}\n\n`;
}

/**
 * Model cards are Markdown with inline HTML. The in-app Markdown view renders neither HTML nor
 * images, so tables become pipe tables and images become links. The stored text is untouched.
 */
export function readmeForDisplay(markdown: string): string {
  // ponytail: fenced code is protected, inline `code` containing tags is not.
  return markdown
    .split(/(```[\s\S]*?```|~~~[\s\S]*?~~~)/)
    .map((part, index) => {
      if (index % 2 === 1) return part;
      return part
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/<(style|script)\b[\s\S]*?<\/\1>/gi, '')
        .replace(/<table\b[\s\S]*?<\/table>/gi, htmlTableToPipeTable)
        .replace(/<(https?:\/\/[^>\s]+)>/g, '$1')
        .replace(/\[!\[([^\]]*)\]\([^)]*\)\]\(([^)\s]+)\)/g, (_m, alt, href) => {
          return `[${alt || '链接'}](${href})`;
        })
        .replace(/!\[([^\]]*)\]\(([^)\s]+)[^)]*\)/g, (_m, alt, src) => {
          return `[图片${alt ? `：${alt}` : ''}](${src})`;
        })
        .replace(/<img\b[^>]*>/gi, (tag) => {
          const src = htmlAttr(tag, 'src');
          const alt = htmlAttr(tag, 'alt');
          return src ? `[图片${alt ? `：${alt}` : ''}](${src})` : '';
        })
        .replace(/<a\b[^>]*>([\s\S]*?)<\/a>/gi, (tag, inner: string) => {
          const href = htmlAttr(tag.slice(0, tag.indexOf('>') + 1), 'href');
          const label = inner.replace(/<[^>]+>/g, '').trim();
          if (!href || !label || label.includes('](')) return label;
          return `[${label}](${href})`;
        })
        .replace(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi, (_m, level, inner: string) => {
          return `\n\n${'#'.repeat(Number(level))} ${inner.replace(/\s+/g, ' ').trim()}\n\n`;
        })
        .replace(/<li\b[^>]*>/gi, '\n- ')
        .replace(/<br\s*\/?>|<\/(p|div|li|ul|ol|summary|details)>/gi, '\n')
        .replace(/<(b|strong)>([\s\S]*?)<\/\1>/gi, '**$2**')
        .replace(/<code>([^<\n]*)<\/code>/gi, '`$1`')
        .replace(/<\/?[a-zA-Z][^>\n]*>/g, '')
        .replace(/&(amp|lt|gt|quot|#39|nbsp);/g, (entity) => HTML_ENTITIES[entity])
        .replace(/[ \t]+\n/g, '\n')
        .replace(/\n{3,}/g, '\n\n');
    })
    .join('')
    .trim();
}

export type RssEntryFeedGroup = {
  feedId: string;
  feedTitle: string;
  badge: { label: string; className: string };
  unreadInGroup: number;
  totalUnreadInFeed: number;
  entries: RssEntry[];
};

export function groupEntriesByFeed(
  entries: RssEntry[],
  feeds: Pick<RssFeed, 'id' | 'title' | 'unread_count'>[] = [],
): RssEntryFeedGroup[] {
  const feedMap = new Map(feeds.map((feed) => [feed.id, feed]));
  const groups = new Map<string, RssEntryFeedGroup>();

  for (const entry of entries) {
    const key = entry.feed_id || '__unknown_feed__';
    let group = groups.get(key);
    if (!group) {
      const feedMeta = feedMap.get(entry.feed_id);
      group = {
        feedId: entry.feed_id,
        feedTitle: (feedMeta?.title || entry.feed_title || '未命名订阅源').trim(),
        badge: entryBadgeInfo(entry),
        unreadInGroup: 0,
        totalUnreadInFeed: feedMeta?.unread_count ?? 0,
        entries: [],
      };
      groups.set(key, group);
    }
    group.entries.push(entry);
    if (!entry.is_read) {
      group.unreadInGroup += 1;
    }
  }

  for (const group of groups.values()) {
    if (!feedMap.has(group.feedId)) {
      group.totalUnreadInFeed = group.unreadInGroup;
    }
  }

  return Array.from(groups.values());
}

export type RssCollectRunResult = {
  ran_feeds: number;
  added_entries: number;
  errors?: { title: string; error: string }[];
};

export function formatRssCollectNotice(res: RssCollectRunResult, forceAll: boolean): string {
  const errNote =
    res.errors && res.errors.length > 0
      ? `（${res.errors.length} 个源异常：${res.errors[0].title}）`
      : '';
  if (forceAll) {
    return `全量搜集完成：共拉取 ${res.ran_feeds} 个订阅源，新增 ${res.added_entries} 条动态${errNote}。`;
  }
  return res.ran_feeds > 0
    ? `到期搜集完成：同步 ${res.ran_feeds} 个源，新增 ${res.added_entries} 条动态${errNote}。`
    : '当前没有到期需要搜集的订阅源。';
}
