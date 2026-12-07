import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from replayer.ReplayerBase import RankCalculator, ReplayerBase
from serverFunc import UpdateReplayRank as daily
from test_cangsheng_rank_collection import replay_record
from tools.HealingRank import axis_group, healing_revision_change, personal_healing, sword_healer_rows, window_group
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config


class HealingRankTests(unittest.TestCase):
    def report(self, row):
        axis = dict(get_thps_config(row[5], row[6]), hps=123.8, modelRevision=THPS_MODEL_REVISION)
        return {"overall": {"playerID": row[1], "boss": row[6], "map": row[5]},
                "skill": {"healer": {"thps": 123, "rhps": 88}},
                "healer": {"thps": axis, "thpsCustom": dict(axis, hps=9999), "rhpsModelRevision": 2,
                           "table": [{"name": row[1], "heal": 150, "healEff": 50, "rhps": 88, "thps": 123}]}}

    def test_huajian_specialization_keeps_observed_zero_and_personal_segment(self):
        from replayer.TimingHps import TimingHps
        from replayer.occ.HuaJianYou import HuaJianYouReplayer
        row = replay_record("9.0.0", "161")
        row[5:7] = ["25人英雄洛阳之战", "田承嗣"]
        actor = object.__new__(HuaJianYouReplayer)
        actor.result = {"overall": {"playerID":row[1], "boss":row[6], "map":row[5]}, "skill":{"general":{}}}
        actor.window, actor.gameEdition, actor.mykey = SimpleNamespace(stat_percent={}), "161", "p"
        info = SimpleNamespace(player={"p":None}, getName=lambda _:row[1])
        axis = TimingHps(10,0.2).export(1000,info,{"p":"2d"},include_players=info.player)
        axis["modelRevision"] = THPS_MODEL_REVISION
        block = {"revision":1,"rhpsRevision":10, "timing":{k:axis[k] for k in ("halfLifeSeconds","share","modelRevision")},
                 "scores":{"Phase1Part1":{"rhps":0.0,"thps":0.0}}}
        actor.act = SimpleNamespace(rhps={},thps=axis,healingSegments={"p":block})
        actor.getRankFromStat("huajianyou")
        self.assertEqual(actor.result["healer"]["segments"],block)
        self.assertEqual(actor.result["healer"]["thps"]["hps"],0.0)
        self.assertEqual(actor.result["skill"]["healer"]["thps"],0)
        actor.act = SimpleNamespace(rhps={},thps={"status":"unavailable","player":{}})
        actor.result.pop("healer")
        actor.result["skill"].pop("healer")
        actor.getRankFromStat("huajianyou")
        self.assertNotIn("healer",actor.result)

    def test_segment_percentiles_keep_targets_timing_and_phase_generations_separate(self):
        row = replay_record("9.0.0", "161")
        row[5:7] = ["25人英雄洛阳之战", "田承嗣"]
        report = self.report(row)
        axis = report["healer"]["thps"]
        seg = {"revision": 1, "rhpsRevision": 11, "timing": axis,
               "scores": {"Sword1": {"rhps": 88.5, "thps": 250.25},
                          "Phase3Part1": {"rhps": 44.1, "thps": 125.4}}}
        report["healer"]["segments"] = seg
        keys, _ = daily._sample_data(row,report,row[16])
        fixed = {k:v for k,v in keys.items() if "-segment" in k}
        self.assertEqual(sorted(fixed.values()), [44.1,88.5,125.4,250.25])
        rates = daily._percentiles((key, [value, value + 100]) for key,value in fixed.items())
        rank = RankCalculator(report,rates,"161").getRankFromStat(row[2])["segments"]
        self.assertEqual(set(rank), {"Sword1","Phase3Part1"})
        self.assertEqual(rank["Sword1"]["thps"]["num"], 2)
        self.assertEqual(rank["Phase3Part1"]["rhps"]["percent"], 0)
        self.assertNotIn("Sword2",rank)
        seg["rhpsRevision"] = 12
        fresh = RankCalculator(report, rates, "161").getRankFromStat(row[2])["segments"]
        self.assertEqual(set(fresh["Phase3Part1"]), {"thps"})
        self.assertEqual(set(fresh["Sword1"]), {"thps"})
        seg["rhpsRevision"] = 11
        seg["timing"] = dict(axis,share=0.831)
        self.assertNotIn("thps",RankCalculator(report,rates,"161").getRankFromStat(row[2])["segments"]["Sword1"])
        seg["revision"] = 2
        keys, _ = daily._sample_data(row,report,row[16])
        self.assertFalse(any("-segment" in k for k in keys))

    def test_sword_copies_upgrade_reports_without_changing_rank_samples(self):
        row = replay_record("8.16.8", "161")
        row[5:7] = ["25人英雄洛阳之战", "田承嗣"]
        old = self.report(row)
        team = {"modelRevision": 2, "player": {"p": {"hps": 88}}}
        tracker = SimpleNamespace(rhps=dict(team, swordAnalysisRevision=1, displayPlayers={
            "s": {"name": "*" + row[1] + "（剑1）", "sourcePlayer": "p", "occ": "2h", "hps": 300.4}}))
        copy, = sword_healer_rows(tracker, SimpleNamespace(getName=lambda key: row[1]))
        self.assertEqual(copy, {"name": "*" + row[1] + "（剑1）", "occ": "2h", "rhps": 300, "sourceName": row[1]})
        tracker.thps = {"displayPlayers": {"s": {**tracker.rhps["displayPlayers"]["s"], "hps": 450.75}},
                        "player": {}}
        copy, = sword_healer_rows(tracker, SimpleNamespace(getName=lambda key: row[1]))
        self.assertEqual((copy["rhps"], copy["thps"]), (300, 450))
        self.assertEqual(sword_healer_rows(tracker, None, "different-player"), [])
        personal = personal_healing(tracker, "p")
        updated = dict(old, healer={**old["healer"], **personal, "table": [*old["healer"]["table"], copy]})
        self.assertEqual(daily._sample_data(row, old, None), daily._sample_data(row, updated, None))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report"
            for before, after in ((old, updated), ({"act": {"rhps": team}}, {"act": {"rhps": tracker.rhps}})):
                path.write_text(json.dumps(before), encoding="utf8")
                self.assertEqual(healing_revision_change(path, after, row[5], row[6]), "upgrade")
                self.assertIsNone(healing_revision_change(path, after, row[5], "突利和顺"))
                path.write_text(json.dumps(after), encoding="utf8")
                self.assertEqual(healing_revision_change(path, before, row[5], row[6]), "downgrade")
                current = json.loads(json.dumps(after))
                metric = current['act']['rhps'] if 'act' in current else current['healer']
                metric['swordAnalysisRevision'] = 2
                self.assertEqual(healing_revision_change(path, current, row[5], row[6]), "upgrade")
                path.write_text(json.dumps(current), encoding="utf8")
                self.assertEqual(healing_revision_change(path, after, row[5], row[6]), "downgrade")

    def test_daily_and_personal_use_only_current_standard_parameters(self):
        for map_name, map_id in (("洛阳之战", "828"), ("25人普通洛阳之战", "835")):
            row = replay_record("8.16.8", "161")
            row[5] = map_name
            data = self.report(row)
            key = f"{row[2]}-{map_id}-{row[6]}-{axis_group(map_name, row[6])}-thps-161"
            collect = lambda: daily._sample_data(row, data, None)[0]
            self.assertEqual(collect()[key], 123.8)
            if map_id == "828":
                self.assertEqual(set(collect()), {key})
            self.assertFalse(any("Custom" in field for field in collect()))
            thresholds = {key: {"num": 17, "value": json.dumps([0] * 90 + [123] * 10 + [9999])}}
            player_rank = RankCalculator(data, thresholds, "161").getRankFromStat(row[2])
            self.assertEqual(player_rank["healer"]["thps"], {"num": 17, "percent": 99})
            axis = data["healer"]["thps"]
            for setting, wrong in (("modelRevision", -1), ("share", .3), ("halfLifeSeconds", 99)):
                with self.subTest(map=map_id, setting=setting), patch.dict(axis, {setting: wrong}):
                    self.assertNotIn(key, collect())
                    self.assertNotIn("thps", RankCalculator(data, thresholds, "161").getRankFromStat(row[2])["healer"])
            del data["healer"]["thps"]
            self.assertNotIn(key, collect())

    def test_absorption_only_rhps_is_queryable_but_never_a_rank_sample(self):
        row = replay_record("8.16.8", "161")
        row[18:22] = [88, 91, 50, 50]
        data = self.report(row)
        normal, _ = daily._sample_data(row, data, None)
        rates = {key: {"num": 10, "value": json.dumps([value] * 101)} for key, value in normal.items()}
        team = {"modelRevision": 2, "healthCoverage": "absorbOnly", "player": {"p": {"hps": 88}}}
        partial = personal_healing(SimpleNamespace(rhps=team), "p")
        self.assertEqual(partial["rhps"]["healthCoverage"], "absorbOnly")
        generic = SimpleNamespace(result={"overall": dict(data["overall"]), "skill": {"healer": {"rhps": 88}}},
                                  act=SimpleNamespace(rhps=team), window=SimpleNamespace(stat_percent=rates),
                                  gameEdition="161")
        ReplayerBase.getRankFromStat(generic, row[2])
        self.assertEqual(generic.result["overall"]["rhpsHealthCoverage"], "absorbOnly")
        self.assertEqual(generic.rank["healer"]["rhps"], {"num": 0, "percent": -1})
        data["healer"].update(partial)
        sampled, allowed = daily._sample_data(row, data, None)
        self.assertEqual(set(sampled), {key for key in normal if "-rhps-" not in key})
        ranks = RankCalculator(data, rates, "161").getRankFromStat(row[2])["healer"]
        self.assertEqual(ranks["rhps"], {"num": 0, "percent": -1})
        self.assertEqual(ranks["thps"]["percent"], 100)
        change, = daily._rank_changes([(row, allowed)], rates, "161")
        changes = dict(zip(daily.RANK_ID, change[-len(daily.RANK_ID):]))
        self.assertEqual(changes["rhps"], -1)
        self.assertEqual(changes["hps"], 100)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old-replay"
            for complete, incomplete in [
                ({"overall": {"rhpsModelRevision": 1}}, data),
                ({"act": {"rhps": {"modelRevision": 1}}}, {"act": {"rhps": team}}),
            ]:
                path.write_text(json.dumps(complete), encoding="utf-8")
                self.assertEqual(healing_revision_change(path, incomplete, row[5], row[6]), "downgrade")

    def test_window_and_legacy_rhps_have_disjoint_calendar_and_stat_groups(self):
        row = replay_record("8.16.8", "161")
        row[18] = 88
        data = self.report(row)
        modern, allowed = daily._sample_data(row, data, None)
        del data["healer"]["rhpsModelRevision"]
        legacy, old_allowed = daily._sample_data(row, data, None)
        def rhps_keys(pool):
            return {k for k in pool if "-rhps-" in k}
        self.assertTrue(rhps_keys(modern) and rhps_keys(legacy))
        self.assertFalse(rhps_keys(modern) & rhps_keys(legacy))
        self.assertIn(window_group("stat", 2), allowed)
        self.assertNotIn(window_group("stat", 2), old_allowed)
        data["healer"]["rhpsModelRevision"] = 3
        later = daily._sample_data(row, data, None)[0]
        self.assertTrue(rhps_keys(later))
        self.assertFalse(rhps_keys(later) & (rhps_keys(modern) | rhps_keys(legacy)))

    def test_reupload_recognizes_new_and_reconfigured_scores(self):
        row = replay_record("8.16.8", "161")
        personal = self.report(row)
        old = {"healer": {"thps": {**personal["healer"]["thps"], "halfLifeSeconds": 999}}}
        team = {"act": {"thps": personal["healer"]["thps"], "rhps": {"modelRevision": 2}}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "replay"
            for previous, current in [(old, personal), ({"act": {}}, team)]:
                path.write_text(json.dumps(previous), encoding="utf-8")
                self.assertEqual(healing_revision_change(path, current, row[5], row[6]), "upgrade")
                path.write_text(json.dumps(current), encoding="utf-8")
                self.assertEqual(healing_revision_change(path, previous, row[5], row[6]), "downgrade")
                self.assertIsNone(healing_revision_change(path, current, row[5], row[6]))

    def test_panel_hps_has_its_own_distribution_and_retired_metrics_stay_out(self):
        row = replay_record("8.16.8", "161")
        data = self.report(row)
        data["skill"]["healer"].update(hps=85, ahps=40, chps=50)
        data["healer"]["table"][0].update(hps=85, ahps=40, chps=50)
        row[20] = 85
        old, _ = daily._sample_data(row, data, None)
        data["overall"]["panelHpsRevision"] = 2
        new, allowed = daily._sample_data(row, data, None)
        new_hps = {k for k in new if "-hps-" in k}
        self.assertTrue(new_hps)
        self.assertFalse(new_hps.intersection(old))
        self.assertIn("statPanel2", allowed)
        self.assertFalse(any("-ahps-" in k or "-chps-" in k for k in new))
        sample = {key: {"num": 10, "value": json.dumps(list(range(101)))} for key in new_hps}
        ranks = RankCalculator(data, sample, "161").getRankFromStat(row[2])["healer"]
        self.assertEqual(ranks["hps"], {"num": 10, "percent": 85})
        self.assertNotIn("ahps", ranks)
        self.assertNotIn("chps", ranks)

    def test_public_boards_show_standard_score_and_percentile(self):
        import server
        row = replay_record("8.16.8", "161")
        key = f"{row[2]}-835-{row[6]}-{axis_group(row[5], row[6])}-thps-161"
        db = Mock()
        db.cursor.return_value.fetchall.return_value = [row]
        query = {"map": row[5], "boss": row[6], "occ": row[2], "gameEdition": "161", "orderby": "thps"}
        with patch.object(server.app, "dbname", "", create=True), patch.object(server.app, "dbpwd", "", create=True), \
                patch.object(server.pymysql, "connect", return_value=db), \
                patch.object(server, "stored_web_metrics", return_value=(123, 2, 2, None, None, True, THPS_MODEL_REVISION)), \
                patch.object(server.app, "percent_data", {key: {"num": 4, "value": json.dumps([100, 120] + [125] * 99)}}):
            client = server.app.test_client()
            for order in ("0", "1"):
                result = client.get("/getRank", query_string={**query, "alltime": order}).get_json()["result"]
                self.assertEqual((result["table"][0]["thps"], result["table"][0]["thpsRank"]), (123, 1))
            distributions = client.get("/getXinfaRank", query_string=query).get_json()["result"]
            self.assertEqual(distributions[0]["name"], row[2])
            self.assertEqual(distributions[0]["num"], 4)

    def test_prior_standard_timing_keeps_its_own_distribution(self):
        row = replay_record("8.16.8", "161")
        data = self.report(row)
        axis = data['healer']['thps']
        axis['modelRevision'] = 7
        group = axis_group(row[5], row[6], 7)
        old = f'{row[2]}-835-{row[6]}-{group}-thps-161'
        current = old.replace(group, axis_group(row[5], row[6]))
        values, _ = daily._sample_data(row, data, None)
        self.assertIn(old, values)
        self.assertNotIn(current, values)
        rates = {old: {'num': 2, 'value': json.dumps([0] * 101)},
                 current: {'num': 3, 'value': json.dumps([1000000] * 101)}}
        rank = RankCalculator(data, rates, '161').getRankFromStat(row[2])
        self.assertEqual(rank['healer']['thps']['num'], 2)
