import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const script = fs.readFileSync(new URL('../../static/js/browse_sources.js', import.meta.url), 'utf8');

function harness(selected = ['bookmarks']) {
  const inputs = ['bookmarks', 'eagle', 'local', 'resources'].map(value => ({
    value, checked: selected.includes(value),
    addEventListener(name, handler) { this[name] = handler; },
  }));
  const returnTo = {value: '/navigator/?view=grid'};
  const hint = {textContent: ''};
  const selectAll = {hidden: true, addEventListener(name, handler) { this[name] = handler; }};
  const pending = new Map();
  let nextTimer = 0;
  let submissions = 0;
  const form = {
    querySelectorAll: () => inputs,
    querySelector: (selector) => selector === '[data-global-source-all]' ? selectAll : returnTo,
    addEventListener(name, handler) { this[name] = handler; },
    setAttribute() {},
    requestSubmit() {
      let prevented = false;
      this.submit({preventDefault() { prevented = true; }});
      if (!prevented) submissions++;
    },
  };
  const location = {pathname: '/navigator/', search: '?view=list&shape=square&source=bookmarks', hash: '#item-selected'};
  vm.runInNewContext(script, {
    document: {querySelector: (selector) => selector === '[data-global-sources]' ? form : null, getElementById: () => hint},
    window: {location, addEventListener() {}},
    sessionStorage: {getItem() {}, removeItem() {}, setItem() {}},
    setTimeout(handler) { pending.set(++nextTimer, handler); return nextTimer; },
    clearTimeout(id) { pending.delete(id); },
  });
  return {inputs, form, returnTo, hint, selectAll, pending, submissions: () => submissions,
    toggle(value) { const input = inputs.find(item => item.value === value); input.checked = !input.checked; input.change(); },
    flush() { for (const handler of [...pending.values()]) handler(); pending.clear(); },
  };
}

test('keyboard or mouse cannot deselect the last source or submit an empty filter', () => {
  const ui = harness();
  ui.toggle('bookmarks');
  ui.flush();
  assert.equal(ui.inputs[0].checked, true);
  assert.match(ui.hint.textContent, /至少保留一個/);
  assert.equal(ui.submissions(), 0);
});

test('multi-selection waits for Apply, submits once and preserves the live presentation URL', () => {
  const ui = harness(['bookmarks', 'eagle', 'local', 'resources']);
  ui.toggle('eagle');
  ui.toggle('resources');
  ui.flush();
  assert.deepEqual(ui.inputs.filter(item => item.checked).map(item => item.value), ['bookmarks', 'local']);
  assert.equal(ui.submissions(), 0);
  assert.equal(ui.pending.size, 0);
  assert.match(ui.hint.textContent, /尚未套用/);
  ui.form.requestSubmit();
  assert.equal(ui.submissions(), 1);
  assert.equal(ui.returnTo.value, '/navigator/?view=list&shape=square&source=bookmarks#item-selected');
  ui.form.requestSubmit();
  assert.equal(ui.submissions(), 1);
});

test('select all only changes the draft until Apply is pressed', () => {
  const ui = harness();
  assert.equal(ui.selectAll.hidden, false);
  ui.selectAll.click();
  ui.flush();
  assert.equal(ui.inputs.every(input => input.checked), true);
  assert.equal(ui.submissions(), 0);
  ui.form.requestSubmit();
  assert.equal(ui.submissions(), 1);
});

test('an empty selection cannot submit, and correcting it allows Apply', () => {
  const ui = harness();
  ui.inputs.forEach(input => { input.checked = false; });
  ui.form.requestSubmit();
  assert.equal(ui.submissions(), 0);
  assert.match(ui.hint.textContent, /至少保留一個/);
  ui.toggle('local');
  ui.form.requestSubmit();
  assert.equal(ui.submissions(), 1);
});

test('source shortcut submits the live URL once and restores keyboard focus without opening filters', () => {
  const values = new Map([['flowinone-source-shortcut-focus', 'eagle']]);
  let focused;
  const buttons = ['all', 'bookmarks', 'eagle'].map(value => ({value,
    focus() { focused = value; },
  }));
  const returnTo = {value: '/navigator/?view=grid'};
  const status = {textContent: ''};
  const form = {
    querySelectorAll: () => buttons,
    querySelector: selector => selector === '[data-source-shortcuts-status]' ? status : returnTo,
    addEventListener(name, handler) { this[name] = handler; },
    setAttribute(name, value) { this[name] = value; },
  };
  vm.runInNewContext(script, {
    document: {querySelector: selector => selector === '[data-source-shortcuts]' ? form : null},
    window: {location: {pathname: '/navigator/', search: '?q=Design&view=list&shape=square', hash: '#item-old'}},
    sessionStorage: {getItem: key => values.get(key), removeItem: key => values.delete(key),
      setItem: (key, value) => values.set(key, value)},
  });
  assert.equal(focused, 'eagle');
  assert.equal(values.has('flowinone-source-shortcut-focus'), false);
  let prevented = 0;
  const event = {submitter: buttons[1], preventDefault() { prevented++; }};
  form.submit(event);
  assert.equal(prevented, 0);
  assert.equal(returnTo.value, '/navigator/?q=Design&view=list&shape=square#item-old');
  assert.equal(values.get('flowinone-source-shortcut-focus'), 'bookmarks');
  assert.equal(form['aria-busy'], 'true');
  assert.match(status.textContent, /正在切換/);
  form.submit(event);
  assert.equal(prevented, 1);
});
