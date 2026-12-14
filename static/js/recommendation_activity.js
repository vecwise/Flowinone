(() => {
  'use strict';
  const root = document;
  const cards = '[data-recommendation-token]';
  const visit = root.querySelector('[data-recommendation-visit]');
  const related = root.querySelector('.album-related, [data-video-recommendations]');
  if (!visit && !related) return;

  const sessionKey = 'flowinone.recommendation.session';
  const makeSession = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, '0')).join('');
  let sessionId;
  try {
    sessionId = sessionStorage.getItem(sessionKey);
    if (!/^[a-f0-9]{32}$/.test(sessionId || '')) {
      sessionId = makeSession();
      sessionStorage.setItem(sessionKey, sessionId);
    }
  } catch (_) {
    sessionId ||= makeSession();
  }

  function record(token, action, fields = {}) {
    if (!token) return;
    const options = {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      keepalive: true,
      body: JSON.stringify({token, session_id: sessionId, action, ...fields}),
    };
    const send = () => fetch('/api/catalog/recommendation-activity', options);
    send().then(response => {
      if (response.status >= 500) throw new Error('Recommendation recording failed');
    }).catch(() => { if (!root.hidden) setTimeout(() => { send().catch(() => {}); }, 750); });
  }

  function observeDwell(threshold, delay, allowed, qualified) {
    const tracked = new Map();
    const update = (element, state) => {
      const eligible = state.visible && element.isConnected && !root.hidden && allowed(element);
      if (!eligible) {
        clearTimeout(state.timer);
        state.timer = null;
      } else if (!state.timer) {
        state.timer = setTimeout(() => {
          state.timer = null;
          if (state.visible && element.isConnected && !root.hidden && allowed(element)) {
            observer.unobserve(element);
            tracked.delete(element);
            qualified(element);
          }
        }, delay);
      }
    };
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        const state = tracked.get(entry.target);
        if (!state) continue;
        state.visible = entry.isIntersecting && entry.intersectionRatio >= threshold;
        update(entry.target, state);
      }
    }, {threshold});
    return {
      observe(element) {
        if (tracked.has(element)) return;
        tracked.set(element, {visible: false, timer: null});
        observer.observe(element);
      },
      refresh() { tracked.forEach((state, element) => update(element, state)); },
    };
  }

  const dialog = root.querySelector('[data-gallery-image-dialog]');
  const unobscured = () => !root.querySelector('dialog[open]');
  const impressions = new WeakSet();
  function impression(link) {
    if (impressions.has(link)) return;
    impressions.add(link);
    record(link.dataset.recommendationToken, 'impression');
  }
  if (related) {
    const exposures = observeDwell(.5, 500, unobscured, impression);
    const observeCards = () => related.querySelectorAll(cards).forEach(link => {
      if (!impressions.has(link)) exposures.observe(link);
    });
    observeCards();
    root.addEventListener('flowinone:fragment-loaded', event => {
      if (event.detail === related) observeCards();
    });
    root.addEventListener('visibilitychange', exposures.refresh);
    if (dialog) new MutationObserver(exposures.refresh).observe(dialog, {attributeFilter: ['open']});

    const activate = event => {
      const link = event.target.closest(cards);
      if (!link || !event.isTrusted || root.hidden || !unobscured()) return;
      const rect = link.getBoundingClientRect();
      const width = Math.max(0, Math.min(rect.right, innerWidth) - Math.max(0, rect.left));
      const height = Math.max(0, Math.min(rect.bottom, innerHeight) - Math.max(0, rect.top));
      if (width * height > 0 && width * height >= rect.width * rect.height / 2) impression(link);
    };
    related.addEventListener('click', activate);
    related.addEventListener('auxclick', event => { if (event.button === 1) activate(event); });
  }

  if (!visit) return;
  const {token, observable, album_size: albumSize} = JSON.parse(visit.dataset.recommendationVisit);
  function recordOpen() {
    if (root.hidden) return;
    record(token, 'open', {observable, ...(albumSize ? {album_size: albumSize} : {})});
    root.removeEventListener('visibilitychange', recordOpen);
  }
  if (root.hidden) root.addEventListener('visibilitychange', recordOpen);
  else recordOpen();
  if (!observable) return;

  const video = visit.querySelector('[data-video-reader] video');
  if (video) {
    let playing = false, visible = false, prior = null, watched = 0, sent = 0;
    function sample() {
      if (!playing || !visible || root.hidden || video.seeking) {
        prior = null;
        return;
      }
      const now = performance.now();
      const position = video.currentTime;
      if (prior && video.playbackRate > 0) {
        const elapsed = (now - prior.now) / 1000;
        const advanced = (position - prior.position) / video.playbackRate;
        if (advanced > 0 && advanced <= elapsed + .5) watched += Math.min(advanced, elapsed);
      }
      prior = {now, position};
    }
    function sendVideo() {
      if (watched - sent < .25 || !Number.isFinite(video.duration) || video.duration <= 0) return;
      sent = Math.min(watched, 172800);
      record(token, 'video', {video_seconds: Math.round(sent * 1000) / 1000, video_duration: video.duration});
    }
    function stopSample() {
      sample();
      playing = false;
      prior = null;
      sendVideo();
    }
    video.addEventListener('playing', () => { playing = true; sample(); });
    video.addEventListener('timeupdate', () => {
      sample();
      if (watched - sent >= 5) sendVideo();
    });
    for (const event of ['pause', 'ended', 'waiting']) video.addEventListener(event, stopSample);
    for (const event of ['seeking', 'seeked', 'ratechange']) {
      video.addEventListener(event, () => { prior = null; sample(); });
    }
    new IntersectionObserver(([entry]) => {
      sample();
      visible = entry.isIntersecting && entry.intersectionRatio >= .25;
      prior = null;
      sample();
      if (!visible) sendVideo();
    }, {threshold: .25}).observe(video);
    root.addEventListener('visibilitychange', () => {
      prior = null;
      sample();
      if (root.hidden) sendVideo();
    });
    addEventListener('pagehide', sendVideo);
  }

  if (albumSize && dialog) {
    const singleReader = visit.querySelector('[data-single-album-reader]');
    const read = new Set();
    const recordPage = memberId => {
      if (!memberId || read.has(memberId)) return;
      read.add(memberId);
      record(token, 'page', {member_id: memberId});
    };
    const inline = '.gallery-image-inline > img';
    const reading = observeDwell(.15, 1000,
      image => unobscured() && image.complete && image.naturalWidth > 0 && !image.hidden,
      image => recordPage(image.closest('[data-navigator-item]')?.dataset.navigatorItem));
    const gallery = visit.querySelector('[data-gallery-view]');
    gallery?.querySelectorAll(inline).forEach(reading.observe);
    gallery?.addEventListener('load', reading.refresh, true);
    root.addEventListener('flowinone:items-added', ({detail}) => {
      detail.cards.forEach(card => card.querySelectorAll(inline).forEach(reading.observe));
    });

    let currentMember = null, timer, singlePageVisible = false;
    const canReadPage = () => dialog.open || (singlePageVisible && unobscured()
      && singleReader?.dataset.itemId === currentMember);
    function observePage() {
      clearTimeout(timer);
      if (!canReadPage() || root.hidden || !currentMember || read.has(currentMember)) return;
      timer = setTimeout(() => {
        if (canReadPage() && !root.hidden) recordPage(currentMember);
      }, 1000);
    }
    if (singleReader) {
      const stage = singleReader.querySelector('.album-reader-image');
      new IntersectionObserver(([entry]) => {
        singlePageVisible = entry.intersectionRatio >= .25;
        observePage();
      }, {threshold: .25}).observe(stage);
      const overview = visit.querySelector('[data-album-overview]');
      new MutationObserver(observePage).observe(overview, {attributeFilter: ['open']});
    }
    root.addEventListener('flowinone:album-image-shown', ({detail}) => {
      currentMember = detail;
      observePage();
    });
    dialog.addEventListener('close', () => { currentMember = singleReader?.dataset.itemId; observePage(); });
    root.addEventListener('visibilitychange', () => { reading.refresh(); observePage(); });
    new MutationObserver(reading.refresh).observe(dialog, {attributeFilter: ['open']});
  }
})();
