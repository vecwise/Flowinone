(() => {
  'use strict';
  const form = document.getElementById('browse-mode-form');
  if (!form) return;
  const select = form.querySelector('[data-mode-select]');
  if (select) {
    select.addEventListener('change', () => form.requestSubmit());
    // History can restore the value selected just before leaving this page.
    const restore = () => { select.value = document.body.dataset.browseMode; };
    window.addEventListener('pagehide', restore);
    window.addEventListener('pageshow', restore);
  }
  form.addEventListener('submit', () => {
    form.elements.return_to.value = window.location.pathname + window.location.search;
  });
})();
