// The collection tools remain usable if this optional enhancement fails.
const root = document.querySelector('[data-home-scope]');
const host = document.createElement('div');
host.id = 'home-layout';
const shadow = host.attachShadow({ mode: 'open' });
shadow.innerHTML = `<link rel="stylesheet" href="/static/css/home_layout.css">
<div id="layout">
<header>
  <a class="organize" href="#main-content">整理主題</a>
  <button id="theme" aria-label="切換明暗"></button>
  <select id="design" aria-label="切換首頁版面">
    <option value="native">01　原生設計</option>
    <option value="youtube">02　YouTube</option>
    <option value="giga">03　TubePress Giga</option>
    <option value="pin">04　Pinterest</option>
  </select>
</header>
<div class="content"><p>正在載入收藏…</p></div>
<dialog><button aria-label="關閉"></button><div></div></dialog>
</div>`;
const $ = (selector) => shadow.querySelector(selector);
const layout = $('#layout');
const main = $('.content'),
  design = $('#design'),
  search = document.getElementById('home-q'),
  modal = $('dialog');
const types = ['主題', '影片', '漫畫／圖集'];
const params = new URLSearchParams(location.search);
const offsets = [0, 1, 2].map(type => Number(params.get('mix' + type)) >>> 0);
function rotated(items, type, distance = offsets[type]) {
  const fixed = items.filter(item => item.pinned);
  const pool = items.filter(item => !item.pinned);
  const step = distance % (pool.length || 1);
  return [...fixed, ...pool.slice(step), ...pool.slice(0, step)];
}
function scoped(url) {
  const target = new URL(url, location.origin);
  for (const key of ['source', 'sources', 'ui']) {
    for (const value of params.getAll(key)) target.searchParams.append(key, value);
  }
  return target.pathname + target.search;
}
for (const a of shadow.querySelectorAll('a[href^="/"]')) a.href = scoped(a.getAttribute('href'));
const routes = [
  root.querySelector('.home-directory-link').getAttribute('href'),
  ...['video', 'album'].map((channel) => scoped('/navigator/?channel=' + channel + '&mode=nsfw')),
];
const paths = {
  theme: 'M21 12A9 9 0 1 1 3 12a9 9 0 1 1 18 0 M12 3v18',
  next: 'M9 5l7 7-7 7',
  close: 'M6 6l12 12M6 18L18 6',
  shuffle: 'M3 6h3c5 0 7 12 12 12h3m-3-3 3 3-3 3M3 18h3q2 0 4-3M14 9q2-3 4-3h3m-3-3 3 3-3 3',
  saved: 'M5 3h14v18l-7-5-7 5Z',
};
const icon = (key) => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + paths[key] + '"/></svg>';
const esc = (value) =>
  String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');
const local = (url) => url?.startsWith('/') && new URL(url, location.href).origin === location.origin;
const clean = (node) => node?.textContent.trim().replace(/\s+/g, ' ') || '';
// Shadow DOM links don't pass through legacy_urls.js's document-level handler.
function itemLink(url) {
  return params.has('ui')
    ? window.FlowinoneUI.withUI(url, document.documentElement.dataset.ui, location.href)
    : url;
}
const saved = new Set();
const pending = new Set([1, 2]),
  failed = new Set();
let lists = [],
  filter = -1,
  source = '',
  order = '',
  scheme;
const mode = () => design.value;
const isPin = () => mode() === 'pin';
const isNative = () => mode() === 'native';
search.placeholder = '搜尋本頁主題與作品';
search.setAttribute('aria-label', search.placeholder);
$('#theme').innerHTML = icon('theme');
$('dialog button').innerHTML = icon('close');
$('dialog button').onclick = () => modal.close();
modal.onclick = (e) => {
  if (e.target === modal) modal.close();
};

// Parse the existing server-rendered cards in an inert template. Only use local links and thumbnails.
async function load(url, type) {
  const res = await fetch(url, { headers: { 'X-Flowinone-Fragment': 'gallery' } });
  if (!res.ok) throw Error(res.status);
  const template = document.createElement('template');
  template.innerHTML = await res.text();
  return readCards(template.content, type);
}
function readCards(container, type) {
  const items = [];
  for (const card of container.querySelectorAll(type ? '.gallery-card' : '.home-collection')) {
    const link = card.querySelector(type ? '.gallery-card-media' : '.collection-card');
    const raw = link?.getAttribute('href');
    if (!local(raw)) continue;
    const href = itemLink(raw);
    if (items.some((i) => i.href === href)) continue;
    const images = [...link.querySelectorAll('img')].map((img) => img.getAttribute('src')).filter(local);
    const progress = link.querySelector('progress');
    if (!images.length) images.push('/static/default_thumbnail.svg');
    const meta = type
      ? clean(card.querySelector('.album-card-meta,.video-card-meta'))
      : [...card.querySelectorAll('.home-counts span')].map(clean).join(' · ');
    items.push({
      type,
      pinned: card.hasAttribute('data-home-pinned'),
      href,
      images,
      title: clean(card.querySelector('h3')),
      meta,
      source: type ? meta.split(' · ')[0] : '',
      duration: clean(link.querySelector('.gallery-duration-badge')),
      percent: progress ? 100 * progress.position : 0,
    });
  }
  return items;
}
function card(item) {
  const { title, meta, images, type, duration, percent, href } = item;
  const pics = images.slice(0, type || mode() === 'giga' ? 1 : 3);
  const badge = duration || (mode() === 'giga' || isPin() ? types[type] : '');
  const mark = saved.has(item);
  return `<article class="tile t${type}">
    <a href="${esc(href)}" title="${esc(title)}" ${isPin() ? 'data-preview' : ''}>
      <div class="thumb n${pics.length}">
        ${pics.map((url) => `<img loading="lazy" alt="" src="${esc(url)}">`).join('')}
        ${badge ? `<span>${esc(badge)}</span>` : ''}
        ${percent > 0 ? `<i style="width:${percent}%"></i>` : ''}
      </div>
      <div class="copy"><b class="vc-title">${esc(title)}</b><small>${esc(meta)}</small></div>
    </a>
    ${isPin() ? `<button class="save" aria-pressed="${mark}" title="僅在本頁暫存">${mark ? '已暫存' : '暫存'}</button>` : ''}
  </article>`;
}
function shelfLimit(type) {
  return type === 2 ? 6 : type === 1 && isNative() ? 5 : 4;
}
function shelf(type, items) {
  const limit = shelfLimit(type);
  const names = isNative() ? ['精選主題', '推薦影片', '漫畫／圖集'] : ['探索主題', '推薦影片', '漫畫／圖集'];
  const heading = filter === -1 && !search.value ? names[type] : types[type];
  return `<section class="shelf">
    <div class="row"><h2>${heading}</h2>
    ${items.length > limit && filter === -1 && !search.value ? `<button data-mix="${type}">${icon('shuffle')}換一批</button>` : ''}
    <a href="${esc(routes[type])}">全部${types[type]}${icon('next')}</a></div>
    <div class="grid" style="--cols:${limit}">${items
      .slice(0, filter === -1 && !search.value ? limit : Infinity)
      .map(card)
      .join('')}</div>
    </section>`;
}
function controls() {
  const labels = ['全部', ...types, '本頁暫存'];
  const chips = labels
    .slice(0, isPin() ? 5 : 4)
    .map(
      (name, i) =>
        `<button class="chip" data-filter="${i - 1}" aria-pressed="${filter === i - 1}">${name}</button>`,
    )
    .join('');
  if (isNative()) return '';
  if (mode() === 'youtube')
    return `<div class="row chips" role="group" aria-label="本頁內容類型">${chips}</div>`;
  if (isPin())
    return `<div class="row chips"><h1>探索收藏</h1>${chips}<button data-mix="all">${icon('shuffle')}換一批</button></div>`;
  const sources = [
    ...new Set(
      lists
        .flat()
        .map((x) => x.source)
        .filter(Boolean),
    ),
  ];
  return `<h1>探索收藏</h1><div class="row chips">${chips}
    <select id="source" ${filter === 0 ? 'disabled' : ''} aria-label="作品來源"><option value="">全部來源</option>${sources.map((s) => `<option ${source === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
    <select id="order" aria-label="排序"><option value="">推薦順序</option><option value="title" ${order ? 'selected' : ''}>依名稱排序</option></select>
    <small id="count"></small></div>`;
}
// The Pinterest template's shortest-column layout, with ratios from this library.
function wall(items) {
  const target = $('.wall');
  const cols = Array.from({ length: 6 }, () =>
    Object.assign(document.createElement('div'), { className: 'wall-col', h: 0 }),
  );
  const width = (target.clientWidth - 80) / 6;
  for (const item of items) {
    const col = cols.reduce((a, b) => (b.h < a.h - 1 ? b : a));
    col.insertAdjacentHTML('beforeend', card(item));
    col.h += width * [0.75, 0.5625, 1.36][item.type] + 76;
  }
  target.replaceChildren(...cols);
}
function refresh() {
  const query = search.value.trim().toLowerCase();
  const groups = lists.map((list) =>
    list.filter(
      (x) =>
        (filter === -1 || x.type === filter || (filter === 3 && saved.has(x))) &&
        (!source || source === x.source) &&
        (x.title + ' ' + x.meta).toLowerCase().includes(query),
    ),
  );
  const feed = $('#feed');
  const sequence = isPin() ? [2, 1, 0, 2, 1, 2] : [0, 1, 2, 1, 2];
  const queues = groups.map((g) => g.slice());
  const items = [];
  while (queues.some((q) => q.length))
    for (const i of sequence) if (queues[i].length) items.push(queues[i].shift());
  if (order) items.sort((a, b) => a.title.localeCompare(b.title, 'zh-Hant'));
  if ($('#count')) $('#count').textContent = '本頁 ' + items.length + ' 筆';
  if (!items.length && (pending.size || root.querySelector('[aria-busy=true]'))) feed.innerHTML = '';
  else if (!items.length)
    feed.innerHTML = `<p>${filter === 3 && !saved.size ? '還沒暫存作品，將滑鼠移到封面即可暫存。' : '本頁沒有符合的項目。'}</p>`;
  else if (isPin()) {
    feed.innerHTML = '<div class="wall"></div>';
    wall(items);
  } else if (mode() === 'giga') feed.innerHTML = '<div class="grid">' + items.map(card).join('') + '</div>';
  else
    feed.innerHTML = (isNative() ? [0, 1, 2] : [1, 0, 2])
      .map((i) => (groups[i].length ? shelf(i, groups[i]) : ''))
      .join('');
}
function render() {
  layout.className = mode();
  layout.dataset.theme = scheme || (isNative() || mode() === 'giga' ? 'dark' : 'light');
  if (!lists.length) return;
  main.innerHTML =
    controls() +
    '<div id="feed"></div>' +
    lists
      .map((list, i) =>
        pending.has(i)
          ? `<p role="status">正在載入${types[i]}…</p>`
          : !failed.has(i)
            ? ''
            : `<p>未取得${types[i]}，<a href="${esc(routes[i])}">前往瀏覽頁</a></p>`,
      )
      .join('');
  refresh();
}
main.onchange = (e) => {
  if (e.target.id === 'source') source = e.target.value;
  else order = e.target.value;
  refresh();
};
main.onclick = (e) => {
  const el = e.target.closest('button,a');
  if (!el) return;
  const { filter: f, mix } = el.dataset;
  if (f !== undefined) {
    filter = Number(f);
    source = '';
    render();
  }
  if (mix !== undefined) {
    // Advance through the server's balanced order without breaking up
    // the diversity windows or displacing manually pinned collections.
    const destination = new URL(location.href);
    for (const type of mix === 'all' ? [0, 1, 2] : [Number(mix)]) {
      const fixed = lists[type].filter(item => item.pinned);
      const pool = lists[type].filter(item => !item.pinned);
      if (pool.length < 2) continue;
      const step = Math.max(1, (shelfLimit(type) - fixed.length) % pool.length);
      offsets[type] = (offsets[type] + step) % pool.length;
      destination.searchParams.set('mix' + type, offsets[type]);
      lists[type] = rotated(lists[type], type, step);
    }
    history.replaceState(history.state, '', destination);
    refresh();
  }
  if (!isPin() || e.metaKey || e.ctrlKey || e.shiftKey) return;
  const tile = el.closest('.tile');
  if (!tile) return;
  const item = lists.flat().find((x) => x.href === tile.querySelector('a').getAttribute('href'));
  if (el.matches('.save')) {
    if (saved.has(item)) saved.delete(item);
    else saved.add(item);
    el.textContent = saved.has(item) ? '已暫存' : '暫存';
    el.setAttribute('aria-pressed', saved.has(item));
    if (filter === 3) refresh();
  } else {
    e.preventDefault();
    $('dialog div').innerHTML =
      card(item) + `<a class="open" href="${esc(item.href)}">開啟${types[item.type]}${icon('next')}</a>`;
    $('dialog .save').remove();
    modal.showModal();
  }
};
function reset() {
  filter = -1;
  source = order = search.value = '';
  render();
  scrollTo(0, 0);
}
$('#theme').onclick = () => {
  scheme = layout.dataset.theme === 'dark' ? 'light' : 'dark';
  layout.dataset.theme = scheme;
};
search.oninput = () => {
  if (lists.length) refresh();
};
const preference = 'flowinone:home-layout:nsfw';
design.onchange = () => {
  try {
    localStorage.setItem(preference, mode());
  } catch {}
  history.replaceState(null, '', '#' + mode());
  scheme = null;
  reset();
};

function selectLayout() {
  design.value = location.hash.slice(1);
  if (!mode()) {
    try {
      design.value = localStorage.getItem(preference) ?? localStorage.getItem('flowinone:home-layout:h');
    } catch {}
  }
  if (!mode()) design.value = 'native';
}
selectLayout();
render();
shadow.addEventListener(
  'error',
  (event) => {
    const image = event.target;
    if (image.matches('.thumb img') && image.getAttribute('src') !== '/static/default_thumbnail.svg') {
      image.src = '/static/default_thumbnail.svg';
    }
  },
  true,
);
const css = $('link');
await new Promise((resolve, reject) => {
  css.onload = resolve;
  css.onerror = reject;
  host.hidden = true;
  root.before(host);
});
host.hidden = false;
host.inert = document.querySelector('#main-content').inert;
// Keep the original source, mode and collection tools below the feed.
const notice = root.querySelector('.resource-alert');
if (notice) {
  const status = document.createElement('p');
  status.className = 'notice';
  status.role = 'status';
  status.textContent = clean(notice);
  main.before(status);
}

const part = root.querySelector('[data-fragment-part="home-shelves"]');
function updateTopics() {
  lists[0] = rotated(readCards(part, 0), 0);
  render();
}
lists = [[], [], []];
document.addEventListener('flowinone:fragment-loaded', (event) => {
  if (event.detail?.contains(part)) updateTopics();
});
updateTopics();
async function loadWorks(type) {
  try {
    lists[type] = rotated(await load(routes[type], type), type);
  } catch {
    failed.add(type);
  } finally {
    pending.delete(type);
    render();
  }
}
window.addEventListener('hashchange', () => {
  if (![...design.options].some((option) => option.value === location.hash.slice(1))) return;
  selectLayout();
  scheme = null;
  modal.close();
  reset();
});

await Promise.all([1, 2].map(loadWorks));
