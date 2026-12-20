import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
const source=fs.readFileSync(new URL('../../static/js/navigator_commands.js',import.meta.url),'utf8');
const bind=(props={})=>({...props,addEventListener(name,fn){this[name]=fn;},focus(){this.focused=true;}});
function setup(){
 const input=bind({value:'typed'}), label=bind({value:'Saved'}), feedback={},submit={},form=bind({querySelector:()=>submit});
 const dialog=(selectors)=>bind({open:false,querySelector:s=>selectors[s],querySelectorAll:()=>[],showModal(){this.open=true;},close(){this.open=false;}});
 const palette=dialog({'[data-command-palette-input]':input,'[data-command-palette-empty]':{}}),save=dialog({'[data-save-search-form]':form,'[name="label"]':label,'[data-save-search-feedback]':feedback});
 const search=bind({value:'unsubmitted draft'}),trigger=bind();
 const share={};
 const nodes={'[data-context-share-url]':share,'[data-command-palette]':palette,'[data-save-search-dialog]':save,'[data-navigator-query]':{dataset:{navigatorQueryPayload:JSON.stringify({q:'Applied',tags:['a','b']})}}};
 const root={dispatchEvent(event){this.notice=event.detail;},activeElement:trigger,querySelector:s=>nodes[s],getElementById:id=>id==='navigator-q'?search:{},querySelectorAll:()=>[]};
 let payload;
 const window={document:root,location:{href:'http://localhost/navigator/?ui=workbench&view=list&shape=square&names=hide&q=Applied'},addEventListener(name,fn){this[name]=fn;},requestAnimationFrame:fn=>fn(),fetch:async(_url,request)=>{payload=JSON.parse(request.body);return {ok:true,json:async()=>({id:'saved',label:'Saved'})};}};
 vm.runInNewContext(source,{window,URL,CustomEvent:class {constructor(type,options){this.detail=options.detail;}}});return {window,palette,save,input,trigger,form,share,getPayload:()=>payload};
}
test('Escape closes a palette containing search text and restores focus',()=>{
 const h=setup();h.window.FlowinoneNavigatorCommands.controller.openPalette();h.input.value='no matching command';let prevented=false;
 h.window.keydown({key:'Escape',preventDefault(){prevented=true;}});
 assert.equal(h.palette.open,false);assert.equal(prevented,true);assert.equal(h.trigger.focused,true);
});
test('saving applied conditions preserves presentation and excludes unsubmitted text',async()=>{
 const h=setup();
 const before=h.window.location.href;
 h.save.open=true;
 await h.form.submit({preventDefault(){}});
 assert.equal(h.window.location.href,before);
 assert.equal(h.save.open,false);
 assert.equal(h.window.document.notice,'已儲存常用條件：Saved');
 const url=new URL(h.share.value,'http://localhost');
 for(const [key,value] of Object.entries({ui:'workbench',shape:'square',names:'hide'}))assert.equal(url.searchParams.get(key),value,key);
 assert.equal(url.searchParams.has('view'),false);
 assert.equal(h.getPayload().query.q,'Applied');assert.deepEqual(Array.from(h.getPayload().query.tags),['a','b']);assert.equal(url.pathname,'/navigator/views/saved/');
});
test('Escape closes the palette when it is opened above the save dialog',()=>{
 const h=setup();h.save.open=true;h.window.FlowinoneNavigatorCommands.controller.openPalette();
 h.window.keydown({key:'Escape',preventDefault(){}});
 assert.equal(h.palette.open,false);assert.equal(h.save.open,true);
});
