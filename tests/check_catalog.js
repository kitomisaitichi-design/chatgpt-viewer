const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const context={window:{},Intl,Date};vm.createContext(context);for(const name of ['catalog-model.js','organization.js','rescan.js'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../web',name),'utf8'),context);
const schedule=context.window.RescanSchedule,settingsOnReturn={refreshOnReturn:true,scan_start:'local'};
assert(schedule.returning(settingsOnReturn,{finished:10},90000,50000));
assert(!schedule.returning(settingsOnReturn,{finished:40},90000,50000));
assert(!schedule.returning(settingsOnReturn,{finished:10},90000,80000));
assert(!schedule.returning({...settingsOnReturn,scanPaused:true},{},90000,50000));
assert(!schedule.returning({...settingsOnReturn,refreshOnReturn:false},{},90000,50000));
assert(!schedule.due(settingsOnReturn,{},90000,50000));
assert(schedule.due({...settingsOnReturn,autoRefresh:true},{},90000,50000));
{
 const win=new EventTarget(),doc=new EventTarget(),storage=new Map(),returns=[];
 win.sessionStorage={setItem:(k,v)=>storage.set(k,v),getItem:k=>storage.get(k),removeItem:k=>storage.delete(k)};
 schedule.onReturn(win,doc,t=>returns.push(t));
 win.dispatchEvent(new Event('blur'));doc.hidden=true;doc.dispatchEvent(new Event('visibilitychange'));
 win.dispatchEvent(new Event('focus'));assert.equal(returns.length,0);
 doc.hidden=false;doc.dispatchEvent(new Event('visibilitychange'));win.dispatchEvent(new Event('focus'));
 assert.equal(returns.length,1);
 win.dispatchEvent(new Event('pagehide'));assert.equal(storage.size,1);
 const next=new EventTarget();next.sessionStorage=win.sessionStorage;
 schedule.onReturn(next,new EventTarget(),t=>returns.push(t));
 assert.equal(returns.length,2);assert.equal(storage.size,0);
}
const model=context.window.CatalogModel,order=context.window.SidebarOrder,title=c=>c.alias||c.title,kind=c=>c.kind;
const time=value=>model.dayBoundary(value),chats=[
 {id:'a',title:'Original café',alias:'Renamed report',project:'Energy',category:'Research',kind:'work',created:time('2024-12-04'),updated:time('2025-01-05'),pinned:1,position:10},
 {id:'b',title:'New chat',kind:'chat',created:time('2024-12-04')+86399,updated:time('2025-01-06'),category:'Research',position:20},
 {id:'c',title:'Third',kind:'work',created:time('2024-12-05'),updated:time('2025-01-06'),category:'Research',position:30},
 {id:'hidden',title:'Removed',trashed:1,kind:'chat'},
 {id:'unknown',title:'No date',kind:'chat'}
];const ids=rows=>Array.from(rows,c=>c.id),reads={a:{updated:chats[0].updated}};
assert.deepEqual(ids(model.filter(chats,{query:'CAFE research'},reads,title)),['a']);
assert.deepEqual(ids(model.filter(chats,{query:'original'},reads,title)),['a']);
assert.deepEqual(ids(model.filter(chats,{query:'Renamed energy'},reads,title)),['a']);
assert.deepEqual(ids(model.filter(chats,{read:'read',pinned:true,projects:'only'},reads,title)),['a']);
assert.deepEqual(ids(model.filter(chats,{read:'unread',projects:'none',untitled:true},reads,title)),['b']);
assert.deepEqual(ids(model.filter(chats,{field:'created',from:'2024-12-04',to:'2024-12-04'},reads,title)),['a','b']);
assert.deepEqual(ids(model.filter(chats,{from:'2025-01-06',to:'2025-01-06'},reads,title)),['b','c']);
assert.equal(model.dayBoundary('2025-02-30'),null);assert.equal(model.dayBoundary('invalid'),null);
assert(!model.isRead({...chats[0],updated:chats[0].updated+1},reads));assert(model.isRead(chats[0],reads));
const settings={groupOrder:{categories:['pinned','category:Research']},groupSort:{'categories|category:Research':'manual'}};
const snapshot=JSON.stringify([chats,settings]);const groups=order.groups(model.filter(chats,{},reads,title),settings,'work','categories',true,kind,title,'oldest');
assert.deepEqual(Array.from(groups.keys()),['pinned','category:Research']);assert.deepEqual(ids(groups.get('pinned')),['a']);assert.deepEqual(ids(groups.get('category:Research')),['c']);
order.groups(model.filter(chats,{query:'third'},reads,title),settings,'work','categories',true,kind,title,'title');assert.equal(JSON.stringify([chats,settings]),snapshot);


assert(order.compare(chats[0],chats[2],'title-desc',title)>0);assert(order.compare(chats[0],chats[2],'updated-oldest',title)<0);

console.log('Catalog combined filters, inclusive date boundaries, read revisions, original-title search and layered order checks passed.');
const titles=[{id:'prefix',title:'Café expedition notes',updated:3},{id:'exact',title:'Café expedition',updated:2},{id:'alias',title:'Original report',alias:'Expedition checklist',updated:1},{id:'hidden',title:'Café expedition',trashed:1}];
assert.equal(model.lookup(titles,'cafe expedition')[0].cid,'exact','Exact titles outrank longer prefix matches');
assert.equal(model.lookup(titles,'original report')[0].cid,'alias','Original titles remain searchable after rename');
assert.equal(model.lookup(titles,'expediton')[0].match,'Similar title','Conservative typo fallback should be labeled');
assert.equal(model.lookup(titles,'')[0],undefined);
for(const link of ['https://chatgpt.com/c/exact?model=auto','https://chat.openai.com/g/custom/c/exact#turn']){
 assert.equal(model.lookup(titles,link)[0].cid,'exact');
 assert.deepEqual(ids(model.filter(titles,{query:link},{},title)),['exact']);
}
assert.equal(model.lookup(titles,'alias')[0].match,'Conversation ID');
assert.equal(model.lookup(titles,'https://chatgpt.com/c/hidden').length,0);
assert(!model.linkedId('https://chatgpt.com.other.site/c/alias'));
assert(!model.linkedId('https://example.com/c/alias'));
assert(!model.lookup(titles,'cafe expedition').some(hit=>hit.cid==='hidden'));
assert.equal(model.lookup([{id:'loose',title:'Planetary long research',updated:9},{id:'phrase',title:'Branch planet research',updated:1}],'planet research')[0].cid,'phrase','A literal phrase outranks scattered partial words');
titles[2].alias='Changed alias';assert.equal(model.lookup(titles,'changed alias')[0].cid,'alias','Rename invalidates normalized metadata');
require('./check_fast_search.js');
