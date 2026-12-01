"""Exercise the recording setup against isolated, role-scoped Mingyi SQLite files."""
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from data.MingyiSettings import apply_all, check_role
from data.RecountFile import pack_payload


JCL = 'MY_CombatLogs.bEnable'
DUNGEON = 'MY_CombatLogs.bEnableInDungeon'
NEARBY = 'MY_CombatLogs.bNearbyAll'
RECOUNT = 'MY_Recount.bEnable'
SAVE = 'MY_Recount.bSaveHistoryOnExFi'
OTHER_MAPS = 'MY_CombatLogs.bEnableInOtherMaps'
ARENA = 'MY_CombatLogs.bEnableInArena'
ON = bytes.fromhex('74 0200 73 0100 76 73 0000 73 0100 64 62 01000000')
OFF = bytes.fromhex('74 0200 73 0100 76 73 0000 73 0100 64 62 00000000')


def database(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('CREATE TABLE data (key NVARCHAR(256) NOT NULL, value BLOB, PRIMARY KEY (key))')
        conn.executemany('INSERT INTO data (key, value) VALUES (?, ?)', values.items())
    return path


def read(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
        return dict(conn.execute('SELECT key, value FROM data'))


class MingyiSettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'my#data'
        self.root.mkdir()
        self.backups = Path(temporary.name) / 'backups'
        redirect = patch('data.MingyiSettings.get_writable_path', return_value=str(self.backups))
        redirect.start()
        self.addCleanup(redirect.stop)

    def role(self, uid, values=None):
        folder = self.root / f'{uid}@zhcn_hd'
        folder.mkdir()
        (folder / 'info.jx3dat').write_text(
            f'return {{uid="{uid}",name="测试角色{uid}",region="电信区",server="测试服",id={uid}}}',
            encoding='gbk')
        path = folder / 'config/settings.db'
        if values is not None:
            database(path, values)
        return path

    def test_check_uses_defaults_and_reflects_external_changes_without_writing(self):
        path = self.role('101', {JCL: ON, DUNGEON: ON, RECOUNT: ON})
        before = path.read_bytes()
        self.assertTrue(check_role(self.root, '101').ok)
        status = check_role(self.root, '101', writeback=True)
        self.assertFalse(status.ok)
        self.assertEqual(status.missing, ('脱离战斗时保存数据',))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.backups.exists())
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executemany('INSERT INTO data VALUES (?, ?)', [(SAVE, ON), (NEARBY, OFF)])
        self.assertEqual(check_role(self.root, '101', writeback=True).missing, ('保存所有角色记录',))
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute('DELETE FROM data WHERE key=?', (NEARBY,))
        self.assertTrue(check_role(self.root, '101', writeback=True).ok)

    def test_all_roles_with_no_logs_preserve_optional_flags_and_an_unused_global_db(self):
        initial = {NEARBY: OFF, SAVE: OFF, OTHER_MAPS: ON, ARENA: OFF, 'Other.module': b'\x00untouched'}
        first = self.role('101', initial)
        second = self.role('102', {SAVE: ON})
        third = self.role('103')  # This identified role has never created a settings database.
        common = database(self.root / '!all-users@zhcn_hd/config/settings.db', {DUNGEON: OFF})
        original_global = common.read_bytes()
        self.assertFalse(check_role(self.root, '103').ok)
        self.assertFalse(third.exists())
        result = apply_all(self.root)
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(result.roles, 3)
        required_in_db = {JCL: ON, DUNGEON: ON, RECOUNT: ON}
        self.assertEqual(read(first), {**initial, **required_in_db, NEARBY: ON})
        self.assertEqual(read(second), {SAVE: ON, **required_in_db})
        self.assertEqual(read(third), required_in_db)
        self.assertEqual(common.read_bytes(), original_global)
        backups = [read(p) for p in Path(result.backup_dir).rglob('*.db')]
        self.assertIn(initial, backups)
        self.assertIn({SAVE: ON}, backups)

        result = apply_all(self.root, writeback=True)
        self.assertFalse(result.errors, result.errors)
        self.assertEqual((result.updated_files, result.changed_keys), (2, 2))
        for uid in ('101', '102', '103'):
            self.assertTrue(check_role(self.root, uid, writeback=True).ok)
        unchanged = [p.read_bytes() for p in (first, second, third, common)]
        batches = set(self.backups.iterdir())
        repeat = apply_all(self.root, writeback=True)
        self.assertFalse(repeat.errors, repeat.errors)
        self.assertEqual((repeat.updated_files, repeat.changed_keys), (0, 0))
        self.assertEqual([p.read_bytes() for p in (first, second, third, common)], unchanged)
        self.assertEqual(set(self.backups.iterdir()), batches)

    def test_inherited_shared_preset_explicit_independence_and_per_key_routing(self):
        inherited_a = self.role('101', {JCL: OFF, DUNGEON: OFF})
        inherited_b = self.role('102', {RECOUNT: OFF})
        independent = self.role('103', {DUNGEON: OFF})
        independent.parent.joinpath('usersettings-preset.jx3dat').write_text('return ""', encoding='ascii')
        global_config = self.root / '!all-users@zhcn_hd/config'
        global_db = database(global_config / 'settings.db', {RECOUNT: OFF})
        preset = database(global_config / 'settings/raid/role/settings.db', {DUNGEON: OFF, OTHER_MAPS: OFF})
        (global_config / 'usersettings-preset.jx3dat').write_bytes(pack_payload(b'return "raid"'))
        server_db = database(self.root / '#电信区_测试服@zhcn_hd/config/settings.db', {JCL: OFF})
        routing = ('return {["MY_CombatLogs.bEnable"]=2,["MY_CombatLogs.bEnableInDungeon"]=1,'
                   '["MY_Recount.bEnable"]=3}')
        (inherited_a.parent / 'usersettings-location-override.jx3dat').write_text(routing, encoding='ascii')
        original_b = inherited_b.read_bytes()
        result = apply_all(self.root, writeback=True)
        self.assertFalse(result.errors, result.errors)
        self.assertEqual(result.roles, 3)
        self.assertEqual(read(inherited_a), {JCL: OFF, DUNGEON: ON})
        self.assertEqual(inherited_b.read_bytes(), original_b)
        self.assertEqual(read(global_db), {RECOUNT: ON})
        self.assertEqual(read(server_db), {JCL: ON})
        self.assertEqual(read(independent), {JCL: ON, DUNGEON: ON, RECOUNT: ON, SAVE: ON})
        self.assertEqual(read(preset), {JCL: ON, DUNGEON: ON, RECOUNT: ON, SAVE: ON, OTHER_MAPS: OFF})
        for uid in ('101', '102', '103'):
            self.assertTrue(check_role(self.root, uid, writeback=True).ok)

    def test_damaged_role_is_reported_and_its_original_file_is_preserved(self):
        damaged = self.role('101')
        damaged.parent.mkdir()
        damaged.write_bytes(b'not a valid settings database')
        self.role('102', {})
        status = check_role(self.root, '101')
        self.assertFalse(status.ok)
        self.assertTrue(status.error)
        result = apply_all(self.root)
        self.assertTrue(result.errors)
        self.assertEqual(damaged.read_bytes(), b'not a valid settings database')
        self.assertTrue(check_role(self.root, '102').ok)

    def test_failed_database_write_is_atomic_and_can_be_retried(self):
        path = self.role('101', {ARENA: OFF})

        def fail_after_first_insert(conn, keys):
            conn.execute('INSERT INTO data VALUES (?, ?)', (keys[0], ON))
            raise sqlite3.OperationalError('disk I/O error')

        with patch('data.MingyiSettings._enable', side_effect=fail_after_first_insert) as writer:
            failure = apply_all(self.root, writeback=True)
        self.assertTrue(failure.errors)
        writer.assert_called_once()
        self.assertEqual(read(path), {ARENA: OFF})
        retried = apply_all(self.root, writeback=True)
        self.assertFalse(retried.errors, retried.errors)
        self.assertEqual(read(path), {ARENA: OFF, JCL: ON, DUNGEON: ON, RECOUNT: ON, SAVE: ON})

    def test_new_database_can_be_retried_after_backup_is_unavailable(self):
        new = self.role('101')
        self.backups.write_bytes(b'file in place of the backup directory')
        failed = apply_all(self.root)
        self.assertTrue(failed.errors)
        self.assertFalse(new.exists())
        self.backups.unlink()
        retried = apply_all(self.root)
        self.assertFalse(retried.errors, retried.errors)
        self.assertEqual(read(new), {JCL: ON, DUNGEON: ON, RECOUNT: ON})

    def test_refresh_reads_only_the_selected_role_even_with_identical_names(self):
        first = self.role('101', {JCL: ON, DUNGEON: ON, RECOUNT: ON})
        second = self.role('102', {DUNGEON: OFF})
        for path in (first, second):
            uid = path.parent.parent.name.partition('@')[0]
            (path.parent.parent / 'info.jx3dat').write_text(
                f'return {{uid="{uid}",name="同名",server="服{uid}"}}', encoding='gbk')
        before = [path.read_bytes() for path in (first, second)]
        self.assertTrue(check_role(self.root, '101').ok)
        self.assertFalse(check_role(self.root, '102').ok)
        self.assertTrue(check_role(self.root, '同名').error)
        self.assertEqual([path.read_bytes() for path in (first, second)], before)
        self.assertFalse(self.backups.exists())
