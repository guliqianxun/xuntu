/**
 * The topic canvases (#51) as the pages that list them, send papers to them and draw them see them.
 * Here, not in the canvas page, because the library and later the reader send papers in too.
 */
import { apiRaw as api } from './api.ts';

export type TopicColor = 'teal' | 'amber' | 'rose' | 'slate' | 'violet';
export type TopicSide = 'top' | 'right' | 'bottom' | 'left';

/** What a lens frame's axes fall back on (#55): the card's paper's year, and its number and
 *  single-select field values (option keys), as the library shows them; read only. */
export type PaperValues = { year: number | null; fields: Record<string, number | string> };

/** What a card's source is now, a short digest for each kind of change a card shows (#56); the
 *  card keeps the ones it saw in `attrs.seen`. */
export type SourceNow = Partial<Record<'seal' | 'marks' | 'self', string>>;

/** What the server reads a paper card's paper as: its metadata, or that it is not on this machine. */
export type PaperRef =
  | {
      state: 'ok';
      title: string;
      authors: string[];
      year: number | string | null;
      paper_values?: PaperValues;
      now?: SourceNow;
      /** The verdict seal the paper has now, if any. */
      verdict?: string;
    }
  | { state: 'missing_paper' };

/** Cards that point at one thing inside a paper (#54); the server reads what they say each time. */
export type ObjectKind = 'claim' | 'highlight' | 'anchor' | 'material' | 'problem' | 'note';
/** A page of a PDF or a block of a web page; the reader's `ReadingPlace`. */
export type ObjectPlace = { page: number; fraction: number } | { block: string };
/** What an object card's object reads as now: its words (cut to what a card shows) and where it
 *  is; or that it is not in its paper here; or that the paper is not on this machine. */
export type ObjectRef =
  | {
      state: 'ok';
      paper_title: string;
      year: number | string | null;
      place: ObjectPlace | null;
      heading?: string;
      text?: string;
      comment?: string;
      color?: string;
      tag?: string;
      tex?: string;
      region?: { page: number; rect: [number, number, number, number] };
      now?: SourceNow;
      verdict?: string;
      paper_values?: PaperValues;
    }
  | {
      state: 'missing_object';
      paper_title: string;
      year: number | string | null;
      paper_values?: PaperValues;
    }
  | { state: 'missing_paper' };

/** Rows as the server keeps them; `created_at` / `updated_at` / `ref` are its own. */
export type TopicFrame = {
  id: string;
  title: string;
  x: number;
  y: number;
  width: number;
  height: number;
  color: TopicColor | null;
  binding: Record<string, unknown>;
  created_at?: number;
  updated_at?: number;
};

export type TopicItem = {
  id: string;
  kind: 'paper' | 'free' | ObjectKind;
  ref_paper_id: string | null;
  ref_object_id: string | null;
  /** The paper's title when it was placed, shown only when the paper is not here. */
  label: string;
  title: string;
  body_markdown: string;
  x: number;
  y: number;
  width: number | null;
  height: number | null;
  color: TopicColor | null;
  frame_id: string | null;
  attrs: Record<string, unknown>;
  created_at?: number;
  updated_at?: number;
  ref?: PaperRef | ObjectRef;
};

export type TopicEdge = {
  id: string;
  from_item_id: string;
  to_item_id: string;
  from_side: TopicSide | null;
  to_side: TopicSide | null;
  kind: string;
  label: string;
  attrs: Record<string, unknown>;
  created_at?: number;
  updated_at?: number;
};

export type TopicSpace = {
  id: string;
  title: string;
  collection_id: string | null;
  attrs: Record<string, unknown>;
  created_at: number;
  updated_at: number;
  frames: TopicFrame[];
  items: TopicItem[];
  edges: TopicEdge[];
};

export type TopicConflict = { id: string; reason: 'changed' | 'deleted' };
/** A save's answer: the whole canvas, the rows (and the title) it left out (#71), and when it was
 *  written: null when it was not (#80). */
export type SavedSpace = TopicSpace & {
  written_at: number | null;
  conflicts: Record<string, TopicConflict[]>;
};

export type TopicSpaceSummary = {
  id: string;
  title: string;
  collection_id: string | null;
  item_count: number;
  updated_at: number;
};

const path = (id: string) => `/topic-spaces/${encodeURIComponent(id)}`;

/** A custom field a lens frame's axis can be bound to (#55): the library's own list, read only. */
export type AxisFieldLine = {
  key: string;
  label: string;
  type: 'number' | 'single_select';
  options: { key: string; label: string }[];
};

type SchemaField = {
  key: string;
  label: string;
  value_type: string;
  archived: boolean;
  options: { key: string; label: string }[];
};

/** The number and single-select fields not archived, in the library's order. */
export async function readAxisFields(signal?: AbortSignal): Promise<AxisFieldLine[]> {
  const schema = await api<{ fields: SchemaField[] }>('/custom-fields/schema', { signal });
  return schema.fields.flatMap((field) =>
    !field.archived && (field.value_type === 'number' || field.value_type === 'single_select')
      ? [
          {
            key: field.key,
            label: field.label,
            type: field.value_type,
            options: field.value_type === 'single_select' ? field.options : [],
          },
        ]
      : [],
  );
}

export async function listSpaces(collectionId?: string): Promise<TopicSpaceSummary[]> {
  const query = collectionId ? `?collection_id=${encodeURIComponent(collectionId)}` : '';
  return (await api<{ items: TopicSpaceSummary[] }>(`/topic-spaces${query}`)).items;
}

export function createSpace(title: string, collectionId?: string | null): Promise<TopicSpace> {
  return api<TopicSpace>('/topic-spaces', {
    method: 'POST',
    body: JSON.stringify({ title, ...(collectionId ? { collection_id: collectionId } : {}) }),
  });
}

/** The kinds of line readers wrote themselves, on any canvas, latest used first. */
export async function listEdgeKinds(): Promise<string[]> {
  return (await api<{ kinds: string[] }>('/topic-spaces/edge-kinds')).kinds;
}

export const readSpace = (id: string, signal?: AbortSignal) =>
  api<TopicSpace>(path(id), { signal });

/** One save of a canvas's changed rows (`canvas/topic-saving.ts`); `keepalive`: sent as the page goes. */
export const patchSpace = (id: string, patch: object, keepalive: boolean, signal: AbortSignal) =>
  api<SavedSpace>(path(id), { method: 'PATCH', body: JSON.stringify(patch), keepalive, signal });

/** What became of a save whose answer never came. One that has not come yet will not be written. */
export const settleSave = (id: string, save: { page: string; n: number }, signal: AbortSignal) =>
  api<SavedSpace>(`${path(id)}/saves/settle`, {
    method: 'POST',
    body: JSON.stringify(save),
    signal,
  });

export const renameSpace = (id: string, title: string) =>
  api<SavedSpace>(path(id), { method: 'PATCH', body: JSON.stringify({ title }) });

/** A canvas deleted from this page: an open one says at once that it is gone (#80 S17). */
export const TOPIC_CANVAS_DELETED_EVENT = 'xuntu:topic-canvas-deleted';
export async function deleteSpace(id: string) {
  await api(path(id), { method: 'DELETE' });
  window.dispatchEvent(new CustomEvent(TOPIC_CANVAS_DELETED_EVENT, { detail: { id } }));
}

/** Papers as cards; the server leaves out the ones already there. A batch past the limit is refused whole. */
export function sendPapers(id: string, paperIds: string[]) {
  return api<TopicSpace & { added: string[]; existing: string[] }>(`${path(id)}/items`, {
    method: 'POST',
    body: JSON.stringify({
      items: paperIds.map((paperId) => ({ kind: 'paper', ref_paper_id: paperId })),
    }),
  });
}

/** One thing inside a paper as a card; the server leaves it out when it is on this canvas already. */
export function sendObject(
  id: string,
  { kind, paperId, objectId }: { kind: ObjectKind; paperId: string; objectId: string },
) {
  return api<TopicSpace & { added: string[]; existing: string[] }>(`${path(id)}/items`, {
    method: 'POST',
    body: JSON.stringify({
      items: [{ kind, ref_paper_id: paperId, ref_object_id: objectId }],
    }),
  });
}

/** Cards a canvas holds, as the server counts them (`topic_spaces.MAX_ITEMS`). */
export const MAX_ITEMS = 1000;
const LAST = 'xuntu:topic-canvas-last@1';

/** The canvas the reader sent something to last, on this device (#54). */
export function rememberCanvas(id: string) {
  try {
    localStorage.setItem(LAST, id);
  } catch {
    // Without storage the list keeps its order.
  }
}

function lastCanvas(): string | null {
  try {
    return localStorage.getItem(LAST);
  } catch {
    return null;
  }
}

/** The canvases to send to: the one sent to last first and marked, each saying whether it is full. */
export function canvasChoices(list: TopicSpaceSummary[]) {
  const last = lastCanvas();
  const marked = list.map((space) => ({
    ...space,
    last: space.id === last,
    full: space.item_count >= MAX_ITEMS,
  }));
  return [...marked.filter((c) => c.last), ...marked.filter((c) => !c.last)];
}

/** What the reader is told after sending papers to a canvas. */
export function sendNotice(title: string, added: number, existing: number): string {
  if (!existing) return `已送入《${title}》`;
  if (!added) return `已在《${title}》上`;
  return `已送入《${title}》 ${added} 篇，${existing} 篇已在画布上`;
}

/** Opening a canvas is going to its own address, so Back returns to it and a reload stays. */
export const OPEN_TOPIC_CANVAS_EVENT = 'xuntu:open-topic-canvas';
export function openTopicCanvas(id: string) {
  window.dispatchEvent(new CustomEvent(OPEN_TOPIC_CANVAS_EVENT, { detail: { id } }));
}
