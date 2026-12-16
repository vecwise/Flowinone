(() => {
  'use strict';
  const root = document.querySelector('[data-home-scope]');
  const mode = document.body.dataset.browseMode;
  const prefix = 'flowinone-home:';
  const read = (key) => { try { return JSON.parse(sessionStorage.getItem(key) || 'null'); } catch (_) { return null; } };
  const write = (key, value) => { try { sessionStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* Native links remain usable. */ } };
  const canonical = (value) => {
    const url = new URL(value, location.origin);
    if (url.origin !== location.origin || !url.pathname.startsWith('/home/')) return '';
    url.searchParams.delete('home_resume');
    url.searchParams.sort();
    return url.pathname + url.search;
  };
  if (root) {
    const scope = root.dataset.homeScope;
    const params = new URLSearchParams(location.search);
    if (scope.startsWith("nsfw:") && !location.pathname.endsWith("/collections/") &&
        !params.get("q")?.trim() && !params.get("kind")) {
      import("./home_layout.js").catch(() => document.getElementById("home-layout")?.remove());
    }
    let selected = null;
    const save = () => {
      const state = { url: location.pathname + location.search, scroll: window.scrollY,
        entry: selected?.dataset.homeEntry || '',
        section: selected?.closest('[data-home-section]')?.dataset.homeSection || '', time: Date.now() };
      write(prefix + scope, state);
      write(prefix + 'latest:' + mode, scope);
    };
    root.addEventListener('click', (event) => {
      const entry = event.target.closest('[data-home-entry]');
      if (entry) { selected = entry; save(); }
    });
    window.addEventListener('pagehide', save);
    root.querySelectorAll('[data-home-action]').forEach((form) => form.addEventListener('submit', (event) => {
      if (form.dataset.submitting) { event.preventDefault(); return; }
      form.dataset.submitting = 'true';
      form.setAttribute('aria-busy', 'true');
      selected = form.closest('.home-collection')?.querySelector('[data-home-entry]');
      save();
    }));
    window.addEventListener('pageshow', () => {
      const state = read(prefix + scope);
      const returning = new URLSearchParams(location.search).get('home_resume') === '1' ||
        performance.getEntriesByType('navigation')[0]?.type === 'back_forward';
      if (!returning || !state || canonical(state.url) !== canonical(location.href) || Date.now() - state.time > 86400000) return;
      requestAnimationFrame(() => {
        window.scrollTo(0, Math.max(0, state.scroll || 0));
        const links = [...root.querySelectorAll('[data-home-entry]')];
        selected = links.find((link) => link.dataset.homeEntry === state.entry &&
          (link.closest('[data-home-section]')?.dataset.homeSection || '') === state.section);
        selected?.focus({ preventScroll: true });
      });
    });
    root.querySelectorAll('[data-home-thumbnail]').forEach((image) => {
      const fallback = () => {
        image.hidden = true;
        const cover = image.closest('.home-cover');
        const remaining = [...cover.querySelectorAll('img')].filter((item) => !item.hidden);
        if (remaining.length < 2) cover.classList.remove('has-collage');
        if (!remaining.length) cover.querySelector('.home-cover-fallback').hidden = false;
      };
      image.addEventListener('error', fallback);
      if (image.complete && image.naturalWidth === 0) fallback();
    });
    document.querySelector('.home-search')?.addEventListener('submit', (event) => {
      event.currentTarget.setAttribute('aria-busy', 'true');
      event.currentTarget.querySelector('button').textContent = '搜尋中…';
    });
  } else {
    const scope = read(prefix + 'latest:' + mode);
    const state = scope ? read(prefix + scope) : null;
    const navigator = document.querySelector('[data-navigator-query-payload]');
    let query;
    try { query = JSON.parse(navigator?.dataset.navigatorQueryPayload || 'null'); } catch (_) { return; }
    if (!state || !query || scope !== mode + ':' + query.sources.join(',') || !canonical(state.url)) return;
    const url = new URL(state.url, location.origin);
    url.searchParams.set('home_resume', '1');
    document.querySelectorAll('[data-collection-home-return]').forEach((link) => { link.href = url.pathname + url.search; });
  }
})();
