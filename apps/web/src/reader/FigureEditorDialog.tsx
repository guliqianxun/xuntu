import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../app/api';
import {
  clamp01,
  emptyOverlay,
  FIGURE_EDITOR_COLORS,
  nextBadgeNumber,
  normalizeDragRect,
  renderAnnotatedImageToBlob,
  renderTransformedBaseCanvas,
  rotateOverlay90,
  sanitizeTargetKey,
  svgViewBoxForAspect,
  type EditorTool,
  type ImageAnnotationOverlay,
  type NormalizedCrop,
  type VectorShape,
} from './figure-editor-state';
import './figure-editor.css';

export type FigureEditorTarget = {
  targetKey: string;
  imageUrl: string;
  title: string;
  subtitle?: string;
  initialMode?: 'inspect' | 'edit';
};

type DrawDraft =
  | { kind: 'rect' | 'ellipse' | 'mask'; x1: number; y1: number; x2: number; y2: number }
  | { kind: 'arrow'; x1: number; y1: number; x2: number; y2: number };

type CropHandle = 'move' | 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';

type CropDragState = {
  pointerId: number;
  handle: CropHandle;
  originClientX: number;
  originClientY: number;
  stageW: number;
  stageH: number;
  initial: NormalizedCrop;
};

const CROP_HANDLES: CropHandle[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
const MIN_NORM_CROP = 0.04;

const TOOLS: { id: EditorTool; label: string; hint: string }[] = [
  { id: 'select', label: '选择', hint: '点选矢量标注后按 Delete 删除' },
  { id: 'crop', label: '调整裁剪框', hint: '拖动已有裁剪框八向控制点自由扩展或收缩区域' },
  { id: 'rect', label: '矩形框', hint: '拖拽绘制重点框' },
  { id: 'ellipse', label: '椭圆', hint: '拖拽绘制椭圆圈注' },
  { id: 'arrow', label: '箭头', hint: '拖拽绘制指向箭头' },
  { id: 'badge', label: '序号 ①', hint: '点击放置自动递增编号气泡' },
  { id: 'text', label: '文字', hint: '点击放置文字说明标签' },
  { id: 'mask', label: '遮挡', hint: '拖拽绘制遮挡块' },
];

export function FigureEditorDialog({
  paperId,
  target,
  onClose,
  onSendToGuide,
  onSendToCanvas,
  onSaved,
  onAdjustPdfBox,
  onAiRefinePdfBox,
}: {
  paperId: string;
  target: FigureEditorTarget;
  onClose: () => void;
  onSendToGuide?: (summaryText: string) => void;
  /** 「送入专题画布…」 (#54): what the picture is of, when it is a highlight or a figure entry. */
  onSendToCanvas?: (from: Element) => void;
  onSaved?: (targetKey: string, overlay: ImageAnnotationOverlay) => void;
  onAdjustPdfBox?: () => void;
  onAiRefinePdfBox?: () => Promise<boolean | void> | void;
}) {
  const safeKey = useMemo(() => sanitizeTargetKey(target.targetKey), [target.targetKey]);
  const [overlay, setOverlay] = useState<ImageAnnotationOverlay>(emptyOverlay);
  const [past, setPast] = useState<ImageAnnotationOverlay[]>([]);
  const [future, setFuture] = useState<ImageAnnotationOverlay[]>([]);
  const [inspectOnly, setInspectOnly] = useState(target.initialMode === 'inspect');
  const [tool, setTool] = useState<EditorTool>(
    target.initialMode === 'inspect' ? 'select' : 'rect',
  );
  const [color, setColor] = useState<string>(FIGURE_EDITOR_COLORS[0].color);
  const [strokeWidth, setStrokeWidth] = useState<number>(3);
  const [zoom, setZoom] = useState<number>(1);
  const [selectedShapeId, setSelectedShapeId] = useState<string | null>(null);
  const [draft, setDraft] = useState<DrawDraft | null>(null);
  const [pendingTextPt, setPendingTextPt] = useState<{ x: number; y: number } | null>(null);
  const [pendingTextVal, setPendingTextVal] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [aiRefining, setAiRefining] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [imgSize, setImgSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [displaySize, setDisplaySize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [cropDraft, setCropDraft] = useState<NormalizedCrop>({ x: 0, y: 0, w: 1, h: 1 });
  const cropDragRef = useRef<CropDragState | null>(null);
  const mountedRef = useRef(true);
  const canvasWrapRef = useRef<HTMLDivElement | null>(null);

  const sourceImgRef = useRef<HTMLImageElement | null>(null);
  const previewCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const stageRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    cropDragRef.current = null;
  }, [tool, target.imageUrl]);

  // Load persisted overlay for this figure.
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    setStatus('');
    api<{ overlay?: ImageAnnotationOverlay }>(
      `/papers/${encodeURIComponent(paperId)}/image-annotations?target=${encodeURIComponent(safeKey)}`,
    )
      .then((res) => {
        if (!active) return;
        const loaded = res.overlay || emptyOverlay();
        setOverlay({
          rotation: loaded.rotation || 0,
          crop: loaded.crop || null,
          shapes: Array.isArray(loaded.shapes) ? loaded.shapes : [],
        });
        setPast([]);
        setFuture([]);
        setDirty(false);
      })
      .catch(() => {
        if (active) setOverlay(emptyOverlay());
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [paperId, safeKey]);

  // Load source image once so rotation/crop previews & PNG exports run cleanly on canvas.
  useEffect(() => {
    let active = true;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (!active) return;
      sourceImgRef.current = img;
      setImgSize({ w: img.naturalWidth || img.width, h: img.naturalHeight || img.height });
    };
    img.onerror = () => {
      if (active) setError('无法加载源图片（请确认图片资产或 PDF 原件可用）。');
    };
    img.src = target.imageUrl;
    return () => {
      active = false;
    };
  }, [target.imageUrl]);

  // Draw rotated + cropped base bitmap directly onto the live preview <canvas> (no base64 PNG encode).
  // While interactive crop mode is active, reveal the un-cropped frame so user can drag out OR in freely.
  useEffect(() => {
    const img = sourceImgRef.current;
    const canvas = previewCanvasRef.current;
    if (!img || !canvas || !imgSize.w || !imgSize.h) return;
    const effectiveCrop = tool === 'crop' ? null : overlay.crop;
    const transformed = renderTransformedBaseCanvas(img, overlay.rotation || 0, effectiveCrop);
    canvas.width = transformed.width;
    canvas.height = transformed.height;
    setDisplaySize({ w: transformed.width, h: transformed.height });
    const ctx = canvas.getContext('2d');
    if (ctx) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(transformed, 0, 0);
    }
  }, [imgSize, overlay.rotation, overlay.crop, tool]);

  const commitOverlay = useCallback(
    (updater: (prev: ImageAnnotationOverlay) => ImageAnnotationOverlay) => {
      setOverlay((prev) => {
        const next = updater(prev);
        if (next === prev) return prev;
        setPast((history) => [...history.slice(-29), prev]);
        setFuture([]);
        setDirty(true);
        return next;
      });
      setStatus('');
      setError('');
    },
    [],
  );

  const undo = useCallback(() => {
    setPast((history) => {
      if (!history.length) return history;
      const previous = history[history.length - 1];
      setFuture((fut) => [overlay, ...fut.slice(0, 29)]);
      setOverlay(previous);
      setDirty(true);
      return history.slice(0, -1);
    });
  }, [overlay]);

  const redo = useCallback(() => {
    setFuture((fut) => {
      if (!fut.length) return fut;
      const next = fut[0];
      setPast((history) => [...history.slice(-29), overlay]);
      setOverlay(next);
      setDirty(true);
      return fut.slice(1);
    });
  }, [overlay]);

  const deleteSelectedShape = useCallback(() => {
    if (!selectedShapeId) return;
    commitOverlay((prev) => ({
      ...prev,
      shapes: prev.shapes.filter((s) => s.id !== selectedShapeId),
    }));
    setSelectedShapeId(null);
  }, [commitOverlay, selectedShapeId]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (pendingTextPt) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
      } else if ((event.key === 'Delete' || event.key === 'Backspace') && selectedShapeId) {
        event.preventDefault();
        deleteSelectedShape();
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        if (event.shiftKey) redo();
        else undo();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [pendingTextPt, selectedShapeId, onClose, deleteSelectedShape, undo, redo]);

  function pointerToNormalized(event: React.PointerEvent<SVGSVGElement>): { x: number; y: number } {
    const rect = event.currentTarget.getBoundingClientRect();
    return {
      x: clamp01((event.clientX - rect.left) / Math.max(rect.width, 1)),
      y: clamp01((event.clientY - rect.top) / Math.max(rect.height, 1)),
    };
  }

  function handleCanvasPointerDown(event: React.PointerEvent<SVGSVGElement>) {
    if (event.button !== 0) return;
    const pt = pointerToNormalized(event);
    if (tool === 'crop') return;
    if (tool === 'select') {
      if (event.target === event.currentTarget) setSelectedShapeId(null);
      return;
    }
    if (tool === 'badge') {
      const nextNum = nextBadgeNumber(overlay.shapes);
      const id = crypto.randomUUID();
      commitOverlay((prev) => ({
        ...prev,
        shapes: [
          ...prev.shapes,
          { id, kind: 'badge', x: pt.x, y: pt.y, number: nextNum, color, strokeWidth },
        ],
      }));
      setSelectedShapeId(id);
      return;
    }
    if (tool === 'text') {
      setPendingTextPt(pt);
      setPendingTextVal('');
      return;
    }
    event.currentTarget.setPointerCapture(event.pointerId);
    setDraft({ kind: tool, x1: pt.x, y1: pt.y, x2: pt.x, y2: pt.y });
  }

  function handleCanvasPointerMove(event: React.PointerEvent<SVGSVGElement>) {
    if (!draft) return;
    const pt = pointerToNormalized(event);
    setDraft((prev) => (prev ? { ...prev, x2: pt.x, y2: pt.y } : null));
  }

  function handleCanvasPointerUp(event: React.PointerEvent<SVGSVGElement>) {
    if (!draft) return;
    const pt = pointerToNormalized(event);
    const finished = { ...draft, x2: pt.x, y2: pt.y };
    setDraft(null);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }

    if (finished.kind === 'arrow') {
      const dist = Math.hypot(finished.x2 - finished.x1, finished.y2 - finished.y1);
      if (dist < 0.015) return;
      const id = crypto.randomUUID();
      commitOverlay((prev) => ({
        ...prev,
        shapes: [
          ...prev.shapes,
          {
            id,
            kind: 'arrow',
            x1: finished.x1,
            y1: finished.y1,
            x2: finished.x2,
            y2: finished.y2,
            color,
            strokeWidth,
          },
        ],
      }));
      setSelectedShapeId(id);
      return;
    }

    const box = normalizeDragRect(finished.x1, finished.y1, finished.x2, finished.y2);
    if (!box) return;
    const id = crypto.randomUUID();
    commitOverlay((prev) => ({
      ...prev,
      shapes: [
        ...prev.shapes,
        {
          id,
          kind: finished.kind,
          x: box.x,
          y: box.y,
          w: box.w,
          h: box.h,
          color,
          strokeWidth,
        },
      ],
    }));
    setSelectedShapeId(id);
  }

  function enterCropTool() {
    setInspectOnly(false);
    setCropDraft(overlay.crop ?? { x: 0, y: 0, w: 1, h: 1 });
    setTool('crop');
  }

  async function triggerAiRefinePdfBox() {
    if (!onAiRefinePdfBox || aiRefining) return;
    setAiRefining(true);
    setError('');
    try {
      const result = await Promise.resolve(onAiRefinePdfBox());
      if (!mountedRef.current) return;
      if (result !== false) {
        setCropDraft({ x: 0, y: 0, w: 1, h: 1 });
        if (overlay.crop) {
          commitOverlay((prev) => ({ ...prev, crop: null }));
        }
        if (tool === 'crop') {
          setTool('select');
        }
        setStatus('已按 AI 校准后的 PDF 原图范围刷新底图。');
      }
    } finally {
      if (mountedRef.current) {
        setAiRefining(false);
      }
    }
  }

  function applyInteractiveCrop() {
    const round4 = (n: number) => Math.round(n * 10000) / 10000;
    const isFull =
      cropDraft.x <= 0.005 &&
      cropDraft.y <= 0.005 &&
      cropDraft.x + cropDraft.w >= 0.995 &&
      cropDraft.y + cropDraft.h >= 0.995;
    commitOverlay((prev) => ({
      ...prev,
      crop: isFull
        ? null
        : {
            x: round4(cropDraft.x),
            y: round4(cropDraft.y),
            w: round4(cropDraft.w),
            h: round4(cropDraft.h),
          },
    }));
    setTool('select');
    setStatus(
      isFull ? '已恢复完整裁切范围。' : '已更新非破坏性子图裁剪（可随时点「调整裁剪框」微调）。',
    );
  }

  function startCropHandleDrag(handle: CropHandle, event: React.PointerEvent<HTMLElement>) {
    if (event.button !== 0 || !canvasWrapRef.current) return;
    event.preventDefault();
    event.stopPropagation();
    const bounds = canvasWrapRef.current.getBoundingClientRect();
    cropDragRef.current = {
      pointerId: event.pointerId,
      handle,
      originClientX: event.clientX,
      originClientY: event.clientY,
      stageW: Math.max(bounds.width, 1),
      stageH: Math.max(bounds.height, 1),
      initial: { ...cropDraft },
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function moveCropHandleDrag(event: React.PointerEvent<HTMLElement>) {
    const state = cropDragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    const dx = (event.clientX - state.originClientX) / state.stageW;
    const dy = (event.clientY - state.originClientY) / state.stageH;
    const init = state.initial;
    if (state.handle === 'move') {
      const nx = Math.max(0, Math.min(1 - init.w, init.x + dx));
      const ny = Math.max(0, Math.min(1 - init.h, init.y + dy));
      setCropDraft({ x: nx, y: ny, w: init.w, h: init.h });
      return;
    }
    let left = init.x;
    let top = init.y;
    let right = init.x + init.w;
    let bottom = init.y + init.h;
    if (state.handle.includes('w')) left = Math.max(0, Math.min(right - MIN_NORM_CROP, left + dx));
    if (state.handle.includes('e')) right = Math.min(1, Math.max(left + MIN_NORM_CROP, right + dx));
    if (state.handle.includes('n')) top = Math.max(0, Math.min(bottom - MIN_NORM_CROP, top + dy));
    if (state.handle.includes('s'))
      bottom = Math.min(1, Math.max(top + MIN_NORM_CROP, bottom + dy));
    setCropDraft({ x: left, y: top, w: right - left, h: bottom - top });
  }

  function finishCropHandleDrag(event: React.PointerEvent<HTMLElement>) {
    const state = cropDragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    cropDragRef.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }

  function confirmPendingText() {
    if (!pendingTextPt) return;
    const text = pendingTextVal.trim();
    const pt = pendingTextPt;
    setPendingTextPt(null);
    setPendingTextVal('');
    if (!text) return;
    const id = crypto.randomUUID();
    commitOverlay((prev) => ({
      ...prev,
      shapes: [
        ...prev.shapes,
        { id, kind: 'text', x: pt.x, y: pt.y, text, color, strokeWidth, fontSize: 16 },
      ],
    }));
    setSelectedShapeId(id);
  }

  async function saveOverlay() {
    setSaving(true);
    setError('');
    setStatus('');
    try {
      const saved = await api<{ overlay: ImageAnnotationOverlay }>(
        `/papers/${encodeURIComponent(paperId)}/image-annotations?target=${encodeURIComponent(safeKey)}`,
        {
          method: 'PUT',
          body: JSON.stringify(overlay),
        },
      );
      setOverlay(saved.overlay);
      setDirty(false);
      setStatus('已保存到本机数据库（原图未修改）。');
      onSaved?.(safeKey, saved.overlay);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function copyAnnotatedPng() {
    const img = sourceImgRef.current;
    if (!img) return;
    setError('');
    try {
      const blob = await renderAnnotatedImageToBlob(img, overlay);
      if (navigator.clipboard && 'ClipboardItem' in window) {
        await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
        setStatus('已复制高清合成图到剪贴板，可直接粘贴到 PPT / 文档。');
      } else {
        throw new Error('当前浏览器环境不支持图片剪贴板，请使用「导出 PNG」。');
      }
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  async function downloadAnnotatedPng() {
    const img = sourceImgRef.current;
    if (!img) return;
    setError('');
    try {
      const blob = await renderAnnotatedImageToBlob(img, overlay);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      const slug = (target.title || 'figure').replace(/[^\w\u4e00-\u9fa5-]+/g, '-').slice(0, 40);
      link.download = `${slug || 'figure'}-annotated.png`;
      link.click();
      URL.revokeObjectURL(url);
      setStatus('已导出高清合成 PNG。');
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  function buildAnnotationSummary(): string {
    const notes = overlay.shapes
      .filter((s) => s.kind === 'text' && s.text)
      .map((s) => s.text)
      .join('；');
    const badgeCount = overlay.shapes.filter((s) => s.kind === 'badge').length;
    const parts = [target.title];
    if (badgeCount > 0) parts.push(`含 ${badgeCount} 处编号标注`);
    if (notes) parts.push(notes);
    return parts.filter(Boolean).join(' · ');
  }

  const vb = svgViewBoxForAspect(displaySize.w || imgSize.w, displaySize.h || imgSize.h);
  const vbUnit = Math.max(0.55, Math.min(1, Math.min(vb.width, vb.height) / 1000));

  function renderShapeSvg(shape: VectorShape) {
    const isSel = selectedShapeId === shape.id;
    const commonProps = {
      onClick: (event: React.MouseEvent) => {
        if (tool !== 'select') return;
        event.stopPropagation();
        setSelectedShapeId(shape.id);
      },
      className: `fig-shape ${isSel ? 'is-selected' : ''}`,
    };

    if (
      shape.kind === 'rect' &&
      shape.x != null &&
      shape.y != null &&
      shape.w != null &&
      shape.h != null
    ) {
      return (
        <rect
          key={shape.id}
          {...commonProps}
          x={shape.x * vb.width}
          y={shape.y * vb.height}
          width={shape.w * vb.width}
          height={shape.h * vb.height}
          fill="none"
          stroke={shape.color}
          strokeWidth={shape.strokeWidth * 1.4}
          vectorEffect="non-scaling-stroke"
        />
      );
    }
    if (
      shape.kind === 'mask' &&
      shape.x != null &&
      shape.y != null &&
      shape.w != null &&
      shape.h != null
    ) {
      return (
        <rect
          key={shape.id}
          {...commonProps}
          x={shape.x * vb.width}
          y={shape.y * vb.height}
          width={shape.w * vb.width}
          height={shape.h * vb.height}
          fill={shape.color}
          fillOpacity={0.88}
        />
      );
    }
    if (
      shape.kind === 'ellipse' &&
      shape.x != null &&
      shape.y != null &&
      shape.w != null &&
      shape.h != null
    ) {
      return (
        <ellipse
          key={shape.id}
          {...commonProps}
          cx={(shape.x + shape.w / 2) * vb.width}
          cy={(shape.y + shape.h / 2) * vb.height}
          rx={(shape.w * vb.width) / 2}
          ry={(shape.h * vb.height) / 2}
          fill="none"
          stroke={shape.color}
          strokeWidth={shape.strokeWidth * 1.4}
          vectorEffect="non-scaling-stroke"
        />
      );
    }
    if (
      shape.kind === 'arrow' &&
      shape.x1 != null &&
      shape.y1 != null &&
      shape.x2 != null &&
      shape.y2 != null
    ) {
      const markerId = `fig-arrow-${shape.id}`;
      return (
        <g key={shape.id} {...commonProps}>
          <defs>
            <marker
              id={markerId}
              markerWidth="8"
              markerHeight="8"
              refX="6.5"
              refY="3.5"
              orient="auto"
            >
              <polygon points="0 0, 8 3.5, 0 7" fill={shape.color} />
            </marker>
          </defs>
          <line
            x1={shape.x1 * vb.width}
            y1={shape.y1 * vb.height}
            x2={shape.x2 * vb.width}
            y2={shape.y2 * vb.height}
            stroke={shape.color}
            strokeWidth={shape.strokeWidth * 1.5}
            vectorEffect="non-scaling-stroke"
            markerEnd={`url(#${markerId})`}
          />
        </g>
      );
    }
    if (shape.kind === 'badge' && shape.x != null && shape.y != null) {
      return (
        <g
          key={shape.id}
          {...commonProps}
          transform={`translate(${shape.x * vb.width}, ${shape.y * vb.height})`}
        >
          <circle r={18 * vbUnit} fill={shape.color} stroke="#ffffff" strokeWidth={3 * vbUnit} />
          <text
            textAnchor="middle"
            dominantBaseline="central"
            fill="#ffffff"
            fontSize={18 * vbUnit}
            fontWeight="700"
          >
            {shape.number ?? 1}
          </text>
        </g>
      );
    }
    if (shape.kind === 'text' && shape.x != null && shape.y != null && shape.text) {
      const estW = Math.max(60 * vbUnit, (shape.text.length * 16 + 20) * vbUnit);
      return (
        <g
          key={shape.id}
          {...commonProps}
          transform={`translate(${shape.x * vb.width}, ${shape.y * vb.height})`}
        >
          <rect
            x="0"
            y={-16 * vbUnit}
            width={estW}
            height={32 * vbUnit}
            rx={5 * vbUnit}
            fill="rgba(255,255,255,0.92)"
            stroke={shape.color}
            strokeWidth={2 * vbUnit}
          />
          <text
            x={10 * vbUnit}
            y={1 * vbUnit}
            dominantBaseline="central"
            fill={shape.color}
            fontSize={18 * vbUnit}
            fontWeight="600"
          >
            {shape.text}
          </text>
        </g>
      );
    }
    return null;
  }

  const hasAnnotations =
    overlay.shapes.length > 0 || overlay.crop !== null || (overlay.rotation || 0) !== 0;
  const showSaveButton = !inspectOnly || dirty || hasAnnotations;
  const saveIsPrimary = (!inspectOnly && tool !== 'crop') || dirty;
  const enterEditIsPrimary = inspectOnly && !dirty;

  return (
    <div
      className="fig-editor-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={`图片编辑器：${target.title}`}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="fig-editor-shell">
        <header className="fig-editor-header">
          <div className="fig-editor-title">
            <strong>{target.title || '图片标注与编辑'}</strong>
            {target.subtitle && <small>{target.subtitle}</small>}
          </div>
          <div className="fig-editor-header-actions">
            {onSendToGuide && (
              <button
                type="button"
                className="button small"
                onClick={() => onSendToGuide(buildAnnotationSummary())}
              >
                关联到框架
              </button>
            )}
            {onSendToCanvas && (
              <button
                type="button"
                className="button small"
                onClick={(event) => onSendToCanvas(event.currentTarget)}
              >
                送入专题画布…
              </button>
            )}
            <button type="button" className="button small" onClick={() => void copyAnnotatedPng()}>
              复制图片
            </button>
            <button
              type="button"
              className="button small"
              onClick={() => void downloadAnnotatedPng()}
            >
              导出 PNG
            </button>
            {showSaveButton && (
              <button
                type="button"
                className={`button small ${saveIsPrimary ? 'primary' : ''}`.trim()}
                disabled={saving || loading}
                onClick={() => void saveOverlay()}
              >
                {saving ? '保存中…' : dirty ? '保存标注 *' : '保存标注'}
              </button>
            )}
            <button
              type="button"
              className="fig-editor-close"
              aria-label="关闭图片编辑器"
              onClick={onClose}
            >
              ×
            </button>
          </div>
        </header>

        <div className="fig-editor-toolbar" role="toolbar" aria-label="图片标注工具">
          {inspectOnly ? (
            <div className="fig-tool-group">
              <button
                type="button"
                className={`fig-tool-btn ${enterEditIsPrimary ? 'is-primary-cta' : 'is-active'}`}
                onClick={() => {
                  setInspectOnly(false);
                  setTool('rect');
                }}
              >
                进入编辑标注
              </button>
              <button
                type="button"
                className="fig-tool-btn"
                title="顺时针旋转 90°"
                onClick={() => commitOverlay(rotateOverlay90)}
              >
                旋转 90°
              </button>
              <button type="button" className="fig-tool-btn" onClick={enterCropTool}>
                调整裁剪框
              </button>
              {onAdjustPdfBox && (
                <button
                  type="button"
                  className="fig-tool-btn"
                  title="回到原文 PDF 页面，用八向控点扩展或缩小原图框选范围"
                  onClick={onAdjustPdfBox}
                >
                  在 PDF 上微调框选
                </button>
              )}
              {onAiRefinePdfBox && (
                <button
                  type="button"
                  className="fig-tool-btn"
                  disabled={aiRefining}
                  onClick={() => void triggerAiRefinePdfBox()}
                >
                  {aiRefining ? 'AI 校准中…' : '✨ AI 校准框选'}
                </button>
              )}
              {overlay.crop && (
                <button
                  type="button"
                  className="fig-tool-btn"
                  onClick={() => commitOverlay((prev) => ({ ...prev, crop: null }))}
                >
                  重置裁剪
                </button>
              )}
            </div>
          ) : (
            <>
              <div className="fig-tool-group">
                {TOOLS.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`fig-tool-btn ${tool === item.id ? 'is-active' : ''}`}
                    aria-pressed={tool === item.id}
                    title={item.hint}
                    onClick={() => {
                      if (item.id === 'crop') enterCropTool();
                      else setTool(item.id);
                    }}
                  >
                    {item.label}
                  </button>
                ))}
                {tool === 'crop' && (
                  <>
                    <button
                      type="button"
                      className="fig-tool-btn is-primary-cta"
                      onClick={applyInteractiveCrop}
                    >
                      确认裁剪
                    </button>
                    <button
                      type="button"
                      className="fig-tool-btn"
                      onClick={() => setTool('select')}
                    >
                      取消裁剪
                    </button>
                  </>
                )}
              </div>

              <span className="fig-tool-sep" aria-hidden="true" />

              <div className="fig-tool-group" aria-label="标注颜色">
                {FIGURE_EDITOR_COLORS.map((item) => (
                  <button
                    key={item.color}
                    type="button"
                    className={`fig-color-dot ${color === item.color ? 'is-active' : ''}`}
                    style={{ backgroundColor: item.color }}
                    aria-label={`颜色 ${item.label}`}
                    aria-pressed={color === item.color}
                    onClick={() => setColor(item.color)}
                  />
                ))}
                <select
                  aria-label="线宽"
                  className="fig-stroke-select"
                  value={strokeWidth}
                  onChange={(event) => setStrokeWidth(Number(event.target.value))}
                >
                  <option value={2}>细线</option>
                  <option value={3}>中线</option>
                  <option value={5}>粗线</option>
                </select>
              </div>

              <span className="fig-tool-sep" aria-hidden="true" />

              <div className="fig-tool-group">
                {onAdjustPdfBox && (
                  <button
                    type="button"
                    className="fig-tool-btn"
                    title="回到原文 PDF 页面，用八向控点扩展或缩小原图框选范围"
                    onClick={onAdjustPdfBox}
                  >
                    PDF 框选微调
                  </button>
                )}
                {onAiRefinePdfBox && (
                  <button
                    type="button"
                    className="fig-tool-btn"
                    disabled={aiRefining}
                    onClick={() => void triggerAiRefinePdfBox()}
                  >
                    {aiRefining ? 'AI 校准中…' : '✨ AI 校准框选'}
                  </button>
                )}
                <button
                  type="button"
                  className="fig-tool-btn"
                  title="顺时针旋转 90°"
                  onClick={() => commitOverlay(rotateOverlay90)}
                >
                  旋转 90°
                </button>
                {overlay.crop && (
                  <button
                    type="button"
                    className="fig-tool-btn"
                    onClick={() => commitOverlay((prev) => ({ ...prev, crop: null }))}
                  >
                    重置裁剪
                  </button>
                )}
                <button
                  type="button"
                  className="fig-tool-btn"
                  disabled={!past.length}
                  onClick={undo}
                >
                  撤销
                </button>
                <button
                  type="button"
                  className="fig-tool-btn"
                  disabled={!future.length}
                  onClick={redo}
                >
                  重做
                </button>
                {selectedShapeId && (
                  <button
                    type="button"
                    className="fig-tool-btn is-danger"
                    onClick={deleteSelectedShape}
                  >
                    删除选中
                  </button>
                )}
                {overlay.shapes.length > 0 && (
                  <button
                    type="button"
                    className="fig-tool-btn"
                    onClick={() => {
                      commitOverlay((prev) => ({ ...prev, shapes: [] }));
                      setSelectedShapeId(null);
                    }}
                  >
                    清空标注
                  </button>
                )}
              </div>
            </>
          )}

          <div className="fig-tool-group" style={{ marginLeft: 'auto' }}>
            <button
              type="button"
              className="fig-tool-btn"
              title="缩小"
              onClick={() => setZoom((z) => Math.max(0.5, Math.round((z - 0.25) * 100) / 100))}
            >
              −
            </button>
            <button
              type="button"
              className="fig-tool-btn"
              title="重置为 100% 适应宽度"
              onClick={() => setZoom(1)}
            >
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              className="fig-tool-btn"
              title="放大"
              onClick={() => setZoom((z) => Math.min(4, Math.round((z + 0.25) * 100) / 100))}
            >
              +
            </button>
          </div>
        </div>

        {(error || status) && (
          <div className={`fig-editor-status ${error ? 'is-error' : ''}`} role="status">
            {error || status}
          </div>
        )}

        <div
          className="fig-editor-stage"
          ref={stageRef}
          onWheel={(event) => {
            if (!event.ctrlKey && !event.metaKey) return;
            event.preventDefault();
            const delta = event.deltaY < 0 ? 0.2 : -0.2;
            setZoom((z) => Math.max(0.5, Math.min(4, Math.round((z + delta) * 100) / 100)));
          }}
        >
          {imgSize.w > 0 ? (
            <div
              ref={canvasWrapRef}
              className="fig-editor-canvas-wrap"
              style={{ width: `${Math.round(zoom * 100)}%` }}
            >
              <canvas
                ref={previewCanvasRef}
                className="fig-editor-base-canvas"
                aria-label={target.title}
              />
              {tool === 'crop' && (
                <div className="fig-crop-overlay" aria-label="交互式八向裁剪框">
                  <div
                    className="fig-crop-frame"
                    style={{
                      left: `${cropDraft.x * 100}%`,
                      top: `${cropDraft.y * 100}%`,
                      width: `${cropDraft.w * 100}%`,
                      height: `${cropDraft.h * 100}%`,
                    }}
                    onPointerDown={(e) => startCropHandleDrag('move', e)}
                    onPointerMove={moveCropHandleDrag}
                    onPointerUp={finishCropHandleDrag}
                    onPointerCancel={finishCropHandleDrag}
                  >
                    {CROP_HANDLES.map((h) => (
                      <span
                        key={h}
                        className={`fig-crop-handle is-${h}`}
                        onPointerDown={(e) => startCropHandleDrag(h, e)}
                        onPointerMove={moveCropHandleDrag}
                        onPointerUp={finishCropHandleDrag}
                        onPointerCancel={finishCropHandleDrag}
                      />
                    ))}
                  </div>
                </div>
              )}
              <svg
                className={`fig-editor-svg tool-${tool}`}
                viewBox={`0 0 ${vb.width} ${vb.height}`}
                preserveAspectRatio="xMidYMid meet"
                style={tool === 'crop' ? { pointerEvents: 'none' } : undefined}
                onPointerDown={handleCanvasPointerDown}
                onPointerMove={handleCanvasPointerMove}
                onPointerUp={handleCanvasPointerUp}
              >
                {tool !== 'crop' && overlay.shapes.map(renderShapeSvg)}
                {draft &&
                  (draft.kind === 'arrow' ? (
                    <line
                      x1={draft.x1 * vb.width}
                      y1={draft.y1 * vb.height}
                      x2={draft.x2 * vb.width}
                      y2={draft.y2 * vb.height}
                      stroke={color}
                      strokeWidth={strokeWidth * 1.5}
                      strokeDasharray="6 4"
                      vectorEffect="non-scaling-stroke"
                    />
                  ) : draft.kind === 'ellipse' ? (
                    <ellipse
                      cx={((draft.x1 + draft.x2) / 2) * vb.width}
                      cy={((draft.y1 + draft.y2) / 2) * vb.height}
                      rx={(Math.abs(draft.x2 - draft.x1) * vb.width) / 2}
                      ry={(Math.abs(draft.y2 - draft.y1) * vb.height) / 2}
                      fill="none"
                      stroke={color}
                      strokeWidth={strokeWidth * 1.4}
                      strokeDasharray="6 4"
                      vectorEffect="non-scaling-stroke"
                    />
                  ) : (
                    <rect
                      x={Math.min(draft.x1, draft.x2) * vb.width}
                      y={Math.min(draft.y1, draft.y2) * vb.height}
                      width={Math.abs(draft.x2 - draft.x1) * vb.width}
                      height={Math.abs(draft.y2 - draft.y1) * vb.height}
                      fill="none"
                      stroke={color}
                      strokeWidth={strokeWidth * 1.4}
                      strokeDasharray="6 4"
                      vectorEffect="non-scaling-stroke"
                    />
                  ))}
              </svg>

              {pendingTextPt && (
                <form
                  className="fig-text-popover"
                  style={{
                    left: `${Math.min(72, pendingTextPt.x * 100)}%`,
                    top: `${Math.min(82, pendingTextPt.y * 100)}%`,
                  }}
                  onSubmit={(event) => {
                    event.preventDefault();
                    confirmPendingText();
                  }}
                >
                  <input
                    autoFocus
                    type="text"
                    maxLength={120}
                    placeholder="输入标注文字，回车确认…"
                    value={pendingTextVal}
                    onChange={(event) => setPendingTextVal(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Escape') {
                        event.stopPropagation();
                        setPendingTextPt(null);
                      }
                    }}
                  />
                  <button type="submit" className="button small primary">
                    添加
                  </button>
                  <button
                    type="button"
                    className="button small"
                    onClick={() => setPendingTextPt(null)}
                  >
                    取消
                  </button>
                </form>
              )}
            </div>
          ) : (
            <p className="muted" style={{ padding: '48px' }}>
              {error ? error : '正在高清加载图片…'}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
