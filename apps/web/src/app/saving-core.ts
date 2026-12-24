/**
 * Saving what a reader changes while the page goes on (#80): the rules, for any kind of content.
 * This half knows neither the browser (`saving.ts`: timers and page events) nor what is saved
 * (a `Kind` of content says how it falls into regions and what one save sends).
 *
 * Three layers, each a map of regions:
 * - `base`: the server's copy as last taken in, always whole. Without it nothing can be changed.
 * - `sent`: the save on its way, as it was sent. One at a time.
 * - `local`: what is on the screen.
 *
 * Whether a save was written is never guessed from the content. The page numbers its saves and the
 * server keeps a receipt; a save whose answer did not come is asked about before anything else is
 * sent or read. An answer replaces `base`; a row the reader has not touched since becomes the
 * server's, one they have stays theirs unless it was also changed elsewhere, and then they are told.
 * The reader's words are not replaced while nobody is there to be told (`watched`).
 */

export type Regions<R> = ReadonlyMap<string, R>;

export type Kind<R> = {
  /** Whether two rows say the same, leaving out what is the server's own. */
  same(a: R, b: R): boolean;
  /** When the server wrote this row. */
  stamp(row: R): number | undefined;
  /** Whether this row shows among `all`: one may be kept that hangs on what is not there. */
  shows(row: R, all: Regions<R>): boolean;
  /** What takes `base` to `view`, and the keys it carries; null when nothing does. */
  request(base: Regions<R>, view: Regions<R>): { body: object; keys: string[] } | null;
};

export type Answer<R> = {
  server: Regions<R>;
  /** When the save was written; null when it was not, and will not be. */
  at: number | null;
  /** Rows of it the server left alone, being changed or gone elsewhere. */
  skipped: ReadonlySet<string>;
};

export type Wire<R> = {
  read(): Promise<Regions<R>>;
  patch(page: string, n: number, body: object, leaving: boolean): Promise<Answer<R>>;
  settle(page: string, n: number): Promise<Answer<R>>;
};

/** No answer: the server may or may not have got it. */
export class Unreached extends Error {}

/** The server answered no. `rows`: why, for each region it named. */
export class Refused extends Error {
  readonly status: number;
  readonly rows: ReadonlyMap<string, string>;
  constructor(message: string, status: number, rows: ReadonlyMap<string, string> = new Map()) {
    super(message);
    this.status = status;
    this.rows = rows;
  }
}

/** Statuses that say "not like this". Any other says nothing about the content: try again. */
const NOT_LIKE_THIS = [400, 413, 422];

export type SavingState = 'saved' | 'pending' | 'saving' | 'offline' | 'refused' | 'gone';

/** What came from elsewhere, by region. */
export type News = {
  changed: string[];
  deleted: string[];
  /** Deleted here, and just changed elsewhere: they stay. */
  undeleted: string[];
  /** Changed here, and no longer to be seen: what they hang on was deleted elsewhere. */
  hidden: string[];
  /** Something on the screen is not as the reader left it. */
  external: boolean;
};

type Sent<R> = {
  page: string;
  n: number;
  view: Regions<R>;
  keys: ReadonlySet<string>;
  /** The server was asked what became of it. It closes a number it has not got, so from then on
   *  this save cannot be sent once more. */
  asked: boolean;
};

/** One request of a closing page. */
type Parting<R> = Pick<Sent<R>, 'n' | 'view' | 'keys'> & { body: object };

type Taken<R> = {
  base: Regions<R>;
  /** What the save out was sent as, or `base` when it was not written. */
  view: Regions<R>;
  local: Regions<R>;
  server: Regions<R>;
  at?: number | null;
  keys?: ReadonlySet<string>;
  skipped?: ReadonlySet<string>;
};

/** One server copy taken in, region by region. */
export function takeIn<R>(
  kind: Kind<R>,
  { base, view, local, server, at = null, skipped }: Taken<R>,
): { local: Map<string, R> } & News {
  const eq = (a?: R, b?: R) => (a && b ? a === b || kind.same(a, b) : !a && !b);
  const next = new Map<string, R>();
  const changed: string[] = [];
  const deleted: string[] = [];
  const undeleted: string[] = [];
  const moved: string[] = [];
  for (const key of new Set([...server.keys(), ...local.keys(), ...view.keys(), ...base.keys()])) {
    const was = base.get(key);
    const mine = local.get(key);
    const theirs = server.get(key);
    const asSent = skipped?.has(key) ? was : view.get(key); // skipped: left alone by the server
    // My own row, as the server put it right: a title filled in, spaces taken off. A save writes the
    // rows it names and no others, so its time is on those alone.
    const wrote = at !== null && theirs && kind.stamp(theirs) === at;
    let out: R | undefined;
    if (eq(mine, asSent))
      out = theirs; // nothing of the reader's
    else if (eq(theirs, asSent) || eq(theirs, was) || wrote)
      out = mine; // what they started from
    else if (eq(mine, theirs))
      out = theirs; // both did the same
    else {
      out = theirs;
      (!theirs ? deleted : mine ? changed : undeleted).push(key);
    }
    if (!eq(out, mine)) moved.push(key);
    if (out) next.set(key, out);
  }
  // What does not show is not on the screen: that it changed is no news.
  const seen = (all: Regions<R>) => (key: string) => {
    const row = all.get(key);
    return row !== undefined && kind.shows(row, all);
  };
  const external = moved.some(seen(local)) || moved.some(seen(next));
  const hidden = [...local.keys()].filter(
    (key) =>
      !eq(local.get(key), base.get(key)) && seen(local)(key) && next.has(key) && !seen(next)(key),
  );
  return { local: next, changed, deleted, undeleted, hidden, external };
}

export class Saving<R> {
  base: Regions<R> | null = null;
  local: Regions<R> | null = null;
  state: SavingState = 'saved';
  /** What the server said when it last refused something. */
  reason = '';
  /** What there is to tell the reader; whoever tells it takes it out. */
  readonly news: News[] = [];
  /** Regions the server refused, as they were, and why. They wait for the reader to change them. */
  readonly refused = new Map<string, { row: R | undefined; why: string }>();
  /** The latest time a save of this page changed anything. */
  at = 0;
  /** While the reader drags something, what comes from elsewhere waits. */
  held = false;
  /** Someone sees what is told: the page is open, and in view. */
  watched = true;
  /** A conflict came up with nobody there. Everything stays as it is until someone looks. */
  waiting = false;
  /** The page is on its way out. */
  going = false;
  /** Called when a save sets out, and when it is over. */
  onStart: () => void = () => {};
  onEnd: () => void = () => {};

  sent: Sent<R> | null = null;
  page: string;
  private n = 0;
  private running: Promise<void> | null = null;
  /** Goes up when the page is put away or taken out again: older answers are not waited for. */
  private life = 0;
  /** Goes up with every save and every copy taken in: a read asked for before that is too old. */
  private turn = 0;
  private readonly kind: Kind<R>;
  private readonly wire: Wire<R>;

  /** `newPage`: a name no other page has, now or ever. It is kept in this object and nowhere else. */
  constructor(kind: Kind<R>, wire: Wire<R>, newPage: () => string) {
    this.kind = kind;
    this.wire = wire;
    this.page = newPage();
  }

  async open() {
    this.base = this.local = await this.wire.read();
    this.turn += 1;
    this.mark();
  }

  change(update: (now: Regions<R>) => Regions<R>) {
    if (!this.local) return;
    this.local = update(this.local);
    this.mark();
  }

  private eq(a?: R, b?: R) {
    return a && b ? a === b || this.kind.same(a, b) : !a && !b;
  }

  /** What the server is to have: the screen, less the refused rows. */
  private target(base: Regions<R>, local: Regions<R>): Regions<R> {
    for (const [key, { row }] of this.refused) {
      if (!this.eq(local.get(key), row)) this.refused.delete(key);
    }
    return this.without(this.refused.keys(), base, local);
  }

  /** `local` with these rows as they are in `base`. */
  private without(rows: Iterable<string>, base: Regions<R>, local: Regions<R>): Regions<R> {
    const target = new Map(local);
    for (const key of rows) {
      const was = base.get(key);
      if (was) target.set(key, was);
      else target.delete(key);
    }
    return target;
  }

  /** There is something to send. */
  pending(): boolean {
    const { base, local } = this;
    return Boolean(base && local && this.kind.request(base, this.target(base, local)));
  }

  private mark() {
    const open = this.sent !== null || this.pending();
    if (this.state === 'gone' || (open && this.state === 'offline')) return;
    this.state = open ? 'pending' : this.refused.size ? 'refused' : 'saved';
  }

  /** False: it would replace the reader's words with nobody there to be told. All stays as it is. */
  private fold(taken: Taken<R>): boolean {
    const { server, at, keys, skipped } = taken;
    const { local, ...news } = takeIn(this.kind, taken);
    const { changed, deleted, undeleted, hidden } = news;
    const told = changed.length + deleted.length + undeleted.length + hidden.length > 0;
    if (told && !this.watched) {
      this.waiting = true;
      return false;
    }
    this.local = local;
    if (at && keys) {
      // Written; but one that met nothing but conflicts changed nothing, and the list knows.
      const did = (key: string) => {
        const row = server.get(key);
        return row ? this.kind.stamp(row) === at : taken.base.has(key) && !skipped?.has(key);
      };
      if ([...keys].some(did)) this.at = Math.max(this.at, at);
    }
    this.base = server;
    this.turn += 1;
    if (news.external) this.refused.clear(); // room may have been made: they are tried once more
    if (told || news.external) this.news.push(news);
    return true;
  }

  /** Sends until nothing is left to send. One run at a time; a second call joins the first. */
  flush(): Promise<void> {
    if (!this.running) {
      const run = this.run(this.life).finally(() => {
        if (this.running !== run) return;
        this.running = null;
        this.onEnd();
      });
      this.running = run;
    }
    return this.running;
  }

  private async run(life: number): Promise<void> {
    const mine = <T>(answer: T): T => {
      if (life !== this.life) throw new Unreached();
      return answer;
    };
    // Gone: there is nowhere to save to, and a save that found nothing to send would say "saved".
    if (!this.base || !this.local || this.waiting || this.going || this.state === 'gone') return;
    try {
      if (this.sent) {
        const { page, n } = this.sent;
        this.sent.asked = true;
        const known = await this.told(this.wire.settle(page, n).then(mine));
        if (!known) return;
      }
      for (;;) {
        const base = this.base;
        const view = this.target(base, this.local);
        const request = this.kind.request(base, view);
        if (!request) break;
        this.n += 1;
        const keys = new Set(request.keys);
        this.sent = { page: this.page, n: this.n, view, keys, asked: false };
        this.turn += 1;
        this.state = 'saving';
        this.onStart();
        try {
          const answer = this.wire.patch(this.page, this.n, request.body, false).then(mine);
          if (!(await this.told(answer))) return;
        } catch (failure) {
          if (life !== this.life || !(failure instanceof Refused)) throw failure;
          if (!NOT_LIKE_THIS.includes(failure.status)) throw failure;
          this.sent = null; // nothing of it was written
          this.reason = failure.message;
          const named = [...failure.rows.keys()].filter(
            (key) => !this.eq(view.get(key), base.get(key)),
          );
          // Named nothing it was sent: all of it is refused, or it would be sent for ever.
          for (const key of named.length ? named : request.keys) {
            const why = failure.rows.get(key) ?? failure.message;
            this.refused.set(key, { row: view.get(key), why });
          }
        }
      }
      this.state = 'pending';
      this.mark();
    } catch (failure) {
      if (!(failure instanceof Unreached || failure instanceof Refused)) throw failure;
      if (life !== this.life) return;
      const gone = failure instanceof Refused && failure.status === 404;
      if (gone) this.reason = failure.message;
      this.state = gone ? 'gone' : 'offline';
    }
  }

  /**
   * What became of the save out is taken in; false when it has to wait for someone to look. An
   * answer the server cannot give (409: this page saved since) cannot come, there being one save
   * out at a time; it is taken for no answer, and asked again.
   */
  private async told(answer: Promise<Answer<R>>): Promise<boolean> {
    const said = await answer;
    const { base, local, sent } = this.outstanding();
    const view = said.at === null ? base : sent.view;
    if (!this.fold({ ...said, base, local, view, keys: sent.keys })) {
      this.state = 'pending';
      return false;
    }
    this.sent = null;
    return true;
  }

  private outstanding() {
    const { base, local, sent } = this;
    if (!base || !local || !sent) throw new Error('an answer to nothing');
    return { base, local, sent };
  }

  /**
   * The server's copy read again: back in view, in focus, changed elsewhere. A save nobody answered
   * is asked about first, and that answer brings the copy along. True: what is here now was read
   * after this was called.
   */
  async refresh(): Promise<boolean> {
    if (!this.base || this.held || this.running || this.going || this.waiting) return false;
    if (this.state === 'gone') return false; // nothing to read either
    if (this.sent || this.state === 'offline') {
      const { turn } = this;
      await this.flush();
      return this.turn !== turn && this.sent === null && this.state !== 'offline';
    }
    const { turn } = this;
    try {
      const server = await this.wire.read();
      if (turn !== this.turn || this.held || this.going || !this.base || !this.local) return false;
      if (!this.fold({ base: this.base, view: this.base, local: this.local, server })) return false;
      this.mark();
      return true;
    } catch (failure) {
      if (failure instanceof Refused && failure.status === 404) {
        this.state = 'gone';
        this.reason = failure.message;
      }
      return false;
    }
  }

  /** The same, for something the page itself put on the server: a save out is waited for first. */
  async reread(): Promise<boolean> {
    if (this.running) await this.running;
    return this.refresh();
  }

  // --- Leaving -----------------------------------------------------------------------------------

  /**
   * What goes with a closing page, in one request, without asking the reader. Nothing out: what is
   * missing. A save out, and nothing changed since: that one once more, as it was, by its own number;
   * the receipt keeps it from being written twice. Null: nothing is missing; or something is that
   * cannot go, since what to send depends on what became of the save out (`mustAsk`).
   */
  private parting(): Parting<R> | null {
    const { base, local, sent } = this;
    if (!base || !local || this.state === 'gone') return null;
    const now = this.target(base, local);
    if (sent && (sent.asked || this.kind.request(sent.view, now))) return null;
    const view = sent ? sent.view : now;
    const missing = this.kind.request(base, view);
    const n = sent ? sent.n : this.n + 1;
    return missing && { body: missing.body, keys: new Set(missing.keys), view, n };
  }

  /** Something is not saved that does not go with the page by itself, however large. */
  mustAsk(): boolean {
    if (this.state === 'gone') return false; // there is nowhere to save it
    if (this.refused.size || this.waiting) return true;
    return this.parting() ? this.state === 'offline' : this.sent !== null;
  }

  /** What goes with the closing page, in bytes. The browser's limit is for all of them together. */
  partingBytes(): number {
    const last = this.parting();
    return last ? new TextEncoder().encode(JSON.stringify(last.body)).length : 0;
  }

  /** The page goes: what goes with it by itself goes, nothing else, whether it may come back or
   *  not (the reader was asked about the rest). Nothing is waited for from here on. */
  hide() {
    const last = this.parting();
    this.going = true;
    this.watched = false;
    if (!last) return;
    this.putAway();
    const { body, ...sent } = last;
    this.n = sent.n;
    this.sent = { ...sent, page: this.page, asked: false };
    void this.wire.patch(this.page, sent.n, body, true).catch(() => {});
  }

  /** Taken out of the back/forward cache: what was out is asked about, not waited for. */
  show() {
    this.going = false;
    this.putAway();
    if (this.state === 'saving') this.state = 'pending';
  }

  private putAway() {
    this.life += 1;
    this.running = null;
    this.turn += 1;
  }

  /** Whether someone sees what is told. */
  watch(on: boolean) {
    this.watched = on;
    if (on) this.waiting = false;
  }

  /**
   * Left inside the app: sent until nothing is in hand, one try when the server cannot be reached.
   * A field that commits as it goes may come after a run has looked: it goes too.
   */
  async leave(): Promise<void> {
    this.watched = false;
    const more = () => this.running !== null || this.state === 'pending';
    do await this.flush();
    while (more() && !this.watched && !this.waiting && !this.going);
  }
}
