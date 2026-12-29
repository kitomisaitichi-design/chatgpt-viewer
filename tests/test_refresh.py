"""Exercise real archive checkpoints and refreshes across interruptions."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from native_codex import NativeCodex
from viewer import Archive


def chat(cid, text, updated=10):
    return dict(id=cid, title=cid, update_time=updated,
                messages=[dict(role='user', content=text)])


class Refresh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / 'export'
        self.folder.mkdir()
        self.a = Archive(self.base/'data', background_process=False)
        self.addCleanup(self.a.close)

    def write(self, name, data):
        path = self.folder / name
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def scan(self):
        self.a.scan(self.folder, 0)
        self.assertEqual(self.a.status['errors'], [])
        return self.a.status

    def read(self, cid):
        with self.a.connect() as db:
            return db.execute('SELECT text FROM messages WHERE cid=?', (cid,)).fetchone()[0]

    def test_overlapping_exports_can_fall_back_to_part_of_a_cached_array(self):
        bulk = self.write('conversations.json', [chat('one', 'a'), chat('two', 'old')])
        self.scan()
        newer = self.write('single.json', chat('two', 'current', 20))
        self.scan()
        self.assertEqual(self.read('two'), 'current')
        with patch.object(self.a, 'read_items', side_effect=AssertionError('Unnecessary parse')):
            self.assertEqual(self.scan()['indexed'], 0)
        newer.rename(self.base / 'removed-from-folder')
        self.assertEqual(self.scan()['indexed'], 1)
        self.assertEqual(self.read('two'), 'old')
        self.assertEqual({c['path'] for c in self.a.catalog()}, {str(bulk)})
        self.assertEqual(self.scan()['indexed'], 0)

    def test_undated_duplicate_cannot_displace_a_dated_export(self):
        self.write('original.json',chat('saved','with date',5))
        self.scan()
        self.write('copy.json',chat('saved','no date',0))
        self.assertEqual(self.scan()['indexed'],0)
        self.assertEqual(self.read('saved'),'with date')

    def test_cancellation_does_not_checkpoint_the_rest_of_an_array(self):
        self.write('conversations.json', [chat('first', '1'), chat('other', '2')])
        flag = threading.Event()
        store = self.a.store
        def interrupt(*args):
            store(*args)
            flag.set()
        with patch.object(self.a, 'store', side_effect=interrupt):
            self.a.scan(self.folder, 0, flag)
        self.assertEqual([c['id'] for c in self.a.catalog()], ['first'])
        self.assertEqual(self.scan()['indexed'], 1)
        self.assertEqual(self.read('other'), '2')
        self.assertEqual(self.scan()['indexed'], 0)

    def test_same_size_and_time_replacement_then_unchanged_manifest(self):
        self.write('conversation-index.json', {'entries': [
            dict(id='chat', json='chat.json', project={'name':'Workshop'})]})
        self.assertEqual(self.scan()['indexed'], 0)
        self.assertEqual(self.a.coverage()['missing'], 1)
        path = self.write('chat.json', chat('chat', 'old'))
        self.assertEqual(self.scan()['added'], 1)
        before = path.stat()
        replacement = self.write('part.tmp', chat('chat', 'new'))
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(path)
        self.assertEqual(path.stat().st_size, before.st_size)
        with patch('viewer.read_metadata', side_effect=AssertionError('Reopened metadata')):
            self.assertEqual(self.scan()['updated'], 1)
            self.assertEqual(self.scan()['cachedManifests'], 1)
        self.assertEqual(self.read('chat'), 'new')
        self.assertEqual(self.a.catalog()[0]['project'], 'Workshop')
        self.assertEqual(self.a.coverage()['missing'], 0)

    def test_partially_written_export_preserves_reader_and_other_updates(self):
        self.write('conversations.json',[chat('old','readable')])
        self.scan()
        self.a.enable_ui_cache()
        self.a.cache_thread.join(5)
        self.write('conversations.json',[dict(id='old',messages=[]),chat('new','added')])
        self.a.scan(self.folder,0)
        self.assertTrue(self.a.status['errors'])
        self.assertEqual(self.read('new'),'added')
        self.assertEqual(self.a.foreground_page('old')['messages'][0]['text'],'readable')
        self.assertEqual(self.a.message_fragment('old',0)['text'],'readable')
        self.write('conversations.json',[chat('old','finished'),chat('new','added')])
        self.scan()
        self.assertEqual(self.a.foreground_page('old')['messages'][0]['text'],'finished')

    def test_stale_preferences_and_pinned_export_cannot_revive_removals(self):
        self.write('source.json', chat('hidden', 'private'))
        self.scan()
        self.a.remove_local_chat('hidden')
        self.a.save_settings({'deletedLocalChats': ['earlier']})
        self.write('conversation-index.json', {'entries': [
            dict(id='hidden', json='source.json', pinned=True)]})
        self.scan()
        self.assertEqual(self.a.catalog(), [])
        self.assertEqual(set(self.a.settings()['deletedLocalChats']), {'hidden', 'earlier'})
        with self.a.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM organization WHERE cid='hidden'").fetchone())

    def test_missing_folder_does_not_cancel_working_selection_or_break_retry(self):
        self.write('one.json', chat('one', 'reading'))
        self.scan()
        for _ in range(2):
            with self.assertRaises((OSError, ValueError)):
                self.a.request_scan(self.folder/'missing', 0)
            self.assertEqual(self.a.settings()['scan_start'], str(self.folder))
            self.assertEqual(self.read('one'), 'reading')
            self.assertTrue(self.a.request_scan(self.folder, 0))
            self.a._scan_thread.join(10)
            self.assertFalse(self.a.status['scanning'])
            self.assertEqual(self.a.status['errors'], [])

    def test_stale_tab_cannot_resume_discovery_or_change_the_source(self):
        self.a.save_settings(dict(refreshOnReturn=True,scan_start=str(self.folder),scan_up=0))
        self.a.enable_ui_cache()
        self.a.cache_thread.join(5)
        def automatic(folder):
            return self.a.request_scan(folder,0,automatic='refreshOnReturn')
        self.assertFalse(automatic(self.base))
        self.assertTrue(automatic(self.folder))
        self.a._scan_thread.join(10)
        self.assertFalse(automatic(self.folder))
        self.a.status['finished']=0
        self.a.stop_scan()
        self.assertFalse(automatic(self.folder))
        self.assertTrue(self.a.ui_cache['settings']['scanPaused'])

    def test_shared_profile_does_not_skip_local_fts_migration(self):
        from preferences import attach
        profile=self.base/'profile.json'
        profile.write_text(json.dumps(dict(schema='offline-chat-viewer/preferences-v1',
                                           settings=dict(ftsRowMapV1=True,theme='light'))))
        attach(self.a,profile)
        self.assertEqual(self.a.settings()['theme'],'light')
        self.assertNotIn('ftsRowMapV1',self.a.settings())

    def test_idle_polls_retain_schedule_and_follow_changes_from_another_tab(self):
        self.a.save_settings(dict(scan_start=str(self.folder), scan_up=0, scanPaused=False,
                                  autoRefresh=True, refreshOnReturn=True, rescanIntervalMinutes=5,
                                  positions={'saved':7}, theme='light'))
        self.a.enable_ui_cache()
        self.a.cache_thread.join(5)
        initial = self.a.state(limit=5)
        self.assertEqual(initial['settings']['positions'], {'saved':7})
        for interval, enabled in [(5,True),(15,False),(30,True)]:
            self.a.save_settings(dict(autoRefresh=enabled, refreshOnReturn=enabled,
                                      rescanIntervalMinutes=interval))
            with patch.object(self.a, 'connect', side_effect=AssertionError('Polled SQLite')):
                for _ in range(2):
                    settings = self.a.state(since=initial['revision'], limit=5)['settings']
                    self.assertIs(settings.get('autoRefresh'), enabled)
                    self.assertIs(settings.get('refreshOnReturn'), enabled)
                    self.assertEqual(settings.get('rescanIntervalMinutes'), interval)
                    self.assertNotIn('positions', settings)

    def test_incremental_poll_is_in_memory(self):
        self.write('one.json', chat('one', 'reading'))
        self.scan()
        self.a.enable_ui_cache()
        self.a.cache_thread.join(5)
        with patch.object(self.a, 'connect', side_effect=AssertionError('Polled SQLite')):
            state = self.a.state(limit=1, priority='one')
            self.assertEqual(state['chats'][0]['id'], 'one')
            self.assertIsNone(self.a.state(since=state['revision'],limit=1)['chats'])

    def test_message_search_reuses_the_loaded_catalog(self):
        self.write('one.json',chat('one','repeated repeated helpful words'))
        self.scan()
        original=self.a.search('helpful wrods','exact_typo')
        self.assertEqual(original['results'][0]['cid'],'one')
        self.a.enable_ui_cache()
        self.a.cache_thread.join(5)
        with patch.object(self.a,'catalog',side_effect=AssertionError('Reloaded catalog')), \
             patch.object(self.a,'coverage',side_effect=AssertionError('Rechecked export files')):
            for _ in range(2):
                self.assertEqual(self.a.search('helpful wrods','exact_typo'),original)

    def test_native_header_fallback_disappearance_and_recovery(self):
        home = self.base / 'profile #1'
        sessions = home / 'sessions'
        sessions.mkdir(parents=True)
        (home/'state_9.sqlite').write_bytes(b'cannot open this optional title index')
        session = sessions/'session.jsonl'
        rows = [dict(type='session_meta',payload=dict(id='sample',originator='codex_cli_rs')),
                dict(type='response_item',payload=dict(type='message',role='user',
                    content=[dict(type='input_text',text='hello')]))]
        session.write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf-8')
        self.a.enable_ui_cache()
        self.a.cache_thread.join(5)
        n = NativeCodex(self.a)
        self.addCleanup(n.close)
        with patch('native_codex.homes',return_value=[home]):
            n.discover()
            self.assertEqual([c['id'] for c in self.a.state()['chats']], ['sample'])
            self.assertTrue(n.status()['errors'])
            moved = session.rename(home/'moved.jsonl')
            n.discover()
            self.assertEqual(self.a.state()['chats'], [])
            self.assertEqual(self.a.state()['coverage']['missingNative'], 1)
            self.assertFalse(self.a.removed_ids())
            moved.rename(session)
            n.discover()
            self.assertEqual(self.a.state()['coverage']['missingNative'], 0)
            self.assertEqual([c['id'] for c in self.a.state()['chats']], ['sample'])
            self.assertEqual(self.a.foreground_page('sample')['total'], 1)
