import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from replayer.JclTimingHps import JclTimingHps


class TemporaryLifeTests(unittest.TestCase):
    def replay(self, events):
        model = JclTimingHps(Mock(), {'a', 'b', 'p'}, [])
        model.index_health(events)
        self.feed(model, events)
        return model

    @staticmethod
    def feed(model, events, start=0):
        for pos, e in enumerate(events, start):
            model.source_order = pos
            if e.dataType == 'Battle':
                model.player_state(e)
            elif e.dataType == 'Buff':
                model.buff(e)
            else:
                model.skill(e, False)

    @staticmethod
    def state(frame, hp, cap):
        return NS(dataType='Battle', id='p', isPlayerState=True, time=frame*62, hp=hp, hpMax=cap)

    @staticmethod
    def buff(frame, key, stack=1, owner='a', slot=1, end=50):
        _, skill, level = key.split(',')
        return NS(dataType='Buff', frame=frame, time=frame*62, id=skill, full_id=key,
                  level=int(level), instanceID=slot, target='p', caster=owner, end=end,
                  stack=stack, delete=not stack, isValid=True)

    @staticmethod
    def skill(frame, key, owner='a', **result):
        scheme, skill, level = key.split(',')
        return NS(dataType='Skill', frame=frame, time=frame*62, target='p', caster=owner,
                  scheme=int(scheme), id=skill, level=int(level), full_id=key, effect=0, damage=result.get('0', 0),
                  heal=result.get('6', 0), fullResult=result)

    def test_needle_from_cast_first_packet_preceding_buff_and_terminal_tick(self):
        for cast, buff, effect, extra in [('24911', '17894', '70', 70), ('100121', '70619', '115', 120)]:
            with self.subTest(buff=buff):
                result = self.replay([
                    self.state(0, 100, 100), self.skill(10, '1,'+cast+',1'),
                    self.skill(10, '1,23951,'+effect, **{'6':extra, '14':extra}),
                    self.buff(15, '2,'+buff+',1'),
                    self.buff(100, '2,'+buff+',1', 0),
                    self.skill(100, '1,23951,'+effect, **{'6':10}),
                ])
                credits, audit = result.raid.score()
                self.assertEqual((audit['ordinary'], audit['maxHpLoss'], audit['maxHpBudget']), (0, 0, 0))
                self.assertFalse(credits)
                self.assertEqual(result.raid.life_windows[0].payments[0][3], 'needleFirst,1,23951,'+effect)
                self.assertEqual(result.scorer.life_fill.call_args.args[3:5], ('needleFirst,1,23951,'+effect, extra))
                result.scorer.heal.assert_called_once_with(6200, 'p', 'a', 10, 'needlePulse,1,23951,'+effect)

    def test_actual_consumption_and_cut_balanced_once_repeated_exports(self):
        result = self.replay([
            self.state(0, 100, 100), self.buff(1, '2,6214,1'),
            self.skill(2, '1,5,1', owner='b', **{'6':56, '14':56}),
            self.skill(3, '1,6,1', owner='npc', **{'0':40, '13':40}),
            self.buff(4, '2,6214,1', 0),
            self.skill(5, '1,6,1', owner='npc', **{'0':90, '13':90}),
        ])
        a = result.raid.score()[1]
        self.assertEqual(a, result.raid.score()[1])
        self.assertEqual((a['physicalBudget'], a['maxHpBudget'], a['budget']), (30, 40, 40))
        self.assertAlmostEqual(a['maxHpLoss'], -16 * 40 / 56)

    def test_unknown_hp_prevents_inventing_a_cut(self):
        model = JclTimingHps(None, {'a','p'}, [])
        model.health_snapshots['p'] = [(5000, 0, 100)]
        model.buff(self.buff(1, '2,6214,1'))
        model.buff(self.buff(3, '2,6214,1', 0))
        self.assertEqual(model.audit['maxHpUnknownCuts'], 1)
        self.assertEqual(model.raid.score()[1]['maxHpLoss'], 0)

    def test_same_frame_different_sources_do_not_guess_who_lost_health(self):
        model = self.replay([
            self.state(0, 100, 100), self.buff(1, '2,6214,1'),
            self.buff(2, '2,17894,1', owner='b', slot=2),
            self.skill(3, '1,5,1', owner='b', **{'6':40, '14':40}),
            self.buff(4, '2,6214,1', 0), self.buff(4, '2,17894,1', 0, owner='b', slot=2),
        ])
        self.assertEqual(model.audit['maxHpUnattributedCut'], 40)
        self.assertEqual(model.raid.score()[1]['maxHpLoss'], 0)

    def test_confirmed_ceiling_snapshots_override_formula_and_restore_current_hp(self):
        model = self.replay([
            self.state(0, 100, 100), self.state(1, 100, 145), self.buff(1, '2,6214,1'),
            self.skill(2, '1,5,1', owner='b', **{'6':45, '14':45}),
            self.state(8, 145, 145), self.state(9, 100, 100), self.buff(9, '2,6214,1', 0),
        ])
        _, audit = model.raid.score()
        self.assertEqual((model.audit['maxHpObservedGrants'], model.audit['maxHpEstimatedClipped']), (1,45))
        self.assertEqual((audit['maxHpBudget'], audit['maxHpLoss']), (0,0))
        self.assertEqual(model.temporary.hp['p'],100)

    def test_extra_hp_heals_and_expiry_share_one_rate_and_keep_the_expiry_time(self):
        model = self.replay([
            self.state(0, 100, 100), self.buff(1, '2,6214,1'),
            self.skill(2, '1,5,1', owner='b', **{'6':156, '14':56}),
            self.skill(3, '1,6,1', owner='npc', **{'0':40, '13':40}),
            self.buff(4, '2,6214,1', 0)])
        events = []
        credits, audit = model.raid.score(on_credit=events.append)
        rate = 40 / 156
        self.assertAlmostEqual(credits['b']['p','1,5,1','ordinary'][0], 156*rate)
        cut, = [e for e in events if e['channel'] == 'maxHpLoss']
        self.assertEqual((cut['time'], cut['caster'], cut['amount']), (248, 'a', -16))
        self.assertAlmostEqual(cut['points'], -16*rate)
        self.assertEqual(audit['maxHpBudget'], 40)

    def test_overhealing_an_unused_ceiling_has_no_gain_or_provider_penalty(self):
        model = self.replay([
            self.state(0, 100, 100), self.buff(1, '2,6214,1', owner='a'),
            self.skill(2, '1,5,1', owner='b', **{'6':560, '14':56}),
            self.buff(3, '2,6214,1', 0, owner='a')])
        credits, audit = model.raid.score()
        self.assertFalse(credits)
        self.assertEqual(model.audit['maxHpEstimatedClipped'], 56)
        self.assertEqual((audit['maxHpBudget'], audit['maxHpLoss']), (0, 0))

    def test_needle_first_heal_can_also_cover_an_ordinary_damage_window(self):
        model = self.replay([
            self.state(0, 100, 100),
            self.skill(1, '1,6,1', owner='npc', **{'0':90, '13':90}),
            self.skill(2, '1,24911,1'), self.buff(2, '2,17894,1'),
            self.skill(2, '1,23951,70', **{'6':160, '14':160}),
            self.skill(3, '1,6,1', owner='npc', **{'0':40, '13':40}),
            self.buff(4, '2,17894,1', 0),
            self.skill(5, '1,6,1', owner='npc', **{'0':75, '13':75}),
        ])
        events = []
        model.raid.score(on_credit=events.append)
        first = [e['points'] for e in events if e['skill'] == 'needleFirst,1,23951,70']
        cuts = [e for e in events if e['channel'] == 'maxHpLoss']
        # Of 70 extra HP, damage consumes 40 and expiry clips 30. The same first
        # heal also falls between 90 and 75 ordinary damage against 100 base HP.
        rate = 40 / 160
        self.assertEqual(len(first), 1)
        self.assertAlmostEqual(sum(first), 160 * rate + 65)
        self.assertEqual(len(cuts), 1)
        self.assertTrue(all((e['time'], e['amount']) == (4 * 62, -30) for e in cuts))
        self.assertAlmostEqual(sum(e['points'] for e in cuts), -30 * (rate + 65/160))

    def test_first_needle_covers_future_damage_even_before_the_first_hit(self):
        for cast, buff, level in (('24911', '17894', '70'), ('100121', '70619', '115')):
            for first, clipped in ((30, 30), (10, 50)):
                with self.subTest(cast=cast, first=first):
                    # The ceiling stays empty until b heals. Only the ordinary
                    # 60 + 70 - 100 window has a budget. With a small first packet,
                    # blood later restored by b can be clipped in a larger amount.
                    teammate = 100 + clipped - first
                    model = self.replay([
                        self.state(0, 60, 100),
                        self.skill(1, '1,'+cast+',1'), self.buff(1, '2,'+buff+',1'),
                        self.skill(1, '1,23951,'+level, **{'6':first, '14':first}),
                        self.skill(3, '1,6,1', owner='npc', **{'0':60, '13':60}),
                        self.skill(4, '1,5,1', owner='b', **{'6':teammate, '14':teammate}),
                        self.buff(5, '2,'+buff+',1', 0),
                        self.skill(6, '1,6,1', owner='npc', **{'0':70, '13':70}),
                    ])
                    windows, credits = [], []
                    totals, audit = model.raid.score(on_window=windows.append, on_credit=credits.append)
                    self.assertEqual(totals, model.raid.score()[0])
                    self.assertEqual(audit['maxHpBudget'], 0)
                    self.assertEqual([(w['budget'], w['supply'], w['ceilingLoss']) for w in windows],
                                     [(30, first + teammate, clipped)])
                    rows = [p for p in credits if p['caster'] == 'a']
                    self.assertCountEqual([(p['time'], p['amount']) for p in rows], [(62, first), (310, -clipped)])
                    rate = 30 / (first + teammate)
                    for row in credits:
                        self.assertAlmostEqual(row['points'], row['amount'] * rate)

    def test_sword_fragment_inherits_only_a_still_active_needle(self):
        grant = [self.state(0, 60, 100), self.skill(1, '1,24911,1'), self.buff(1, '2,17894,1'),
                 self.skill(1, '1,23951,70', **{'6':30, '14':30})]
        for closed in (False, True):
            with self.subTest(closed_before_sword=closed):
                prefix = grant + ([self.buff(2, '2,17894,1', 0)] if closed else [])
                whole = self.replay(prefix)
                whole.scorer = None
                scoped = whole.start_raid_window('p')
                events = [self.skill(3,'1,6,1',owner='npc',**{'0':60,'13':60}),
                          self.skill(4,'1,5,1',owner='b',**{'6':100,'14':100})]
                if not closed:
                    events.append(self.buff(5,'2,17894,1',0))
                events.append(self.skill(6,'1,6,1',owner='npc',**{'0':70,'13':70}))
                self.feed(scoped, events, len(prefix))
                windows = []
                totals, _ = scoped.raid.score(on_window=windows.append)
                self.assertEqual([w['supply'] for w in windows], [100 if closed else 130])
                if closed:
                    self.assertNotIn('a', totals)
                else:
                    self.assertAlmostEqual(totals['a']['p','needleFirst,1,23951,70','ordinary'][0], 30*30/130)
                    self.assertAlmostEqual(totals['a']['p','2,17894,1','maxHpLoss'][0], -30*30/130)

    def test_expiry_and_new_damage_at_same_millisecond_follow_jcl_order(self):
        drop = self.buff(4, '2,17894,1', 0)
        hit = self.skill(4, '1,6,1', owner='npc', **{'0':60,'13':60})
        for boundary, supply in (([drop, hit], 65), ([hit, drop], 80)):
            with self.subTest(boundary=boundary[0].dataType):
                model = self.replay([
                    self.state(0, 80, 100), self.skill(1, '1,24911,1'), self.buff(1, '2,17894,1'),
                    self.skill(1, '1,23951,70', **{'6':15, '14':15}), *boundary,
                    self.skill(5,'1,5,1',owner='b',**{'6':65, '14':65}),
                    self.skill(6,'1,6,1',owner='npc',**{'0':60, '13':60}),
                ])
                windows = []
                totals, _ = model.raid.score(on_window=windows.append)
                self.assertEqual([w['supply'] for w in windows], [supply])
                self.assertAlmostEqual(totals['b']['p','1,5,1','ordinary'][0], 20*65/supply)

    def test_damage_window_between_buff_grant_and_recorded_first_packet(self):
        model = self.replay([
            self.state(0, 100, 100), self.skill(1, '1,24911,1'), self.buff(1, '2,17894,1'),
            self.skill(1, '1,6,1', owner='npc', **{'0':60, '13':60}),
            self.skill(1, '1,5,1', owner='b', **{'6':50, '14':50}),
            self.skill(1, '1,6,1', owner='npc', **{'0':60, '13':60}),
            self.skill(2, '1,23951,70', **{'6':30, '14':30}),
            self.buff(8, '2,17894,1', 0),
        ])
        windows, credits = [], []
        model.raid.score(on_window=windows.append, on_credit=credits.append)
        self.assertEqual([(w['budget'], w['supply']) for w in windows], [(20, 80)])
        row, = [c for c in credits if c['caster'] == 'a']
        self.assertEqual((row['time'], row['amount'], row['points']), (124, 30, 7.5))

    def test_later_temporary_window_shares_needle_without_duplicating_its_raw_heal(self):
        model = self.replay([
            self.state(0, 60, 100), self.skill(1, '1,24911,1'), self.buff(1, '2,17894,1'),
            self.skill(1,'1,23951,70',**{'6':30,'14':30}),
            self.buff(3, '2,6214,1', owner='b', slot=2),
            self.skill(4,'1,5,1',owner='b',**{'6':90,'14':90}),
            self.skill(5,'1,6,1',owner='npc',**{'0':20,'13':20}),
        ])
        credits = []
        totals, audit = model.raid.score(on_credit=credits.append)
        self.assertEqual(audit['maxHpBudget'], 20)
        # Both bars spend 10 HP and receive a full 30 + 90 supply.
        row, = [c for c in credits if c['caster'] == 'a']
        self.assertEqual((row['time'], row['amount'], row['points']), (62, 30, 5))
        self.assertEqual(totals['b']['p','1,5,1','ordinary'][0], 15)

    def test_overlapping_needles_stay_with_their_target_caster_and_actual_expiry(self):
        other_hp = self.state(0, 60, 100)
        other_hp.id = 'b'
        other_cast = [self.skill(2, '1,24911,1'), self.buff(2, '2,17894,1'),
                      self.skill(2, '1,23951,70', **{'6':80, '14':80})]
        for event in other_cast:
            event.target = 'b'
        model = self.replay([
            self.state(0, 50, 100), other_hp,
            self.skill(1, '1,24911,1'), self.buff(1, '2,17894,1'),
            self.skill(1, '1,23951,70', **{'6':10, '14':10}), *other_cast,
            self.skill(3, '1,100121,1', owner='b'), self.buff(3, '2,70619,1', owner='b', slot=2),
            self.skill(3, '1,23951,115', owner='b', **{'6':10,'14':10}),
            self.skill(4, '1,23951,70', **{'6':5,'14':5}),
            self.skill(6, '1,6,1', owner='npc', **{'0':60,'13':60}),
            self.skill(7, '1,5,1', owner='b', **{'6':85,'14':85}),
            self.buff(8, '2,17894,1', 0),
            self.skill(9, '1,6,1', owner='npc', **{'0':60,'13':60}),
            self.skill(10, '1,5,1', owner='b', **{'6':60,'14':60}),
            self.skill(11, '1,6,1', owner='npc', **{'0':60,'13':60}),
            self.buff(12, '2,70619,1', 0, owner='b', slot=2),
        ])
        windows = []
        totals, audit = model.raid.score(on_window=windows.append)
        self.assertEqual([(w['budget'], w['supply']) for w in windows], [(20,105), (40,165), (20,70)])
        a, count_a = totals['a']['p','needleFirst,1,23951,70','ordinary']
        b, count_b = totals['b']['p','needleFirst,1,23951,115','ordinary']
        self.assertEqual((count_a, count_b), (1, 1))
        self.assertAlmostEqual(a, 10*(20/105+40/165))
        self.assertAlmostEqual(b, 10*(20/105+40/165+20/70))
        self.assertNotIn(('p','needlePulse,1,23951,70','ordinary'), totals['a'])
        self.assertAlmostEqual(audit['ordinary'], 80)

    def test_mobile_needle_keeps_the_recipient_boost_on_the_first_packet(self):
        model = self.replay([
            self.state(0, 60, 100), self.buff(0, '2,5795,1', owner='b', slot=9),
            self.skill(1, '1,100121,1'), self.buff(1, '2,70619,1'),
            self.skill(1, '1,23951,115', **{'6':30, '14':30}),
            self.buff(2, '2,5795,1', 0, owner='b', slot=9),
            self.skill(3, '1,6,1', owner='npc', **{'0':60, '13':60}),
            self.skill(4, '1,5,1', owner='b', **{'6':100, '14':100}),
            self.buff(5, '2,70619,1', 0),
            self.skill(6, '1,6,1', owner='npc', **{'0':70, '13':70}),
        ])
        windows = []
        totals, _ = model.raid.score(on_window=windows.append)
        self.assertEqual([w['supply'] for w in windows], [130])
        # The boost took 256/(1024+256) of the first heal before it expired.
        # The later window includes the full supply, then preserves that split.
        self.assertAlmostEqual(totals['a']['p','needleFirst,1,23951,115','ordinary'][0], 24*30/130)
        self.assertAlmostEqual(totals['b']['p','2,5795,1','healBoost'][0], 6*30/130)

    def test_two_mobile_candidates_require_same_frame_child_immediately_before_cast(self):
        cases = ((False, 1, 31, 1, 130), (True, 1, 32, 1, 100), (False, 0, 31, 1, 100),
                 (False, 1, 32, 1, 100), (False, 1, None, 1, 100), (False, 1, 31, 2, 100))
        for gap, previous_frame, parent_line, scheme, supply in cases:
            with self.subTest(gap=gap, child_frame=previous_frame, parent_line=parent_line, scheme=scheme):
                child = self.skill(previous_frame, '1,23951,115', **{'6':30})
                child.time = 61  # immediately before the parent's 62 ms timestamp
                parent = self.skill(1, f'{scheme},100121,1')
                if parent_line is not None:
                    child.sourceLine, parent.sourceLine = 30, parent_line
                intervening = [self.skill(1, '1,42,1')] if gap else []
                model = self.replay([
                    self.state(0, 60, 100), child, *intervening, parent,
                    self.skill(2, '1,23951,115', **{'6':10, '14':10}), self.buff(3, '2,70619,1'),
                    self.skill(5, '1,6,1', owner='npc', **{'0':60,'13':60}),
                    self.skill(6, '1,5,1', owner='b', **{'6':100,'14':100}), self.buff(7, '2,70619,1', 0),
                    self.skill(8, '1,6,1', owner='npc', **{'0':70,'13':70}),
                ])
                windows = []
                totals, _ = model.raid.score(on_window=windows.append)
                self.assertEqual([w['supply'] for w in windows], [supply])
                first_key = ('p', 'needleFirst,1,23951,115', 'ordinary')
                if supply == 130:
                    self.assertAlmostEqual(totals['a'][first_key][0], 30*30/130)
                else:
                    self.assertNotIn(first_key, totals.get('a', {}))
                # This new signature only identifies the sustained raid credit.
                # The personal axis keeps both original point packets and names.
                heals = [call.args[3:] for call in model.scorer.heal.call_args_list if call.args[2] == 'a']
                self.assertEqual(heals, [(30, '1,23951,115'), (10, '1,23951,115')])

    def test_missing_buff_deletion_uses_only_the_known_end_frame(self):
        for end, supply in ((0, 60), (3, 60), (4, 75)):
            with self.subTest(end=end):
                model = self.replay([
                    self.state(0, 80, 100), self.skill(1, '1,24911,1'),
                    self.buff(1, '2,17894,1', end=end),
                    self.skill(1, '1,23951,70', **{'6':15, '14':15}),
                    self.skill(3,'1,6,1',owner='npc',**{'0':60, '13':60}),
                    self.skill(4,'1,5,1',owner='b',**{'6':60, '14':60}),
                    self.skill(5,'1,6,1',owner='npc',**{'0':60, '13':60}),
                ])
                windows = []
                model.raid.score(on_window=windows.append)
                self.assertEqual([w['supply'] for w in windows], [supply])

    def test_reused_buff_slot_ends_needle_before_its_scheduled_expiry(self):
        for replacement in ('2,6214,1', '2,77777,1', '2,17894,1'):
            with self.subTest(replacement=replacement):
                model = self.replay([
                    self.state(0, 80, 100), self.skill(1, '1,24911,1'),
                    self.buff(1, '2,17894,1', end=50), self.skill(1, '1,23951,70', **{'6':15, '14':15}),
                    self.buff(2, replacement, owner='b', slot=1),
                    self.skill(3, '1,6,1', owner='npc', **{'0':60, '13':60}),
                    self.skill(4, '1,5,1', owner='b', **{'6':60, '14':60}),
                    self.skill(5, '1,6,1', owner='npc', **{'0':60, '13':60}),
                    self.buff(6, '2,17894,1', 0),
                ])
                windows = []
                totals, _ = model.raid.score(on_window=windows.append)
                self.assertEqual([w['supply'] for w in windows], [60])
                self.assertNotIn('a', totals)

    def test_inherited_hp_cut_enters_covering_window_in_full(self):
        whole = self.replay([self.state(0,100,100), self.buff(1,'2,6214,1'),
                             self.skill(2,'1,5,1',owner='b',**{'6':56,'14':56})])
        whole.scorer = None
        scoped = whole.start_raid_window('p')
        scoped.skill(self.skill(3,'1,6,1',owner='npc',**{'0':20,'13':20}),False)
        scoped.skill(self.skill(4,'1,5,1',owner='b',**{'6':10,'14':10}),False)
        scoped.buff(self.buff(5,'2,6214,1',0))
        scoped.skill(self.skill(6,'1,6,1',owner='npc',**{'0':90,'13':90}),False)
        windows, credits = [], []
        scoped.raid.score(on_window=windows.append,on_credit=credits.append)
        self.assertEqual(scoped.raid.life_windows[0].cuts[0][-2:], (-46,-10))
        self.assertEqual((windows[0]['supply'],windows[0]['ceilingLoss']), (10,46))
        cuts = [c for c in credits if c['channel']=='maxHpLoss']
        self.assertEqual([(c['amount'],c['points']) for c in cuts], [(-46,-46)])

    def test_two_different_debits_in_one_frame_count_once_each_across_two_windows(self):
        def debit():
            event = self.skill(6,'1,423,1',owner='p',**{'0':5,'13':5})
            event.resultType = 0
            return event
        model = self.replay([
            self.state(0,100,100), self.buff(1,'2,6214,1'), self.buff(2,'2,17894,1',slot=2),
            self.skill(3,'1,5,1',owner='b',**{'6':180,'14':165}),
            self.skill(5,'1,6,1',owner='npc',**{'0':90,'13':90}), debit(), debit(),
            self.skill(7,'1,5,1',owner='b',**{'6':80,'14':80}),
            self.skill(8,'1,6,1',owner='npc',**{'0':150,'13':150}),
            self.skill(9,'1,5,1',owner='b',**{'6':130,'14':130}),
            self.skill(10,'1,6,1',owner='npc',**{'0':99,'13':99})])
        credits = []
        totals, audit = model.raid.score(on_credit=credits.append)
        debits = [c for c in credits if c['channel']=='directHpLoss']
        self.assertEqual([(c['time'],c['amount']) for c in debits], [(6*62,-5)]*2)
        self.assertEqual(totals['p']['p','1,423,1','directHpLoss'][1],2)
        self.assertAlmostEqual(sum(c['points'] for c in debits),audit['directHpLoss'])

    def test_observed_fall_of_preexisting_ceiling_enters_only_current_covering_windows(self):
        initial = self.buff(1,'2,6214,1')
        initial.isInitial = True
        model = self.replay([
            self.state(0,156,156), initial,
            self.skill(3,'1,6,1',owner='npc',**{'0':20,'13':20}),
            self.skill(4,'1,5,1',owner='b',**{'6':10,'14':10}), self.buff(5,'2,6214,1',0),
            self.skill(6,'1,6,1',owner='npc',**{'0':90,'13':90})])
        windows = []
        totals, _ = model.raid.score(on_window=windows.append)
        self.assertEqual(model.raid.life_windows, [])
        self.assertEqual(windows[0]['ceilingLoss'],46)
        self.assertEqual(totals['a']['p','2,6214,1','maxHpLoss'],[-46,1])
        model.scorer.adjustment.assert_not_called()

    def test_simultaneous_same_source_cuts_do_not_duplicate_physical_loss(self):
        first = self.buff(5,'2,6214,1',0)
        second = self.buff(5,'2,17894,1',0,slot=2)
        model = self.replay([
            self.state(0,100,100), self.buff(1,'2,6214,1'), self.buff(2,'2,17894,1',slot=2),
            self.skill(3,'1,5,1',owner='b',**{'6':165,'14':165}),
            self.skill(4,'1,6,1',owner='npc',**{'0':20,'13':20}), first, first, second])
        flat, needle = model.raid.life_windows
        self.assertEqual([p[-2] for w in (flat,needle) for p in w.cuts],[-36,-109])
        self.assertEqual([p[-1] for p in needle.payments if p[2]=='maxHpLoss'],[-36])
        physical = [p for _,_,hits in model.raid.segments for h in hits for p in h.payments if p[2]=='maxHpLoss']
        self.assertEqual(sum(p[-1] for p in physical),-145)

    def test_repeated_fills_across_health_snapshots_fund_only_visible_later_damage(self):
        # The HP-only rise after the drop has no observed healer. Later healing
        # cannot fund that lost HP or exceed the original 56-HP grant budget.
        model = self.replay([
            self.state(0, 100, 100), self.buff(1, '2,6214,1'),
            self.skill(2, '1,5,1', **{'6':30, '14':30}),
            self.state(3, 100, 156), self.state(4, 150, 156),
            self.skill(5, '1,6,1', owner='npc', **{'0':50, '13':50}),
            self.skill(6, '1,5,1', **{'6':56, '14':56}),
            self.skill(7, '1,6,1', owner='npc', **{'0':56, '13':56}),
            self.skill(8, '1,5,1', **{'6':56, '14':56}),
            self.skill(9, '1,6,1', owner='npc', **{'0':56, '13':56})])
        window, = model.raid.life_windows
        self.assertEqual(window.filled, 56)
        self.assertEqual([(hit.time, amount) for hit, amount in window.funded_damage()], [(7*62, 56)])
        before = model.raid.score()[1]
        self.assertAlmostEqual(before['maxHpBudget'], 56)
        self.assertEqual(model.raid.score()[1], before)

    def test_self_grant_and_actual_expiry_have_separate_timestamps_and_no_wound(self):
        model = self.replay([self.state(0, 10240, 10240), self.buff(1, '2,20399,1', end=5),
                             self.skill(2, '1,10,1', owner='b', **{'8':30}),
                             self.buff(6, '2,20399,1', 0, end=5)])
        events = []
        _, audit = model.raid.score(on_credit=events.append)
        self.assertEqual((audit['ziku'], audit['debt'], audit['zikuExpiry'], audit['windows']), (0, 0, 0, 0))
        self.assertEqual(events, [])
        self.assertEqual(model.scorer.ziku.call_args.args[0], 62)
        self.assertEqual(model.scorer.settle_debt.call_args.args[:4], (124, 'p', 'b', 30))
        self.assertEqual(model.scorer.adjustment.call_args.args, (372, 'p', 'a', 'zikuExpiry', '2,20399,1', 70))
        self.assertEqual(model.audit['raidAbsorbPressureByBuff'], {})

    def test_unrelated_mobile_self_heal_is_not_relabelled(self):
        model = self.replay([self.state(0, 100, 100), self.skill(1,'1,7,1', **{'0':60,'13':60}),
                             self.skill(2,'1,23951,115', **{'6':40,'14':40}),
                             self.skill(3,'1,7,1', **{'0':60,'13':60})])
        self.assertEqual(model.raid.score()[0]['a']['p','1,23951,115','ordinary'], [20,1])

    def test_witnessed_player_hp_cost_does_not_open_a_second_damage_window(self):
        for skill, caster, result_type, is_cost in (
                ('1,423,1', 'p', 0, True), ('1,423,2', 'p', 0, False),
                ('1,423,1', 'npc', 0, False), ('1,423,1', 'p', 1, False),
                ('1,45847,1', 'p', 0, False), ('1,32215,1', 'p', 0, False)):
            with self.subTest(skill=skill, caster=caster, result_type=result_type):
                debit = self.skill(3, skill, owner=caster, **{'0':30, '13':30})
                debit.resultType = result_type
                model = self.replay([
                    self.state(0, 100, 100), self.skill(1, '1,6,1', owner='npc', **{'0':70, '13':70}),
                    self.skill(2, '1,5,1', owner='b', **{'6':70,'14':70}), debit,
                    self.skill(4, '1,6,1', owner='npc', **{'0':70, '13':70}),
                ])
                windows = []
                _, audit = model.raid.score(on_window=windows.append)
                self.assertEqual(model.temporary.hp['p'], 0)
                self.assertEqual(audit['physicalBudget'], 40 if is_cost else 70)
                self.assertEqual(audit['directHpLoss'] < 0, is_cost)
                if is_cost:
                    self.assertEqual(len(windows), 1)
                    self.assertEqual((windows[0]['supply'], windows[0]['directLoss']), (70,30))
                    model.scorer.adjustment.assert_called_once_with(186, 'p', 'p', 'directHpLoss', skill, -30)
