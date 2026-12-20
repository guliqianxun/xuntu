import type { WebImportJob } from './WebImportDialog';

/** Background fetches and imports, four at a time; the rest are counted. */
export function WebJobsBanner({
  visibleWebJobs,
  fadingJobs,
  cancellingJobIds,
  onCancelWebJob,
  onAcknowledgeWebJob,
  onOpen,
  onOpenTaskCenter,
}: {
  visibleWebJobs: WebImportJob[];
  fadingJobs: Set<string>;
  cancellingJobIds: Set<string>;
  onCancelWebJob?: (jobId: string) => void;
  onAcknowledgeWebJob?: (jobId: string) => void;
  onOpen: (id: string) => void;
  onOpenTaskCenter?: () => void;
}) {
  return (
    <>
      {visibleWebJobs.length > 0 && (
        <section className="web-jobs-banner" aria-label="后台抓取与导入任务">
          {visibleWebJobs.slice(0, 4).map((job) => {
            const active = ['queued', 'fetching', 'archiving_images', 'saving'].includes(
              job.status,
            );
            const fading = fadingJobs.has(job.job_id);
            const badgeLabel =
              job.job_kind === 'doi_import'
                ? 'DOI'
                : job.job_kind === 'pdf_url' || job.job_kind === 'arxiv_pdf_companion'
                  ? 'PDF'
                  : 'WEB';
            return (
              <div
                key={job.job_id}
                className={`web-job-row is-${job.status}${fading ? ' is-fading' : ''}`}
                role="status"
              >
                <span className={`paper-icon is-mini${badgeLabel === 'WEB' ? ' is-web' : ''}`}>
                  {badgeLabel}
                </span>
                <div className="web-job-info">
                  <strong>{job.title || job.url}</strong>
                  <small>
                    {job.error || job.progress}
                    {!active ? ' · 稍后自动收起至馆藏中心' : ''}
                  </small>
                </div>
                <div className="web-job-actions">
                  {job.status === 'completed' && job.paper && job.paper.readable !== false && (
                    <button
                      type="button"
                      className="button small primary"
                      onClick={() => {
                        onAcknowledgeWebJob?.(job.job_id);
                        onOpen(job.paper!.id);
                      }}
                    >
                      打开阅读
                    </button>
                  )}
                  {active && (
                    <button
                      type="button"
                      className="button small"
                      disabled={cancellingJobIds.has(job.job_id)}
                      onClick={() => onCancelWebJob?.(job.job_id)}
                    >
                      {cancellingJobIds.has(job.job_id) ? '取消中…' : '取消'}
                    </button>
                  )}
                  {!active && (
                    <button
                      type="button"
                      className="button small"
                      aria-label="收起到馆藏中心"
                      title="收起提示（可在馆藏中心 → 后台任务查看或清理）"
                      onClick={() => onAcknowledgeWebJob?.(job.job_id)}
                    >
                      ×
                    </button>
                  )}
                </div>
              </div>
            );
          })}
          {visibleWebJobs.length > 4 && (
            <div className="web-job-row web-job-overflow" role="status">
              <span className="muted">
                还有 {visibleWebJobs.length - 4} 个批量抓取任务在队列中运行
              </span>
              {onOpenTaskCenter && (
                <button type="button" className="button small" onClick={onOpenTaskCenter}>
                  查看全部任务 →
                </button>
              )}
            </div>
          )}
        </section>
      )}
    </>
  );
}
