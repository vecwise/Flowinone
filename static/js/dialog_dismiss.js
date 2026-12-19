(() => {
  'use strict';
  // Require both ends of a gesture on the backdrop. Dragging a selection out
  // of a form must never discard the form.
  let pressed;
  function backdrop(event) {
    const dialog = event.target.closest?.('dialog[open]');
    if (dialog !== event.target) return null;
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX > box.right ||
      event.clientY < box.top || event.clientY > box.bottom ? dialog : null;
  }
  document.addEventListener('pointerdown', event => {
    pressed = event.button === 0 ? backdrop(event) : null;
  }, true);
  document.addEventListener('click', event => {
    const dialog = pressed;
    pressed = null;
    if (!dialog || backdrop(event) !== dialog) return;
    if (dialog.requestClose) dialog.requestClose();
    else if (dialog.dispatchEvent(new Event('cancel', {cancelable: true}))) dialog.close();
  }, true);
  // Only user edits count. Panels can populate fields asynchronously.
  const edited = new WeakSet();
  document.addEventListener('input', event => {
    const field = event.target;
    if (!field.form || field.form.method === 'dialog' || ['search', 'range'].includes(field.type)) return;
    const dialog = field.closest('dialog:not([data-folder-dialog], [data-trash-dialog])');
    if (dialog) edited.add(field.form);
  }, true);
  document.addEventListener('submit', event => edited.delete(event.target), true);
  document.addEventListener('cancel', event => {
    const dialog = event.target;
    if (!dialog.matches?.('dialog[open]')) return;
    const dirty = [...dialog.querySelectorAll('form')].filter(form => edited.has(form));
    if (dirty.length && !window.confirm('要放棄尚未儲存的修改嗎？')) {
      event.preventDefault();
      event.stopImmediatePropagation();
    } else {
      dirty.forEach(form => edited.delete(form));
    }
  }, true);
})();
