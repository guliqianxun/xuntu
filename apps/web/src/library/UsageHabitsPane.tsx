import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../app/api';
import { copyTextToClipboard } from '../app/clipboard';
import { detectClientRuntime, flushUsage } from '../app/usage';
import { SegmentedTabs } from '../ui';

type UsageLevel = 'off' | 'counts' | 'timeline';
type FeatureUse = {
  feature: string;
  count: number;
  days: number;
  tier: 'high' | 'regular' | 'occasional';
};
type ErrorUse = {
  feature: string;
  status_code: number;
  count: number;
  days: number;
};
type UsageSummary = {
  level: UsageLevel;
  days: number;
  active_days: number;
  total: number;
  error_total: number;
  features: FeatureUse[];
  errors: ErrorUse[];
  by_hour: number[];
  by_day: { day: string; count: number }[];
  steps: { from: string; to: string; count: number }[];
};

/** Names for feature keys. Keys listed here but never used show up as「未使用」. */
const FEATURE_LABELS: Record<string, string> = {
  // 精读与入库
  'api:POST /api/papers/{ident}/touch': '打开文档',
  'api:POST /api/papers/upload': '上传 PDF',
  'api:POST /api/web/import-url': '抓取网页',
  'api:POST /api/web/import-batch': '批量导入链接 / DOI',
  'api:POST /api/web/import-content': '粘贴 / 剪藏导入',
  'api:POST /api/web/import-file': '导入本地文档',
  'api:POST /api/zotero/uploads': 'Zotero 导入',
  'api:POST /api/papers/{ident}/parse': '解析 PDF',
  'api:PUT /api/papers/{ident}/pdf-annotations': '编辑 PDF 高亮与批注',
  'api:PUT /api/papers/{ident}/web-highlights': '编辑网页高亮与批注',
  'api:PUT /api/papers/{ident}/ink-strokes': '手写批注',
  'api:POST /api/papers/{ident}/translate-selection': '划选翻译（译）',
  'api:POST /api/papers/{ident}/lookup-selection': '划选查词（查）',
  'api:POST /api/papers/{ident}/anchors/pin': '锁定出处',
  'api:PUT /api/papers/{ident}/reading-guide': '编辑阅读指南',
  'api:PUT /api/papers/{ident}/knowledge': '编辑论点与证据',
  'api:POST /api/papers/{ident}/ai-synthesize': 'AI 综合整理',
  'api:POST /api/papers/{ident}/ai-suggest-selection': 'AI 划选建议',
  'api:PUT /api/papers/{ident}/verdict': '设置文档判语',
  'api:POST /api/papers/{ident}/problems': '添加朱批 / 问题标注',
  'api:POST /api/papers/{ident}/conversations': '留下与寻之的对话',
  'api:POST /api/papers/{ident}/conversations/{conversation_id}/links': '对话关联高亮',
  'api:POST /api/papers/{ident}/review': 'AI 审读',
  'api:POST /api/papers/{ident}/review/{candidate_id}/adopt': '采纳审读朱批',
  'api:POST /api/papers/{ident}/materials-curation': '添加图表素材',
  'api:PUT /api/papers/{ident}/formula-overrides': '修订公式',
  'api:POST /api/papers/{ident}/formula-ocr': '截图识别公式',
  'api:PATCH /api/papers/{ident}/metadata': '编辑题录',
  'api:PUT /api/papers/{ident}/collections': '调整文献分类',
  'api:POST /api/collections': '新建分类',
  'api:POST /api/comparisons': '多篇对比',
  'api:POST /api/agent/chat/stream': '与寻之对话',
  'api:POST /api/agent/proposals/{proposal_id}/confirm': '确认寻之建议',
  'api:PUT /api/latex-macros': '添加公式宏',
  // 一键带溯源导出与迁移
  'api:GET /api/papers/{ident}/reading-export': '导出阅读记录',
  'api:GET /api/papers/{ident}/canvas-export': '导出图文报告 / 画布包',
  'api:GET /api/papers/{ident}/bibtex': '导出单篇 BibTeX',
  'api:POST /api/papers/batch/bibtex': '批量导出 BibTeX',
  'api:GET /api/comparisons/{matrix_id}/export': '导出多篇对比矩阵',
  'api:GET /api/migration/export': '导出备份迁移包',
  'api:POST /api/migration/import': '导入备份迁移包',
  // 聚合信息阅读
  'api:POST /api/rss/feeds': '添加订阅源',
  'api:POST /api/rss/feeds/{feed_id}/refresh': '刷新单个订阅源',
  'api:POST /api/rss/refresh-all': '刷新全部订阅源',
  'api:POST /api/rss/entries/{entry_id}/detail': '查看订阅条目详情',
  'api:PATCH /api/rss/entries/{entry_id}': '标记已读 / 收藏 / 跟进',
  'api:POST /api/rss/entries/batch': '批量整理订阅条目',
  'api:POST /api/rss/entries/mark-all-read': '订阅全部标为已读',
  'api:POST /api/rss/entries/{entry_id}/save': '订阅条目入库精读',
  // 界面交互
  'ui:library.view.papers': '切换到精读文献库',
  'ui:library.view.rss': '切换到订阅信箱',
  'ui:library.open_recommendations': '从分类看推荐',
  'ui:library.open_map': '从分类看脉络',
  'ui:library.batch_import': '打开批量导入',
  'ui:library.drag_to_collection': '拖拽归入分类',
  'ui:onboarding.open': '打开新手引导',
  'ui:onboarding.complete': '完成新手引导',
  'ui:rss.view.unread': '信箱 · 未读信件',
  'ui:rss.view.follow_up': '信箱 · 待跟进',
  'ui:rss.view.follow_up_due': '信箱 · 已到期提醒',
  'ui:rss.view.starred': '信箱 · 已收藏',
  'ui:rss.view.saved': '信箱 · 已入库精读',
  'ui:rss.view.all': '信箱 · 全部信件',
  'ui:rss.layout.grouped': '信箱 · 按源分组',
  'ui:rss.layout.flat': '信箱 · 时间平铺',
  'ui:rss.recommend.list': '信箱 · 推荐列表',
  'ui:rss.recommend.map': '信箱 · 推荐脉络',
  'ui:rss.open_saved_paper': '从信箱打开精读',
  'ui:reader.view.pdf': '切换到 PDF 原文',
  'ui:reader.view.split': '切换到原文对照',
  'ui:reader.view.parsed': '切换到解析全文',
  'ui:reader.companion.pdf': '伴随视图 · PDF 原文',
  'ui:reader.companion.html': '伴随视图 · 同目录 HTML',
  'ui:reader.zoom': 'PDF 缩放',
  'ui:reader.machine-text': '切换解析文字层',
  'ui:reader.gloss.keep': 'PDF 划选留存释义（留）',
  'ui:reader.gloss.jump': 'PDF 查词跳转原文',
  'ui:reader.gloss.open': '查词打开另一篇',
  'ui:reader.back': '回到跳转前的地方',
  'ui:web.zoom': '网页缩放',
  'ui:web.inline-notes': '网页页内批注',
  'ui:web.ink': '网页手写批注',
  'ui:web.notes': '网页研读侧栏',
  'ui:web.gloss.keep': '网页划选留存释义（留）',
  'ui:web.gloss.jump': '网页查词跳转原文',
  'ui:guide.tab.outline': '侧栏 · 章节',
  'ui:guide.tab.materials': '侧栏 · 图表公式',
  'ui:guide.tab.annotations': '侧栏 · 所有标注',
  'ui:guide.tab.framework': '侧栏 · 框架',
  'ui:guide.tab.relations': '侧栏 · 关系',
  'ui:guide.tab.details': '侧栏 · 细节',
  'ui:guide.mode.stream': '笔记 · 列表',
  'ui:guide.mode.canvas': '笔记 · 白板',
  'ui:guide.mode.classic': '笔记 · 论点框架',
  'ui:export.reading.markdown': '导出 · 阅读记录 Markdown',
  'ui:export.reading.json': '导出 · 阅读记录 JSON',
  'ui:export.canvas.obsidian_zip': '导出 · Obsidian 资源包',
  'ui:export.canvas.docx': '导出 · Word 图文报告',
  'ui:export.canvas.html': '导出 · 离线 HTML 画布',
  'ui:export.canvas.json': '导出 · Obsidian (.canvas)',
  'ui:export.canvas.markdown_outline': '导出 · 白板 Markdown 大纲',
  'ui:export.guide.summary': '导出 · 阅读指南摘要',
  'ui:export.guide.json': '导出 · 阅读指南 JSON',
  'ui:agent.open': '打开寻之',
  'ui:analytics.open': '打开馆藏中心',
};

const TIERS: { id: FeatureUse['tier']; label: string; hint: string }[] = [
  { id: 'high', label: '高频', hint: '一半以上的活跃日都在用' },
  { id: 'regular', label: '常用', hint: '五分之一以上的活跃日在用' },
  { id: 'occasional', label: '偶尔', hint: '少数几天用过' },
];

const label = (feature: string) =>
  FEATURE_LABELS[feature] ??
  (feature.startsWith('ui:') ? `界面 · ${feature.slice(3)}` : feature.replace(/^api:/, ''));

function parseDownloadFilename(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const match = header.match(/filename="?([^";]+)"?/i);
  return match?.[1]?.trim() || fallback;
}

export function UsageHabitsPane() {
  const [days, setDays] = useState<'7' | '30' | '90'>('30');
  const [data, setData] = useState<UsageSummary | null>(null);
  const [error, setError] = useState('');
  const [includeShape, setIncludeShape] = useState(true);
  const [exportBusy, setExportBusy] = useState<null | 'json' | 'markdown'>(null);
  const [exportNotice, setExportNotice] = useState('');
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewText, setPreviewText] = useState('');
  const [previewLoading, setPreviewLoading] = useState(false);
  const [copiedPreview, setCopiedPreview] = useState(false);

  const latest = useRef(0);
  const load = useCallback(() => {
    const request = ++latest.current;
    setError('');
    api<UsageSummary>(`/usage/summary?days=${days}&tz_offset=${new Date().getTimezoneOffset()}`)
      .then((summary) => {
        if (request === latest.current) setData(summary); // an older range must not win
      })
      .catch((failure: Error) => setError(failure.message));
  }, [days]);

  useEffect(() => {
    // Send queued events first and give them a moment to land before reading the summary.
    flushUsage();
    const timer = window.setTimeout(load, 300);
    return () => window.clearTimeout(timer);
  }, [load]);

  const buildExportUrl = useCallback(
    (format: 'json' | 'markdown') => {
      const params = new URLSearchParams({
        days,
        tz_offset: String(new Date().getTimezoneOffset()),
        format,
        runtime: detectClientRuntime(),
        include_library_shape: includeShape ? 'true' : 'false',
      });
      return `/api/usage/export?${params.toString()}`;
    },
    [days, includeShape],
  );

  const loadPreview = useCallback(async () => {
    setPreviewLoading(true);
    try {
      const resp = await fetch(buildExportUrl('markdown'));
      if (!resp.ok) throw new Error(`预览加载失败 (${resp.status})`);
      setPreviewText(await resp.text());
    } catch (failure) {
      setPreviewText(`无法加载预览：${(failure as Error).message}`);
    } finally {
      setPreviewLoading(false);
    }
  }, [buildExportUrl]);

  useEffect(() => {
    if (!previewOpen) return;
    void loadPreview();
  }, [previewOpen, loadPreview, data]);

  async function downloadUsageReport(format: 'json' | 'markdown') {
    setExportBusy(format);
    setError('');
    setExportNotice('');
    try {
      flushUsage();
      await new Promise((resolve) => window.setTimeout(resolve, 180));
      const resp = await fetch(buildExportUrl(format));
      if (!resp.ok) throw new Error(`导出失败 (${resp.status})`);
      const blob = await resp.blob();
      const ext = format === 'json' ? 'json' : 'md';
      const filename = parseDownloadFilename(
        resp.headers.get('content-disposition'),
        `xuntu-usage-report.${ext}`,
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setExportNotice(`已导出脱敏使用报告：${filename}`);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setExportBusy(null);
    }
  }

  async function copyPreviewMarkdown() {
    if (!previewText) return;
    const copied = await copyTextToClipboard(previewText);
    if (copied) {
      setCopiedPreview(true);
      window.setTimeout(() => setCopiedPreview(false), 1800);
    } else {
      setError('剪贴板不可用，请直接点击「导出可读摘要 (.md)」。');
    }
  }

  const [clearArmed, setClearArmed] = useState(false);

  function run(action: () => Promise<unknown>) {
    action()
      .then(load)
      .catch((failure: Error) => setError(failure.message));
  }

  const maxCount = Math.max(1, ...(data?.features.map((f) => f.count) ?? []));
  const maxHour = Math.max(1, ...(data?.by_hour ?? []));
  const used = new Set(data?.features.map((f) => f.feature));
  const unused = Object.keys(FEATURE_LABELS).filter((key) => !used.has(key));
  const totalRecorded = (data?.total ?? 0) + (data?.error_total ?? 0);

  return (
    <div className="analytics-pane usage-habits" role="tabpanel">
      <section className="analytics-section">
        <div className="analytics-section-head">
          <h3>记录级别与导出</h3>
          <small className="muted">
            只保存在本机，绝不静默上传；不含文档标题、原文、路径或密钥
          </small>
        </div>
        <div className="usage-habits-controls">
          {/* Until the real level is known, show no choice rather than a guessed one. */}
          {data ? (
            <SegmentedTabs
              items={[
                { id: 'off', label: '关闭' },
                { id: 'counts', label: '计数', title: '每个功能每小时的使用次数' },
                { id: 'timeline', label: '时间线', title: '另记每次操作的时间，保留 30 天' },
              ]}
              value={data.level}
              onChange={(level) =>
                run(() => api('/usage/level', { method: 'PUT', body: JSON.stringify({ level }) }))
              }
              variant="segmented"
              roleType="group"
              aria-label="使用统计记录级别"
            />
          ) : (
            <small className="muted">读取中…</small>
          )}
          <SegmentedTabs
            items={[
              { id: '7', label: '近 7 天' },
              { id: '30', label: '近 30 天' },
              { id: '90', label: '近 90 天' },
            ]}
            value={days}
            onChange={setDays}
            variant="segmented"
            roleType="group"
            aria-label="统计时间范围"
          />
          <button
            type="button"
            className={`button small${clearArmed ? ' is-danger-arm' : ''}`}
            disabled={!data || totalRecorded === 0}
            onBlur={() => setClearArmed(false)}
            onClick={() => {
              if (!clearArmed) return setClearArmed(true);
              setClearArmed(false);
              run(() => api('/usage', { method: 'DELETE' }));
            }}
          >
            {clearArmed ? '再次点击确认清空' : '清空统计'}
          </button>
        </div>
        <p className="muted usage-habits-hint">
          关闭：停止记录，已有统计保留。需要向开发者反馈完整操作链路时，可切到「时间线」使用后再导出。
        </p>

        <div className="usage-export-bar">
          <button
            type="button"
            className="button small primary"
            disabled={!data || exportBusy !== null}
            onClick={() => void downloadUsageReport('json')}
          >
            {exportBusy === 'json' ? '导出中…' : '导出反馈包 (.json)'}
          </button>
          <button
            type="button"
            className="button small"
            disabled={!data || exportBusy !== null}
            onClick={() => void downloadUsageReport('markdown')}
          >
            {exportBusy === 'markdown' ? '导出中…' : '导出可读摘要 (.md)'}
          </button>
          <label className="usage-export-option">
            <input
              type="checkbox"
              checked={includeShape}
              onChange={(event) => setIncludeShape(event.target.checked)}
            />
            <span>包含匿名馆藏规模（仅数量，无标题）</span>
          </label>
        </div>

        {exportNotice && (
          <p className="muted usage-habits-hint" role="status">
            {exportNotice}
          </p>
        )}

        <details
          className="usage-export-disclosure"
          onToggle={(event) => setPreviewOpen(event.currentTarget.open)}
        >
          <summary>导出前预览脱敏内容</summary>
          <div className="usage-export-preview-wrap">
            <div className="usage-export-preview-actions">
              <small className="muted">以下即为将要导出的可读摘要，确认无敏感信息后再发送。</small>
              <button
                type="button"
                className="button small"
                disabled={previewLoading || !previewText}
                onClick={() => void copyPreviewMarkdown()}
              >
                {copiedPreview ? '已复制' : '复制摘要'}
              </button>
            </div>
            <pre className="usage-export-preview">
              {previewLoading ? '正在生成预览…' : previewText || '暂无内容'}
            </pre>
          </div>
        </details>
      </section>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {data && data.level !== 'off' && totalRecorded === 0 && (
        <p className="muted">这段时间还没有记录到操作。</p>
      )}

      {data && data.total > 0 && (
        <>
          <section className="analytics-section">
            <div className="analytics-section-head">
              <h3>功能使用频率</h3>
              <small className="muted">
                {data.active_days} 个活跃日 · 共 {data.total} 次操作
                {data.error_total > 0 ? ` · ${data.error_total} 次异常` : ''}
              </small>
            </div>
            {TIERS.map((tier) => {
              const items = data.features.filter((f) => f.tier === tier.id);
              if (items.length === 0) return null;
              return (
                <div key={tier.id} className="usage-tier">
                  <h4>
                    {tier.label} <small className="muted">{tier.hint}</small>
                  </h4>
                  <div className="analytics-funnel">
                    {items.map((f) => (
                      <div key={f.feature} className="analytics-funnel-row">
                        <div className="analytics-funnel-label">
                          <span title={f.feature}>{label(f.feature)}</span>
                          <strong>
                            {f.count} 次 · {f.days} 天
                          </strong>
                        </div>
                        <div className="analytics-bar-track">
                          <div
                            className="analytics-bar-fill"
                            style={{ width: `${Math.round((f.count / maxCount) * 100)}%` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
            {unused.length > 0 && (
              <details className="usage-tier">
                <summary>未使用（{unused.length}）</summary>
                <p className="muted">{unused.map((key) => FEATURE_LABELS[key]).join('、')}</p>
              </details>
            )}
          </section>

          <section className="analytics-section">
            <div className="analytics-section-head">
              <h3>活跃时段</h3>
              <small className="muted">按本地时间每小时的操作次数</small>
            </div>
            <div className="analytics-year-chart usage-hour-chart" role="list">
              {data.by_hour.map((count, hour) => (
                <div
                  key={hour}
                  role="listitem"
                  className="analytics-year-col"
                  title={`${hour}:00–${hour + 1}:00：${count} 次`}
                >
                  <span className="analytics-year-count">{count || ''}</span>
                  <span className="analytics-year-bar-wrap">
                    <span
                      className="analytics-year-bar"
                      style={{ height: `${Math.round((count / maxHour) * 100)}%` }}
                    />
                  </span>
                  <small>{hour}</small>
                </div>
              ))}
            </div>
          </section>

          {data.level === 'timeline' && (
            <section className="analytics-section">
              <div className="analytics-section-head">
                <h3>常见操作顺序</h3>
                <small className="muted">相隔 10 分钟以内的前后两步</small>
              </div>
              {data.steps.length === 0 ? (
                <p className="muted">记录的操作还不够多。</p>
              ) : (
                <ol className="usage-steps">
                  {data.steps.map((step) => (
                    <li key={`${step.from}>${step.to}`}>
                      {label(step.from)} → {label(step.to)}
                      <strong>{step.count} 次</strong>
                    </li>
                  ))}
                </ol>
              )}
            </section>
          )}
        </>
      )}

      {data && data.errors.length > 0 && (
        <section className="analytics-section">
          <div className="analytics-section-head">
            <h3>异常与失败分布</h3>
            <small className="muted">
              仅记接口名与 HTTP 状态码，共 {data.error_total} 次（不记报错原文）
            </small>
          </div>
          <ol className="usage-steps">
            {data.errors.map((err) => (
              <li key={`${err.feature}:${err.status_code}`}>
                <span title={err.feature}>{label(err.feature)}</span>
                <span className="usage-error-code">HTTP {err.status_code}</span>
                <strong>
                  {err.count} 次 · {err.days} 天
                </strong>
              </li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}
