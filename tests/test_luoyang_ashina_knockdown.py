"""Anonymized event order from the November 30 JCLs, runnable without a game installation."""
from types import SimpleNamespace as NS
import unittest

from data.BattleLogData import BattleLogData
from replayer.boss.luoyangzhizhan.AshinaChengqing import LuoyangAshinaChengqingReplayer as Ashina
from tools.ValidateLuoyangLastTwo import event, damage


HERO = ("25人英雄洛阳之战", "139378", "141651", 3076520, 3076630, 3076667, 826609, 827693, 3077185)
TEN = ("洛阳之战", "138376", "141646", 12120310, 12120348, 12120361, 365479, 366566, 12121013)


def run(case, events, cutoff=None, chest=None):
    map_name, template, chest_template, last, *_ = case
    bld = BattleLogData()
    bld.info.map = map_name
    bld.info.skill = {}
    for key in ("p", "q"):
        bld.info.addPlayer(key, '"' + key + '"', "2", "0")
    for key, tid in (("boss", template), ("other", template), ("chest", chest or chest_template),
                     ("clone", "139331")):
        bld.info.addNPC(key, '"测试"')
        bld.info.npc[key].templateID = tid
    start, end = last - 10000, last + 3000
    r = Ashina(bld, {"p": "2", "q": "2"}, start, end, end - start, "阿史那承庆",
               NS(item={"actor": {"filter": ""}}))
    r.initBattle()
    r.recordEquipment({})
    if cutoff is not None:
        r.trimmedFinalTime = cutoff
    for e in events:
        r.analyseSecondStage(e)
    r.trimTime()
    r.getResult()
    return r


def tail(case):
    _, _, _, last, spawn, knockdown, frame, expiry, leave = case
    return [damage(last), event("Scene", spawn, id="chest", enter=1),
            event("Buff", knockdown, id="35875", caster="boss", target="p", stack=1, level=1,
                  isInitial=False, isValid=True, delete="false", frame=frame, end=expiry),
            event("Battle", leave, id="boss", fight=0, hp=1, hpMax=1)]


class AshinaKnockdownTests(unittest.TestCase):
    def test_difficulty_aliases_preserve_the_same_boss_and_exit(self):
        normal = ("25人普通洛阳之战", "139323", "141647", *HERO[3:])
        for case, aliases in ((TEN, ("洛阳之战", "10人普通洛阳之战", "10人普通洛陽之戰", "828", 828)),
                              (normal, ("25人普通洛阳之战", "835", 835)),
                              (HERO, ("25人英雄洛阳之战", "836", 836))):
            hit, _, knockdown, leave = tail(case)
            for name in aliases:
                with self.subTest(map=name):
                    r = run((name, *case[1:]), [hit, knockdown, leave])
                    self.assertEqual((r.win, r.finalTime), (1, leave.time))
                    self.assertEqual(r.detail["winEvidence"][-1]["template"], case[1])
                    r.bld.info.map = "异图"
                    self.assertIsNone(r.victoryEvidence.resolve())

    def test_ten_player_completion_matches_observed_system_message_only(self):
        hit, _, knockdown, leave = tail(TEN)
        original = "[全胜！洛阳之战]：4/5，击败阿史那承庆(完成)"
        case = ("10人普通洛阳之战", *TEN[1:])
        def message(text, channel="MSG_SYS"):
            return event("System", knockdown.time, content=text, channel=channel)
        r = run(case, [hit, message(original + "\\n"), leave])
        self.assertEqual((r.win, r.detail["winReason"]), (1, "boss_completion_and_combat_exit"))
        for wrong in (message(original, "MSG_OTHER"), message(original.replace("4/5", "0/5")),
                      message(original.replace("(完成)", "！(完成)")), message("转发：" + original),
                      message(original.replace("洛阳之战", "25人英雄洛阳之战")),
                      message("赛季荣誉[首领击伤·入门]：1/15"), message("赛季荣誉[10人普通首领击伤·大师]：1/50")):
            self.assertFalse(run(case, [hit, wrong, leave]).win)

    def test_november_30_knockdown_then_combat_exit_survives_removing_all_rewards(self):
        for case in (HERO, TEN):
            with self.subTest(difficulty=case[0]):
                hit, chest, knockdown, leave = tail(case)
                for rows in ((hit, chest, knockdown, leave), (hit, knockdown, leave)):
                    r = run(case, rows)
                    self.assertEqual((r.win, r.finalTime, r.detail["winReason"]),
                                     (1, leave.time, "long_pressure_and_combat_exit"))
                    self.assertEqual(r.detail["winEvidence"][-1]["pressureTime"], knockdown.time)
                    self.assertEqual(r.detail["winEvidence"][-1]["remainingFrames"], knockdown.end - knockdown.frame)

    def test_one_target_missing_exit_needs_separate_evidence(self):
        hit, chest, knockdown, leave = tail(HERO)
        self.assertFalse(run(HERO, [hit, knockdown]).win)
        for rows in ([hit, chest], [hit, chest, knockdown]):
            r = run(HERO, rows)
            self.assertEqual((r.win, r.finalTime, r.detail["winReason"]),
                             (1, chest.time, "ashina_encounter_chest"))
        self.assertFalse(run(HERO, [hit, chest], chest="141646").win)
        self.assertFalse(run(HERO, [chest]).win)
        self.assertFalse(run(HERO, [hit, chest, damage(leave.time)]).win)

    def test_synchronous_long_knockdowns_can_survive_missing_exit(self):
        hit, chest, p, _ = tail(HERO)
        q = NS(**dict(vars(p), target="q", time=p.time + 100))
        for rows in ([hit, p, q], [hit, chest, p, q]):
            r = run(HERO, rows)
            self.assertEqual((r.win, r.finalTime, r.detail["winReason"]), (1, p.time, "group_long_pressure"))
        for change in ({"target": "p"}, {"time": p.time + 1001}, {"caster": "other"}, {"end": p.frame + 956}):
            self.assertFalse(run(HERO, [hit, p, NS(**dict(vars(q), **change))]).win)
        self.assertFalse(run(HERO, [hit, p, q], cutoff=p.time).win)

    def test_wipe_exit_and_resumed_combat_are_not_victories(self):
        # Heroic 11/14 21:42:22: final boss hit at 8648399 and boss combat exit
        # 922 ms later. The next pull at 21:51:56 cleared; this one had no 35875.
        wipe = (*HERO[:3], 8648399, 0, 0, 0, 0, 8649321)
        self.assertFalse(run(wipe, [damage(8648399), event("Battle", 8649321, id="boss", fight=0)]).win)
        hit, chest, p, leave = tail(HERO)
        for change in ({"end": p.frame + 956}, {"end": p.frame + 960}, {"stack": 0}, {"level": 2},
                       {"delete": "true"}, {"isInitial": True}, {"isValid": False},
                       {"caster": "clone"}, {"caster": "other"}, {"target": "clone"}):
            self.assertFalse(run(HERO, [hit, NS(**dict(vars(p), **change)), leave]).win)
        self.assertFalse(run(HERO, [hit, p, NS(**dict(vars(leave), id="other"))]).win)
        self.assertFalse(run(HERO, [hit, NS(**dict(vars(leave), time=p.time - 1)), p]).win)
        self.assertFalse(run(HERO, [hit, p, damage(p.time), leave]).win)
        for resumed in (damage(leave.time + 1), event("Battle", leave.time + 1, id="boss", fight=1),
                        event("Scene", leave.time + 1, id="boss", enter=1)):
            self.assertFalse(run(HERO, [hit, chest, p, leave, resumed]).win)


if __name__ == "__main__":
    unittest.main()
