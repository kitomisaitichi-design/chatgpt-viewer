'use strict';
// Home, local export activity and browser history share the reader's catalog.
window.Library=(()=>{
 const basename=path=>String(path||'').replace(/[\\/]+$/,'').split(/[\\/]/).pop()||path;
 const number=n=>Number(n||0).toLocaleString();
let filter='recent', rowLimit=20, renderTimer=0, detection=0, scanPending=false, route=null, nextPoll=0;
const recents=()=>Array.isArray(S.settings.recentChats)?S.settings.recentChats:[];
 const date=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});
 function icon(node,name){node.prepend(ViewerIcons.svg(name));}
 function render(){
  clearTimeout(renderTimer);renderTimer=0;
  if(S.selected)return;
  const available=S.chats.filter(c=>!c.trashed&&!(S.settings.hideSubagents&&CatalogModel.isSubagent(c)));
  const total=available.length,loading=!S.initialized||S.cacheLoading||S.catalogBusy;
  $('library-heading').textContent=total||loading?'Your library':'Open your first archive';
  $('library-summary').textContent=total?number(total)+' conversation'+(total===1?'':'s')+(loading?' · Loading more…':' on this device'):
   loading?'Opening your local archive…':'Choose a folder or import a ZIP to read and search saved conversations.';
  $('library-recent').hidden=!total;
  $('welcome-search').disabled=!total;
  $('welcome-folder').textContent=S.settings.scan_start?'Export folders':'Open export folder';
const rows=$('library-rows'),recent=new Map(recents().map((id,i)=>[id,i]));
  if(S.settings.lastChat)recent.set(S.settings.lastChat,-1);
  const matches=available.filter(c=>filter==='recent'||c[filter]);
  matches.sort((a,b)=>(filter==='recent'?((recent.get(a.id)??Infinity)-(recent.get(b.id)??Infinity)):0)
                    ||(b.updated||b.created||0)-(a.updated||a.created||0)||a.id.localeCompare(b.id));
const sample=matches.slice(0,filter==='recent'?5:rowLimit);
  const key=JSON.stringify([filter,matches.length,sample.map(c=>[c.id,displayTitle(c),c.project,c.category,c.updated,c.created,c.pinned,c.bookmarked,kind(c)])]);
  if(key===rows.dataset.key)return;
  rows.dataset.key=key;
  const frag=document.createDocumentFragment();
  for(const c of sample){
   const button=el('button','library-row'),info=el('span','library-row-info');
   button.type='button';button.title=displayTitle(c);
   icon(button,c.pinned?'star':c.bookmarked?'bookmark':'chat');
   info.append(el('strong','',displayTitle(c)),el('small','',[kind(c)==='chat'?'Chat':kind(c)==='work'?'Work':'Codex',c.project||c.category].filter(Boolean).join(' · ')));
   const stamp=new Date(Number(c.updated||c.created)*1000);
   button.append(info,el('time','',Number.isFinite(stamp.getTime())&&+stamp>0?date.format(stamp):''));
   button.append(ViewerIcons.svg('right'));
   button.onclick=safeRun(()=>openChat(c.id));frag.append(button);
  }
  if(!sample.length)frag.append(el('p','library-empty',filter==='pinned'?'Pin a chat to keep it here.':'Bookmark a chat to find it here.'));
  if(matches.length>20&&filter!=='recent'){
const remaining=matches.length-sample.length;
const more=el('button','library-more',remaining?'Show '+number(Math.min(20,remaining))+' more · '+number(remaining)+' left':'Show fewer');
more.onclick=()=>{
rowLimit=remaining?rowLimit+20:20;
render();
rows.children[remaining?sample.length:0]?.focus();
};
   frag.append(more);
  }
  rows.replaceChildren(frag);
 }
 function schedule(){
  if(!S.selected&&!renderTimer)renderTimer=setTimeout(render,55);
 }
 function scanSummary(){
  const scan=S.scan||{},folder=S.settings.scan_start;
  if(scan.missingFolder)return 'Folder unavailable · choose another folder';
  if(scan.scanning)return scan.files?number(scan.processed)+' of '+number(scan.files)+(scan.files===1?' file':' files')+' checked':'Looking for exports…';
  if(S.settings.scanPaused)return 'Discovery paused';
  if(scan.errors?.length)return number(scan.errors.length)+' scan notes · review files';
  if(scan.finished){
   const duration=Math.max(0,scan.finished-scan.started);
   return number(scan.added)+' new · '+number(scan.updated)+' updated · '+duration.toFixed(1)+' s';
  }
  return folder?'Ready to scan':'Choose a folder or import a ZIP';
 }
 function status(){
  const scan=S.scan||{},folder=S.settings.scan_start,summary=scanSummary();
  $('welcome-source').textContent=folder?basename(folder):'Local archive';
  $('welcome-source').title=folder||'';
  $('welcome-status').textContent=summary;
  $('welcome-refresh').hidden=!folder;
  $('welcome-refresh').disabled=scanPending;
  $('welcome-refresh').querySelector('span').textContent=scan.scanning?'Pause':S.settings.scanPaused?'Resume':'Rescan';
  $('library-scan-label').textContent=scan.scanning?'Scanning · '+summary:
   scan.errors?.length||scan.missingFolder||S.settings.scanPaused?summary:folder?number(S.coverage?.indexed)+' indexed · '+basename(folder):'Set up export folder';
  $('library-scan').title=summary+' · Export folders';
  $('library-scan').classList.toggle('busy',!!scan.scanning);
  $('library-scan').classList.toggle('attention',!!(scan.errors?.length||scan.missingFolder));
  const bar=$('scan-meter');bar.hidden=!scan.scanning;
  if(scan.files){bar.max=scan.files;bar.value=scan.processed||0;}else bar.removeAttribute('value');
  if(scan.finished&&!S.settings.scanPaused&&!scan.missingFolder)$('scan-progress').textContent=summary+'\n'+$('scan-progress').textContent;
  $('rescan').disabled=scanPending;
  $('stop-scan').disabled=!folder||S.settings.scanPaused;
  schedule();
 }
 function reader(){
  const selected=S.selected;
  $('library-home').hidden=!selected;
  if(!selected){$('reader-update').hidden=true;schedule();return;}
  $('chat-title').textContent=displayTitle(selected);
  const changed=!!(selected.loaded||selected.fingerprint)&&S.renderedSource&&S.renderedSource!==source(selected);
  $('reader-update').hidden=!changed;
  if(changed)$('reader-update').querySelector('span').textContent='A newer copy of this chat is ready.';
 }
 function source(c){return JSON.stringify([c.path||'',c.fingerprint||c.updated||0]);}
 async function reloadChat(){
  if(!S.selected)return;
  const sc=$('scroller'),rect=sc.getBoundingClientRect(),atEnd=sc.scrollHeight-sc.scrollTop-sc.clientHeight<100;
  const anchor=[...$('messages').children].find(n=>n.hasAttribute('data-seq')&&n.getBoundingClientRect().bottom>rect.top+24);
  await openChat(S.selected.id,atEnd||!anchor?null:Number(anchor.dataset.seq),atEnd,S.leaf,{replace:true,force:true});
 }
 function navigate(hash,replace=false){
  route=hash;
  if(location.hash!==hash)history[replace?'replaceState':'pushState'](null,'',location.pathname+location.search+hash);
 }
 function opened(c,seq,leaf,options){
  const params=new URLSearchParams({chat:c.id});
  if(seq!==null)params.set('message',String(seq));
  if(leaf)params.set('leaf',leaf);
  navigate('#'+params.toString(),options.replace);
const list=[c.id,...recents().filter(id=>id!==c.id)].slice(0,24);
  if(S.settings.lastChat!==c.id||S.settings.recentChats?.[0]!==c.id){
   S.settings.recentChats=list;S.settings.lastChat=c.id;
   queueRecent();
  }
  reader();
 }
 let writing=false,pending=false;
 async function queueRecent(){
  pending=true;if(writing)return;writing=true;
  try{
   while(pending){
    pending=false;
    await api('/api/settings',{lastChat:S.settings.lastChat,recentChats:S.settings.recentChats});
   }
  }catch(error){toast('Could not save recent chats. '+error.message);}
  finally{writing=false;}
 }
 function home(push=true){
  rememberChat();clearTimeout(scrollTimer);S.pendingChat=null;S.activeController?.abort();
  S.generation++;S.selectionRequest++;S.loading=false;S.selected=null;S.leaf=null;S.messages=[];
  window.ThreadAttachments?.close();window.ThreadImages?.close();window.ConversationTimeline?.hide();
  $('messages').replaceChildren();$('welcome').hidden=false;$('conversation').hidden=true;$('inchat-bar').hidden=true;
  $('chat-title').textContent='Library';$('kind-pill').hidden=true;$('message-stat').textContent='Offline reader · local archive';
  $('scroller').scrollTop=0;CatalogControls.header();renderSidebar();reader();render();
  if(push)navigate('#library');
 }
 async function followHistory(){
  if(route===location.hash)return;
  route=location.hash;
  const hash=new URLSearchParams(location.hash.slice(1)),id=hash.get('chat');
  if(!id&&route&&route!=='#library')return;
  if(!id){home(false);return;}
  for(const dialog of document.querySelectorAll('dialog[open]'))dialog.close();
  const seq=hash.has('message')&&/^\d+$/.test(hash.get('message'))?Number(hash.get('message')):null;
  if(removedChats.has(id)){home(false);toast('This local conversation was removed.');return;}
  try{await openChat(id,seq,false,hash.get('leaf'),{replace:true});}
  catch(error){if(route===location.hash){home(false);toast(error.message);}}
 }
 async function detect(){
  const serial=++detection,field=$('folder-path'),initial=field.value;
  const box=$('source-options');box.replaceChildren(el('p','muted','Looking for local export folders…'));
  try{
   const data=await api('/api/export-suggestions');
   if(serial!==detection||!$('folder-dialog').open)return;
   box.replaceChildren();
   if(data.missing)box.append(el('p','muted','The saved folder is unavailable. Your indexed chats still work.'));
   if(!data.folders.length)box.append(el('p','muted','No exports found nearby. Browse to your folder below.'));
   for(const row of data.folders){
    const b=el('button','source-option');b.type='button';b.title=row.path;b.dataset.format=row.kind;
    const info=el('span','source-info');
    const pathLabel=el('small');pathLabel.append(el('bdi','',row.path));
    info.append(el('strong','',basename(row.path)),pathLabel);
    b.append(ViewerIcons.svg('folder'),info,el('small','',row.selected?'Current':row.kind));
    b.onclick=safeRun(async()=>{
     field.value=row.path;
     $('scan-up').value=String(row.path===S.settings.scan_start?S.settings.scan_up??0:0);
     markSource();await ExportInterop.inspect();
    });
    box.append(b);
   }
   if(!initial.trim()&&!field.value.trim()&&data.folders.length){
    field.value=data.folders[0].path;$('scan-up').value='0';
   }
   markSource();
  }catch(error){if(serial===detection)box.replaceChildren(el('p','muted',error.message));}
 }
 function markSource(){
  const path=$('folder-path').value.trim();
  for(const b of $('source-options').querySelectorAll('.source-option')){
   const selected=b.title===path,current=b.title===S.settings.scan_start;
   b.setAttribute('aria-pressed',String(selected));
   b.lastElementChild.textContent=current?'Current':selected?'Selected':b.dataset.format;
  }
 }
 async function folders(){
  modal('folder-dialog');
  await detect();
  if($('folder-dialog').open&&$('folder-path').value.trim())await window.ExportInterop?.inspect();
 }
 async function scan(action='toggle'){
  if(scanPending)return;
  const stop=action==='pause'||action==='toggle'&&S.scan?.scanning;
  const path=action==='choose'?$('folder-path').value.trim():S.settings.scan_start;
  if(!stop&&!path){if(!$('folder-dialog').open)await folders();else $('folder-path').focus();return;}
  scanPending=true;$('scan-feedback').hidden=true;$('rescan').disabled=true;$('welcome-refresh').disabled=true;
  try{
   const up=action==='choose'?Number($('scan-up').value):S.settings.scan_up??0;
   const auto=action==='auto'||action==='return';
   const response=await api(stop?'/api/stop-scan':'/api/scan',stop?{}:{path,up,automatic:auto,returning:action==='return'});
   if(response.skipped){wake();return;}
   S.settings.scanPaused=stop;
   if(!stop){S.settings.scan_start=path;S.settings.scan_up=up;markSource();}
   if(action!=='return')S.nextRescan=Date.now()+RescanSchedule.interval(S.settings.rescanIntervalMinutes);
   await refresh();wake();
  }catch(error){
   if(!$('folder-dialog').open&&action!=='auto'&&action!=='return')await folders();
   $('scan-status').textContent=error.message;
   $('scan-feedback').textContent=error.message;$('scan-feedback').hidden=false;
   toast(error.message);
  }finally{scanPending=false;$('rescan').disabled=false;$('welcome-refresh').disabled=false;}
 }
 function wake(){
  clearTimeout(nextPoll);nextPoll=setTimeout(()=>window.pollViewer?.(),80);
 }
 function bind(){
  if('scrollRestoration' in history)history.scrollRestoration='manual';
  $('library-home').onclick=$('home').onclick=()=>home();
  icon($('library-home'),'left');icon($('welcome-search'),'search');icon($('welcome-refresh'),'repeat');
  icon(document.querySelector('.library-folder-icon'),'folder');
  for(const [id,name] of [['search-open','search'],['scan-open','folder'],['files-open','file'],['backup-open','repeat']]){
   $(id).querySelector('span')?.replaceChildren(ViewerIcons.svg(name));
  }
  for(const b of document.querySelectorAll('[data-library]'))b.onclick=()=>{
filter=b.dataset.library;rowLimit=20;
   for(const row of document.querySelectorAll('[data-library]'))row.setAttribute('aria-pressed',String(row===b));
   render();
  };
  $('welcome-refresh').onclick=$('scan-toggle').onclick=safeRun(()=>scan());
  $('rescan').onclick=safeRun(()=>scan('choose'));$('stop-scan').onclick=safeRun(()=>scan('pause'));
  for(const id of ['welcome-folder','scan-open','library-scan'])$(id).onclick=safeRun(folders);
  $('source-detect').onclick=safeRun(detect);
  $('folder-path').addEventListener('input',()=>{$('scan-feedback').hidden=true;markSource();});
  $('messages').addEventListener('click',e=>{
   if(e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
   const link=e.target.closest('a[href]');
   if(!link||link.closest('.source-link,.citation')||link.hasAttribute('download'))return;
   const id=CatalogModel.linkedId(link.href),chat=id&&S.chatById.get(id);
   if(!chat||chat.trashed)return;
   e.preventDefault();safeRun(()=>openChat(id))();
  });
  $('reader-refresh').onclick=safeRun(reloadChat);
  window.addEventListener('popstate',safeRun(followHistory));
  window.addEventListener('hashchange',safeRun(followHistory));
  RescanSchedule.onReturn(window,document,left=>{S.returnedFrom=left;wake();});
 }
 return {bind,render,schedule,status,reader,source,opened,home,scan,markSource};
})();
