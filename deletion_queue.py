"""Durable deletion intent, recovery and verified browser/exporter receipts."""
import hashlib, json, os, re, shutil, threading, time, uuid
from pathlib import Path
from atomic_files import atomic_bytes

SCHEMA='offline-viewer/delete-v1'
def read(path):
    if not path.exists():return {}
    if path.stat().st_size>2*1024*1024:raise ValueError('Queue metadata is too large')
    return json.loads(path.read_text(encoding='utf-8'))
def write(path,value):atomic_bytes(path,json.dumps(value,ensure_ascii=False).encode(),private=True)
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
    return h.hexdigest()

class DeletionQueue:
    def __init__(self,archive,files,*,defer_bridge=False,isolated=False):
        self.archive=archive;self.files=files;self.lock=threading.RLock();self.stop_event=threading.Event();self.worker=None
        self.defer_bridge=defer_bridge;self.isolated=isolated;self.bridge_error=''
        with archive.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS deletion_jobs(id TEXT PRIMARY KEY,cid TEXT,scope TEXT,root TEXT,title TEXT,mode TEXT,state TEXT,run TEXT,created REAL,updated REAL,error TEXT,receipt TEXT,UNIQUE(scope,cid))''')
            # A process restart never silently starts a destructive run.
            db.execute("UPDATE deletion_jobs SET state='paused' WHERE state IN ('preparing','waiting','running','retrying')")
        if not isolated:self.control(False)
        from browser_companion import BrowserCompanion
        self.browser=BrowserCompanion(self)
        # Upgrade existing verified receipts without changing content hashes or organization.
        from remote_state import record
        for row in self.rows():
            if row['state']=='confirmed':record(archive,row['root'],row['cid'],row['scope'],json.loads(row['receipt'] or '{}').get('remote_state','deleted'),'deletion receipt',checked=row['updated'])
        if not defer_bridge and not isolated:self.restore_exporter_receipts(self.roots())
    def restore_exporter_receipts(self,roots):
        from remote_state import record
        if not roots:return
        # Legacy records predate the scan-time receipt import. Avoid resolving
        # thousands of paths and materializing all attachment metadata at once.
        with self.archive.connect() as db:
            for item in db.execute('SELECT cid,manifest,metadata FROM manifest_entries'):
                if self.stop_event.is_set():return
                metadata=json.loads(item['metadata'])
                if not metadata.get('deletion_verified') or not metadata.get('remote_deleted_at'):continue
                root=Path(item['manifest']).parent.resolve()
                if root in roots:
                    stamp=metadata['remote_deleted_at'];stamp=stamp/1000 if isinstance(stamp,(float,int)) and stamp>1e11 else stamp
                    record(self.archive,root,item['cid'],roots[root],'deleted','verified exporter index',checked=stamp if isinstance(stamp,(float,int)) else None)
    def account_origins(self,cid):
        if not isinstance(cid,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{8,160}',cid):raise ValueError('Choose a saved ChatGPT conversation')
        roots=self.roots()
        with self.archive.connect() as db:
            options={Path(r[0]).parent.resolve() for r in db.execute('SELECT manifest FROM manifest_entries WHERE cid=?',(cid,))}&roots.keys()
        return [dict(root=str(root),scope=roots[root]) for root in sorted(options)]
    def chat_account(self,cid,selected_root=None):
        candidates=self.account_origins(cid)
        roots={item['root']:item['scope'] for item in candidates}
        if selected_root is not None:
            if not isinstance(selected_root,str) or selected_root not in roots:
                raise ValueError('The selected original export is not a saved source for this conversation. Review its sources again.')
            return Path(selected_root),roots[selected_root]
        if len(set(roots.values()))>1:
            raise ValueError('This chat appears in exports with different account scopes. Choose the original export in the deletion dialog.')
        if roots:
            with self.archive.connect() as db:source=db.execute('SELECT path FROM chats WHERE id=?',(cid,)).fetchone()
            primary=Path(source['path']).resolve() if source else None
            selected=next((r for r in roots if primary and primary.is_relative_to(Path(r))),next(iter(roots)))
            return Path(selected),roots[selected]
        with self.archive.connect() as db:
            source=db.execute('SELECT path FROM chats WHERE id=? UNION ALL SELECT path FROM manifest_entries WHERE cid=? LIMIT 1',(cid,cid)).fetchone()
        if not source:raise ValueError('Conversation was not found')
        scopes=self.browser.connected_scopes()
        if len(scopes)>1:raise ValueError('Connect only the ChatGPT account that owns this chat')
        return Path(source['path']).resolve().parent,next(iter(scopes),'unbound')
    def check_remote(self,cid):
        if self.browser.endpoint:return self.browser.check(cid)
        root,scope=self.chat_account(cid);bridge=read(root/'.viewer-queue/bridge.json')
        if bridge.get('connection',{}).get('blocked'):return dict(queued=False,blocked=True)
        target=root/'.viewer-queue/checks'/(cid+'.json');old=read(target)
        if old and time.time()-old.get('created',0)<900:return dict(queued=True,id=old['id'])
        value=dict(schema='offline-viewer/status-v1',id=uuid.uuid4().hex,cid=cid,scope=scope,created=time.time())
        write(target,value);self.start();return dict(queued=True,id=value['id'])
    def reconnect(self):
        for root in self.roots():write(root/'.viewer-queue/reconnect.json',dict(nonce=uuid.uuid4().hex,updated=time.time()))
        self.browser.reset();self.start();return dict(requested=True,message='Reconnect requested. Open the browser companion once if it has not been paired.')
    def collect_checks(self):
        from remote_state import record
        for root,scope in self.roots().items():
            directory=root/'.viewer-queue/checks'
            if not directory.is_dir():continue
            for path in list(directory.glob('*.json'))[:1000]:
                command=read(path);ident=command.get('id','')
                if not re.fullmatch(r'[a-f0-9]{32}',ident) or command.get('schema')!='offline-viewer/status-v1' or command.get('scope')!=scope:continue
                receipt=read(root/'.viewer-queue/check-receipts'/(ident+'.json'))
                if any(receipt.get(k)!=command.get(k) for k in ('schema','id','cid','scope')) or receipt.get('verified') is not True:continue
                if receipt.get('state') not in ('available','deleted','unavailable'):continue
                with self.archive.connect() as db:old=db.execute('SELECT checked FROM remote_chat_state WHERE root=? AND cid=?',(str(root),command['cid'])).fetchone()
                checked=receipt.get('checked',0)
                if not old or old['checked']<checked:record(self.archive,root,command['cid'],scope,receipt['state'],'authenticated lookup',receipt.get('detail',''),checked=checked)
    def rows(self):
        with self.archive.connect() as db:return [dict(r) for r in db.execute('SELECT * FROM deletion_jobs ORDER BY created,id')]
    def roots(self):
        with self.archive.connect() as db:
            manifests=[Path(r[0]) for r in db.execute('SELECT DISTINCT manifest FROM manifest_entries')]
        result={}
        for manifest in manifests:
            root=manifest.parent.resolve()
            if root in result:continue
            try:
                from exporter_bridge import read_metadata
                metadata=read_metadata(root/'conversation-index.json') or {};scope=metadata.get('scope')
                if isinstance(scope,dict):scope=scope.get('key')
                if scope:result[root]=str(scope)
            except (ValueError,OSError):continue
        return result
    def enqueue(self,ids,mode='library',origins=None):
        if mode not in ('library','preserve'):raise ValueError('Choose Library cleanup or preserve local copy')
        if not isinstance(ids,list) or not ids or len(ids)>1000:raise ValueError('Select between 1 and 1000 chats')
        if origins is None:origins={}
        if not isinstance(origins,dict) or any(k not in ids for k in origins):raise ValueError('Invalid original export selection')
        catalog={c['id']:c for c in self.archive.catalog()};prepared=[]
        with self.archive.connect() as db:
            for cid in dict.fromkeys(ids):
                c=catalog.get(cid)
                if not c:raise ValueError('Conversation was not found')
                if Path(c['path']).suffix.lower()=='.jsonl' or c['kind']=='codex' and not c.get('url'):raise ValueError('Native Codex sessions support local Trash, not ChatGPT remote deletion')
                root,scope=self.chat_account(cid,origins.get(cid));prepared.append((cid,c,root,scope))
        with self.lock,self.archive.connect() as db:
            for cid,c,root,scope in prepared:
                old=db.execute('SELECT state,mode,receipt FROM deletion_jobs WHERE scope=? AND cid=?',(scope,cid)).fetchone()
                if old and old['state']!='cancelled':
                    if old['state']=='confirmed' and mode=='library':
                        proof=json.loads(old['receipt'] or '{}')
                        if proof.get('verified') is not True or proof.get('state')!='confirmed':raise ValueError('The previous remote result needs verification before local cleanup')
                        # Older builds called Library-only cleanup complete while
                        # retaining the transcript. Let its reviewed local retry
                        # reuse the receipt even when the mode already matches.
                        db.execute("UPDATE deletion_jobs SET state='failed',error='' WHERE scope=? AND cid=?",(scope,cid))
                    if old['mode']!=mode:
                        if old['state']=='confirmed' and mode=='library':
                            db.execute("UPDATE deletion_jobs SET state='failed' WHERE scope=? AND cid=?",(scope,cid))
                        elif old['state'] not in ('queued','failed'):raise ValueError('Retention cannot change while this job is active or already complete')
                        db.execute("UPDATE deletion_jobs SET mode=? WHERE scope=? AND cid=?",(mode,scope,cid))
                    continue
                db.execute('INSERT OR REPLACE INTO deletion_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,cid,scope,str(root),c['alias'] or c['title'],mode,'queued','',time.time(),time.time(),'',''))
        return self.status()
    def control(self,enabled,run=None):
        for root in {Path(r['root']) for r in self.rows()}:
            try:
                target=root/'.viewer-queue/control.json';old=read(target)
                write(target,dict(schema=SCHEMA,enabled=bool(enabled),run=run if run is not None else old.get('run',''),updated=time.time()))
            except (OSError,ValueError) as error:
                with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET state='paused',error=? WHERE root=? AND state NOT IN ('confirmed','cancelled')",('Queue folder unavailable: '+str(error),str(root)))
                if enabled:raise
    def action(self,action,ids=None):
        with self.lock:
            if action=='run':
                rows=[r for r in self.rows() if r['state'] not in ('confirmed','cancelled')]
                if not rows:raise ValueError('The deletion queue is empty')
                if any(r['state'] in ('preparing','waiting','running','retrying') for r in rows):raise ValueError('Queue is already running; pause before reviewing again')
                if set(ids or [])!={r['id'] for r in rows}:raise ValueError('The queue changed. Review all pending chats before running')
                # Backups happen asynchronously before a command becomes executable.
                run=uuid.uuid4().hex
                unbound=[r for r in rows if r['scope']=='unbound' and not json.loads(r['receipt'] or '{}').get('verified')]
                if unbound:
                    scopes=self.browser.connected_scopes()
                    if len(scopes)!=1:raise ValueError('Connect the browser companion to the account that owns these chats before running')
                    with self.archive.connect() as db:
                        db.execute("UPDATE deletion_jobs SET scope=? WHERE scope='unbound'",(next(iter(scopes)),))
                with self.archive.connect() as db:
                    for row in rows:
                        proof=json.loads(row['receipt'] or '{}')
                        if proof.get('verified') and proof.get('state')=='confirmed' and proof.get('remote_state','deleted')=='deleted':
                            continue
                        # Old Viewers sometimes confirmed one 404 as
                        # 'unavailable'. This is NOT proof that remote deletion
                        # was completed. A new run must do both GET checks.
                        if proof.get('remote_state')=='unavailable':
                            db.execute("UPDATE deletion_jobs SET receipt='' WHERE id=?",(row['id'],))
                        db.execute("UPDATE browser_requests SET phase='preflight',attempts=0,lease='',owner='',expires=0,next_at=0 WHERE job=? AND (phase='done' OR phase='absence-confirm')",(row['id'],))
                        db.execute('DELETE FROM browser_absence WHERE job=?',(row['id'],))
                with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET state='preparing',run=?,error='' WHERE state NOT IN ('confirmed','cancelled')",(run,))
                self.control(False,run)
            elif action in ('pause','stop'):
                self.control(False)
                with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET state='paused' WHERE state NOT IN ('confirmed','cancelled','failed')")
            elif action=='remove':
                self.control(False)
                with self.archive.connect() as db:
                    for ident in ids or []:db.execute("UPDATE deletion_jobs SET state='cancelled' WHERE id=? AND state IN ('queued','paused','failed')",(ident,))
            else:raise ValueError('Unknown queue action')
        self.start();return self.status()
    def start(self):
        if self.worker and self.worker.is_alive():return
        self.worker=threading.Thread(target=self.loop,daemon=True);self.worker.start()
    def loop(self):
        if self.defer_bridge:
            try:
                roots=self.roots()
                for root in roots:
                    if self.stop_event.is_set():return
                    try:self.browser.configured(root)
                    except OSError as error:self.bridge_error=str(error)
                self.restore_exporter_receipts(roots)
            except (ValueError,OSError) as error:self.bridge_error=str(error)
        while not self.stop_event.is_set():
            try:self.tick()
            except Exception as error:
                with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET error=? WHERE state IN ('preparing','waiting','running','retrying')",(str(error),))
            self.stop_event.wait(2 if any(r['state'] in ('preparing','waiting','running','retrying') for r in self.rows()) else 10)
    def snapshot(self,row):
        from thread_attachments import thread_markdown
        base=self.archive.data_dir/'deletion-recovery'/row['id'];base.mkdir(parents=True,exist_ok=True)
        text,origin=thread_markdown(self.archive,row['cid'])
        atomic_bytes(base/'conversation.md',text.encode())
        selected_root=Path(row['root']).resolve()
        with self.archive.connect() as db:
            source_paths=[Path(r['path']) for r in db.execute('SELECT path FROM manifest_entries WHERE cid=?',(row['cid'],))]
            primary=db.execute('SELECT path FROM chats WHERE id=?',(row['cid'],)).fetchone()
            if primary:source_paths.append(Path(primary['path']))
        source=next((p for p in source_paths if p.is_file() and p.resolve().is_relative_to(selected_root)),None)
        if source:
            path=source;before=path.stat();shutil.copy2(path,base/('source'+path.suffix))
            if (before.st_size,before.st_mtime_ns)!=(path.stat().st_size,path.stat().st_mtime_ns):raise ValueError('Chat changed during backup; retry after the current export finishes')
        sources=[];paths={}
        with self.archive.connect() as db:
            for item in db.execute('SELECT manifest,metadata,path FROM manifest_entries WHERE cid=?',(row['cid'],)):
                root=Path(item['manifest']).parent.resolve()
                if root!=selected_root:continue
                metadata=json.loads(item['metadata'])
                for key in ('json','markdown'):
                    value=metadata.get(key)
                    if isinstance(value,str) and value:
                        target=(root/value).resolve()
                        if target.is_relative_to(root):paths[target]=root
            if source:paths.setdefault(source.resolve(),selected_root)
            shared={r[0] for r in db.execute('SELECT path FROM chats WHERE id!=? UNION SELECT path FROM manifest_entries WHERE cid!=?',(row['cid'],row['cid']))}
        for path,root in paths.items():
            if not path.is_file() or path.is_symlink():continue
            if not path.is_relative_to(root):raise ValueError('Conversation source escaped its export root')
            # A monolithic export or another chat's source remains shared.
            from itertools import islice
            items=list(islice(self.archive.read_items(path),2))
            exclusive=str(path) not in shared and len(items)==1 and items[0]['id']==row['cid']
            target=base/'sources'/(hashlib.sha256(str(path).encode()).hexdigest()[:16]+'-'+path.name);target.parent.mkdir(exist_ok=True)
            before=path.stat();shutil.copy2(path,target);sha=digest(target)
            if digest(path)!=sha or (before.st_size,before.st_mtime_ns)!=(path.stat().st_size,path.stat().st_mtime_ns):raise ValueError('Conversation changed during backup')
            sources.append(dict(path=str(path),copy=str(target),sha256=sha,root=str(root),exclusive=exclusive))
        self.files.refresh();saved=[]
        with self.files.lock:items=[dict(f) for f in self.files.entries.values() if row['cid'] in f['conversations'] and not f['historical'] and Path(f['root']).resolve()==selected_root]
        for f in items:
            path=self.files.available_path(f)
            if not path:continue
            name=hashlib.sha256(str(path).encode()).hexdigest()[:16]+'-'+path.name;target=base/'files'/name;target.parent.mkdir(exist_ok=True)
            before=path.stat();shutil.copy2(path,target);sha=digest(target)
            if digest(path)!=sha or (before.st_size,before.st_mtime_ns)!=(path.stat().st_size,path.stat().st_mtime_ns):raise ValueError('Attachment changed while backing up; no deletion command sent')
            saved.append(dict(path=str(path),copy=str(target),sha256=sha,conversations=f['conversations'],root=str(f['root']),size=before.st_size))
        write(base/'index.json',dict(schema=SCHEMA,cid=row['cid'],scope=row['scope'],root=str(selected_root),markdown_origin=origin,files=saved,sources=sources))
    def indexed_receipts(self,root):
        """Index a folder's verified deletion proofs in one pass, even for bulk queues."""
        proofs={}
        for path in (Path(root)/'.viewer-queue/receipts').glob('*.json'):
            if path.is_symlink():continue
            proof=read(path)
            if (proof.get('schema')!=SCHEMA or not proof.get('cid') or not proof.get('scope')
                or proof.get('verified') is not True or proof.get('state')!='confirmed'
                or proof.get('remote_state','deleted')!='deleted'):continue
            key=(proof['scope'],proof['cid'])
            if key not in proofs or proof.get('updated',0)>proofs[key].get('updated',0):proofs[key]=proof
        return proofs
    def previous_receipt(self,row):
        # A fresh portable app can reuse proof from an older app database.
        return self.indexed_receipts(row['root']).get((row['scope'],row['cid']),{})
    def has_verified_local_cleanup_proof(self,row,proofs=None):
        """Already-confirmed remote deletes can finish locally without reconnecting."""
        if row['mode']!='library':return False
        proof=json.loads(row.get('receipt') or '{}')
        if proof.get('verified') is True and proof.get('state')=='confirmed' and proof.get('remote_state','deleted')=='deleted':
            return True
        return bool(proofs.get((row['scope'],row['cid']))) if proofs is not None else bool(self.previous_receipt(row))
    def tick(self):
        self.collect_checks()
        rows=self.rows();prepared=[]
        for row in rows:
            if row['state']!='preparing':continue
            try:
                previous=json.loads(row['receipt'] or '{}')
                if row['mode']=='library' and not (previous.get('verified') is True and previous.get('state')=='confirmed'):
                    proof=self.previous_receipt(row)
                    if proof:
                        base=self.archive.data_dir/'deletion-recovery'/row['id']
                        if not (base/'index.json').is_file():self.snapshot(row)
                        previous=dict(proof,id=row['id'],run=row['run'],imported_from=proof['id'])
                        with self.archive.connect() as db:db.execute('UPDATE deletion_jobs SET receipt=? WHERE id=?',(json.dumps(previous),row['id']))
                if (previous.get('verified') is True and previous.get('state')=='confirmed'
                    and previous.get('remote_state','deleted')=='deleted'):
                    if row['mode']=='library':
                        self.cleanup(row)
                    with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET state='confirmed',error='' WHERE id=?",(row['id'],))
                    continue
                if previous.get('remote_state')=='unavailable':
                    # Old single-404 receipts may be cached from before the
                    # two-check rule. Never recycle them as deletion proof.
                    with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET receipt='' WHERE id=?",(row['id'],))
                self.snapshot(row)
                command={k:row[k] for k in ('id','cid','scope','mode','run','title')};command.update(schema=SCHEMA,created=row['created'])
                with self.archive.connect() as db:
                    metadata=[json.loads(r['metadata']) for r in db.execute('SELECT manifest,metadata FROM manifest_entries WHERE cid=?',(row['cid'],)) if Path(r['manifest']).parent.resolve()==Path(row['root']).resolve()]
                    state=db.execute('SELECT state FROM deletion_jobs WHERE id=?',(row['id'],)).fetchone()
                if not state or state['state']!='preparing':continue
                command['executor']='browser-v1' if self.browser.endpoint else 'legacy-exporter'
                # Old exporter adapters must never execute the native owner's intent.
                if self.browser.endpoint:command['schema']='offline-viewer/native-delete-v1'
                if self.browser.endpoint:self.browser.configured(row['root'])
                command['content_hash']=next((m.get('content_hash') for m in metadata if m.get('content_hash')),None)
                write(Path(row['root'])/'.viewer-queue/commands'/(row['id']+'.json'),command)
                with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET state='waiting',updated=? WHERE id=?",(time.time(),row['id']))
                prepared.append(row)
            except Exception as error:
                with self.archive.connect() as db:db.execute("UPDATE deletion_jobs SET state='failed',error=? WHERE id=?",(str(error),row['id']))
        # No remote operation is permitted until every snapshot in the reviewed run succeeds.
        current=self.rows()
        if not self.stop_event.is_set() and prepared and not any(r['state'] in ('failed','paused','preparing') and r['run']==prepared[0]['run'] for r in current):self.control(True,prepared[0]['run'])
        elif not self.stop_event.is_set() and any(r['state'] in ('waiting','running','retrying') for r in current) and not any(r['state'] in ('failed','paused','preparing') for r in current):self.control(True)
        for row in self.rows():
            if row['state'] not in ('waiting','running','retrying','paused'):continue
            receipt=read(Path(row['root'])/'.viewer-queue/receipts'/(row['id']+'.json'))
            if not receipt:continue
            if any(receipt.get(k)!=row[k] for k in ('id','cid','scope','run')) or receipt.get('schema')!=SCHEMA:continue
            state=receipt.get('state')
            if state not in ('running','retrying','confirmed','failed','paused'):continue
            if state=='confirmed':
                if receipt.get('verified') is not True:continue
                from remote_state import record
                remote=receipt.get('remote_state','deleted')
                if remote not in ('deleted','unavailable'):continue
                record(self.archive,row['root'],row['cid'],row['scope'],remote,'deletion receipt',checked=receipt.get('updated') or time.time())
                # Persist proof before local work. A retry consumes this receipt,
                # never issues the destructive remote request a second time.
                with self.archive.connect() as db:db.execute('UPDATE deletion_jobs SET receipt=? WHERE id=?',(json.dumps(receipt),row['id']))
                if row['mode']=='library':
                    if remote!='deleted':
                        state='failed'
                        receipt['error']='ChatGPT did not confirm deletion. Original local files were kept.'
                    else:
                        try:self.cleanup(row)
                        except Exception as error:
                            state='failed';receipt['error']='Remote deletion verified; retry local cleanup: '+str(error)
                elif remote=='deleted':
                    # Preserve the saved source bytes, not the indexed entry.
                    # Local-only conversations take a separate offline route.
                    self.archive.remove_local_chat(row['cid'])
                else:
                    state='failed'
                    receipt['error']='ChatGPT did not confirm deletion. Original local files were kept.'
            elif row['state']=='paused' and state in ('running','retrying'):continue
            with self.archive.connect() as db:db.execute('UPDATE deletion_jobs SET state=?,updated=?,error=?,receipt=? WHERE id=?',(state,time.time(),receipt.get('error',''),json.dumps(receipt),row['id']))
        # Completed metadata must not exhaust the browser's bounded active inbox.
        for row in self.rows():
            if row['state'] not in ('confirmed','cancelled','failed'):continue
            source=Path(row['root'])/'.viewer-queue/commands'/(row['id']+'.json')
            if source.exists():
                target=Path(row['root'])/'.viewer-queue/history'/row['run']/(row['id']+'.json');target.parent.mkdir(parents=True,exist_ok=True);os.replace(source,target)
    def cleanup(self,row):
        base=self.archive.data_dir/'deletion-recovery'/row['id'];index=read(base/'index.json')
        if index.get('cid')!=row['cid'] or index.get('scope')!=row['scope'] or index.get('root',row['root'])!=row['root']:raise ValueError('The recovery manifest does not match this chat/account')
        sources=index.get('sources')
        if sources is None:
            # Upgrade old receipts without inventing a backup or overwriting it.
            with self.archive.connect() as db:old=db.execute('SELECT path FROM chats WHERE id=?',(row['cid'],)).fetchone()
            sources=[]
            if old:
                path=Path(old['path']);copy=base/('source'+path.suffix)
                if not copy.is_file():raise ValueError('Original transcript backup is missing')
                from itertools import islice
                items=list(islice(self.archive.read_items(copy),2))
                if len(items)!=1 or items[0]['id']!=row['cid']:raise ValueError('An older backup cannot prove exclusive transcript ownership')
                with self.archive.connect() as db:shared=db.execute('SELECT 1 FROM chats WHERE id!=? AND path=? UNION SELECT 1 FROM manifest_entries WHERE cid!=? AND path=?',(row['cid'],str(path),row['cid'],str(path))).fetchone()
                sources=[dict(path=str(path),copy=str(copy),sha256=digest(copy),root=row['root'],exclusive=not shared)]
        self.files.refresh()
        with self.files.lock:current=[dict(f) for f in self.files.entries.values()]
        candidates=[f for f in sources if f.get('exclusive') and Path(f['root']).resolve()==Path(row['root']).resolve()]
        for f in index.get('files',[]):
            if Path(f['root']).resolve()!=Path(row['root']).resolve():continue
            path=Path(f['path']);uses={cid for item in current if item['target']==path for cid in item['conversations']}
            if not uses-{row['cid']}:candidates.append(f)
        # Validate everything before moving anything; shared files stay untouched.
        for f in candidates:
            path=Path(f['path']);copy=Path(f['copy'])
            if path.is_symlink() or not path.resolve().is_relative_to(Path(f['root']).resolve()):raise ValueError('A local file escaped its verified root')
            if not copy.is_file() or digest(copy)!=f['sha256']:raise ValueError('A recovery copy failed verification')
            if path.is_file() and digest(path)!=f['sha256']:raise ValueError('A local file changed since backup; it was left in place')
        for f in candidates:
            path=Path(f['path'])
            if not path.is_file():continue
            recovery=Path(f['root'])/'.viewer-queue/recovery'/row['id'];recovery.mkdir(parents=True,exist_ok=True)
            moved=recovery/(hashlib.sha256(str(path).encode()).hexdigest()[:16]+'-'+path.name)
            os.replace(path,moved)
            if digest(moved)!=f['sha256']:
                if not path.exists():os.replace(moved,path)
                raise ValueError('A local file changed during cleanup; its bytes were retained')
        self.archive.remove_local_chat(row['cid'])
        self.files.refresh()
    def status(self):
        rows=self.rows();bridges=[]
        # Scan each export's receipt folder at most once per status request.
        # An O(jobs × receipts) scan stalled earlier bulk queues.
        proof_indexes={root:self.indexed_receipts(root) for root in {
            row['root'] for row in rows if row['mode']=='library' and row['state'] not in ('confirmed','cancelled')
            and not (json.loads(row['receipt'] or '{}').get('verified') is True
                     and json.loads(row['receipt'] or '{}').get('remote_state','deleted')=='deleted')}}
        for root,scope in self.roots().items():
            bridge=read(root/'.viewer-queue/bridge.json')
            reset=read(root/'.viewer-queue/reconnect.json');connection=bridge.get('connection',{}) if bridge.get('scope')==scope else {}
            bridges.append(dict(root=str(root),scope=scope,connected=bridge.get('connected') is True and bridge.get('scope')==scope and time.time()-bridge.get('updated',0)<45,version=bridge.get('version',''),error=bridge.get('error',''),connection=connection,reconnecting=bool(reset.get('nonce') and connection.get('nonce')!=reset['nonce'] and time.time()-reset.get('updated',0)<90),fresh=time.time()-bridge.get('updated',0)<45))
        jobs=[dict({k:v for k,v in r.items() if k!='receipt'},remote_state=json.loads(r['receipt'] or '{}').get('remote_state',''),until=json.loads(r['receipt'] or '{}').get('until',0),message=json.loads(r['receipt'] or '{}').get('message',''),
                   proof_ready=self.has_verified_local_cleanup_proof(r,proof_indexes.get(r['root'],{})) if r['state'] not in ('confirmed','cancelled') else False) for r in rows]
        bridges+=self.browser.statuses()
        return dict(jobs=jobs,bridges=bridges,companion_folder=str(Path(__file__).parent/'integration/browser-companion'),adapter_folder=self.archive.settings().get('exporterBridgeFolder',''))
    def close(self):
        self.stop_event.set()
        if self.isolated and not self.worker:return
        self.control(False)
        if self.worker and self.worker is not threading.current_thread():self.worker.join(timeout=3)
        self.control(False)
