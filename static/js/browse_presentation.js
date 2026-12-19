(function initializeBrowsePresentation(global) {
  'use strict';
  const shapes = ['auto', 'landscape', 'portrait', 'square'];
  const {isBrowsePath} = global.FlowinoneBrowsePaths;

  function createBrowsePresentation(root = global.document) {
    const grid = root?.querySelector('[data-gallery-shape]');
    const select = root?.querySelector('[data-gallery-shape-option]');
    if (!grid || !select) return null;
    const applyParam = (url, shape) => {
      if (shape === 'auto') url.searchParams.delete('shape');
      else url.searchParams.set('shape', shape);
    };
    const setShape = (value, batch) => {
      const shape = shapes.includes(value) ? value : 'auto';
      grid.dataset.galleryShape = shape;
      select.value = shape;
      const url = new URL(global.location.href);
      applyParam(url, shape);
      global.history.replaceState(global.history.state, '', url);
      const input = root.querySelector('[data-shape-input]');
      if (input) input.value = shape;
      const hint = root.querySelector('[data-gallery-shape-hint]');
      if (hint) {
        const scope = grid.dataset.mediaScope;
        const albumHint = root.querySelector('.album-browse, .mixed-browse')
          ? '瀑布流依封面原比例'
          : root.querySelector('.navigator-page') ? '書籤封面原比例 · 其他圖集 3:4' : '圖集 3:4';
        hint.textContent = shape === 'auto'
          ? scope === 'video' ? '影片 16:9'
            : scope === 'image' ? '圖片原比例' : scope === 'album' ? albumHint
              : `圖片原比例 · 影片 16:9 · ${albumHint}`
          : '不影響篩選';
      }
      const links = batch ? [batch.next, ...batch.cards.flatMap(card => [...card.querySelectorAll('a[href]')])].filter(Boolean)
        : root.querySelectorAll('a[href]');
      links.forEach((link) => {
        if (link.hasAttribute('data-entry') || link.hasAttribute('data-ui-fixed') || link.hasAttribute('data-album-return') || link.hasAttribute('data-album-resume')) return;
        const target = new URL(link.href, global.location.href);
        if (target.origin !== url.origin) return;
        if (target.searchParams.has('return_to')
            && (!isBrowsePath(target.pathname)
              || (!url.pathname.startsWith('/albums/') && !url.searchParams.has('album_reading')))) {
          const back = new URL(target.searchParams.get('return_to'), url);
          if (back.origin !== url.origin || !isBrowsePath(back.pathname)) return;
          applyParam(back, shape);
          target.searchParams.set('return_to', back.pathname + back.search + back.hash);
        }
        if (isBrowsePath(target.pathname) || link.hasAttribute('data-browse-link')) {
          applyParam(target, shape);
        } else if (!target.searchParams.has('return_to')) return;
        link.href = target.pathname + target.search + target.hash;
      });
      if (global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:shape-changed', {detail: batch}));
    };
    setShape(new URL(global.location.href).searchParams.get('shape') || 'auto');
    select.addEventListener('change', () => setShape(select.value));
    root.addEventListener?.('flowinone:items-added', event => setShape(select.value, event.detail));
    root.querySelectorAll('[data-media-filter]').forEach((radio) => {
      radio.addEventListener('change', () => {
        const type = root.querySelector('#navigator-type');
        if (type) type.value = '';
        radio.form.requestSubmit();
      });
    });
    return {setShape};
  }
  global.FlowinoneBrowsePresentation = {createBrowsePresentation};
  if (global.document) global.FlowinoneBrowsePresentation.controller = createBrowsePresentation();
}(window));
