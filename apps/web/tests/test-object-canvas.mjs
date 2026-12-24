import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';
import * as guideModule from '../src/guide/reading-guide.ts';
import * as exampleModule from '../src/guide/reading-guide-example.ts';
import * as graphModule from '../src/guide/reading-graph.ts';
import {
  addCanvasNode,
  autoLayoutCanvas,
  canvasToMarkdownOutline,
  connectCanvasNodes,
  createCanvasGroupNode,
  createCanvasNoteNode,
  defaultNodeDimensions,
  deleteCanvasEdge,
  deleteCanvasNode,
  emptyObjectCanvas,
  nextCanvasEdgeKind,
  nodeBox,
  nodeFromAnnotation,
  nodeFromMaterial,
  parseQuickNoteInput,
  toObsidianCanvasJson,
  updateCanvasEdge,
  updateCanvasNode,
} from '../src/guide/object-canvas.ts';
import {
  boxPortPoint,
  clampCanvasZoom,
  cubicBezierEdgePath,
  fitCanvasBounds,
  screenToWorld,
  worldToScreen,
  zoomAtScreenPoint,
} from '../src/ui/canvas-geometry.ts';
import {
  emptyGuide,
  readGuide,
  syncDraftSourcesWithAnnotations,
} from '../src/guide/reading-guide.ts';

// 1. Camera math: screen <-> world round-trip including negative coordinates & zoomAtScreenPoint
{
  assert.equal(clampCanvasZoom(0.01), 0.15);
  assert.equal(clampCanvasZoom(99), 3);
  assert.equal(clampCanvasZoom(Number.NaN), 1);

  const vp = { panX: -340.5, panY: 215.25, zoom: 1.4 };
  const negWorld = { x: -1250.75, y: -840.5 };
  const screen = worldToScreen(negWorld, vp);
  const roundTrip = screenToWorld(screen, vp);
  assert.ok(Math.abs(roundTrip.x - negWorld.x) < 1e-6);
  assert.ok(Math.abs(roundTrip.y - negWorld.y) < 1e-6);

  const cursor = { x: 420, y: 310 };
  const beforeWorld = screenToWorld(cursor, vp);
  const zoomedVp = zoomAtScreenPoint(vp, 2.2, cursor);
  const afterWorld = screenToWorld(cursor, zoomedVp);
  assert.equal(zoomedVp.zoom, 2.2);
  assert.ok(Math.abs(afterWorld.x - beforeWorld.x) < 1e-3, 'Point under cursor stays pinned');
  assert.ok(Math.abs(afterWorld.y - beforeWorld.y) < 1e-3, 'Point under cursor stays pinned');
}

// 2. fitCanvasBounds: empty canvas and negative-quadrant nodes
{
  const emptyFit = fitCanvasBounds([], 1000, 700);
  assert.equal(emptyFit.zoom, 1);
  assert.ok(Number.isFinite(emptyFit.panX) && Number.isFinite(emptyFit.panY));

  const negNodes = [
    createCanvasNoteNode({ position: { x: -1200, y: -900 }, title: 'Top-left negative' }),
    createCanvasNoteNode({ position: { x: -600, y: -400 }, title: 'Bottom-right negative' }),
  ];
  const fit = fitCanvasBounds(negNodes.map(nodeBox), 960, 640);
  assert.ok(fit.zoom >= 0.15 && fit.zoom <= 3);
  const topLeftScreen = worldToScreen({ x: -1200, y: -900 }, fit);
  assert.ok(topLeftScreen.x >= 40 && topLeftScreen.y >= 40, 'Negative nodes brought into viewport');
}

// 3. Builders: nodeFromMaterial (safe imageSrc filtering) & nodeFromAnnotation
{
  const figMaterial = {
    id: 'mat-fig-2',
    kind: 'figure',
    label: '图 2',
    title: 'Multi-scale velocity estimation',
    locationLabel: 'p.4',
    page: 4,
    imageSrc: '/api/papers/demo/pdf-crop?page=4&x0=20&y0=100&x1=400&y1=500&scale=1.4',
    excerpt: 'Figure 2: Multi-scale velocity estimation',
    source: {
      page: 4,
      quote: 'Figure 2: Multi-scale velocity estimation',
      position: { pageIndex: 3, rects: [[20, 100, 400, 500]] },
      kind: 'figure',
      origin: 'selection',
    },
  };
  const matNode = nodeFromMaterial(figMaterial, { x: -450, y: -220 });
  assert.equal(matNode.kind, 'material');
  assert.equal(matNode.materialId, 'mat-fig-2');
  assert.equal(matNode.materialKind, 'figure');
  assert.equal(matNode.x, -450);
  assert.equal(matNode.y, -220);
  assert.match(matNode.title, /图 2.*Multi-scale velocity estimation/);
  assert.equal(matNode.imageSrc, figMaterial.imageSrc);
  assert.deepEqual(matNode.source, figMaterial.source);

  // External HTTP imageSrc on unarchived web material is stripped so backend validation never 422s
  const extNode = nodeFromMaterial(
    { ...figMaterial, imageSrc: 'https://cdn.example.com/fig.png' },
    { x: 0, y: 0 },
  );
  assert.equal(extNode.imageSrc, undefined);

  const eqMaterial = {
    id: 'mat-eq-1',
    kind: 'equation',
    label: '式 (3)',
    title: 'u_t + v \\cdot \\nabla u = S',
    locationLabel: 'p.3',
    page: 3,
    tex: '\\partial_t u + v \\cdot \\nabla u = S',
    excerpt: 'Eq 3',
    source: { page: 3, kind: 'equation', origin: 'selection' },
  };
  const eqNode = nodeFromMaterial(eqMaterial, { x: 100, y: 120 });
  assert.equal(eqNode.tex, '\\partial_t u + v \\cdot \\nabla u = S');
  assert.equal(eqNode.materialKind, 'equation');

  const annNode = nodeFromAnnotation(
    {
      id: 'ann-1',
      type: 'highlight',
      color: '#ffd400',
      text: 'Conservation fails near convective cores',
      comment: '失效边界\n强对流新生区需要源汇项补偿',
      sortIndex: '00002|000100',
      position: { pageIndex: 2, rects: [[40, 200, 300, 218]] },
    },
    { x: -120, y: 80 },
  );
  assert.equal(annNode.kind, 'note');
  assert.equal(annNode.title, '失效边界');
  assert.match(annNode.markdown, /> Conservation fails near convective cores/);
  assert.equal(annNode.source?.annotationId, 'ann-1');
  assert.equal(annNode.source?.page, 3);
}

// 4. Node & Edge operations: cascade delete, self-loop & duplicate prevention, edge cycling
{
  let canvas = emptyObjectCanvas();
  const n1 = createCanvasNoteNode({ position: { x: -300, y: -100 }, title: 'Hypothesis' });
  const n2 = createCanvasNoteNode({ position: { x: 140, y: -100 }, title: 'Ablation result' });
  const g1 = createCanvasGroupNode({ position: { x: -360, y: -180 }, title: 'Core Argument' });

  canvas = addCanvasNode(canvas, g1);
  canvas = addCanvasNode(canvas, n1);
  canvas = addCanvasNode(canvas, n2);
  assert.equal(canvas.nodes.length, 3);

  // Self-loop ignored
  const afterSelfLoop = connectCanvasNodes(canvas, { fromNode: n1.id, toNode: n1.id });
  assert.equal(afterSelfLoop.edges.length, 0);

  // Valid directed connection
  canvas = connectCanvasNodes(canvas, {
    id: 'e-1',
    fromNode: n1.id,
    toNode: n2.id,
    kind: 'supports',
    label: 'Table 2',
  });
  assert.equal(canvas.edges.length, 1);
  assert.equal(canvas.edges[0].fromSide, 'right');
  assert.equal(canvas.edges[0].toSide, 'left');

  // Duplicate identical directed edge ignored
  const afterDup = connectCanvasNodes(canvas, {
    fromNode: n1.id,
    toNode: n2.id,
    kind: 'supports',
  });
  assert.equal(afterDup.edges.length, 1);

  // Update edge kind & label
  const nextKind = nextCanvasEdgeKind(canvas.edges[0].kind);
  assert.equal(nextKind, 'illustrates');
  canvas = updateCanvasEdge(canvas, 'e-1', { kind: nextKind, label: 'Mechanism' });
  assert.equal(canvas.edges[0].kind, 'illustrates');
  assert.equal(canvas.edges[0].label, 'Mechanism');

  // Update node clamps extreme coordinates
  canvas = updateCanvasNode(canvas, n2.id, { x: 999999, y: -999999 });
  const clampedN2 = canvas.nodes.find((n) => n.id === n2.id);
  assert.equal(clampedN2?.x, 50000);
  assert.equal(clampedN2?.y, -50000);

  // Deleting node cascades connected edges
  const afterDeleteNode = deleteCanvasNode(canvas, n1.id);
  assert.equal(afterDeleteNode.nodes.length, 2);
  assert.equal(afterDeleteNode.edges.length, 0);

  // Deleting edge directly
  const afterDeleteEdge = deleteCanvasEdge(canvas, 'e-1');
  assert.equal(afterDeleteEdge.edges.length, 0);
}

// 5. autoLayoutCanvas: arranges materials & notes into non-overlapping columns
{
  let canvas = emptyObjectCanvas();
  for (let i = 0; i < 4; i += 1) {
    canvas = addCanvasNode(canvas, {
      id: `mat-${i}`,
      kind: 'material',
      x: -50,
      y: -50,
      width: 300,
      height: 220,
      title: `图 ${i + 1}`,
      markdown: '',
      materialKind: 'figure',
      source: { page: 4 - i },
    });
  }
  for (let i = 0; i < 8; i += 1) {
    canvas = addCanvasNode(canvas, {
      id: `note-${i}`,
      kind: 'note',
      x: -50,
      y: -50,
      width: 272,
      height: 168,
      title: `笔记 ${i + 1}`,
      markdown: 'Observation details',
      source: { page: (i % 4) + 1 },
    });
  }
  canvas = connectCanvasNodes(canvas, { fromNode: 'mat-3', toNode: 'note-0' });

  const laidOut = autoLayoutCanvas(canvas);
  assert.equal(laidOut.nodes.length, 12);

  // Materials sorted by page ascending (mat-3 has page 1 -> top of material column)
  const laidMat3 = laidOut.nodes.find((n) => n.id === 'mat-3');
  const laidMat0 = laidOut.nodes.find((n) => n.id === 'mat-0');
  assert.ok(laidMat3 && laidMat0 && laidMat3.y < laidMat0.y);

  // Pairwise AABB non-overlap check across all 12 nodes
  for (let i = 0; i < laidOut.nodes.length; i += 1) {
    for (let j = i + 1; j < laidOut.nodes.length; j += 1) {
      const a = laidOut.nodes[i];
      const b = laidOut.nodes[j];
      const da = defaultNodeDimensions(a);
      const db = defaultNodeDimensions(b);
      const separated =
        a.x + da.width <= b.x ||
        b.x + db.width <= a.x ||
        a.y + da.height <= b.y ||
        b.y + db.height <= a.y;
      assert.ok(separated, `Nodes ${a.id} and ${b.id} must not overlap`);
    }
  }
}

// 6. toObsidianCanvasJson, Bezier geometry, quick-note parser & readGuide round-trip
{
  const parsed = parseQuickNoteInput('# 守恒律失效条件\n当分辨率低于 4km 时误差显著增大。');
  assert.equal(parsed.title, '守恒律失效条件');
  assert.equal(parsed.markdown, '当分辨率低于 4km 时误差显著增大。');

  let canvas = emptyObjectCanvas();
  const m = {
    id: 'm1',
    kind: 'material',
    x: -400,
    y: -200,
    width: 300,
    height: 220,
    title: '式 (1)：连续性方程',
    markdown: '',
    color: 'violet',
    materialKind: 'equation',
    tex: '\\nabla \\cdot u = 0',
    source: {
      page: 2,
      quote: 'continuity',
      position: { pageIndex: 1, rects: [[10, 20, 100, 40]] },
    },
  };
  const n = {
    id: 'n1',
    kind: 'note',
    x: 40,
    y: -180,
    width: 260,
    height: 160,
    title: '不可压缩假设',
    markdown: '仅适用于浅对流层。',
    color: 'amber',
    source: {
      page: 2,
      quote: 'shallow layer',
      annotationId: 'hl-shallow',
      origin: 'annotation',
      position: { pageIndex: 1, rects: [[12, 50, 120, 68]] },
    },
  };
  canvas = addCanvasNode(canvas, m);
  canvas = addCanvasNode(canvas, n);
  canvas = connectCanvasNodes(canvas, {
    id: 'edge-1',
    fromNode: 'm1',
    toNode: 'n1',
    kind: 'limits',
    label: '适用范围',
  });

  const pStart = boxPortPoint(nodeBox(m), 'right');
  const pEnd = boxPortPoint(nodeBox(n), 'left');
  const bezier = cubicBezierEdgePath(pStart, 'right', pEnd, 'left');
  assert.match(bezier.path, /^M -100 -90 C /);
  assert.ok(Number.isFinite(bezier.midX) && Number.isFinite(bezier.midY));

  const obsidianRaw = toObsidianCanvasJson(canvas);
  const obsidian = JSON.parse(obsidianRaw);
  assert.equal(obsidian.nodes.length, 2);
  assert.equal(obsidian.nodes[0].x, -400);
  assert.equal(obsidian.edges.length, 1);
  assert.equal(obsidian.edges[0].fromNode, 'm1');
  assert.equal(obsidian.edges[0].toEnd, 'arrow');
  assert.match(obsidian.edges[0].label, /限定 · 适用范围/);

  const md = canvasToMarkdownOutline('Test Paper', canvas);
  assert.match(md, /式 \(1\)：连续性方程/);
  assert.match(md, /不可压缩假设/);

  // ReadingGuide readGuide validation & draft annotation sync
  const sha = 'f'.repeat(64);
  const guide = { ...emptyGuide(sha), objectCanvas: canvas };
  const validated = readGuide(JSON.stringify(guide), sha, 5);
  assert.deepEqual(validated.objectCanvas, canvas);

  const synced = syncDraftSourcesWithAnnotations(validated, [
    {
      id: 'hl-shallow',
      type: 'highlight',
      color: '#ffd400',
      text: 'updated shallow layer quote',
      comment: '',
      sortIndex: '00001|000050',
      position: { pageIndex: 2, rects: [[15, 60, 130, 78]] },
    },
  ]);
  assert.equal(synced.objectCanvas?.nodes[1].source?.page, 3);
  assert.equal(synced.objectCanvas?.nodes[1].source?.quote, 'updated shallow layer quote');

  // Corrupt external imageSrc rejected by readGuide
  const corrupt = structuredClone(guide);
  corrupt.objectCanvas.nodes[0].imageSrc = 'https://evil.example/track.png';
  assert.throws(() => readGuide(JSON.stringify(corrupt), sha, 5));
}

// 7. ReadingGuide integration: ObjectStream default, InfiniteCanvas toggle & 'xuntu:reading-guide-updated' mid-stroke drag guard
{
  const componentCode = ts.transpileModule(
    readFileSync(new URL('../src/guide/ReadingGuide.tsx', import.meta.url), 'utf8'),
    {
      compilerOptions: {
        target: ts.ScriptTarget.ES2022,
        module: ts.ModuleKind.CommonJS,
        jsx: ts.JsxEmit.ReactJSX,
      },
    },
  ).outputText;

  const sha = 'd'.repeat(64);
  let remoteDoc = {
    exists: true,
    version: 1,
    updated_at: 1700000100,
    guide: {
      ...emptyGuide(sha),
      objectCanvas: {
        version: 1,
        nodes: [
          {
            id: 'agent-node-1',
            kind: 'note',
            x: -100,
            y: -80,
            title: 'Initial agent note',
            markdown: 'v1',
          },
        ],
        edges: [],
      },
    },
  };

  const listeners = new Map();
  const slots = [];
  let cursor = 0;
  let effects = [];
  const exports = {};
  const useEffect = (fn, deps) => {
    const idx = cursor++;
    if (slots[idx]?.deps.every((v, i) => Object.is(v, deps[i]))) return;
    effects.push(() => {
      slots[idx]?.cleanup?.();
      slots[idx] = { deps, cleanup: fn() };
    });
  };
  const jsx = (type, props) => ({ type, props });

  runInNewContext(componentCode, {
    exports,
    structuredClone,
    crypto,
    AbortController,
    CustomEvent: class CustomEvent {
      constructor(type, init) {
        this.type = type;
        this.detail = init?.detail;
      }
    },
    document: { addEventListener() {}, removeEventListener() {} },
    window: {
      addEventListener: (ev, cb) => {
        const list = listeners.get(ev) || [];
        list.push(cb);
        listeners.set(ev, list);
      },
      removeEventListener: (ev, cb) => {
        const list = listeners.get(ev) || [];
        listeners.set(
          ev,
          list.filter((fn) => fn !== cb),
        );
      },
      dispatchEvent: (ev) => {
        for (const fn of listeners.get(ev.type) || []) fn(ev);
      },
      fetch: async (url, init = {}) => {
        const method = init.method || 'GET';
        if (url === '/api/papers/canvas-paper/reading-guide' && method === 'GET') {
          return { ok: true, status: 200, json: async () => structuredClone(remoteDoc) };
        }
        if (url === '/api/papers/canvas-paper/reading-guide' && method === 'PUT') {
          const body = JSON.parse(init.body);
          remoteDoc = {
            exists: true,
            version: remoteDoc.version + 1,
            updated_at: 1700000200,
            guide: body.guide,
          };
          return { ok: true, status: 200, json: async () => structuredClone(remoteDoc) };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({ migrated: [], already_exists: [], skipped: [] }),
        };
      },
    },
    localStorage: {
      length: 0,
      key: () => null,
      getItem: () => null,
      setItem() {},
      removeItem() {},
    },
    require: (name) => {
      if (name === 'react')
        return {
          useState(init) {
            const idx = cursor++;
            if (!(idx in slots)) slots[idx] = typeof init === 'function' ? init() : init;
            return [
              slots[idx],
              (val) => (slots[idx] = typeof val === 'function' ? val(slots[idx]) : val),
            ];
          },
          useRef: (init) => (slots[cursor++] ??= { current: init }),
          useMemo: (fn) => fn(),
          useEffect,
          useLayoutEffect: useEffect,
        };
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
      if (name === './reading-guide') return guideModule;
      if (name === './reading-guide-example') return exampleModule;
      if (name === './reading-graph') return graphModule;
      if (name === './ReadingSourcePreview') return { ReadingSourcePreview: 'source-preview-stub' };
      if (name === './ArrangeMenu') return { ArrangeMenu: 'arrange-menu-stub' };
      if (name === './FrameworkReview') return { FrameworkReview: 'framework-stub' };
      if (name === './ReadingRelationGraph') return { ReadingRelationGraph: 'relation-graph-stub' };
      if (name === '../reader/ReaderIcon') return { ReaderIcon: 'icon-stub' };
      if (name === '../app/usage') return { track: () => {} };
      if (name === '../app/clipboard') return { copyTextToClipboard: async () => true };
      if (name === '../app/SendToCanvas') return { askSendToCanvas: () => {} };
      throw new Error(`Unexpected dependency ${name}`);
    },
  });

  const walk = (node, visibleOnly = false) => {
    if (node == null || typeof node !== 'object') return [];
    if (Array.isArray(node)) return node.flatMap((n) => walk(n, visibleOnly));
    if (visibleOnly && node.props?.hidden) return [];
    return [node, ...walk(node.props?.children, visibleOnly)];
  };

  const renderGuide = (extra = {}) => {
    cursor = 0;
    effects = [];
    const tree = exports.ReadingGuide({
      paperId: 'canvas-paper',
      sourceSha256: sha,
      title: 'Canvas Paper',
      pageCount: 6,
      page: 2,
      tab: 'framework',
      onTabChange() {},
      onClose() {},
      onOpenSource() {},
      onProtectionChange() {},
      pdf: null,
      outline: { type: 'outline-stub', props: {} },
      objectStreamComponent: 'object-stream-stub',
      infiniteCanvasComponent: 'infinite-canvas-stub',
      ...extra,
    });
    effects.forEach((fn) => fn());
    return { all: walk(tree, false), visible: walk(tree, true) };
  };

  renderGuide();
  await new Promise((r) => setTimeout(r, 20));
  let v = renderGuide();
  const streamStub = v.visible.find((n) => n.type === 'object-stream-stub');
  assert.ok(streamStub, 'ObjectStreamPanel is primary default synthesis view');
  assert.equal(streamStub.props.canvas?.nodes[0].title, 'Initial agent note');

  streamStub.props.onOpenInfiniteCanvas('agent-node-1');
  v = renderGuide();
  const canvasStub = v.visible.find((n) => n.type === 'infinite-canvas-stub');
  assert.ok(canvasStub, 'InfiniteObjectCanvas renders when switched');
  assert.equal(canvasStub.props.fullscreenOpen, true);

  // Mid-stroke drag blocks external 'xuntu:reading-guide-updated' overwrite until drag ends
  canvasStub.props.onInteractionActiveChange(true);
  remoteDoc = {
    ...remoteDoc,
    version: 2,
    guide: {
      ...remoteDoc.guide,
      objectCanvas: {
        version: 1,
        nodes: [
          {
            id: 'agent-node-1',
            kind: 'note',
            x: -100,
            y: -80,
            title: 'Updated by Xunzhi Agent',
            markdown: 'v2',
          },
        ],
        edges: [],
      },
    },
  };
  for (const fn of listeners.get('xuntu:reading-guide-updated') || []) {
    fn({ detail: { paperId: 'canvas-paper' } });
  }
  await new Promise((r) => setTimeout(r, 20));
  v = renderGuide();
  assert.equal(
    v.visible.find((n) => n.type === 'infinite-canvas-stub').props.canvas.nodes[0].title,
    'Initial agent note',
    'Mid-stroke drag defers external reload',
  );

  v.visible.find((n) => n.type === 'infinite-canvas-stub').props.onInteractionActiveChange(false);
  await new Promise((r) => setTimeout(r, 20));
  v = renderGuide();
  assert.equal(
    v.visible.find((n) => n.type === 'infinite-canvas-stub').props.canvas.nodes[0].title,
    'Updated by Xunzhi Agent',
    'Deferred reload applies once drag completes',
  );

  // From the board one step leads back to the notes, which stayed mounted with any draft in them.
  const hiddenNotes = v.all.find((n) => n.props?.id === 'reading-panel-notes');
  assert.equal(hiddenNotes.props.hidden, true);
  v.visible.find((n) => n.props?.className === 'reading-back-notes').props.onClick();
  v = renderGuide();
  assert.ok(v.visible.some((n) => n.type === 'object-stream-stub'));
  assert.ok(!v.visible.some((n) => n.type === 'infinite-canvas-stub'));
  assert.ok(!v.visible.some((n) => n.props?.className === 'reading-synthesis-bar'));

  // The menu in the notes says the board already holds something, and opens either view.
  const menu = v.visible.find((n) => n.type === 'object-stream-stub').props.arrangeMenu;
  assert.equal(menu.props.contents.board, 1);
  assert.equal(menu.props.contents.framework, false);
  menu.props.onSelect('classic');
  v = renderGuide();
  assert.ok(v.visible.some((n) => n.props?.className === 'reading-synthesis-tabs'));

  for (const slot of slots) slot?.cleanup?.();
  assert.equal((listeners.get('xuntu:reading-guide-updated') || []).length, 0);
}

// 8. Static UI Craft & Security invariants across new files
{
  const canvasTsx = readFileSync(
    new URL('../src/guide/InfiniteObjectCanvas.tsx', import.meta.url),
    'utf8',
  );
  const streamTsx = readFileSync(
    new URL('../src/guide/ObjectStreamPanel.tsx', import.meta.url),
    'utf8',
  );
  const canvasCss = readFileSync(
    new URL('../src/guide/object-canvas.css', import.meta.url),
    'utf8',
  );

  for (const [name, src] of [
    ['InfiniteObjectCanvas.tsx', canvasTsx],
    ['ObjectStreamPanel.tsx', streamTsx],
  ]) {
    assert.ok(
      !src.includes('dangerouslySetInnerHTML'),
      `${name} must not use dangerouslySetInnerHTML`,
    );
    assert.ok(!src.includes('@ts-ignore'), `${name} must not use @ts-ignore`);
  }
  assert.ok(canvasTsx.includes('<dialog'), 'InfiniteObjectCanvas uses native <dialog>');
  assert.ok(canvasTsx.includes('popover="auto"'), 'Export menu uses native popover="auto"');
  assert.ok(canvasTsx.includes('translate3d('), 'World layer uses GPU translate3d transform');
  assert.ok(canvasCss.includes('@starting-style'), 'Modal uses @starting-style transition');
  assert.ok(canvasCss.includes('allow-discrete'), 'Modal uses allow-discrete transition');
  assert.ok(canvasCss.includes('content-visibility: auto'), 'Stream cards use content-visibility');
}

console.log(
  'Object canvas: camera math, negative coordinates, CRUD, auto-layout, ReadingGuide sync, and Obsidian JSON Canvas 1.0 export passed.',
);
