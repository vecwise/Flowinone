(() => {
  const initialized = new WeakSet();
  function bind() {
    const explore = document.querySelector('[data-quick-explore]');
    if (!explore || initialized.has(explore)) return;
    initialized.add(explore);

    const placeholder = 'quick-explore-choice-placeholder';
    const batchSize = 24;
    const focusKey = 'flowinone-quick-explore-focus';
    const formatCount = new Intl.NumberFormat(document.documentElement.lang || undefined);
    const destinationKey = (url) => {
      const params = new URLSearchParams(url.search);
      for (const key of ['ui', 'view', 'shape', 'names', 'resume_scroll']) params.delete(key);
      params.sort();
      return url.pathname + '?' + params.toString();
    };

    for (const more of explore.querySelectorAll('[data-explore-more]')) {
      const field = more.closest('[data-explore-row]').dataset.exploreRow;
      const entries = JSON.parse(more.querySelector('script[type="application/json"]').textContent);
      const input = more.querySelector('input');
      const extra = more.querySelector('[data-explore-extra]');
      const noMatches = more.querySelector('[data-explore-no-matches]');
      const next = more.querySelector('[data-explore-next]');
      let limit = batchSize;

      function render() {
        const term = input.value.trim().toLocaleLowerCase();
        const matches = entries.filter(([label]) => label.toLocaleLowerCase().includes(term));
        const current = new URL(location.href);
        const links = matches.slice(0, limit).map(([label, count]) => {
          const url = new URL(more.dataset.choiceUrl, current);
          if (field === 'tags' || field === 'site_domain') {
            url.searchParams.set(field, label);
          } else {
            const attributes = url.searchParams.getAll('attribute');
            url.searchParams.delete('attribute');
            for (const value of attributes) {
              url.searchParams.append('attribute', value === field + '=' + placeholder ? field + '=' + label : value);
            }
          }
          for (const key of ['ui', 'shape', 'names']) {
            url.searchParams.delete(key);
            if (current.searchParams.has(key)) url.searchParams.set(key, current.searchParams.get(key));
          }
          const link = document.createElement('a');
          link.className = 'catalog-quick-explore-choice';
          link.href = url.href;
          link.title = label;
          link.dataset.exploreChoice = label;
          const name = document.createElement('span');
          const number = document.createElement('small');
          name.textContent = label;
          number.textContent = formatCount.format(count);
          link.append(name, number);
          return link;
        });
        extra.replaceChildren(...links);
        noMatches.hidden = matches.length > 0;
        next.hidden = matches.length <= limit;
      }

      more.hidden = false;
      more.addEventListener('toggle', () => {
        if (!more.open) return;
        render();
        input.focus();
      });
      input.addEventListener('input', () => {
        limit = batchSize;
        render();
      });
      next.addEventListener('click', () => {
        const firstNewLink = limit;
        limit += batchSize;
        render();
        extra.children[firstNewLink]?.focus();
      });
    }

    explore.addEventListener('click', (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const link = event.target.closest('a[data-explore-choice], a[data-explore-clear]');
      if (!link) return;
      try {
        sessionStorage.setItem(focusKey, JSON.stringify({
          destination: destinationKey(new URL(link.href)),
          field: link.closest('[data-explore-row]')?.dataset.exploreRow,
          choice: link.dataset.exploreChoice,
        }));
      } catch (_) {}
    });

    try {
      const saved = JSON.parse(sessionStorage.getItem(focusKey));
      sessionStorage.removeItem(focusKey);
      if (saved?.destination === destinationKey(new URL(location.href))) {
        const row = Array.from(explore.querySelectorAll('[data-explore-row]'))
          .find(element => element.dataset.exploreRow === saved.field);
        const links = Array.from(row?.querySelectorAll('a[data-explore-choice]') || []);
        const target = links.find(link => link.dataset.exploreChoice === saved.choice)
          || links[0] || explore.querySelector('h3');
        for (let menu = explore.closest('details'); menu; menu = menu.parentElement.closest('details')) {
          menu.open = true;
        }
        target.focus({preventScroll: true});
      }
    } catch (_) {}
  }
  document.addEventListener('flowinone:fragment-loaded', bind);
  bind();
})();
