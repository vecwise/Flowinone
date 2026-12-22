(() => {
  'use strict';

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function image(url) {
    const img = element('img');
    img.src = url || '/static/default_thumbnail.svg';
    img.alt = '';
    img.loading = 'lazy';
    return img;
  }

  function button(label, onClick, pressed) {
    const node = element('button', label);
    node.type = 'button';
    node.onclick = onClick;
    if (pressed !== undefined) node.setAttribute('aria-pressed', String(pressed));
    return node;
  }

  // Store only the search path. Re-query results in their original scope on
  // a cold return, without copying face crops or result payloads into storage.
  const storageKey = 'flowinone-explore-return';
  function frame({id, kind, title, thumb, people, selected, include, group, scroll, focus}) {
    return {id, kind, title, thumb: thumb?.startsWith('data:') ? '' : thumb,
      people, selected, include, member: group?.ids[0], scroll, focus};
  }

  window.FlowinoneExplore = function (dialog, id, kind, mode, title, thumb, saved) {
    const content = dialog.querySelector('[data-card-content]');
    const current = new URL(location.href);
    const history = [];
    let controller;
    let state = {id, kind, title, thumb, people: true};
    dialog.classList.add('explore-dialog');
    dialog.addEventListener('close', () => {
      controller?.abort();
      dialog.classList.remove('explore-dialog');
      content.replaceChildren();
      if (window.history.state?.explore) {
        window.history.replaceState({...window.history.state, explore: null}, '');
      }
    }, {once: true});

    async function analyze(event) {
      const action = event.currentTarget;
      const {signal} = controller;
      const faces = state.kind === 'faces';
      const item = faces ? state.id : state.selected;
      const path = '/api/catalog/items/' + encodeURIComponent(item) + '/explore-analysis';
      const params = new URLSearchParams({mode: mode || 'general', kind: faces ? 'faces' : 'visual'});
      for (const source of current.searchParams.getAll('source')) params.append('source', source);
      action.disabled = true;
      action.textContent = '等待背景分析…';
      try {
        const response = await fetch(path + '?' + params, {method: 'POST', signal,
          headers: {'Content-Type': 'application/json'}, body: '{}'});
        if (!response.ok) throw new Error();
        const {job} = await response.json();
        for (let n = 0; n < 60; n++) {
          await new Promise(resolve => setTimeout(resolve, 1500));
          if (!action.isConnected || signal.aborted) return;
          const check = await fetch(path + '?job=' + encodeURIComponent(job), {signal});
          if (!check.ok) throw new Error();
          const {status} = await check.json();
          if (status === 'complete') return load({});
          if (status !== 'running' && status !== 'pending') throw new Error();
          if (status === 'running') action.textContent = '正在分析…';
        }
        action.textContent = '仍在等待背景工作，請稍後重新開啟。';
      } catch {
        action.textContent = '無法完成分析，請檢查模型與背景服務。';
      }
    }

    function render() {
      const {kind, payload, people, group, selected, include} = state;
      const faces = kind === 'faces';
      const pictures = kind === 'visual' || kind === 'copies';
      const bar = element('div', null, 'explore-bar');
      const body = element('div', null, 'explore-body');
      const grid = element('div', null, 'explore-grid');
      content.replaceChildren(bar, body);
      if (history.length) bar.append(button('← 返回', () => {
        controller?.abort();
        state = history.pop();
        if (!state.payload) return load({});
        render();
        content.querySelectorAll('.explore-grid button')[state.focus]?.focus({preventScroll: true});
      }));
      const choices = Object.entries(payload?.choices || {});
      const seed = payload?.selected || selected;
      if (state.thumb || seed) bar.append(image(group?.image || payload?.choices?.[seed] || state.thumb));
      bar.append(element('strong', group?.label || state.title || '目前作品'));
      if (pictures) {
        for (const [key, label] of [['visual', '視覺相似'], ['copies', '重複與近似']]) {
          bar.append(button(label, () => load({kind: key}), kind === key));
        }
      }
      if (faces && seed && !group) {
        bar.append(button('相似人物', () => { state.people = true; render(); }, people),
          button('相關作品', () => { state.people = false; render(); }, !people),
          button('包含同一人', () => load({include: !include}), !!include));
      }
      if (state.error || !payload) {
        body.append(element('p', state.error || '正在尋找相似內容…'));
        return;
      }
      if (choices.length > 1 && !group) {
        const strip = element('div', null, 'explore-strip');
        body.append(element('small', faces ? '選擇搜尋的人臉' : '選擇圖集中的圖片'), strip);
        choices.forEach(([key, url], index) => {
          const pick = button('', () => load({selected: key, people: true}), seed === key);
          pick.setAttribute('aria-label', (faces ? '人臉 ' : '圖片 ') + (index + 1));
          pick.append(image(url));
          strip.append(pick);
        });
        strip.querySelector('[aria-pressed=true]')?.scrollIntoView({block: 'nearest', inline: 'nearest'});
      }
      if (faces && !seed) {
        if (!choices.length && !payload.analyzed) body.append(button('分析此作品', analyze));
        if (!choices.length) body.append(element('p', payload.analyzed
          ? '已分析的畫面中沒有可用的人臉。' : '尚未分析。請先執行 catalog-refresh-face-index 建立 Eagle 人臉索引。'));
        return;
      }
      if (pictures && !payload.analyzed) {
        body.append(button('分析此圖片', analyze), element('p', '尚未建立圖片索引。可執行 catalog-refresh-visual-index 分析整個來源。'));
        return;
      }
      function remember(node) {
        history.push({...state, scroll: body.scrollTop, focus: [...grid.querySelectorAll('button')].indexOf(node)});
      }
      if (faces && people && !group) {
        body.append(element('p', '依長相相似度排列。未確認人物是暫時分組，不會更動人物資料。'));
        for (const person of payload.groups) {
          const card = button('', event => {
            remember(event.currentTarget);
            state = {...state, group: person, thumb: person.image};
            render();
            content.querySelector('.explore-bar button')?.focus();
          });
          card.append(image(person.image), element('strong', person.label), element('small', person.ids.length + ' 個作品'));
          grid.append(card);
        }
      } else {
        for (const item of payload.items) {
          if (group && !group.ids.includes(item.id)) continue;
          const target = item.reader_uri || item.launch_uri;
          if (!target) continue;
          const url = new URL(target, location.origin);
          if (!['http:', 'https:'].includes(url.protocol)) continue;
          const card = element('div');
          const link = element('a');
          if (url.origin === location.origin && /^\/(view|watch|albums)\//.test(url.pathname)) {
            const token = crypto.getRandomValues(new Uint32Array(4)).join('-');
            url.searchParams.set('return_to', current.pathname + current.search + '#explore-' + token);
            link.addEventListener('click', event => {
              if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
              const snapshot = {token, mode, heading: dialog.querySelector('h2').textContent,
                path: current.pathname + current.search, hash: current.hash, top: window.scrollY,
                frames: [...history, {...state, scroll: body.scrollTop}].map(frame)};
              window.history.replaceState({...window.history.state, explore: snapshot}, '');
              try { sessionStorage.setItem(storageKey, JSON.stringify(snapshot)); } catch {}
            });
          }
          link.href = url.href;
          if (url.origin !== location.origin) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
          link.append(image(item.thumbnail_ref), element('strong', item.title));
          if (item.recommendation_reason) link.append(element('small', item.recommendation_reason));
          card.append(link);
          if (pictures) card.append(button('以此圖搜尋', event => {
            remember(event.currentTarget);
            load({id: item.id, title: item.title, thumb: item.thumbnail_ref, selected: ''});
          }));
          grid.append(card);
        }
      }
      body.append(grid.childElementCount ? grid : element('p', '目前範圍內沒有相符的結果。'));
      if (state.scroll) {
        body.scrollTop = state.scroll;
        delete state.scroll;
      }
    }

    async function load(change) {
      controller?.abort();
      controller = new AbortController();
      const {signal} = controller;
      state = {...state, ...change, payload: null, error: ''};
      render();
      const query = new URLSearchParams({mode: mode || 'general'});
      for (const source of current.searchParams.getAll('source')) query.append('source', source);
      const related = state.kind === 'related';
      if (related) {
        query.set('limit', '24');
        if (current.searchParams.has('channel')) query.set('channel', current.searchParams.get('channel'));
      } else {
        query.set('kind', state.kind);
        if (state.selected) query.set('selected', state.selected);
        if (state.include) query.set('include', '1');
      }
      const path = '/api/catalog/items/' + encodeURIComponent(state.id) + '/';
      try {
        const response = await fetch(path + (related ? 'related?' : 'explore?') + query, {signal});
        const data = await response.json();
        if (signal.aborted) return;
        if (!response.ok) throw new Error(data.error || '無法查詢相似內容。');
        state.payload = data;
        state.selected = data.selected;
        if (state.member) {
          state.group = data.groups?.find(group => group.ids.includes(state.member));
          delete state.member;
        }
      } catch (error) {
        if (signal.aborted) return;
        state.error = error.message;
      }
      render();
    }
    if (saved) {
      history.push(...saved.frames.slice(0, -1));
      state = saved.frames.at(-1);
    }
    load({});
  };

  window.addEventListener('pageshow', () => {
    const dialog = document.querySelector('[data-card-dialog]');
    if (!dialog || dialog.open) return;
    let saved = history.state?.explore;
    if (location.hash.startsWith('#explore-')) {
      try { saved = JSON.parse(sessionStorage.getItem(storageKey)); } catch { return; }
      if (!saved || location.hash !== '#explore-' + saved.token) return;
    }
    if (!saved || saved.path !== location.pathname + location.search) return;
    try { sessionStorage.removeItem(storageKey); } catch {}
    history.replaceState({...history.state, explore: null}, '', saved.path + saved.hash);
    dialog.querySelector('h2').textContent = saved.heading;
    dialog.showModal();
    const seed = saved.frames[0];
    window.FlowinoneExplore(dialog, seed.id, seed.kind, saved.mode, seed.title, seed.thumb, saved);
    requestAnimationFrame(() => window.scrollTo(0, saved.top));
  });
})();
