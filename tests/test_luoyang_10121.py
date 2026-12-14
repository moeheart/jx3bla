"""10121 mechanics use the combat clock, including when switching back to an older replay."""
from types import SimpleNamespace as NS
import unittest

from data.ReplayLibrary import _needs_reanalysis
from equip.CangshengAttributeData import get_target_profiles, npc_data
from replayer.ReceivedHealing import ReceivedHealing
from tools.Names import LUOYANG_FIRST_NERF as CUT
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
from tools.ValidateLuoyangLastTwo import Ashina, event, replayer


class LuoyangFirstNerfTests(unittest.TestCase):
    def test_sword_and_hp_are_bound_to_fight(self):
        for mid, template in (("835", "140384"), ("836", "140386"), ("836", "141799")):
            info = NS(map=mid, npc={"sword": NS(templateID=template)})
            for start, shield in ((CUT-1, 26317), (CUT, 12086), (CUT+1, 12086), (CUT-1, 26317)):
                info.battleTime = start
                row = get_target_profiles(info)["sword"]
                self.assertEqual(set(row["shieldBase"].values()), {shield})
                self.assertEqual(len(row["shieldBase"]), 5)
                self.assertEqual(npc_data(mid)["profiles"][template]["shieldBase"]["Physics"], 26317)
        info = NS(map="25人英雄洛阳之战", npc={"t": NS(templateID="139382")}, battleTime=CUT)
        self.assertEqual(get_target_profiles(info)["t"]["maxLife"], 235800000)
        info.battleTime -= 1
        self.assertEqual(get_target_profiles(info)["t"]["maxLife"], 248200000)

    def test_failure_only_on_first_threshold_crossing_until_removed(self):
        for mid in ("828", "835", "836"):
            for start, limit in ((CUT-1, 5), (CUT, 10)):
                r = replayer(Ashina)
                r.bld.info.battleTime = start
                r.bld.info.map = mid
                r.initBattle()
                self.assertIn("失魂达到%d层" % limit, r.detail["mechanicNote"])
                for i, stack in enumerate((limit-1, limit, limit, 0, limit)):
                    r.analyseSecondStage(event("Buff", 2000 + i * 1000, id="34376", stack=stack))
                    self.assertEqual(len(r.failurePots), (0, 1, 1, 1, 2)[i])
                r.countFinal()
                self.assertEqual(r.statDict["p"]["battle"]["abyssMax"], limit)

    def test_received_healing_cap_is_historical(self):
        for edition, limit in ((161, 5), (162, 10)):
            state = ReceivedHealing({"p"}, game_edition=edition)
            state.buff(event("Buff", 1000, id="34376", full_id="2,34376,1", stack=11, delete=False))
            self.assertEqual(state.terms("p", 100)[0], -2048 * limit)

    def test_only_pre_910_cached_results_after_cutover_are_stale(self):
        data = dict(mapDetail="835", bossAnalyseName="阿史那承庆", timestamp=CUT, win=1,
                    thpsParameters=dict(get_thps_config("835", "阿史那承庆"), modelRevision=THPS_MODEL_REVISION),
                    rhpsCalculatorRevision=None)
        self.assertTrue(_needs_reanalysis(data))
        self.assertFalse(_needs_reanalysis(dict(data, timestamp=CUT-1)))
        self.assertFalse(_needs_reanalysis(dict(data, gameEdition="162")))
