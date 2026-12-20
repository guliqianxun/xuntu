import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import '../ui/canvas.css';
import {
  boxPortPoint,
  cubicBezierEdgePath,
  fitCanvasBounds,
  type CanvasBox,
  type CanvasPortSide,
  type CanvasViewport,
} from '../ui/canvas-geometry';
import { InlineMathText } from '../ui/MathView';
import { useCanvasCamera } from '../ui/useCanvasCamera';
import type { MapPlace } from './inbox-place';
import { RECOMMEND_LANES } from './recommend';
import { MAP_CARD, mapLayout, mapRelations } from './recommend-map-layout';
import type { RssEntry, RssMap, RssMapNode } from './rss-types';
import './recommend-map.css';

/** Below this zoom a card shows only its title, set larger, so the whole map can still be read. */
const FAR_ZOOM = 0.7;
const CLICK_SLOP = 4;
const FIT_PADDING = 14;

function citationPath(from: CanvasBox, to: CanvasBox): string {
  const [fromSide, toSide]: [CanvasPortSide, CanvasPortSide] =
    from.y < to.y
      ? ['bottom', 'top']
      : from.y > to.y
        ? ['top', 'bottom']
        : from.x < to.x
          ? ['right', 'left']
          : ['left', 'right'];
  return cubicBezierEdgePath(
    boxPortPoint(from, fromSide),
    fromSide,
    boxPortPoint(to, toSide),
    toSide,
  ).path;
}

/**
 * A collection and what was recommended for it, on the same canvas as the annotation board: oldest
 * at the top, the trunk down the first column. All citations lie faintly behind the cards; those of
 * the chosen document are drawn out, up to what it cites and down to what cites it.
 */
export default function RecommendMap({
  map,
  entries,
  feedback,
  place,
  renderEntry,
  onOpenPaper,
  onLeave,
}: {
  map: RssMap;
  entries: RssEntry[];
  /** What the inbox has to say; full screen covers the place where it says it. */
  feedback: ReactNode;
  /** Where the reader left this map, if they were here before. */
  place: MapPlace | undefined;
  renderEntry: (entry: RssEntry) => ReactNode;
  onOpenPaper: (paperId: string) => void;
  onLeave: (place: MapPlace) => void;
}) {
  // By document, not by position: a reload may bring the map back in another order.
  const [chosenUid, setChosenUid] = useState(place?.chosenUid ?? null);
  const [fullscreen, setFullscreen] = useState(place?.fullscreen ?? false);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [panning, setPanning] = useState(false);
  // The whole map stays in view while the window changes, until the reader moves it.
  const fitted = useRef(!place?.viewport);
  const press = useRef<{ pointerId: number; x: number; y: number } | null>(null);
  const dragged = useRef(false);

  const layout = useMemo(() => mapLayout(map), [map]);
  const boxes = useMemo<CanvasBox[]>(
    () => layout.cards.map((card) => ({ ...card, ...MAP_CARD })),
    [layout],
  );
  // The year labels stand left of the first card.
  const bounds = useMemo<CanvasBox[]>(() => [{ x: 0, y: 0, ...MAP_CARD }, ...boxes], [boxes]);
  const { elementRef, viewport, show, startPan, movePan, endPan, zoomBy } = useCanvasCamera(
    () => place?.viewport ?? { panX: 0, panY: 0, zoom: 1 },
    () => {
      fitted.current = false;
    },
  );

  useLayoutEffect(() => {
    const el = elementRef.current;
    if (!el) return;
    const measure = () => {
      setSize({ width: el.clientWidth, height: el.clientHeight });
      if (fitted.current) {
        show(fitCanvasBounds(bounds, el.clientWidth, el.clientHeight, FIT_PADDING));
      }
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [bounds, elementRef, show]);

  const leave = useRef(() => {});
  leave.current = () =>
    onLeave({ chosenUid, fullscreen, viewport: fitted.current ? null : viewport });
  useEffect(() => () => leave.current(), []);

  const lines = (pairs: [number, number][]) =>
    pairs.map(([from, to]) => citationPath(boxes[from], boxes[to])).join(' ');
  const backdrop = useMemo(
    () => map.cites.map(([citing, cited]) => citationPath(boxes[citing], boxes[cited])).join(' '),
    [map, boxes],
  );

  const at = map.nodes.findIndex((node) => node.uid === chosenUid);
  const chosen = at < 0 ? null : at;
  const relations = chosen === null ? null : mapRelations(map, chosen);
  const related = new Set(relations ? [...relations.cites, ...relations.citedBy] : []);

  const close = useCallback(() => {
    setChosenUid(null);
    // The card had the focus and is gone; the keys must still reach the canvas.
    elementRef.current?.focus({ preventScroll: true });
  }, [elementRef]);
  // On the window: a button of the card that goes disabled when pressed takes the focus with it.
  const hasChosen = chosen !== null;
  useEffect(() => {
    if (!hasChosen && !fullscreen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      // An open menu or dialog takes its own Escape.
      if (event.key !== 'Escape') return;
      if (document.querySelector('dialog[open], [popover]:popover-open')) return;
      event.preventDefault();
      if (hasChosen) close();
      else setFullscreen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [hasChosen, fullscreen, close]);

  function fitAll() {
    fitted.current = true;
    show(fitCanvasBounds(bounds, size.width, size.height, FIT_PADDING));
  }
  /** Bring a card the keyboard has reached into view. */
  function reveal(index: number) {
    const { zoom, panX, panY } = viewport;
    const box = boxes[index];
    const [left, top] = [box.x * zoom + panX, box.y * zoom + panY];
    const inView =
      left >= 0 &&
      top >= 0 &&
      left + box.width * zoom <= size.width &&
      top + box.height * zoom <= size.height;
    if (inView) return;
    fitted.current = false;
    show({
      zoom,
      panX: size.width / 2 - (box.x + box.width / 2) * zoom,
      panY: size.height / 2 - (box.y + box.height / 2) * zoom,
    });
  }

  return (
    <div
      className={`recommend-map${fullscreen ? ' is-fullscreen' : ''}`}
      data-view-surface="canvas"
      onKeyDown={(event) => {
        if (event.key !== '0') return;
        event.preventDefault();
        fitAll();
      }}
    >
      <div
        ref={elementRef}
        tabIndex={0}
        role="application"
        aria-label="引文脉络画布"
        className={`object-canvas-viewport${panning ? ' is-panning' : ''}`}
        style={{
          backgroundPosition: `${viewport.panX}px ${viewport.panY}px`,
          backgroundSize: `${Math.max(10, 24 * viewport.zoom)}px ${Math.max(10, 24 * viewport.zoom)}px`,
        }}
        onPointerDown={(event) => {
          dragged.current = false;
          const target = event.target as HTMLElement;
          if (event.button !== 0 || target.closest('.object-canvas-hud, .map-detail')) return;
          press.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
          startPan(event);
        }}
        onPointerMove={(event) => {
          const start = press.current;
          if (!start || start.pointerId !== event.pointerId) return;
          if (!dragged.current) {
            // A card is pressed to choose it and dragged to move the map: distance tells which.
            const distance = Math.hypot(event.clientX - start.x, event.clientY - start.y);
            if (distance < CLICK_SLOP) return;
            dragged.current = true;
            setPanning(true);
            event.currentTarget.setPointerCapture(event.pointerId);
          }
          movePan(event);
        }}
        onLostPointerCapture={() => setPanning(false)}
        onPointerUp={(event) => {
          if (press.current?.pointerId !== event.pointerId) return;
          press.current = null;
          if (dragged.current) endPan();
        }}
        onPointerCancel={() => {
          press.current = null;
          if (dragged.current) endPan();
        }}
        onClick={(event) => {
          const target = event.target as HTMLElement;
          if (dragged.current || target.closest('.map-node, .map-detail, .object-canvas-hud')) {
            return;
          }
          setChosenUid(null);
        }}
      >
        <div
          className={`object-canvas-world${viewport.zoom < FAR_ZOOM ? ' is-far' : ''}${chosen === null ? '' : ' has-chosen'}`}
          style={{
            transform: `translate3d(${viewport.panX}px, ${viewport.panY}px, 0) scale(${viewport.zoom})`,
          }}
        >
          <svg className="object-canvas-edges" aria-hidden="true">
            <path className="map-line is-backdrop" d={backdrop} />
            <path
              className="map-line is-trunk"
              d={lines(map.trunk.slice(1).map((index, n) => [map.trunk[n], index]))}
            />
            {chosen !== null && relations && (
              <>
                <path
                  className="map-line is-cites"
                  d={lines(relations.cites.map((index) => [index, chosen]))}
                />
                <path
                  className="map-line is-cited-by"
                  d={lines(relations.citedBy.map((index) => [index, chosen]))}
                />
              </>
            )}
          </svg>
          {layout.bands.map((band) => (
            <span key={band.label} className="map-year" style={{ top: band.y }}>
              {band.label}
            </span>
          ))}
          {map.nodes.map((node, index) => (
            <button
              key={node.uid}
              type="button"
              className={`map-node is-${node.lane}${related.has(index) ? ' is-related' : ''}`}
              aria-pressed={chosen === index}
              title={node.title}
              style={{ left: boxes[index].x, top: boxes[index].y, ...MAP_CARD }}
              onClick={() => {
                if (!dragged.current) setChosenUid(chosen === index ? null : node.uid);
              }}
              onFocus={(event) => {
                if (event.currentTarget.matches(':focus-visible')) reveal(index);
              }}
            >
              <span className="map-node-title">
                <InlineMathText text={node.title} />
              </span>
              <small>
                {node.date && `${node.date.slice(0, 4)} · `}
                {RECOMMEND_LANES[node.lane]}
                {node.cited_by_count > 0 && ` · 被引 ${node.cited_by_count}`}
              </small>
            </button>
          ))}
        </div>

        {chosen !== null && relations && size.width > 0 && (
          <ChosenDocument
            node={map.nodes[chosen]}
            entry={entries.find((entry) => entry.entry_uid === chosenUid)}
            box={boxes[chosen]}
            viewport={viewport}
            room={size}
            citesCount={relations.cites.length}
            citedByCount={relations.citedBy.length}
            renderEntry={renderEntry}
            onOpenPaper={onOpenPaper}
            onClose={close}
          />
        )}
        {fullscreen && <div className="map-feedback">{feedback}</div>}

        <div className="object-canvas-hud is-inline" role="toolbar" aria-label="脉络缩放">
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
            title="看全部（快捷键 0）"
            onClick={fitAll}
          >
            {Math.round(viewport.zoom * 100)}% · 看全部
          </button>
          <button
            type="button"
            className="object-canvas-btn"
            aria-label="放大"
            onClick={() => zoomBy(1.25)}
          >
            +
          </button>
          <button
            type="button"
            className="object-canvas-btn"
            onClick={() => setFullscreen(!fullscreen)}
          >
            {fullscreen ? '退出全屏' : '全屏'}
          </button>
        </div>
      </div>
      <p className="map-note">
        粗线串起的是主干：沿引用关系走得最多的一条线，从早到晚。点一篇，看它引用了谁、被谁引用。
        拖动平移，Ctrl / ⌘ + 滚轮或双指缩放。
        {map.unresolved > 0 &&
          ` 分类里有 ${map.unresolved} 篇缺 DOI 或 OpenAlex 尚未收录，图里没有。`}
        {map.left_out > 0 && ` 只用最近加入的文献去找，另有 ${map.left_out} 篇没有参与。`}
      </p>
    </div>
  );
}

/** The chosen document beside its card, on whichever side has the room. */
function ChosenDocument({
  node,
  entry,
  box,
  viewport,
  room,
  citesCount,
  citedByCount,
  renderEntry,
  onOpenPaper,
  onClose,
}: {
  node: RssMapNode;
  /** A paper of the collection itself has none: it was never recommended. */
  entry: RssEntry | undefined;
  box: CanvasBox;
  viewport: CanvasViewport;
  room: { width: number; height: number };
  citesCount: number;
  citedByCount: number;
  renderEntry: (entry: RssEntry) => ReactNode;
  onOpenPaper: (paperId: string) => void;
  onClose: () => void;
}) {
  const { zoom, panX, panY } = viewport;
  const top = box.y * zoom + panY;
  const bottom = top + box.height * zoom;
  const middle = (box.x + box.width / 2) * zoom + panX;
  const width = Math.min(560, room.width - 16);
  // Below the card there is less room than it looks: the zoom bar stands there.
  const roomBelow = room.height - bottom - 56;
  const roomAbove = top - 16;
  const paperId = node.paper_id;
  return (
    <div
      className="map-detail"
      data-canvas-own-wheel
      style={{
        width,
        left: Math.max(8, Math.min(middle - width / 2, room.width - width - 8)),
        ...(roomBelow >= roomAbove
          ? { top: bottom + 8, maxHeight: Math.max(0, roomBelow) }
          : { bottom: room.height - top + 8, maxHeight: Math.max(0, roomAbove) }),
      }}
    >
      <p>
        <span>
          {citesCount > 0 && <i className="is-cites" />}
          {citesCount > 0 ? `引用了图中 ${citesCount} 篇` : '没有引用图中的文献'}
        </span>
        <span>
          {citedByCount > 0 && <i className="is-cited-by" />}
          {citedByCount > 0 ? `被 ${citedByCount} 篇引用` : '尚未被图中的文献引用'}
        </span>
        <button type="button" aria-label="收起" onClick={onClose}>
          ×
        </button>
      </p>
      {entry ? (
        <ul className="paper-list">{renderEntry(entry)}</ul>
      ) : (
        <div className="map-detail-mine">
          <strong>
            <InlineMathText text={node.title} />
          </strong>
          {paperId && (
            <button type="button" className="button small" onClick={() => onOpenPaper(paperId)}>
              打开精读
            </button>
          )}
        </div>
      )}
    </div>
  );
}
