(function initializeGalleryMedia(global) {
  'use strict';
  const root = global.document;
  const gallery = root.querySelector('[data-gallery-view]');
  if (!gallery) return;
  const initialUrl = new URL(global.location.href);
  const albumReader = initialUrl.pathname.startsWith('/albums/') || initialUrl.searchParams.has('album_reading');
  const mixedBrowse = Boolean(gallery.closest('.mixed-browse'));
  const sharedMediaGallery = Boolean(gallery.closest('.media-gallery'));
  const detailPath = /^\/(?:watch|view|image|EAGLE_image|EAGLE_video|albums)\/|^\/catalog\/items\/[^/]+\/resume\//;
  const singleAlbum = root.querySelector('[data-single-album-reader]');
  const returningToMetadata = albumReader && global.history.state?.albumMetadataReturn;
  const namesKey = gallery.closest('.album-browse') ? 'flowinone-gallery-names-album-browse'
    : sharedMediaGallery ? 'flowinone-gallery-names-album' : 'flowinone-gallery-names';
  const continuous = () => gallery.dataset.galleryView === 'list';
  const videoChannel = Boolean(gallery.closest('.video-browse'));
  const autoGrid = () => videoChannel && !continuous();
  const usesMasonry = () => gallery.dataset.galleryView === 'masonry';
  const names = root.querySelector('[data-gallery-names-option]');
  let next = root.querySelector('[data-browse-next]');
  let status = root.querySelector('[data-browse-load-status]');
  const loadedCount = root.querySelector('[data-gallery-loaded-count]');
  const empty = root.querySelector('[data-gallery-empty]');
  const knownCards = new Set();
  const cardIds = new Set();
  const dirtyCards = new Set();
  const loadedPages = [];
  const rememberedRatios = new Map();
  let loading;
  let failed = false;
  let restoring = false;
  let retryRestore = false;
  let readyToLoad = false;
  let selectedCard;
  let restoredScroll;
  let layoutFrame = 0;
  let scrollFrame = 0;
  let prefetched;

  function updateShareLink() {
    const current = new URL(global.location.href);
    root.querySelectorAll('[data-context-share-url]').forEach((input) => {
      const url = new URL(input.value, current);
      ['view', 'shape', 'names'].forEach((key) => {
        if (current.searchParams.has(key)) url.searchParams.set(key, current.searchParams.get(key));
        else url.searchParams.delete(key);
      });
      input.value = url.href;
    });
  }

  function setNames(value) {
    const choice = ['auto', 'show', 'hide'].includes(value) ? value : 'auto';
    gallery.dataset.galleryNames = choice;
    if (names) names.value = choice;
    try { global.localStorage.setItem(namesKey, choice); } catch (_) { /* optional */ }
    const update = (url) => {
      if (choice === 'auto') url.searchParams.delete('names');
      else url.searchParams.set('names', choice);
    };
    const current = new URL(global.location.href);
    update(current);
    global.history.replaceState(global.history.state, '', current);
    root.querySelectorAll('a[href]').forEach((link) => {
      if (link.hasAttribute('data-entry') || link.hasAttribute('data-ui-fixed') || link.hasAttribute('data-album-return') || link.hasAttribute('data-album-resume')) return;
      const url = new URL(link.href, current);
      if (url.origin !== current.origin) return;
      const browseLink = url.pathname === '/navigator/' || url.pathname.startsWith('/navigator/views/')
        || /^\/albums\/[^/]+\/$/.test(url.pathname);
      if (url.searchParams.has('return_to') && (!browseLink || !albumReader)) {
        const back = new URL(url.searchParams.get('return_to'), current);
        if (back.origin !== current.origin) return;
        if (!albumReader && (videoChannel || detailPath.test(url.pathname))
            && link.closest('.gallery-card') && back.hash.startsWith('#item-')) {
          back.searchParams.delete('resume_scroll');
        }
        update(back);
        url.searchParams.set('return_to', back.pathname + back.search + back.hash);
      }
      if (browseLink || (!url.searchParams.has('return_to') && /^\/(both|folders|chrome|chrome_youtube|EAGLE_)/.test(url.pathname))) update(url);
      else if (!url.searchParams.has('return_to')) return;
      link.href = url.pathname + url.search + url.hash;
    });
    const form = root.querySelector('form.navigator-query');
    if (form) {
      let input = form.querySelector('input[name="names"]');
      if (!input) {
        input = root.createElement('input'); input.type = 'hidden'; input.name = 'names'; form.append(input);
      }
      input.value = choice;
    }
    scheduleLayout();
    updateShareLink();
  }

  let measuredRow, measuredGap;
  function layout() {
    layoutFrame = 0;
    const masonry = usesMasonry();
    gallery.classList.toggle('is-masonry-ready', masonry);
    const cards = [...dirtyCards];
    dirtyCards.clear();
    applySpans(cards, masonry);
  }
  function applySpans(cards, masonry) {
    const style = masonry ? global.getComputedStyle(gallery) : null;
    const row = masonry ? parseFloat(style.gridAutoRows) || 4 : 0;
    const gap = masonry ? parseFloat(style.rowGap) || 0 : 0;
    // A spacing change invalidates every span, even for fully decoded covers
    // whose border boxes have not changed.
    if (row !== measuredRow || gap !== measuredGap) {
      measuredRow = row;
      measuredGap = gap;
      cards = [...knownCards];
    }
    if (!cards.length) return false;
    const spans = cards.map(card => !masonry || card.hidden ? ''
      : `span ${Math.ceil((card.getBoundingClientRect().height + gap) / (row + gap))}`);
    let changed = false;
    cards.forEach((card, index) => {
      const span = spans[index];
      if (card.style.gridRowEnd === span) return;
      card.style.gridRowEnd = span;
      changed = true;
    });
    return changed;
  }
  function scheduleLayout(cards = knownCards) {
    for (const card of cards) dirtyCards.add(card);
    if (!layoutFrame) layoutFrame = global.requestAnimationFrame(layout);
  }
  function flushLayout() {
    if (layoutFrame) global.cancelAnimationFrame(layoutFrame);
    layout();
  }
  const resize = new global.ResizeObserver((entries) => {
    // Cover dimensions can change before load fires. Reserve the new space
    // before this paint. Only recalculate all cards when the tracks change.
    if (!usesMasonry() || !gallery.classList.contains('is-masonry-ready')) return;
    const cards = entries.map(entry => entry.target).filter(target => target !== gallery);
    if (applySpans(cards, true)) {
      // Writing spans resizes the parent. Re-arm it on the next frame to
      // avoid feeding our own changes back into this observer delivery.
      resize.unobserve(gallery);
      global.requestAnimationFrame(() => resize.observe(gallery));
    }
  });
  resize.observe(gallery);

  function acceptsMedia(media) {
    const twoColumnImage = sharedMediaGallery && gallery.dataset.galleryColumns === '2'
      && media.matches('.gallery-image-inline > img');
    return ((continuous() && !mixedBrowse) || twoColumnImage) && !media.getAttribute('src');
  }
  const queuedMedia = new Set();
  const activeMedia = new Set();
  function pumpMedia() {
    for (const media of queuedMedia) {
      if (activeMedia.size >= 3) break;
      queuedMedia.delete(media);
      if (acceptsMedia(media)) loadMedia(media);
    }
  }
  function loadMedia(media) {
    activeMedia.add(media);
    const loaded = media.tagName === 'VIDEO' ? 'loadedmetadata' : 'load';
    const timer = global.setTimeout(() => {
      media.removeAttribute('src');
      if (media.tagName === 'VIDEO') media.load();
      media.hidden = true;
      statusFor(media).hidden = false;
      finish();
    }, 20000);
    function finish() {
      global.clearTimeout(timer);
      media.removeEventListener(loaded, finish);
      media.removeEventListener('error', finish);
      activeMedia.delete(media);
      pumpMedia();
    }
    media.addEventListener(loaded, finish);
    media.addEventListener('error', finish);
    media.hidden = false;
    statusFor(media).hidden = true;
    media.src = media.dataset.mediaSrc;
    if (media.tagName === 'VIDEO') { media.preload = 'metadata'; media.load(); }
  }
  const statusFor = media => media.closest('[data-continuous-media]').querySelector('[role="status"]');
  const mediaObserver = new global.IntersectionObserver((entries) => {
    for (const {target, isIntersecting} of entries) {
      if (isIntersecting && acceptsMedia(target)) queuedMedia.add(target);
      else queuedMedia.delete(target);
    }
    pumpMedia();
  }, {rootMargin: '350px 0px'});
  gallery.addEventListener('flowinone:remove-card', event => {
    const card = event.target;
    if (!knownCards.delete(card)) return;
    cardIds.delete(card.id);
    dirtyCards.delete(card);
    resize.unobserve(card);
    const media = card.querySelector('[data-media-src]');
    if (media) {
      mediaObserver.unobserve(media);
      queuedMedia.delete(media);
    }
    if (loadedCount) loadedCount.textContent = String(cardIds.size);
    else {
      const total = root.querySelector('#navigator-results-heading [data-fragment-part="total"], #navigator-results-heading');
      if (total && !total.children.length) {
        total.textContent = total.textContent.replace(/[0-9][0-9,]*/, value =>
          Math.max(0, Number(value.replaceAll(',', '')) - 1).toLocaleString('zh-TW'));
      }
    }
    scheduleLayout();
  });
  function bindCards(cards = gallery.querySelectorAll('.gallery-card')) {
    cards.forEach((card) => {
      if (knownCards.has(card)) return;
      knownCards.add(card);
      cardIds.add(card.id);
      resize.observe(card, {box: 'border-box'});
      const thumb = card.querySelector('.gallery-card-media img');
      const media = card.querySelector('[data-media-src]');
      const ratio = rememberedRatios.get(card.id);
      if (ratio) [thumb, media].filter((image) => image?.tagName === 'IMG').forEach((image) => {
        image.width = ratio[0]; image.height = ratio[1];
      });
      const rememberRatio = (image) => {
        if (!image.naturalWidth) return;
        image.width = image.naturalWidth; image.height = image.naturalHeight;
        if (media?.tagName === 'IMG' && !media.naturalWidth) {
          media.width = image.naturalWidth; media.height = image.naturalHeight;
        }
        scheduleLayout([card]);
      };
      if (thumb) {
        thumb.addEventListener('load', () => rememberRatio(thumb));
        if (thumb.complete) rememberRatio(thumb);
      }
      if (media) {
        mediaObserver.observe(media);
        media.addEventListener('load', () => rememberRatio(media));
        media.addEventListener('loadedmetadata', () => {
          if (media.videoWidth) media.style.aspectRatio = `${media.videoWidth} / ${media.videoHeight}`;
        });
        media.addEventListener('error', () => {
          media.hidden = true;
          statusFor(media).hidden = false;
        });
        media.addEventListener('play', () => {
          gallery.querySelectorAll('video').forEach((other) => { if (other !== media) other.pause(); });
        });
      }
    });
    scheduleLayout(cards);
  }
  gallery.addEventListener('click', (event) => {
    const retry = event.target.closest('[data-media-retry]');
    if (!retry) return;
    const media = retry.closest('[data-continuous-media]').querySelector('[data-media-src]');
    if (activeMedia.has(media)) return;
    media.removeAttribute('src');
    queuedMedia.add(media);
    pumpMedia();
  });

  // Keep appended batches across a detail round trip, without storing media or HTML.
  const identity = new URL(global.location.href);
  ['view', 'shape', 'names', 'ui', 'resume_scroll', 'return_to'].forEach((key) => identity.searchParams.delete(key));
  // Catalog links are normalized on the server: an HTML form can include
  // empty fields and a different parameter order than a detail return link.
  // Use the validated query identity so both URLs replay the same batches.
  const catalogPage = root.querySelector('[data-navigator-query]');
  let catalogQuery;
  let positionIdentity = `${identity.pathname}${identity.search}`;
  if (catalogPage) {
    try {
      catalogQuery = JSON.parse(catalogPage.dataset.navigatorQueryPayload);
      positionIdentity = `catalog:${catalogPage.dataset.navigatorQuery}:${catalogQuery.limit}:${catalogQuery.cursor || ''}`;
    } catch (_) { /* Source pages and malformed payloads keep their URL identity. */ }
  }
  let generation = 0;
  const canPrefetchQuery = () => catalogQuery && !catalogQuery.favorite && !catalogQuery.unviewed
    && ['daily', 'recently_added', 'title', 'relevance', 'random', 'page_order', 'series_order'].includes(catalogQuery.sort);
  let canPrefetch = canPrefetchQuery();
  let storageKey = `flowinone-gallery-batches:${positionIdentity}`;
  let savedPosition;
  try {
    savedPosition = JSON.parse(global.sessionStorage.getItem(storageKey) || 'null');
    for (const [id, ratio] of savedPosition?.ratios || []) rememberedRatios.set(id, ratio);
  } catch (_) { /* optional */ }
  // A return to a selected cover or an appended batch can still start at scroll zero.
  const returningToCover = (autoGrid() || savedPosition?.coverReturn || savedPosition?.watchReturn) && savedPosition?.anchor
    && initialUrl.hash === '#' + savedPosition.anchor;
  let pendingRestore = (savedPosition?.scroll > 0 || savedPosition?.pages?.length || returningToCover)
    && (!singleAlbum || initialUrl.hash.startsWith('#item-'))
    && savedPosition.view === gallery.dataset.galleryView && initialUrl.searchParams.get('resume_scroll') !== '0'
    && catalogPage?.dataset.resumeScroll !== '0' ? savedPosition : null;
  const savePosition = () => {
    if (restoring || pendingRestore) return;
    const anchor = selectedCard || [...gallery.children].find((card) => card.getBoundingClientRect().bottom > 0 && !card.hidden);
    try {
      const ratios = [...gallery.children].map((card) => {
        const image = card.querySelector('.gallery-card-media img');
        return [card.id, image ? [image.naturalWidth || image.width, image.naturalHeight || image.height] : null];
      }).filter(([, ratio]) => ratio?.[0] && ratio?.[1]);
      global.sessionStorage.setItem(storageKey, JSON.stringify({pages: loadedPages, ratios, scroll: global.scrollY,
        anchor: anchor?.id, offset: anchor?.getBoundingClientRect().top || 0,
        view: gallery.dataset.galleryView, coverReturn: Boolean(selectedCard)}));
    } catch (_) { /* Browsing also works without storage. */ }
  };

  async function fetchBatch(url, options = {}) {
    const response = await global.fetch(url, {
      credentials: 'same-origin',
      headers: {'X-Flowinone-Fragment': 'gallery'},
      ...options,
    });
    if (!response.ok) throw new Error('batch unavailable');
    return response.text();
  }

  function discardPrefetch() {
    if (prefetched && prefetched.readyAt === undefined) prefetched.controller.abort();
    prefetched = undefined;
  }

  function prefetchNext() {
    const url = new URL(next.href, global.location.href);
    if (prefetched?.url === url.href || url.origin !== global.location.origin || loadedPages.includes(url.href)) return;
    discardPrefetch();
    const controller = new global.AbortController();
    const batch = {url: url.href, controller};
    // Buffer the fragment as text so the browser doesn't request its media.
    batch.body = fetchBatch(url, {signal: controller.signal, priority: 'low'}).then(html => {
      batch.readyAt = global.performance.now();
      return html;
    }).catch(() => null);
    prefetched = batch;
  }

  function loadNext(options) {
    if (!next || next.hidden) return Promise.resolve(false);
    const batchGeneration = generation;
    loading ??= appendNext(options).finally(() => {
      if (batchGeneration !== generation) return;
      loading = null;
      if (!restoring) global.requestAnimationFrame(maybeLoad);
    });
    return loading;
  }

  async function appendNext({keyboard = false} = {}) {
    const batchGeneration = generation;
    failed = false;
    next.setAttribute('aria-disabled', 'true');
    gallery.setAttribute('aria-busy', 'true');
    status.textContent = '載入中…';
    try {
      const url = new URL(next.href, global.location.href);
      if (url.origin !== global.location.origin || loadedPages.includes(url.href)) throw new Error('invalid next batch');
      const recent = prefetched?.url === url.href
        && (prefetched.readyAt === undefined || global.performance.now() - prefetched.readyAt < 5000);
      const prepared = recent ? prefetched : null;
      let html = prepared ? await prepared.body : null;
      if (batchGeneration !== generation) return false;
      if (!recent) discardPrefetch();
      if (prepared?.controller.signal.aborted) {
        status.textContent = '';
        return false;
      }
      if (next.href === url.href && html === null) html = await fetchBatch(url);
      if (batchGeneration !== generation) return false;
      if (next.href !== url.href) {
        status.textContent = '';
        return false;
      }
      const template = root.createElement('template');
      template.innerHTML = html;
      const page = template.content;
      const batch = page.querySelector('[data-gallery-view]');
      if (!batch) throw new Error('batch missing');
      if (catalogPage && page.querySelector('[data-navigator-query]')?.dataset.navigatorQuery !== catalogPage.dataset.navigatorQuery) {
        throw new Error('batch scope changed');
      }
      const ids = new Set();
      const cards = [...batch.children].filter((card) => {
        if (!card.matches('.gallery-card') || cardIds.has(card.id) || ids.has(card.id)) return false;
        ids.add(card.id);
        return true;
      });
      // A fetched batch carries its cursor in server-rendered return links.
      // Reading an appended card must return to the owning page so its stored
      // batch chain can be replayed, rather than opening only that later batch.
      const owner = new URL(global.location.href);
      owner.searchParams.delete('resume_scroll');
      cards.forEach((card) => card.querySelectorAll('a[href*="return_to="]').forEach((link) => {
        const destination = new URL(link.href, owner);
        if (destination.origin !== owner.origin || !destination.searchParams.has('return_to')) return;
        const cardReturn = new URL(destination.searchParams.get('return_to'), owner);
        const hash = cardReturn.hash === '#' + card.id ? cardReturn.hash : owner.hash;
        destination.searchParams.set('return_to', owner.pathname + owner.search + hash);
        link.href = destination.pathname + destination.search + destination.hash;
      }));
      gallery.append(...cards);
      loadedPages.push(url.href);
      const following = page.querySelector('[data-browse-next]');
      next.hidden = !following;
      if (following) next.href = following.href;
      status.textContent = following ? '' : '已全部載入';
      bindCards(cards);
      if (loadedCount) loadedCount.textContent = String(cardIds.size);
      if (empty && cards.length) empty.hidden = true;
      const search = root.querySelector('[data-browse-filter]');
      if (search?.value) search.dispatchEvent(new global.Event('input'));
      root.dispatchEvent(new global.CustomEvent('flowinone:items-added', {detail: {cards, next}}));
      // New cards otherwise occupy just one track until the next frame.
      if (usesMasonry()) flushLayout();
      if (keyboard && root.activeElement === next) cards[0]?.querySelector('.gallery-card-media')?.focus();
      return true;
    } catch (_) {
      if (batchGeneration !== generation) return false;
      failed = true;
      status.textContent = '載入失敗，按「載入下一批」重試。';
      return false;
    } finally {
      if (batchGeneration === generation) {
        discardPrefetch();
        next.removeAttribute('aria-disabled');
        gallery.removeAttribute('aria-busy');
      }
    }
  }
  function maybeLoad() {
    if (global.location.hash === '#album-related-heading') return;
    if (!readyToLoad || loading || restoring || failed || !next || next.hidden || root.hidden) return;
    const isContinuous = continuous();
    const isAutomaticGrid = autoGrid();
    if (!isContinuous && !isAutomaticGrid && !canPrefetch) return;
    // Restoration itself can fire scroll and intersection events at the footer.
    if (isAutomaticGrid && restoredScroll === global.scrollY && root.activeElement !== next) return;
    restoredScroll = undefined;
    const {top, bottom} = next.getBoundingClientRect();
    if (isContinuous ? top < global.innerHeight + 800 : isAutomaticGrid && top < global.innerHeight && bottom > 0) {
      void loadNext({keyboard: isAutomaticGrid && next.matches(':focus-visible')});
    } else if (!isContinuous && !isAutomaticGrid && canPrefetch
        && global.scrollY > 0 && bottom > 0 && top < global.innerHeight + 1400) {
      prefetchNext();
    }
  }
  function scheduleLoad() {
    if (scrollFrame) return;
    scrollFrame = global.requestAnimationFrame(() => {
      scrollFrame = 0;
      maybeLoad();
    });
  }
  const nextObserver = new global.IntersectionObserver(scheduleLoad, {rootMargin: '800px 0px'});
  const nextChanges = new global.MutationObserver(() => {
    if (prefetched && (next.hidden || prefetched.url !== next.href)) discardPrefetch();
  });
  function bindNext() {
    if (!next) return;
    nextObserver.observe(next);
    nextChanges.observe(next, {attributes: true, attributeFilter: ['href', 'hidden']});
    next.addEventListener('click', (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (restoring && failed) retryRestore = true;
      else if (pendingRestore) void restore({retry: true});
      else void loadNext({keyboard: autoGrid() && event.detail === 0});
    });
  }
  bindNext();
  root.addEventListener('flowinone:results-replaced', () => {
    generation++;
    discardPrefetch();
    loading = pendingRestore = selectedCard = null;
    failed = restoring = retryRestore = false;
    readyToLoad = true;
    gallery.removeAttribute('aria-busy');
    loadedPages.length = 0;
    rememberedRatios.clear();
    for (const card of knownCards) resize.unobserve(card);
    knownCards.clear();
    dirtyCards.clear();
    cardIds.clear();
    mediaObserver.disconnect();
    queuedMedia.clear();
    activeMedia.clear();
    nextObserver.disconnect();
    nextChanges.disconnect();
    next = root.querySelector('[data-browse-next]');
    status = root.querySelector('[data-browse-load-status]');
    catalogQuery = JSON.parse(catalogPage.dataset.navigatorQueryPayload);
    storageKey = `flowinone-gallery-batches:catalog:${catalogPage.dataset.navigatorQuery}:${catalogQuery.limit}:${catalogQuery.cursor || ''}`;
    canPrefetch = canPrefetchQuery();
    const cards = [...gallery.children];
    bindCards(cards);
    bindNext();
    root.dispatchEvent(new global.CustomEvent('flowinone:items-added', {detail: {cards, next}}));
    flushLayout();
    scheduleLoad();
  });
  function observeMedia() {
    queuedMedia.clear();
    gallery.querySelectorAll('[data-media-src]').forEach((media) => {
      mediaObserver.unobserve(media); mediaObserver.observe(media);
      if (!continuous() && media.tagName === 'VIDEO') media.pause();
    });
  }
  root.addEventListener('flowinone:view-changed', () => {
    for (const card of knownCards) dirtyCards.add(card);
    flushLayout();
    observeMedia();
    scheduleLoad();
    updateShareLink();
  });
  root.addEventListener('flowinone:shape-changed', (event) => {
    scheduleLayout(event.detail?.cards);
    updateShareLink();
  });
  root.addEventListener('flowinone:columns-changed', () => {
    scheduleLayout();
    if (sharedMediaGallery) observeMedia();
  });
  root.addEventListener('submit', event => {
    if (event.target.method !== 'dialog') discardPrefetch();
  });
  global.addEventListener('scroll', scheduleLoad, {passive: true});
  global.addEventListener('pagehide', discardPrefetch);
  global.addEventListener('pagehide', savePosition);
  root.addEventListener('click', (event) => {
    const link = event.target.closest('.gallery-card a');
    if (!link) return;
    const destination = new URL(link.href, global.location.href);
    if (destination.origin === global.location.origin && !albumReader && !link.hasAttribute('data-gallery-image') && detailPath.test(destination.pathname)
        && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      selectedCard = link.closest('.gallery-card');
    }
    savePosition();
  }, true);
  global.addEventListener('pageshow', (event) => { if (event.persisted) selectedCard = undefined; });
  names?.addEventListener('change', () => setNames(names.value));
  let initial = initialUrl.searchParams.get('names');
  try { initial ||= global.localStorage.getItem(namesKey); } catch (_) { /* optional */ }
  setNames(initial || 'auto');
  bindCards();

  async function restore({retry = false} = {}) {
    if (restoring) return;
    const restoreGeneration = generation;
    const saved = pendingRestore;
    const url = new URL(global.location.href);
    if (saved) {
      restoring = true;
      // Only replay the existing next chain; stored URLs cannot introduce new destinations.
      while (loadedPages.length < (saved.pages?.length || 0) && next && !next.hidden) {
        if (!await loadNext()) break;
      }
      await new Promise((resolve) => global.requestAnimationFrame(resolve));
      layout();
      await new Promise((resolve) => global.requestAnimationFrame(resolve));
      if (restoreGeneration !== generation) return;
      if (!returningToMetadata) {
        const anchor = root.getElementById(saved.anchor);
        const align = () => global.scrollTo({
          top: anchor ? global.scrollY + anchor.getBoundingClientRect().top - saved.offset : saved.scroll,
          behavior: 'instant',
        });
        align();
        if (returningToCover && anchor?.dataset.mediaCategory === 'album') {
          // Masonry and lazy covers can adjust the available scroll range on the first frames.
          let alignedFrames = 0;
          for (let frame = 0; frame < 12 && alignedFrames < 2; frame++) {
            await new Promise(resolve => global.requestAnimationFrame(resolve));
            if (Math.abs(anchor.getBoundingClientRect().top - saved.offset) < 1) alignedFrames++;
            else { alignedFrames = 0; align(); }
          }
        }
        const destination = url.hash && root.getElementById(url.hash.slice(1));
        if (destination) {
          const bounds = destination.getBoundingClientRect();
          if (url.hash.startsWith('#album-')) destination.scrollIntoView({block: 'start'});
          else if (bounds.bottom <= 0 || bounds.top >= global.innerHeight) destination.scrollIntoView({block: 'nearest'});
          // A keyboard retry leaves focus on the pager. Respect any subsequent focus change.
          if (returningToCover && (root.activeElement === root.body || (retry && root.activeElement === next))) {
            destination.querySelector('.gallery-card-media')?.focus({preventScroll: true});
          }
        }
      }
      restoring = false;
      if (autoGrid()) restoredScroll = global.scrollY;
      // A manual retry can finish replaying the remaining batches.
      if (!failed || !autoGrid()) pendingRestore = null;
    }
    readyToLoad = true;
    if (retryRestore) {
      retryRestore = false;
      if (pendingRestore) {
        void restore({retry: true});
        return;
      }
    }
    if (!saved || continuous()) maybeLoad();
  }
  if (root.readyState === 'loading') root.addEventListener('DOMContentLoaded', restore, {once: true});
  else void restore();
  if (sharedMediaGallery) global.FlowinoneGalleryMedia = {loadNext};
}(window));
