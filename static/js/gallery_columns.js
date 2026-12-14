(function initializeGalleryColumns(global) {
  'use strict';
  function createGalleryColumns(root = global.document) {
    const grid = root?.querySelector('[data-gallery-view]');
    if (!grid) return null;
    const buttons = [...root.querySelectorAll('[data-gallery-columns-option]')];
    const valid = value => ['2', '4', '5', '7'].includes(String(value));
    const ui = () => root.documentElement.dataset.ui === 'workbench' ? 'workbench' : 'baseline';
    const album = grid.closest?.('[data-album-detail]') ? ':album' : '';
    const key = () => `flowinone-gallery-columns:${ui()}${album}`;
    const choices = {};
    const read = () => {
      if (choices[ui()]) return choices[ui()];
      try { const saved = global.localStorage.getItem(key()); if (valid(saved)) return saved; } catch (_) {}
      return '4';
    };
    const apply = (value, persist = false) => {
      const columns = valid(value) ? String(value) : '4';
      choices[ui()] = columns;
      grid.dataset.galleryColumns = columns;
      grid.style.setProperty('--gallery-columns', columns);
      buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.galleryColumnsOption === columns)));
      if (persist) { try { global.localStorage.setItem(key(),columns); } catch (_) {} }
      if (global.CustomEvent) root.dispatchEvent(new global.CustomEvent('flowinone:columns-changed'));
    };
    buttons.forEach(button => button.addEventListener('click', () => apply(button.dataset.galleryColumnsOption,true)));
    root.addEventListener('flowinone:ui-changed', () => apply(read()));
    root.addEventListener('flowinone:items-added', () => {
      const columns = read();
      if (grid.dataset.galleryColumns !== columns) apply(columns);
    });
    apply(read());
    return {apply};
  }
  global.FlowinoneGalleryColumns = {createGalleryColumns};
  if (global.document) createGalleryColumns();
}(window));
