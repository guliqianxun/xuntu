// The saving layer (#80) in any order: requests reach the server, and answers the page, whenever the
// seed says, or never; meanwhile the reader goes on, the page goes to the background, is put away
// and taken out, closed and opened again. In a third of the runs nobody else is there; in a third
// nobody else is, and the server has no room for another frame; and in the rest someone else changes
// the canvas too.
//
// What is held to, strictly: whatever the reader wrote last is in the library, or was there once and
// has been changed since, or they were told, or asked on closing and went all the same (counted
// apart); what someone else wrote was seen here before it is written over, and a line that does not
// show was not seen; a card nobody deleted is there; a line changed here that stops showing is told.
// Undo is the reader's: gone once something came from elsewhere. In a page nobody else touched
// nothing is ever told, the screen changes by the reader's hand only, and closing without being asked
// leaves the library as the screen was. RUNS and SEED choose more, WHO one kind of run.
import assert from 'node:assert/strict';
import { bringsNews, onServersCopy, topicKind } from '../src/canvas/topic-saving.ts';
import {
  drop,
  finish,
  frame,
  line,
  lines,
  note,
  pageName,
  put,
  sameContent,
  set,
  told,
  world,
  write,
} from './saving-bench.mjs';

const RUNS = Number(process.env.RUNS ?? 400);
const FIRST = Number(process.env.SEED ?? 1);
const PARTING = 60_000;
/** As the page asks, for one canvas. */
const asks = (page) => page.mustAsk() || page.partingBytes() > PARTING;
/** What a row says that a reader wrote: a card's text, a line's label, the title. */
const words = (m, key) => {
  const row = m.get(key);
  if (key === 'title') return row.id;
  return key.startsWith('e:') ? row?.label : row?.body_markdown;
};
/** As the server keeps it: a line's kind without spaces around it. */
const tidy = (m) =>
  new Map([...m].map(([key, row]) => [key, row.kind ? { ...row, kind: row.kind.trim() } : row]));

const onBoard = (m, key) => topicKind.shows(m.get(key), m);

const random = (seed) => () => {
  seed = (Math.imul(seed ^ (seed >>> 15), 0x2c1b3c6d) + 0x9e3779b9) | 0;
  return (seed >>> 0) / 2 ** 32;
};
const tick = async () => {
  for (let i = 0; i < 8; i += 1) await new Promise(setImmediate);
};

async function run(seed, who) {
  const others = who === 'with others';
  const full = who === 'no room';
  const chance = random(seed);
  const pick = (list) => list[Math.floor(chance() * list.length)];
  const trace = [];
  const w = await world({
    items: [note('n1', { frame_id: 'f' }), note('n2', { frame_id: 'f' }), note('n3')],
    frames: [frame('f')],
    edges: [line('e', 'n1', 'n2')],
    ...(full && { limits: { frames: 1 } }),
  });
  /** Texts that were in the library at some time, and that were on the screen. */
  const stored = new Set();
  const shown = new Set();
  const keep = (into, m) => {
    for (const key of m.keys())
      if (words(m, key) && (into === stored || onBoard(m, key))) into.add(words(m, key));
  };

  // --- The network: every request waits here for the seed to let it arrive and be answered.
  const out = [];
  const ask = globalThis.fetch;
  globalThis.fetch = (url, init = {}) =>
    new Promise((resolve, reject) => {
      const what = init.keepalive ? 'last save' : (init.method ?? 'GET').toLowerCase();
      const n = what === 'get' ? null : (JSON.parse(init.body).save?.n ?? null);
      out.push({ what, n, act: () => ask(url, init), resolve, reject, there: false, deaf: false });
    });
  const arrive = async (request) => {
    if (request.there) return;
    request.there = true;
    request.answer = await request.act();
    keep(stored, await w.stored());
  };
  const forget = (request) => out.splice(out.indexOf(request), 1);
  const answer = async (request) => {
    await arrive(request);
    forget(request);
    request.resolve(request.answer);
    await tick();
  };
  /** The page hears nothing; what had not arrived may still do. */
  const lose = async (request) => {
    request.reject(new TypeError('Failed to fetch'));
    if (request.there) forget(request);
    else request.deaf = true;
    await tick();
  };
  const heard = () => out.filter((request) => !request.deaf);
  const drain = async () => {
    for (let i = 0; i < 80 && out.length; i += 1) {
      const [request] = out;
      if (!request.deaf) await answer(request);
      else {
        await arrive(request);
        forget(request);
      }
    }
  };

  // --- The page
  const news = [];
  const unseen = []; // lines said to show no more; whether their words are saved is another matter
  const open = async () => {
    const page = w.make(pageName);
    const opening = page.open();
    await tick();
    while (heard().length) await answer(heard()[0]);
    await opening;
    return page;
  };
  let page = await open();
  /** What the reader left on the screen. */
  let screen = page.local;
  const steps = [];
  const undone = [];
  const change = (update) => {
    steps.push(page.local);
    undone.length = 0;
    page.change(update);
    screen = page.local;
  };
  const look = () => {
    if (!others) sameContent(tidy(page.local), tidy(screen), 'the screen changed by itself');
    keep(shown, page.local);
    if (page.news.some((one) => one.external)) steps.length = undone.length = 0; // as the page does
    for (const one of told(page)) {
      news.push(...one.changed, ...one.deleted);
      unseen.push(...one.hidden);
      trace.push(`TOLD ${JSON.stringify(one)}`);
    }
    page.news.length = 0;
  };
  const mine = new Map(); // what the reader wrote last, by card, and how much was told by then
  const theirs = new Map();
  const gone = new Map(); // cards deleted elsewhere, as they were
  let count = 0;
  const wrote = (key, said) => {
    mine.set(key, { said, news: news.length });
    trace.push(`write ${key} ${said}`);
  };
  const pickKey = (m, prefix) => {
    const keys = [...m.keys()].filter((key) => key.startsWith(prefix) && onBoard(m, key));
    return keys.length ? pick(keys) : null;
  };

  /** Undo, or redo, as the page has it. */
  const go = (from, to) => {
    const step = from.pop();
    const now = page.local;
    page.change(() => onServersCopy(step, page.base, now));
    screen = page.local;
    if (bringsNews(step, now, screen)) steps.length = undone.length = 0;
    to.push(now);
    for (const key of screen.keys())
      assert.ok(now.has(key) || onBoard(screen, key), `${key} put back where nobody sees it`);
    for (const [key, said] of theirs) {
      const lost = words(now, key) === said && screen.has(key) && words(screen, key) !== said;
      // A redo may put the reader's own words back over what they had seen; an undo may not.
      const own = from === undone && /^t\d/.test(words(screen, key));
      assert.ok(!lost || own, `${key}: ${said}, written elsewhere, was undone here`);
    }
    for (const key of new Set([...mine.keys(), ...screen.keys()])) {
      const has = screen.has(key) ? words(screen, key) : undefined;
      if (has) mine.set(key, { said: has, news: news.length });
      else mine.delete(key);
    }
    trace.push(from === steps ? 'undo' : 'redo');
  };
  const edit = () => {
    const card = pickKey(page.local, 'i:');
    const edge = pickKey(page.local, 'e:');
    const which = chance();
    count += 1;
    const said = `t${count}`;
    if (full && which < 0.1) {
      const [frameId, cardId] = [`g${count}`, `x${count}`];
      change((m) =>
        put(
          `i:${cardId}`,
          note(cardId, { body_markdown: said, frame_id: frameId }),
        )(put(`f:${frameId}`, frame(frameId))(m)),
      );
      wrote(`i:${cardId}`, said);
    } else if (card && which < 0.42) {
      change(write(said, card));
      wrote(card, said);
    } else if (edge && which < 0.54) {
      const kind = pick(['supports', ' supports ', ' 自己写的 ']); // the server trims it
      change(set(edge, { label: said, ...(chance() < 0.5 && { kind }) }));
      wrote(edge, said);
    } else if (which < 0.6) {
      change(set('title', { id: said }));
      wrote('title', said);
    } else if (which < 0.7) {
      const frame_id = page.local.has('f:f') && chance() < 0.5 ? 'f' : null;
      change(put(`i:x${count}`, note(`x${count}`, { body_markdown: said, frame_id })));
      wrote(`i:x${count}`, said);
    } else if (card && which < 0.76) {
      const other = pickKey(page.local, 'i:').slice(2);
      if (other === card.slice(2)) return;
      change(put(`e:l${count}`, line(`l${count}`, card.slice(2), other, { label: said })));
      wrote(`e:l${count}`, said);
    } else if (edge && which < 0.79) {
      change(drop(edge));
      mine.delete(edge);
      trace.push(`delete ${edge}`);
    } else if (card && which < 0.86) {
      change(drop(card));
      mine.delete(card);
      trace.push(`delete ${card}`);
    } else if (page.local.has('f:f') && which < 0.92) {
      const inside = [...page.local].find(([, row]) => row.frame_id === 'f')?.[0];
      const both = inside && chance() < 0.4;
      change((m) => drop('f:f')(both ? drop(inside)(m) : m));
      if (both) mine.delete(inside);
      trace.push(`delete the frame${both ? ` and ${inside}` : ''}`);
    } else {
      // Pressed again and again now and then, as one does.
      const [from, to] = chance() < 0.7 ? [steps, undone] : [undone, steps];
      while (from.length) {
        go(from, to);
        if (chance() < 0.5) break;
      }
    }
  };
  const elsewhere = async () => {
    const now = await w.stored();
    const card = pickKey(now, 'i:');
    // Also one whose card was just deleted here: their screen may still have both.
    const edges = [...now.keys()].filter((key) => key.startsWith('e:'));
    const edge = edges.length ? pick(edges) : null;
    const which = chance();
    count += 1;
    const said = `o${count}`;
    const theyWrote = (key) => {
      theirs.set(key, said);
      stored.add(said);
      trace.push(`THEY write ${key} ${said}`);
    };
    if (card && which < 0.5) {
      await w.theirs(card, { body_markdown: said });
      theyWrote(card);
    } else if (edge && which < 0.65) {
      await w.theirs(edge, { label: said });
      theyWrote(edge);
    } else if (which < 0.75) {
      const title = chance() < 0.5 ? said : words(page.local, 'title'); // or the very same
      await w.elsewhere({ title });
      if (title === said) theyWrote('title');
      else theirs.delete('title');
      trace.push(`THEY call it ${title}`);
    } else if (card && which < 0.88) {
      const row = { ...now.get(card) };
      for (const column of ['created_at', 'updated_at', 'ref']) delete row[column];
      await w.elsewhere({ items: { delete: [card.slice(2)] } });
      theirs.delete(card);
      gone.set(card, row);
      trace.push(`THEY delete ${card}`);
    } else if (edge && which < 0.9) {
      await w.elsewhere({ edges: { delete: [edge.slice(2)] } });
      theirs.delete(edge);
      trace.push(`THEY delete ${edge}`);
    } else if (gone.size && which < 0.95) {
      const [back, row] = pick([...gone]);
      if (!now.has(back)) await w.elsewhere({ items: { upsert: [row] } });
      if (row.body_markdown) stored.add(row.body_markdown);
      trace.push(`THEY put ${back} back`);
    } else if (now.has('f:f') && chance() < 0.6) {
      await w.theirs('f:f', { title: said });
      trace.push('THEY rename the frame');
    } else if (now.has('f:f')) {
      await w.elsewhere({ frames: { delete: ['f'] } });
      trace.push('THEY delete the frame');
    }
  };
  const away = async () => {
    const comesBack = chance() < 0.4;
    trace.push(comesBack ? 'put away' : 'closed');
    // Asked whether the page may come back or not: browsers say it may when it will not.
    const insists = asks(page);
    if (insists && chance() < 0.6) {
      trace.push('asked, stays');
      return;
    }
    if (insists) trace.push('asked, goes all the same');
    let refused = false;
    page.hide();
    await tick();
    // What goes along with the page arrives; what else was out is cut off, there or not.
    for (const request of out.filter(({ what, deaf }) => what === 'last save' && !deaf)) {
      await arrive(request);
      if (request.answer.status === 422) refused = true;
      const { conflicts } = await request.answer.json();
      const met = Object.entries(conflicts ?? {}).flatMap(([table, rows]) =>
        rows.map(({ id }) => ({ frames: 'f:', items: 'i:', edges: 'e:', title: '' })[table] + id),
      );
      // Met only at that moment, with the page gone: nobody can be told, now as before.
      if (!comesBack && !insists) news.push(...met);
    }
    for (const request of heard()) await lose(request);
    if (insists && !comesBack) {
      // What was out arrives now or never; what is missing after that was given up.
      for (const request of [...out]) {
        if (chance() < 0.5) await arrive(request);
        forget(request);
      }
      insisted += 1;
      if (topicKind.request(await w.stored(), page.local)) givenUp += 1;
      mine.clear();
    } else if (!comesBack && refused) {
      // Refused only at that moment, the page gone: known, as a conflict is.
      for (const request of [...out]) forget(request);
      mine.clear();
    } else if (!comesBack && !others) {
      for (const request of [...out]) {
        if (chance() < 0.5) continue;
        await arrive(request);
        forget(request);
      }
      sameContent(tidy(screen), await w.stored(), 'closed without asking');
    }
    if (comesBack) {
      page.show();
      page.watch(true);
    } else {
      page = await open();
      screen = page.local;
      steps.length = undone.length = 0;
    }
  };

  try {
    for (let i = 0; i < 26; i += 1) {
      const what = chance();
      const before = { page, base: page.base, local: page.local, unseen: unseen.length };
      if (what < 0.34) edit();
      else if (what < 0.46) {
        trace.push('save');
        void page.flush();
      } else if (what < 0.53) {
        trace.push('focus');
        void page.refresh();
      } else if (what < 0.57) {
        page.watch(!page.watched);
        trace.push(page.watched ? 'in view' : 'in the background');
        void (page.watched ? page.refresh() : page.flush());
      } else if (what < 0.69 && out.length) {
        const request = pick(out);
        trace.push(`arrives ${request.what}`);
        await arrive(request);
        if (request.deaf) forget(request);
      } else if (what < 0.8 && heard().length) {
        const request = pick(heard());
        trace.push(`answered ${request.what}`);
        await answer(request);
      } else if (what < 0.87 && heard().length) {
        const request = pick(heard());
        trace.push(`lost ${request.what}${request.there ? ', written' : ''}`);
        await lose(request);
      } else if (what < 0.92) await away();
      else if (others) await elsewhere();
      await tick();
      look();
      if (what < 0.34 || page !== before.page) continue;
      for (const key of lines(before.local)) {
        const saved = before.base.get(key);
        if (saved && topicKind.same(saved, before.local.get(key))) continue;
        const lost = page.local.has(key) && !onBoard(page.local, key);
        if (lost) assert.ok(unseen.slice(before.unseen).includes(key), `${key} hidden, never told`);
      }
    }
    // Then everything works again and the reader looks.
    page.watch(true);
    await drain();
    for (let i = 0; i < 6; i += 1) {
      for (const go of [() => page.flush(), () => page.refresh()]) {
        void go();
        await tick();
        await drain();
        look();
      }
    }
    const end = await w.stored();
    if (page.refused.size) assert.ok(full, 'refused, with room for all');
    const waits = [...page.refused.keys()];
    const but = (m) => new Map([...m].filter(([key]) => !waits.includes(key)));
    sameContent(but(tidy(page.local)), but(end), 'the screen is not as the library');
    assert.equal(page.state, waits.length ? 'refused' : 'saved');
    if (!others) assert.deepEqual([news, unseen], [[], []], 'told of a change elsewhere: none');
    for (const [key, said] of theirs) {
      const seen = words(end, key) === said || shown.has(said);
      assert.ok(seen, `${key}: ${said}, written elsewhere, went and was never seen here`);
    }
    for (const [key, { said, news: before }] of mine) {
      const known = stored.has(said) || news.slice(before).includes(key);
      assert.ok(known, `${key}: ${said} went, never saved and never told`);
      if (!key.startsWith('i:') || gone.has(key) || news.slice(before).includes(key)) continue;
      assert.ok(end.has(key), `${key} is gone, and nobody deleted it`);
    }
  } catch (error) {
    error.trace = trace;
    throw error;
  } finally {
    globalThis.fetch = ask;
  }
}

let insisted = 0;
let givenUp = 0;
let shortest = null;
const bad = [];
const kinds = process.env.WHO?.split(',') ?? ['alone', 'no room', 'with others'];
for (const who of kinds) {
  for (let seed = FIRST; seed < FIRST + RUNS; seed += 1) {
    try {
      await run(seed * 7919, who);
    } catch (error) {
      bad.push(`${who} ${seed}: ${error.message.split('\n')[0]}`);
      if (!shortest || error.trace.length < shortest.trace.length) shortest = error;
    }
  }
}
finish();
if (shortest) console.log(`${shortest.stack}\n${shortest.trace.join(' | ')}`);
assert.deepEqual(bad.slice(0, 5), [], `${bad.length} of ${kinds.length * RUNS} runs`);
console.log(
  `saving shuffled: ${kinds.length * RUNS} runs passed; asked on closing and gone all the same: ` +
    `${insisted}, of them with something given up: ${givenUp}`,
);
