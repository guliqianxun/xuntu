import { useEffect, useState } from 'react';
import { api } from '../app/api';
import { LibraryDialog } from './LibraryDialog';
import type { LibraryPaper, ParseProgress } from './library-state';

const stateLabels: Record<string, string> = {
  queued: '等待解析',
  uploading: '正在提交',
  parsing: '解析中',
  ready: '解析状态',
  error: '解析失败',
  cancelled: '已取消',
};

const providerLabels: Record<string, string> = {
  metrail: '历史标准快照',
  local_vlm: 'VLM 视觉解析（本机 / 云端 API）',
  cloud_parse: '云端哈希核验解析',
  cloud_hybrid: '云端判重 + VLM',
  cloud_only: '云端解析',
};

const CANONICAL_PROVIDERS = new Set(['metrail', 'local_vlm', 'cloud_parse']);

type ParserSettingsSummary = {
  parser_mode: 'local_vlm' | 'cloud_hybrid' | 'cloud_only';
  vlm_provider?: 'openai_compatible' | 'google' | 'deepseek' | 'xuntu_cloud';
  vlm_url: string;
  vlm_model: string;
  cloud_parse_url?: string;
  cloud_upload_on_miss?: boolean;
};

function formatProgress(progress: ParseProgress | null | undefined): string {
  if (!progress) return '';
  const parts: string[] = [];
  if (progress.phase) {
    const phaseMap: Record<string, string> = {
      cloud_lookup: '云端 SHA-256 缓存核对',
      vlm_parse: 'VLM 分块识别',
      vlm_retry: 'VLM 限流自动重试',
      vlm_cooldown: 'VLM 断点冷却续跑',
      parse: '提取文档',
      layout: '版面与表格识别',
      export: '导出标准结构',
    };
    parts.push(phaseMap[progress.phase] || progress.phase);
  }
  if (
    typeof progress.chunk === 'number' &&
    typeof progress.total_chunks === 'number' &&
    progress.total_chunks > 1
  ) {
    parts.push(`第 ${progress.chunk}/${progress.total_chunks} 块`);
  }
  if (
    typeof progress.done === 'number' &&
    typeof progress.total === 'number' &&
    progress.total > 0
  ) {
    parts.push(`${progress.done} / ${progress.total} 页`);
  }
  if (typeof progress.queue_position === 'number' && progress.queue_position > 0) {
    parts.push(`排队第 ${progress.queue_position} 位`);
  }
  if (typeof progress.elapsed_s === 'number' && progress.elapsed_s > 0) {
    parts.push(`已耗时 ${progress.elapsed_s}s`);
  }
  return parts.join(' · ');
}

export function PaperParsing({ paper, onChanged }: { paper: LibraryPaper; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [cfg, setCfg] = useState<ParserSettingsSummary | null>(null);
  const [serverCloud, setServerCloud] = useState(''); // the address the server's environment gives
  const active = ['queued', 'uploading', 'parsing'].includes(paper.state);
  const progress = paper.parse_progress;
  const progressText = formatProgress(progress);
  const progressPct =
    progress &&
    typeof progress.done === 'number' &&
    typeof progress.total === 'number' &&
    progress.total > 0
      ? Math.min(100, Math.round((progress.done / progress.total) * 100))
      : null;

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setError('');
    api<{ values: ParserSettingsSummary; default_origins?: { xuntu_cloud?: string } }>(
      '/settings',
      { signal: controller.signal },
    )
      .then((value) => {
        if (controller.signal.aborted) return;
        setCfg(value.values);
        setServerCloud(value.default_origins?.xuntu_cloud ?? '');
      })
      .catch((failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message);
      });
    return () => controller.abort();
  }, [open, paper.id, paper.state, paper.parser_provider]);

  const configuredMode = cfg?.parser_mode || 'local_vlm';
  const configuredVlmProvider = cfg?.vlm_provider || 'openai_compatible';
  const gateway = cfg?.vlm_url || serverCloud;
  const configuredVlmTarget =
    configuredVlmProvider === 'xuntu_cloud'
      ? gateway && `${gateway} (${cfg?.vlm_model || 'auto'})`
      : cfg?.vlm_model && (configuredVlmProvider !== 'openai_compatible' || cfg?.vlm_url)
        ? `${cfg.vlm_url || `pydantic-ai:${configuredVlmProvider}`} (${cfg.vlm_model})`
        : '';
  const configuredCloudTarget = cfg?.cloud_parse_url?.trim() || serverCloud;
  const configuredTarget =
    configuredMode === 'cloud_only'
      ? configuredCloudTarget
      : configuredMode === 'cloud_hybrid' && configuredCloudTarget
        ? configuredVlmTarget
          ? `${configuredCloudTarget}（未命中回退 ${configuredVlmTarget}）`
          : configuredCloudTarget
        : configuredVlmTarget;
  const hasCanonicalResult =
    paper.state === 'ready' &&
    Boolean(paper.parser_provider && CANONICAL_PROVIDERS.has(paper.parser_provider));

  async function submitParse(force = false) {
    setBusy(true);
    setError('');
    try {
      const payload: Record<string, boolean> = {
        retry: paper.state === 'error' && !force,
      };
      if (force) payload.force = true;
      await api(`/papers/${paper.id}/parse`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function cancelParse() {
    setBusy(true);
    setError('');
    try {
      await api(`/papers/${paper.id}/parse/cancel`, { method: 'POST' });
      onChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const buttonLabel =
    active &&
    progress &&
    typeof progress.done === 'number' &&
    typeof progress.total === 'number' &&
    progress.total > 0
      ? `解析中 ${progress.done}/${progress.total}`
      : stateLabels[paper.state] || '解析文档';

  return (
    <>
      <button
        type="button"
        className="button small paper-parse"
        aria-label={`${paper.state === 'ready' ? '解析状态' : '解析文档'}：${paper.title}`}
        onClick={() => setOpen(true)}
      >
        {buttonLabel}
      </button>
      {open && (
        <LibraryDialog
          title="文档解析"
          className="paper-parse-dialog"
          busy={busy}
          onClose={() => setOpen(false)}
        >
          <p className="organize-paper-title">{paper.title}</p>
          <p className="muted">
            {paper.page_count} 页 ·{' '}
            {paper.state === 'ready' ? '解析完成' : stateLabels[paper.state] || '尚未解析'}
          </p>
          {paper.state !== 'ready' && (
            <p className="parse-service">
              当前模式：{providerLabels[configuredMode] || configuredMode}
              <br />
              目标服务：
              {(active && paper.parse_service_url
                ? paper.parse_service_url
                : cfg === null && !error
                  ? '正在读取解析配置…'
                  : configuredTarget) || '尚未配置，请先打开顶部设置'}
            </p>
          )}
          {active && (
            <div className="parse-progress-box" role="status">
              <div className="parse-progress-meta">
                <span>
                  {progressText ||
                    '任务已保存，页面会自动更新状态。修改服务设置不会改变此任务的目标服务。'}
                </span>
                {progressPct !== null && <span>{progressPct}%</span>}
              </div>
              <div className="parse-progress-track">
                <div
                  className={`parse-progress-fill${progressPct === null ? ' is-indeterminate' : ''}`}
                  style={progressPct !== null ? { width: `${progressPct}%` } : undefined}
                />
              </div>
              {progress?.detail && <p className="app-help">{progress.detail}</p>}
            </div>
          )}
          {paper.error && (
            <p className="error" role="alert">
              {paper.error}
            </p>
          )}
          {paper.state === 'ready' && !hasCanonicalResult && (
            <p>此文档已有 {paper.parser_provider || '其他来源'} 解析结果，原结果保持不变。</p>
          )}
          {hasCanonicalResult && (
            <>
              <p className="parse-service">
                解析模式：
                {(paper.parser_provider && providerLabels[paper.parser_provider]) ||
                  paper.parser_provider}
                {paper.parse_provenance?.backend ? `（${paper.parse_provenance.backend}）` : ''}
                <br />
                解析服务：
                {paper.parse_service_url || paper.parse_provenance?.service_url || '未记录'}
                <br />
                产出统计：{paper.block_count ?? 0} 个文档块
                {typeof paper.source_count === 'number'
                  ? ` · ${paper.source_count} 个来源单元`
                  : ''}
              </p>
              <div className="parse-downloads" aria-label="解析文件">
                <a href={`/api/papers/${paper.id}/parse-result?format=markdown`}>
                  下载解析 Markdown
                </a>
                <a href={`/api/papers/${paper.id}/parse-result?format=jsonl`}>下载文档块 JSONL</a>
                <a href={`/api/papers/${paper.id}/parse-result?format=structure`}>
                  下载来源结构 JSON
                </a>
              </div>
              {configuredTarget && (
                <p className="parse-service">
                  当前设置目标：{providerLabels[configuredMode]} · {configuredTarget}
                </p>
              )}
            </>
          )}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <footer>
            <button type="button" className="button" disabled={busy} onClick={() => setOpen(false)}>
              关闭
            </button>
            {active && (
              <button
                type="button"
                className="button"
                disabled={busy}
                onClick={() => void cancelParse()}
              >
                {busy ? '取消中…' : '取消解析'}
              </button>
            )}
            {!active && paper.state === 'ready' && configuredTarget && (
              <button
                type="button"
                className="button"
                disabled={busy}
                onClick={() => void submitParse(true)}
              >
                {busy ? '提交中…' : '用当前配置重新解析'}
              </button>
            )}
            {!active &&
              paper.state === 'error' &&
              configuredTarget &&
              (paper.parser_provider !== configuredMode ||
                paper.parse_service_url !==
                  (configuredMode === 'local_vlm' || !configuredCloudTarget
                    ? cfg?.vlm_url
                    : configuredCloudTarget)) && (
                <button
                  type="button"
                  className="button"
                  disabled={busy}
                  onClick={() => void submitParse(true)}
                >
                  用当前配置全新解析
                </button>
              )}
            {!active && paper.state !== 'ready' && (
              <button
                type="button"
                className="button primary"
                disabled={busy || !configuredTarget}
                onClick={() => void submitParse(false)}
              >
                {busy
                  ? '提交中…'
                  : paper.state === 'error'
                    ? '重试解析'
                    : configuredMode === 'local_vlm' ||
                        (configuredMode === 'cloud_hybrid' && !configuredCloudTarget)
                      ? '启动 VLM 视觉解析'
                      : '启动云端判重解析'}
              </button>
            )}
          </footer>
        </LibraryDialog>
      )}
    </>
  );
}
