(() => {
  'use strict';

  const gallery = document.querySelector('.video-browse [data-gallery-view]');
  if (gallery) {
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let cover, preview, delay, finish;

    function stop() {
      clearTimeout(delay);
      clearTimeout(finish);
      cover = null;
      if (preview) {
        preview.pause();
        preview.removeAttribute('src');
        preview.load();
        preview.remove();
        preview = null;
      }
    }

    function start(target) {
      if (cover === target || reducedMotion.matches || gallery.dataset.galleryView === 'list') return;
      stop();
      cover = target;
      delay = setTimeout(() => {
        if (!target.isConnected || document.hidden) { stop(); return; }
        const video = document.createElement('video');
        video.dataset.videoHover = '';
        video.muted = true;
        video.playsInline = true;
        video.hidden = true;
        video.tabIndex = -1;
        video.setAttribute('aria-hidden', 'true');
        preview = video;
        target.append(video);
        video.addEventListener('error', () => { if (preview === video) stop(); });
        video.addEventListener('loadedmetadata', () => {
          if (preview !== video) return;
          if (Number.isFinite(video.duration) && video.duration > 0) {
            const badge = target.querySelector('[data-video-duration]');
            if (badge?.hidden) {
              const seconds = Math.max(1, Math.floor(video.duration));
              const hours = Math.floor(seconds / 3600);
              const minutes = Math.floor(seconds / 60) % 60;
              const tail = String(seconds % 60).padStart(2, '0');
              badge.textContent = hours ? `${hours}:${String(minutes).padStart(2, '0')}:${tail}` : `${minutes}:${tail}`;
              badge.hidden = false;
            }
            video.currentTime = Math.min(video.duration / 3, Math.max(0, video.duration - 4));
          }
          video.play().then(() => {
            if (preview !== video) return;
            video.hidden = false;
            clearTimeout(finish);
            finish = setTimeout(stop, 4000);
          }).catch(() => { if (preview === video) stop(); });
        }, {once: true});
        finish = setTimeout(stop, 6000);
        video.src = target.dataset.videoPreviewSrc;
      }, 350);
    }

    gallery.addEventListener('pointerover', (event) => {
      const target = event.target.closest('[data-video-preview-src]');
      if (event.pointerType === 'mouse' && target && !target.contains(event.relatedTarget)) start(target);
    });
    gallery.addEventListener('pointerout', (event) => {
      if (cover?.contains(event.target) && !cover.contains(event.relatedTarget)) stop();
    });
    gallery.addEventListener('focusin', (event) => {
      if (event.target.matches('[data-video-preview-src]:focus-visible')) start(event.target);
    });
    gallery.addEventListener('focusout', (event) => {
      if (event.target === cover) stop();
    });
    gallery.addEventListener('keydown', (event) => { if (event.key === 'Escape') stop(); });
    gallery.addEventListener('click', stop);
    window.addEventListener('blur', stop);
    window.addEventListener('pagehide', stop);
    document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
    reducedMotion.addEventListener('change', stop);
    new MutationObserver(stop).observe(gallery, {attributes: true, attributeFilter: ['data-gallery-view']});
  }

  const watch = document.querySelector('[data-video-watch]');
  if (!watch) return;

  const related = watch.querySelector('[data-video-recommendations]');
  const more = related?.querySelector('[data-video-related-more]');
  if (more) {
    const grid = related.querySelector('#video-related-cards');
    const status = related.querySelector('[data-video-related-status]');
    const cardSelector = '[data-related-item]';
    const label = more.textContent;
    let loading = false;

    more.addEventListener('click', async event => {
      if (loading) { event.preventDefault(); return; }
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      loading = true;
      more.setAttribute('aria-disabled', 'true');
      more.textContent = '載入中…';
      grid.setAttribute('aria-busy', 'true');
      status.textContent = '';
      try {
        const response = await fetch(more.href, {headers: {'X-Flowinone-Fragment': 'video-related'}});
        if (!response.ok) throw new Error();
        const template = document.createElement('template');
        template.innerHTML = await response.text();
        const batch = template.content.querySelector('[data-browse-fragment="video-related"]');
        if (!batch || batch.dataset.fragmentScope !== grid.dataset.fragmentScope) throw new Error();
        const existing = [...grid.querySelectorAll(cardSelector)];
        const seen = new Set(existing.map(card => card.dataset.relatedItem));
        const cards = [...batch.querySelectorAll(cardSelector)].filter(card => !seen.has(card.dataset.relatedItem));
        const next = template.content.querySelector('[data-video-related-more]');
        const focused = document.activeElement === more;
        grid.append(...cards);
        if (next) more.setAttribute('href', next.getAttribute('href'));
        else more.parentElement.remove();
        if (focused) (cards[0] || (next ? null : existing.at(-1)))?.focus();
        document.dispatchEvent(new CustomEvent('flowinone:fragment-loaded', {detail: related}));
      } catch (_) {
        status.textContent = '載入失敗，請再試一次。';
      } finally {
        grid.removeAttribute('aria-busy');
        more.removeAttribute('aria-disabled');
        more.textContent = label;
        loading = false;
      }
    });
  }

  const playlist = watch.querySelector('[data-video-playlist-cards]');
  const expand = watch.querySelector('[data-playlist-offset]');
  if (playlist && expand) {
    const status = watch.querySelector('.video-watch-playlist-status');
    expand.addEventListener('click', async () => {
      if (expand.disabled) return;
      expand.disabled = true;
      expand.textContent = '載入中…';
      status.textContent = '';
      try {
        const url = new URL(location.href);
        url.searchParams.set('playlist_offset', expand.dataset.playlistOffset);
        const response = await fetch(url, {headers: {'X-Flowinone-Fragment': 'video-playlist'}});
        if (!response.ok) throw new Error();
        const fragment = document.createElement('template');
        fragment.innerHTML = await response.text();
        const batch = fragment.content.querySelector('[data-video-playlist-cards]');
        const first = batch?.querySelector('a');
        if (!first) throw new Error();
        const next = fragment.content.querySelector('[data-playlist-offset]');
        playlist.append(...batch.children);
        if (next) expand.dataset.playlistOffset = next.dataset.playlistOffset;
        else expand.remove();
        first.focus({preventScroll: true});
        first.scrollIntoView({block: 'nearest'});
      } catch {
        status.textContent = '載入失敗，請再試一次。';
      } finally {
        expand.disabled = false;
        expand.textContent = 'Show more';
      }
    });
  }

  const back = watch.querySelector('.video-watch-back');
  // Document handlers get first chance to close a menu or timeline preview.
  window.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || event.defaultPrevented || event.repeat || event.isComposing
        || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey
        || document.querySelector('dialog[open]')) return;
    if (document.fullscreenElement) {
      event.preventDefault();
      void document.exitFullscreen().catch(() => {});
      return;
    }
    if (event.target.isContentEditable
        || event.target.closest?.('input:not([type="range"]), textarea, select, [role="textbox"]')) return;
    event.preventDefault();
    back.click();
  });

  let recorded = false;
  function recordOpen() {
    if (recorded || !watch.dataset.videoWatch) return;
    recorded = true;
    void fetch(`/api/catalog/items/${encodeURIComponent(watch.dataset.videoWatch)}/events`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({event_type: 'open'}),
      keepalive: true,
    }).catch(() => {});
  }

  watch.querySelectorAll('[data-original-video]').forEach((link) => link.addEventListener('click', recordOpen));
  const embed = watch.querySelector('[data-video-embed]');
  embed?.addEventListener('click', () => {
    recordOpen();
    const frame = document.createElement('iframe');
    frame.title = embed.dataset.title;
    frame.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen';
    frame.referrerPolicy = 'strict-origin-when-cross-origin';
    frame.allowFullscreen = true;
    frame.tabIndex = 0;
    frame.src = embed.dataset.videoEmbed + '?autoplay=1';
    const stage = embed.parentElement;
    stage.replaceChildren(frame);
    frame.focus();
  });
  if (embed) embed.disabled = false;

  const watchVideo = watch.querySelector('.video-watch-stage > video');
  watchVideo?.addEventListener('play', recordOpen, {once: true});
  watchVideo?.addEventListener('error', () => {
    const status = document.querySelector('.video-watch-page [data-reading-status]');
    if (status) status.textContent = '影片無法播放。請確認來源檔案仍可使用，或重新整理重試。';
  });
})();
