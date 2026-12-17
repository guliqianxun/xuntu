import type { RssMap } from './rss-types';

export const MAP_CARD = { width: 220, height: 72 };
const MAP_GAP = 14;
const MAP_YEAR_WIDTH = 56;
const MAP_REST_COLUMNS = 4;
const UNKNOWN_YEAR = '未知';

export type MapLayout = {
  /** Top left corner of each node's card, in the order of `map.nodes`. */
  cards: { x: number; y: number }[];
  bands: { label: string; y: number }[];
};

/**
 * Time runs down in bands. The trunk keeps the first column, so reading down it is reading the
 * line of development; everything else of those years stands beside it. Years that add nothing to
 * the trunk share the band of the next one that does while there is room, so that decades with a
 * paper each do not push the map out of sight. Works with no date come last.
 */
export function mapLayout(map: RssMap): MapLayout {
  const years = new Map<string, number[]>();
  map.nodes.forEach((node, index) => {
    const year = node.date.slice(0, 4) || UNKNOWN_YEAR;
    years.set(year, [...(years.get(year) ?? []), index]);
  });
  const trunk = new Set(map.trunk);
  const bands: { years: string[]; line: number[]; rest: number[] }[] = [];
  for (const [year, nodes] of [...years].sort(([a], [b]) => a.localeCompare(b))) {
    const line = nodes.filter((index) => trunk.has(index));
    const rest = nodes.filter((index) => !trunk.has(index));
    const open = bands.at(-1);
    const room = Math.max(1, line.length) * MAP_REST_COLUMNS;
    if (
      open &&
      !open.line.length &&
      year !== UNKNOWN_YEAR &&
      open.rest.length + rest.length <= room
    ) {
      open.years.push(year);
      open.line.push(...line);
      open.rest.push(...rest);
    } else bands.push({ years: [year], line, rest });
  }

  const cards: MapLayout['cards'] = [];
  const stepX = MAP_CARD.width + MAP_GAP;
  const stepY = MAP_CARD.height + MAP_GAP;
  let y = 0;
  const placed = bands.map((band) => {
    const top = y;
    band.line.forEach((index, row) => {
      cards[index] = { x: MAP_YEAR_WIDTH, y: top + row * stepY };
    });
    band.rest.forEach((index, n) => {
      cards[index] = {
        x: MAP_YEAR_WIDTH + (1 + (n % MAP_REST_COLUMNS)) * stepX,
        y: top + Math.floor(n / MAP_REST_COLUMNS) * stepY,
      };
    });
    y += Math.max(band.line.length, Math.ceil(band.rest.length / MAP_REST_COLUMNS)) * stepY;
    const [first, last] = [band.years[0], band.years[band.years.length - 1]];
    return { label: first === last ? first : `${first}–${last}`, y: top };
  });
  return { cards, bands: placed };
}

export function mapRelations(map: RssMap, index: number): { cites: number[]; citedBy: number[] } {
  return {
    cites: map.cites.filter(([citing]) => citing === index).map(([, cited]) => cited),
    citedBy: map.cites.filter(([, cited]) => cited === index).map(([citing]) => citing),
  };
}
