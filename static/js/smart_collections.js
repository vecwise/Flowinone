(function () {
  'use strict';
  const select = document.querySelector('[data-collection-folders]');
  const filter = document.querySelector('[data-collection-folder-filter]');
  filter?.addEventListener('input', () => {
    const term = filter.value.trim().toLocaleLowerCase();
    for (const option of select.options) option.hidden = !option.selected && !option.text.toLocaleLowerCase().includes(term);
  });
  document.querySelector('[data-clear-collection-folders]')?.addEventListener('click', () => {
    for (const option of select.options) option.selected = false;
    filter.dispatchEvent(new Event('input'));
    select.focus();
  });
}());
