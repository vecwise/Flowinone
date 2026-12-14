(() => {
  // Existing bookmarked maintenance anchors continue to reach the source tools.
  if (/^#(collection-maintenance|catalog-similarity-rebuild|local-maintenance|eagle-library-management)$/.test(location.hash)) {
    location.replace('/library/sources/' + location.search + location.hash);
    return;
  }
  const root = document.querySelector('#inventory-items');
  const dialog = document.querySelector('[data-inventory-dialog]');
  if (!root || !dialog || typeof dialog.showModal !== 'function') return;
  const columnKey = 'flowinone.inventory.columns.v1';
  const toggles = [...root.querySelectorAll('[data-inventory-column-toggle]')];
  const columns = new Set(toggles.map((node) => node.dataset.inventoryColumnToggle));
  const defaultHidden = toggles.filter((node) => !node.checked).map((node) => node.dataset.inventoryColumnToggle);
  let hidden = [...defaultHidden];
  try {
    const saved = JSON.parse(localStorage.getItem(columnKey) || JSON.stringify(defaultHidden));
    if (Array.isArray(saved)) hidden = saved.filter((key) => columns.has(key));
  } catch (_) { /* Storage is optional. */ }
  const applyColumns = () => {
    for (const toggle of toggles) {
      const key = toggle.dataset.inventoryColumnToggle;
      toggle.checked = !hidden.includes(key);
      for (const cell of root.querySelectorAll(`[data-inventory-column="${key}"]`)) cell.hidden = !toggle.checked;
    }
  };
  for (const toggle of toggles) toggle.addEventListener('change', () => {
    hidden = toggles.filter((node) => !node.checked).map((node) => node.dataset.inventoryColumnToggle);
    try { localStorage.setItem(columnKey, JSON.stringify(hidden)); } catch (_) { /* Storage is optional. */ }
    applyColumns();
  });
  root.querySelector('[data-inventory-columns-reset]')?.addEventListener('click', () => {
    hidden = [...defaultHidden];
    try { localStorage.removeItem(columnKey); } catch (_) { /* Storage is optional. */ }
    applyColumns();
  });
  applyColumns();
  const selections = [...root.querySelectorAll('[data-inventory-select]')];
  const selectAll = root.querySelector('[data-inventory-select-all]');
  const toolbar = root.querySelector('[data-inventory-batch-toolbar]');
  const updateSelection = () => {
    const selected = selections.filter((node) => node.checked);
    toolbar.hidden = !selected.length;
    root.querySelector('[data-inventory-selected-count]').textContent = `已選取 ${selected.length} 筆`;
    selectAll.checked = Boolean(selected.length) && selected.length === selections.length;
    selectAll.indeterminate = selected.length > 0 && selected.length < selections.length;
    const applicable = {
      favorite: selected.some((node) => node.dataset.favorite === '0'),
      unfavorite: selected.some((node) => node.dataset.favorite === '1'),
      hide: selected.some((node) => node.dataset.hidden === '0'),
      unhide: selected.some((node) => node.dataset.hidden === '1'),
      archive: selected.every((node) => node.dataset.canArchive === '1') && selected.some((node) => node.dataset.archived === '0'),
      restore: selected.every((node) => node.dataset.canArchive === '1') && selected.some((node) => node.dataset.archived === '1'),
    };
    for (const button of toolbar.querySelectorAll('[data-inventory-action]')) {
      button.hidden = !applicable[button.dataset.inventoryAction];
      button.disabled = button.hidden || !selected.length;
    }
  };
  selections.forEach((node) => node.addEventListener('change', updateSelection));
  selectAll.addEventListener('change', () => {
    selections.forEach((node) => { node.checked = selectAll.checked; });
    updateSelection();
  });
  root.querySelector('[data-inventory-clear-selection]').addEventListener('click', () => {
    selections.forEach((node) => { node.checked = false; });
    updateSelection();
  });
  updateSelection();
  let submitting = false;
  root.querySelector('#inventory-batch').addEventListener('submit', (event) => {
    if (submitting || !selections.some((node) => node.checked) || !event.submitter) { event.preventDefault(); return; }
    submitting = true;
    event.currentTarget.setAttribute('aria-busy', 'true');
    // Keep the clicked button enabled so its action remains in the POST body.
    for (const button of toolbar.querySelectorAll('button')) if (button !== event.submitter) button.disabled = true;
    event.submitter.textContent = '正在套用…';
  });
  window.addEventListener('pageshow', (event) => {
    // Cached snapshots have old eligibility data and may retain a submit lock.
    if (event.persisted) { window.location.reload(); return; }
    // History restores form controls after the initial script has run.
    setTimeout(() => { applyColumns(); updateSelection(); }, 0);
  });
  const content = dialog.querySelector('[data-inventory-detail-content]');
  const close = dialog.querySelector('[data-inventory-close]');
  let controller, trigger, position;
  const table = root.querySelector('.inventory-items-wrap');
  const restorePosition = () => {
    if (!position) return;
    window.scrollTo({left: position.x, top: position.y, behavior: 'instant'});
    table.scrollTo({left: position.tableX, top: position.tableY, behavior: 'instant'});
  };
  const stop = () => {
    controller?.abort();
    trigger?.focus({preventScroll: true});
    restorePosition();
  };
  const closePanel = () => { dialog.close(); stop(); };
  // A queued close event can arrive after keyboard users reopen the panel.
  // It must not cancel the new request or move focus out of the open dialog.
  dialog.addEventListener('close', () => { if (!dialog.open) stop(); });
  dialog.addEventListener('cancel', (event) => { event.preventDefault(); closePanel(); });
  close.addEventListener('click', closePanel);
  dialog.addEventListener('click', (event) => {
    if (event.target !== dialog) return;
    const bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) closePanel();
  });
  root.addEventListener('click', async (event) => {
    const link = event.target.closest('[data-inventory-detail]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    trigger = link;
    position = {x: window.scrollX, y: window.scrollY, tableX: table.scrollLeft, tableY: table.scrollTop};
    controller?.abort();
    controller = new AbortController();
    const request = controller;
    content.textContent = '正在讀取收藏紀錄…';
    const loadingTitle = document.createElement('h2');
    loadingTitle.id = 'inventory-detail-title';
    loadingTitle.textContent = link.textContent;
    content.prepend(loadingTitle);
    if (!dialog.open) dialog.showModal();
    close.focus();
    restorePosition();
    try {
      const url = new URL(link.href);
      url.searchParams.set('panel', '1');
      const response = await fetch(url, {signal: request.signal, headers: {'Accept': 'text/html'}});
      if (!response.ok) throw new Error('讀取失敗');
      const html = await response.text();
      if (!request.signal.aborted && dialog.open) content.innerHTML = html;
    } catch (error) {
      if (request.signal.aborted) return;
      content.textContent = '無法讀取收藏紀錄。請關閉後重試，或直接開啟紀錄頁。';
      content.prepend(loadingTitle);
      const fallback = document.createElement('a');
      fallback.href = link.href;
      fallback.textContent = '開啟紀錄頁';
      content.append(fallback);
    }
  });
})();
