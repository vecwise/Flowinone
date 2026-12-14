window.FlowinoneSidebar.mount = function mount(url, refresh, shortcuts) {
  'use strict';
  const global = window;
  const root = global.document;
  const expansionKey = 'flowinone-folder-expansion:' + root.body.dataset.browseMode;
  const sidebar = root?.querySelector('.workbench-sidebar');
  if (!sidebar) return;
  let saved = {};
  try { saved = JSON.parse(global.sessionStorage.getItem(expansionKey) || '{}'); } catch (_) {}
  if (!saved || typeof saved !== 'object' || Array.isArray(saved)) saved = {};
  const search = sidebar.querySelector('[data-workbench-folder-search]');
  let beforeSearch = null;
  const branches = () => [...sidebar.querySelectorAll('[data-folder-branch]')];
  function filter() {
    const needle = search?.value.trim().toLocaleLowerCase() || '';
    if (needle && !beforeSearch) beforeSearch = new Map(branches().map(branch => [branch,branch.open]));
    let matches = 0;
    [...sidebar.querySelectorAll('[data-folder-node]')].reverse().forEach(node => {
      const match = !needle || node.dataset.folderSearch.includes(needle)
        || [...node.querySelectorAll('[data-folder-node]')].some(child => !child.hidden);
      node.hidden = !match;
      if (match) matches++;
    });
    branches().forEach(branch => { branch.open = needle ? !branch.parentNode.hidden : beforeSearch?.get(branch) ?? branch.open; });
    if (!needle) beforeSearch = null;
    sidebar.querySelector('[data-workbench-folder-empty]').hidden = !needle || matches > 0;
  }
  function render(node) {
    const outer = root.createElement('div'); outer.className='workbench-folder-node';
    outer.dataset.folderNode=''; outer.dataset.folderKey=node.key; outer.dataset.folderSearch=node.search;
    const link=root.createElement('a'); link.className='workbench-folder-link'; link.href=node.url;
    link.title=node.display_path || node.path || node.name;
    if(node.active) link.setAttribute('aria-current','page');
    const name=root.createElement('span'); name.textContent=node.name;
    const count=root.createElement('small'); count.textContent=node.count; link.append(name,count);
    if (node.children.length || node.load_url) {
      const branch=root.createElement('details'); branch.dataset.folderBranch='';
      branch.open=Boolean(node.expanded);
      if(node.load_url) branch.dataset.folderLoad=node.load_url;
      const summary=root.createElement('summary'); summary.append(link);
      const children=root.createElement('div'); children.className='workbench-folder-children';
      node.children.forEach(child=>children.append(render(child)));
      branch.append(summary,children); outer.append(branch);
    } else outer.append(link);
    return outer;
  }
  async function load(branch) {
    if (!branch.open || !branch.dataset.folderLoad || branch.dataset.loaded || branch.dataset.loading
      || search?.value) return;
    branch.dataset.loading='1'; branch.setAttribute('aria-busy','true');
    const content=branch.querySelector(':scope > .workbench-folder-children');
    try {
      const response=await global.fetch(branch.dataset.folderLoad), data=await response.json();
      if(!response.ok) throw new Error(data.error || '無法載入資料夾');
      content.replaceChildren(...data.nodes.map(render));
      if (!data.nodes.length) {const empty=root.createElement('p');empty.className='workbench-sidebar-note';empty.textContent='沒有子資料夾';content.append(empty);}
      branch.dataset.loaded='1'; bind(content); refresh();
    } catch(error) {
      let message=content.querySelector('[data-folder-error]');
      if(!message){message=root.createElement('p');message.dataset.folderError='';message.className='workbench-sidebar-note';content.append(message);}
      message.textContent=`${error.message}；收合後再展開可重試。`;
    } finally {delete branch.dataset.loading;branch.removeAttribute('aria-busy');}
  }
  function bind(scope) {
    scope.querySelectorAll('[data-folder-branch]').forEach(branch=>{
      if(branch.dataset.bound) return;
      branch.dataset.bound='1'; const key=branch.parentNode.dataset.folderKey;
      if (!branch.parentNode.querySelector('[aria-current]') && Object.hasOwn(saved,key)) branch.open=saved[key];
      branch.addEventListener('toggle',()=>{
        if(!search?.value) {
          saved[key]=branch.open;
          try{global.sessionStorage.setItem(expansionKey,JSON.stringify(saved));}catch(_){}
        }
        void load(branch);
      });
      void load(branch);
    });
  }
  const eager = [...sidebar.querySelectorAll('[data-folder-section]')];
  for (const section of eager) {
    const key = 'section:' + section.dataset.folderSection;
    if (!section.querySelector('[aria-current]') && Object.hasOwn(saved, key)) section.open = saved[key];
    section.addEventListener('toggle', () => {
      if (search?.value) return;
      saved[key] = section.open;
      try { global.sessionStorage.setItem(expansionKey, JSON.stringify(saved)); } catch {}
    });
  }
  const deferred = [...sidebar.querySelectorAll('[data-workbench-folder-section]')];
  function fetchFragment(fragment) {
    return global.fetch(url, {headers: {'X-Flowinone-Fragment': fragment}});
  }
  async function loadSection(section) {
    if (!section.open || section.dataset.loaded || section.dataset.loading) return;
    const content = section.querySelector('[data-workbench-folder-content]');
    section.dataset.loading = '1';
    section.setAttribute('aria-busy', 'true');
    content.textContent = '載入資料夾…';
    try {
      const response = await fetchFragment('sidebar-' + section.dataset.workbenchFolderSection);
      if (!response.ok) throw new Error();
      const fragment = root.createElement('template');
      fragment.innerHTML = await response.text();
      const rendered = fragment.content.querySelector('[data-folder-section]');
      if (!rendered) throw new Error();
      rendered.querySelector('.workbench-folders-heading').remove();
      content.replaceChildren(...rendered.childNodes);
      section.dataset.loaded = '1';
      bind(content); refresh();
      if (search?.value) filter();
    } catch (_) {
      content.textContent = '無法載入資料夾。收合後再展開可重試。';
    } finally {
      delete section.dataset.loading;
      section.removeAttribute('aria-busy');
    }
  }
  deferred.forEach(section => {
    const source = section.dataset.workbenchFolderSection;
    const key = 'section:' + source;
    if (saved[key] || shortcuts.some(id => id.startsWith(source)) ||
        (source === 'eagle' && document.querySelector('#app-sidebar').dataset.folderId)) section.open = true;
    section.addEventListener('toggle', () => {
      if (!search?.value) {
        saved[key] = section.open;
        try { global.sessionStorage.setItem(expansionKey, JSON.stringify(saved)); } catch {}
      }
      void loadSection(section);
    });
    void loadSection(section);
  });
  if (deferred.length && sidebar.querySelector('[data-workbench-range-count][hidden]')) {
    let countsRequested = false;
    const fillCounts = async () => {
      if (countsRequested) return;
      countsRequested = true;
      try {
        const response = await fetchFragment('sidebar-counts');
        if (!response.ok) throw new Error();
        const counts = await response.json();
        sidebar.querySelectorAll('[data-workbench-range]').forEach(link => {
          const count = link.querySelector('[data-workbench-range-count]');
          if (!Number.isInteger(counts[link.dataset.workbenchRange])) return;
          count.textContent = String(counts[link.dataset.workbenchRange]);
          count.hidden = false;
        });
      } catch (_) { countsRequested = false; }
    };
    if (global.requestIdleCallback) global.requestIdleCallback(fillCounts);
    else void fillCounts();
  }
  search?.addEventListener('input', () => {
    if (search.value.trim()) [...eager, ...deferred].forEach(section => { section.open = true; });
    filter();
  });
  bind(sidebar);
};
