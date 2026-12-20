import { useLayoutEffect, useId, useRef, useState, type ReactNode } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import {
  RELATIONS,
  FRAMEWORK_ATTRIBUTIONS,
  type ReadingGuide,
  type ReadingClaim,
  type ReadingSource,
  type RelationKind,
} from './reading-guide';
import {
  connectNodes,
  deleteEdge,
  deleteNode,
  dropGraphSources,
  expandNodesForTarget,
  toggleCollapsedNode,
  visibleGraph,
} from './reading-graph';
import { ReadingSourcePreview } from './ReadingSourcePreview';
import { ArgumentGraphInspector } from './ArgumentGraphInspector';
import { ReaderIcon } from '../reader/ReaderIcon';
import { useRelationViewport } from './useRelationViewport';
import { PendingReadingSource } from './PendingReadingSource';

type Props = {
  claim: ReadingClaim;
  guide: ReadingGuide;
  onGuideChange: (guide: ReadingGuide) => void;
  onOpenFramework: () => void;
  sourceLinks: (
    key: string,
    fallback?: ReadingSource[],
    label?: string,
    openSource?: (source: ReadingSource) => void,
  ) => ReactNode;
  pdf: PDFDocumentProxy | null;
  disabled: boolean;
  sources: ReadingSource[];
  onChange: (claim: ReadingClaim) => void;
  onOpenSource: (source: ReadingSource) => void;
  onSelectRelation: (id: string) => void;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
};

export function ReadingRelationGraph({
  claim,
  guide,
  onGuideChange,
  onOpenFramework,
  sourceLinks,
  pdf,
  disabled,
  sources,
  onChange,
  onOpenSource,
  onSelectRelation,
  onUndo,
  onRedo,
  canUndo,
  canRedo,
}: Props) {
  const [selected, setSelected] = useState('claim');
  const [selectedEdge, setSelectedEdge] = useState('');
  const [connecting, setConnecting] = useState(false);
  const [from, setFrom] = useState('');
  const [kind, setKind] = useState<RelationKind>('supports');
  const [message, setMessage] = useState('');
  const [placing, setPlacing] = useState<ReadingSource[] | null>(null);
  const [dropTarget, setDropTarget] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [hand, setHand] = useState(false);
  const [panning, setPanning] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const pan = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
  const didPan = useRef(false);
  const more = useRef<HTMLDetailsElement>(null);
  const [moving, setMoving] = useState<{ id: string; x: number; y: number } | null>(null);
  const drag = useRef<{
    id: string;
    startX: number;
    startY: number;
    x: number;
    y: number;
    moved: boolean;
  } | null>(null);
  const didDrag = useRef(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const marker = useId().replace(/:/g, '');
  const graph = visibleGraph(claim, guide);
  const allNodes = graph.allNodes.map((node) =>
    moving?.id === node.id ? { ...node, ...moving } : node,
  );
  const nodes = graph.nodes.map((node) => (moving?.id === node.id ? { ...node, ...moving } : node));
  const edges = graph.edges;
  const edge = edges.find((item) => item.id === selectedEdge);
  const node = nodes.find((item) => item.id === selected) || nodes[0];
  const relation = claim.relations.find((item) => `source:${item.id}` === node.id);
  const argumentNode = edge?.id.startsWith('argument:')
    ? nodes.find((item) => item.id === edge.from)
    : !edge
      ? node
      : undefined;
  const argumentNote = guide.argumentNotes?.find((item) => `note:${item.id}` === argumentNode?.id);
  const comparison = guide.frameworkComparisons?.find(
    (item) => `comparison:${item.id}` === argumentNode?.id,
  );
  const argumentNodes = allNodes.filter(
    (item) => item.category === 'note' || item.category === 'comparison',
  );
  const collapsedSet = new Set(claim.collapsedNodes || []);
  const width = Math.max(800, ...nodes.map((item) => item.x + 240));
  const height = Math.max(590, ...nodes.map((item) => item.y + 265));

  useLayoutEffect(() => {
    if (expanded) dialog.current?.showModal();
  }, [expanded]);
  const view = useRelationViewport(width, height, expanded, { x: node.x + 105, y: node.y + 120 });
  const { zoom, changeZoom, fit } = view;
  useLayoutEffect(() => {
    if (inspectorOpen) view.center({ x: node.x + 105, y: node.y + 120 });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- recentre only when the inspector opens or the selection changes
  }, [inspectorOpen, selected]);
  function openEdge(id: string) {
    setSelectedEdge(id);
    setInspectorOpen(true);
  }

  function placementPoint(clientX?: number, clientY?: number) {
    const element = view.element;
    const surface = element?.querySelector('.relation-editor-surface');
    if (!element || !surface) return { x: node.x + 260, y: node.y };
    const bounds = surface.getBoundingClientRect(),
      viewportBounds = element.getBoundingClientRect();
    return {
      x: ((clientX ?? viewportBounds.left + element.clientWidth / 2) - bounds.left) / zoom - 105,
      y: ((clientY ?? viewportBounds.top + element.clientHeight / 2) - bounds.top) / zoom - 36,
    };
  }
  function placeSources(items: ReadingSource[], nodeId?: string, position = placementPoint()) {
    if (disabled) return;
    try {
      const result = dropGraphSources(guide, claim.id, items, { nodeId, position });
      changeZoom(zoom);
      onGuideChange(result.guide);
      setSelected(result.nodeId);
      setSelectedEdge('');
      setInspectorOpen(!!nodeId);
      if (result.nodeId.startsWith('source:')) onSelectRelation(result.nodeId.slice(7));
      setPlacing(null);
      setDropTarget('');
      setConnecting(false);
      setFrom('');
      setMessage(nodeId ? '已关联原文' : '已添加原文节点');
    } catch (error) {
      setMessage((error as Error).message);
    }
  }
  function togglePlacement() {
    setPlacing(placing ? null : structuredClone(sources));
    setConnecting(false);
    setFrom('');
    setHand(false);
    setMessage('');
  }
  function targetNode(target: EventTarget | null) {
    return target instanceof Element
      ? target.closest('[data-graph-node]')?.getAttribute('data-graph-node') || undefined
      : undefined;
  }
  function choose(id: string) {
    if (placing) {
      placeSources(placing, id);
      return;
    }
    if (didDrag.current) {
      didDrag.current = false;
      return;
    }
    if (connecting) {
      if (!from) {
        setFrom(id);
        setMessage('选择终点节点');
        return;
      }
      try {
        onChange(connectNodes(claim, from, id, kind, [], guide));
        setFrom('');
        setConnecting(false);
        setMessage('连线已建立，可点击连线补充解释。');
      } catch (error) {
        setMessage((error as Error).message);
      }
      return;
    }
    setSelected(id);
    setSelectedEdge('');
    setInspectorOpen(true);
    if (id.startsWith('source:')) onSelectRelation(id.slice(7));
    const source = nodes.find((item) => item.id === id)?.source;
    if (source && !expanded) onOpenSource(source);
  }
  function updateEdge(patch: { kind?: RelationKind; explanation?: string }) {
    if (!edge || edge.id.startsWith('argument:')) return;
    onChange(
      edge.id.startsWith('base:')
        ? {
            ...claim,
            relations: claim.relations.map((item) =>
              `base:${item.id}` === edge.id ? { ...item, ...patch, origin: 'reader' } : item,
            ),
          }
        : {
            ...claim,
            connections: claim.connections?.map((item) =>
              item.id === edge.id ? { ...item, ...patch } : item,
            ),
          },
    );
  }
  const content = (
    <>
      {expanded && (
        <div className="relation-editor-title">
          <strong>{claim.title}</strong>
          <span>关系图</span>
        </div>
      )}
      <div className="relation-editor-toolbar" role="toolbar" aria-label="关系图工具">
        <button
          className="reader-icon-button"
          title="拖动画布"
          aria-label="拖动画布"
          aria-pressed={hand}
          onClick={() => {
            setHand(!hand);
            setPlacing(null);
            setConnecting(false);
            setFrom('');
            setMessage('');
          }}
        >
          <ReaderIcon name="hand" />
        </button>
        <button
          className="reader-icon-button"
          title="连线"
          aria-label="连线"
          aria-pressed={connecting}
          disabled={disabled}
          onClick={() => {
            setConnecting(!connecting);
            setPlacing(null);
            setHand(false);
            setFrom('');
            setMessage('');
          }}
        >
          <ReaderIcon name="connect" />
        </button>
        <details
          className="relation-tools-more"
          ref={more}
          onKeyDown={(event) => {
            if (event.key === 'Escape') {
              event.preventDefault();
              event.stopPropagation();
              event.currentTarget.open = false;
              event.currentTarget.querySelector('summary')?.focus();
            }
          }}
        >
          <summary className="reader-icon-button" title="更多图谱工具" aria-label="更多图谱工具">
            <ReaderIcon name="more" />
          </summary>
          <div className="relation-tools-menu">
            <button
              disabled={disabled || !sources.length}
              onClick={() => {
                placeSources(sources);
                if (more.current) more.current.open = false;
              }}
            >
              <ReaderIcon name="plus" />
              添加当前原文
            </button>
            <button
              disabled={disabled || !canUndo}
              onClick={() => {
                onUndo();
                setMessage('');
              }}
            >
              <ReaderIcon name="undo" />
              撤销
            </button>
            <button
              disabled={disabled || !canRedo}
              onClick={() => {
                onRedo();
                setMessage('');
              }}
            >
              <ReaderIcon name="redo" />
              重做
            </button>
            <button
              onClick={() => {
                fit();
                if (more.current) more.current.open = false;
              }}
            >
              <ReaderIcon name="fit" />
              适合画布
            </button>
            {graph.totalHidden > 0 && (
              <button
                disabled={disabled}
                onClick={() => {
                  onChange({ ...claim, collapsedNodes: undefined });
                  if (more.current) more.current.open = false;
                  setMessage('已展开所有折叠子树。');
                }}
              >
                展开全部（+{graph.totalHidden}）
              </button>
            )}
            <p>
              Ctrl / ⌘ + 滚轮缩放
              <br />
              拖动空白处平移；拖动节点标题调整位置
            </p>
          </div>
        </details>
        <span className="relation-toolbar-divider" />
        <button
          className="reader-icon-button"
          title="缩小画布"
          aria-label="缩小画布"
          disabled={zoom <= 0.15}
          onClick={() => changeZoom(zoom / 1.25)}
        >
          <ReaderIcon name="minus" />
        </button>
        <select
          aria-label="关系图缩放"
          title="缩放比例"
          value={view.autoFit ? 'fit' : String(Math.round(zoom * 100))}
          onChange={(event) =>
            event.target.value === 'fit' ? fit() : changeZoom(Number(event.target.value) / 100)
          }
        >
          <option value="fit">
            {view.autoFit ? `适合 · ${Math.round(zoom * 100)}%` : '适合画布'}
          </option>
          {![50, 75, 100, 150, 200, 300].includes(Math.round(zoom * 100)) && !view.autoFit && (
            <option value={Math.round(zoom * 100)}>{Math.round(zoom * 100)}%</option>
          )}
          {[50, 75, 100, 150, 200, 300].map((value) => (
            <option value={value} key={value}>
              {value}%
            </option>
          ))}
        </select>
        <button
          className="reader-icon-button"
          title="放大画布"
          aria-label="放大画布"
          disabled={zoom >= 3}
          onClick={() => changeZoom(zoom * 1.25)}
        >
          <ReaderIcon name="plus" />
        </button>
        <button
          className="reader-icon-button"
          title={inspectorOpen ? '收起节点详情' : '节点详情'}
          aria-label="节点详情"
          aria-expanded={inspectorOpen}
          onClick={() => setInspectorOpen(!inspectorOpen)}
        >
          <ReaderIcon name="notes" />
        </button>
        <button
          className="reader-icon-button"
          title={expanded ? '收起画布' : '展开画布'}
          aria-label={expanded ? '收起画布' : '展开画布'}
          onClick={() => {
            setInspectorOpen(false);
            setExpanded(!expanded);
          }}
        >
          <ReaderIcon name={expanded ? 'collapse' : 'expand'} />
        </button>
      </div>
      <PendingReadingSource
        sources={sources}
        disabled={disabled}
        placing={!!placing}
        onPlace={togglePlacement}
        onDragPoint={(point) => {
          const target = point && document.elementFromPoint(point.x, point.y);
          setDropTarget(
            target && view.element?.contains(target) ? targetNode(target) || 'canvas' : '',
          );
        }}
        onDrop={(point, items) => {
          const target = document.elementFromPoint(point.x, point.y);
          if (target && view.element?.contains(target))
            placeSources(items, targetNode(target), placementPoint(point.x, point.y));
        }}
      />
      {placing && (
        <p className="relation-placement-hint" role="status">
          点击空白处新增节点，或点击节点关联原文
          <button
            className="reader-icon-button"
            aria-label="取消放置原文"
            title="取消放置"
            onClick={() => setPlacing(null)}
          >
            <ReaderIcon name="close" />
          </button>
        </p>
      )}
      {connecting && (
        <div className="relation-connect-options">
          <select
            aria-label="新连线类型"
            value={kind}
            disabled={disabled}
            onChange={(event) => setKind(event.target.value as RelationKind)}
          >
            {Object.entries(RELATIONS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <span>{from ? '选择终点' : '先选择起点，再选择终点'}</span>
          <button
            className="reader-icon-button"
            aria-label="取消连线"
            title="取消连线"
            onClick={() => {
              setConnecting(false);
              setFrom('');
              setMessage('');
            }}
          >
            <ReaderIcon name="close" />
          </button>
        </div>
      )}
      {!!argumentNodes.length && (
        <nav className="relation-argument-nav" aria-label="与框架同步的论证节点">
          {argumentNodes.map((item) => (
            <button
              key={item.id}
              className={`argument-chip ${item.category}`}
              aria-label={`查看论证节点：${item.title}`}
              aria-pressed={!selectedEdge && selected === item.id}
              onClick={() => {
                const expandedClaim = expandNodesForTarget(claim, guide, item.id);
                if (expandedClaim !== claim) {
                  onChange(expandedClaim);
                }
                choose(item.id);
                view.center({ x: item.x + 105, y: item.y + 120 });
              }}
            >
              {item.category === 'comparison' ? '比较 · ' : ''}
              {item.title}
            </button>
          ))}
        </nav>
      )}
      {graph.totalHidden > 0 && (
        <div className="relation-collapsed-banner" role="status">
          <span>已折叠 {graph.totalHidden} 个子节点（布局已持久保存）</span>
          <button
            type="button"
            className="text-button"
            disabled={disabled}
            onClick={() => onChange({ ...claim, collapsedNodes: undefined })}
          >
            展开全部
          </button>
        </div>
      )}
      {message && (
        <p className="relation-editor-hint" role="status">
          {message}
        </p>
      )}
      <div className={`relation-editor-workspace ${inspectorOpen ? 'has-inspector' : ''}`}>
        <div
          className={`relation-editor-viewport ${hand ? 'hand-mode' : ''} ${panning ? 'is-panning' : ''} ${dropTarget === 'canvas' ? 'drop-ready' : ''} ${placing ? 'is-placing' : ''}`}
          ref={view.setElement}
          tabIndex={0}
          aria-label="关系图画布"
          aria-description="拖动空白处平移，Ctrl 或 Command 加滚轮缩放；加减键缩放，0 适合画布，1 原始大小。"
          onPointerDownCapture={(event) => {
            if (event.button !== 0 || connecting || placing) return;
            const target = event.target as Element;
            if (
              !hand &&
              target.closest('.relation-editor-node,.relation-edge-hit,.relation-edge-label')
            )
              return;
            event.preventDefault();
            event.stopPropagation();
            event.currentTarget.focus();
            event.currentTarget.setPointerCapture(event.pointerId);
            pan.current = {
              x: event.clientX,
              y: event.clientY,
              left: event.currentTarget.scrollLeft,
              top: event.currentTarget.scrollTop,
            };
            didPan.current = false;
            setPanning(true);
          }}
          onPointerMove={(event) => {
            if (!pan.current) return;
            const dx = event.clientX - pan.current.x,
              dy = event.clientY - pan.current.y;
            if (Math.abs(dx) + Math.abs(dy) > 4) didPan.current = true;
            event.currentTarget.scrollLeft = pan.current.left - dx;
            event.currentTarget.scrollTop = pan.current.top - dy;
          }}
          onPointerUp={(event) => {
            if (!pan.current) return;
            pan.current = null;
            setPanning(false);
            event.currentTarget.releasePointerCapture(event.pointerId);
          }}
          onPointerCancel={() => {
            pan.current = null;
            setPanning(false);
            didPan.current = false;
          }}
          onClickCapture={(event) => {
            if (placing) {
              event.preventDefault();
              event.stopPropagation();
              placeSources(
                placing,
                targetNode(event.target),
                event.detail === 0
                  ? placementPoint()
                  : placementPoint(event.clientX, event.clientY),
              );
              return;
            }
            if (didPan.current || hand) {
              event.stopPropagation();
              event.preventDefault();
              didPan.current = false;
            }
          }}
          onKeyDown={(event) => {
            if (placing && event.key === 'Escape') {
              event.preventDefault();
              event.stopPropagation();
              setPlacing(null);
              return;
            }
            if (placing && event.target === event.currentTarget && event.key === 'Enter') {
              event.preventDefault();
              placeSources(placing);
              return;
            }
            if (event.key === 'Escape' && connecting) {
              event.preventDefault();
              event.stopPropagation();
              setConnecting(false);
              setFrom('');
              setMessage('');
            }
            if (event.target !== event.currentTarget) return;
            if (['+', '=', '-', '0', '1'].includes(event.key)) {
              event.preventDefault();
              if (event.key === '0') fit();
              else changeZoom(event.key === '1' ? 1 : zoom * (event.key === '-' ? 0.8 : 1.25));
            }
          }}
        >
          <div style={{ width: width * zoom, height: height * zoom, margin: '0 auto' }}>
            <div
              className="relation-editor-surface"
              style={{ width, height, transform: `scale(${zoom})` }}
            >
              <svg
                className="relation-editor-edges"
                width={width}
                height={height}
                aria-label="可编辑的关系连线"
              >
                <defs>
                  <marker
                    id={marker}
                    markerWidth="8"
                    markerHeight="8"
                    refX="7"
                    refY="4"
                    orient="auto"
                  >
                    <path d="M0 0 L8 4 L0 8 Z" fill="var(--accent, #5c876f)" />
                  </marker>
                </defs>
                {edges.map((item) => {
                  const start = nodes.find((candidate) => candidate.id === item.from),
                    end = nodes.find((candidate) => candidate.id === item.to);
                  if (!start || !end) return null;
                  const dx = end.x - start.x,
                    dy = end.y - start.y;
                  const ratio = Math.max(Math.abs(dx) / 105, Math.abs(dy) / 120) || 1;
                  const x1 = start.x + 105 + dx / ratio,
                    y1 = start.y + 120 + dy / ratio;
                  const x2 = end.x + 105 - dx / ratio,
                    y2 = end.y + 120 - dy / ratio;
                  const midY = (y1 + y2) / 2;
                  const path = `M${x1},${y1} L${x2},${y2}`;
                  return (
                    <g key={item.id}>
                      <path
                        d={path}
                        fill="none"
                        stroke={
                          selectedEdge === item.id
                            ? 'var(--status-warn-ink, #b87b35)'
                            : 'var(--accent-border, #789987)'
                        }
                        strokeWidth={selectedEdge === item.id ? 3 : 2}
                        markerEnd={`url(#${marker})`}
                      />
                      <path
                        d={path}
                        fill="none"
                        stroke="transparent"
                        strokeWidth="16"
                        className="relation-edge-hit"
                        role="button"
                        tabIndex={0}
                        aria-label={`编辑连线：${start.title} ${RELATIONS[item.kind]} ${end.title}`}
                        onClick={() => openEdge(item.id)}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault();
                            openEdge(item.id);
                          }
                        }}
                      />
                      <g className="relation-edge-label" onClick={() => openEdge(item.id)}>
                        <rect
                          x={(x1 + x2) / 2 - 38}
                          y={midY - 11}
                          width="76"
                          height="22"
                          rx="4"
                          fill="var(--surface-subtle, #f6faf5)"
                          stroke="var(--line-strong, #d3dfd3)"
                        />
                        <text
                          x={(x1 + x2) / 2}
                          y={midY + 4}
                          textAnchor="middle"
                          fontSize="12"
                          fill="var(--accent-ink, #496d57)"
                        >
                          {RELATIONS[item.kind]}
                        </text>
                      </g>
                    </g>
                  );
                })}
              </svg>
              {nodes.map((item) => (
                <article
                  key={item.id}
                  data-graph-node={item.id}
                  className={`relation-editor-node ${graph.collapsibleIds.has(item.id) ? 'is-collapsible' : ''} ${dropTarget === item.id ? 'drop-target' : ''} category-${item.category} ${item.id === selected ? 'selected' : ''} ${item.id === from ? 'connecting' : ''}`}
                  style={{ left: item.x, top: item.y }}
                >
                  <button
                    className="relation-node-handle"
                    disabled={disabled && connecting}
                    aria-label={`节点：${item.title}`}
                    aria-pressed={selected === item.id}
                    onClick={() => choose(item.id)}
                    onPointerDown={(event) => {
                      if (disabled || connecting || placing || event.button !== 0) return;
                      event.currentTarget.setPointerCapture(event.pointerId);
                      drag.current = {
                        id: item.id,
                        startX: event.clientX,
                        startY: event.clientY,
                        x: item.x,
                        y: item.y,
                        moved: false,
                      };
                      didDrag.current = false;
                    }}
                    onPointerMove={(event) => {
                      const start = drag.current;
                      if (!start || start.id !== item.id) return;
                      const dx = (event.clientX - start.startX) / zoom,
                        dy = (event.clientY - start.startY) / zoom;
                      if (Math.abs(dx) + Math.abs(dy) > 4) start.moved = true;
                      if (start.moved)
                        setMoving({
                          id: item.id,
                          x: Math.max(0, Math.min(4000, start.x + dx)),
                          y: Math.max(0, Math.min(4000, start.y + dy)),
                        });
                    }}
                    onPointerUp={(event) => {
                      const start = drag.current;
                      if (!start) return;
                      if (start.moved) {
                        const point = {
                          x: Math.max(
                            0,
                            Math.min(4000, start.x + (event.clientX - start.startX) / zoom),
                          ),
                          y: Math.max(
                            0,
                            Math.min(4000, start.y + (event.clientY - start.startY) / zoom),
                          ),
                        };
                        onChange({
                          ...claim,
                          graphPositions: { ...claim.graphPositions, [item.id]: point },
                        });
                        didDrag.current = true;
                      }
                      drag.current = null;
                      setMoving(null);
                      event.currentTarget.releasePointerCapture(event.pointerId);
                    }}
                    onPointerCancel={() => {
                      drag.current = null;
                      setMoving(null);
                    }}
                    onKeyDown={(event) => {
                      if (
                        disabled ||
                        !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)
                      )
                        return;
                      event.preventDefault();
                      onChange({
                        ...claim,
                        graphPositions: {
                          ...claim.graphPositions,
                          [item.id]: {
                            x: Math.max(
                              0,
                              Math.min(
                                4000,
                                item.x +
                                  (event.key === 'ArrowRight'
                                    ? 10
                                    : event.key === 'ArrowLeft'
                                      ? -10
                                      : 0),
                              ),
                            ),
                            y: Math.max(
                              0,
                              Math.min(
                                4000,
                                item.y +
                                  (event.key === 'ArrowDown'
                                    ? 10
                                    : event.key === 'ArrowUp'
                                      ? -10
                                      : 0),
                              ),
                            ),
                          },
                        },
                      });
                    }}
                  >
                    <small>
                      {item.category === 'claim'
                        ? '论点'
                        : item.category === 'note'
                          ? '论证'
                          : item.category === 'comparison'
                            ? '比较'
                            : '原文'}{' '}
                      · {item.source ? `p. ${item.source.page}` : '未关联原文'}
                    </small>
                    <strong>{item.title}</strong>
                  </button>
                  {graph.collapsibleIds.has(item.id) && (
                    <button
                      type="button"
                      className={`relation-node-collapse ${collapsedSet.has(item.id) ? 'is-collapsed' : ''}`}
                      disabled={disabled}
                      aria-expanded={!collapsedSet.has(item.id)}
                      aria-label={
                        collapsedSet.has(item.id)
                          ? `展开「${item.title}」的 ${graph.hiddenByNode.get(item.id) || 0} 个折叠节点`
                          : `折叠「${item.title}」的关联分支`
                      }
                      title={collapsedSet.has(item.id) ? '展开折叠分支' : '折叠此分支细节'}
                      onClick={(event) => {
                        event.stopPropagation();
                        onChange(toggleCollapsedNode(claim, item.id));
                      }}
                    >
                      {collapsedSet.has(item.id)
                        ? `▸ +${graph.hiddenByNode.get(item.id) || 0}`
                        : '▾ 收起'}
                    </button>
                  )}
                  <div className="relation-node-original" onClick={() => choose(item.id)}>
                    {(item.category === 'note' || item.category === 'comparison') && (
                      <>
                        <small className="argument-node-attribution">
                          {item.attribution && FRAMEWORK_ATTRIBUTIONS[item.attribution]}
                        </small>
                        <p className="argument-node-text">{item.body}</p>
                      </>
                    )}
                    {item.source ? (
                      <ReadingSourcePreview
                        pdf={pdf}
                        source={item.source}
                        compact
                        onOpen={onOpenSource}
                      />
                    ) : (
                      <p className="reading-source-missing">尚未关联原文</p>
                    )}
                  </div>
                </article>
              ))}
            </div>
          </div>
        </div>
        {inspectorOpen && (
          <div className="relation-editor-inspector">
            <button
              className="reader-icon-button relation-inspector-close"
              aria-label="收起节点详情"
              title="收起节点详情"
              onClick={() => setInspectorOpen(false)}
            >
              <ReaderIcon name="close" />
            </button>
            {argumentNote || comparison ? (
              <ArgumentGraphInspector
                guide={guide}
                note={argumentNote}
                comparison={comparison}
                disabled={disabled}
                onChange={onGuideChange}
                onOpenFramework={() => {
                  setExpanded(false);
                  onOpenFramework();
                }}
                sourceLinks={(key, fallback, label) =>
                  sourceLinks(key, fallback, label, (source) => {
                    onOpenSource(source);
                    setExpanded(false);
                  })
                }
              />
            ) : edge ? (
              <>
                <div className="reading-section-heading">
                  <h4>编辑关系</h4>
                  <button
                    disabled={disabled}
                    onClick={() => {
                      onChange(deleteEdge(claim, edge.id));
                      setSelectedEdge('');
                    }}
                  >
                    移除连线
                  </button>
                </div>
                <label>
                  关系类型
                  <select
                    aria-label="关系类型"
                    value={edge.kind}
                    disabled={disabled}
                    onChange={(event) => updateEdge({ kind: event.target.value as RelationKind })}
                  >
                    {Object.entries(RELATIONS).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  关系解释
                  <textarea
                    aria-label="关系解释"
                    value={edge.explanation}
                    disabled={disabled}
                    onChange={(event) => updateEdge({ explanation: event.target.value })}
                  />
                </label>
                {!edge.id.startsWith('base:') && (
                  <button
                    className="reading-link"
                    disabled={disabled || !sources.length}
                    onClick={() =>
                      onChange({
                        ...claim,
                        connections: claim.connections?.map((item) =>
                          item.id === edge.id
                            ? {
                                ...item,
                                sources: [...(item.sources || []), ...structuredClone(sources)],
                              }
                            : item,
                        ),
                      })
                    }
                  >
                    关联当前原文到这条连线
                  </button>
                )}
                {(edge.sources || []).map((source, index) => (
                  <ReadingSourcePreview
                    key={index}
                    source={source}
                    pdf={pdf}
                    onOpen={onOpenSource}
                  />
                ))}
                {!edge.sources?.length && (
                  <p className="reading-source-missing">这条关系还没有关联原文。</p>
                )}
              </>
            ) : (
              <>
                <div className="reading-section-heading">
                  <h4>{node.title}</h4>
                  {relation && (
                    <button
                      disabled={disabled}
                      onClick={() => {
                        onChange(deleteNode(claim, node.id));
                        setSelected('claim');
                      }}
                    >
                      移除节点
                    </button>
                  )}
                </div>
                {relation && (
                  <>
                    <label>
                      节点名称
                      <input
                        aria-label="节点名称"
                        value={relation.title}
                        disabled={disabled}
                        onChange={(event) =>
                          onChange({
                            ...claim,
                            relations: claim.relations.map((item) =>
                              item.id === relation.id
                                ? { ...item, title: event.target.value, origin: 'reader' }
                                : item,
                            ),
                          })
                        }
                      />
                    </label>
                    <p>{relation.explanation}</p>
                  </>
                )}
                {node.sources.map((source, index) => (
                  <ReadingSourcePreview
                    key={index}
                    source={source}
                    pdf={pdf}
                    onOpen={(source) => {
                      onOpenSource(source);
                      if (expanded) setExpanded(false);
                    }}
                  />
                ))}
                {!node.sources.length && (
                  <p className="reading-source-missing">这个节点还没有关联原文。</p>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </>
  );
  return expanded ? (
    <dialog
      className="relation-editor-dialog"
      data-view-surface="canvas"
      data-card-surface="panel"
      aria-label={`${claim.title} · 关系图编辑器`}
      ref={dialog}
      onCancel={(event) => {
        if (placing) {
          event.preventDefault();
          setPlacing(null);
          return;
        }
        if (connecting) {
          event.preventDefault();
          setConnecting(false);
          setFrom('');
          setMessage('');
        } else setExpanded(false);
      }}
    >
      {content}
    </dialog>
  ) : (
    <section className="relation-editor" data-view-surface="canvas" aria-label="可编辑关系图">
      {content}
    </section>
  );
}
