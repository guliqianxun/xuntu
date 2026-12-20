import assert from 'node:assert/strict';
import {
  ARXIV_PRESETS,
  GITHUB_TRENDING_LANGUAGES,
  HF_PRESETS,
  buildGithubTrendingTitle,
  buildGithubOrgUrl,
  buildGithubTrendingUrl,
  buildHfOrgUrl,
  computeFollowUpPreset,
  entryBadgeInfo,
  entryDownloadHint,
  entryMetricPills,
  extractEntrySummaryParts,
  formatCompactTimestamp,
  formatCountdown,
  formatFullTimestamp,
  formatIntervalShort,
  formatRssCollectNotice,
  formatSourceTimestamp,
  groupEntriesByFeed,
  groupFeedsByCategory,
  normalizeOrgName,
  readmeForDisplay,
  shortFeedSidebarTitle,
} from '../src/library/rss-inbox-state.ts';
import {
  DEFAULT_SORTS,
  keepInboxPlace,
  keepMapPlace,
  recallInboxPlace,
  sortContextOf,
} from '../src/library/inbox-place.ts';
import { buildRecommendUrl, parseRecommendUrl, recommendFeedOf } from '../src/library/recommend.ts';
import { MAP_CARD, mapLayout, mapRelations } from '../src/library/recommend-map-layout.ts';

const EMOJI_OR_SYMBOL_RE = /[\p{Extended_Pictographic}★☆✓✔⚡📥⏰🔥]/u;

// 1. Presets include HF daily + weekly and contain zero emojis/symbols
assert.ok(
  HF_PRESETS.some((p) => p.url.includes('/api/daily_papers') && p.periodLabel === '日榜'),
  'HF_PRESETS must contain daily papers leaderboard',
);
assert.ok(
  HF_PRESETS.some((p) => p.url.includes('period=weekly') && p.periodLabel === '周榜'),
  'HF_PRESETS must contain weekly papers leaderboard',
);
assert.ok(
  HF_PRESETS.some((p) => p.id === 'hf-models-trending' && p.url.includes('sort=trendingScore')),
  'HF Models preset must use trendingScore',
);
assert.ok(
  HF_PRESETS.some((p) => p.id === 'hf-spaces-trending' && p.url.includes('sort=trendingScore')),
  'HF Spaces preset must use trendingScore',
);
for (const preset of HF_PRESETS) {
  assert.equal(EMOJI_OR_SYMBOL_RE.test(preset.code), false, `unexpected emoji in ${preset.code}`);
  assert.equal(EMOJI_OR_SYMBOL_RE.test(preset.label), false, `unexpected emoji in ${preset.label}`);
}
for (const lang of GITHUB_TRENDING_LANGUAGES) {
  assert.equal(EMOJI_OR_SYMBOL_RE.test(lang.label), false, `unexpected emoji in ${lang.label}`);
}
for (const arxiv of ARXIV_PRESETS) {
  assert.equal(EMOJI_OR_SYMBOL_RE.test(arxiv.label), false, `unexpected emoji in ${arxiv.label}`);
}

// 2. GitHub Trending URL + title builder
assert.equal(buildGithubTrendingUrl('all', 'daily'), 'https://github.com/trending?since=daily');
assert.equal(
  buildGithubTrendingUrl('python', 'weekly'),
  'https://github.com/trending/python?since=weekly',
);
assert.equal(
  buildGithubTrendingUrl('c++', 'daily'),
  'https://github.com/trending/c%2B%2B?since=daily',
);
assert.equal(buildGithubTrendingTitle('all', 'daily'), 'GitHub Trending · All（日榜）');
assert.equal(buildGithubTrendingTitle('Rust', 'weekly'), 'GitHub Trending · Rust（周榜）');

const recommendUrl = buildRecommendUrl('local:ab12', ' "sea fog" AND (satellite OR 预报) ');
assert.ok(recommendUrl.startsWith('https://api.openalex.org/works?collection='));
assert.deepEqual(parseRecommendUrl(recommendUrl), {
  collectionId: 'local:ab12',
  keywords: '"sea fog" AND (satellite OR 预报)',
});

const recommendFeed = { id: 'f1', source_kind: 'openalex', feed_url: recommendUrl };
const plainFeed = { id: 'f2', source_kind: 'rss', feed_url: 'https://example.org/?collection=x' };
assert.equal(recommendFeedOf([plainFeed, recommendFeed], 'local:ab12'), recommendFeed);
assert.equal(recommendFeedOf([plainFeed, recommendFeed], 'x'), undefined);

// The inbox's place: what is in view decides the order until the reader says otherwise, and what
// was kept survives a partial change, an older record and storage that cannot be used.
assert.equal(DEFAULT_SORTS[sortContextOf('unread', true)], 'hot_desc');
assert.equal(DEFAULT_SORTS[sortContextOf('unread', false)], 'source_desc');
assert.equal(DEFAULT_SORTS[sortContextOf('follow_up_due', true)], 'follow_up_asc');
assert.equal(recallInboxPlace().view, 'unread', 'no storage: the beginning');
const stored = new Map();
globalThis.sessionStorage = {
  getItem: (key) => stored.get(key) ?? null,
  setItem: (key, value) => stored.set(key, value),
};
keepInboxPlace({ feedId: 'f1', map: true });
keepMapPlace('f1', { chosenUid: 'openalex:W1', fullscreen: false, viewport: null });
keepInboxPlace({ view: 'all' });
assert.equal(recallInboxPlace().feedId, 'f1');
assert.equal(recallInboxPlace().view, 'all');
assert.equal(recallInboxPlace().maps.f1.chosenUid, 'openalex:W1');
stored.forEach((_value, key) => stored.set(key, '{not json'));
assert.equal(recallInboxPlace().feedId, '', 'unreadable record: the beginning');
delete globalThis.sessionStorage;

// 3. Interval & timer formatting
assert.equal(formatIntervalShort(-1, 360), '手动');
assert.equal(formatIntervalShort(0, 360), '6h·全');
assert.equal(formatIntervalShort(30, 360), '30m');
assert.equal(formatIntervalShort(60, 360), '1h');
assert.equal(formatIntervalShort(1440, 360), '1d');

assert.equal(formatCompactTimestamp(null), '—');
assert.equal(formatFullTimestamp(undefined), '—');
const sampleUnix = Math.floor(new Date(2026, 4, 15, 9, 5, 7).getTime() / 1000);
const sameYearMs = new Date(2026, 5, 1, 0, 0, 0).getTime();
const nextYearMs = new Date(2027, 0, 1, 0, 0, 0).getTime();
assert.equal(formatCompactTimestamp(sampleUnix, sameYearMs), '05-15 09:05');
assert.equal(formatCompactTimestamp(sampleUnix, nextYearMs), '2026-05-15 09:05');
assert.equal(formatFullTimestamp(sampleUnix), '2026-05-15 09:05:07');
assert.equal(formatSourceTimestamp('2026-05-15', sampleUnix, sameYearMs), '05-15 09:05');
assert.equal(formatSourceTimestamp('2026-05-15', 0, sameYearMs), '2026-05-15');
assert.equal(formatSourceTimestamp('', 0, sameYearMs), '未知');

assert.equal(formatCountdown(null, 1000), '--:--:--');
assert.equal(formatCountdown(999, 1000), '即将触发');
assert.equal(formatCountdown(1000 + 3665, 1000), '01:01:05');
assert.equal(formatCountdown(1000 + 2 * 86400 + 3 * 3600 + 4 * 60 + 9, 1000), '2d 03:04');

// 4. Follow-up presets
const anchorMs = 1_700_000_000_000;
const anchorSec = 1_700_000_000;
assert.equal(computeFollowUpPreset('4h', anchorMs), anchorSec + 4 * 3600);
assert.equal(computeFollowUpPreset('tomorrow', anchorMs), anchorSec + 86400);
assert.equal(computeFollowUpPreset('3d', anchorMs), anchorSec + 3 * 86400);
assert.equal(computeFollowUpPreset('next_week', anchorMs), anchorSec + 7 * 86400);

// 5. Badges & emoji-free metric pills
assert.deepEqual(entryBadgeInfo({ source_kind: 'github_trending', arxiv_id: null }), {
  label: 'GH',
  className: 'is-gh',
});
assert.deepEqual(
  entryBadgeInfo({ source_kind: 'hf_models', arxiv_id: null, metrics: { kind: 'model' } }),
  { label: 'MODEL', className: 'is-hf-model' },
);
assert.deepEqual(
  entryBadgeInfo({ source_kind: 'hf_models', arxiv_id: null, metrics: { kind: 'space' } }),
  { label: 'SPACE', className: 'is-hf-model' },
);
assert.deepEqual(entryBadgeInfo({ source_kind: 'hf_papers', arxiv_id: '2602.00001' }), {
  label: 'HF',
  className: 'is-hf',
});
assert.deepEqual(entryBadgeInfo({ source_kind: 'rss', arxiv_id: '2602.00001' }), {
  label: 'ARXIV',
  className: 'is-arxiv',
});
assert.deepEqual(entryBadgeInfo({ source_kind: 'rss', arxiv_id: null }), {
  label: 'RSS',
  className: 'is-rss',
});

assert.equal(entryBadgeInfo({ source_kind: 'openalex', arxiv_id: '2602.00001' }).label, '荐');
assert.deepEqual(
  entryMetricPills({
    feed_title: '海雾',
    metrics: { lane: 'root', why: '…', venue: 'Remote Sensing', cited_by_count: 0 },
  }),
  ['共同引用', 'Remote Sensing'],
);

const labelled = {
  feed_title: '海雾',
  metrics: { lane: 'new', venue: 'Remote Sensing', publisher: 'MDPI', top_percent: 10 },
};
assert.deepEqual(entryMetricPills(labelled, ['publisher', 'standing']), ['MDPI', '同领域前 10%']);
assert.deepEqual(entryMetricPills(labelled, []), []);

const node = (date) => ({ uid: date, title: date, date, lane: 'new', cited_by_count: 0 });
const citationMap = {
  nodes: [node('1995-09'), node('2020-01'), node('2020-05'), node('')],
  cites: [
    [1, 0],
    [2, 0],
    [2, 1],
  ],
  trunk: [0, 1, 2],
  unresolved: 0,
  left_out: 0,
};
const layout = mapLayout(citationMap);
assert.deepEqual(
  layout.bands.map((band) => band.label),
  ['1995', '2020', '未知'],
);
assert.equal(new Set([0, 1, 2].map((index) => layout.cards[index].x)).size, 1, 'one trunk column');
assert.ok(layout.cards[3].x > layout.cards[2].x, 'the rest stands beside the trunk');
// Years without a trunk paper join the next that has one, as long as they fit beside it.
const sparse = mapLayout({
  nodes: ['1984', '1995', '2002', '2012', '2014', '2020', '2021'].map((year) => node(`${year}-01`)),
  cites: [],
  trunk: [1, 2, 5],
  unresolved: 0,
  left_out: 0,
});
assert.deepEqual(
  sparse.bands.map((band) => band.label),
  ['1984–1995', '2002', '2012–2020', '2021'],
);
assert.equal(sparse.cards[0].y, sparse.cards[1].y);

const crowded = {
  nodes: Array.from({ length: 11 }, () => node('2026-01')),
  cites: [],
  trunk: [0, 1, 2, 3],
  unresolved: 0,
  left_out: 0,
};
const placed = mapLayout({ ...crowded, nodes: [...crowded.nodes, node('2027-01')] }).cards;
placed.forEach((a, i) =>
  placed.slice(i + 1).forEach((b) => {
    const apart = Math.abs(a.x - b.x) >= MAP_CARD.width || Math.abs(a.y - b.y) >= MAP_CARD.height;
    assert.ok(apart, 'cards never overlap, between years neither');
  }),
);
assert.deepEqual(mapRelations(citationMap, 1), { cites: [0], citedBy: [2] });

const pills = entryMetricPills({
  id: 'e1',
  feed_id: 'f1',
  feed_title: 'HF Papers',
  feed_category: 'Hugging Face',
  entry_uid: 'u1',
  title: 'Paper',
  link: 'https://huggingface.co/papers/2602.00001',
  summary: '',
  authors: [],
  published_at: '2026-02-01',
  published_ts: 1700000000,
  arxiv_id: '2602.00001',
  doi: null,
  html_url: null,
  pdf_url: null,
  is_read: false,
  is_starred: false,
  saved_paper_id: null,
  saved_web_job_id: null,
  already_in_library: false,
  library_paper_id: null,
  created_at: 1700000100,
  metrics: {
    period: 'weekly',
    upvotes: 128,
    num_comments: 14,
    github_repo: 'https://github.com/org/repo',
    github_stars: 2450,
    total_stars: 12500,
    period_stars: 420,
    language: 'Python',
  },
});
assert.ok(pills.includes('周榜'));
assert.ok(pills.includes('Upvotes 128'));
assert.ok(pills.includes('讨论 14'));
assert.ok(pills.includes('+420 本周'));
assert.ok(pills.includes('Stars 12.5k'));
assert.ok(pills.includes('关联代码 · Stars 2.5k'));
for (const pill of pills) {
  assert.equal(EMOJI_OR_SYMBOL_RE.test(pill), false, `unexpected emoji/symbol in pill: ${pill}`);
}

// 6. Category tree grouping order
const grouped = groupFeedsByCategory([
  {
    id: '1',
    title: 'Uncat',
    feed_url: 'https://a.test',
    site_url: '',
    category: '',
    etag: '',
    last_modified: '',
    last_checked_at: null,
    last_error: null,
    unread_count: 1,
    total_count: 1,
    created_at: 1,
    updated_at: 1,
  },
  {
    id: '2',
    title: 'arXiv CV',
    feed_url: 'https://b.test',
    site_url: '',
    category: 'arXiv',
    etag: '',
    last_modified: '',
    last_checked_at: null,
    last_error: null,
    unread_count: 2,
    total_count: 3,
    created_at: 1,
    updated_at: 1,
  },
  {
    id: '3',
    title: 'GH Py',
    feed_url: 'https://c.test',
    site_url: '',
    category: 'GitHub Trending',
    etag: '',
    last_modified: '',
    last_checked_at: null,
    last_error: null,
    unread_count: 5,
    total_count: 5,
    created_at: 1,
    updated_at: 1,
  },
  {
    id: '4',
    title: 'HF Daily',
    feed_url: 'https://d.test',
    site_url: '',
    category: 'Hugging Face',
    etag: '',
    last_modified: '',
    last_checked_at: null,
    last_error: null,
    unread_count: 3,
    total_count: 4,
    created_at: 1,
    updated_at: 1,
  },
  {
    id: '5',
    title: 'HF Weekly',
    feed_url: 'https://e.test',
    site_url: '',
    category: 'Hugging Face',
    etag: '',
    last_modified: '',
    last_checked_at: null,
    last_error: null,
    unread_count: 4,
    total_count: 6,
    created_at: 1,
    updated_at: 1,
  },
]);
assert.deepEqual(
  grouped.map((g) => g.label),
  ['Hugging Face', 'GitHub Trending', 'arXiv', '未分组源'],
);
assert.equal(grouped[0].unread, 7);

// 7. Deduplicated pills, compact sidebar titles, and local summary split
const dedupedPills = entryMetricPills({
  feed_title: 'HF Daily Papers（周榜）',
  metrics: { period: 'weekly', upvotes: 38 },
});
assert.deepEqual(dedupedPills, ['Upvotes 38']);

assert.equal(
  shortFeedSidebarTitle(
    { title: 'HF Daily Papers（周榜）', category: 'Hugging Face' },
    'Hugging Face',
  ),
  'Daily Papers · 周榜',
);
assert.equal(
  shortFeedSidebarTitle(
    { title: 'HF Trending Models（热门）', category: 'Hugging Face' },
    'Hugging Face',
  ),
  'Trending Models',
);
assert.equal(
  shortFeedSidebarTitle(
    { title: 'GitHub Trending · All（周榜）', category: 'GitHub Trending' },
    'GitHub Trending',
  ),
  'All · 周榜',
);

assert.deepEqual(
  extractEntrySummaryParts({
    summary: 'Full abstract body.',
    metrics: { ai_summary: 'Key insight.' },
  }),
  { takeaway: 'Key insight.', body: 'Full abstract body.' },
);
assert.deepEqual(
  extractEntrySummaryParts({
    summary: '[要点] Short AI takeaway for paper. Actual abstract starts here.',
    metrics: {},
  }),
  { takeaway: 'Short AI takeaway for paper.', body: 'Actual abstract starts here.' },
);
assert.deepEqual(
  extractEntrySummaryParts({
    summary: 'Same text.',
    metrics: { ai_summary: 'Same text.' },
  }),
  { takeaway: '', body: 'Same text.' },
);

// 8. Feed-grouped inbox helper
const groupedEntries = groupEntriesByFeed(
  [
    {
      id: 'e1',
      feed_id: 'f-hf',
      feed_title: 'HF Daily Papers',
      feed_category: 'Hugging Face',
      source_kind: 'hf_papers',
      entry_uid: 'u1',
      title: 'Paper A',
      link: 'https://huggingface.co/papers/1',
      summary: '',
      authors: [],
      published_at: '',
      published_ts: 100,
      arxiv_id: '2601.00001',
      doi: null,
      html_url: null,
      pdf_url: null,
      is_read: false,
      is_starred: false,
      saved_paper_id: null,
      saved_web_job_id: null,
      already_in_library: false,
      library_paper_id: null,
      created_at: 100,
    },
    {
      id: 'e2',
      feed_id: 'f-arxiv',
      feed_title: 'arXiv cs.CV',
      feed_category: 'arXiv',
      source_kind: 'rss',
      entry_uid: 'u2',
      title: 'Paper B',
      link: 'https://arxiv.org/abs/2601.00002',
      summary: '',
      authors: [],
      published_at: '',
      published_ts: 90,
      arxiv_id: '2601.00002',
      doi: null,
      html_url: null,
      pdf_url: null,
      is_read: true,
      is_starred: false,
      saved_paper_id: null,
      saved_web_job_id: null,
      already_in_library: false,
      library_paper_id: null,
      created_at: 90,
    },
    {
      id: 'e3',
      feed_id: 'f-hf',
      feed_title: 'HF Daily Papers',
      feed_category: 'Hugging Face',
      source_kind: 'hf_papers',
      entry_uid: 'u3',
      title: 'Paper C',
      link: 'https://huggingface.co/papers/3',
      summary: '',
      authors: [],
      published_at: '',
      published_ts: 80,
      arxiv_id: null,
      doi: null,
      html_url: null,
      pdf_url: null,
      is_read: false,
      is_starred: false,
      saved_paper_id: null,
      saved_web_job_id: null,
      already_in_library: false,
      library_paper_id: null,
      created_at: 80,
    },
  ],
  [
    { id: 'f-hf', title: 'HF Daily Papers（日榜）', unread_count: 14 },
    { id: 'f-arxiv', title: 'arXiv cs.CV', unread_count: 3 },
  ],
);

assert.equal(groupedEntries.length, 2);
assert.equal(groupedEntries[0].feedId, 'f-hf');
assert.equal(groupedEntries[0].feedTitle, 'HF Daily Papers（日榜）');
assert.equal(groupedEntries[0].unreadInGroup, 2);
assert.equal(groupedEntries[0].totalUnreadInFeed, 14);
assert.deepEqual(
  groupedEntries[0].entries.map((item) => item.id),
  ['e1', 'e3'],
);
assert.equal(groupedEntries[1].feedId, 'f-arxiv');
assert.equal(groupedEntries[1].unreadInGroup, 0);
assert.equal(groupedEntries[1].totalUnreadInFeed, 3);
for (const grp of groupedEntries) {
  assert.equal(EMOJI_OR_SYMBOL_RE.test(grp.feedTitle), false);
  assert.equal(EMOJI_OR_SYMBOL_RE.test(grp.badge.label), false);
}

// Model cards: how to fetch the model, and Markdown + inline HTML the in-app view can show
assert.deepEqual(
  entryDownloadHint({
    link: 'https://huggingface.co/org/coder-7b',
    metrics: { formats: ['GGUF', 'safetensors'], file_count: 12, gated: true },
  }),
  {
    command: 'hf download org/coder-7b',
    note: '权重格式 GGUF / safetensors · 共 12 个文件 · 需先在模型页申请访问，并执行 hf auth login',
  },
);
assert.equal(
  entryDownloadHint({ link: 'https://github.com/org/fast-vlm' }).command,
  'git clone https://github.com/org/fast-vlm.git',
);
assert.equal(entryDownloadHint({ link: 'https://arxiv.org/abs/2602.10002' }), null);

const cardMarkdown = [
  '<h1 align="center">Coder 7B</h1>',
  '<p align="center"><a href="https://example.org/paper"><b>Paper</b></a> &amp; more</p>',
  '<img src="https://hf.co/org/coder-7b/resolve/main/assets/bench.png" alt="bench">',
  '<table><tr><th>Model</th><th>SWE-bench</th></tr>',
  '<tr><td><b>Coder 7B</b></td><td>61.2</td></tr><tr><td>Base | 7B</td><td>48.0</td></tr></table>',
  '```html',
  '<div>kept as written</div>',
  '```',
].join('\n');
const shown = readmeForDisplay(cardMarkdown);
assert.ok(shown.startsWith('# Coder 7B\n'), shown);
assert.ok(shown.includes('[Paper](https://example.org/paper) & more'), shown);
assert.ok(
  shown.includes('[图片：bench](https://hf.co/org/coder-7b/resolve/main/assets/bench.png)'),
  shown,
);
assert.ok(
  shown.includes(
    '| Model | SWE-bench |\n| --- | --- |\n| Coder 7B | 61.2 |\n| Base \\| 7B | 48.0 |',
  ),
  shown,
);
assert.ok(shown.includes('<div>kept as written</div>'), 'fenced code must stay untouched');
assert.equal(/<\/?(h1|p|table|img|a)\b/.test(shown.replace(/```[\s\S]*?```/g, '')), false);

// Institution shortcuts: a bare name or a pasted profile URL gives the same subscription.
for (const raw of [
  'deepseek-ai',
  ' https://github.com/deepseek-ai ',
  'https://huggingface.co/deepseek-ai/',
]) {
  assert.equal(normalizeOrgName(raw), 'deepseek-ai');
}
assert.equal(normalizeOrgName('../etc'), '');
assert.equal(normalizeOrgName(''), '');
assert.equal(
  buildHfOrgUrl('deepseek-ai'),
  'https://huggingface.co/api/models?author=deepseek-ai&sort=lastModified&direction=-1',
);
assert.equal(
  buildHfOrgUrl('deepseek-ai', 'spaces'),
  'https://huggingface.co/api/spaces?author=deepseek-ai&sort=lastModified&direction=-1',
);
assert.equal(
  buildGithubOrgUrl('https://github.com/deepseek-ai'),
  'https://api.github.com/users/deepseek-ai/repos?sort=created&direction=desc&per_page=30',
);
assert.equal(buildGithubOrgUrl('a b'), '');
assert.deepEqual(entryBadgeInfo({ source_kind: 'github_org', arxiv_id: null }), {
  label: 'GH',
  className: 'is-gh',
});

// Review round 1: `/orgs/<name>` pastes and GitHub's stricter login rules.
assert.equal(normalizeOrgName('https://github.com/orgs/deepseek-ai'), 'deepseek-ai');
assert.equal(normalizeOrgName('https://huggingface.co/organizations/deepseek-ai'), 'deepseek-ai');
assert.equal(buildGithubOrgUrl('my_org.ai'), '');
assert.ok(buildHfOrgUrl('my_org.ai').includes('author=my_org.ai'));

// Shared scheduler collect notice formatting (used by RssHeaderActions & RssFeedView empty state).
assert.equal(
  formatRssCollectNotice({ ran_feeds: 0, added_entries: 0 }, false),
  '当前没有到期需要搜集的订阅源。',
);
assert.equal(
  formatRssCollectNotice({ ran_feeds: 3, added_entries: 7 }, false),
  '到期搜集完成：同步 3 个源，新增 7 条动态。',
);
assert.equal(
  formatRssCollectNotice(
    { ran_feeds: 5, added_entries: 2, errors: [{ title: 'HF Papers', error: 'timeout' }] },
    true,
  ),
  '全量搜集完成：共拉取 5 个订阅源，新增 2 条动态（1 个源异常：HF Papers）。',
);
