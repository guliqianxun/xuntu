import {
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type CSSProperties,
  type Ref,
} from 'react';
import type { TopicItem } from '../app/topic-spaces';
import '../ui/popover.css';
import {
  changedParts,
  changeLines,
  isObjectCard,
  objectFace,
  putAway,
  sameChange,
} from './topic-canvas';
import { syncPopover, type Actions } from './TopicParts';

/** The one popover every card's 「原处有变」 badge opens (#56); `ref` opens it. */
export function ChangePopover({
  ref,
  items,
  readOnly,
  onOpenPaper,
  onChange,
}: {
  ref: Ref<Actions['showChange']>;
  items: TopicItem[];
  readOnly: boolean;
  onOpenPaper: Actions['openPaper'];
  onChange: Actions['change'];
}) {
  const changeRef = useRef<HTMLDivElement>(null);
  const changeTrigger = useRef<HTMLElement | null>(null);
  /** The card it is open for. */
  const [changeOf, setChangeOf] = useState<string | null>(null);
  useEffect(() => {
    const pop = changeRef.current;
    if (!pop) return;
    const onToggle = (event: Event) => {
      if ((event as ToggleEvent).newState !== 'closed') return;
      changeTrigger.current?.style.removeProperty('anchor-name');
      changeTrigger.current = null;
      setChangeOf(null);
    };
    pop.addEventListener('toggle', onToggle);
    return () => pop.removeEventListener('toggle', onToggle);
  }, []);
  useImperativeHandle(ref, () => (id, trigger) => {
    const pop = changeRef.current;
    if (!pop) return;
    // Under (or over) the card it speaks of, not over it: the card is what the reader looks at next.
    const card = trigger.closest<HTMLElement>('.topic-card') ?? trigger;
    changeTrigger.current?.style.removeProperty('anchor-name');
    card.style.setProperty('anchor-name', '--topic-change-active');
    changeTrigger.current = card;
    syncPopover(pop, card, 300, 170);
    setChangeOf(id);
    pop.showPopover();
  });
  const changing = items.find((item) => item.id === changeOf && changedParts(item).length > 0);
  const changingFace = changing && isObjectCard(changing) ? objectFace(changing) : null;
  const alsoChanging = changing ? sameChange(items, changing.id).length : 0;
  // Its card gone, or put away elsewhere, meanwhile: nothing is left to say.
  useEffect(() => {
    if (!changing && changeRef.current?.matches(':popover-open')) changeRef.current.hidePopover();
  }, [changing]);
  return (
    <div
      id="topic-change"
      ref={changeRef}
      popover="auto"
      className="anchored-popover topic-change-pop"
      role="dialog"
      aria-label="原处有变"
      style={{ '--target-anchor': '--topic-change-active' } as CSSProperties}
    >
      {changing && (
        <>
          {changeLines(changing).map((line) => (
            <p key={line}>{line}</p>
          ))}
          {readOnly ? (
            <p className="topic-change-also">要收起这个标记，请在电脑上打开。</p>
          ) : (
            alsoChanging > 0 && (
              <p className="topic-change-also">
                {`这块画布上还有 ${alsoChanging} 张卡也是这一处的变化，点「知道了」会一起收起。`}
              </p>
            )
          )}
          <div className="topic-change-actions">
            {changing.ref_paper_id && (
              <button
                type="button"
                className="object-canvas-btn"
                onClick={() => {
                  changeRef.current?.hidePopover();
                  if (changing.ref_paper_id)
                    onOpenPaper(changing.ref_paper_id, changingFace?.place ?? undefined);
                }}
              >
                去原文看
              </button>
            )}
            {!readOnly && (
              <button
                type="button"
                className="object-canvas-btn is-primary"
                onClick={() => {
                  changeRef.current?.hidePopover();
                  onChange((c) => putAway(c, changing.id));
                }}
              >
                知道了
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
