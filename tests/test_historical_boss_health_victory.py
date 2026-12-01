"""Legacy damage thresholds require the configured HP of the actual raid difficulty."""
import contextlib
import io
from types import SimpleNamespace as NS
import unittest

from data.BattleLogData import BattleLogData
from replayer.boss.huizhangongyuecheng.Yekui import YekuiReplayer
from replayer.boss.huizhangongyuecheng.Yinxuechen import YinxuechenReplayer
from replayer.boss.taijigong.Nianle import NianleReplayer
from tools.Names import getJclEncounter, getMapFromID


CASES = (
    # Each tuple ends with the first winning integer damage amount for each legacy difficulty.
    (YekuiReplayer, "叶葵", ("133457", "134224", "134282"), "会战弓月城", 722,
     (1250046252, 13677232800, 37532775000)),
    (YinxuechenReplayer, "尹雪尘", ("133620", "134237", "134309"), "会战弓月城", 722,
     (1452916680, 15346408000, 29785140000)),
    (NianleReplayer, "年勒", ("131164", "131674", "131790"), "太极宫", 706,
     (849139200, 6683040001, 14630112001)),
)


def victory(case, map_name, amount=0, death=False, difficulty=0):
    cls, boss, templates = case[:3]
    bld = BattleLogData()
    bld.info.map = map_name
    bld.info.addPlayer("p", '"玩家"', "2", "0")
    bld.info.addNPC("boss", '"' + boss + '"')
    bld.info.npc["boss"].templateID = templates[difficulty]
    r = cls(bld, {"p": "2"}, 1000, 4000, 3000, boss, NS(item={"actor": {"filter": ""}}))
    r.initBattle()
    if amount:
        r.analyseSecondStage(NS(dataType="Skill", time=2000, caster="p", target="boss", damageEff=amount))
    if death:
        r.analyseSecondStage(NS(dataType="Death", time=3000, id="boss"))
    with contextlib.redirect_stdout(io.StringIO()):
        r.countFinal()
    return r.win


class HistoricalBossHealthVictoryTests(unittest.TestCase):
    def test_missing_reference_hp_never_turns_an_empty_fight_or_one_hit_into_a_clear(self):
        for case in CASES:
            for map_name in ("未知", "25人挑战" + case[3], "25人英雄其他副本"):
                with self.subTest(boss=case[1], map=map_name):
                    self.assertEqual(victory(case, map_name), 0)
                    self.assertEqual(victory(case, map_name, 1), 0)
                    self.assertEqual(victory(case, map_name, death=True), 1)

    def test_jcl_names_and_id_based_names_use_the_original_difficulty_thresholds(self):
        for case in CASES:
            _, boss, templates, base, first_id, thresholds = case
            for offset, first_win in enumerate(thresholds):
                map_id = str(first_id + offset)
                jcl_map = ("", "25人普通", "25人英雄")[offset] + base
                path = f"2025-01-01-00-00-00-{jcl_map}({map_id})-{boss}({templates[offset]}).jcl"
                map_names = {getJclEncounter(path)[0], getMapFromID(map_id)}
                if not offset:
                    self.assertEqual(map_names, {base, "10人普通" + base})
                for name in map_names:
                    with self.subTest(boss=boss, map=name):
                        self.assertEqual(victory(case, name, first_win - 1, difficulty=offset), 0)
                        self.assertEqual(victory(case, name, first_win, difficulty=offset), 1)


if __name__ == "__main__":
    unittest.main()
