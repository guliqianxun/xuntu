import type { RssEntryMetrics, RssFeed } from './rss-types';

export const RECOMMEND_INTERVAL_MINUTES = 1440;

/** A recommendation source: the collection whose papers are the question, plus optional keywords. */
export function buildRecommendUrl(collectionId: string, keywords: string): string {
  const params = new URLSearchParams({ collection: collectionId, q: keywords.trim() });
  return `https://api.openalex.org/works?${params}`;
}

export function parseRecommendUrl(feedUrl: string): { collectionId: string; keywords: string } {
  const params = new URL(feedUrl).searchParams;
  return { collectionId: params.get('collection') ?? '', keywords: params.get('q') ?? '' };
}

/** The source that recommends for a collection; there is at most one. */
export function recommendFeedOf(feeds: RssFeed[], collectionId: string): RssFeed | undefined {
  return feeds.find(
    (feed) =>
      feed.source_kind === 'openalex' &&
      parseRecommendUrl(feed.feed_url).collectionId === collectionId,
  );
}

export const RECOMMEND_LANES = {
  mine: '我的',
  new: '新发表',
  catch_up: '近三年',
  root: '共同引用',
};

const WORK_TYPES: Record<string, string> = {
  article: '论文',
  'conference-paper': '会议论文',
  preprint: '预印本',
  review: '综述',
  dataset: '数据集',
  book: '书',
  'book-chapter': '书章',
  dissertation: '学位论文',
  report: '报告',
  software: '软件',
};

/** What can be shown beside a recommended paper's title; the reader picks which. */
export const PAPER_LABELS: {
  id: string;
  label: string;
  text: (m: RssEntryMetrics) => string | null | undefined | false;
}[] = [
  { id: 'lane', label: '来源', text: (m) => m.lane && RECOMMEND_LANES[m.lane] },
  { id: 'venue', label: '期刊 / 会议', text: (m) => m.venue },
  { id: 'publisher', label: '出版方', text: (m) => m.publisher },
  {
    id: 'cited',
    label: '被引数',
    text: (m) => Boolean(m.cited_by_count) && `被引 ${m.cited_by_count}`,
  },
  {
    id: 'standing',
    label: '同领域同年前 1% / 10%',
    text: (m) => m.top_percent && `同领域前 ${m.top_percent}%`,
  },
  { id: 'institution', label: '第一作者单位', text: (m) => m.institution },
  {
    id: 'type',
    label: '文献类型',
    text: (m) => m.work_type && (WORK_TYPES[m.work_type] ?? m.work_type),
  },
  { id: 'oa', label: '有开放全文', text: (m) => m.is_oa && '开放全文' },
  { id: 'topic', label: '研究主题', text: (m) => m.topic },
];
export const DEFAULT_PAPER_LABELS = ['lane', 'venue', 'cited', 'standing'];
