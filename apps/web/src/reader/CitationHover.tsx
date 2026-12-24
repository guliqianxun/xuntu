import { useEffect, useRef, useState, type RefObject } from 'react';
import { flushSync } from 'react-dom';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { copyTextToClipboard } from '../app/clipboard';
import { citationPreview, type CitationPreview } from './citation-preview';
import '../ui/popover.css';
import './citation-hover.css';

const ANCHOR = '--citation-hover-link';
/** Long enough that crossing a link on the way elsewhere shows nothing. */
const SHOW_AFTER = 250;
/** Long enough to move from the link into the card. */
const HIDE_AFTER = 220;

/**
 * 引用悬停: resting on a citation link shows the bibliography entry it points at, beside the
 * link. The page does not move and nothing else opens; the card leaves with the pointer.
 */
export function CitationHover({
  pdf,
  pane,
}: {
  pdf: PDFDocumentProxy;
  /** The scrolling element the PDF pages are rendered in. */
  pane: RefObject<HTMLElement | null>;
}) {
  const card = useRef<HTMLDivElement>(null);
  const [preview, setPreview] = useState<CitationPreview | null>(null);
  const [copied, setCopied] = useState<'title' | 'entry' | null>(null);

  useEffect(() => {
    const root = pane.current;
    const popover = card.current;
    if (!root || !popover) return;
    /** The link under the pointer or holding focus. */
    let over: HTMLElement | null = null;
    /** The link the open card belongs to. */
    let shown: HTMLElement | null = null;
    let timer = 0;

    const close = () => {
      window.clearTimeout(timer);
      shown?.style.removeProperty('anchor-name');
      shown = null;
      if (popover.matches(':popover-open')) popover.hidePopover();
    };
    const leave = () => {
      over = null;
      window.clearTimeout(timer);
      timer = window.setTimeout(close, HIDE_AFTER);
    };
    const rest = (link: HTMLElement) => {
      over = link;
      window.clearTimeout(timer);
      if (link === shown) return;
      timer = window.setTimeout(async () => {
        const page = Number(link.closest<HTMLElement>('[data-pdf-page]')?.dataset.pdfPage);
        const id = link.dataset.annotationId;
        const found = page && id ? await citationPreview(pdf, page, id) : null;
        // The pointer may have moved on while the entry was being read.
        if (over !== link) return;
        if (!found) return close();
        shown?.style.removeProperty('anchor-name');
        shown = link;
        link.style.setProperty('anchor-name', ANCHOR);
        // Browsers without CSS anchor positioning place the card from these instead.
        const rect = link.getBoundingClientRect();
        const below = rect.bottom + 4;
        popover.style.setProperty(
          '--popover-left',
          `${Math.round(Math.max(8, Math.min(rect.left, window.innerWidth - 448)))}px`,
        );
        popover.style.setProperty(
          '--popover-top',
          `${Math.round(below + 200 <= window.innerHeight ? below : Math.max(8, rect.top - 204))}px`,
        );
        flushSync(() => {
          setCopied(null);
          setPreview(found);
        });
        if (!popover.matches(':popover-open')) popover.showPopover();
      }, SHOW_AFTER);
    };

    const linkAt = (target: EventTarget | null) => {
      const link = target instanceof Element ? target.closest('.linkAnnotation') : null;
      return link instanceof HTMLElement && link.dataset.annotationId ? link : null;
    };
    const onPointerOver = (event: PointerEvent) => {
      // A finger has no resting position: a tap on a link is a jump.
      if (event.pointerType === 'touch') return;
      const link = linkAt(event.target);
      if (link) rest(link);
      else if (over) leave();
    };
    const onFocusIn = (event: FocusEvent) => {
      const link = linkAt(event.target);
      if (link) rest(link);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close();
    };
    const stay = () => window.clearTimeout(timer);

    root.addEventListener('pointerover', onPointerOver);
    root.addEventListener('pointerleave', leave);
    root.addEventListener('focusin', onFocusIn);
    root.addEventListener('focusout', leave);
    // The card is tied to where the link was; following the link or scrolling leaves it behind.
    root.addEventListener('pointerdown', close);
    root.addEventListener('scroll', close, { passive: true });
    popover.addEventListener('pointerenter', stay);
    popover.addEventListener('pointerleave', leave);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      root.removeEventListener('pointerover', onPointerOver);
      root.removeEventListener('pointerleave', leave);
      root.removeEventListener('focusin', onFocusIn);
      root.removeEventListener('focusout', leave);
      root.removeEventListener('pointerdown', close);
      root.removeEventListener('scroll', close);
      popover.removeEventListener('pointerenter', stay);
      popover.removeEventListener('pointerleave', leave);
      document.removeEventListener('keydown', onKeyDown);
      close();
    };
  }, [pdf, pane]);

  function copy(what: 'title' | 'entry', text: string) {
    void copyTextToClipboard(text).then((done) => setCopied(done ? what : null));
  }

  const titleAt = preview?.title ? preview.text.indexOf(preview.title) : -1;
  return (
    <div
      ref={card}
      popover="manual"
      className="anchored-popover citation-hover"
      role="group"
      aria-label="引用预览"
    >
      {preview && (
        <>
          <p className="citation-hover-meta">参考文献 · p.{preview.page}</p>
          <p className="citation-hover-text">
            {titleAt >= 0 && preview.title ? (
              <>
                {preview.text.slice(0, titleAt)}
                <strong>{preview.title}</strong>
                {preview.text.slice(titleAt + preview.title.length)}
              </>
            ) : (
              preview.text
            )}
          </p>
          <div className="citation-hover-actions">
            {preview.title && (
              <button
                type="button"
                className="button small"
                title="复制加粗的那一段"
                onClick={() => copy('title', preview.title!)}
              >
                {copied === 'title' ? '已复制标题' : '复制标题'}
              </button>
            )}
            <button
              type="button"
              className="button small"
              onClick={() => copy('entry', preview.text)}
            >
              {copied === 'entry' ? '已复制整条' : '复制整条'}
            </button>
          </div>
        </>
      )}
    </div>
  );
}
