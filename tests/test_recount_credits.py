import unittest
from types import SimpleNamespace

from replayer.CombatTracker import HealCastRecorder, RHpsRecorder
from replayer.RaidHealing import BoostedHeal
from replayer.RecountCredits import RecountCredits, iter_recount_credits
from replayer.TimingHps import TimingHps


class RecountCreditTests(unittest.TestCase):
    def event(self, skill='"1,42,1"', target='t', caster='a', time=1000, critical=True):
        return SimpleNamespace(caster=caster, target=target, time=time, full_id=skill,
                               isCritical=critical, heal=100)

    def rows(self, tracker):
        return {(metric, owner): list(rows) for metric, owner, rows in
                iter_recount_credits(SimpleNamespace(combatTracker=tracker))}

    def test_same_hit_and_display_name_merge_distinct_same_frame_hits_do_not(self):
        trace = RecountCredits()
        key1, key2 = '6,2,11,1', '6,2,11,2'
        trace.observe(self.event(critical=False))
        trace.record_damage('*阵眼增益', key1, 'boss', 10)
        trace.record_damage('*阵眼增益', key2, 'boss', 12)
        trace.observe(self.event(critical=True))
        trace.record_damage('*阵眼增益', key2, 'boss', 0)
        skills = {k: {'name': '阵眼'} for k in (key1, key2)}
        tracker = SimpleNamespace(recountCredits=trace, rdps={'player': {'*阵眼增益': {'skill': skills}}})
        events = self.rows(tracker)['rdps', '*阵眼增益']
        self.assertEqual(events, [(key1, '阵眼', 'boss', 22, 0, 1), (key2, '阵眼', 'boss', 0, 5, 2)])

    def test_standard_healing_collects_real_split_settlements_and_native_critical_only(self):
        trace = RecountCredits()
        trace.observe(self.event(time=10))
        trace.observe(self.event(time=20))
        trace.observe(self.event(time=20, critical=False))
        score = TimingHps(10, .2)
        info = SimpleNamespace(player={'a', 'b'}, getName=str, getOcc=lambda _: '2h')
        score.hit(9, 't', 100, {}, {})
        score.heal(10, 't', 'a', 20, BoostedHeal('1,42,1', (('b', '2,5795,1', .2),)))
        score.heal(20, 't', 'a', 20, 'needlePulse,1,42,1')
        standard = score.export(1000, info, {}, on_detail=trace.record_thps)
        score.export(1000, info, {}, parameters={'halfLifeSeconds': 4, 'share': .7})
        rows = self.rows(SimpleNamespace(recountCredits=trace, thps=standard))
        self.assertEqual([x.result for x in rows['thps','a']], [5, None])
        self.assertEqual([x.result for x in rows['thps','b']], [None])
        self.assertEqual(rows['thps','b'][0].source_key, 'healBoost,2,5795,1')
        for (_, pid), events in rows.items():
            self.assertAlmostEqual(sum(x.amount for x in events), standard['player'][pid]['sum'])
            self.assertEqual([x.target for x in events], ['t'] * len(events))
            self.assertTrue(all(x.hit is None for x in events))

    def test_legacy_settles_at_original_packet_time_without_standard_thps(self):
        trace = RecountCredits()
        legacy = RHpsRecorder(SimpleNamespace(player={'t': None}), trace)
        owner = HealCastRecorder(1)
        for t, critical, effective in ((10, False, 50), (20, True, 0)):
            event = self.event(time=t, critical=critical)
            trace.observe(event)
            legacy.record('a', 't', 100, effective, event.full_id, 1)
        legacy.popTarget('t', {'a': owner})
        owner.skill['"1,42,1"']['name'] = '治疗'
        rhps = {'status': 'legacyNoHealth', 'player': {'a': {'skill': owner.skill}}}
        tracker = SimpleNamespace(recountCredits=trace, thps={'status':'unconfigured', 'player':{}}, rhps=rhps)
        self.assertEqual(self.rows(tracker), {('rhps','a'): [
            ('1,42,1', '治疗', 't', 25, 0, None), ('1,42,1', '治疗', 't', 25, 5, None)]})
        with self.assertRaisesRegex(ValueError, '未采集'):
            self.rows(SimpleNamespace())
