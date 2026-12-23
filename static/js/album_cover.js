(() => {
  'use strict';

  const menu = document.querySelector('[data-viewer-cover]');
  let selected = menu?.dataset.viewerCover || '';

  function updateChoice(form) {
    const member = form.dataset.albumCoverForm;
    const current = member === selected;
    const button = form.querySelector('button');
    button.setAttribute('aria-disabled', String(current));
    if (member) button.textContent = current ? '目前封面' : '設為圖集封面';
  }

  if (menu) {
    const dialog = menu.closest('dialog');
    const form = menu.querySelector('form');
    document.addEventListener('flowinone:album-image-shown', event => {
      if (!dialog.open) return;
      menu.open = false;
      form.dataset.albumCoverForm = event.detail;
      form.elements.cover_item_id.value = event.detail;
      form.querySelector('[role=status]').textContent = '';
      updateChoice(form);
      menu.hidden = false;
    });
    dialog.addEventListener('cancel', event => {
      if (!menu.open) return;
      event.preventDefault();
      menu.open = false;
      menu.querySelector('summary').focus();
    });
    dialog.addEventListener('close', () => {
      menu.open = false;
      menu.hidden = true;
    });
  }

  let saving = false;
  document.addEventListener('submit', async (event) => {
    const form = event.target;
    if (!form.matches('[data-album-cover-form]')) return;
    event.preventDefault();

    const button = form.querySelector('button');
    if (saving || button.getAttribute('aria-disabled') === 'true') return;

    const submitted = form.dataset.albumCoverForm;
    const status = form.querySelector('[data-album-cover-status]');
    for (const message of document.querySelectorAll('[data-album-cover-status]')) {
      message.textContent = '';
    }
    saving = true;
    form.setAttribute('aria-busy', 'true');
    status.textContent = '正在儲存封面…';
    try {
      const response = await fetch(form.action, {
        method: 'POST',
        headers: {'Accept': 'application/json'},
        body: new FormData(form),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !Object.hasOwn(payload, 'cover_item_id')) {
        throw new Error(payload.error || '無法儲存封面，請再試一次。');
      }

      selected = payload.cover_item_id || '';
      document.querySelectorAll('[data-album-cover-form]').forEach(updateChoice);
      if (submitted === form.dataset.albumCoverForm) {
        status.textContent = selected ? '圖集封面已更新。' : '已恢復自動封面。';
      }
    } catch (error) {
      if (submitted !== form.dataset.albumCoverForm) return;
      status.textContent = error instanceof TypeError ? '無法連線，請再試一次。' : error.message;
    } finally {
      saving = false;
      form.removeAttribute('aria-busy');
    }
  });
})();
