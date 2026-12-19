(() => {
  'use strict';

  const dialog = document.querySelector('[data-gallery-image-dialog]');
  if (!dialog) return;
  const gallery = document.querySelector('.media-gallery [data-gallery-view]');
  const sourceGallery = !dialog.dataset.sequenceUrl;
  const nextBatch = sourceGallery && document.querySelector('[data-browse-next]');
  const reader = document.querySelector('[data-album-reader]');
  const frame = dialog.querySelector('[data-gallery-image-frame]');
  const position = dialog.querySelector('[data-gallery-image-position]');
  const status = dialog.querySelector('[data-gallery-image-status]');
  const close = dialog.querySelector('[data-gallery-image-close]');
  const nextBook = dialog.querySelector('[data-gallery-image-next-book]');
  const seeRelated = dialog.querySelector('[data-gallery-image-related]');
  const relatedHeading = document.getElementById('album-related-heading');
  const related = relatedHeading?.closest('.album-related');
  const steps = [...dialog.querySelectorAll('[data-gallery-image-step]')];
  const start = reader?.querySelector('[data-album-start]');
  const resume = reader?.querySelector('[data-album-resume]');
  const config = reader && JSON.parse(reader.dataset.albumReader);
  const viewport = createImageViewport({root: dialog, move, shortcutsEnabled: () => dialog.open});
  const gridFirst = gallery.closest('[data-album-grid-first]');
  if (gridFirst || document.querySelector('[data-single-album-reader]')) {
    const numbers = new Map(config.pages.map((id, index) => [id, index + 1]));
    function numberThumbnails(cards) {
      for (const card of cards) {
        const number = numbers.get(card.dataset.navigatorItem);
        const button = card.querySelector('.gallery-card-media[data-gallery-image]');
        if (button && number) button.dataset.albumThumbPage = number;
      }
    }
    numberThumbnails(gallery.querySelectorAll('[data-navigator-item]'));
    document.addEventListener('flowinone:album-member-removed', event => {
      numbers.delete(event.detail);
      [...numbers.keys()].forEach((id, i) => numbers.set(id, i + 1));
      numberThumbnails(gallery.querySelectorAll('[data-navigator-item]'));
    });
    document.addEventListener('flowinone:items-added', event => numberThumbnails(event.detail.cards));
  }
  const images = new Map();
  let savedId = config?.progress?.member_id;
  let displayedImage;
  let displayedId;
  let currentId;
  let sequence;
  let sequenceRequest;
  let sequenceError = false;
  let loadingBatch = false;
  let requestId = 0;
  let opener;

  document.addEventListener('flowinone:album-member-removed', event => {
    if (config) config.pages = config.pages.filter(id => id !== event.detail);
    if (sequence) sequence = sequence.filter(id => id !== event.detail);
    images.delete(event.detail);
  });

  function message(value) {
    status.textContent = value;
    status.hidden = !value;
  }

  function card(id) {
    return document.getElementById(`item-${id}`);
  }

  function imageIds() {
    if (!sourceGallery) return sequence || [];
    return [...gallery.querySelectorAll('.gallery-card[data-card-type="image"]:not([hidden])')]
      .filter(item => item.querySelector('[data-gallery-image]'))
      .map(item => item.id.slice('item-'.length));
  }

  function hasNextBatch() {
    return nextBatch && !nextBatch.hidden;
  }

  function imageButton(id) {
    const item = card(id);
    const inline = item?.querySelector('.gallery-image-inline');
    if (inline?.getClientRects().length) return inline;
    return item?.querySelector('.gallery-card-media[data-gallery-image]');
  }

  function focusImageButton(button) {
    button.focus({preventScroll: true});
    button.scrollIntoView({block: 'nearest'});
  }

  function updateControls() {
    const ids = imageIds();
    const index = ids.indexOf(currentId);
    const displayedIndex = ids.indexOf(displayedId);
    position.textContent = displayedIndex >= 0 ? `第 ${displayedIndex + 1}${hasNextBatch() ? '' : `／${ids.length}`} 張`
      : sequenceError && displayedId ? '無法載入換圖順序' : sequenceRequest ? '正在載入換圖順序…' : '';
    for (const button of steps) {
      const offset = Number(button.dataset.galleryImageStep);
      const target = index + offset;
      const enabled = !loadingBatch && index >= 0 && (Boolean(ids[target]) || (offset > 0 && hasNextBatch()));
      button.setAttribute('aria-disabled', String(!enabled));
    }
    updateContinuation();
  }

  function updateContinuation() {
    if (!related) return;
    const atEnd = displayedId && displayedId === currentId &&
      displayedId === sequence?.at(-1) && displayedId === config?.pages.at(-1);
    const link = atEnd && related.querySelector('[data-reading-next]');
    if (link) {
      nextBook.href = link.href;
      nextBook.firstElementChild.textContent = link.textContent.trim();
    }
    const focused = document.activeElement;
    nextBook.hidden = !link;
    seeRelated.hidden = !atEnd || !related.querySelector('[data-related-album], [aria-busy="true"]');
    if ((focused === nextBook && nextBook.hidden) || (focused === seeRelated && seeRelated.hidden)) {
      close.focus({preventScroll: true});
    }
  }

  function loadImage(id) {
    const cached = images.get(id);
    if (cached) return cached;
    const picture = new Image();
    picture.alt = card(id)?.querySelector('h3')?.textContent.trim() || '圖片';
    const ready = new Promise(resolve => {
      picture.addEventListener('load', () => resolve(true), {once: true});
      picture.addEventListener('error', () => resolve(false), {once: true});
    });
    const entry = {picture, ready};
    images.set(id, entry);
    picture.src = sourceGallery ? card(id).querySelector('[data-media-src]').dataset.mediaSrc
      : dialog.dataset.imageUrl.replace('IMAGE_ID', encodeURIComponent(id));
    return entry;
  }

  function preloadNeighbors() {
    const ids = imageIds();
    const index = ids.indexOf(displayedId);
    if (index < 0) return;
    const neighbors = [ids[index - 1], ids[index + 1]].filter(Boolean);
    for (const id of images.keys()) {
      if (id !== displayedId && id !== currentId && !neighbors.includes(id)) images.delete(id);
    }
    neighbors.forEach(loadImage);
  }

  async function show(id) {
    const request = ++requestId;
    currentId = id;
    updateControls();
    if (id === config?.pages.at(-2) || id === config?.pages.at(-1)) {
      related?.dispatchEvent(new Event('flowinone:load-fragment'));
    }
    message('正在載入圖片…');
    const {picture, ready} = loadImage(id);
    preloadNeighbors();
    const loaded = await ready;
    if (!dialog.open || request !== requestId) return;
    if (!loaded) {
      images.delete(id);
      message('這張圖片暫時無法載入。可換圖，或關閉後再開一次。');
      return;
    }
    if (displayedImage && displayedImage !== picture) displayedImage.replaceWith(picture);
    if (!displayedImage) frame.prepend(picture);
    displayedImage = picture;
    displayedId = id;
    viewport.setImage(picture);
    updateControls();
    message('');
    preloadNeighbors();
    if (sourceGallery) return;
    document.dispatchEvent(new CustomEvent('flowinone:album-image-shown', {detail: id}));
    // Keep the sequence stable before recording an open in history-filtered views.
    void Promise.resolve(sequenceRequest).then(() => {
      navigator.sendBeacon?.(`/api/catalog/items/${encodeURIComponent(id)}/events`,
        new Blob(['{"event_type":"open"}'], {type: 'application/json'}));
    });
  }

  function loadSequence() {
    if (sourceGallery) return Promise.resolve(imageIds());
    if (sequence) return Promise.resolve(sequence);
    sequenceError = false;
    sequenceRequest ??= fetch(dialog.dataset.sequenceUrl)
      .then(response => {
        if (!response.ok) throw new Error('Sequence unavailable');
        return response.json();
      })
      .then(result => {
        if (!Array.isArray(result.ids)) throw new Error('Invalid sequence');
        sequence = result.ids;
        return sequence;
      })
      .catch(() => { sequenceError = true; return null; })
      .finally(() => {
        sequenceRequest = null;
        if (dialog.open) {
          updateControls();
          preloadNeighbors();
        }
      });
    return sequenceRequest;
  }

  async function open(button, id, fallback) {
    if (dialog.open) return;
    opener = button;
    dialog.returnValue = '';
    dialog.showModal();
    const order = loadSequence();
    if (id && !fallback) {
      void show(id);
      return;
    }
    const request = ++requestId;
    updateControls();
    const ids = await order;
    if (!dialog.open || request !== requestId) return;
    if (!ids) {
      message('無法載入圖片順序。請關閉後再試一次。');
    } else if (id && !ids.includes(id)) {
      window.location.assign(fallback);
    } else if (ids.length) {
      void show(id || ids[0]);
    } else {
      message('目前沒有可看的圖片。');
    }
  }

  async function move(offset) {
    if (loadingBatch) return;
    const ids = imageIds();
    const index = ids.indexOf(currentId);
    if (index < 0) return;
    const target = ids[index + offset];
    if (target) {
      void show(target);
      return;
    }
    if (offset < 0 || !hasNextBatch()) return;

    const request = requestId;
    loadingBatch = true;
    updateControls();
    message('正在載入下一批…');
    try {
      while (hasNextBatch()) {
        const loaded = await window.FlowinoneGalleryMedia.loadNext();
        if (!dialog.open || request !== requestId) return;
        if (!loaded) {
          message('無法載入下一批。可按下一張重試。');
          return;
        }
        const updated = imageIds();
        const next = updated[updated.indexOf(currentId) + 1];
        if (next) {
          void show(next);
          return;
        }
      }
      message('');
    } finally {
      loadingBatch = false;
      if (dialog.open) updateControls();
    }
  }

  gallery.addEventListener('click', event => {
    const button = event.target.closest('[data-gallery-image]');
    if (!button || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const id = button.closest('.gallery-card').id.slice('item-'.length);
    if (gridFirst && gallery.dataset.galleryView === 'grid' && config.pages.includes(id)) {
      const url = new URL(location.href);
      url.hash = '';
      url.searchParams.delete('view');
      url.searchParams.set('resume_page', id);
      location.assign(url);
      return;
    }
    void open(button, id);
  });
  if (sourceGallery) document.addEventListener('flowinone:items-added', () => {
    if (dialog.open) updateControls();
  });
  start?.addEventListener('click', () => { void open(start); });
  resume?.addEventListener('click', event => {
    if (!savedId || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    void open(resume, savedId, resume.href);
  });
  reader?.addEventListener('flowinone:album-progress-saved', event => {
    savedId = event.detail;
    if (resume) resume.hidden = !config.pages.includes(savedId);
  });

  close.addEventListener('click', () => dialog.close());
  seeRelated?.addEventListener('click', () => dialog.close('related'));
  dialog.querySelector('[data-gallery-image-collections]')?.addEventListener('click', () => dialog.close('collections'));
  document.addEventListener('flowinone:fragment-loaded', event => {
    if (event.detail === related) updateContinuation();
  });
  dialog.addEventListener('close', () => {
    const lastId = displayedId;
    requestId++;
    displayedImage?.remove();
    displayedImage = displayedId = currentId = null;
    viewport.setImage(null);
    images.clear();
    message('');
    if (dialog.returnValue === 'related' || dialog.returnValue === 'collections') {
      const destination = dialog.returnValue === 'related' ? relatedHeading : document.getElementById('topic-collections-heading');
      destination.scrollIntoView({block: 'start'});
      destination.focus({preventScroll: true});
      return;
    }
    const button = lastId && imageButton(lastId);
    if (button) {
      focusImageButton(button);
    } else if (lastId && dialog.dataset.focusUrl) {
      const target = new URL(dialog.dataset.focusUrl, window.location.href);
      target.searchParams.set('focus_thumbnail', lastId);
      window.location.assign(target);
    } else {
      opener?.focus({preventScroll: true});
    }
  });
  for (const button of steps) {
    button.addEventListener('click', () => move(Number(button.dataset.galleryImageStep)));
  }

  document.addEventListener('DOMContentLoaded', () => {
    const url = new URL(window.location.href);
    const resumed = config?.resume_page && imageButton(config.resume_page);
    if (!resumed) return;
    if (url.searchParams.get('open_viewer') === '1') {
      url.searchParams.delete('open_viewer');
      window.history.replaceState(window.history.state, '', url);
      void open(resumed, config.resume_page);
    } else if (url.searchParams.get('focus_thumbnail') === '1') {
      url.searchParams.delete('focus_thumbnail');
      window.history.replaceState(window.history.state, '', url);
      window.addEventListener('load', () => requestAnimationFrame(() => focusImageButton(resumed)), {once: true});
    }
  }, {once: true});
})();
