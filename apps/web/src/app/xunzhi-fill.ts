/**
 * 寻之填框 (#57) between the canvas page and the 寻之 drawer, which do not know each other: the
 * frame head asks, the drawer fills, and the canvas reads itself again once something was put in.
 */
import { apiRaw as api } from './api.ts';

/** The frame a fill turn is for. */
export type FillFrame = {
  spaceId: string;
  spaceTitle: string;
  frameId: string;
  frameTitle: string;
};

const ASK = 'xuntu:xunzhi-fill-frame';
const FILLED = 'xuntu:topic-frame-filled';

/** 「寻之填框…」 pressed on a frame head: the shell opens the drawer for it. */
export function askXunzhiToFill(frame: FillFrame) {
  window.dispatchEvent(new CustomEvent<FillFrame>(ASK, { detail: frame }));
}

export function onAskToFill(handle: (frame: FillFrame) => void): () => void {
  const listener = (event: Event) => handle((event as CustomEvent<FillFrame>).detail);
  window.addEventListener(ASK, listener);
  return () => window.removeEventListener(ASK, listener);
}

/** A canvas a confirmed fill wrote to, for its open page to read again. */
export type Filled = { spaceId: string };

export function frameFilled(filled: Filled) {
  window.dispatchEvent(new CustomEvent<Filled>(FILLED, { detail: filled }));
}

export function onFrameFilled(handle: (filled: Filled) => void): () => void {
  const listener = (event: Event) => handle((event as CustomEvent<Filled>).detail);
  window.addEventListener(FILLED, listener);
  return () => window.removeEventListener(FILLED, listener);
}

/** The frame head's entry: only with a model to ask (S7); unknown counts as none. */
export function fillEntry(configured: boolean | null): { disabled: boolean; title: string } {
  return configured
    ? { disabled: false, title: '让寻之从文献里找摘录，填进这个框' }
    : { disabled: true, title: '还没配模型，寻之用不了。到「设置 → 模型与助手」配好再来' };
}

/** What the drawer's input starts with; the reader goes on with what to look for. */
export function fillPrompt(frameTitle: string): string {
  return `从文献里找能放进「${frameTitle}」的摘录：`;
}

/** Whether 寻之 has a model to ask; a failed question counts as none. */
export function readXunzhiReady(): Promise<boolean> {
  return api<{ configured: boolean }>('/agent/capabilities').then(
    (caps) => Boolean(caps.configured),
    () => false,
  );
}
