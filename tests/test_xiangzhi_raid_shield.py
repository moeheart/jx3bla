import contextlib
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from replayer.occ.XiangZhi import raid_shield_coverage


class RaidShieldTests(unittest.TestCase):
    def test_weighted_player_time_and_partial_heat_bins(self):
        def counter(log):
            return SimpleNamespace(log=log)
        shields = {"self": counter([[0, 2], [400, 0], [650, 1]]),
                   "tank": counter([[0, 0]]), "absent": counter([[0, 1]])}
        presence = {"self": counter([[0, 1], [700, 0]]),
                    "tank": counter([[250, 1], [750, 0]]), "absent": counter([])}
        times, heat = raid_shield_coverage(shields, presence, [[600, 1], [640, 0]], 0, 751)
        self.assertEqual(times, {"self": (450, 660), "tank": (0, 460), "absent": (0, 0)})
        self.assertEqual(heat["timeline"], [round(400 / 750 * 100), round(50 / 370 * 100)])

    def test_short_replay_keeps_unshielded_and_out_of_combat_members(self):
        from data.ReplaySession import ReplaySession
        from tools.ValidateLuoyang import make_config

        sample = next(Path(__file__).resolve().parents[1].glob("2026-11-02-20-09-31-*.jcl"), None)
        if sample is None:
            self.skipTest("Requires the local Luoyang soldier JCL")
        config = make_config()
        config.item["xiangzhi"]["active"] = 1
        with patch("socket.socket.connect", side_effect=AssertionError("offline")), contextlib.redirect_stdout(io.StringIO()):
            actor = ReplaySession().analyse(sample, config)
        (name, report), = [(who, row["result"]) for who, row in actor.occResult.items() if row["occ"] == "22h"]
        rows = report["dps"]["table"]
        self.assertEqual(report["dps"]["numDPS"], 25)
        self.assertEqual({r["name"] for r in rows}, {p.name for p in actor.bld.info.player.values()})
        self.assertIn(name, {r["name"] for r in rows})
        self.assertEqual(sum(r["shieldRate"] == 0 for r in rows), 22)
        self.assertEqual(sum(r["shieldRate"] is None for r in rows), 3)
        self.assertEqual(report["skill"]["meihua"]["raidCover"], 0)
        self.assertNotIn("cover", report["skill"]["meihua"])
        self.assertNotIn("ZhuangzhouDPS", report["skill"]["general"])
        self.assertNotIn("calTank", report["overall"])
