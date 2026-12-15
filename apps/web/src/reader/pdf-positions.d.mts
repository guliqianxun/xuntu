export type PositionPage = { pageIndex: number; rects: [number, number, number, number][] };
export function positionPages(position: unknown): PositionPage[];
export function positionPageLabel(position: unknown): string;
