export { RSS_CHANGED_EVENT, emitRssChanged } from '../app/library-contract.ts';

export type RssSourceKind =
  'rss' | 'hf_papers' | 'hf_models' | 'github_trending' | 'github_org' | 'openalex';

export type RssSchedulerStatus = {
  enabled: boolean;
  default_interval_minutes: number;
  last_run_at: number | null;
  last_run_added: number;
  last_run_errors: number;
  configured_at: number;
  next_due_at: number | null;
};

export type RssFeed = {
  id: string;
  title: string;
  feed_url: string;
  site_url: string;
  category: string;
  source_kind?: RssSourceKind;
  refresh_interval_minutes?: number;
  next_refresh_at?: number | null;
  config_updated_at?: number;
  etag: string;
  last_modified: string;
  last_checked_at: number | null;
  last_error: string | null;
  /** Comma separated, lower-cased: only new entries containing one of these are kept. */
  include_keywords?: string;
  /** Comma separated, lower-cased: new entries containing any of these are dropped. */
  exclude_keywords?: string;
  unread_count: number;
  total_count: number;
  /** Starred / follow-up entries that an unsubscribe would delete. */
  curated_count?: number;
  created_at: number;
  updated_at: number;
};

export type RssFeedsResponse = {
  feeds: RssFeed[];
  total_unread: number;
  starred_count?: number;
  saved_count?: number;
  total_entries?: number;
  pending_follow_up_count?: number;
  due_follow_up_count?: number;
  scheduler?: RssSchedulerStatus;
};

export type RssEntryMetrics = {
  period?: string;
  upvotes?: number;
  num_comments?: number;
  github_repo?: string | null;
  github_stars?: number | null;
  ai_summary?: string;
  kind?: string;
  likes?: number;
  downloads?: number;
  trending_score?: number;
  pipeline_tag?: string | null;
  language?: string;
  total_stars?: number;
  period_stars?: number;
  forks?: number;
  /** Hub model facts, present only when the Hub reports them. */
  library?: string;
  license?: string;
  base_model?: string | string[];
  languages?: string[];
  formats?: string[];
  evals?: string[];
  gated?: boolean;
  file_count?: number;
  /** Recommendations for a collection: which part they come from, and the reason shown. */
  lane?: 'new' | 'catch_up' | 'root';
  why?: string;
  venue?: string | null;
  cited_by_count?: number | null;
  publisher?: string;
  /** First author's institution. */
  institution?: string;
  work_type?: string;
  topic?: string;
  /** Among the most cited 1% or 10% of the same field, type and year. */
  top_percent?: 1 | 10;
  is_oa?: boolean;
  retracted?: boolean;
};

export type RssMapNode = {
  uid: string;
  title: string;
  /** YYYY-MM */
  date: string;
  lane: 'mine' | 'new' | 'catch_up' | 'root';
  cited_by_count: number;
  paper_id: string | null;
};

/** A collection with its recommendations: nodes oldest first, citations as [citing, cited]. */
export type RssMap = {
  nodes: RssMapNode[];
  cites: [number, number][];
  trunk: number[];
  /** Papers of the collection with no DOI / arXiv id, or unknown to OpenAlex. */
  unresolved: number;
  /** Papers of the collection not asked about: only the newest 50 are. */
  left_out: number;
};

/** A model card / README kept with the entry, as fetched. */
export type RssEntryDetail = { markdown: string; fetched_at: number };

export type RssEntry = {
  id: string;
  feed_id: string;
  feed_title: string;
  feed_category: string;
  source_kind?: RssSourceKind;
  entry_uid: string;
  title: string;
  link: string;
  summary: string;
  authors: string[];
  published_at: string;
  published_ts: number;
  arxiv_id: string | null;
  doi: string | null;
  html_url: string | null;
  pdf_url: string | null;
  is_read: boolean;
  is_starred: boolean;
  saved_paper_id: string | null;
  saved_web_job_id: string | null;
  already_in_library: boolean;
  library_paper_id: string | null;
  /** Repo / model page: bookmark the link, no web snapshot. */
  link_only?: boolean;
  /** The link is a Hub model / space or a GitHub repo whose card can be kept locally. */
  can_detail?: boolean;
  has_detail?: boolean;
  created_at: number;
  last_seen_at?: number;
  curated_at?: number | null;
  follow_up_at?: number | null;
  follow_up_due?: boolean;
  follow_up_note?: string;
  metrics?: RssEntryMetrics;
};

export type RssDiscoverCandidate = {
  feed_url: string;
  title: string;
  source_kind: RssSourceKind;
  reason:
    | 'feed'
    | 'link'
    | 'probe'
    | 'adapter'
    | 'github_org'
    | 'github_releases'
    | 'github_commits'
    | 'hf_org'
    | 'rsshub';
};

export type RssDiscoverResponse = {
  input_url: string;
  candidates: RssDiscoverCandidate[];
  hint: string | null;
};

export type RssFilterPreview = {
  total: number;
  matched: number;
  excluded: number;
  sample_matched: { id: string; title: string }[];
  sample_excluded: { id: string; title: string }[];
};

export type RssEntriesResponse = {
  total: number;
  items: RssEntry[];
};
