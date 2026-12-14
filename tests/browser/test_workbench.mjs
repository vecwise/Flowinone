import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const script = fs.readFileSync(new URL('../../static/js/workbench.js', import.meta.url), 'utf8');
const element = (extra = {}) => ({...extra, listeners: {}, addEventListener(name, fn) { this.listeners[name] = fn; },
  appendChild(child) { child.parentNode = this; }, setAttribute(key, value) { this[key] = value; }, removeAttribute(key) { delete this[key]; }});
function harness({storage = new Map(), response = {ok: true, json: async () => ({})}, query = {}, fixedMedia = false} = {}) {
  const search = element({value: 'draft text', placeholder: 'original'});
  const select = element();
  const media = element({querySelector: () => select});
  const form = element({querySelector: (s) => s === '#navigator-q' ? search : fixedMedia ? null : media});
  media.parentNode = form;
  const header = element(), home = element(), slot = element();
  const feedback = element({hidden: true}), message = element(), undo = element(), dismiss = element();
  const page = {dataset: {navigatorQuery: 'signature', navigatorQueryPayload: JSON.stringify({sources: ['bookmarks'], ...query})}};
  const selectors = {'[data-navigator-query-payload]': page, '#navigator-query': form,
    '[data-workbench-search]': header, '[data-workbench-search-home]': home, '[data-workbench-media-slot]': slot,
    '[data-bookmark-archive-feedback]': feedback, '[data-bookmark-archive-message]': message,
    '[data-bookmark-archive-undo]': undo, '[data-bookmark-archive-dismiss]': dismiss};
  const root = element({documentElement: {dataset: {ui: 'workbench'}}, querySelector: (s) => selectors[s], querySelectorAll: () => []});
  const calls = [];
  const window = {document: root, scrollY: 480, location: {reload() { this.reloaded = true; }},
    sessionStorage: {getItem: (k) => storage.has(k) ? storage.get(k) : null, setItem: (k,v) => storage.set(k,v), removeItem: (k) => storage.delete(k)},
    fetch: async (...args) => { calls.push(args); return response; }};
  vm.runInNewContext(script, {window});
  return {root, window, form, media, select, header, home, slot, search, feedback, message, undo, dismiss, storage, calls};
}

test('switching UI moves the same search form and media selector, preserving an unsent draft', () => {
  const h = harness();
  assert.equal(h.form.parentNode, h.header);
  assert.equal(h.media.parentNode, h.slot);
  assert.equal(h.select.form, 'navigator-query');
  h.root.documentElement.dataset.ui = 'baseline';
  h.root.listeners['flowinone:ui-changed']();
  assert.equal(h.form.parentNode, h.home);
  assert.equal(h.media.parentNode, h.form);
  assert.equal(h.select.form, undefined);
  assert.equal(h.search.value, 'draft text');
  assert.equal(h.search.placeholder, 'original');
});

const flush = () => new Promise((resolve) => setImmediate(resolve));
for (const channel of ['video', 'album']) test(`${channel} channel keeps its search hint when switching UI without a type selector`, () => {
  const h = harness({query: {channel}, fixedMedia: true});
  assert.equal(h.form.parentNode, h.header);
  assert.equal(h.search.placeholder, 'original');
  h.root.documentElement.dataset.ui = 'baseline';
  h.root.listeners['flowinone:ui-changed']();
  assert.equal(h.form.parentNode, h.home);
  assert.equal(h.search.placeholder, 'original');
  assert.equal(h.search.value, 'draft text');
});
test('archive reload preserves the draft and position, and undo submits the inverse action', async () => {
  const h = harness();
  const trigger = element({dataset: {bookmarkArchive: 'id', bookmarkArchived: '0'}});
  const event = {target: {closest: () => trigger}};
  h.root.listeners.click(event);
  h.root.listeners.click(event);
  await flush();
  assert.equal(h.calls.length, 1);
  assert.deepEqual(JSON.parse(h.calls[0][1].body), {archived: true});
  assert.equal(h.window.location.reloaded, true);
  assert.equal(h.storage.get('flowinone-navigator-scroll:signature'), '480');
  const next = harness({storage: h.storage});
  assert.equal(next.feedback.hidden, false);
  assert.equal(next.search.value, 'draft text');
  next.undo.listeners.click();
  await flush();
  assert.deepEqual(JSON.parse(next.calls[0][1].body), {archived: false});
});

test('failed archive stays on the page and permits retry with a readable error', async () => {
  const h = harness({response: {ok: false, json: async () => ({error: '請稍後重試'})}});
  const trigger = element({dataset: {bookmarkArchive: 'id', bookmarkArchived: '0'}});
  h.root.listeners.click({target: {closest: () => trigger}});
  await flush();
  assert.equal(trigger.disabled, false);
  assert.equal(h.window.location.reloaded, undefined);
  assert.equal(h.feedback.hidden, false);
  assert.equal(h.message.textContent, '請稍後重試');
  assert.equal(h.undo.hidden, true);
});
