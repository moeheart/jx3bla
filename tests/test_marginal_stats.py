import unittest
from types import SimpleNamespace

from replayer.MarginalStats import MarginalStats


class MarginalStatsTests(unittest.TestCase):
    def setUp(self):
        self.roles = {"T": "3t", "N": "6h", "D1": "7m", "D2": "24"}
        self.info = SimpleNamespace(player=self.roles, getName=lambda p: p, getSkillName=lambda skill: skill)
        self.stats = MarginalStats()

    def export(self, seconds=10, **quality):
        return self.stats.export(self.info, self.roles, seconds * 1000, quality, 1000)

    def test_dps_role_mean_uses_absolute_damage_and_losses_for_each_swap(self):
        self.stats.record_hit(1000, "D1", '"1,11,1"', 100, {("T", "A"): 12, ("T", "B"): 13, ("N", "C"): 10})
        self.stats.record_hit(1100, "D2", "1,22,1", 300, {("T", "A"): 30})
        self.stats.record_hit(1200, "D1", "1,29532,1", 100, {("N", "trigger:1,29532,1"): 100}, template=False)
        self.stats.record_hit(1200, "D2", "7,1,33,1", 10, {}, template=False)
        self.stats.record_hit(1200, "T", "1,44,1", 40, {})
        result = self.export()
        rows = result["players"]
        self.assertEqual(result["benchmarkModel"], "active_dps_role_mean")
        self.assertEqual((result["teamDps"], result["benchmarkDps"], result["templatePlayers"]),
                         (55, 20, ["D1", "D2"]))
        self.assertEqual((rows["D1"]["directDps"], rows["D1"]["templateDps"]), (20, 10))
        self.assertEqual((rows["D2"]["directDps"], rows["D2"]["templateDps"]), (31, 30))
        self.assertEqual(rows["T"]["innerDps"], 9.5)
        # Removing T leaves 45.5 DPS. The original 10/30 DPS axes retain 7.5/27 DPS.
        after_swap = (55 - 9.5) + (7.5 + 27) / 2
        self.assertAlmostEqual(rows["T"]["swapDps"], after_swap - 55)
        self.assertAlmostEqual(rows["T"]["outerDps"], 9.5 + (2.5 + 3) / 2)
        self.assertAlmostEqual(rows["N"]["benchmarkSupportDps"], (1 + 0) / 2)
        self.assertEqual(rows["N"]["innerDps"], 11)
        self.assertAlmostEqual(result["multiplier"], 71.5 / 55)
        self.assertEqual(rows["D1"]["templateLossDps"], {"T": 2.5, "N": 1.0})
        self.assertEqual(rows["T"]["effects"], [{"id": "A", "name": "A", "dps": 4.2},
                                                {"id": "B", "name": "B", "dps": 1.3}])
        for p, row in rows.items():
            self.assertAlmostEqual(sum(r["dps"] for r in row["directSkills"]), row["directDps"])
            self.assertAlmostEqual(sum(r["dps"] for r in row["supportDetails"]), row["supportDps"])
            self.assertAlmostEqual(sum(dict(frame).get(p, 0) for _, frame in result["timeline"]) / 10,
                                   row["innerDps"])
        self.assertEqual([time for time, _ in result["timeline"]], [0, 100, 200])
        self.assertEqual(self.export(), result)

    def test_dps_with_signed_group_buffs_is_a_template_and_keeps_its_own_buffs(self):
        self.stats.record_hit(1000, "D2", "s", 20, {("D1", "loss"): -12})
        self.stats.record_hit(1010, "D2", "s", 20, {("D1", "gain"): 8})
        self.stats.record_hit(1020, "D1", "s", 40, {("D1", "own"): 10})
        data = self.export()
        supporter = data["players"]["D1"]
        self.assertEqual(data["templatePlayers"], ["D1", "D2"])
        self.assertEqual(supporter["templateLossDps"], {})
        self.assertEqual(data["players"]["D2"]["templateLossDps"], {"D1": -0.4})
        self.assertEqual(supporter["innerDps"], 3.6)
        self.assertEqual(supporter["benchmarkSupportDps"], -0.2)
        self.assertEqual(supporter["effects"][-1]["dps"], -1.2)

    def test_only_active_confirmed_dps_contribute_to_replacement_pool(self):
        self.roles.update(pureSchool="4", pureMobile="7mw", mixedSchool="3", unknown="999", missing="0")
        self.stats.record_hit(1000, "D1", "cast", 100, {("T", "boost"): 20})
        self.stats.record_hit(1010, "D2", "7,1,77,1", 40, {}, template=False)
        self.stats.record_hit(1010, "pureMobile", "1,29532,1", 50, {("N", "trigger:1,29532,1"): 50}, template=False)
        self.stats.record_hit(1010, "pureSchool", "cast", 1, {})
        self.stats.record_hit(1010, "mixedSchool", "cast", 20, {})
        before = self.export()
        self.roles["idle"] = "8"
        data = self.export()
        self.assertEqual(data["dpsRoleCount"], 5)
        self.assertEqual(data["activeDpsCount"], 2)
        self.assertEqual(data["templatePlayers"], ["D1", "pureSchool"])
        self.assertEqual(data["missingTemplatePlayers"], [])
        self.assertEqual(data["benchmarkDps"], 5.05)
        self.assertEqual(data["players"]["T"]["benchmarkSupportDps"], 1)
        self.assertEqual(before["benchmarkDps"], data["benchmarkDps"])
        for pid in before["players"]:
            self.assertEqual(before["players"][pid]["outerDps"], data["players"][pid]["outerDps"])
        for pid, inner in (("D2", 4), ("pureMobile", 5), ("idle", 0)):
            self.assertNotIn("templateDps", data["players"][pid])
            self.assertNotIn("templateLossDps", data["players"][pid])
            self.assertEqual(data["players"][pid]["innerDps"], inner)

    def test_zero_output_provider_keeps_their_raid_contribution_when_removed(self):
        self.stats.record_hit(1000, "D1", "cast", 100, {("D2", "boost"): 20})
        data = self.export()
        self.assertEqual(data["templatePlayers"], ["D1"])
        provider = data["players"]["D2"]
        self.assertEqual(provider["directDps"], 0)
        self.assertEqual(provider["innerDps"], 2)
        self.assertEqual(provider["outerDps"], 4)
        self.assertEqual(provider["swapDps"], 6)

    def test_no_active_dps_keeps_the_removal_view(self):
        self.stats.record_hit(1000, "T", "hit", 25, {})
        data = self.export()
        self.assertEqual((data["dpsRoleCount"], data["activeDpsCount"], data["templateCount"]), (2, 0, 0))
        self.assertIsNone(data["benchmarkDps"])
        self.assertIsNone(data["players"]["T"]["swapDps"])
        self.assertEqual(data["players"]["T"]["innerDps"], 2.5)
        self.assertTrue(data["outerReason"])

    def test_empty_pool_does_not_hide_the_inner_marginal(self):
        del self.roles["D1"], self.roles["D2"]
        self.stats.record_hit(1000, "T", "shout", 100, {})
        data = self.export()
        self.assertEqual(data["templateCount"], 0)
        self.assertEqual(data["players"]["T"]["innerDps"], 10)
        self.assertEqual(data["multiplier"], 1.0)
        self.assertIsNone(data["players"]["T"]["outerDps"])
        self.assertIsNone(data["players"]["T"]["swapDps"])
        self.assertTrue(data["outerReason"])

    def test_incomplete_and_unavailable_inputs_are_distinguished_from_zero(self):
        self.stats.record_hit(1000, "D1", "known", 20, {})
        self.stats.record_hit(1000, "D1", "unknown", 10, {})
        self.stats.record_unmodeled(10, owner="D1", template=True)
        partial = self.export()
        self.assertEqual(partial["status"], "incomplete")
        self.assertEqual(partial["unmodeledDamage"], 10)
        self.assertEqual(partial["players"]["D1"]["templateUnmodeledDamage"], 10)
        self.assertEqual(partial["players"]["D1"]["directDps"], 3)
        self.assertEqual(partial["players"]["D1"]["templateDps"], 3)
        self.assertEqual(partial["benchmarkDps"], 3)
        self.stats.record_hit(1000, "D2", "unknown", 40, {})
        self.stats.record_unmodeled(40, owner="D2", template=True)
        incomplete = self.export()
        self.assertIsNone(incomplete["benchmarkDps"])
        self.assertIsNone(incomplete["players"]["D2"]["outerDps"])
        self.assertNotIn("templateDps", incomplete["players"]["D2"])
        self.assertEqual(incomplete["templatePlayers"], ["D1"])
        self.assertEqual(incomplete["missingTemplatePlayers"], ["D2"])
        self.assertEqual(incomplete["dpsRoleCount"], 2)
        self.assertEqual(incomplete["activeDpsCount"], 2)
        self.assertTrue(incomplete["outerReason"])
        missing = self.export(targetProfileUnavailable=True)
        self.assertEqual(missing["status"], "unavailable")
        self.assertIsNone(missing["players"]["D1"]["innerDps"])
        self.assertIsNone(missing["players"]["D1"]["outerDps"])
        self.assertEqual(missing["timeline"], [])
        self.assertIsNone(self.export(seconds=0)["teamDps"])


if __name__ == "__main__":
    unittest.main()
