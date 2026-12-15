import {
  ARGUMENT_NOTE_KINDS,
  ARGUMENT_RELATIONS,
  COMPARISON_FIELDS,
  appendSources,
  type ReadingGuide,
  type ArgumentNote,
  type FrameworkComparison,
  type FrameworkAttribution,
  type ReadingClaim,
  type ReadingConnection,
  type ReadingSource,
  type RelationKind,
} from './reading-guide.ts';

export type GraphContext = Pick<ReadingGuide, 'argumentNotes' | 'frameworkComparisons' | 'sources'>;
export type GraphNode = {
  id: string;
  title: string;
  source?: ReadingSource;
  sources: ReadingSource[];
  x: number;
  y: number;
  category: 'claim' | 'source' | 'note' | 'comparison';
  body?: string;
  attribution?: FrameworkAttribution;
};
export function graphNodes(claim: ReadingClaim, context: GraphContext = {}): GraphNode[] {
  const originals = (key: string, fallback: ReadingSource[] = []) =>
    context.sources?.[key] ?? fallback;
  const notes = (context.argumentNotes || []).filter((note) => note.claimId === claim.id);
  const comparisons = (context.frameworkComparisons || []).filter(
    (row) => row.claimId === claim.id,
  );
  const additions = [
    ...notes.map((note) => ({
      id: `note:${note.id}`,
      title: ARGUMENT_NOTE_KINDS[note.kind],
      body: note.text,
      attribution: note.attribution,
      category: 'note' as const,
      sources: originals(`argument-note:${note.id}`),
    })),
    ...comparisons.map((row) => ({
      id: `comparison:${row.id}`,
      title: row.dimension || '未命名比较',
      body: `对照：${row.baseline || '待补充'}\n本文：${row.proposal || '待补充'}`,
      attribution: row.attribution,
      category: 'comparison' as const,
      sources: appendSources(
        originals(`framework-compare:${row.id}`),
        COMPARISON_FIELDS.flatMap(({ key }) => originals(`framework-compare:${row.id}:${key}`)),
      ),
    })),
  ];
  // Arrange evidence and argument materials around the claim, leaving the spokes unobstructed.
  const ring = [
    [25, 25],
    [25, 360],
    [25, 695],
    [350, 25],
    [675, 25],
    [675, 360],
    [350, 695],
    [675, 695],
  ];
  const place = (index: number) =>
    additions.length
      ? {
          x: ring[index]?.[0] ?? 25 + (index % 3) * 325,
          y: ring[index]?.[1] ?? 1030 + Math.floor((index - 8) / 3) * 335,
        }
      : { x: 25 + (index % 3) * 250, y: 320 + Math.floor(index / 3) * 295 };
  return [
    {
      id: 'claim',
      title: claim.title,
      sources: originals(`claim:${claim.id}:statement`, [claim.source]),
      x: additions.length ? 350 : 275,
      y: additions.length ? 360 : 24,
      category: 'claim' as const,
      body: claim.statement,
    },
    ...claim.relations.map((relation, index) => ({
      id: `source:${relation.id}`,
      title: relation.title,
      sources: originals(`relation:${claim.id}:${relation.id}`, [relation.source]),
      category: 'source' as const,
      ...place(index),
    })),
    ...additions.map((item, index) => ({
      ...item,
      ...place(index + claim.relations.length),
    })),
  ].map((node) => ({ ...node, source: node.sources[0], ...claim.graphPositions?.[node.id] }));
}
export function graphEdges(claim: ReadingClaim, context: GraphContext = {}): ReadingConnection[] {
  const nodes = graphNodes(claim, context);
  return [
    ...claim.relations
      .filter((relation) => !relation.detached)
      .map((relation) => ({
        id: `base:${relation.id}`,
        from: `source:${relation.id}`,
        to: 'claim',
        kind: relation.kind,
        explanation: relation.explanation,
        sources: nodes.find((n) => n.id === `source:${relation.id}`)!.sources,
      })),
    ...(context.argumentNotes || [])
      .filter((note) => note.claimId === claim.id)
      .map((note) => ({
        id: `argument:note:${note.id}`,
        from: `note:${note.id}`,
        to: 'claim',
        kind: ARGUMENT_RELATIONS[note.kind],
        explanation: note.text,
        sources: nodes.find((n) => n.id === `note:${note.id}`)!.sources,
      })),
    ...(context.frameworkComparisons || [])
      .filter((row) => row.claimId === claim.id)
      .map((row) => ({
        id: `argument:comparison:${row.id}`,
        from: `comparison:${row.id}`,
        to: 'claim',
        kind: 'compares' as const,
        explanation: row.judgement,
        sources: nodes.find((n) => n.id === `comparison:${row.id}`)!.sources,
      })),
    ...(claim.connections || []),
  ];
}

// Keep custom edges and positions consistent when a shared item is moved or removed in either view.
export function cleanArgumentGraph(guide: ReadingGuide): ReadingGuide {
  return {
    ...guide,
    claims: guide.claims.map((claim) => {
      const ids = new Set(graphNodes(claim, guide).map((node) => node.id));
      const stale = (id: string) =>
        (id.startsWith('note:') || id.startsWith('comparison:')) && !ids.has(id);
      const positions = Object.entries(claim.graphPositions || {});
      const edges = claim.connections || [];
      const collapsed = claim.collapsedNodes || [];
      const staleCollapsed = collapsed.some((id) => !ids.has(id));
      if (
        !positions.some(([id]) => stale(id)) &&
        !edges.some((edge) => stale(edge.from) || stale(edge.to)) &&
        !staleCollapsed
      )
        return claim;
      const nextCollapsed = collapsed.filter((id) => ids.has(id));
      return {
        ...claim,
        ...(claim.graphPositions
          ? { graphPositions: Object.fromEntries(positions.filter(([id]) => !stale(id))) }
          : {}),
        ...(claim.connections
          ? { connections: edges.filter((edge) => !stale(edge.from) && !stale(edge.to)) }
          : {}),
        ...(claim.collapsedNodes
          ? nextCollapsed.length
            ? { collapsedNodes: nextCollapsed }
            : { collapsedNodes: undefined }
          : {}),
      };
    }),
  };
}
export function updateArgumentNote(
  guide: ReadingGuide,
  id: string,
  patch: Partial<Omit<ArgumentNote, 'id'>>,
): ReadingGuide {
  return cleanArgumentGraph({
    ...guide,
    argumentNotes: guide.argumentNotes?.map((note) =>
      note.id === id ? { ...note, ...patch } : note,
    ),
  });
}
export function updateArgumentComparison(
  guide: ReadingGuide,
  id: string,
  patch: Partial<Omit<FrameworkComparison, 'id'>>,
): ReadingGuide {
  return cleanArgumentGraph({
    ...guide,
    frameworkComparisons: guide.frameworkComparisons?.map((row) =>
      row.id === id ? { ...row, ...patch } : row,
    ),
  });
}
export function connectNodes(
  claim: ReadingClaim,
  from: string,
  to: string,
  kind: RelationKind,
  sources: ReadingSource[] = [],
  context: GraphContext = {},
): ReadingClaim {
  const ids = new Set(graphNodes(claim, context).map((node) => node.id));
  if (!ids.has(from) || !ids.has(to) || from === to) throw new Error('请选择两个不同的有效节点。');
  if (
    graphEdges(claim, context).some(
      (edge) => edge.from === from && edge.to === to && edge.kind === kind,
    )
  )
    throw new Error('这两个节点已有同类型的连线。');
  return {
    ...claim,
    connections: [
      ...(claim.connections || []),
      {
        id: crypto.randomUUID(),
        from,
        to,
        kind,
        explanation: '',
        sources: structuredClone(
          sources.length
            ? sources
            : graphNodes(claim, context)
                .filter((node) => node.id === from || node.id === to)
                .flatMap((node) => node.sources),
        ),
      },
    ],
  };
}
export function deleteEdge(claim: ReadingClaim, id: string): ReadingClaim {
  return {
    ...claim,
    relations: claim.relations.map((relation) =>
      `base:${relation.id}` === id ? { ...relation, detached: true } : relation,
    ),
    connections: (claim.connections || []).filter((edge) => edge.id !== id),
  };
}
export function deleteNode(claim: ReadingClaim, id: string): ReadingClaim {
  if (id === 'claim') throw new Error('当前论点需要保留。');
  const positions = { ...claim.graphPositions };
  delete positions[id];
  const nextCollapsed = (claim.collapsedNodes || []).filter((item) => item !== id);
  return {
    ...claim,
    relations: claim.relations.filter((relation) => `source:${relation.id}` !== id),
    connections: (claim.connections || []).filter((edge) => edge.from !== id && edge.to !== id),
    graphPositions: positions,
    ...(claim.collapsedNodes
      ? { collapsedNodes: nextCollapsed.length ? nextCollapsed : undefined }
      : {}),
  };
}

export function subtreeDescendants(
  nodes: GraphNode[],
  edges: ReadingConnection[],
  rootId: string,
): Set<string> {
  const validIds = new Set(nodes.map((node) => node.id));
  if (!validIds.has(rootId)) return new Set();
  if (rootId === 'claim') {
    const all = new Set<string>();
    for (const id of validIds) {
      if (id !== 'claim') all.add(id);
    }
    return all;
  }

  const adj = new Map<string, Set<string>>();
  for (const id of validIds) adj.set(id, new Set());
  for (const edge of edges) {
    if (!validIds.has(edge.from) || !validIds.has(edge.to)) continue;
    adj.get(edge.from)!.add(edge.to);
    adj.get(edge.to)!.add(edge.from);
  }

  // Component reachable from rootId without crossing through the central claim node.
  const component = new Set<string>([rootId]);
  const compQueue = [rootId];
  while (compQueue.length) {
    const cur = compQueue.shift()!;
    for (const next of adj.get(cur) || []) {
      if (next === 'claim' || component.has(next)) continue;
      component.add(next);
      compQueue.push(next);
    }
  }

  // Nodes still reachable from 'claim' if rootId is removed.
  const reachableFromClaim = new Set<string>();
  if (validIds.has('claim')) {
    reachableFromClaim.add('claim');
    const queue = ['claim'];
    while (queue.length) {
      const cur = queue.shift()!;
      for (const next of adj.get(cur) || []) {
        if (next === rootId || reachableFromClaim.has(next)) continue;
        reachableFromClaim.add(next);
        queue.push(next);
      }
    }
  }

  const hidden = new Set<string>();
  for (const id of component) {
    if (id !== rootId && id !== 'claim' && !reachableFromClaim.has(id)) {
      hidden.add(id);
    }
  }
  return hidden;
}

export function toggleCollapsedNode(claim: ReadingClaim, nodeId: string): ReadingClaim {
  const current = new Set(claim.collapsedNodes || []);
  if (current.has(nodeId)) {
    current.delete(nodeId);
  } else {
    current.add(nodeId);
  }
  const next = [...current];
  return {
    ...claim,
    collapsedNodes: next.length ? next : undefined,
  };
}

export function expandNodesForTarget(
  claim: ReadingClaim,
  context: GraphContext,
  targetId: string,
): ReadingClaim {
  const collapsed = claim.collapsedNodes || [];
  if (!collapsed.length) return claim;
  const nodes = graphNodes(claim, context);
  const edges = graphEdges(claim, context);
  const remaining = collapsed.filter(
    (rootId) => !subtreeDescendants(nodes, edges, rootId).has(targetId),
  );
  if (remaining.length === collapsed.length) return claim;
  return {
    ...claim,
    collapsedNodes: remaining.length ? remaining : undefined,
  };
}

export function visibleGraph(
  claim: ReadingClaim,
  context: GraphContext = {},
): {
  nodes: GraphNode[];
  edges: ReadingConnection[];
  allNodes: GraphNode[];
  hiddenByNode: Map<string, number>;
  collapsibleIds: Set<string>;
  totalHidden: number;
} {
  const allNodes = graphNodes(claim, context);
  const allEdges = graphEdges(claim, context);
  const collapsibleIds = new Set<string>();
  const descendantsCache = new Map<string, Set<string>>();
  for (const node of allNodes) {
    const desc = subtreeDescendants(allNodes, allEdges, node.id);
    descendantsCache.set(node.id, desc);
    if (desc.size > 0) collapsibleIds.add(node.id);
  }

  const collapsedSet = new Set(claim.collapsedNodes || []);
  const hiddenIds = new Set<string>();
  const hiddenByNode = new Map<string, number>();
  for (const rootId of collapsedSet) {
    const desc = descendantsCache.get(rootId);
    if (!desc || !desc.size) continue;
    hiddenByNode.set(rootId, desc.size);
    for (const id of desc) hiddenIds.add(id);
  }

  const visibleNodes = allNodes.filter((node) => !hiddenIds.has(node.id));
  const visibleSet = new Set(visibleNodes.map((node) => node.id));
  const visibleEdges = allEdges.filter(
    (edge) => visibleSet.has(edge.from) && visibleSet.has(edge.to),
  );
  return {
    nodes: visibleNodes,
    edges: visibleEdges,
    allNodes,
    hiddenByNode,
    collapsibleIds,
    totalHidden: hiddenIds.size,
  };
}

// One transaction per drop, so layout and every source anchor undo together.
export function dropGraphSources(
  guide: ReadingGuide,
  claimId: string,
  incoming: ReadingSource[],
  target: { nodeId?: string; position?: { x: number; y: number } },
): { guide: ReadingGuide; nodeId: string } {
  const claim = guide.claims.find((item) => item.id === claimId);
  if (!claim || !incoming.length) throw new Error('请先选择原文和论点。');
  const sources = structuredClone(incoming);
  if (target.nodeId) {
    const node = graphNodes(claim, guide).find((item) => item.id === target.nodeId);
    if (!node) throw new Error('节点已不存在。');
    const key =
      node.category === 'claim'
        ? `claim:${claim.id}:statement`
        : node.category === 'source'
          ? `relation:${claim.id}:${node.id.slice(7)}`
          : node.category === 'note'
            ? `argument-note:${node.id.slice(5)}`
            : `framework-compare:${node.id.slice(11)}`;
    const previous = guide.sources?.[key] ?? (node.category === 'comparison' ? [] : node.sources);
    const merged = appendSources(previous, sources);
    const nextClaim =
      node.category === 'claim'
        ? { ...claim, source: merged[0] }
        : node.category === 'source'
          ? {
              ...claim,
              relations: claim.relations.map((item) =>
                `source:${item.id}` === node.id ? { ...item, source: merged[0] } : item,
              ),
            }
          : claim;
    return {
      nodeId: node.id,
      guide: {
        ...guide,
        claims: guide.claims.map((item) => (item.id === claim.id ? nextClaim : item)),
        sources: { ...guide.sources, [key]: merged },
      },
    };
  }
  const position = target.position;
  if (!position || !Number.isFinite(position.x) || !Number.isFinite(position.y))
    throw new Error('请选择画布中的位置。');
  const id = crypto.randomUUID();
  const relation = {
    id,
    title: `原文 · p. ${sources[0].page}`,
    source: sources[0],
    kind: 'supports' as const,
    explanation: '',
    origin: 'reader' as const,
    detached: true,
  };
  const positions = Object.fromEntries(
    graphNodes(claim, guide).map((node) => [node.id, { x: node.x, y: node.y }]),
  );
  return {
    nodeId: `source:${id}`,
    guide: {
      ...guide,
      claims: guide.claims.map((item) =>
        item.id === claim.id
          ? {
              ...item,
              relations: [...item.relations, relation],
              graphPositions: {
                ...positions,
                [`source:${id}`]: {
                  x: Math.max(0, Math.min(4000, position.x)),
                  y: Math.max(0, Math.min(4000, position.y)),
                },
              },
            }
          : item,
      ),
      sources: { ...guide.sources, [`relation:${claim.id}:${id}`]: sources },
    },
  };
}
