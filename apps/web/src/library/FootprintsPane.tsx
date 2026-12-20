import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react';
import { api } from '../app/api';
import type { AppPreferences } from '../app/app-preferences';
import type { ReadingPlace } from '../reader/reading-place';
import { RecallCard } from './XunzhiRecall';
import { BrandLoadingBlock } from '../app/BrandMarks';
import { XunzhiCart } from '../app/XunzhiFigure';
import { currentLocale } from '../app/i18n';
import { loadFootprints } from '../app/useXunzhiGrowth';
import {
  arrangeShelves,
  bookEvidence,
  hoofLabel,
  nearestReadDay,
  nextReadDay,
  quotePlace,
  roadMarks,
  spines,
  weekLine,
  type Book,
  type Footprints,
  type Recall,
  type Shelf,
} from '../app/xunzhi-growth';
import { IDLE_LIMIT_MS } from '../reader/reading-time';
import { SegmentedTabs } from '../ui';
import { useLatestGate } from '../ui/async-latest';
import './footprints.css';

/** How long the cart walks when the page opens, before it stops (never with reduced motion). */
const WALK_MS = 3600;

function dayOf(iso: string): Date {
  const [y, m, d] = iso.split('-').map(Number);
  return new Date(y, m - 1, d);
}

const format = (options: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat(currentLocale(), options);

function weekRange(start: string, end: string): string {
  const day = format({ month: 'short', day: 'numeric' });
  return `${day.format(dayOf(start))} – ${day.format(dayOf(end))}`;
}

/** The whole path where a category stands alone, its own name where indented under its parent. */
function shelfName(shelf: Shelf, nested = false): string {
  if (shelf.id === null) return '未归类';
  return nested ? shelf.name : shelf.path;
}

function Road({
  data,
  shown,
  walking,
  children,
}: {
  data: Footprints;
  shown: boolean;
  walking: boolean;
  /** What is said about the road, written above it. */
  children: ReactNode;
}) {
  const month = format({ month: 'short' });
  const date = format({ month: 'long', day: 'numeric' });
  const empty = data.cart.books === 0;
  const marks = roadMarks(data.road.days, data.today, data.timed_since);
  // A hoofprint says its day and how long, once: its name, a tooltip only for the mouse (inside
  // the hidden drawing) and the line under the road, which readers skip.
  const labels = marks.map((mark, index) =>
    mark.state === 'read'
      ? hoofLabel(data.road.days[index], date.format(dayOf(mark.date)), data.timed_since)
      : undefined,
  );
  // The day tapped or reached by keyboard (its index), written under the road in place of the
  // months. The road is one Tab stop: the day picked, else the latest read; arrows move on.
  const [picked, setPicked] = useState<number | null>(null);
  const road = useRef<HTMLOListElement>(null);
  const stop = picked ?? nearestReadDay(marks, marks.length - 1);
  const focusDay = (index: number) => {
    setPicked(index);
    road.current?.querySelector<HTMLButtonElement>(`[data-day="${index}"]`)?.focus();
  };
  return (
    <div className={`footprints-road${empty ? ' is-empty' : ''}`}>
      <div className="footprints-track">
        <div className="footprints-caption">{children}</div>
        <div
          className="footprints-way"
          onClick={(event) => {
            // A tap anywhere on the road picks the read day nearest to it; Enter on a hoofprint
            // (no pointer) leaves the day as it is.
            const box = road.current?.getBoundingClientRect();
            if (event.detail === 0 || !box || box.width === 0) return;
            const at = Math.floor(((event.clientX - box.left) / box.width) * marks.length);
            const hit = nearestReadDay(marks, Math.max(0, Math.min(marks.length - 1, at)));
            if (hit !== -1) setPicked((now) => (now === hit ? null : hit));
          }}
        >
          <ol
            ref={road}
            className={`footprints-hoofs${picked !== null ? ' is-picked' : ''}`}
            aria-label="读过的日子"
            onKeyDown={(event) => {
              const from = picked ?? stop;
              const to =
                event.key === 'ArrowLeft'
                  ? nextReadDay(marks, from, -1)
                  : event.key === 'ArrowRight'
                    ? nextReadDay(marks, from, 1)
                    : event.key === 'Home'
                      ? nearestReadDay(marks, 0)
                      : event.key === 'End'
                        ? nearestReadDay(marks, marks.length - 1)
                        : -1;
              if (to === -1) return;
              event.preventDefault();
              focusDay(to);
            }}
          >
            {marks.map((mark, index) => {
              const label = labels[index];
              return (
                <li
                  key={mark.date}
                  data-state={mark.state}
                  data-step={index % 2}
                  data-tier={mark.tier}
                  aria-hidden={label ? undefined : true}
                >
                  {label && (
                    <button
                      type="button"
                      className="footprints-hoof"
                      data-day={index}
                      tabIndex={index === stop ? 0 : -1}
                      aria-label={label}
                      aria-pressed={picked === index}
                      onFocus={(event) => {
                        if (event.currentTarget.matches(':focus-visible')) setPicked(index);
                      }}
                      onBlur={(event) => {
                        // Leaving the road, not moving along it.
                        if (!road.current?.contains(event.relatedTarget as Node | null))
                          setPicked(null);
                      }}
                    >
                      <svg viewBox="0 0 10 10" focusable="false" aria-hidden="true">
                        <title>{label}</title>
                        <path d="M2 9C1 6 2 2 5 1.5C8 2 9 6 8 9L6.6 9C7 6.5 6.4 4.4 5 4.2C3.6 4.4 3 6.5 3.4 9Z" />
                      </svg>
                    </button>
                  )}
                  {mark.month !== undefined && (
                    <span className="footprints-month" aria-hidden="true">
                      {month.format(dayOf(mark.date))}
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
          {picked !== null && (
            <p className="footprints-day" aria-hidden="true">
              {labels[picked]}
            </p>
          )}
        </div>
      </div>
      {shown && (
        <div className="footprints-cart">
          <XunzhiCart
            cart={data.cart.size}
            books={spines(data.books)}
            resting={data.resting && !empty}
            walking={walking && !data.resting && !empty}
            width={300}
          />
        </div>
      )}
      <svg className="footprints-star" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M12 2.5L14 10L21.5 12L14 14L12 21.5L10 14L2.5 12L10 10Z" />
      </svg>
    </div>
  );
}

function BookRow({
  book,
  onOpen,
}: {
  book: Pick<Book, 'id' | 'title' | 'counts' | 'days'> &
    Partial<Pick<Book, 'depth' | 'last_at' | 'seconds'>>;
  onOpen: (id: string) => void;
}) {
  return (
    <li>
      {book.depth && <i className="footprints-spine" data-depth={book.depth} aria-hidden="true" />}
      <button type="button" className="footprints-paper" onClick={() => onOpen(book.id)}>
        {book.title}
      </button>
      <small>{bookEvidence(book.counts, book.days, book.seconds)}</small>
      {book.last_at !== undefined && (
        <small className="footprints-when">
          {format({ month: 'short', day: 'numeric' }).format(new Date(book.last_at * 1000))}
        </small>
      )}
    </li>
  );
}

/** The app preferences 足迹 shows and changes. */
export type FootprintPreferences = Pick<
  AppPreferences,
  'showXunzhiGrowth' | 'recallQuotes' | 'recallZotero'
>;
export const FOOTPRINT_DEFAULTS: FootprintPreferences = {
  showXunzhiGrowth: true,
  recallQuotes: true,
  recallZotero: true,
};

const quoteRef = (quote: { key: string; paper_id: string }) =>
  JSON.stringify({ key: quote.key, paper_id: quote.paper_id });

export function FootprintsPane({
  preferences,
  onPreferencesChange,
  onOpenPaper,
  onClose,
  refreshKey = 0,
}: {
  preferences: FootprintPreferences;
  onPreferencesChange: (patch: Partial<FootprintPreferences>) => void;
  onOpenPaper: (paperId: string, place?: ReadingPlace) => void;
  onClose: () => void;
  /** Bumped by the dialog's 「刷新」: read again, as after reading on another device. */
  refreshKey?: number;
}) {
  const shown = preferences.showXunzhiGrowth;
  const [recall, setRecall] = useState<Recall | null>(null);
  const [quoteIndex, setQuoteIndex] = useState(0);
  const mentioned = useRef(new Set<string>());
  // A late, older recall would show (and record as mentioned) quotes the newer one replaced.
  const gate = useLatestGate();
  const loadRecall = useCallback(() => {
    const current = gate.take();
    const params = new URLSearchParams({
      tz_offset: String(new Date().getTimezoneOffset()),
      zotero: String(preferences.recallZotero),
    });
    return api<Recall>(`/analytics/recall?${params}`)
      .then((value) => {
        if (!current()) return;
        setRecall(value);
        setQuoteIndex(0);
      })
      .catch(() => current() && setRecall(null));
  }, [gate, preferences.recallZotero]);
  useEffect(() => {
    void loadRecall();
  }, [loadRecall, refreshKey]);
  const quote =
    preferences.recallQuotes && recall?.quotes.length
      ? recall.quotes[quoteIndex % recall.quotes.length]
      : null;
  useEffect(() => {
    // Shown once: remembered, so today keeps it and later days bring others first.
    if (!quote || mentioned.current.has(quote.key)) return;
    mentioned.current.add(quote.key);
    void api('/analytics/recall/mention', { method: 'POST', body: quoteRef(quote) }).catch(
      () => undefined,
    );
  }, [quote]);
  function muteQuote() {
    if (!quote || !recall) return;
    void api('/analytics/recall/mute', { method: 'POST', body: quoteRef(quote) }).catch(
      () => undefined,
    );
    const quotes = recall.quotes.filter((item) => item.key !== quote.key);
    const counts = { ...recall.counts };
    counts[quote.zotero ? 'zotero' : 'native'] -= 1;
    setRecall({ quotes, counts });
  }
  function forgetAll() {
    const open = gate.take('forget');
    void api('/analytics/recall', { method: 'DELETE' })
      .then(() => {
        mentioned.current.clear();
        if (open()) return loadRecall(); // a closed pane reads nothing again
      })
      .catch(() => undefined);
  }
  const [data, setData] = useState<Footprints | null>(null);
  const [error, setError] = useState('');
  const [view, setView] = useState<'shelves' | 'time'>('shelves');
  const [walking, setWalking] = useState(
    () => !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches,
  );

  useEffect(() => {
    let active = true;
    loadFootprints()
      .then((value) => {
        if (!active) return;
        setData(value);
        setError('');
      })
      .catch((failure) => active && setError((failure as Error).message));
    return () => {
      active = false;
    };
  }, [refreshKey]);

  useEffect(() => {
    if (!data || !walking) return;
    const timer = window.setTimeout(() => setWalking(false), WALK_MS);
    return () => window.clearTimeout(timer);
  }, [data, walking]);

  if (error) {
    return (
      <div className="analytics-pane" role="tabpanel">
        <p className="error" role="alert">
          {error}
        </p>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="analytics-pane" role="tabpanel">
        <BrandLoadingBlock label="正在整理足迹…" />
      </div>
    );
  }

  const open = (id: string) => {
    onClose();
    onOpenPaper(id);
  };
  const byId = new Map(data.books.map((book) => [book.id, book]));
  const shelves = arrangeShelves(data);
  const recent = data.weeks.filter((item) => item.papers.length > 0);
  const empty = data.cart.books === 0;

  return (
    <div className="analytics-pane footprints-pane" role="tabpanel">
      <section className="footprints-hero" aria-label="路">
        <Road data={data} shown={shown} walking={walking}>
          {empty ? (
            <p className="footprints-status">打开一篇文献读一读，它就装上车。</p>
          ) : (
            <>
              <p className="footprints-summary">
                这 12 周读了 {data.road.read_days} 天 · 车上 {data.cart.books} 本
              </p>
              <p className="footprints-status">{weekLine(data)}</p>
            </>
          )}
        </Road>
      </section>

      {quote && recall && (
        <RecallCard
          quote={quote}
          canSwitch={recall.quotes.length > 1}
          onOpen={() => {
            onClose();
            onOpenPaper(quote.paper_id, quotePlace(quote));
          }}
          onNext={() => setQuoteIndex((index) => index + 1)}
          onMute={muteQuote}
        />
      )}

      {!empty && (
        <section className="analytics-section footprints-books">
          <div className="footprints-books-head">
            <h3>车上的书</h3>
            <SegmentedTabs
              items={[
                { id: 'shelves', label: '按分类' },
                { id: 'time', label: '按时间' },
              ]}
              value={view}
              onChange={setView}
              variant="segmented"
              aria-label="车上的书怎么排"
            />
          </div>
          {view === 'shelves' ? (
            <>
              <ol className="footprints-shelves">
                {shelves.read.map(({ shelf, depth, read }) => (
                  <li
                    key={shelf.id ?? ''}
                    className={depth > 0 ? 'is-nested' : undefined}
                    style={{ '--depth': depth } as CSSProperties}
                  >
                    <h4>
                      {shelfName(shelf, depth > 0)} · 读过 {read} / 共 {shelf.total}
                    </h4>
                    {shelf.books.length > 0 && (
                      <ul>
                        {shelf.books.map((id) => {
                          const book = byId.get(id);
                          return book ? <BookRow key={id} book={book} onOpen={open} /> : null;
                        })}
                      </ul>
                    )}
                  </li>
                ))}
              </ol>
              {shelves.unread.length > 0 && (
                <details className="footprints-unread">
                  <summary>还有 {shelves.unread.length} 个分类没有读过的</summary>
                  <ul>
                    {shelves.unread.map((shelf) => (
                      <li key={shelf.id ?? ''}>
                        {shelfName(shelf)} <small>{shelf.total} 篇</small>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          ) : (
            <ol className="footprints-weeks">
              {recent.map((item) => (
                <li key={item.start}>
                  <div className="footprints-week-head">
                    <strong>{weekRange(item.start, item.end)}</strong>
                    <small>读了 {item.read_days} 天</small>
                  </div>
                  <ul>
                    {item.papers.map((paper) => (
                      <BookRow
                        key={paper.id}
                        book={{ ...paper, depth: byId.get(paper.id)?.depth }}
                        onOpen={open}
                      />
                    ))}
                  </ul>
                </li>
              ))}
            </ol>
          )}
        </section>
      )}

      <details className="analytics-section footprints-rules">
        <summary>什么会装上车</summary>
        <ul>
          <li>
            在寻途里打开读过的文献就上车，手机和电脑上打开都算，同一篇一天记一次；高亮、笔记、评级、锁定出处、综合判断也算
          </li>
          <li>
            书脊的颜色看读得多深：只打开过，或者只有高亮和评级，是读过；写了笔记或锁定了出处是记过；写了综合判断最深
          </li>
          <li>导入、订阅入库、备份恢复、设备间同步，以及寻之起草的内容，都不算</li>
          <li>升级前的日子是按已有的时间补的：大体偏少，个别可能落在升级或编辑的那天</li>
          {data.timed_since && (
            <li>
              阅读时长从 {format({ month: 'long', day: 'numeric' }).format(dayOf(data.timed_since))}{' '}
              开始记：只算文献开着、页面在前台、
              {IDLE_LIMIT_MS / 60_000}{' '}
              分钟内有过操作的时间。从那天起蹄印越深读得越久，点一下能看到时长；在那之前的蹄印照旧
            </li>
          )}
          <li>记录不出寻途：只随备份、迁移包和设备间同步走，不进入使用统计和反馈导出</li>
        </ul>
        <label className="footprints-toggle">
          <input
            type="checkbox"
            checked={shown}
            onChange={(event) => onPreferencesChange({ showXunzhiGrowth: event.target.checked })}
          />
          <span>显示寻之和它的车</span>
        </label>
        <section className="xunzhi-memory" aria-label="它记得什么">
          <h4>它记得什么</h4>
          {recall && (
            <p>
              它现在能记起 {recall.counts.native + recall.counts.zotero} 条你写过的话（寻途里{' '}
              {recall.counts.native} 条，Zotero 带来的 {recall.counts.zotero}{' '}
              条）。它只引你写的原话，不会自己编。
            </p>
          )}
          <label className="footprints-toggle">
            <input
              type="checkbox"
              checked={preferences.recallQuotes}
              onChange={(event) => onPreferencesChange({ recallQuotes: event.target.checked })}
            />
            <span>让寻之把我写过的话带回来</span>
          </label>
          <label className="footprints-toggle">
            <input
              type="checkbox"
              checked={preferences.recallZotero}
              onChange={(event) => onPreferencesChange({ recallZotero: event.target.checked })}
            />
            <span>包括从 Zotero 导入的批注</span>
          </label>
          <div className="xunzhi-memory-clear">
            <button type="button" className="button small" onClick={forgetAll}>
              清空它的记性
            </button>
            <small>只清这台电脑上的：忘掉提过哪些、哪些不再提，不会删除任何笔记和批注。</small>
          </div>
          <p className="muted">
            它最多记 300
            条提过的话，旧的会自动忘掉；不再提的一直记着。这些只留在这台电脑上，不随备份和同步走。
          </p>
        </section>
      </details>
    </div>
  );
}
