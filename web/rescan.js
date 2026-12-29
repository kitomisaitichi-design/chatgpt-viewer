'use strict';
window.RescanSchedule={
 minutes:[5,15,30,60,180,360,720,1440,4320],labels:['5 minutes','15 minutes','30 minutes','1 hour','3 hours','6 hours','12 hours','24 hours','3 days'],
 index(value){const found=this.minutes.indexOf(Number(value));return found<0?3:found;},
 interval(value){return this.minutes[this.index(value)]*60000;},
 ready(settings,scan){return !settings.scanPaused&&!scan?.scanning&&!!settings.scan_start;},
 due(settings,scan,now,next){return settings.autoRefresh===true&&this.ready(settings,scan)&&now>=next;},
 returning(settings,scan,now,left){
  return settings.refreshOnReturn===true&&this.ready(settings,scan)&&left>0&&now-left>=30000
   &&now-1000*(scan?.finished||scan?.started||0)>=60000;
 },
 onReturn(win,doc,notify){
  // Visibility follows tab switches, focus covers minimized windows, and a
  // timestamp survives a history navigation that discards this document.
  let left=0;
  const key='viewerLeftAt';
  function away(){if(!left)left=Date.now();}
  function back(){
   if(doc.hidden)return;
   try{
    left=left||Number(win.sessionStorage.getItem(key))||0;
    win.sessionStorage.removeItem(key);
   }catch{}
   if(left){const previous=left;left=0;notify(previous);}
  }
  doc.addEventListener('visibilitychange',()=>doc.hidden?away():back());
  win.addEventListener('blur',away);
  win.addEventListener('focus',back);
  win.addEventListener('pagehide',()=>{
   away();try{win.sessionStorage.setItem(key,String(left));}catch{}
  });
  win.addEventListener('pageshow',back);
  back();
 }
};
