import { type CSSProperties, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { api } from '../app/api';
import { askBeforeLeaving } from '../app/leaving';
import { AI_SETTINGS_EVENT } from '../app/ServerSettings';
import { askXunzhiToFill, fillEntry, onFrameFilled, readXunzhiReady } from '../app/xunzhi-fill';
import type { Organization } from '../app/library-contract';
import {
  listEdgeKinds,
  listSpaces,
  type ObjectPlace,
  type TopicSpaceSummary,
} from '../app/topic-spaces';
import '../ui/popover.css';
import { boardBackground, type BoardCard } from '../ui/canvas-board';
import { CanvasEdgeLayer } from '../ui/CanvasEdgeLayer';
import {
  screenToWorld,
  type CanvasPoint,
  type CanvasPortSide,
  type CanvasViewport,
} from '../ui/canvas-geometry';
import { useCanvasBoard, type CanvasBoard } from '../ui/useCanvasBoard';
import { AddPapersDialog, type LibraryPaperLine } from './AddPapersDialog';
import { keepViewport } from './canvas-place';
import {
  addFrame,
  addNote,
  connect,
  deleteEdge,
  deleteFrame,
  deleteItem,
  emptySpot,
  frameKey,
  itemKey,
  MAX_ITEMS,
  moveFrame,
  NEW_FRAME,
  newId,
  NOTE_CARD,
  papersOnCanvas,
  roomFor,
  shownEdges,
  shownItems,
  updateEdge,
  updateItem,
} from './topic-canvas';
import { ChangePopover } from './ChangePopover';
import { Card } from './TopicCard';
import { EdgeLabel } from './TopicEdgeLabel';
import { FrameBox } from './TopicFrameBox';
import type { Actions } from './TopicParts';
import { TopicCanvasHead } from './TopicCanvasHead';
import { useCanvasPlace, useWayBack } from './useCanvasPlace';
import { useLens } from './useLens';
import { useTopicSpace, type OpenTopicSpace } from './useTopicSpace';
import {
  bindFrame,
  connectCards,
  dropCard,
  layoutLens,
  lineEnd,
  resizeFrame,
  withDragged,
  type Dropped,
  type LensView,
} from './lens';
import { LensMenu, LensOverlay } from './LensParts';
import '../ui/canvas.css';
import './topic-canvas.css';

/** Where the page's shortcuts keep out: something is typed or picked there, or it is on top. */
const NOT_THE_CANVAS =
  'input, textarea, select, [contenteditable], dialog, [popover], .pi-agent-drawer';
/** Below this width the canvas is for looking: pan, zoom, open a paper. */
const NARROW = '(max-width: 640px)';

function useNarrow() {
  const [narrow, setNarrow] = useState(() => window.matchMedia?.(NARROW).matches ?? false);
  useEffect(() => {
    const media = window.matchMedia?.(NARROW);
    if (!media) return;
    const onChange = () => setNarrow(media.matches);
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, []);
  return narrow;
}

/** Whether 寻之 has a model, asked as the page opens and again when the model settings change. */
function useXunzhiReady(): boolean | null {
  const [ready, setReady] = useState<boolean | null>(null);
  useEffect(() => {
    let alive = true;
    const ask = () => void readXunzhiReady().then((now) => alive && setReady(now));
    ask();
    window.addEventListener(AI_SETTINGS_EVENT, ask);
    return () => {
      alive = false;
      window.removeEventListener(AI_SETTINGS_EVENT, ask);
    };
  }, []);
  return ready;
}

/** The category of a canvas: its name, its papers for 「+ 文献」, its other canvases to switch to. */
function useCategory(collectionId: string | null, papers: LibraryPaperLine[]) {
  const [organization, setOrganization] = useState<Organization | null>(null);
  const [siblings, setSiblings] = useState<TopicSpaceSummary[]>([]);
  useEffect(() => {
    if (!collectionId) return;
    let alive = true;
    void api<Organization>('/organization')
      .then((org) => alive && setOrganization(org))
      .catch(() => undefined);
    void listSpaces(collectionId)
      .then((all) => alive && setSiblings(all))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [collectionId]);
  const collectionName = organization?.collections.find((c) => c.id === collectionId)?.name ?? '';
  const candidates = useMemo(() => {
    if (!organization || !collectionId) return [];
    const members = new Set(
      organization.memberships
        .filter((m) => m.collection_id === collectionId)
        .map((m) => m.paper_id),
    );
    return papers.filter((paper) => members.has(paper.id));
  }, [organization, collectionId, papers]);
  return { collectionName, siblings, candidates };
}

/** The keys heard on the whole page. */
function usePageKeys(
  board: CanvasBoard,
  topic: OpenTopicSpace,
  editing: string | null,
  fullscreen: boolean,
  setFullscreen: (on: boolean) => void,
) {
  // Esc leaves full screen, unless something on top takes it.
  useEffect(() => {
    if (!fullscreen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || editing) return;
      if (document.querySelector('dialog[open], [popover]:popover-open')) return;
      setFullscreen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [editing, fullscreen, setFullscreen]);

  const live = useRef({ board, topic });
  live.current = { board, topic };
  // Undo, redo and Delete work wherever the focus is on the page (#81): after a drag, a × or a note
  // written it is on nothing. Not while something is typed or picked, or something is on top.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const { board, topic } = live.current;
      const target = event.target instanceof Element ? event.target : document.body;
      if (event.defaultPrevented || event.isComposing || !topic.content) return;
      if (target.closest(NOT_THE_CANVAS)) return;
      if (document.querySelector('dialog[open], [popover]:popover-open')) return;
      if (event.ctrlKey || event.metaKey) {
        if (board.disabled || event.altKey || event.key.toLowerCase() !== 'z') return;
        event.preventDefault();
        if (event.shiftKey) topic.redo();
        else topic.undo();
      } else if (!event.altKey) board.viewportProps.onKeyDown(event);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
}

function EmptyHint({ readOnly, inCategory }: { readOnly: boolean; inCategory: boolean }) {
  return (
    <div className="object-canvas-empty-hint topic-canvas-hint">
      <strong>这块画布还是空的</strong>
      <br />
      <span>
        {readOnly
          ? '在文献库列表的「⋯」里选「送入专题画布…」，把文献放进来。'
          : inCategory
            ? '点右上角的「+ 文献」，把这个分类里的文献放上来；双击空白处写一张便签。也可以在文献库列表的「⋯」里选「送入专题画布…」。'
            : '在文献库列表的「⋯」或勾选后的批量工具条里选「送入专题画布…」，放第一篇文献；双击空白处写一张便签。'}
      </span>
    </div>
  );
}

function ZoomBar({
  zoom,
  zoomBy,
  onFitAll,
}: {
  zoom: number;
  zoomBy: (factor: number) => void;
  onFitAll: () => void;
}) {
  return (
    <div className="object-canvas-hud" role="toolbar" aria-label="画布缩放">
      <button
        type="button"
        className="object-canvas-btn"
        aria-label="缩小"
        onClick={() => zoomBy(0.8)}
      >
        −
      </button>
      <button
        type="button"
        className="object-canvas-btn"
        title="适应全部（快捷键 0）"
        onClick={onFitAll}
      >
        {Math.round(zoom * 100)}% · 适应全部
      </button>
      <button
        type="button"
        className="object-canvas-btn"
        aria-label="放大"
        onClick={() => zoomBy(1.25)}
      >
        +
      </button>
    </div>
  );
}

export function TopicCanvasPage({
  spaceId,
  papers = [],
  onOpenPaper,
  onBack,
  onShowAllCanvases,
  renderPaperMark,
}: {
  spaceId: string;
  /** The papers on this machine, for 「+ 文献」 to offer the category's. */
  papers?: LibraryPaperLine[];
  /** With a place: the page or block a card inside a paper points at (#54). */
  onOpenPaper: (paperId: string, place?: ObjectPlace) => void;
  onBack: () => void;
  /** 馆藏中心 · 专题画布: every canvas. */
  onShowAllCanvases: () => void;
  /** The verdict seal of a paper on this machine, drawn by whoever knows the library. */
  renderPaperMark?: (paperId: string) => ReactNode;
}) {
  const topic = useTopicSpace(spaceId);
  const { collectionId, content } = topic;
  const { collectionName, siblings, candidates } = useCategory(collectionId, papers);
  const xunzhiReady = useXunzhiReady();
  const fill = useMemo(() => fillEntry(xunzhiReady), [xunzhiReady]);
  const narrow = useNarrow();
  const readOnly = narrow;
  const canvasPlace = useCanvasPlace(spaceId);
  const { camera, show, centre } = canvasPlace;
  const [fullscreen, setFullscreen] = useState(canvasPlace.place?.fullscreen ?? false);
  const [editing, setEditing] = useState<string | null>(null);
  const [addingPapers, setAddingPapers] = useState(false);
  /** Kinds readers wrote, from every canvas; with the ones on this canvas not saved yet. */
  const [writtenKinds, setWrittenKinds] = useState<string[]>([]);
  useEffect(() => {
    void listEdgeKinds()
      .then(setWrittenKinds)
      .catch(() => undefined);
  }, []);

  const frames = useMemo(() => content?.frames ?? [], [content]);
  const items = useMemo(() => content?.items ?? [], [content]);
  const edges = useMemo(() => (content ? shownEdges(content) : []), [content]);
  const lens = useLens(topic, frames, items);
  const cards = useMemo<BoardCard[]>(
    () => [
      ...frames.map((f) => ({
        id: frameKey(f.id),
        x: f.x,
        y: f.y,
        width: f.width,
        height: f.height,
        behind: true,
      })),
      // A card under a pile comes after its top: the board takes the first card a point is on.
      ...[...lens.view.placed.values()]
        .filter((card) => card.visible) // not one folded away in its tray
        .sort((a, b) => Number(a.under) - Number(b.under))
        .map((card) => ({ id: itemKey(card.item.id), ...card.drawn })),
    ],
    [frames, lens.view],
  );

  /** Leaving for a paper: the viewport and what is not saved yet go first. */
  function openPaper(paperId: string, place?: ObjectPlace) {
    camera.flush();
    void topic.saveNow();
    onOpenPaper(paperId, place);
  }

  /** A line dropped where there is no card: a new note there, already connected. */
  function connectToNewNote(from: string, fromSide: CanvasPortSide, world: CanvasPoint) {
    if (!from.startsWith('i:') || !roomForCards()) return;
    const id = newId();
    topic.change((c) =>
      connect(addNote(c, { x: world.x - NOTE_CARD.width / 2, y: world.y - 40 }, id), {
        from: from.slice(2),
        to: id,
        fromSide,
        id: newId(),
      }),
    );
    writeNewNote(id);
  }

  /** A note just made: it alone is chosen, and its text is being written. */
  function writeNewNote(id: string) {
    board.selectCard(itemKey(id));
    setEditing(itemKey(id));
  }

  /** 「+ 框」: where it covers nothing, in view if there is room, else the nearest room is shown. */
  function addNewFrame() {
    const el = camera.elementRef.current;
    const vp = camera.viewportRef.current;
    const margin = 12 / vp.zoom;
    const corner = screenToWorld({ x: 0, y: 0 }, vp);
    const view = {
      x: corner.x + margin,
      y: corner.y + margin,
      width: (el?.clientWidth || 800) / vp.zoom - 2 * margin,
      height: (el?.clientHeight || 600) / vp.zoom - 2 * margin,
    };
    const middle = centre();
    const near = { x: middle.x - NEW_FRAME.width / 2, y: middle.y - NEW_FRAME.height / 2 };
    const inView = emptySpot(cards, NEW_FRAME, near, view);
    const at = inView ?? emptySpot(cards, NEW_FRAME, near) ?? near;
    const id = newId();
    topic.change((c) => addFrame(c, at, id));
    board.selectCard(frameKey(id));
    if (!inView) show([{ ...at, ...NEW_FRAME }], vp.zoom);
  }

  const board = useCanvasBoard({
    camera,
    cards,
    disabled: readOnly,
    wholeCard: true,
    editingCardId: editing,
    onMoveCard: (key, at) => {
      if (key.startsWith('f:')) return topic.change((c) => moveFrame(c, key.slice(2), at));
      // Into, inside and out of a lens frame by its rules; elsewhere as before.
      let note: Dropped['note'];
      topic.change((c) => {
        const dropped = dropCard(
          c,
          key.slice(2),
          at,
          live.current.lens.view,
          live.current.lens.fields,
        );
        note = dropped.note;
        return dropped.content;
      });
      if (note) lens.setNote(note);
    },
    onResizeCard: (key, size) =>
      topic.change((c) =>
        key.startsWith('f:')
          ? resizeFrame(c, key.slice(2), size)
          : updateItem(c, key.slice(2), size),
      ),
    onConnect: (from, fromSide, to, world) => {
      if (!from.startsWith('i:')) return;
      if (to.startsWith('f:')) {
        // Dropped on the empty inside of a frame: as on the empty board, a new note, connected.
        connectToNewNote(from, fromSide, world);
        return;
      }
      const line = { id: newId(), from: from.slice(2), to: to.slice(2), fromSide };
      topic.change((c) => connectCards(c, lens.view, line));
    },
    onConnectToEmpty: (from, fromSide, world) => connectToNewNote(from, fromSide, world),
    onDeleteCard: (key) =>
      topic.change((c) =>
        key.startsWith('f:') ? deleteFrame(c, key.slice(2)) : deleteItem(c, key.slice(2)),
      ),
    onDeleteEdge: (id) => topic.change((c) => deleteEdge(c, id)),
    onCommitViewport: (viewport) => keepViewport(spaceId, viewport),
    onInteractionActiveChange: topic.hold,
  });

  const changeRef = useRef<Actions['showChange']>(null);
  // The same object every render, so a card that did not change is not drawn again.
  const live = useRef({ board, topic, openPaper, renderPaperMark, lens, spaceId });
  live.current = { board, topic, openPaper, renderPaperMark, lens, spaceId };
  // What 寻之 put in a frame of this canvas (#57): read again, so the cards show in the frame.
  useEffect(
    () =>
      onFrameFilled((filled) => {
        const { topic: now, spaceId: here } = live.current;
        if (filled.spaceId === here) void now.adopt();
      }),
    [],
  );
  const actions = useMemo<Actions>(
    () => ({
      board: {
        get disabled() {
          return live.current.board.disabled;
        },
        startConnect: (...args) => live.current.board.startConnect(...args),
        startResize: (...args) => live.current.board.startResize(...args),
      },
      press: (event, key) => live.current.board.pressCard(event, key),
      startMove: (event, key) => {
        const { topic, lens } = live.current;
        const id = key.slice(2);
        const origin = key.startsWith('f:')
          ? topic.content?.frames.find((f) => f.id === id)
          : lens.view.placed.get(id)?.drawn;
        if (origin) live.current.board.startMove(event, key, { x: origin.x, y: origin.y });
      },
      openPaper: (paperId, place) => live.current.openPaper(paperId, place),
      renderMark: (paperId) => live.current.renderPaperMark?.(paperId) ?? null,
      showChange: (id, trigger) => changeRef.current?.(id, trigger),
      change: (update) => live.current.topic.change(update),
      select: (key) => live.current.board.selectCard(key),
      setEditing,
      askFill: (frameId) => {
        const { topic, spaceId: here } = live.current;
        const frame = topic.content?.frames.find((f) => f.id === frameId);
        if (!frame || !topic.content) return;
        // A frame just drawn is saved first, so that the server knows it when 寻之 is asked.
        void topic.saveNow();
        askXunzhiToFill({
          spaceId: here,
          spaceTitle: topic.content.title,
          frameId,
          frameTitle: frame.title || '未命名的框',
        });
      },
      ...lens.actions,
    }),
    [lens.actions],
  );

  const onCanvas = useMemo(() => papersOnCanvas(items), [items]);

  useWayBack(canvasPlace, board, content, lens.view, narrow, fullscreen);
  usePageKeys(board, topic, editing, fullscreen, setFullscreen);

  // Leaving inside the app, what it cannot finish saving is asked about first (#80 S4).
  useEffect(() => askBeforeLeaving(topic.leaving), [topic.leaving]);

  // Rows a save had to replace are marked for a moment.
  const { flashed, clearFlashed } = topic;
  useEffect(() => {
    if (!flashed.size) return;
    const timer = window.setTimeout(clearFlashed, 2400);
    return () => window.clearTimeout(timer);
  }, [flashed, clearFlashed]);

  const shownFrames = useMemo(() => {
    const t = board.transient;
    if (!t?.id.startsWith('f:')) return frames;
    return frames.map((f) => (frameKey(f.id) === t.id ? { ...f, ...t, id: f.id } : f));
  }, [frames, board.transient]);
  // While a frame is dragged, its cards move with it, a lens's laid out again; a card moves alone.
  const shown: LensView = useMemo(() => {
    const t = board.transient;
    if (!t) return lens.view;
    if (t.id.startsWith('i:')) return withDragged(lens.view, t);
    return layoutLens(shownFrames, shownItems(items, frames, t), lens.fields, lens.trays);
  }, [board.transient, lens.view, shownFrames, items, frames, lens.fields, lens.trays]);
  const kindsHere = useMemo(
    () => [...new Set([...writtenKinds, ...edges.map((e) => e.kind)])],
    [writtenKinds, edges],
  );
  const boardEdges = useMemo(
    () =>
      edges.map((e) => ({
        ...e,
        fromNode: itemKey(e.from_item_id),
        toNode: itemKey(e.to_item_id),
        fromSide: e.from_side ?? undefined,
        toSide: e.to_side ?? undefined,
      })),
    [edges],
  );

  /** Room for `n` more cards; if not, the reader is told, and nothing is made (#80 S13). */
  function roomForCards(n = 1) {
    if (content && roomFor(content) >= n) return true;
    topic.tell(`这块画布最多 ${MAX_ITEMS} 张卡，已经放满了`);
    return false;
  }

  /** A new note with its middle here, ready to be written. */
  function addNoteAt(at: CanvasPoint) {
    if (!roomForCards()) return;
    const id = newId();
    const corner = { x: at.x - NOTE_CARD.width / 2, y: at.y - NOTE_CARD.height / 2 };
    topic.change((c) => addNote(c, corner, id));
    writeNewNote(id);
  }

  if (topic.gone) {
    return (
      <section className="topic-canvas-page is-message">
        <p className="error" role="alert">
          专题画布不存在
        </p>
        <button type="button" className="button small" onClick={onBack}>
          <span aria-hidden="true">← </span>
          <span>返回文献库</span>
        </button>
      </section>
    );
  }

  if (topic.loadError) {
    return (
      <section className="topic-canvas-page is-message">
        <button type="button" className="back-button" onClick={onBack}>
          <span aria-hidden="true">←</span> 文献库
        </button>
        <p className="error" role="alert">
          {topic.loadError}
        </p>
      </section>
    );
  }

  const viewport: CanvasViewport = camera.viewport;
  const grid = Math.max(10, 24 * viewport.zoom);
  const empty = content && !content.items.length && !content.frames.length;
  const { drag } = board;

  return (
    <section
      className={`topic-canvas-page${fullscreen ? ' is-fullscreen' : ''}${readOnly ? ' is-read-only' : ''}`}
      data-view-surface="canvas"
      aria-label="专题画布"
    >
      <ChangePopover
        ref={changeRef}
        items={items}
        readOnly={readOnly}
        onOpenPaper={openPaper}
        onChange={topic.change}
      />
      <TopicCanvasHead
        spaceId={spaceId}
        topic={topic}
        collectionName={collectionName}
        siblings={siblings}
        readOnly={readOnly}
        fullscreen={fullscreen}
        onFullscreen={setFullscreen}
        onAddPapers={() => roomForCards() && setAddingPapers(true)}
        onAddNote={() => addNoteAt(centre())}
        onAddFrame={addNewFrame}
        onBack={onBack}
        onShowAllCanvases={onShowAllCanvases}
      />

      <div
        ref={camera.elementRef}
        tabIndex={0}
        role="application"
        aria-label="专题画布"
        className={`object-canvas-viewport topic-canvas-viewport${drag?.kind === 'pan' || board.spaceHeld ? ' is-panning' : ''}${drag?.kind === 'connect' ? ' is-connecting' : ''}`}
        style={{
          backgroundPosition: `${viewport.panX}px ${viewport.panY}px`,
          backgroundSize: `${grid}px ${grid}px`,
        }}
        {...board.viewportProps}
        onKeyDown={undefined} // the keys are heard on the whole page, above
        onPointerDownCapture={(event) => {
          // A press on the board keeps the focus where it is (it pans, moves, draws a line), so
          // a field being written in, here or in the header, is left here, and saves.
          const active = document.activeElement;
          if (
            active instanceof HTMLElement &&
            active.matches('input, textarea') &&
            !active.contains(event.target as Node)
          ) {
            active.blur();
          }
        }}
        onDoubleClick={(event) => {
          const target = event.target as HTMLElement;
          if (readOnly || !content || !boardBackground(target)) return;
          // A frame's colour dots and resize corner sit outside its title bar, still not the board.
          if (target.closest('.topic-card-colors, .object-canvas-resize-handle')) return;
          addNoteAt(board.clientToWorld(event.clientX, event.clientY));
        }}
      >
        {!content && (
          <p className="topic-canvas-hint" role="status">
            正在打开画布…
          </p>
        )}
        {empty && <EmptyHint readOnly={readOnly} inCategory={Boolean(collectionId)} />}
        <div
          className="object-canvas-world"
          style={{
            transform: `translate3d(${viewport.panX}px, ${viewport.panY}px, 0) scale(${viewport.zoom})`,
          }}
        >
          {shownFrames.map((frame) => (
            <FrameBox
              key={frame.id}
              frame={frame}
              bound={shown.frames.has(frame.id)}
              menuOpen={lens.menuFrame === frame.id}
              selected={board.selectedCardId === frameKey(frame.id)}
              flashed={topic.flashed.has(frameKey(frame.id))}
              refused={topic.refused.get(frameKey(frame.id))}
              readOnly={readOnly}
              fill={fill}
              note={
                lens.note?.frameId === frame.id && !shown.frames.has(frame.id)
                  ? lens.note.text
                  : null
              }
              actions={actions}
            />
          ))}
          {[...shown.frames.values()].map((layout) => (
            <LensOverlay
              key={layout.frame.id}
              layout={layout}
              fields={lens.fields}
              note={lens.note?.frameId === layout.frame.id ? lens.note.text : null}
              readOnly={readOnly}
              actions={actions.lens}
            />
          ))}
          <CanvasEdgeLayer
            board={board}
            edges={boardEdges}
            boxOf={(key) => (key.startsWith('i:') ? lineEnd(shown, key.slice(2)) : undefined)}
            renderLabel={(edge, selected) => (
              <EdgeLabel
                edge={edge}
                selected={selected}
                readOnly={readOnly}
                flashed={topic.flashed.has(edge.id)}
                refused={topic.refused.get(edge.id)}
                written={kindsHere}
                onSelect={() => board.selectEdge(edge.id)}
                onChange={(patch) => topic.change((c) => updateEdge(c, edge.id, patch))}
                onDelete={() => {
                  topic.change((c) => deleteEdge(c, edge.id));
                  board.setSelectedEdgeId(null);
                }}
              />
            )}
          />
          {[...shown.placed.values()].map((card) => {
            if (!card.visible) return null;
            const key = itemKey(card.item.id);
            return (
              <Card
                key={key}
                card={card}
                trayOpen={card.tray && shown.frames.get(card.frameId ?? '')?.open}
                selected={board.selectedCardId === key}
                editing={editing === key}
                target={drag?.kind === 'connect' && drag.hoverNodeId === key}
                flashed={topic.flashed.has(key)}
                refused={topic.refused.get(key)}
                readOnly={readOnly}
                actions={actions}
              />
            );
          })}
        </div>

        <ZoomBar zoom={viewport.zoom} zoomBy={camera.zoomBy} onFitAll={board.fitAll} />
      </div>
      <div
        id="topic-lens-menu"
        ref={lens.menuRef}
        popover="auto"
        className="anchored-popover topic-lens-menu"
        role="dialog"
        aria-label="框的底面"
        style={{ '--target-anchor': '--topic-lens-trigger' } as CSSProperties}
      >
        <LensMenu
          frame={frames.find((f) => f.id === lens.menuFrame) ?? null}
          fields={lens.fields}
          onChange={(frameId, change) => topic.change((c) => bindFrame(c, frameId, change))}
        />
      </div>
      {addingPapers && (
        <AddPapersDialog
          spaceId={spaceId}
          collectionName={collectionName}
          candidates={candidates}
          onCanvas={onCanvas}
          room={content ? roomFor(content) : 0}
          beforeSend={topic.saveNow}
          onAdded={(boxes) => {
            // Not before they are here: the view would move to an empty place.
            void topic.adopt().then((here) => {
              if (here && boxes.length) show(boxes, 1); // no closer than life size: near enough to read
            });
          }}
          onClose={() => setAddingPapers(false)}
        />
      )}
      {readOnly && (
        <p className="topic-canvas-narrow-note">
          窄屏只能查看：拖动平移，双指缩放，点卡上的题名或 ↗ 出处打开原文。在电脑上打开可以编辑。
        </p>
      )}
    </section>
  );
}
