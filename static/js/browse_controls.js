document.addEventListener('DOMContentLoaded', () => {
  const grid = document.querySelector('[data-gallery-view]');
  const search = document.querySelector('[data-browse-filter]');
  const sort = document.querySelector('[data-browse-sort]');
  if (!grid) return;
  const folders = document.querySelector('[data-eagle-children]');
  const groups = [folders, grid].filter(Boolean);
  const types = document.querySelectorAll('[data-eagle-type]');
  let type = 'all';
  let direction;
  function filterCards() {
    const term = search.value.trim().toLocaleLowerCase();
    for (const group of groups) {
      let visible = 0;
      for (const card of group.children) {
        card.hidden = (group === grid && type !== 'all' && type !== card.dataset.cardType)
          || !card.textContent.toLocaleLowerCase().includes(term);
        if (!card.hidden) visible += 1;
      }
      if (group === folders) folders.parentElement.hidden = !visible;
      else {
        const empty = document.querySelector('[data-browse-empty]');
        if (empty) empty.hidden = visible > 0 || !grid.children.length;
      }
    }
  }
  search?.addEventListener('input', filterCards);
  types.forEach(button => button.addEventListener('click', () => {
    type = button.dataset.eagleType;
    types.forEach(option => option.setAttribute('aria-pressed', String(option === button)));
    filterCards();
  }));
  function sortCards() {
    for (const group of groups) {
      [...group.children].sort((a, b) => direction === 'asc'
        ? a.dataset.name.localeCompare(b.dataset.name) : b.dataset.name.localeCompare(a.dataset.name))
        .forEach((card) => group.appendChild(card));
    }
  }
  sort?.addEventListener('click', () => {
    direction = sort.dataset.direction === 'asc' ? 'asc' : 'desc';
    sortCards();
    sort.dataset.direction = direction === 'asc' ? 'desc' : 'asc';
    sort.textContent = direction === 'asc' ? '名稱 A → Z' : '名稱 Z → A';
  });
  if (types.length) document.addEventListener('flowinone:items-added', () => {
    if (direction) sortCards();
    if (type !== 'all') filterCards();
  });
  document.querySelectorAll('[data-copy-folder]').forEach(button => {
    button.addEventListener('click', async () => {
      const status = document.querySelector('[data-copy-result]');
      try {
        await navigator.clipboard.writeText(button.dataset.copyFolder);
        status.textContent = '已複製';
      } catch {
        status.textContent = '請手動複製 ' + button.dataset.copyFolder;
      }
    });
  });
});
