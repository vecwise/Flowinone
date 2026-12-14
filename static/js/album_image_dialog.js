(() => {
  'use strict';

  const dialog = document.querySelector('[data-album-image-dialog]');
  if (!dialog) return;
  const gallery = document.querySelector('.album-reading [data-gallery-view]');
  const reader = document.querySelector('[data-album-reader]');
  const frame = dialog.querySelector('[data-album-image-frame]');
  const position = dialog.querySelector('[data-album-image-position]');
  const status = dialog.querySelector('[data-album-image-status]');
  const close = dialog.querySelector('[data-album-image-close]');
  const nextBook = dialog.querySelector('[data-album-image-next-book]');
  const seeRelated = dialog.querySelector('[data-album-image-related]');
  const relatedHeading = document.getElementById('album-related-heading');
  const related = relatedHeading.closest('.album-related');
  const steps = [...dialog.querySelectorAll('[data-album-image-step]')];
  const start = reader?.querySelector('[data-album-start]');
  const resume = reader?.querySelector('[data-album-resume]');
  const config = reader && JSON.parse(reader.dataset.albumReader);
  const viewport = createImageViewport({root: dialog, move, shortcutsEnabled: () => dialog.open});
  const images = new Map();
  let savedId = config?.progress?.member_id;
  let displayedImage;
  let displayedId;
  let currentId;
  let sequence;
  let sequenceRequest;
  let sequenceError = false;
  let requestId = 0;
  let opener;

  function message(value) {
    status.textContent = value;
    status.hidden = !value;
  }

  function card(id) {
    return document.getElementById(`item-${id}`);
  }

  function imageButton(id) {
    const item = card(id);
    const inline = item?.querySelector('.album-image-inline');
    if (inline?.getClientRects().length) return inline;
    return item?.querySelector('.gallery-card-media[data-album-image]');
  }

  function focusImageButton(button) {
    button.focus({preventScroll: true});
    button.scrollIntoView({block: 'nearest'});
  }

  function updateControls() {
    const index = sequence?.indexOf(currentId) ?? -1;
    const displayedIndex = sequence?.indexOf(displayedId) ?? -1;
    position.textContent = displayedIndex >= 0 ? `第 ${displayedIndex + 1}／${sequence.length} 張`
      : sequenceError && displayedId ? '無法載入換圖順序' : sequenceRequest ? '正在載入換圖順序…' : '';
    for (const button of steps) {
      const target = index + Number(button.dataset.albumImageStep);
      button.setAttribute('aria-disabled', String(index < 0 || target < 0 || target >= sequence.length));
    }
    updateContinuation();
  }

  function updateContinuation() {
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
    picture.alt = card(id)?.querySelector('h3')?.textContent.trim() || '圖集圖片';
    const ready = new Promise(resolve => {
      picture.addEventListener('load', () => resolve(true), {once: true});
      picture.addEventListener('error', () => resolve(false), {once: true});
    });
    const entry = {picture, ready};
    images.set(id, entry);
    picture.src = dialog.dataset.imageUrl.replace('IMAGE_ID', encodeURIComponent(id));
    return entry;
  }

  function preloadNeighbors() {
    const index = sequence?.indexOf(displayedId) ?? -1;
    if (index < 0) return;
    const neighbors = [sequence[index - 1], sequence[index + 1]].filter(Boolean);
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
      related.dispatchEvent(new Event('flowinone:load-fragment'));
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
    document.dispatchEvent(new CustomEvent('flowinone:album-image-shown', {detail: id}));
    // Keep the sequence stable before recording an open in history-filtered views.
    void Promise.resolve(sequenceRequest).then(() => {
      navigator.sendBeacon?.(`/api/catalog/items/${encodeURIComponent(id)}/events`,
        new Blob(['{"event_type":"open"}'], {type: 'application/json'}));
    });
  }

  function loadSequence() {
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

  function move(offset) {
    const index = sequence?.indexOf(currentId) ?? -1;
    const target = index >= 0 && sequence[index + offset];
    if (target) void show(target);
  }

  gallery.addEventListener('click', event => {
    const button = event.target.closest('[data-album-image]');
    if (button) void open(button, button.closest('[data-navigator-item]').dataset.navigatorItem);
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
  seeRelated.addEventListener('click', () => dialog.close('related'));
  dialog.querySelector('[data-album-image-collections]')?.addEventListener('click', () => dialog.close('collections'));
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
    button.addEventListener('click', () => move(Number(button.dataset.albumImageStep)));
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
