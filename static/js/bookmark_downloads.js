(() => {
  'use strict';
  const dialog = document.querySelector('[data-download-dialog]');
  const tray = document.querySelector('[data-download-tray]');
  const destination = dialog.querySelector('select');
  const list = dialog.querySelector('ul');
  const submit = dialog.querySelector('[data-download-submit]');
  const refresh = dialog.querySelector('[data-download-refresh]');
  const selected = new Map();
  const labels = {
    queued: '等待下載', running: '下載中', cancel_requested: '正在停止', succeeded: '下載完成',
    cancelled: '已取消', failed: '下載失敗', interrupted: '下載中斷', partial: '部分完成',
  };
  let items = [];
  let batch = false;
  let busy = false;
  let previewing = false;
  let generation = 0;

  function updateTray() {
    tray.hidden = !selected.size;
    tray.textContent = '批次下載（' + selected.size + '）';
    document.querySelectorAll('[data-select-download]').forEach(button => {
      const chosen = selected.has(button.dataset.selectDownload);
      button.setAttribute('aria-pressed', String(chosen));
      button.textContent = chosen ? '移出批次下載' : '加入批次下載';
    });
  }

  function controls() {
    const ready = items.filter(item => item.ready).length;
    submit.disabled = busy || previewing || !ready;
    submit.textContent = ready ? '加入下載佇列（' + ready + '）' : '加入下載佇列';
    destination.disabled = refresh.disabled = busy;
    dialog.querySelector('form button').disabled = busy;
  }

  function key(item) { return 'flow-download:' + item.id + ':' + item.dest; }

  async function request(item, action) {
    const response = await fetch('/api/catalog/items/' + encodeURIComponent(item.id) + '/download', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action, destination: item.dest, ...item.ticket}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '下載器未回應');
    return data;
  }

  async function run(item, action) {
    if (item.generation !== generation || item.pending) return;
    item.pending = true;
    clearTimeout(item.timer);
    item.ready = false;
    if (action !== 'status') item.button.hidden = true;
    item.status.textContent = action === 'status' ? item.status.textContent : '處理中…';
    try {
      const data = await request(item, action);
      if (item.generation !== generation) return;
      item.path.textContent = data.target;
      if (action === 'preview') {
        item.ticket = {proof: data.proof};
        const duplicate = data.work_key && items.some(other =>
          other.ready && other.workKey === data.work_key && other.target === data.target);
        item.workKey = data.work_key;
        item.target = data.target;
        item.ready = !duplicate;
        const policy = data.capabilities?.folder_policy === 'collection' && item.dest === 'eagle'
          ? ' · 自動建立相簿' : '';
        item.status.textContent = (data.site || '書籤') + (duplicate ? ' · 同批重複作品，略過' : ' · 可下載' + policy);
        item.path.textContent = data.url + ' → ' + data.target;
        return;
      }
      item.ticket = {proof: data.proof, job_id: data.job_id};
      if (action === 'enqueue') {
        try { sessionStorage.setItem(key(item), JSON.stringify(item.ticket)); }
        catch { /* Keep tracking in memory when browser storage is disabled. */ }
      }
      if (batch && action === 'enqueue') {
        selected.delete(item.id);
        updateTray();
      }
      const progress = data.total > 0 ? ' ' + data.completed + '/' + data.total : '';
      item.status.textContent = (labels[data.status] || data.status) + progress +
        (data.message ? ' · ' + data.message : '');
      if (data.status === 'succeeded') {
        document.dispatchEvent(new CustomEvent('flowinone:download-complete', {detail: item.id}));
      }
      const active = ['running', 'queued', 'cancel_requested'].includes(data.status);
      item.active = active;
      if (active) item.timer = setTimeout(() => run(item, 'status'), 2000);
      if (active && data.status !== 'cancel_requested') {
        actionButton(item, '取消下載', () => run(item, 'cancel'));
      } else if (['failed', 'partial', 'cancelled', 'interrupted'].includes(data.status)) {
        actionButton(item, '重試', () => run(item, 'retry'));
      } else {
        item.button.hidden = true;
      }
    } catch (error) {
      item.status.textContent = error.message;
      if (item.ticket.job_id) actionButton(item, '更新狀態', () => run(item, 'status'));
    } finally {
      item.pending = false;
      controls();
    }
  }

  function actionButton(item, label, click) {
    item.button.textContent = label;
    item.button.onclick = click;
    item.button.hidden = false;
  }

  // A closed preview must not stop tracking already submitted work on this page.
  const background = new Map();
  function follow(item) {
    if (!item.active || !item.ticket.job_id || background.has(key(item))) return;
    const poll = async () => {
      background.delete(key(item));
      if (!document.getElementById('item-' + item.id)) return;
      try {
        const job = await request(item, 'status');
        if (job.status === 'succeeded') {
          document.dispatchEvent(new CustomEvent('flowinone:download-complete', {detail: item.id}));
        } else if (['queued', 'running', 'cancel_requested'].includes(job.status)) {
          follow(item);
        }
      } catch { /* Reopen the card to reconnect after a service restart. */ }
    };
    background.set(key(item), setTimeout(poll, 8000));
  }

  function reset() {
    generation++;
    items.forEach(item => {
      clearTimeout(item.timer);
      follow(item);
    });
  }

  async function preview(entries, fresh = false) {
    reset();
    previewing = true;
    list.replaceChildren();
    items = entries.map(({id, title}) => {
      const row = document.createElement('li');
      row.innerHTML = '<div><strong></strong><small></small><small role="status"></small></div>' +
        '<button type="button" class="action-button" hidden></button>';
      row.querySelector('strong').textContent = title;
      list.append(row);
      const item = {id, title, dest: destination.value, generation, path: row.querySelector('small'),
        status: row.querySelector('[role=status]'), button: row.querySelector('button')};
      clearTimeout(background.get(key(item)));
      background.delete(key(item));
      item.ticket = {};
      if (!fresh) {
        try { item.ticket = JSON.parse(sessionStorage.getItem(key(item)) || '{}'); }
        catch { /* Preview again if the saved receipt cannot be read. */ }
      }
      return item;
    });
    controls();
    const current = generation;
    for (const item of items) {
      if (current !== generation) return;
      await run(item, item.ticket.job_id ? 'status' : 'preview');
    }
    if (current === generation) {
      previewing = false;
      controls();
    }
  }

  function open(entries, multiple) {
    batch = multiple;
    dialog.showModal();
    preview(entries);
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-download-bookmark],[data-select-download]');
    if (!button) return;
    const menu = button.closest('details');
    if (menu) menu.open = false;
    const id = button.dataset.downloadBookmark || button.dataset.selectDownload;
    const title = button.closest('.gallery-card')?.querySelector('h3')?.textContent.trim()
      || document.querySelector('[data-gallery-detail-title]')?.textContent || document.title;
    if (button.hasAttribute('data-select-download')) {
      if (selected.has(id)) selected.delete(id);
      else selected.set(id, {id, title});
      updateTray();
    } else open([{id, title}], false);
  });
  tray.onclick = () => open([...selected.values()], true);
  destination.onchange = () => preview(items);
  refresh.onclick = () => preview(items, true);
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  dialog.addEventListener('close', reset);
  submit.onclick = async () => {
    const queue = items.filter(item => item.ready);
    busy = true;
    controls();
    try {
      for (const item of queue) await run(item, 'enqueue');
    } finally {
      busy = false;
      controls();
    }
  };
})();
