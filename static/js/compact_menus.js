(() => {
  'use strict';
  const menus = [...document.querySelectorAll('details.compact-menu')];
  const fitPanels = () => menus.filter((menu) => menu.open).forEach((menu) => {
    const panel = menu.querySelector(':scope > .catalog-filter-panel, :scope > .compact-menu-panel');
    if (!panel) return;
    panel.style.removeProperty('top');
    panel.style.removeProperty('bottom');
    let available = window.innerHeight - panel.getBoundingClientRect().top - 12;
    const anchor = menu.querySelector('summary').getBoundingClientRect();
    if (available < 160 && anchor.top > 180) {
      panel.style.top = 'auto';
      panel.style.bottom = 'calc(100% + 8px)';
      available = anchor.top - 20;
    }
    // Fitting can shrink a filter panel, but must not enlarge it after first paint.
    const space = `${Math.max(80, available)}px`;
    if (panel.matches('.catalog-filter-panel')) panel.style.setProperty('--filter-space', space);
    else panel.style.maxHeight = space;
    panel.style.overflowY = 'auto';
  });
  menus.forEach((menu) => menu.addEventListener('toggle', () => {
    if (menu.open) menus.forEach((other) => { if (other !== menu && !other.contains(menu)) other.open = false; });
    if (menu.open) requestAnimationFrame(fitPanels);
  }));
  window.addEventListener('resize', fitPanels);
  window.addEventListener('scroll', fitPanels, { passive: true });
  // Cards can arrive in later batches. Their named details group allows one open menu.
  const openCardMenu = () => document.querySelector('details.gallery-card-more[open]');
  const closeOutsideCardMenu = (event) => {
    const cardMenu = openCardMenu();
    if (cardMenu && !cardMenu.contains(event.target)) cardMenu.open = false;
  };
  document.addEventListener('click', closeOutsideCardMenu, true);
  document.addEventListener('contextmenu', closeOutsideCardMenu, true);
  document.addEventListener('click', (event) => {
    const example = event.target.closest?.('[data-search-example]');
    const search = example?.form?.querySelector('input[type="search"][name="q"]');
    if (search) {
      search.value = example.dataset.searchExample;
      example.closest('details').open = false;
      search.focus();
      search.setSelectionRange(search.value.length, search.value.length);
    }
    menus.forEach((menu) => { if (menu.open && !menu.contains(event.target)) menu.open = false; });
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    const menu = openCardMenu() || menus.find((candidate) => candidate.open);
    if (!menu) return;
    menu.open = false;
    menu.querySelector('summary')?.focus({preventScroll: true});
    event.preventDefault();
  });
})();
