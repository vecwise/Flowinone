(() => {
  'use strict';
  const menu = document.querySelector('.navigator-advanced');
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
  let timer, feedbackTimer, pending, failed;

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
    for (const id of ['navigator-q', 'navigator-media', 'navigator-sort']) {
      const current = document.getElementById(id);
      const updated = fragment.getElementById(id);
      if (current && updated) current.value = updated.value;
    }
  }

  function render(fragment, url, fromLink, back) {
    const fresh = fragment.querySelector('[data-browse-fragment="catalog-filters"] [data-navigator-query]');
    const grid = fresh?.querySelector('[data-gallery-view]');
    const count = fresh?.querySelector('#navigator-results-heading');
    if (!grid || !count || !fresh.querySelector('.navigator-advanced')) throw new Error('Missing results');
    const scroll = body.scrollTop;
    url.searchParams.delete('resume_scroll');
    if (!back && url.href !== location.href) history.pushState(history.state, '', url);
    page.dataset.navigatorQuery = fresh.dataset.navigatorQuery;
    page.dataset.navigatorQueryPayload = fresh.dataset.navigatorQueryPayload;
    if (fromLink) syncFields(fragment);
    // Refresh counts without replacing or narrowing the active type picker.
    const types = fresh.querySelector('#navigator-type');
    const type = menu.querySelector('#navigator-type');
    for (const option of types.options) {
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
    const badge = menu.querySelector(':scope > summary span');
    const updatedBadge = fresh.querySelector('.navigator-advanced > summary span');
    if (updatedBadge) {
      if (badge) badge.textContent = updatedBadge.textContent;
      else menu.querySelector('summary').append(updatedBadge);
    } else badge?.remove();

    for (const selector of ['.catalog-quick-nav', '.collection-type-tabs', '.navigator-explore-content',
      '.navigator-explore > summary', '[data-fragment-part="explore"]', '[data-fragment-part="topics"]',
      '[data-fragment-part="topic-cards"]', '[data-website-metrics]']) {
      const updated = fresh.querySelectorAll(selector);
      page.querySelectorAll(selector).forEach((current, index) => {
        if (updated[index]) current.replaceChildren(...updated[index].childNodes);
      });
    }
    for (const selector of ['.navigator-query-actions a', '.catalog-menu-actions a', '.current-context-controls a']) {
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
    clearTimeout(feedbackTimer);
    pending?.abort();
    pending = failed = null;
    retry.hidden = true;
  }

  async function update(url, fromLink = false, back = false) {
    cancel();
    const request = pending = new AbortController();
    // Keep the count steady on fast responses.
    feedbackTimer = setTimeout(() => { status.textContent = '更新中…'; }, 200);
    try {
      const response = await fetch(url, {
        signal: request.signal, headers: {'X-Flowinone-Fragment': 'catalog-filters'},
      });
      if (!response.ok) throw new Error('Filter request failed');
      const html = await response.text();
      if (pending !== request) return;
      clearTimeout(feedbackTimer);
      const template = document.createElement('template');
      template.innerHTML = html;
      render(template.content, url, fromLink, back);
      pending = null;
      showResults();
    } catch (_) {
      if (pending !== request) return;
      clearTimeout(feedbackTimer);
      pending = null;
      failed = {url, fromLink, back};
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
    if (min.valueAsNumber > max.valueAsNumber) {
      status.textContent = '最短秒數不能大於最長秒數';
      return;
    }
    const url = new URL(form.action);
    const params = new URLSearchParams(new FormData(form));
    params.delete('cursor');
    url.search = params;
    url.hash = '';
    update(url);
  }
  retry.addEventListener('click', () => update(failed.url, failed.fromLink, failed.back));
  // Hash-only navigation within the gallery must not discard appended batches.
  let appliedSearch = location.search;
  window.addEventListener('popstate', () => {
    if (location.search !== appliedSearch || pending) update(new URL(location.href), true, true);
  });
  menu.addEventListener('change', event => {
    if (event.target.form !== form || !event.target.matches('select, input[type=checkbox]')) return;
    cancel();
    timer = setTimeout(apply, 100);
  });
  for (const field of [tags, min, max]) {
    field.addEventListener('input', event => {
      cancel();
      if (!event.isComposing) timer = setTimeout(apply, 400);
    });
    field.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      apply();
    });
  }
  menu.addEventListener('click', event => {
    if (event.target.closest('[data-country-clear]')) {
      apply();
      return;
    }
    const link = event.target.closest('a[href]');
    if (!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (link.origin !== location.origin || link.pathname !== location.pathname) return;
    event.preventDefault();
    update(new URL(link.href), true);
  });
  const hint = menu.querySelector('.country-filter-panel > p:last-child');
  if (hint) hint.textContent = '可多選，勾選後立即更新結果。';
  menu.querySelector('.navigator-query-actions button[type=submit]').hidden = true;
  status.hidden = false;
  showResults();
})();
