/* Match only indexed, visible copies. The downloader need not be running. */
(() => {
  'use strict';
  const mode = document.body.dataset.browseMode;
  const jobs = new WeakMap();
  const copies = new WeakMap();

  function render(badge) {
    const links = copies.get(badge) || [];
    const eagle = links.find(link => link.source === 'eagle');
    const copy = eagle || links[0];
    const states = jobs.get(badge) || {};
    const job = states.eagle || states.local;
    const quick = badge.closest('.gallery-card').querySelector('[data-quick-eagle]');
    if (quick && !quick.dataset.pending) {
      quick.disabled = Boolean(eagle || (states.eagle &&
        ['running', 'queued', 'cancel_requested', 'succeeded', 'unknown'].includes(states.eagle.status)));
      quick.querySelector('span').textContent = eagle ? 'Eagle 已收錄' : quick.disabled ? states.eagle.label : '立即下載至 Eagle';
    }
    badge.removeAttribute('href');
    badge.removeAttribute('role');
    badge.removeAttribute('tabindex');
    delete badge.dataset.jobDest;
    badge.hidden = !copy && !job;
    if (badge.hidden) return;
    if (job && !(eagle && (job.dest === 'local' || job.status === 'unknown'))) {
      const destination = job.dest === 'eagle' ? 'Eagle' : '本機';
      badge.dataset.jobDest = job.dest;
      badge.dataset.state = job.status;
      badge.setAttribute('role', 'button');
      badge.tabIndex = 0;
      const prefix = document.createElement('span');
      prefix.textContent = destination + ' · ';
      badge.replaceChildren(prefix, job.label);
      badge.title = destination + ' · ' + (job.status === 'succeeded' ? '下載完成，等待索引同步' :
        (job.message || job.label) + ' · 點擊查看下載任務');
      return;
    }
    const target = new URL(copy.url, location.origin);
    target.searchParams.set('return_to', location.pathname + location.search + location.hash);
    badge.href = target.pathname + target.search;
    badge.dataset.state = copy.source;
    badge.textContent = eagle ? '✓ Eagle' : '✓ 本機';
    badge.title = (eagle ? 'Eagle 已收錄' : '已下載至本機') + ' · ' + copy.label;
  }
  const pending = new Set();
  let timer;
  let running = false;

  function queue(badge) {
    pending.add(badge);
    clearTimeout(timer);
    timer = setTimeout(flush, 60);
  }

  async function flush() {
    if (running) return;
    running = true;
    try {
      while (pending.size) {
        const badges = Array.from(pending).slice(0, 100);
        badges.forEach(badge => pending.delete(badge));
        const ids = badges.filter(b => b.isConnected).map(b => b.dataset.bookmarkCopy);
        if (!ids.length) continue;
        const response = await fetch('/api/catalog/bookmark-media', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({mode, item_ids: ids}),
        });
        if (!response.ok) continue;
        const {links} = await response.json();
        for (const badge of badges) {
          const matches = links[badge.dataset.bookmarkCopy] || [];
          copies.set(badge, matches);
          const states = jobs.get(badge);
          for (const {source} of matches) {
            if (states?.[source]?.status === 'succeeded') delete states[source];
          }
          render(badge);
        }
      }
    } catch { /* A missing catalog must never block browsing. */ }
    finally { running = false; }
  }

  const visible = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      visible.unobserve(entry.target);
      const badge = entry.target.querySelector('[data-bookmark-copy]');
      document.dispatchEvent(new CustomEvent('flowinone:resume-job', {detail: badge.dataset.bookmarkCopy}));
      if (mode !== 'music') queue(badge);
    }
  }, {rootMargin: '300px'});
  function observe(root) {
    root.querySelectorAll('[data-bookmark-copy]').forEach(badge => visible.observe(badge.closest('.gallery-card')));
  }
  observe(document);
  new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) if (node.nodeType === 1) observe(node);
    }
  }).observe(document.body, {childList: true, subtree: true});

  document.addEventListener('flowinone:job', ({detail}) => {
    const badge = document.getElementById('item-' + detail.id)?.querySelector('[data-bookmark-copy]');
    if (!badge) return;
    const states = jobs.get(badge) || {};
    jobs.set(badge, states);
    if (detail.status === 'cancelled') delete states[detail.dest];
    else states[detail.dest] = detail;
    render(badge);
    if (detail.status !== 'succeeded' || mode === 'music') return;
    for (const delay of [0, 5000, 20000, 60000]) {
      setTimeout(() => {
        if (badge.isConnected && states[detail.dest] === detail) queue(badge);
      }, delay);
    }
  });
  document.addEventListener('keydown', event => {
    if (event.target.matches('[data-bookmark-copy][role=button]') && ['Enter', ' '].includes(event.key)) {
      event.preventDefault();
      event.target.click();
    }
  });
})();
