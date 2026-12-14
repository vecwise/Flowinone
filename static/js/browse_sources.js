(() => {
  'use strict';
  const form = document.querySelector('[data-global-sources]');
  if (!form) return;
  const inputs = [...form.querySelectorAll('input[name="source"]')];
  const hint = document.getElementById('global-source-hint');
  const selectAll = form.querySelector('[data-global-source-all]');
  let lastChanged;
  let submitting = false;
  for (const input of inputs) {
    input.addEventListener('change', () => {
      if (!inputs.some((item) => item.checked)) {
        input.checked = true;
        hint.textContent = '至少保留一個瀏覽來源';
        return;
      }
      lastChanged = input.value;
      hint.textContent = '來源尚未套用 · 請按 Apply';
    });
  }
  if (selectAll) {
    selectAll.hidden = false;
    selectAll.addEventListener('click', () => {
      inputs.forEach((input) => { input.checked = true; });
      hint.textContent = '來源尚未套用 · 請按 Apply';
    });
  }
  form.addEventListener('submit', (event) => {
    if (submitting) { event.preventDefault(); return; }
    if (!inputs.some((input) => input.checked) && !['all', 'add_bookmarks'].includes(event.submitter?.value)) {
      event.preventDefault();
      hint.textContent = '至少保留一個瀏覽來源';
      return;
    }
    submitting = true;
    try {
      if (lastChanged) sessionStorage.setItem('flowinone-source-focus', lastChanged);
    } catch (_) { /* Storage is optional. */ }
    // Presentation controls can change the URL without reloading this form.
    form.querySelector('input[name="return_to"]').value = window.location.pathname + window.location.search + window.location.hash;
    form.setAttribute('aria-busy', 'true');
    hint.textContent = '正在更新瀏覽來源…';
  });
  try {
    const focused = sessionStorage.getItem('flowinone-source-focus');
    sessionStorage.removeItem('flowinone-source-focus');
    const target = inputs.find((input) => input.value === focused);
    // Source controls now live in folded panels. Reopen them before restoring focus.
    let panel = target?.closest?.('details');
    while (panel) {
      panel.open = true;
      panel = panel.parentElement?.closest('details');
    }
    target?.focus({preventScroll: true});
  } catch (_) { /* Native controls still work without storage. */ }
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) window.location.reload();
  });
})();
