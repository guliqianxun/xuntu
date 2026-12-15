import { useLayoutEffect, useRef } from 'react';
import { viewportRect, type ViewportTransform } from './paper-reader-state';
import type { MachineTextPage } from './machine-text-selection';
import './machine-text-layer.css';

/** Fitted machine text stays separate from native glyphs; visual previews use original layout boxes. */
export function MachineTextLayer({
  page,
  viewport,
  onReady,
}: {
  page: MachineTextPage;
  viewport: ViewportTransform;
  onReady: () => void;
}) {
  const root = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = root.current;
    if (!element) return;
    for (const span of element.querySelectorAll<HTMLElement>('[data-machine-span]')) {
      span.style.transform = '';
      const measured = span.getBoundingClientRect().width;
      const target = Number(span.dataset.width);
      if (measured > 0) span.style.transform = `scaleX(${target / measured})`;
    }
    onReady();
  }, [page, viewport, onReady]);
  return (
    <div
      ref={root}
      className="machine-text-layer"
      style={{ width: viewport.width, height: viewport.height }}
      data-machine-page={page.page_index}
      aria-label="机器解析文字，未核验；保存整段框位置"
    >
      {page.spans.map((span) => {
        const rect = viewportRect(span.pdf_rect, viewport);
        return (
          <span
            key={span.id}
            data-machine-span={span.id}
            data-width={rect.width}
            style={{ left: rect.left, top: rect.top, fontSize: rect.height, height: rect.height }}
          >
            {span.text}
          </span>
        );
      })}
    </div>
  );
}
