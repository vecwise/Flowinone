(function initializeMediaReview(global) {
  'use strict';
  const choices = new Set(['', 'video', 'album', 'page']);
  function createMediaReview(root = global.document) {
    const page = root?.querySelector('[data-media-review-scope]');
    if (!page) return null;
    const prefix = `flowinone-media-review-draft.v1:${page.dataset.mediaReviewScope}:`;
    const note = page.querySelector('[data-media-review-draft-status]');
    const states = [];
    let unavailable = false;
    const storage = (operation, ...args) => {
      try { return global.localStorage[operation](...args); }
      catch (_) { unavailable = true; return null; }
    };
    const read = (id) => {
      try {
        const draft = JSON.parse(storage('getItem', prefix+id) || 'null');
        return draft && choices.has(draft.choice) && typeof draft.token === 'string'
          && draft.token.length > 0 && draft.token.length <= 64 && typeof draft.revision === 'string' ? draft : null;
      } catch (_) { return null; }
    };
    const updateNote = () => {
      if (!note) return;
      const count = states.filter(s => s.token.value && s.select.value).length;
      const changed = states.some(s => s.token.value && s.draftRevision !== s.revision.value);
      note.hidden = false;
      note.dataset.draftState = unavailable ? 'unavailable' : count ? 'restored' : 'ready';
      note.textContent = unavailable ? '瀏覽器無法保存草稿，請先儲存選擇再離開此頁。'
        : count ? `本頁保留 ${count} 筆未儲存選擇，換頁、搜尋或重新整理會自動還原。${changed ? '部分收藏已更新，請核對最新結果後再儲存。' : ''}`
        : '尚未儲存的選擇會保存在此瀏覽器，換頁、搜尋或重新整理會自動還原。';
    };
    // A receipt is issued only after the existing save transaction succeeds.
    // Match the edit token so an older response cannot erase a newer draft.
    try {
      const receipts = JSON.parse(page.querySelector('[data-media-review-saved]')?.textContent || '[]');
      for (const receipt of receipts) {
        if (receipt.scope !== page.dataset.mediaReviewScope || !Array.isArray(receipt.items)) continue;
        for (const item of receipt.items) {
          const draft = read(item.id);
          if (draft && draft.token === item.token && draft.choice === item.choice) storage('removeItem', prefix+item.id);
        }
      }
    } catch (_) { /* Without an explicit receipt, never clear a draft. */ }
    const remember = (state) => {
      if (!choices.has(state.select.value)) return;
      if (state.value === state.select.value) return;
      state.value = state.select.value;
      state.token.value = global.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      state.draftRevision = state.revision.value;
      storage('setItem', prefix+state.id, JSON.stringify({choice: state.value, token: state.token.value, revision: state.draftRevision}));
      updateNote();
    };
    for (const row of page.querySelectorAll('[data-media-review-item]')) {
      const select = row.querySelector('select[data-media-review-saved-choice]');
      if (!select) continue;
      const state = {id: row.dataset.mediaReviewItem, select,
        revision: row.querySelector('input[name^="revision_"]'), token: row.querySelector('input[name^="draft_token_"]'),
        value: select.value};
      if (!state.revision || !state.token) continue;
      const draft = read(state.id);
      if (draft && page.dataset.mediaReviewSubmitted !== '1') {
        select.value = state.value = draft.choice;
        state.token.value = draft.token;
        state.draftRevision = draft.revision;
      } else if (draft) {
        // The error response already contains the submitted choices.
        state.draftRevision = draft.revision;
        if (!state.token.value && select.value === draft.choice) state.token.value = draft.token;
        else if (!state.token.value && select.value !== select.dataset.mediaReviewSavedChoice) {
          state.value = select.dataset.mediaReviewSavedChoice;
          remember(state);
        }
      } else if (select.value !== select.dataset.mediaReviewSavedChoice) {
        // Preserve an input or browser-restored value set before this script loaded.
        state.value = select.dataset.mediaReviewSavedChoice;
        remember(state);
      }
      states.push(state);
      select.addEventListener('input', () => remember(state));
      select.addEventListener('change', () => remember(state));
    }
    const flushChanges = () => { states.forEach(remember); };
    root.addEventListener('submit', flushChanges);
    global.addEventListener('pagehide', flushChanges);
    // Match other management forms: read fresh server state after history restore.
    global.addEventListener('pageshow', event => { if (event.persisted) global.location.reload(); });
    updateNote();
    return {flushChanges};
  }
  global.FlowinoneMediaReview = {createMediaReview};
  if (global.document) createMediaReview();
}(window));
