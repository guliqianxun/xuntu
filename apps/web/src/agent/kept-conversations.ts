import { useEffect, useState } from 'react';
import { api } from '../app/api';

/** A highlight an exchange is linked to; quote and place as they were when linked. */
export type ConversationLink = {
  highlight_id: string;
  quote: string;
  /** "p.4", or the web block. */
  location: string;
  /** False once the highlight is gone: nothing to jump to. */
  anchored: boolean;
};

/** An exchange with 「寻之」 kept on a document, as it was when kept. */
export type KeptConversation = {
  id: string;
  message_id: string;
  question: string;
  answer: string;
  model_label: string;
  /** Every [p.N] in the answer is a page of this document, so it can be followed. */
  pages_here: boolean;
  /** Unix seconds. */
  asked_at: number;
  /** Empty: free, about the whole document. */
  links: ConversationLink[];
};

const KEPT_CHANGED = 'xuntu:kept-conversations-changed';
type Kept = { paperId: string; items: KeptConversation[] };
const NONE: KeptConversation[] = [];

const base = (paperId: string) => `/papers/${encodeURIComponent(paperId)}/conversations`;

/** The server answers every change with the document's whole list, so open views need no reload. */
const announce = (paperId: string) => (items: KeptConversation[]) => {
  window.dispatchEvent(new CustomEvent<Kept>(KEPT_CHANGED, { detail: { paperId, items } }));
  return items;
};

/** 留: the answer and its question go on the document, beside its annotations. */
export const keepConversation = (paperId: string, messageId: string) =>
  api<KeptConversation[]>(base(paperId), {
    method: 'POST',
    body: JSON.stringify({ message_id: messageId }),
  }).then(announce(paperId));

export const dropConversation = (paperId: string, id: string) =>
  api<KeptConversation[]>(`${base(paperId)}/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  }).then(announce(paperId));

export const linkConversation = (paperId: string, id: string, highlightId: string) =>
  api<KeptConversation[]>(`${base(paperId)}/${encodeURIComponent(id)}/links`, {
    method: 'POST',
    body: JSON.stringify({ highlight_id: highlightId }),
  }).then(announce(paperId));

export const unlinkConversation = (paperId: string, id: string, highlightId: string) =>
  api<KeptConversation[]>(
    `${base(paperId)}/${encodeURIComponent(id)}/links?highlight_id=${encodeURIComponent(highlightId)}`,
    { method: 'DELETE' },
  ).then(announce(paperId));

/** What is kept on this document, current across the drawer and the sidebar. */
export function useKeptConversations(paperId: string | null): KeptConversation[] {
  const [kept, setKept] = useState<Kept | null>(null);
  useEffect(() => {
    if (!paperId) return;
    let live = true;
    const onChange = (event: Event) => {
      const next = (event as CustomEvent<Kept>).detail;
      if (next.paperId === paperId) setKept(next);
    };
    window.addEventListener(KEPT_CHANGED, onChange);
    // A failed load shows nothing kept; keeping again is harmless and brings the list back.
    api<KeptConversation[]>(base(paperId)).then(
      (items) => live && setKept({ paperId, items }),
      () => undefined,
    );
    return () => {
      live = false;
      window.removeEventListener(KEPT_CHANGED, onChange);
    };
  }, [paperId]);
  return kept && kept.paperId === paperId ? kept.items : NONE;
}
