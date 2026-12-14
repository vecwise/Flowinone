(function () {
  'use strict';
  const submitting = new WeakSet();
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!form.matches('.smart-collection-form, .smart-delete form')) return;
    if (submitting.has(form)) { event.preventDefault(); return; }
    submitting.add(form);
    // Disabled submit buttons are omitted from native form data.
    const button = event.submitter;
    if (button?.name) {
      const action = document.createElement('input');
      action.type = 'hidden'; action.name = button.name; action.value = button.value;
      form.appendChild(action);
    }
    form.setAttribute('aria-busy', 'true');
    for (const submit of form.querySelectorAll('button[type="submit"]')) submit.disabled = true;
    if (button) button.textContent = form.closest('.smart-delete') ? '正在移除…'
      : button.value === 'preview' ? '正在預覽…' : '正在儲存…';
  });
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) window.location.reload();
  });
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
