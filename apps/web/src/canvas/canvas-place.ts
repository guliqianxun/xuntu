import { fitCanvasBounds, type CanvasBox, type CanvasViewport } from '../ui/canvas-geometry.ts';
import type { PlacedCard } from './lens.ts';

/**
 * Where the reader was on a canvas. The viewport is how this device looks at the canvas, not what
 * is on it, so it is kept in this browser, per canvas, and never sent (#51). Leaving to read a
 * paper also keeps the selection and full screen for the way back, once, like the citation map's
 * MapPlace; a reload or a fresh visit finds only the viewport.
 */
export type CanvasPlace = { selected: string | null; fullscreen: boolean };

const VIEWS = 'xuntu:topic-canvas-views@1';
const PLACES = 'xuntu:topic-canvas-place@1';

function readMap<T>(storage: Storage, key: string): Record<string, T> {
  try {
    const kept = JSON.parse(storage.getItem(key) ?? '{}');
    return kept && typeof kept === 'object' ? kept : {};
  } catch {
    return {};
  }
}

function writeEntry<T>(storage: Storage, key: string, id: string, value: T | null) {
  try {
    const all = readMap<T>(storage, key);
    if (value === null) delete all[id];
    else all[id] = value;
    storage.setItem(key, JSON.stringify(all));
  } catch {
    // Without storage the canvas opens fitted to what is on it.
  }
}

export function recallViewport(spaceId: string): CanvasViewport | null {
  const kept = readMap<CanvasViewport>(localStorage, VIEWS)[spaceId];
  const finite = kept && [kept.panX, kept.panY, kept.zoom].every(Number.isFinite);
  return finite ? kept : null;
}

export const keepViewport = (spaceId: string, viewport: CanvasViewport) =>
  writeEntry(localStorage, VIEWS, spaceId, viewport);

export const forgetViewport = (spaceId: string) => writeEntry(localStorage, VIEWS, spaceId, null);

/** The place left on the way to a paper; taken once, so a later reload does not find it. */
export function takePlace(spaceId: string): CanvasPlace | null {
  const kept = readMap<CanvasPlace>(sessionStorage, PLACES)[spaceId] ?? null;
  writeEntry(sessionStorage, PLACES, spaceId, null);
  return kept;
}

export const keepPlace = (spaceId: string, place: CanvasPlace) =>
  writeEntry(sessionStorage, PLACES, spaceId, place);

/**
 * What a canvas opens on with no viewport kept: all of it. On a narrow screen life size, so a title
 * reads and takes a tap, at the top left of the first frame or of the card nearest the top left;
 * 「适应全部」 stays a button away.
 */
export function firstView(
  frames: readonly CanvasBox[],
  cards: Iterable<PlacedCard>,
  narrow: boolean,
  width: number,
  height: number,
): CanvasViewport {
  // Not the cards folded away in a tray: 「适应全部」 leaves them out too.
  const boxes = [...cards].filter((card) => card.visible).map((card) => card.drawn);
  if (!narrow) return fitCanvasBounds([...frames, ...boxes], width, height);
  const first = frames[0] ?? boxes.sort((a, b) => a.y + a.x - (b.y + b.x))[0];
  if (!first) return { panX: 16, panY: 16, zoom: 1 };
  return { panX: 12 - first.x, panY: 12 - first.y, zoom: 1 };
}
