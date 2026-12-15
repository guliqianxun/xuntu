export type EditorTool =
  'select' | 'crop' | 'rect' | 'ellipse' | 'arrow' | 'badge' | 'text' | 'mask';

export type VectorShapeKind = 'rect' | 'ellipse' | 'arrow' | 'badge' | 'text' | 'mask';

export type NormalizedCrop = {
  x: number;
  y: number;
  w: number;
  h: number;
};

export type VectorShape = {
  id: string;
  kind: VectorShapeKind;
  color: string;
  strokeWidth: number;
  x?: number;
  y?: number;
  w?: number;
  h?: number;
  x1?: number;
  y1?: number;
  x2?: number;
  y2?: number;
  number?: number;
  text?: string;
  fontSize?: number;
};

export type ImageAnnotationOverlay = {
  rotation: 0 | 90 | 180 | 270;
  crop: NormalizedCrop | null;
  shapes: VectorShape[];
};

export const FIGURE_EDITOR_COLORS = [
  { label: '红', color: '#e53935' },
  { label: '蓝', color: '#1e88e5' },
  { label: '绿', color: '#2e7d32' },
  { label: '橙', color: '#f57c00' },
  { label: '紫', color: '#7b1fa2' },
] as const;

export function emptyOverlay(): ImageAnnotationOverlay {
  return { rotation: 0, crop: null, shapes: [] };
}

export function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

/**
 * Compute an aspect-matched SVG viewBox (`width = 1000`) so circles, badges, and text labels
 * keep their proportions across wide/tall figures instead of stretching under a fixed 1000x1000 box.
 */
export function svgViewBoxForAspect(
  width: number,
  height: number,
): { width: number; height: number } {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return { width: 1000, height: 1000 };
  }
  return {
    width: 1000,
    height: Math.max(100, Math.round((1000 * height) / width)),
  };
}

export function nextBadgeNumber(shapes: VectorShape[]): number {
  let maxNum = 0;
  for (const shape of shapes) {
    if (shape.kind === 'badge' && typeof shape.number === 'number' && shape.number > maxNum) {
      maxNum = shape.number;
    }
  }
  return Math.min(99, maxNum + 1);
}

export function normalizeDragRect(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
): NormalizedCrop | null {
  const left = clamp01(Math.min(x1, x2));
  const top = clamp01(Math.min(y1, y2));
  const right = clamp01(Math.max(x1, x2));
  const bottom = clamp01(Math.max(y1, y2));
  const w = right - left;
  const h = bottom - top;
  if (w < 0.01 || h < 0.01) return null;
  return {
    x: Math.round(left * 10000) / 10000,
    y: Math.round(top * 10000) / 10000,
    w: Math.round(w * 10000) / 10000,
    h: Math.round(h * 10000) / 10000,
  };
}

export function rotateOverlay90(overlay: ImageAnnotationOverlay): ImageAnnotationOverlay {
  const nextRot = (((overlay.rotation || 0) + 90) % 360) as 0 | 90 | 180 | 270;
  return { ...overlay, rotation: nextRot };
}

export function buildPdfCropUrl(
  paperId: string,
  page: number,
  rect: [number, number, number, number],
  scale = 3,
  options?: { format?: 'png' | 'svg' | 'pdf'; download?: boolean },
): string {
  const params = new URLSearchParams({
    page: String(page),
    x0: String(rect[0]),
    y0: String(rect[1]),
    x1: String(rect[2]),
    y1: String(rect[3]),
    scale: String(scale),
  });
  if (options?.format && options.format !== 'png') {
    params.set('format', options.format);
  }
  if (options?.download) {
    params.set('download', '1');
  }
  return `/api/papers/${encodeURIComponent(paperId)}/pdf-crop?${params.toString()}`;
}

export function sanitizeTargetKey(raw: string): string {
  const cleaned = raw.replace(/[^A-Za-z0-9._:-]/g, '_').slice(0, 180);
  return cleaned || 'img-default';
}

/**
 * Render the rotated + cropped base bitmap onto a Canvas (shared by both live preview
 * and PNG export — avoids main-thread PNG/base64 encoding on interactive edits).
 */
export function renderTransformedBaseCanvas(
  image: HTMLImageElement,
  rotation: 0 | 90 | 180 | 270,
  crop: NormalizedCrop | null,
): HTMLCanvasElement {
  const natW = image.naturalWidth || image.width;
  const natH = image.naturalHeight || image.height;
  if (!natW || !natH) {
    throw new Error('图片尚未加载完成，无法渲染。');
  }
  const rot = rotation || 0;
  const swap = rot === 90 || rot === 270;
  const rotW = swap ? natH : natW;
  const rotH = swap ? natW : natH;

  const rotatedCanvas = document.createElement('canvas');
  rotatedCanvas.width = rotW;
  rotatedCanvas.height = rotH;
  const rctx = rotatedCanvas.getContext('2d');
  if (!rctx) throw new Error('浏览器不支持 2D Canvas 渲染。');
  rctx.save();
  rctx.translate(rotW / 2, rotH / 2);
  rctx.rotate((rot * Math.PI) / 180);
  rctx.drawImage(image, -natW / 2, -natH / 2, natW, natH);
  rctx.restore();

  if (!crop) return rotatedCanvas;

  const sx = Math.round(crop.x * rotW);
  const sy = Math.round(crop.y * rotH);
  const outW = Math.max(1, Math.round(crop.w * rotW));
  const outH = Math.max(1, Math.round(crop.h * rotH));
  const outCanvas = document.createElement('canvas');
  outCanvas.width = outW;
  outCanvas.height = outH;
  const octx = outCanvas.getContext('2d');
  if (!octx) throw new Error('浏览器不支持 2D Canvas 渲染。');
  octx.drawImage(rotatedCanvas, sx, sy, outW, outH, 0, 0, outW, outH);
  return outCanvas;
}

/**
 * Render the rotated, cropped base image + all normalized vector annotations onto an
 * offscreen Canvas and export a crisp PNG Blob (zero mutation to original files).
 */
export async function renderAnnotatedImageToBlob(
  image: HTMLImageElement,
  overlay: ImageAnnotationOverlay,
): Promise<Blob> {
  const outCanvas = renderTransformedBaseCanvas(image, overlay.rotation || 0, overlay.crop);
  const outW = outCanvas.width;
  const outH = outCanvas.height;
  const ctx = outCanvas.getContext('2d');
  if (!ctx) throw new Error('浏览器不支持 2D Canvas 导出。');

  // Step 3: Draw vector shapes scaled to output dimensions.
  const scaleFactor = Math.max(1, Math.min(outW, outH) / 720);

  for (const shape of overlay.shapes) {
    const lineW = (shape.strokeWidth || 3) * scaleFactor;
    ctx.save();
    ctx.strokeStyle = shape.color;
    ctx.fillStyle = shape.color;
    ctx.lineWidth = lineW;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    if (
      shape.kind === 'rect' &&
      shape.x != null &&
      shape.y != null &&
      shape.w != null &&
      shape.h != null
    ) {
      ctx.strokeRect(shape.x * outW, shape.y * outH, shape.w * outW, shape.h * outH);
    } else if (
      shape.kind === 'mask' &&
      shape.x != null &&
      shape.y != null &&
      shape.w != null &&
      shape.h != null
    ) {
      ctx.fillStyle = shape.color;
      ctx.fillRect(shape.x * outW, shape.y * outH, shape.w * outW, shape.h * outH);
    } else if (
      shape.kind === 'ellipse' &&
      shape.x != null &&
      shape.y != null &&
      shape.w != null &&
      shape.h != null
    ) {
      ctx.beginPath();
      ctx.ellipse(
        (shape.x + shape.w / 2) * outW,
        (shape.y + shape.h / 2) * outH,
        Math.max(1, (shape.w * outW) / 2),
        Math.max(1, (shape.h * outH) / 2),
        0,
        0,
        Math.PI * 2,
      );
      ctx.stroke();
    } else if (
      shape.kind === 'arrow' &&
      shape.x1 != null &&
      shape.y1 != null &&
      shape.x2 != null &&
      shape.y2 != null
    ) {
      const px1 = shape.x1 * outW;
      const py1 = shape.y1 * outH;
      const px2 = shape.x2 * outW;
      const py2 = shape.y2 * outH;
      const headLen = Math.max(12 * scaleFactor, lineW * 4.2);
      const angle = Math.atan2(py2 - py1, px2 - px1);
      ctx.beginPath();
      ctx.moveTo(px1, py1);
      ctx.lineTo(px2, py2);
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(px2, py2);
      ctx.lineTo(
        px2 - headLen * Math.cos(angle - Math.PI / 6),
        py2 - headLen * Math.sin(angle - Math.PI / 6),
      );
      ctx.lineTo(
        px2 - headLen * Math.cos(angle + Math.PI / 6),
        py2 - headLen * Math.sin(angle + Math.PI / 6),
      );
      ctx.closePath();
      ctx.fill();
    } else if (shape.kind === 'badge' && shape.x != null && shape.y != null) {
      const cx = shape.x * outW;
      const cy = shape.y * outH;
      const r = 14 * scaleFactor;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.lineWidth = 2 * scaleFactor;
      ctx.strokeStyle = '#ffffff';
      ctx.stroke();

      ctx.fillStyle = '#ffffff';
      ctx.font = `700 ${Math.round(14 * scaleFactor)}px system-ui, -apple-system, sans-serif`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String(shape.number ?? 1), cx, cy + 0.5 * scaleFactor);
    } else if (shape.kind === 'text' && shape.x != null && shape.y != null && shape.text) {
      const fontPx = Math.round((shape.fontSize || 16) * scaleFactor);
      ctx.font = `600 ${fontPx}px system-ui, -apple-system, sans-serif`;
      const metrics = ctx.measureText(shape.text);
      const padX = 8 * scaleFactor;
      const padY = 5 * scaleFactor;
      const tx = shape.x * outW;
      const ty = shape.y * outH;
      const boxW = metrics.width + padX * 2;
      const boxH = fontPx + padY * 2;
      ctx.fillStyle = 'rgba(255, 255, 255, 0.92)';
      ctx.fillRect(tx, ty - boxH / 2, boxW, boxH);
      ctx.strokeStyle = shape.color;
      ctx.lineWidth = 1.5 * scaleFactor;
      ctx.strokeRect(tx, ty - boxH / 2, boxW, boxH);
      ctx.fillStyle = shape.color;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(shape.text, tx + padX, ty);
    }
    ctx.restore();
  }

  return new Promise<Blob>((resolve, reject) => {
    outCanvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error('导出 PNG 失败。'));
    }, 'image/png');
  });
}
