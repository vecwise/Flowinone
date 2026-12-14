(function initializeNavigatorViews(global) {
  'use strict';

  const isListView = (view) => ['list', 'continuous', 'knowledge', 'reader', 'single', 'linear'].includes(view);
  const isBrowsePath = (path) => path === '/navigator/' || path.startsWith('/navigator/views/')
    || /^\/albums\/[^/]+\/$/.test(path)
    || /^\/(both|folders|chrome|chrome_youtube|EAGLE_folders|EAGLE_tags|EAGLE_smart_folders|EAGLE_smart_folder|EAGLE_folder|EAGLE_tag|EAGLE_stream)\//.test(path);
  const isVideoBrowse = (url) => url.pathname.replace(/\/$/, '') === '/navigator'
    && url.searchParams.get('channel') === 'video' && !url.searchParams.get('target')?.startsWith('collection:');
  function updateViewParam(url, view) {
    if (view === 'grid') url.searchParams.delete('view');
    else url.searchParams.set('view', view);
  }

  function createNavigatorViews(root = global.document) {
    const gallery = root?.querySelector('[data-gallery-view]');
    const buttons = [...(root?.querySelectorAll('[data-gallery-view-option]') || [])];
    if (!gallery || !buttons.length) return null;
    const current = new URL(global.location.href);
    const albumReader = current.pathname.startsWith('/albums/') || current.searchParams.has('album_reading');
    const videoBrowse = buttons.some(button => button.dataset.galleryViewOption === 'masonry');

    function updateLinks(links, view) {
      links.forEach((link) => {
        if (link.hasAttribute?.('data-ui-fixed') || link.hasAttribute?.('data-album-return') || link.hasAttribute?.('data-album-resume')) return;
        const destination = new URL(link.href, current);
        if (destination.origin !== current.origin) return;
        let updated = false;
        if (destination.searchParams.has('return_to')) {
          const returnUrl = new URL(destination.searchParams.get('return_to'), current);
          const returnsToReader = returnUrl.pathname.startsWith('/albums/') || returnUrl.searchParams.has('album_reading');
          if (returnUrl.origin === current.origin && (videoBrowse ? isVideoBrowse(returnUrl)
              : isBrowsePath(returnUrl.pathname) && returnsToReader === albumReader)) {
            updateViewParam(returnUrl, view);
            destination.searchParams.set('return_to', returnUrl.pathname + returnUrl.search + returnUrl.hash);
            updated = true;
          }
        }
        if (link.hasAttribute?.('data-browse-link') || (videoBrowse && isVideoBrowse(destination))) {
          updateViewParam(destination, view);
          updated = true;
        }
        if (updated) link.href = destination.pathname + destination.search + destination.hash;
      });
    }

    function updateVideoFilters(container, view) {
      container.querySelectorAll('[data-explore-more][data-choice-url]').forEach((menu) => {
        const url = new URL(menu.dataset.choiceUrl, current);
        updateViewParam(url, view);
        menu.dataset.choiceUrl = url.pathname + url.search + url.hash;
      });
    }

    const setView = (view) => {
      const normalized = isListView(view) ? 'list' : view === 'masonry' && videoBrowse ? 'masonry' : 'grid';
      gallery.dataset.galleryView = normalized;
      buttons.forEach((button) => {
        button.setAttribute('aria-pressed', String(button.dataset.galleryViewOption === normalized));
      });
      const url = new URL(global.location.href);
      updateViewParam(url, normalized);
      global.history.replaceState(global.history.state, '', url);
      updateLinks(root.querySelectorAll('a[href]'), normalized);
      if (videoBrowse) {
        root.querySelectorAll('[data-video-browse-view]').forEach((input) => {
          input.value = normalized;
          input.disabled = normalized === 'grid';
        });
        updateVideoFilters(root, normalized);
      }
      if (global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:view-changed'));
    };

    setView(current.searchParams.get('view'));
    buttons.forEach((button) => {
      button.addEventListener('click', () => setView(button.dataset.galleryViewOption));
    });
    root.addEventListener?.('flowinone:items-added', ({detail}) => {
      const links = [detail.next, ...detail.cards.flatMap(card => [...card.querySelectorAll('a[href*="return_to="], a[data-browse-link]')])];
      updateLinks(links.filter(Boolean), gallery.dataset.galleryView);
    });
    if (videoBrowse) {
      root.addEventListener('flowinone:fragment-loaded', ({detail}) => {
        updateLinks(detail.querySelectorAll('a[href]'), gallery.dataset.galleryView);
        updateVideoFilters(detail, gallery.dataset.galleryView);
      });
    }
    return {setView};
  }

  global.FlowinoneNavigatorViews = {createNavigatorViews};
  if (global.document) global.FlowinoneNavigatorViews.controller = createNavigatorViews();
}(window));
