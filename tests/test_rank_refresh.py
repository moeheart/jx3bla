"""Delay evidence and atomic publication, without a running database or HTTP service."""
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, mock_open, patch

from replayer.ReplayerBase import RankCalculator
from serverFunc import UpdateReplayRank as refresh
from test_cangsheng_rank_collection import replay_record
from tools.Functions import SkillCounter
from tools import Preload


class DelayPercentileTests(unittest.TestCase):
    def test_unobserved_zero_and_measured_zero_are_distinct(self):
        counter = SkillCounter("1", 0, 10000, 0)
        self.assertEqual(counter.getDelayStats(), {"delay": 0, "delaySamples": 0})
        counter.recordSkill(4000)
        self.assertEqual(counter.getDelayStats(), {"delay": 0, "delaySamples": 0})
        counter.recordSkill(6000, lastTime=5500, delta=500)
        counter.recordSkill(6040, lastTime=5500, delta=500)  # another target
        self.assertEqual(counter.getDelayStats(), {"delay": 0, "delaySamples": 1})
        counter.recordSkill(7000, lastTime=6300, delta=499)
        self.assertEqual(counter.getDelayStats(), {"delay": 100, "delaySamples": 2})
        self.assertEqual(counter.getAverageDelay(), 100.5)

    def test_client_lookup_and_daily_samples_use_the_same_delay(self):
        skills = [
            {"delay": 0, "delaySamples": 0}, {"delay": 0, "num": 3},  # legacy zero is ambiguous
            {"delay": 0, "delaySamples": 2}, {"delay": 100}, {"delay": 200, "delaySamples": 1},
        ]
        records = []
        payloads = {}
        for i, skill in enumerate(skills):
            row = replay_record("8.16.8", "161")
            row[1], row[8] = str(i), i
            records.append(row)
            payloads[i] = {"overall": {"playerID": str(i), "map": row[5], "boss": row[6]}, "skill": {"cast": skill}}
        def read_sample(path, *args, **kwargs):
            return mock_open(read_data=json.dumps(payloads[int(path.rsplit("/", 1)[1])]))()
        with patch.object(refresh, "open", side_effect=read_sample, create=True):
            percentiles = refresh.getPercent(records)
        self.assertEqual(percentiles["lingsu-835-史朝义-cast-delay-161"]["num"], 3)
        self.assertFalse(any("delaySamples" in key for key in percentiles))
        for i, expected in enumerate([(0, -1), (0, -1), (3, 100), (3, 50), (3, 0)]):
            rc = RankCalculator(payloads[i], percentiles, "161")
            result = rc.getRankFromStat("lingsu")["cast"]
            self.assertNotIn("delaySamples", result)
            self.assertEqual((result["delay"]["num"], result["delay"]["percent"]), expected)


class SnapshotTests(unittest.TestCase):
    def test_active_stage_uses_battle_time_mapping_and_freezes_test_phase(self):
        with self.assertRaisesRegex(ValueError, "No active official"):
            refresh._daily_edition(1793228400 - 1)
        self.assertEqual(refresh._daily_edition(1793228400), "161")
        self.assertEqual(refresh._daily_edition(1797202799), "161")
        self.assertEqual(refresh._daily_edition(1797202800), "162")
        self.assertEqual(refresh._daily_edition(1797202801), "162")

    def test_file_is_read_under_its_committed_rows_lock_and_used_for_both_phases(self):
        row = replay_record("8.16.8", "161")
        row[22] = 500
        payload = {"overall": {"playerID": row[1]}, "skill": {"general": {"rdps": 500}}}
        reader = Mock()
        cursor = reader.cursor.return_value
        cursor.fetchall.side_effect = [[(row[7],), ("removed",)], [row]]
        locked = False

        def execute(statement, params):
            nonlocal locked
            locked = "LOCK IN SHARE MODE" in statement
            self.assertIn("mapdetail IN %s AND gameEdition=%s AND editionFull>=%s", statement)
            self.assertCountEqual(params[-3],
                                  ["828", "835", "836", "洛阳之战", "洛陽之戰", "10人普通洛阳之战", "10人普通洛陽之戰",
                                   "25人普通洛阳之战", "25人英雄洛阳之战", "25人普通洛陽之戰", "25人英雄洛陽之戰"])
            self.assertEqual(params[-2:], ("161", refresh.parseEdition("8.16.0")))
            if locked:
                self.assertEqual(params[:-3], (row[7], "removed"))

        def unlock():
            nonlocal locked
            locked = False

        def read(locked_row):
            self.assertTrue(locked)
            self.assertIs(locked_row, row)
            return json.dumps(payload)

        cursor.execute.side_effect = execute
        reader.rollback.side_effect = unlock
        with patch.object(refresh, "_read_replay", side_effect=read) as source:
            percentiles, candidates = refresh._collect_snapshot(reader, "161")
            self.assertFalse(locked)
            self.assertEqual(percentiles["lingsu-835-史朝义-general-rdps-161"],
                             percentiles["lingsu-835-史朝义-stat-rdps-161"])
            refresh.updatePercent(percentiles, Mock(rowcount=1), candidates, "161")
            source.assert_called_once_with(row)

    def test_read_failure_releases_share_locks_and_propagates(self):
        reader = Mock()
        row = replay_record("8.16.8", "161")
        reader.cursor.return_value.fetchall.side_effect = [[(row[7],)], [row]]
        with patch.object(refresh, "_read_replay", side_effect=OSError("read failed")):
            with self.assertRaisesRegex(OSError, "read failed"):
                refresh._collect_snapshot(reader, "161")
        self.assertEqual(reader.rollback.call_count, 2)

    def test_corrupt_eligible_body_blocks_publication(self):
        row = replay_record("8.16.8", "161")
        for text in (None, "unparseable!"):
            reader = Mock()
            reader.cursor.return_value.fetchall.side_effect = [[(row[7],)], [row]]
            with self.subTest(text=text), patch.object(refresh, "_read_replay", return_value=text):
                with self.assertRaisesRegex(ValueError, "Cannot read percentile source replay"):
                    refresh._collect_snapshot(reader, "161")
            self.assertEqual(reader.rollback.call_count, 2)

    def test_explicit_historical_map_aliases_share_canonical_distribution(self):
        for name, expected in (("25人普通洛陽之戰", "835"), ("836", "836")):
            row = replay_record("8.16.8", "161")
            row[5] = name
            reader = Mock()
            reader.cursor.return_value.fetchall.side_effect = [[(row[7],)], [row]]
            data = json.dumps({"overall": {"playerID": row[1], "attributeStatus": {"status": "supported"}},
                               "skill": {"general": {"rdps": row[22]}}})
            with self.subTest(name=name), patch.object(refresh, "_read_replay", return_value=data):
                samples, candidates = refresh._collect_snapshot(reader, "161")
                self.assertIn("lingsu-%s-史朝义-stat-rdps-161" % expected, samples)
                self.assertEqual(len(candidates), 1)

    def test_team_evidence_uses_only_locked_actor_rows(self):
        for stored in (True, False):
            row = replay_record("8.16.8", "161")
            row[16] = "a" * 32
            reader = Mock()
            cursor = reader.cursor.return_value
            cursor.fetchall.side_effect = [[(row[7],)], [row], [(row[16],)] if stored else []]
            actor_locked = False

            def execute(query, params):
                nonlocal actor_locked
                if "FROM ActorStat" in query:
                    self.assertIn("LOCK IN SHARE MODE", query)
                    self.assertEqual(params, ((row[16],),))
                    actor_locked = True

            def unlock():
                nonlocal actor_locked
                actor_locked = False

            def sample(record, parsed, battle_id):
                self.assertTrue(actor_locked)
                self.assertEqual(parsed, {"skill": {}})
                self.assertEqual(battle_id, row[16] if stored else None)
                return {}, frozenset()

            cursor.execute.side_effect = execute
            reader.rollback.side_effect = unlock
            with self.subTest(stored=stored), patch.object(refresh, "_read_replay", return_value='{"skill":{}}'), \
                    patch.object(refresh, "_sample_data", side_effect=sample) as sampler:
                refresh._collect_snapshot(reader, "161")
                sampler.assert_called_once()
                self.assertFalse(actor_locked)
                self.assertEqual(reader.rollback.call_count, 3)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.db = Mock()
        self.cursor = self.db.cursor.return_value
        self.cursor.rowcount = 0
        self.previous = "9999999999"
        self.keys = ("a-835-史朝义-stat-rdps-161", "b-836-史朝义-general-ndps-161")
        self.entries = {key: {"num": 2, "value": "[%d]" % i} for i, key in enumerate(self.keys)}
        self.stored_bytes = sum(len(key.encode()) + len(item["value"]) for key, item in self.entries.items())
        self.engines = [("ReplayProStat", "InnoDB"), ("ActorStat", "InnoDB"),
                        ("PreloadInfo", "InnoDB"), ("ReplayProStatRank", "InnoDB")]
        self.cursor.fetchall.side_effect = [
            self.engines, [],
        ]
        self.cursor.fetchone.side_effect = [(1,), ("text",), (2, self.stored_bytes), (self.previous,)]
        self.enterPatch(patch.object(refresh.time, "time", return_value=1795758323))
        self.open_url = self.enterPatch(patch.object(refresh.urllib.request, "urlopen",
                                                     return_value=io.BytesIO(b'{"result":"success"}')))
        self.calculate = self.enterPatch(patch.object(refresh, "_collect_snapshot", return_value=(self.entries, [])))
        self.enterPatch(patch.object(refresh.pymysql, "connect", side_effect=[self.db, Mock()]))
        self.enterPatch(patch.object(refresh, "open", mock_open(read_data="[jx3bla]\nusername=u\npassword=p"), create=True))

    def enterPatch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def test_complete_publication_commits_before_notification(self):
        self.open_url.side_effect = lambda *a, **kw: self._after_commit()
        refresh.RefreshStat()
        self.db.rollback.assert_not_called()
        self.cursor.execute.assert_called_with(
            "INSERT INTO PreloadInfo (datakey, datavalue) VALUES ('rateEdition', %s)", ("10000000000",))
        self.assertFalse(any(c.args[0].startswith("ALTER TABLE") for c in self.cursor.execute.call_args_list))
        self.open_url.assert_called_once()

    def test_manual_rebuild_targets_only_initial_stage_after_first_nerf(self):
        with patch.object(refresh.time, "time", return_value=1797202801):
            report = refresh.RefreshStat(rebuild_initial=True)
        self.assertEqual(report["edition"], "161")
        self.assertEqual(self.calculate.call_args.args[1], "161")
        self.assertEqual(refresh._daily_edition(1797202801), "162")

    def _after_commit(self):
        self.db.commit.assert_called_once_with()
        self.db.close.assert_called_once_with()
        return io.BytesIO(b'{"result":"success"}')

    def test_legacy_column_is_widened_before_publishing_long_percentiles(self):
        values = json.dumps([1234567.12345 + i for i in range(101)])
        self.assertGreater(len(values), 1280)
        key = self.keys[0]
        self.calculate.return_value = {key: {"num": 2, "value": values}}, []
        self.cursor.fetchone.side_effect = [(1,), ("varchar(1280)",), (1, len(key.encode()) + len(values)), (self.previous,)]
        refresh.RefreshStat()
        statements = [c.args[0] for c in self.cursor.execute.call_args_list]
        migration = statements.index("ALTER TABLE ReplayProStatRank MODIFY COLUMN records TEXT")
        self.assertLess(migration, statements.index("SELECT name, number, records FROM ReplayProStatRank WHERE name REGEXP %s"))
        self.cursor.executemany.assert_called_once_with(
            "INSERT INTO ReplayProStatRank (name, number, records) VALUES (%s, %s, %s)", [(key, 2, values)])
        self.db.commit.assert_called_once_with()

    def test_failed_legacy_migration_preserves_published_rows_and_version(self):
        self.cursor.fetchone.side_effect = [(1,), ("varchar(1280)",)]

        def fail_migration(statement):
            if statement.startswith("ALTER TABLE"):
                raise RuntimeError("migration failed")

        self.cursor.execute.side_effect = fail_migration
        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            refresh.RefreshStat()
        self.calculate.assert_not_called()
        self.assertFalse(any(c.args[0].startswith(("DELETE ", "INSERT ", "UPDATE "))
                             for c in self.cursor.execute.call_args_list))
        self.db.rollback.assert_called_once_with()
        self.open_url.assert_not_called()

    def test_failed_insert_never_advances_version_or_refreshes(self):
        self.cursor.executemany.side_effect = ValueError("second insert failed")
        with self.assertRaisesRegex(ValueError, "second insert failed"):
            refresh.RefreshStat()
        self.db.rollback.assert_called_once_with()
        self.db.commit.assert_not_called()
        self.open_url.assert_not_called()
        self.assertFalse(any("DELETE FROM PreloadInfo" in c.args[0] for c in self.cursor.execute.call_args_list))

    def test_empty_active_scope_is_a_noop_when_nothing_was_published(self):
        self.calculate.return_value = {}, []
        refresh.RefreshStat()
        self.assertFalse(any("DELETE FROM ReplayProStatRank" in c.args[0] for c in self.cursor.execute.call_args_list))
        self.open_url.assert_not_called()

    def test_empty_active_scope_preserves_previous_publication(self):
        self.calculate.return_value = {}, []
        self.cursor.rowcount = 1
        self.cursor.fetchall.side_effect = [self.engines, [(self.keys[0], 1, "[12]")]]
        self.cursor.fetchone.side_effect = [(1,), ("text",), (0, 0), (self.previous,)]
        with self.assertRaisesRegex(RuntimeError, "No eligible samples"):
            refresh.RefreshStat()
        sql, args = next(c.args for c in self.cursor.execute.call_args_list
                         if c.args[0].startswith("SELECT name, number, records"))
        self.assertIn("WHERE name REGEXP %s", sql)
        for key in self.keys:
            self.assertIsNotNone(re.fullmatch(args[0], key))
        for key in ("a-835-史朝义-stat-rdps-160", "a-836-史朝义-stat-rdps-162",
                    "a-828-史朝义-stat-rdps-161", "a-794-阿史那承庆-835-rdps-161", "a-835-161"):
            self.assertIsNone(re.fullmatch(args[0], key))
        self.cursor.executemany.assert_not_called()
        self.assertFalse(any(c.args[0].startswith("DELETE") for c in self.cursor.execute.call_args_list))
        self.open_url.assert_not_called()

    def test_production_dry_run_never_migrates_writes_notifies_or_commits(self):
        self.cursor.fetchone.side_effect = [(1,), ("varchar(1280)",), (self.previous,)]
        self.cursor.fetchall.side_effect = [self.engines, [(self.keys[0], 2, "[0]")]]
        result = refresh.RefreshStat(dry_run=True)
        self.assertEqual(result, {"dryRun": True, "edition": "161", "readRows": 0, "groups": 2, "changedGroups": 1,
                                  "changedPersonalRows": 0, "rateEdition": self.previous})
        self.assertTrue(all(c.args[0].startswith("SELECT") for c in self.cursor.execute.call_args_list))
        self.cursor.executemany.assert_not_called()
        self.db.commit.assert_not_called()
        self.open_url.assert_not_called()

    def test_existing_publication_only_replaces_changed_keys(self):
        self.cursor.fetchall.side_effect = [self.engines, [(self.keys[0], 2, "[0]"), (self.keys[1], 2, "[old]")]]
        self.cursor.rowcount = 1
        refresh.RefreshStat()
        changes, inserted = self.cursor.executemany.call_args_list
        self.assertEqual(changes.args[1], [(self.keys[1].encode(),)])
        self.assertEqual(inserted.args[1], [(self.keys[1], 2, "[1]")])

    def test_identical_distribution_does_not_write_or_advance_version(self):
        self.cursor.fetchall.side_effect = [self.engines, [(key, val["num"], val["value"])
                                                          for key, val in reversed(self.entries.items())]]
        refresh.RefreshStat()
        self.assertFalse(any(c.args[0].startswith(("DELETE ", "INSERT ", "UPDATE "))
                             for c in self.cursor.execute.call_args_list))
        self.cursor.executemany.assert_not_called()
        self.open_url.assert_not_called()

    def test_mixed_edition_result_cannot_reach_publication(self):
        self.calculate.return_value = {**self.entries, "a-835-史朝义-stat-rdps-160": {"num": 1, "value": "[3]"}}, []
        with self.assertRaisesRegex(ValueError, "outside"):
            refresh.RefreshStat()
        self.db.rollback.assert_called_once()
        self.cursor.executemany.assert_not_called()
        self.open_url.assert_not_called()

    def test_concurrent_reupload_rolls_back_other_staged_ranks_and_distribution(self):
        rows = [replay_record("8.16.8", "161", key) for key in ("retained", "changed")]
        self.calculate.return_value = self.entries, [(row, frozenset()) for row in rows]
        self.cursor.rowcount = 1  # One of the two inputs changed or disappeared.
        with self.assertRaisesRegex(RuntimeError, "Replay changed"):
            refresh.RefreshStat()
        staged = self.cursor.executemany.call_args.args[1]
        self.assertEqual([row[0] for row in staged], ["retained", "changed"])
        self.db.rollback.assert_called_once()
        self.db.commit.assert_not_called()
        self.assertFalse(any(c.args[0].startswith("DELETE ") for c in self.cursor.execute.call_args_list))
        self.open_url.assert_not_called()

    def test_truncated_values_roll_back_and_skip_cache_refresh(self):
        self.cursor.fetchone.side_effect = [(1,), ("text",), (2, self.stored_bytes - 1)]
        with self.assertRaisesRegex(ValueError, "truncated"):
            refresh.RefreshStat()
        self.db.rollback.assert_called_once_with()
        self.db.commit.assert_not_called()
        self.open_url.assert_not_called()

    def test_concurrent_refresh_does_not_publish(self):
        self.cursor.fetchone.side_effect = [(0,)]
        with self.assertRaisesRegex(RuntimeError, "already running"):
            refresh.RefreshStat()
        self.cursor.execute.assert_called_once()
        self.open_url.assert_not_called()

    def test_rejects_nontransactional_storage_before_touching_rank_data(self):
        self.cursor.fetchall.side_effect = [[("ReplayProStat", "InnoDB"), ("PreloadInfo", "MyISAM"),
                                            ("ReplayProStatRank", "InnoDB")]]
        with self.assertRaisesRegex(RuntimeError, "InnoDB"):
            refresh.RefreshStat()
        self.calculate.assert_not_called()
        self.open_url.assert_not_called()


class DownloadVersionTests(unittest.TestCase):
    def test_cache_uses_downloaded_generation_and_reads_legacy_responses(self):
        for response, expected in (({"data": {"new": 1}, "rateEdition": "101"}, "101"),
                                   ({"data": {"new": 1}}, "100")):
            with self.subTest(response=response), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "rate.dat"
                path.write_text(json.dumps({"edition": "99", "data": {"old": 1}}), encoding="utf-8")
                with patch.object(Preload, "get_writable_path", return_value=path), \
                        patch.object(Preload, "get_resource_path", return_value=path), \
                        patch.object(Preload, "get_api_url", return_value="http://example.invalid"), \
                        patch.object(Preload.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
                    self.assertEqual(Preload.checkRateEdition("100"), {"new": 1})
                self.assertEqual(json.loads(path.read_text())["edition"], expected)


if __name__ == "__main__":
    unittest.main()
