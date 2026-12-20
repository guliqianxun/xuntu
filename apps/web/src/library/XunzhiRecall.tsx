import { useLayoutEffect, useRef, useState } from 'react';
import { currentLocale } from '../app/i18n';
import { writtenAgo, type RecallQuote } from '../app/xunzhi-growth';

/**
 * 「寻之记得你写过」: one passage the reader wrote, word for word, with where and when. Nothing here
 * is generated; the text is shown exactly as stored, long ones folded after three lines.
 */
export function RecallCard({
  quote,
  canSwitch,
  onOpen,
  onNext,
  onMute,
}: {
  quote: RecallQuote;
  canSwitch: boolean;
  onOpen: () => void;
  onNext: () => void;
  onMute: () => void;
}) {
  const textRef = useRef<HTMLParagraphElement | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [folds, setFolds] = useState(false);
  useLayoutEffect(() => {
    setExpanded(false);
    const el = textRef.current;
    setFolds(Boolean(el && el.scrollHeight > el.clientHeight + 1));
  }, [quote.key]);
  const ago = writtenAgo(quote.written_at, Date.now() / 1000, currentLocale());
  return (
    <section className="analytics-section xunzhi-recall" aria-label="寻之记得你写过">
      <h3>寻之记得你写过</h3>
      <blockquote>
        <p ref={textRef} className={expanded ? 'is-expanded' : undefined}>
          {quote.text}
        </p>
        {(folds || expanded) && (
          <button
            type="button"
            className="xunzhi-recall-fold"
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? '收起' : '展开'}
          </button>
        )}
        <p className="xunzhi-recall-source">
          ——《{quote.title}》{quote.page !== null ? ` · 第 ${quote.page} 页` : ''} · {ago}
          {quote.zotero ? ' · 来自 Zotero' : ''}
        </p>
      </blockquote>
      <div className="xunzhi-recall-actions">
        <button type="button" className="button small" onClick={onOpen}>
          回到原处
        </button>
        {canSwitch && (
          <button type="button" className="button small" onClick={onNext}>
            换一条
          </button>
        )}
        <button type="button" className="button small" onClick={onMute}>
          不再提这条
        </button>
      </div>
    </section>
  );
}
