(function initializeWorkbench(global) {
  'use strict';
  const NOTICE_KEY = 'flowinone-bookmark-archive-notice';
  function createWorkbench(root = global.document) {
    const page = root.querySelector('[data-navigator-query-payload]');
    const form = root.querySelector('#navigator-query');
    if (!page || !form) return null;
    const query = JSON.parse(page.dataset.navigatorQueryPayload);
    const collection = root.querySelector('[data-collection-context]');
    const header = root.querySelector('[data-workbench-search]');
    const home = root.querySelector('[data-workbench-search-home]');
    const media = form.querySelector('.catalog-media-select');
    const mediaSlot = root.querySelector('[data-workbench-media-slot]');
    const search = form.querySelector('#navigator-q');
    const placeholder = search.placeholder;
    const syncLayout = () => {
      const workbench = root.documentElement.dataset.ui === 'workbench';
      if (workbench && !collection) {
        if (header && form.parentNode !== header) header.appendChild(form);
        if (media && mediaSlot && media.parentNode !== mediaSlot) {
          media.querySelector('select').setAttribute('form', 'navigator-query');
          mediaSlot.appendChild(media);
        }
        search.placeholder = query.channel || query.target?.startsWith('collection:') ? placeholder
          : query.folder ? `搜尋資料夾：${query.folder.split(' / ').pop()}`
          : query.archive === 'archived' ? '搜尋已封存的書籤…' : '搜尋目前來源的收藏…';
      } else {
        if (home && form.parentNode !== home) home.appendChild(form);
        if (media && media.parentNode !== form) {
          form.appendChild(media);
          media.querySelector('select').removeAttribute('form');
        }
        search.placeholder = placeholder;
      }
    };
    root.addEventListener('flowinone:ui-changed', syncLayout);
    syncLayout();

    const feedback = root.querySelector('[data-bookmark-archive-feedback]');
    const message = root.querySelector('[data-bookmark-archive-message]');
    const undo = root.querySelector('[data-bookmark-archive-undo]');
    let notice = null;
    const draftKey = `flowinone-archive-draft:${page.dataset.navigatorQuery}`;
    const writeStorage = (key, value) => { try { global.sessionStorage.setItem(key, value); } catch (_) {} };
    const clearStorage = (key) => { try { global.sessionStorage.removeItem(key); } catch (_) {} };
    try {
      notice = JSON.parse(global.sessionStorage.getItem(NOTICE_KEY) || 'null');
      const draft = global.sessionStorage.getItem(draftKey);
      if (draft !== null) search.value = draft;
      clearStorage(draftKey);
    } catch (_) { /* Optional per-tab feedback. */ }
    const showNotice = () => {
      if (!feedback || !notice) return;
      feedback.hidden = false;
      message.textContent = notice.message;
      undo.hidden = !notice.id;
    };
    showNotice();
    async function update(id, archived, trigger) {
      trigger.disabled = true;
      try {
        const response = await global.fetch(`/api/catalog/items/${encodeURIComponent(id)}/bookmark-archive`, {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({archived}),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || '無法更新書籤封存狀態');
        notice = {id, archived, message: archived ? '已封存書籤來源；其他來源與 Chrome 原書籤保留。' : '已還原書籤來源。'};
        writeStorage(NOTICE_KEY, JSON.stringify(notice));
        writeStorage(draftKey, search.value);
        writeStorage(`flowinone-navigator-scroll:${page.dataset.navigatorQuery}`, String(global.scrollY));
        global.location.reload();
      } catch (error) {
        notice = {message: error.message};
        showNotice();
        trigger.disabled = false;
      }
    }
    root.addEventListener('click', (event) => {
      const button = event.target.closest('[data-bookmark-archive]');
      if (!button || button.disabled) return;
      void update(button.dataset.bookmarkArchive, button.dataset.bookmarkArchived !== '1', button);
    });
    undo?.addEventListener('click', () => { if (notice?.id) void update(notice.id, !notice.archived, undo); });
    root.querySelector('[data-bookmark-archive-dismiss]')?.addEventListener('click', () => {
      feedback.hidden = true;
      notice = null;
      clearStorage(NOTICE_KEY);
    });
    return {syncLayout};
  }
  global.FlowinoneWorkbench = {createWorkbench};
  if (global.document) createWorkbench();
}(window));
