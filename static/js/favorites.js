(() => {
  'use strict';

  const status = document.getElementById('navigator-action-status');
  document.addEventListener('click', async (event) => {
    const button = event.target.closest('button[data-favorite-url]');
    if (!button || button.hasAttribute('aria-busy')) return;

    const { favoriteUrl, favoriteTitle } = button.dataset;
    const eventType = button.getAttribute('aria-pressed') === 'true' ? 'unfavorite' : 'favorite';
    const error = button.nextElementSibling?.matches('[data-favorite-error]') ? button.nextElementSibling : null;
    if (error) error.hidden = true;
    status.textContent = '';
    button.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(favoriteUrl, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        keepalive: true,
        body: JSON.stringify({event_type: eventType}),
      });
      if (!response.ok) throw new Error('Favorite update failed');

      const { favorite } = await response.json();
      if (typeof favorite !== 'boolean') throw new Error('Invalid favorite state');
      const label = favorite ? '移出最愛' : '加入最愛';
      button.setAttribute('aria-pressed', String(favorite));
      button.setAttribute('aria-label', `${favorite ? '移出我的最愛' : '加入我的最愛'}：${favoriteTitle}`);
      button.querySelector('[data-favorite-label]').textContent = label;
      const menuLabel = button.closest('header.album-heading') ?
        document.querySelector('[data-album-menu] [data-card-favorite] span') :
        button.closest('.gallery-card, [data-reader-menu]')?.querySelector('[data-card-favorite] span');
      if (menuLabel) menuLabel.textContent = label;
      button.title = label;
      status.textContent = favorite ? `已加入我的最愛：${favoriteTitle}` : `已從我的最愛移除：${favoriteTitle}`;
    } catch {
      status.textContent = '無法更新最愛，請再試一次。';
      if (error) error.hidden = false;
    } finally {
      button.removeAttribute('aria-busy');
    }
  });
})();
