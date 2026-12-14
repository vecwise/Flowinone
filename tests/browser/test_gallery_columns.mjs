import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source=fs.readFileSync(new URL('../../static/js/gallery_columns.js',import.meta.url),'utf8');
function harness(storage=new Map(),blocked=false){
  const grid={dataset:{galleryView:'grid'},style:{setProperty(key,value){this[key]=value;}}};
  const buttons=['1','2','4','5','7'].map(value=>({dataset:{galleryColumnsOption:value},setAttribute(k,v){this[k]=v;},addEventListener(k,fn){this[k]=fn;}}));
  const root={documentElement:{dataset:{ui:'baseline'}},querySelector:()=>grid,querySelectorAll:()=>buttons,
    addEventListener(k,fn){this[k]=fn;}};
  const window={document:root,localStorage:{getItem(k){if(blocked)throw Error();return storage.get(k);},setItem(k,v){if(blocked)throw Error();storage.set(k,v);}}};
  vm.runInNewContext(source,{window});
  return {grid,buttons,root,storage};
}
test('legacy URLs share one chosen density across pages',()=>{
  const h=harness(); assert.equal(h.grid.dataset.galleryColumns,'4');
  h.buttons[1].click(); assert.equal(h.grid.dataset.galleryColumns,'2');
  h.root.documentElement.dataset.ui='workbench'; h.root['flowinone:sidebar-changed']();
  assert.equal(h.grid.dataset.galleryColumns,'2');
  h.buttons[4].click(); assert.equal(h.grid.dataset.galleryColumns,'7');
  h.root.documentElement.dataset.ui='baseline';h.root['flowinone:sidebar-changed']();
  assert.equal(h.grid.dataset.galleryColumns,'7');
  const next=harness(h.storage);assert.equal(next.grid.dataset.galleryColumns,'7');
  next.root.documentElement.dataset.ui='workbench';next.root['flowinone:sidebar-changed']();
  assert.equal(next.grid.dataset.galleryColumns,'7');
});
test('invalid or denied storage recovers to four; changing density preserves the mounted grid and view',()=>{
  const h=harness(new Map([['flowinone-gallery-columns:baseline','99']]));
  assert.equal(h.grid.dataset.galleryColumns,'4');
  const denied=harness(new Map(),true), grid=denied.grid;
  denied.buttons[4].click();denied.root['flowinone:items-added']();
  assert.equal(denied.grid,grid);assert.equal(grid.dataset.galleryColumns,'7');
  assert.equal(grid.dataset.galleryView,'grid');assert.equal(grid.style['--gallery-columns'],'7');
});

test('one column follows the reading view without overwriting column preferences', () => {
  const storage = new Map([['flowinone-gallery-columns:baseline', '5']]);
  const {grid, buttons, root} = harness(storage);
  grid.dataset.galleryView = 'list';
  root['flowinone:view-changed']();
  buttons[0].click();
  root.documentElement.dataset.ui = 'workbench';
  root['flowinone:sidebar-changed']();
  root['flowinone:items-added']();
  assert.equal(grid.dataset.galleryColumns, '1');
  assert.equal(buttons[0]['aria-pressed'], 'true');
  assert.deepEqual([...storage], [['flowinone-gallery-columns:baseline', '5']]);
  root.documentElement.dataset.ui = 'baseline';
  grid.dataset.galleryView = 'masonry';
  root['flowinone:view-changed']();
  assert.equal(grid.dataset.galleryColumns, '5');
});
