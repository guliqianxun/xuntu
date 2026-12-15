import { useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import {
  ATOMIC_INBOX_KINDS,
  FRAMEWORK_ATTRIBUTIONS,
  createInboxItem,
  type AtomicInboxItem,
  type AtomicInboxKind,
  type FrameworkAttribution,
  type ReadingClaim,
  type ReadingSource,
} from './reading-guide';
import { ReadingSourcePreview } from './ReadingSourcePreview';

type Props = {
  items: AtomicInboxItem[];
  activeClaim?: ReadingClaim;
  pendingSource?: ReadingSource;
  pdf: PDFDocumentProxy | null;
  disabled: boolean;
  pinBusy: boolean;
  annotationIdSet?: Set<string>;
  onAdd: (item: AtomicInboxItem) => void;
  onRemove: (id: string) => void;
  onPromoteToClaim: (id: string) => void;
  onAttachToClaim: (id: string, claimId: string) => void;
  onPinSource: (itemId: string, source: ReadingSource) => void;
  onOpenSource: (source: ReadingSource) => void;
};

export function AtomicInboxPanel({
  items,
  activeClaim,
  pendingSource,
  pdf,
  disabled,
  pinBusy,
  annotationIdSet,
  onAdd,
  onRemove,
  onPromoteToClaim,
  onAttachToClaim,
  onPinSource,
  onOpenSource,
}: Props) {
  const [kind, setKind] = useState<AtomicInboxKind>('snippet');
  const [attribution, setAttribution] = useState<FrameworkAttribution>('paper');
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [attachPending, setAttachPending] = useState(true);

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const attached = attachPending ? pendingSource : undefined;
    const trimmedTitle = title.trim();
    const trimmedBody = body.trim();
    if (!trimmedTitle && !trimmedBody && !attached) return;
    const next = createInboxItem({
      kind,
      title: trimmedTitle || undefined,
      body: trimmedBody || attached?.quote || '',
      attribution,
      source: attached,
    });
    onAdd(next);
    setTitle('');
    setBody('');
  }

  return (
    <details className="reading-inbox" open={items.length > 0 ? true : undefined}>
      <summary className="reading-inbox-summary">
        <span>L0 原子收件箱</span>
        <span className="reading-inbox-count">{items.length}</span>
      </summary>
      <form className="reading-inbox-form" onSubmit={handleSubmit}>
        <div className="reading-inbox-row">
          <select
            aria-label="原子记录类型"
            value={kind}
            disabled={disabled}
            onChange={(event) => {
              const nextKind = event.target.value as AtomicInboxKind;
              setKind(nextKind);
              if (nextKind === 'question') setAttribution('question');
            }}
          >
            {Object.entries(ATOMIC_INBOX_KINDS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <select
            aria-label="原子记录性质"
            value={attribution}
            disabled={disabled}
            onChange={(event) => setAttribution(event.target.value as FrameworkAttribution)}
          >
            {Object.entries(FRAMEWORK_ATTRIBUTIONS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </div>
        <input
          type="text"
          aria-label="原子条目简述"
          placeholder="一句话标题或关键术语（可选）"
          value={title}
          disabled={disabled}
          onChange={(event) => setTitle(event.target.value)}
        />
        <textarea
          aria-label="原子条目内容"
          rows={2}
          placeholder="随手记下数值、公式直觉、反例疑问或补充说明…"
          value={body}
          disabled={disabled}
          onChange={(event) => setBody(event.target.value)}
        />
        <div className="reading-inbox-submit-row">
          {pendingSource ? (
            <label className="reading-inbox-attach-toggle">
              <input
                type="checkbox"
                checked={attachPending}
                disabled={disabled}
                onChange={(event) => setAttachPending(event.target.checked)}
              />
              附带当前原文（p. {pendingSource.page}）
            </label>
          ) : (
            <span />
          )}
          <button
            type="submit"
            className="button small primary"
            disabled={
              disabled || (!title.trim() && !body.trim() && !(attachPending && pendingSource))
            }
          >
            ＋ 收进收件箱
          </button>
        </div>
      </form>

      {items.length > 0 ? (
        <ul className="reading-inbox-list" aria-label="原子收件箱条目">
          {items.map((item) => (
            <li key={item.id} className="reading-inbox-card">
              <div className="reading-inbox-card-head">
                <span className={`inbox-kind-badge kind-${item.kind}`}>
                  {ATOMIC_INBOX_KINDS[item.kind]}
                </span>
                <span className={`argument-attribution attribution-${item.attribution}`}>
                  {FRAMEWORK_ATTRIBUTIONS[item.attribution]}
                </span>
              </div>
              <strong className="reading-inbox-card-title">{item.title}</strong>
              {item.body && item.body !== item.title && (
                <p className="reading-inbox-card-body">{item.body}</p>
              )}
              {item.source && (
                <ReadingSourcePreview
                  source={item.source}
                  pdf={pdf}
                  onOpen={onOpenSource}
                  liveAnnotationExists={
                    annotationIdSet && item.source.annotationId
                      ? annotationIdSet.has(item.source.annotationId)
                      : undefined
                  }
                  onConfirmPin={!disabled ? (src) => onPinSource(item.id, src) : undefined}
                  pinBusy={pinBusy}
                />
              )}
              <div className="reading-inbox-card-actions">
                <button
                  type="button"
                  className="text-button"
                  disabled={disabled}
                  onClick={() => onPromoteToClaim(item.id)}
                >
                  升格为论点
                </button>
                {activeClaim && (
                  <button
                    type="button"
                    className="text-button"
                    disabled={disabled}
                    onClick={() => onAttachToClaim(item.id, activeClaim.id)}
                  >
                    挂入「{activeClaim.title.slice(0, 12) || '当前论点'}」
                  </button>
                )}
                <button
                  type="button"
                  className="text-button is-danger"
                  disabled={disabled}
                  onClick={() => onRemove(item.id)}
                >
                  移除
                </button>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="reading-inbox-empty">收件箱为空。</p>
      )}
    </details>
  );
}
