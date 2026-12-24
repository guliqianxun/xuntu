// The canvas page's six text fields (#53): one rule for all of them, the maintainer's call of
// 2026-12-21 after four review rounds of MR !47 each found a field saving at the wrong moment:
//   1. typing changes only the field;
//   2. Enter (Ctrl / ⌘ + Enter in a note's text), blur, the page going out of sight and the field
//      going away save once, and only what differs from the value there is now;
//   3. untouched, a field shows the value there is now; touched, what the reader typed;
//   5. Escape drops the typing, except in a note's text, which it saves;
//   6. the Enter that picks a word in an input method saves nothing.
// The stand-in draws again only when a state changed, as React does: a field that kept its state
// across an outside change showed the old text when typed back to it (review round 4, R4-1).
// Closing or reloading the page, the canvas takes the focus off the field first (blur saves):
// test-topic-space-hook.mjs. Every way of leaving was also checked by hand-run scripts in a real
// browser; those are not part of this suite.
import assert from 'node:assert/strict';
import { elements, load, mount } from './react-stand-in.mjs';

const canvas = await import('../src/canvas/topic-canvas.ts');
const page = {
  visibilityState: 'visible',
  listeners: new Set(),
  addEventListener: (type, listener) => type === 'visibilitychange' && page.listeners.add(listener),
  removeEventListener: (type, listener) => page.listeners.delete(listener),
  hide() {
    page.visibilityState = 'hidden';
    for (const listener of page.listeners) listener();
    page.visibilityState = 'visible';
  },
};
const fields = load(
  '../src/canvas/TopicFields.tsx',
  { './topic-canvas': canvas },
  { document: page },
);

/** A field on its own, with the value its owner holds and what it was asked to save. */
function field(Component, value, extra = {}) {
  const saved = [];
  const closed = [];
  const host = mount(Component, {
    value,
    onCommit: (next) => saved.push(next),
    onClose: () => closed.push(true),
    ...extra,
  });
  host.render();
  /** The input as last drawn: what the reader sees. */
  const box = () => elements(host.last).find((n) => n.type === 'input' || n.type === 'textarea');
  const key = (key, mods = {}, composing = false) => {
    const node = box();
    node.props.onKeyDown({
      key,
      keyCode: composing ? 229 : 0,
      nativeEvent: { isComposing: composing },
      ...mods,
      preventDefault() {},
      stopPropagation() {},
      currentTarget: { blur: () => node.props.onBlur?.({}) },
    });
    host.refresh();
  };
  return {
    saved,
    closed,
    shown: () => box().props.value,
    type: (text) => {
      box().props.onChange({ target: { value: text } });
      host.refresh();
    },
    blur: () => {
      box().props.onBlur?.({});
      host.refresh();
    },
    key,
    /** The owner's value changed: saved, undone, redone, or changed in another tab. */
    outside: (next) => {
      host.props = { ...host.props, value: next };
      host.render();
    },
    hide: () => {
      page.hide();
      host.refresh();
    },
    unmount: () => host.unmount(),
  };
}

const NOTE = fields.NoteBodyField;
const FIELDS = [
  // name, component, a value, what typing gives, what is saved for it
  ['画布标题', fields.CanvasTitleField, '画布', ' 新题 ', '新题'],
  ['便签标题', fields.NoteTitleField, '待解', ' 已解 ', '已解'],
  ['便签正文', NOTE, '正文', '新正文', '新正文'],
  ['框标题', fields.FrameTitleField, '框一', '框二 ', '框二'],
  ['连线标签', fields.EdgeLabelField, '季节不同', '海域不同', '海域不同'],
  ['自写类型', fields.OwnKindField, '因果链', ' 佐证 ', '佐证'],
];

for (const [name, Component, value, typed, kept] of FIELDS) {
  const enter = Component === NOTE ? { ctrlKey: true } : {};
  // Rules 1, 2: typing saves nothing; blur saves once, as the field keeps it.
  {
    const f = field(Component, value);
    assert.equal(f.shown(), value, `${name}: shows the value`);
    f.type(typed);
    assert.deepEqual(f.saved, [], `${name}: typing saves nothing yet`);
    assert.equal(f.shown(), typed);
    f.blur();
    assert.deepEqual(f.saved, [kept], `${name}: blur saves once`);
    f.outside(kept);
    f.blur();
    f.unmount();
    assert.deepEqual(f.saved, [kept], `${name}: and not again`);
  }
  // Enter saves once.
  {
    const f = field(Component, value);
    f.type(typed);
    f.key('Enter', enter);
    assert.deepEqual(f.saved, [kept], `${name}: Enter saves once`);
  }
  // Rule 3, untouched: follows the value from outside and saves nothing, however it is left.
  {
    const f = field(Component, value);
    f.outside('别处改的');
    assert.equal(f.shown(), '别处改的', `${name}: follows a change from outside`);
    f.key('Enter', enter);
    f.blur();
    f.hide();
    f.unmount();
    assert.deepEqual(f.saved, [], `${name}: an untouched field saves nothing`);
  }
  // Rule 3, touched: an outside change does not touch the typing, and the typing is saved.
  {
    const f = field(Component, value);
    f.type(typed);
    f.outside('别处改的');
    assert.equal(f.shown(), typed, `${name}: keeps the reader's typing`);
    f.blur();
    assert.deepEqual(f.saved, [kept], `${name}: and saves it`);
  }
  // R4-1: saved, then typed back to what it was: shown and saved as typed.
  {
    const f = field(Component, value);
    f.type(typed);
    f.blur();
    f.outside(kept); // the save
    f.type(value);
    assert.equal(f.shown(), value, `${name}: typed back after a save, shows what was typed`);
    f.blur();
    assert.deepEqual(f.saved, [kept, value], `${name}: and saves it`);
  }
  // R4-1: changed outside while untouched, then typed back to the old text.
  {
    const f = field(Component, value);
    f.outside('别处改的');
    f.type(value);
    assert.equal(f.shown(), value, `${name}: typed back after an outside change, shows it`);
    f.blur();
    assert.deepEqual(f.saved, [value], `${name}: and saves it`);
  }
  // Rule 4: the page out of sight saves; so does the field going away; once each.
  {
    const f = field(Component, value);
    f.type(typed);
    f.hide();
    assert.deepEqual(f.saved, [kept], `${name}: out of sight, saved`);
    f.outside(kept);
    f.type(`${kept}又`);
    f.unmount();
    assert.deepEqual(f.saved, [kept, `${kept}又`], `${name}: going away, saved`);
  }
  // Saved, then undone outside: shows the undone value and does not bring the text back.
  {
    const f = field(Component, value);
    f.type(typed);
    f.blur();
    f.outside(kept);
    f.outside(value);
    assert.equal(f.shown(), value, `${name}: shows the undone value`);
    f.blur();
    f.unmount();
    assert.deepEqual(f.saved, [kept], `${name}: the undone text is not saved again`);
  }
  // Rule 5: Escape drops the typing; a note's text it saves.
  {
    const f = field(Component, value);
    f.type(typed);
    f.key('Escape');
    f.blur();
    f.unmount();
    if (Component === NOTE) {
      assert.deepEqual(f.saved, [kept], `${name}: Escape keeps a note's text`);
    } else {
      assert.deepEqual(f.saved, [], `${name}: Escape drops the typing`);
      assert.equal(f.shown(), value);
    }
  }
  // Rule 6: the Enter that picks a word in an input method saves nothing; the next one saves.
  {
    const f = field(Component, value);
    f.type(typed);
    f.key('Enter', enter, true);
    assert.deepEqual(f.saved, [], `${name}: an input method's Enter saves nothing`);
    assert.equal(f.shown(), typed);
    f.key('Enter', enter);
    assert.deepEqual(f.saved, [kept], `${name}: the next Enter saves`);
  }
}

// What a field will not save: an empty canvas title; nothing different from what is there.
{
  const f = field(fields.CanvasTitleField, '画布');
  f.type('   ');
  f.blur();
  assert.deepEqual(f.saved, [], 'a canvas needs a title');
  assert.equal(f.shown(), '画布', 'and the field shows the title it has');
  const g = field(fields.EdgeLabelField, '标签');
  g.type('标签');
  g.blur();
  assert.deepEqual(g.saved, [], 'typed back to what it was: nothing to save');
  const k = field(fields.OwnKindField, '');
  k.type('  ');
  k.blur();
  assert.deepEqual(k.saved, [], 'an empty kind is not a kind');
}

// S12 (#80): what cannot be seen does not go in a kind of one's own. The server refuses every
// character of the Unicode category C (control, format, unassigned), the zero-width joiner of a
// family emoji too: it is taken out as the kind is saved, and what is left is what shows and is read.
for (const [pasted, kept] of [
  ['支\u200b撑', '支撑'],
  ['co\u00adop', 'coop'],
  ['\u{1F468}\u200d\u{1F469}\u200d\u{1F467}', '\u{1F468}\u{1F469}\u{1F467}'],
  ['\u200b\u00ad\u2060\ufeff', null],
  ['\u200b 佐证 \u200b', '佐证'],
]) {
  const f = field(fields.OwnKindField, '');
  f.type(pasted);
  f.key('Enter');
  assert.deepEqual(f.saved, kept === null ? [] : [kept], JSON.stringify(pasted));
  f.unmount();
}

console.log('topic canvas fields passed');
