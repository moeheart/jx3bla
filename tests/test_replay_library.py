import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import zlib
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS

from data.ReplayLibrary import (ReplayLibrary, discover_recorder_profiles, discover_recorders,
                                fingerprint, list_logs, signature)
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'record.jcl'
        self.path.write_bytes(b'example')
        self.stamp = fingerprint(self.path)
        self.library = ReplayLibrary(self.root/'cache'/'replays.sqlite3')
        self.result = NS(bossAnalyseName='首领',mapDetail='副本',server='服',timestamp=10,
                         battleTime=1000,win=1,statDict=[dict(name='队友',occ='2h')],
                         occResult={'队友':{'result':{'overall':{}}}},potList=[],
                         bh=NS(log={'environment':[]},startTime=50,finalTime=1050))
        self.session = NS(playerEquipment={'42':{'slot':'weapon'}},playerEquipmentAnalysed={},
                          playerEquipmentOwners={'42':('服','队友')})

    def test_directory_discovery_lists_every_role_and_duplicate_names(self):
        data = self.root/'MY#DATA'
        for account, names in [('first',('全名','同名')),('second',('同名',))]:
            for role in names:
                (data/account/role).mkdir(parents=True)
            (data/account/'userdata/combat_logs').mkdir(parents=True)
            (data/account/'config').mkdir()
        self.assertCountEqual(discover_recorders(str(data)),
            [('全名',data/'first/userdata/combat_logs'),('同名',data/'first/userdata/combat_logs'),
             ('同名',data/'second/userdata/combat_logs')])

    def test_renamed_role_uses_newest_directory_and_own_fight_time(self):
        from FileLookUp import FileLookUp
        from data.RecountFile import pack_payload

        data = self.root / 'MY#DATA'
        roles = (('123', '旧名', '新名@山海相逢'), ('456', '新名@山海相逢', '新名@山海相逢'),
                 ('789', '无战斗', '无战斗'))
        for uid, old, latest in roles:
            account = data / f'{uid}@zhcn_hd'
            for name, stamp in ((old, 1999990000), (latest, 1999990010)):
                directory = account / name
                directory.mkdir(parents=True, exist_ok=True)
                os.utime(directory, (stamp, stamp))
            (account / 'userdata/combat_logs').mkdir(parents=True)
            (account / 'info.jx3dat').write_bytes(
                f'return {{name="{old}",uid="{uid}",server="眉间雪"}}'.encode('gb18030'))
        first, second = [data / f'{uid}@zhcn_hd/userdata/combat_logs' for uid in ('123', '456')]
        def marker(uid, when):
            return f'zhcn_hd::无界区_眉间雪::{when}::0::42/1::U{uid}/42'

        # Copied files retain their recorder UID. File mtimes can be newer than the fight.
        for path, uid, when in ((first / '2026-12-01-15-17-46-副本.jcl', '123', 1796109466),
                                (first / '2026-12-12-03-05-01-借来的.jcl', '999', 1797015901)):
            path.write_bytes(f'0\t0\t{when}\t0\t1\t{{true,"{marker(uid, when)}",0}}'.encode('gb18030'))
            os.utime(path, (2000000000, 2000000000))
        history = second.parent / 'fight_stat'
        history.mkdir()
        (history / '手动改名.fstt.jx3dat').write_bytes(pack_payload(
            f'return {{"{marker("456", 1795675122)}","首领"}}'.encode('gb18030')))
        result = discover_recorder_profiles(str(data))
        self.assertEqual([(r.name, r.uid, r.last_battle) for r in result],
                         [('新名@山海相逢', '123', 1796109466), ('新名@山海相逢', '456', 1795675122),
                          ('无战斗', '789', None)])
        self.assertEqual((result[0].aliases, result[0].server), (('旧名',), '眉间雪'))
        lookup = FileLookUp()
        lookup.jx3path, lookup.dataType = str(data), 'jcl'
        lookup.getBasePath('旧名')
        self.assertEqual(Path(lookup.basepath), first)

    def test_shared_account_folder_keeps_characters_and_attributes_time_to_the_recorder(self):
        data = self.root / 'MY#DATA'
        account = data / '普通账号'
        logs = account / 'userdata/combat_logs'
        logs.mkdir(parents=True)
        for name in ('甲', '乙'):
            (account / name).mkdir()
        for i, (recorder, teammate, uid, when) in enumerate((
                ('甲', '乙', '123', 1795675122), ('乙', '甲', '456', 1796109466))):
            marker = f'zhcn_hd::电信区_梦江南::{when}::0::192/2::U{uid}/42'
            (logs / f'备份{i}.jcl').write_bytes((
                f'1\t1\t{when}\t1\t4\t{{192,"{teammate}·梦江南",0}}\n'
                f'1\t1\t{when}\t1\t1\t{{true,"{marker}",0}}\n'
                f'1\t1\t{when}\t1\t4\t{{42,"{recorder}·梦江南",0}}\n').encode('utf8'))
        result = discover_recorder_profiles(str(data))
        self.assertEqual([(r.name, r.uid, r.last_battle) for r in result],
                         [('乙', '456', 1796109466), ('甲', '123', 1795675122)])

    def test_restart_restores_notes_ids_and_equipment_without_raw_log(self):
        self.library.save(self.path,self.stamp,'v',self.result,self.session)
        self.result.potList.append(['队友','2h',0,'首领','[手动] 测试',[],1])
        self.result.occResult['队友']['result']['overall']['shortID']=12
        self.library.save_notes(self.path,self.stamp,'v',self.result)
        reopened = ReplayLibrary(self.library.path)
        files = list_logs(self.root)
        self.assertEqual(reopened.summaries(self.root,files,'v')[self.path].potList,self.result.potList)
        restored, equipment = reopened.load(self.path,self.stamp,'v')
        self.assertEqual(restored.occResult,self.result.occResult)
        self.assertEqual(restored.bh.startTime,50)
        self.assertEqual(equipment[2],self.session.playerEquipmentOwners)
        self.assertIsNone(reopened.load(self.path,self.stamp,'changed-settings'))
        annotations = reopened.annotations(self.path, self.stamp)
        self.assertEqual((annotations.potList, annotations.links), (self.result.potList, {'队友': 12}))
        self.path.write_bytes(b'changed log')
        self.assertEqual(reopened.summaries(self.root,list_logs(self.root),'v'),{})
        self.assertIsNone(reopened.load(self.path,fingerprint(self.path),'v'))
        self.assertIsNone(reopened.annotations(self.path, fingerprint(self.path)))

    def test_unreadable_cached_payload_can_be_reanalysed(self):
        self.library.save(self.path,self.stamp,'v',self.result,self.session)
        with closing(sqlite3.connect(self.library.path)) as db, db:
            db.execute('update replay set result=?',(b'bad',))
        self.assertIsNone(self.library.load(self.path,self.stamp,'v'))

    def test_first_nerf_reopens_initial_history_and_rechecks_only_old_post_update_cache(self):
        self.result.bossAnalyseName, self.result.mapDetail = '史朝义', '25人普通洛阳之战'
        self.result.combatTracker = {'thps': dict(get_thps_config(self.result.mapDetail, '史朝义'),
                                                 status='available', modelRevision=THPS_MODEL_REVISION)}
        self.result.potList = [['队友', '2h', 0, '史朝义', '手动批注', [], 1]]
        self.result.occResult['队友']['result']['overall']['shortID'] = 42
        for when, cached, recheck in ((1797202799, None, False), (1797202800, None, True),
                                      (1797202800, '161', True), (1797202800, '162', False)):
            with self.subTest(when=when, cached=cached):
                self.result.timestamp = when
                self.library.save(self.path, self.stamp, 'v', self.result, self.session)
                with closing(sqlite3.connect(self.library.path)) as db, db:
                    meta = json.loads(zlib.decompress(db.execute('SELECT summary FROM replay').fetchone()[0]))
                    self.assertEqual(meta.pop('gameEdition'), '161' if when < 1797202800 else '162')
                    if cached:
                        meta['gameEdition'] = cached
                    db.execute('UPDATE replay SET summary=?', (zlib.compress(json.dumps(meta).encode()),))
                self.assertEqual(self.library.load(self.path, self.stamp, 'v') is None, recheck)
                self.assertEqual(self.path not in self.library.summaries(self.root, list_logs(self.root), 'v'), recheck)
                notes = self.library.annotations(self.path, self.stamp)
                self.assertEqual((notes.potList, notes.links), (self.result.potList, {'队友': 42}))

    def test_only_affected_unconfirmed_results_need_victory_check(self):
        cases = (
            ('突利和顺', '25人普通洛阳之战', 0, True),
            ('突利和顺', '25人英雄洛阳之战', 0, True),
            ('突利和顺', '25人普通洛阳之战', 1, False),
            ('突利和顺', '25人英雄洛阳之战', 1, False),
            ('田承嗣', '25人普通洛阳之战', 0, True),
            ('突利和顺', '10人普通洛阳之战', 0, True),
            ('田承嗣', '洛阳之战', 0, True),
            ('伊曼双子', '洛阳之战', 0, True),
            ('阿史那承庆', '洛阳之战', 0, True),
            ('史朝义', '25人普通洛阳之战', 0, True),
            ('阿史那承庆', '25人英雄洛阳之战', 0, True),
            ('阿史那承庆', '25人英雄阆风悬城', 0, False),
            ('叶葵', '10人普通会战弓月城', 1, True),
            ('尹雪尘', '未知地图', 1, True),
            ('年勒', '25人英雄太极宫', 1, False),
            ('阿史那承庆', '25人英雄洛阳之战', 1, False),
        )
        for boss, map_name, win, needs_replay in cases:
            with self.subTest(boss=boss, map=map_name, win=win):
                self.result.bossAnalyseName, self.result.mapDetail, self.result.win = boss, map_name, win
                params = get_thps_config(map_name, boss)
                self.result.combatTracker = {'thps': {'status': 'available', 'modelRevision': THPS_MODEL_REVISION,
                                                      **params}} if params else {}
                self.library.save(self.path, self.stamp, 'v', self.result, self.session)
                # Pre-fix summaries stored the verdict without its evidence revision.
                with closing(sqlite3.connect(self.library.path)) as db, db:
                    summary = db.execute('SELECT summary FROM replay').fetchone()[0]
                    meta = json.loads(zlib.decompress(summary))
                    meta.pop('luoyangVictoryRevision', None)
                    meta['tuliVictoryChecked'] = True
                    db.execute('UPDATE replay SET summary=?', (zlib.compress(json.dumps(meta).encode()),))

                self.result.potList = [['队友', '2h', 0, boss, '[手动] 保留批注', [], 1]]
                self.result.occResult['队友']['result']['overall']['shortID'] = 17
                self.library.save_notes(self.path, self.stamp, 'v', self.result)
                reopened = ReplayLibrary(self.library.path)
                self.assertEqual(reopened.load(self.path, self.stamp, 'v') is None, needs_replay)
                self.assertEqual(self.path not in reopened.summaries(self.root, list_logs(self.root), 'v'), needs_replay)
                old = reopened.annotations(self.path, self.stamp)
                self.assertEqual((old.potList, old.links), (self.result.potList, {'队友': 17}))

                # A genuine wipe is reusable after checking it once with the new rule.
                reopened.save(self.path, self.stamp, 'v', self.result, self.session)
                reopened.save_notes(self.path, self.stamp, 'v', self.result)
                report, _ = reopened.load(self.path, self.stamp, 'v')
                self.assertEqual(report.win, win)
                self.assertIn(self.path, reopened.summaries(self.root, list_logs(self.root), 'v'))

    def test_ten_player_tian_rechecks_old_wipes_and_inferences_once_for_corpse_evidence(self):
        self.result.bossAnalyseName, self.result.mapDetail = '田承嗣', '10人普通洛阳之战'
        self.result.combatTracker = {'thps': dict(get_thps_config(self.result.mapDetail, '田承嗣'),
                                                 status='available', modelRevision=THPS_MODEL_REVISION)}
        for win, inferred, recheck in ((1, True, True), (0, False, True), (1, False, False)):
            self.result.win, self.result.detail = win, {'winInferred': inferred}
            self.library.save(self.path, self.stamp, 'v', self.result, self.session)
            self.assertIsNotNone(self.library.load(self.path, self.stamp, 'v'))
            with closing(sqlite3.connect(self.library.path)) as db, db:
                summary = db.execute('SELECT summary FROM replay').fetchone()[0]
                meta = json.loads(zlib.decompress(summary))
                meta['luoyangVictoryRevision'] = 2
                db.execute('UPDATE replay SET summary=?', (zlib.compress(json.dumps(meta).encode()),))
            self.assertEqual(self.library.load(self.path, self.stamp, 'v') is None, recheck)

    def test_tian_sword_cache_refresh_once_even_if_nobody_received_the_buff(self):
        from replayer.RaidHealing import RHPS_MODEL_REVISION
        from tools.ReplayRevision import SWORD_ANALYSIS_REVISION
        self.result.mapDetail, self.result.bossAnalyseName = '25人英雄洛阳之战', '田承嗣'
        self.result.potList = [['队友', '2h', 1, '田承嗣', '实战备注', [], 0]]
        axis = dict(get_thps_config(self.result.mapDetail, '田承嗣'), status='available', modelRevision=THPS_MODEL_REVISION)
        raid = {'calculatorRevision': RHPS_MODEL_REVISION, 'player': {}}
        self.result.combatTracker = {'thps': axis, 'rhps': raid}
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))
        self.assertEqual(self.library.annotations(self.path, self.stamp).potList, self.result.potList)
        raid['swordAnalysisRevision'] = 1
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))
        raid['swordAnalysisRevision'] = SWORD_ANALYSIS_REVISION
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNotNone(self.library.load(self.path, self.stamp, 'v'))

    def test_earlier_rdps_attribution_is_recomputed_with_notes_preserved(self):
        from tools.ReplayRevision import RDPS_ATTRIBUTION_REVISION
        self.result.potList = [['队友', '2h', 3, '首领', '手动批注', [], 0]]
        # 9.0.1 used revision 2 and 9.0.4 used revision 3. An rDPS-only
        # replay must also be recalculated when its original JCL is opened.
        for metadata in ({}, *({'attributionRevision': n} for n in range(2, RDPS_ATTRIBUTION_REVISION))):
            self.result.combatTracker = {'rdps': {'player': {}, **metadata}}
            self.library.save(self.path, self.stamp, 'v', self.result, self.session)
            self.assertNotIn(self.path, self.library.summaries(self.root, {self.path: self.stamp}, 'v'))
            self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))
            self.assertEqual(self.library.annotations(self.path, self.stamp).potList, self.result.potList)
        self.result.combatTracker['rdps']['attributionRevision'] = RDPS_ATTRIBUTION_REVISION
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNotNone(self.library.load(self.path, self.stamp, 'v'))

    def test_team_healing_cache_distinguishes_legacy_scores_from_absent_data(self):
        from replayer.RaidHealing import RHPS_MODEL_REVISION
        for tracker in ({}, {'rhps': None}, {'rhps': {}}):
            with self.subTest(tracker=tracker):
                self.result.combatTracker = tracker
                self.library.save(self.path, self.stamp, 'v', self.result, self.session)
                self.assertIsNotNone(self.library.load(self.path, self.stamp, 'v'))
        self.result.combatTracker = {'rhps': {'player': {}}}
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))
        self.assertEqual(self.library.annotations(self.path, self.stamp).potList, self.result.potList)
        self.result.combatTracker['rhps'].update(modelRevision=1, calculatorRevision=RHPS_MODEL_REVISION)
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNotNone(self.library.load(self.path, self.stamp, 'v'))

    def test_same_client_version_recomputes_pre_gross_window_scores(self):
        from replayer.RaidHealing import RHPS_MODEL_REVISION
        raid = {'player': {}, 'modelRevision': 11, 'calculatorRevision': 11}
        self.result.combatTracker = {'rhps': raid}
        self.library.save(self.path, self.stamp, '9.0.1', self.result, self.session)
        self.assertIsNone(self.library.load(self.path, self.stamp, '9.0.1'))
        self.assertNotIn(self.path, self.library.summaries(self.root, list_logs(self.root), '9.0.1'))
        self.assertEqual(self.library.annotations(self.path, self.stamp).potList, self.result.potList)
        raid.update(modelRevision=RHPS_MODEL_REVISION, calculatorRevision=RHPS_MODEL_REVISION)
        self.library.save(self.path, self.stamp, '9.0.1', self.result, self.session)
        self.assertIsNotNone(self.library.load(self.path, self.stamp, '9.0.1'))

    def test_axis_healing_reanalysis_tracks_manual_parameters_and_preserves_notes(self):
        self.result.bossAnalyseName, self.result.mapDetail = '田承嗣', '25人普通洛阳之战'
        self.result.potList = [['队友', '2h', 3, '田承嗣', '测试备注', [], 0]]
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))
        self.assertEqual(self.library.annotations(self.path, self.stamp).potList, self.result.potList)
        params = get_thps_config(self.result.mapDetail, self.result.bossAnalyseName)
        self.result.combatTracker = {'thps': {**params, 'status':'available', 'player':{}}}
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        # Earlier scores can use identical parameters but consumed unclipped JCL result[13].
        self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))
        self.assertNotIn(self.path, self.library.summaries(self.root, list_logs(self.root), 'v'))
        self.assertEqual(self.library.annotations(self.path, self.stamp).potList, self.result.potList)
        self.result.combatTracker['thps']['modelRevision'] = THPS_MODEL_REVISION
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        saved, _ = self.library.load(self.path, self.stamp, 'v')
        self.assertEqual(saved.combatTracker, self.result.combatTracker)
        self.result.combatTracker['thps']['halfLifeSeconds'] += 1
        self.library.save(self.path, self.stamp, 'v', self.result, self.session)
        self.assertNotIn(self.path, self.library.summaries(self.root, list_logs(self.root), 'v'))
        self.assertIsNone(self.library.load(self.path, self.stamp, 'v'))

    def test_equipment_context_is_limited_to_earlier_valid_logs_of_the_same_raid(self):
        files = [self.root / f'2026-11-26-14-{minute:02}-00-洛阳(835)-首领.jcl' for minute in (7,14,20)]
        for i, path in enumerate(files):
            path.write_bytes(b'record')
            self.session.playerEquipment = {'42':str(i)}
            self.library.save(path,fingerprint(path),'v',self.result,self.session)
        self.assertIsNone(self.library.previous_equipment(files[0],'v'))
        self.assertEqual(self.library.previous_equipment(files[2],'v')[0],{'42':'1'})
        self.assertIsNone(self.library.previous_equipment(files[2],'v',after=files[1]))
        files[1].write_bytes(b'replaced')
        self.assertEqual(self.library.previous_equipment(files[2],'v')[0],{'42':'0'})

    def test_previous_marginal_cache_requires_replay_but_keeps_notes_links_and_equipment(self):
        config = NS(item={'general': {'mask': 0}, 'actor': {'active': 1}})
        current = signature(config)
        self.assertTrue(current.startswith('desktop-9-'))
        earlier = self.root / '2026-11-26-14-07-00-洛阳(835)-首领.jcl'
        later = self.root / '2026-11-26-14-14-00-洛阳(835)-首领.jcl'
        earlier.write_bytes(b'jcl')
        stamp = fingerprint(earlier)
        self.result.combatTracker = {'marginal': {'benchmarkDps': 20}}
        self.result.potList.append(['队友', '2h', 0, '首领', '[手动] 保留批注', [], 1])
        self.result.occResult['队友']['result']['overall']['shortID'] = 19
        self.session.playerEquipmentAnalysed = {'42': {'gearOccupations': ['2h'], 'score': 123,
                                                      'base': 'old base', 'panel': 'old panel'}}
        for prefix in ('desktop-6-', 'desktop-7-', 'desktop-8-'):
            previous = prefix + 'old-configuration'
            self.library.save(earlier, stamp, previous, self.result, self.session)
            self.assertIsNone(self.library.load(earlier, stamp, current))
            self.assertNotIn(earlier, self.library.summaries(self.root, list_logs(self.root), current))
            self.assertEqual(self.library.load(earlier, stamp, previous)[0].combatTracker, self.result.combatTracker)
            notes = self.library.annotations(earlier, stamp)
            self.assertEqual((notes.potList, notes.links), (self.result.potList, {'队友': 19}))
            raw, provenance, owners = self.library.previous_equipment(later, current)
            self.assertEqual((raw, owners), (self.session.playerEquipment, self.session.playerEquipmentOwners))
            self.assertEqual(provenance, {'42': {'gearOccupations': ['2h'], 'score': 123}})
        self.library.save(earlier, stamp, current, self.result, self.session)
        config.item['actor']['active'] = 0
        self.assertIsNone(self.library.previous_equipment(later, signature(config)))

    def test_recording_selection_does_not_invalidate_shared_account_results(self):
        config = NS(item={'general':{'playername':'甲','mask':0}, 'actor':{'active':1}})
        first = signature(config)
        config.item['general']['playername']='乙'
        self.assertEqual(signature(config),first)
        config.item['general']['public']=0
        self.assertEqual(signature(config),first)
        config.item['general']['mask']=1
        self.assertEqual(signature(config),first)

    def test_both_old_mask_archives_open_and_accept_notes_without_reanalysis(self):
        config = NS(item={'general': {'mask': 0, 'thpscustom': 1, 'thpsseconds': '12.5', 'thpsshare': '1.2'},
                          'actor': {'active': 1}})
        self.path = self.root / '2026-11-26-14-07-00-洛阳(835)-首领.jcl'
        self.path.write_bytes(b'example')
        stamp = fingerprint(self.path)
        later = self.root / '2026-11-26-14-14-00-洛阳(835)-首领.jcl'
        self.session.playerEquipmentAnalysed = {'42': {'base': {'health': 1}}}
        for old_mask in (0, 1):
            with self.subTest(old_mask=old_mask):
                old_options = {'actor': config.item['actor'], 'mask': old_mask}
                base = 'desktop-9-' + hashlib.sha256(json.dumps(old_options, sort_keys=True).encode()).hexdigest()
                params = {'halfLifeSeconds': 12.5, 'share': 1.2}
                old = base + '~thps-' + hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
                self.library.save(self.path, stamp, old, self.result, self.session)
                # Reproduce the presentation flags stored by the earlier preview.
                with closing(self.library._connect()) as db, db:
                    summary, payload = db.execute('SELECT summary,result FROM replay').fetchone()
                    meta, data = [json.loads(zlib.decompress(v)) for v in (summary, payload)]
                    meta['mask'] = data['mask'] = bool(old_mask)
                    data['occResult']['队友']['result']['overall']['mask'] = old_mask
                    db.execute('UPDATE replay SET summary=?,result=?',
                               [zlib.compress(json.dumps(v).encode()) for v in (meta, data)])
                config.item['general']['mask'] = 1 - old_mask
                current = signature(config)
                reopened = ReplayLibrary(self.library.path)
                meta = reopened.summaries(self.root, list_logs(self.root), current)[self.path]
                self.assertEqual(meta.statDict[0]['name'], '队友')
                self.assertFalse(hasattr(meta, 'mask'))
                report, _ = reopened.load(self.path, stamp, current)
                self.assertFalse(hasattr(report, 'mask'))
                self.assertNotIn('mask', report.occResult['队友']['result']['overall'])
                report.potList.append(['队友', '2h', 0, '首领', '[手动] 测试', [], 1])
                report.occResult['队友']['result']['overall']['shortID'] = 23
                reopened.save_notes(self.path, stamp, current, report)
                reloaded, _ = reopened.load(self.path, stamp, current)
                self.assertEqual((reloaded.potList, reloaded.occResult), (report.potList, report.occResult))
                config.item['general']['thpscustom'] = 0
                standard = signature(config)
                self.assertIsNone(reopened.load(self.path, stamp, standard))
                self.assertEqual(reopened.previous_equipment(later, standard)[1], self.session.playerEquipmentAnalysed)
                config.item['general']['thpscustom'] = 1
