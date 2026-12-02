"""Check the signed 自苦 account against independently calculated damage windows."""
import unittest
from types import SimpleNamespace as NS

from replayer.JclTimingHps import JclTimingHps
from replayer.RaidHealing import HpLossEvent
from test_jcl_timing_hps import action, buff


class ZikuWindowPriceTests(unittest.TestCase):
    @staticmethod
    def replay_events(players, events, talents=None):
        model = JclTimingHps(None, players, [])
        model.longkui_talents.update(talents or {})
        recorded_at_start = {e.id for e in events if getattr(e, 'dataType', None) == 'Battle' and e.time == 0}
        hp = [NS(dataType='Battle', isPlayerState=True, id=player, time=0, hpMax=10240)
              for player in sorted(players - recorded_at_start)]
        for event in events:
            if not hasattr(event, 'dataType'):
                event.dataType = 'Skill' if hasattr(event, 'fullResult') else 'Buff'
        model.index_health(hp + events)
        for order, event in enumerate(events, len(hp)):
            model.source_order = order
            if event.dataType == 'Buff':
                model.buff(event)
            elif event.dataType == 'Battle':
                model.player_state(event)
            elif event.dataType == 'Death':
                model.death(event.id)
            else:
                model.skill(event, False)
        return model

    def test_one_closed_shield_has_the_same_hit_debits_with_or_without_a_late_snapshot(self):
        for shield, debt, duration in (('2,20398,1', '2,20399,4', 128), ('2,70546,2', '2,71160,2', 160)):
            for late_snapshot in (False, True):
                with self.subTest(shield=shield, late_snapshot=late_snapshot):
                    players = {'ling', 'healer', 'target', 'witness'}
                    end = 20 + duration
                    events = [
                        # The only evidence for this caster's edition and level
                        # is a separate target's earlier buff, in this same JCL.
                        buff(debt, 'ling', 8, 1, target='witness', stack=1, end=1+duration),
                        buff(debt, 'ling', 8, 2, target='witness', stack=0, end=1+duration, delete=True),
                        buff(shield, 'ling', 1, 3, end=115),
                    ]
                    # 悟 70546 L2 records the parent identity. The neighboring
                    # 70173 L30 is its actual 30%-of-HP absorb shield.
                    if shield == '2,70546,2':
                        events.append(buff('2,70173,30', 'ling', 2, 3, end=115))
                    events += [
                        action(10, {'9': 1024}, caster='boss'),
                        action(11, {'6': 1024}),
                        action(20, {'0': 9856, '13': 9856, '9': 2048}, caster='boss'),
                        buff(shield, 'ling', 1, 20, stack=0, delete=True, end=115),
                    ]
                    if shield == '2,70546,2':
                        events.append(buff('2,70173,30', 'ling', 2, 20, stack=0, delete=True, end=115))
                    if late_snapshot:
                        events.append(buff(debt, 'ling', 2, 24, stack=30, end=end))
                    amount = 400 if late_snapshot else 600
                    events += [action(25, {'8': amount}), action(27, {'8': amount})]
                    if late_snapshot:
                        events.append(buff(debt, 'ling', 2, end, stack=0, end=end, delete=True))
                    model = self.replay_events(players, events, {'ling': {'28700'}})
                    credits = []
                    _, audit = model.raid.score(on_credit=credits.append)
                    def entries(channel):
                        return [(e['time'], e['amount'], e['points']) for e in credits
                                if e['channel'] == channel and e['target'] == 'target']
                    # First hit: 1,024 shield and 1,024 heal share 1,024
                    # budget. Second hit: 1,664 rescued immediately out of
                    # its 2,048 shield. Each complete layer costs 40 here.
                    self.assertEqual(entries('shield'), [(10*63, 1024, 512), (20*63, 2048, 1664)])
                    self.assertCountEqual(entries('ziku'), [(10*63, -400, -200), (20*63, -800, -650)])
                    self.assertCountEqual([(t, raw) for t, raw, _ in entries('debt')],
                                          [(25*63, amount), (27*63, amount)])
                    self.assertEqual([(t, raw) for t, raw, _ in entries('zikuExpiry')],
                                     [(end*63, 400)] if late_snapshot else [])
                    self.assertAlmostEqual(audit['debt'] + audit['zikuExpiry'], 850)

    def test_own_single_shield_without_talent_list_retains_the_proven_hit_price(self):
        events = [
            buff('2,20398,1', 'ling', 1, 1, target='ling', end=113),
            action(2, {'0': 9856, '13': 9856, '9': 1024}, target='ling', caster='boss'),
            buff('2,20398,1', 'ling', 1, 2, target='ling', stack=0, delete=True, end=113),
            buff('2,20399,4', 'ling', 2, 3, target='ling', stack=10, end=131),
            action(4, {'8': 400}, target='ling'),
        ]
        model = self.replay_events({'ling', 'healer'}, events)
        credits = []
        _, audit = model.raid.score(on_credit=credits.append)
        self.assertEqual((audit['shield'], audit['ziku'], audit['debt']), (640, -250, 250))
        self.assertEqual([(e['time'], e['points']) for e in credits if e['channel'] == 'ziku'],
                         [(2*63, -250)])

    def test_small_late_stack_report_does_not_erase_the_only_shields_earlier_conversions(self):
        events = [
            buff('2,20398,1', 'ling', 1, 3, end=115),
            action(10, {'9': 1024}, caster='boss'),
            action(11, {'6': 1024}),
            action(20, {'0': 9856, '13': 9856, '9': 2048}, caster='boss'),
            buff('2,20398,1', 'ling', 1, 20, stack=0, end=115, delete=True),
            buff('2,20399,4', 'ling', 2, 24, stack=2, end=148),
            action(25, {'8': 80}),
        ]
        model = self.replay_events({'ling', 'target', 'healer'}, events, {'ling': {'28700'}})
        credits = []
        _, audit = model.raid.score(on_credit=credits.append)
        # The two-layer report shows what still occupied this slot. Both
        # prior [9]s went entirely to the same shield, enough for 30 layers.
        # Earlier clearers cannot be inferred without their actual [8]s.
        self.assertEqual(audit['zikuShieldLinkedRaw'], 80)
        self.assertEqual(audit['zikuReconstructedRaw'], 1120)
        self.assertCountEqual([(c['time'], c['amount'], c['points']) for c in credits if c['channel'] == 'ziku'],
                              [(10*63, -400, -200), (20*63, -800, -650)])
        self.assertEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'debt'],
                         [(25*63, 80)])
        self.assertEqual(audit['zikuExpiry'], 0)

    def test_one_frame_early_expiry_estimate_cannot_duplicate_a_witnessed_debit(self):
        # 2026-12-01 ordinary Ashina lines 146833/146943: the sole [9] was
        # frame 1810290, one frame beyond 1810416 - 128 + 1 from the first
        # 20399 report. The shortened example has the same discrepancy.
        # The first report's end=136 gives an inferred upper bound of frame 9
        # (136 - 128 + 1). There is just one actual absorb, on frame 10.
        # A real [8] can precede the first buff report, as in the Luoyang JCL.
        for pay_frame in (12, 15):
            with self.subTest(pay_frame=pay_frame):
                events = [
                    buff('2,20398,1', 'ling', 1, 1, end=113),
                    action(10, {'0': 9856, '13': 9856, '9': 1024}, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 10, stack=0, delete=True, end=113),
                    action(pay_frame, {'8': 80}),
                    buff('2,20399,4', 'ling', 2, 14, stack=8 if pay_frame < 14 else 10, end=136),
                    action(16, {'8': 320}),
                ]
                events.sort(key=lambda e: e.frame)
                model = self.replay_events({'ling', 'target', 'healer'}, events, {'ling': {'28700'}})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                self.assertEqual(audit['zikuShieldLinkedRaw'], 400)
                self.assertEqual(audit['zikuReconstructedRaw'], 0)
                self.assertEqual(audit['zikuGrantCellRaw'], 0)
                self.assertEqual([(c['time'], c['amount'], c['points']) for c in credits if c['channel'] == 'ziku'],
                                 [(10*63, -400, -250)])
                self.assertCountEqual([(c['time'], c['amount'], c['points']) for c in credits if c['channel'] == 'debt'],
                                      [(pay_frame*63, 80, 50), (16*63, 320, 200)])

    def test_expiry_estimate_does_not_override_a_prior_payment_or_choose_between_two_hits(self):
        for prior_payment in (True, False):
            with self.subTest(prior_payment=prior_payment):
                # An initial shield does not prove any hidden opening layers.
                # It isolates the match for the *reported* ten-layer account.
                events = [buff('2,20398,1', 'ling', 1, 1, end=113, isInitial=True)]
                if prior_payment:
                    events.append(action(8, {'8': 80}))
                events.append(action(10, {'9': 1024}, caster='boss'))
                if not prior_payment:
                    events.append(action(11, {'9': 1024}, caster='boss'))
                events += [
                    buff('2,20398,1', 'ling', 1, 11, stack=0, delete=True, end=113),
                    buff('2,20399,4', 'ling', 2, 14, stack=8 if prior_payment else 10, end=136),
                    action(16, {'8': 320 if prior_payment else 400}),
                ]
                model = self.replay_events({'ling', 'target', 'healer'}, events, {'ling': {'28700'}})
                _, audit = model.raid.score()
                self.assertEqual(audit['zikuShieldLinkedRaw'], 0)
                self.assertEqual(audit['zikuReconstructedRaw'], 0)
                self.assertEqual(audit['zikuGrantCellRaw'], 400)

    def test_new_shields_start_fresh_only_after_all_same_source_debt_slots_clear(self):
        for all_clear in (False, True):
            with self.subTest(all_clear=all_clear):
                debt = '2,20399,4'
                events = [
                    buff(debt, 'ling', 7, 1, stack=119, end=129),
                    buff(debt, 'ling', 8, 2, stack=1, end=130),
                    buff(debt, 'ling', 8, 3, stack=0, end=130, delete=True),
                ]
                if all_clear:
                    events.append(buff(debt, 'ling', 7, 4, stack=0, end=129, delete=True))
                for start, slot in ((5, 1), (10, 2)):
                    events += [
                        buff('2,20398,1', 'ling', slot, start, end=start+112),
                        action(start+2, {'9': 576}, caster='boss'),
                        buff('2,20398,1', 'ling', slot, start+3, stack=0, end=start+112, delete=True),
                    ]
                events.append(action(15, {'0': 10239, '13': 10239}, caster='boss'))
                model = self.replay_events({'ling', 'target', 'healer'}, events, {'ling': {'28700'}})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                # Two separate shield casts each spent 5.625 layers. After
                # both slots visibly clear, each can create exactly 5 * 40
                # fresh debt. Neither shield's fraction funds the next one.
                self.assertEqual(audit['zikuReconstructedRaw'], 400 if all_clear else 0)
                self.assertCountEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'ziku'],
                                      [(7*63, -200), (12*63, -200)] if all_clear else [])

    def test_clear_inside_one_shield_discards_the_prefix_and_keeps_later_spends(self):
        debt = '2,20399,4'
        events = [
            buff(debt, 'ling', 20, 0, target='witness', end=128),
            buff('2,20398,1', 'ling', 1, 1, end=113),
            action(3, {'9': 96}, caster='boss'),
            # The unresolved first report can refer to an earlier opening.
            # Another live slot prevents its deletion alone being an all-clear.
            buff(debt, 'ling', 7, 4, stack=1, end=132),
            buff(debt, 'ling', 8, 5, stack=0, end=133, delete=True),
            buff(debt, 'ling', 7, 9, stack=0, end=132, delete=True),
            action(14, {'9': 576}, caster='boss'),
            action(19, {'9': 576}, caster='boss'),
            buff('2,20398,1', 'ling', 1, 21, stack=0, end=113, delete=True),
            action(23, {'0': 10239, '13': 10239}, caster='boss'),
        ]
        model = self.replay_events({'ling', 'target', 'healer', 'witness'}, events, {'ling': {'28700'}})
        credits = []
        _, audit = model.raid.score(on_credit=credits.append)
        # Post-clear spending is 11.25 layers; the 96 shield points from
        # before the cut cannot complete a twelfth. Both later hits count.
        self.assertEqual(audit['zikuReconstructedRaw'], 440)
        later = [(c['time'], c['amount']) for c in credits if c['channel'] == 'ziku' and c['time'] > 9*63]
        self.assertCountEqual(later, [(14*63, -225), (19*63, -215)])

    def test_reported_excess_layers_need_one_complete_unambiguous_shield_hit(self):
        for variant in ('isolated', 'two hits', 'other shield may have taken a hit', 'transfer', 'truncated'):
            with self.subTest(variant=variant):
                receiver = 'ling' if variant == 'transfer' else 'target'
                events = []
                if variant == 'other shield may have taken a hit':
                    # A 365-point fixed shield can cover all of the first
                    # 100-point [9]. No per-aura remainder is logged.
                    events.append(buff('2,1280,2', 'other', 9, 0, target=receiver, end=144))
                events.append(buff('2,20398,1', 'ling', 1, 1, target=receiver, end=113))
                if variant in ('two hits', 'other shield may have taken a hit'):
                    events.append(action(4, {'9': 100}, target=receiver, caster='boss'))
                if variant == 'other shield may have taken a hit':
                    events.append(buff('2,1280,2', 'other', 9, 5, target=receiver,
                                       stack=0, end=144, delete=True))
                if variant == 'transfer':
                    events += [buff('2,20398,1', 'ling', 4, 2, target='other', end=114),
                               action(4, {'9': 1024}, target='other', caster='boss')]
                events.append(action(10, {'0': 9856, '13': 9856, '9': 1024}, target=receiver, caster='boss'))
                if variant != 'truncated':
                    events.append(buff('2,20398,1', 'ling', 1, 10, target=receiver,
                                       stack=0, end=113, delete=True))
                events += [buff('2,20399,4', 'ling', 2, 12, target=receiver, stack=12, end=138),
                           action(14, {'8': 480}, target=receiver)]
                talents = {'28700', '28704'} if variant == 'transfer' else {'28700'}
                model = self.replay_events({'ling', 'target', 'healer', 'other'}, events, {'ling': talents})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                if variant == 'isolated':
                    # HP estimates explain 10 layers; the actual JCL reports 12.
                    # This shield began and ended around exactly one [9].
                    # All 480 raw use that hit's 640/1024 rescue price once.
                    self.assertEqual((audit['zikuShieldLinkedRaw'], audit['zikuReconstructedRaw']), (480, 0))
                    self.assertEqual([(c['time'], c['amount'], c['points']) for c in credits if c['channel'] == 'ziku'],
                                     [(10*63, -480, -300)])
                    self.assertEqual(audit['debt'], 300)
                else:
                    self.assertLess(audit['zikuShieldLinkedRaw'], 480)
                    self.assertGreater(audit['zikuGrantCellRaw'], 0)

    def test_payment_only_deletion_cannot_assign_more_than_the_unique_shield_produced(self):
        for variant in ('deletion only', 'positive snapshot', 'positive after payments', 'previous shield',
                        'transfer', 'cap change'):
            with self.subTest(variant=variant):
                receiver = 'ling' if variant == 'transfer' else 'target'
                events = []
                if variant in ('previous shield', 'transfer'):
                    previous = 'other' if variant == 'transfer' else receiver
                    events += [buff('2,20398,1', 'ling', 3, 1, target=previous, end=113),
                               action(3, {'9': 512}, target=previous, caster='boss'),
                               buff('2,20398,1', 'ling', 3, 4, target=previous, stack=0, end=113, delete=True)]
                events += [
                    buff('2,20398,1', 'ling', 1, 7, target=receiver, end=119),
                    action(10, {'0': 9856, '13': 9856, '9': 1024}, target=receiver, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 10, target=receiver, stack=0, end=119, delete=True),
                ]
                if variant == 'cap change':
                    events.append(NS(dataType='Battle', isPlayerState=True, id=receiver,
                                     frame=11, time=11*63, hp=20480, hpMax=20480))
                if variant == 'positive snapshot':
                    events.append(buff('2,20399,4', 'ling', 2, 11, target=receiver, stack=13, end=138))
                events += [
                    action(12, {'8': 250}, target=receiver), action(13, {'8': 250}, target=receiver),
                    buff('2,20399,4', 'ling', 2, 15, target=receiver, end=138,
                         stack=1 if variant == 'positive after payments' else 0,
                         delete=variant != 'positive after payments'),
                    action(17, {'6': 1564}, target=receiver),
                    action(20, {'0': 1024, '13': 1024}, target=receiver, caster='boss'),
                ]
                talents = {'28700', '28704'} if variant == 'transfer' else {'28700'}
                model = self.replay_events({'ling', 'target', 'healer', 'other'}, events, {'ling': talents})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                nominal = audit['zikuShieldLinkedRaw'] + audit['zikuGrantCellRaw']
                if variant == 'deletion only':
                    # [8] describes all absorbed therapy. The only possible
                    # L4 shield spent 1,024 at 10,240 HP, hence at most 10*40.
                    # The excess 100 supplies the payment window at 1/2; the
                    # shield account uses the hit's distinct 832/1024 price.
                    self.assertEqual(nominal, 400)
                    self.assertEqual(audit['shield'], 832)
                    self.assertEqual(audit['ziku'], -325)
                    self.assertEqual(audit['debtByOrigin']['playerApplied'], 325)
                    self.assertEqual(audit['debtByOrigin']['unknown'], 50)
                    self.assertCountEqual([(c['time'], c['amount'], c['points']) for c in credits
                                           if c['channel'] == 'debt'],
                                          [(12*63, 250, 203.125), (13*63, 250, 171.875)])
                else:
                    self.assertEqual(nominal, 520 if variant.startswith('positive') else 500)

    def test_payment_limit_counts_all_raw_absorbs_even_when_another_shield_got_the_credit(self):
        for paid in (500, 700):
            with self.subTest(paid=paid):
                events = [
                    buff('2,1280,2', 'other', 3, 1, end=145),
                    buff('2,20398,1', 'ling', 1, 7, end=119),
                    action(8, {'9': 365}, caster='boss'),
                    buff('2,1280,2', 'other', 3, 8, stack=0, end=145, delete=True),
                    action(10, {'0': 9856, '13': 9856, '9': 1024}, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 10, stack=0, end=119, delete=True),
                    action(13, {'8': paid}),
                    buff('2,20399,4', 'ling', 2, 15, stack=0, end=138, delete=True),
                ]
                model = self.replay_events({'ling', 'target', 'healer', 'other'}, events, {'ling': {'28700'}})
                _, audit = model.raid.score()
                # The allocator credits the first hit to the earlier 365
                # shield. A hard upper bound can only use all 1,389 actually
                # absorbed: at most floor(1389 / 102.4) * 40 = 520.
                self.assertEqual(audit['zikuShieldLinkedRaw'] + audit['zikuGrantCellRaw'], min(paid, 520))

    def test_shared_estimate_cannot_charge_more_than_each_hits_jcl_absorb(self):
        for paid in (600, 700):
            with self.subTest(paid=paid):
                events = [
                    buff('2,1280,2', 'other', 3, 1, end=145),
                    buff('2,20398,1', 'ling', 1, 7, end=119),
                    action(8, {'9': 512}, caster='boss'),
                    buff('2,1280,2', 'other', 3, 8, stack=0, end=145, delete=True),
                    action(9, {'6': 512}),
                    action(10, {'0': 9856, '13': 9856, '9': 1024}, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 10, stack=0, end=119, delete=True),
                    action(12, {'8': paid}),
                    buff('2,20399,4', 'ling', 2, 13, stack=0, end=138, delete=True),
                ]
                model = self.replay_events({'ling', 'target', 'healer', 'other'}, events,
                                           {'ling': {'28700'}})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                # The first hit's 512 was split 365/147; the second hit's
                # full 1,024 was already assigned to 龙葵. Only the first
                # can explain extra layers, at its own 1/2 price. The
                # second is capped at ten layers at the rescue price 5/8.
                self.assertCountEqual([(c['time'], c['amount'], c['points']) for c in credits if c['channel'] == 'ziku'],
                                      [(8*63, -200, -100), (10*63, -400, -250)])
                self.assertAlmostEqual(audit['zikuSharedHitEstimateRaw'], 365/102.4*40)
                self.assertEqual(audit['zikuRejectedPaymentRaw'], paid-600)
                self.assertAlmostEqual(audit['debt'], 350)
                self.assertEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'debt'],
                                 [(12*63, paid)])

    def test_two_hit_payment_bound_includes_a_hit_entirely_credited_to_the_competing_shield(self):
        for paid in (600, 700):
            with self.subTest(paid=paid):
                events = [
                    # This earlier fixed shield has 1,373 capacity. It takes
                    # all 512 on the first hit and 861 on the second.
                    buff('2,11957,1', 'other', 3, 1, end=145),
                    buff('2,20398,1', 'ling', 1, 7, end=119),
                    action(8, {'9': 512}, caster='boss'),
                    action(9, {'6': 512}),
                    action(10, {'0': 9856, '13': 9856, '9': 1024}, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 11, stack=0, end=119, delete=True),
                    action(12, {'8': paid}),
                    buff('2,20399,4', 'ling', 2, 13, stack=0, end=138, delete=True),
                ]
                model = self.replay_events({'ling', 'target', 'healer', 'other'}, events,
                                           {'ling': {'28700'}})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                self.assertCountEqual([(c['time'], c['caster'], c['amount']) for c in credits
                                       if c['channel'] == 'shield'],
                                      [(8*63, 'other', 512), (10*63, 'other', 861), (10*63, 'ling', 163)])
                # These two hits are the entire physical budget: at most
                # 200+400 debt in HP units. To explain the witnessed 600,
                # both ceilings have to be reached. The first hit's own
                # price is 1/2 even though its positive 龙葵 credit was zero.
                self.assertCountEqual([(c['time'], c['amount'], c['points']) for c in credits
                                       if c['channel'] == 'ziku'],
                                      [(8*63, -200, -100), (10*63, -400, -250)])
                self.assertAlmostEqual(audit['zikuSharedHitEstimateRaw'], 1373 / 102.4 * 40)
                self.assertEqual(audit['zikuGrantCellRaw'], 0)
                self.assertEqual(audit['zikuRejectedPaymentRaw'], paid-600)
                self.assertAlmostEqual(audit['debt'], 350)
                self.assertEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'debt'],
                                 [(12*63, paid)])

    def test_decreasing_stack_reports_after_the_only_shield_broke_do_not_create_new_debt(self):
        # Actual frames relative to 1810280 in ordinary Ashina, 2026-12-01.
        # Lines 146783--150939 cover the entire observed payment sequence.
        def snapshot(frame, stacks):
            return buff('2,20399,4', 'ling', 2, frame, stack=stacks, delete=not stacks,
                        end=136 if stacks else 137)

        def pay(frame, amount):
            return action(frame, {'8': amount})

        events = [
            NS(dataType='Battle', isPlayerState=True, id='target', hp=62119, hpMax=62119, frame=0, time=0),
            buff('2,20398,1', 'ling', 1, 4, end=111),
            buff('2,20398,1', 'ling', 1, 9, stack=0, end=111, delete=True),
            action(9, {'9': 18695, '13': 15174, '0': 15174}, caster='boss'),
            pay(11, 387), pay(11, 396), snapshot(17, 27),
            pay(22, 338), snapshot(25, 26),
            pay(81, 855), snapshot(85, 23), pay(85, 854), pay(88, 855),
            snapshot(89, 20), snapshot(93, 17),
            pay(95, 438), pay(95, 449), pay(97, 2966), snapshot(101, 3),
            pay(106, 729), snapshot(107, 0),
            # Supply a single, independently priced test window for the JCL.
            action(110, {'0': 46945, '13': 46945}, caster='boss'),
        ]
        model = self.replay_events({'ling', 'target', 'healer'}, events, {'ling': {'28700'}})
        credits = []
        totals, audit = model.raid.score(on_credit=credits.append)
        # One hit produced 30 layers worth floor(62119 * 4/1024)=242 each.
        # Of the 8,267 actual [8], 1,007 cannot belong to those 30 layers.
        # The other healer still receives credit for that observed wound supply.
        rate = 18695 / (18695 + 1007)
        self.assertEqual(audit['zikuShieldLinkedRaw'], 7260)
        self.assertEqual(audit['zikuGrantCellRaw'] + audit['zikuReconstructedRaw'], 0)
        debits = [c for c in credits if c['channel'] == 'ziku']
        self.assertEqual([(c['time'], c['amount']) for c in debits], [(9*63, -7260)])
        self.assertAlmostEqual(debits[0]['points'], -7260 * rate)
        self.assertAlmostEqual(audit['shield'], 18695 * rate)
        self.assertAlmostEqual(audit['debtByOrigin']['playerApplied'], 7260 * rate)
        self.assertAlmostEqual(audit['debtByOrigin']['unknown'], 1007 * rate)
        payments = [e for e in events if e.dataType == 'Skill' and '8' in e.fullResult]
        self.assertCountEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'debt'],
                              [(p.time, p.fullResult['8']) for p in payments])
        self.assertEqual(totals['healer']['target', '"1,1,1"', 'debt'][1], len(payments))

        # The same effective 62,119 in the original recording comes from
        # absolute HP 58,199 plus 禅语's observed 70 flat increments of 56.
        # Its temporary HP window can change the price, but every debt
        # point must still use the original shield hit's actual price.
        fixed_hp = NS(dataType='Battle', isPlayerState=True, id='target', hp=58199, hpMax=58199, frame=0, time=0)
        zen = buff('2,6214,1', 'healer', 9, 1, stack=70, end=250)
        model = self.replay_events({'ling', 'target', 'healer'}, [fixed_hp, zen, *events[1:]],
                                   {'ling': {'28700'}})
        fixed_credits = []
        _, zen_audit = model.raid.score(on_credit=fixed_credits.append)
        hit_rate = zen_audit['shield'] / 18695
        self.assertEqual(zen_audit['zikuShieldLinkedRaw'], 7260)
        self.assertEqual(zen_audit['zikuGrantCellRaw'] + zen_audit['zikuReconstructedRaw'], 0)
        self.assertAlmostEqual(zen_audit['ziku'], -7260 * hit_rate)
        self.assertCountEqual([(c['time'], c['amount']) for c in fixed_credits if c['channel'] == 'debt'],
                              [(p.time, p.fullResult['8']) for p in payments])

    def test_overlapping_shields_do_not_reconstruct_past_the_first_new_two_layer_report(self):
        # Heroic Ashina 2026-12-02 22:12, target 537018367. The cast and
        # the current shield's five [9] events are lines 29018--32736. The
        # competing shield remains for one more hit after 龙葵 disappears.
        start = 40
        def hit(offset, absorb, damage=0):
            return action(start+offset, {'9': absorb, '0': damage, '13': damage}, caster='boss')
        def pay(offset, amount):
            return action(start+offset, {'8': amount})
        def report(offset, stack, slot, expiry):
            return buff('2,20399,4', 'ling', slot, start+offset, stack=stack,
                        delete=not stack, end=start+expiry)
        cast = action(start, {}, caster='ling')
        cast.id, cast.full_id = '28699', '1,28699,1'
        events = [
            NS(dataType='Battle', isPlayerState=True, id='target', hp=56599, hpMax=67130, frame=0, time=0),
            buff('2,9334,1', 'other', 3, start-31, end=start+93),
            cast, hit(3, 4387), buff('2,20398,1', 'ling', 4, start+5, end=start+112),
            hit(19, 5131), pay(23, 958), report(29, 10, 10, 147),
            hit(35, 5131), pay(40, 604), pay(40, 4230), report(41, 0, 10, 147),
            hit(51, 5131), pay(55, 243), pay(55, 250), pay(59, 958), pay(59, 846),
            buff('2,20398,1', 'ling', 4, start+67, stack=0, delete=True, end=start+112),
            hit(67, 5131), report(73, 2, 11, 195), hit(83, 2038, 3093),
            buff('2,9334,1', 'other', 3, start+83, stack=0, delete=True, end=start+93),
            pay(85, 564), report(87, 0, 11, 196),
            action(start+90, {'0': 67000, '13': 67000}, caster='boss'),
        ]
        model = self.replay_events({'ling', 'other', 'healer', 'target'}, events, {'ling': {'28700'}})
        credits = []
        _, audit = model.raid.score(on_credit=credits.append)
        # No [8] between the +64 periodic conversion, the +67 removal,
        # and the +73 report. Exactly two surviving layers were observed.
        later = [c for c in credits if c['channel'] == 'ziku' and c['time'] > (start+41)*63]
        self.assertAlmostEqual(sum(c['amount'] for c in later), -524)
        self.assertEqual(audit['zikuReconstructedRaw'], 0)
        self.assertEqual(sum(c['amount'] for c in credits if c['channel'] == 'debt' and c['time'] == (start+85)*63),
                         564)

    def test_fractional_hits_share_one_whole_layer_only_within_the_same_shield(self):
        for new_instance in (False, True):
            with self.subTest(new_instance=new_instance):
                debt = '2,20399,4'
                events = [
                    buff(debt, 'ling', 8, 1, target='witness', end=129),
                    buff(debt, 'ling', 8, 2, target='witness', stack=0, end=129, delete=True),
                    buff('2,20398,1', 'ling', 1, 3, end=115),
                    action(10, {'9': 64}, caster='boss'),
                ]
                if new_instance:
                    events += [buff('2,20398,1', 'ling', 1, 11, stack=0, end=115, delete=True),
                               buff('2,20398,1', 'ling', 2, 12, end=124)]
                slot, end = (2, 124) if new_instance else (1, 115)
                events += [
                    action(16, {'9': 64}, caster='boss'),
                    buff('2,20398,1', 'ling', slot, 20, stack=0, end=end, delete=True),
                    action(21, {'0': 10200, '13': 10200}, caster='boss'),
                    action(22, {'8': 40}),
                ]
                model = self.replay_events({'ling', 'healer', 'target', 'witness'}, events,
                                           {'ling': {'28700'}})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                # Both 64-point spends share the 64-point first window. Only
                # the second earns the additional 24-point window: rates 1/2
                # and 7/8. One game layer takes 102.4, leaving 25.6 unused.
                self.assertEqual(audit['shield'], 32 + 56)
                debits = [(e['time'], e['amount'], e['points']) for e in credits if e['channel'] == 'ziku']
                self.assertCountEqual(debits, [] if new_instance else
                                      [(10*63, -25, -12.5), (16*63, -15, -13.125)])
                self.assertEqual(audit['debt'], 0 if new_instance else 25.625)

    def test_reconstruction_needs_the_shields_lifetime_and_its_own_casters_edition(self):
        for variant in ('complete', 'truncated', 'initial', 'immune', 'different caster', 'different edition',
                        'conflicting levels'):
            with self.subTest(variant=variant):
                level = '2,71160,2' if variant == 'different edition' else '2,20399,4'
                owner = 'other' if variant == 'different caster' else 'ling'
                events = [buff(level, owner, 8, 1, target='witness', end=129)]
                if variant == 'conflicting levels':
                    events.append(buff('2,20399,3', owner, 9, 2, target='witness', end=130))
                if variant == 'immune':
                    events.append(buff('2,7913,1', 'target', 10, 2, end=160))
                events += [
                    buff('2,20398,1', 'ling', 1, 3, end=115, isInitial=variant == 'initial'),
                    action(10, {'0': 9856, '13': 9856, '9': 1024}, caster='boss'),
                ]
                if variant != 'truncated':
                    events.append(buff('2,20398,1', 'ling', 1, 10, stack=0, end=115, delete=True))
                events.append(action(12, {'8': 400}))
                model = self.replay_events({'ling', 'other', 'healer', 'target', 'witness'},
                                           events, {'ling': {'28700'}})
                _, audit = model.raid.score()
                self.assertEqual(audit['shield'], 640)
                self.assertEqual(audit['ziku'], -250 if variant == 'complete' else 0)
                self.assertEqual(audit['debt'], 250 if variant == 'complete' else 0)

    def test_cap_change_preserves_converted_debt_but_cannot_join_fractional_spends(self):
        for death in (False, True):
            with self.subTest(death=death):
                events = [
                    buff('2,20399,4', 'ling', 8, 0, target='witness', end=128),
                    buff('2,20398,1', 'ling', 1, 1, end=113),
                    action(10, {'9': 1088}, caster='boss'),
                    action(18, {}, caster='boss'),
                ]
                if death:
                    events.append(NS(dataType='Death', id='target', frame=20, time=20*63))
                events += [
                    NS(dataType='Battle', isPlayerState=True, id='target', frame=20, time=20*63,
                       hp=20480, hpMax=20480),
                    action(22, {'9': 140}, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 31, stack=0, end=113, delete=True),
                    action(32, {'8': 400}),
                ]
                model = self.replay_events({'ling', 'healer', 'target', 'witness'}, events,
                                           {'ling': {'28700'}})
                _, audit = model.raid.score()
                # At the original cap, 1088 produced ten layers at the first
                # pulse, with 64 left. After the cap changes, 140 alone is
                # under a 204.8 threshold. Only death clears the earlier debt.
                self.assertEqual(audit['zikuReconstructedRaw'], 400)
                self.assertEqual(audit['zikuRecoveredPaymentRaw'], 0 if death else 400)

    def test_hidden_debt_can_only_be_paid_after_conversion_and_before_its_own_expiry(self):
        for pay_frame, paid in ((5, False), (129, True), (135, True), (180, False)):
            with self.subTest(pay_frame=pay_frame):
                cast = action(1, {}, caster='ling')
                cast.id, cast.full_id = '28699', '1,28699,1'
                events = [
                    buff('2,20399,4', 'ling', 8, 0, target='witness', end=128),
                    cast,
                    buff('2,20398,1', 'ling', 1, 1, end=113),
                    action(2, {'9': 1024}, caster='boss'),
                    buff('2,20398,1', 'ling', 1, 10, stack=0, end=113, delete=True),
                    action(12, {'13': 10176, '0': 10176}, caster='boss'),
                    action(pay_frame, {'8': 400}),
                ]
                events.sort(key=lambda event: event.frame)
                model = self.replay_events({'ling', 'healer', 'target', 'witness'}, events,
                                           {'ling': {'28700'}})
                credits = []
                _, audit = model.raid.score(on_credit=credits.append)
                # The shield was removed before its first 16-frame periodic
                # conversion. The hit belongs to frame 2 but this debt first
                # exists at frame 10. Even an 8-second debt lives to frame 138.
                self.assertEqual(audit['zikuRecoveredPaymentRaw'], 400 if paid else 0)
                if pay_frame > 12:
                    self.assertEqual(audit['ziku'], -375)
                    self.assertEqual(audit['debt'], 375 if paid else 0)
                    self.assertEqual([(c['time'], c['points']) for c in credits if c['channel'] == 'ziku'],
                                     [(2*63, -375)])

    def test_identical_stack_reports_after_each_partial_clear_cover_new_spends_once(self):
        debt = '2,20399,4'
        events = [
            buff('2,20398,1', 'ling', 1, 3, end=115),
            action(10, {'9': 1024}, caster='boss'),
            buff(debt, 'ling', 2, 19, stack=10, end=147),
            buff(debt, 'ling', 2, 20, stack=10, end=147),
            action(21, {'8': 200}),
            action(25, {'9': 512}, caster='boss'),
            buff(debt, 'ling', 2, 35, stack=10, end=163),
            action(36, {'8': 200}),
            action(41, {'9': 512}, caster='boss'),
            buff(debt, 'ling', 2, 51, stack=10, end=179),
            action(52, {'8': 400}),
            buff('2,20398,1', 'ling', 1, 60, stack=0, delete=True, end=115),
            action(65, {'0': 10239, '13': 10239}, caster='boss'),
        ]
        model = self.replay_events({'ling', 'healer', 'target'}, events, {'ling': {'28700'}})
        credits = []
        _, audit = model.raid.score(on_credit=credits.append)
        self.assertCountEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'ziku'],
                              [(10*63, -400), (25*63, -200), (41*63, -200)])
        self.assertCountEqual([(c['time'], c['amount']) for c in credits if c['channel'] == 'debt'],
                              [(21*63, 200), (36*63, 200), (52*63, 400)])
        self.assertEqual(audit['zikuReconstructedRaw'], 0)
        self.assertAlmostEqual(audit['ziku'] + audit['debt'], 0)

    def test_matched_longkui_saved_a_lethal_hit_before_the_following_heal(self):
        # A 10,240 HP target would take 10,880 without the shield. Its 1,024
        # absorption saves 640 immediately; only the remaining 384 can compete
        # with a later heal. JCL can report the buff update before or after
        # the hit in the same frame. Both are the same observed shield spend.
        for snapshot_first in (False, True):
            for later_damage in (0, 960):
                with self.subTest(snapshot_first=snapshot_first, later_damage=later_damage):
                    adapter = JclTimingHps(None, {'ling', 'healer', 'target'}, [])
                    cast = action(1, {}, caster='ling')
                    cast.id, cast.full_id = '28699', '1,28699,1'
                    shield = buff('2,20398,1', 'ling', 1, 2, end=113)
                    damage = action(10, {'0': 9856, '13': 9856, '9': 1024}, caster='boss')
                    grant = buff('2,20399,3', 'ling', 2, 10, stack=10, end=138)
                    joined = [grant, damage] if snapshot_first else [damage, grant]
                    events = [cast, shield, *joined, action(11, {'6': 1536})]
                    if later_damage:
                        events.append(action(12, {'0': later_damage, '13': later_damage}, caster='boss'))
                    events.append(action(13, {'8': 150}))
                    events.append(buff('2,20399,3', 'ling', 2, 138, stack=0, delete=True, end=138))
                    for event in events:
                        event.dataType = 'Skill' if hasattr(event, 'fullResult') else 'Buff'
                    adapter.index_health([NS(dataType='Battle', isPlayerState=True, id='target', time=0,
                                             hpMax=10240), *events])
                    for order, event in enumerate(events, 1):
                        adapter.source_order = order
                        if event.dataType == 'Buff':
                            adapter.buff(event)
                        else:
                            adapter.skill(event, False)
                    _, audit = adapter.raid.score()
                    later_rate = later_damage / (384 + 1536)
                    shield_rate = (640 + 384 * later_rate) / 1024
                    self.assertEqual(audit['budget'], 640 + later_damage)
                    self.assertEqual(audit['ordinary'], 1536 * later_rate)
                    self.assertEqual(audit['shield'], 1024 * shield_rate)
                    self.assertEqual((audit['ziku'], audit['debt'], audit['zikuExpiry']),
                                     (-600 * shield_rate, 150 * shield_rate, 450 * shield_rate))

    def test_observed_layers_and_deferred_clear_and_refund_use_the_shield_window(self):
        # A 10,240 HP target spends 1,024 shield: ten complete 1%-of-HP layers.
        # Current PC 20399 levels 3 and 4 absorb floor(HP * 6/1024) and
        # floor(HP * 4/1024) per layer, respectively. Neither ratio is an input
        # to the rHPS scorer; the JCL supplies the shield result and buff level.
        for level, capacity in ((3, 600), (4, 400)):
            for final_hit, expected_rate in ((5288, .5), (4264, .25), (9384, 1.5), (2000, 0)):
                with self.subTest(level=level, final_hit=final_hit):
                    adapter = JclTimingHps(None, {'ling', 'healer', 'target'}, [])
                    adapter.index_health([NS(dataType='Battle', isPlayerState=True,
                                             id='target', time=0, hpMax=10240)])
                    adapter.buff(buff('2,20398,1', 'ling', 'shield', 1))
                    adapter.skill(action(2, {'0': 5976, '9': 1024, '13': 5976}, caster='boss'), False)
                    skill = f'2,20399,{level}'
                    adapter.buff(buff(skill, 'ling', 'debt', 3, stack=10, end=131))
                    adapter.skill(action(4, {'6': 3072}), False)
                    adapter.skill(action(5, {'0': final_hit, '13': final_hit}, caster='boss'), False)
                    # Both settlement events land AFTER the last damage. One
                    # quarter is paid by a healer, the unspent balance expires.
                    paid = capacity // 4
                    adapter.skill(action(6, {'8': paid}), False)
                    adapter.buff(buff(skill, 'ling', 'debt', 131, stack=0, delete=True, end=131))
                    self.assertEqual(adapter.audit['zikuCharged'], paid)
                    recorded = []
                    totals, audit = adapter.raid.score(on_credit=recorded.append)
                    # Gross 7,000 opens the cell; positive supply is exactly
                    # 1,024 shield + 3,072 healing. The signed account neither
                    # supplies another physical wound nor consumes its budget.
                    self.assertEqual(audit['budget'], max(7000 + final_hit - 10240, 0))
                    expected = {
                        ('ling', 'shield', 2): (1024, 1024 * expected_rate),
                        ('healer', 'ordinary', 4): (3072, 3072 * expected_rate),
                        ('ling', 'ziku', 2): (-capacity, -capacity * expected_rate),
                        ('healer', 'debt', 6): (paid, paid * expected_rate),
                        ('ling', 'zikuExpiry', 131): (capacity - paid, (capacity - paid) * expected_rate),
                    }
                    nonzero = [event for event in recorded if event['points']]
                    entries = {(e['caster'], e['channel'], e['time'] // 63): (e['amount'], e['points'])
                               for e in nonzero}
                    self.assertEqual(entries, {key: row for key, row in expected.items() if row[1]})
                    self.assertEqual(len(entries), len(nonzero))
                    self.assertEqual(audit['ziku'] + audit['debt'] + audit['zikuExpiry'], 0)
                    self.assertEqual(sum(s[0] for rows in totals.values() for s in rows.values()), audit['budget'])

    def test_rescue_on_the_hit_precedes_a_new_cost_and_an_ordinary_heal(self):
        for following_hit in (0, 4000):
            with self.subTest(following_hit=following_hit):
                adapter = JclTimingHps(None, {'ling', 'tank', 'ward', 'healer', 'target'}, [])
                adapter.index_health([NS(dataType='Battle', isPlayerState=True,
                                         id='target', time=0, hpMax=10000)])
                raid = adapter.raid
                # The first 5,000 of the 10,000 prevented saves the target
                # immediately. The two generic sources split it equally.
                raid.hit(63, 'target', 10000, 5000, 15000,
                         {('ward', 'generic shield'): 5000}, {('tank', 'generic reduction'): 5000})
                adapter.buff(buff('2,20399,4', 'ling', 'debt', 2, stack=4, end=130))
                adapter.skill(action(3, {'6': 3000}), False)
                if following_hit:
                    raid.hit(4 * 63, 'target', 10000, following_hit, following_hit, {}, {})
                adapter.skill(action(5, {'8': 156}), False)
                totals, audit = raid.score()
                # The later window can use the 5,000 residual protection and
                # 3,000 post-hit healing. Neither the heal nor the new four-layer
                # cost existed when the target survived the original hit.
                later_rate = following_hit / 8000
                defense = 2500 + 2500 * later_rate
                self.assertEqual(audit['budget'], 5000 + following_hit)
                self.assertEqual(totals['ward']['target', 'generic shield', 'shield'][0], defense)
                self.assertEqual(totals['tank']['target', 'generic reduction', 'mitigation'][0], defense)
                self.assertEqual(audit['ordinary'], 3000 * later_rate)
                self.assertEqual((audit['ziku'], audit['debt']), (-156 * later_rate, 156 * later_rate))

    def test_one_heal_clears_two_differently_priced_grants_in_the_same_slot(self):
        adapter = JclTimingHps(None, {'ling', 'ward', 'healer', 'target'}, [])
        hp = 10240
        adapter.index_health([NS(dataType='Battle', isPlayerState=True, id='target', time=0, hpMax=hp)])
        raid = adapter.raid
        skill = '2,20399,4'

        def hit(frame):
            raid.hit(frame * 63, 'target', hp, 0, hp, {'ward': hp}, {})

        hit(1)
        adapter.buff(buff(skill, 'ling', '1', 2, stack=1, end=132))
        hit(3)
        adapter.buff(buff(skill, 'ling', '1', 4, stack=2, end=132))
        adapter.skill(action(5, {'6': hp}), False)
        hit(6)
        adapter.skill(action(7, {'8': 60}), False)
        adapter.buff(buff(skill, 'ling', '1', 132, stack=0, delete=True, end=132))
        credits = []
        _, audit = raid.score(on_credit=credits.append)
        # Each adjacent pair opens one full bar of budget. The first 40-point
        # grant is priced at 1; the second at 1/2. One observed 60-point heal
        # clears 40 from the first and 20 from the second, followed by a 20 refund.
        self.assertEqual(audit['budget'], 2 * hp)
        self.assertEqual((audit['ziku'], audit['debt'], audit['zikuExpiry']), (-60, 50, 10))
        self.assertCountEqual([(c['time'], c['points']) for c in credits if c['channel'] == 'ziku'],
                              [(2 * 63, -40), (4 * 63, -20)])
        payments = [c for c in credits if c['channel'] == 'debt']
        self.assertEqual({(c['time'], c['caster']) for c in payments}, {(7 * 63, 'healer')})
        self.assertEqual(sum(c['amount'] for c in payments), 60)
        self.assertEqual([(c['time'], c['points']) for c in credits if c['channel'] == 'zikuExpiry'],
                         [(132 * 63, 10)])

    def test_one_layer_snapshot_can_be_backed_by_two_differently_priced_hits(self):
        model = JclTimingHps(None, {'ling', 'healer', 'target'}, [])
        model.health_snapshots['target'] = [(0, 0, 10240)]
        model.buff(buff('2,20398,1', 'ling', 1, 1, end=113))
        model.skill(action(2, {'0': 9984, '13': 9984, '9': 512}, caster='boss'), False)
        model.skill(action(3, {'6': 768}), False)
        model.skill(action(4, {'9': 512, '13': 0}, caster='boss'), False)
        model.buff(buff('2,20399,3', 'ling', 2, 5, stack=10, end=133))
        model.skill(action(6, {'8': 600}), False)
        _, audit = model.raid.score()
        # First hit: rescue 256, then 256 residual shield + 768 heal
        # split the 512-point later window. The second hit's own 512 shield
        # has no following window. So 1,024 raw protection earned 384 points.
        self.assertEqual((audit['shield'], audit['ordinary'], audit['budget']), (384, 384, 768))
        self.assertEqual((audit['ziku'], audit['debt']), (-600 * 384 / 1024, 600 * 384 / 1024))

    def test_unmatched_grant_uses_the_same_signed_window_as_ordinary_healing(self):
        adapter = JclTimingHps(None, {'ling', 'healer', 'target'}, [])
        hp = 10240
        adapter.index_health([NS(dataType='Battle', isPlayerState=True, id='target', time=0, hpMax=hp)])
        raid = adapter.raid
        raid.hit(63, 'target', hp, 7000, 7000, {}, {})
        adapter.skill(action(2, {'6': 3072}), False)
        raid.window_debit(3 * 63, 'target', 'target', 'directHpLoss', HpLossEvent('direct', 1024), 1024)
        raid.window_debit(4 * 63, 'target', 'ling', 'maxHpLoss', HpLossEvent('ceiling', 80), 80)
        adapter.buff(buff('2,20399,4', 'ling', '1', 5))
        raid.hit(6 * 63, 'target', hp, 4520, 4520, {}, {})
        adapter.skill(action(7, {'8': 40}), False)
        windows = []
        _, audit = raid.score(on_window=windows.append)
        # W = 7,000 + 4,520 - 10,240 = 1,280. With P=3,072 and
        # direct loss D=1,024, the harmonic overlap is 1,536 and
        # E=hypot(2,048,1,536)=2,560. Neither the HP ceiling cut nor
        # the 40-point therapy debt is a second direct loss in E.
        self.assertEqual([(w['budget'], w['denominator']) for w in windows], [(1280, 2560)])
        self.assertEqual((audit['ordinary'], audit['directHpLoss'], audit['maxHpLoss']),
                         (1536, -512, -40))
        self.assertEqual((audit['ziku'], audit['debt']), (-20, 20))

    def test_transferred_layers_require_one_live_shield_and_use_the_receivers_hp(self):
        # These recipients have different maximum health. Eight layers on
        # the shield target cost 8*60, two on the caster cost 2*120. An
        # actual 1,024 shield spend is enough for ten layers in the first
        # recipient's HP units, and the original rescue gives a 5/8 price.
        for variant in ('confirmed', 'no talent evidence', 'source died', 'phase changed', 'two shields'):
            with self.subTest(variant=variant):
                model = JclTimingHps(None, {'ling', 'healer', 'target', 'second'}, [])
                for name, hp in (('target', 10240), ('second', 10240), ('ling', 20480)):
                    model.health_snapshots[name] = [(0, 0, hp)]
                if variant != 'no talent evidence':
                    model.longkui_talents['ling'] = {'28704'}
                for name in (('target', 'second') if variant == 'two shields' else ('target',)):
                    model.buff(buff('2,20398,1', 'ling', 1, 1, target=name))
                    model.skill(action(2, {'0': 9856, '13': 9856, '9': 1024}, target=name, caster='boss'), False)
                model.buff(buff('2,20399,3', 'ling', 2, 3, stack=8, end=131))
                if variant == 'source died':
                    model.death('target')
                elif variant == 'phase changed':
                    model.bad_periods = [(4 * 63, 1), (5 * 63, 0)]
                    model.skill(action(4, {}, caster='boss'), False)
                model.buff(buff('2,20399,3', 'ling', 3, 6, target='ling', stack=2, end=134))
                model.skill(action(7, {'8': 240}, target='ling'), False)
                all_totals, first_audit = model.raid.score()
                expected = 150 if variant == 'confirmed' else 0
                # No independent lethal window on the caster: ambiguous or
                # expired source evidence cannot borrow a teammate's price.
                def values(totals):
                    return (totals['ling'].get(('ling', '2,20399,3', 'ziku'), [0])[0],
                            totals['healer'].get(('ling', '"1,1,1"', 'debt'), [0])[0])
                self.assertEqual(values(all_totals), (-expected, expected))
                # A sword-bearer view needs the source's hit price, but only
                # the debt target's contributions, counts and physical budget.
                credits, windows = [], []
                local, detail = model.raid.score(only_target='ling', on_credit=credits.append,
                                                 on_window=windows.append)
                rows = {(owner, key): row for owner, skills in local.items() for key, row in skills.items()}
                filtered = {(owner, key): row for owner, skills in all_totals.items()
                            for key, row in skills.items() if key[0] == 'ling'}
                self.assertEqual(rows, filtered)
                self.assertEqual((detail['ziku'], detail['debt']), (-expected, expected))
                self.assertEqual((detail['shield'], detail['budget'], detail['physicalWindows']), (0, 0, 0))
                self.assertTrue(all(c['target'] == 'ling' for c in credits))
                self.assertEqual(windows, [])
                if expected:
                    self.assertEqual(detail['zikuShieldLinkedRaw'], 240)
                self.assertEqual(model.raid.score()[1], first_audit)

    def test_same_frame_transfer_cannot_consume_another_targets_confirmed_layers(self):
        results = []
        for transfer_first in (False, True):
            with self.subTest(transfer_first=transfer_first):
                model = JclTimingHps(None, {'ling', 'healer', 'target', 'second'}, [])
                model.longkui_talents['ling'] = {'28704'}
                for target, hp in (('target', 10240), ('second', 10240), ('ling', 20480)):
                    model.health_snapshots[target] = [(0, 0, hp)]
                for slot, target in enumerate(('target', 'second'), 1):
                    model.buff(buff('2,20398,1', 'ling', slot, 1, target=target))
                for target in ('target', 'second'):
                    model.skill(action(2, {'0': 9856, '13': 9856, '9': 1024},
                                       target=target, caster='boss'), False)
                # Each shield generated ten layers. The talent sent eight to
                # each recipient and combined the two pairs on the caster.
                grants = [buff('2,20399,3', 'ling', slot, 3, target=target, stack=8, end=131)
                          for slot, target in enumerate(('target', 'second'), 3)]
                transfer = buff('2,20399,3', 'ling', 5, 3, target='ling', stack=4, end=131)
                for event in ([transfer] + grants if transfer_first else grants + [transfer]):
                    model.buff(event)
                for target in ('target', 'second', 'ling'):
                    model.skill(action(4, {'8': 480}, target=target), False)
                totals, audit = model.raid.score()
                results.append((audit['ziku'], audit['debt'], audit['zikuShieldLinkedRaw']))
                for target in ('target', 'second'):
                    # Each directly located grant costs 8 * 60 at 640/1024,
                    # even when the caster's transfer arrived first in the JCL.
                    self.assertEqual(totals['ling'][target, '2,20399,3', 'ziku'][0], -300)
                    self.assertEqual(totals['healer'][target, '"1,1,1"', 'debt'][0], 300)
        self.assertEqual(results[0], results[1])

    def test_one_boosted_absorbed_heal_spanning_initial_and_new_layers_counts_once(self):
        for packet_count in (1, 2):
            with self.subTest(packet_count=packet_count):
                hp = 102400
                model = JclTimingHps(None, {'ling', 'healer', 'booster', 'target'}, [])
                model.health_snapshots['target'] = [(0, 0, hp)]
                model.buff(buff('2,20399,1', 'ling', 1, 1, stack=1, end=129, isInitial=True))
                def hit(frame):
                    model.raid.hit(frame * 63, 'target', hp, 0, hp, {'ward': hp}, {})
                hit(2)
                model.buff(buff('2,20399,1', 'ling', 1, 3, stack=3, end=131))
                hit(4)
                model.buff(buff('2,31886,1', 'booster', 3, 4))
                model.raid.pay(4 * 63, 'target', 'another', 'ordinary', 'heal', hp - 100 * packet_count)
                for _ in range(packet_count):
                    # Distinct JCL Skills can share caster, skill, target and millisecond.
                    model.skill(action(5, {'6': 100, '8': 1129}), False)
                hit(6)
                events = []
                totals, audit = model.raid.score(on_credit=events.append)
                # New layers are priced in the first window at one. The initial
                # 1,000 has only the payment window, whose price is one half.
                gross_debt_points = 1129 * packet_count - 500
                debt_boost = gross_debt_points * 105 / 1129
                self.assertEqual(audit['ziku'], -2000)
                self.assertAlmostEqual(audit['healBoostByChannel']['debt'], debt_boost)
                self.assertAlmostEqual(audit['healBoostByChannel']['ordinary'], 50 * packet_count)
                self.assertAlmostEqual(audit['debtByOrigin']['playerApplied'], gross_debt_points - debt_boost)
                healer_points, healer_count = totals['healer']['target', '"1,1,1"', 'debt']
                self.assertAlmostEqual(healer_points, gross_debt_points - debt_boost)
                self.assertEqual(healer_count, packet_count)
                self.assertEqual(totals['booster']['target', '2,31886,1', 'healBoost'][1], 2 * packet_count)
                payment_events = [event for event in events if event['time'] == 5 * 63]
                self.assertCountEqual([e['amount'] for e in payment_events if e['channel'] == 'debt'],
                                      [1024] * packet_count)
                self.assertCountEqual([e['amount'] for e in payment_events if e['channel'] == 'healBoost'],
                                      [100, 105] * packet_count)
