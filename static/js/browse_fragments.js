(() => {
  for (const target of document.querySelectorAll('[data-load-fragment]')) {
    const retry = target.querySelector('[data-fragment-retry]');
    let loading = false;
    let loaded = false;
    async function load() {
      if (loading || loaded) return;
      loading = true;
      if (retry) retry.hidden = true;
      try {
        const response = await fetch(location.href, {
          headers: {'X-Flowinone-Fragment': target.dataset.loadFragment},
        });
        if (!response.ok) throw new Error();
        const template = document.createElement('template');
        template.innerHTML = await response.text();
        const fragment = template.content.querySelector('[data-browse-fragment]');
        if (fragment?.dataset.browseFragment !== target.dataset.loadFragment) throw new Error();
        const scope = target.dataset.navigatorQuery || target.closest('[data-home-scope]')?.dataset.homeScope;
        if (scope && fragment.dataset.fragmentScope !== scope) throw new Error();
        for (const part of fragment.querySelectorAll('[data-fragment-part]')) {
          const destination = target.querySelector(`[data-fragment-part="${part.dataset.fragmentPart}"]`);
          if (!destination) continue;
          const selected = destination.tagName === 'SELECT' ? destination.value : null;
          destination.replaceChildren(...part.childNodes);
          if (selected !== null && [...destination.options].some(option => option.value === selected)) {
            destination.value = selected;
          }
          destination.removeAttribute('aria-busy');
        }
        loaded = true;
        document.dispatchEvent(new CustomEvent('flowinone:fragment-loaded', {detail: target}));
      } catch (_) {
        if (retry) retry.hidden = false;
      } finally {
        loading = false;
      }
    }
    retry?.addEventListener('click', load);
    target.addEventListener('flowinone:load-fragment', load);
    if (target.hasAttribute('data-fragment-on-view')) {
      const observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) {
          observer.disconnect();
          void load();
        }
      }, {rootMargin: '300px 0px'});
      observer.observe(target);
    } else {
      requestAnimationFrame(() => setTimeout(load, 0));
    }
  }
})();
