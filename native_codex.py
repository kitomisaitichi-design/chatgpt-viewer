"""Local Codex discovery. Read metadata only; load conversation bodies on demand."""
import json, os, re, sqlite3, threading, time, urllib.parse
from contextlib import closing
from pathlib import Path

from discovery import is_junction

def homes():
    candidates=[configured_home()]
    if os.environ.get('CODEX_HOME'):candidates.append(Path.home()/'.codex')
    return list(dict.fromkeys(p.resolve() for p in candidates if p.is_dir()))

def configured_home():
    value=os.environ.get('CODEX_HOME')
    return (Path(value).expanduser() if value else Path.home()/'.codex').resolve()

def session_header(path):
    with Path(path).open(encoding='utf-8-sig') as stream:
        # The producer's first record identifies the format. Never infer it from a filename.
        line=stream.readline(1024*1024)
    record=json.loads(line)
    value=record.get('payload') if isinstance(record,dict) else None
    if not isinstance(value,dict) or record.get('type')!='session_meta' or not value.get('id'):
        raise ValueError('Not a native Codex session')
    if not (str(value.get('originator','')).startswith('codex') or value.get('cli_version')):
        raise ValueError('Session has no Codex producer metadata')
    return value

def conversation_metadata(value):
    """Retain producer metadata; titles and fork parent IDs are not agent evidence."""
    source=value.get('source')
    agent=source.get('subagent') if isinstance(source,dict) else None
    spawn=agent.get('thread_spawn',{}) if isinstance(agent,dict) else {}
    if not isinstance(spawn,dict):spawn={}
    def text(item):return item if isinstance(item,str) else ''
    return dict(workspace=text(value.get('cwd') or value.get('workspace')),
                is_subagent=value.get('is_subagent') is True or isinstance(source,dict) and 'subagent' in source or isinstance(source,str) and source.lower().startswith('subagent'),
                parent_id=text(value.get('parent_thread_id') or value.get('parent_id') or spawn.get('parent_thread_id')),
                agent_nickname=text(value.get('agent_nickname') or spawn.get('agent_nickname')))

def local_references(raw):
    refs=set()
    for message in raw.get('messages',[]):
        for part in message.get('content',{}).get('parts',[]):
            if isinstance(part,dict):
                value=part.get('asset_pointer') or part.get('path') or part.get('image_url')
                if isinstance(value,str):refs.add(value)
            elif isinstance(part,str):
                refs.update(m[1] or m[2] for m in re.finditer(r'!?\[[^\]\n]*\]\((?:<([^>]+)>|([^\s)]+))\)',part))
    return refs

def reference_path(value):
    if value.lower().startswith('file:'):
        url=urllib.parse.urlsplit(value)
        if url.netloc not in ('','localhost'):raise ValueError('Network paths are not local attachments')
        value=urllib.parse.unquote(url.path)
        if re.match(r'^/[a-zA-Z]:/',value):value=value[1:]
    if value.startswith(('\\\\','//')):raise ValueError('Network paths are not local attachments')
    if re.match(r'^[a-zA-Z][\w+.-]*:',value) and not re.match(r'^[a-zA-Z]:[/\\]',value):raise ValueError('Unsupported attachment URL')
    return Path(urllib.parse.unquote(value)).expanduser()

class NativeCodex:
    def __init__(self,archive):
        self.archive=archive;self.lock=threading.Lock();self.worker=None
        self.session_lock=threading.RLock()
        self.state=dict(running=False,found=0,errors=[],roots=[])
        from native_deletion import NativeDeletionQueue
        self.deletion_queue=NativeDeletionQueue(archive,session_lock=self.session_lock)
    def status(self):
        with self.lock:return dict(self.state,errors=list(self.state['errors']))
    def start(self):
        self.deletion_queue.start()
        with self.lock:
            if self.state['running']:return self.status_unlocked()
            self.state=dict(running=True,found=0,errors=[],roots=[str(p) for p in homes()])
            self.worker=threading.Thread(target=self.discover,daemon=True);self.worker.start()
            return self.status_unlocked()
    def status_unlocked(self):return dict(self.state)
    def discover(self):
        try:
            with self.archive.scan_connection():self._discover()
        except Exception as error:
            with self.lock:self.state['errors'].append(str(error))
        finally:
            with self.lock:self.state['running']=False
    def _discover(self):
        a=self.archive
        excluded_value=a.settings().get('nativeCodexExcludedSessions',[])
        excluded={str(cid) for cid in excluded_value} if isinstance(excluded_value,list) else set()
        for home in homes():
            titles={}
            for dbpath in sorted(home.glob('state_*.sqlite'),reverse=True)[:1]:
                try:
                    with closing(sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
                        columns={r[1] for r in db.execute('PRAGMA table_info(threads)')}
                        if {'id','title','rollout_path'}<=columns:
                            titles={r[0]:(r[1],r[2]) for r in db.execute('SELECT id,title,rollout_path FROM threads') if r[2]}
                except (OSError,sqlite3.Error) as error:
                    with self.lock:self.state['errors'].append('Using session headers. Title index unavailable: '+str(error))
            for name in ('sessions','archived_sessions'):
                root=home/name
                if not root.is_dir():continue
                for base,dirs,files in os.walk(root,followlinks=False):
                    dirs[:]=[d for d in dirs if not (Path(base)/d).is_symlink() and not is_junction(Path(base)/d)]
                    for filename in files:
                        if a.cache_stop.is_set():return
                        path=Path(base)/filename
                        if path.suffix.lower()!='.jsonl' or path.is_symlink():continue
                        try:
                            metadata=session_header(path);cid=str(metadata['id'])
                            if cid in excluded:continue
                            title=titles.get(cid)
                            # A state row must point at this exact session before its title is trusted.
                            if title and Path(title[1]).resolve()==path.resolve():metadata['title']=title[0]
                            entry=dict(id=cid,title=metadata.get('title') or path.stem,url='',json=str(path.relative_to(root)),chat_kind='codex',create_time=metadata.get('timestamp'),update_time=path.stat().st_mtime)
                            entry.update(conversation_metadata(metadata))
                            with self.session_lock:
                                with a.lock:
                                    current=a.settings().get('nativeCodexExcludedSessions',[])
                                    if isinstance(current,list) and cid in {str(value) for value in current}:continue
                                    a.register_manifest(entry,root/'native-codex-index.json',root)
                                a.publish_sources([a.live_sources[cid]] if cid in a.live_sources else [])
                            with self.lock:self.state['found']+=1
                        except (ValueError,OSError) as error:
                            with self.lock:
                                if len(self.state['errors'])<8:self.state['errors'].append(filename+': '+str(error))
                    time.sleep(.002)
        if a.ui_cache is not None:a.refresh_native_coverage()

    def close(self):
        self.deletion_queue.close()
