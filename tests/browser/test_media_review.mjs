import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../../static/js/media_review.js',import.meta.url),'utf8');
const key=(id,scope='library-a')=>`flowinone-media-review-draft.v1:${scope}:${id}`;
let tokenCounter=0;
const bind=(data={})=>({...data,listeners:{},addEventListener(name,callback){this.listeners[name]=callback;}});
function harness({storage=new Map(),ids=['a','b'],scope='library-a',receipts=[],submitted=false,
                  choices={},saved={},revisions={},tokens={},blocked=false}={}){
  const fields={};
  const rows=ids.map(id=>{
    const select=bind({value:choices[id]??saved[id]??'',dataset:{mediaReviewSavedChoice:saved[id]??''}});
    const revision={value:revisions[id]??'revision-1'},token={value:tokens[id]??''};
    fields[id]={select,revision,token};
    return {dataset:{mediaReviewItem:id},querySelector(s){
      return {'select[data-media-review-saved-choice]':select,'input[name^="revision_"]':revision,
        'input[name^="draft_token_"]':token}[s];
    }};
  });
  const note={hidden:true,dataset:{},textContent:''};
  const page={dataset:{mediaReviewScope:scope,mediaReviewSubmitted:submitted?'1':'0'},
    querySelector(s){return s==='[data-media-review-draft-status]'?note:{textContent:JSON.stringify(receipts)};},
    querySelectorAll(){return rows;}};
  const root=bind({querySelector:()=>page});
  const window=bind({document:root,crypto:{randomUUID:()=>`edit-${++tokenCounter}`},location:{reload(){this.reloaded=true;}},
    localStorage:{getItem(k){if(blocked)throw Error('denied');return storage.get(k)??null;},
      setItem(k,v){if(blocked)throw Error('denied');storage.set(k,v);},
      removeItem(k){if(blocked)throw Error('denied');storage.delete(k);}}});
  vm.runInNewContext(source,{window});
  const choose=(id,value)=>{fields[id].select.value=value;fields[id].select.listeners.input();fields[id].select.listeners.change();};
  return {storage,fields,note,window,root,choose};
}

test('drafts follow item IDs across paging, searches, UI changes and reloads',()=>{
  const first=harness();first.choose('a','video');first.choose('b','album');
  const second=harness({storage:first.storage,ids:['c']});second.choose('c','page');
  const search=harness({storage:first.storage,ids:['b']});assert.equal(search.fields.b.select.value,'album');
  const reload=harness({storage:first.storage});
  assert.equal(reload.fields.a.select.value,'video');assert.equal(reload.fields.b.select.value,'album');
  assert.match(reload.note.textContent,/2 筆未儲存/);
  assert.equal(reload.storage.size,3);
  assert.equal(JSON.parse(reload.storage.get(key('a'))).token,reload.fields.a.token.value);
});

test('only matching successful receipts clear their drafts, including the final empty page',()=>{
  const first=harness();first.choose('a','video');first.choose('b','album');
  const draft=JSON.parse(first.storage.get(key('a')));
  const receipt={scope:'library-a',items:[{id:'a',choice:'video',token:draft.token}]};
  const after=harness({storage:first.storage,ids:[],receipts:[receipt]});
  assert.equal(after.storage.has(key('a')),false);assert.equal(after.storage.has(key('b')),true);
  assert.equal(harness({storage:after.storage,ids:['b']}).fields.b.select.value,'album');
  const b=JSON.parse(after.storage.get(key('b')));
  harness({storage:after.storage,ids:[],receipts:[{scope:'library-a',items:[{id:'b',choice:'album',token:b.token}]}]});
  assert.equal(after.storage.size,0);
});

test('POST failures and matching server values without a receipt retain drafts',()=>{
  const first=harness();first.choose('a','video');
  const token=first.fields.a.token.value;
  const failed=harness({storage:first.storage,submitted:true,choices:{a:'video'},tokens:{a:token},saved:{a:'page'},revisions:{a:'revision-2'}});
  assert.equal(failed.fields.a.select.value,'video');assert.equal(failed.storage.has(key('a')),true);
  assert.match(failed.note.textContent,/部分收藏已更新/);
  assert.equal(failed.fields.a.revision.value,'revision-2');
  const later=harness({storage:first.storage,saved:{a:'video'},revisions:{a:'revision-2'}});
  assert.equal(later.fields.a.select.value,'video');assert.equal(later.storage.has(key('a')),true);
});

test('an older successful response never erases a newer edit, even for the same choice',()=>{
  const first=harness();first.choose('a','video');const old=first.fields.a.token.value;
  first.choose('a','album');first.choose('a','video');const current=first.fields.a.token.value;
  assert.notEqual(old,current);
  const after=harness({storage:first.storage,receipts:[{scope:'library-a',items:[{id:'a',choice:'video',token:old}]}]});
  assert.equal(after.storage.has(key('a')),true);assert.equal(after.fields.a.token.value,current);
});

test('clearing a selection persists without writing a classification, and scopes stay separate',()=>{
  const first=harness({saved:{a:'album'}});first.choose('a','video');first.choose('a','');
  const reload=harness({storage:first.storage,saved:{a:'album'}});
  assert.equal(reload.fields.a.select.value,'');assert.equal(reload.storage.has(key('a')),true);
  const other=harness({storage:first.storage,scope:'another-library',saved:{a:'page'}});
  assert.equal(other.fields.a.select.value,'page');
  harness({storage:first.storage,receipts:[{scope:'another-library',items:[{id:'a',choice:'',token:first.fields.a.token.value}]}]});
  assert.equal(first.storage.has(key('a')),true);
});

test('history restoration reloads current server state without resurrecting a saved draft',()=>{
  const first=harness();first.choose('a','video');const token=first.fields.a.token.value;
  harness({storage:first.storage,receipts:[{scope:'library-a',items:[{id:'a',choice:'video',token}]}]});
  first.window.listeners.pagehide();assert.equal(first.storage.has(key('a')),false);
  first.window.listeners.pageshow({persisted:true});assert.equal(first.window.location.reloaded,true);
});

test('submit captures a pending input before leaving, and input/change does not create duplicate edits',()=>{
  const first=harness();first.choose('a','video');const token=first.fields.a.token.value;
  first.fields.a.select.listeners.change();assert.equal(first.fields.a.token.value,token);
  first.fields.b.select.value='album';first.root.listeners.submit();
  assert.equal(JSON.parse(first.storage.get(key('b'))).choice,'album');
});

test('denied or corrupt storage never breaks native forms and reports actual persistence failure',()=>{
  const blocked=harness({blocked:true});blocked.choose('a','video');blocked.root.listeners.submit();
  assert.equal(blocked.fields.a.select.value,'video');assert.equal(blocked.note.dataset.draftState,'unavailable');
  assert.match(blocked.note.textContent,/瀏覽器無法保存草稿/);
  const invalid=harness({storage:new Map([[key('a'),'{broken'],[key('b'),JSON.stringify({choice:'image',token:'x',revision:'r'})]])});
  assert.equal(invalid.fields.a.select.value,'');assert.equal(invalid.fields.b.select.value,'');
});

test('a failed native form with no previous cache acquires a recoverable draft',()=>{
  const failed=harness({submitted:true,choices:{a:'album'}});
  assert.equal(JSON.parse(failed.storage.get(key('a'))).choice,'album');
  assert.equal(harness({storage:failed.storage}).fields.a.select.value,'album');
});

test('an older native form failure preserves its submitted choice when JavaScript resumes',()=>{
  const first=harness();first.choose('a','video');
  const failed=harness({storage:first.storage,submitted:true,choices:{a:'album'}});
  assert.equal(failed.fields.a.select.value,'album');
  assert.equal(JSON.parse(failed.storage.get(key('a'))).choice,'album');
});

test('a choice made before initialization is preserved too',()=>{
  const first=harness({choices:{a:'album'}});
  assert.equal(JSON.parse(first.storage.get(key('a'))).choice,'album');
  assert.equal(harness({storage:first.storage}).fields.a.select.value,'album');
});
