from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import struct
import unittest
import zlib

from data.PanelHealing import panel_fingerprint, panel_timing


class PanelHealingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "combat_logs").mkdir()
        (root / "fight_stat").mkdir()
        self.jcl = root / "combat_logs/2026-11-18-14-56-09-阿史那承庆.jcl"
        self.sidecar = root / "fight_stat/2026-11-18-14-56-09_阿史那承庆_20.fstt.jx3dat"
        self.bld = SimpleNamespace(info=SimpleNamespace(
            player={"5": object(), "8": object()},
            recountMarkers=[(True, "enc", 500, 8000, 100, 0), (False, "enc", 526, 34000, 500, 20930)]), log=[])

    def write(self, uuid="enc", raid_sum=4, corrupt=False, seconds="20", ms=20930):
        text = ('return {"%s","首领",[4]=500,[6]=%s,[7]=%d,'
                '[8]={[5]={{501,505,0}},[8]={{512,[3]=0}}},'
                '[13]={[1]=26,[3]=%d,[4]={[5]={[2]=4,[4]={["1,123,6"]={[6]=4}},[5]={[8]={[6]=4}}}}}}' % (uuid, seconds, ms, raid_sum))
        raw = text.encode("gb18030")
        checksum = zlib.crc32(raw) + int(corrupt)
        self.sidecar.write_bytes(struct.pack("<4sIII", b"CNDK", checksum, len(raw), len(raw)) + raw)

    def test_exact_panel_integers_ledger_and_closed_and_open_absences(self):
        self.assertEqual(panel_fingerprint(self.jcl), ())
        directory_stamp = self.sidecar.parent.stat().st_mtime_ns
        self.write()
        os.utime(self.sidecar.parent, ns=(directory_stamp, directory_stamp))
        self.assertEqual(panel_timing(self.bld, self.jcl), (20000, {"5": 4, "8": 8}))
        self.assertEqual(self.bld.info.panelHealingLedger, {"5": {"1,123,6": 4}})
        self.assertEqual(self.bld.info.panelHealingTargets, {"5": {"8": 4}})
        self.assertEqual(self.bld.info.panelAwayPeriods, {"5": [(9000, 13000)], "8": [(20000, 28000)]})
        self.assertEqual(self.bld.info.panelFingerprint, panel_fingerprint(self.jcl))
        old = self.bld.info.panelFingerprint
        self.write(uuid="other")
        self.assertNotEqual(panel_fingerprint(self.jcl), old)
        self.assertEqual(panel_timing(self.bld, self.jcl), (20000, {}))
        self.assertIsNone(self.bld.info.panelHealingLedger)

    def test_truncation_corruption_and_inconsistent_sums_fall_back(self):
        self.write()
        self.sidecar.write_bytes(self.sidecar.read_bytes()[:-1])
        self.assertEqual(panel_timing(self.bld, self.jcl), (20000, {}))
        self.write(corrupt=True)
        self.assertEqual(panel_timing(self.bld, self.jcl), (20000, {}))
        self.write(raid_sum=3)
        self.assertEqual(panel_timing(self.bld, self.jcl), (20000, {}))
        self.assertEqual(self.bld.info.panelTimingSource, "jcl")

    def test_derived_recount_files_do_not_invalidate_a_cached_jcl(self):
        self.write()
        original = panel_fingerprint(self.jcl)
        for suffix in ('（解析）', '（解析·来源）'):
            path = self.sidecar.with_name(self.sidecar.name.replace('阿史那承庆', '阿史那承庆' + suffix))
            path.write_bytes(self.sidecar.read_bytes())
        self.assertEqual(panel_fingerprint(self.jcl), original)

    def test_jcl_observed_lives_ignore_scene_and_npc_and_preserve_zero_at_pull(self):
        def event(kind, player, when, **fields):
            return SimpleNamespace(dataType=kind, id=player, time=8000+(when-500)*1000,
                                   timestamp=when, **fields)
        self.bld.log = [
            event("Battle", "5", 498, hp=0, hpMax=100, isPlayerState=True),
            event("Battle", "5", 503, hp=1, hpMax=100, isPlayerState=True),
            event("Battle", "5", 505, hp=0, hpMax=0, isPlayerState=True),
            event("Scene", "5", 506, enter=0), event("Death", "enemy", 507),
            event("Death", "8", 510), event("Death", "8", 512),
            event("Battle", "8", 523, hp=100, hpMax=100, isPlayerState=True)]
        duration, away = panel_timing(self.bld, self.jcl)
        self.assertEqual(duration, 20000)
        self.assertEqual(self.bld.info.panelAwayPeriods, {"5": [(8000, 11000)], "8": [(18000, 28000)]})
        self.assertEqual(away["5"], 3)
        self.assertIsNone(self.bld.info.panelHealingLedger)

    def test_fractional_timer_and_signed_ledger_share_the_same_encounter(self):
        self.write(seconds="19.999", ms=20929)
        self.bld.info.recountMarkers[-1] = (False, "enc", 526, 34000, 500, 20931)
        raw = self.sidecar.read_bytes()[16:].replace(b"=4}", b"=-4}").replace(b"[2]=4,", b"[2]=-4,").replace(b"[3]=4,", b"[3]=-4,")
        self.sidecar.write_bytes(struct.pack("<4sIII", b"CNDK", zlib.crc32(raw), len(raw), len(raw)) + raw)
        self.assertEqual(panel_timing(self.bld, self.jcl), (19999, {"5": 4, "8": 7.999}))
        self.assertEqual(self.bld.info.panelHealingLedger, {"5": {"1,123,6": -4}})
        self.assertEqual(self.bld.info.panelHealingTargets, {"5": {"8": -4}})
        self.assertEqual(self.bld.info.panelAwayPeriods["8"], [(20000, 27999)])

    def test_merged_fights_never_consume_a_single_sidecar(self):
        self.write()
        self.bld.info.recountMarkers.extend([(True, "next", 550, 58000, 700, 0),
                                             (False, "next", 560, 68000, 860, 10100)])
        self.bld.info.sumTime = 31030
        self.bld.log = [SimpleNamespace(dataType="Death", id="5", time=59000, timestamp=551)]
        self.assertEqual(panel_timing(self.bld, self.jcl), (31000, {"5": 9}))
        self.assertIsNone(self.bld.info.panelHealingLedger)
        self.assertEqual(self.bld.info.panelAwayPeriods["5"], [(59000, 68000)])
