(() => {
  'use strict';
  const dialog = document.querySelector('[data-folder-dialog]');
  const form = dialog.querySelector('form');
  const policy = form.elements.policy;
  const status = form.querySelector('[role=status]');
  const submit = form.querySelector('[type=submit]');
  const cancel = form.querySelector('[type=button]');
  const link = form.querySelector('[data-open-folder]');
  const notify = message => document.dispatchEvent(new CustomEvent('flowinone:notice', {detail: message}));
  let trigger, ticket, busy = false, generation = 0;

  async function send(phase, value) {
    const body = new FormData(form);
    body.set('phase', phase);
    body.set('ticket', value);
    try {
      const response = await fetch(form.action, {method: 'POST', body});
      return await response.json();
    } catch {
      return {error: '連線中斷，請先核對 Eagle 狀態。'};
    }
  }

  async function preview() {
    const current = ++generation;
    submit.disabled = true;
    ticket = null;
    status.textContent = '正在核對資料夾…';
    const data = await send('preview', trigger.dataset.folderTicket);
    if (current !== generation || !dialog.open) return;
    if (data.error) {
      status.textContent = data.error;
      return;
    }
    form.querySelector('strong').textContent = data.title;
    const count = policy.value === 'keep' ? 0 : data.count - (policy.value === 'exclusive' ? data.shared : 0);
    status.textContent = data.count ?
      '共 ' + data.count + ' 筆，含 ' + data.shared + ' 筆共用素材。將移至垃圾桶 ' + count + ' 筆。' +
      (policy.value === 'all' && data.shared ? '其他資料夾也會失去這些共用素材。' : '') :
      '沒有直接收錄的素材。如需刪除空資料夾，請在 Eagle 操作。';
    ticket = data.ticket;
    submit.disabled = !data.count;
    submit.textContent = count ? '確認移至垃圾桶 ' + count + ' 筆' : '確認移出資料夾';
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-folder-ticket]');
    if (!button) return;
    button.closest('details').open = false;
    if (busy) return notify('上一筆資料夾操作仍在處理中。');
    trigger = button;
    policy.disabled = false;
    policy.value = 'keep';
    form.querySelector('strong').textContent = '';
    link.href = 'eagle://folder/' + encodeURIComponent(button.dataset.folderId);
    cancel.textContent = '取消';
    dialog.showModal();
    preview();
  });
  cancel.onclick = () => dialog.close();
  policy.onchange = preview;
  form.onsubmit = async event => {
    event.preventDefault();
    if (busy || !ticket || submit.disabled) return;
    busy = submit.disabled = true;
    const pending = send('confirm', ticket);
    policy.disabled = true;
    cancel.textContent = '收起';
    status.textContent = '正在更新 Eagle，收起後仍會繼續執行。';
    const result = await pending;
    busy = false;
    ticket = null;
    cancel.textContent = '關閉';
    const message = result.error || '已移除直接收錄的素材。可在 Eagle 刪除空資料夾。';
    status.textContent = message;
    if (!dialog.open) notify(message);
    if (!result.synced) return;
    const card = trigger.closest('.gallery-card');
    if (trigger.closest('[data-album-menu]')) {
      location.assign(document.querySelector('[data-album-return]').href);
    } else if (card?.hasAttribute('data-navigator-item')) {
      card.dispatchEvent(new CustomEvent('flowinone:remove-card', {bubbles: true}));
      card.remove();
    } else if (!card) {
      document.querySelectorAll('.media-gallery .gallery-card, [data-open-album]').forEach(node => node.remove());
    }
  };
})();
