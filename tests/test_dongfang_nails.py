"""碎钉刺实录时间差及分摊判据的匿名回归。"""
import json
from types import SimpleNamespace as NS
import unittest

from replayer.boss.futujilu.Nails import NailTracker, nail_pot


def buff(time, key="35909", player="p", stack=1, level=1, valid=True):
    return NS(dataType="Buff", time=1000+time, id=key, target=player, level=level,
              stack=stack, delete="false" if stack else "true", isValid=valid,
              full_id=f"2,{key},{level}")


def skill(time, key="1", target="p", caster="h", debt=0, heal=0, effective=0, **result):
    return NS(dataType="Skill", time=1000+time, id=key, target=target, caster=caster,
              full_id=f'"1,{key},1"', heal=heal, healEff=effective, sourceLine=156,
              fullResult={"8": str(debt), "6": str(heal), "14": str(effective), **result})


def replay(*events, end=18000):
    names = dict(p="甲", h="治疗", q="乙")
    info = NS(player=names, getName=names.get, getSkillName=lambda code: "治疗技" + code.split(",")[1])
    tracker = NailTracker(info, 1000)
    for event in events:
        tracker.observe(event)
    result = tracker.finish(1000+end)
    json.dumps(result)
    return result


class NailTests(unittest.TestCase):
    def test_snapshot_lag_and_mixed_last_packet(self):
        # 23:12:55 第一轮，前两笔先于 Buff 快照 272 / 160ms。
        row, = replay(buff(1, "34291"), skill(6928, debt=2687), skill(7040, debt=840), buff(7200),
                      *(skill(7345+i, debt=v) for i, v in enumerate((1106, 1999, 1999, 1999, 1106))),
                      skill(7351, debt=264, heal=842), skill(7360, heal=125), buff(7433, stack=0),
                      skill(8160, "45648"))
        self.assertEqual((row["start"], row["end"]), (6928, 7351))
        self.assertEqual((row["absorbed"], row["total"], row["effective"]), (12000, 12842, 0))
        self.assertEqual((row["before"], row["after"], row["iron"]), (12000, 0, False))
        self.assertIn("272", row["notes"][0])
        self.assertEqual(len(row["heals"]), 8)

    def test_order_in_same_millisecond_and_independent_iron_evidence(self):
        row, = replay(buff(400), skill(950, "45647", "q", "p"), skill(951, "45647", "p", "p"),
                      skill(952, "45647", "q", "p"), skill(1000, debt=8459),
                      skill(1000, "45648"), skill(1000, caster="p", debt=3541, heal=340, effective=70),
                      buff(1100, stack=0), buff(1250, "34867"))
        self.assertEqual(row["partners"], ["乙"])
        self.assertEqual((row["before"], row["after"], row["iron"]), (8459, 3541, True))
        self.assertEqual(row["effective"], 70)
        self.assertEqual(row["heals"][-1]["sourceLine"], 156)
        self.assertEqual(row["heals"][-1]["caster"], "甲")
        pot = nail_pot(row, {"p": "2d"}, "东方未暝")
        self.assertEqual(pot[:4], ["甲", "2d", 2, "东方未暝"])
        self.assertEqual(pot[6], 0)
        for label in ("分摊前吸收 8459", "分摊后吸收 3541", "甲 · 治疗技1", "治疗 · 治疗技1"):
            self.assertIn(label, "\n".join(pot[5]))

    def test_missing_end_and_late_final_packet(self):
        rows = replay(buff(100), buff(110, player="q"), skill(250, debt=3844), buff(350, stack=0),
                      skill(351, heal=100), skill(384, debt=8156), skill(385, debt=200),
                      skill(400, "45648"), skill(500, target="q", debt=12000),
                      skill(9000, target="q", heal=500))
        self.assertEqual([r["end"] for r in rows], [384, 500])
        self.assertEqual([r["total"] for r in rows], [12000, 12000])
        self.assertIn("34", rows[0]["notes"][0])
        self.assertIn("未见碎钉刺移除", rows[1]["notes"][0])

    def test_missing_iron_gain_is_not_a_direct_confirmation(self):
        row, = replay(buff(100), skill(200, debt=1247), skill(1000, "45648"),
                      skill(3400, debt=10753), skill(3990, "47160", "q", "p"),
                      buff(4060, "34867", stack=0))
        self.assertIsNone(row["iron"])
        self.assertIsNone(row["ironTime"])
        self.assertEqual(row["ironText"], "疑似出铁")
        row, = replay(buff(100), skill(200, debt=12000), skill(1000, "45648"),
                      skill(1460, "47160", "p", "q"), buff(1680, "34867"))
        self.assertFalse(row["iron"])

    def test_retain_zero_death_and_unresolved_with_fight_clipping(self):
        rows = replay(buff(-100), buff(100), buff(150), buff(165, player="h", valid=False),
                      buff(175, player="q"), skill(185, "45648"),
                      NS(dataType="Death", time=1190, id="p"), skill(195, debt=12000),
                      skill(200, target="q", debt=1200), skill(400, target="q", debt=10800),
                      buff(420, player="q", stack=0), buff(450, "34867"), end=300)
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["outcome"], rows[0]["total"]), ("重伤", 0))
        self.assertIsNone(rows[0]["iron"])
        self.assertEqual((rows[1]["outcome"], rows[1]["absorbed"], rows[1]["end"]), ("未见移除", 1200, 300))
        self.assertIn("吸收0", nail_pot(rows[0], {}, "东方未暝")[4])

    def test_snapshot_missing_requires_complete_matching_absorption(self):
        rows = replay(buff(100, "34291"), buff(150, "34291", "q"), buff(160, "34291", "h"),
                      buff(6600, "20399", "h", level=4), skill(6800, target="q", debt=120),
                      skill(6810, target="h", debt=12000), skill(6840, debt=384), skill(6900, debt=4038),
                      skill(6901, debt=7330), skill(6902, debt=248, heal=393), skill(7800, "45648"),
                      skill(7810, "45648", "q"), skill(7811, "45648", "h"))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["inferred"])
        self.assertIn("推定", nail_pot(rows[0], {}, "东方未暝")[4])

    def test_removal_only_with_payments_on_both_sides_of_split(self):
        # 12/19 21:52:37 第四轮，无 35909 获得快照，分摊后仍有五笔吸收。
        row, = replay(buff(244, "34291"), skill(7486, debt=6365), skill(8140, "45648"),
                      skill(8141, debt=1538), buff(8475, "34867"), skill(10352, debt=4097),
                      buff(10461, stack=0))
        self.assertTrue(row["inferred"])
        self.assertEqual((row["before"], row["after"], row["iron"]), (6365, 5635, True))
        self.assertEqual((row["start"], row["end"]), (7486, 10352))
        self.assertIn("仅见碎钉刺移除", row["notes"][0])

    def test_separate_rounds_and_do_not_credit_other_channels(self):
        rows = replay(NS(dataType="Cast", id="45646", time=1000), buff(50, "34291"),
                      buff(7050), skill(7100, target="boss", caster="p", **{"7": "88"}),
                      skill(7150, **{"9": "99999"}), skill(7200, debt=11870), skill(7500, "45648"),
                      buff(7600, stack=0), buff(9000, "34867"), buff(30000, "34291"),
                      buff(37000), buff(37100, "20399", level=4), skill(37200, debt=13000),
                      buff(38000, stack=0), end=40000)
        self.assertEqual([r["round"] for r in rows], [1, 2])
        self.assertEqual((rows[0]["leech"], rows[0]["total"], rows[0]["iron"]), (88, 11870, False))
        self.assertEqual(rows[0]["outcome"], "已移除，未见吸满")
        self.assertEqual(rows[1]["outcome"], "吸收归属待核")
