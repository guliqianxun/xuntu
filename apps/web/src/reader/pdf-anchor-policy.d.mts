import type { FixedAnchor } from './paper-reader-state';
export function resolveAnchorNavigation(
  anchor: FixedAnchor | null | undefined,
  annotations: { id: string; type: string; text?: string; position: object }[],
  sourceSha256: string,
):
  | { kind: 'unavailable'; message: string }
  | { kind: 'current'; location: { annotationID: string }; message?: string }
  | { kind: 'historical'; location: { pageIndex: number }; message: string };
