import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../static/js/navigator_view.js', import.meta.url), 'utf8');

function harness(storedView = null, {href = 'http://localhost/navigator/?scope=all', extraLinks = []} = {}) {
  const gallery = {dataset: {galleryView: 'grid'}};
  const buttons = ['grid', 'list'].map((view) => ({
    dataset: {galleryViewOption: view},
    attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener(name, handler) { this[name] = handler; },
  }));
  const values = new Map(storedView ? [['flowinone-gallery-view', storedView]] : []);
  const location = {href, origin: 'http://localhost', assign(value) { this.href = value; this.assigned = value; }};
  const viewInput = {value: ''};
  const readingLink = {href: 'http://localhost/resources/resource-1/?return_to=%2Fnavigator%2F%3Fscope%3Dall%26tags%3DML%23item-example'};
  const window = {
    document: {
      querySelector: (selector) => selector === '[data-gallery-view]' ? gallery : viewInput,
      querySelectorAll: (selector) => selector === '[data-gallery-view-option]' ? buttons : [readingLink, ...extraLinks],
    },
    location,
    history: {replaceState(_state, _title, value) { location.href = new URL(value, location.href).toString(); }},
    localStorage: {
      getItem: (key) => values.get(key) || null,
      setItem: (key, value) => values.set(key, value),
    },
  };
  vm.runInNewContext(source, {window, URL});
  return {gallery, buttons, values, location, viewInput, readingLink};
}

test('switching presentation keeps the same result nodes and saves the preference', () => {
  const {gallery, buttons, values} = harness();
  const sameGallery = gallery;
  buttons[1].click();
  assert.equal(gallery, sameGallery);
  assert.equal(gallery.dataset.galleryView, 'list');
  assert.equal(buttons[1].attrs['aria-pressed'], 'true');
  assert.equal(buttons[0].attrs['aria-pressed'], 'false');
  assert.equal(values.get('flowinone-gallery-view'), 'list');
  assert.equal(harness('list').gallery.dataset.galleryView, 'list');
});

test('an unknown saved mode falls back to the grid', () => {
  assert.equal(harness('unknown').gallery.dataset.galleryView, 'grid');
});

test('legacy modes migrate without loading a different page or losing the query', () => {
  for (const mode of ['continuous', 'list', 'knowledge', 'reader', 'single', 'linear', 'shelf']) {
    const oldUrl = `http://localhost/navigator/?scope=gallery&source=bookmarks&tags=ML&view=${mode}#item-example`;
    const result = harness(null, {href: oldUrl});
    const url = new URL(result.location.href);
    const expected = mode === 'shelf' ? 'grid' : 'list';
    assert.equal(result.gallery.dataset.galleryView, expected);
    assert.equal(result.location.assigned, undefined);
    assert.equal(url.searchParams.get('tags'), 'ML');
    assert.equal(url.searchParams.get('source'), 'bookmarks');
    assert.equal(url.hash, '#item-example');
    assert.equal(url.searchParams.get('view'), expected === 'list' ? 'list' : null);
  }
  assert.equal(harness('knowledge').gallery.dataset.galleryView, 'list');
  assert.equal(harness('shelf').gallery.dataset.galleryView, 'grid');
});

test('an explicit grid link overrides a saved list preference', () => {
  const result = harness('list', {href: 'http://localhost/navigator/?scope=all&view=grid'});
  assert.equal(result.gallery.dataset.galleryView, 'grid');
  assert.equal(result.viewInput.value, '');
  assert.equal(result.values.get('flowinone-gallery-view'), 'grid');
  assert.equal(harness(result.values.get('flowinone-gallery-view'), {href: result.location.href}).gallery.dataset.galleryView, 'grid');
});

test('reading links return to the same layout and theme', () => {
  const result = harness();
  result.buttons[1].click();
  const returnUrl = new URL(new URL(result.readingLink.href, 'http://localhost').searchParams.get('return_to'), 'http://localhost');
  assert.equal(returnUrl.searchParams.get('tags'), 'ML');
  assert.equal(returnUrl.searchParams.get('view'), 'list');
  assert.equal(returnUrl.hash, '#item-example');
});

test('album reading links update their own layout while preserving the outer cover list', () => {
  const outer = '/navigator/?channel=album&q=cover&view=list#item-cover';
  const reading = new URL('http://localhost/navigator/?channel=album&album_reading=1&target=eagle_folder%3Alibrary%3Abook&view=list');
  reading.searchParams.set('return_to', outer);
  const batch = {href: `${reading.href}&cursor=next`};
  const cover = {href: `http://localhost${outer}`, hasAttribute: (name) => name === 'data-album-return'};
  const result = harness(null, {href: reading.href, extraLinks: [batch, cover]});
  result.buttons[0].click();
  const updated = new URL(batch.href, 'http://localhost');
  assert.equal(updated.searchParams.get('view'), null);
  assert.equal(updated.searchParams.get('return_to'), outer);
  assert.equal(updated.searchParams.get('cursor'), 'next');
  assert.equal(updated.searchParams.get('album_reading'), '1');
  assert.equal(cover.href, `http://localhost${outer}`);
  result.buttons[1].click();
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('view'), 'list');
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('return_to'), outer);
});

test('opening an album after switching the cover layout captures that current layout', () => {
  const cover = '/navigator/?channel=album&q=cover#item-cover';
  const book = {href: `http://localhost/navigator/?channel=album&album_reading=1&return_to=${encodeURIComponent(cover)}`};
  const result = harness(null, {href: `http://localhost${cover}`, extraLinks: [book]});
  result.buttons[1].click();
  const url = new URL(book.href, 'http://localhost');
  assert.equal(url.searchParams.get('view'), 'list');
  const back = new URL(url.searchParams.get('return_to'), 'http://localhost');
  assert.equal(back.searchParams.get('view'), 'list');
  assert.equal(back.hash, '#item-cover');
});

test('source folders, pagination and media return links keep reading mode and source parameters', () => {
  const folder = {href: 'http://localhost/both/nested/?src=internal'};
  const batch = {href: 'http://localhost/EAGLE_stream/?offset=24&limit=24'};
  const media = {href: 'http://localhost/image/a.jpg?src=internal&return_to=%2Fboth%2Fnested%2F%3Fsrc%3Dinternal'};
  const external = {href: 'https://example.com/article'};
  const result = harness(null, {href: 'http://localhost/both/nested/?src=internal', extraLinks: [folder, batch, media, external]});
  result.buttons[1].click();
  assert.equal(new URL(folder.href, 'http://localhost').searchParams.get('src'), 'internal');
  assert.equal(new URL(folder.href, 'http://localhost').searchParams.get('view'), 'list');
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('offset'), '24');
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('view'), 'list');
  const returnUrl = new URL(new URL(media.href, 'http://localhost').searchParams.get('return_to'), 'http://localhost');
  assert.equal(returnUrl.searchParams.get('src'), 'internal');
  assert.equal(returnUrl.searchParams.get('view'), 'list');
  assert.equal(external.href, 'https://example.com/article');
});
