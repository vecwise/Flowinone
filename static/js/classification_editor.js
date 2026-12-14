(() => {
  'use strict';
  document.addEventListener('input', (event) => {
    const input = event.target;
    const form = input.closest('[data-classification-editor]');
    if (!form || !input.name?.startsWith('value_')) return;
    const mode = form.elements.namedItem(`mode_${input.name.slice(6)}`);
    if (mode) mode.value = 'user';
  });
  document.addEventListener('submit', (event) => {
    const form = event.target.closest('[data-classification-editor]');
    if (!form) return;
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    const status = form.querySelector('[data-classification-save-status]');
    if (status) status.textContent = '正在儲存分類…';
  });
})();
