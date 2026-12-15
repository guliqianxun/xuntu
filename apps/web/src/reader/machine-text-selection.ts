import type { PdfRect, SelectionExcerpt } from './paper-reader-state';

export type MachineTextSource = {
  kind: 'mineru_layout';
  source_sha256: string;
  archive_sha256: string;
  layout_member: string;
  layout_sha256: string;
  segments: {
    span_id: string;
    json_pointer: string;
    start: number;
    end: number;
    page_index?: number;
  }[];
  offset_unit: 'unicode_codepoint';
  precision: 'layout_span';
};
export type MachineTextSpan = {
  id: string;
  kind: 'machine_text';
  text: string;
  bbox: PdfRect;
  pdf_rect: PdfRect;
  location_precision: 'layout_span';
  provenance: {
    source_sha256: string;
    archive_sha256: string;
    layout_member: string;
    layout_sha256: string;
    json_pointer: string;
    span_type: 'text';
    raw_score: number | null;
  };
};
export type MachineTextPage = {
  page_index: number;
  width: number;
  height: number;
  status: 'supported' | 'unsupported';
  reason: string | null;
  spans: MachineTextSpan[];
};
export type MachineTextLayout = {
  schema: 'mineru-layout@1';
  origin: 'machine';
  source_sha256: string;
  archive_sha256: string;
  layout_member: string;
  layout_sha256: string;
  pages: MachineTextPage[];
};
const identityFields = [
  'source_sha256',
  'archive_sha256',
  'layout_member',
  'layout_sha256',
] as const;
function requireValue(
  condition: unknown,
  message = '机器文字数据无效，已保留原生 PDF 阅读。',
): asserts condition {
  if (!condition) throw new Error(message);
}
function record(value: unknown): Record<string, unknown> {
  requireValue(value !== null && typeof value === 'object' && !Array.isArray(value));
  return value as Record<string, unknown>;
}
function finite(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}
function rectangle(value: unknown, width: number, height: number): value is PdfRect {
  return (
    Array.isArray(value) &&
    value.length === 4 &&
    value.every(finite) &&
    value[0] >= 0 &&
    value[1] >= 0 &&
    value[0] < value[2] &&
    value[1] < value[3] &&
    value[2] <= width &&
    value[3] <= height
  );
}
/** The server verifies the ZIP/PDF; the browser also binds every selectable span to this response. */
export function readMachineTextLayout(
  value: unknown,
  sourceSha256: string,
  pageCount: number,
): MachineTextLayout {
  const layout = record(value);
  requireValue(layout.schema === 'mineru-layout@1' && layout.origin === 'machine');
  requireValue(layout.source_sha256 === sourceSha256 && /^[a-f0-9]{64}$/.test(sourceSha256));
  requireValue(
    ['archive_sha256', 'layout_sha256'].every(
      (key) => typeof layout[key] === 'string' && /^[a-f0-9]{64}$/.test(layout[key] as string),
    ),
  );
  requireValue(typeof layout.layout_member === 'string' && layout.layout_member.length > 0);
  requireValue(layout.location_precision === 'layout_span');
  const coordinates = record(layout.coordinates);
  requireValue(
    coordinates.bbox === 'layout_points_top_left' &&
      coordinates.pdf_rect === 'pdf_user_space_bottom_left',
  );
  requireValue(Array.isArray(layout.pages) && layout.pages.length === pageCount);
  const ids = new Set<string>();
  let count = 0;
  for (const [index, rawPage] of layout.pages.entries()) {
    const page = record(rawPage);
    requireValue(
      page.page_index === index &&
        finite(page.width) &&
        page.width > 0 &&
        finite(page.height) &&
        page.height > 0,
    );
    requireValue(page.status === 'supported' || page.status === 'unsupported');
    requireValue(page.reason === null || typeof page.reason === 'string');
    requireValue(
      Array.isArray(page.spans) && (page.status === 'supported' || page.spans.length === 0),
    );
    for (const rawSpan of page.spans) {
      const span = record(rawSpan),
        provenance = record(span.provenance);
      requireValue(
        typeof span.id === 'string' &&
          /^mineru-layout:[a-f0-9]{64}$/.test(span.id) &&
          !ids.has(span.id),
      );
      ids.add(span.id);
      requireValue(span.kind === 'machine_text' && span.location_precision === 'layout_span');
      requireValue(
        typeof span.text === 'string' &&
          !!span.text.trim() &&
          Array.from(span.text).length <= 100000,
      );
      requireValue(
        rectangle(span.bbox, page.width, page.height) &&
          rectangle(span.pdf_rect, page.width, page.height),
      );
      const [left, top, right, bottom] = span.bbox;
      requireValue(
        span.pdf_rect.every(
          (number, i) =>
            number ===
            [left, (page.height as number) - bottom, right, (page.height as number) - top][i],
        ),
      );
      requireValue(identityFields.every((key) => provenance[key] === layout[key]));
      requireValue(
        provenance.span_type === 'text' &&
          (provenance.raw_score === null || finite(provenance.raw_score)),
      );
      requireValue(
        typeof provenance.json_pointer === 'string' &&
          /^\/pdf_info\/\d+\/para_blocks\//.test(provenance.json_pointer) &&
          /\/lines\/\d+\/spans\/\d+$/.test(provenance.json_pointer),
      );
      count += 1;
      requireValue(count <= 200000);
    }
  }
  return value as MachineTextLayout;
}

/** DOM offsets count UTF-16 units; the storage contract counts Unicode codepoints. */
export function codepointOffset(text: string, utf16Offset: number): number {
  requireValue(
    Number.isInteger(utf16Offset) && utf16Offset >= 0 && utf16Offset <= text.length,
    '文字选区偏移无效。',
  );
  const before = text.charCodeAt(utf16Offset - 1),
    after = text.charCodeAt(utf16Offset);
  requireValue(
    !(before >= 0xd800 && before <= 0xdbff && after >= 0xdc00 && after <= 0xdfff),
    '选区切开了一个 Unicode 字符，请重新选择。',
  );
  return Array.from(text.slice(0, utf16Offset)).length;
}
export type MachineTextBoundary = { spanId: string; offset: number };
/** Boundaries use codepoints and document order. Geometry deliberately stays at full-span precision. */
export function machineTextExcerpt(
  layout: MachineTextLayout,
  pageIndex: number,
  start: MachineTextBoundary,
  end: MachineTextBoundary,
  endPageIndex = pageIndex,
): SelectionExcerpt {
  requireValue(
    Number.isInteger(pageIndex) &&
      Number.isInteger(endPageIndex) &&
      pageIndex >= 0 &&
      endPageIndex >= pageIndex &&
      endPageIndex < layout.pages.length,
    '选区页码无效。',
  );
  const pages = layout.pages.slice(pageIndex, endPageIndex + 1);
  requireValue(
    pages.every((page) => page.status === 'supported' && page.spans.length > 0),
    '跨页选区包含空白页或不支持的机器文字页；没有保存或截断，请缩小选区。',
  );
  const flattened = pages.flatMap((page) =>
    page.spans.map((span) => ({ pageIndex: page.page_index, span })),
  );
  let first = flattened.findIndex(
    (item) => item.pageIndex === pageIndex && item.span.id === start.spanId,
  );
  let last = flattened.findIndex(
    (item) => item.pageIndex === endPageIndex && item.span.id === end.spanId,
  );
  requireValue(first >= 0 && last >= first, '选区必须按原始阅读顺序，且片段属于对应页。');
  let from = start.offset,
    to = end.offset;
  requireValue(
    Number.isInteger(from) &&
      from >= 0 &&
      from <= Array.from(flattened[first].span.text).length &&
      Number.isInteger(to) &&
      to >= 0 &&
      to <= Array.from(flattened[last].span.text).length,
    '文字选区偏移无效。',
  );
  if (first < last && from === Array.from(flattened[first].span.text).length) {
    first += 1;
    from = 0;
  }
  if (first < last && to === 0) {
    last -= 1;
    to = Array.from(flattened[last].span.text).length;
  }
  requireValue(
    first <= last && last - first < 200,
    '机器文字超过 200 个片段；没有保存或截断，请缩小选区。',
  );
  const selected = flattened.slice(first, last + 1);
  const firstPage = selected[0].pageIndex,
    finalPage = selected.at(-1)!.pageIndex;
  const multipage = firstPage !== finalPage;
  const positions: { pageIndex: number; rects: PdfRect[] }[] = [];
  const segments: MachineTextSource['segments'] = [];
  let text = '',
    previousLine: string | null = null,
    previousPage: number | null = null;
  for (const [index, item] of selected.entries()) {
    const { span } = item,
      chars = Array.from(span.text);
    const a = index === 0 ? from : 0,
      b = index === selected.length - 1 ? to : chars.length;
    requireValue(a < b, '请选择机器文字后再创建高亮。');
    const pointer = span.provenance.json_pointer;
    const line = pointer.slice(0, pointer.lastIndexOf('/spans/'));
    if (previousLine !== null && (line !== previousLine || item.pageIndex !== previousPage))
      text += '\n';
    text += chars.slice(a, b).join('');
    previousLine = line;
    previousPage = item.pageIndex;
    segments.push({
      span_id: span.id,
      json_pointer: pointer,
      start: a,
      end: b,
      ...(multipage ? { page_index: item.pageIndex } : {}),
    });
    if (positions.at(-1)?.pageIndex !== item.pageIndex)
      positions.push({ pageIndex: item.pageIndex, rects: [] });
    positions.at(-1)!.rects.push([...span.pdf_rect]);
  }
  requireValue(
    text.trim().length > 0 && Array.from(text).length <= 20000,
    '选区为空或超过 20,000 字符；没有保存或截断，请缩小选区。',
  );
  return {
    text,
    position: { ...positions[0], ...(multipage ? { additionalPages: positions.slice(1) } : {}) },
    xuntu_text_source: {
      kind: 'mineru_layout',
      source_sha256: layout.source_sha256,
      archive_sha256: layout.archive_sha256,
      layout_member: layout.layout_member,
      layout_sha256: layout.layout_sha256,
      segments,
      offset_unit: 'unicode_codepoint',
      precision: 'layout_span',
    },
  };
}
