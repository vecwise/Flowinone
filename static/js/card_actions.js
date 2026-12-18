(() => {
  'use strict';
  const dialog = document.querySelector('[data-card-dialog]');
  const content = dialog.querySelector('[data-card-content]');
  const notice = document.querySelector('.card-notice');
  const undo = notice.querySelector('button');
  let timeout;
  function notify(message, restore) {
    clearTimeout(timeout);
    notice.querySelector('span').textContent = message;
    undo.hidden = !restore;
    undo.onclick = restore || null;
    notice.hidden = false;
    timeout = setTimeout(() => { notice.hidden = true; }, restore ? 12000 : 4000);
  }

  document.addEventListener('flowinone:notice', event => notify(event.detail));

  function closeMenu(menu) {
    menu.open = false;
    menu.querySelector('summary').focus({preventScroll: true});
  }

  function show(title) {
    dialog.querySelector('h2').textContent = title;
    content.replaceChildren();
    dialog.showModal();
  }

  async function related(id, mode) {
    show('相似作品');
    content.textContent = '正在尋找相關作品…';
    const query = new URLSearchParams({mode: mode || document.body.dataset.browseMode, limit: 12});
    const current = new URL(location.href);
    for (const source of current.searchParams.getAll('source')) query.append('source', source);
    const channel = current.searchParams.get('channel');
    if (channel) query.set('channel', channel);
    const controller = new AbortController();
    dialog.addEventListener('close', () => controller.abort(), {once: true});
    try {
      const response = await fetch('/api/catalog/items/' + encodeURIComponent(id) + '/related?' + query,
        {signal: controller.signal});
      if (!response.ok) throw new Error();
      const {items} = await response.json();
      content.replaceChildren();
      for (const item of items) {
        const target = item.album_detail_uri || item.watch_uri || item.launch_uri;
        if (!target) continue;
        const url = new URL(target, location.origin);
        if (!['http:', 'https:'].includes(url.protocol)) continue;
        const link = document.createElement('a');
        link.className = 'card-related';
        link.href = url;
        if (url.origin !== location.origin) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
        const image = document.createElement('img');
        image.alt = '';
        image.src = item.thumbnail_ref || '/static/default_thumbnail.svg';
        link.append(image, item.title);
        content.append(link);
      }
      if (!content.childElementCount) content.textContent = '目前沒有相似作品。';
    } catch (_) {
      if (!controller.signal.aborted) content.textContent = '無法取得相似作品，請稍後再試。';
    }
  }

  async function hide(id, card, hidden) {
    const response = await fetch('/api/catalog/items/' + encodeURIComponent(id) + '/events', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({event_type: hidden ? 'hide' : 'unhide'}),
    });
    if (!response.ok) throw new Error();
    if (hidden) {
      card.hidden = true;
      notify('已從 Flowinone 隱藏，原檔未變更。', () => {
        hide(id, card, false).catch(() => notify('無法復原，請再試一次。'));
      });
    } else {
      card.hidden = false;
      notify('已恢復顯示。');
    }
  }

  document.addEventListener('toggle', async event => {
    const menu = event.target;
    if (!menu.matches('details.gallery-card-more[open]')) return;
    const panel = menu.querySelector('.gallery-card-more-actions');
    panel.style.right = '0';
    panel.style.removeProperty('top');
    panel.style.removeProperty('bottom');
    const bounds = panel.getBoundingClientRect();
    if (bounds.left < 8) panel.style.right = (bounds.left - 8) + 'px';
    const anchor = menu.querySelector('summary').getBoundingClientRect();
    if (bounds.bottom > window.innerHeight - 8 && anchor.top > bounds.height + 16) {
      panel.style.top = 'auto';
      panel.style.bottom = 'calc(100% + 6px)';
    }
    const original = menu.querySelector('[data-album-origin]');
    if (!original || original.href) return;
    try {
      const response = await fetch(original.dataset.albumOrigin);
      if (!response.ok) return;
      const {url} = await response.json();
      if (!url) return;
      original.href = url;
      original.hidden = menu.querySelector('[data-card-copy]').hidden = false;
    } catch (_) { /* Leave unknown source actions hidden. */ }
  }, true);

  document.addEventListener('click', async event => {
    const button = event.target.closest('.gallery-card-more-actions button, .gallery-card-more-actions a');
    if (!button) return;
    const card = button.closest('.gallery-card');
    const menu = button.closest('.gallery-card-more');
    const title = card.querySelector('h3').textContent.trim();
    const thumb = card.querySelector('.gallery-card-media img');
    if (button.matches('[data-card-preview]') && card.hasAttribute('data-navigator-item')) return;
    if (!button.matches('a, [data-card-preview], [data-card-related], [data-card-copy], [data-card-favorite], [data-card-hide], [data-trash-ticket], [data-detach-ticket], [data-catalog-similar-item]')) return;
    closeMenu(menu);
    if (button.matches('[data-card-preview]')) {
      show(title);
      if (thumb) {
        const image = document.createElement('img');
        image.src = thumb.currentSrc || thumb.src;
        image.alt = '';
        content.append(image);
      }
      const info = card.querySelector('[data-card-info]').cloneNode(true);
      info.hidden = false;
      content.append(info);
    } else if (button.dataset.cardRelated) {
      await related(button.dataset.cardRelated, button.dataset.itemMode);
    } else if (button.hasAttribute('data-card-copy')) {
      try {
        await navigator.clipboard.writeText(menu.querySelector('.gallery-card-open').href);
        notify('已複製原網址。');
      } catch (_) { notify('無法複製網址，請檢查剪貼簿權限。'); }
    } else if (button.hasAttribute('data-card-favorite')) {
      card.querySelector('[data-favorite-url]').click();
    } else if (button.dataset.cardHide) {
      try { await hide(button.dataset.cardHide, card, true); }
      catch (_) { notify('無法隱藏，請再試一次。'); }
    } else if (button.dataset.trashTicket || button.dataset.detachTicket) {
      previewTrash(button.dataset.trashTicket || button.dataset.detachTicket, title, thumb,
        button.dataset.detachTicket ? 'detach' : 'trash');
    }
  });

  const trash = document.querySelector('[data-trash-dialog]');
  if (!trash) return;
  const form = trash.querySelector('form');
  const effect = trash.querySelector('[role=status]');
  const cancel = form.querySelector('[type=button]');
  const confirm = form.querySelector('[type=submit]');
  let ticket;
  let action;
  let busy = false;
  let generation = 0;
  cancel.onclick = () => trash.close();
  trash.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  async function send(phase, value) {
    const body = new FormData(form);
    body.set('phase', phase);
    body.set('action', action);
    body.set('ticket', value);
    const response = await fetch(form.action, {method: 'POST', body});
    if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error();
    return response.json();
  }
  async function previewTrash(value, title, thumb, operation) {
    action = operation;
    const detach = action === 'detach';
    trash.querySelector('h2').textContent = detach ? '移出目前資料夾？' : '移至 Eagle 垃圾桶？';
    confirm.textContent = detach ? '移出資料夾' : '移至垃圾桶';
    const current = ++generation;
    ticket = null;
    confirm.disabled = true;
    cancel.textContent = '取消';
    trash.querySelector('strong').textContent = title;
    trash.querySelector('img').src = thumb?.src || '/static/default_thumbnail.svg';
    effect.textContent = '正在核對 Eagle 素材…';
    trash.showModal();
    const data = await send('preview', value).catch(() => null);
    if (generation !== current || !trash.open) return;
    if (!data?.ticket) {
      effect.textContent = data?.error || '無法核對 Eagle 素材，請重新整理。';
      return;
    }
    effect.textContent = detach
      ? '只移出目前資料夾，保留 Eagle 素材及其他 ' + (data.count - 1) + ' 個資料夾的關聯。Flowinone 會同步更新。'
      : '這個素材會從 ' + data.count + ' 個 Eagle 資料夾及 Flowinone 的 Eagle 來源移除。可在 Eagle 垃圾桶復原。';
    ticket = data.ticket;
    confirm.disabled = false;
  }
  form.onsubmit = async event => {
    event.preventDefault();
    if (!ticket || busy) return;
    busy = cancel.disabled = confirm.disabled = true;
    effect.textContent = action === 'detach' ? '正在移出資料夾並同步 Flowinone…' : '正在移至垃圾桶並同步 Flowinone…';
    const result = await send('confirm', ticket).catch(() => null);
    ticket = null;
    busy = cancel.disabled = false;
    if (result?.synced) {
      location.reload();
      return;
    }
    effect.textContent = result?.error || '連線中斷，請先確認 Eagle 素材和同步狀態。';
    cancel.textContent = '關閉';
  };
})();
