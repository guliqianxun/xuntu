import { useEffect, useRef, useState } from 'react';
import {
  renderTransformedBaseCanvas,
  sanitizeTargetKey,
  svgViewBoxForAspect,
  type ImageAnnotationOverlay,
  type VectorShape,
} from './figure-editor-state';
import type { WebBlock } from './web-article-state';

export function webFigureTargetKey(block: Extract<WebBlock, { kind: 'figure' }>): string {
  return sanitizeTargetKey(
    block.asset_filename ? `asset:${block.asset_filename}` : `block:${block.block_id}`,
  );
}

function renderInlineVectorShape(
  shape: VectorShape,
  prefix: string,
  vbWidth: number,
  vbHeight: number,
) {
  const unit = Math.max(0.55, Math.min(1, Math.min(vbWidth, vbHeight) / 1000));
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
        x={shape.x * vbWidth}
        y={shape.y * vbHeight}
        width={shape.w * vbWidth}
        height={shape.h * vbHeight}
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
        x={shape.x * vbWidth}
        y={shape.y * vbHeight}
        width={shape.w * vbWidth}
        height={shape.h * vbHeight}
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
        cx={(shape.x + shape.w / 2) * vbWidth}
        cy={(shape.y + shape.h / 2) * vbHeight}
        rx={(shape.w * vbWidth) / 2}
        ry={(shape.h * vbHeight) / 2}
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
    const markerId = `${prefix}-arrow-${shape.id.replace(/[^A-Za-z0-9_-]/g, '_')}`;
    return (
      <g key={shape.id}>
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
          x1={shape.x1 * vbWidth}
          y1={shape.y1 * vbHeight}
          x2={shape.x2 * vbWidth}
          y2={shape.y2 * vbHeight}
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
      <g key={shape.id} transform={`translate(${shape.x * vbWidth}, ${shape.y * vbHeight})`}>
        <circle r={18 * unit} fill={shape.color} stroke="#ffffff" strokeWidth={3 * unit} />
        <text
          textAnchor="middle"
          dominantBaseline="central"
          fill="#ffffff"
          fontSize={18 * unit}
          fontWeight="700"
        >
          {shape.number ?? 1}
        </text>
      </g>
    );
  }
  if (shape.kind === 'text' && shape.x != null && shape.y != null && shape.text) {
    const estW = Math.max(60 * unit, (shape.text.length * 16 + 20) * unit);
    return (
      <g key={shape.id} transform={`translate(${shape.x * vbWidth}, ${shape.y * vbHeight})`}>
        <rect
          x="0"
          y={-16 * unit}
          width={estW}
          height={32 * unit}
          rx={5 * unit}
          fill="rgba(255,255,255,0.92)"
          stroke={shape.color}
          strokeWidth={2 * unit}
        />
        <text
          x={10 * unit}
          y={1 * unit}
          dominantBaseline="central"
          fill={shape.color}
          fontSize={18 * unit}
          fontWeight="600"
        >
          {shape.text}
        </text>
      </g>
    );
  }
  return null;
}

export function WebInlineFigure({
  imgSrc,
  alt,
  targetKey,
  overlay,
  onOpenEditor,
}: {
  imgSrc: string;
  alt: string;
  targetKey: string;
  overlay?: ImageAnnotationOverlay;
  onOpenEditor: () => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const needsTransform = Boolean(overlay && (overlay.rotation !== 0 || overlay.crop !== null));
  const [transformedReady, setTransformedReady] = useState(false);
  const [aspectSize, setAspectSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });

  useEffect(() => {
    setAspectSize({ w: 0, h: 0 });
  }, [imgSrc]);

  useEffect(() => {
    if (!needsTransform || !overlay) {
      setTransformedReady(false);
      return;
    }
    let active = true;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (!active || !canvasRef.current) return;
      try {
        const transformed = renderTransformedBaseCanvas(img, overlay.rotation || 0, overlay.crop);
        const canvas = canvasRef.current;
        canvas.width = transformed.width;
        canvas.height = transformed.height;
        const ctx = canvas.getContext('2d');
        if (ctx) {
          ctx.clearRect(0, 0, canvas.width, canvas.height);
          ctx.drawImage(transformed, 0, 0);
          setAspectSize({ w: transformed.width, h: transformed.height });
          setTransformedReady(true);
        }
      } catch {
        setTransformedReady(false);
      }
    };
    img.onerror = () => {
      if (active) setTransformedReady(false);
    };
    img.src = imgSrc;
    return () => {
      active = false;
    };
  }, [imgSrc, needsTransform, overlay]);

  const shapeCount = overlay?.shapes.length || 0;
  const hasAnyAnnotation = needsTransform || shapeCount > 0;
  const vb = svgViewBoxForAspect(aspectSize.w, aspectSize.h);

  return (
    <div
      className="web-figure-stage"
      role="button"
      tabIndex={0}
      aria-label={`查看或标注图片：${alt}`}
      title="点击进入高清图片查看与矢量标注编辑器"
      onClick={onOpenEditor}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onOpenEditor();
        }
      }}
    >
      {needsTransform && (
        <canvas
          ref={canvasRef}
          className="web-figure-editable web-figure-canvas"
          hidden={!transformedReady}
        />
      )}
      {(!needsTransform || !transformedReady) && (
        <img
          src={imgSrc}
          alt={alt}
          loading="lazy"
          className="web-figure-editable"
          onLoad={(event) => {
            const img = event.currentTarget;
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
              setAspectSize({ w: img.naturalWidth, h: img.naturalHeight });
            }
          }}
        />
      )}
      {shapeCount > 0 && overlay && (
        <svg
          className="web-figure-svg-overlay"
          viewBox={`0 0 ${vb.width} ${vb.height}`}
          preserveAspectRatio="xMidYMid meet"
          aria-hidden="true"
        >
          {overlay.shapes.map((shape) =>
            renderInlineVectorShape(shape, targetKey, vb.width, vb.height),
          )}
        </svg>
      )}
      {hasAnyAnnotation && (
        <span className="web-figure-annotation-pill">
          {shapeCount > 0 ? `已标注 ${shapeCount} 处` : '已旋转 / 裁剪'}
        </span>
      )}
    </div>
  );
}
