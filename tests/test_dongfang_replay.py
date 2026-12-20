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
    replay = DongfangWeimingReplayer(bld, {k: p.occ for k, p in bld.info.player.items()},
                                      1000, 40000, 39000, "东方未暝",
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

    def test_fourth_collapse_uses_actual_loss_and_does_not_end_the_fight(self):
        # 五场四次覆灭中，前三场结算后仍有玩家输出，后两场末次扣血被剩余气血截断。
        for effective, player_total, after in ((73177500, 609812500, 22904823),
                                                (59469144, 623520856, 0),
                                                (69913071, 613076929, 0)):
            with self.subTest(effective=effective):
                events = [skill(1100, "1", "p", "boss", player_total - after)]
                for i, amount in enumerate((48785000, 97570000, 146355000, 73177500)):
                    events.append(skill(2000 + 4000 * i, "45679", target="boss", amount=amount,
                                        damageEff=amount if i < 3 else effective))
                events.extend([skill(15000, "1", "p", "boss", after),
                               skill(22000, "1", "p", "boss", 1000)])
                replay = run(log(*events, messages=[victory()]))
                self.assertEqual((replay.win, replay.finalTime), (1, 18000))
                self.assertEqual(len(replay.detail['collapse']), 4)
                fourth = replay.detail['collapse'][3]
                self.assertEqual((fourth['rawDamage'], fourth['damage']), (73177500, effective))
                self.assertEqual(replay.detail['bodyDamageSummary'],
                                 {'players': player_total, 'mechanism': 292710000 + effective})
                self.assertEqual(run(log(*events)).win, 0)
        self.assertTrue(_needs_reanalysis(dict(mapDetail='浮屠寂庐', bossAnalyseName='东方未暝',
                                               dongfangRevision=1, gameEdition='162', timestamp=1797693175)))

    def test_star_burn_is_a_periodic_hit_not_an_extra_zodiac_collision(self):
        replay = run(log(skill(1200, '45887', amount=200),
                         skill(2200, '36077', scheme=2, amount=120),
                         skill(3200, '36077', scheme=2, fullResult={'9': '300'}),
                         skill(4200, '36077', scheme=1, amount=130),
                         skill(5200, '36077', scheme=2, level=2, amount=130)))
        waves = replay.detail['hazards']
        self.assertEqual([wave['name'] for wave in waves], ['黄道星团', '星灼', '星灼'])
        self.assertEqual(waves[-1]['hits'][0]['absorb'], 300)
        self.assertEqual(replay.statDict['p']['battle']['zodiacHits'], 1)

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

    def test_nail_timeline_marks_onset_and_preserves_absorption_window_in_details(self):
        replay = example()
        note, = replay.potList
        self.assertEqual((note[2], note[6]), (2, 0))
        self.assertIn("治疗乙", "\n".join(note[5]))
        call, = [row for row in replay.bh.log["call"]["p"] if row["skillid"] == "35909"]
        self.assertEqual((call["start"], call["duration"]), (9000, 0))
        item, = replay.detail["dongfang"]["nails"]
        self.assertEqual((item["start"], item["end"]), (8000, 8200))
        self.assertEqual(replay.statDict["q"]["battle"]["addDamage"], 800)

    def test_cast_axis_omits_player_actions_and_settlements_without_losing_detail(self):
        replay = run(log(buff(1200, "34306"), buff(1600, "34306", 0),
                         NS(dataType="Shout", time=1980, id="boss", content="离殇舞，万物断！"),
                         NS(dataType="Cast", time=2000, id="45650", caster="boss"),
                         NS(dataType="Cast", time=6240, id="45651", caster="boss"),
                         NS(dataType="Cast", time=6800, id="45679", caster="i"),
                         skill(7100, "47075", "i"), skill(7700, "47108", amount=200),
                         skill(8300, "45690", amount=300), skill(8550, "46949", amount=200),
                         skill(12000, "45679", target="boss", amount=48785000),
                         NS(dataType="Shout", time=20000, id="boss", content="地迸天顷，众生同葬！"),
                         skill(32000, "45678", amount=1000)))
        self.assertEqual([(e["skillname"], e["start"], e["duration"], e["type"])
                          for e in replay.bh.log["environment"]],
                         [("旋舞剪", 2000, 0, "cast"), ("天垣覆灭", 6800, 0, "cast"),
                          ("刀风骨影", 8550, 0, "skill"), ("天垣覆灭", 20000, 0, "shout")])
        self.assertFalse(replay.bh.log["call"])
        self.assertEqual(replay.detail["platform"], [dict(playerID="p", start=200, end=600)])
        self.assertEqual(replay.detail["resonance"][0]["color"], "红")
        self.assertEqual(len(replay.detail["hazards"]), 4)
        self.assertEqual(replay.detail["bodyDamageSummary"]["mechanism"], 48785000)
        meta = dict(mapDetail='浮屠寂庐', bossAnalyseName='东方未暝', gameEdition='162',
                    rhpsCalculatorRevision=None, win=1, timestamp=1797693175)
        self.assertTrue(_needs_reanalysis(dict(meta, dongfangRevision=2)))
        self.assertFalse(_needs_reanalysis(dict(meta, dongfangRevision=replay.detail["dongfangRevision"])))

    def test_inner_windows_follow_entries_and_group_exits_or_combat_end(self):
        def other(time, stack=1):
            event = buff(time, "35843", stack)
            event.target = "q"
            return event

        replay = run(log(NS(dataType="Shout", time=2000, id="boss", content="且入星盘"),
                         buff(3070, "35843"), other(3300), buff(5100, "35843", 0), other(9800, 0),
                         buff(18000, "35843"), other(18100), other(19000, 0), messages=[victory(29500)]))
        env = replay.bh.log["environment"]
        self.assertEqual([(e["start"], e["duration"]) for e in env], [(3070, 6730), (18000, 11500)])
        self.assertEqual(replay.bh.log["call"]["q"][0]["teamStart"], 3070)
        self.assertEqual(replay.bh.log["call"]["p"][0]["duration"], 2030)
        self.assertEqual(replay.bh.log["call"]["p"][1]["duration"], 11500)
        fallback = run(log(NS(dataType="Shout", time=2300, id="boss", content="且入星盘")))
        shout, = fallback.bh.log["environment"]
        self.assertEqual((shout["start"], shout["duration"], shout["type"]), (2300, 0, "shout"))

    def test_simultaneous_deaths_do_not_end_a_survivors_inner_window(self):
        # 23:43:31 团灭场，首轮进场不到半秒便有多人重伤，仍有人留到战斗结束。
        def entry(time, target, stack=1):
            event = buff(time, "35843", stack)
            event.target = target
            return event

        for leave, expected in (("death", 40000), ("remove", 2450)):
            with self.subTest(leave=leave):
                exits = ([NS(dataType="Death", id="p", time=2430), NS(dataType="Death", id="q", time=2450)]
                         if leave == "death" else [entry(2430, "p", 0), entry(2450, "q", 0)])
                bld = log(entry(2000, "p"), entry(2050, "q"), entry(2100, "r"), *exits)
                bld.info.addPlayer("r", "玩家丙", "2d", "0")
                replay = run(bld)
                env, = replay.bh.log["environment"]
                self.assertEqual(env["start"] + env["duration"], expected)
                self.assertEqual(replay.bh.log["call"]["p"][0]["duration"], 430)
                self.assertEqual(replay.bh.log["call"]["r"][0]["duration"], expected - 2100)

    @unittest.skipUnless(QApplication, "requires PySide6")
    def test_team_uses_cast_and_personal_keeps_actual_target_time_after_json_reload(self):
        from window.QtTimeline import CALLS, export_text, timeline_data
        replay = run(log(NS(dataType="Cast", time=30900, id="45667", caster="boss"),
                         buff(31100, "34564"), buff(35300, "34487"), buff(37000, "34487", 0)))
        history = json.loads(json.dumps(replay.bh.log))
        personal = dict(environment=history["environment"], call=history["call"]["p"])
        actor = NS(bh=NS(log=history), playerNames={"p": "玩家甲"}, startTime=1000, finalTime=40000,
                   occResult={"玩家甲": {"result": {"replay": personal}}})
        for player in (None, "玩家甲"):
            _, marks, exports = timeline_data(actor, player)
            calls = [m for m in marks if m.track == CALLS]
            self.assertEqual([(m.start, m.end) for m in calls], [(30100, 30100), (34300, 34300)])
            self.assertEqual([m.anchor for m in calls], [29900, 29900] if player is None else [30100, 34300])
            self.assertEqual(export_text(exports, 0), "29.9,骨锁连环;\n")
            self.assertEqual(export_text(exports, 0, True).count("骨锁连环"), 1)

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
    def test_collapse_page_preserves_raw_and_effective_amounts_after_reload(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QLabel, QTableView
        from window.QtDongfang import DongfangView
        app = QApplication.instance() or QApplication([])
        replay = run(log(skill(1100, "1", "p", "boss", 623520856),
                         skill(3000, "45679", target="boss", amount=73177500, damageEff=59469144)))
        view = DongfangView(NS(detail=json.loads(json.dumps(replay.detail)), names_by_id={'p': 'p'},
                               _redact=str, occupations={}))
        try:
            page = view.widget(3)
            text = ' '.join(label.text() for label in page.findChildren(QLabel))
            self.assertIn("623,520,856", text)
            self.assertIn("59,469,144", text)
            model = page.findChild(QTableView).model()
            self.assertEqual([model.index(0, i).data() for i in (4, 5)], ["73,177,500", "59,469,144"])
        finally:
            view.close()
            view.deleteLater()
            app.processEvents()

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
