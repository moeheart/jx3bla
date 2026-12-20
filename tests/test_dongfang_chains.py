"""索命链的点名、拦截、挣脱重置和结局。时间采用实录顺序，角色均匿名。"""
import json
from types import SimpleNamespace as NS
import unittest

from replayer.boss.futujilu.Chains import ChainTracker


START = 12187466


class DongfangChainsTests(unittest.TestCase):
    def setUp(self):
        self.tracker = ChainTracker(NS(
            npc={"puppet": NS(templateID="138637"), "pin": NS(templateID="139707")},
            player={"p": NS(), "q": NS(), "r": NS()}, getName={"p": "甲", "q": "乙", "r": "丙"}.get,
        ), START)

    def emit(self, t, skill, target="p", caster="puppet", stack=None, **kw):
        self.tracker.observe(NS(dataType="Skill" if stack is None else "Buff", time=START+t,
                                id=skill, caster=caster, target=target, stack=stack, **kw))

    def attempts(self, times):
        for i, t in enumerate(times):
            skill = "46070" if i % 2 == 0 else "46069"
            self.emit(t, skill)
            self.emit(t, skill, caster="p")

    def finish(self, end=600000):
        rows = self.tracker.finish(START + end)
        self.assertEqual(rows, json.loads(json.dumps(rows)))
        return rows

    def test_two_pulls_and_changed_player(self):
        self.emit(9196, "34416", stack=1)
        self.emit(9286, "34416", target="q", stack=1)
        self.emit(17136, "46096", level=1)
        self.emit(17196, "46096", target="q", level=2)
        self.emit(17360, "46070")
        self.emit(17439, "34311", stack=1)
        self.emit(22292, "46059")
        self.emit(22292, "46059", target="q")
        self.emit(92245, "34416", target="r", stack=1, level=2)
        self.emit(100060, "46096", target="q", level=1)
        self.emit(109492, "46059", target="q")
        first, second, third = self.finish()
        self.assertEqual([first["round"], second["round"], third["round"]], [1, 1, 2])
        self.assertEqual((first["attempts"], second["attempts"]), (1, 0))
        self.assertEqual(first["markedIDs"], ["p", "q"])
        self.assertEqual(third["markedIDs"], ["r"])
        self.assertEqual((third["playerID"], third["result"]), ("q", "已解链"))
        self.assertIn("点名 丙", third["summary"])
        self.assertIn("实际牵引 乙", third["summary"])

    def test_ignore_self_echoes_other_pins_and_npc_crush(self):
        self.emit(326161, "46096")
        self.attempts([327032, 327221, 327412, 327545, 327722, 327909])
        self.emit(328042, "34313", stack=1)
        self.emit(328121, "46948", target="worker")
        self.emit(328125, "46059", caster="pin")
        self.emit(328126, "46059", target="q")
        self.emit(328127, "46069", resultType=1)
        self.emit(331549, "46059")
        row, = self.finish()
        self.assertEqual((row["start"], row["attempts"], row["end"]), (326161, 6, 331549))
        self.assertEqual(row["weak"], [328042])
        self.assertEqual(row["result"], "已解链")

    def test_multiple_weak_points_do_not_prove_release(self):
        self.emit(326300, "46096")
        self.attempts([327552, 327793, 328052, 328162, 328365, 328489])
        self.emit(328759, "34313", stack=1)
        self.emit(338682, "34313", stack=0)
        self.emit(339005, "34312", stack=6)
        self.attempts([339529, 339647, 339754, 339829, 340172, 340483])
        self.emit(340745, "34313", stack=1)
        self.emit(350431, "34313", stack=0)
        self.emit(350748, "34312", stack=6)
        self.emit(352987, "46948")
        self.tracker.observe(NS(dataType="Death", time=START + 353000, id="p"))
        self.emit(353021, "34311", stack=0)
        row, = self.finish()
        self.assertEqual(list(map(len, row["groups"])), [6, 6, 0])
        self.assertEqual((row["attempts"], row["end"], row["result"]), (12, 352987, "碎骨击命中"))
        self.assertIn("46948", row["summary"])
        partial, = self.finish(340000)
        self.assertEqual((partial["attempts"], partial["result"]), (10, "未见结局"))

    def test_death_and_buff_loss_do_not_prove_release_or_crush(self):
        self.emit(176941, "46096")
        self.tracker.observe(NS(dataType="Death", time=START + 195305, id="p"))
        self.emit(195307, "34311", stack=0)
        self.emit(234163, "46096")
        self.emit(247409, "34311", stack=0)
        self.emit(333312, "46059")
        first, second = self.finish()
        self.assertEqual((first["result"], first["end"]), ("解链前重伤", 195305))
        self.assertEqual((second["result"], second["end"]), ("状态消失，结局待核", 247409))
