import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../static/js/catalog_preferences.js', import.meta.url), 'utf8');

function harness({mode = 'music', value = 'none', response, fetcher} = {}) {
  const query = {mode, sources: ['local', 'bookmarks'], folder: 'Studies', archive: 'archived'};
  const status = {textContent: ''};
  const summary = {textContent: ''};
  const reapply = {hidden: true, href: ''};
  const group = {dataset: {preferenceMode: mode, preferenceCurrent: value},
    querySelector: () => status, querySelectorAll: () => [like, dislike]};
  const item = {dataset: {navigatorItem: 'a'.repeat(32)}};
  const button = name => ({dataset: {preferenceValue: name}, disabled: false,
    attrs: {'aria-pressed': String(value === name)}, setAttribute(key, value) { this.attrs[key] = value; },
    closest: selector => selector === '[data-preference-controls]' ? group : item});
  const like = button('like'), dislike = button('dislike');
  const requests = [];
  const document = {
    querySelector: selector => ({'[data-navigator-query-payload]': {dataset: {navigatorQueryPayload: JSON.stringify(query)}},
      '[data-preference-summary]': summary, '[data-preference-reapply]': reapply})[selector],
    addEventListener(name, listener) { this[name] = listener; },
  };
  const location = {origin: 'http://localhost', href: 'http://localhost/navigator/?mode=music&source=local&source=bookmarks&sort=personalized&reverse=1&cursor=old&context=saved&resume_scroll=80&view=list&shape=square#item-old'};
  const window = {document, location, fetch: async (url, options) => {
    requests.push({url, options});
    return fetcher ? fetcher(url, options) : response || {ok: true, json: async () => ({value: JSON.parse(options.body).value, profile: {count: 1}})};
  }};
  vm.runInNewContext(source, {window, URL});
  const click = control => document.click({target: {closest: () => control}});
  return {like, dislike, group, status, summary, reapply, requests, click};
}

test('explicit feedback uses the rendered mode and source scope; reapply resets paging only', async () => {
  const h = harness();
  await h.click(h.like);
  assert.deepEqual(JSON.parse(h.requests[0].options.body), {mode: 'music', value: 'like'});
  const endpoint = new URL(h.requests[0].url);
  assert.equal(endpoint.searchParams.get('mode'), 'music');
  assert.deepEqual(endpoint.searchParams.getAll('source'), ['local', 'bookmarks']);
  assert.equal(endpoint.searchParams.get('archive'), 'archived');
  assert.equal(h.like.attrs['aria-pressed'], 'true');
  assert.equal(h.dislike.attrs['aria-pressed'], 'false');
  assert.equal(h.reapply.hidden, false);
  const target = new URL(h.reapply.href);
  assert.equal(target.searchParams.get('reverse'), '1');
  assert.equal(target.searchParams.get('view'), 'list');
  assert.equal(target.searchParams.get('shape'), 'square');
  assert.deepEqual(target.searchParams.getAll('source'), ['local', 'bookmarks']);
  assert.equal(target.searchParams.has('cursor'), false);
  assert.equal(target.searchParams.has('context'), false);
  assert.equal(target.hash, '');
  assert.match(h.status.textContent, /已儲存/);
});

test('clicking the selected feedback clears it; switching does not accumulate duplicate votes', async () => {
  const h = harness({mode: 'nsfw', value: 'like'});
  await h.click(h.like);
  assert.equal(JSON.parse(h.requests[0].options.body).value, 'none');
  assert.equal(h.group.dataset.preferenceCurrent, 'none');
  await h.click(h.dislike);
  assert.equal(JSON.parse(h.requests[1].options.body).value, 'dislike');
  assert.equal(h.like.attrs['aria-pressed'], 'false');
  assert.equal(h.dislike.attrs['aria-pressed'], 'true');
});

test('in-flight clicks cannot send duplicate votes and errors leave the previous state usable', async () => {
  let resolve;
  const h = harness({value: 'like', fetcher: () => new Promise(done => { resolve = done; })});
  const pending = h.click(h.dislike);
  assert.equal(h.dislike.disabled, true);
  await h.click(h.dislike);
  assert.equal(h.requests.length, 1);
  resolve({ok: false, json: async () => ({error: '模式已切換，請重新整理。'})});
  await pending;
  assert.equal(h.group.dataset.preferenceCurrent, 'like');
  assert.equal(h.like.attrs['aria-pressed'], 'true');
  assert.equal(h.dislike.disabled, false);
  assert.match(h.status.textContent, /模式已切換/);
  assert.equal(h.reapply.hidden, true);
});

test('network failures are retryable and messages stay plain text', async () => {
  const h = harness({fetcher: () => { throw Error('<img onerror=alert(1)>'); }});
  await h.click(h.like);
  assert.equal(h.status.textContent, '<img onerror=alert(1)>');
  assert.equal(h.like.disabled, false);
  assert.equal(h.group.dataset.preferenceCurrent, 'none');
});
