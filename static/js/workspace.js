(() => {
  'use strict';
  const dialog = document.querySelector('dialog.workspace');
  const title = dialog.querySelector('h2');
  const body = dialog.querySelector('.workspace-body');
  const feedback = dialog.querySelector('[data-workspace-feedback]');
  const back = dialog.querySelector('[data-hub-back]');
  const notice = document.querySelector('.workspace-notice');
  let trigger, controller, timer;

  function notify(message) {
    clearTimeout(timer);
    notice.textContent = message;
    timer = setTimeout(() => { notice.textContent = ''; }, 3200);
  }

  document.addEventListener('flowinone:notice', event => notify(event.detail));
  dialog.querySelector('[data-workspace-close]').onclick = () => {
    if (dialog.requestClose) dialog.requestClose();
    else if (dialog.dispatchEvent(new Event('cancel', {cancelable: true}))) dialog.close();
  };
  dialog.addEventListener('close', () => {
    controller.abort();
    body.replaceChildren();
    back.hidden = true;
    back.onclick = null;
    trigger.focus({preventScroll: true});
  });

  function management(fragment) {
    body.append(document.getElementById('management-hub').content.cloneNode(true));
    const hub = body.querySelector('.hub');
    const tabs = hub.querySelector('[role=tablist]');
    const search = hub.querySelector('input');
    const heading = hub.querySelector('h3');
    const results = hub.querySelector('.hub-results');
    const links = [...fragment.querySelectorAll('.mode-tabs a')];
    const symbols = ['◷', '▤', '↻', '☷'];
    let selected = 0;
    function show() {
      const term = search.value.trim().toLowerCase();
      [...tabs.children].forEach((tab, index) => {
        tab.setAttribute('aria-selected', String(!term && index === selected));
        tab.tabIndex = index === selected ? 0 : -1;
      });
      const matches = links.filter(link => term
        ? (link.textContent + link.dataset.group).toLowerCase().includes(term)
        : link.dataset.group === tabs.children[selected].dataset.group);
      heading.textContent = term ? (matches.length ? '搜尋結果' : '找不到相符的管理功能') : tabs.children[selected].dataset.group;
      results.replaceChildren(...matches);
    }
    fragment.querySelectorAll('.mode-tabs h2').forEach((group, index) => {
      const tab = document.createElement('button');
      tab.setAttribute('role', 'tab');
      tab.dataset.group = group.textContent;
      tab.setAttribute('aria-label', group.textContent);
      tab.textContent = symbols[index] + '　' + group.textContent;
      tabs.append(tab);
      for (let link = group.nextElementSibling; link?.matches('a'); link = link.nextElementSibling) {
        link.dataset.group = group.textContent;
        link.setAttribute('aria-label', link.textContent);
      }
      tab.onclick = () => {
        selected = index;
        search.value = '';
        show();
      };
    });
    tabs.onkeydown = event => {
      if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return;
      event.preventDefault();
      const target = tabs.children[(selected + (event.key === 'ArrowUp' ? -1 : 1) + tabs.childElementCount) % tabs.childElementCount];
      target.click();
      target.focus();
    };
    search.oninput = show;
    show();
    search.focus();
    results.onclick = event => {
      const link = event.target.closest('a');
      if (!link || event.metaKey || event.ctrlKey) return;
      event.preventDefault();
      const frame = document.createElement('iframe');
      frame.title = title.textContent = link.textContent;
      frame.name = 'flow-management';
      frame.src = link.href;
      hub.hidden = true;
      back.hidden = false;
      dialog.dataset.kind = 'task';
      frame.addEventListener('load', () => {
        const entries = frame.contentDocument?.querySelectorAll('.nav-links [data-entry]');
        if (!entries?.length) return;
        const nav = document.querySelector('.nav-links');
        const active = nav.querySelector('[data-entry][aria-current]')?.dataset.entry;
        nav.querySelectorAll('[data-entry]').forEach(anchor => anchor.remove());
        for (const entry of entries) {
          const link = entry.cloneNode(true);
          link.classList.toggle('is-active', link.dataset.entry === active);
          if (link.dataset.entry === active) link.setAttribute('aria-current', 'page');
          else link.removeAttribute('aria-current');
          nav.append(link);
        }
      });
      body.append(frame);
      back.onclick = () => {
        frame.remove();
        dialog.dataset.kind = 'management';
        title.textContent = '設定與管理';
        back.hidden = true;
        hub.hidden = false;
        link.focus();
      };
      back.focus();
    };
  }

  function tags(form) {
    const field = form.elements.personal_tags;
    const input = form.querySelector('#tag-entry');
    const list = form.querySelector('[data-personal-tags]');
    const values = new Set(field.value.split('\n').filter(Boolean));
    const suggestions = form.querySelector('[data-suggest-tags]');
    const choices = new Set([...suggestions.children].map(chip => chip.textContent));
    for (const tag of document.querySelectorAll('[data-explore-row=tags] [data-explore-choice]')) {
      if (choices.size >= 12) break;
      if (choices.has(tag.dataset.exploreChoice)) continue;
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.textContent = tag.dataset.exploreChoice;
      choices.add(chip.textContent);
      suggestions.append(chip);
    }
    form.querySelector('[data-suggestions-label]').hidden = !choices.size;
    function render() {
      list.replaceChildren();
      field.value = [...values].join('\n');
      for (const value of values) {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.textContent = value + ' ×';
        chip.setAttribute('aria-label', '移除 ' + value);
        chip.onclick = () => {
          values.delete(value);
          field.dispatchEvent(new Event('input', {bubbles: true}));
          render();
          input.focus();
        };
        list.append(chip);
      }
      form.querySelectorAll('[data-suggest-tags] button').forEach(chip => {
        chip.disabled = values.has(chip.textContent);
        chip.onclick = () => add(chip.textContent);
      });
    }
    function add(value) {
      if (value.trim()) {
        values.add(value.trim());
        field.dispatchEvent(new Event('input', {bubbles: true}));
      }
      input.value = '';
      render();
      input.focus();
    }
    input.onkeydown = event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      add(input.value);
    };
    form.oninput = event => {
      if (event.target.name?.startsWith('value_')) form.elements['mode_' + event.target.name.slice(6)].value = 'user';
    };
    const country = form.elements.value_country?.closest('fieldset');
    if (country) form.querySelector('details').before(country);
    render();
    input.focus();
    return () => add(input.value);
  }

  function collection(form) {
    const meta = document.createElement('p');
    const labels = [...document.querySelectorAll('.catalog-filter-chip')].map(chip => chip.textContent.replace(/×\s*$/, '').trim());
    const count = document.getElementById('navigator-results-heading').textContent.trim();
    const sources = [...form.querySelectorAll('[name=sources]:checked')].map(input => input.parentElement.textContent.trim());
    const scope = sources.length === form.querySelectorAll('[name=sources]').length ? '全部來源' : sources.join('、');
    meta.textContent = [count, scope, ...labels].join(' · ');
    const help = document.createElement('p');
    help.textContent = '依目前條件自動收錄，新增符合的收藏也會加入。';
    form.before(meta, help);
    const filter = form.querySelector('[data-collection-folder-filter]');
    const options = form.elements.folders.options;
    filter.oninput = () => {
      for (const option of options) option.hidden = !option.selected && !option.text.toLowerCase().includes(filter.value.trim().toLowerCase());
    };
    form.querySelector('[data-clear-collection-folders]').onclick = () => {
      form.elements.folders.selectedIndex = -1;
      filter.oninput();
      form.elements.folders.focus();
    };
    form.querySelector('.collection-advanced').oninput = () => {
      meta.textContent = '已修改規則，請重新預覽符合數量。';
      feedback.textContent = '';
    };
    const advanced = form.querySelector('.collection-advanced');
    if (!labels.length && !form.elements.keywords.value && !form.elements.media.value && !form.querySelector('.smart-extra-filters[open]')) {
      advanced.open = true;
      help.textContent = '目前尚未篩選，請至少填寫一個收錄條件。';
    }
    form.elements.label.focus();
  }

  function preview(images, container) {
    const strip = document.createElement('div');
    strip.className = 'workspace-preview';
    for (const source of images) {
      if (!source?.currentSrc) continue;
      const image = document.createElement('img');
      image.alt = '';
      image.src = source.currentSrc;
      strip.append(image);
    }
    if (strip.childElementCount) container.prepend(strip);
  }

  async function submit(form, button, kind, url) {
    if (form.getAttribute('aria-busy') === 'true') return;
    const data = new FormData(form, button);
    form.setAttribute('aria-busy', 'true');
    const preview = button?.value === 'preview';
    const buttons = form.querySelectorAll('button[type=submit], [data-nav-capture] button[name=action]');
    buttons.forEach(control => { control.disabled = true; });
    const report = message => {
      if (kind === 'navigation') notify(message);
      else feedback.textContent = message;
    };
    report(preview ? '正在預覽…' : '正在儲存…');
    try {
      const response = await fetch(url, {method: 'POST', body: data, headers: {'X-Flowinone-Fragment': kind}});
      const result = await response.json();
      if (!form.isConnected) return;
      if (!response.ok || result.error) {
        report(result.error || '儲存失敗，請確認輸入內容。');
        if (kind === 'collection') form.querySelector('details').open = true;
        return;
      }
      if (preview) return report('符合條件的項目共 ' + result.count + ' 筆');
      if (kind === 'navigation' && result.entry) {
        const anchor = [...document.querySelectorAll('.nav-links [data-entry]')].find(link => link.dataset.entry === result.entry);
        if (anchor) anchor.href = result.url;
      } else if (kind !== 'navigation') dialog.close();
      notify(result.message);
      if (kind === 'tags') document.dispatchEvent(new CustomEvent('flowinone:tags-saved'));
    } catch (_) {
      if (form.isConnected) report('無法確認結果，請檢查連線後再試。');
    } finally {
      buttons.forEach(control => { control.disabled = false; });
      form.removeAttribute('aria-busy');
    }
  }

  async function open(link, kind) {
    trigger = link.closest('details.gallery-card-more')?.querySelector('summary') || link;
    controller = new AbortController();
    const {signal} = controller;
    const url = link.href;
    dialog.dataset.kind = kind;
    title.textContent = {management: '設定與管理', tags: '分類與標籤', collection: '存成智慧集合'}[kind];
    feedback.textContent = '載入中…';
    dialog.showModal();
    try {
      const response = await fetch(url, {signal, headers: {'X-Flowinone-Fragment': kind}});
      if (!response.ok) throw new Error();
      const template = document.createElement('template');
      template.innerHTML = await response.text();
      if (signal.aborted) return;
      feedback.textContent = '';
      if (kind === 'management') return management(template.content);
      body.append(template.content);
      const form = body.querySelector('form');
      let prepare;
      if (kind === 'tags') {
        preview([link.closest('.gallery-card')?.querySelector('.gallery-card-media img')], body.querySelector('.workspace-item'));
        prepare = tags(form);
      } else {
        preview([...document.querySelectorAll('[data-gallery-view] .gallery-card-media img')].slice(0, 4), body);
        collection(form);
      }
      form.onsubmit = event => {
        event.preventDefault();
        event.stopPropagation();
        prepare?.();
        submit(form, event.submitter, kind, kind === 'tags' ? form.action : url);
      };
    } catch (_) {
      if (!signal.aborted) feedback.textContent = '無法載入，請關閉後重試。';
    }
  }

  document.addEventListener('click', event => {
    const link = event.target.closest('[data-edit-tags], [data-save-collection], .app-settings');
    if (!link || event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (link.getAttribute('aria-disabled') === 'true') return;
    open(link, link.matches('[data-edit-tags]') ? 'tags' : link.matches('[data-save-collection]') ? 'collection' : 'management');
  });
  document.addEventListener('submit', event => {
    if (!event.target.matches('[data-nav-capture]')) return;
    event.preventDefault();
    submit(event.target, event.submitter, 'navigation', event.target.getAttribute('action'));
  });
  document.querySelector('[data-reset-display]')?.addEventListener('click', () => {
    const grid = document.querySelector('[data-gallery-view]');
    document.querySelector('[data-gallery-columns-option=auto], .gallery-columns-control:not(:has([data-gallery-columns-option=auto])) [data-gallery-columns-option="4"]')?.click();
    window.FlowinoneNavigatorViews?.controller?.setView(grid.dataset.galleryDefaultView || 'grid');
    for (const input of document.querySelectorAll('[data-gallery-names-option], [data-gallery-shape-option]')) {
      input.value = 'auto';
      input.dispatchEvent(new Event('change', {bubbles: true}));
    }
  });
})();
