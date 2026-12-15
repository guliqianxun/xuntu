import type { NoteGraphAnchor } from '../knowledge/note-graph';
export function resolveAnchorNavigation(
  anchor: NoteGraphAnchor | null | undefined,
  annotations: { id: string; type: string; text?: string; position: object }[],
  sourceSha256: string,
):
  | { kind: 'unavailable'; message: string }
  | { kind: 'current'; location: { annotationID: string }; message?: string }
  | { kind: 'historical'; location: { pageIndex: number }; message: string };
