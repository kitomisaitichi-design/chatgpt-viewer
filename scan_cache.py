"""Checkpoints for local discovery. Chat text stays in the existing search index."""
import json
from pathlib import Path

from chat_types import MODELS, PRODUCT_FIELDS


def stamp(stat):
    # Exporters frequently replace files atomically and restore their timestamps.
    return f'{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}:{stat.st_ctime_ns}'


def matches(saved, stat):
    # Compatible for foreground reads and duplicate ranking only. The scanner
    # revalidates old two-part stamps against the saved rows once.
    return saved in (stamp(stat), f'{stat.st_mtime_ns}:{stat.st_size}')


def same_indexed_content(db, item):
    """Avoid rewriting FTS and vectors when only the file identity changed."""
    cid = item['id']
    chat = db.execute('SELECT title,count,source_updated FROM chats WHERE id=?', (cid,)).fetchone()
    if not chat or tuple(chat) != (item['title'],len(item['messages']),item.get('updated',0)):
        return False
    rows = db.execute('SELECT role,channel,text,time,visible,extras FROM messages WHERE cid=? ORDER BY seq', (cid,))
    for m in item['messages']:
        row = next(rows, None)
        if not row or tuple(row) != (m['role'],m['channel'],m['text'],m['time'],m['visible'],
                                     json.dumps(m.get('extras') or {},ensure_ascii=False)):
            return False
    return next(rows, None) is None


def is_manifest(path):
    name = path.name.lower()
    return name in ('conversation-index.json', 'viewer-handoff.json') or (
        'portable-state' in name and name.endswith('.json'))


def manifest_source(entry, parent, root, resolved):
    """Use the same boundary and JSON preference on a cache hit and a miss."""
    for key in ('json', 'markdown'):
        value = entry.get(key)
        if not isinstance(value, str) or not value:
            continue
        path = parent / value
        if path not in resolved:
            candidate = path.resolve()
            resolved[path] = str(candidate) if candidate.is_relative_to(root) and candidate.is_file() else ''
        if resolved[path]:
            return resolved[path]
    return ''


# Only data used to enrich a newly discovered conversation. Full exporter
# records (including attachments) remain in manifest_entries, once per source.
SUMMARY_KEYS = frozenset((*MODELS, *PRODUCT_FIELDS, 'id', 'json', 'markdown',
    'project', 'projectId', 'create_time', 'update_time', 'url', 'is_starred',
    'pinned', 'pinned_time', 'kind_evidence', 'originator', 'metadata',
    'is_free_account', 'is_free_user', 'account_plan', 'plan_type'))


def summary(entry, source):
    return [{k: v for k, v in entry.items() if k in SUMMARY_KEYS}, source]


def cached_manifest(db, manifest, root, fingerprint, resolved):
    row = db.execute('SELECT summary FROM scan_manifests WHERE path=? AND root=? AND stamp=?',
                     (str(manifest), str(root), fingerprint)).fetchone()
    if not row:
        return None
    try:
        items = json.loads(row[0])
        # Files can arrive after their manifest or switch from Markdown to JSON.
        if all(manifest_source(entry, manifest.parent, root, resolved) == old
               for entry, old in items):
            return items
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def prefer_json(prior, path, stat, updated):
    """Prefer the export's update time, then file time. Keep ties stable."""
    if not prior or prior['path'] == str(path) or path.suffix.lower() != '.json':
        return True
    other = Path(prior['path'])
    if other.suffix.lower() != '.json':
        return True
    try:
        previous = other.stat()
    except OSError:
        return True
    if not matches(prior['fingerprint'], previous):
        return True
    old = prior['source_updated'] or 0
    if updated and old and updated != old:
        return updated > old
    if bool(updated) != bool(old):
        return bool(updated)
    return stat.st_mtime_ns > previous.st_mtime_ns
