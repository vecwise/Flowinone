(function (global) {
  'use strict';
  function createPreferenceControls(root = global.document) {
    const page = root.querySelector('[data-navigator-query-payload]');
    if (!page) return null;
    root.addEventListener('click', async (event) => {
      const button = event.target.closest('[data-preference-value]');
      if (!button || button.disabled) return;
      const query = JSON.parse(page.dataset.navigatorQueryPayload);
      const group = button.closest('[data-preference-controls]');
      const item = button.closest('[data-navigator-item]');
      if (!group || !item) return;
      const controls = [...group.querySelectorAll('button')];
      const status = group.querySelector('[data-preference-status]');
      const value = group.dataset.preferenceCurrent === button.dataset.preferenceValue ? 'none' : button.dataset.preferenceValue;
      controls.forEach(control => { control.disabled = true; });
      status.textContent = '正在儲存偏好…';
      try {
        const url = new URL(`/api/catalog/items/${item.dataset.navigatorItem}/preference`, global.location.origin);
        url.searchParams.set('mode', group.dataset.preferenceMode);
        if (query.channel) url.searchParams.set('channel', query.channel);
        (query.sources || []).forEach(source => url.searchParams.append('source', source));
        if (query.bookmark_group) url.searchParams.set('bookmark_group', query.bookmark_group);
        if (query.folder) url.searchParams.set('folder', query.folder);
        if (query.archive) url.searchParams.set('archive', query.archive);
        const response = await global.fetch(url.href, {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({mode: group.dataset.preferenceMode, value})});
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || '無法儲存偏好，請重試。');
        group.dataset.preferenceCurrent = result.value;
        controls.forEach(control => control.setAttribute('aria-pressed', String(control.dataset.preferenceValue === result.value)));
        status.textContent = result.value === 'none' ? '已取消這筆偏好回饋。' : '已儲存到這個模式的偏好。';
        const summary = root.querySelector('[data-preference-summary]');
        if (summary) summary.textContent = result.profile.count
          ? `已累積 ${result.profile.count} 筆回饋，依喜歡／少看的標籤與標題線索排序。`
          : '尚無回饋，先依最近加入排列；可用下方「喜歡這類／少看這類」開始。';
        const reapply = root.querySelector('[data-preference-reapply]');
        if (reapply) {
          const target = new URL(global.location.href);
          ['cursor', 'context', 'resume_scroll'].forEach(key => target.searchParams.delete(key));
          target.searchParams.set('resume_scroll', '0');
          target.hash = '';
          reapply.href = target.href;
          reapply.hidden = false;
          status.textContent += ' 按「重新套用排序」更新結果。';
        }
      } catch (error) {
        status.textContent = error.message || '無法儲存偏好，請重試。';
      } finally {
        controls.forEach(control => { control.disabled = false; });
      }
    });
    return {mode: JSON.parse(page.dataset.navigatorQueryPayload).mode};
  }
  global.FlowinonePreferences = {createPreferenceControls};
  if (global.document) createPreferenceControls();
}(window));
