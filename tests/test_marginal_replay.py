import contextlib
import hashlib
import io
import itertools
import unittest
from collections import Counter
from math import fsum
from pathlib import Path
from statistics import fmean
from unittest.mock import patch

from replayer.MarginalStats import DPS_ROLES, interval_losses


class MarginalIntervalTests(unittest.TestCase):
    def test_split_includes_each_hit_once_and_preserves_negative_losses(self):
        data = {"durationMs": 20, "timeline": [
            [0, [["A", 10]]], [10, [["A", -4], ["B", 6]]], [20, [["B", 12]]],
        ]}
        self.assertEqual(interval_losses(data, 0, 10), {"A": 10})
        self.assertEqual(interval_losses(data, 10, 20), {"A": -4, "B": 18})
        self.assertEqual(interval_losses(data, 0, 20), {"A": 6, "B": 18})
        self.assertEqual(interval_losses(data, 10, 10), {})


SAMPLE = Path(__file__).resolve().parents[1] / "2026-11-02-20-05-46-25人普通洛阳之战(835)-田承嗣(139329).jcl"
SOLDIERS = SAMPLE.with_name("2026-11-02-20-09-31-25人普通洛阳之战(835)-拜火燎原团士兵(140666).jcl")


def replay_sample(path):
    from data.ReplaySession import ReplaySession
    from tools.ValidateLuoyang import make_config

    with patch("socket.socket.connect", side_effect=AssertionError("Offline replay")), \
            contextlib.redirect_stdout(io.StringIO()):
        return ReplaySession().analyse(path, make_config()).combatTracker


def copyable(skill):
    skill = skill.strip('"')
    return not skill.startswith('7,') and skill not in ('1,29532,1', '1,21827,1')


@unittest.skipUnless(SAMPLE.is_file(), "Requires the local Tian Chengsi JCL used by the design probe")
class MarginalReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tracker = replay_sample(SAMPLE)
        cls.ids = sorted(cls.tracker.info.player)
        # All 17 identified DPS in this fixture dealt copyable personal damage.
        cls.dps = [cls.ids[i - 1] for i in (1, 3, 4, 7, 8, 9, 10, 11, 13, 14, 16, 17, 19, 20, 21, 24, 25)]
        seconds = cls.tracker.timeDps / 1000

        # Independent of the exported templateDamage / templateLoss aggregates.
        # Inspect the recorded skill totals and the effect-recipient-skill ledger.
        direct = cls.tracker.ndps['player']
        cls.candidate_damage = {q: fsum(e['sum'] for skill, e in direct[q]['skill'].items() if copyable(skill)) / seconds
                                for q in cls.dps}
        cls.received = {q: Counter() for q in cls.dps}
        for provider, details in cls.tracker.marginalStats.support.items():
            for (_, recipient, skill), damage in details.items():
                if recipient in cls.received and copyable(skill):
                    cls.received[recipient][provider] += damage / seconds

    def test_production_replay_matches_probe_and_conserves_attribution(self):
        self.assertEqual(hashlib.sha256(SAMPLE.read_bytes()).hexdigest(),
                         "ec184c380f2d487e7f10c82eb8476e6584daeff853c379cc8536b932d61e22ec")
        tracker = self.tracker
        data = tracker.marginal
        players = data["players"]
        self.assertEqual((data["status"], len(players), data["templateCount"]), ("supported", 25, 17))
        self.assertEqual((data['benchmarkModel'], data['dpsRoleCount'], data['activeDpsCount']),
                         ('active_dps_role_mean', 17, 17))
        self.assertEqual(data['templatePlayers'], self.dps)
        self.assertEqual(data["seconds"], 198.277)
        self.assertAlmostEqual(data["benchmarkDps"], 72133.76, delta=.01)
        self.assertAlmostEqual(data["benchmarkDps"], fmean(self.candidate_damage.values()), places=7)
        # Independent per-hit probe includes the 100-stack tank/healer opening grants
        # and P22's 17 recorded Lidi procs (24883/1).
        self.assertAlmostEqual(data["multiplier"], 1.3593042196, places=8)
        self.assertAlmostEqual(sum(row["sum"] for row in tracker.rdps["player"].values()), 255052904, delta=1e-5)
        # Full-coefficient counterfactual replay, independently obtained with
        # docs/9.0/整人移除回放实验.py, on unscaled traces and fixed raid actions.
        for i, inner, outer, net in ((5, 42774.77, 44939.07, 27194.70), (22, 57988.71, 60745.74, 11388.02),
                                     (10, 86171.08, 86171.08, -14037.32),
                                     (15, 86097.76, 89928.31, -17794.55), (23, 73787.39, 77963.08, -5829.32)):
            with self.subTest(member=i):
                row = players[self.ids[i - 1]]
                self.assertAlmostEqual(row["innerDps"], inner, delta=.01)
                self.assertAlmostEqual(row["outerDps"], outer, delta=.01)
                self.assertAlmostEqual(row["swapDps"], net, delta=.01)
        full = interval_losses(data, 0, data["durationMs"])
        for pid, row in players.items():
            self.assertAlmostEqual(full[pid] / data["seconds"], row["innerDps"], places=6)
            self.assertAlmostEqual(sum(x["dps"] for x in row["effects"] + row["directSkills"]),
                                   row["innerDps"], places=6)
            # Replace the same seat with each of 17 donors independently, then
            # average the resulting changes. A donor's own raid buff is never added.
            expected = fmean(self.candidate_damage[q] - self.received[q][pid] - row['innerDps'] for q in self.dps)
            self.assertAlmostEqual(row['swapDps'], expected, places=6)
            if pid in self.dps:
                self.assertAlmostEqual(row['templateDps'], self.candidate_damage[pid], places=6)
                for p in self.ids:
                    self.assertAlmostEqual(row['templateLossDps'].get(p, 0), self.received[pid][p], places=6)

    def test_hold_out_each_dps_as_an_unscaled_candidate(self):
        # The held-out player stays in the observed 25. The unknown candidate
        # copies that player's personal trace and grants no new raid buffs.
        data = self.tracker.marginal
        inner = {p: data['players'][p]['innerDps'] for p in self.ids}
        old_strength = data['teamDps'] / len(self.ids)
        pure = [q for q in self.dps if not self.tracker.marginalStats.support[q]]
        self.assertEqual(len(pure), 12)
        for scaled, expected_reversals, expected_mae in ((True, 46, 20374.88), (False, 30, 5091.96)):
            errors = []
            reversals = 0
            correct_first = 0
            for q in self.dps:
                training = [other for other in (pure if scaled else self.dps) if other != q]
                strength = old_strength if scaled else fmean(self.candidate_damage[other] for other in training)
                predicted = {}
                observed_axis = {}
                for p in self.ids:
                    costs = [self.received[other][p] * (strength / self.candidate_damage[other] if scaled else 1)
                             for other in training]
                    predicted[p] = strength - fmean(costs) - inner[p]
                    observed_axis[p] = self.candidate_damage[q] - self.received[q][p] - inner[p]
                    errors.append(abs(predicted[p] - observed_axis[p]))
                # The source fixture has no tied pair in either ordering.
                reversals += sum((predicted[a] - predicted[b]) * (observed_axis[a] - observed_axis[b]) < 0
                                 for a, b in itertools.combinations(self.ids, 2))
                correct_first += max(self.ids, key=predicted.get) == max(self.ids, key=observed_axis.get)
            self.assertEqual((len(errors), reversals, correct_first), (425, expected_reversals, 17))
            self.assertAlmostEqual(fmean(errors), expected_mae, delta=.01)


@unittest.skipUnless(SOLDIERS.is_file(), "Requires the local Baihuo soldiers JCL")
class MarginalInactiveReplayTests(unittest.TestCase):
    def test_zero_output_players_keep_their_seats_without_diluting_the_candidate(self):
        self.assertEqual(hashlib.sha256(SOLDIERS.read_bytes()).hexdigest(),
                         '7c270f436f6db1d74b637f8589b031d46692685d75d9cd59f4a4f6a604d19d0d')
        tracker = replay_sample(SOLDIERS)
        data = tracker.marginal
        players = data['players']
        self.assertEqual((data['status'], data['seconds'], len(players)), ('supported', 53.569, 25))
        self.assertEqual((data['dpsRoleCount'], data['activeDpsCount'], data['templateCount']), (17, 13, 13))
        amounts = {}
        for pid, occ in tracker.occDetailList.items():
            if occ in DPS_ROLES:
                skills = tracker.ndps['player'].get(pid, {}).get('skill', {})
                amounts[pid] = fsum(e['sum'] for skill, e in skills.items() if copyable(skill)) / data['seconds']
        active = [p for p, amount in amounts.items() if amount > 0]
        self.assertCountEqual(data['templatePlayers'], active)
        self.assertAlmostEqual(data['benchmarkDps'], fmean(amounts[p] for p in active), places=7)
        self.assertAlmostEqual(data['benchmarkDps'], 7290.46, delta=.01)
        self.assertAlmostEqual(fmean(amounts.values()), 5575.05, delta=.01)
        ids = sorted(players)
        idle = set(amounts) - set(active)
        self.assertEqual(idle, {ids[i - 1] for i in (4, 11, 14, 20)})
        for p in idle:
            self.assertNotIn('templateDps', players[p])
            self.assertEqual((players[p]['innerDps'], players[p]['outerDps']), (0, 0))
            self.assertEqual(players[p]['swapDps'], data['benchmarkDps'])
