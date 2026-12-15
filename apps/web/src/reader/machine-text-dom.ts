import { codepointOffset, type MachineTextBoundary } from './machine-text-selection.ts';

/** Translate an endpoint in one machine text layer from DOM UTF-16 to source codepoints. */
export function readMachineTextBoundary(
  layer: HTMLElement,
  node: Node,
  offset: number,
  atEnd: boolean,
): MachineTextBoundary {
  const parent = node.nodeType === Node.TEXT_NODE ? node.parentElement : (node as HTMLElement);
  const span = parent?.closest<HTMLElement>('[data-machine-span]');
  if (span && layer.contains(span)) {
    // The layer renders one exact text node per span, without inserted whitespace or child markup.
    const text = span.textContent || '';
    if (node.nodeType === Node.TEXT_NODE && node === span.firstChild)
      return { spanId: span.dataset.machineSpan!, offset: codepointOffset(text, offset) };
    if (node === span && (offset === 0 || offset === span.childNodes.length))
      return {
        spanId: span.dataset.machineSpan!,
        offset: offset === 0 ? 0 : Array.from(text).length,
      };
  }
  if (
    node === layer &&
    Number.isInteger(offset) &&
    offset >= 0 &&
    offset <= layer.childNodes.length
  ) {
    const child = layer.childNodes[atEnd ? offset - 1 : offset] as HTMLElement | undefined;
    if (child?.dataset?.machineSpan)
      return {
        spanId: child.dataset.machineSpan,
        offset: atEnd ? Array.from(child.textContent || '').length : 0,
      };
  }
  throw new Error('无法读取机器文字选区端点，请在可选文字内重新选择。');
}
