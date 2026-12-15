import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react';
import { MathView } from '../ui/MathView';
import { copyTextToClipboard } from '../app/clipboard';
import { track } from '../app/usage';
import { ReaderIcon } from '../reader/ReaderIcon';
import type { DocumentMaterialItem, MaterialKind } from '../reader/document-materials';
import type { NativeAnnotation } from '../reader/paper-reader-state';
import { FormattedCanvasMarkdown, resolveMaterialCitationJump } from './ObjectStreamPanel';
import {
  addCanvasNode,
  autoLayoutCanvas,
  CANVAS_PORT_SIDES,
  canvasToMarkdownOutline,
  clampCanvasCoord,
  clampCanvasPan,
  clampCanvasZoom,
  connectCanvasNodes,
  createCanvasGroupNode,
  createCanvasNoteNode,
  cubicBezierEdgePath,
  defaultNodeDimensions,
  deleteCanvasEdge,
  deleteCanvasNode,
  emptyObjectCanvas,
  fitCanvasBounds,
  inferBestPortSides,
  nextCanvasEdgeKind,
  nodeFromAnnotation,
  nodeFromMaterial,
  nodePortPoint,
  OBJECT_CANVAS_COLORS,
  OBJECT_CANVAS_COLOR_LABELS,
  OBJECT_CANVAS_EDGE_LABELS,
  screenToWorld,
  toObsidianCanvasJson,
  updateCanvasEdge,
  updateCanvasNode,
  zoomAtScreenPoint,
  type CanvasPoint,
  type CanvasPortSide,
  type ObjectCanvasNode,
  type ObjectCanvasState,
  type ObjectCanvasViewport,
  type StreamHighlightItem,
} from './object-canvas';
import { sourceFromAnnotation, type ReadingSource } from './reading-guide';

export type InfiniteObjectCanvasProps = {
  paperId: string;
  paperTitle: string;
  canvas: ObjectCanvasState | undefined;
  materials?: DocumentMaterialItem[];
  annotations?: NativeAnnotation[];
  highlightItems?: StreamHighlightItem[];
  currentPage: number;
  disabled?: boolean;
  focusNodeRequest?: { nodeId?: string; nonce: string } | null;
  fullscreenOpen?: boolean;
  onFullscreenChange?: (open: boolean) => void;
  onInteractionActiveChange?: (active: boolean) => void;
  onCanvasChange: (next: ObjectCanvasState) => void;
  onOpenSource: (source: ReadingSource) => void;
  onJumpMaterial?: (item: DocumentMaterialItem) => void;
  onStartCaptureMaterial?: (kind: MaterialKind) => void;
  onUndo?: () => void;
  onRedo?: () => void;
  canUndo?: boolean;
  canRedo?: boolean;
  renderMarkdown?: (md: string) => ReactNode;
};

type DragState =
  | {
      kind: 'pan';
      pointerId: number;
      startClientX: number;
      startClientY: number;
      originPanX: number;
      originPanY: number;
    }
  | {
      kind: 'move-node';
      pointerId: number;
      nodeId: string;
      startClientX: number;
      startClientY: number;
      originX: number;
      originY: number;
      moved: boolean;
    }
  | {
      kind: 'resize-node';
      pointerId: number;
      nodeId: string;
      startClientX: number;
      startClientY: number;
      originW: number;
      originH: number;
    }
  | {
      kind: 'connect';
      pointerId: number;
      fromNodeId: string;
      fromSide: CanvasPortSide;
      startClientX: number;
      startClientY: number;
      cursorWorld: CanvasPoint;
      hoverNodeId: string | null;
    };

function downloadTextFile(content: string, filename: string, mime: string) {
  const url = URL.createObjectURL(new Blob([content], { type: mime }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function resolveMentionQuery(text: string, caret: number): { start: number; query: string } | null {
  const before = text.slice(0, caret);
  const match = before.match(/(?:^|[\s(（])@([^\s@\]\n]{0,24})$/);
  if (!match) return null;
  const query = match[1] || '';
  const atIndex = before.lastIndexOf(`@${query}`);
  if (atIndex < 0) return null;
  return { start: atIndex, query };
}

function materialKindBadge(kind: MaterialKind | undefined): string {
  if (kind === 'table') return '表';
  if (kind === 'equation') return '公式';
  return '图';
}

type CanvasSurfaceProps = {
  paperId: string;
  paperTitle: string;
  canvas: ObjectCanvasState;
  materials: DocumentMaterialItem[];
  highlights: StreamHighlightItem[];
  currentPage: number;
  disabled: boolean;
  isModal: boolean;
  focusNodeRequest?: { nodeId?: string; nonce: string } | null;
  onToggleFullscreen: () => void;
  onInteractionActiveChange?: (active: boolean) => void;
  onCanvasChange: (next: ObjectCanvasState) => void;
  onOpenSource: (source: ReadingSource) => void;
  onJumpMaterial?: (item: DocumentMaterialItem) => void;
  onStartCaptureMaterial?: (kind: MaterialKind) => void;
  onUndo?: () => void;
  onRedo?: () => void;
  canUndo?: boolean;
  canRedo?: boolean;
  renderMarkdown?: (md: string) => ReactNode;
};

function ObjectCanvasSurface({
  paperId,
  paperTitle,
  canvas,
  materials,
  highlights,
  currentPage,
  disabled,
  isModal,
  focusNodeRequest,
  onToggleFullscreen,
  onInteractionActiveChange,
  onCanvasChange,
  onOpenSource,
  onJumpMaterial,
  onStartCaptureMaterial,
  onUndo,
  onRedo,
  canUndo = false,
  canRedo = false,
  renderMarkdown,
}: CanvasSurfaceProps) {
  const markerUid = useId().replace(/[^a-zA-Z0-9_-]/g, '');
  const exportPopoverId = `canvas-export-${markerUid}`;
  const exportAnchorName = `--canvas-export-anchor-${markerUid}`;
  const exportPopoverRef = useRef<HTMLDivElement>(null);
  const viewportElRef = useRef<HTMLDivElement>(null);

  const [trayOpen, setTrayOpen] = useState(() => (isModal ? true : false));
  const [spaceHeld, setSpaceHeld] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [editingNodeId, setEditingNodeId] = useState<string | null>(null);
  const [editingTitleNodeId, setEditingTitleNodeId] = useState<string | null>(null);
  const [draftMarkdown, setDraftMarkdown] = useState('');
  const [draftTitle, setDraftTitle] = useState('');
  const [mentionState, setMentionState] = useState<{ start: number; query: string } | null>(null);
  const [statusHint, setStatusHint] = useState('');

  // Transient 60fps camera & drag states committed cleanly on pointerup / wheel-idle
  const [liveViewport, setLiveViewport] = useState<ObjectCanvasViewport>(
    () => canvas.viewport ?? { panX: 48, panY: 48, zoom: 1 },
  );
  const liveViewportRef = useRef<ObjectCanvasViewport>(liveViewport);
  liveViewportRef.current = liveViewport;

  const [drag, setDrag] = useState<DragState | null>(null);
  const dragRef = useRef<DragState | null>(null);
  dragRef.current = drag;

  const canvasRef = useRef<ObjectCanvasState>(canvas);
  canvasRef.current = canvas;

  const wheelCommitTimerRef = useRef<number | null>(null);
  const skipNextBlurCommitRef = useRef(false);

  // Sync external viewport updates when idle
  useEffect(() => {
    if (dragRef.current || wheelCommitTimerRef.current !== null) return;
    if (canvas.viewport) {
      setLiveViewport(canvas.viewport);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- compares the viewport by value, not by object identity
  }, [canvas.viewport?.panX, canvas.viewport?.panY, canvas.viewport?.zoom]);

  // Clean up timers & interaction flag on unmount (Lifecycle Symmetry)
  useEffect(() => {
    return () => {
      if (wheelCommitTimerRef.current !== null) {
        window.clearTimeout(wheelCommitTimerRef.current);
        wheelCommitTimerRef.current = null;
      }
      onInteractionActiveChange?.(false);
    };
  }, [onInteractionActiveChange]);

  // Spacebar hand-pan listener scoped to window with clean teardown
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat) return;
      const target = event.target as HTMLElement | null;
      if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
      if (viewportElRef.current && viewportElRef.current.offsetParent !== null) {
        setSpaceHeld(true);
      }
    };
    const release = () => setSpaceHeld(false);
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code === 'Space') release();
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', release);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', release);
    };
  }, []);

  // Non-passive wheel listener for smooth Ctrl/Cmd cursor zoom & two-finger infinite pan
  useEffect(() => {
    const el = viewportElRef.current;
    if (!el) return;
    const onWheel = (event: WheelEvent) => {
      // Allow normal scrolling inside open node editor textareas or scrollable node bodies when not zooming
      const target = event.target as HTMLElement | null;
      if (
        !event.ctrlKey &&
        !event.metaKey &&
        target?.closest('textarea, .object-canvas-mention-menu')
      ) {
        return;
      }
      event.preventDefault();
      const rect = el.getBoundingClientRect();
      const cursor: CanvasPoint = {
        x: event.clientX - rect.left,
        y: event.clientY - rect.top,
      };
      const currentVp = liveViewportRef.current;
      let nextVp: ObjectCanvasViewport;
      if (event.ctrlKey || event.metaKey) {
        const factor = Math.exp(-event.deltaY * 0.0022);
        nextVp = zoomAtScreenPoint(currentVp, currentVp.zoom * factor, cursor);
      } else {
        nextVp = {
          panX: clampCanvasPan(currentVp.panX - event.deltaX),
          panY: clampCanvasPan(currentVp.panY - event.deltaY),
          zoom: currentVp.zoom,
        };
      }
      liveViewportRef.current = nextVp;
      setLiveViewport(nextVp);

      if (wheelCommitTimerRef.current !== null) {
        window.clearTimeout(wheelCommitTimerRef.current);
      }
      wheelCommitTimerRef.current = window.setTimeout(() => {
        wheelCommitTimerRef.current = null;
        onCanvasChange({
          ...canvasRef.current,
          viewport: liveViewportRef.current,
        });
      }, 320);
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [onCanvasChange]);

  // Auto-fit on initial inline mount when nodes exist without an explicit saved viewport
  const didInitialAutoFitRef = useRef(false);
  useEffect(() => {
    didInitialAutoFitRef.current = false;
  }, [paperId]);

  useLayoutEffect(() => {
    if (didInitialAutoFitRef.current) return;
    if (canvas.nodes.length > 0 && !canvas.viewport) {
      const el = viewportElRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      const cw = rect.width || el.clientWidth || (isModal ? 1080 : 360);
      const ch = rect.height || el.clientHeight || (isModal ? 720 : 480);
      didInitialAutoFitRef.current = true;
      const fitted = fitCanvasBounds(canvas.nodes, cw, ch);
      liveViewportRef.current = fitted;
      setLiveViewport(fitted);
    }
  }, [isModal, canvas.nodes, canvas.viewport]);

  // Center on requested focus node
  const handledFocusNonceRef = useRef('');
  useLayoutEffect(() => {
    if (!focusNodeRequest || handledFocusNonceRef.current === focusNodeRequest.nonce) return;
    handledFocusNonceRef.current = focusNodeRequest.nonce;
    const el = viewportElRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const cw = rect.width || (isModal ? 1080 : 360);
    const ch = rect.height || (isModal ? 720 : 480);
    if (focusNodeRequest.nodeId) {
      const target = canvas.nodes.find((n) => n.id === focusNodeRequest.nodeId);
      if (target) {
        const dim = defaultNodeDimensions(target);
        const z = clampCanvasZoom(liveViewportRef.current.zoom);
        const centered: ObjectCanvasViewport = {
          panX: clampCanvasPan(cw / 2 - (target.x + dim.width / 2) * z),
          panY: clampCanvasPan(ch / 2 - (target.y + dim.height / 2) * z),
          zoom: z,
        };
        liveViewportRef.current = centered;
        setLiveViewport(centered);
        setSelectedNodeId(target.id);
        return;
      }
    }
    if (canvas.nodes.length > 0 && !canvas.viewport) {
      const fitted = fitCanvasBounds(canvas.nodes, cw, ch);
      liveViewportRef.current = fitted;
      setLiveViewport(fitted);
    }
  }, [focusNodeRequest, isModal, canvas.nodes, canvas.viewport]);

  // Material & highlight lookup maps
  const materialById = useMemo(
    () => new Map(materials.map((item) => [item.id, item])),
    [materials],
  );
  const materialIdsOnCanvas = useMemo(() => {
    const set = new Set<string>();
    for (const node of canvas.nodes) {
      if (node.kind === 'material' && node.materialId) set.add(node.materialId);
    }
    return set;
  }, [canvas.nodes]);
  const annotationIdsOnCanvas = useMemo(() => {
    const set = new Set<string>();
    for (const node of canvas.nodes) {
      if (node.source?.annotationId) set.add(node.source.annotationId);
    }
    return set;
  }, [canvas.nodes]);

  const [transientNodePatch, setTransientNodePatch] = useState<{
    id: string;
    x?: number;
    y?: number;
    width?: number;
    height?: number;
  } | null>(null);

  const renderedNodes = useMemo(() => {
    if (!transientNodePatch) return canvas.nodes;
    return canvas.nodes.map((n) =>
      n.id === transientNodePatch.id ? { ...n, ...transientNodePatch } : n,
    );
  }, [canvas.nodes, transientNodePatch]);

  const nodeById = useMemo(
    () => new Map(renderedNodes.map((node) => [node.id, node])),
    [renderedNodes],
  );

  function viewportCenterWorld(): CanvasPoint {
    const el = viewportElRef.current;
    const w = el?.clientWidth || 720;
    const h = el?.clientHeight || 480;
    return screenToWorld({ x: w / 2 - 136, y: h / 2 - 84 }, liveViewportRef.current);
  }

  function clientToWorld(clientX: number, clientY: number): CanvasPoint {
    const el = viewportElRef.current;
    if (!el) return { x: 0, y: 0 };
    const rect = el.getBoundingClientRect();
    return screenToWorld(
      { x: clientX - rect.left, y: clientY - rect.top },
      liveViewportRef.current,
    );
  }

  function findNodeAtWorldPoint(world: CanvasPoint, excludeId?: string): ObjectCanvasNode | null {
    // Prefer non-group cards over group frames when hit-testing drop target
    const candidates = [...renderedNodes].sort((a, b) => {
      if (a.kind === 'group' && b.kind !== 'group') return 1;
      if (a.kind !== 'group' && b.kind === 'group') return -1;
      return 0;
    });
    for (const node of candidates) {
      if (node.id === excludeId) continue;
      const dim = defaultNodeDimensions(node);
      if (
        world.x >= node.x &&
        world.x <= node.x + dim.width &&
        world.y >= node.y &&
        world.y <= node.y + dim.height
      ) {
        return node;
      }
    }
    return null;
  }

  function applyViewport(nextVp: ObjectCanvasViewport) {
    liveViewportRef.current = nextVp;
    setLiveViewport(nextVp);
    onCanvasChange({
      ...canvasRef.current,
      viewport: nextVp,
    });
  }

  function handleFitAll() {
    const el = viewportElRef.current;
    const nextVp = fitCanvasBounds(
      canvasRef.current.nodes,
      el?.clientWidth || 800,
      el?.clientHeight || 560,
    );
    applyViewport(nextVp);
  }

  function handleZoomStep(multiplier: number) {
    const el = viewportElRef.current;
    const center = {
      x: (el?.clientWidth || 800) / 2,
      y: (el?.clientHeight || 560) / 2,
    };
    applyViewport(
      zoomAtScreenPoint(liveViewportRef.current, liveViewportRef.current.zoom * multiplier, center),
    );
  }

  function handleAutoLayout() {
    if (disabled || !canvasRef.current.nodes.length) return;
    const laidOut = autoLayoutCanvas(canvasRef.current);
    const el = viewportElRef.current;
    const fittedVp = fitCanvasBounds(
      laidOut.nodes,
      el?.clientWidth || 800,
      el?.clientHeight || 560,
    );
    liveViewportRef.current = fittedVp;
    setLiveViewport(fittedVp);
    onCanvasChange({
      ...laidOut,
      viewport: fittedVp,
    });
    setStatusHint('已按页码与对象类型自动排布。');
  }

  function startEditNode(node: ObjectCanvasNode) {
    if (disabled || node.kind === 'group') return;
    setEditingNodeId(node.id);
    setDraftMarkdown(node.markdown);
    setMentionState(null);
  }

  function commitEditNode(nodeId: string, nextMarkdown = draftMarkdown) {
    const target = canvasRef.current.nodes.find((n) => n.id === nodeId);
    setEditingNodeId(null);
    setMentionState(null);
    if (!target || target.markdown === nextMarkdown) return;
    onCanvasChange(updateCanvasNode(canvasRef.current, nodeId, { markdown: nextMarkdown }));
  }

  function insertMaterialMention(nodeId: string, item: DocumentMaterialItem) {
    if (!mentionState) return;
    const tagText = `[${item.label}${item.title && item.title !== item.label ? `：${item.title.slice(0, 28)}` : ''}] `;
    const updatedMd =
      draftMarkdown.slice(0, mentionState.start) +
      tagText +
      draftMarkdown.slice(mentionState.start + 1 + mentionState.query.length);
    setDraftMarkdown(updatedMd);
    setMentionState(null);

    let nextCanvas = updateCanvasNode(canvasRef.current, nodeId, { markdown: updatedMd });
    const noteNode = nextCanvas.nodes.find((n) => n.id === nodeId);
    let matNode = nextCanvas.nodes.find((n) => n.kind === 'material' && n.materialId === item.id);
    if (!matNode && noteNode) {
      matNode = nodeFromMaterial(item, { x: noteNode.x - 350, y: noteNode.y });
      nextCanvas = addCanvasNode(nextCanvas, matNode);
    }
    if (matNode) {
      nextCanvas = connectCanvasNodes(nextCanvas, {
        fromNode: matNode.id,
        toNode: nodeId,
        kind: 'illustrates',
        label: item.label,
      });
    }
    onCanvasChange(nextCanvas);
    setStatusHint(`已引用并连线「${item.label}」。`);
  }

  function instantiateTrayMaterial(item: DocumentMaterialItem, position?: CanvasPoint) {
    if (disabled) return;
    const existing = canvasRef.current.nodes.find(
      (n) => n.kind === 'material' && n.materialId === item.id,
    );
    if (existing && !position) {
      setSelectedNodeId(existing.id);
      const el = viewportElRef.current;
      if (el) {
        const dim = defaultNodeDimensions(existing);
        const z = liveViewportRef.current.zoom;
        applyViewport({
          panX: clampCanvasPan(el.clientWidth / 2 - (existing.x + dim.width / 2) * z),
          panY: clampCanvasPan(el.clientHeight / 2 - (existing.y + dim.height / 2) * z),
          zoom: z,
        });
      }
      return;
    }
    const offset = canvasRef.current.nodes.length * 24;
    const spawn = position ?? {
      x: viewportCenterWorld().x + (offset % 120) - 60,
      y: viewportCenterWorld().y + (offset % 96) - 48,
    };
    const created = nodeFromMaterial(item, spawn);
    onCanvasChange(addCanvasNode(canvasRef.current, created));
    setSelectedNodeId(created.id);
  }

  function instantiateTrayHighlight(hl: StreamHighlightItem, position?: CanvasPoint) {
    if (disabled) return;
    const offset = canvasRef.current.nodes.length * 24;
    const spawn = position ?? {
      x: viewportCenterWorld().x + (offset % 120) - 60,
      y: viewportCenterWorld().y + (offset % 96) - 48,
    };
    const created = hl.rawAnnotation
      ? nodeFromAnnotation(hl.rawAnnotation, spawn)
      : createCanvasNoteNode({
          position: spawn,
          title:
            hl.comment.trim().split(/\r?\n/)[0]?.slice(0, 56) ||
            (hl.quote ? `${hl.quote.slice(0, 36)}…` : `${hl.locationLabel} 批注`),
          markdown: [hl.quote ? `> ${hl.quote.replace(/\n/g, '\n> ')}` : '', hl.comment.trim()]
            .filter(Boolean)
            .join('\n\n'),
          color: 'amber',
          source: hl.source,
        });
    onCanvasChange(addCanvasNode(canvasRef.current, created));
    setSelectedNodeId(created.id);
  }

  function handleJumpFromNode(node: ObjectCanvasNode) {
    if (node.kind === 'material' && node.materialId && onJumpMaterial) {
      const mat = materialById.get(node.materialId);
      if (mat) {
        if (isModal) onToggleFullscreen();
        onJumpMaterial(mat);
        return;
      }
    }
    if (node.source) {
      if (isModal) onToggleFullscreen();
      onOpenSource(node.source);
    }
  }

  // Unified pointer move / up handlers on viewport
  function handleViewportPointerMove(event: React.PointerEvent<HTMLDivElement>) {
    const active = dragRef.current;
    if (!active || active.pointerId !== event.pointerId) return;

    if (active.kind === 'pan') {
      const nextVp: ObjectCanvasViewport = {
        panX: clampCanvasPan(active.originPanX + (event.clientX - active.startClientX)),
        panY: clampCanvasPan(active.originPanY + (event.clientY - active.startClientY)),
        zoom: liveViewportRef.current.zoom,
      };
      liveViewportRef.current = nextVp;
      setLiveViewport(nextVp);
      return;
    }

    if (active.kind === 'move-node') {
      const z = clampCanvasZoom(liveViewportRef.current.zoom);
      const dx = (event.clientX - active.startClientX) / z;
      const dy = (event.clientY - active.startClientY) / z;
      const moved = active.moved || Math.hypot(dx, dy) > 3;
      if (moved !== active.moved) {
        const updated = { ...active, moved };
        dragRef.current = updated;
        setDrag(updated);
      }
      if (moved) {
        setTransientNodePatch({
          id: active.nodeId,
          x: clampCanvasCoord(active.originX + dx),
          y: clampCanvasCoord(active.originY + dy),
        });
      }
      return;
    }

    if (active.kind === 'resize-node') {
      const z = clampCanvasZoom(liveViewportRef.current.zoom);
      const dw = (event.clientX - active.startClientX) / z;
      const dh = (event.clientY - active.startClientY) / z;
      setTransientNodePatch({
        id: active.nodeId,
        width: Math.min(2400, Math.max(150, Math.round(active.originW + dw))),
        height: Math.min(2400, Math.max(80, Math.round(active.originH + dh))),
      });
      return;
    }

    if (active.kind === 'connect') {
      const cursorWorld = clientToWorld(event.clientX, event.clientY);
      const hitEl = document
        .elementFromPoint(event.clientX, event.clientY)
        ?.closest('[data-canvas-node-id]');
      const domNodeId = hitEl?.getAttribute('data-canvas-node-id') || null;
      const hitNode =
        domNodeId && domNodeId !== active.fromNodeId
          ? nodeById.get(domNodeId) || null
          : findNodeAtWorldPoint(cursorWorld, active.fromNodeId);
      const updated: DragState = {
        ...active,
        cursorWorld,
        hoverNodeId: hitNode ? hitNode.id : null,
      };
      dragRef.current = updated;
      setDrag(updated);
    }
  }

  function finishPointerInteraction(event: React.PointerEvent<HTMLDivElement>, cancelled = false) {
    const active = dragRef.current;
    if (!active || active.pointerId !== event.pointerId) return;
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      // Ignore already-released capture.
    }

    dragRef.current = null;
    setDrag(null);
    onInteractionActiveChange?.(false);

    if (cancelled) {
      setTransientNodePatch(null);
      return;
    }

    if (active.kind === 'pan') {
      onCanvasChange({
        ...canvasRef.current,
        viewport: liveViewportRef.current,
      });
      return;
    }

    if (active.kind === 'move-node') {
      const patch = transientNodePatch;
      setTransientNodePatch(null);
      if (active.moved && patch && patch.id === active.nodeId) {
        onCanvasChange(
          updateCanvasNode(canvasRef.current, active.nodeId, {
            x: patch.x,
            y: patch.y,
          }),
        );
      }
      return;
    }

    if (active.kind === 'resize-node') {
      const patch = transientNodePatch;
      setTransientNodePatch(null);
      if (patch && patch.id === active.nodeId) {
        onCanvasChange(
          updateCanvasNode(canvasRef.current, active.nodeId, {
            width: patch.width,
            height: patch.height,
          }),
        );
      }
      return;
    }

    if (active.kind === 'connect') {
      const pixelDist = Math.hypot(
        event.clientX - active.startClientX,
        event.clientY - active.startClientY,
      );
      if (pixelDist < 14) return;

      const dropWorld = clientToWorld(event.clientX, event.clientY);
      const targetId = active.hoverNodeId || findNodeAtWorldPoint(dropWorld, active.fromNodeId)?.id;
      if (targetId && targetId !== active.fromNodeId) {
        const fromNode = canvasRef.current.nodes.find((n) => n.id === active.fromNodeId);
        const toNode = canvasRef.current.nodes.find((n) => n.id === targetId);
        const inferred = fromNode && toNode ? inferBestPortSides(fromNode, toNode) : undefined;
        onCanvasChange(
          connectCanvasNodes(canvasRef.current, {
            fromNode: active.fromNodeId,
            toNode: targetId,
            fromSide: active.fromSide,
            toSide: inferred?.toSide,
            kind: 'supports',
          }),
        );
        setStatusHint('已建立连线（点击关系胶囊可切换类型或补充标签）。');
      } else {
        // Drag onto empty canvas space -> create brand-new Note card AND connect automatically!
        const newNote = createCanvasNoteNode({
          position: { x: dropWorld.x - 136, y: dropWorld.y - 40 },
          title: '延伸思考',
          markdown: '',
          color: 'teal',
          source: currentPage >= 1 ? { page: currentPage } : undefined,
        });
        let next = addCanvasNode(canvasRef.current, newNote);
        const fromNode = next.nodes.find((n) => n.id === active.fromNodeId);
        const sides = fromNode ? inferBestPortSides(fromNode, newNote) : undefined;
        next = connectCanvasNodes(next, {
          fromNode: active.fromNodeId,
          toNode: newNote.id,
          fromSide: active.fromSide,
          toSide: sides?.toSide,
          kind: 'supports',
        });
        onCanvasChange(next);
        setSelectedNodeId(newNote.id);
        setEditingNodeId(newNote.id);
        setDraftMarkdown('');
        setStatusHint('已在落点新建笔记并自动连线。');
      }
    }
  }

  const mentionCandidates = useMemo(() => {
    if (!mentionState) return [];
    const q = mentionState.query.trim().toLowerCase();
    return materials
      .filter((m) => !q || m.label.toLowerCase().includes(q) || m.title.toLowerCase().includes(q))
      .slice(0, 8);
  }, [materials, mentionState]);

  const gridSpacing = Math.max(10, 24 * liveViewport.zoom);
  const arrowMarkerId = `canvas-arrow-${markerUid}`;
  const arrowSelectedMarkerId = `canvas-arrow-sel-${markerUid}`;

  function flushWheelViewportBeforeToggle() {
    if (wheelCommitTimerRef.current !== null) {
      window.clearTimeout(wheelCommitTimerRef.current);
      wheelCommitTimerRef.current = null;
      onCanvasChange({
        ...canvasRef.current,
        viewport: liveViewportRef.current,
      });
    }
    onToggleFullscreen();
  }

  function createCenteredNote() {
    const center = viewportCenterWorld();
    const note = createCanvasNoteNode({
      position: center,
      title: '新建笔记',
      markdown: '',
      color: 'teal',
      source: currentPage >= 1 ? { page: currentPage } : undefined,
    });
    onCanvasChange(addCanvasNode(canvasRef.current, note));
    setSelectedNodeId(note.id);
    setEditingNodeId(note.id);
    setDraftMarkdown('');
  }

  function createCenteredGroup() {
    const center = viewportCenterWorld();
    const group = createCanvasGroupNode({
      position: { x: center.x - 80, y: center.y - 60 },
      title: '主题分组',
      color: 'slate',
    });
    onCanvasChange(addCanvasNode(canvasRef.current, group));
    setSelectedNodeId(group.id);
  }

  return (
    <div className={`object-canvas-shell ${isModal ? 'is-modal-body' : ''}`}>
      <div className="object-canvas-topbar" role="toolbar" aria-label="无限对象白板顶栏">
        <div className="object-canvas-topbar-left">
          <button
            type="button"
            className="object-canvas-btn"
            aria-pressed={trayOpen}
            title="展开或收起图表与高亮对象托盘"
            onClick={() => setTrayOpen((prev) => !prev)}
          >
            {isModal
              ? `对象托盘 (${materials.length + highlights.length})`
              : `托盘 (${materials.length + highlights.length})`}
          </button>
          {onStartCaptureMaterial && (
            <button
              type="button"
              className="object-canvas-btn"
              disabled={disabled}
              title="回到原文拖拽框选任意截图、插图、表格或公式（无数量限制）"
              onClick={() => {
                if (isModal) onToggleFullscreen();
                onStartCaptureMaterial('figure');
              }}
            >
              {isModal ? '+ 框选截图' : '+ 截图'}
            </button>
          )}
          {!isModal && (
            <>
              <button
                type="button"
                className="object-canvas-btn"
                disabled={disabled || canvas.nodes.length === 0}
                title="按页码与对象类型自动排布"
                onClick={handleAutoLayout}
              >
                自动排布
              </button>
              <button
                type="button"
                className="object-canvas-btn"
                disabled={disabled}
                title="新建主题分组虚线框"
                onClick={createCenteredGroup}
              >
                + 分组框
              </button>
            </>
          )}
          {isModal && onUndo && (
            <button
              type="button"
              className="object-canvas-btn"
              disabled={disabled || !canUndo}
              title="撤销"
              onClick={onUndo}
            >
              撤销
            </button>
          )}
          {isModal && onRedo && (
            <button
              type="button"
              className="object-canvas-btn"
              disabled={disabled || !canRedo}
              title="重做"
              onClick={onRedo}
            >
              重做
            </button>
          )}
          {isModal && statusHint && (
            <span className="muted" style={{ fontSize: '11.5px' }} role="status">
              {statusHint}
            </span>
          )}
        </div>

        <div className="object-canvas-topbar-right">
          {!isModal && onUndo && (
            <button
              type="button"
              className="object-canvas-btn"
              aria-label="撤销"
              disabled={disabled || !canUndo}
              title="撤销"
              onClick={onUndo}
            >
              ↶
            </button>
          )}
          {!isModal && onRedo && (
            <button
              type="button"
              className="object-canvas-btn"
              aria-label="重做"
              disabled={disabled || !canRedo}
              title="重做"
              onClick={onRedo}
            >
              ↷
            </button>
          )}
          {isModal && (
            <button
              type="button"
              className="object-canvas-btn is-accent"
              onClick={flushWheelViewportBeforeToggle}
              title="退出大窗口白板（Esc）"
            >
              <ReaderIcon name="collapse" />
              收起大窗口
            </button>
          )}
        </div>
      </div>

      <div className="object-canvas-stage">
        {trayOpen && (
          <aside className="object-canvas-tray" aria-label="对象托盘">
            <details className="object-canvas-tray-section" open>
              <summary>
                <span>图表 / 公式素材</span>
                <span>{materials.length}</span>
              </summary>
              <div className="object-canvas-tray-body">
                {onStartCaptureMaterial && (
                  <button
                    type="button"
                    className="object-canvas-btn object-canvas-tray-capture"
                    disabled={disabled}
                    onClick={() => {
                      if (isModal) onToggleFullscreen();
                      onStartCaptureMaterial('figure');
                    }}
                  >
                    + 框选截图 / 图表
                  </button>
                )}
                {materials.length === 0 ? (
                  <p className="muted" style={{ fontSize: '11px', margin: '4px 2px' }}>
                    暂无识别图表，可点上方「+ 框选截图」截取任意区域。
                  </p>
                ) : (
                  materials.map((item) => {
                    const onBoard = materialIdsOnCanvas.has(item.id);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        draggable={!disabled}
                        className="object-canvas-tray-item"
                        onDragStart={(event) => {
                          event.dataTransfer.setData(
                            'application/x-xuntu-tray',
                            JSON.stringify({ kind: 'material', id: item.id }),
                          );
                          event.dataTransfer.effectAllowed = 'copy';
                        }}
                        onClick={() => instantiateTrayMaterial(item)}
                      >
                        <div className="object-canvas-tray-item-head">
                          <span>
                            {materialKindBadge(item.kind)} ·{' '}
                            {item.locationLabel || `p.${item.page}`}
                          </span>
                          {onBoard && (
                            <span className="object-stream-badge is-on-canvas">已上板</span>
                          )}
                        </div>
                        <div className="object-canvas-tray-item-title">
                          {item.label}
                          {item.title && item.title !== item.label ? `：${item.title}` : ''}
                        </div>
                        {item.imageSrc && (
                          <img
                            src={item.imageSrc}
                            alt={item.label}
                            loading="lazy"
                            className="object-canvas-tray-thumb"
                          />
                        )}
                      </button>
                    );
                  })
                )}
              </div>
            </details>

            <details className="object-canvas-tray-section" open={materials.length === 0}>
              <summary>
                <span>高亮与批注</span>
                <span>{highlights.length}</span>
              </summary>
              <div className="object-canvas-tray-body">
                {highlights.length === 0 ? (
                  <p className="muted" style={{ fontSize: '11px', margin: '4px 2px' }}>
                    在原文划选高亮后可一键拖入白板。
                  </p>
                ) : (
                  highlights.map((hl) => {
                    const onBoard = annotationIdsOnCanvas.has(hl.id);
                    return (
                      <button
                        key={hl.id}
                        type="button"
                        draggable={!disabled}
                        className="object-canvas-tray-item"
                        onDragStart={(event) => {
                          event.dataTransfer.setData(
                            'application/x-xuntu-tray',
                            JSON.stringify({ kind: 'highlight', id: hl.id }),
                          );
                          event.dataTransfer.effectAllowed = 'copy';
                        }}
                        onClick={() => instantiateTrayHighlight(hl)}
                      >
                        <div className="object-canvas-tray-item-head">
                          <span>{hl.locationLabel}</span>
                          {onBoard && (
                            <span className="object-stream-badge is-on-canvas">已上板</span>
                          )}
                        </div>
                        <div className="object-canvas-tray-item-title">
                          {hl.comment.trim() || hl.quote || '区域标注'}
                        </div>
                      </button>
                    );
                  })
                )}
              </div>
            </details>
          </aside>
        )}

        <div
          ref={viewportElRef}
          tabIndex={0}
          role="application"
          aria-label="无限二维对象白板"
          className={`object-canvas-viewport ${drag?.kind === 'pan' || spaceHeld ? 'is-panning' : ''} ${drag?.kind === 'connect' ? 'is-connecting' : ''}`}
          style={{
            backgroundPosition: `${liveViewport.panX}px ${liveViewport.panY}px`,
            backgroundSize: `${gridSpacing}px ${gridSpacing}px`,
          }}
          onDragOver={(event) => {
            if (event.dataTransfer.types.includes('application/x-xuntu-tray')) {
              event.preventDefault();
              event.dataTransfer.dropEffect = 'copy';
            }
          }}
          onDrop={(event) => {
            const raw = event.dataTransfer.getData('application/x-xuntu-tray');
            if (!raw) return;
            event.preventDefault();
            try {
              const parsed = JSON.parse(raw) as { kind: 'material' | 'highlight'; id: string };
              const world = clientToWorld(event.clientX, event.clientY);
              const centered = { x: world.x - 140, y: world.y - 80 };
              if (parsed.kind === 'material') {
                const item = materialById.get(parsed.id);
                if (item) instantiateTrayMaterial(item, centered);
              } else {
                const hl = highlights.find((h) => h.id === parsed.id);
                if (hl) instantiateTrayHighlight(hl, centered);
              }
            } catch {
              // Ignore malformed drag payload.
            }
          }}
          onPointerDown={(event) => {
            const target = event.target as HTMLElement;
            const isMiddle = event.button === 1;
            const isBackground =
              event.button === 0 &&
              (spaceHeld ||
                (!target.closest('.object-canvas-node') &&
                  !target.closest('.object-canvas-edge-pill-wrap') &&
                  !target.closest('.object-canvas-hud')));
            if (!isMiddle && !isBackground) return;
            event.preventDefault();
            setSelectedNodeId(null);
            setSelectedEdgeId(null);
            event.currentTarget.setPointerCapture(event.pointerId);
            const nextDrag: DragState = {
              kind: 'pan',
              pointerId: event.pointerId,
              startClientX: event.clientX,
              startClientY: event.clientY,
              originPanX: liveViewportRef.current.panX,
              originPanY: liveViewportRef.current.panY,
            };
            dragRef.current = nextDrag;
            setDrag(nextDrag);
            onInteractionActiveChange?.(true);
          }}
          onPointerMove={handleViewportPointerMove}
          onPointerUp={(event) => finishPointerInteraction(event, false)}
          onPointerCancel={(event) => finishPointerInteraction(event, true)}
          onDoubleClick={(event) => {
            if (disabled) return;
            const target = event.target as HTMLElement;
            if (
              target.closest('.object-canvas-node') ||
              target.closest('.object-canvas-edge-pill-wrap') ||
              target.closest('.object-canvas-hud')
            ) {
              return;
            }
            const drop = clientToWorld(event.clientX, event.clientY);
            const note = createCanvasNoteNode({
              position: { x: drop.x - 136, y: drop.y - 60 },
              title: '随手笔记',
              markdown: '',
              color: 'teal',
              source: currentPage >= 1 ? { page: currentPage } : undefined,
            });
            onCanvasChange(addCanvasNode(canvasRef.current, note));
            setSelectedNodeId(note.id);
            setEditingNodeId(note.id);
            setDraftMarkdown('');
          }}
          onKeyDown={(event) => {
            const target = event.target as HTMLElement;
            if (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
            if ((event.key === 'Delete' || event.key === 'Backspace') && !disabled) {
              if (selectedEdgeId) {
                event.preventDefault();
                onCanvasChange(deleteCanvasEdge(canvasRef.current, selectedEdgeId));
                setSelectedEdgeId(null);
              } else if (selectedNodeId && editingNodeId !== selectedNodeId) {
                event.preventDefault();
                onCanvasChange(deleteCanvasNode(canvasRef.current, selectedNodeId));
                setSelectedNodeId(null);
              }
            } else if (event.key === '0') {
              event.preventDefault();
              handleFitAll();
            }
          }}
        >
          {renderedNodes.length === 0 && (
            <div className="object-canvas-empty-hint">
              <strong>无限二维对象白板</strong>
              <br />
              <span>
                双击空白处新建笔记，或从左侧「托盘」拖入截图图表与高亮；拖拽卡片四边圆点即可自由连线推演。
              </span>
            </div>
          )}

          <div
            className="object-canvas-world"
            style={{
              transform: `translate3d(${liveViewport.panX}px, ${liveViewport.panY}px, 0) scale(${liveViewport.zoom})`,
            }}
          >
            {/* SVG Cubic Bezier Edges + Arrowheads */}
            <svg className="object-canvas-edges" aria-label="对象关联连线">
              <defs>
                <marker
                  id={arrowMarkerId}
                  markerWidth="9"
                  markerHeight="9"
                  refX="7.5"
                  refY="4.5"
                  orient="auto"
                >
                  <path d="M 0 0.8 L 8.2 4.5 L 0 8.2 Z" style={{ fill: 'var(--accent)' }} />
                </marker>
                <marker
                  id={arrowSelectedMarkerId}
                  markerWidth="9"
                  markerHeight="9"
                  refX="7.5"
                  refY="4.5"
                  orient="auto"
                >
                  <path d="M 0 0.8 L 8.2 4.5 L 0 8.2 Z" style={{ fill: 'var(--brand-spark)' }} />
                </marker>
              </defs>

              {canvas.edges.map((edge) => {
                const src = nodeById.get(edge.fromNode);
                const dst = nodeById.get(edge.toNode);
                if (!src || !dst) return null;
                const fallbackSides = inferBestPortSides(src, dst);
                const fromSide = edge.fromSide ?? fallbackSides.fromSide;
                const toSide = edge.toSide ?? fallbackSides.toSide;
                const p1 = nodePortPoint(src, fromSide);
                const p2 = nodePortPoint(dst, toSide);
                const { path } = cubicBezierEdgePath(p1, fromSide, p2, toSide);
                const isSelected = selectedEdgeId === edge.id;
                return (
                  <g key={edge.id}>
                    <path
                      d={path}
                      fill="none"
                      style={{ stroke: isSelected ? 'var(--brand-spark)' : 'var(--accent)' }}
                      strokeWidth={isSelected ? 2.6 : 1.9}
                      markerEnd={`url(#${isSelected ? arrowSelectedMarkerId : arrowMarkerId})`}
                    />
                    <path
                      d={path}
                      fill="none"
                      stroke="transparent"
                      strokeWidth={16}
                      className="object-canvas-edge-hit"
                      onClick={(event) => {
                        event.stopPropagation();
                        setSelectedEdgeId(edge.id);
                        setSelectedNodeId(null);
                      }}
                    />
                  </g>
                );
              })}

              {drag?.kind === 'connect' &&
                (() => {
                  const src = nodeById.get(drag.fromNodeId);
                  if (!src) return null;
                  const startPt = nodePortPoint(src, drag.fromSide);
                  const hoverNode = drag.hoverNodeId ? nodeById.get(drag.hoverNodeId) : null;
                  const toSide: CanvasPortSide = hoverNode
                    ? inferBestPortSides(src, hoverNode).toSide
                    : drag.fromSide === 'left'
                      ? 'right'
                      : drag.fromSide === 'right'
                        ? 'left'
                        : drag.fromSide === 'top'
                          ? 'bottom'
                          : 'top';
                  const endPt = hoverNode ? nodePortPoint(hoverNode, toSide) : drag.cursorWorld;
                  const { path } = cubicBezierEdgePath(startPt, drag.fromSide, endPt, toSide);
                  return (
                    <path
                      d={path}
                      fill="none"
                      style={{ stroke: 'var(--accent)' }}
                      strokeWidth={2}
                      strokeDasharray="6 4"
                      markerEnd={`url(#${arrowMarkerId})`}
                    />
                  );
                })()}
            </svg>

            {/* Interactive Edge Relation Pills */}
            {canvas.edges.map((edge) => {
              const src = nodeById.get(edge.fromNode);
              const dst = nodeById.get(edge.toNode);
              if (!src || !dst) return null;
              const fallbackSides = inferBestPortSides(src, dst);
              const fromSide = edge.fromSide ?? fallbackSides.fromSide;
              const toSide = edge.toSide ?? fallbackSides.toSide;
              const { midX, midY } = cubicBezierEdgePath(
                nodePortPoint(src, fromSide),
                fromSide,
                nodePortPoint(dst, toSide),
                toSide,
              );
              const isSelected = selectedEdgeId === edge.id;
              const kindText = OBJECT_CANVAS_EDGE_LABELS[edge.kind];

              return (
                <div
                  key={`pill-${edge.id}`}
                  className="object-canvas-edge-pill-wrap"
                  style={{ left: midX, top: midY }}
                  onPointerDown={(e) => e.stopPropagation()}
                >
                  <button
                    type="button"
                    className={`object-canvas-edge-pill ${isSelected ? 'is-selected' : ''}`}
                    title="点击选中；再次点击切换关系类型"
                    onClick={(event) => {
                      event.stopPropagation();
                      if (isSelected && !disabled) {
                        onCanvasChange(
                          updateCanvasEdge(canvasRef.current, edge.id, {
                            kind: nextCanvasEdgeKind(edge.kind),
                          }),
                        );
                      } else {
                        setSelectedEdgeId(edge.id);
                        setSelectedNodeId(null);
                      }
                    }}
                  >
                    <span>{kindText}</span>
                    {edge.label.trim() && <span>· {edge.label.trim()}</span>}
                  </button>

                  {isSelected && !disabled && (
                    <div className="object-canvas-edge-editor">
                      <button
                        type="button"
                        title="切换关系类型（支撑 / 解释 / 限定 / 对比 / 质疑 / 推演）"
                        onClick={() =>
                          onCanvasChange(
                            updateCanvasEdge(canvasRef.current, edge.id, {
                              kind: nextCanvasEdgeKind(edge.kind),
                            }),
                          )
                        }
                      >
                        切换：{OBJECT_CANVAS_EDGE_LABELS[nextCanvasEdgeKind(edge.kind)]}
                      </button>
                      <input
                        aria-label="连线简短标签"
                        placeholder="补充标签…"
                        value={edge.label}
                        onChange={(e) =>
                          onCanvasChange(
                            updateCanvasEdge(canvasRef.current, edge.id, {
                              label: e.target.value,
                            }),
                          )
                        }
                      />
                      <button
                        type="button"
                        title="删除连线"
                        onClick={() => {
                          onCanvasChange(deleteCanvasEdge(canvasRef.current, edge.id));
                          setSelectedEdgeId(null);
                        }}
                      >
                        ×
                      </button>
                    </div>
                  )}
                </div>
              );
            })}

            {/* Canvas Nodes (Groups, Materials, Notes) */}
            {renderedNodes.map((node) => {
              const dim = defaultNodeDimensions(node);
              const isSelected = selectedNodeId === node.id;
              const isEditing = editingNodeId === node.id;
              const isEditingTitle = editingTitleNodeId === node.id;
              const isConnectTarget = drag?.kind === 'connect' && drag.hoverNodeId === node.id;
              const jumpLabel = node.source
                ? node.source.webAnchor?.blockId
                  ? `${node.source.webAnchor.blockId} ↵`
                  : `p.${node.source.page} ↵`
                : '';

              return (
                <article
                  key={node.id}
                  data-canvas-node-id={node.id}
                  className={`object-canvas-node kind-${node.kind} tone-${node.color || 'teal'} ${isSelected ? 'is-selected' : ''} ${isConnectTarget ? 'is-connect-target' : ''}`}
                  style={{
                    left: node.x,
                    top: node.y,
                    width: dim.width,
                    height: dim.height,
                  }}
                  onPointerDown={(event) => {
                    if (spaceHeld || event.button === 1) return;
                    setSelectedNodeId(node.id);
                    setSelectedEdgeId(null);
                  }}
                >
                  {/* 4-Side Port Dots */}
                  {!disabled &&
                    CANVAS_PORT_SIDES.map((side) => (
                      <button
                        key={side}
                        type="button"
                        aria-label={`从${side}端口拖出连线`}
                        title="拖到另一张卡片建立连线；拖到空白处自动新建关联笔记"
                        className={`object-canvas-port side-${side}`}
                        onPointerDown={(event) => {
                          if (event.button !== 0 || disabled) return;
                          event.preventDefault();
                          event.stopPropagation();
                          viewportElRef.current?.setPointerCapture(event.pointerId);
                          const startWorld = nodePortPoint(node, side);
                          const nextDrag: DragState = {
                            kind: 'connect',
                            pointerId: event.pointerId,
                            fromNodeId: node.id,
                            fromSide: side,
                            startClientX: event.clientX,
                            startClientY: event.clientY,
                            cursorWorld: startWorld,
                            hoverNodeId: null,
                          };
                          dragRef.current = nextDrag;
                          setDrag(nextDrag);
                          onInteractionActiveChange?.(true);
                        }}
                      />
                    ))}

                  <header
                    className="object-canvas-node-header"
                    onPointerDown={(event) => {
                      if (
                        event.button !== 0 ||
                        disabled ||
                        spaceHeld ||
                        (event.target as HTMLElement).closest('button, input')
                      ) {
                        return;
                      }
                      event.preventDefault();
                      event.stopPropagation();
                      setSelectedNodeId(node.id);
                      setSelectedEdgeId(null);
                      viewportElRef.current?.setPointerCapture(event.pointerId);
                      const nextDrag: DragState = {
                        kind: 'move-node',
                        pointerId: event.pointerId,
                        nodeId: node.id,
                        startClientX: event.clientX,
                        startClientY: event.clientY,
                        originX: node.x,
                        originY: node.y,
                        moved: false,
                      };
                      dragRef.current = nextDrag;
                      setDrag(nextDrag);
                      onInteractionActiveChange?.(true);
                    }}
                    onDoubleClick={(event) => {
                      if (disabled) return;
                      event.stopPropagation();
                      setEditingTitleNodeId(node.id);
                      setDraftTitle(node.title);
                    }}
                  >
                    <div className="object-canvas-node-title-group">
                      {node.kind === 'material' && (
                        <span className="object-stream-badge">
                          {materialKindBadge(node.materialKind)}
                        </span>
                      )}
                      {node.kind === 'group' && <span className="object-stream-badge">分组</span>}
                      {isEditingTitle ? (
                        <input
                          autoFocus
                          aria-label="编辑卡片标题"
                          className="object-canvas-node-title-input"
                          value={draftTitle}
                          onChange={(e) => setDraftTitle(e.target.value)}
                          onBlur={() => {
                            setEditingTitleNodeId(null);
                            if (draftTitle.trim() && draftTitle.trim() !== node.title) {
                              onCanvasChange(
                                updateCanvasNode(canvasRef.current, node.id, {
                                  title: draftTitle.trim(),
                                }),
                              );
                            }
                          }}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              (e.currentTarget as HTMLInputElement).blur();
                            } else if (e.key === 'Escape') {
                              e.preventDefault();
                              setEditingTitleNodeId(null);
                            }
                          }}
                        />
                      ) : (
                        <span className="object-canvas-node-title" title={node.title}>
                          {node.title}
                        </span>
                      )}
                    </div>

                    <div className="object-canvas-node-tools">
                      {jumpLabel && (
                        <button
                          type="button"
                          className="object-canvas-mini-btn is-jump"
                          title="跳回原文精确位置"
                          onClick={(event) => {
                            event.stopPropagation();
                            handleJumpFromNode(node);
                          }}
                        >
                          [{jumpLabel}]
                        </button>
                      )}
                      {!disabled && node.kind !== 'group' && !isEditing && (
                        <button
                          type="button"
                          className="object-canvas-mini-btn"
                          title="编辑 Markdown 内容（或直接双击卡片正文）"
                          onClick={(event) => {
                            event.stopPropagation();
                            startEditNode(node);
                          }}
                        >
                          编辑
                        </button>
                      )}
                      {!disabled && (
                        <button
                          type="button"
                          className="object-canvas-mini-btn is-danger"
                          aria-label={`删除卡片 ${node.title}`}
                          title="删除卡片"
                          onClick={(event) => {
                            event.stopPropagation();
                            onCanvasChange(deleteCanvasNode(canvasRef.current, node.id));
                            if (selectedNodeId === node.id) setSelectedNodeId(null);
                          }}
                        >
                          ×
                        </button>
                      )}
                    </div>
                  </header>

                  {node.kind !== 'group' && (
                    <div
                      className="object-canvas-node-body"
                      onDoubleClick={(event) => {
                        event.stopPropagation();
                        startEditNode(node);
                      }}
                    >
                      {node.kind === 'material' && node.imageSrc && (
                        <div className="object-canvas-material-figure">
                          <img src={node.imageSrc} alt={node.title} loading="lazy" />
                        </div>
                      )}

                      {node.kind === 'material' && node.materialKind === 'equation' && node.tex && (
                        <div className="object-canvas-material-math">
                          <MathView tex={node.tex} displayMode />
                        </div>
                      )}

                      {isEditing ? (
                        <div className="object-canvas-editor-wrap">
                          <textarea
                            autoFocus
                            aria-label={`编辑 ${node.title} 内容`}
                            placeholder="支持 Markdown 与公式 $...$；输入 @ 可快速引用并连线图表素材（Ctrl/⌘ + Enter 完成）"
                            value={draftMarkdown}
                            onChange={(event) => {
                              const val = event.target.value;
                              setDraftMarkdown(val);
                              setMentionState(
                                resolveMentionQuery(val, event.target.selectionStart ?? val.length),
                              );
                            }}
                            onKeyDown={(event) => {
                              if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                                event.preventDefault();
                                commitEditNode(node.id, draftMarkdown);
                              } else if (event.key === 'Escape') {
                                event.preventDefault();
                                event.stopPropagation();
                                skipNextBlurCommitRef.current = true;
                                setEditingNodeId(null);
                                setMentionState(null);
                              }
                            }}
                            onBlur={() => {
                              if (skipNextBlurCommitRef.current) {
                                skipNextBlurCommitRef.current = false;
                                return;
                              }
                              commitEditNode(node.id, draftMarkdown);
                            }}
                          />

                          {mentionCandidates.length > 0 && (
                            <div
                              className="object-canvas-mention-menu"
                              role="listbox"
                              aria-label="引用图表素材"
                            >
                              {mentionCandidates.map((mat) => (
                                <button
                                  key={mat.id}
                                  type="button"
                                  className="object-canvas-mention-item"
                                  onPointerDown={(e) => {
                                    e.preventDefault();
                                    skipNextBlurCommitRef.current = true;
                                  }}
                                  onClick={() => {
                                    skipNextBlurCommitRef.current = false;
                                    insertMaterialMention(node.id, mat);
                                  }}
                                >
                                  <span>
                                    <strong>{mat.label}</strong>
                                    {mat.title && mat.title !== mat.label
                                      ? ` · ${mat.title.slice(0, 26)}`
                                      : ''}
                                  </span>
                                  <span>p.{mat.page}</span>
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      ) : node.markdown.trim() ? (
                        <div className="canvas-node-markdown">
                          <FormattedCanvasMarkdown
                            markdown={node.markdown}
                            renderMarkdown={renderMarkdown}
                            onCitationClick={(cite) =>
                              resolveMaterialCitationJump(
                                cite,
                                materials,
                                onOpenSource,
                                onJumpMaterial,
                              )
                            }
                          />
                        </div>
                      ) : (
                        <span className="object-canvas-placeholder">
                          {node.kind === 'material'
                            ? '双击补充图表解读…'
                            : '双击输入笔记（支持 Markdown、公式与 @引用图表）…'}
                        </span>
                      )}
                    </div>
                  )}

                  {isSelected && !disabled && (
                    <footer className="object-canvas-node-footer">
                      <div className="object-stream-color-dots" role="group" aria-label="卡片颜色">
                        {OBJECT_CANVAS_COLORS.map((color) => (
                          <button
                            key={color}
                            type="button"
                            className={`canvas-node-color-dot canvas-swatch-${color}`}
                            aria-label={`设为${OBJECT_CANVAS_COLOR_LABELS[color]}色`}
                            aria-pressed={(node.color || 'teal') === color}
                            onClick={(event) => {
                              event.stopPropagation();
                              onCanvasChange(
                                updateCanvasNode(canvasRef.current, node.id, { color }),
                              );
                            }}
                          />
                        ))}
                      </div>
                      {node.kind === 'note' && materials.length > 0 && !isEditing && (
                        <button
                          type="button"
                          className="object-canvas-mini-btn"
                          onClick={(event) => {
                            event.stopPropagation();
                            const nextMd = `${node.markdown ? `${node.markdown}\n` : ''}@`;
                            setEditingNodeId(node.id);
                            setDraftMarkdown(nextMd);
                            setMentionState({ start: nextMd.length - 1, query: '' });
                          }}
                        >
                          @ 引用图表
                        </button>
                      )}
                    </footer>
                  )}

                  {!disabled && (
                    <div
                      className="object-canvas-resize-handle"
                      title="拖拽调整卡片尺寸"
                      onPointerDown={(event) => {
                        if (event.button !== 0 || disabled) return;
                        event.preventDefault();
                        event.stopPropagation();
                        viewportElRef.current?.setPointerCapture(event.pointerId);
                        const nextDrag: DragState = {
                          kind: 'resize-node',
                          pointerId: event.pointerId,
                          nodeId: node.id,
                          startClientX: event.clientX,
                          startClientY: event.clientY,
                          originW: dim.width,
                          originH: dim.height,
                        };
                        dragRef.current = nextDrag;
                        setDrag(nextDrag);
                        onInteractionActiveChange?.(true);
                      }}
                    />
                  )}
                </article>
              );
            })}
          </div>

          {/* Floating Bottom-Right HUD */}
          <div
            className={`object-canvas-hud ${isModal ? 'is-modal' : 'is-inline'}`}
            role="toolbar"
            aria-label="白板缩放与创建控制栏"
            onPointerDown={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              className="object-canvas-btn"
              aria-label="缩小白板"
              title="缩小"
              onClick={() => handleZoomStep(0.8)}
            >
              −
            </button>
            <button
              type="button"
              className="object-canvas-btn"
              title="点击适应全部卡片（快捷键 0）"
              onClick={handleFitAll}
            >
              {Math.round(liveViewport.zoom * 100)}% · {isModal ? '适应全部' : '适应'}
            </button>
            <button
              type="button"
              className="object-canvas-btn"
              aria-label="放大白板"
              title="放大"
              onClick={() => handleZoomStep(1.25)}
            >
              +
            </button>

            <span className="object-canvas-hud-divider" aria-hidden="true" />

            {isModal && (
              <button
                type="button"
                className="object-canvas-btn"
                disabled={disabled || canvas.nodes.length === 0}
                onClick={handleAutoLayout}
              >
                一键自动排布
              </button>
            )}
            <button
              type="button"
              className="object-canvas-btn"
              disabled={disabled}
              onClick={createCenteredNote}
            >
              {isModal ? '+ 新建笔记' : '+ 笔记'}
            </button>
            {isModal && (
              <button
                type="button"
                className="object-canvas-btn"
                disabled={disabled}
                onClick={createCenteredGroup}
              >
                + 分组框
              </button>
            )}

            {isModal && <span className="object-canvas-hud-divider" aria-hidden="true" />}

            <button
              type="button"
              className="object-canvas-btn"
              popoverTarget={exportPopoverId}
              style={{ anchorName: exportAnchorName } as CSSProperties}
              onClick={(event) => {
                const pop = exportPopoverRef.current;
                if (!pop) return;
                const rect = event.currentTarget.getBoundingClientRect();
                const popW = 224;
                const popH = 220;
                pop.style.setProperty(
                  '--popover-top',
                  `${Math.max(12, Math.round(rect.top - popH - 8))}px`,
                );
                pop.style.setProperty(
                  '--popover-left',
                  `${Math.max(12, Math.min(window.innerWidth - popW - 12, Math.round(rect.right - popW)))}px`,
                );
              }}
            >
              导出 ▾
            </button>

            {!isModal && (
              <button
                type="button"
                className="object-canvas-btn is-primary-cta"
                title="打开全屏大窗口白板自由推演"
                onClick={flushWheelViewportBeforeToggle}
              >
                大窗口白板 ↗
              </button>
            )}

            <div
              id={exportPopoverId}
              ref={exportPopoverRef}
              popover="auto"
              className="object-canvas-export-popover"
              style={{ '--target-anchor': exportAnchorName } as CSSProperties}
            >
              <div className="object-canvas-export-list">
                <button
                  type="button"
                  onClick={() => {
                    track('export.canvas.json');
                    exportPopoverRef.current?.hidePopover?.();
                    downloadTextFile(
                      toObsidianCanvasJson(canvasRef.current),
                      `${paperId}.canvas`,
                      'application/json;charset=utf-8',
                    );
                    setStatusHint('已下载标准 JSON Canvas 1.0 (.canvas) 文件。');
                  }}
                >
                  <span>下载 Obsidian (.canvas)</span>
                  <small>JSON 1.0</small>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    track('export.canvas.markdown_outline');
                    exportPopoverRef.current?.hidePopover?.();
                    const md = canvasToMarkdownOutline(paperTitle, canvasRef.current);
                    void copyTextToClipboard(md).then((copied) => {
                      if (copied) {
                        setStatusHint('已复制白板 Markdown 大纲到剪贴板。');
                      } else {
                        downloadTextFile(
                          md,
                          `${paperId}-canvas-outline.md`,
                          'text/markdown;charset=utf-8',
                        );
                      }
                    });
                  }}
                >
                  <span>复制 Markdown 大纲</span>
                  <small>.md</small>
                </button>
                <div className="object-canvas-export-sep" role="separator" />
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/canvas-export?format=obsidian_zip`}
                  onClick={() => {
                    track('export.canvas.obsidian_zip');
                    exportPopoverRef.current?.hidePopover?.();
                  }}
                >
                  <span>导出 Obsidian 资源包</span>
                  <small>.zip</small>
                </a>
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/canvas-export?format=docx`}
                  onClick={() => {
                    track('export.canvas.docx');
                    exportPopoverRef.current?.hidePopover?.();
                  }}
                >
                  <span>导出 Word 图文报告</span>
                  <small>.docx</small>
                </a>
                <a
                  href={`/api/papers/${encodeURIComponent(paperId)}/canvas-export?format=html`}
                  onClick={() => {
                    track('export.canvas.html');
                    exportPopoverRef.current?.hidePopover?.();
                  }}
                >
                  <span>导出离线 HTML 画布</span>
                  <small>.html</small>
                </a>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

export function InfiniteObjectCanvas({
  paperId,
  paperTitle,
  canvas,
  materials = [],
  annotations,
  highlightItems,
  currentPage,
  disabled = false,
  focusNodeRequest,
  fullscreenOpen,
  onFullscreenChange,
  onInteractionActiveChange,
  onCanvasChange,
  onOpenSource,
  onJumpMaterial,
  onStartCaptureMaterial,
  onUndo,
  onRedo,
  canUndo,
  canRedo,
  renderMarkdown,
}: InfiniteObjectCanvasProps) {
  const activeCanvas = canvas ?? emptyObjectCanvas();
  const [uncontrolledFullscreen, setUncontrolledFullscreen] = useState(false);
  const isFullscreen = fullscreenOpen ?? uncontrolledFullscreen;
  const dialogRef = useRef<HTMLDialogElement>(null);

  const setFullscreen = (next: boolean) => {
    if (fullscreenOpen === undefined) {
      setUncontrolledFullscreen(next);
    }
    onFullscreenChange?.(next);
  };

  useLayoutEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (isFullscreen) {
      if (!dlg.open) {
        dlg.showModal();
      }
    } else if (dlg.open) {
      dlg.close();
    }
  }, [isFullscreen]);

  const resolvedHighlights = useMemo<StreamHighlightItem[]>(() => {
    if (highlightItems) return highlightItems;
    if (!annotations?.length) return [];
    return annotations.map((ann) => {
      const p = ann.position.pageIndex + 1;
      return {
        id: ann.id,
        color: ann.color,
        quote: ann.text || '',
        comment: ann.comment || '',
        page: p,
        locationLabel: `p.${p}`,
        source: sourceFromAnnotation(ann),
        rawAnnotation: ann,
      };
    });
  }, [highlightItems, annotations]);

  return (
    <>
      {!isFullscreen && (
        <ObjectCanvasSurface
          paperId={paperId}
          paperTitle={paperTitle}
          canvas={activeCanvas}
          materials={materials}
          highlights={resolvedHighlights}
          currentPage={currentPage}
          disabled={disabled}
          isModal={false}
          focusNodeRequest={focusNodeRequest}
          onToggleFullscreen={() => setFullscreen(true)}
          onInteractionActiveChange={onInteractionActiveChange}
          onCanvasChange={onCanvasChange}
          onOpenSource={onOpenSource}
          onJumpMaterial={onJumpMaterial}
          onStartCaptureMaterial={onStartCaptureMaterial}
          onUndo={onUndo}
          onRedo={onRedo}
          canUndo={canUndo}
          canRedo={canRedo}
          renderMarkdown={renderMarkdown}
        />
      )}

      <dialog
        ref={dialogRef}
        className="object-canvas-modal"
        aria-label={`${paperTitle} · 无限二维对象白板`}
        onClose={() => setFullscreen(false)}
        onClick={(event) => {
          if (event.target === dialogRef.current) {
            setFullscreen(false);
          }
        }}
      >
        {isFullscreen && (
          <ObjectCanvasSurface
            paperId={paperId}
            paperTitle={paperTitle}
            canvas={activeCanvas}
            materials={materials}
            highlights={resolvedHighlights}
            currentPage={currentPage}
            disabled={disabled}
            isModal={true}
            focusNodeRequest={focusNodeRequest}
            onToggleFullscreen={() => setFullscreen(false)}
            onInteractionActiveChange={onInteractionActiveChange}
            onCanvasChange={onCanvasChange}
            onOpenSource={onOpenSource}
            onJumpMaterial={onJumpMaterial}
            onStartCaptureMaterial={onStartCaptureMaterial}
            onUndo={onUndo}
            onRedo={onRedo}
            canUndo={canUndo}
            canRedo={canRedo}
            renderMarkdown={renderMarkdown}
          />
        )}
      </dialog>
    </>
  );
}
