"""Cangsheng percentile inputs exclude clients predating the calibrated model."""
import json
import unittest
from unittest.mock import Mock, mock_open, patch

from serverFunc.UpdateReplayRank import _collect_snapshot, getSingleStat, isReplayRankEligible, updatePercent
from tools.Functions import parseEdition


def replay_record(edition, game_edition="160", record_hash="sample"):
    row = [None] * 32
    row[0:3] = ["test-server", "test-player", "lingsu"]
    row[5:9] = ["25人普通洛阳之战", "史朝义", record_hash, 1]
    row[10] = edition
    row[11] = parseEdition(edition)
    row[22] = 50
    row[30] = 1
    row[31] = game_edition
    return row


class CangshengRankCollectionTests(unittest.TestCase):
    def captured_candidates(self, records, edition):
        reader = Mock()
        reader.cursor.return_value.fetchall.side_effect = [[(row[7],) for row in records], records]
        data = json.dumps({"overall": {"playerID": "test-player"},
                           "skill": {"general": {"rdps": 50}}})
        with patch("serverFunc.UpdateReplayRank.open", mock_open(read_data=data)):
            _, candidates = _collect_snapshot(reader, edition)
        return candidates

    def test_new_season_requires_8160_for_all_three_stages(self):
        for stage in ("160", "161", "162", 160, 161, 162):
            for client, eligible in (("8.15.5", False), ("8.16.0", True), ("8.16.1", True)):
                with self.subTest(stage=stage, client=client):
                    self.assertEqual(isReplayRankEligible(replay_record(client, stage)), eligible)

    def test_beta_clients_never_enter_percentile_samples(self):
        for stage in ("152", "160", "161", "162"):
            for client in ("8.16.0-beta.2", "8.17.0-beta.1"):
                with self.subTest(stage=stage, client=client):
                    self.assertFalse(isReplayRankEligible(replay_record(client, stage)))

    def test_old_season_keeps_8130_threshold(self):
        for stage in ("0", "130", "143", "152"):
            for client, eligible in (("8.12.9", False), ("8.13.0", True), ("8.15.5", True)):
                with self.subTest(stage=stage, client=client):
                    self.assertEqual(isReplayRankEligible(replay_record(client, stage)), eligible)

    def test_invalid_client_version_is_not_an_eligible_sample(self):
        record = replay_record("8.16.0")
        for client in (None, "", "8.16", "invalid", "8.16.preview"):
            with self.subTest(client=client):
                record[10] = client
                self.assertFalse(isReplayRankEligible(record))

    def test_single_stat_rejects_old_new_season_client_before_open(self):
        with patch("builtins.open", side_effect=AssertionError("Rejected rows must not load replay files")) as reader:
            for stage in ("160", "161", "162"):
                self.assertEqual(getSingleStat(replay_record("8.15.5", stage)), {})
            reader.assert_not_called()

    def test_single_stat_collects_calibrated_new_season_client(self):
        payload = json.dumps({"overall": {"playerID": "test-player"}, "skill": {"general": {"rdps": 50}}})
        for stage in ("160", "161", "162"):
            with self.subTest(stage=stage), patch("builtins.open", mock_open(read_data=payload)):
                result = getSingleStat(replay_record("8.16.0", stage))
                self.assertEqual(result["lingsu-835-史朝义-general-rdps-" + stage], 50)
                self.assertEqual(result["lingsu-835-史朝义-stat-rdps-" + stage], 50)

    def test_estimated_equipment_receives_a_percentile_without_entering_rdps_samples(self):
        record = replay_record("8.16.8", "161")
        record[3], record[26] = 80, 49
        data = {"overall": {"playerID": record[1], "attributeStatus": {
            "status": "estimated", "estimatedPlayerCount": 1, "staticAttributes": "estimated"}},
            "skill": {"general": {"rdps": 50, "mrdps": 49, "score": 80},
                      "unrelated": {"rdps": 999}}}
        reader = Mock()
        reader.cursor.return_value.fetchall.side_effect = [[(record[7],)], [record]]
        with patch("builtins.open", mock_open(read_data=json.dumps(data))):
            samples = getSingleStat(record)
            _, candidates = _collect_snapshot(reader, '161')
        self.assertFalse(any(k.endswith(("-rdps-161", "-score-161", "-mrdps-161")) for k in samples))
        table = {"lingsu-835-史朝义-stat-rdps-161": {"value": json.dumps(list(range(101)))}}
        cursor = Mock(rowcount=1)
        updatePercent(table, cursor, candidates, "161")
        self.assertEqual(cursor.executemany.call_args.args[1][0][-4], 50)

    def test_daily_percent_updates_only_the_active_official_stage_and_calibrated_clients(self):
        for stage in ("161", "162"):
            with self.subTest(stage=stage):
                cursor = Mock(rowcount=1)
                records = [replay_record("8.15.5", stage, "old"),
                           replay_record("8.16.0", stage, "calibrated"),
                           replay_record("8.16.0", "160", "testing"),
                           replay_record("8.16.0", "162" if stage == "161" else "161", "other_stage"),
                           replay_record("8.17.0-beta.1", stage, "beta")]
                table = {"lingsu-835-史朝义-stat-rdps-" + stage: {"value": json.dumps(list(range(101)))}}
                updatePercent(table, cursor, self.captured_candidates(records, stage), stage)
                staged = cursor.executemany.call_args.args[1]
                self.assertEqual([(row[0], row[-4]) for row in staged], [("calibrated", 50)])
                self.assertIn("STRAIGHT_JOIN ReplayProStat r FORCE INDEX(PRIMARY) ON r.hash = p.hash",
                              cursor.execute.call_args.args[0])

    def test_daily_updates_freeze_other_raids_and_legacy_stages(self):
        cursor = Mock()
        record = replay_record("8.13.0", "152", "legacy")
        record[5:7] = ["25人普通阆风悬城", "阿史那承庆"]
        table = {"lingsu-794-阿史那承庆-stat-rdps-152": {"value": json.dumps(list(range(101)))}}
        updatePercent(table, cursor, self.captured_candidates([record], "161"), "161")
        self.assertFalse(cursor.mock_calls)


if __name__ == "__main__":
    unittest.main()
