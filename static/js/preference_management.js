(() => {
  'use strict';
  let pending = false;
  document.addEventListener('submit', event => {
    const form = event.target;
    if (!form.matches('[data-preference-management-form]')) return;
    if (pending) { event.preventDefault(); return; }
    pending = true;
    form.setAttribute('aria-busy', 'true');
    document.querySelectorAll('[data-preference-management-form] button[type="submit"]').forEach(button => {
      button.disabled = true;
    });
    form.querySelector('[data-preference-save-status]').textContent = '正在更新偏好…';
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload();
  });
})();
