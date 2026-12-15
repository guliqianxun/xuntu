import { useState, type ReactNode } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import {
  ARGUMENT_NOTE_KINDS,
  FRAMEWORK_ATTRIBUTIONS,
  FRAMEWORK_FIELDS,
  COMPARISON_FIELDS,
  RELATIONS,
  graphNodeTitle,
  appendSources,
  blankFrameworkComparison,
  type ArgumentNote,
  type FrameworkAttribution,
  type FrameworkComparison,
  type ReadingClaim,
  type ReadingGuide,
  type ReadingSource,
} from './reading-guide';
import { graphEdges } from './reading-graph';
import { ReadingSourcePreview } from './ReadingSourcePreview';

type Props = {
  guide: ReadingGuide;
  claim?: ReadingClaim;
  disabled: boolean;
  pdf: PDFDocumentProxy | null;
  onChange: (guide: ReadingGuide) => void;
  onOpenSource: (source: ReadingSource) => void;
  onAddClaim: () => void;
  onExplore: () => void;
  sourceLinks: (key: string, fallback?: ReadingSource[], label?: string) => ReactNode;
};

export function FrameworkReview({
  guide,
  claim,
  disabled,
  pdf,
  onChange,
  onOpenSource,
  onAddClaim,
  onExplore,
  sourceLinks,
}: Props) {
  const notes = guide.argumentNotes || [];
  const comparisons = guide.frameworkComparisons || [];
  const [editing, setEditing] = useState('');
  const [noteKind, setNoteKind] = useState<ArgumentNote['kind']>('reason');
  const activeNotes = notes.filter((note) => note.claimId === claim?.id && note.claimId);
  const activeComparisons = comparisons.filter((row) => row.claimId === claim?.id && row.claimId);
  const unassignedNotes = notes.filter((note) => !note.claimId);
  const unassignedComparisons = comparisons.filter((row) => !row.claimId);
  const linked = (key: string, fallback: ReadingSource[] = []) => guide.sources?.[key] ?? fallback;
  const evidence = claim
    ? graphEdges(claim, guide).filter(
        (edge) =>
          !edge.id.startsWith('argument:') && (edge.to === 'claim' || edge.from === 'claim'),
      )
    : [];
  const originals = appendSources(
    [],
    [
      ...(claim ? linked(`claim:${claim.id}:statement`, [claim.source]) : []),
      ...evidence.flatMap((edge) =>
        edge.id.startsWith('base:')
          ? linked(`relation:${claim!.id}:${edge.id.slice(5)}`, edge.sources)
          : edge.sources || [],
      ),
      ...activeNotes.flatMap((note) => linked(`argument-note:${note.id}`)),
      ...activeComparisons.flatMap((row) => [
        ...linked(`framework-compare:${row.id}`),
        ...COMPARISON_FIELDS.flatMap(({ key }) => linked(`framework-compare:${row.id}:${key}`)),
      ]),
    ],
  );
  function patchClaim(patch: Partial<ReadingClaim>) {
    onChange({
      ...guide,
      claims: guide.claims.map((item) => (item.id === claim?.id ? { ...item, ...patch } : item)),
    });
  }
  function patchNote(note: ArgumentNote, patch: Partial<ArgumentNote>) {
    onChange({
      ...guide,
      argumentNotes: notes.map((item) => (item.id === note.id ? { ...item, ...patch } : item)),
    });
  }
  function patchComparison(row: FrameworkComparison, patch: Partial<FrameworkComparison>) {
    onChange({
      ...guide,
      frameworkComparisons: comparisons.map((item) =>
        item.id === row.id ? { ...item, ...patch } : item,
      ),
    });
  }
  function attribution(
    value: FrameworkAttribution,
    label: string,
    change: (value: FrameworkAttribution) => void,
  ) {
    return (
      <select
        aria-label={`${label}的判断性质`}
        className={`framework-attribution attribution-${value}`}
        value={value}
        disabled={disabled}
        onChange={(e) => change(e.target.value as FrameworkAttribution)}
      >
        {Object.entries(FRAMEWORK_ATTRIBUTIONS).map(([key, label]) => (
          <option value={key} key={key}>
            {label}
          </option>
        ))}
      </select>
    );
  }
  function ownership(
    value: string | undefined,
    label: string,
    change: (value: string | undefined) => void,
  ) {
    return (
      <label>
        归属论点
        <select
          aria-label={`${label}的归属论点`}
          value={value || ''}
          disabled={disabled}
          onChange={(e) => change(e.target.value || undefined)}
        >
          <option value="">全文补充 · 尚未归属</option>
          {guide.claims.map((item) => (
            <option value={item.id} key={item.id}>
              {item.title}
            </option>
          ))}
        </select>
      </label>
    );
  }
  function refs(items: ReadingSource[]) {
    return (
      <span className="argument-source-refs">
        {appendSources([], items).map((source, index) => {
          const number =
            originals.findIndex((item) => JSON.stringify(item) === JSON.stringify(source)) + 1;
          return (
            <button
              key={index}
              className="reading-link"
              onClick={() => onOpenSource(source)}
              aria-label={`定位原文 · PDF 第 ${source.page} 页`}
            >
              原文{number || ''} · p.{source.page} ↗
            </button>
          );
        })}
      </span>
    );
  }
  function noteCard(note: ArgumentNote, unassigned = false) {
    const label = ARGUMENT_NOTE_KINDS[note.kind];
    const sources = linked(`argument-note:${note.id}`);
    return (
      <article
        className={`argument-piece argument-note note-${note.kind}`}
        key={note.id}
        aria-label={`${label}：${note.text.slice(0, 30) || '待补充'}`}
      >
        <div className="argument-piece-label">
          <strong>{label}</strong>
          <span className={`argument-attribution attribution-${note.attribution}`}>
            {FRAMEWORK_ATTRIBUTIONS[note.attribution]}
          </span>
        </div>
        <p>{note.text || '写下这条补充如何支持、限定或检验当前论点。'}</p>
        {refs(sources)}
        {unassigned &&
          sources.map((source, index) => (
            <ReadingSourcePreview key={index} source={source} pdf={pdf} onOpen={onOpenSource} />
          ))}
        <details open={editing === note.id || undefined} className="argument-edit">
          <summary>编辑这条补充</summary>
          <textarea
            aria-label={`${label}内容`}
            autoFocus={editing === note.id}
            value={note.text}
            disabled={disabled}
            onChange={(e) => patchNote(note, { text: e.target.value })}
          />
          {attribution(note.attribution, label, (value) => patchNote(note, { attribution: value }))}
          {ownership(note.claimId, label, (value) => patchNote(note, { claimId: value }))}
          {sourceLinks(`argument-note:${note.id}`, [], label)}
          <button
            className="reading-link"
            disabled={disabled}
            onClick={() =>
              onChange({
                ...guide,
                argumentNotes: notes.filter((item) => item.id !== note.id),
                sources: Object.fromEntries(
                  Object.entries(guide.sources || {}).filter(
                    ([key]) => key !== `argument-note:${note.id}`,
                  ),
                ),
              })
            }
          >
            移除这条补充
          </button>
        </details>
      </article>
    );
  }
  function comparisonCard(row: FrameworkComparison, unassigned = false) {
    const label = row.dimension || '未命名比较';
    const sources = [
      ...linked(`framework-compare:${row.id}`),
      ...COMPARISON_FIELDS.flatMap(({ key }) => linked(`framework-compare:${row.id}:${key}`)),
    ];
    return (
      <article
        className="argument-piece argument-comparison"
        key={row.id}
        aria-label={`${label}的比较`}
      >
        <div className="argument-piece-label">
          <strong>比较 · {label}</strong>
          <span className={`argument-attribution attribution-${row.attribution}`}>
            {FRAMEWORK_ATTRIBUTIONS[row.attribution]}
          </span>
        </div>
        <dl className="argument-compare-pair">
          <div>
            <dt>对照</dt>
            <dd>{row.baseline || '待补充'}</dd>
          </div>
          <div>
            <dt>本文</dt>
            <dd>{row.proposal || '待补充'}</dd>
          </div>
        </dl>
        <p>
          <strong>比较条件：</strong>
          {row.conditions || '尚未核对可比条件。'}
        </p>
        <p>
          <strong>由此可见：</strong>
          {row.judgement || '尚未记录这项比较能支持什么判断。'}
        </p>
        {refs(sources)}
        {unassigned &&
          appendSources([], sources).map((source, index) => (
            <ReadingSourcePreview key={index} source={source} pdf={pdf} onOpen={onOpenSource} />
          ))}
        <details className="argument-edit" open={editing === row.id || undefined}>
          <summary>编辑这项比较</summary>
          <label>
            比较维度
            <input
              aria-label="比较维度"
              autoFocus={editing === row.id}
              value={row.dimension}
              disabled={disabled}
              onChange={(e) => patchComparison(row, { dimension: e.target.value })}
            />
          </label>
          {sourceLinks(`framework-compare:${row.id}`, [], '比较依据')}
          {COMPARISON_FIELDS.map(({ key, label: field, hint }) => (
            <div key={key}>
              <label>
                {field}
                <textarea
                  aria-label={`${label} · ${field}`}
                  placeholder={hint}
                  value={row[key]}
                  disabled={disabled}
                  onChange={(e) => patchComparison(row, { [key]: e.target.value })}
                />
              </label>
              {sourceLinks(`framework-compare:${row.id}:${key}`, [], `${label} · ${field}`)}
            </div>
          ))}
          {attribution(row.attribution, label, (value) =>
            patchComparison(row, { attribution: value }),
          )}
          {ownership(row.claimId, label, (value) => patchComparison(row, { claimId: value }))}
          <button
            className="reading-link"
            disabled={disabled}
            onClick={() =>
              onChange({
                ...guide,
                frameworkComparisons: comparisons.filter((item) => item.id !== row.id),
                sources: Object.fromEntries(
                  Object.entries(guide.sources || {}).filter(
                    ([key]) =>
                      key !== `framework-compare:${row.id}` &&
                      !key.startsWith(`framework-compare:${row.id}:`),
                  ),
                ),
              })
            }
          >
            移除这项比较
          </button>
        </details>
      </article>
    );
  }
  return (
    <section className="framework-review" aria-label="围绕论点组织的框架">
      <details className="framework-overview">
        <summary>研究问题与全文概括</summary>
        {FRAMEWORK_FIELDS.map(({ key, label, hint }) => (
          <div key={key}>
            <label>
              {label}
              <textarea
                aria-label={label}
                value={guide.framework[key]}
                placeholder={hint}
                disabled={disabled}
                onChange={(e) =>
                  onChange({ ...guide, framework: { ...guide.framework, [key]: e.target.value } })
                }
              />
            </label>
            {sourceLinks(`framework:${key}`, [], label)}
          </div>
        ))}
      </details>
      {claim ? (
        <article className="framework-argument" aria-label={`论证：${claim.title}`}>
          <div className="argument-heading">
            <span>论点 {String(guide.claims.indexOf(claim) + 1).padStart(2, '0')}</span>
            <h3>{claim.title}</h3>
          </div>
          <p className="argument-statement">
            {claim.statement || '先用完整的一句话表达这个论点。'}
          </p>
          {refs(linked(`claim:${claim.id}:statement`, [claim.source]))}
          <details className="argument-edit">
            <summary>编辑论点与出处</summary>
            <label>
              论点标题
              <input
                aria-label="框架论点标题"
                value={claim.title}
                disabled={disabled}
                onChange={(e) => patchClaim({ title: e.target.value })}
              />
            </label>
            <label>
              完整主张
              <textarea
                aria-label="框架论点主张"
                value={claim.statement}
                disabled={disabled}
                onChange={(e) => patchClaim({ statement: e.target.value })}
              />
            </label>
            {sourceLinks(`claim:${claim.id}:statement`, [claim.source], '论点主张')}
          </details>
          {evidence.map((edge) => {
            const nodeTitle = (id: string) =>
              id === 'claim' ? '本论点' : graphNodeTitle(guide, claim, id);
            const sources = edge.id.startsWith('base:')
              ? linked(`relation:${claim.id}:${edge.id.slice(5)}`, edge.sources)
              : edge.sources || [];
            return (
              <div className="argument-piece argument-evidence" key={edge.id}>
                <div className="argument-piece-label">
                  <strong>
                    {nodeTitle(edge.from)} · {RELATIONS[edge.kind]}
                    {edge.to !== 'claim' ? ` · ${nodeTitle(edge.to)}` : ''}
                  </strong>
                </div>
                <p>{edge.explanation || '尚未说明这条关系如何参与论证。'}</p>
                {refs(sources)}
              </div>
            );
          })}
          {activeComparisons.map((row) => comparisonCard(row))}
          {activeNotes.map((note) => noteCard(note))}
          {!evidence.length && !activeNotes.length && !activeComparisons.length && (
            <p className="reading-empty">给这个论点补上依据、比较或限定条件；按论证需要组合。</p>
          )}
          <div className="argument-add">
            <select
              aria-label="补充论证的类型"
              value={noteKind}
              onChange={(e) => setNoteKind(e.target.value as ArgumentNote['kind'])}
              disabled={disabled}
            >
              {Object.entries(ARGUMENT_NOTE_KINDS).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
            <button
              disabled={disabled}
              onClick={() => {
                const note: ArgumentNote = {
                  id: crypto.randomUUID(),
                  claimId: claim.id,
                  kind: noteKind,
                  text: '',
                  attribution: 'question',
                };
                onChange({ ...guide, argumentNotes: [...notes, note] });
                setEditing(note.id);
              }}
            >
              ＋ 补充论证
            </button>
            <button
              disabled={disabled}
              onClick={() => {
                const row = { ...blankFrameworkComparison(), claimId: claim.id };
                onChange({ ...guide, frameworkComparisons: [...comparisons, row] });
                setEditing(row.id);
              }}
            >
              ＋ 添加比较
            </button>
          </div>
          <button className="reading-next" onClick={onExplore}>
            展开这个论点的关系图 <span>→</span>
          </button>
          <div className="argument-originals">
            <h4>本论点引用的原文</h4>
            {originals.map((source, index) => (
              <div className="argument-original" key={index}>
                <strong>原文 {index + 1}</strong>
                <ReadingSourcePreview source={source} pdf={pdf} onOpen={onOpenSource} />
              </div>
            ))}
          </div>
        </article>
      ) : (
        <div className="reading-empty">
          <p>以一个完整论点开始，再组合它的依据、比较和边界。</p>
          <button onClick={onAddClaim} disabled={disabled}>
            ＋ 添加论点
          </button>
        </div>
      )}
      {!!(unassignedNotes.length || unassignedComparisons.length) && (
        <details className="framework-unassigned">
          <summary>
            全文补充 · {unassignedNotes.length + unassignedComparisons.length} 条尚未归属论点
          </summary>
          {unassignedNotes.map((note) => noteCard(note, true))}
          {unassignedComparisons.map((row) => comparisonCard(row, true))}
        </details>
      )}
    </section>
  );
}
