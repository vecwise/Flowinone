(function initializeBrowseModes(global) {
  'use strict';
  const root = global.document;
  const select = root.querySelector('[data-mode-select]');
  select?.addEventListener('change', () => select.form.requestSubmit());
  if (root.body.hasAttribute('data-scoped-browse-mode')) {
    const form = root.getElementById('browse-mode-form');
    form?.addEventListener('submit', () => {
      form.elements.return_to.value = global.location.pathname + global.location.search;
    });
    return;
  }
  const active = root.body.dataset.browseMode;
  // The mode path represents an explicit selection. History and later tab
  // refreshes use the neutral homepage, so they cannot reselect an old mode.
  const homeModePath = global.location.pathname.match(/^\/home\/(non-h|h|music)\/(collections\/)?$/);
  if (homeModePath) {
    const neutral = new URL(global.location.href);
    neutral.pathname = homeModePath[2] ? '/home/collections/' : '/home/';
    global.history.replaceState(global.history.state, '', neutral.href);
  }
  const key = 'flowinone-browse-mode';
  try { global.localStorage.setItem(key, active); } catch (_) { /* Cookie preference remains available. */ }
  let checking = false;
  async function checkMode() {
    if (checking || root.visibilityState === 'hidden') return;
    checking = true;
    try {
      const response = await global.fetch('/api/browse-mode', {cache: 'no-store'});
      if (!response.ok) return;
      const state = await response.json();
      if (state.mode !== root.body.dataset.browseMode) {
        if (root.querySelector('[data-page-family="manage"]')) {
          root.body.dataset.browseMode = state.mode;
          if (select) select.value = state.mode;
        } else if (root.querySelector('[data-page-family="detail"]') || global.location.pathname.startsWith('/home/')) {
          const destination = new URL('/home/', global.location.href);
          const ui = new URL(global.location.href).searchParams.get('ui');
          if (ui) destination.searchParams.set('ui', ui);
          global.location.assign(destination.href);
        } else global.location.reload();
      }
    } catch (_) { /* A failed check does not discard the current page. */ }
    finally { checking = false; }
  }
  global.addEventListener('pageshow', (event) => { if (event.persisted) void checkMode(); });
  global.addEventListener('storage', (event) => { if (event.key === key) void checkMode(); });
  root.addEventListener('visibilitychange', () => { if (root.visibilityState === 'visible') void checkMode(); });
}(window));
