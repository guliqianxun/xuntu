import { useId, useRef, type CSSProperties } from 'react';
import { syncInboxPopoverPosition } from '../library/popover-position';
import type { GuideContents } from './reading-guide';
import '../ui/popover.css';

export type ArrangeView = 'canvas' | 'classic';

/** The two other ways to arrange a document's notes, each with when to use it and what it holds. */
export function ArrangeMenu({
  current,
  contents,
  onSelect,
}: {
  /** The view on screen, or nothing while that is the notes themselves. */
  current?: ArrangeView;
  contents: GuideContents;
  onSelect: (view: ArrangeView) => void;
}) {
  const id = useId();
  const menu = useRef<HTMLDivElement>(null);
  const anchor = `--arrange-${id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const views = [
    {
      view: 'canvas' as const,
      name: '白板',
      when: '想看清几条笔记、图表之间的关系时，把它们摊开、连线。',
      holds: contents.board > 0 ? `已有 ${contents.board} 张卡片` : '',
    },
    {
      view: 'classic' as const,
      name: '论点框架',
      when: '要判断作者的结论站不站得住时，按论点整理依据、前提和边界。',
      holds:
        contents.claims > 0
          ? `已有 ${contents.claims} 个论点`
          : contents.framework
            ? '已有内容'
            : '',
    },
  ];
  return (
    <>
      <button
        type="button"
        className="reading-arrange-trigger"
        popoverTarget={id}
        style={{ anchorName: anchor } as CSSProperties}
        onClick={(event) => syncInboxPopoverPosition(menu.current, event.currentTarget, 300, 170)}
      >
        换种方式整理
        {!current && views.some((item) => item.holds) && (
          <span className="reading-primary-pill">有内容</span>
        )}
        <span aria-hidden="true">▾</span>
      </button>
      <div
        id={id}
        ref={menu}
        popover="auto"
        className="anchored-popover reading-arrange-menu"
        style={{ '--target-anchor': anchor } as CSSProperties}
      >
        {views.map((item) => (
          <button
            key={item.view}
            type="button"
            className="popover-menu-item"
            aria-current={item.view === current ? 'true' : undefined}
            onClick={() => {
              menu.current?.hidePopover?.();
              if (item.view !== current) onSelect(item.view);
            }}
          >
            <strong>
              {item.name}
              {item.holds && <span className="reading-primary-pill">{item.holds}</span>}
            </strong>
            <small>{item.when}</small>
          </button>
        ))}
      </div>
    </>
  );
}
