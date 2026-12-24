import { type CSSProperties, memo, useEffect, useRef, useState } from 'react';
import type { TopicItem } from '../app/topic-spaces';
import { CanvasPorts, CanvasResizeHandle } from '../ui/CanvasEdgeLayer';
import { RichMarkdownView } from '../ui/RichMarkdownView';
import type { PlacedCard } from './lens';
import {
  changedParts,
  deleteItem,
  isObjectCard,
  itemKey,
  NOT_THERE_HINT,
  objectFace,
  placeholderText,
  titleLines,
  updateItem,
} from './topic-canvas';
import { NoteBodyField, NoteTitleField } from './TopicFields';
import { type Actions, ColorDots, RefusedNote, toneOf, useSecondPress } from './TopicParts';

const MISSING_HINT = '这篇文献不在这台机器上，同步它所在的分类以后会自动恢复。';

/** A press on something's own scroll bar scrolls it; the rest of a card moves the card. */
function onScrollBar(event: { target: EventTarget; nativeEvent: PointerEvent }): boolean {
  const el = event.target as HTMLElement;
  const { offsetX, offsetY } = event.nativeEvent;
  return (
    (el.clientWidth > 0 && el.scrollHeight > el.clientHeight && offsetX >= el.clientWidth) ||
    (el.clientHeight > 0 && el.scrollWidth > el.clientWidth && offsetY >= el.clientHeight)
  );
}

/** Authors, shortened when there is no room, then the year, which always shows. */
function PaperMeta({ authors, year }: { authors: string[]; year: number | string | null }) {
  const names = authors.slice(0, 3).join('、') + (authors.length > 3 ? ' 等' : '');
  return (
    <p className="topic-card-meta">
      {names && <span>{names}</span>}
      {year && <small>{names ? `· ${year}` : String(year)}</small>}
    </p>
  );
}

export const Card = memo(function Card({
  card,
  trayOpen = false,
  selected,
  editing,
  target,
  flashed,
  refused,
  readOnly,
  actions,
}: {
  card: PlacedCard;
  /** In a tray that is open: the wheel scrolls the tray. */
  trayOpen?: boolean;
  selected: boolean;
  editing: boolean;
  target: boolean;
  flashed: boolean;
  /** Why the server would not save it, if it would not. */
  refused?: string;
  readOnly: boolean;
  actions: Actions;
}) {
  const { item, drawn: box, own, under, pile, beyond, why } = card;
  /** Drawn whole; in a lens frame (#55), its head and a line; in a lens frame's tray, a tag. */
  const form = !card.frameId ? 'full' : card.tray ? 'chip' : 'lens';
  const key = itemKey(item.id);
  const face = isObjectCard(item) ? objectFace(item) : null;
  const missing = face ? face.missing : placeholderText(item);
  const hint = face?.missing === 'object' ? NOT_THERE_HINT : MISSING_HINT;
  const ref =
    item.kind === 'paper' && item.ref?.state === 'ok' && 'authors' in item.ref ? item.ref : null;
  const hintId = `topic-card-hint-${item.id}`;

  if (form !== 'full') {
    const kind = face ? face.kind : item.kind === 'paper' ? '文献' : '便签';
    const line =
      item.kind === 'paper'
        ? missing || ref?.title || item.label || '（无题名）'
        : item.kind === 'free'
          ? item.title || item.body_markdown.split('\n')[0] || '空便签'
          : face?.missing === 'paper'
            ? face.paper
            : (face && 'heading' in face ? face.heading : '') || face?.text || face?.paper || '';
    const open = () =>
      item.ref_paper_id && actions.openPaper(item.ref_paper_id, face?.place ?? undefined);
    return (
      <article
        data-canvas-node-id={key}
        data-canvas-own-wheel={trayOpen ? '' : undefined}
        className={`topic-card is-${item.kind} is-${form} tone-${toneOf(item)}${selected ? ' is-selected' : ''}${target ? ' is-connect-target' : ''}${missing ? ' is-missing' : ''}${flashed ? ' is-flashed' : ''}${refused ? ' is-refused' : ''}${beyond ? ` is-beyond-${beyond}` : ''}${under ? ' is-under' : ''}`}
        style={{ left: box.x, top: box.y, width: box.width, height: box.height }}
        title={[why, line].filter(Boolean).join(' · ')}
        onPointerDown={(event) => {
          actions.press(event, key);
          actions.startMove(event, key);
        }}
        onWheel={(event) => {
          if (trayOpen && item.frame_id)
            actions.lens.scrollTray(item.frame_id, Math.sign(event.deltaY));
        }}
      >
        {form === 'lens' && (
          <CanvasPorts
            board={actions.board}
            cardId={key}
            box={box}
            title="拖到另一张卡上连线；拖到空白处新建一张便签并连上"
          />
        )}
        <header className="topic-card-head" data-canvas-handle>
          <span className="topic-card-kind">{kind}</span>
          {own && (
            <span className="topic-lens-own" title="这张卡在这根轴上记的是自己的值，不是所属文献的">
              自记
            </span>
          )}
          {beyond && (
            <span
              className="topic-lens-beyond"
              aria-label={beyond === 'before' ? '早于轴的起点' : '晚于轴的终点'}
            >
              {beyond === 'before' ? '‹' : '›'}
            </span>
          )}
          {!missing && changedParts(item).length > 0 && (
            // The same badge and popover as a whole card's (#56); a small card has room for the bolt.
            <button
              type="button"
              className="topic-change-badge"
              aria-haspopup="dialog"
              aria-label="原处有变"
              title="原处有变"
              onClick={(event) => actions.showChange(item.id, event.currentTarget)}
            >
              ⚡
            </button>
          )}
          {why && <span className="topic-lens-why">{why}</span>}
          {pile > 0 && (
            <span
              className="topic-lens-pile"
              title={`下面还有 ${pile} 张：这里放不下，把框拉大就能排开`}
            >{`+${pile}`}</span>
          )}
          {form === 'lens' && !readOnly && (
            <button
              type="button"
              className="topic-mini-btn topic-card-delete"
              aria-label="删除卡片"
              title="删除卡片"
              onClick={() => actions.change((c) => deleteItem(c, item.id))}
            >
              ×
            </button>
          )}
        </header>
        {item.ref_paper_id && item.ref?.state !== 'missing_paper' ? (
          <button
            type="button"
            className="topic-lens-line"
            data-canvas-drag
            title="打开原文（Alt + ← 回到画布）"
            onClick={open}
          >
            {line}
          </button>
        ) : (
          <span className="topic-lens-line">{line}</span>
        )}
        {refused && <RefusedNote why={refused} />}
      </article>
    );
  }

  return (
    <article
      data-canvas-node-id={key}
      className={`topic-card is-${item.kind} tone-${toneOf(item)}${selected ? ' is-selected' : ''}${target ? ' is-connect-target' : ''}${missing ? ' is-missing' : ''}${flashed ? ' is-flashed' : ''}${refused ? ' is-refused' : ''}`}
      style={{ left: box.x, top: box.y, width: box.width, height: box.height }}
      title={missing ? hint : face?.paperTitle}
      aria-describedby={missing ? hintId : undefined}
      onPointerDown={(event) => {
        actions.press(event, key);
        // Neither moves the card nor, read-only, pans.
        if (onScrollBar(event)) event.stopPropagation();
        else actions.startMove(event, key);
      }}
    >
      <CanvasPorts
        board={actions.board}
        cardId={key}
        box={box}
        title="拖到另一张卡上连线；拖到空白处新建一张便签并连上"
      />
      <header className="topic-card-head" data-canvas-handle>
        <span className="topic-card-kind">
          {face
            ? face.missing === 'paper'
              ? `${face.kind} · 不在本机`
              : face.kind
            : item.kind === 'paper'
              ? missing
                ? '不在本机'
                : '文献'
              : '便签'}
        </span>
        {face?.mark && (
          <span className={`topic-object-mark${item.kind === 'problem' ? ' is-problem' : ''}`}>
            {face.mark}
          </span>
        )}
        {item.kind === 'paper' &&
          item.ref_paper_id &&
          !missing &&
          actions.renderMark(item.ref_paper_id)}
        {!missing && changedParts(item).length > 0 && (
          <button
            type="button"
            className="topic-change-badge"
            aria-haspopup="dialog"
            title="原处有变"
            onClick={(event) => actions.showChange(item.id, event.currentTarget)}
          >
            ⚡ 原处有变
          </button>
        )}
        {item.kind === 'free' && (
          <NoteTitle item={item} readOnly={readOnly} change={actions.change} />
        )}
        {!readOnly && (
          <button
            type="button"
            className="topic-mini-btn topic-card-delete"
            aria-label="删除卡片"
            title="删除卡片"
            onClick={() => actions.change((c) => deleteItem(c, item.id))}
          >
            ×
          </button>
        )}
      </header>
      <div
        className="topic-card-body"
        style={{ '--title-lines': titleLines(box.height) } as CSSProperties}
      >
        {item.kind === 'paper' &&
          (missing ? (
            <>
              <p className="topic-card-title is-missing">{missing}</p>
              <span id={hintId} className="sr-only">
                {MISSING_HINT}
              </span>
            </>
          ) : (
            <>
              <button
                type="button"
                className="topic-card-title"
                data-canvas-drag
                title="打开原文（Alt + ← 回到画布）"
                onClick={() => item.ref_paper_id && actions.openPaper(item.ref_paper_id)}
              >
                {ref?.title || item.label || '（无题名）'}
              </button>
              {ref && <PaperMeta authors={ref.authors} year={ref.year} />}
            </>
          ))}
        {item.kind === 'free' && (
          <NoteBody item={item} editing={editing} readOnly={readOnly} actions={actions} />
        )}
        {face && <ObjectBody item={item} face={face} hintId={hintId} actions={actions} />}
      </div>
      {selected && !readOnly && (
        <ColorDots
          current={toneOf(item)}
          onPick={(color) => actions.change((c) => updateItem(c, item.id, { color }))}
        />
      )}
      <CanvasResizeHandle board={actions.board} cardId={key} size={box} />
      {refused && <RefusedNote why={refused} />}
    </article>
  );
});

/** Where a crop of a PDF page is drawn from (`reader/figure-editor-state.ts` builds the same). */
function cropUrl(paperId: string, region: { page: number; rect: number[] }) {
  const [x0, y0, x1, y1] = region.rect;
  const query = new URLSearchParams({
    page: String(region.page),
    x0: String(x0),
    y0: String(y0),
    x1: String(x1),
    y1: String(y1),
    scale: '1.4',
  });
  return `/api/papers/${encodeURIComponent(paperId)}/pdf-crop?${query.toString()}`;
}

/** A card on one thing inside a paper (#54): its words as the source has them now, and the paper. */
function ObjectBody({
  item,
  face,
  hintId,
  actions,
}: {
  item: TopicItem;
  face: ReturnType<typeof objectFace>;
  hintId: string;
  actions: Actions;
}) {
  const paperId = item.ref_paper_id;
  if (face.missing === 'paper')
    return (
      <>
        <p className="topic-card-title is-missing">{face.paper}</p>
        <span id={hintId} className="sr-only">
          {MISSING_HINT}
        </span>
      </>
    );
  const quoted = item.kind === 'highlight' || item.kind === 'anchor' || item.kind === 'problem';
  // A formula shows its TeX, not a crop of the page.
  const region = 'region' in face && !('tex' in face && face.tex) ? face.region : undefined;
  return (
    <>
      {face.missing === 'object' ? (
        <>
          <p className="topic-object-gone">{face.text}</p>
          <span id={hintId} className="sr-only">
            {NOT_THERE_HINT}
          </span>
        </>
      ) : (
        <div className="topic-object-content">
          {'heading' in face && face.heading && (
            <p className="topic-object-heading">{face.heading}</p>
          )}
          {region && paperId && (
            <img
              className="topic-object-image"
              src={cropUrl(paperId, region)}
              alt={face.heading || face.kind}
              loading="lazy"
              draggable={false}
            />
          )}
          {'tex' in face && face.tex ? (
            <RichMarkdownView className="topic-object-tex" content={`$$\n${face.tex}\n$$`} />
          ) : (
            face.text &&
            (quoted ? (
              <blockquote
                className="topic-object-quote"
                style={
                  'color' in face && face.color
                    ? ({ '--quote-mark': face.color } as CSSProperties)
                    : undefined
                }
              >
                {face.text}
              </blockquote>
            ) : item.kind === 'note' ? (
              <RichMarkdownView className="topic-object-text" content={face.text} />
            ) : (
              <p className="topic-object-text">{face.text}</p>
            ))
          )}
          {'comment' in face && face.comment && (
            <p className="topic-object-comment">{face.comment}</p>
          )}
        </div>
      )}
      {paperId && (
        <button
          type="button"
          className="topic-object-source"
          data-canvas-drag
          title={`《${face.paperTitle}》 · 打开原文（Alt + ← 回到画布）`}
          onClick={() => actions.openPaper(paperId, face.place ?? undefined)}
        >
          <span aria-hidden="true">↗</span>
          <span className="topic-object-source-text">
            {face.where ? `${face.where} · ${face.paper}` : face.paper}
          </span>
        </button>
      )}
    </>
  );
}

function NoteTitle({
  item,
  readOnly,
  change,
}: {
  item: TopicItem;
  readOnly: boolean;
  change: Actions['change'];
}) {
  const [renaming, setRenaming] = useState(false);
  const secondPress = useSecondPress(readOnly);
  if (renaming) {
    return (
      <NoteTitleField
        value={item.title}
        onCommit={(title) => change((c) => updateItem(c, item.id, { title }))}
        onClose={() => setRenaming(false)}
      />
    );
  }
  return (
    <span
      className="topic-card-note-title"
      onPointerDown={secondPress(() => setRenaming(true))}
      title={readOnly ? undefined : '双击改标题'}
    >
      {item.title}
    </span>
  );
}

/**
 * Whether a note's text is longer than its card, on a read-only canvas: there a finger on the text
 * scrolls it, the only way to read on (#81, maintainer's call). On any other card it pans.
 */
function useOverflows(ref: { current: HTMLElement | null }, text: string, asked: boolean) {
  const [overflows, setOverflows] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!asked || !el) return setOverflows(false);
    const measure = () => setOverflows(el.scrollHeight > el.clientHeight);
    measure();
    // The text grows as formulas are drawn; the card changes when it is resized elsewhere.
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    if (el.firstElementChild) watch.observe(el.firstElementChild);
    return () => watch.disconnect();
  }, [ref, text, asked]);
  return overflows;
}

function NoteBody({
  item,
  editing,
  readOnly,
  actions,
}: {
  item: TopicItem;
  editing: boolean;
  readOnly: boolean;
  actions: Actions;
}) {
  const textRef = useRef<HTMLDivElement>(null);
  const overflows = useOverflows(textRef, item.body_markdown, readOnly);
  if (editing && !readOnly) {
    return (
      <NoteBodyField
        value={item.body_markdown}
        onCommit={(body_markdown) =>
          actions.change((c) => updateItem(c, item.id, { body_markdown }))
        }
        onClose={() => actions.setEditing(null)}
      />
    );
  }
  return (
    <div
      ref={textRef}
      className={`topic-card-markdown${overflows ? ' is-finger-scrolled' : ''}`}
      onDoubleClick={(event) => {
        if (readOnly) return;
        event.stopPropagation();
        actions.select(itemKey(item.id));
        actions.setEditing(itemKey(item.id));
      }}
    >
      {item.body_markdown.trim() ? (
        <RichMarkdownView content={item.body_markdown.trim()} />
      ) : (
        <span className="topic-card-placeholder">
          {readOnly ? '（空白便签）' : '双击写点什么…'}
        </span>
      )}
    </div>
  );
}
