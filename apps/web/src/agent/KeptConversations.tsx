import { useState } from 'react';
import { RichMarkdownView } from '../ui';
import {
  dropConversation,
  linkConversation,
  unlinkConversation,
  type ConversationLink,
  type KeptConversation,
} from './kept-conversations';
import './kept-conversations.css';

/** Where an exchange belongs, in a word: the whole document until it is linked to highlights. */
function whereOf(links: ConversationLink[]): string {
  if (!links.length) return '全文';
  return links.length === 1 ? links[0].location || '1 处高亮' : `${links.length} 处高亮`;
}

/**
 * 「所有标注」, above the passages: the exchanges with 「寻之」 kept on this document. The reader's own
 * question is the note; the answer folds under it. Placed as a note is: free, or linked to the
 * highlight that is selected.
 */
export function KeptConversations({
  paperId,
  items,
  selectedHighlightId,
  onJumpPage,
  onJumpHighlight,
}: {
  paperId: string;
  items: KeptConversation[];
  selectedHighlightId: string | null;
  /** Absent when this view has no PDF pages to go to. */
  onJumpPage?: (page: number) => void;
  onJumpHighlight: (highlightId: string) => void;
}) {
  const [error, setError] = useState('');
  /** Each edit clears the last one's error. */
  const run = (edit: Promise<unknown>) => {
    setError('');
    edit.catch((failure: Error) => setError(failure.message));
  };
  if (!items.length) return null;
  return (
    <section className="kept-conversations" aria-label="留下的对话">
      {items.map((item) => (
        <details key={item.id} className="kept-conversation" data-conversation-id={item.id}>
          <summary>
            <span className="kept-conversation-where">{whereOf(item.links)}</span>
            <span className="kept-conversation-question">{item.question}</span>
          </summary>
          {item.links.length > 0 && (
            <ul className="kept-conversation-links" aria-label="关联的高亮">
              {item.links.map((link) => (
                <li key={link.highlight_id}>
                  <button
                    type="button"
                    className="kept-conversation-link"
                    disabled={!link.anchored}
                    title={link.anchored ? '跳到这条高亮' : '这条高亮已删除，只留下当时的原话'}
                    onClick={() => onJumpHighlight(link.highlight_id)}
                  >
                    <span>
                      <b>{link.location}</b> {link.quote || '原文区域'}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="kept-conversation-unlink"
                    aria-label={`取消关联 ${link.location}`}
                    title="取消关联"
                    onClick={() => run(unlinkConversation(paperId, item.id, link.highlight_id))}
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
          <p className="kept-conversation-source">
            寻之{item.model_label && ` · ${item.model_label}`} ·{' '}
            {new Date(item.asked_at * 1000).toLocaleDateString()}
          </p>
          <RichMarkdownView
            content={item.answer}
            className="kept-conversation-answer"
            onCitationClick={
              onJumpPage && item.pages_here
                ? (cite) => cite.page && onJumpPage(cite.page)
                : undefined
            }
          />
          <div className="kept-conversation-actions">
            <button
              type="button"
              className="text-button"
              disabled={
                !selectedHighlightId ||
                item.links.some((link) => link.highlight_id === selectedHighlightId)
              }
              title={selectedHighlightId ? undefined : '先选中一条高亮'}
              onClick={() =>
                selectedHighlightId && run(linkConversation(paperId, item.id, selectedHighlightId))
              }
            >
              关联当前高亮
            </button>
            <button
              type="button"
              className="text-button"
              onClick={() => run(dropConversation(paperId, item.id))}
            >
              删除
            </button>
          </div>
        </details>
      ))}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

/** On a highlight's own card: the exchanges linked to it. Each opens its card in the same panel. */
export function ConversationMentions({
  items,
  highlightId,
}: {
  items: KeptConversation[];
  highlightId: string;
}) {
  const linked = items.filter((item) =>
    item.links.some((link) => link.highlight_id === highlightId),
  );
  return linked.map((item) => (
    <button
      key={item.id}
      type="button"
      className="conversation-mention"
      title="展开这段对话"
      onClick={(event) => {
        const card = event.currentTarget
          .closest('.reading-guide')
          ?.querySelector<HTMLDetailsElement>(`[data-conversation-id="${CSS.escape(item.id)}"]`);
        if (!card) return;
        card.open = true;
        card.scrollIntoView({ block: 'nearest' });
        card.querySelector('summary')?.focus({ preventScroll: true });
      }}
    >
      <span>对话：{item.question}</span>
    </button>
  ));
}
