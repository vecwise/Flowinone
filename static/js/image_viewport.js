'use strict';

function createImageViewport({root, move, escape, shortcutsEnabled}) {
  const stage = root.querySelector('[data-image-stage]');
  const zoomIn = root.querySelector('[data-image-zoom-in]');
  const zoomOut = root.querySelector('[data-image-zoom-out]');
  const fit = root.querySelector('[data-image-fit]');
  let image;
  let zoom = 1;
  let drag;
  let dragged = false;

  function resize() {
    if (!image?.naturalWidth) return;
    const ratio = Math.min(stage.offsetWidth / image.naturalWidth, stage.offsetHeight / image.naturalHeight);
    stage.style.setProperty('--image-width', `${image.naturalWidth * ratio * zoom}px`);
    stage.style.setProperty('--image-height', `${image.naturalHeight * ratio * zoom}px`);
  }

  function setZoom(value) {
    const ready = Boolean(image?.naturalWidth);
    zoom = ready ? Math.max(1, Math.min(4, value)) : 1;
    stage.classList.toggle('is-zoomed', zoom > 1);
    resize();
    stage.scrollLeft = (stage.scrollWidth - stage.clientWidth) / 2;
    stage.scrollTop = (stage.scrollHeight - stage.clientHeight) / 2;
    zoomOut.disabled = zoom === 1;
    zoomIn.disabled = !ready || zoom === 4;
    fit.disabled = !ready;
    fit.textContent = zoom === 1 ? '適合視窗' : `${Math.round(zoom * 100)}% · 重設`;
  }

  function endDrag() {
    drag = null;
    stage.classList.remove('is-dragging');
  }

  zoomIn.addEventListener('click', () => setZoom(zoom + .5));
  zoomOut.addEventListener('click', () => setZoom(zoom - .5));
  fit.addEventListener('click', () => setZoom(1));
  stage.addEventListener('load', event => { if (event.target === image) setZoom(zoom); }, true);
  new ResizeObserver(resize).observe(stage, {box: 'border-box'});

  stage.addEventListener('click', event => {
    if (event.target === image && !dragged) setZoom(zoom === 1 ? 2 : 1);
    dragged = false;
  });
  stage.addEventListener('pointerdown', event => {
    dragged = false;
    if (event.target !== image || zoom === 1 || event.button !== 0) return;
    event.preventDefault();
    drag = {x: event.clientX, y: event.clientY, left: stage.scrollLeft, top: stage.scrollTop};
    image.setPointerCapture(event.pointerId);
    stage.classList.add('is-dragging');
  });
  stage.addEventListener('pointermove', event => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    dragged ||= Math.abs(dx) + Math.abs(dy) > 4;
    stage.scrollLeft = drag.left - dx;
    stage.scrollTop = drag.top - dy;
  });
  stage.addEventListener('lostpointercapture', endDrag);

  document.addEventListener('keydown', event => {
    const target = event.target;
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey
        || target.isContentEditable || target.closest?.('input, textarea, select') || !shortcutsEnabled()) return;
    if (event.key === 'Escape' && escape) {
      event.preventDefault();
      escape();
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      move(event.key === 'ArrowLeft' ? -1 : 1);
    } else if (['+', '=', '-', '0'].includes(event.key)) {
      event.preventDefault();
      setZoom(event.key === '0' ? 1 : zoom + (event.key === '-' ? -.5 : .5));
    }
  });

  return {
    setImage(picture) {
      image = picture;
      if (image) {
        image.draggable = false;
        image.title = '點擊放大，放大後可拖曳查看';
      }
      endDrag();
      dragged = false;
      setZoom(1);
    },
  };
}
