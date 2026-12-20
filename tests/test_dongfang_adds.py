"""12 月 19 日挑战东方未暝日志中的工匠入场、重叠、重伤与转火边界。"""
import json
from types import SimpleNamespace as NS
import unittest

from replayer.boss.futujilu.Adds import AddTracker


START = 12187466


class DongfangAddsTests(unittest.TestCase):
    def setUp(self):
        templates = dict(boss="138051", dummy="141787", machine="138637",
                         a="139288", b="139288", c="139288", d="139288",
                         x="141786", y="141786", pet="1000")
        info = NS(npc={k: NS(templateID=v) for k, v in templates.items()},
                  player={"p": NS(), "q": NS()}, summonOwners={"pet": "q"})
        self.tracker = AddTracker(info, START)

    def emit(self, time, kind, **values):
        self.tracker.observe(NS(dataType=kind, time=START + time, **values))

    def hit(self, time, caster, target, amount, skill="1", **values):
        self.emit(time, "Skill", id=skill, caster=caster, target=target, damageEff=amount, **values)

    def finish(self, end=600000):
        waves = self.tracker.finish(START + end)
        self.assertEqual(waves, json.loads(json.dumps(waves)))
        for wave in waves:
            self.assertEqual(wave["damage"], sum(p["damage"] for p in wave["players"].values()))
            self.assertEqual(wave["damage"], sum(n["damage"] for n in wave["targets"]))
        return waves

    def test_three_platforms_early_hits_and_late_scenes(self):
        self.emit(76733, "Scene", id="dummy", enter=1)
        self.hit(80000, "p", "dummy", 100)
        self.emit(285947, "Shout", id="boss", content='"杀了他们！"')
        self.hit(285956, "p", "b", 311)
        self.hit(289130, "p", "a", 11243)
        self.emit(289437, "Scene", id="a", enter=1)
        self.hit(289735, "pet", "c", 2271)
        self.emit(289737, "Scene", id="b", enter=1)
        self.emit(289738, "Scene", id="c", enter=1)
        self.emit(300537, "Death", id="a", killer="p")
        self.emit(300569, "Scene", id="a", enter=0)
        self.emit(303887, "Death", id="c", killer="pet")
        self.emit(304299, "Death", id="b", killer="p")
        self.emit(304300, "Death", id="b", killer="p")
        self.hit(304305, "p", "b", 999)
        wave, = self.finish()
        self.assertEqual((wave["start"], wave["end"], wave["kills"]), (285947, 304299, 3))
        self.assertEqual(wave["players"]["p"], dict(damage=11554, first=9, kills=2,
                                                    targets={"a": 11243, "b": 311}, reflected=0))
        self.assertEqual(wave["players"]["q"]["kills"], 1)
        self.assertEqual(wave["damage"], 13825)

    def test_overlapping_waves_and_reentry(self):
        self.emit(471046, "Shout", id="boss", content="杀了他们！")
        for npc in "abc":
            self.emit(474630, "Scene", id=npc, enter=1)
        self.hit(497260, "p", "a", 100)
        self.emit(497261, "Death", id="a", killer="p")
        self.emit(497944, "Shout", id="boss", content="杀了他们！")
        self.emit(497958, "Scene", id="x", enter=1)
        self.hit(498000, "q", "x", 200)
        self.emit(517676, "Scene", id="b", enter=0)
        self.emit(517676, "Scene", id="b", enter=1)
        self.hit(518000, "q", "b", 300)
        self.emit(521138, "Scene", id="b", enter=0)
        self.emit(521168, "Scene", id="x", enter=0)
        self.emit(521169, "Scene", id="c", enter=0)
        first, second = self.finish()
        self.assertEqual((first["end"], first["damage"], first["kills"]), (521169, 400, 1))
        self.assertEqual((second["end"], second["damage"], second["kills"]), (521168, 200, 0))
        self.assertEqual(first["players"]["q"]["first"], 46954)
        self.assertEqual(second["players"]["q"]["first"], 56)

    def test_missing_scenes_and_cutoff_do_not_create_tail_or_guess_kills(self):
        self.hit(-10, "p", "a", 1)
        self.hit(1000, "p", "a", 5)
        self.hit(1100, "q", "b", 4)
        self.hit(20000, "p", "d", 2)
        self.emit(21000, "Death", id="d", killer="0")
        self.emit(21500, "Scene", id="x", enter=1)
        first, second = self.finish(20500)
        self.assertEqual((first["damage"], first["result"]), (9, "仅见2/3只"))
        self.assertEqual((second["end"], second["kills"]), (20500, 0))
        _, later = self.finish(21000)
        self.assertEqual((later["kills"], later["targets"][0]["killer"]), (1, ""))

    def test_fighter_gaze_switch_and_enrage_evidence(self):
        self.emit(312950, "Scene", id="x", enter=1)
        self.emit(313007, "Shout", id="boss", content="杀了他们！")
        for t, player in [(313453, "p"), (313755, "p"), (318100, "q")]:
            self.emit(t, "Buff", id="35910", stack=1, caster="x", target=player)
        self.emit(333000, "Buff", id="36179", stack=1, target="x", isValid=False)
        self.hit(337776, "x", "q", 24497, "45681")
        self.hit(341280, "x", "p", 0, "45681", resultType=1, reflectionDamage=1136,
                 fullResult={"5": 1136})
        self.hit(341280, "x", "p", 6436, "45681")
        self.emit(342524, "Death", id="x", killer="q")
        self.emit(367945, "Scene", id="y", enter=1)
        self.emit(388000, "Buff", id="36179", stack=1, target="y")
        first, second = self.finish()
        self.assertEqual(first["focus"], [dict(time=313453, player="p"), dict(time=318100, player="q")])
        self.assertEqual(first["slash"], {"q": 1, "p": 1})
        self.assertEqual(first["players"]["p"]["reflected"], 1136)
        self.assertIsNone(first["players"]["p"]["first"])
        self.assertIn("待核", first["enrage"])
        self.assertEqual(second["enrage"], "已狂暴")

    def test_machine_hit_is_not_player_damage(self):
        self.hit(313037, "p", "x", 5040000)
        self.hit(325000, "machine", "x", 3360000, "46948")
        self.emit(332042, "Death", id="x", killer="p")
        wave, = self.finish()
        self.assertEqual((wave["damage"], wave["otherDamage"]), (5040000, 3360000))
        self.assertEqual(wave["otherHits"][0]["skill"], "46948")
        self.assertNotIn("machine", wave["players"])
