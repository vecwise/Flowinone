(() => {
  'use strict';

  const timeline = document.querySelector('[data-video-timeline]');
  if (!timeline) return;

  const video = document.querySelector('.video-watch-stage > video');
  const slider = timeline.querySelector('input');
  const tooltip = timeline.querySelector('[data-timeline-tooltip]');
  const timeLabel = tooltip.querySelector('time');
  const canvas = tooltip.querySelector('canvas');
  const context = canvas.getContext('2d');
  const clock = (seconds) => {
    const whole = Math.floor(seconds);
    const minutes = Math.floor(whole / 60);
    const pad = (value) => String(value).padStart(2, '0');
    const tail = pad(whole % 60);
    return minutes < 60 ? `${minutes}:${tail}` : `${Math.floor(minutes / 60)}:${pad(minutes % 60)}:${tail}`;
  };

  let sampler, requested, rendered, timer, pointerTime;
  let keyboard = false;
  let unavailable = !context;

  function sync() {
    const duration = video.duration;
    const enabled = Number.isFinite(duration) && duration > 0;
    if (enabled) {
      slider.max = duration;
      slider.value = video.currentTime;
      slider.setAttribute('aria-valuetext', `${clock(video.currentTime)} ／ ${clock(duration)}`);
    }
    slider.disabled = !enabled;
    timeline.hidden = !enabled;
    if (!enabled) {
      pointerTime = undefined;
      keyboard = false;
      hide();
    }
  }

  function sample() {
    if (requested === undefined || unavailable) return;
    if (!sampler) {
      sampler = document.createElement('video');
      sampler.muted = true;
      sampler.preload = 'metadata';
      sampler.addEventListener('loadedmetadata', () => {
        if (requested !== undefined) sampler.currentTime = requested;
      });
      sampler.addEventListener('loadeddata', sample);
      sampler.addEventListener('seeked', sample);
      sampler.addEventListener('error', () => {
        unavailable = true;
        canvas.hidden = true;
      });
      sampler.src = video.currentSrc;
      return;
    }
    if (!sampler.readyState || sampler.seeking) return;
    if (Math.abs(sampler.currentTime - requested) > 0.05) {
      sampler.currentTime = requested;
      return;
    }
    const { videoWidth, videoHeight } = sampler;
    if (sampler.readyState < 2 || !videoWidth || !videoHeight) return;
    const scale = Math.min(canvas.width / videoWidth, canvas.height / videoHeight);
    const width = videoWidth * scale;
    const height = videoHeight * scale;
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.drawImage(sampler, (canvas.width - width) / 2, (canvas.height - height) / 2, width, height);
    rendered = requested;
    canvas.hidden = false;
  }

  function show(seconds) {
    const duration = video.duration;
    timeLabel.textContent = clock(seconds);
    tooltip.hidden = false;
    const { left, width } = timeline.getBoundingClientRect();
    const track = slider.getBoundingClientRect();
    const center = track.left - left + track.width * seconds / duration;
    const half = tooltip.offsetWidth / 2;
    tooltip.style.left = `${Math.max(half, Math.min(width - half, center))}px`;

    // Coalesce fast pointer moves and reuse frames within the same time interval.
    const interval = Math.max(0.5, duration / 180);
    const target = Math.min(Math.max(0, duration - 0.1), Math.floor(seconds / interval) * interval);
    if (target === requested) return;
    requested = target;
    canvas.hidden = rendered !== target;
    clearTimeout(timer);
    timer = setTimeout(sample, 70);
  }

  function hide() {
    clearTimeout(timer);
    requested = undefined;
    tooltip.hidden = true;
  }

  slider.addEventListener('pointermove', (event) => {
    const track = slider.getBoundingClientRect();
    const fraction = Math.max(0, Math.min(1, (event.clientX - track.left) / track.width));
    pointerTime = fraction * video.duration;
    show(pointerTime);
  });
  slider.addEventListener('pointerleave', () => {
    pointerTime = undefined;
    if (keyboard) show(video.currentTime);
    else hide();
  });
  slider.addEventListener('focus', () => {
    keyboard = slider.matches(':focus-visible');
    if (keyboard) show(video.currentTime);
  });
  slider.addEventListener('blur', () => {
    keyboard = false;
    if (pointerTime === undefined) hide();
  });
  slider.addEventListener('input', () => {
    video.currentTime = slider.valueAsNumber;
    sync();
    show(video.currentTime);
  });
  slider.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      keyboard = false;
      hide();
      return;
    }
    const steps = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5,
      PageDown: -30, PageUp: 30, Home: -Infinity, End: Infinity };
    if (!Object.hasOwn(steps, event.key)) return;
    event.preventDefault();
    keyboard = true;
    video.currentTime = Math.max(0, Math.min(video.duration, video.currentTime + steps[event.key]));
    sync();
    show(video.currentTime);
  });

  ['loadedmetadata', 'durationchange', 'timeupdate', 'emptied', 'error'].forEach((name) => {
    video.addEventListener(name, sync);
  });
  window.addEventListener('pagehide', () => {
    hide();
    if (sampler) {
      sampler.removeAttribute('src');
      sampler.load();
      sampler = undefined;
      rendered = undefined;
    }
  });
  sync();
})();
