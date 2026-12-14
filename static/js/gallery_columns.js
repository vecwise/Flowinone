(function initializeGalleryColumns(global) {
  'use strict';
  function createGalleryColumns(root = global.document) {
    const grid = root?.querySelector('[data-gallery-view]');
    if (!grid) return null;
    const buttons = [...root.querySelectorAll('[data-gallery-columns-option]')];
    const adaptive = 'galleryAutoColumns' in grid.dataset;
    // Media catalogs and album readers keep their density independent of the general Navigator.
    const videoDefault = grid.dataset.galleryDefaultColumns;
    const valid = value => ['2', '4', '5', '7'].includes(String(value))
      || ((adaptive || videoDefault) && value === '6') || ((adaptive || videoDefault) && value === 'auto');
    const defaultColumns = adaptive || videoDefault ? 'auto' : '4';
    const suffix = adaptive ? (grid.closest?.('.mixed-browse') ? ':mixed-browse' : ':album-browse')
      : videoDefault ? ':video' : grid.closest?.('.media-gallery') ? ':album' : '';
    const key = `flowinone-gallery-columns:baseline${suffix}`;
    const url = global.location?.href ? new URL(global.location.href) : null;
    const configured = url?.searchParams.get('columns');
    let selected = valid(configured) ? configured : null;
    const read = () => {
      if (selected) return selected;
      try {
        const saved = global.localStorage.getItem(key)
          ?? global.localStorage.getItem(`flowinone-gallery-columns:workbench${suffix}`);
        if (valid(saved)) return saved;
      } catch (_) {}
      return defaultColumns;
    };
    const apply = (value, persist = false) => {
      const choice = String(value) === '1' || value === 'auto' || valid(value) ? String(value) : defaultColumns;
      const columns = choice === 'auto' ? global.getComputedStyle(grid).getPropertyValue(videoDefault ? '--video-columns' : '--album-columns').trim() || '5' : choice;
      const changed = grid.dataset.galleryColumns !== columns;
      grid.dataset.galleryColumns = columns;
      if (choice === 'auto') grid.style.removeProperty('--gallery-columns');
      else grid.style.setProperty('--gallery-columns', columns);
      buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.galleryColumnsOption === choice)));
      if (valid(choice)) {
        selected = choice;
        if (persist && url?.searchParams.has('entry')) {
          const next = new URL(global.location.href);
          next.searchParams.set('columns', choice);
          global.history.replaceState(global.history.state, '', next);
          root.querySelectorAll('input[name=columns]').forEach(el => el.value = choice);
        } else if (persist) { try { global.localStorage.setItem(key, choice); } catch (_) {} }
      }
      if (changed && global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:columns-changed'));
    };
    buttons.forEach(button => button.addEventListener('click', () => apply(button.dataset.galleryColumnsOption, true)));
    const sync = () => {
      const columns = grid.dataset.galleryView === 'list' ? '1' : read();
      apply(columns);
    };
    for (const event of ['flowinone:sidebar-changed', 'flowinone:items-added', 'flowinone:view-changed']) {
      root.addEventListener(event, sync);
    }
    if (adaptive || videoDefault) global.addEventListener('resize', sync, {passive: true});
    sync();
    return {apply};
  }
  global.FlowinoneGalleryColumns = {createGalleryColumns};
  if (global.document) createGalleryColumns();
}(window));

window.document?.querySelector?.('[data-nav-capture]')?.addEventListener?.('submit', event => {
  const fields = event.currentTarget.elements;
  fields.view.value = document.querySelector('[data-gallery-view]')?.dataset.galleryView || fields.view.value;
  const count = document.querySelector('[data-gallery-columns-option][aria-pressed=true]')?.dataset.galleryColumnsOption;
  if (count && count !== '1') fields.columns.value = count;
});
