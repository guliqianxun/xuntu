import { useMemo, useRef, useState, type CSSProperties } from 'react';
import { TrialTag } from '../app/TrialTag';
import { createSpace, openTopicCanvas, type TopicSpaceSummary } from '../app/topic-spaces';
import '../ui/popover.css';
import { changedCount } from './topic-canvas';
import { CanvasTitleField } from './TopicFields';
import { syncPopover } from './TopicParts';
import type { OpenTopicSpace, SaveState } from './useTopicSpace';

const SAVE_LABELS: Record<SaveState, string> = {
  reading: '正在读取…',
  gone: '专题画布不存在',
  saved: '已保存',
  pending: '有改动，稍后保存',
  saving: '正在保存…',
  offline: '还没存下：连不上服务，正在重试。先别关这个页面',
  refused: '未保存',
};

/** The canvas's name, how it is saved, the other canvases, the tools; and under them what to know. */
export function TopicCanvasHead({
  spaceId,
  topic,
  collectionName,
  siblings,
  readOnly,
  fullscreen,
  onFullscreen,
  onAddPapers,
  onAddNote,
  onAddFrame,
  onBack,
  onShowAllCanvases,
}: {
  spaceId: string;
  topic: OpenTopicSpace;
  collectionName: string;
  /** Every canvas of the category, this one too. */
  siblings: TopicSpaceSummary[];
  readOnly: boolean;
  fullscreen: boolean;
  onFullscreen: (on: boolean) => void;
  onAddPapers: () => void;
  onAddNote: () => void;
  onAddFrame: () => void;
  onBack: () => void;
  onShowAllCanvases: () => void;
}) {
  const { collectionId, content } = topic;
  const switcherRef = useRef<HTMLDivElement>(null);
  const [makingAnother, setMakingAnother] = useState(false);
  const [switchError, setSwitchError] = useState('');
  const changed = useMemo(() => changedCount(content?.items ?? []), [content?.items]);

  /** 「新建一块…」: another canvas in the same category (or in none), opened. */
  async function makeAnother() {
    switcherRef.current?.hidePopover();
    setMakingAnother(true);
    setSwitchError('');
    const name = collectionName || '新画布';
    const taken = new Set([content?.title, ...siblings.map((s) => s.title)]);
    let title = name;
    for (let n = 2; taken.has(title); n += 1) title = `${name.slice(0, 190)} ${n}`;
    try {
      openTopicCanvas((await createSpace(title, collectionId)).id);
    } catch (failure) {
      setSwitchError((failure as Error).message);
    } finally {
      setMakingAnother(false);
    }
  }

  return (
    <>
      <header className="topic-canvas-head">
        <button type="button" className="back-button" aria-label="返回文献库" onClick={onBack}>
          <span aria-hidden="true">←</span>
          <span className="back-button-label">文献库</span>
        </button>
        <div className="topic-canvas-title">
          <div className="topic-canvas-name">
            {content && !readOnly ? (
              <CanvasTitleField
                value={content.title}
                onCommit={(title) => topic.change((c) => ({ ...c, title }))}
              />
            ) : (
              <h1>{content?.title ?? ''}</h1>
            )}
            <TrialTag />
          </div>
          <small>
            {collectionName && `分类「${collectionName}」 · `}
            {content && (
              <>
                {`${content.items.length} 张卡`}
                {' · '}
                {changed > 0 && (
                  <>
                    <span className="topic-canvas-changed">{`${changed} 张原处有变`}</span>
                    {' · '}
                  </>
                )}
              </>
            )}
            <span
              className={`topic-canvas-save is-${topic.saveState}`}
              role="status"
              aria-live="polite"
            >
              {SAVE_LABELS[topic.saveState]}
              {topic.saveError && `：${topic.saveError}`}
            </span>
          </small>
        </div>
        <div className="topic-canvas-tools" role="toolbar" aria-label="画布工具">
          <button
            type="button"
            className="object-canvas-btn"
            popoverTarget="topic-canvas-switcher"
            style={{ anchorName: '--topic-canvas-switcher' } as CSSProperties}
            onClick={(event) =>
              syncPopover(switcherRef.current, event.currentTarget, 240, 116 + siblings.length * 36)
            }
          >
            画布 ▾
          </button>
          <div
            id="topic-canvas-switcher"
            ref={switcherRef}
            popover="auto"
            className="anchored-popover"
            role="menu"
            aria-label="换一块画布"
            style={{ '--target-anchor': '--topic-canvas-switcher' } as CSSProperties}
          >
            {siblings
              .filter((s) => s.id !== spaceId)
              .map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className="popover-menu-item"
                  role="menuitem"
                  onClick={() => {
                    switcherRef.current?.hidePopover();
                    openTopicCanvas(s.id);
                  }}
                >
                  <span>{s.title}</span>
                  <small>{`${s.item_count} 张卡`}</small>
                </button>
              ))}
            {siblings.length > 1 && <hr className="popover-divider" />}
            {!readOnly && (
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                disabled={!content || makingAnother}
                onClick={() => void makeAnother()}
              >
                <span>新建一块…</span>
              </button>
            )}
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              onClick={() => {
                switcherRef.current?.hidePopover();
                onShowAllCanvases();
              }}
            >
              <span>全部画布…</span>
            </button>
          </div>
          {!readOnly && (
            <>
              {collectionId && (
                <button
                  type="button"
                  className="object-canvas-btn"
                  disabled={!content}
                  title="把这个分类里还没上画布的文献放上来"
                  onClick={onAddPapers}
                >
                  + 文献
                </button>
              )}
              <button
                type="button"
                className="object-canvas-btn"
                disabled={!content}
                onClick={onAddNote}
              >
                + 便签
              </button>
              <button
                type="button"
                className="object-canvas-btn"
                disabled={!content}
                onClick={onAddFrame}
              >
                + 框
              </button>
              <button
                type="button"
                className="object-canvas-btn"
                aria-label="撤销"
                title="撤销（Ctrl / ⌘ + Z）"
                disabled={!topic.canUndo}
                onClick={topic.undo}
              >
                ↶
              </button>
              <button
                type="button"
                className="object-canvas-btn"
                aria-label="重做"
                title="重做（Ctrl / ⌘ + Shift + Z）"
                disabled={!topic.canRedo}
                onClick={topic.redo}
              >
                ↷
              </button>
            </>
          )}
          <button
            type="button"
            className="object-canvas-btn"
            aria-pressed={fullscreen}
            onClick={() => onFullscreen(!fullscreen)}
          >
            {fullscreen ? '退出全屏' : '全屏'}
          </button>
        </div>
      </header>

      {topic.notice && (
        <div className="topic-canvas-notice" role="status">
          <span>{topic.notice}</span>
          <button type="button" className="text-button" onClick={topic.dismissNotice}>
            知道了
          </button>
        </div>
      )}

      {switchError && (
        <p className="error" role="alert">
          {switchError}
        </p>
      )}
    </>
  );
}
