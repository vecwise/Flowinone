(function initializeWorkbenchSidebar(global) {
  'use strict';
  const root = global.document;
  const sidebar = root?.querySelector('.workbench-sidebar');
  if (!sidebar) return;
  let saved = {};
  try { saved = JSON.parse(global.sessionStorage.getItem('flowinone-folder-expansion') || '{}'); } catch (_) {}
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
      || root.documentElement.dataset.ui !== 'workbench' || search?.value) return;
    branch.dataset.loading='1'; branch.setAttribute('aria-busy','true');
    const content=branch.querySelector(':scope > .workbench-folder-children');
    try {
      const response=await global.fetch(branch.dataset.folderLoad), data=await response.json();
      if(!response.ok) throw new Error(data.error || '無法載入資料夾');
      content.replaceChildren(...data.nodes.map(render));
      if (!data.nodes.length) {const empty=root.createElement('p');empty.className='workbench-sidebar-note';empty.textContent='沒有子資料夾';content.append(empty);}
      branch.dataset.loaded='1'; bind(content);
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
          try{global.sessionStorage.setItem('flowinone-folder-expansion',JSON.stringify(saved));}catch(_){}
        }
        void load(branch);
      });
      void load(branch);
    });
  }
  search?.addEventListener('input',filter);
  root.addEventListener('flowinone:ui-changed',()=>branches().forEach(branch=>{void load(branch);}));
  bind(sidebar);
}(window));
