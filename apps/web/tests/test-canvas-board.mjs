// The board every canvas shares (#52): dragging, resizing and connecting cards, hit testing,
// selection, keyboard delete and fit-all live in ui/, which knows boxes and ids, not cards.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { drawn, load, mount, plain } from './react-stand-in.mjs';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

// 1. The whiteboard takes these from ui/ instead of carrying its own.
{
  const board = read('../src/guide/InfiniteObjectCanvas.tsx');
  for (const [pattern, what] of [
    [/type DragState\b/, 'its own pointer state machine'],
    [/function findNodeAtWorldPoint\b/, 'its own hit test'],
    [/setPointerCapture|releasePointerCapture/, 'its own pointer capture'],
    [/<marker\b|cubicBezierEdgePath/, 'its own edge drawing'],
    [/event\.key === 'Delete'/, 'its own keyboard delete'],
    [/function handleFitAll\b/, 'its own fit-all'],
  ]) {
    assert.doesNotMatch(board, pattern, `InfiniteObjectCanvas.tsx still has ${what}`);
  }
  assert.match(board, /from '\.\.\/ui\/useCanvasBoard'/, 'the whiteboard uses ui/useCanvasBoard');
  assert.match(board, /from '\.\.\/ui\/CanvasEdgeLayer'/, 'the whiteboard uses ui/CanvasEdgeLayer');

  // What ui/ draws is styled in ui/, so another canvas needs no stylesheet from guide/.
  const uiCss = read('../src/ui/canvas.css');
  const guideCss = read('../src/guide/object-canvas.css');
  for (const cls of [
    'object-canvas-port',
    'object-canvas-resize-handle',
    'object-canvas-edge-hit',
    'object-canvas-edge-pill-wrap',
    'is-connecting',
  ]) {
    assert.ok(uiCss.includes(`.${cls}`), `ui/canvas.css styles .${cls}`);
    assert.ok(!guideCss.includes(`.${cls}`), `.${cls} is drawn by ui/ but styled in guide/`);
  }
}

const geometry = await import('../src/ui/canvas-geometry.ts');
const boardModule = await import('../src/ui/canvas-board.ts');
const {
  bestPortSides,
  boardBackground,
  canvasDragStep,
  canvasDragResult,
  edgeRoute,
  findCardAt,
  previewRoute,
  withTransientPatch,
} = boardModule;

// 2. Port sides: the side facing the other box, horizontal on a tie.
{
  const a = { x: 0, y: 0, width: 100, height: 100 };
  assert.deepEqual(bestPortSides(a, { x: 300, y: 50, width: 100, height: 100 }), {
    fromSide: 'right',
    toSide: 'left',
  });
  assert.deepEqual(bestPortSides(a, { x: -300, y: 0, width: 100, height: 100 }), {
    fromSide: 'left',
    toSide: 'right',
  });
  assert.deepEqual(bestPortSides(a, { x: 0, y: 400, width: 100, height: 100 }), {
    fromSide: 'bottom',
    toSide: 'top',
  });
  assert.deepEqual(bestPortSides(a, { x: 10, y: -400, width: 100, height: 100 }), {
    fromSide: 'top',
    toSide: 'bottom',
  });
  assert.deepEqual(bestPortSides(a, { x: 200, y: 200, width: 100, height: 100 }).fromSide, 'right');
}

// 3. Hit test: frames lose to the cards on them; the card being dragged from is skipped.
{
  const cards = [
    { id: 'frame', x: 0, y: 0, width: 500, height: 400, behind: true },
    { id: 'a', x: 20, y: 20, width: 100, height: 80 },
    { id: 'b', x: 300, y: 20, width: 100, height: 80 },
  ];
  assert.equal(findCardAt(cards, { x: 50, y: 50 })?.id, 'a');
  assert.equal(findCardAt(cards, { x: 50, y: 50 }, 'a')?.id, 'frame');
  assert.equal(findCardAt(cards, { x: 250, y: 300 })?.id, 'frame');
  assert.equal(findCardAt(cards, { x: 120, y: 100 })?.id, 'a', 'edges count as inside');
  assert.equal(findCardAt(cards, { x: 900, y: 900 }), null);
}

// 4. Edges: the stored sides win, missing ones come from the boxes; the label sits at the middle.
{
  const from = { x: 0, y: 0, width: 100, height: 100 };
  const to = { x: 300, y: 0, width: 100, height: 100 };
  const inferred = edgeRoute(from, to);
  assert.deepEqual(
    inferred,
    geometry.cubicBezierEdgePath(
      geometry.boxPortPoint(from, 'right'),
      'right',
      geometry.boxPortPoint(to, 'left'),
      'left',
    ),
  );
  const stored = edgeRoute(from, to, 'bottom', 'top');
  assert.match(stored.path, /^M 50 100 C /);
  assert.equal(stored.midY, 50);

  // While dragging a new edge: to the cursor, entering opposite the port; to a card, its best side.
  const loose = previewRoute(from, 'right', null, { x: 200, y: 300 });
  assert.equal(
    loose,
    geometry.cubicBezierEdgePath({ x: 100, y: 50 }, 'right', { x: 200, y: 300 }, 'left').path,
  );
  const onCard = previewRoute(from, 'bottom', to, { x: 0, y: 0 });
  assert.equal(
    onCard,
    geometry.cubicBezierEdgePath({ x: 50, y: 100 }, 'bottom', { x: 300, y: 50 }, 'left').path,
  );
}

// 5. The pointer state machine, step by step.
{
  const move = {
    kind: 'move-node',
    pointerId: 1,
    nodeId: 'a',
    startClientX: 100,
    startClientY: 100,
    originX: 10,
    originY: 20,
    moved: false,
  };
  // Under 3 world px the card stays put; at zoom 0.5 two screen px are four world px.
  assert.deepEqual(canvasDragStep(move, { clientX: 102, clientY: 101 }, 1), {
    drag: move,
    patch: null,
  });
  const started = canvasDragStep(move, { clientX: 102, clientY: 101 }, 0.5);
  assert.equal(started.drag.moved, true);
  assert.deepEqual(started.patch, { id: 'a', x: 14, y: 22 });
  // Once moving it follows the pointer back inside the threshold too.
  assert.deepEqual(canvasDragStep(started.drag, { clientX: 100, clientY: 100 }, 1).patch, {
    id: 'a',
    x: 10,
    y: 20,
  });
  // Coordinates are clamped to the world.
  assert.equal(canvasDragStep(move, { clientX: 1e9, clientY: 100 }, 1).patch.x, 50000);

  const resize = {
    kind: 'resize-node',
    pointerId: 1,
    nodeId: 'a',
    startClientX: 0,
    startClientY: 0,
    originW: 272,
    originH: 168,
  };
  assert.deepEqual(canvasDragStep(resize, { clientX: 20.4, clientY: -10 }, 2).patch, {
    id: 'a',
    width: 282,
    height: 163,
  });
  assert.deepEqual(canvasDragStep(resize, { clientX: -9999, clientY: 99999 }, 1).patch, {
    id: 'a',
    width: 150,
    height: 2400,
  });

  // Releasing: what to commit.
  assert.deepEqual(
    canvasDragResult(started.drag, started.patch, { clientX: 0, clientY: 0 }, null),
    {
      kind: 'move',
      id: 'a',
      x: 14,
      y: 22,
    },
  );
  assert.equal(canvasDragResult(move, null, { clientX: 0, clientY: 0 }, null), null, 'a click');
  assert.equal(
    canvasDragResult(started.drag, { id: 'other', x: 1, y: 1 }, { clientX: 0, clientY: 0 }, null),
    null,
    'a stale patch for another card',
  );
  assert.deepEqual(
    canvasDragResult(resize, { id: 'a', width: 300, height: 200 }, { clientX: 0, clientY: 0 }),
    { kind: 'resize', id: 'a', width: 300, height: 200 },
  );
  const connect = {
    kind: 'connect',
    pointerId: 1,
    fromNodeId: 'a',
    fromSide: 'right',
    startClientX: 100,
    startClientY: 100,
    cursorWorld: { x: 0, y: 0 },
    hoverNodeId: null,
  };
  assert.equal(
    canvasDragResult(connect, null, { clientX: 110, clientY: 105 }, 'b'),
    null,
    'under 14 px is a click on the port',
  );
  assert.deepEqual(canvasDragResult(connect, null, { clientX: 200, clientY: 100 }, 'b'), {
    kind: 'connect',
    fromId: 'a',
    fromSide: 'right',
    toId: 'b',
  });
  assert.deepEqual(canvasDragResult(connect, null, { clientX: 200, clientY: 100 }, null), {
    kind: 'connect-empty',
    fromId: 'a',
    fromSide: 'right',
  });
  assert.deepEqual(canvasDragResult(connect, null, { clientX: 200, clientY: 100 }, 'a'), {
    kind: 'connect-empty',
    fromId: 'a',
    fromSide: 'right',
  });
  assert.deepEqual(
    canvasDragResult({ kind: 'pan', pointerId: 1 }, null, { clientX: 0, clientY: 0 }),
    { kind: 'pan' },
  );

  const items = [
    { id: 'a', x: 0, y: 0, title: 'kept' },
    { id: 'b', x: 5, y: 5 },
  ];
  assert.equal(withTransientPatch(items, null), items);
  assert.deepEqual(withTransientPatch(items, { id: 'a', x: 9 }), [
    { id: 'a', x: 9, y: 0, title: 'kept' },
    { id: 'b', x: 5, y: 5 },
  ]);
}

// 6. Only the empty board starts a pan or takes a double click.
{
  const target = (...hits) => ({ closest: (selector) => (hits.includes(selector) ? {} : null) });
  assert.equal(boardBackground(target()), true);
  assert.equal(boardBackground(target('.object-canvas-node')), false);
  assert.equal(boardBackground(target('[data-canvas-node-id]')), false, 'any marked card (#53)');
  assert.equal(boardBackground(target('.object-canvas-edge-pill-wrap')), false);
  assert.equal(boardBackground(target('.object-canvas-hud')), false);
}

// 7. useCanvasBoard wires the machine to pointer, keys and the camera.
{
  const listeners = new Map();
  let underPointer = null;
  const { useCanvasBoard } = load(
    '../src/ui/useCanvasBoard.ts',
    { './canvas-board': boardModule, './canvas-geometry': geometry },
    {
      window: {
        addEventListener: (type, fn) => listeners.set(type, fn),
        removeEventListener: (type) => listeners.delete(type),
      },
      document: { elementFromPoint: () => underPointer },
    },
  );

  // Objects built inside the vm come from another realm: compare them as plain data.
  const calls = [];
  const log = (...entry) => calls.push(plain(entry));
  const viewportEl = {
    offsetParent: {},
    clientWidth: 800,
    clientHeight: 600,
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 600 }),
    setPointerCapture: (id) => log('capture', id),
  };
  let shown = { panX: 0, panY: 0, zoom: 1 };
  const camera = {
    elementRef: { current: viewportEl },
    viewportRef: {
      get current() {
        return shown;
      },
    },
    show: (vp) => (shown = vp),
    startPan: () => log('startPan'),
    movePan: () => log('movePan'),
    endPan: () => log('endPan'),
    isPinching: () => false,
  };
  const cards = [
    { id: 'a', x: 0, y: 0, width: 100, height: 100 },
    { id: 'b', x: 300, y: 0, width: 100, height: 100 },
  ];
  // Callbacks that keep their identity; one that changes every render is checked at the end.
  const options = {
    camera,
    cards,
    disabled: false,
    editingCardId: null,
    onMoveCard: (id, at) => log('move', id, at),
    onResizeCard: (id, size) => log('resize', id, size),
    onConnect: (from, side, to) => log('connect', from, side, to),
    onConnectToEmpty: (from, side, world) => log('connect-empty', from, side, world),
    onDeleteCard: (id) => log('delete-card', id),
    onDeleteEdge: (id) => log('delete-edge', id),
    onCommitViewport: (vp) => log('viewport', vp),
    onInteractionActiveChange: (active) => log('active', active),
  };
  const host = mount(useCanvasBoard, options);
  const render = (extra = {}) => {
    host.props = { ...options, ...extra };
    return host.render();
  };
  const pointer = (clientX, clientY, extra = {}) => ({
    pointerId: 7,
    button: 0,
    clientX,
    clientY,
    target: { closest: () => null },
    currentTarget: {
      hasPointerCapture: () => true,
      releasePointerCapture: (id) => log('release', id),
      setPointerCapture: (id) => log('capture', id),
    },
    preventDefault() {},
    stopPropagation() {},
    ...extra,
  });

  // Dragging a card by its header: selected, captured, moved, committed once on release.
  let board = render();
  board.startMove(pointer(10, 10), 'a', { x: 0, y: 0 });
  board = render();
  assert.equal(board.selectedCardId, 'a');
  assert.deepEqual(calls.splice(0), [
    ['capture', 7],
    ['active', true],
  ]);
  board.viewportProps.onPointerMove(pointer(60, 30));
  board = render();
  assert.deepEqual(board.transient, { id: 'a', x: 50, y: 20 });
  board.viewportProps.onPointerUp(pointer(60, 30));
  board = render();
  assert.deepEqual(calls.splice(0), [
    ['release', 7],
    ['active', false],
    ['move', 'a', { x: 50, y: 20 }],
  ]);
  assert.equal(board.drag, null);
  assert.equal(board.transient, null);

  // A move and the release in one task, with no render between (#70, a busy page): the drop is
  // where the pointer last was, not one step behind.
  board.startMove(pointer(10, 10), 'a', { x: 0, y: 0 });
  board = render();
  board.viewportProps.onPointerMove(pointer(60, 30));
  board = render();
  calls.splice(0);
  board.viewportProps.onPointerMove(pointer(135, 30));
  board.viewportProps.onPointerUp(pointer(135, 30));
  board = render();
  assert.deepEqual(calls.splice(0).at(-1), ['move', 'a', { x: 125, y: 20 }]);

  // The corner handle resizes; pressing a card's body only selects it.
  board.startResize(pointer(100, 100), 'b', { width: 100, height: 100 });
  board = render();
  board.viewportProps.onPointerMove(pointer(160, 90));
  board = render();
  board.viewportProps.onPointerUp(pointer(160, 90));
  board = render();
  assert.deepEqual(calls.splice(0).at(-1), ['resize', 'b', { width: 160, height: 90 }]);
  board.pressCard({ button: 0 }, 'b');
  board = render();
  assert.equal(board.selectedCardId, 'b');
  board.pressCard({ button: 1 }, 'a');
  board = render();
  assert.equal(board.selectedCardId, 'b', 'the middle button pans, it does not select');

  // A port dragged onto another card connects them; onto nothing, the caller decides.
  board.startConnect(pointer(100, 50), 'a', 'right', { x: 100, y: 50 });
  board = render();
  board.viewportProps.onPointerMove(pointer(350, 50));
  board = render();
  assert.equal(board.drag.hoverNodeId, 'b', 'found by the world hit test');
  board.viewportProps.onPointerUp(pointer(350, 50));
  board = render();
  assert.deepEqual(calls.splice(0).at(-1), ['connect', 'a', 'right', 'b']);
  board.startConnect(pointer(100, 50), 'a', 'right', { x: 100, y: 50 });
  board = render();
  board.viewportProps.onPointerUp(pointer(250, 450));
  board = render();
  assert.deepEqual(calls.splice(0).at(-1), ['connect-empty', 'a', 'right', { x: 250, y: 450 }]);

  // The card element under the pointer wins over the world hit test (a card drawn over another);
  // the card the edge starts from falls back to the world hit test; an unknown id is no target.
  const cardElement = (id) => ({
    closest: (selector) =>
      selector === '[data-canvas-node-id]' ? { getAttribute: () => id } : null,
  });
  board.startConnect(pointer(100, 50), 'a', 'right', { x: 100, y: 50 });
  board = render();
  underPointer = cardElement('b');
  board.viewportProps.onPointerMove(pointer(250, 450));
  board = render();
  assert.equal(board.drag.hoverNodeId, 'b', 'the element under the pointer, off any card box');
  underPointer = cardElement('a');
  board.viewportProps.onPointerMove(pointer(350, 50));
  board = render();
  assert.equal(board.drag.hoverNodeId, 'b', 'its own card: the world hit test decides');
  underPointer = cardElement('gone');
  board.viewportProps.onPointerMove(pointer(350, 50));
  board = render();
  assert.equal(board.drag.hoverNodeId, null);
  underPointer = null;
  board.viewportProps.onPointerCancel(pointer(350, 50));
  board = render();
  calls.splice(0);

  // Background press pans and clears the selection; a cancelled pointer commits nothing.
  board.setSelectedEdgeId('e1');
  board = render();
  board.viewportProps.onPointerDown(pointer(500, 500));
  board = render();
  assert.equal(board.selectedEdgeId, null);
  assert.equal(board.selectedCardId, null);
  board.viewportProps.onPointerCancel(pointer(520, 520));
  board = render();
  assert.deepEqual(calls.splice(0), [
    ['capture', 7],
    ['startPan'],
    ['active', true],
    ['release', 7],
    ['active', false],
  ]);

  // Keys: Delete removes the selected edge first, then the selected card unless it is being edited.
  const key = (k, tagName = 'DIV') => ({ key: k, target: { tagName }, preventDefault() {} });
  board.selectEdge('e1');
  board = render();
  board.viewportProps.onKeyDown(key('Delete'));
  board = render();
  board.selectCard('b');
  board = render({ editingCardId: 'b' });
  board.viewportProps.onKeyDown(key('Backspace'));
  board = render();
  board.viewportProps.onKeyDown(key('Delete', 'INPUT'));
  board.viewportProps.onKeyDown(key('Delete'));
  board = render();
  assert.deepEqual(calls.splice(0), [
    ['delete-edge', 'e1'],
    ['delete-card', 'b'],
  ]);
  assert.equal(board.selectedCardId, null);
  board.selectCard('a');
  render({ disabled: true }).viewportProps.onKeyDown(key('Delete'));
  assert.deepEqual(calls.splice(0), [], 'a read-only board deletes nothing');
  board = render();

  // 0 fits every card in view and commits that view.
  board.viewportProps.onKeyDown(key('0'));
  const fitted = geometry.fitCanvasBounds(cards, 800, 600);
  // A view of some cards can be kept from coming closer than asked (#81).
  assert.equal(geometry.fitCanvasBounds([cards[0]], 800, 600).zoom, 1.2);
  assert.equal(geometry.fitCanvasBounds([cards[0]], 800, 600, 56, 0.5).zoom, 0.5);
  assert.deepEqual(calls.splice(0), [['viewport', fitted]]);
  assert.deepEqual(shown, fitted);

  // Space turns the whole board into a pan handle; window listeners go away on unmount.
  listeners.get('keydown')({ code: 'Space', repeat: false, target: { tagName: 'DIV' } });
  board = render();
  assert.equal(board.spaceHeld, true);
  board.pressCard({ button: 0 }, 'b');
  board.startMove(pointer(10, 10), 'b', { x: 0, y: 0 });
  board = render();
  assert.equal(board.drag, null, 'while Space is held a card press pans instead');
  assert.notEqual(board.selectedCardId, 'b');
  listeners.get('keyup')({ code: 'Space' });
  board = render();
  assert.equal(board.spaceHeld, false);
  host.unmount();
  assert.equal(listeners.size, 0);
  assert.deepEqual(calls.splice(0), [['active', false]], 'unmount ends any interaction');

  // `wholeCard` (#81): the mouse moves a card from anywhere on it, and a press that hardly moved is
  // left to be a click where it was made. Without it, as above: captured at once, from the header only.
  {
    const element = (name, ...hits) => ({
      closest: (selector) =>
        hits.some((hit) => selector.split(', ').includes(hit)) ? { name } : null,
      setPointerCapture: () => log('capture on', name),
    });
    const whole = mount(useCanvasBoard, options);
    const draw = (extra = {}) => {
      whole.props = { ...options, wholeCard: true, ...extra };
      return whole.render();
    };
    calls.splice(0);
    shown = { panX: 0, panY: 0, zoom: 1 };
    // The title of a paper is a button marked as part of the card.
    const title = element('title', 'button', '[data-canvas-node-id]');
    let prevented = 0;
    const press = (x, y, extra) =>
      pointer(x, y, {
        target: title,
        pointerType: 'mouse',
        preventDefault: () => (prevented += 1),
        ...extra,
      });
    board = draw();
    board.startMove(press(10, 10), 'a', { x: 0, y: 0 });
    board = draw();
    assert.equal(prevented, 1, 'no text is selected and the focus stays');
    assert.deepEqual(calls.splice(0), [
      ['capture on', 'title'],
      ['active', true],
    ]);
    board.viewportProps.onPointerMove(press(13, 12)); // under 4 px
    board = draw();
    assert.equal(board.transient, null);
    board.viewportProps.onPointerUp(press(13, 12));
    assert.ok(!calls.splice(0).some(([what]) => what === 'move'), 'a click, nothing moved');
    // A real drag: the board takes the pointer over, so no click lands on the title.
    board = draw();
    board.startMove(press(10, 10), 'a', { x: 0, y: 0 });
    board = draw();
    calls.splice(0);
    board.viewportProps.onPointerMove(press(110, 10));
    board = draw();
    assert.deepEqual(calls.splice(0), [['capture', 7]]);
    board.viewportProps.onPointerMove(press(111, 10));
    board.viewportProps.onPointerUp(press(111, 10));
    assert.deepEqual(calls.splice(0).at(-1), ['move', 'a', { x: 101, y: 0 }]);
    // The threshold is on the screen: zoomed out, a jitter of the hand is still a click.
    shown = { panX: 0, panY: 0, zoom: 0.2 };
    board = draw();
    board.startMove(press(10, 10), 'a', { x: 0, y: 0 });
    board = draw();
    board.viewportProps.onPointerMove(press(12, 10));
    board = draw();
    assert.equal(board.transient, null, '2 px on the screen, 10 on the board');
    board.viewportProps.onPointerUp(press(12, 10));
    shown = { panX: 0, panY: 0, zoom: 1 };
    // What has a use of its own on a card is not a handle.
    for (const own of ['button:not([data-canvas-drag])', 'input', 'textarea', 'select']) {
      board = draw();
      calls.splice(0);
      board.startMove(press(10, 10, { target: element(own, own) }), 'a', { x: 0, y: 0 });
      assert.deepEqual(calls.splice(0), [], own);
    }

    // A finger or a pen moves a card by its header only, as a board without `wholeCard` does: two
    // fingers on the cards zoom and move none, and a long text scrolls (MR !52, third review).
    const header = element('header', '[data-canvas-node-id]', '[data-canvas-handle]');
    const text = element('text', '[data-canvas-node-id]');
    for (const pointerType of ['touch', 'pen']) {
      board = draw();
      calls.splice(0);
      prevented = 0;
      board.startMove(press(10, 10, { pointerType, target: text }), 'a', { x: 0, y: 0 });
      board.viewportProps.onPointerDown(press(10, 10, { pointerType, target: text }));
      board.viewportProps.onPointerMove(press(90, 10, { pointerType, target: text }));
      board.viewportProps.onPointerUp(press(90, 10, { pointerType, target: text }));
      board = draw();
      assert.deepEqual(calls.splice(0), [], `${pointerType}: nothing starts on the text`);
      assert.equal(prevented, 0, `${pointerType}: the browser keeps what it does there`);
      board.startMove(press(10, 10, { pointerType, target: header }), 'a', { x: 0, y: 0 });
      board = draw();
      board.viewportProps.onPointerMove(press(13.5, 10, { pointerType, target: header }));
      board = draw();
      board.viewportProps.onPointerUp(press(13.5, 10, { pointerType, target: header }));
      assert.deepEqual(
        calls.splice(0).filter(([what]) => what.startsWith('capture') || what === 'move'),
        [
          ['capture', 7],
          ['move', 'a', { x: 3.5, y: 0 }],
        ],
        `${pointerType}: the header, captured at once and from 3 px on, as without wholeCard`,
      );
    }
    board = draw();
    board.startMove(press(10, 10, { target: header }), 'a', { x: 0, y: 0 });
    board = draw();
    assert.deepEqual(calls.splice(0)[0], ['capture on', 'header'], 'the mouse, by the header too');
    board.viewportProps.onPointerUp(press(10, 10));
    calls.splice(0);

    // The topic canvas marks both headers there are: a card's and a frame's.
    for (const [cls, file] of [
      ['topic-card-head', 'TopicCard'],
      ['topic-frame-head', 'TopicFrameBox'],
    ]) {
      const source = read(`../src/canvas/${file}.tsx`);
      assert.match(source, new RegExp(`className="${cls}"\\s+data-canvas-handle`), cls);
    }

    // Read only: a press on a card pans the board, a tap stays a tap, and the choice is kept.
    board = draw({ disabled: true });
    board.selectCard('b');
    board = draw({ disabled: true });
    board.startMove(press(10, 10), 'a', { x: 0, y: 0 });
    assert.deepEqual(calls.splice(0), [], 'nothing moves on a read-only board');
    board.viewportProps.onPointerDown(press(10, 10));
    board = draw({ disabled: true });
    assert.equal(board.selectedCardId, 'b');
    board.viewportProps.onPointerMove(press(12, 11));
    assert.deepEqual(calls.splice(0), [['capture on', 'title'], ['startPan'], ['active', true]]);
    board.viewportProps.onPointerMove(press(40, 11));
    assert.deepEqual(calls.splice(0), [['capture', 7]], 'the browser may still take this finger');
    board = draw({ disabled: true });
    board.viewportProps.onPointerMove(press(50, 11));
    board.viewportProps.onPointerUp(press(50, 11));
    assert.deepEqual(calls.splice(0), [['movePan'], ['release', 7], ['active', false], ['endPan']]);
    // A finger has a larger threshold; one the browser takes to scroll by leaves the view alone.
    const finger = (x, y) => press(x, y, { pointerType: 'touch' });
    board = draw({ disabled: true });
    board.viewportProps.onPointerDown(finger(10, 100));
    board = draw({ disabled: true });
    calls.splice(0);
    board.viewportProps.onPointerMove(finger(10, 90));
    assert.deepEqual(calls.splice(0), [], '10 px: not yet');
    board.viewportProps.onPointerMove(finger(10, 80));
    board = draw({ disabled: true });
    board.viewportProps.onPointerCancel(finger(10, 80));
    board = draw({ disabled: true });
    assert.deepEqual(calls.splice(0), [
      ['capture', 7],
      ['release', 7],
      ['active', false],
    ]);
    assert.equal(board.drag, null);
    // A board that did not ask for it does none of this.
    whole.props = { ...options, disabled: true };
    board = whole.render();
    board.viewportProps.onPointerDown(press(10, 10));
    assert.deepEqual(calls.splice(0), []);
    whole.unmount();
    calls.splice(0);
  }

  // An owner that passes a new callback every render (as the reading guide does) hears `false`
  // only when the drag ends or the board goes away, never in between.
  const heard = [];
  const inline = mount(useCanvasBoard, options);
  const again = () => {
    inline.props = { ...options, onInteractionActiveChange: (active) => heard.push(active) };
    return inline.render();
  };
  board = again();
  board.startMove(pointer(10, 10), 'a', { x: 0, y: 0 });
  assert.equal(board.isDragging(), true, 'known before the next render');
  again();
  board = again();
  assert.deepEqual(heard, [true], 'two renders with new callbacks mid-drag');
  board.viewportProps.onPointerUp(pointer(10, 10));
  board = again();
  assert.equal(board.isDragging(), false);
  inline.unmount();
  assert.deepEqual(heard, [true, false, false]);
  calls.splice(0);
}

// 7b. The edge layer works a curve out again only when a box at one of its ends is a new object
// (#53: dragging one card of a 1000-card canvas redraws only that card's lines).
{
  let routes = 0;
  const counting = {
    ...boardModule,
    edgeRoute: (...args) => {
      routes += 1;
      return boardModule.edgeRoute(...args);
    },
  };
  const { CanvasEdgeLayer } = load('../src/ui/CanvasEdgeLayer.tsx', {
    './canvas-board': counting,
    './canvas-geometry': geometry,
  });
  const boxes = {
    a: { x: 0, y: 0, width: 100, height: 100 },
    b: { x: 300, y: 0, width: 100, height: 100 },
    c: { x: 0, y: 300, width: 100, height: 100 },
  };
  const props = {
    board: { drag: null, selectedEdgeId: null, selectEdge() {} },
    edges: [
      { id: 'ab', fromNode: 'a', toNode: 'b' },
      { id: 'bc', fromNode: 'b', toNode: 'c' },
    ],
    boxOf: (id) => boxes[id],
    renderLabel: () => null,
  };
  const host = mount(CanvasEdgeLayer, props);
  host.render();
  assert.equal(routes, 2);
  host.render();
  assert.equal(routes, 2, 'nothing moved, nothing worked out again');
  boxes.a = { ...boxes.a, x: 40 };
  host.render();
  assert.equal(routes, 3, 'only the line of the moved card');
  host.props = { ...props, edges: [{ ...props.edges[0], fromSide: 'bottom' }, props.edges[1]] };
  host.render();
  assert.equal(routes, 4, 'a changed side counts as a change');
}

// 8. The edge layer: curves and their hit strokes, label slots, the edge being drawn, the ports
// and the resize corner.
{
  const { CanvasEdgeLayer, CanvasPorts, CanvasResizeHandle } = load(
    '../src/ui/CanvasEdgeLayer.tsx',
    { './canvas-board': boardModule, './canvas-geometry': geometry },
  );
  const seen = [];
  const board = {
    drag: null,
    selectedEdgeId: 'e2',
    disabled: false,
    selectEdge: (id) => seen.push(['select', id]),
    startConnect: (_event, id, side, at) => seen.push(['connect', id, side, plain(at)]),
    startResize: (_event, id, size) => seen.push(['resize', id, plain(size)]),
  };
  const boxes = {
    a: { x: 0, y: 0, width: 100, height: 100 },
    b: { x: 300, y: 0, width: 100, height: 100 },
  };
  const edges = [
    { id: 'e1', fromNode: 'a', toNode: 'b' },
    { id: 'e2', fromNode: 'b', toNode: 'a', fromSide: 'bottom', toSide: 'bottom' },
    { id: 'e3', fromNode: 'a', toNode: 'gone' },
  ];
  const draw = (drag = null) =>
    drawn(
      mount(CanvasEdgeLayer, {
        board: { ...board, drag },
        edges,
        boxOf: (id) => boxes[id],
        renderLabel: (edge, selected) => `${edge.id}:${selected}`,
      }).render(),
    );
  let tree = draw();
  const paths = (d) => tree.filter((n) => n.type === 'path' && n.props.d === d);
  const e1 = boardModule.edgeRoute(boxes.a, boxes.b);
  const e2 = boardModule.edgeRoute(boxes.b, boxes.a, 'bottom', 'bottom');
  assert.equal(
    tree.filter((n) => n.type === 'g').length,
    2,
    'an edge to a missing card is skipped',
  );
  const [e1Line, e1Hit] = paths(e1.path);
  assert.equal(e1Line.props.markerEnd, 'url(#canvas-arrow-r0)');
  assert.equal(e1Line.props.strokeWidth, 1.9);
  assert.equal(e1Hit.props.className, 'object-canvas-edge-hit');
  assert.equal(e1Hit.props.strokeWidth, 16);
  const [e2Line, e2Hit] = paths(e2.path);
  assert.equal(e2Line.props.markerEnd, 'url(#canvas-arrow-sel-r0)', 'the selected edge stands out');
  assert.equal(e2Line.props.strokeWidth, 2.6);
  let stopped = 0;
  e2Hit.props.onClick({ stopPropagation: () => stopped++ });
  assert.deepEqual(seen.splice(0), [['select', 'e2']]);
  const slots = tree.filter((n) => n.props?.className === 'object-canvas-edge-pill-wrap');
  assert.deepEqual(
    slots.map((n) => [n.key, plain(n.props.style), n.props.children]),
    [
      ['pill-e1', { left: e1.midX, top: e1.midY }, 'e1:false'],
      ['pill-e2', { left: e2.midX, top: e2.midY }, 'e2:true'],
    ],
  );
  slots[0].props.onPointerDown({ stopPropagation: () => stopped++ });
  assert.equal(stopped, 2, 'clicks on a label or a curve do not reach the pan');
  assert.equal(tree.filter((n) => n.props?.strokeDasharray).length, 0);

  const drawing = {
    kind: 'connect',
    pointerId: 1,
    fromNodeId: 'a',
    fromSide: 'right',
    startClientX: 0,
    startClientY: 0,
    cursorWorld: { x: 150, y: 300 },
    hoverNodeId: null,
  };
  tree = draw(drawing);
  const dashed = () => tree.filter((n) => n.props?.strokeDasharray === '6 4');
  assert.equal(
    dashed()[0].props.d,
    boardModule.previewRoute(boxes.a, 'right', null, drawing.cursorWorld),
  );
  tree = draw({ ...drawing, hoverNodeId: 'b' });
  assert.equal(
    dashed()[0].props.d,
    boardModule.previewRoute(boxes.a, 'right', boxes.b, drawing.cursorWorld),
  );

  const ports = mount(CanvasPorts, { board, cardId: 'a', box: boxes.a, title: 'drag me' }).render();
  assert.deepEqual(
    ports.map((n) => [n.props.className, n.props.title]),
    ['top', 'right', 'bottom', 'left'].map((side) => [
      `object-canvas-port side-${side}`,
      'drag me',
    ]),
  );
  ports[1].props.onPointerDown({});
  assert.deepEqual(seen.splice(0), [['connect', 'a', 'right', { x: 100, y: 50 }]]);
  const corner = mount(CanvasResizeHandle, {
    board,
    cardId: 'a',
    size: { width: 100, height: 80 },
  }).render();
  assert.equal(corner.props.className, 'object-canvas-resize-handle');
  corner.props.onPointerDown({});
  assert.deepEqual(seen.splice(0), [['resize', 'a', { width: 100, height: 80 }]]);
  const readOnly = { ...board, disabled: true };
  assert.equal(
    mount(CanvasPorts, { board: readOnly, cardId: 'a', box: boxes.a, title: '' }).render(),
    null,
  );
  assert.equal(
    mount(CanvasResizeHandle, { board: readOnly, cardId: 'a', size: boxes.a }).render(),
    null,
  );
}

console.log('Canvas board passed: hit test, ports, edges, drag state machine, keys and fit-all');
