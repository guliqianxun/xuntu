import type { TextContent } from 'pdfjs-dist/types/src/display/api';
import type { MachineTextPage } from './machine-text-selection';

export type TextLayerMode = 'auto' | 'native' | 'machine';

/** Compare native text in each parsed region, rather than mistaking a caption for body text. */
export function needsMachineText(content: TextContent, page: MachineTextPage): boolean {
  if (page.status !== 'supported') return false;
  const length = (text: string) => [...text.replace(/\s/g, '')].length;
  const items = content.items.filter((item) => 'str' in item && item.str.trim());
  if (!items.length) return page.spans.some((span) => span.text.trim());
  // Unsupported vertical/rotated glyph geometry must not displace readable native text.
  if (
    items.some(
      (item) =>
        'str' in item &&
        (item.dir === 'ttb' ||
          Math.abs(item.transform[1]) > 0.01 ||
          Math.abs(item.transform[2]) > 0.01),
    )
  )
    return false;
  let expected = 0;
  let missing = 0;
  for (const span of page.spans) {
    const count = length(span.text);
    if (!count) continue;
    const [left, bottom, right, top] = span.pdf_rect;
    let native = 0;
    for (const item of items) {
      if (!('str' in item)) continue;
      const itemLeft = item.transform[4];
      const itemRight = itemLeft + item.width;
      const y = item.transform[5] + item.height / 2;
      if (y >= bottom - 2 && y <= top + 2 && item.width > 0) {
        const overlap = Math.max(0, Math.min(right + 2, itemRight) - Math.max(left - 2, itemLeft));
        native += length(item.str) * Math.min(1, overlap / item.width);
      }
    }
    expected += count;
    // Small OCR/line-breaking differences do not justify replacing genuine native text.
    if (native < count * 0.6) missing += count - native;
  }
  return expected >= 20 && missing >= Math.min(80, expected * 0.6) && missing / expected > 0.35;
}
