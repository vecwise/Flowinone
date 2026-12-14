(() => {
  'use strict';
  const viewer = document.querySelector('[data-image-viewer]');
  if (!viewer) return;
  const context = JSON.parse(viewer.dataset.imageViewer);
  const stage = viewer.querySelector('[data-image-stage]');
  const image = viewer.querySelector('[data-viewer-image]');
  const previous = viewer.querySelector('[data-image-previous]');
  const next = viewer.querySelector('[data-image-next]');
  const position = viewer.querySelector('[data-image-position]');
  const zoomIn = viewer.querySelector('[data-image-zoom-in]');
  const zoomOut = viewer.querySelector('[data-image-zoom-out]');
  const fit = viewer.querySelector('[data-image-fit]');
  const status = viewer.querySelector('[data-image-status]');
  const prefix = 'flowinone-image-sequence:';
  let snapshot;
  let token;
  let index = -1;
  let zoom = 1;
  let busy = false;
  let drag;
  let dragged = false;

  function message(text) {
    status.textContent = text;
    status.hidden = !text;
  }
  function controls() {
    previous.disabled = busy || index <= 0;
    next.disabled = busy || index < 0 || index >= snapshot.ids.length - 1;
  }
  function resize() {
    if (!image.naturalWidth) return;
    const ratio = Math.min(stage.clientWidth / image.naturalWidth, stage.clientHeight / image.naturalHeight);
    stage.style.setProperty('--image-width', `${image.naturalWidth * ratio * zoom}px`);
    stage.style.setProperty('--image-height', `${image.naturalHeight * ratio * zoom}px`);
  }
  function setZoom(value) {
    zoom = Math.max(1, Math.min(4, value));
    stage.classList.toggle('is-zoomed', zoom > 1);
    resize();
    stage.scrollLeft = (stage.scrollWidth - stage.clientWidth) / 2;
    stage.scrollTop = (stage.scrollHeight - stage.clientHeight) / 2;
    zoomOut.disabled = zoom === 1;
    zoomIn.disabled = zoom === 4;
    fit.textContent = zoom === 1 ? '適合視窗' : `${Math.round(zoom * 100)}% · 重設`;
  }
  zoomIn.addEventListener('click', () => setZoom(zoom + .5));
  zoomOut.addEventListener('click', () => setZoom(zoom - .5));
  fit.addEventListener('click', () => setZoom(1));
  image.addEventListener('load', () => { resize(); message(''); });
  image.addEventListener('error', () => message('圖片暫時無法載入，請重新整理或返回收藏。'));
  window.addEventListener('resize', resize);
  image.addEventListener('click', () => { if (!dragged) setZoom(zoom === 1 ? 2 : 1); });
  image.addEventListener('pointerdown', (event) => {
    dragged = false;
    if (zoom === 1 || event.button !== 0) return;
    event.preventDefault();
    drag = {x: event.clientX, y: event.clientY, left: stage.scrollLeft, top: stage.scrollTop};
    image.setPointerCapture(event.pointerId);
    stage.classList.add('is-dragging');
  });
  image.addEventListener('pointermove', (event) => {
    if (!drag) return;
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    dragged ||= Math.abs(dx) + Math.abs(dy) > 4;
    stage.scrollLeft = drag.left - dx;
    stage.scrollTop = drag.top - dy;
  });
  const endDrag = () => { drag = null; stage.classList.remove('is-dragging'); };
  image.addEventListener('pointerup', endDrag);
  image.addEventListener('pointercancel', endDrag);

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
      if (item.launch_source !== 'eagle' || item.item_type !== 'image') throw new Error();
      const destination = new URL(item.launch_uri, location.href);
      if (destination.origin !== location.origin || !destination.pathname.startsWith('/EAGLE_image/')) throw new Error();
      destination.searchParams.set('return_to', snapshot.returnTo);
      destination.searchParams.set('image_sequence', token);
      location.replace(destination.pathname + destination.search);
    } catch (_) {
      busy = false;
      controls();
      message('這張圖片目前無法開啟，請返回收藏重新確認範圍。');
    }
  }
  previous.addEventListener('click', () => navigate(-1));
  next.addEventListener('click', () => navigate(1));
  document.addEventListener('keydown', (event) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey
        || event.target.closest('input, textarea, select, [contenteditable="true"]')
        || document.querySelector('dialog[open], .compact-menu[open]')) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      location.assign(context.return_to);
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      void navigate(event.key === 'ArrowLeft' ? -1 : 1);
    } else if (['+', '=', '-', '0'].includes(event.key)) {
      event.preventDefault();
      setZoom(event.key === '0' ? 1 : zoom + (event.key === '-' ? -.5 : .5));
    }
  });

  async function initialize() {
    resize();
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
        history.replaceState(history.state, '', current.pathname + current.search);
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
