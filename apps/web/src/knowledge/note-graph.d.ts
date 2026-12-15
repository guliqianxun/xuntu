export type NoteGraphAnchor = {
  id?: string;
  native_annotation_id?: string;
  source_sha256?: string;
  type?: string;
  text?: string;
  position?: {
    pageIndex?: number;
    rects?: number[][];
    nextPageRects?: number[][];
    additionalPages?: { pageIndex: number; rects: number[][] }[];
  };
};
export type NoteGraphStatus = { busy: boolean; error: string; navigationBlocked: boolean };
export function mountNoteGraph(
  root: HTMLElement,
  options: {
    api: string;
    lightweight?: boolean;
    project: string;
    actor: () => { id: string; kind: 'human' };
    anchor: () => string | null;
    anchorSnapshot?: (id: string | null) => NoteGraphAnchor | null;
    annotationRevision: () => string;
    beforeAnchor: () => Promise<void>;
    draft?: () => string;
    /** Returned text enters the error panel; return an empty value after successful navigation. */
    navigate: (id: string | null, anchor: NoteGraphAnchor | null | undefined) => string | void;
    onStatus?: (status: NoteGraphStatus) => void;
  },
): { reload: () => Promise<void>; destroy: () => void };
