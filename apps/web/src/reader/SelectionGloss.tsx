import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import type { Gloss, LookupResult, Pending, ShowHit } from './selection-gloss';

/** 紫色「解释」: the colour a kept gloss is saved in. */
export const GLOSS_COLOR = HIGHLIGHT_COLORS[4].color;

type GlossActions = {
  /** 查 one of the words the translation named. */
  onLookupTerm: (term: string) => void;
  onJump: ShowHit;
};

function Status({ pending, loading }: { pending: Pending<unknown>; loading: string }) {
  if (pending.status === 'loading') {
    return (
      <p className="selection-gloss-status" role="status">
        {loading}
      </p>
    );
  }
  if (pending.status === 'error') {
    return (
      <p className="selection-gloss-status is-error" role="alert">
        {pending.message}
      </p>
    );
  }
  return null;
}

const whereOf = (hit: { page: number | null; block_id: string | null }) =>
  hit.page ? `p.${hit.page}` : hit.block_id || '';

/** 查 · 本地: this document, the rest of the library, and the reader's earlier notes. */
function LookupBody({ result, onJump }: { result: LookupResult; onJump: ShowHit }) {
  const empty = !result.here_count && !result.library.length && !result.kept.length;
  return (
    <div className="selection-gloss-lookup">
      <p className="selection-gloss-head">
        <b>{result.term}</b>
        <span>
          {result.here_indexed ? `本文 ${result.here_count} 处` : '本文还没解析，查不到正文'}
        </span>
      </p>
      {result.here.length > 0 && (
        <ul className="selection-gloss-hits">
          {result.here.map((hit, index) => (
            <li key={index}>
              <button type="button" title="跳到这一处" onClick={() => onJump(hit)}>
                <span className="selection-gloss-where">{whereOf(hit)}</span>
                {hit.snippet}
              </button>
            </li>
          ))}
        </ul>
      )}
      {result.kept.length > 0 && (
        <>
          <p className="selection-gloss-section">以前留过</p>
          <ul className="selection-gloss-hits">
            {result.kept.map((item) => (
              <li key={`${item.paper_id}:${item.highlight_id}`}>
                <button
                  type="button"
                  title={item.here ? '跳到这一处' : '打开那篇，到这一处'}
                  onClick={() => onJump(item, item.paper_id)}
                >
                  <span className="selection-gloss-where">
                    {item.here ? whereOf(item) || '本文' : item.title}
                  </span>
                  {item.comment}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      {result.library.length > 0 && (
        <>
          <p className="selection-gloss-section">本库其他文档</p>
          <ul className="selection-gloss-hits">
            {result.library.map((item) => (
              <li key={item.paper_id}>
                <button
                  type="button"
                  title="打开那篇，到这一处"
                  onClick={() => onJump(item.hits[0], item.paper_id)}
                >
                  <span className="selection-gloss-where">
                    {item.title} · {item.count} 处
                  </span>
                  {item.hits[0].snippet}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      {empty && result.here_indexed && (
        <p className="selection-gloss-status">本文和本库里都没有找到。</p>
      )}
    </div>
  );
}

/** What was asked about the selection: the translation, the words in it, and what 查 found. */
export function GlossBody({
  gloss,
  onLookupTerm,
  onJump,
}: { gloss: Gloss<unknown> } & GlossActions) {
  const { translation, lookup } = gloss;
  return (
    <>
      {translation && <Status pending={translation} loading="翻译中…" />}
      {translation?.status === 'done' && (
        <>
          <p className="selection-gloss-text">{translation.result.translation}</p>
          {translation.result.terms.length > 0 && (
            <ul className="selection-gloss-terms" aria-label="句里的词">
              {translation.result.terms.map((item) => (
                <li key={item.term}>
                  <button
                    type="button"
                    title="查这个词在本文和本库里的出处"
                    aria-pressed={lookup?.term === item.term}
                    onPointerDown={(event) => event.preventDefault()}
                    onClick={() => onLookupTerm(item.term)}
                  >
                    {item.term}
                  </button>
                  <span>{item.is_name ? '专名' : item.sense}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {lookup && <Status pending={lookup} loading={`正在查「${lookup.term}」…`} />}
      {lookup?.status === 'done' && <LookupBody result={lookup.result} onJump={onJump} />}
    </>
  );
}

type KeepProps = { keepDisabled: boolean; onKeep: () => void };

/** The result sits under the selection pill: the sidebar is closed or on another tab. */
export function PillGloss({
  gloss,
  keepDisabled,
  onKeep,
  ...actions
}: { gloss: Gloss<unknown> } & KeepProps & GlossActions) {
  return (
    <div className="selection-pill-gloss">
      {gloss.translation && <span className="selection-pill-meta">译 · 机器翻译</span>}
      <GlossBody gloss={gloss} {...actions} />
      {gloss.translation?.status === 'done' && (
        <button
          type="button"
          className="selection-pill-btn is-accent"
          title="留成紫色高亮，译文进批注（L）"
          disabled={keepDisabled}
          onPointerDown={(event) => event.preventDefault()}
          onClick={onKeep}
        >
          留
        </button>
      )}
    </div>
  );
}

/** One card at the top of the annotations tab, while that tab is the one on screen. */
export function GlossCard({
  gloss,
  keepDisabled,
  onKeep,
  onDismiss,
  ...actions
}: { gloss: Gloss<unknown>; onDismiss: () => void } & KeepProps & GlossActions) {
  return (
    <div className="selection-excerpt selection-gloss-card">
      <p className="selection-excerpt-preview" title={gloss.quote}>
        {gloss.quote}
      </p>
      <GlossBody gloss={gloss} {...actions} />
      <div className="selection-excerpt-actions">
        {gloss.translation?.status === 'done' && (
          <button
            type="button"
            className="button small primary"
            title="留成紫色高亮，译文进批注（L）"
            disabled={keepDisabled}
            onPointerDown={(event) => event.preventDefault()}
            onClick={onKeep}
          >
            留
          </button>
        )}
        {gloss.translation && <span className="selection-gloss-source">机器翻译</span>}
        <button type="button" className="text-button" onClick={onDismiss}>
          关闭
        </button>
      </div>
    </div>
  );
}
