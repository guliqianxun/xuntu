import type { NativeAnnotation, PdfPosition } from '../reader/paper-reader-state';
import type { MachineTextSource } from '../reader/machine-text-selection';
import { serverText } from '../app/i18n.ts';
import { positionPages } from '../reader/pdf-positions.mjs';
import type { CanvasPortSide, CanvasViewport } from '../ui/canvas-geometry.ts';

export type ReadingTab =
  'outline' | 'materials' | 'annotations' | 'framework' | 'relations' | 'details';

export function isSynthesisTab(tab: ReadingTab): boolean {
  return tab === 'framework' || tab === 'relations' || tab === 'details';
}
export type EvidenceState = 'draft' | 'confirmed';
export type WebBlockAnchor = {
  blockId: string;
  start: number;
  end: number;
  lineRange?: [number, number];
  selector?: { prefix: string; exact: string; suffix: string };
};
export type ReadingSource = {
  page: number;
  quote?: string;
  position?: PdfPosition;
  webAnchor?: WebBlockAnchor;
  kind?: 'text' | 'figure' | 'table' | 'equation' | 'page';
  origin?: 'selection' | 'annotation' | 'demo';
  annotationId?: string;
  machineText?: MachineTextSource;
  evidenceState?: EvidenceState;
  anchorId?: string;
  pinnedAt?: number;
};
export type ReadingConnection = {
  id: string;
  from: string;
  to: string;
  kind: RelationKind;
  explanation: string;
  sources?: ReadingSource[];
};
export type RelationKind =
  | 'supports'
  | 'illustrates'
  | 'defines'
  | 'context'
  | 'limits'
  | 'premise'
  | 'compares'
  | 'alternative'
  | 'tests';
export const RELATIONS: Record<RelationKind, string> = {
  supports: '支持论点',
  illustrates: '解释方法',
  defines: '定义组成',
  context: '提供背景',
  limits: '限定结论',
  premise: '成立前提',
  compares: '比较论点',
  alternative: '替代解释',
  tests: '检验论点',
};
export const FRAMEWORK_FIELDS = [
  { key: 'problem', label: '研究问题', hint: '作者想解决什么问题？' },
  { key: 'gap', label: '现有缺口', hint: '已有工作在哪里还不够？' },
  { key: 'approach', label: '核心思路', hint: '作者怎样回应这个问题？' },
  { key: 'contribution', label: '主要贡献', hint: '读完后，我们多知道了什么？' },
] as const;
export const FRAMEWORK_CHECK_FIELDS = [
  {
    key: 'premises',
    label: '关键前提',
    hint: '结论依赖哪些假设、数据条件或定义？前提在哪里说明？',
  },
  {
    key: 'boundaries',
    label: '反例与失效边界',
    hint: '什么情形会让结论不成立？区分已报告的反例与尚待验证的可能性。',
  },
  {
    key: 'alternatives',
    label: '替代解释',
    hint: '同一结果还可能由哪些因素造成？现有证据排除了哪些解释？',
  },
  {
    key: 'tests',
    label: '还需要什么检验',
    hint: '怎样区分这些解释？什么观察会让你修改或收窄结论？',
  },
] as const;
export const FRAMEWORK_ATTRIBUTIONS = {
  paper: '原文明示',
  inference: '读者推断',
  question: '待检验问题',
} as const;
export type FrameworkAttribution = keyof typeof FRAMEWORK_ATTRIBUTIONS;
export type FrameworkCheck = { text: string; attribution: FrameworkAttribution };
export type FrameworkChecks = Record<
  (typeof FRAMEWORK_CHECK_FIELDS)[number]['key'],
  FrameworkCheck
>;
export const COMPARISON_FIELDS = [
  {
    key: 'baseline',
    label: '对照方法 / 观点',
    hint: '写明比较对象、配置与结果，避免笼统地写“已有方法”。',
  },
  { key: 'proposal', label: '本文方法 / 观点', hint: '在同一个维度上，本文给出了什么主张或结果？' },
  {
    key: 'conditions',
    label: '可比条件与差异',
    hint: '任务、数据、指标、预算或适用情境是否相同？哪些差异尚未控制？',
  },
  {
    key: 'judgement',
    label: '这项比较能说明什么',
    hint: '保留优势、代价与限制；哪些结论仍需验证？',
  },
] as const;
export type FrameworkComparison = Record<(typeof COMPARISON_FIELDS)[number]['key'], string> & {
  id: string;
  claimId?: string;
  dimension: string;
  attribution: FrameworkAttribution;
};
export const ARGUMENT_NOTE_KINDS = {
  reason: '论证依据',
  premises: '成立前提',
  boundaries: '适用边界',
  alternatives: '替代解释',
  tests: '待做检验',
} as const;
export const ARGUMENT_RELATIONS: Record<keyof typeof ARGUMENT_NOTE_KINDS, RelationKind> = {
  reason: 'supports',
  premises: 'premise',
  boundaries: 'limits',
  alternatives: 'alternative',
  tests: 'tests',
};
export type ArgumentNote = FrameworkCheck & {
  id: string;
  claimId?: string;
  kind: keyof typeof ARGUMENT_NOTE_KINDS;
};
export function emptyFrameworkChecks(): FrameworkChecks {
  return {
    premises: { text: '', attribution: 'question' },
    boundaries: { text: '', attribution: 'question' },
    alternatives: { text: '', attribution: 'question' },
    tests: { text: '', attribution: 'question' },
  };
}
export function blankFrameworkComparison(): FrameworkComparison {
  return {
    id: crypto.randomUUID(),
    dimension: '',
    baseline: '',
    proposal: '',
    conditions: '',
    judgement: '',
    attribution: 'question',
  };
}
export const ATOMIC_INBOX_KINDS = {
  term: '术语 / 概念',
  observation: '观察 / 数值',
  question: '疑问 / 假设',
  snippet: '原文摘记',
} as const;
export type AtomicInboxKind = keyof typeof ATOMIC_INBOX_KINDS;
/** 笔记: a thought of the reader's own, or one imported. It is written and shown in the object stream. */
export type AtomicInboxItem = {
  id: string;
  kind: AtomicInboxKind;
  title: string;
  body: string;
  attribution: FrameworkAttribution;
  source?: ReadingSource;
  createdAt: number;
};
export type ReadingRelation = {
  id: string;
  kind: RelationKind;
  title: string;
  explanation: string;
  source: ReadingSource;
  origin: 'demo' | 'reader';
  detached?: boolean;
};
export type ReadingClaim = {
  id: string;
  title: string;
  statement: string;
  source: ReadingSource;
  detail: string;
  question: string;
  formula: string;
  reflection: string;
  relations: ReadingRelation[];
  connections?: ReadingConnection[];
  graphPositions?: Record<string, { x: number; y: number }>;
  collapsedNodes?: string[];
};
export type ReadingGuide = {
  version: 1;
  sourceSha256: string;
  example: boolean;
  framework: Record<(typeof FRAMEWORK_FIELDS)[number]['key'], string>;
  frameworkChecks?: FrameworkChecks;
  frameworkComparisons?: FrameworkComparison[];
  argumentNotes?: ArgumentNote[];
  inbox?: AtomicInboxItem[];
  recall: string;
  claims: ReadingClaim[];
  sources?: Record<string, ReadingSource[]>;
  objectCanvas?: ObjectCanvasState;
};

export type ObjectCanvasNodeKind = 'note' | 'material' | 'group';
export type ObjectCanvasEdgeKind =
  'supports' | 'illustrates' | 'limits' | 'compares' | 'questions' | 'leads_to';
export type { CanvasPortSide };
export type ObjectCanvasColor = 'teal' | 'amber' | 'rose' | 'slate' | 'violet';

export type ObjectCanvasNode = {
  id: string;
  kind: ObjectCanvasNodeKind;
  x: number;
  y: number;
  width?: number;
  height?: number;
  title: string;
  markdown: string;
  color?: 'teal' | 'amber' | 'rose' | 'slate' | 'violet';
  materialId?: string;
  materialKind?: 'figure' | 'table' | 'equation';
  imageSrc?: string;
  tex?: string;
  source?: ReadingSource;
};

export type ObjectCanvasEdge = {
  id: string;
  fromNode: string;
  toNode: string;
  fromSide?: CanvasPortSide;
  toSide?: CanvasPortSide;
  kind: ObjectCanvasEdgeKind;
  label: string;
};

export type ObjectCanvasViewport = CanvasViewport;

export type ObjectCanvasState = {
  version: 1;
  viewport?: ObjectCanvasViewport;
  nodes: ObjectCanvasNode[];
  edges: ObjectCanvasEdge[];
};

const VALID_OBJECT_CANVAS_NODE_KINDS = new Set<string>(['note', 'material', 'group']);
const VALID_OBJECT_CANVAS_EDGE_KINDS = new Set<string>([
  'supports',
  'illustrates',
  'limits',
  'compares',
  'questions',
  'leads_to',
]);
const VALID_CANVAS_PORT_SIDES = new Set<string>(['top', 'right', 'bottom', 'left']);
const VALID_OBJECT_CANVAS_COLORS = new Set<string>(['teal', 'amber', 'rose', 'slate', 'violet']);
const VALID_OBJECT_CANVAS_MATERIAL_KINDS = new Set<string>(['figure', 'table', 'equation']);

export function isValidCanvasImageSrc(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  if (value === '') return true;
  if (value.length > 2048 || value.includes('\\')) return false;
  for (let i = 0; i < value.length; i += 1) {
    if (value.charCodeAt(i) < 32) return false;
  }
  if (!value.startsWith('/api/')) return false;
  const pathPart = value.split('?', 1)[0];
  if (pathPart.split('/').includes('..') || pathPart.includes('://')) return false;
  return true;
}

export function graphNodeTitle(guide: ReadingGuide, claim: ReadingClaim, id: string): string {
  if (id === 'claim') return claim.title;
  if (id.startsWith('note:')) {
    const note = guide.argumentNotes?.find(
      (item) => `note:${item.id}` === id && item.claimId === claim.id,
    );
    if (note) return ARGUMENT_NOTE_KINDS[note.kind];
  }
  if (id.startsWith('comparison:'))
    return (
      guide.frameworkComparisons?.find(
        (item) => `comparison:${item.id}` === id && item.claimId === claim.id,
      )?.dimension || '未命名比较'
    );
  return claim.relations.find((item) => `source:${item.id}` === id)?.title || id;
}

export function sourceFromAnnotation(annotation: NativeAnnotation): ReadingSource {
  return {
    page: annotation.position.pageIndex + 1,
    quote: annotation.text,
    position: structuredClone(annotation.position),
    kind: annotation.type === 'image' ? 'figure' : 'text',
    origin: 'annotation',
    annotationId: annotation.id,
    ...(annotation.xuntu_text_source
      ? { machineText: structuredClone(annotation.xuntu_text_source) as MachineTextSource }
      : {}),
  };
}
export function appendSources(
  existing: ReadingSource[],
  incoming: ReadingSource[],
): ReadingSource[] {
  const merged = [...existing];
  for (const source of incoming) {
    if (!merged.some((item) => JSON.stringify(item) === JSON.stringify(source)))
      merged.push(structuredClone(source));
  }
  return merged;
}

export function blankClaim(page: number): ReadingClaim {
  return {
    id: crypto.randomUUID(),
    title: '新的论点',
    statement: '',
    source: { page },
    detail: '',
    question: '',
    formula: '',
    reflection: '',
    relations: [],
  };
}

export type GuideContents = { notes: number; board: number; claims: number; framework: boolean };

/** What the reader has put in each view. The prepared example does not count until it is edited. */
export function guideContents(guide: ReadingGuide): GuideContents {
  const nodes = guide.objectCanvas?.nodes ?? [];
  const claims = guide.example ? 0 : guide.claims.length;
  return {
    notes:
      (guide.inbox?.length ?? 0) +
      nodes.filter((node) => node.kind === 'note' && !isBoardNote(node)).length,
    board: nodes.length,
    claims,
    framework:
      !guide.example &&
      (claims > 0 ||
        !!guide.recall.trim() ||
        Object.values(guide.framework).some((text) => text.trim()) ||
        !!guide.argumentNotes?.length ||
        !!guide.frameworkComparisons?.length ||
        Object.values(guide.sources ?? {}).some((sources) => sources.length > 0)),
  };
}

export function emptyGuide(sourceSha256: string): ReadingGuide {
  return {
    version: 1,
    sourceSha256,
    example: false,
    framework: { problem: '', gap: '', approach: '', contribution: '' },
    frameworkChecks: emptyFrameworkChecks(),
    frameworkComparisons: [],
    recall: '',
    claims: [],
  };
}

// Convert the former paper-wide checks once. Unassigned notes stay visible;
// only the exact demo can supply known claim associations at the call site.
export function organizeFramework(
  guide: ReadingGuide,
  checkClaims: Record<string, string> = {},
  comparisonClaims: Record<string, string> = {},
): ReadingGuide {
  if (guide.argumentNotes !== undefined) return guide;
  const notes: ArgumentNote[] = [];
  const sources = { ...guide.sources };
  const exists = (id?: string) => guide.claims.some((claim) => claim.id === id);
  for (const { key } of FRAMEWORK_CHECK_FIELDS) {
    const check = guide.frameworkChecks?.[key];
    const originals = sources[`framework-check:${key}`] || [];
    if (!check || (!check.text && !originals.length)) continue;
    const id = `legacy-${key}`;
    notes.push({
      ...check,
      id,
      kind: key,
      ...(exists(checkClaims[key]) ? { claimId: checkClaims[key] } : {}),
    });
    sources[`argument-note:${id}`] = structuredClone(originals);
  }
  return {
    ...guide,
    argumentNotes: notes,
    frameworkComparisons: (guide.frameworkComparisons || []).map((row) => ({
      ...row,
      ...(!row.claimId && exists(comparisonClaims[row.id])
        ? { claimId: comparisonClaims[row.id] }
        : {}),
    })),
    sources,
  };
}

// Reject a saved guide for a different PDF, malformed data, or out-of-range links.
export function readGuide(raw: string, sha: string, pageCount: number): ReadingGuide {
  const guide = JSON.parse(raw) as ReadingGuide;
  const strings = (values: unknown[]) => values.every((value) => typeof value === 'string');
  const claimIdValid = (id?: string) =>
    id === undefined ||
    (typeof id === 'string' &&
      Array.isArray(guide.claims) &&
      guide.claims.some((c) => c?.id === id));
  const sourceValid = (source: ReadingSource) => {
    if (!source || !Number.isInteger(source.page) || source.page < 1 || source.page > pageCount)
      return false;
    if (source.quote !== undefined && typeof source.quote !== 'string') return false;
    if (
      source.kind !== undefined &&
      !['text', 'figure', 'table', 'equation', 'page'].includes(source.kind)
    )
      return false;
    if (source.origin !== undefined && !['selection', 'annotation', 'demo'].includes(source.origin))
      return false;
    if (source.annotationId !== undefined && typeof source.annotationId !== 'string') return false;
    if (
      source.evidenceState !== undefined &&
      !['draft', 'confirmed'].includes(source.evidenceState)
    )
      return false;
    if (
      source.anchorId !== undefined &&
      (typeof source.anchorId !== 'string' ||
        !/^(?:anchor|pdf-anchor):[0-9a-f]{32,64}$/.test(source.anchorId))
    )
      return false;
    if (
      source.pinnedAt !== undefined &&
      (typeof source.pinnedAt !== 'number' ||
        !Number.isFinite(source.pinnedAt) ||
        source.pinnedAt < 0)
    )
      return false;
    if (source.webAnchor !== undefined) {
      const wa = source.webAnchor;
      if (
        !wa ||
        typeof wa.blockId !== 'string' ||
        !wa.blockId ||
        !Number.isInteger(wa.start) ||
        !Number.isInteger(wa.end) ||
        wa.start < 0 ||
        wa.end < wa.start
      )
        return false;
      if (
        wa.lineRange !== undefined &&
        (!Array.isArray(wa.lineRange) ||
          wa.lineRange.length !== 2 ||
          !Number.isInteger(wa.lineRange[0]) ||
          !Number.isInteger(wa.lineRange[1]) ||
          wa.lineRange[0] < 1 ||
          wa.lineRange[1] < wa.lineRange[0])
      )
        return false;
    }
    if (
      source.evidenceState === 'confirmed' &&
      (!source.anchorId || (!source.position && !source.webAnchor))
    )
      return false;
    if (
      source.machineText &&
      (source.machineText.source_sha256 !== sha ||
        typeof source.machineText.layout_sha256 !== 'string')
    )
      return false;
    if (source.position) {
      const validRects = (rects: unknown) =>
        Array.isArray(rects) &&
        rects.length > 0 &&
        rects.every(
          (rect) =>
            Array.isArray(rect) &&
            rect.length === 4 &&
            rect.every(Number.isFinite) &&
            rect[0] < rect[2] &&
            rect[1] < rect[3],
        );
      if (
        !validRects(source.position.rects) ||
        (source.position.nextPageRects !== undefined && !validRects(source.position.nextPageRects))
      )
        return false;
      const pages = positionPages(source.position);
      if (
        source.position.pageIndex !== source.page - 1 ||
        !pages.length ||
        !pages.every(
          (part) =>
            part.pageIndex < pageCount &&
            part.rects.length &&
            part.rects.every(
              (rect) =>
                rect.length === 4 &&
                rect.every(Number.isFinite) &&
                rect[0] < rect[2] &&
                rect[1] < rect[3],
            ),
        )
      )
        return false;
    }
    return true;
  };
  if (
    !guide ||
    guide.version !== 1 ||
    guide.sourceSha256 !== sha ||
    typeof guide.example !== 'boolean' ||
    typeof guide.recall !== 'string' ||
    !guide.framework ||
    !strings(FRAMEWORK_FIELDS.map(({ key }) => guide.framework[key])) ||
    (guide.frameworkChecks !== undefined &&
      (!guide.frameworkChecks ||
        typeof guide.frameworkChecks !== 'object' ||
        Array.isArray(guide.frameworkChecks) ||
        !FRAMEWORK_CHECK_FIELDS.every(({ key }) => {
          const check = guide.frameworkChecks![key];
          return (
            check &&
            typeof check.text === 'string' &&
            Object.hasOwn(FRAMEWORK_ATTRIBUTIONS, check.attribution)
          );
        }))) ||
    (guide.frameworkComparisons !== undefined &&
      (!Array.isArray(guide.frameworkComparisons) ||
        new Set(guide.frameworkComparisons.map((row) => row?.id)).size !==
          guide.frameworkComparisons.length ||
        !guide.frameworkComparisons.every(
          (row) =>
            row &&
            typeof row.id === 'string' &&
            row.id.length > 0 &&
            claimIdValid(row.claimId) &&
            strings([row.dimension, ...COMPARISON_FIELDS.map(({ key }) => row[key])]) &&
            Object.hasOwn(FRAMEWORK_ATTRIBUTIONS, row.attribution),
        ))) ||
    (guide.argumentNotes !== undefined &&
      (!Array.isArray(guide.argumentNotes) ||
        new Set(guide.argumentNotes.map((note) => note?.id)).size !== guide.argumentNotes.length ||
        !guide.argumentNotes.every(
          (note) =>
            note &&
            typeof note.id === 'string' &&
            !!note.id &&
            typeof note.text === 'string' &&
            claimIdValid(note.claimId) &&
            Object.hasOwn(ARGUMENT_NOTE_KINDS, note.kind) &&
            Object.hasOwn(FRAMEWORK_ATTRIBUTIONS, note.attribution),
        ))) ||
    (guide.inbox !== undefined &&
      (!Array.isArray(guide.inbox) ||
        new Set(guide.inbox.map((item) => item?.id)).size !== guide.inbox.length ||
        !guide.inbox.every(
          (item) =>
            item &&
            typeof item.id === 'string' &&
            item.id.length > 0 &&
            Object.hasOwn(ATOMIC_INBOX_KINDS, item.kind) &&
            strings([item.title, item.body]) &&
            Object.hasOwn(FRAMEWORK_ATTRIBUTIONS, item.attribution) &&
            typeof item.createdAt === 'number' &&
            Number.isFinite(item.createdAt) &&
            item.createdAt >= 0 &&
            (item.source === undefined || sourceValid(item.source)),
        ))) ||
    (guide.sources !== undefined &&
      (!guide.sources ||
        typeof guide.sources !== 'object' ||
        Array.isArray(guide.sources) ||
        !Object.values(guide.sources).every(
          (sources) => Array.isArray(sources) && sources.every(sourceValid),
        ))) ||
    !Array.isArray(guide.claims) ||
    new Set(guide.claims.map((claim) => claim?.id)).size !== guide.claims.length ||
    !guide.claims.every(
      (claim) =>
        claim &&
        strings([
          claim.id,
          claim.title,
          claim.statement,
          claim.detail,
          claim.question,
          claim.formula,
          claim.reflection,
        ]) &&
        sourceValid(claim.source) &&
        Array.isArray(claim.relations) &&
        new Set(claim.relations.map((relation) => relation?.id)).size === claim.relations.length &&
        claim.relations.every(
          (relation) =>
            relation &&
            strings([relation.id, relation.title, relation.explanation]) &&
            Object.hasOwn(RELATIONS, relation.kind) &&
            ['demo', 'reader'].includes(relation.origin) &&
            sourceValid(relation.source) &&
            (relation.detached === undefined || typeof relation.detached === 'boolean'),
        ) &&
        validGraph(claim, sourceValid, guide),
    ) ||
    (guide.objectCanvas !== undefined && !validObjectCanvas(guide.objectCanvas, sourceValid))
  )
    throw new Error('阅读记录与当前 PDF 不匹配或已损坏；原记录未被覆盖。');
  return guide;
}

function validFiniteRange(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max;
}

function validObjectCanvas(
  canvas: ObjectCanvasState,
  sourceValid: (source: ReadingSource) => boolean,
): boolean {
  if (!canvas || typeof canvas !== 'object' || Array.isArray(canvas) || canvas.version !== 1) {
    return false;
  }
  if (canvas.viewport !== undefined) {
    const vp = canvas.viewport;
    if (
      !vp ||
      typeof vp !== 'object' ||
      Array.isArray(vp) ||
      !validFiniteRange(vp.panX, -100000, 100000) ||
      !validFiniteRange(vp.panY, -100000, 100000) ||
      !validFiniteRange(vp.zoom, 0.15, 3)
    ) {
      return false;
    }
  }
  if (!Array.isArray(canvas.nodes) || canvas.nodes.length > 1000) return false;
  const nodeIds = new Set<string>();
  for (const node of canvas.nodes) {
    if (
      !node ||
      typeof node !== 'object' ||
      typeof node.id !== 'string' ||
      !node.id ||
      nodeIds.has(node.id) ||
      !VALID_OBJECT_CANVAS_NODE_KINDS.has(node.kind) ||
      !validFiniteRange(node.x, -50000, 50000) ||
      !validFiniteRange(node.y, -50000, 50000) ||
      (node.width !== undefined && !validFiniteRange(node.width, 120, 2400)) ||
      (node.height !== undefined && !validFiniteRange(node.height, 60, 2400)) ||
      typeof node.title !== 'string' ||
      typeof node.markdown !== 'string' ||
      (node.color !== undefined &&
        !(
          VALID_OBJECT_CANVAS_COLORS.has(node.color as ObjectCanvasColor) ||
          /^[1-6]$/.test(node.color) ||
          /^#[0-9a-fA-F]{6}$/.test(node.color)
        )) ||
      (node.materialId !== undefined && typeof node.materialId !== 'string') ||
      (node.materialKind !== undefined &&
        !VALID_OBJECT_CANVAS_MATERIAL_KINDS.has(node.materialKind)) ||
      (node.imageSrc !== undefined && !isValidCanvasImageSrc(node.imageSrc)) ||
      (node.tex !== undefined && typeof node.tex !== 'string') ||
      (node.source !== undefined && !sourceValid(node.source))
    ) {
      return false;
    }
    nodeIds.add(node.id);
  }
  if (!Array.isArray(canvas.edges) || canvas.edges.length > 2000) return false;
  const edgeIds = new Set<string>();
  for (const edge of canvas.edges) {
    if (
      !edge ||
      typeof edge !== 'object' ||
      typeof edge.id !== 'string' ||
      !edge.id ||
      edgeIds.has(edge.id) ||
      typeof edge.fromNode !== 'string' ||
      typeof edge.toNode !== 'string' ||
      edge.fromNode === edge.toNode ||
      !nodeIds.has(edge.fromNode) ||
      !nodeIds.has(edge.toNode) ||
      (edge.fromSide !== undefined && !VALID_CANVAS_PORT_SIDES.has(edge.fromSide)) ||
      (edge.toSide !== undefined && !VALID_CANVAS_PORT_SIDES.has(edge.toSide)) ||
      !VALID_OBJECT_CANVAS_EDGE_KINDS.has(edge.kind) ||
      typeof edge.label !== 'string'
    ) {
      return false;
    }
    edgeIds.add(edge.id);
  }
  return true;
}

function validGraph(
  claim: ReadingClaim,
  sourceValid: (source: ReadingSource) => boolean,
  guide: ReadingGuide,
): boolean {
  const ids = new Set([
    'claim',
    ...claim.relations.map((relation) => `source:${relation.id}`),
    ...(guide.argumentNotes || [])
      .filter((note) => note.claimId === claim.id)
      .map((note) => `note:${note.id}`),
    ...(guide.frameworkComparisons || [])
      .filter((row) => row.claimId === claim.id)
      .map((row) => `comparison:${row.id}`),
  ]);
  if (
    claim.graphPositions &&
    (typeof claim.graphPositions !== 'object' ||
      Array.isArray(claim.graphPositions) ||
      !Object.entries(claim.graphPositions).every(
        ([id, point]) =>
          ids.has(id) &&
          point &&
          [point.x, point.y].every(
            (value) => Number.isFinite(value) && value >= 0 && value <= 4000,
          ),
      ))
  )
    return false;
  if (
    claim.collapsedNodes !== undefined &&
    (!Array.isArray(claim.collapsedNodes) ||
      new Set(claim.collapsedNodes).size !== claim.collapsedNodes.length ||
      !claim.collapsedNodes.every((id) => typeof id === 'string' && ids.has(id)))
  )
    return false;
  if (
    claim.connections !== undefined &&
    (!Array.isArray(claim.connections) ||
      new Set(claim.connections.map((edge) => edge?.id)).size !== claim.connections.length ||
      !claim.connections.every(
        (edge) =>
          edge &&
          typeof edge.id === 'string' &&
          ids.has(edge.from) &&
          ids.has(edge.to) &&
          edge.from !== edge.to &&
          Object.hasOwn(RELATIONS, edge.kind) &&
          typeof edge.explanation === 'string' &&
          (edge.sources === undefined ||
            (Array.isArray(edge.sources) && edge.sources.every(sourceValid))),
      ))
  )
    return false;
  return true;
}

export function guideMarkdown(title: string, guide: ReadingGuide): string {
  guide = organizeFramework(guide);
  const lines = [
    `# ${title}`,
    '',
    `PDF SHA-256: ${guide.sourceSha256}`,
    '',
    '## 1. Framework · 框架',
    '',
  ];
  const sources = (items: ReadingSource[] = []) => {
    for (const source of items) {
      lines.push(
        `出处：PDF 第 ${source.page} 页${source.evidenceState === 'confirmed' ? ' · 出处已锁定' : ''}${source.machineText ? ' · 机器识别文字，未核验' : ''}。`,
      );
      if (source.quote) lines.push(`> ${source.quote.replace(/\n/g, '\n> ')}`);
      if (source.position) lines.push(`原文区域坐标：${JSON.stringify(source.position)}`);
      lines.push('');
    }
  };
  lines.push('### 研究问题与全文概括', '');
  for (const { key, label } of FRAMEWORK_FIELDS) {
    lines.push(`#### ${label}`, '', guide.framework[key] || '尚未记录', '');
    sources(guide.sources?.[`framework:${key}`]);
  }
  const notes = (claimId?: string) => {
    for (const note of guide.argumentNotes || []) {
      if (note.claimId !== claimId) continue;
      lines.push(
        `#### ${ARGUMENT_NOTE_KINDS[note.kind]}`,
        '',
        `性质：${FRAMEWORK_ATTRIBUTIONS[note.attribution]}`,
        '',
        note.text || '尚未记录',
        '',
      );
      sources(guide.sources?.[`argument-note:${note.id}`]);
    }
  };
  const comparisons = (claimId?: string) => {
    for (const row of guide.frameworkComparisons || []) {
      if (row.claimId !== claimId) continue;
      lines.push(`#### 比较 · ${row.dimension || '未命名的比较维度'}`, '');
      sources(guide.sources?.[`framework-compare:${row.id}`]);
      for (const { key, label } of COMPARISON_FIELDS) {
        lines.push(
          `${label}${key === 'judgement' ? `（${FRAMEWORK_ATTRIBUTIONS[row.attribution]}）` : ''}：${row[key] || '尚未记录'}`,
          '',
        );
        sources(guide.sources?.[`framework-compare:${row.id}:${key}`]);
      }
    }
  };
  for (const claim of guide.claims) {
    lines.push(`### 论点：${claim.title}`, '', claim.statement || '尚未记录', '');
    sources(guide.sources?.[`claim:${claim.id}:statement`] || [claim.source]);
    for (const relation of claim.relations.filter((item) => !item.detached)) {
      lines.push(
        `依据与限定 · ${relation.title}（${RELATIONS[relation.kind]}）：${relation.explanation}`,
        '',
      );
      sources(guide.sources?.[`relation:${claim.id}:${relation.id}`] || [relation.source]);
    }
    for (const edge of claim.connections || []) {
      if (edge.from !== 'claim' && edge.to !== 'claim') continue;
      const nodeTitle = (id: string) => graphNodeTitle(guide, claim, id);
      lines.push(
        `${nodeTitle(edge.from)} → ${RELATIONS[edge.kind]} → ${nodeTitle(edge.to)}：${edge.explanation}`,
        '',
      );
      sources(edge.sources);
    }
    comparisons(claim.id);
    notes(claim.id);
  }
  if (
    guide.argumentNotes?.some((note) => !note.claimId) ||
    guide.frameworkComparisons?.some((row) => !row.claimId)
  ) {
    lines.push('### 全文补充 · 尚未归属论点', '');
    comparisons();
    notes();
  }
  if (guide.inbox?.length) {
    lines.push('### 笔记', '');
    for (const item of guide.inbox) {
      lines.push(
        `- [${ATOMIC_INBOX_KINDS[item.kind]} · ${FRAMEWORK_ATTRIBUTIONS[item.attribution]}] ${item.title || '未命名条目'}${item.body ? `：${item.body}` : ''}`,
        '',
      );
      if (item.source) sources([item.source]);
    }
  }
  lines.push('### 综合判断：贡献、边界与比较', '', guide.recall || '尚未记录', '');
  sources(guide.sources?.recall);
  lines.push('## 2. Relations · 关系', '');
  for (const claim of guide.claims) {
    lines.push(
      `### ${claim.title}`,
      '',
      `${claim.statement || '尚未记录'}（PDF 第 ${claim.source.page} 页）`,
      '',
    );
    sources(guide.sources?.[`claim:${claim.id}:statement`] || [claim.source]);
    for (const relation of claim.relations) {
      lines.push(
        `- ${relation.title} → ${relation.detached ? '未连接' : RELATIONS[relation.kind]}（PDF 第 ${relation.source.page} 页）：${relation.explanation}`,
      );
      if (relation.source.quote)
        lines.push(`  原文摘录：${relation.source.quote.replace(/\n/g, ' ')}`);
      sources(guide.sources?.[`relation:${claim.id}:${relation.id}`] || [relation.source]);
    }
    for (const note of (guide.argumentNotes || []).filter((item) => item.claimId === claim.id)) {
      lines.push(
        `- ${ARGUMENT_NOTE_KINDS[note.kind]} → ${RELATIONS[ARGUMENT_RELATIONS[note.kind]]} → ${claim.title}（${FRAMEWORK_ATTRIBUTIONS[note.attribution]}）：${note.text}`,
        '',
      );
      sources(guide.sources?.[`argument-note:${note.id}`]);
    }
    for (const row of (guide.frameworkComparisons || []).filter(
      (item) => item.claimId === claim.id,
    )) {
      lines.push(
        `- ${row.dimension || '未命名比较'} → 比较论点 → ${claim.title}（${FRAMEWORK_ATTRIBUTIONS[row.attribution]}）：${row.judgement}`,
        '',
      );
      sources(guide.sources?.[`framework-compare:${row.id}`]);
      for (const { key } of COMPARISON_FIELDS)
        sources(guide.sources?.[`framework-compare:${row.id}:${key}`]);
    }
    for (const edge of claim.connections || []) {
      const nodeTitle = (id: string) => graphNodeTitle(guide, claim, id);
      lines.push(
        `- ${nodeTitle(edge.from)} → ${RELATIONS[edge.kind]} → ${nodeTitle(edge.to)}：${edge.explanation}`,
      );
      sources(edge.sources);
    }
    lines.push('');
  }
  lines.push('## 3. Details · 细节', '');
  for (const claim of guide.claims) {
    lines.push(`### ${claim.title}`, '', claim.detail || '尚未记录', '');
    if (claim.formula) lines.push(`公式 / 关键定义：${claim.formula}`, '');
    for (const field of ['detail', 'formula', 'question', 'reflection']) {
      if (guide.sources?.[`claim:${claim.id}:${field}`]?.length) lines.push(`关联字段：${field}`);
      sources(guide.sources?.[`claim:${claim.id}:${field}`]);
    }
    lines.push(
      `待解释的问题：${claim.question || '尚未记录'}`,
      '',
      `我的理解：${claim.reflection || '尚未记录'}`,
      '',
    );
  }
  lines.push(
    '阅读方法参考：S. Keshav, How to Read a Paper (2016 revision).',
    'https://systems.cs.columbia.edu/ds2-class/papers/keshav-paper.pdf',
    '',
  );
  return lines.join('\n');
}

export const LEGACY_GUIDE_PREFIX = 'xuntu:reading-guide:v1:';
export const GUIDE_DRAFT_PREFIX = 'xuntu:reading-guide-draft:v1:';

export type ReadingGuideEnvelope = {
  exists: boolean;
  version: number;
  updated_at: number | null;
  guide: ReadingGuide | null;
};

export type MigrateGuidesResponse = {
  migrated: string[];
  already_exists: string[];
  skipped: string[];
};

export type LegacyLocalGuideItem = {
  key: string;
  paperId: string;
  sourceSha256: string;
  guide: ReadingGuide;
};

export type GuideFetch = typeof fetch;

export function collectLegacyLocalGuides(
  storage: Pick<Storage, 'length' | 'key' | 'getItem'> | null | undefined,
): LegacyLocalGuideItem[] {
  if (!storage || typeof storage.length !== 'number' || typeof storage.key !== 'function') {
    return [];
  }
  const items: LegacyLocalGuideItem[] = [];
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (!key || !key.startsWith(LEGACY_GUIDE_PREFIX)) continue;
    const rest = key.slice(LEGACY_GUIDE_PREFIX.length);
    const sep = rest.lastIndexOf(':');
    if (sep <= 0) continue;
    const paperId = rest.slice(0, sep);
    const sourceSha256 = rest.slice(sep + 1);
    try {
      const raw = storage.getItem(key);
      if (!raw) continue;
      const parsed = JSON.parse(raw) as ReadingGuide;
      if (!parsed || parsed.version !== 1 || parsed.example === true) continue;
      if (parsed.sourceSha256 !== sourceSha256) continue;
      items.push({ key, paperId, sourceSha256, guide: parsed });
    } catch {
      // Malformed legacy entries stay untouched rather than blocking migration.
    }
  }
  return items;
}

async function parseGuideJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(
      typeof body?.detail === 'string' ? serverText(body.detail) : `请求失败 (${response.status})`,
    );
  }
  return response.json() as Promise<T>;
}

export async function fetchRemoteReadingGuide(
  paperId: string,
  signal?: AbortSignal,
  fetcher: GuideFetch = fetch,
): Promise<ReadingGuideEnvelope> {
  const response = await fetcher(`/api/papers/${encodeURIComponent(paperId)}/reading-guide`, {
    headers: { Accept: 'application/json' },
    signal,
  });
  return parseGuideJson<ReadingGuideEnvelope>(response);
}

export async function saveRemoteReadingGuide(
  paperId: string,
  baseVersion: number,
  guide: ReadingGuide,
  signal?: AbortSignal,
  fetcher: GuideFetch = fetch,
): Promise<ReadingGuideEnvelope> {
  const response = await fetcher(`/api/papers/${encodeURIComponent(paperId)}/reading-guide`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ base_version: baseVersion, guide }),
    signal,
  });
  return parseGuideJson<ReadingGuideEnvelope>(response);
}

export type SynthesizedGuideResponse = ReadingGuideEnvelope & {
  stats?: {
    claims_added?: number;
    relations_added?: number;
    notes_added?: number;
    inbox_added?: number;
    provider?: string;
    model?: string;
    source_mode?: 'auto' | 'highlights_only';
    highlight_units?: number;
  };
};
export async function synthesizeRemoteReadingGuide(
  paperId: string,
  signal?: AbortSignal,
  fetcher: GuideFetch = fetch,
  mode: 'auto' | 'highlights_only' = 'auto',
): Promise<SynthesizedGuideResponse> {
  const init: RequestInit =
    mode === 'highlights_only'
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ mode }),
          signal,
        }
      : {
          method: 'POST',
          headers: { Accept: 'application/json' },
          signal,
        };
  const response = await fetcher(`/api/papers/${encodeURIComponent(paperId)}/ai-synthesize`, init);
  return parseGuideJson<SynthesizedGuideResponse>(response);
}

export type SelectionAssistRequestPayload = {
  quote: string;
  page?: number;
  context?: string;
  existing_claims?: string[];
};

export type SelectionSuggestionResponse = {
  recommended_target: 'claim' | 'evidence' | 'inbox';
  relation_kind: RelationKind;
  inbox_kind: AtomicInboxKind;
  note_kind: keyof typeof ARGUMENT_NOTE_KINDS;
  attribution: FrameworkAttribution;
  title: string;
  statement: string;
  matched_claim_index: number | null;
  provider?: string;
  model?: string;
};

export async function suggestReadingSelection(
  paperId: string,
  payload: SelectionAssistRequestPayload,
  signal?: AbortSignal,
  fetcher: GuideFetch = fetch,
): Promise<SelectionSuggestionResponse> {
  const response = await fetcher(
    `/api/papers/${encodeURIComponent(paperId)}/ai-suggest-selection`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
  );
  return parseGuideJson<SelectionSuggestionResponse>(response);
}

export type PinnedAnchorResponse = {
  anchor_id: string;
  anchor_kind: string;
  source_sha256: string;
  pinned_at: number;
};

export async function pinRemoteReadingAnchor(
  paperId: string,
  source: ReadingSource,
  signal?: AbortSignal,
  fetcher: GuideFetch = fetch,
): Promise<PinnedAnchorResponse> {
  const response = await fetcher(`/api/papers/${encodeURIComponent(paperId)}/anchors/pin`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ source }),
    signal,
  });
  return parseGuideJson<PinnedAnchorResponse>(response);
}

function sameJson(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}

function syncOneDraftSource(
  source: ReadingSource,
  byId: Map<string, NativeAnnotation>,
): { next: ReadingSource; changed: boolean } {
  if (source.evidenceState === 'confirmed' || !source.annotationId) {
    return { next: source, changed: false };
  }
  const live = byId.get(source.annotationId);
  if (!live) {
    return { next: source, changed: false };
  }
  const nextPage = live.position.pageIndex + 1;
  const nextQuote = live.type === 'image' ? source.quote : live.text;
  const nextMachine = live.xuntu_text_source as MachineTextSource | undefined;
  const same =
    source.page === nextPage &&
    (source.quote ?? '') === (nextQuote ?? '') &&
    sameJson(source.position, live.position) &&
    sameJson(source.machineText ?? null, nextMachine ?? null);
  if (same) {
    return { next: source, changed: false };
  }
  const updated: ReadingSource = {
    ...source,
    page: nextPage,
    ...(nextQuote !== undefined ? { quote: nextQuote } : {}),
    position: structuredClone(live.position),
  };
  if (nextMachine) {
    updated.machineText = structuredClone(nextMachine);
  } else {
    delete updated.machineText;
  }
  return { next: updated, changed: true };
}

/** Sync mutable draft references to live highlights; confirmed anchors remain strictly immutable. */
export function syncDraftSourcesWithAnnotations(
  guide: ReadingGuide,
  annotations: NativeAnnotation[],
): ReadingGuide {
  if (!annotations.length) return guide;
  const byId = new Map(annotations.map((item) => [item.id, item]));
  let anyChanged = false;

  const mapSource = (src: ReadingSource): ReadingSource => {
    const { next, changed } = syncOneDraftSource(src, byId);
    if (changed) anyChanged = true;
    return next;
  };

  const nextClaims = guide.claims.map((claim) => {
    const nextClaimSource = mapSource(claim.source);
    const nextRelations = claim.relations.map((rel) => {
      const nextRelSource = mapSource(rel.source);
      return nextRelSource === rel.source ? rel : { ...rel, source: nextRelSource };
    });
    const nextConnections = claim.connections?.map((edge) => {
      if (!edge.sources?.length) return edge;
      const nextEdgeSources = edge.sources.map(mapSource);
      return nextEdgeSources.every((s, idx) => s === edge.sources![idx])
        ? edge
        : { ...edge, sources: nextEdgeSources };
    });
    if (
      nextClaimSource === claim.source &&
      nextRelations.every((r, idx) => r === claim.relations[idx]) &&
      (!nextConnections || nextConnections.every((e, idx) => e === claim.connections![idx]))
    ) {
      return claim;
    }
    return {
      ...claim,
      source: nextClaimSource,
      relations: nextRelations,
      ...(nextConnections ? { connections: nextConnections } : {}),
    };
  });

  let nextSources = guide.sources;
  if (guide.sources) {
    let mapChanged = false;
    const rebuilt: Record<string, ReadingSource[]> = {};
    for (const [key, list] of Object.entries(guide.sources)) {
      const mapped = list.map(mapSource);
      if (mapped.some((item, idx) => item !== list[idx])) {
        mapChanged = true;
        rebuilt[key] = mapped;
      } else {
        rebuilt[key] = list;
      }
    }
    if (mapChanged) nextSources = rebuilt;
  }

  let nextInbox = guide.inbox;
  if (guide.inbox?.length) {
    let inboxChanged = false;
    const mappedInbox = guide.inbox.map((item) => {
      if (!item.source) return item;
      const nextSource = mapSource(item.source);
      if (nextSource === item.source) return item;
      inboxChanged = true;
      return { ...item, source: nextSource };
    });
    if (inboxChanged) nextInbox = mappedInbox;
  }

  let nextObjectCanvas = guide.objectCanvas;
  if (guide.objectCanvas?.nodes.length) {
    let canvasChanged = false;
    const mappedNodes = guide.objectCanvas.nodes.map((node) => {
      if (!node.source) return node;
      const nextSource = mapSource(node.source);
      if (nextSource === node.source) return node;
      canvasChanged = true;
      return { ...node, source: nextSource };
    });
    if (canvasChanged) {
      nextObjectCanvas = { ...guide.objectCanvas, nodes: mappedNodes };
    }
  }

  if (!anyChanged) return guide;
  return {
    ...guide,
    claims: nextClaims,
    ...(nextSources ? { sources: nextSources } : {}),
    ...(nextInbox ? { inbox: nextInbox } : {}),
    ...(nextObjectCanvas ? { objectCanvas: nextObjectCanvas } : {}),
  };
}

export function createInboxItem(params: {
  kind: AtomicInboxKind;
  title?: string;
  body?: string;
  attribution?: FrameworkAttribution;
  source?: ReadingSource;
}): AtomicInboxItem {
  const quote = params.source?.quote?.trim() || '';
  const body = (params.body ?? quote).trim();
  const rawTitle = (params.title || '').trim();
  const title =
    rawTitle ||
    (body ? (body.length > 42 ? `${body.slice(0, 42)}…` : body) : ATOMIC_INBOX_KINDS[params.kind]);
  const defaultAttribution: FrameworkAttribution =
    params.kind === 'question' ? 'question' : params.source ? 'paper' : 'inference';
  return {
    id: crypto.randomUUID(),
    kind: params.kind,
    title,
    body,
    attribution: params.attribution ?? defaultAttribution,
    ...(params.source ? { source: structuredClone(params.source) } : {}),
    createdAt: Date.now() / 1000,
  };
}

export function addInboxItem(guide: ReadingGuide, item: AtomicInboxItem): ReadingGuide {
  return {
    ...guide,
    inbox: [structuredClone(item), ...(guide.inbox || [])],
  };
}

const BOARD_NOTE = 'note:';
/** The id a note has on the board: the board shows the note itself, not a copy with its own life. */
export const boardNoteId = (item: { id: string }) => BOARD_NOTE + item.id;
/** Such a card stays on the board when its note has become a claim; it is no note of its own. */
export const isBoardNote = (node: { id: string }) => node.id.startsWith(BOARD_NOTE);

/**
 * A draft saved over a copy that has moved on keeps the notes that copy gained: they came from
 * elsewhere (an import, 寻之, an upgrade) and the draft never had the chance to know them.
 */
export function keepGainedNotes(draft: ReadingGuide, saved: ReadingGuide): ReadingGuide {
  const known = new Set(draft.inbox?.map((item) => item.id));
  const gained = (saved.inbox ?? []).filter((item) => !known.has(item.id));
  return gained.length ? { ...draft, inbox: [...gained, ...(draft.inbox ?? [])] } : draft;
}

/** What is written into a note on the board is written into the note. */
export function withObjectCanvas(guide: ReadingGuide, canvas: ObjectCanvasState): ReadingGuide {
  const nodes = new Map(canvas.nodes.map((node) => [node.id, node]));
  const inbox = guide.inbox?.map((item) => {
    const node = nodes.get(boardNoteId(item));
    return node ? { ...item, title: node.title, body: node.markdown } : item;
  });
  return { ...guide, objectCanvas: canvas, ...(inbox ? { inbox } : {}) };
}

export function promoteInboxItemToClaim(
  guide: ReadingGuide,
  id: string,
  fallbackPage: number,
): { guide: ReadingGuide; claimId: string } {
  const item = (guide.inbox || []).find((candidate) => candidate.id === id);
  if (!item) throw new Error('这条笔记已经不在了。');
  const next = blankClaim(item.source?.page ?? Math.max(1, fallbackPage));
  next.title = item.title || '新的论点';
  next.statement = item.body || item.source?.quote || item.title;
  if (item.kind === 'question') {
    next.question = item.body || item.title;
  }
  if (item.source) {
    next.source = structuredClone(item.source);
  }
  const nextSources = { ...guide.sources };
  if (item.source) {
    nextSources[`claim:${next.id}:statement`] = [structuredClone(item.source)];
  }
  return {
    claimId: next.id,
    guide: {
      ...guide,
      claims: [...guide.claims, next],
      inbox: (guide.inbox || []).filter((candidate) => candidate.id !== id),
      sources: nextSources,
    },
  };
}

export function attachInboxItemToClaim(
  guide: ReadingGuide,
  id: string,
  claimId: string,
  noteKind?: keyof typeof ARGUMENT_NOTE_KINDS,
): { guide: ReadingGuide; noteId: string } {
  const item = (guide.inbox || []).find((candidate) => candidate.id === id);
  if (!item) throw new Error('这条笔记已经不在了。');
  if (!guide.claims.some((claim) => claim.id === claimId)) {
    throw new Error('目标论点不存在。');
  }
  const resolvedKind: keyof typeof ARGUMENT_NOTE_KINDS =
    noteKind ?? (item.kind === 'question' ? 'tests' : 'reason');
  const noteId = crypto.randomUUID();
  const text =
    item.title && item.body && item.body !== item.title
      ? `${item.title}：${item.body}`
      : item.body || item.title;
  const note: ArgumentNote = {
    id: noteId,
    claimId,
    kind: resolvedKind,
    text,
    attribution: item.attribution,
  };
  const nextSources = { ...guide.sources };
  if (item.source) {
    nextSources[`argument-note:${noteId}`] = [structuredClone(item.source)];
  }
  return {
    noteId,
    guide: {
      ...guide,
      argumentNotes: [...(guide.argumentNotes || []), note],
      inbox: (guide.inbox || []).filter((candidate) => candidate.id !== id),
      sources: nextSources,
    },
  };
}

/** Freeze a specific field's ReadingSource into an immutable Confirmed Anchor without altering other draft refs. */
export function pinSourceAtField(
  guide: ReadingGuide,
  fieldKey: string,
  index: number,
  fallback: ReadingSource[],
  pinned: { anchor_id: string; pinned_at: number },
): ReadingGuide {
  const existing = guide.sources?.[fieldKey] || fallback;
  const target = existing[index];
  if (!target || target.evidenceState === 'confirmed') return guide;
  const frozen: ReadingSource = {
    ...structuredClone(target),
    evidenceState: 'confirmed',
    anchorId: pinned.anchor_id,
    pinnedAt: pinned.pinned_at,
  };
  const nextList = existing.map((item, at) => (at === index ? frozen : item));
  let claims = guide.claims;
  if (index === 0 && fieldKey.startsWith('claim:') && fieldKey.endsWith(':statement')) {
    const cid = fieldKey.slice('claim:'.length, -':statement'.length);
    claims = claims.map((item) => (item.id === cid ? { ...item, source: frozen } : item));
  } else if (index === 0 && fieldKey.startsWith('relation:')) {
    const rest = fieldKey.slice('relation:'.length);
    const sep = rest.indexOf(':');
    if (sep > 0) {
      const cid = rest.slice(0, sep);
      const rid = rest.slice(sep + 1);
      claims = claims.map((item) =>
        item.id === cid
          ? {
              ...item,
              relations: item.relations.map((rel) =>
                rel.id === rid ? { ...rel, source: frozen } : rel,
              ),
            }
          : item,
      );
    }
  }
  return {
    ...guide,
    claims,
    sources: { ...guide.sources, [fieldKey]: nextList },
  };
}

export async function migrateLegacyReadingGuides(
  items: { paper_id: string; guide: ReadingGuide }[],
  signal?: AbortSignal,
  fetcher: GuideFetch = fetch,
): Promise<MigrateGuidesResponse> {
  const response = await fetcher('/api/reading-guides/migrate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ items }),
    signal,
  });
  return parseGuideJson<MigrateGuidesResponse>(response);
}
