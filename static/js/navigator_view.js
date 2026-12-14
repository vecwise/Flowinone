(function initializeNavigatorViews(global) {
  'use strict';

  const STORAGE_KEY = 'flowinone-gallery-view';
  const normalizeView = (view) => ['list', 'continuous', 'knowledge', 'reader', 'single', 'linear'].includes(view) ? 'list' : 'grid';
  const isBrowsePath = (path) => path === '/navigator/' || path.startsWith('/navigator/views/')
    || /^\/(both|folders|chrome|chrome_youtube|EAGLE_folders|EAGLE_tags|EAGLE_smart_folders|EAGLE_smart_folder|EAGLE_folder|EAGLE_tag|EAGLE_stream)\//.test(path);

  function createNavigatorViews(root = global.document) {
    const gallery = root?.querySelector('[data-gallery-view]');
    const buttons = [...(root?.querySelectorAll('[data-gallery-view-option]') || [])];
    if (!gallery || !buttons.length) return null;

    const setView = (view, persist = true) => {
      const normalized = normalizeView(view);
      gallery.dataset.galleryView = normalized;
      buttons.forEach((button) => {
        button.setAttribute('aria-pressed', String(button.dataset.galleryViewOption === normalized));
      });
      if (persist) {
        try { global.localStorage.setItem(STORAGE_KEY, normalized); } catch (_) { /* optional preference */ }
      }
      const url = new URL(global.location.href);
      if (normalized === 'list') url.searchParams.set('view', 'list');
      else url.searchParams.delete('view');
      global.history.replaceState(global.history.state, '', url);
      const viewInput = root.querySelector('form.navigator-query input[name="view"]');
      if (viewInput) viewInput.value = normalized === 'list' ? 'list' : '';
      root.querySelectorAll('a[href]').forEach((link) => {
        if (link.hasAttribute?.('data-ui-fixed') || link.hasAttribute?.('data-album-return')) return;
        const destination = new URL(link.href, global.location.href);
        if (destination.origin !== global.location.origin) return;
        // Browse links carry their own presentation. In an album reader their
        // return_to belongs to the outer cover list, which must stay intact.
        if (destination.searchParams.has('return_to')
            && (!isBrowsePath(destination.pathname) || !url.searchParams.has('album_reading'))) {
          const returnUrl = new URL(destination.searchParams.get('return_to'), global.location.href);
          if (returnUrl.origin !== global.location.origin || !isBrowsePath(returnUrl.pathname)) return;
          if (normalized === 'list') returnUrl.searchParams.set('view', 'list');
          else returnUrl.searchParams.delete('view');
          destination.searchParams.set('return_to', returnUrl.pathname + returnUrl.search + returnUrl.hash);
          link.href = destination.pathname + destination.search + destination.hash;
          if (!isBrowsePath(destination.pathname)) return;
        }
        if (!isBrowsePath(destination.pathname) && !link.hasAttribute?.('data-browse-link')) return;
        if (normalized === 'list') destination.searchParams.set('view', 'list');
        else destination.searchParams.delete('view');
        link.href = destination.pathname + destination.search + destination.hash;
      });
      if (global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:view-changed'));
    };

    let initial = new URL(global.location.href).searchParams.get('view');
    if (!initial) {
      try { initial = global.localStorage.getItem(STORAGE_KEY); } catch (_) { /* private browsing */ }
    }
    setView(normalizeView(initial), Boolean(initial));
    buttons.forEach((button) => {
      button.addEventListener('click', () => setView(button.dataset.galleryViewOption));
    });
    root.addEventListener?.('flowinone:items-added', () => setView(gallery.dataset.galleryView, false));
    return {setView};
  }

  global.FlowinoneNavigatorViews = {createNavigatorViews};
  if (global.document) global.FlowinoneNavigatorViews.controller = createNavigatorViews();
}(window));
