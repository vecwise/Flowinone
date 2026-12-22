(function initializeNavigatorDetail(global) {
  'use strict';

  function relatedReason(item) {
    return item.recommendation_reason || '相關內容';
  }

  function createNavigatorDetail(root = global.document) {
    const dialog = root?.querySelector('[data-gallery-detail]');
    const page = root?.querySelector('[data-navigator-query-payload]');
    if (!dialog || !page) return null;

    const albumSearchUrl = page.dataset.albumSearchUrl;
    function detailScope() {
      const query = JSON.parse(page.dataset.navigatorQueryPayload || '{}');
      const params = new URLSearchParams();
      if (query.mode) params.set('mode', query.mode);
      if (query.channel) params.set('channel', query.channel);
      if (query.album_reading) {
        params.set('album_reading', '1');
      }
      if (query.album_reading || query.target?.startsWith('collection:topic-')) params.set('target', query.target);
      (query.sources || []).forEach((source) => params.append('source', source));
      if (query.bookmark_group) params.set('bookmark_group', query.bookmark_group);
      if (query.folder) params.set('folder', query.folder);
      if (query.archive === 'archived') params.set('archive', 'archived');
      const itemSuffix = params.toString() ? `?${params}` : '';
      const relatedParams = new URLSearchParams(params);
      ['q', 'scope', 'type', 'media', 'target', 'tag_mode', 'site_domain', 'copy_status', 'duration_min', 'duration_max', 'added_from', 'added_to'].forEach((key) => {
        if (query[key] !== null && query[key] !== undefined && query[key] !== '') {
          relatedParams.set(key, query[key]);
        }
      });
      (query.tags || []).forEach((tag) => relatedParams.append('tags', tag));
      (query.attribute || []).forEach((value) => relatedParams.append('attribute', value));
      if (query.attribute_scope) relatedParams.set('attribute_scope', query.attribute_scope);
      if (query.country_mode) relatedParams.set('country_mode', query.country_mode);
      if (query.favorite) relatedParams.set('favorite', '1');
      if (query.unviewed) relatedParams.set('unviewed', '1');
      const careerPreview = query.target === 'collection:career' && query.mode === 'general';
      if (careerPreview) {
        relatedParams.set('surface', 'career-preview');
        if (query.presentation) relatedParams.set('presentation', query.presentation);
      }
      const relatedSuffix = relatedParams.toString() ? `?${relatedParams}` : '';
      return {query, itemSuffix, relatedSuffix, careerPreview};
    }
    let {query, itemSuffix, relatedSuffix, careerPreview} = detailScope();
    root.addEventListener?.('flowinone:results-replaced', () => {
      ({query, itemSuffix, relatedSuffix, careerPreview} = detailScope());
    });
    const status = dialog.querySelector('[data-gallery-detail-status]');
    const content = dialog.querySelector('[data-gallery-detail-content]');
    const image = dialog.querySelector('[data-gallery-detail-image]');
    const video = dialog.querySelector('[data-gallery-detail-video]');
    const source = dialog.querySelector('[data-gallery-detail-source]');
    const folder = dialog.querySelector('[data-gallery-detail-folder]');
    const title = dialog.querySelector('[data-gallery-detail-title]');
    const description = dialog.querySelector('[data-gallery-detail-description]');
    const classification = dialog.querySelector('[data-gallery-detail-classification]');
    const classificationEdit = dialog.querySelector('[data-gallery-classification-edit]');
    const management = dialog.querySelector('[data-gallery-detail-management]');
    const tags = dialog.querySelector('[data-gallery-detail-tags]');
    const people = dialog.querySelector('[data-gallery-detail-people]');
    const peopleGroup = dialog.querySelector('[data-gallery-detail-people-group]');
    const folders = dialog.querySelector('[data-gallery-detail-folders]');
    const foldersGroup = dialog.querySelector('[data-gallery-detail-folders-group]');
    const launch = dialog.querySelector('[data-gallery-detail-launch]');
    const read = dialog.querySelector('[data-gallery-detail-read]');
    const bookmarkMedia = dialog.querySelector('[data-gallery-detail-bookmark-media]');
    const related = dialog.querySelector('[data-gallery-detail-related]');
    const topicSection = dialog.querySelector('[data-gallery-topic-collections]');
    const relatedHint = dialog.querySelector('[data-gallery-related-hint]');
    if (careerPreview && relatedHint) relatedHint.textContent = '依目前搜尋與收藏主題，找同集合的資料。';
    const back = dialog.querySelector('[data-gallery-detail-back]');
    const close = dialog.querySelector('[data-gallery-detail-close]');
    let activeId = null;
    let imageReader = false;
    let sequence = 0;
    let returnFocus = null;
    const trail = [];

    const filterUrl = (key, value) => {
      const url = new URL(albumSearchUrl || global.location.href, global.location.href);
      url.searchParams.delete('cursor');
      url.searchParams.delete('view');
      if (key === 'tags') {
        url.searchParams.delete('folder');
        url.searchParams.set('tags', value);
      } else {
        url.searchParams.set('folder', value);
        url.searchParams.delete('source');
        url.searchParams.append('source', 'bookmarks');
      }
      return `${url.pathname}${url.search}`;
    };

    const renderTargets = (container, entries) => {
      if (!container) return;
      container.replaceChildren();
      entries.forEach((entry) => {
        const chip = root.createElement('a');
        chip.textContent = entry.label;
        const destination = new URL(entry.url, global.location.href);
        const current = new URL(global.location.href);
        // Enter another set with its own membership; carry only display choices.
        ['shape', 'names'].forEach((key) => {
          if (current.searchParams.has(key)) destination.searchParams.set(key, current.searchParams.get(key));
        });
        chip.href = destination.pathname + destination.search;
        container.append(chip);
      });
    };

    const requestJson = async (url) => {
      const response = await global.fetch(url);
      if (!response.ok) throw new Error('無法載入素材詳情');
      return response.json();
    };
    const postView = (id) => {
      void global.fetch(`/api/catalog/items/${encodeURIComponent(id)}/events`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({event_type: 'view'}),
      }).catch(() => {});
    };

    const careerCard = (item, previewButton) => {
      const card = root.createElement('div');
      card.className = 'navigator-career-card';
      card.dataset.careerRecommendation = item.id;
      const actions = root.createElement('div');
      actions.className = 'navigator-career-actions';
      actions.setAttribute('role', 'group');
      actions.setAttribute('aria-label', `${item.title}的推薦操作`);
      const status = root.createElement('div');
      status.className = 'navigator-career-status';
      status.setAttribute('role', 'status');
      card.append(previewButton, actions);

      const addAction = (label) => {
        const button = root.createElement('button');
        button.type = 'button';
        button.textContent = label;
        actions.append(button);
        return button;
      };

      if (/^https?:\/\//i.test(item.original_uri || '')) {
        const copy = addAction('複製 Markdown 連結');
        const title = item.title.replace(/\s+/g, ' ').replace(/[\\\[\]`*_<>]/g, '\\$&');
        const address = item.original_uri.replace(/[<>\s\\]/g, encodeURIComponent);
        const markdown = `[${title}](<${address}>)`;
        const field = root.createElement('input');
        field.type = 'text';
        field.readOnly = true;
        field.hidden = true;
        field.value = markdown;
        field.setAttribute('aria-label', 'Markdown 連結');
        card.append(field);
        copy.addEventListener('click', async () => {
          try {
            await global.navigator.clipboard.writeText(markdown);
            field.hidden = true;
            status.textContent = '已複製 Markdown 連結。';
          } catch (_) {
            if (!card.isConnected) return;
            field.hidden = false;
            field.focus();
            field.select();
            status.textContent = '連結已選取，請按 ⌘C 或 Ctrl+C 複製。';
          }
        });
      }

      let pending = false;
      let feedback = item.career_feedback;
      const feedbackButtons = [
        ['helpful', addAction('有幫助')],
        ['irrelevant', addAction('不相關')],
      ];
      for (const [value, button] of feedbackButtons) {
        button.setAttribute('aria-pressed', String(feedback === value));
        button.addEventListener('click', async () => {
          if (pending || feedback === value) return;
          pending = true;
          feedbackButtons.forEach(([, control]) => control.setAttribute('aria-disabled', 'true'));
          status.textContent = '正在儲存回饋…';
          try {
            const response = await global.fetch('/api/catalog/career-recommendation-feedback', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({token: item.career_feedback_token, feedback: value}),
            });
            if (!response.ok) {
              const error = await response.json().catch(() => ({}));
              throw new Error(error.error || '無法儲存回饋，請再試一次。');
            }
            feedback = value;
            feedbackButtons.forEach(([choice, control]) => control.setAttribute('aria-pressed', String(choice === value)));
            status.textContent = `已標記為「${button.textContent}」。`;
          } catch (error) {
            status.textContent = error instanceof TypeError ? '無法儲存回饋，請再試一次。' : error.message;
          } finally {
            pending = false;
            feedbackButtons.forEach(([, control]) => control.removeAttribute('aria-disabled'));
          }
        });
      }
      card.append(status);
      return card;
    };

    const renderRelated = (items) => {
      related.replaceChildren();
      if (!items.length) {
        const empty = root.createElement('p');
        empty.textContent = '目前條件下沒有相關內容。可調整篩選，或返回收藏繼續逛。';
        related.append(empty);
        return;
      }
      items.forEach((item) => {
        const button = root.createElement(item.is_eagle_album ? 'a' : 'button');
        if (item.is_eagle_album) button.href = item.launch_uri;
        else button.type = 'button';
        button.className = 'navigator-detail-related-item';
        const thumb = root.createElement('img');
        thumb.src = item.thumbnail_ref || '/static/default_thumbnail.svg';
        thumb.alt = '';
        thumb.loading = 'lazy';
        const label = root.createElement('span');
        const name = root.createElement('strong');
        name.textContent = item.title;
        const hint = root.createElement('small');
        hint.textContent = relatedReason(item);
        label.append(name, hint);
        button.append(thumb, label);
        if (!item.is_eagle_album) button.addEventListener('click', () => {
          trail.push(activeId);
          void load(item.id, true);
        });
        related.append(item.career_feedback_token ? careerCard(item, button) : button);
      });
    };

    const renderItem = (item) => {
      imageReader = item.item_type === 'image' && item.launch_source === 'eagle';
      const thumbnail = item.thumbnail_ref || '/static/default_thumbnail.svg';
      const original = item.item_type === 'image' && item.media_uri;
      image.onerror = original ? () => {
        image.onerror = null;
        image.src = thumbnail;
      } : null;
      image.src = original || thumbnail;
      image.alt = item.title;
      const playable = item.item_type === 'video' && Boolean(item.playback_uri);
      image.hidden = playable;
      video.hidden = !playable;
      if (playable) {
        video.poster = thumbnail;
        if (global.CustomEvent && global.dispatchEvent) global.dispatchEvent(new global.CustomEvent('flowinone:video-reader', {detail: {
          video, config: {item_id: item.id, query, context: query},
        }}));
        video.src = item.playback_uri;
      }
      const typeLabels = {image: '圖片', video: '影片', bookmark: '網頁', web_page: '網頁', article: '文章', pdf: 'PDF', album: '漫畫／圖集', github: 'GitHub', file: '檔案', folder: '資料夾', unknown: '其他'};
      source.textContent = [item.launch_source_label, typeLabels[item.item_type] || '收藏', item.site_domain].filter(Boolean).join(' · ');
      folder.hidden = item.launch_source !== 'bookmarks' || !item.folder_path;
      if (!folder.hidden) {
        folder.textContent = `資料夾：${item.folder_path}`;
        folder.href = filterUrl('folder', item.folder_path);
      }
      title.textContent = item.title;
      const clues = dialog.querySelector('[data-preview-clues]');
      if (clues) {
        clues.replaceChildren();
        const card = root.getElementById('item-' + item.id);
        const info = card?.querySelector('[data-card-info]');
        if (info) {
          const copy = info.cloneNode(true);
          copy.querySelectorAll('.gallery-tags, .gallery-card-context').forEach(node => node.remove());
          if (item.description) copy.querySelector('[data-preview-description]')?.remove();
          copy.hidden = false;
          clues.append(copy);
        }
      }
      description.textContent = item.description || '';
      description.hidden = !item.description;
      if (management) management.open = false;
      if (classificationEdit) classificationEdit.href = `/library/items/${encodeURIComponent(item.id)}/`;
      if (classification) {
        classification.replaceChildren();
        const info = item.classification || {};
        Object.entries(info.fields || {}).forEach(([key, field]) => {
          const paragraph = root.createElement('p');
          const origin = info.inherited?.[key] ? '繼承自 album' : info.own?.[key] ? (field.user_override ? '人工覆寫' : '來源資料') : '全體共同';
          paragraph.textContent = `${field.label} · ${origin}：${field.conflict ? '混合／來源衝突：' : ''}${field.values.join('、') || '未設定'}`;
          classification.append(paragraph);
        });
        if (item.item_type === 'album') {
          const paragraph = root.createElement('p');
          paragraph.textContent = `共同標籤：${(info.tags?.common || []).join('、') || '無'}；成員標籤：${(info.tags?.members || []).map((tag) => `${tag.name} ${tag.count}／${tag.total}`).join('、') || '無'}`;
          classification.append(paragraph);
        }
      }
      tags.replaceChildren();
      (item.tags || []).slice(0, 12).forEach((tag) => {
        const chip = root.createElement('a');
        chip.textContent = tag;
        chip.href = filterUrl('tags', tag);
        tags.append(chip);
      });
      const targets = item.browse_targets || [];
      if (item.browse_targets && !albumSearchUrl) renderTargets(tags, targets.filter((entry) => entry.kind === 'tag' && (item.item_type !== 'album' || (item.tags || []).includes(entry.label))));
      const personTargets = targets.filter((entry) => entry.kind === 'person');
      const folderTargets = targets.filter((entry) => entry.kind === 'eagle_folder');
      renderTargets(people, personTargets);
      renderTargets(folders, folderTargets);
      if (peopleGroup) peopleGroup.hidden = !personTargets.length;
      if (foldersGroup) foldersGroup.hidden = !folderTargets.length;
      const reader = item.reader_uri || item.launch_uri;
      launch.hidden = !reader;
      if (reader) {
        if (/^\/(view|watch|albums|resources|image|video|EAGLE_image|EAGLE_video)\//.test(reader)) {
          const destination = new URL(reader, global.location.href);
          const current = new URL(global.location.href);
          destination.searchParams.set('return_to', current.pathname + current.search);
          launch.href = destination.pathname + destination.search;
        } else {
          launch.href = reader;
        }
      }
      if (item.target_blank) {
        launch.target = '_blank';
        launch.rel = 'noopener noreferrer';
      } else {
        launch.removeAttribute('target');
        launch.removeAttribute('rel');
      }
      if (read) {
        read.hidden = !item.resource_detail_uri || item.resource_detail_uri === item.launch_uri;
        if (!read.hidden) {
          const destination = new URL(item.resource_detail_uri, global.location.href);
          const current = new URL(global.location.href);
          destination.searchParams.set('return_to', current.pathname + current.search);
          read.href = destination.pathname + destination.search;
        }
      }
      const download = dialog.querySelector("[data-preview-download]");
      if (download) {
        download.hidden = !item.has_bookmark_origin || Boolean(item.download_reserved);
        download.dataset.downloadBookmark = item.id;
      }
      if (bookmarkMedia) {
        const current = new URL(global.location.href);
        const links = (item.bookmark_media_links || []).map((entry) => {
          const destination = new URL(entry.url, current);
          destination.searchParams.set('return_to', current.pathname + current.search + current.hash);
          if (current.searchParams.has('ui')) destination.searchParams.set('ui', current.searchParams.get('ui'));
          const link = root.createElement('a');
          link.className = 'action-button';
          link.dataset.bookmarkMediaLink = '';
          link.textContent = entry.label;
          link.href = destination.pathname + destination.search;
          return link;
        });
        bookmarkMedia.replaceChildren(...links);
        bookmarkMedia.hidden = !links.length;
      }
      if (topicSection) {
        const entries = item.topic_collections || [];
        topicSection.hidden = !entries.length;
        topicSection.querySelector('ul').replaceChildren(...entries.map(entry => {
          const row = root.createElement('li');
          const link = root.createElement('a');
          link.className = 'topic-collection-card';
          link.dataset.topicCollection = entry.id;
          link.href = entry.url;
          const cover = root.createElement('img');
          cover.src = entry.cover;
          cover.alt = '';
          cover.width = 160;
          cover.height = 90;
          cover.loading = 'lazy';
          const copy = root.createElement('span');
          const label = root.createElement('strong');
          label.textContent = entry.label;
          const count = root.createElement('span');
          count.className = 'topic-collection-count';
          count.textContent = entry.count_label;
          const reason = root.createElement('small');
          reason.textContent = entry.reason;
          copy.append(label, count, reason);
          link.append(cover, copy);
          row.append(link);
          return row;
        }));
      }
      back.hidden = trail.length === 0;
      content.hidden = false;
    };

    async function load(id, recordView = false) {
      const current = ++sequence;
      activeId = id;
      video.pause?.();
      video.removeAttribute('src');
      video.hidden = true;
      status.textContent = '正在載入素材…';
      content.hidden = true;
      back.hidden = trail.length === 0;
      try {
        const item = await requestJson(`/api/catalog/items/${encodeURIComponent(id)}${itemSuffix}`);
        if (current !== sequence) return;
        renderItem(item);
        status.textContent = '';
        related.textContent = '正在尋找相關內容…';
        if (recordView) postView(id);
        try {
          const result = await requestJson(`/api/catalog/items/${encodeURIComponent(id)}/related${relatedSuffix}`);
          if (current === sequence) renderRelated(result.items || []);
        } catch (_) {
          if (current === sequence) related.textContent = '暫時無法載入相關內容。';
        }
      } catch (_) {
        if (current === sequence) status.textContent = '無法載入詳情，請關閉後直接開啟來源。';
      }
    }

    root.addEventListener?.('flowinone:tags-saved', () => {
      if (dialog.open && activeId) void load(activeId);
    });
    const boundLinks = new WeakSet();
    const bindLinks = (scope) => scope.querySelectorAll('[data-gallery-detail-open], [data-card-preview]').forEach((link) => {
      if (boundLinks.has(link)) return;
      boundLinks.add(link);
      link.addEventListener('click', (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const item = link.closest('[data-navigator-item]');
        if (!item) return;
        event.preventDefault();
        const menu = link.dataset.cardPreview !== undefined ? link.closest('details.gallery-card-more') : null;
        returnFocus = menu?.querySelector('summary') || link;
        if (menu) menu.open = false;
        const pageScroll = global.scrollY;
        trail.length = 0;
        if (typeof dialog.showModal === 'function') dialog.showModal();
        else dialog.setAttribute('open', '');
        close.focus({preventScroll: true});
        // Opening/focusing a native dialog can move the document behind it.
        if (global.scrollY !== pageScroll) global.scrollTo?.({top: pageScroll, behavior: 'instant'});
        void load(item.dataset.navigatorItem);
      });
    });
    bindLinks(root);
    root.addEventListener?.('flowinone:items-added', ({detail}) => detail.cards.forEach(bindLinks));
    back.addEventListener('click', () => {
      const previous = trail.pop();
      if (previous) void load(previous);
    });
    close.addEventListener('click', () => {
      if (typeof dialog.close === 'function') dialog.close();
      else {
        dialog.removeAttribute('open');
        returnFocus?.focus({preventScroll: true});
      }
    });
    dialog.addEventListener('close', () => {
      sequence += 1;
      activeId = null;
      video.pause?.();
      video.removeAttribute('src');
      returnFocus?.focus({preventScroll: true});
    });
    const postOpen = () => {
      if (!activeId) return;
      void global.fetch(`/api/catalog/items/${encodeURIComponent(activeId)}/events`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({event_type: 'open'}),
      }).catch(() => {});
    };
    launch.addEventListener('click', () => { if (!imageReader) postOpen(); });
    read?.addEventListener('click', postOpen);
    return {load};
  }

  global.FlowinoneNavigatorDetail = {createNavigatorDetail};
  if (global.document) global.FlowinoneNavigatorDetail.controller = createNavigatorDetail();
}(window));
