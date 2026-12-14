(function initializeNavigatorViews(global) {
  'use strict';

  const normalizeView = (view) => ['list', 'continuous', 'knowledge', 'reader', 'single', 'linear'].includes(view) ? 'list' : 'grid';
  const isBrowsePath = (path) => path === '/navigator/' || path.startsWith('/navigator/views/')
    || /^\/albums\/[^/]+\/$/.test(path)
    || /^\/(both|folders|chrome|chrome_youtube|EAGLE_folders|EAGLE_tags|EAGLE_smart_folders|EAGLE_smart_folder|EAGLE_folder|EAGLE_tag|EAGLE_stream)\//.test(path);

  function createNavigatorViews(root = global.document) {
    const gallery = root?.querySelector('[data-gallery-view]');
    const buttons = [...(root?.querySelectorAll('[data-gallery-view-option]') || [])];
    if (!gallery || !buttons.length) return null;
    const current = new URL(global.location.href);
    const albumReader = current.pathname.startsWith('/albums/') || current.searchParams.has('album_reading');

    function updateLinks(links, url, normalized) {
      links.forEach((link) => {
        if (link.hasAttribute?.('data-ui-fixed') || link.hasAttribute?.('data-album-return') || link.hasAttribute?.('data-album-resume')) return;
        const destination = new URL(link.href, global.location.href);
        if (destination.origin !== global.location.origin) return;
        if (destination.searchParams.has('return_to')) {
          const returnUrl = new URL(destination.searchParams.get('return_to'), global.location.href);
          const returnsToReader = returnUrl.pathname.startsWith('/albums/') || returnUrl.searchParams.has('album_reading');
          if (returnUrl.origin === url.origin && isBrowsePath(returnUrl.pathname)
              && returnsToReader === albumReader) {
            if (normalized === 'list') returnUrl.searchParams.set('view', 'list');
            else returnUrl.searchParams.delete('view');
            destination.searchParams.set('return_to', returnUrl.pathname + returnUrl.search + returnUrl.hash);
            link.href = destination.pathname + destination.search + destination.hash;
          }
        }
        if (!link.hasAttribute?.('data-browse-link')) return;
        if (normalized === 'list') destination.searchParams.set('view', 'list');
        else destination.searchParams.delete('view');
        link.href = destination.pathname + destination.search + destination.hash;
      });
    }

    const setView = (view) => {
      const normalized = normalizeView(view);
      gallery.dataset.galleryView = normalized;
      buttons.forEach((button) => {
        button.setAttribute('aria-pressed', String(button.dataset.galleryViewOption === normalized));
      });
      const url = new URL(global.location.href);
      if (normalized === 'list') url.searchParams.set('view', 'list');
      else url.searchParams.delete('view');
      global.history.replaceState(global.history.state, '', url);
      updateLinks(root.querySelectorAll('a[href]'), url, normalized);
      if (global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:view-changed'));
    };

    setView(current.searchParams.get('view'));
    buttons.forEach((button) => {
      button.addEventListener('click', () => setView(button.dataset.galleryViewOption));
    });
    root.addEventListener?.('flowinone:items-added', ({detail}) => {
      const links = [detail.next, ...detail.cards.flatMap(card => [...card.querySelectorAll('a[href*="return_to="], a[data-browse-link]')])];
      updateLinks(links, new URL(global.location.href), gallery.dataset.galleryView);
    });
    return {setView};
  }

  global.FlowinoneNavigatorViews = {createNavigatorViews};
  if (global.document) global.FlowinoneNavigatorViews.controller = createNavigatorViews();
}(window));
