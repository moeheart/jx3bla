import math
import unittest
from types import SimpleNamespace as NS

from replayer.CombatTracker import CombatTracker
from replayer.HealingIntervals import effective_healing_duration
from replayer.JclTimingHps import JclTimingHps
from replayer.TimingHps import TimingHps
from replayer.boss.luoyangzhizhan.SwordHealing import SwordWindow


def packet(time, target, caster, **values):
    return NS(dataType='Skill', time=time, frame=time, target=target, caster=caster,
              fullResult=values, damage=values.get('0', 0), heal=values.get('6', 0),
              id='10', full_id='1,10,1', effect=0)


class SwordScoringTest(unittest.TestCase):
    def start_with_extra_hp(self, extra):
        info = NS(player={'healer', 'p'}, getName=str, getOcc=lambda _: '2h')
        timing = JclTimingHps(TimingHps(10,.2), info.player, [])
        timing.health_snapshots = {'p': [(0, 0, 100)]}
        timing.player_state(NS(id='p', hp=100, hpMax=100))
        grant = dict(time=2, frame=2, id='6214', full_id='2,6214,1', level=1, stack=1, delete=False,
                     target='p', caster='healer', instanceID=1, end=50)
        timing.buff(NS(**grant))
        timing.skill(packet(3, 'p', 'healer', **{'6':extra, '14':extra}), False)
        return info, timing, grant

    def test_sword_heal_cannot_retroactively_fund_preexisting_extra_hp_damage(self):
        info, timing, _ = self.start_with_extra_hp(50)
        scoped = timing.start_raid_window('p')
        scoped.skill(packet(4, 'p', 'boss', **{'0':40, '13':40}), False)
        scoped.skill(packet(5, 'p', 'healer', **{'6':40, '14':40}), False)
        self.assertEqual(list(scoped.raid.life_windows[0].funded_damage()), [])
        self.assertFalse(scoped.raid.score()[0])
        self.assertEqual(scoped.scorer.export(1000, info, {})['player']['healer']['sum'], 0)
        self.assertEqual(timing.temporary.hp['p'], 150)

    def test_score_only_local_part_of_a_cut_but_record_the_entire_observed_loss(self):
        info, timing, grant = self.start_with_extra_hp(30)
        for damage, spent, raw_cut, eligible_cut in ((10,10,40,10), (30,20,20,0)):
            scoped = timing.start_raid_window('p')
            scoped.skill(packet(4, 'p', 'healer', **{'6':20, '14':20}), False)
            scoped.skill(packet(5, 'p', 'boss', **{'0':damage, '13':damage}), False)
            scoped.buff(NS(**dict(grant, time=6, frame=6, stack=0, delete=True)))
            w, = scoped.raid.life_windows
            self.assertEqual((w.clipped,w.local_clipped), (raw_cut,eligible_cut))
            self.assertEqual(sum(v for _, v in w.funded_damage()), spent)
            credits = []
            _, audit = scoped.raid.score(on_credit=credits.append)
            rate = spent/20
            self.assertEqual((audit['maxHpBudget'],audit['maxHpLoss']), (spent,-eligible_cut*rate))
            if eligible_cut:
                cut, = [ev for ev in credits if ev['channel'] == 'maxHpLoss']
                self.assertEqual((cut['amount'],cut['points']), (-raw_cut,-eligible_cut*rate))
            axis = scoped.scorer.export(1000, info, {})['player']['healer']
            self.assertEqual(axis['rawChannels']['maxHpLoss'], -raw_cut)
            capacity = .2*56
            utility = -capacity*math.expm1(-math.log(2)*spent/capacity)/math.log(2)
            self.assertAlmostEqual(axis['sum'], utility*(20-eligible_cut)/20)

    def test_new_windows_one_target_all_sources_compete_only_healers_copied(self):
        roles = {'bearer': '3t', 'other': '4p', 'healer': '5h', 'idle': '22hw'}
        timing = JclTimingHps(None, roles, [])
        timing.health_snapshots = {pid: [(0, 0, 100)] for pid in roles}
        timing.skill(packet(1, 'bearer', 'boss', **{'0': 80, '13': 80}), False)
        timing.skill(packet(2, 'bearer', 'healer', **{'6': 100}), False)
        tracker = CombatTracker.__new__(CombatTracker)
        tracker.info = NS(player=roles, getName=str, getOcc=roles.get, getSkillName=str)
        tracker.occDetailList = roles
        tracker.swordHealingRows = {}
        tracker.timing, tracker.penetrationID = timing, {}
        events = [packet(3, target, 'boss', **{'0': 40, '13': 40}) for target in ('bearer', 'other')]
        events += [packet(4, 'bearer', caster, **{'6': 100}) for caster in ('healer', 'other')]
        events += [packet(4, 'other', 'healer', **{'6': 200})]
        events += [packet(5, target, 'boss', **{'0': 80, '13': 80}) for target in ('bearer', 'other')]
        tracker.recordSwordHealing(SwordWindow('bearer', 3, 6, 1, 0, len(events)), events)
        healer, idle = tracker.swordHealingRows['rhps'].values()
        self.assertEqual((healer['name'], healer['sum'], healer['hps']), ('*healer（剑1）', 10, 10000/3))
        self.assertEqual(list(healer['namedTarget']), ['bearer'])
        self.assertEqual((idle['sourcePlayer'], idle['sum']), ('idle', 0))
        self.assertEqual(len(timing.raid.segments[0][2]), 1)
        self.assertFalse(timing.raid.score()[0])

    def test_axis_sword_uses_only_local_wounds_and_scores_standard_and_custom_parameters(self):
        roles = {'bearer': '3t', 'healer': '2h', 'provider': '5h', 'other': '4p', 'idle': '22h'}
        timing = JclTimingHps(TimingHps(10, .2), roles, [])
        timing.health_snapshots = {pid: [(0, 0, 1000)] for pid in roles}
        timing.skill(packet(1, 'bearer', 'boss', **{'0': 800, '13': 800}), False)
        timing.buff(NS(time=2, frame=2, id='5795', full_id='2,5795,1', level=1,
                       caster='provider', target='bearer', stack=1, end=100, delete=False))
        tracker = CombatTracker.__new__(CombatTracker)
        tracker.info = NS(player=roles, getName=str, getOcc=roles.get, getSkillName=str)
        tracker.occDetailList = roles
        tracker.timing, tracker.penetrationID, tracker.swordHealingRows = timing, {}, {}
        tracker.standard_thps = dict(halfLifeSeconds=10, share=.2)
        tracker.custom_thps = dict(halfLifeSeconds=10, share=1)
        events = [packet(3, 'bearer', 'boss', **{'0': 40, '13': 40}),
                  packet(3, 'bearer', 'healer', **{'6': 100}),
                  packet(3, 'other', 'boss', **{'0': 950, '13': 950}),
                  packet(3, 'other', 'healer', **{'6': 500})]
        tracker.recordSwordHealing(SwordWindow('bearer', 3, 1003, 2, 0, len(events)), events)
        for metric, capacity in (('thps', 8), ('thpsCustom', 40)):
            rows = tracker.swordHealingRows[metric]
            expected = -capacity * math.expm1(-math.log(2) * 100 / capacity) / math.log(2)
            self.assertEqual(set(rows), {'*sword2:' + pid for pid in ('healer', 'provider', 'idle')})
            self.assertAlmostEqual(rows['*sword2:healer']['hps'], .8 * expected)
            owner = rows['*sword2:provider']
            self.assertAlmostEqual(owner['channels']['healBoost'], .2 * expected)
            self.assertEqual(set(owner['namedTarget']), {'bearer'})
            self.assertEqual(rows['*sword2:idle']['hps'], 0)
        self.assertFalse(timing.scorer.export(1000, tracker.info, roles)['player'])

    def test_effective_duration_clips_overlapping_exclusions_to_the_buff(self):
        self.assertEqual(effective_healing_duration([[10,1], [50,0], [90,1], [120,0]], 30, 100), 40)

    def test_existing_temporary_hp_survives_without_old_heals_or_damage(self):
        timing = JclTimingHps(None, {'healer', 'p'}, [])
        timing.health_snapshots = {'p': [(0, 0, 100)]}
        timing.player_state(NS(id='p', hp=100, hpMax=100))
        grant = dict(time=2, frame=2, target='p', caster='healer', id='6214', full_id='2,6214,1',
                     instanceID=1, level=1, stack=1, delete=False, end=95)
        timing.buff(NS(**grant))
        timing.skill(packet(3, 'p', 'healer', **{'6': 30, '14': 30}), False)
        scoped = timing.start_raid_window('p')
        scoped.skill(packet(4, 'p', 'healer', **{'6': 10, '14': 10}), False)
        scoped.buff(NS(**dict(grant, time=5, frame=5, stack=0, delete=True)))
        _, audit = scoped.raid.score(only_target='p')
        self.assertEqual((audit['maxHpBudget'], audit['maxHpLoss']), (0, 0))
        self.assertEqual(scoped.audit['maxHpEstimatedClipped'], 40)
        self.assertEqual(timing.temporary.hp['p'], 130)
        self.assertEqual(timing.raid.life_windows[0].filled, 30)
