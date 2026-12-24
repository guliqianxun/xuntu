import type { ProblemSeverity } from '../critique/critique';
import type { ReviewCandidate } from '../critique/review';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import {
  coalesceDisplayRects,
  viewportRect,
  type FixedAnchor,
  type mergeAnnotationDraft,
  type NativeAnnotation,
  type PdfRect,
  type ViewportTransform,
} from './paper-reader-state';

/** Saved highlights, a fixed historical anchor and the focused material box of one page. */
export function PdfPageMarks({
  visible,
  selectedId,
  historical,
  materialFocus,
  reboxingHere,
  pageNumber,
  viewport,
  annotationRects,
  problems,
  candidates,
}: {
  /** Highlight id → 朱批 severity, drawn as a vermilion line under the highlight. */
  problems?: ReadonlyMap<string, ProblemSeverity>;
  /** 审读 candidates still waiting: a dashed vermilion bar beside the block they point at. */
  candidates?: ReviewCandidate[];
  visible: NativeAnnotation[];
  selectedId: string | null;
  historical: FixedAnchor | null;
  materialFocus: { id: string; page: number; rects: PdfRect[] } | null;
  reboxingHere: boolean;
  pageNumber: number;
  viewport: ViewportTransform;
  annotationRects: (annotation: NativeAnnotation | FixedAnchor, pageNumber: number) => PdfRect[];
}) {
  return (
    <div className="paper-reader-highlights" aria-hidden="true">
      {visible.flatMap((annotation) => {
        const rawRects = annotationRects(annotation, pageNumber);
        const displayRects =
          annotation.type === 'image' ? rawRects : coalesceDisplayRects(rawRects);
        const severity = problems?.get(annotation.id);
        return displayRects.flatMap((rect, index) => [
          <div
            key={`${annotation.id}:${index}`}
            className={`pdf-mark ${annotation.type === 'image' ? 'region' : ''} ${annotation.id === selectedId ? 'selected' : ''}`}
            style={{
              ...viewportRect(rect, viewport),
              backgroundColor:
                annotation.type === 'image' ? `${annotation.color}20` : annotation.color,
              color: annotation.color,
            }}
          />,
          // Outside .pdf-mark, whose translucency would wash the vermilion out.
          severity && (
            <div
              key={`${annotation.id}:${index}:zhu`}
              className={`pdf-zhu is-${severity}`}
              style={viewportRect(rect, viewport)}
            />
          ),
        ]);
      })}
      {candidates?.flatMap((candidate) => {
        const position = candidate.source.position;
        return position?.pageIndex === pageNumber - 1
          ? (position.rects ?? []).map((rect, index) => (
              <div
                key={`candidate:${candidate.id}:${index}`}
                className="pdf-zhu-candidate"
                style={viewportRect(rect, viewport)}
              />
            ))
          : [];
      })}
      {historical &&
        coalesceDisplayRects(annotationRects(historical, pageNumber)).map((rect, index) => (
          <div
            key={`history:${index}`}
            className="pdf-mark historical"
            style={viewportRect(rect, viewport)}
          />
        ))}
      {!selectedId &&
        !historical &&
        !reboxingHere &&
        materialFocus &&
        materialFocus.page === pageNumber &&
        materialFocus.rects.map((rect, index) => (
          <div
            key={`material:${materialFocus.id}:${index}`}
            className="pdf-mark material-focus"
            style={viewportRect(rect, viewport)}
          />
        ))}
    </div>
  );
}

export function filterAnnotations(annotations: NativeAnnotation[], filter: string) {
  return filter === 'all'
    ? annotations
    : filter === 'commented'
      ? annotations.filter((item) => Boolean(item.comment?.trim()))
      : filter === 'region'
        ? annotations.filter((item) => item.type === 'image')
        : annotations.filter((item) => item.color.toLowerCase() === filter);
}

/** Chips that narrow the sidebar list by colour, comment or region; see filterAnnotations. */
export function AnnotationFilterBar({
  annotations,
  filter,
  onFilterChange,
}: {
  annotations: NativeAnnotation[];
  filter: string;
  onFilterChange: (filter: string) => void;
}) {
  if (!annotations.length) return null;
  return (
    <div className="annotations-filter-bar" role="group" aria-label="按类型或颜色筛选标注">
      <button
        type="button"
        className="annotations-filter-chip"
        aria-pressed={filter === 'all'}
        onClick={() => onFilterChange('all')}
      >
        全部 {annotations.length}
      </button>
      {HIGHLIGHT_COLORS.map(({ label, color }) => {
        const count = annotations.filter((item) => item.color.toLowerCase() === color).length;
        if (!count) return null;
        return (
          <button
            key={color}
            type="button"
            className="annotations-filter-chip"
            aria-pressed={filter === color}
            title={`筛选${label}标注`}
            onClick={() => onFilterChange(filter === color ? 'all' : color)}
          >
            <span
              className="annotations-color-dot"
              style={{ backgroundColor: color }}
              aria-hidden="true"
            />
            {count}
          </button>
        );
      })}
      {annotations.some((item) => Boolean(item.comment?.trim())) && (
        <button
          type="button"
          className="annotations-filter-chip"
          aria-pressed={filter === 'commented'}
          onClick={() => onFilterChange(filter === 'commented' ? 'all' : 'commented')}
        >
          有批注
        </button>
      )}
      {annotations.some((item) => item.type === 'image') && (
        <button
          type="button"
          className="annotations-filter-chip"
          aria-pressed={filter === 'region'}
          onClick={() => onFilterChange(filter === 'region' ? 'all' : 'region')}
        >
          框选区
        </button>
      )}
    </div>
  );
}

/** Per-highlight choice between the server revision and the local draft after a 409. */
export function AnnotationConflictPanel({
  comparison,
  choices,
  busy,
  onChoose,
  onConfirm,
}: {
  comparison: ReturnType<typeof mergeAnnotationDraft>;
  choices: Record<string, 'local' | 'current'>;
  busy: boolean;
  onChoose: (id: string, choice: 'local' | 'current') => void;
  onConfirm: () => void;
}) {
  return (
    <section className="annotation-conflicts" aria-label="标注版本比较">
      <h3>比较当前标注与本地草稿</h3>
      <p>不同高亮的修改会合并；同一高亮及其实体信息作为一组选择。确认后仍需保存。</p>
      {comparison.conflicts.map((item) => (
        <fieldset key={item.id} disabled={busy}>
          <legend>冲突高亮 {item.id}</legend>
          <div>
            <p>服务器：{item.current?.annotation.text || '已删除 / 无文字'}</p>
            <p>我的草稿：{item.local?.annotation.text || '已删除 / 无文字'}</p>
          </div>
          <details>
            <summary>比较位置与实体信息</summary>
            <pre>{JSON.stringify({ current: item.current, draft: item.local }, null, 2)}</pre>
          </details>
          <select
            aria-label={`保留高亮 ${item.id}`}
            value={choices[item.id] || ''}
            onChange={(event) => onChoose(item.id, event.target.value as 'local' | 'current')}
          >
            <option value="">请选择</option>
            <option value="current">服务器当前版本</option>
            <option value="local">我的草稿</option>
          </select>
        </fieldset>
      ))}
      {!comparison.conflicts.length && <p>没有尚未处理的同项冲突。</p>}
      <button
        className="button"
        disabled={busy || !!comparison.conflicts.length}
        onClick={onConfirm}
      >
        确认合并
      </button>
    </section>
  );
}

/** Shortcuts from the selected annotation into the synthesis tabs. */
export function AnnotationSynthesisBridge({
  disabled,
  onPromoteToClaim,
  onOpenTab,
  onSendToCanvas,
}: {
  disabled: boolean;
  onPromoteToClaim: () => void;
  onOpenTab: (tab: 'framework' | 'relations') => void;
  /** 「送入专题画布…」 (#54). */
  onSendToCanvas?: (from: Element) => void;
}) {
  return (
    <div className="annotation-synthesis-bridge">
      <strong>用这条标注整理论点</strong>
      <div className="annotation-synthesis-actions">
        <button
          type="button"
          className="button small"
          disabled={disabled}
          onClick={onPromoteToClaim}
        >
          升格为论点
        </button>
        <button type="button" className="button small" onClick={() => onOpenTab('framework')}>
          关联到框架
        </button>
        {onSendToCanvas && (
          <button
            type="button"
            className="button small"
            onClick={(event) => onSendToCanvas(event.currentTarget)}
          >
            送入专题画布…
          </button>
        )}
        <button type="button" className="button small" onClick={() => onOpenTab('relations')}>
          放入关系图
        </button>
      </div>
    </div>
  );
}
