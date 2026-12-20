import { useState } from 'react';
import { NoticeBanner, RichMarkdownView, SectionBlock, SurfaceCard } from '../ui';
import {
  SITE_URL,
  desktopUpdates,
  hasUnsavedWork,
  useDesktopUpdate,
  type UpdateState,
} from './desktop-updates';

function statusText({ phase, version, percent, mode }: UpdateState): string {
  switch (phase) {
    case 'checking':
      return '正在检查…';
    case 'latest':
      return '已是最新版本。';
    case 'available':
      return mode === 'manual'
        ? `${version} 已发布。当前是便携版或 macOS 版，请到官网下载后替换。`
        : `${version} 已发布，可以在这里下载并安装。`;
    case 'downloading':
      return `正在下载 ${version}：${percent}%，可以继续使用。`;
    case 'ready':
      return `${version} 已下载。安装时会关闭寻途再自动打开，文献、标注与设置都不动。`;
    case 'installing':
      return '正在安装，寻途马上会重新打开…';
    default:
      return '每天自动检查一次，只读取版本信息，不发送任何本机数据。';
  }
}

/** Renders nothing outside the desktop shell. */
export function UpdatePanel() {
  const state = useDesktopUpdate();
  const [unsaved, setUnsaved] = useState(false);
  const updates = desktopUpdates();
  if (!state || !updates || state.mode === 'off') return null;
  const { phase, mode } = state;
  // What changed is what decides whether to update, so it is open until the install starts.
  const notes = ['available', 'downloading', 'ready'].includes(phase)
    ? state.releaseNotes?.trim()
    : null;

  return (
    <SectionBlock
      className="app-update"
      title="软件更新"
      action={
        phase === 'available' && mode === 'manual' ? (
          <a
            className="button small"
            href={`${SITE_URL}/#download`}
            target="_blank"
            rel="noreferrer"
          >
            去官网下载
          </a>
        ) : phase === 'available' ? (
          <button type="button" className="button small" onClick={() => void updates.download()}>
            下载更新
          </button>
        ) : phase === 'ready' ? (
          <button
            type="button"
            className="button small primary"
            onClick={() => {
              const blocked = hasUnsavedWork();
              setUnsaved(blocked);
              if (!blocked) void updates.install();
            }}
          >
            重启并安装
          </button>
        ) : phase === 'downloading' || phase === 'installing' ? undefined : (
          <button
            type="button"
            className="button small"
            disabled={phase === 'checking'}
            onClick={() => void updates.check()}
          >
            检查更新
          </button>
        )
      }
    >
      <SurfaceCard tone="subtle" padding="sm">
        <p className="app-help" style={{ margin: 0 }} aria-live="polite">
          {statusText(state)}
        </p>
        {phase === 'downloading' && (
          <progress
            className="app-update-progress"
            max={100}
            value={state.percent}
            aria-label="下载进度"
          />
        )}
        {notes && (
          <div className="app-update-notes">
            <h5>更新说明</h5>
            <RichMarkdownView className="app-update-notes-body" content={notes} />
          </div>
        )}
      </SurfaceCard>
      {unsaved && phase === 'ready' && (
        <NoticeBanner tone="warn">
          当前文档还有没保存的内容。先关掉设置把它保存好，再回来安装。
        </NoticeBanner>
      )}
      {state.error && (
        <NoticeBanner tone="danger">
          {state.error === 'check'
            ? '没有连上更新服务器，请稍后再试。'
            : '下载没有完成，当前版本不受影响，可以重试。'}
        </NoticeBanner>
      )}
    </SectionBlock>
  );
}
