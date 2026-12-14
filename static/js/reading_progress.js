(() => {
  'use strict';
  const root = document;
  const parse = value => { try { return JSON.parse(value || 'null'); } catch (_) { return null; } };
  const clock = seconds => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
  function writer(config, status, accepted) {
    let pending = null, busy = false, failed = null, retry, running;
    const pump = async () => {
      if (busy || !pending) return;
      busy = true;
      const value = pending; pending = null;
      const itemId = config.item_id;
      try {
        const response = await fetch(config.progress_url || `/api/catalog/items/${encodeURIComponent(config.item_id)}/progress`, {
          method: 'POST', credentials: 'same-origin', keepalive: true,
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({...value, query: config.query, context: config.context}),
        });
        if (!response.ok) throw new Error('save failed');
        const result = await response.json();
        if (config.item_id !== itemId) return;
        config.progress = result.progress; failed = null;
        retry?.remove(); retry = null;
        accepted?.(result.progress);
      } catch (_) {
        failed = value;
        if (status) {
          status.textContent = '進度尚未儲存。請檢查連線或目前模式與來源，再重試。';
          if (!retry) {
            retry = root.createElement('button'); retry.type = 'button'; retry.className = 'action-button';
            retry.textContent = '重試儲存';
            retry.addEventListener('click', () => { void enqueue(failed); });
            status.after(retry);
          }
        }
      } finally { busy = false; if (pending) await pump(); }
    };
    function enqueue(value) {
      pending = {...value, observed_at: Date.now()};
      if (!busy) running = pump();
      return running;
    }
    return enqueue;
  }

  const album = root.querySelector('[data-album-reader]');
  const imageStatus = root.querySelector('[data-image-reading]');
  const imageConfig = parse(imageStatus?.dataset.imageReading);
  if (imageConfig) {
    const image = root.querySelector('.media-reading-stage img');
    const saveImage = writer(imageConfig, imageStatus, progress => {
      imageStatus.textContent = progress.completed ? '已讀完' : `已保存第 ${progress.position}／${progress.duration} 頁`;
    });
    let saved = false;
    const loaded = () => {
      if (!saved && image?.naturalWidth > 0) { saved = true; saveImage({member_id: imageConfig.member_id}); }
    };
    image?.addEventListener('load', loaded);
    if (image?.complete) loaded();
  }
  const config = parse(album?.dataset.albumReader);
  if (album && config?.pages.length) {
    const status = album.querySelector('[data-reading-status]');
    const complete = album.querySelector('[data-reading-complete]');
    let member = config.progress?.member_id || config.pages[0], timer;
    let touched = false;
    let resuming = Boolean(config.resume_page && !history.state?.albumMetadataReturn);
    const save = writer(config, status, progress => {
      status.textContent = progress.completed ? '已讀完' : `已保存第 ${progress.position}／${progress.duration} 頁`;
      complete.textContent = progress.completed ? '標記未讀完' : '標記讀完';
      album.dispatchEvent(new CustomEvent('flowinone:album-progress-saved', {detail: progress.member_id}));
    });
    const current = () => {
      const middle = innerHeight * .55;
      return [...root.querySelectorAll('[data-navigator-item]')].find(card => {
        const r = card.getBoundingClientRect(); return r.top <= middle && r.bottom > middle;
      });
    };
    const flush = () => { clearTimeout(timer); if (touched) save({member_id: member}); };
    root.addEventListener('flowinone:album-image-shown', (event) => {
      if (!config.pages.includes(event.detail)) return;
      member = event.detail; touched = true; flush();
    });
    addEventListener('scroll', () => {
      if (resuming || root.querySelector('[data-album-image-dialog][open]')) return;
      if (root.querySelector('[data-gallery-view]')?.dataset.galleryView !== 'list') return;
      const card = current();
      if (!card || !config.pages.includes(card.dataset.navigatorItem)) return;
      member = card.dataset.navigatorItem; touched = true;
      clearTimeout(timer); timer = setTimeout(flush, 700);
    }, {passive: true});
    root.querySelector('[data-gallery-view]')?.addEventListener('click', event => {
      const card = event.target.closest('[data-navigator-item]');
      if (card && !event.target.closest('[data-album-image]')
          && event.target.closest('a[data-gallery-detail-open],button[data-gallery-detail-open],.gallery-card-media')) {
        member = card.dataset.navigatorItem; touched = true; flush();
      }
    });
    complete.addEventListener('click', () => save({member_id: member, completed: !config.progress?.completed}));
    addEventListener('pagehide', flush);
    root.addEventListener('visibilitychange', () => { if (root.hidden) flush(); });
    if (resuming) {
      const align = () => requestAnimationFrame(() => {
        if (!resuming) return;
        const card = root.getElementById(`item-${config.resume_page}`);
        if (card) { card.scrollIntoView({block: 'start'}); member = config.resume_page; }
      });
      const observer = new ResizeObserver(align);
      const gallery = root.querySelector('[data-gallery-view]');
      if (gallery) observer.observe(gallery);
      const release = () => { resuming = false; observer.disconnect(); };
      ['wheel', 'pointerdown', 'keydown'].forEach(name => addEventListener(name, release, {once: true, passive: true}));
      align();
    }
  }

  const bound = new WeakMap();
  function bindVideo(video, provided) {
      if (video.hasAttribute('data-video-hover')) return;
      if (bound.has(video)) { if (provided) bound.get(video)(provided); return; }
      const stage = video.closest('[data-video-reader]');
      let settings = provided || parse(stage?.dataset.videoReader);
      if (!settings) {
        const card = video.closest('[data-navigator-item]');
        const query = parse(root.querySelector('[data-navigator-query-payload]')?.dataset.navigatorQueryPayload);
        if (!card || !query) return;
        settings = {item_id: card.dataset.navigatorItem, query, context: query,
          progress: parse(card.querySelector('[data-reading-progress]')?.dataset.readingProgress)};
      }
      let status = stage?.closest('article')?.querySelector('[data-reading-status]') || video.closest('[data-navigator-item]')?.querySelector('[data-video-progress-status]');
      if (!status && provided) {
        status = root.createElement('p'); status.className = 'reading-video-status'; status.setAttribute('role', 'status');
        video.after(status);
      }
      const save = writer(settings, status, progress => {
        if (status) status.textContent = progress.completed ? '已看完' : `已保存 ${clock(progress.position)}`;
      });
      let played = false, last = 0, restored = false;
      const restore = () => {
        if (restored || !Number.isFinite(video.duration)) return;
        restored = true;
        const old = settings.progress;
        if (old && !old.completed && old.position > 0 && old.position < video.duration - 1) {
          video.currentTime = old.position;
          if (status) status.textContent = `已回到 ${clock(old.position)}，按播放繼續`;
        }
      };
      const flush = () => {
        if (!played || !Number.isFinite(video.duration) || video.duration <= 0) return;
        last = Date.now();
        return save({position: video.currentTime, duration: video.duration, completed: video.ended});
      };
      const watch = stage?.closest('[data-video-watch]');
      let leaving = false;
      watch?.addEventListener('click', async (event) => {
        const link = event.target.closest('a[data-video-leave]');
        if (!link) return;
        if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        if (leaving) {
          event.preventDefault();
          return;
        }
        const saved = flush();
        if (!saved) return;
        event.preventDefault();
        leaving = true;
        // Save the current clip even when the user switches immediately after a seek.
        let timeout;
        await Promise.race([saved, new Promise(resolve => { timeout = setTimeout(resolve, 750); })]);
        clearTimeout(timeout);
        window.location.assign(link.href);
      });
      if (watch) window.addEventListener('pageshow', () => { leaving = false; });
      const select = selected => {
        Object.assign(settings, selected); settings.progress = selected.progress || null;
        played = false; last = 0; restored = false;
        const itemId = settings.item_id;
        if (provided || selected.progress === undefined) {
          void fetch(`/api/catalog/items/${encodeURIComponent(itemId)}/progress`).then(response => response.ok ? response.json() : null).then(data => {
            if (data && settings.item_id === itemId && !played) {
              settings.progress = data.progress; restored = false; restore();
            }
          }).catch(() => { if (status) status.textContent = '上次進度暫時無法讀取，仍可正常播放。'; });
        }
      };
      bound.set(video, select);
      video.addEventListener('loadedmetadata', restore);
      if (video.readyState >= 1) restore();
      video.addEventListener('play', () => { played = true; });
      video.addEventListener('timeupdate', () => { if (played && Date.now() - last > 5000) flush(); });
      video.addEventListener('pause', flush); video.addEventListener('ended', flush);
      addEventListener('pagehide', flush);
      root.addEventListener('visibilitychange', () => { if (root.hidden) flush(); });
      if (provided) select(provided);
  }
  addEventListener('flowinone:video-reader', event => bindVideo(event.detail.video, event.detail.config));
  root.querySelectorAll('[data-video-reader] video, [data-navigator-item] video').forEach(video => bindVideo(video));
  root.addEventListener('flowinone:items-added', ({detail}) => {
    detail.cards.forEach(card => {
      if (card.hasAttribute('data-navigator-item')) card.querySelectorAll('video').forEach(video => bindVideo(video));
    });
  });
})();
