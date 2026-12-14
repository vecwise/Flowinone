(() => {
  'use strict';
  const viewer = document.querySelector('[data-image-viewer]');
  if (!viewer) return;
  const context = JSON.parse(viewer.dataset.imageViewer);
  const image = viewer.querySelector('[data-viewer-image]');
  const previous = viewer.querySelector('[data-image-previous]');
  const next = viewer.querySelector('[data-image-next]');
  const position = viewer.querySelector('[data-image-position]');
  const status = viewer.querySelector('[data-image-status]');
  const prefix = 'flowinone-image-sequence:';
  let snapshot;
  let token;
  let index = -1;
  let busy = false;

  function message(text) {
    status.textContent = text;
    status.hidden = !text;
  }
  function controls() {
    previous.disabled = busy || index <= 0;
    next.disabled = busy || index < 0 || index >= snapshot.ids.length - 1;
  }
  image.addEventListener('load', () => message(''));
  image.addEventListener('error', () => message('圖片暫時無法載入，請重新整理或返回收藏。'));

  async function navigate(offset) {
    if (!snapshot || busy || index + offset < 0 || index + offset >= snapshot.ids.length) return;
    busy = true;
    controls();
    message('正在開啟圖片…');
    try {
      const id = snapshot.ids[index + offset];
      const response = await fetch(`/api/catalog/items/${encodeURIComponent(id)}?${context.item_query}`);
      if (!response.ok) throw new Error();
      const item = await response.json();
      const pathPrefix = {local: '/image/', eagle: '/EAGLE_image/'}[item.launch_source];
      if (!pathPrefix || item.item_type !== 'image' || !item.launch_uri) throw new Error();
      const destination = new URL(item.launch_uri, location.href);
      if (destination.origin !== location.origin || !destination.pathname.startsWith(pathPrefix)) throw new Error();
      destination.searchParams.set('return_to', snapshot.returnTo);
      destination.searchParams.set('image_sequence', token);
      const ui = new URL(location.href).searchParams.get('ui');
      if (ui) destination.searchParams.set('ui', ui);
      location.replace(destination.pathname + destination.search + destination.hash);
    } catch (_) {
      busy = false;
      controls();
      message('這張圖片目前無法開啟，請返回收藏重新確認範圍。');
    }
  }
  previous.addEventListener('click', () => navigate(-1));
  next.addEventListener('click', () => navigate(1));
  const viewport = createImageViewport({
    root: viewer,
    move: navigate,
    escape: () => location.assign(context.return_to),
    shortcutsEnabled: () => !document.querySelector('dialog[open], .compact-menu[open]'),
  });
  viewport.setImage(image);

  async function initialize() {
    try {
      if (!context.sequence_url || !context.item_id) throw new Error('no-range');
      token = new URL(location.href).searchParams.get('image_sequence');
      const cached = token && JSON.parse(sessionStorage.getItem(prefix + token) || 'null');
      if (cached?.scope === context.scope && cached.returnTo === context.return_to && Array.isArray(cached.ids)) {
        snapshot = cached;
      } else {
        const response = await fetch(context.sequence_url);
        if (!response.ok) throw new Error();
        const result = await response.json();
        if (result.scope !== context.scope || !Array.isArray(result.ids)) throw new Error();
        snapshot = {scope: context.scope, ids: result.ids, returnTo: context.return_to};
        token = crypto.randomUUID();
        // Keep a small number of per-tab scopes without storing media or HTML.
        const keys = Object.keys(sessionStorage).filter(key => key.startsWith(prefix));
        keys.slice(0, Math.max(0, keys.length - 2)).forEach(key => sessionStorage.removeItem(key));
        const stored = JSON.stringify(snapshot);
        try { sessionStorage.setItem(prefix + token, stored); }
        catch (_) {
          keys.forEach(key => sessionStorage.removeItem(key));
          sessionStorage.setItem(prefix + token, stored);
        }
        const current = new URL(location.href);
        current.searchParams.set('image_sequence', token);
        history.replaceState(history.state, '', current.pathname + current.search + current.hash);
      }
      index = snapshot.ids.indexOf(context.item_id);
      position.textContent = index < 0 ? '這張圖片不在目前範圍內' : `第 ${index + 1} / ${snapshot.ids.length} 張`;
      controls();
    } catch (_) {
      position.textContent = '可放大觀看 · 返回清單後選擇圖片範圍';
    } finally {
      // Freeze before recording: unviewed and recently-viewed lists must not jump.
      if (context.item_id) void fetch(`/api/catalog/items/${encodeURIComponent(context.item_id)}/events`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({event_type: 'open'}),
      }).catch(() => {});
    }
  }
  void initialize();
})();
