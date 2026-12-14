(() => {
  'use strict';
  const pickers = [...document.querySelectorAll('[data-country-filter]')];
  function update(picker) {
    const values = [...picker.querySelectorAll('input[name="attribute"]:checked')].map(input => input.value.slice(8));
    const label = picker.querySelector('[data-country-selected]');
    label.textContent = values.join('、') || '不限';
    label.title = values.join('、');
    picker.querySelector('[data-country-count]').textContent = values.length || '多選';
  }
  pickers.forEach(picker => {
    const details = picker.querySelector('details');
    picker.addEventListener('change', () => update(picker));
    picker.querySelector('[data-country-clear]').addEventListener('click', () => {
      picker.querySelectorAll('input[type="checkbox"]').forEach(input => { input.checked = false; });
      update(picker);
    });
    details.addEventListener('toggle', () => {
      if (!details.open || picker.closest('.catalog-filter-panel')) return;
      const rect = details.querySelector('summary').getBoundingClientRect();
      const below = innerHeight - rect.bottom - 24;
      const above = rect.top - 80;
      const upward = below < 400 && above > below;
      details.classList.toggle('is-above', upward);
      const panel = picker.querySelector('.country-filter-panel');
      panel.style.maxHeight = `${Math.max(160, Math.min(400, upward ? above : below))}px`;
      panel.style.left = rect.left + 300 > innerWidth - 16 ? 'auto' : '0';
      panel.style.right = rect.left + 300 > innerWidth - 16 ? '0' : 'auto';
    });
  });
  document.addEventListener('click', event => {
    pickers.forEach(picker => {
      if (!picker.contains(event.target)) picker.querySelector('details').open = false;
    });
  });
  // Close the inner picker first, preserving Navigator's outer filter panel.
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    const picker = pickers.find(picker => picker.querySelector('details').open);
    if (!picker) return;
    const details = picker.querySelector('details');
    details.open = false;
    details.querySelector('summary').focus();
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
})();
