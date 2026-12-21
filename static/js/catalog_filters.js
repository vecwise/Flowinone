(() => {
  'use strict';
  const menu = document.querySelector('.navigator-advanced, .video-filters');
  if (!menu) return;
  const page = menu.closest('[data-navigator-query]');
  const form = document.getElementById('navigator-query');
  const gallery = page.querySelector('[data-gallery-view]');
  const total = page.querySelector('#navigator-results-heading');
  const body = menu.querySelector('.filter-body');
  const status = menu.querySelector('.filter-feedback');
  const tags = menu.querySelector('#navigator-tags');
  const min = menu.querySelector('#navigator-duration-min');
  const max = menu.querySelector('#navigator-duration-max');
  const retry = menu.querySelector('[data-filter-retry]');
  for (const group of menu.querySelectorAll('.filter-shortcuts')) group.hidden = false;
  let timer, feedbackTimer, pending, failed, requested, sourceChange;
  const capture = page.querySelector('[data-save-collection]');

  function showResults() {
    if (!pending && !failed) status.textContent = total.textContent.trim();
  }
  new MutationObserver(showResults).observe(total, {childList: true, subtree: true});

  // Links (including Back and Clear) can change several controls at once.
  // Keep the live inputs themselves, including the caret and any open picker.
  function syncFields(fragment) {
    for (const field of menu.querySelectorAll('[form="navigator-query"][id]')) {
      const updated = fragment.getElementById(field.id);
      if (!updated) continue;
      if (field.type === 'checkbox') field.checked = updated.checked;
      else field.value = updated.value;
    }
    const selected = new Set([...fragment.querySelectorAll('.country-filter-options input:checked')].map(el => el.value));
    for (const input of menu.querySelectorAll('.country-filter-options input')) input.checked = selected.has(input.value);
    for (const selector of ['[data-country-selected]', '[data-country-count]']) {
      const current = menu.querySelector(selector);
      const updated = fragment.querySelector(selector);
      if (current && updated) {
        current.textContent = updated.textContent;
        current.title = updated.title;
      }
    }
    for (const id of ['navigator-q', 'navigator-media']) {
      const current = document.getElementById(id);
      const updated = fragment.getElementById(id);
      if (current && updated && !(id === 'navigator-q' && current === document.activeElement && sourceChange)) {
        current.value = updated.value;
      }
    }
  }

  function render(fragment, url, fromLink, back) {
    const fresh = fragment.querySelector('[data-browse-fragment="catalog-filters"] [data-navigator-query]');
    const grid = fresh?.querySelector('[data-gallery-view]');
    const count = fresh?.querySelector('#navigator-results-heading');
    if (!grid || !count || !fresh.querySelector('.navigator-advanced, .video-filters')) throw new Error('Missing results');
    const links = fresh.closest('[data-browse-fragment]').dataset;
    for (const command of document.querySelectorAll('[data-quick-command]')) {
      command.href = links[command.dataset.quickCommand];
    }
    const scroll = body.scrollTop;
    url.searchParams.delete('resume_scroll');
    if (!back && url.href !== location.href) history.pushState(history.state, '', url);
    page.dataset.navigatorQuery = fresh.dataset.navigatorQuery;
    page.dataset.navigatorQueryPayload = fresh.dataset.navigatorQueryPayload;
    if (fromLink) syncFields(fragment);
    // Refresh counts without replacing or narrowing the active type picker.
    const types = fresh.querySelector('#navigator-type');
    const type = menu.querySelector('#navigator-type');
    for (const option of types?.options || []) {
      const existing = [...type.options].find(item => item.value === option.value);
      if (existing) existing.textContent = option.textContent;
    }
    const incomingForm = fragment.getElementById('navigator-query');
    if (incomingForm) {
      const hidden = ':scope > input[type=hidden]:not([name=view],[name=shape],[name=names],[name=resume_scroll],[name=ui])';
      form.querySelectorAll(hidden).forEach(input => input.remove());
      form.prepend(...incomingForm.querySelectorAll(hidden));
    }
    total.replaceChildren(...count.childNodes);
    const query = JSON.parse(page.dataset.navigatorQueryPayload);
    const sort = page.querySelector('#navigator-sort');
    const incoming = fresh.querySelector('#navigator-sort');
    if (sort && incoming) {
      sort.replaceChildren(...incoming.childNodes);
      sort.value = query.sort;
      const reverse = page.querySelector('[data-catalog-reverse]');
      reverse.setAttribute('aria-pressed', String(Boolean(query.reverse)));
      reverse.value = query.reverse ? '0' : '1';
    }
    for (const selector of ['.channel-results-title h1', '.catalog-result-title h1',
      '.channel-source-filter > summary', '.catalog-source-picker small',
      '.video-duration-filter > summary', '[data-source-shortcuts-status]']) {
      const current = page.querySelector(selector);
      const updated = fresh.querySelector(selector);
      if (current && updated) current.textContent = updated.textContent;
    }
    for (const selector of ['[data-live-sources] button', '[data-live-countries] button', '[data-source-shortcut]']) {
      const updated = fresh.querySelectorAll(selector);
      page.querySelectorAll(selector).forEach((button, index) => {
        if (updated[index]) button.setAttribute('aria-pressed', updated[index].getAttribute('aria-pressed'));
      });
    }
    for (const box of page.querySelectorAll('[data-global-sources] input[name=source]')) {
      box.checked = query.sources.includes(box.value);
    }
    const hint = page.querySelector('.global-source-hint');
    if (hint) hint.textContent = '可複選 · 套用至目前的瀏覽結果';
    for (const selector of ['.preference-summary', '.album-metrics', '.browse-results > [data-website-metrics]']) {
      page.querySelector(selector)?.remove();
      const updated = fresh.querySelector(selector);
      if (updated) gallery.before(updated);
    }
    page.querySelector('[data-catalog-reshuffle]')?.remove();
    const shuffle = fresh.querySelector('[data-catalog-reshuffle]');
    if (shuffle) sort?.form.after(shuffle);
    const badge = menu.querySelector(':scope > summary span');
    const updatedBadge = fresh.querySelector('.navigator-advanced > summary span');
    if (updatedBadge) {
      if (badge) badge.textContent = updatedBadge.textContent;
      else menu.querySelector('summary').append(updatedBadge);
    } else badge?.remove();

    for (const selector of ['.catalog-quick-nav', '.collection-type-tabs', '.navigator-explore-content',
      '.navigator-explore > summary', '[data-fragment-part="explore"]', '[data-fragment-part="topics"]',
      '[data-fragment-part="topic-cards"]', '[data-fragment-part="source-status"]', '.video-duration-filters', '[data-nav-capture]']) {
      const updated = fresh.querySelectorAll(selector);
      page.querySelectorAll(selector).forEach((current, index) => {
        if (updated[index]) current.replaceChildren(...updated[index].childNodes);
      });
    }
    for (const selector of ['.navigator-query-actions a', '[data-save-collection]', '.current-context-controls a']) {
      const current = page.querySelector(selector);
      const updated = fresh.querySelector(selector);
      if (current && updated) current.href = updated.getAttribute('href');
    }
    const share = page.querySelector('[data-context-share-url]');
    if (share) share.value = fresh.querySelector('[data-context-share-url]').value;
    page.querySelector('.catalog-context')?.remove();
    const context = fresh.querySelector('.catalog-context');
    if (context) {
      if (context.closest('.catalog-filter-panel')) body.append(context);
      else gallery.before(context);
    }
    const pagination = page.querySelector('.gallery-pagination');
    const updatedPagination = fresh.querySelector('.gallery-pagination');
    pagination?.remove();
    if (updatedPagination) page.querySelector('.browse-results').after(updatedPagination);
    page.querySelector('.browse-results > .gallery-empty')?.remove();
    const empty = fresh.querySelector('.browse-results > .gallery-empty');
    if (empty) gallery.after(empty);
    page.querySelector('.navigator-sessions')?.toggleAttribute('hidden', !fresh.querySelector('.navigator-sessions'));
    gallery.dataset.mediaScope = grid.dataset.mediaScope;
    gallery.replaceChildren(...grid.children);
    document.dispatchEvent(new CustomEvent('flowinone:results-replaced'));
    document.dispatchEvent(new CustomEvent('flowinone:fragment-loaded', {detail: page}));
    body.scrollTop = scroll;
    appliedSearch = location.search;
  }

  function cancel() {
    clearTimeout(timer);
    timer = requested = null;
    capture?.removeAttribute('aria-disabled');
    clearTimeout(feedbackTimer);
    pending?.abort();
    pending = failed = null;
    retry.hidden = true;
  }

  async function update(url, fromLink = false, back = false, post = null) {
    cancel();
    const request = pending = new AbortController();
    sourceChange = post;
    requested = url;
    capture?.setAttribute('aria-disabled', 'true');
    // Keep the count steady on fast responses.
    feedbackTimer = setTimeout(() => { status.textContent = '更新中…'; }, 200);
    try {
      // If a search immediately follows a source click, submit both together.
      // The server still resolves folder resets and validates the source list.
      if (post) post.data.set('return_to', url.pathname + url.search);
      const response = await fetch(post ? post.action : url, {
        ...(post ? {method: 'POST', body: post.data} : {}),
        signal: request.signal, headers: {'X-Flowinone-Fragment': 'catalog-filters'},
      });
      if (!response.ok) throw new Error('Filter request failed');
      const html = await response.text();
      if (pending !== request) return;
      clearTimeout(feedbackTimer);
      const template = document.createElement('template');
      template.innerHTML = html;
      render(template.content, response.redirected ? new URL(response.url) : url, fromLink, back);
      pending = requested = sourceChange = null;
      capture?.removeAttribute('aria-disabled');
      showResults();
    } catch (_) {
      if (pending !== request) return;
      clearTimeout(feedbackTimer);
      pending = requested = sourceChange = null;
      capture?.removeAttribute('aria-disabled');
      if (!menu.open) document.dispatchEvent(new CustomEvent('flowinone:notice', {detail: '更新失敗，可在篩選面板重試'}));
      failed = {url, fromLink, back, post};
      status.textContent = '更新失敗，仍顯示上次結果';
      retry.hidden = false;
    }
  }

  function apply() {
    cancel();
    if (!form.checkValidity()) {
      status.textContent = '請輸入有效的秒數';
      return;
    }
    if (min?.valueAsNumber > max?.valueAsNumber) {
      status.textContent = '最短秒數不能大於最長秒數';
      return;
    }
    update(formUrl(), Boolean(sourceChange), false, sourceChange);
  }

  function formUrl() {
    const url = new URL(form.action);
    const params = new URLSearchParams(new FormData(form));
    params.delete('cursor');
    url.search = params;
    url.hash = '';
    return url;
  }
  retry.addEventListener('click', () => update(failed.url, failed.fromLink, failed.back, failed.post));
  // Hash-only navigation within the gallery must not discard appended batches.
  let appliedSearch = location.search;
  window.addEventListener('popstate', () => {
    if (location.search !== appliedSearch || pending) update(new URL(location.href), true, true);
  });
  menu.addEventListener('change', event => {
    if (event.target.form !== form || !event.target.matches('select, input[type=checkbox]')) return;
    cancel();
    capture?.setAttribute('aria-disabled', 'true');
    timer = setTimeout(apply, 100);
  });
  for (const field of [tags, min, max].filter(Boolean)) {
    field.addEventListener('input', event => {
      cancel();
      capture?.setAttribute('aria-disabled', 'true');
      if (!event.isComposing) timer = setTimeout(apply, 400);
    });
    field.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      apply();
    });
  }
  // Use the same fragment for sorting, source selection and toolbar links.
  document.addEventListener('flowinone:sort', event => {
    event.preventDefault();
    // A sort may follow Enter or a checkbox before its response has arrived.
    const url = timer ? formUrl() : requested || event.detail;
    if (url !== event.detail) {
      for (const key of ['sort', 'reverse', 'seed', 'context', 'cursor']) {
        url.searchParams.delete(key);
        if (event.detail.searchParams.has(key)) url.searchParams.set(key, event.detail.searchParams.get(key));
      }
    }
    update(url, Boolean(sourceChange), false, sourceChange);
  });
  document.addEventListener('submit', event => {
    const sources = event.target;
    if (!sources.matches('[data-global-sources], [data-source-shortcuts], .gallery-empty form[action$="/browse-sources/"]')) return;
    event.preventDefault();
    const data = new FormData(sources, event.submitter);
    const picker = sources.closest('.channel-source-filter');
    if (picker) {
      picker.open = false;
      picker.querySelector('summary').focus({preventScroll: true});
    }
    update(timer ? formUrl() : requested || new URL(location.href), true, false, {action: sources.action, data});
  }, true);
  form.addEventListener('submit', event => {
    if (event.defaultPrevented) return;
    event.preventDefault();
    const search = form.querySelector('#navigator-q');
    search.value = search.value.trim();
    const display = page.querySelector('.catalog-result-options');
    if (display) display.open = false;
    if (gallery.dataset.galleryView === 'list' && form.querySelector('[data-reset-list]:disabled')) {
      window.FlowinoneNavigatorViews.controller.setView(gallery.dataset.galleryDefaultView || 'grid');
    }
    apply();
    window.scrollTo(0, 0);
  });
  function activate(link, event) {
    if (!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (link.origin !== location.origin) return;
    if (link.pathname !== location.pathname && !link.pathname.startsWith('/navigator/views/')) return;
    event.preventDefault();
    link.closest('dialog[open]')?.close();
    const url = new URL(link.href);
    if (link.matches('[data-catalog-reshuffle]') && url.searchParams.get('sort') !== 'daily') {
      url.searchParams.delete('seed');
      url.searchParams.set('sort', 'random');
    }
    update(url, true, false, sourceChange);
  }
  document.querySelector('[data-command-palette]')?.addEventListener('click', event => {
    activate(event.target.closest('a[data-command-item]'), event);
  });
  page.addEventListener('click', event => {
    const country = event.target.closest('[data-live-countries] button');
    if (country) {
      const input = [...menu.querySelectorAll('.country-filter-options input')].find(box => box.value === country.value);
      input?.click();
      return;
    }
    const source = event.target.closest('[data-live-sources] button');
    if (source) {
      const sources = menu.querySelector('[data-global-sources]');
      const selected = [...menu.querySelectorAll('[data-live-sources] button[aria-pressed=true]')];
      if (selected.length === 1 && selected[0] === source) {
        status.textContent = '至少保留一個瀏覽來源';
        return;
      }
      source.setAttribute('aria-pressed', String(!selected.includes(source)));
      const data = new FormData(sources);
      data.delete('source');
      for (const button of menu.querySelectorAll('[data-live-sources] button[aria-pressed=true]')) data.append('source', button.value);
      update(timer ? formUrl() : requested || new URL(location.href), true, false, {action: sources.action, data});
      return;
    }
    if (event.target.closest('[data-country-clear]')) {
      apply();
      return;
    }
    const link = event.target.closest('a[href]');
    const group = link?.closest('.catalog-quick-nav, .collection-type-tabs, .catalog-context, .current-context-controls, '
      + '.video-duration-filters, [data-clear-results], [data-quick-explore], .navigator-theme-entry, [data-catalog-reshuffle]');
    if (group || menu.contains(link)) activate(link, event);
  });
  const hint = menu.querySelector('.country-filter-panel > p:last-child');
  if (hint) hint.textContent = '可多選，勾選後立即更新結果。';
  menu.querySelector('.navigator-query-actions button[type=submit]').hidden = true;
  status.hidden = false;
  showResults();
})();
