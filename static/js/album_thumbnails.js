(() => {
  'use strict';

  if (!window.PerformanceObserver?.supportedEntryTypes?.includes('resource')) return;

  const pendingMetric = 'album-thumbnail-pending';
  const initialDelay = 1500;
  const pending = new Map();
  const pinned = new Map();
  let delay = initialDelay;
  let timer;
  let polling = false;

  function schedule() {
    if (timer || polling || document.hidden || !pending.size) return;
    timer = window.setTimeout(poll, delay);
  }

  function holdSize(element, property, value) {
    if (element.style.getPropertyValue(property)) return;
    element.style.setProperty(property, value);
    pinned.set(element, property);
  }

  async function checkCover(src, images) {
    for (const image of images) {
      if (!image.isConnected || image.currentSrc !== src) images.delete(image);
    }
    if (!images.size) {
      pending.delete(src);
      return;
    }
    if ([...images].some((image) => !image.complete)) return;

    try {
      const response = await fetch(src, {method: 'HEAD', cache: 'no-store', signal: AbortSignal.timeout(10000)});
      if (response.status >= 500 || response.headers.get('Server-Timing')?.includes(pendingMetric)) return;
      pending.delete(src);
      const type = response.headers.get('Content-Type');
      if (!response.ok || !type?.startsWith('image/') || type.startsWith('image/svg+xml')) return;

      const ready = new URL(src);
      ready.searchParams.set('thumbnail_version', response.headers.get('ETag') || String(Date.now()));
      for (const image of images) {
        if (!image.isConnected || image.currentSrc !== src || !image.naturalWidth) continue;
        // Keep the occupied space in auto-fit and masonry layouts, even if the cover is vertical.
        const {width, height} = image.getBoundingClientRect();
        if (width && height) {
          holdSize(image, 'aspect-ratio', `${width} / ${height}`);
          const button = image.closest('button.gallery-card-media');
          if (button) {
            // An auto-width button can grow when a placeholder's intrinsic width changes.
            const buttonWidth = button.getBoundingClientRect().width;
            const cardWidth = button.parentElement.getBoundingClientRect().width;
            if (buttonWidth < cardWidth) holdSize(button, 'width', `${100 * buttonWidth / cardWidth}%`);
          }
        }
        image.src = ready.href;
      }
    } catch (_) {
      // Leave the placeholder in place and retry network failures at the next interval.
    }
  }

  async function poll() {
    timer = null;
    if (document.hidden) return;
    polling = true;
    try {
      const entries = [...pending];
      for (let offset = 0; offset < entries.length && !document.hidden; offset += 6) {
        await Promise.all(entries.slice(offset, offset + 6).map(([src, images]) => checkCover(src, images)));
      }
    } finally {
      polling = false;
      delay = pending.size ? Math.min(delay * 2, 15000) : initialDelay;
      schedule();
    }
  }

  new PerformanceObserver((list) => {
    // The initial lazy image request marks its own placeholder. Real covers need no status request.
    const marked = new Set(list.getEntries().filter((entry) => entry.initiatorType === 'img'
      && entry.serverTiming?.some((metric) => metric.name === pendingMetric)).map((entry) => entry.name));
    if (!marked.size) return;
    for (const image of document.images) {
      const src = image.currentSrc;
      if (!marked.has(src)) continue;
      if (!pending.has(src)) pending.set(src, new Set());
      pending.get(src).add(image);
    }
    schedule();
  }).observe({type: 'resource', buffered: true});

  document.addEventListener('visibilitychange', () => {
    window.clearTimeout(timer);
    timer = null;
    delay = initialDelay;
    schedule();
  });
  for (const event of ['flowinone:shape-changed', 'flowinone:view-changed', 'flowinone:columns-changed']) {
    document.addEventListener(event, () => {
      for (const [element, property] of pinned) element.style.removeProperty(property);
      pinned.clear();
    });
  }
})();
