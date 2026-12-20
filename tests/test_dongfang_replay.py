"""挑战浮屠寂庐路由、结算、战斗记录和保存后重开的匿名回归。"""
import json
import os
from types import SimpleNamespace as NS
import unittest

from data.DataContent import OverallData
from data.ReplayLibrary import _needs_reanalysis
from equip.CangshengAttributeData import get_target_profiles
from replayer.HealingAbsorb import absorb_capacity
from replayer.JclTimingHps import JclTimingHps
from replayer.boss.futujilu.DongfangWeiming import DongfangWeimingReplayer, dongfang_encounter
from tools.Names import getBossesForMap, getGameEditionFromTime, getIDFromMap, getJclEncounter, getMapFromID

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


def skill(time, key, caster="boss", target="p", amount=0, **fields):
    values = dict(dataType="Skill", time=time, id=key, caster=caster, target=target,
                  damage=amount, damageEff=amount, level=1, scheme=1, full_id=f"1,{key},1",
                  fullResult={}, heal=0, healEff=0, resultType=0)
    values.update(fields)
    return NS(**values)


def buff(time, key, stack=1):
    return NS(time=time, dataType="Buff", target="p", caster="boss", id=key, stack=stack,
              delete="false" if stack else "true", level=1, full_id=f"2,{key},1")


def victory(time=18000, channel="MSG_SYS", prefix=""):
    return NS(time=time, channel=channel, content=prefix+"[全胜！25人挑战浮屠寂庐]：1/2，击败东方未暝！25人挑战(完成)")


def log(*events, messages=()):
    info = OverallData()
    info.map, info.battleTime = "浮屠寂庐", 1797693175
    info.skill = {}
    info.addPlayer("p", "玩家甲", "2d", "0")
    info.addPlayer("q", "治疗乙", "5h", "0")
    info.npc = {k: NS(templateID=v, name=k) for k, v in
                (("boss", "138051"), ("i", "139662"), ("a", "139288"), ("b", "141786"))}
    return NS(info=info, log=list(events), systemMessages=messages)


def run(bld):
    replay = DongfangWeimingReplayer(bld, {"p": "2d", "q": "5h"}, 1000, 40000, 39000, "东方未暝",
                                      NS(item={"actor": {"filter": ""}}))
    replay.initBattle()
    for e in bld.log:
        replay.analyseSecondStage(e)
    replay.countFinal()
    replay.countFinal()
    return replay


def example():
    return run(log(
        buff(2000, "34291"), buff(9000, "35909"),
        skill(9200, "100", "q", fullResult={"8": "12000"}),
        skill(10000, "45648", amount=41000, level=2),
        skill(12000, "123", "p", "a", 20000),
        NS(dataType="Death", time=12200, id="a", killer="p"),
        skill(18000, "123", "q", "b", 800),
        NS(dataType="Death", time=18500, id="b", killer="q")))


class DongfangReplayTests(unittest.TestCase):
    def test_map_and_early_pull_require_body_evidence(self):
        self.assertEqual(getJclEncounter("2026-12-18-20-00-00-25人挑戰浮屠寂廬(868)-匿名(138051).jcl"),
                         ("浮屠寂庐", "东方未暝"))
        self.assertEqual(getIDFromMap("25人挑战浮屠寂庐"), "868")
        self.assertEqual(getBossesForMap("868"), {"东方未暝": 1})
        self.assertEqual(getMapFromID("869"), "未知")
        self.assertEqual(getGameEditionFromTime("868", 1797693175), "162")
        self.assertFalse(dongfang_encounter(log(), "碧蝶"))
        self.assertTrue(dongfang_encounter(log(NS(dataType="Battle", id="boss", fight=1)), "碧蝶"))
        self.assertTrue(_needs_reanalysis(dict(mapDetail="浮屠寂庐", bossAnalyseName="东方未暝",
                                               gameEdition="0", timestamp=1797693175)))
        info = log().info
        self.assertEqual(info.getSkillName("1,45678,1"), "天垣覆灭")
        self.assertEqual({n["level"] for n in get_target_profiles(info).values()}, {54})
        self.assertEqual(len(get_target_profiles(info)), 4)

    def test_only_boss_death_or_matching_system_message_trims_victory(self):
        death = NS(time=37000, dataType="Death", id="boss")
        replay = run(log(skill(17800, "10", "p", "boss", 50), skill(21000, "45670", amount=10),
                         death, messages=[victory(2000, prefix="[茗伊插件]"), victory(3000, "OTHER"), victory()]))
        self.assertEqual((replay.win, replay.finalTime, replay.bh.finalTime), (1, 18000, 18000))
        self.assertEqual(replay.detail["hazards"], [])
        self.assertEqual(replay.statDict["p"]["battle"]["bodyDamage"], 50)
        self.assertEqual(run(log(death)).finalTime, 37000)
        bld = log(messages=[victory(41000), victory(500)])
        bld.info.recountMarkers = [(True, "same", 0, 2000, 0, 0), (False, "same", 0, 40000, 0, 33000)]
        replay = run(bld)
        self.assertEqual((replay.win, replay.finalTime), (0, 35000))

    def test_multiple_targets_do_not_multiply_resonance_or_collapse(self):
        replay = run(log(NS(dataType="Cast", time=2000, id="45679", caster="i"),
                         NS(dataType="Shout", time=2010, id="boss", content="地迸天顷，众生同葬！"),
                         skill(2200, "47075", "i", "p", 100), skill(2201, "47075", "i", "q", 90),
                         skill(3100, "45679", target="boss", amount=48785000),
                         NS(dataType="Shout", time=23000, id="boss", content="地迸天顷，众生同葬！"),
                         skill(35000, "45678", amount=300), skill(35002, "45678", target="q", amount=400),
                         NS(dataType="Death", time=35010, id="q")))
        self.assertEqual(replay.detail["resonance"][0]["players"], ["p", "q"])
        first, second = replay.detail["collapse"]
        self.assertEqual((first["source"], first["damage"]), ("读条", 48785000))
        self.assertEqual((second["source"], second["result"]), ("喊话", "覆灭命中"))
        self.assertEqual(replay.detail["hazards"][0]["deaths"], ["q"])
        self.assertEqual(replay.statDict["p"]["battle"]["bodyDamage"], 0)

    def test_absorb_counts_and_reflection_and_npc_victims_are_not_hits(self):
        replay = run(log(buff(1500, "36082", 2), skill(1700, "47108", fullResult={"9": "2500"}),
                         skill(1710, "47108", resultType=1), skill(2000, "46948", target="b", amount=100),
                         skill(2100, "45690", amount=900), skill(2200, "1", amount=30),
                         NS(time=2280, dataType="Death", id="p")))
        first, second = replay.detail["hazards"]
        self.assertEqual(first["hits"][0]["absorb"], 2500)
        self.assertEqual(first["hits"][0]["stacks"], {"陨铁震荡": 2})
        self.assertFalse(second["deaths"])
        self.assertEqual(replay.statDict["p"]["battle"]["shockHits"], 1)

    def test_timeline_and_notice_use_same_absorption_window(self):
        replay = example()
        note, = replay.potList
        self.assertEqual((note[2], note[6]), (2, 0))
        self.assertIn("治疗乙", "\n".join(note[5]))
        call, = [row for row in replay.bh.log["call"]["p"] if row["skillid"] == "35909"]
        self.assertEqual((call["start"], call["duration"]), (9000, 200))
        self.assertEqual(replay.statDict["q"]["battle"]["addDamage"], 800)

    def test_received_healing_profiles_do_not_modify_older_data(self):
        self.assertEqual(absorb_capacity("2,35909,1", None, game_edition=162), 12000)
        self.assertIsNone(absorb_capacity("2,35909,1", None, game_edition=161))
        axis = JclTimingHps(None, {"p": NS()}, [], game_edition=162)
        self.assertEqual(axis.resist_profiles["2,36082,1"]["Solar"], -1024)
        axis.received.buff(buff(1000, "35862", 2))
        self.assertEqual(axis.received.active["p"]["35862"][4], -820)
        axis.received.buff(buff(2000, "35862", 0))
        self.assertFalse(axis.received.active["p"])

    @unittest.skipUnless(QApplication, "requires PySide6")
    def test_saved_report_mask_and_wave_switch(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from window.QtResults import BattleView
        from window.QtDongfang import DongfangView
        app = QApplication.instance() or QApplication([])
        replay = example()
        view = BattleView(NS(detail=json.loads(json.dumps(replay.detail)), potList=replay.potList,
                             playerNames={"p": "玩家甲", "q": "治疗乙"}, statDict=list(replay.statDict.values())),
                          mask=True)
        try:
            view.tabs.setCurrentIndex(1)
            panel = view.findChild(DongfangView)
            self.assertEqual(panel.count(), 6)
            self.assertEqual(panel.wave.count(), 2)
            self.assertEqual(panel.damage.model().index(0, 1).data(), "20,000")
            panel.wave.setCurrentIndex(1)
            self.assertEqual(panel.damage.model().index(0, 1).data(), "800")
            self.assertEqual(panel.damage.model().index(1, 1).data(), "0")
            view.tabs.setCurrentIndex(2)
            self.assertIn("碎钉刺", view.pot_details.toPlainText())
            self.assertNotIn("治疗乙", view.pot_details.toPlainText())
        finally:
            view.close()
            view.deleteLater()
            app.processEvents()
