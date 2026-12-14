(() => {
  'use strict';
  const {read, write, mount} = window.FlowinoneSidebar;
  const body = document.body;
  const side = document.getElementById('app-sidebar');
  const toggle = document.getElementById('sidebar-toggle');
  const shade = document.getElementById('sidebar-shade');
  const grip = document.getElementById('side-resize');
  const pin = side.querySelector('[data-side-pin]');
  const panel = side.querySelector('[data-side-panel="library"]');
  const tree = side.querySelector('[data-side-tree]');
  const group = body.dataset.shell;
  const opened = () => body.dataset.sideOpen === 'true';
  const pinned = () => body.dataset.pinned === 'true';
  const scrollKey = 'sidebar-scroll:' + body.dataset.browseMode + ':' + group;
  const menu = document.getElementById('folder-actions');
  const folderKey = kind => body.dataset.browseMode + ':' + kind;
  const saved = kind => {
    try {
      const keys = JSON.parse(read(folderKey(kind)));
      return Array.isArray(keys) ? keys.filter(key => typeof key === 'string') : [];
    } catch { return []; }
  };
  function update(kind, key, remove = false) {
    const keys = saved(kind).filter(item => item !== key);
    if (!remove) keys.unshift(key);
    write(folderKey(kind), JSON.stringify(keys.slice(0, kind === 'recent' ? 6 : 40)));
  }
  function decorateFolders() {
    const folders = new Map();
    for (const node of tree.querySelectorAll('[data-folder-node]')) {
      const link = node.querySelector('.workbench-folder-link');
      const key = node.dataset.folderKey;
      link.dataset.shortcut = key;
      folders.set(key, link);
      if (side.dataset.folderKey === key ||
          (side.dataset.folderId && key.startsWith('eagle_tree:') && key.endsWith(':' + side.dataset.folderId))) {
        link.setAttribute('aria-current', 'page');
        for (let parent = link.closest('details'); parent; parent = parent.parentElement.closest('details')) parent.open = true;
      }
    }
    const shortcuts = tree.querySelector('[data-shortcuts]');
    if (!shortcuts) return;
    shortcuts.replaceChildren();
    for (const [kind, title] of [['pinned','釘選'],['recent','最近瀏覽']]) {
      const links = saved(kind).map(key => folders.get(key)).filter(Boolean);
      if (!links.length) continue;
      const section = document.createElement('details');
      section.open = kind === 'pinned';
      const summary = document.createElement('summary');
      summary.textContent = title;
      section.append(summary, ...links.map(link => link.cloneNode(true)));
      shortcuts.append(section);
    }
  }
  let mounted = false;
  async function load() {
    if (!opened() || panel.hidden || mounted) return;
    mounted = true;
    try {
      if (!tree.firstElementChild) {
        tree.textContent = '正在載入資料夾…';
        const response = await fetch(side.dataset.sidebarUrl, {headers: {'X-Flowinone-Fragment': 'sidebar-shell'}});
        if (!response.ok) throw new Error();
        const fragment = document.createElement('template');
        fragment.innerHTML = await response.text();
        const result = fragment.content.querySelector('.workbench-sidebar');
        if (!result) throw new Error();
        tree.replaceChildren(result);
      }
      const restore = () => {
        decorateFolders();
        const active = tree.querySelector('[data-folder-node] [aria-current]');
        if (active) {
          const bounds = active.getBoundingClientRect();
          if (bounds.top < panel.getBoundingClientRect().top || bounds.bottom > panel.getBoundingClientRect().bottom)
            panel.scrollTop += bounds.top - panel.getBoundingClientRect().top - 72;
        }
      };
      mount(side.dataset.sidebarUrl, restore, [...saved('pinned'), ...saved('recent')]);
      try { panel.scrollTop = Number(sessionStorage.getItem(scrollKey)) || 0; } catch {}
      restore();
    } catch {
      mounted = false;
      tree.textContent = '載入失敗，請收合後重試。';
    }
  }
  function sync() {
    const overlay = opened() && !pinned();
    side.inert = !opened();
    toggle.setAttribute('aria-expanded', String(opened()));
    pin.setAttribute('aria-pressed', String(pinned()));
    pin.title = pinned() ? '改為浮動側欄' : '固定側欄';
    pin.setAttribute('aria-label', pin.title);
    shade.hidden = !overlay;
    menu.hidden = true;
    grip.setAttribute('aria-valuenow', parseInt(body.style.getPropertyValue('--side-width')));
    document.querySelectorAll('#main-content, #home-layout').forEach(main => { main.inert = overlay; });
    document.dispatchEvent(new CustomEvent('flowinone:sidebar-changed'));
    void load();
  }
  function positionChange(action) {
    const grid = document.querySelector('[data-gallery-view]');
    const anchor = grid && scrollY > 0 ? [...grid.children].find(card => card.getBoundingClientRect().bottom > 70) : null;
    const top = anchor?.getBoundingClientRect().top;
    action();
    sync();
    if (anchor) requestAnimationFrame(() => {
      window.scrollBy({top: anchor.getBoundingClientRect().top - top, behavior: 'instant'});
    });
  }
  function switchSide() {
    positionChange(() => {
      body.dataset.sideOpen = String(!opened());
      if (pinned()) write(group + ':open', opened());
    });
    if (!opened()) toggle.focus({preventScroll: true});
  }
  toggle.onclick = switchSide;
  shade.onclick = switchSide;
  pin.onclick = () => positionChange(() => {
    body.dataset.pinned = String(!pinned());
    write(group + ':pinned', pinned());
    if (pinned()) write(group + ':open', true);
  });
  for (const tab of side.querySelectorAll('[data-side-tab]')) tab.onclick = () => {
    side.querySelectorAll('[data-side-tab]').forEach(t => t.setAttribute('aria-pressed', String(t === tab)));
    side.querySelectorAll('[data-side-panel]').forEach(p => { p.hidden = p.dataset.sidePanel !== tab.dataset.sideTab; });
    sync();
  };
  function resize(width) {
    const px = Math.round(Math.max(200, Math.min(360, width)));
    body.style.setProperty('--side-width', px + 'px');
    grip.setAttribute('aria-valuenow', px);
    write('width', px);
    document.dispatchEvent(new CustomEvent('flowinone:sidebar-changed'));
  }
  grip.onpointerdown = e => {
    if (e.button === 0) grip.setPointerCapture(e.pointerId);
  };
  grip.onpointermove = e => { if (grip.hasPointerCapture(e.pointerId)) resize(e.clientX); };
  grip.ondblclick = () => resize(240);
  grip.onkeydown = e => {
    e.stopPropagation();
    if (['ArrowLeft', 'ArrowRight'].includes(e.key)) {
      e.preventDefault();
      resize(side.offsetWidth + (e.key === 'ArrowLeft' ? -8 : 8));
    }
  };
  let target;
  panel.addEventListener('contextmenu', event => {
    const link = event.target.closest('[data-shortcut]');
    if (!link) return;
    event.preventDefault();
    target = link;
    const key = link.dataset.shortcut;
    const eagle = menu.querySelector('a');
    eagle.hidden = !key.startsWith('eagle_tree:');
    if (!eagle.hidden) eagle.href = 'eagle://folder/' + encodeURIComponent(key.split(':').pop());
    menu.querySelector('[data-folder-action=pin]').textContent = saved('pinned').includes(key) ? '取消釘選' : '釘選資料夾';
    menu.hidden = false;
    menu.style.left = Math.min(event.clientX, innerWidth - menu.offsetWidth - 8) + 'px';
    menu.style.top = Math.min(event.clientY, innerHeight - menu.offsetHeight - 8) + 'px';
    menu.querySelector('button').focus({preventScroll: true});
  });
  menu.onclick = async e => {
    const key = target.dataset.shortcut;
    menu.hidden = true;
    target.focus({preventScroll: true});
    switch (e.target.dataset.folderAction) {
      case 'open': target.click(); break;
      case 'pin': update('pinned', key, saved('pinned').includes(key)); decorateFolders(); break;
      case 'copy':
        try { await navigator.clipboard.writeText(target.title); }
        catch { window.prompt('複製資料夾路徑', target.title); }
        break;
    }
  };
  document.addEventListener('pointerdown', e => { if (!menu.contains(e.target)) menu.hidden = true; }, true);
  panel.addEventListener('click', e => {
    const link = e.target.closest('a[data-shortcut]');
    if (link) update('recent', link.dataset.shortcut);
  });
  window.addEventListener('pagehide', () => {
    if (opened() && !panel.hidden) try { sessionStorage.setItem(scrollKey, panel.scrollTop); } catch {}
  });
  window.addEventListener('keydown', e => {
    if (document.querySelector('dialog[open]') || e.isComposing) return;
    if (e.key === 'Escape' && (!menu.hidden || (opened() && !pinned()))) {
      if (!menu.hidden) { menu.hidden = true; target.focus(); } else switchSide();
    } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'b' &&
        !e.target.closest('input, textarea, [contenteditable]')) switchSide();
    else return;
    e.preventDefault();
    e.stopImmediatePropagation();
  }, true);
  sync();
})();
