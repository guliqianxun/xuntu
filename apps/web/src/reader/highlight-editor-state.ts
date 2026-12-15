import type {
  AnnotationDocument,
  NativeAnnotation,
  PdfRect,
  SelectionExcerpt,
} from './paper-reader-state';

/** `use` is only a suggestion (shown in 设置 → 关于); colours carry no meaning in the data. */
export const HIGHLIGHT_COLORS = [
  { label: '黄色', color: '#ffd400', use: '观点', hint: '作者的主张与结论' },
  { label: '红色', color: '#ff6666', use: '对我重要', hint: '与课题直接相关、要回头用' },
  { label: '绿色', color: '#5fb236', use: '证据', hint: '数据、实验结果、图表读数' },
  { label: '蓝色', color: '#2ea8e5', use: '方法与背景', hint: '方法细节、相关工作、引用线索' },
  { label: '紫色', color: '#a28ae5', use: '解释', hint: '定义、术语、解释性说明' },
] as const;

export type HighlightPatch = { color?: string; comment?: string };
export type AnnotationEditPolicy = {
  readOnlyReason: string | null;
  deleteDisabledReason: string | null;
};

/** An image region has coordinates and an explicit human owner, but no extracted text or entity. */
export function addAreaAnnotation(
  document: AnnotationDocument,
  pageIndex: number,
  rect: PdfRect,
  id: string,
  createdAt: string,
  color: string = HIGHLIGHT_COLORS[0].color,
): AnnotationDocument {
  const current = document.configuration.annotators.find(
    (item) => item.id === document.configuration.current_annotator,
  );
  if (current?.kind !== 'human') throw new Error('当前操作者必须是人工标注员。');
  if (
    !Number.isSafeInteger(pageIndex) ||
    pageIndex < 0 ||
    !Array.isArray(rect) ||
    rect.length !== 4 ||
    !rect.every(Number.isFinite) ||
    rect[0] >= rect[2] ||
    rect[1] >= rect[3]
  )
    throw new Error('请选择当前 PDF 页内有面积的矩形区域。');
  if (
    typeof id !== 'string' ||
    !id.trim() ||
    id.length > 100 ||
    document.annotations.some((item) => item.id === id) ||
    document.entities.some((item) => item.annotation_id === id)
  )
    throw new Error('标注 ID 无效或已存在。');
  if (typeof color !== 'string' || !/^#[0-9a-fA-F]{6}$/.test(color))
    throw new Error('请选择有效的标注颜色。');
  const annotation: NativeAnnotation = {
    id,
    type: 'image',
    text: '',
    comment: '',
    color,
    position: { pageIndex, rects: [[...rect]] },
    xuntu_annotator_id: current.id,
    pageLabel: String(pageIndex + 1),
    sortIndex: `${String(pageIndex).padStart(5, '0')}|${createdAt}|${id}`,
    dateCreated: createdAt,
    dateModified: createdAt,
    tags: [],
  };
  return { ...document, annotations: [...document.annotations, annotation] };
}

/** Edits never impersonate another annotator or erase a derived version's source. */
export function annotationEditPolicy(
  document: AnnotationDocument,
  id: string,
): AnnotationEditPolicy {
  const annotations = document.annotations.filter((item) => item.id === id);
  const entities = document.entities.filter((item) => item.annotation_id === id);
  const current = document.configuration.annotators.find(
    (item) => item.id === document.configuration.current_annotator,
  );
  let readOnlyReason: string | null = null;
  if (annotations.length !== 1) readOnlyReason = '高亮与标注记录不完整，请重新载入后核对。';
  else if (current?.kind !== 'human') readOnlyReason = '当前操作者必须是人工标注员。';
  else if (annotations[0].type === 'image') {
    if (entities.length) readOnlyReason = '区域标注不应包含文字实体记录，请重新载入后核对。';
    else if (
      typeof annotations[0].xuntu_annotator_id !== 'string' ||
      !annotations[0].xuntu_annotator_id
    )
      readOnlyReason = '此区域没有已登记的人工归属，保留为只读。';
    else if (annotations[0].xuntu_annotator_id !== current.id)
      readOnlyReason = '此区域属于其他标注员；请保留原记录。';
  } else if (!['highlight', 'underline'].includes(annotations[0].type))
    readOnlyReason = '此处仅编辑文字高亮、下划线或区域标注。';
  else if (entities.length !== 1) readOnlyReason = '高亮与标注记录不完整，请重新载入后核对。';
  else if (entities[0].annotator_id !== current.id)
    readOnlyReason = '此标注属于其他标注员；请保留原记录。';
  else if (entities[0].decision !== 'active') readOnlyReason = '已排除的标注为只读。';
  const dependent = document.entities.some(
    (item) => item.annotation_id !== id && item.derived_from === id,
  );
  return {
    readOnlyReason,
    deleteDisabledReason:
      readOnlyReason || (dependent ? '其他标注版本引用了此记录，不能删除其来源。' : null),
  };
}

/** Only presentation and the separate human comment can change; evidence is immutable here. */
export function updateHighlight(
  document: AnnotationDocument,
  id: string,
  patch: HighlightPatch,
  modifiedAt: string,
): AnnotationDocument {
  const { readOnlyReason } = annotationEditPolicy(document, id);
  if (readOnlyReason) throw new Error(readOnlyReason);
  if (
    !patch ||
    typeof patch !== 'object' ||
    Array.isArray(patch) ||
    Object.keys(patch).some((key) => !['color', 'comment'].includes(key))
  )
    throw new Error('仅可修改颜色或批注，不能改写摘录与位置。');
  if (
    'color' in patch &&
    (typeof patch.color !== 'string' || !/^#[0-9a-fA-F]{6}$/.test(patch.color))
  )
    throw new Error('请选择有效的高亮颜色。');
  if ('comment' in patch && typeof patch.comment !== 'string') throw new Error('批注必须是文字。');
  const original = document.annotations.find((item) => item.id === id)!;
  const changed =
    (patch.color !== undefined && patch.color !== original.color) ||
    (patch.comment !== undefined && patch.comment !== (original.comment || ''));
  if (!changed) return document;
  const annotation: NativeAnnotation = { ...original, ...patch, dateModified: modifiedAt };
  return {
    ...document,
    annotations: document.annotations.map((item) => (item.id === id ? annotation : item)),
  };
}

/** Replace an editable highlight's text/geometry in place while keeping its ID, color, and comment. */
export function replaceHighlightSelection(
  document: AnnotationDocument,
  id: string,
  excerpt: SelectionExcerpt,
  modifiedAt: string,
): AnnotationDocument {
  const { readOnlyReason } = annotationEditPolicy(document, id);
  if (readOnlyReason) throw new Error(readOnlyReason);
  const original = document.annotations.find((item) => item.id === id)!;
  if (!['highlight', 'underline'].includes(original.type))
    throw new Error('仅文字高亮或下划线支持用新选区更新范围。');
  if (!excerpt.text.trim() || !excerpt.position.rects?.length)
    throw new Error('请选择当前 PDF 页中的有效文字选区。');
  const hadMachine = 'xuntu_text_source' in original;
  const hasMachine = Boolean(excerpt.xuntu_text_source);
  if (hadMachine !== hasMachine)
    throw new Error('不能跨原生与机器文字层替换已有高亮，请新建高亮。');
  if (
    excerpt.xuntu_text_source &&
    excerpt.xuntu_text_source.source_sha256 !== document.source_sha256
  )
    throw new Error('机器文字与当前 PDF 身份不同，不能更新。');
  const nextAnnotation: NativeAnnotation = {
    ...original,
    text: excerpt.text,
    position: structuredClone(excerpt.position),
    ...(excerpt.xuntu_text_source
      ? { xuntu_text_source: structuredClone(excerpt.xuntu_text_source) }
      : {}),
    pageLabel: String(excerpt.position.pageIndex + 1),
    sortIndex: `${String(excerpt.position.pageIndex).padStart(5, '0')}|${String(original.dateCreated || modifiedAt)}|${id}`,
    dateModified: modifiedAt,
  };
  return {
    ...document,
    annotations: document.annotations.map((item) => (item.id === id ? nextAnnotation : item)),
    entities: document.entities.map((entity) =>
      entity.annotation_id === id && entity.status === 'reviewed'
        ? { ...entity, status: 'draft', reviewer: '' }
        : entity,
    ),
  };
}

/** Resize or reposition an editable area ('image') annotation while keeping its ID, color, and comment. */
export function updateAreaAnnotationRect(
  document: AnnotationDocument,
  id: string,
  rect: PdfRect,
  modifiedAt: string,
): AnnotationDocument {
  const { readOnlyReason } = annotationEditPolicy(document, id);
  if (readOnlyReason) throw new Error(readOnlyReason);
  const original = document.annotations.find((item) => item.id === id)!;
  if (original.type !== 'image') throw new Error('仅区域框选标注支持拖拽调整范围。');
  if (
    !Array.isArray(rect) ||
    rect.length !== 4 ||
    !rect.every(Number.isFinite) ||
    rect[0] >= rect[2] ||
    rect[1] >= rect[3]
  )
    throw new Error('请拖拽出有效的矩形区域。');
  const nextAnnotation: NativeAnnotation = {
    ...original,
    position: { pageIndex: original.position.pageIndex, rects: [[...rect]] },
    dateModified: modifiedAt,
  };
  return {
    ...document,
    annotations: document.annotations.map((item) => (item.id === id ? nextAnnotation : item)),
  };
}

/** Remove the current paired records only. Saved revisions and note anchors live elsewhere. */
export function removeHighlight(document: AnnotationDocument, id: string): AnnotationDocument {
  const { deleteDisabledReason } = annotationEditPolicy(document, id);
  if (deleteDisabledReason) throw new Error(deleteDisabledReason);
  return {
    ...document,
    annotations: document.annotations.filter((item) => item.id !== id),
    entities: document.entities.filter((item) => item.annotation_id !== id),
  };
}
