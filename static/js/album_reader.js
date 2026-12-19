(() => {
  'use strict';

  const reader = document.querySelector('[data-single-album-reader]');
  const progress = document.querySelector('[data-album-reader]');
  if (!reader || !progress) return;
  const config = JSON.parse(progress.dataset.albumReader);
  const pages = config.pages;
  const pagePositions = new Map(pages.map((id, index) => [id, index]));
  const imageFrame = reader.querySelector('.album-reader-image');
  const counter = reader.querySelector('[data-album-page-counter]');
  const slider = reader.querySelector('#album-page-position');
  const status = reader.querySelector('[data-album-page-status]');
  const notice = reader.querySelector('[data-album-page-message]');
  const retry = notice.querySelector('[data-album-page-retry]');
  const steps = [...reader.querySelectorAll('[data-album-page-step]')];
  const overviewButton = reader.querySelector('[data-album-overview-open]');
  const overview = document.querySelector('[data-album-overview]');
  const galleryHome = document.querySelector('[data-album-gallery-home]');
  const gallery = galleryHome.querySelector('.media-gallery');
  const overviewContent = overview.querySelector('[data-album-overview-content]');
  const title = reader.querySelector('h1').textContent;
  let displayed = Number(slider.value) - 1;
  let requested = displayed;
  let retryPage = displayed;
  let request = 0;

  function setNotice(message, canRetry = false) {
    notice.querySelector('[role="status"]').textContent = message;
    notice.hidden = !message;
    retry.hidden = !canRetry;
  }

  function updateSlider(index) {
    slider.value = index + 1;
    slider.style.setProperty('--album-page-progress', `${100 * index / Math.max(1, pages.length - 1)}%`);
    slider.setAttribute('aria-valuetext', `第 ${index + 1} 頁，共 ${pages.length} 頁`);
  }

  function updateSteps() {
    for (const step of steps) {
      const index = requested + Number(step.dataset.albumPageStep);
      step.setAttribute('aria-disabled', String(!pages[index]));
    }
  }

  function thumbnail(id) {
    const card = document.getElementById(`item-${id}`);
    return [...(card?.querySelectorAll('[data-gallery-image]') || [])].find(button => button.getClientRects().length);
  }

  function markThumbnail() {
    gallery.querySelector('[data-gallery-image][aria-current="page"]')?.removeAttribute('aria-current');
    const selected = thumbnail(pages[displayed]);
    selected?.setAttribute('aria-current', 'page');
    return selected;
  }

  function recordPage(id, alreadySaved = false) {
    if (!alreadySaved) {
      status.classList.remove('is-saved');
      status.textContent = '正在保存…';
    }
    reader.dispatchEvent(new CustomEvent('flowinone:album-image-shown', {detail: id, bubbles: true}));
    navigator.sendBeacon?.(`/api/catalog/items/${encodeURIComponent(id)}/events`,
      new Blob(['{"event_type":"open"}'], {type: 'application/json'}));
  }

  async function showPage(index, {force = false} = {}) {
    const id = pages[index];
    if (!id || (index === requested && !force)) return;
    const ticket = ++request;
    requested = index;
    retryPage = index;
    updateSteps();
    updateSlider(index);
    if (index === displayed && !force) {
      setNotice('');
      return;
    }
    setNotice('正在載入圖片…');
    const picture = new Image();
    picture.alt = `${title}，第 ${index + 1} 頁`;
    picture.draggable = false;
    picture.src = reader.dataset.imageUrl.replace('IMAGE_ID', encodeURIComponent(id));
    try {
      await picture.decode();
    } catch (_) {
      if (ticket !== request) return;
      requested = displayed;
      updateSlider(displayed);
      updateSteps();
      setNotice('這一頁暫時無法載入。', true);
      return;
    }
    if (ticket !== request) return;
    imageFrame.querySelector('img').replaceWith(picture);
    displayed = index;
    reader.dataset.itemId = id;
    reader.querySelector('[data-reader-menu]').open = false;
    reader.querySelector('[data-reader-menu]').hidden = false;
    // Reload the displayed page, not the thumbnail that originally opened the reader.
    const url = new URL(location.href);
    url.searchParams.set('resume_page', id);
    history.replaceState(history.state, '', url);
    counter.textContent = `第 ${index + 1}／${pages.length} 頁`;
    setNotice('');
    markThumbnail();
    recordPage(id);
  }

  document.addEventListener('flowinone:album-member-removed', event => {
    const index = pagePositions.get(event.detail);
    if (index === undefined) return;
    pages.splice(index, 1);
    if (!pages.length) return;
    pagePositions.clear();
    pages.forEach((id, i) => pagePositions.set(id, i));
    slider.max = pages.length;
    const next = pagePositions.get(reader.dataset.itemId) ?? Math.min(index, pages.length - 1);
    displayed = next;
    if (reader.dataset.itemId === event.detail) {
      imageFrame.querySelector('img').hidden = true;
      reader.querySelector('[data-reader-menu]').hidden = true;
      void showPage(next, {force: true});
    } else {
      request++;
      requested = next;
      updateSlider(next);
      updateSteps();
      setNotice('');
      counter.textContent = '第 ' + (next + 1) + '／' + pages.length + ' 頁';
    }
  });

  for (const step of steps) {
    step.addEventListener('click', () => { void showPage(requested + Number(step.dataset.albumPageStep)); });
  }
  slider.addEventListener('input', () => updateSlider(Number(slider.value) - 1));
  slider.addEventListener('change', () => { void showPage(Number(slider.value) - 1); });
  retry.addEventListener('click', () => { void showPage(retryPage, {force: true}); });

  function openOverview() {
    overviewContent.append(gallery);
    overview.showModal();
    markThumbnail()?.focus();
  }
  overviewButton.addEventListener('click', openOverview);
  overview.addEventListener('close', () => {
    if (overview.open) return;
    galleryHome.append(gallery);
    overviewButton.focus({preventScroll: true});
  });
  overview.addEventListener('click', event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    const button = event.target.closest('[data-gallery-image]');
    const index = pagePositions.get(button?.closest('[data-navigator-item]')?.dataset.navigatorItem);
    if (index === undefined) return;
    event.preventDefault();
    event.stopPropagation();
    overview.close();
    void showPage(index);
  }, true);
  document.addEventListener('flowinone:items-added', () => {
    if (overview.open) markThumbnail();
  });

  if (location.hash === '#album-thumbnails') {
    history.replaceState(history.state, '', location.pathname + location.search);
    overviewButton.focus({preventScroll: true});
    openOverview();
  }

  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || event.metaKey || event.ctrlKey || event.altKey
        || event.target.closest?.('input, textarea, select, [contenteditable]')
        || document.querySelector('dialog[open]') || imageFrame.getBoundingClientRect().bottom <= 64) return;
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    void showPage(requested + (event.key === 'ArrowRight' ? 1 : -1));
  });

  imageFrame.querySelector('img').decode().then(() => {
    if (!request) recordPage(pages[displayed], config.progress?.member_id === pages[displayed]);
  }, () => {
    if (!request) setNotice('這一頁暫時無法載入。', true);
  });
})();
