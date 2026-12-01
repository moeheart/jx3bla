import unittest
from types import SimpleNamespace as NS
from replayer.ReceivedHealing import ReceivedHealing
from test_jcl_timing_hps import buff


class ReceivedHealingTests(unittest.TestCase):
    def setUp(self):
        self.state = ReceivedHealing({'a', 'b', 'caster', 'target'}, {'pet': 'b'})

    def add(self, skill, owner, slot, frame=1, **fields):
        self.state.buff(buff(skill, owner, slot, frame, **fields))

    def fractions(self, frame=3, skill='1,101,29', channel='ordinary'):
        return self.state.fractions('target', frame, 'caster', skill, channel)

    def test_distinct_buffs_add_in_same_multiplier_and_own_skill_heals(self):
        self.add('2,31886,1', 'caster', 1)
        self.add('2,5795,1', 'pet', 2)
        self.add('2,33484,1', 'a', 3)
        expected = {('caster', '2,31886,1'): 205/1690, ('b', '2,5795,1'): 256/1690,
                    ('a', '2,33484,1'): 205/1690}
        self.assertEqual(self.fractions(), expected)
        self.assertEqual(self.fractions(skill='"2,631,29"', channel='debt'), expected)
        self.assertFalse(self.state.fractions('a', 3, 'caster', '1,101,29'))

    def test_latest_exclusive_source_refresh_stale_remove_and_expiry(self):
        self.add('2,33484,1', 'a', 11, end=4)
        self.add('2,33484,1', 'a', 11, 2, end=8)
        self.add('2,33484,1', 'b', 22, 3, end=9)
        self.add('2,33484,1', 'a', 11, 3, delete=True)
        self.assertEqual(self.fractions(8), {('b', '2,33484,1'): 205/1229})
        self.assertEqual(self.fractions(9), {})
        self.add('2,33484,1', 'a', 33, 10)
        self.add('2,33484,1', 'a', 33, 11, isValid=False)
        self.assertFalse(self.fractions(11))

    def test_source_can_coexist_only_when_table_allows_and_stacks_are_absolute(self):
        self.add('2,15385,1', 'a', 1)
        self.add('2,15385,1', 'b', 2)
        self.add('2,6338,1', 'target', 3, stack=2)   # 每层 20/1024，上限12
        self.add('2,6338,1', 'target', 3, 2, stack=8)
        self.assertEqual(self.state.terms('target', 3), (774, {
            ('a','2,15385,1'): 307, ('b','2,15385,1'): 307, ('target','2,6338,1'): 160}))
        self.add('2,15385,1', 'b', 2, 4, stack=0)
        self.add('2,6338,1', 'target', 3, 4, stack=99)
        self.assertEqual(self.state.terms('target', 5)[0], 307 + 240)
        self.state.reset('target')
        self.assertFalse(self.fractions(6))

    def test_same_names_absolute_heals_and_non_healing_channels_do_not_split(self):
        for i, skill in enumerate(('2,31328,1', '2,31890,1', '2,71615,1', '2,70176,10')):
            self.add(skill, 'a', i + 1)
        self.assertFalse(self.fractions())
        self.add('2,31886,1', 'a', 5)
        for skill in ('1,23951,70','1,41604,1','needlePulse,1,23951,115','1,23951,115','3,1,101,29'):
            self.assertFalse(self.fractions(skill=skill), skill)
        for channel in ('shield', 'mitigation', 'lifeSteal', 'ziku'):
            self.assertFalse(self.fractions(channel=channel))
        self.assertEqual(self.fractions(skill='needleFirst,1,23951,115'), {('a', '2,31886,1'): 205/1229})

    def test_strong_anti_healing_preserves_unowned_positive_shares(self):
        self.add('2,34376,1', 'npc', 1)      # -2048
        self.add('2,31886,1', 'a', 2)        # +205
        self.assertFalse(self.fractions())
        self.add('2,3543,1', 'npc', 3)       # +1024，不足以单独越过零
        self.assertEqual(self.state.terms('target', 3), (-819, {('a','2,31886,1'): 205}))
        self.assertEqual(self.fractions(), {('a','2,31886,1'): 205/1229})
        self.add('2,5795,1', 'b', 4)
        self.assertLess(sum(self.fractions().values()), 1)

    def test_self_reported_yunxiu_uses_confirmed_wind_sleeve_owner_only(self):
        wind = buff('2,684,1', 'a', 2, frame=6, dataType='Buff')
        direct = NS(dataType='Skill', id='505', frame=4, time=252, target='target', caster='a')
        self.state.index([wind, direct])
        self.add('2,5795,1', 'target', 9, frame=5)
        self.assertEqual(self.fractions(6), {('a', '2,5795,1'): .2})
        self.state.index([wind, NS(**dict(vars(direct), caster='b'))])
        self.add('2,5795,1', 'target', 9, frame=5)
        self.assertEqual(self.state.terms('target', 6), (256, {}))
        self.state.index([])
        self.add('2,5795,1', 'target', 10, frame=11)
        self.assertEqual(self.state.terms('target', 12), (256, {}))

    def test_mobile_yunxiu_only_applies_to_its_casters_three_specific_skills(self):
        self.add('2,71615,1', 'caster', 1)
        for skill in ('100086', '100095', '100362'):
            self.assertEqual(self.fractions(skill='1,%s,1' % skill), {('caster','2,71615,1'): 103/1127})
        self.assertFalse(self.state.fractions('target', 2, 'a', '1,100086,1'))
        self.assertFalse(self.fractions(skill='1,100096,1'))  # 授予者本身非此增益的适用招式
        self.assertEqual(self.state.terms('target', 3), (0, {}))

    def test_tangli_reverse_link_does_not_pay_the_partner_for_a_healers_buff(self):
        self.add('2,12361,1', 'a', 1, target='b')
        self.add('2,12400,1', 'b', 2, target='a')
        self.assertEqual(self.state.terms('b', 2), (154, {('a','2,12361,1'): 154}))
        self.assertEqual(self.state.terms('a', 2), (154, {('a','2,12400,1'): 154}))

    def test_mixed_debt_and_ordinary_split_additional_amount_into_ordinary_first(self):
        self.add('2,31886,1', 'a', 1)  # T 1229 includes exactly 205 bonus
        key = ('a', '2,31886,1')
        split = lambda h, d: self.state.packet_fractions('target', 3, 'caster', '1,101,29', h, d)
        ordinary, debt = split(900, 329)
        self.assertEqual(debt, {})
        self.assertAlmostEqual(ordinary[key] * 900, 205)
        ordinary, debt = split(100, 1129)
        self.assertEqual(ordinary, {key: 1})
        self.assertAlmostEqual(debt[key] * 1129, 105)
        self.assertEqual(split(0, 1229), ({}, {key: 205/1229}))
        self.assertEqual(split(0, 0), ({}, {}))
