(() => {
  'use strict';

  const page = document.querySelector('[data-album-detail]');
  const layouts = page.querySelector('.album-layouts');
  if (layouts) {
    const key = 'flowinone.albumLayout';
    const choices = [...layouts.querySelectorAll('button')];
    function select(value) {
      if (!choices.some(button => button.dataset.layoutChoice === value)) return;
      page.dataset.albumLayout = value;
      choices.forEach(button => button.setAttribute('aria-pressed', button.dataset.layoutChoice === value));
    }
    try { select(localStorage.getItem(key)); } catch {}
    choices.forEach(button => button.addEventListener('click', () => {
      select(button.dataset.layoutChoice);
      try { localStorage.setItem(key, page.dataset.albumLayout); } catch {}
    }));
    layouts.hidden = false;
  }

  const original = document.querySelector('template[data-album-original]');
  if (original) {
    const link = original.content.querySelector('a');
    fetch(original.dataset.albumOriginal)
      .then(response => {
        if (!response.ok) throw new Error('Album source unavailable');
        return response.json();
      })
      .then(({url}) => {
        if (!url) {
          original.replaceWith('無原站連結');
          return;
        }
        if (!/^https?:\/\//i.test(url)) throw new Error('Invalid album source');
        link.href = link.title = url;
        const menu = document.querySelector('[data-album-menu]');
        const action = menu?.querySelector('.gallery-card-open');
        if (action) {
          action.href = url;
          action.hidden = menu.querySelector('[data-card-copy]').hidden = false;
        }
        original.replaceWith(link);
      })
      .catch(() => {
        const fallback = new URL(location.href);
        fallback.searchParams.set('related', '1');
        link.textContent = '重新查詢原站';
        link.removeAttribute('target');
        link.href = fallback.href;
        original.replaceWith(link);
      });
  }

  const panel = page.querySelector('header.album-heading');
  if (!panel) return;

  const previous = history.state?.albumMetadataReturn;
  if (previous) {
    window.addEventListener('pageshow', (event) => {
      // A cached document still has its original layout. If another page
      // handler reloads it, leave the position available for that new load.
      if (event.persisted) return;
      requestAnimationFrame(() => {
        const link = [...panel.querySelectorAll('.album-metadata a, .album-person')].find(node => node.href === previous.href);
        if (link) {
          window.scrollBy({top: link.getBoundingClientRect().top - previous.top, behavior: 'instant'});
          link.focus({preventScroll: true});
        }
        const state = {...history.state};
        delete state.albumMetadataReturn;
        history.replaceState(state, '');
      });
    }, {once: true});
  }

  panel.addEventListener('click', (event) => {
    const link = event.target.closest('.album-metadata a, .album-person');
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey ||
        event.ctrlKey || event.shiftKey || event.altKey) return;
    // Keep this position on the history entry for this visit to the album.
    history.replaceState({...history.state, albumMetadataReturn: {
      href: link.href, top: link.getBoundingClientRect().top,
    }}, '');
  });
})();
