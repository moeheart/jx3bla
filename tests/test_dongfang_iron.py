"""挑战东方未暝的陨铁。用匿名化事件复现 JCL 的先后顺序和缺失边界。"""
import json
from types import SimpleNamespace as NS
import unittest

from replayer.boss.futujilu.Iron import IronTracker


START = 12187466


class DongfangIronTests(unittest.TestCase):
    def setUp(self):
        self.info = NS(player=dict(a="甲", b="乙", c="丙", d="丁"),
                       npc={"boss": NS(templateID="138051")})
        self.info.getName = self.info.player.get
        self.t = IronTracker(self.info, START)

    def emit(self, at, kind, **data):
        self.t.observe(NS(dataType=kind, time=START + at, **data))

    def shout(self, at):
        self.emit(at, "Shout", id="boss", content='"且入星盘，自见死兆"')

    def buff(self, at, target, level=1, stack=1, buff="34867", **flags):
        self.emit(at, "Buff", target=target, id=buff, level=level, stack=stack, **flags)

    def skill(self, at, sid, caster, target, level=1):
        self.emit(at, "Skill", caster=caster, target=target, id=sid, level=level)

    def scene(self, at, npc_id, template, x, z):
        self.info.npc[npc_id] = NS(templateID=template, firstX=x, firstY=1, firstZ=z)
        self.emit(at, "Scene", id=npc_id, enter=1)

    def finish(self, end=600000):
        rows = self.t.finish(START + end)
        self.assertEqual(rows, json.loads(json.dumps(rows)))
        return rows

    def test_removal_reported_after_death_with_no_visible_gain(self):
        self.shout(203196)
        self.emit(204550, "Death", id="a")
        self.buff(204557, "a", stack=0)
        iron, = self.finish()
        self.assertTrue(iron["inferred"])
        self.assertEqual((iron["start"], iron["end"], iron["removalTime"]), (204550, 204550, 204557))
        self.assertEqual(iron["result"], "持铁重伤")

    def test_first_transfer_missing_sender_removal_and_gate_repeats(self):
        # 12/19 23:12:55。发出者没有 34867 消失包，星门有多次零伤害判定。
        self.shout(75183)
        self.buff(75366, "a", buff="35909")
        self.buff(76623, "a")
        self.buff(76624, "a", buff="35843")
        self.skill(79664, "47160", "a", "b")
        self.buff(79811, "b")
        for index, (x, z) in enumerate([(9391, 1466240), (10465, 1466304), (9414, 1464240)]):
            self.scene(87259 + index, "link%d" % index, "139639", x, z)
            self.scene(90175 + index, "gate%d" % index, "138757", x, 1466240)
        self.skill(93803, "45675", "ring", "b", 2)
        self.buff(93813, "b", 1, 0)
        self.buff(94067, "b", 2)
        for t in [102683, 102985, 103184, 103447, 103671, 103944, 104221]:
            self.skill(t, "46736", "gate2", "b")
        self.buff(103698, "b", 2, 0)
        self.scene(103742, "ball", "138756", 9414, 1464714)
        row, = self.finish()
        self.assertEqual((row["originID"], row["holderID"], row["level"]), ("a", "b", 2))
        self.assertEqual((row["start"], row["end"]), (76623, 103698))
        self.assertEqual([s["action"] for s in row["events"]], ["gain", "transfer", "hit", "up", "end"])
        self.assertIn("强星环", row["path"])
        self.assertEqual(row["result"], "星门投入（推定下位）")
        self.assertEqual(row["events"][-1]["ballID"], "ball")
        # 复盘截止后的元素不能拿来补证。
        self.assertIn("疑似", self.finish(103700)[0]["result"])

    def test_two_irons_two_handoffs_and_downgrade(self):
        self.shout(0)
        self.buff(100, "a")
        self.buff(101, "b")
        self.buff(200, "a", 1, 0)
        self.buff(430, "a", 2)
        self.skill(1000, "47160", "a", "c")
        self.skill(1010, "47160", "b", "d")
        self.buff(1040, "a", 2, 0)
        self.buff(1100, "d")
        self.buff(1220, "c", 2)
        self.buff(1250, "c", 2, isInitial=True)
        self.skill(1400, "45674", "river", "c")
        self.buff(1402, "c", 2, 0)
        self.buff(1510, "c", 1)
        self.skill(3000, "47160", "c", "a")
        self.buff(3210, "a")
        self.buff(6000, "d", 1, 0)
        self.buff(6001, "d", stack=0, buff="35843")
        self.emit(7000, "Death", id="a")
        first, second = self.finish()
        self.assertEqual((first["index"], first["holderID"], first["level"]), (1, "a", 1))
        self.assertIn("降至陨铁", first["path"])
        self.assertEqual(first["result"], "持铁重伤")
        self.assertEqual((second["index"], second["holderID"], second["result"]), (2, "d", "离开内场"))

    def test_ambiguous_transfer_is_not_assigned_and_touch_alone_is_not_a_deposit(self):
        self.buff(100, "a", 2)
        self.buff(100, "b", 2)
        self.skill(500, "47160", "b", "c")
        self.skill(501, "47160", "a", "c")
        self.buff(600, "c", 2)
        self.skill(700, "46736", "gate", "c")
        self.buff(2500, "c", 2, 0)
        rows = self.finish()
        self.assertEqual([row["holderID"] for row in rows], ["a", "b", "c"])
        self.assertEqual(rows[2]["result"], "消失，去向未明")
        self.assertIn("接收待核", rows[1]["path"])

    def test_exit_and_death_take_priority_over_nearby_gate(self):
        self.buff(100, "a", 5)
        self.buff(100, "b", 2)
        for who in "ab":
            self.skill(550, "46736", "gate", who)
            self.buff(590, who, 5 if who == "a" else 2, 0)
            self.buff(605, who, stack=0, buff="35843")
        self.emit(610, "Death", id="a")
        first, second = self.finish()
        self.assertEqual((first["stage"], first["result"]), ("刃·白", "持铁重伤"))
        self.assertEqual(second["result"], "离开内场")

    def test_no_iron_round_and_no_carry_over(self):
        self.shout(0)
        self.buff(50, "a", isValid=False)
        self.skill(1500, "45648", "boss", "a")
        self.buff(60000, "b", buff="35843")
        self.buff(60100, "b")
        self.buff(71000, "b", buff="35843", isInitial=True)
        self.shout(120000)
        self.buff(121000, "b")
        self.skill(123000, "47160", "b", "c")
        self.buff(123100, "c")
        empty, earlier, current = self.finish(123010)
        self.assertEqual((empty["round"], empty["index"]), (1, 0))
        self.assertEqual(earlier["round"], 2)
        self.assertEqual(earlier["end"], 120000)
        self.assertEqual((current["round"], current["holderID"]), (3, "b"))
        self.assertIn("记录截止", current["result"])
        self.assertEqual(self.finish()[-1]["holderID"], "c")

    def test_missing_initial_iron_is_marked_from_first_evidence(self):
        # 12/19 22:07:50。无获得包，第 56947、57000、57050 行依次为传出、移除、接收。
        self.shout(75260)
        self.buff(75438, "a", buff="35909")
        self.skill(79371, "47160", "a", "b")
        self.buff(79441, "a", 1, 0)
        self.buff(79568, "b")
        row, = self.finish()
        self.assertTrue(row["inferred"])
        self.assertEqual((row["originID"], row["holderID"], row["start"]), ("a", "b", 79371))
        self.assertIn("推定持有", row["path"])

    def test_one_ball_is_not_proof_of_two_simultaneous_deposits(self):
        self.buff(100, "a", 3)
        self.buff(102, "b", 2)
        self.scene(550, "gate", "138757", 9391, 1466240)
        self.skill(660, "46736", "gate", "a")
        self.skill(661, "46736", "gate", "b")
        self.buff(700, "a", 3, 0)
        self.scene(710, "ball", "138756", 9391, 1464714)
        self.buff(720, "b", 2, 0)
        self.assertEqual([r["result"] for r in self.finish()], ["疑似星门投入"] * 2)

    def test_transition_just_before_death_is_kept(self):
        self.buff(10, "a", 3)
        self.skill(1000, "45674", "river", "a")
        self.buff(1020, "a", 3, 0)
        self.buff(1130, "a", 4)
        self.buff(1160, "a", 3, 0)
        self.emit(1200, "Death", id="a")
        self.buff(1210, "a", 4, 0)
        row, = self.finish()
        self.assertEqual((row["level"], row["end"], row["result"]), (4, 1200, "持铁重伤"))
