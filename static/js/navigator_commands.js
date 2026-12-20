(function initializeNavigatorCommands(global) {
  'use strict';

  function createNavigatorCommands(root = global.document) {
    const palette = root.querySelector('[data-command-palette]');
    const saveDialog = root.querySelector('[data-save-search-dialog]');
    const search = root.getElementById('navigator-q');
    const status = root.getElementById('navigator-action-status');
    const queryNode = root.querySelector('[data-navigator-query]');
    if (!palette || !saveDialog || !search || !queryNode) return null;

    const paletteInput = palette.querySelector('[data-command-palette-input]');
    const commandItems = [...palette.querySelectorAll('[data-command-item]')];
    const empty = palette.querySelector('[data-command-palette-empty]');
    const saveForm = saveDialog.querySelector('[data-save-search-form]');
    const label = saveDialog.querySelector('[name="label"]');
    const feedback = saveDialog.querySelector('[data-save-search-feedback]');
    let previousFocus = null;

    const show = (dialog, focusTarget) => {
      previousFocus = root.activeElement;
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
      global.requestAnimationFrame(() => focusTarget?.focus());
    };
    const close = (dialog) => {
      if (typeof dialog.close === 'function') dialog.close();
      else dialog.removeAttribute('open');
      previousFocus?.focus?.();
    };
    const filterCommands = () => {
      const needle = paletteInput.value.trim().toLocaleLowerCase();
      let visible = 0;
      commandItems.forEach((item) => {
        const matches = !needle || item.textContent.toLocaleLowerCase().includes(needle);
        item.hidden = !matches;
        visible += Number(matches);
      });
      empty.hidden = visible > 0;
    };
    const openPalette = () => {
      paletteInput.value = '';
      filterCommands();
      show(palette, paletteInput);
    };
    const openSaveDialog = () => {
      if (palette.open) close(palette);
      feedback.hidden = true;
      feedback.textContent = '';
      label.value = search.value ? `搜尋：${search.value}` : '';
      show(saveDialog, label);
    };

    root.querySelectorAll('[data-command-palette-open]').forEach((trigger) => {
      trigger.addEventListener('click', openPalette);
    });
    root.querySelectorAll('[data-save-search-open]').forEach((trigger) => {
      trigger.addEventListener('click', openSaveDialog);
    });
    root.querySelectorAll('[data-save-search-cancel]').forEach((trigger) => {
      trigger.addEventListener('click', () => close(saveDialog));
    });
    global.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && (palette.open || saveDialog.open)) {
        event.preventDefault();
        close(palette.open ? palette : saveDialog);
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === 'k') {
        event.preventDefault();
        openPalette();
      }
    });
    paletteInput.addEventListener('input', filterCommands);
    palette.querySelector('[data-command-action="focus-search"]')?.addEventListener('click', () => {
      close(palette);
      search.focus();
      search.select();
    });
    saveForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const name = label.value.trim();
      if (!name) {
        feedback.textContent = '請為這組條件命名。';
        feedback.hidden = false;
        label.focus();
        return;
      }
      const submit = saveForm.querySelector('[type="submit"]');
      submit.disabled = true;
      feedback.hidden = true;
      try {
        const response = await global.fetch('/api/catalog/saved-searches', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({label: name, query: JSON.parse(queryNode.dataset.navigatorQueryPayload || '{}')}),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || '無法儲存條件');
        status.textContent = `已儲存常用條件：${result.label}`;
        const current = new URL(global.location.href);
        const destination = new URL(`/navigator/views/${result.id}/`, current);
        for (const key of ['ui', 'shape', 'names']) {
          if (current.searchParams.has(key)) destination.searchParams.set(key, current.searchParams.get(key));
        }
        const group = root.querySelector('[data-saved-group]');
        const template = root.querySelector('[data-saved-template]');
        if (group && template) {
          const row = template.content.firstElementChild.cloneNode(true);
          row.dataset.savedSearchId = result.id;
          const link = row.querySelector('a');
          link.href = destination.href;
          link.textContent = result.label;
          row.querySelector('summary').setAttribute('aria-label', '管理常用條件：' + result.label);
          const remove = row.querySelector('button');
          remove.dataset.deleteSavedSearch = result.id;
          remove.setAttribute('aria-label', '移除常用條件：' + result.label);
          bindDelete(remove);
          group.hidden = false;
          group.append(row);
          const item = link.cloneNode(true);
          item.className = 'navigator-command-item';
          item.dataset.commandItem = '';
          palette.querySelector('[data-command-palette-list]').append(item);
          commandItems.push(item);
        }
        const share = root.querySelector('[data-context-share-url]');
        if (share) share.value = destination.href;
        close(saveDialog);
        root.dispatchEvent(new CustomEvent('flowinone:notice', {detail: status.textContent}));
      } catch (error) {
        feedback.textContent = error.message;
        feedback.hidden = false;
      } finally {
        submit.disabled = false;
      }
    });
    function bindDelete(button) {
      button.addEventListener('click', async () => {
        const row = button.closest('[data-saved-search-id]');
        const name = row?.querySelector('a')?.textContent || '這組條件';
        if (!global.confirm(`要移除「${name}」嗎？`)) return;
        button.disabled = true;
        try {
          const response = await global.fetch(`/api/catalog/saved-searches/${button.dataset.deleteSavedSearch}`, {method: 'DELETE'});
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || '無法移除常用條件');
          const href = row.querySelector('a').href;
          const share = root.querySelector('[data-context-share-url]');
          if (share?.value === href) share.value = global.location.href;
          const index = commandItems.findIndex(item => item.href === href);
          if (index >= 0) commandItems.splice(index, 1)[0].remove();
          row.remove();
          status.textContent = `已移除常用條件：${name}`;
        } catch (error) {
          status.textContent = error.message;
          button.disabled = false;
        }
      });
    }
    root.querySelectorAll('[data-delete-saved-search]').forEach(bindDelete);

    return {openPalette, openSaveDialog, filterCommands};
  }

  global.FlowinoneNavigatorCommands = {createNavigatorCommands};
  if (global.document) {
    global.FlowinoneNavigatorCommands.controller = createNavigatorCommands();
  }
}(window));
