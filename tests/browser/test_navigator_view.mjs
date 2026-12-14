import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = ['templates/components/_browse_paths.js', 'static/js/navigator_view.js']
  .map(path => fs.readFileSync(new URL('../../' + path, import.meta.url), 'utf8'))
  .join('\n');

function harness(storedView = null, {href = 'http://localhost/navigator/?scope=all', extraLinks = [], session = new Map()} = {}) {
  const params = new URL(href).searchParams;
  const mixed = params.get('scope') === 'all' && !params.get('channel');
  const gallery = {dataset: {galleryView: 'grid', galleryDefaultView: mixed ? 'masonry' : 'grid'}};
  const buttons = ['grid', 'masonry'].map((view) => ({
    dataset: {galleryViewOption: view},
    attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener(name, handler) { this[name] = handler; },
  }));
  const values = new Map(storedView ? [['flowinone-gallery-view', storedView]] : []);
  const location = {href, origin: 'http://localhost', assign(value) { this.href = value; this.assigned = value; }};
  const readingLink = {href: 'http://localhost/resources/resource-1/?return_to=%2Fnavigator%2F%3Fscope%3Dall%26tags%3DML%23item-example'};
  const listeners = new Map();
  const window = {
    document: {
      querySelector: (selector) => selector === '[data-gallery-view]' ? gallery : null,
      querySelectorAll: (selector) => ({
        '[data-gallery-view-option]': buttons,
        'a[href]': [readingLink, ...extraLinks],
      }[selector] || []),
      addEventListener: (event, listener) => listeners.set(event, listener),
    },
    location,
    history: {replaceState(_state, _title, value) { location.href = new URL(value, location.href).toString(); }},
    localStorage: {
      getItem: (key) => values.get(key) || null,
      setItem: (key, value) => values.set(key, value),
    },
    sessionStorage: {
      getItem: (key) => session.get(key) || null,
      setItem: (key, value) => session.set(key, value),
    },
  };
  vm.runInNewContext(source, {window, URL});
  const setColumns = (columns) => {
    gallery.dataset.galleryColumns = columns;
    listeners.get('flowinone:columns-changed')();
  };
  return {gallery, buttons, values, location, readingLink, setColumns};
}

test('one column keeps the mounted results and restores masonry after a reload', () => {
  const session = new Map();
  const {gallery, buttons, values, location, setColumns} = harness(null, {session});
  const sameGallery = gallery;
  buttons[1].click();
  setColumns('1');
  assert.equal(gallery, sameGallery);
  assert.equal(gallery.dataset.galleryView, 'list');
  assert.equal(buttons[1].attrs['aria-pressed'], 'true');
  assert.equal(buttons[0].attrs['aria-pressed'], 'false');
  assert.ok(buttons.every(button => button.disabled));
  assert.equal(values.size, 0);
  assert.equal(new URL(location.href).searchParams.get('view'), 'list');
  const reloaded = harness(null, {href: location.href, session});
  assert.equal(reloaded.gallery.dataset.galleryView, 'list');
  reloaded.setColumns('4');
  assert.equal(reloaded.gallery.dataset.galleryView, 'masonry');
  assert.ok(reloaded.buttons.every(button => !button.disabled));
  assert.equal(new URL(reloaded.location.href).searchParams.get('view'), null);
});

test('an unknown saved mode falls back to the collection wall', () => {
  assert.equal(harness('unknown').gallery.dataset.galleryView, 'masonry');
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
  assert.equal(harness('knowledge').gallery.dataset.galleryView, 'masonry');
  assert.equal(harness('shelf').gallery.dataset.galleryView, 'masonry');
});

test('mixed collections default to masonry even when a browser has an older list preference', () => {
  assert.equal(harness('list').gallery.dataset.galleryView, 'masonry');
  const result = harness('list', {href: 'http://localhost/navigator/?scope=all&view=grid'});
  assert.equal(result.gallery.dataset.galleryView, 'grid');
  assert.equal(new URL(result.location.href).searchParams.get('view'), 'grid');
  assert.equal(result.values.get('flowinone-gallery-view'), 'list');
});

test('reading links return to the same layout and theme', () => {
  const result = harness();
  result.setColumns('1');
  const returnUrl = new URL(new URL(result.readingLink.href, 'http://localhost').searchParams.get('return_to'), 'http://localhost');
  assert.equal(returnUrl.searchParams.get('tags'), 'ML');
  assert.equal(returnUrl.searchParams.get('view'), 'list');
  assert.equal(returnUrl.hash, '#item-example');
});

test('masonry carries through filters and return links in a non-video gallery', () => {
  const filter = {href: 'http://localhost/navigator/?scope=all&tags=ML'};
  const video = {href: 'http://localhost/navigator/?channel=video'};
  const skip = {href: 'http://localhost/navigator?scope=all#main-content', getAttribute: () => '#main-content'};
  const result = harness(null, {href: 'http://localhost/navigator?scope=all', extraLinks: [filter, video, skip]});
  result.buttons[1].click();
  assert.equal(result.gallery.dataset.galleryView, 'masonry');
  assert.equal(result.buttons[1].attrs['aria-pressed'], 'true');
  assert.equal(new URL(filter.href, result.location.href).searchParams.get('view'), null);
  assert.equal(new URL(video.href).searchParams.get('view'), null);
  assert.equal(skip.href, 'http://localhost/navigator?scope=all#main-content');
  const detail = new URL(result.readingLink.href, result.location.href);
  assert.equal(new URL(detail.searchParams.get('return_to'), detail).searchParams.get('view'), null);
  assert.equal(harness(null, {href: result.location.href}).gallery.dataset.galleryView, 'masonry');
});

test('album reading links update their own layout while preserving the outer cover list', () => {
  const outer = '/navigator/?channel=album&q=cover&view=list#item-cover';
  const reading = new URL('http://localhost/navigator/?channel=album&album_reading=1&target=eagle_folder%3Alibrary%3Abook&view=list');
  reading.searchParams.set('return_to', outer);
  const batch = {href: `${reading.href}&cursor=next`, hasAttribute: (name) => name === 'data-browse-link'};
  const cover = {href: `http://localhost${outer}`, hasAttribute: (name) => name === 'data-album-return'};
  const result = harness(null, {href: reading.href, extraLinks: [batch, cover]});
  result.setColumns('4');
  const updated = new URL(batch.href, 'http://localhost');
  assert.equal(updated.searchParams.get('view'), null);
  assert.equal(updated.searchParams.get('return_to'), outer);
  assert.equal(updated.searchParams.get('cursor'), 'next');
  assert.equal(updated.searchParams.get('album_reading'), '1');
  assert.equal(cover.href, `http://localhost${outer}`);
  result.setColumns('1');
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('view'), 'list');
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('return_to'), outer);
});

test('an album opens in grid while its return URL captures the cover layout', () => {
  const cover = '/navigator/?channel=album&q=cover#item-cover';
  const book = {href: `http://localhost/albums/book/?return_to=${encodeURIComponent(cover)}`};
  const result = harness(null, {href: `http://localhost${cover}`, extraLinks: [book]});
  result.setColumns('1');
  const url = new URL(book.href, 'http://localhost');
  assert.equal(url.searchParams.get('view'), null);
  const back = new URL(url.searchParams.get('return_to'), 'http://localhost');
  assert.equal(back.searchParams.get('view'), 'list');
  assert.equal(back.hash, '#item-cover');
});

test('new source folders use grid while pagination and media return retain the current view', () => {
  const folder = {href: 'http://localhost/both/nested/?src=internal'};
  const batch = {href: 'http://localhost/EAGLE_stream/?offset=24&limit=24', hasAttribute: (name) => name === 'data-browse-link'};
  const media = {href: 'http://localhost/image/a.jpg?src=internal&return_to=%2Fboth%2Fnested%2F%3Fsrc%3Dinternal'};
  const external = {href: 'https://example.com/article'};
  const result = harness(null, {href: 'http://localhost/both/nested/?src=internal', extraLinks: [folder, batch, media, external]});
  result.setColumns('1');
  assert.equal(new URL(folder.href, 'http://localhost').searchParams.get('src'), 'internal');
  assert.equal(new URL(folder.href, 'http://localhost').searchParams.get('view'), null);
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('offset'), '24');
  assert.equal(new URL(batch.href, 'http://localhost').searchParams.get('view'), 'list');
  const returnUrl = new URL(new URL(media.href, 'http://localhost').searchParams.get('return_to'), 'http://localhost');
  assert.equal(returnUrl.searchParams.get('src'), 'internal');
  assert.equal(returnUrl.searchParams.get('view'), 'list');
  assert.equal(external.href, 'https://example.com/article');
});
