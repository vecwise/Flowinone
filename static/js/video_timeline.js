(() => {
  'use strict';

  const controls = document.querySelector('[data-video-controls]');
  if (!controls) return;

  const stage = controls.parentElement;
  const video = stage.querySelector('video');
  const seekFeedback = stage.querySelector('[data-video-seek-feedback]');
  const timeline = controls.querySelector('[data-video-timeline]');
  const slider = timeline.querySelector('input');
  const tooltip = timeline.querySelector('[data-timeline-tooltip]');
  const timeLabel = tooltip.querySelector('time');
  const canvas = tooltip.querySelector('canvas');
  const context = canvas.getContext('2d');
  const play = controls.querySelector('[data-video-play-toggle]');
  const stagePlay = stage.querySelector('[data-video-stage-play]');
  const mute = controls.querySelector('[data-video-mute-toggle]');
  const volume = controls.querySelector('.video-player-volume');
  const fullscreen = controls.querySelector('[data-video-fullscreen-toggle]');
  const playbackTime = controls.querySelector('[data-video-time]');
  const clock = (seconds) => {
    const whole = Math.floor(seconds);
    const minutes = Math.floor(whole / 60);
    const pad = (value) => String(value).padStart(2, '0');
    const tail = pad(whole % 60);
    return minutes < 60 ? `${minutes}:${tail}` : `${Math.floor(minutes / 60)}:${pad(minutes % 60)}:${tail}`;
  };

  let sampler, requested, rendered, timer, pointerTime;
  let seekFeedbackTimer;
  let controlsIdleTimer;
  let seekTotal = 0;
  let keyboard = false;
  let unavailable = !context;
  let lastAudibleVolume = video.volume || 1;

  function sync() {
    const { currentTime, duration } = video;
    const enabled = Number.isFinite(duration) && duration > 0;
    const elapsed = clock(currentTime);
    playbackTime.textContent = `${elapsed} / ${enabled ? clock(duration) : '–:––'}`;
    slider.disabled = !enabled;
    if (enabled) {
      slider.max = duration;
      slider.value = currentTime;
      slider.style.setProperty('--played', `${100 * currentTime / duration}%`);
      slider.setAttribute('aria-valuetext', `${elapsed} ／ ${clock(duration)}`);
    } else {
      slider.style.removeProperty('--played');
      slider.removeAttribute('aria-valuetext');
      pointerTime = undefined;
      keyboard = false;
      hide();
      clearSeekFeedback();
    }
  }

  function showControls() {
    clearTimeout(controlsIdleTimer);
    stage.removeAttribute('data-controls-idle');
    if (!video.paused && !video.ended && !video.error) {
      controlsIdleTimer = setTimeout(() => stage.setAttribute('data-controls-idle', ''), 3000);
    }
  }

  function syncPlay() {
    const paused = video.paused || video.ended;
    const label = paused ? '播放' : '暫停';
    play.setAttribute('aria-label', label);
    play.title = `${label} (K／空白鍵)`;
    play.querySelector('[data-play-icon]').toggleAttribute('hidden', !paused);
    play.querySelector('[data-pause-icon]').toggleAttribute('hidden', paused);
    stagePlay.hidden = !paused || Boolean(video.error);
    showControls();
  }

  function togglePlay() {
    if (video.paused || video.ended) void video.play().catch(syncPlay);
    else video.pause();
  }

  function syncVolume() {
    if (video.volume > 0) lastAudibleVolume = video.volume;
    const silent = video.muted || video.volume === 0;
    const label = silent ? '取消靜音' : '靜音';
    volume.value = silent ? 0 : video.volume;
    mute.setAttribute('aria-label', label);
    mute.title = `${label} (M)`;
    mute.querySelector('[data-sound-icon]').toggleAttribute('hidden', silent);
    mute.querySelector('[data-muted-icon]').toggleAttribute('hidden', !silent);
  }

  function toggleMute() {
    if (video.volume === 0) {
      video.volume = lastAudibleVolume;
      video.muted = false;
    } else {
      video.muted = !video.muted;
    }
    syncVolume();
  }

  function setVolume(value) {
    video.volume = value;
    video.muted = false;
    syncVolume();
  }

  function syncFullscreen() {
    const expanded = document.fullscreenElement === stage;
    const label = expanded ? '離開全螢幕' : '全螢幕';
    fullscreen.setAttribute('aria-label', label);
    fullscreen.title = `${label} (F)`;
    fullscreen.querySelector('[data-expand-icon]').toggleAttribute('hidden', expanded);
    fullscreen.querySelector('[data-collapse-icon]').toggleAttribute('hidden', !expanded);
  }

  function toggleFullscreen() {
    const change = document.fullscreenElement === stage ? document.exitFullscreen() : stage.requestFullscreen();
    void change.catch(syncFullscreen);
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

  function clearSeekFeedback() {
    clearTimeout(seekFeedbackTimer);
    seekTotal = 0;
    seekFeedback.textContent = '';
  }

  function displaySeekFeedback(label, forward) {
    seekFeedback.dataset.direction = forward ? 'forward' : 'backward';
    seekFeedback.textContent = label;
    clearTimeout(seekFeedbackTimer);
    seekFeedbackTimer = setTimeout(clearSeekFeedback, 800);
  }

  function showSeekFeedback(delta) {
    if (!delta) return;
    seekTotal = Math.sign(seekTotal) === Math.sign(delta) ? seekTotal + delta : delta;
    const forward = seekTotal > 0;
    const seconds = Number(Math.abs(seekTotal).toFixed(1)) || '<0.1';
    displaySeekFeedback(`${forward ? '+' : '−'}${seconds} 秒`, forward);
  }

  slider.addEventListener('pointermove', (event) => {
    if (slider.disabled) return;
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
    clearSeekFeedback();
    video.currentTime = slider.valueAsNumber;
    sync();
    show(video.currentTime);
  });
  const seekSteps = { arrowleft: -5, arrowright: 5, j: -10, l: 10 };
  const timelineSteps = { pagedown: -30, pageup: 30, home: -Infinity, end: Infinity };
  const physicalShortcuts = { KeyF: 'f', KeyJ: 'j', KeyK: 'k', KeyL: 'l', KeyM: 'm', Space: ' ' };
  document.addEventListener('keydown', (event) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const { target } = event;
    if (!(target instanceof Element) || target.isContentEditable) return;
    if (!stage.contains(target) && target.closest('input, textarea, select, [role="textbox"]')) return;
    // Input methods can replace the key label. Fall back to the physical shortcut outside text fields.
    const physicalKey = physicalShortcuts[event.code];
    if (event.isComposing && !physicalKey) return;
    const label = event.key.toLowerCase();
    const key = physicalKey && (event.isComposing || !/^[a-z]$/.test(label)) ? physicalKey : label;
    const onTimeline = target === slider;
    if (onTimeline && key === 'escape' && !tooltip.hidden && !document.fullscreenElement) {
      event.preventDefault();
      keyboard = false;
      hide();
      return;
    }
    if (key === 'k' || (key === ' ' && !event.shiftKey)) {
      event.preventDefault();
      showControls();
      if (!event.repeat) togglePlay();
      return;
    }
    if (key === 'm') {
      event.preventDefault();
      showControls();
      if (!event.repeat) toggleMute();
      return;
    }
    if (key === 'f' && !fullscreen.hidden) {
      showControls();
      event.preventDefault();
      if (!event.repeat) toggleFullscreen();
      return;
    }
    if (key === 'arrowup' || key === 'arrowdown') {
      showControls();
      if (target === volume) return;
      event.preventDefault();
      const current = volume.valueAsNumber;
      volume.stepUp(key === 'arrowup' ? 1 : -1);
      const next = volume.valueAsNumber;
      if (next !== current) setVolume(next);
      return;
    }
    if (target === volume && (key === 'arrowleft' || key === 'arrowright')) {
      showControls();
      return;
    }
    if (slider.disabled) return;
    const percent = /^[0-9]$/.test(key) ? Number(key) * 10 : null;
    const shortcut = seekSteps[key];
    const step = shortcut ?? (onTimeline ? timelineSteps[key] : undefined);
    if (percent === null && typeof step !== 'number') return;
    event.preventDefault();
    showControls();
    const start = video.currentTime;
    const destination = percent === null ? Math.max(0, Math.min(video.duration, start + step))
      : video.duration * percent / 100;
    video.currentTime = destination;
    if (percent !== null) {
      seekTotal = 0;
      displaySeekFeedback(`${percent}% · ${clock(destination)}`, destination >= start);
    } else if (shortcut !== undefined) showSeekFeedback(destination - start);
    else clearSeekFeedback();
    sync();
    if (onTimeline) {
      keyboard = true;
      show(video.currentTime);
    }
  });

  play.addEventListener('click', togglePlay);
  stagePlay.addEventListener('click', () => {
    stage.focus({preventScroll: true});
    togglePlay();
  });
  video.addEventListener('click', () => {
    stage.focus({preventScroll: true});
    togglePlay();
  });
  mute.addEventListener('click', toggleMute);
  volume.addEventListener('input', () => setVolume(volume.valueAsNumber));
  ['pointermove', 'pointerdown', 'pointerup', 'focusin', 'focusout'].forEach((name) => {
    stage.addEventListener(name, showControls);
  });
  fullscreen.hidden = !document.fullscreenEnabled;
  fullscreen.addEventListener('click', toggleFullscreen);
  document.addEventListener('fullscreenchange', () => {
    if (document.fullscreenElement === stage && !stage.contains(document.activeElement)) {
      stage.focus({preventScroll: true});
    }
    hide();
    showControls();
    syncFullscreen();
  });

  ['loadedmetadata', 'durationchange', 'timeupdate', 'seeked', 'emptied', 'error'].forEach((name) => {
    video.addEventListener(name, sync);
  });
  ['play', 'pause', 'ended', 'emptied', 'error'].forEach((name) => video.addEventListener(name, syncPlay));
  video.addEventListener('volumechange', syncVolume);
  window.addEventListener('pageshow', showControls);
  window.addEventListener('pagehide', () => {
    clearTimeout(controlsIdleTimer);
    hide();
    clearSeekFeedback();
    if (sampler) {
      sampler.removeAttribute('src');
      sampler.load();
      sampler = undefined;
      rendered = undefined;
    }
  });
  sync();
  syncPlay();
  syncVolume();
  syncFullscreen();
  stage.tabIndex = 0;
  stage.setAttribute('role', 'group');
  stage.setAttribute('aria-label', '影片播放器');
  stage.dataset.playerReady = '';
  video.controls = false;
  controls.hidden = false;
})();
