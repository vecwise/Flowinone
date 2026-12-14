(function initializeGalleryMedia(global) {
  'use strict';
  const root = global.document;
  const gallery = root.querySelector('[data-gallery-view]');
  if (!gallery) return;
  const initialUrl = new URL(global.location.href);
  const albumReader = initialUrl.pathname.startsWith('/albums/') || initialUrl.searchParams.has('album_reading');
  const returningToMetadata = albumReader && global.history.state?.albumMetadataReturn;
  const namesKey = albumReader ? 'flowinone-gallery-names-album' : 'flowinone-gallery-names';
  const continuous = () => gallery.dataset.galleryView === 'list';
  const videoChannel = Boolean(gallery.closest('.video-browse'));
  const autoGrid = () => videoChannel && !continuous();
  const names = root.querySelector('[data-gallery-names-option]');
  const next = root.querySelector('[data-browse-next]');
  const status = root.querySelector('[data-browse-load-status]');
  const knownCards = new WeakSet();
  const loadedPages = [];
  const rememberedRatios = new Map();
  let loading = false;
  let failed = false;
  let restoring = false;
  let readyToLoad = false;
  let selectedCard;
  let restoredScroll;
  let layoutFrame = 0;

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
      if (link.hasAttribute('data-ui-fixed') || link.hasAttribute('data-album-return') || link.hasAttribute('data-album-resume')) return;
      const url = new URL(link.href, current);
      if (url.origin !== current.origin) return;
      const browseLink = url.pathname === '/navigator/' || url.pathname.startsWith('/navigator/views/')
        || /^\/albums\/[^/]+\/$/.test(url.pathname);
      if (url.searchParams.has('return_to') && (!browseLink || !albumReader)) {
        const back = new URL(url.searchParams.get('return_to'), current);
        if (back.origin !== current.origin) return;
        if (videoChannel && link.closest('.gallery-card') && back.hash.startsWith('#item-')) {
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

  function layout() {
    layoutFrame = 0;
    gallery.classList.add('is-masonry-ready');
    const style = global.getComputedStyle(gallery);
    const row = parseFloat(style.gridAutoRows) || 4;
    const gap = parseFloat(style.rowGap) || 8;
    gallery.querySelectorAll('.gallery-card').forEach((card) => {
      const span = continuous() || card.hidden ? '' : `span ${Math.ceil((card.getBoundingClientRect().height + gap) / (row + gap))}`;
      if (card.style.gridRowEnd !== span) card.style.gridRowEnd = span;
    });
  }
  function scheduleLayout() {
    if (!layoutFrame) layoutFrame = global.requestAnimationFrame(layout);
  }
  const resize = new global.ResizeObserver(scheduleLayout);
  resize.observe(gallery);

  function loadMedia(media) {
    const twoColumnAlbumImage = albumReader && gallery.dataset.galleryColumns === '2'
      && media.matches('.album-image-inline > img');
    if (!(continuous() || twoColumnAlbumImage) || media.getAttribute('src')) return;
    media.hidden = false;
    media.closest('[data-continuous-media]').querySelector('[role="status"]').hidden = true;
    media.src = media.dataset.mediaSrc;
    if (media.tagName === 'VIDEO') { media.preload = 'metadata'; media.load(); }
  }
  const mediaObserver = new global.IntersectionObserver((entries) => {
    entries.forEach(({target, isIntersecting}) => { if (isIntersecting) loadMedia(target); });
  }, {rootMargin: '1000px 0px'});
  function bindCards() {
    gallery.querySelectorAll('.gallery-card').forEach((card) => {
      if (knownCards.has(card)) return;
      knownCards.add(card);
      resize.observe(card);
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
        scheduleLayout();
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
          media.closest('[data-continuous-media]').querySelector('[role="status"]').hidden = false;
        });
        media.addEventListener('play', () => {
          gallery.querySelectorAll('video').forEach((other) => { if (other !== media) other.pause(); });
        });
      }
    });
    scheduleLayout();
  }
  gallery.addEventListener('click', (event) => {
    const retry = event.target.closest('[data-media-retry]');
    if (!retry) return;
    const media = retry.closest('[data-continuous-media]').querySelector('[data-media-src]');
    media.removeAttribute('src'); loadMedia(media);
  });

  // Keep appended batches across a detail round trip, without storing media or HTML.
  const identity = new URL(global.location.href);
  ['view', 'shape', 'names', 'ui', 'resume_scroll', 'return_to'].forEach((key) => identity.searchParams.delete(key));
  // Catalog links are normalized on the server: an HTML form can include
  // empty fields and a different parameter order than a detail return link.
  // Use the validated query identity so both URLs replay the same batches.
  const catalogPage = root.querySelector('[data-navigator-query]');
  let positionIdentity = `${identity.pathname}${identity.search}`;
  if (catalogPage) {
    try {
      const query = JSON.parse(catalogPage.dataset.navigatorQueryPayload);
      positionIdentity = `catalog:${catalogPage.dataset.navigatorQuery}:${query.limit}:${query.cursor || ''}`;
    } catch (_) { /* Source pages and malformed payloads keep their URL identity. */ }
  }
  const storageKey = `flowinone-gallery-batches:${positionIdentity}`;
  let savedPosition;
  try {
    savedPosition = JSON.parse(global.sessionStorage.getItem(storageKey) || 'null');
    for (const [id, ratio] of savedPosition?.ratios || []) rememberedRatios.set(id, ratio);
  } catch (_) { /* optional */ }
  // An appended batch still belongs to the browse session when scroll is zero.
  let pendingRestore = (savedPosition?.scroll > 0 || savedPosition?.pages?.length)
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
        anchor: anchor?.id, offset: anchor?.getBoundingClientRect().top || 0, view: gallery.dataset.galleryView}));
    } catch (_) { /* Browsing also works without storage. */ }
  };

  async function loadNext({keyboard = false} = {}) {
    if (loading || !next || next.hidden) return false;
    loading = true;
    failed = false;
    next.setAttribute('aria-disabled', 'true');
    gallery.setAttribute('aria-busy', 'true');
    status.textContent = '載入中…';
    try {
      const url = new URL(next.href, global.location.href);
      if (url.origin !== global.location.origin || loadedPages.includes(url.href)) throw new Error('invalid next batch');
      const response = await global.fetch(url, {credentials: 'same-origin'});
      if (!response.ok) throw new Error('batch unavailable');
      const page = new global.DOMParser().parseFromString(await response.text(), 'text/html');
      const batch = page.querySelector('[data-gallery-view]');
      if (!batch) throw new Error('batch missing');
      if (videoChannel && page.querySelector('[data-navigator-query]')?.dataset.navigatorQuery !== catalogPage?.dataset.navigatorQuery) {
        throw new Error('batch scope changed');
      }
      const ids = new Set([...gallery.children].map((card) => card.id));
      const cards = [...batch.children].filter((card) => {
        if (!card.matches('.gallery-card') || ids.has(card.id)) return false;
        ids.add(card.id);
        return true;
      });
      // A fetched batch carries its cursor in server-rendered return links.
      // Reading an appended card must return to the owning page so its stored
      // batch chain can be replayed, rather than opening only that later batch.
      const owner = new URL(global.location.href);
      owner.searchParams.delete('resume_scroll');
      cards.forEach((card) => card.querySelectorAll('a[href]').forEach((link) => {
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
      bindCards();
      root.dispatchEvent(new global.CustomEvent('flowinone:items-added'));
      setNames(gallery.dataset.galleryNames);
      const search = root.querySelector('[data-browse-filter]');
      if (search?.value) search.dispatchEvent(new global.Event('input'));
      if (continuous()) observeMedia();
      if (autoGrid()) {
        // The new cards initially span one masonry row. Measure them before
        // deciding whether the pagination control is still in the viewport.
        global.cancelAnimationFrame(layoutFrame);
        layout();
      }
      if (keyboard && root.activeElement === next) cards[0]?.querySelector('.gallery-card-media')?.focus();
      return true;
    } catch (_) {
      failed = true;
      status.textContent = '載入失敗，按「載入下一批」重試。';
      return false;
    } finally {
      loading = false;
      next.removeAttribute('aria-disabled');
      gallery.removeAttribute('aria-busy');
      if (!restoring) global.requestAnimationFrame(maybeLoad);
    }
  }
  function maybeLoad() {
    if (global.location.hash === '#album-related-heading') return;
    if (!readyToLoad || restoring || failed || !next || next.hidden || root.hidden) return;
    // Restoration itself can fire scroll and intersection events at the footer.
    if (autoGrid() && restoredScroll === global.scrollY && root.activeElement !== next) return;
    restoredScroll = undefined;
    const {top, bottom} = next.getBoundingClientRect();
    if (continuous() ? top < global.innerHeight + 800 : autoGrid() && top < global.innerHeight && bottom > 0) {
      void loadNext({keyboard: autoGrid() && next.matches(':focus-visible')});
    }
  }
  const nextObserver = new global.IntersectionObserver(maybeLoad, {rootMargin: '800px 0px'});
  if (next) {
    nextObserver.observe(next);
    next.addEventListener('click', (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (pendingRestore) void restore();
      else void loadNext({keyboard: autoGrid() && event.detail === 0});
    });
  }
  function observeMedia() {
    gallery.querySelectorAll('[data-media-src]').forEach((media) => {
      mediaObserver.unobserve(media); mediaObserver.observe(media);
      if (!continuous() && media.tagName === 'VIDEO') media.pause();
    });
  }
  root.addEventListener('flowinone:view-changed', () => { scheduleLayout(); observeMedia(); maybeLoad(); updateShareLink(); });
  root.addEventListener('flowinone:shape-changed', () => { scheduleLayout(); updateShareLink(); });
  root.addEventListener('flowinone:columns-changed', () => {
    scheduleLayout();
    if (albumReader) observeMedia();
  });
  global.addEventListener('scroll', maybeLoad, {passive: true});
  global.addEventListener('pagehide', savePosition);
  root.addEventListener('click', (event) => {
    const link = event.target.closest('.gallery-card a');
    if (!link) return;
    const destination = new URL(link.href, global.location.href);
    if (autoGrid() && destination.origin === global.location.origin && destination.pathname.startsWith('/watch/')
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
  bindCards(); observeMedia();

  async function restore() {
    if (restoring) return;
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
      if (!returningToMetadata) {
        const anchor = root.getElementById(saved.anchor);
        global.scrollTo({top: anchor ? global.scrollY + anchor.getBoundingClientRect().top - saved.offset : saved.scroll, behavior: 'instant'});
        const destination = url.hash && root.getElementById(url.hash.slice(1));
        if (destination) {
          const bounds = destination.getBoundingClientRect();
          if (url.hash.startsWith('#album-')) destination.scrollIntoView({block: 'start'});
          else if (bounds.bottom <= 0 || bounds.top >= global.innerHeight) destination.scrollIntoView({block: 'nearest'});
          if (autoGrid() && destination.id === saved.anchor) {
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
    if (!saved || continuous()) maybeLoad();
  }
  if (root.readyState === 'loading') root.addEventListener('DOMContentLoaded', restore, {once: true});
  else void restore();
}(window));
