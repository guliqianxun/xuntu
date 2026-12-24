import { useCallback, useEffect, useState } from 'react';
import { BrandLoadingBlock } from '../app/BrandMarks';
import { api } from '../app/api';
import { runViewTransition } from '../ui/view-transition';
import { Badge, NoticeBanner, SegmentedTabs } from '../ui';
import { LibraryDialog } from './LibraryDialog';
import { PaperComparisonWorkspace } from './PaperComparisonDialog';
import { FOOTPRINT_DEFAULTS, FootprintsPane, type FootprintPreferences } from './FootprintsPane';
import type { ReadingPlace } from '../reader/reading-place';
import { TaskCenterContent, type TaskCenterWebJob } from './TaskCenterDialog';
import { UsageHabitsPane } from './UsageHabitsPane';
import { TrialTag } from '../app/TrialTag';
import { TopicCanvasesPane } from './TopicCanvasesPane';
import type { LibraryPaper } from './library-state';

export type AnalyticsTab =
  'overview' | 'comparison' | 'canvases' | 'insights' | 'footprints' | 'usage' | 'tasks';
export type LibraryHealthFilter = 'unfiled' | 'missing_pdf' | 'incomplete_metadata';

const EMPTY_CANCELLING_IDS = new Set<string>();

type AnalyticsOverview = {
  totals: {
    total_papers: number;
    top_level_papers: number;
    attached_papers: number;
    pdf_papers: number;
    web_papers: number;
    total_highlights: number;
    total_atomic_notes: number;
    comparison_count: number;
  };
  funnel: {
    imported: number;
    parsed_ready: number;
    annotated: number;
    synthesized: number;
  };
  health: {
    unfiled_count: number;
    missing_pdf_count: number;
    incomplete_metadata_count: number;
  };
  distributions: {
    by_year: { year: string; count: number }[];
    unknown_year_count: number;
    top_venues: { venue: string; count: number }[];
    top_tags: { tag: string; count: number }[];
    top_authors: { author: string; count: number }[];
  };
  insights: {
    open_questions: {
      id: string;
      paper_id: string;
      paper_title: string;
      year: string | null;
      kind: string;
      text: string;
    }[];
    boundaries_and_premises: {
      id: string;
      paper_id: string;
      paper_title: string;
      year: string | null;
      kind: string;
      text: string;
    }[];
    key_terms: {
      id: string;
      paper_id: string;
      paper_title: string;
      term: string;
      text: string;
    }[];
  };
};

const INSIGHT_KIND_LABELS: Record<string, string> = {
  question: '待解问题',
  claim_question: '核心疑问',
  test: '可检验假设',
  boundary: '失效边界',
  premise: '前置假设',
};

const PSEUDO_TAG_PATTERNS: readonly RegExp[] = [
  /^[_⛔⚠❌❗/]/u,
  /no\s+doi/i,
  /doi\s+not\s+found/i,
  /missing\s+(doi|pdf)/i,
  /corrupt\s+pdf/i,
  /^(todo|unread|read|in[\s_-]?progress)$/i,
  /^zotero\b/i,
  /^imported(\s+from|\s+on)?\b/i,
  /^has[\s_-](pdf|abstract|fulltext)$/i,
];

function isCleanResearchTag(rawTag: string): boolean {
  const trimmed = rawTag.trim();
  if (!trimmed) return false;
  return !PSEUDO_TAG_PATTERNS.some((pattern) => pattern.test(trimmed));
}

export function AnalyticsCenterDialog({
  papers,
  initialTab = 'overview',
  initialComparisonIds = [],
  webJobs = [],
  parsePapers = [],
  cancellingJobIds = EMPTY_CANCELLING_IDS,
  onCancelWebJob,
  onRemoveWebJob,
  onClearFinishedWebJobs,
  footprintPreferences,
  onFootprintPreferencesChange,
  onOpenPaper,
  onSelectHealthFilter,
  onSearchLibrary,
  onClose,
}: {
  papers: LibraryPaper[];
  initialTab?: AnalyticsTab;
  initialComparisonIds?: string[];
  webJobs?: TaskCenterWebJob[];
  parsePapers?: LibraryPaper[];
  cancellingJobIds?: Set<string>;
  onCancelWebJob?: (jobId: string) => void;
  onRemoveWebJob?: (jobId: string) => void;
  onClearFinishedWebJobs?: () => void;
  /** 寻之 and its cart, and what it brings back: app preferences shown on 足迹. */
  footprintPreferences?: FootprintPreferences;
  onFootprintPreferencesChange?: (patch: Partial<FootprintPreferences>) => void;
  /** Opens a document, at a place in it when given. */
  onOpenPaper: (paperId: string, place?: ReadingPlace) => void;
  onSelectHealthFilter: (filter: LibraryHealthFilter) => void;
  onSearchLibrary: (query: string) => void;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<AnalyticsTab>(initialTab);
  const [footprintsRefresh, setFootprintsRefresh] = useState(0);
  const [comparisonBusy, setComparisonBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [data, setData] = useState<AnalyticsOverview | null>(null);

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab]);

  const loadOverview = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const value = await api<AnalyticsOverview>('/analytics/overview');
      setData(value);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  function switchTab(next: AnalyticsTab) {
    if (next === tab) return;
    runViewTransition(() => setTab(next));
  }

  const maxYearCount = data
    ? Math.max(1, ...data.distributions.by_year.map((item) => item.count))
    : 1;
  const importedTotal = data ? Math.max(1, data.funnel.imported) : 1;
  const cleanTopTags = data
    ? data.distributions.top_tags.filter((item) => isCleanResearchTag(item.tag)).slice(0, 12)
    : [];
  const maxTagCount = Math.max(1, ...cleanTopTags.map((item) => item.count));
  const runningWebCount = webJobs.filter((job) =>
    ['queued', 'fetching', 'archiving_images', 'saving'].includes(job.status),
  ).length;
  const runningParseCount = parsePapers.filter((paper) =>
    ['queued', 'uploading', 'parsing'].includes(paper.state),
  ).length;
  const runningTaskCount = runningWebCount + runningParseCount;
  const totalTaskCount = webJobs.length + parsePapers.length;

  return (
    <LibraryDialog
      title="馆藏中心"
      size="xl"
      busy={comparisonBusy}
      onClose={onClose}
      viewSurface="workbench"
      className="paper-discovery-dialog analytics-center-dialog"
    >
      <div className="analytics-tabs-bar">
        <SegmentedTabs
          items={[
            { id: 'overview', label: '馆藏与研读概览', disabled: comparisonBusy },
            { id: 'comparison', label: '多篇对比矩阵', disabled: comparisonBusy },
            { id: 'canvases', label: '专题画布', badge: <TrialTag />, disabled: comparisonBusy },
            { id: 'insights', label: '概念与待解问题洞察', disabled: comparisonBusy },
            { id: 'footprints', label: '足迹', disabled: comparisonBusy },
            { id: 'usage', label: '使用习惯', disabled: comparisonBusy },
            {
              id: 'tasks',
              label: '后台任务',
              badge:
                runningTaskCount > 0 ? (
                  <Badge tone="accent" size="xs">
                    {runningTaskCount}
                  </Badge>
                ) : totalTaskCount > 0 ? (
                  <Badge tone="neutral" size="xs">
                    {totalTaskCount}
                  </Badge>
                ) : undefined,
              disabled: comparisonBusy,
            },
          ]}
          value={tab}
          onChange={setTab}
          variant="pills"
          aria-label="馆藏中心视图"
          className="analytics-tabs-pills"
        />
        {(tab === 'overview' || tab === 'insights') && (
          <button
            type="button"
            className="button small analytics-refresh-btn"
            disabled={loading}
            onClick={() => void loadOverview()}
          >
            {loading ? '统计中…' : '刷新'}
          </button>
        )}
        {tab === 'footprints' && (
          <button
            type="button"
            className="button small analytics-refresh-btn"
            onClick={() => setFootprintsRefresh((key) => key + 1)}
          >
            刷新
          </button>
        )}
      </div>

      {error && (tab === 'overview' || tab === 'insights') && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {tab === 'overview' && (
        <div className="analytics-pane" role="tabpanel">
          {runningTaskCount > 0 && (
            <NoticeBanner
              tone="info"
              action={
                <button type="button" className="button small" onClick={() => switchTab('tasks')}>
                  查看后台任务（{runningTaskCount}）
                </button>
              }
            >
              当前有 {runningTaskCount} 项网页抓取或 PDF 解析任务正在后台运行。
            </NoticeBanner>
          )}
          {loading && !data ? (
            <BrandLoadingBlock label="正在汇总全库馆藏、标注与研读指标…" />
          ) : (
            data && (
              <>
                <div className="analytics-kpi-grid">
                  <div className="analytics-kpi-card">
                    <span>主文献 / 全部条目</span>
                    <strong>{data.totals.top_level_papers}</strong>
                    <small>
                      总条目 {data.totals.total_papers}
                      {data.totals.attached_papers > 0
                        ? ` · 挂接子附件 ${data.totals.attached_papers}`
                        : ''}
                    </small>
                  </div>
                  <div className="analytics-kpi-card">
                    <span>文献载体分布</span>
                    <strong>{data.totals.pdf_papers + data.totals.web_papers}</strong>
                    <small>
                      PDF {data.totals.pdf_papers} · 网页/文档 {data.totals.web_papers}
                    </small>
                  </div>
                  <div className="analytics-kpi-card">
                    <span>原文高亮与笔记</span>
                    <strong>{data.totals.total_highlights}</strong>
                    <small>
                      高亮标注 {data.totals.total_highlights} · 笔记{' '}
                      {data.totals.total_atomic_notes}
                    </small>
                  </div>
                  <div className="analytics-kpi-card">
                    <span>跨文献对比矩阵</span>
                    <strong>{data.totals.comparison_count}</strong>
                    <small>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => switchTab('comparison')}
                      >
                        打开对比工作台 →
                      </button>
                    </small>
                  </div>
                </div>

                <section className="analytics-section">
                  <h3>精读转化漏斗</h3>
                  <div className="analytics-funnel">
                    {(
                      [
                        ['已入库主篇', data.funnel.imported],
                        ['已解析就绪 / 可读', data.funnel.parsed_ready],
                        ['已有高亮或笔记', data.funnel.annotated],
                        ['已建阅读指南 / 确认证据', data.funnel.synthesized],
                      ] as const
                    ).map(([label, count]) => {
                      const pct = Math.round((count / importedTotal) * 100);
                      return (
                        <div key={label} className="analytics-funnel-row">
                          <div className="analytics-funnel-label">
                            <span>{label}</span>
                            <strong>
                              {count} 篇（{pct}%）
                            </strong>
                          </div>
                          <div className="analytics-bar-track">
                            <div className="analytics-bar-fill" style={{ width: `${pct}%` }} />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>

                <section className="analytics-section">
                  <h3>文献库体检</h3>
                  <div className="analytics-health-grid">
                    <button
                      type="button"
                      className={`analytics-health-card${data.health.unfiled_count > 0 ? ' is-warn' : ''}`}
                      onClick={() => {
                        onSelectHealthFilter('unfiled');
                        onClose();
                      }}
                    >
                      <strong>{data.health.unfiled_count}</strong>
                      <span>未加入我的分类</span>
                    </button>
                    <button
                      type="button"
                      className={`analytics-health-card${data.health.missing_pdf_count > 0 ? ' is-warn' : ''}`}
                      onClick={() => {
                        onSelectHealthFilter('missing_pdf');
                        onClose();
                      }}
                    >
                      <strong>{data.health.missing_pdf_count}</strong>
                      <span>缺失本地 PDF 原文</span>
                    </button>
                    <button
                      type="button"
                      className={`analytics-health-card${data.health.incomplete_metadata_count > 0 ? ' is-warn' : ''}`}
                      onClick={() => {
                        onSelectHealthFilter('incomplete_metadata');
                        onClose();
                      }}
                    >
                      <strong>{data.health.incomplete_metadata_count}</strong>
                      <span>待补全作者 / 年份 / DOI</span>
                    </button>
                  </div>
                </section>

                <div className="analytics-two-col">
                  <section className="analytics-section">
                    <div className="analytics-section-head">
                      <h3>发表年份分布</h3>
                      {data.distributions.unknown_year_count > 0 && (
                        <small className="muted">
                          年份未知 {data.distributions.unknown_year_count} 篇
                        </small>
                      )}
                    </div>
                    {data.distributions.by_year.length === 0 ? (
                      <p className="muted">暂无带年份题录数据。</p>
                    ) : (
                      <div className="analytics-year-chart" role="list">
                        {data.distributions.by_year.map((item) => {
                          const heightPct = Math.max(
                            8,
                            Math.round((item.count / maxYearCount) * 100),
                          );
                          return (
                            <button
                              key={item.year}
                              type="button"
                              role="listitem"
                              className="analytics-year-col"
                              title={`${item.year} 年：${item.count} 篇（点击在库中查看）`}
                              onClick={() => {
                                onSearchLibrary(item.year);
                                onClose();
                              }}
                            >
                              <span className="analytics-year-count">{item.count}</span>
                              <span className="analytics-year-bar-wrap">
                                <span
                                  className="analytics-year-bar"
                                  style={{ height: `${heightPct}%` }}
                                />
                              </span>
                              <small>{item.year}</small>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </section>

                  <section className="analytics-section">
                    <h3>高频发表载体 / 期刊会议</h3>
                    {data.distributions.top_venues.length === 0 ? (
                      <p className="muted">暂无期刊或会议记录。</p>
                    ) : (
                      <ul className="analytics-rank-list">
                        {data.distributions.top_venues.map((item) => (
                          <li key={item.venue}>
                            <button
                              type="button"
                              className="analytics-rank-btn"
                              onClick={() => {
                                onSearchLibrary(item.venue);
                                onClose();
                              }}
                            >
                              <span>{item.venue}</span>
                              <small>{item.count} 篇</small>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                </div>
              </>
            )
          )}
        </div>
      )}

      {tab === 'comparison' && (
        <div className="analytics-pane" role="tabpanel">
          <PaperComparisonWorkspace
            papers={papers}
            initialSelectedIds={
              initialComparisonIds.length >= 2
                ? initialComparisonIds
                : papers
                    .filter((item) => !item.critique?.grade?.negative)
                    .slice(0, 4)
                    .map((item) => item.id)
            }
            onOpenPaper={onOpenPaper}
            onAfterNavigate={onClose}
            onBusyChange={setComparisonBusy}
          />
        </div>
      )}

      {tab === 'insights' && (
        <div className="analytics-pane" role="tabpanel">
          {loading && !data ? (
            <BrandLoadingBlock label="正在聚合阅读指南与全库主题洞察…" />
          ) : (
            data && (
              <>
                <div className="analytics-two-col">
                  <section className="analytics-section">
                    <h3>待解问题与可检验假设（{data.insights.open_questions.length}）</h3>
                    {data.insights.open_questions.length === 0 ? (
                      <p className="muted">暂无待解问题记录。</p>
                    ) : (
                      <ul className="analytics-insight-list">
                        {data.insights.open_questions.map((item) => (
                          <li key={item.id}>
                            <button
                              type="button"
                              className="analytics-insight-card"
                              onClick={() => {
                                onClose();
                                onOpenPaper(item.paper_id);
                              }}
                            >
                              <div className="analytics-insight-meta">
                                <Badge tone="info">
                                  {INSIGHT_KIND_LABELS[item.kind] || '待解问题'}
                                </Badge>
                                <small>
                                  {item.year ? `${item.year} · ` : ''}
                                  {item.paper_title}
                                </small>
                              </div>
                              <p>{item.text}</p>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>

                  <section className="analytics-section">
                    <h3>前提假设与失效边界（{data.insights.boundaries_and_premises.length}）</h3>
                    {data.insights.boundaries_and_premises.length === 0 ? (
                      <p className="muted">暂无前置假设或失效边界记录。</p>
                    ) : (
                      <ul className="analytics-insight-list">
                        {data.insights.boundaries_and_premises.map((item) => (
                          <li key={item.id}>
                            <button
                              type="button"
                              className="analytics-insight-card"
                              onClick={() => {
                                onClose();
                                onOpenPaper(item.paper_id);
                              }}
                            >
                              <div className="analytics-insight-meta">
                                <Badge tone="warn">
                                  {INSIGHT_KIND_LABELS[item.kind] || '边界约束'}
                                </Badge>
                                <small>
                                  {item.year ? `${item.year} · ` : ''}
                                  {item.paper_title}
                                </small>
                              </div>
                              <p>{item.text}</p>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                </div>

                <section className="analytics-section">
                  <h3>研究标签、核心术语与高频作者</h3>
                  <div className="analytics-chip-sections">
                    <div>
                      <h4>高频标签（{cleanTopTags.length}）</h4>
                      {cleanTopTags.length === 0 ? (
                        <p className="muted">暂无有效研究标签记录。</p>
                      ) : (
                        <ul className="analytics-tag-rank-list">
                          {cleanTopTags.map((item) => {
                            const widthPct = Math.max(
                              6,
                              Math.round((item.count / maxTagCount) * 100),
                            );
                            return (
                              <li key={item.tag}>
                                <button
                                  type="button"
                                  className="analytics-tag-rank-btn"
                                  onClick={() => {
                                    onSearchLibrary(item.tag);
                                    onClose();
                                  }}
                                >
                                  <span
                                    className="analytics-tag-rank-fill"
                                    style={{ width: `${widthPct}%` }}
                                    aria-hidden="true"
                                  />
                                  <span className="analytics-tag-rank-label">#{item.tag}</span>
                                  <span className="analytics-count-pill">{item.count}</span>
                                </button>
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>

                    <div>
                      <h4>关键概念术语（{data.insights.key_terms.length}）</h4>
                      {data.insights.key_terms.length === 0 ? (
                        <p className="muted">还没有记为术语的笔记。</p>
                      ) : (
                        <div className="analytics-chip-cloud">
                          {data.insights.key_terms.slice(0, 16).map((item) => (
                            <button
                              key={item.id}
                              type="button"
                              className="local-badge analytics-chip-btn"
                              title={`${item.paper_title}：${item.text}`}
                              onClick={() => {
                                onClose();
                                onOpenPaper(item.paper_id);
                              }}
                            >
                              {item.term}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>

                    <div>
                      <h4>高频作者（{data.distributions.top_authors.length}）</h4>
                      {data.distributions.top_authors.length === 0 ? (
                        <p className="muted">暂无作者题录记录。</p>
                      ) : (
                        <div className="analytics-chip-cloud">
                          {data.distributions.top_authors.slice(0, 12).map((item) => (
                            <button
                              key={item.author}
                              type="button"
                              className="source-badge analytics-chip-btn"
                              onClick={() => {
                                onSearchLibrary(item.author);
                                onClose();
                              }}
                            >
                              <span>{item.author}</span>
                              <span className="analytics-inline-count">{item.count}</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                </section>
              </>
            )
          )}
        </div>
      )}

      {tab === 'footprints' && (
        <FootprintsPane
          preferences={footprintPreferences ?? FOOTPRINT_DEFAULTS}
          onPreferencesChange={(patch) => onFootprintPreferencesChange?.(patch)}
          onOpenPaper={onOpenPaper}
          onClose={onClose}
          refreshKey={footprintsRefresh}
        />
      )}

      {tab === 'canvases' && <TopicCanvasesPane />}

      {tab === 'usage' && <UsageHabitsPane />}

      {tab === 'tasks' && (
        <div className="analytics-pane" role="tabpanel">
          <TaskCenterContent
            webJobs={webJobs}
            parsePapers={parsePapers}
            cancellingJobIds={cancellingJobIds}
            onCancelWebJob={(jobId) => onCancelWebJob?.(jobId)}
            onRemoveWebJob={(jobId) => onRemoveWebJob?.(jobId)}
            onClearFinishedWebJobs={() => onClearFinishedWebJobs?.()}
            onOpenPaper={onOpenPaper}
            onAfterOpenPaper={onClose}
          />
        </div>
      )}
    </LibraryDialog>
  );
}
