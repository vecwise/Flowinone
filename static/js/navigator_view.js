(function initializeNavigatorViews(global) {
  'use strict';

  const isListView = (view) => ['list', 'continuous', 'knowledge', 'reader', 'single', 'linear'].includes(view);
  const {isNavigatorPath, isBrowsePath} = global.FlowinoneBrowsePaths;
  const isAlbumReader = (url) => url.pathname.startsWith('/albums/') || url.searchParams.has('album_reading');
  const collectionTarget = (url) => {
    const target = url.searchParams.get('target');
    return target?.startsWith('collection:') ? target : null;
  };
  const defaultBrowseView = (url) => isNavigatorPath(url.pathname) && (url.searchParams.get('channel') === 'album'
      || (!url.searchParams.get('channel') && (url.searchParams.get('scope') || 'all') === 'all'))
    && !isAlbumReader(url) && !collectionTarget(url) ? 'masonry' : 'grid';
  function updateViewParam(url, view) {
    if (view === defaultBrowseView(url)) url.searchParams.delete('view');
    else url.searchParams.set('view', view);
  }

  function createNavigatorViews(root = global.document) {
    const gallery = root?.querySelector('[data-gallery-view]');
    const buttons = [...(root?.querySelectorAll('[data-gallery-view-option]') || [])];
    if (!gallery) return null;
    const current = new URL(global.location.href);
    const albumReader = isAlbumReader(current);
    const navigator = isNavigatorPath(current.pathname);
    const keepsListOnFilter = current.searchParams.has('entry') || current.searchParams.get('channel') === 'video' && !collectionTarget(current);
    const defaultView = gallery.dataset.galleryDefaultView || 'grid';
    const filterView = (view) => view === 'list' && !keepsListOnFilter ? defaultView : view;
    const initialView = current.searchParams.get('view') || defaultView;
    const explicitReaderGrid = albumReader && current.searchParams.get('view') === 'grid';
    const setViewParam = (url, view) => {
      if (explicitReaderGrid && view === 'grid' && isAlbumReader(url)) url.searchParams.set('view', 'grid');
      else updateViewParam(url, view);
      if (url.searchParams.has('entry') && url.searchParams.get('entry') === current.searchParams.get('entry')) {
        const columns = new URL(global.location.href).searchParams.get('columns');
        if (columns) url.searchParams.set('columns', columns);
      }
    };
    const layoutScope = [current.searchParams.get('entry') || current.pathname.replace(/\/$/, ''), current.searchParams.get('channel'), collectionTarget(current)];
    const layoutKey = `flowinone-gallery-reading-layout:${layoutScope.join(':')}`;
    let layout = defaultView;
    if (isListView(initialView)) {
      try {
        const saved = global.sessionStorage.getItem(layoutKey);
        if (saved === 'masonry' || saved === 'grid') layout = saved;
      } catch (_) {}
    }

    function isSameCatalogView(url) {
      const samePath = navigator ? isNavigatorPath(url.pathname) : albumReader && url.pathname === current.pathname;
      return samePath && isAlbumReader(url) === albumReader
        && url.searchParams.get('channel') === current.searchParams.get('channel')
        && collectionTarget(url) === collectionTarget(current);
    }

    function updateLinks(links, view) {
      links.forEach((link) => {
        if (link.hasAttribute?.('data-entry') || link.hasAttribute?.('data-ui-fixed') || link.hasAttribute?.('data-album-return') || link.hasAttribute?.('data-album-resume')) return;
        if (link.getAttribute?.('href')?.startsWith('#')) return;
        const destination = new URL(link.href, current);
        if (destination.origin !== current.origin) return;
        let updated = false;
        if (destination.searchParams.has('return_to')) {
          const returnUrl = new URL(destination.searchParams.get('return_to'), current);
          if (returnUrl.origin === current.origin && isBrowsePath(returnUrl.pathname)
              && isAlbumReader(returnUrl) === albumReader) {
            setViewParam(returnUrl, view);
            destination.searchParams.set('return_to', returnUrl.pathname + returnUrl.search + returnUrl.hash);
            updated = true;
          }
        }
        if (link.hasAttribute?.('data-browse-link')) {
          setViewParam(destination, view);
          updated = true;
        } else if (isSameCatalogView(destination)) {
          setViewParam(destination, filterView(view));
          updated = true;
        }
        if (updated) link.href = destination.pathname + destination.search + destination.hash;
      });
    }

    function updateExploreMenus(container, view) {
      container.querySelectorAll('[data-explore-more][data-choice-url]').forEach((menu) => {
        const url = new URL(menu.dataset.choiceUrl, current);
        setViewParam(url, filterView(view));
        menu.dataset.choiceUrl = url.pathname + url.search + url.hash;
      });
    }

    const listToggle = root.querySelector('[data-list-toggle]');
    const setView = (view) => {
      const reading = isListView(view);
      if (!reading) layout = view === 'masonry' ? 'masonry' : 'grid';
      const normalized = reading ? 'list' : layout;
      gallery.dataset.galleryView = normalized;
      listToggle?.setAttribute('aria-pressed', String(reading));
      buttons.forEach((button) => {
        button.disabled = reading;
        button.setAttribute('aria-pressed', String(button.dataset.galleryViewOption === layout));
      });
      const url = new URL(global.location.href);
      setViewParam(url, normalized);
      global.history.replaceState(global.history.state, '', url);
      updateLinks(root.querySelectorAll('a[href]'), normalized);
      root.querySelectorAll('[data-browse-view-input]').forEach((input) => {
        input.value = normalized;
        input.disabled = (normalized === defaultView && !explicitReaderGrid)
          || (normalized === 'list' && !keepsListOnFilter && input.hasAttribute('data-reset-list'));
      });
      updateExploreMenus(root, normalized);
      if (global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:view-changed'));
    };

    setView(initialView);
    listToggle?.addEventListener('click', () => {
      if (gallery.dataset.galleryView === 'list') setView(layout);
      else root.querySelector('[data-gallery-columns-option="1"]').click();
    });
    buttons.forEach((button) => {
      button.addEventListener('click', () => setView(button.dataset.galleryViewOption));
    });
    root.addEventListener?.('flowinone:columns-changed', () => {
      const singleColumn = gallery.dataset.galleryColumns === '1';
      if (singleColumn === (gallery.dataset.galleryView === 'list')) {
        if (current.searchParams.has('entry')) updateLinks(root.querySelectorAll('a[href]'), gallery.dataset.galleryView);
        return;
      }
      if (singleColumn) {
        try { global.sessionStorage.setItem(layoutKey, layout); } catch (_) {}
      }
      setView(singleColumn ? 'list' : layout);
    });
    root.addEventListener?.('flowinone:items-added', ({detail}) => {
      const links = [detail.next, ...detail.cards.flatMap(card => [...card.querySelectorAll('a[href*="return_to="], a[data-browse-link]')])];
      updateLinks(links.filter(Boolean), gallery.dataset.galleryView);
    });
    root.addEventListener?.('flowinone:fragment-loaded', ({detail}) => {
      updateLinks(detail.querySelectorAll('a[href]'), gallery.dataset.galleryView);
      updateExploreMenus(detail, gallery.dataset.galleryView);
    });
    return {setView};
  }

  global.FlowinoneNavigatorViews = {createNavigatorViews};
  if (global.document) global.FlowinoneNavigatorViews.controller = createNavigatorViews();
}(window));
