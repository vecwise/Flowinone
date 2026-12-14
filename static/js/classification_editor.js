(() => {
  'use strict';
  const submitting = new WeakSet();
  document.addEventListener('input', (event) => {
    const input = event.target;
    const form = input.closest('[data-classification-editor]');
    if (!form || !input.name?.startsWith('value_')) return;
    const mode = form.elements.namedItem(`mode_${input.name.slice(6)}`);
    if (mode) mode.value = 'user';
  });
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!form.matches('[data-classification-editor], .mode-rules-form') && !form.closest('.classification-settings')) return;
    if (submitting.has(form)) { event.preventDefault(); return; }
    submitting.add(form);
    if (form.hasAttribute('data-album-editor')) {
      const current = new URL(window.location.href);
      const destination = new URL(form.action);
      for (const name of ['view', 'shape', 'names']) {
        if (current.searchParams.has(name)) destination.searchParams.set(name, current.searchParams.get(name));
        else destination.searchParams.delete(name);
      }
      form.action = destination.href;
    }
    const submitter = event.submitter;
    const action = submitter?.value || form.elements.namedItem('action')?.value;
    if (submitter?.name) {
      const selected = document.createElement('input');
      selected.type = 'hidden'; selected.name = submitter.name; selected.value = submitter.value;
      form.appendChild(selected);
    }
    form.setAttribute('aria-busy', 'true');
    for (const button of form.querySelectorAll('button[type="submit"]')) {
      button.disabled = true;
      if (form.closest('.classification-settings') || form.matches('.mode-rules-form')) {
        button.textContent = action === 'reparse' ? '正在重新解析…' : action === 'alias_preview' ? '正在預覽…' : action === 'alias_delete' ? '正在移除…' : '正在儲存…';
      }
    }
    const status = form.querySelector('[data-classification-save-status]');
    if (status) status.textContent = '正在儲存分類…';
  });
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) { window.location.reload(); return; }
  });
})();
