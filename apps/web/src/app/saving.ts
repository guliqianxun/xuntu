/**
 * The browser's half of the saving layer (`saving-core.ts` has the rules): one session per thing
 * being edited, its timers, and the page's events. Sessions live outside the components, so what
 * could not be saved yet is still here, in this page, when the reader comes back to it. Nothing is
 * kept in the browser's storage: a page closed with changes it cannot send asks first.
 */
import { ApiError } from './api.ts';
import { Refused, Saving, Unreached, type Kind, type Regions, type Wire } from './saving-core.ts';

/** `Wire` as a feature writes it: plain requests, given up on `signal`. */
export type Requests<R> = {
  read(signal: AbortSignal): ReturnType<Wire<R>['read']>;
  patch(
    ...request: [...Parameters<Wire<R>['patch']>, signal: AbortSignal]
  ): ReturnType<Wire<R>['patch']>;
  settle(
    ...request: [...Parameters<Wire<R>['settle']>, signal: AbortSignal]
  ): ReturnType<Wire<R>['settle']>;
  /** The region of a row the server names in a refusal. */
  keyOf(table: string, id: string): string;
};

const SAVE_AFTER_MS = 700;
const RETRY_MS = [2_000, 5_000, 10_000, 30_000];
/** An answer that takes longer is no answer; what became of the save is asked. */
const GIVE_UP_MS = 30_000;
/** What a request that outlives the page may carry: browsers stop at 64 KB for all of them. */
const PARTING_BYTES = 60_000;

const sessions = new Map<string, Session<never>>();

/** In memory only: a page duplicated or loaded again is another page and gets a name of its own. */
const pageName = () => crypto.randomUUID().replaceAll('-', '');

/** Requests with a time limit, their failures told apart. */
export function wired<R>(requests: Requests<R>): Wire<R> {
  const attempt = async <T>(request: (signal: AbortSignal) => Promise<T>): Promise<T> => {
    try {
      return await request(AbortSignal.timeout(GIVE_UP_MS));
    } catch (failure) {
      if (!(failure instanceof ApiError)) throw new Unreached();
      const rows = Object.entries(failure.rows).flatMap(([table, named]) =>
        named.map(({ id, message }) => [requests.keyOf(table, id), message] as const),
      );
      // As the server said it, as its rows are: what is shown is put in the reader's words and
      // language where it is shown.
      const said = typeof failure.detail === 'string' ? failure.detail : failure.message;
      throw new Refused(said, failure.status, new Map(rows));
    }
  };
  return {
    read: () => attempt((signal) => requests.read(signal)),
    patch: (...request) => attempt((signal) => requests.patch(...request, signal)),
    settle: (...request) => attempt((signal) => requests.settle(...request, signal)),
  };
}

export class Session<R> {
  readonly core: Saving<R>;
  loadError = '';
  /** Goes up whenever there is something new to show. */
  version = 0;
  private readonly doc: string;
  private users = 0;
  private timer = 0;
  private tries = 0;
  private loading: Promise<void> | null = null;
  private readonly listeners = new Set<() => void>();

  constructor(doc: string, kind: Kind<R>, requests: Requests<R>) {
    this.doc = doc;
    this.core = new Saving(kind, wired(requests), pageName);
    this.core.watched = false;
    this.core.onStart = () => this.tell();
    this.core.onEnd = () => this.next();
  }

  get local() {
    return this.core.local;
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  private tell() {
    this.version += 1;
    for (const listener of this.listeners) listener();
  }

  /** The one timer: a new one replaces the last, and none outlives the last reader. */
  private later(ms: number | null) {
    window.clearTimeout(this.timer);
    this.timer = ms === null ? 0 : window.setTimeout(() => void this.core.flush(), ms);
  }

  private next() {
    const { core } = this;
    if (core.state !== 'offline') this.tries = 0;
    if (!this.users || core.going || core.state === 'gone') this.later(null);
    else if (core.state === 'offline') {
      this.later(RETRY_MS[Math.min(this.tries, RETRY_MS.length - 1)]);
      this.tries += 1;
    } else this.later(core.pending() && !core.waiting ? SAVE_AFTER_MS : null);
    // All is saved and nobody is here: the next visit reads for itself.
    const over = core.state === 'saved' || core.state === 'gone';
    if (!this.users && over) sessions.delete(this.doc);
    this.tell();
  }

  private load() {
    this.loading ??= (async () => {
      this.loadError = '';
      try {
        await this.core.open();
      } catch (failure) {
        this.loadError = (failure as Error).message || '连不上服务，请稍后再打开';
        this.loading = null;
      }
      this.next();
    })();
    return this.loading;
  }

  /** A reader is here, until the returned function is called. */
  attach() {
    this.users += 1;
    // The last visit may have finished saving, and let go of this, between drawing and now.
    sessions.set(this.doc, this as unknown as Session<never>);
    this.see();
    if (this.local) void this.refresh();
    else void this.load();
    let here = true;
    return () => {
      if (!here) return;
      here = false;
      this.users -= 1;
      if (!this.users) void this.leave();
    };
  }

  /** What comes from elsewhere is told only where it is seen: the page open, and in view. */
  see() {
    this.core.watch(this.users > 0 && document.visibilityState === 'visible');
  }

  /** Nobody looks any more: once to the server. What it could not take stays here, in this page. */
  private async leave() {
    this.core.held = false; // left in the middle of a drag: it is over
    this.later(null);
    await this.core.leave();
  }

  change(update: (now: Regions<R>) => Regions<R>) {
    if (!this.local) return;
    this.core.change(update);
    if (!this.users)
      void this.leave(); // a field that commits as it goes
    else this.later(this.core.pending() || this.core.sent ? SAVE_AFTER_MS : null);
    this.tell();
  }

  flush(): Promise<void> {
    return this.core.flush();
  }

  /** True: what is here now was read from the server after this was called. */
  async refresh(): Promise<boolean> {
    const read = await this.core.refresh();
    this.next();
    return read;
  }

  /** `refresh` for something the page put on the server itself: a save out is waited for first. */
  async reread(): Promise<boolean> {
    const read = await this.core.reread();
    this.next();
    return read;
  }

  hold(on: boolean) {
    this.core.held = on;
  }

  /** Busy with something a read would come in the way of. */
  get busy() {
    return this.core.held || this.core.state === 'saving';
  }
}

export function openSession<R>(doc: string, kind: Kind<R>, requests: Requests<R>): Session<R> {
  let session = sessions.get(doc) as unknown as Session<R> | undefined;
  if (!session) {
    session = new Session(doc, kind, requests);
    sessions.set(doc, session as unknown as Session<never>);
  }
  return session;
}

if (typeof window !== 'undefined') {
  const all = () => [...sessions.values()];
  /** A field commits what it holds when it is left. */
  const leaveField = () => (document.activeElement as HTMLElement | null)?.blur?.();
  window.addEventListener('beforeunload', (event) => {
    leaveField(); // what is being typed counts too
    const bytes = all().reduce((sum, session) => sum + session.core.partingBytes(), 0);
    if (bytes > PARTING_BYTES || all().some((session) => session.core.mustAsk())) {
      event.preventDefault();
    }
  });
  window.addEventListener('pagehide', () => {
    leaveField();
    for (const session of all()) session.core.hide();
  });
  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) return;
    for (const session of all()) {
      session.core.show();
      session.see();
      void session.refresh();
    }
  });
  // On the window, where the event arrives last: fields commit on the document's.
  window.addEventListener('visibilitychange', () => {
    const away = document.visibilityState === 'hidden';
    for (const session of all()) {
      if (session.core.going) continue;
      session.see();
      if (away) void session.flush();
      else void session.refresh();
    }
  });
  window.addEventListener('focus', () => {
    for (const session of all()) void session.refresh();
  });
}
