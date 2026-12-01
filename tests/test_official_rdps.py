import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from replayer.ReplayerBase import RankCalculator
from replayer.occ.Healer import HealerReplay
from tools.OfficialRdps import ranking_quality, recover_healer_rdps
from tools.RecordQuality import get_record_quality, load_record_quality, quality_level


class OfficialRdpsTests(unittest.TestCase):
    battle = "c" * 32

    def replay(self, rdps=20, **status):
        quality = {"status": "incomplete", "staticAttributes": "available",
                   "unmodeledEffects": ["套装 100: atExecuteScript"], **status}
        return {"overall": {"mykey": "123", "playerID": "角色", "attributeStatus": quality},
                "skill": {"general": {"rdps": rdps, "ndps": 15}}}

    def rank(self, replay, **kwargs):
        return ranking_quality(replay, "25人普通洛阳之战", "161", **kwargs)

    def write_team(self, root, rdps, name="角色", external=0):
        path = root / "database/ActorStat" / self.battle
        path.parent.mkdir(parents=True, exist_ok=True)
        player = {"name": name, "dps": rdps, "namedSource": {"增益": {"sum": external}}}
        path.write_text(json.dumps({"act": {"rdps": {"player": {"123": player}}}}), encoding="utf8")

    def test_only_full_fight_rdps_changes_and_quality_upgrade_is_preserved(self):
        replay = self.replay()
        source = get_record_quality(replay)
        q = self.rank(replay, stored_rdps=20)
        self.assertEqual(q["rankEligible"], {**source["rankEligible"], "rdps": True})
        self.assertFalse(q["precise"])
        self.assertEqual(q["unmodeledEffects"], source["unmodeledEffects"])
        self.assertEqual(q["rdpsRanking"], "computed")
        self.assertEqual(quality_level(q), quality_level(source))
        self.assertTrue(self.rank(self.replay(status="estimated", staticAttributes="estimated"))["rankEligible"]["rdps"])
        for map_detail, ver in [("835", "160"), ("828", "161"), ("other", "162")]:
            self.assertEqual(ranking_quality(replay,map_detail,ver), source)
        calc = RankCalculator(replay, {"occ-835-boss-general-rdps-161": {"num": 1, "value": json.dumps([20]*101)}}, "161")
        self.assertEqual(calc.getSkillPercent("occ","835","boss","general","rdps",20), (1,100))
        self.assertEqual(calc.getSkillPercent("occ","835","boss","other","rdps",20), (0,-1))

    def test_missing_or_unattributed_inputs_are_excluded(self):
        for v in [None, True, -1, float("nan"), float("inf")]:
            self.assertFalse(self.rank(self.replay(v))["rankEligible"]["rdps"])
        self.assertFalse(self.rank(self.replay(), stored_rdps=8)["rankEligible"]["rdps"])
        self.assertFalse(self.rank(self.replay(targetProfileUnavailable=True))["rankEligible"]["rdps"])
        self.assertFalse(self.rank(self.replay(status="unavailable"))["rankEligible"]["rdps"])
        self.assertFalse(self.rank(self.replay(0), battle_id="../file")["rankEligible"]["rdps"])

    def test_buff_only_healer_requires_the_same_team_log_and_visible_skill_gain(self):
        replay=self.replay(0)
        replay["overall"].update(map="25人英雄洛阳之战",boss="伊曼双子",battleTime=1795000000,edition="奶毒复盘pro v8.16.8")
        replay["healer"]={"table":[]}
        replay["skill"]["general"]["ndps"]=0
        team_identity=("836","伊曼双子",1795000000,"8.16.8")
        row={"name":"角色","dps":18215.22,"namedSkill":{"仙鼎·悟(增益)":{"sum":4000000}}}
        actor={"act":{"ndps":{"player":{}},"rdps":{"player":{"123":row}}}}
        def recover(identity=team_identity):
            return recover_healer_rdps(replay,self.battle,team_identity=identity)
        cwd=Path.cwd()
        with TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                target=Path("database/ActorStat",self.battle)
                target.parent.mkdir(parents=True)
                def save():
                    target.write_text(json.dumps(actor),encoding="utf8")
                save()
                self.assertEqual(recover(),18215)
                self.assertIsNone(recover(("835",*team_identity[1:])))
                self.assertIsNone(recover((*team_identity[:2],1795000001,"8.16.8")))
                self.assertIsNone(recover((*team_identity[:3],"8.16.6")))
                replay["healer"]["table"].append({"name":"角色"})
                self.assertIsNone(recover())
                replay["healer"]["table"].clear()
                actor["act"]["ndps"]["player"]["123"]={"dps":1}
                save()
                self.assertIsNone(recover())
                actor["act"]["ndps"]["player"].clear()
                row["namedSkill"]={"普通伤害":{"sum":1}}
                save()
                self.assertIsNone(recover())
            finally:
                os.chdir(cwd)

    def test_current_client_reads_damage_independently_of_healing(self):
        healer=Mock()
        healer.mykey="123"
        healer.myHealStat={}
        healer.battleTimeDict={"123":1}
        healer.mufengDict.buffTimeIntegral.return_value=0
        healer.result={"skill":{"general":{}}}
        healer.act.getRdps.return_value=7511.77
        HealerReplay.calculateSkillOverall(healer)
        self.assertEqual(healer.result["skill"]["general"]["rdps"],7511)
        self.assertEqual(healer.result["skill"]["healer"]["rhps"],0)

    def test_team_proof_for_zero_and_partial_attribution_is_sensitive_to_file_changes(self):
        root_path = Path.cwd()
        with TemporaryDirectory() as directory:
            os.chdir(directory)
            root = Path(directory)
            try:
                zero = self.replay(0)
                path = root/"record"
                path.write_text(json.dumps(zero),encoding="utf8")
                context = ("836",162,0,self.battle)
                self.assertFalse(load_record_quality(path,context)["rankEligible"]["rdps"])
                self.write_team(root,0.22)
                self.assertTrue(load_record_quality(path,context)["rankEligible"]["rdps"])
                self.write_team(root,1.89)
                self.assertFalse(load_record_quality(path,context)["rankEligible"]["rdps"])
                self.write_team(root,0.23,name="同编号的其他人")
                self.assertFalse(load_record_quality(path,context)["rankEligible"]["rdps"])
                record = self.replay(25, unresolvedTargets=["副目标"])
                self.write_team(root,25.5)
                self.assertTrue(self.rank(record,battle_id=self.battle)["rankEligible"]["rdps"])
                record["skill"]["general"]["ndps"]=25
                self.assertFalse(self.rank(record,battle_id=self.battle)["rankEligible"]["rdps"])
                self.write_team(root,25.51,external=5)
                self.assertTrue(self.rank(record,battle_id=self.battle)["rankEligible"]["rdps"])
            finally:
                os.chdir(root_path)
