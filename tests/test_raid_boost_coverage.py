from types import SimpleNamespace
import unittest

from replayer.CombatTracker import DpsCastRecorder
from replayer.occ.Healer import HealerReplay
from tools.Functions import BuffCounter


class RaidBoostCoverageTests(unittest.TestCase):
    def counter(self, *changes):
        counter = BuffCounter("effect", 0, 30000)
        for time, value in changes:
            counter.setState(time, value)
        return counter

    def test_layers_and_uptime_use_the_same_eligible_player_time(self):
        replay = HealerReplay.__new__(HealerReplay)
        replay.startTime, replay.finalTime = 0, 30000
        replay.bh = SimpleNamespace(badPeriodDpsLog=[[10000, 1], [15000, 0], [30000, 1], [41000, 0]])
        replay.battleDict = {"a": self.counter((0, 1)), "b": self.counter((20000, 1))}
        replay.act = SimpleNamespace(boostCounter={
            "a": SimpleNamespace(boostCover={"effect": self.counter((0, 87), (20000, 100))}),
            "b": SimpleNamespace(boostCover={"effect": self.counter((0, 40), (5000, 0), (25000, 40))}),
        })
        replay.act.boostCounter["a"].boostCover["effect"].finalTime = 41000
        stats = replay.raidBoostStats("effect")
        self.assertAlmostEqual(stats["cover"], 2505000 / 35000, places=3)
        self.assertAlmostEqual(stats["coverAll"], 30000 / 35000, places=3)
        self.assertEqual(replay.raidBoostStats("absent"), {"cover": 0, "stack": 0, "coverAll": 0})
        replay.bh.badPeriodDpsLog = [[0, 1], [30000, 0]]
        self.assertEqual(replay.raidBoostStats("effect")["coverAll"], 0)

    def test_short_multistack_proc_exports_both_metrics_to_combat_details(self):
        recorder = DpsCastRecorder(allied=True)
        counter = self.counter((1000, 100), (1150, 0))
        effect = "2,29294,1"
        recorder.recordSource("6," + effect, 42)
        recorder.export(30000, SimpleNamespace(getSkillName=lambda _: "秋肃"), "p",
                        {"p": SimpleNamespace(boostCover={effect: counter})}, [])
        row = recorder.namedSource["秋肃(增益)"]
        self.assertEqual(row["cover"], 0.5)
        self.assertEqual(row["uptime"], 0.005)
