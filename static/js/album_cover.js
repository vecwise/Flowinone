(() => {
  'use strict';

  const reader = document.querySelector('[data-album-detail]');
  if (!reader) return;

  let saving = false;
  reader.addEventListener('submit', async (event) => {
    const form = event.target;
    if (!form.matches('[data-album-cover-form]')) return;
    event.preventDefault();

    const button = form.querySelector('button');
    if (saving || button.getAttribute('aria-disabled') === 'true') return;

    const status = form.querySelector('[data-album-cover-status]');
    for (const message of reader.querySelectorAll('[data-album-cover-status]')) {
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

      const selected = payload.cover_item_id || '';
      for (const control of reader.querySelectorAll('[data-album-cover-form]')) {
        const member = control.dataset.albumCoverForm;
        const current = member === selected;
        const action = control.querySelector('button');
        action.setAttribute('aria-disabled', String(current));
        if (member) action.textContent = current ? '目前封面' : '設為圖集封面';
      }
      status.textContent = selected ? '圖集封面已更新。' : '已恢復自動封面。';
    } catch (error) {
      status.textContent = error instanceof TypeError ? '無法連線，請再試一次。' : error.message;
    } finally {
      saving = false;
      form.removeAttribute('aria-busy');
    }
  });
})();
