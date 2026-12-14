import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../static/js/ui_switcher.js', import.meta.url), 'utf8');

test('resume links preserve the chosen appearance and original Collection return', () => {
  const {api} = setup();
  const value = api.withUI('/catalog/items/one/resume/?return_to=%2Fnavigator%2F%3Ftarget%3Dcollection%253Atopic', 'workbench', 'http://localhost/');
  const url = new URL(value, 'http://localhost/');
  assert.equal(url.searchParams.get('ui'), 'workbench');
  assert.match(url.searchParams.get('return_to'), /ui=workbench/);
});

function element(tagName, attrs = {}, dataset = {}) {
  return {tagName, dataset, children: [], value: '',
    getAttribute: (key) => attrs[key] ?? null,
    setAttribute: (key, value) => { attrs[key] = value; },
    hasAttribute: (key) => key in attrs,
    querySelector() { return this.children.find((child) => child.name === 'ui') || null; },
    querySelectorAll() { return []; },
    appendChild(child) { this.children.push(child); },
  };
}

function setup(href = 'http://localhost/navigator/?source=local&source=eagle&tags=A&tags=B&cursor=opaque&seed=42&context=ctx#item-one') {
  const select = {value: 'baseline', selectedOptions: [{textContent: 'Test UI'}],
    addEventListener(name, handler) { this[name] = handler; }};
  const root = {
    documentElement: {dataset: {ui: 'baseline'}}, body: {},
    share: {value: 'http://localhost/navigator/views/saved/?tags=A&tags=B'},
    links: [element('A', {href: '/resources/one/?return_to=%2Fnavigator%2F%3Ftags%3DA%26tags%3DB%23item-one'}),
      element('A', {href: '/navigator/?ui=workbench', 'data-ui-fixed': ''}),
      element('A', {href: '/api/catalog/items?source=local'}),
      element('A', {href: 'https://example.com/'})],
    forms: [element('FORM', {method: 'get'}), element('FORM', {method: 'post', action: '/resources/?ui=curator'}),
      element('FORM', {method: 'post', action: '/api/catalog/saved-searches'}),
      element('FORM', {method: 'dialog'}), element('FORM')],
    querySelectorAll(selector) {
      return ({'a[href]': this.links, form: this.forms, '[data-ui-select]': [select], '[data-context-share-url]': [this.share]})[selector] || [];
    },
    querySelector: (selector) => selector === '[data-ui-select]' ? select : null,
    createElement: () => ({}),
    addEventListener(name, handler) { this[name] = handler; },
  };
  const state = {focusedItem: 'one'};
  const window = {
    document: root, location: {href}, history: {state,
      replaceState(nextState, _title, next) { assert.equal(nextState, state); window.location.href = new URL(next, window.location.href).href; }},
    addEventListener(name, handler) { this[name] = handler; },
  };
  vm.runInNewContext(source, {window, URL});
  return {window, root, select, api: window.FlowinoneUI};
}

test('switching preserves repeated filters, cursor, seed, context and selected-item anchor', () => {
  const {window, root, select} = setup();
  select.value = 'workbench'; select.change();
  const url = new URL(window.location.href);
  assert.equal(root.documentElement.dataset.ui, 'workbench');
  assert.deepEqual(url.searchParams.getAll('source'), ['local', 'eagle']);
  assert.deepEqual(url.searchParams.getAll('tags'), ['A', 'B']);
  assert.equal(url.searchParams.get('cursor'), 'opaque');
  assert.equal(url.searchParams.get('seed'), '42');
  assert.equal(url.searchParams.get('context'), 'ctx');
  assert.equal(url.hash, '#item-one');
  assert.equal(root.forms[0].children[0].value, 'workbench');
  assert.equal(new URL(root.forms[1].getAttribute('action'), window.location.href).searchParams.get('ui'), 'workbench');
  assert.equal(root.forms[2].children.length, 0); // API contracts stay untouched.
  assert.equal(root.forms[3].children.length, 0); // Dialog close semantics stay untouched.
  assert.equal(root.forms[4].children.length, 0); // JS-only forms own their payloads.
  assert.equal(new URL(root.share.value).searchParams.get('ui'), 'workbench');
  assert.deepEqual(new URL(root.share.value).searchParams.getAll('tags'), ['A', 'B']);
  assert.equal(new URL(root.share.value).pathname, '/navigator/views/saved/');
});

test('normal navigation follows the selected UI while fixed A/B links and APIs stay independent', () => {
  const {window, root, api} = setup();
  api.controller.apply('workbench');
  const destination = new URL(root.links[0].getAttribute('href'), window.location.href);
  const returnTo = new URL(destination.searchParams.get('return_to'), window.location.href);
  assert.equal(destination.searchParams.get('ui'), 'workbench');
  assert.deepEqual(returnTo.searchParams.getAll('tags'), ['A', 'B']);
  assert.equal(returnTo.searchParams.get('ui'), 'workbench');
  assert.equal(returnTo.hash, '#item-one');
  api.controller.apply('curator');
  assert.equal(root.links[1].getAttribute('href'), '/navigator/?ui=workbench');
  assert.equal(root.links[2].getAttribute('href'), '/api/catalog/items?source=local');
  assert.equal(root.links[3].getAttribute('href'), 'https://example.com/');
  const dynamic = element('A', {href: '/image/a.jpg?src=internal&return_to=%2Fboth%2Fboard%2F%3Fsrc%3Dinternal'});
  root.click({target: {closest: () => dynamic}});
  assert.equal(new URL(dynamic.getAttribute('href'), window.location.href).searchParams.get('ui'), 'baseline');
  assert.equal(new URL(dynamic.getAttribute('href'), window.location.href).searchParams.get('src'), 'internal');
});

test('UI URL decoration excludes files, download routes, APIs and off-origin URLs', () => {
  const {api} = setup();
  for (const value of ['/api/catalog/items', '/static/favicon.svg', '/serve_video/a.mp4',
    '/resources/id/asset/cover', '/catalog/video/id', 'https://example.com/resources/id/', '//example.com/', '#related']) {
    assert.equal(api.withUI(value, 'workbench', 'http://localhost/navigator/'), value);
  }
  for (const value of ['/navigator/', '/navigator/views/id/', '/resources/id/versions/', '/image/a.jpg',
    '/video/a.mp4', '/EAGLE_folder/id/', '/EAGLE_image/id/', '/catalog/duplicate-review/', '/route-guide/', '/ui-lab/']) {
    assert.equal(new URL(api.withUI(value, 'workbench', 'http://localhost/'), 'http://localhost').searchParams.get('ui'), 'workbench');
  }
});

test('entering Lab from baseline captures the live query and anchor without requiring a UI preference', () => {
  const {root} = setup();
  const link = element('A', {href: '/ui-lab/', 'data-ui-lab-entry': ''});
  root.click({target: {closest: () => link}});
  const lab = new URL(link.getAttribute('href'), 'http://localhost/');
  const previous = new URL(lab.searchParams.get('return_to'), 'http://localhost/');
  assert.deepEqual(previous.searchParams.getAll('tags'), ['A', 'B']);
  assert.equal(previous.hash, '#item-one');
  assert.equal(lab.searchParams.has('ui'), false);
});


test('retired reader UI normalizes to baseline while preserving filters and nested return anchor', () => {
  const {window, root, api} = setup('http://localhost/navigator/?ui=reader&q=design&source=local&source=eagle&tags=A&tags=B&seed=42#item-one');
  const current = new URL(window.location.href);
  assert.equal(current.searchParams.get('ui'), 'baseline');
  assert.equal(current.searchParams.get('q'), 'design');
  assert.deepEqual(current.searchParams.getAll('source'), ['local', 'eagle']);
  assert.deepEqual(current.searchParams.getAll('tags'), ['A', 'B']);
  assert.equal(current.searchParams.get('seed'), '42');
  assert.equal(current.hash, '#item-one');
  assert.equal(root.documentElement.dataset.ui, 'baseline');
  const destination = new URL(api.withUI('/resources/one/?return_to=%2Fnavigator%2F%3Ftags%3DA%26tags%3DB%23item-one', 'reader', current), current);
  assert.equal(destination.searchParams.get('ui'), 'baseline');
  const returned = new URL(destination.searchParams.get('return_to'), current);
  assert.equal(returned.searchParams.get('ui'), 'baseline');
  assert.deepEqual(returned.searchParams.getAll('tags'), ['A', 'B']);
  assert.equal(returned.hash, '#item-one');
});


test('inventory pages preserve appearance while batch and API destinations stay undecorated', () => {
  const {api} = setup();
  for (const path of ['/library/', '/library/overview/', '/library/sources/', '/library/classification/', '/library/modes/', '/library/album-credit-review/', '/library/items/one/']) {
    const target = new URL(api.withUI(path + '?source=local&sort=title#inventory-items', 'workbench', 'http://localhost'), 'http://localhost');
    assert.equal(target.searchParams.get('ui'), 'workbench');
    assert.equal(target.searchParams.get('source'), 'local');
    assert.equal(target.hash, '#inventory-items');
  }
  for (const path of ['/library/batch/', '/api/catalog/items/one']) {
    assert.equal(api.withUI(path, 'workbench', 'http://localhost'), path);
  }
});

test('smart collection navigation follows appearance changes without decorating delete actions', () => {
  const {api} = setup();
  for (const path of ['/library/collections/', '/library/collections/new/', '/library/collections/custom-one/edit/',
    '/home/', '/home/non-h/', '/home/h/', '/home/music/', '/collections/custom-one/',
    '/home/collections/', '/home/h/collections/', '/library/collections/home/',
    '/library/collections/custom-one/home/']) {
    const target = new URL(api.withUI(path + '?ui=baseline#rules', 'workbench', 'http://localhost'), 'http://localhost');
    assert.equal(target.searchParams.get('ui'), 'workbench', path);
    assert.equal(target.hash, '#rules');
  }
  const action = '/library/collections/custom-one/delete/';
  assert.equal(api.withUI(action, 'workbench', 'http://localhost'), action);
});

test('preference management tabs and Lab return follow the current appearance', () => {
  const {window, root, api} = setup('http://localhost/library/preferences/?profile_mode=music&page=2&ui=baseline#feedback');
  const tab = element('A', {href: '/library/preferences/?profile_mode=h&page=2&ui=baseline#feedback'});
  root.links.push(tab);
  api.controller.apply('workbench');
  const target = new URL(tab.getAttribute('href'), window.location.href);
  assert.equal(target.searchParams.get('ui'), 'workbench');
  assert.equal(target.searchParams.get('profile_mode'), 'h');
  assert.equal(target.searchParams.get('page'), '2');
  assert.equal(target.hash, '#feedback');
  const lab = new URL('/ui-lab/', window.location.href);
  lab.searchParams.set('return_to', '/library/preferences/?profile_mode=music&page=2&ui=baseline#feedback');
  const decorated = new URL(api.withUI(lab.pathname + lab.search, 'workbench', window.location.href), window.location.href);
  const returned = new URL(decorated.searchParams.get('return_to'), window.location.href);
  assert.equal(returned.searchParams.get('ui'), 'workbench');
  assert.equal(returned.searchParams.get('profile_mode'), 'music');
  assert.equal(returned.searchParams.get('page'), '2');
  assert.equal(returned.hash, '#feedback');
});
