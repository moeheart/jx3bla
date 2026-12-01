"""Exercise pairing, recovery and one-time publication in an isolated recorder installation."""
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch

from data import RecountWriteback as writeback
from data.RecountFile import pack_payload, parsed_recount_path, parsed_uuid, read_payload
from data.ReplayLibrary import fingerprint
from replayer.RecountCredits import RecountCredits


class RecountWritebackTests(unittest.TestCase):
    uuid = '123::test_id::1796109466'
    started = 1796109466

    def setUp(self):
        current_time = patch.object(writeback.time, 'time', return_value=self.started)
        current_time.start()
        self.addCleanup(current_time.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = self.root / 'MY#DATA'
        userdata = self.game / 'account' / 'userdata'
        self.history = userdata / 'fight_stat'
        self.history.mkdir(parents=True)
        logs = userdata / 'combat_logs'
        logs.mkdir()
        self.jcl = logs / '2026-12-01-15-17-46-25人普通洛阳之战(835)-首领(123).jcl'
        self.jcl.write_text(f'0\t0\t{self.started}\t0\t1\t{{true,"{self.uuid}",0}}\n', encoding='utf-8')
        self.stamp = fingerprint(self.jcl)
        self.identity = (self.uuid, self.started)
        info = SimpleNamespace(recountMarkers=[
            (True, self.uuid, self.started, 0, 0, 0),
            (False, self.uuid, self.started + 10, 0, 0, 10000),
        ], map='25人普通洛阳之战', player={}, npc={})
        tracker = SimpleNamespace(rdps={'player': {}}, rhps={'player': {}},
                                  thps={'status': 'available', 'player': {}}, recountCredits=RecountCredits())
        self.actor = SimpleNamespace(bld=SimpleNamespace(info=info), combatTracker=tracker)
        self.config = SimpleNamespace(item={'general': {'jx3path': str(self.game), 'recountwriteback': 1}})
        self.database = self.root / 'cache' / 'writes.sqlite'
        self.writer = writeback.RecountWriteback(self.database)
        self.native = self.history / '2026-12-01-15-17-46_首领_10.fstt.jx3dat'

    def contents(self, uuid):
        raw = f'return {{"{uuid}","首领",[4]={self.started},[6]=10,[7]=10000}}'
        return pack_payload(raw.encode('utf8'))

    def complete(self, writer=None):
        return (writer or self.writer).complete(self.jcl, self.stamp, self.actor, self.config)

    def test_find_native_checks_id_and_searches_installed_accounts_for_imported_jcl(self):
        imported = self.root / '导入' / self.jcl.name
        imported.parent.mkdir()
        imported.write_bytes(self.jcl.read_bytes())
        self.native.write_bytes(self.contents('同一时间的另一场战斗'))
        parsed_recount_path(self.native).write_bytes(self.contents(self.uuid))
        self.assertIsNone(writeback.find_native(imported, self.identity, str(self.game)))
        correct = self.game / 'account-two' / 'userdata' / 'fight_stat' / '重命名.fstt.jx3dat'
        correct.parent.mkdir(parents=True)
        correct.write_bytes(self.contents(self.uuid)[:32])
        self.assertIsNone(writeback.find_native(imported, self.identity, str(self.game)))
        correct.write_bytes(self.contents(self.uuid))
        self.assertEqual(writeback.find_native(imported, self.identity, str(self.game)), correct)

    def test_only_completed_single_encounters_are_eligible(self):
        info = self.actor.bld.info
        opened, closed = info.recountMarkers
        for markers in ([], [opened], [closed], [opened, (*closed[:-1], 0)],
                        [opened, closed, (True, 'different', self.started, 0, 0, 0)]):
            with self.subTest(markers=markers):
                info.recountMarkers = markers
                self.assertIsNone(self.complete())
                self.assertFalse(self.database.exists())
        info.recountMarkers = [opened, closed]
        self.assertEqual(writeback.encounter_identity(info), self.identity)

    def test_current_difficulties_aliases_and_phase_boundary(self):
        for name in ('洛阳之战', '10人普通洛陽之戰', '25人普通洛阳之战', '25人英雄洛阳之战',
                     828, '835', 836):
            with self.subTest(name=name):
                self.assertTrue(writeback.scope_allowed(name, self.config, self.started))
        next_stage = 1797807600
        self.assertFalse(writeback.scope_allowed('835', self.config, next_stage))
        with patch.object(writeback.time, 'time', return_value=next_stage):
            self.assertFalse(writeback.scope_allowed('835', self.config, next_stage - 1))
            self.assertTrue(writeback.scope_allowed('835', self.config, next_stage))

    def test_noncurrent_and_unknown_encounters_require_explicit_opt_in(self):
        self.native.write_bytes(self.contents(self.uuid))
        dest = parsed_recount_path(self.native)
        for map_name, started in [('25人英雄冷龙峰', self.started), ('未知地图', self.started),
                                  (None, self.started), ('25人普通洛阳之战', 1793000000)]:
            with self.subTest(map_name=map_name, started=started):
                self.actor.bld.info.map = map_name
                self.actor.bld.info.recountMarkers[0] = (True, self.uuid, started, 0, 0, 0)
                self.assertFalse(writeback.scope_allowed(map_name, self.config, started))
                self.assertIsNone(self.complete())
                self.assertFalse(dest.exists())
                self.assertFalse(self.writer.done(self.uuid))
        self.actor.bld.info.map = '25人英雄冷龙峰'
        self.actor.bld.info.recountMarkers[0] = (True, self.uuid, self.started, 0, 0, 0)
        self.config.item['general']['recountwritebacknoncurrent'] = 1
        self.config.item['general']['recountwriteback'] = 0
        self.assertIsNone(self.complete())
        self.assertFalse(dest.exists())
        self.config.item['general']['recountwriteback'] = 1
        self.assertTrue(writeback.scope_allowed(self.actor.bld.info.map, self.config, self.started))
        self.assertEqual(self.complete(), dest)
        self.assertTrue(self.writer.done(self.uuid))

    def test_disabling_noncurrent_while_rendering_prevents_publication(self):
        from data.RecountExport import render_recount

        self.actor.bld.info.map = '25人英雄冷龙峰'
        self.config.item['general']['recountwritebacknoncurrent'] = 1
        self.native.write_bytes(self.contents(self.uuid))

        def disable_after_render(native, actor):
            output = render_recount(native, actor)
            self.config.item['general']['recountwritebacknoncurrent'] = 0
            return output

        with patch('data.RecountExport.render_recount', side_effect=disable_after_render) as render:
            self.assertIsNone(self.complete())
            render.assert_called_once()
        self.assertFalse(parsed_recount_path(self.native).exists())
        self.assertFalse(self.writer.done(self.uuid))
        self.assertEqual(list(self.history.iterdir()), [self.native])

    def test_excluded_pending_encounter_cannot_publish_a_late_sidecar(self):
        self.actor.bld.info.map = '25人英雄冷龙峰'
        self.config.item['general']['recountwritebacknoncurrent'] = 1
        self.assertIsNone(self.complete())
        self.assertTrue(self.writer.pending_hint)
        self.native.write_bytes(self.contents(self.uuid))
        self.config.item['general']['recountwritebacknoncurrent'] = 0
        restarted = writeback.RecountWriteback(self.database)
        library, errors = Mock(), Mock()
        library.previous_equipment.return_value = None
        with patch('data.ReplaySession.ReplaySession') as session:
            session.return_value.analyse.return_value = self.actor
            restarted.retry(self.config, library, 'version', lambda: True, errors)
        self.assertFalse(parsed_recount_path(self.native).exists())
        self.assertFalse(restarted.done(self.uuid))
        errors.assert_not_called()

    def test_existing_database_without_map_checks_raid_from_jcl_filename(self):
        self.jcl = self.jcl.rename(self.jcl.with_name(
            '2026-12-01-15-17-46-25人英雄冷龙峰(670)-首领(123).jcl'))
        self.actor.bld.info.map = '25人英雄冷龙峰'
        self.native.write_bytes(self.contents(self.uuid))
        self.database.parent.mkdir()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE writes(uuid TEXT PRIMARY KEY, jcl TEXT, size INTEGER, '
                       'mtime INTEGER, started INTEGER, output TEXT)')
            db.execute('INSERT INTO writes VALUES (?,?,?,?,?,NULL)',
                       (self.uuid, str(self.jcl), *fingerprint(self.jcl), self.started))
        restarted = writeback.RecountWriteback(self.database)
        library, errors = Mock(), Mock()
        library.previous_equipment.return_value = None
        with patch('data.ReplaySession.ReplaySession') as session:
            restarted.retry(self.config, library, 'version', lambda: True, errors)
            session.assert_not_called()
            self.assertFalse(parsed_recount_path(self.native).exists())
            self.config.item['general']['recountwritebacknoncurrent'] = 1
            session.return_value.analyse.return_value = self.actor
            restarted.retry(self.config, library, 'version', lambda: True, errors)
        self.assertTrue(restarted.done(self.uuid))
        self.assertTrue(parsed_recount_path(self.native).exists())
        errors.assert_not_called()

    def test_corrupt_copy_does_not_hide_a_renamed_matching_native(self):
        damaged = bytearray(self.contents(self.uuid))
        damaged[4] ^= 1
        self.native.write_bytes(damaged)
        valid = self.history / '备份战斗.fstt.jx3dat'
        valid.write_bytes(self.contents(self.uuid))
        self.assertEqual(writeback.find_native(self.jcl, self.identity, str(self.game)), valid)

    def test_native_id_matches_expected_text_in_ambiguous_codepage(self):
        # C2 A1 is both the GBK character 隆 and a valid two-byte UTF-8 sequence.
        uuid = 'actor::隆'
        self.native.write_bytes(pack_payload(f'return {{"{uuid}","首领"}}'.encode('gb18030')))
        self.assertEqual(writeback.find_native(self.jcl, (uuid, self.started), str(self.game)), self.native)

    def test_late_native_from_legacy_cache_retries_after_restart_without_upload(self):
        self.assertTrue(self.writer.remember_cached(self.jcl, self.stamp, SimpleNamespace(), self.config))
        library = Mock()
        library.previous_equipment.return_value = ({'p': 1}, {'p': 2}, {'p': 3})
        errors = Mock()
        restarted = writeback.RecountWriteback(self.database)
        with patch('data.ReplaySession.ReplaySession') as session:
            session.return_value.analyse.return_value = self.actor
            restarted.retry(self.config, library, 'version', lambda: True, errors)
            session.assert_not_called()
            self.native.write_bytes(self.contents(self.uuid))
            restarted.retry(self.config, library, 'version', lambda: False, errors)
            session.assert_not_called()
            restarted.retry(self.config, library, 'version', lambda: True, errors)
            session.return_value.analyse.assert_called_once_with(self.jcl, self.config, recount_only=True)
            self.assertEqual(session.return_value.playerEquipmentOwners, {'p': 3})
            restarted.retry(self.config, library, 'version', lambda: True, errors)
            session.assert_called_once()
        errors.assert_not_called()
        self.assertTrue(restarted.done(self.uuid))
        dest = parsed_recount_path(self.native)
        self.assertTrue(read_payload(dest).startswith(f'return {{"{parsed_uuid(self.uuid)}",'.encode()))
        self.assertEqual(self.native.read_bytes(), self.contents(self.uuid))
        # A user may remove their derivative. An explicit one-time receipt still wins.
        dest.unlink()
        self.assertIsNone(self.complete(writeback.RecountWriteback(self.database)))
        self.assertFalse(dest.exists())

    def test_unknown_name_conflict_keeps_both_files_and_no_receipt(self):
        self.native.write_bytes(self.contents(self.uuid))
        dest = parsed_recount_path(self.native)
        original = self.contents('其他记录')
        dest.write_bytes(original)
        with self.assertRaisesRegex(ValueError, '同名'):
            self.complete()
        self.assertEqual(dest.read_bytes(), original)
        self.assertEqual(self.native.read_bytes(), self.contents(self.uuid))
        self.assertFalse(self.writer.done(self.uuid))
        self.assertEqual(list(self.history.glob('.jx3bla-*.tmp')), [])

    def test_retry_resumes_after_conflicting_destination_is_moved(self):
        self.writer.remember(self.jcl, self.stamp, self.identity, self.actor.bld.info.map)
        self.native.write_bytes(self.contents(self.uuid))
        dest = parsed_recount_path(self.native)
        dest.write_bytes(self.contents('同名存档'))
        library = Mock()
        library.previous_equipment.return_value = None
        errors = Mock()
        with patch('data.ReplaySession.ReplaySession') as session, patch.object(writeback.time, 'monotonic') as clock:
            session.return_value.analyse.return_value = self.actor
            clock.return_value = 1
            self.writer.retry(self.config, library, 'version', lambda: True, errors)
            errors.assert_called_once()
            self.assertFalse(self.writer.done(self.uuid))
            clock.return_value = 2
            self.writer.retry(self.config, library, 'version', lambda: True, errors)
            session.assert_called_once()
            dest.rename(self.history / '玩家备份.jx3dat')
            clock.return_value = 120
            self.writer.retry(self.config, library, 'version', lambda: True, errors)
            errors.assert_called_once()
            self.assertTrue(self.writer.done(self.uuid))
        self.assertEqual((self.history / '玩家备份.jx3dat').read_bytes(), self.contents('同名存档'))

    def test_deactivation_during_background_analysis_keeps_job_pending(self):
        self.writer.remember(self.jcl, self.stamp, self.identity, self.actor.bld.info.map)
        self.native.write_bytes(self.contents(self.uuid))
        library = Mock()
        library.previous_equipment.return_value = None
        enabled = True
        def disable_during_analysis(*args, **kwargs):
            nonlocal enabled
            enabled = False
            return self.actor
        errors = Mock()
        with patch('data.ReplaySession.ReplaySession') as session:
            session.return_value.analyse.side_effect = disable_during_analysis
            self.writer.retry(self.config, library, 'version', lambda: enabled, errors)
            self.assertFalse(parsed_recount_path(self.native).exists())
            self.assertFalse(self.writer.done(self.uuid))
            self.assertTrue(self.writer.pending_hint)
        errors.assert_not_called()

    def test_known_probe_is_preserved_and_restored_if_upgrading_fails(self):
        self.native.write_bytes(self.contents(self.uuid))
        dest = parsed_recount_path(self.native)
        old = self.contents(self.uuid + '::JX3BLA-PROBE')
        dest.write_bytes(old)
        backup = self.history / '警长旧解析备份' / dest.name
        publish = writeback._publish_new

        def fail_after_backup(source, target):
            if source.suffix == '.tmp' and target == dest and backup.exists():
                raise OSError('模拟写入失败')
            publish(source, target)

        with patch.object(writeback, '_publish_new', side_effect=fail_after_backup):
            with self.assertRaisesRegex(OSError, '模拟写入失败'):
                self.complete()
        self.assertEqual(dest.read_bytes(), old)
        self.assertFalse(self.writer.done(self.uuid))
        self.assertEqual(self.complete(), dest)
        self.assertEqual(backup.read_bytes(), old)
        self.assertNotEqual(dest.read_bytes(), old)
        self.assertEqual(self.native.read_bytes(), self.contents(self.uuid))
        self.assertTrue(self.writer.done(self.uuid))

    def test_publication_survives_interruption_before_recording_receipt(self):
        self.native.write_bytes(self.contents(self.uuid))
        dest = parsed_recount_path(self.native)
        publish = writeback._publish_new

        def interrupt(source, target):
            publish(source, target)
            raise OSError('模拟发布后中断')

        with patch.object(writeback, '_publish_new', side_effect=interrupt):
            with self.assertRaisesRegex(OSError, '模拟发布后中断'):
                self.complete()
        self.assertFalse(self.writer.done(self.uuid))
        saved_stamp = fingerprint(dest)
        restarted = writeback.RecountWriteback(self.database)
        self.assertEqual(self.complete(restarted), dest)
        self.assertTrue(restarted.done(self.uuid))
        self.assertEqual(fingerprint(dest), saved_stamp)
        self.assertEqual(list(self.history.glob('.jx3bla-*.tmp')), [])

    def test_concurrent_clients_publish_once_and_share_a_single_receipt(self):
        self.native.write_bytes(self.contents(self.uuid))
        dest = parsed_recount_path(self.native)
        ready = Barrier(2)
        def client():
            writer = writeback.RecountWriteback(self.database)
            ready.wait(timeout=5)
            return self.complete(writer)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [pool.submit(client) for _ in range(2)]
            self.assertCountEqual([first.result(timeout=10), second.result(timeout=10)], [dest, None])
        self.assertTrue(self.writer.done(self.uuid))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT uuid, output FROM writes').fetchall(), [(self.uuid, str(dest))])
        self.assertCountEqual(self.history.iterdir(), [self.native, dest])


if __name__ == '__main__':
    unittest.main()
