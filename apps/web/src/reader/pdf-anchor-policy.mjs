// A native annotation ID identifies an editable reader object, not fixed evidence.
function sameValue(left, right) {
  if (left === right) return true;
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object') {
    return false;
  }
  const keys = Object.keys(left);
  return (
    Array.isArray(left) === Array.isArray(right) &&
    keys.length === Object.keys(right).length &&
    keys.every((key) => Object.hasOwn(right, key) && sameValue(left[key], right[key]))
  );
}

export function resolveAnchorNavigation(anchor, annotations, sourceSha256) {
  if (!anchor) {
    return { kind: 'unavailable', message: '固定出处缺失；请查看笔记历史。' };
  }
  if (!anchor.source_sha256) {
    return {
      kind: 'unavailable',
      message: '历史出处未记录 PDF 版本，无法确认当前位置；保存的摘录仍可查阅。',
    };
  }
  if (anchor.source_sha256 !== sourceSha256) {
    return {
      kind: 'unavailable',
      message: '当前 PDF 与固定出处的版本不同；请打开原始版本核对摘录。',
    };
  }
  const pageIndex = anchor.position?.pageIndex;
  if (!Number.isInteger(pageIndex) || pageIndex < 0) {
    return { kind: 'unavailable', message: '原始位置不可用；保存的摘录和历史仍保留。' };
  }
  const nativeId = anchor.native_annotation_id || anchor.id;
  const current = annotations.find((annotation) => annotation.id === nativeId);
  if (
    current &&
    current.type === anchor.type &&
    (current.text || '') === (anchor.text || '') &&
    sameValue(current.position, anchor.position) &&
    Object.hasOwn(current, 'xuntu_text_source') === Object.hasOwn(anchor, 'xuntu_text_source') &&
    sameValue(current.xuntu_text_source, anchor.xuntu_text_source)
  ) {
    return { kind: 'current', location: { annotationID: nativeId } };
  }
  return {
    kind: 'historical',
    location: { pageIndex },
    message: `已打开固定出处的第 ${pageIndex + 1} 页。历史高亮未重新绘制，请对照保存的摘录。`,
  };
}
