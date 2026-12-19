(() => {
  'use strict';

  const scopeFields = new Set([
    'mode', 'source', 'scope', 'channel', 'album_reading', 'target', 'presentation',
    'folder', 'archive', 'media', 'type', 'site_domain', 'copy_status', 'added_from', 'added_to', 'attribute_scope',
  ]);
  const fieldNames = {tag: '標籤', country: '國家', person: '人物'};

  function currentTerm(input) {
    const caret = input.selectionStart;
    if (caret !== input.selectionEnd) return null;
    // Include the whole value around the caret, even for an unfinished quoted name.
    for (const match of input.value.matchAll(/(?:[^\s"]|"(?:[^"]|"")*(?:"|$))+/gu)) {
      const start = match.index;
      const end = start + match[0].length;
      if (caret < start || caret > end) continue;
      const qualifier = /^(tag|country|person):/i.exec(match[0]);
      if (!qualifier || caret < start + qualifier[0].length) return null;
      const prefix = input.value.slice(start + qualifier[0].length, caret);
      return {
        field: qualifier[1].toLowerCase(), start, end, value: input.value,
        prefix: prefix.replace(/^"/, '').replace(/"$/, '').replace(/""/g, '"'),
      };
    }
    return null;
  }

  function initialize(input) {
    const list = document.getElementById(input.getAttribute('aria-controls'));
    const panel = list.parentElement;
    const status = panel.querySelector('[role="status"]');
    let term, request, timer, composing = false;
    let active = -1;

    function close() {
      clearTimeout(timer);
      request?.abort();
      term = null;
      active = -1;
      panel.hidden = list.hidden = true;
      list.replaceChildren();
      status.textContent = '';
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    }

    function choose(option) {
      const value = option.textContent;
      const label = /[\s"]/.test(value) ? '"' + value.replaceAll('"', '""') + '"' : value;
      const {field, start, end} = term;
      close();
      input.focus();
      // Insert before the existing separator so more terms can be typed here.
      input.setRangeText(field + ':' + label + ' ', start, end, 'end');
    }

    async function load(pending, signal) {
      const url = new URL(input.dataset.searchSuggestions, document.baseURI);
      for (const [key, value] of new FormData(input.form)) {
        if (scopeFields.has(key) && value) url.searchParams.append(key, value);
      }
      url.searchParams.set('field', pending.field);
      url.searchParams.set('prefix', pending.prefix.slice(0, 300));
      try {
        const response = await fetch(url, {signal});
        if (!response.ok) throw new Error('Could not load search suggestions');
        const {suggestions} = await response.json();
        if (term !== pending) return;
        for (const [index, label] of suggestions.entries()) {
          const option = document.createElement('li');
          option.id = list.id + '-' + index;
          option.setAttribute('role', 'option');
          option.setAttribute('aria-selected', 'false');
          option.textContent = label;
          list.append(option);
        }
        list.hidden = !suggestions.length;
        status.textContent = suggestions.length ? '' : '找不到符合的' + fieldNames[pending.field] + '。';
      } catch (error) {
        if (term === pending && !signal.aborted) status.textContent = '目前無法載入候選。';
      }
    }

    function update() {
      if (composing) return;
      const next = currentTerm(input);
      if (next && term && next.value === term.value && next.start === term.start && next.prefix === term.prefix) return;
      close();
      if (!next) return;
      term = next;
      panel.hidden = false;
      list.setAttribute('aria-label', fieldNames[next.field] + '候選');
      input.setAttribute('aria-expanded', 'true');
      status.textContent = '正在載入' + fieldNames[next.field] + '…';
      request = new AbortController();
      const {signal} = request;
      timer = setTimeout(() => load(next, signal), next.prefix ? 110 : 0);
    }

    input.addEventListener('input', update);
    input.addEventListener('click', update);
    input.addEventListener('blur', close);
    input.addEventListener('compositionstart', () => {
      composing = true;
      close();
    });
    input.addEventListener('compositionend', () => {
      composing = false;
      update();
    });
    input.addEventListener('keyup', (event) => {
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) update();
    });
    input.addEventListener('keydown', (event) => {
      if (composing || event.isComposing) return;
      if (event.key === 'Escape' && term) {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === 'Enter' && active >= 0) {
        event.preventDefault();
        choose(list.children[active]);
      } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        if (!term) update();
        if (!term) return;
        event.preventDefault();
        const count = list.children.length;
        if (!count) return;
        const down = event.key === 'ArrowDown';
        if (active >= 0) list.children[active].setAttribute('aria-selected', 'false');
        active = active < 0 ? (down ? 0 : count - 1) : (active + (down ? 1 : count - 1)) % count;
        const option = list.children[active];
        option.setAttribute('aria-selected', 'true');
        input.setAttribute('aria-activedescendant', option.id);
        option.scrollIntoView({block: 'nearest'});
      }
    });
    list.addEventListener('mousedown', (event) => event.preventDefault());
    list.addEventListener('click', (event) => {
      const option = event.target.closest('[role="option"]');
      if (option && term) choose(option);
    });
    input.form.addEventListener('submit', close);
  }

  document.querySelectorAll('input[data-search-suggestions]').forEach(initialize);
})();
