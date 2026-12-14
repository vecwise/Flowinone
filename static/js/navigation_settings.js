(() => {
  const dialog = document.querySelector('#nav-editor');
  const form = dialog.querySelector('form');
  const rows = JSON.parse(document.querySelector('#nav-data').textContent);
  const music = form.querySelector('#use-music');
  const group = form.elements.group;
  const target = form.elements.target;
  const syncGroup = () => {
    form.querySelector('[data-bookmark-fields]').hidden = Boolean(target.value);
    group.disabled = music.checked;
  };
  target.onchange = () => {
    if (target.value) {
      music.checked = false;
      group.value = '';
      const key = target.value.startsWith('eagle_tree:') ? 'eagle' : 'local';
      form.querySelector('[name=source][value=' + key + ']').checked = true;
    }
    syncGroup();
  };
  music.onchange = syncGroup;
  document.querySelectorAll('[data-edit]').forEach(button => {
    button.onclick = () => {
      const row = rows.find(item => item.key === button.dataset.edit);
      for (const field of form.elements) {
        if (!field.name || field.name === 'csrf_token' || field.name === 'action') continue;
        if (field.name === 'source') field.checked = row.sources.includes(field.value);
        else if (field.type === 'checkbox') field.checked = row[field.name];
        else field.value = row[field.name] ?? '';
      }
      music.checked = row.group === '@music';
      if (music.checked) group.value = '';
      syncGroup();
      dialog.querySelector('h2').textContent = row.key ? '編輯導覽入口' : '新增入口';
      dialog.querySelector('[value=remove]').hidden = !row.key.startsWith('custom-');
      dialog.querySelector('#nav-save').value = row.key ? 'edit' : 'add';
      dialog.showModal();
    };
  });
  form.querySelector('[data-cancel]').onclick = () => dialog.close();
  form.addEventListener('formdata', event => {
    if (music.checked) event.formData.set('group', '@music');
  });
  form.onsubmit = event => {
    if (event.submitter?.value === 'remove') return confirm('移除此導覽入口？收藏內容會保留。');
    if (!form.querySelector('[name=source]:checked')) {
      alert('請至少選擇一個來源。');
      return false;
    }
  };
  const list = document.querySelector('#nav-rows');
  let drag;
  list.ondragstart = event => {
    drag = event.target.closest('[data-key]');
    if (drag) event.dataTransfer.setData('text/plain', drag.dataset.key);
  };
  list.ondragover = event => {
    if (!drag) return;
    event.preventDefault();
    const target = event.target.closest('[data-key]');
    if (target && target !== drag) {
      if (target.offsetTop > drag.offsetTop) target.after(drag);
      else target.before(drag);
    }
  };
  list.ondrop = event => event.preventDefault();
  list.ondragend = () => { drag = null; };
  list.onclick = event => {
    const button = event.target.closest('[data-step]');
    if (!button) return;
    const row = button.closest('[data-key]');
    if (button.dataset.step === '1') row.nextElementSibling?.after(row);
    else row.previousElementSibling?.before(row);
    button.focus();
  };
  document.querySelector('#nav-order').onsubmit = event => event.submitter.value !== 'restore'
    || confirm('還原所有預設入口及順序？自訂入口會移除，收藏內容會保留。');
})();
