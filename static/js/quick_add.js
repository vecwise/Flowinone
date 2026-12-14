(() => {
  const dialog = document.querySelector('#quick-add');
  const form = dialog.querySelector('form');
  const fields = form.querySelector('fieldset');
  const status = form.querySelector('[role=status]');
  const refresh = form.querySelector('[data-refresh]');
  const submit = form.querySelector('[type=submit]');
  const methods = form.querySelectorAll('[data-method]');
  let method = 'url';

  document.querySelector('[data-quick-add]').addEventListener('click', () => dialog.showModal());
  dialog.querySelector('[data-close]').addEventListener('click', () => dialog.close());
  refresh.addEventListener('click', () => location.reload());
  methods.forEach(button => button.addEventListener('click', () => {
    method = button.dataset.method;
    methods.forEach(option => option.setAttribute('aria-pressed', String(option === button)));
    form.querySelectorAll('[data-panel]').forEach(panel => {
      panel.hidden = panel.dataset.panel !== method;
      panel.querySelectorAll('input, textarea').forEach(input => input.disabled = panel.hidden);
    });
    submit.textContent = {url: '加入收藏', batch: '批次加入', file: '匯入檔案', chrome: '開始同步'}[method];
    status.textContent = '';
  }));

  async function post(endpoint, options) {
    const response = await fetch(endpoint, {method: 'POST', ...options});
    if (!response.ok) throw new Error('無法匯入，請檢查來源與格式後再試。');
    return response.json();
  }

  async function addLines(text, title) {
    const lines = text.split(/\r\n?|\n/).map((url, i) => ({url: url.trim(), line: i + 1})).filter(row => row.url);
    if (!lines.length || lines.length > 100) throw new Error('請輸入 1 到 100 筆網址。');
    const result = {created: 0, duplicates: 0, failed: 0};
    const failures = [];
    for (const [index, {url, line}] of lines.entries()) {
      status.textContent = `正在加入第 ${index + 1} 筆，共 ${lines.length} 筆`;
      try {
        const parsed = new URL(url);
        if (!['http:', 'https:'].includes(parsed.protocol) || url.length > 4096) throw new Error();
        const data = await post(dialog.dataset.create, {
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify({url, title})
        });
        if (data.import.failed) throw new Error();
        result.created += data.import.created;
        result.duplicates += data.import.duplicates;
      } catch {
        failures.push(line);
        result.failed++;
      }
    }
    result.note = failures.length ? '\n請檢查網址或連線後重試第 ' + failures.join('、') + ' 行。' : '';
    return result;
  }

  async function addFile(file) {
    if (file && /\.txt$/i.test(file.name)) return addLines(await file.text(), '');
    const body = new FormData();
    if (file) body.append('file', file);
    return post(dialog.dataset.import, {body});
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (fields.disabled) return;
    const values = new FormData(form);
    fields.disabled = true;
    status.textContent = '正在匯入…';
    try {
      const result = method === 'url' || method === 'batch'
        ? await addLines(values.get(method), values.get('title') || '')
        : await addFile(method === 'file' ? values.get('file') : null);
      const skipped = (result.skipped || 0) + (result.conflicts || 0);
      status.textContent = `新增 ${result.created} 筆，重複 ${result.duplicates} 筆，略過 ${skipped} 筆，失敗 ${result.failed} 筆。` + (result.note || '');
      if (result.created || result.duplicates) refresh.hidden = false;
      if (!result.failed && !skipped) {
        form.querySelector('[data-panel]:not([hidden])').querySelectorAll('input, textarea').forEach(input => input.value = '');
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      fields.disabled = false;
    }
  });
})();
