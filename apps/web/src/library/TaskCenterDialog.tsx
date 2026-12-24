import { Badge, EmptyState, EntityRowCard, FormatBadge, ModalDialog, SectionBlock } from '../ui';
import type { LibraryPaper } from './library-state';
import '../ui/library-dialog.css';

export type TaskCenterWebJob = {
  job_id: string;
  url: string;
  title: string;
  status:
    'queued' | 'fetching' | 'archiving_images' | 'saving' | 'completed' | 'failed' | 'cancelled';
  progress: string;
  paper: { id: string; title: string } | null;
  error: string | null;
  finished_at?: number | null;
  created_at: number;
  updated_at: number;
};

export type TaskCenterContentProps = {
  webJobs: TaskCenterWebJob[];
  parsePapers: LibraryPaper[];
  cancellingJobIds: Set<string>;
  onCancelWebJob: (jobId: string) => void;
  onRemoveWebJob: (jobId: string) => void;
  onClearFinishedWebJobs: () => void;
  onOpenPaper: (paperId: string) => void;
  onAfterOpenPaper?: () => void;
};

export function TaskCenterContent({
  webJobs,
  parsePapers,
  cancellingJobIds,
  onCancelWebJob,
  onRemoveWebJob,
  onClearFinishedWebJobs,
  onOpenPaper,
  onAfterOpenPaper,
}: TaskCenterContentProps) {
  const finishedCount = webJobs.filter((j) =>
    ['completed', 'failed', 'cancelled'].includes(j.status),
  ).length;

  return (
    <>
      <SectionBlock
        title="网页抓取任务"
        badge={<Badge tone="neutral">{webJobs.length}</Badge>}
        action={
          finishedCount > 0 ? (
            <button type="button" className="button small" onClick={onClearFinishedWebJobs}>
              清空已完成（{finishedCount}）
            </button>
          ) : undefined
        }
      >
        {webJobs.length === 0 ? (
          <EmptyState compact title="暂无后台网页抓取记录。" />
        ) : (
          <div className="task-center-list">
            {webJobs.map((job) => {
              const active = ['queued', 'fetching', 'archiving_images', 'saving'].includes(
                job.status,
              );
              return (
                <EntityRowCard
                  key={job.job_id}
                  selectable={false}
                  warn={job.status === 'failed'}
                  badge={<FormatBadge label="WEB" kindClassName="is-web" mini />}
                  title={job.title || job.url}
                  subtitle={job.error || job.progress}
                  actions={
                    <>
                      {active && (
                        <button
                          type="button"
                          className="button small"
                          disabled={cancellingJobIds.has(job.job_id)}
                          onClick={() => onCancelWebJob(job.job_id)}
                        >
                          {cancellingJobIds.has(job.job_id) ? '取消中…' : '取消'}
                        </button>
                      )}
                      {job.status === 'completed' && job.paper && (
                        <button
                          type="button"
                          className="button small inbox-save-action"
                          onClick={() => {
                            onAfterOpenPaper?.();
                            onOpenPaper(job.paper!.id);
                          }}
                        >
                          打开
                        </button>
                      )}
                      {!active && (
                        <button
                          type="button"
                          className="button small"
                          title="从后台任务移除此条记录"
                          onClick={() => onRemoveWebJob(job.job_id)}
                        >
                          移除
                        </button>
                      )}
                    </>
                  }
                />
              );
            })}
          </div>
        )}
      </SectionBlock>

      <SectionBlock title="PDF 解析任务" badge={<Badge tone="neutral">{parsePapers.length}</Badge>}>
        {parsePapers.length === 0 ? (
          <EmptyState compact title="当前没有排队、解析中或失败的 PDF 解析任务。" />
        ) : (
          <div className="task-center-list">
            {parsePapers.map((paper) => (
              <EntityRowCard
                key={paper.id}
                selectable={false}
                warn={paper.state === 'failed'}
                badge={<FormatBadge label="PDF" mini />}
                title={paper.title}
                subtitle={
                  paper.error ||
                  paper.parse_progress?.detail ||
                  (paper.state === 'queued'
                    ? '排队等待解析…'
                    : paper.state === 'uploading'
                      ? '正在上传解析…'
                      : paper.state === 'parsing'
                        ? '后台解析中…'
                        : paper.state)
                }
                actions={
                  <button
                    type="button"
                    className="button small"
                    onClick={() => {
                      onAfterOpenPaper?.();
                      onOpenPaper(paper.id);
                    }}
                  >
                    查看
                  </button>
                }
              />
            ))}
          </div>
        )}
      </SectionBlock>
    </>
  );
}

export function TaskCenterDialog({
  webJobs,
  parsePapers,
  cancellingJobIds,
  onCancelWebJob,
  onRemoveWebJob,
  onClearFinishedWebJobs,
  onOpenPaper,
  onClose,
}: Omit<TaskCenterContentProps, 'onAfterOpenPaper'> & {
  onClose: () => void;
}) {
  return (
    <ModalDialog
      title="后台任务"
      size="md"
      onClose={onClose}
      className="library-dialog task-center-dialog"
    >
      <TaskCenterContent
        webJobs={webJobs}
        parsePapers={parsePapers}
        cancellingJobIds={cancellingJobIds}
        onCancelWebJob={onCancelWebJob}
        onRemoveWebJob={onRemoveWebJob}
        onClearFinishedWebJobs={onClearFinishedWebJobs}
        onOpenPaper={onOpenPaper}
        onAfterOpenPaper={onClose}
      />
    </ModalDialog>
  );
}
