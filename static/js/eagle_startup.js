(() => {
  'use strict';
  const panel = document.getElementById('eagle-startup');
  const status = panel.querySelector('strong');
  const detail = panel.querySelector('p');
  const progress = panel.querySelector('progress');
  const [pin, later] = panel.querySelectorAll('button');
  const browse = panel.querySelector('a');
  const count = n => Number(n).toLocaleString('zh-TW');
  const show = (message, description = '') => {
    status.textContent = message;
    detail.textContent = description;
    detail.hidden = !description;
    panel.hidden = false;
  };
  async function request(path, options) {
    const response = await fetch('/api/catalog/' + path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '請稍後重試');
    return data;
  }
  function failure(error) {
    progress.hidden = true;
    show('無法確認 Eagle 同步狀態', error.message);
  }
  async function follow(started) {
    const {sources, active_jobs} = await request('sync/status');
    const job = active_jobs.find(j => j.payload?.sources?.includes('eagle'));
    const sync = sources.eagle || {};
    if (job) {
      const running = job.status === 'running' && sync.status === 'syncing';
      const message = job.status === 'retry' ? 'Eagle 等待重試' :
        running ? 'Eagle 同步中' : 'Eagle 同步已排隊';
      progress.hidden = false;
      if (running && sync.total) {
        progress.max = sync.total;
        progress.value = sync.processed || 0;
      } else progress.removeAttribute('value');
      show(message, running && sync.total ?
        count(progress.value) + ' / ' + count(sync.total) + ' 筆' : job.error_message || '');
      setTimeout(() => follow(true).catch(failure), 2000);
      return;
    }
    progress.hidden = true;
    if (sync.status === 'complete') {
      if (started) {
        show('Eagle 同步完成，已索引 ' + count(sync.item_count) + ' 筆');
        browse.hidden = false;
      }
    } else {
      show(sync.status === 'failed' ? 'Eagle 同步失敗' : 'Eagle 尚未完成同步',
           sync.error || '請確認 Worker 正在執行，或前往來源與同步重試。');
    }
  }
  async function start() {
    const info = await request('eagle/library?startup=1');
    if (info.state === 'different' || info.state === 'unavailable') {
      if (!document.querySelector('[data-eagle-unavailable]')) {
        show(info.state === 'different' ? '請切回 Eagle 主要庫' : 'Eagle 尚未連線',
             '其他來源仍可使用。開啟 Eagle 後請重新整理。');
      }
      return;
    }
    if (['nsfw', 'general'].includes(info.mode)) {
      browse.href += '&mode=' + info.mode;
      browse.textContent += info.mode === 'nsfw' ? '（NSFW）' : '（General）';
    }
    if (info.state === 'active') return follow(false);
    const {identity, name, path} = info.current;
    if (sessionStorage.getItem('eagle-later') === identity) return;
    show('偵測到 Eagle 資源庫「' + (name || identity) + '」 · ' + count(info.total) + ' 筆素材',
         (path || identity) + '　請確認這是要同步的主要庫。');
    pin.hidden = later.hidden = false;
    later.onclick = () => {
      sessionStorage.setItem('eagle-later', identity);
      panel.hidden = true;
    };
    pin.onclick = async () => {
      pin.hidden = later.hidden = true;
      show('正在確認 Eagle 主要庫…');
      try {
        const result = await request('eagle/primary', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({identity}),
        });
        if (!result.allowed) return show('請確認 Eagle 目前開啟的是主要庫。');
        await follow(true);
      } catch (error) { failure(error); }
    };
  }
  start().catch(failure);
})();
