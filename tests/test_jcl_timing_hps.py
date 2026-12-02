import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from replayer import Name
from replayer.JclTimingHps import JclTimingHps


def buff(full_id, source, slot, frame=1, **changes):
    _, skill, level = full_id.split(',')
    data = dict(full_id=full_id, id=skill, level=int(level), caster=source, target='target',
                time=frame*63, frame=frame, instanceID=slot, isValid=True, end=100,
                stack=1, delete=False)
    return NS(**dict(data, **changes))


def action(frame, result, target='target', caster='healer'):
    return NS(time=frame*63, frame=frame, target=target, caster=caster, fullResult=result,
              damage=sum(int(result.get(str(i), 0)) for i in range(5)),
              heal=int(result.get('6', 0)), effect=0, id='1', full_id='"1,1,1"')


class JclTimingHpsTests(unittest.TestCase):
    def setUp(self):
        self.scorer = Mock()
        self.adapter = JclTimingHps(self.scorer, {'healer','other','target'}, [], {'pet': 'healer'})

    def test_kumu_is_a_wound_and_two_distinct_grants_bound_a_pressure_window(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        def update(frame, stack, **fields):
            self.adapter.buff(buff('2,20554,1', 'healer', '1', frame, stack=stack, **fields))
        update(1, 2)
        update(2, 2, end=110)
        update(3, 1, end=110)
        self.adapter.skill(action(4, {'8': 60}, caster='other'), False)
        update(5, 0, delete=True)
        self.adapter.skill(action(6, {'8': 30}, caster='other'), False)
        update(7, 1)
        self.assertEqual(self.scorer.absorb.call_count, 2)
        first = self.scorer.absorb.call_args_list[0].args[2]
        self.assertEqual((first.capacity, first.amount), (49160, 10240))
        self.assertEqual(self.adapter.audit['absorbPressureByBuff']['2,20554,1'],
                         dict(grants=2, layers=3, estimatedAmount=20480, unknownGrants=0))
        self.scorer.hit.assert_not_called()
        totals, audit = self.adapter.raid.score()
        self.assertNotIn('healer', totals)
        # Two one-bar openings create one bar of budget. Actual therapy in between,
        # including a later [8] of unknown source, supplies that window once.
        self.assertEqual((audit['debt'], audit['ziku'], audit['physicalBudget']), (10240, 0, 0))
        self.assertEqual(totals['other']['target', '"1,1,1"', 'debt'], [10240, 2])
        self.assertEqual(self.adapter.audit['hits'], 0)

    def test_missing_hp_backfills_only_a_known_grant_and_stays_target_local(self):
        self.adapter.buff(buff('2,20554,1', 'healer', '1', 1, isInitial=True))
        self.adapter.skill(action(2, {'8': 40}), False)
        self.scorer.absorb.assert_not_called()
        self.adapter.buff(buff('2,20554,1', 'healer', '1', 3, stack=0, delete=True))
        self.adapter.buff(buff('2,20554,1', 'healer', '1', 4, end=9))
        opening = self.adapter.debts['target']['1']['pressureOpening']
        self.assertEqual(opening.amount, 0)
        self.adapter.skill(action(5, {'8': 70}, target='other'), False)
        self.adapter.skill(action(6, {'8': 25}), False)
        self.adapter.skill(action(9, {'8': 80}), False)
        self.assertEqual(opening.amount, 25)
        self.assertEqual(self.adapter.audit['absorbPressureFromPayments'], 25)
        self.scorer.absorb.assert_not_called()
        self.scorer.settle_debt.assert_called_once_with(378, 'target', 'healer', 25, '"1,1,1"')
        _, audit = self.adapter.raid.score()
        self.assertEqual((audit['ordinary'], audit['debt'], audit['ziku']), (0, 25, 0))

    def test_wu_ziku_is_a_cost_but_similarly_named_shields_do_not_open_pressure(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        for name in ('2,70546,1', '2,21953,1', '2,71225,1'):
            self.adapter.buff(buff(name, 'healer', name, 1))
        self.scorer.absorb.assert_not_called()
        self.adapter.buff(buff('2,71160,1', 'healer', '1', 2))
        self.adapter.skill(action(3, {'8': 30}, caster='other'), False)
        _, audit = self.adapter.raid.score()
        self.assertEqual((audit['debt'], audit['ziku'], audit['budget']), (0, 0, 0))
        self.assertEqual(self.adapter.audit['zikuCharged'], 30)
        self.scorer.absorb.assert_not_called()
        self.assertEqual(self.scorer.ziku.call_args.args[2].pressure.capacity, 50)

    def test_reduction_after_excluded_gap_does_not_reopen_pressure(self):
        self.adapter.bad_periods = [(100, 1), (200, 0)]
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        for skill in ('2,20554,1', '2,20399,1'):
            self.adapter.buff(buff(skill, 'healer', skill, 1, stack=2))
        self.adapter.buff(buff('2,20554,1', 'healer', '2,20554,1', 4, stack=1))
        self.adapter.skill(action(5, {'8': 8}, caster='other'), False)
        self.assertEqual((self.scorer.absorb.call_count, self.adapter.audit['zikuCharged']), (1, 0))
        _, audit = self.adapter.raid.score()
        # The two-layer raw cost preceded the gap; no scoreable window covered it.
        self.assertEqual((audit['ziku'], audit['debt'], audit['budget']), (0, 0, 0))
        self.assertEqual(self.scorer.ziku.call_args.args[2].pressure.capacity, 200)

    def test_consumed_shield_same_frame_school_and_pet_owner(self):
        physical = next(k for k,v in Name.RESTRICTED_SHIELD_SCHOOLS.items() if v == ('Physics',))
        self.adapter.buff(buff(physical, 'other', '1'))
        self.adapter.buff(buff('2,9334,1', 'pet', '2'))
        self.adapter.buff(buff('2,9334,1', 'pet', '2', frame=2, stack=0, delete=True))
        self.adapter.skill(action(2, {'1': 10, '9': 40, '13': 10}), False)
        self.scorer.hit.assert_called_with(126, 'target', 50, {('healer', '2,9334,1'):40}, {})
        self.adapter.skill(action(3, {'1': 10, '9': 40, '13': 10}), False)
        self.scorer.hit.assert_called_with(189, 'target', 50, {}, {})
        self.assertEqual(self.adapter.audit['shieldUnknown'], 40)

    def test_fully_absorbed_jcl_hit_opens_rhps_window_at_pre_mitigation_damage(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 100)]
        self.adapter.buff(buff('2,9334,1', 'healer', 'shield'))
        self.adapter.buff(buff('2,33086,50', 'other', 'mitigation'))
        self.adapter.skill(action(2, {'9': 30, '13': 0}, caster='boss'), False)
        self.adapter.skill(action(3, {'6': 60, '14': 0}), False)
        self.adapter.skill(action(4, {'0': 30, '13': 30}, caster='boss'), False)
        windows = []
        totals, audit = self.adapter.raid.score(on_window=windows.append)
        self.assertEqual([(w['budget'], w['supply']) for w in windows], [(20, 120)])
        self.assertEqual(totals['healer']['target', '2,9334,1', 'shield'], [5, 1])
        self.assertEqual(totals['other']['target', '2,33086,50', 'mitigation'], [5, 1])
        self.assertEqual((audit['ordinary'], audit['unclaimed']), (10, 0))

    def test_overcap_rescue_requires_consistent_hit_evidence_and_keeps_thps_capped(self):
        for damage, expected_budget in (({'0': 90, '13': 90, '9': 60}, 50),
                                        ({'9': 150}, 50),
                                        ({'0': 90, '13': 20, '9': 60}, 0),
                                        ({'0': 90, '9': 60}, 0),
                                        ({'13': 90, '9': 60}, 0),
                                        ({'0': 120, '13': 100, '9': 60}, 0)):
            with self.subTest(damage=damage):
                adapter = JclTimingHps(self.scorer, {'target', 'healer'}, [])
                adapter.health_snapshots['target'] = [(0, 0, 100)]
                adapter.buff(buff('2,9334,1', 'healer', 'shield'))
                adapter.skill(action(2, damage, caster='boss'), False)
                adapter.skill(action(3, {'6': 1000}), False)
                _, audit = adapter.raid.score()
                self.assertEqual((audit['budget'], audit['shield'], audit['ordinary']),
                                 (expected_budget, expected_budget, 0))
                self.assertEqual(self.scorer.hit.call_args.args[2], 100)

    def test_shared_mitigation_uses_strongest_and_last_effective_tie(self):
        for slot in range(8):
            self.adapter.buff(buff('2,33086,55', 'healer', slot+1))
        self.adapter.buff(buff('2,33086,50', 'target', 10))
        self.adapter.buff(buff('2,31981,1', 'other', 11))
        self.adapter.skill(action(2, {'1': 8688, '13': 8688}), False)
        gross, _, prevented = self.scorer.hit.call_args.args[2:]
        self.assertAlmostEqual(gross, 8688*1024/410)
        self.assertAlmostEqual(prevented['healer', '2,33086,55'], 8688*563/410)
        self.assertAlmostEqual(prevented['other', '2,31981,1'], 8688*51/410)
        self.adapter.buff(buff('2,33086,55', 'target', 10))
        self.adapter.skill(action(3, {'1': 8688, '13': 8688}), False)
        gross2, _, prevented = self.scorer.hit.call_args.args[2:]
        self.assertEqual(gross2, gross)
        self.assertEqual(set(prevented), {('other', '2,31981,1'), ('target', '2,33086,55')})
        self.assertAlmostEqual(prevented['target', '2,33086,55'], 8688*563/410)
        self.assertAlmostEqual(self.adapter.audit['mitigationUnattributed'], 0)

    def test_absorbed_therapy_without_hp_heal_and_life_steal(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        self.adapter.buff(buff('2,20554,1', 'boss', '3'))
        self.adapter.skill(action(2, {'8': 2710}), False)
        self.scorer.heal.assert_called_once_with(126, 'target', 'healer', 2710, '"1,1,1"', channel="debt")
        self.scorer.debt.assert_not_called()
        self.adapter.skill(action(3, {'8': 8583, '6': 3892, '14': 120}), False)
        self.scorer.heal_packet.assert_called_once_with(189, 'target', 'healer',
                ((3892, '"1,1,1"', 'ordinary'), (8583, '"1,1,1"', 'debt')))
        self.adapter.skill(action(4, {'7': 25}, target='boss'), False)
        self.scorer.heal.assert_called_with(252, 'healer', 'healer', 25, '3,"1,1,1"')
        self.assertEqual(self.adapter.audit['debtObserved'], 2710+8583)

    def test_shield_ambiguity_and_exclusion_reset_without_event_in_gap(self):
        self.adapter.bad_periods = [(120,1),(200,0)]
        self.adapter.buff(buff('2,9334,1', 'healer', '1'))
        self.adapter.buff(buff('2,9334,1', 'other', '2'))
        self.adapter.skill(action(1, {'9': 90}), False)
        self.scorer.hit.assert_called_with(63, 'target', 90, {}, {})
        self.assertEqual(self.adapter.audit['shieldAmbiguous'],90)
        self.adapter.skill(action(4, {'6': 10}), False)
        self.scorer.reset.assert_called_once_with()
        self.adapter.death('target')
        self.scorer.reset.assert_called_with('target')
        self.assertNotIn('target', self.adapter.shields)

    def test_no_real_health_snapshot_falls_back_to_actual_damage(self):
        self.adapter.buff(buff('2,33086,55', 'healer', '1'))
        self.adapter.skill(action(2, {'0': 999999999, '13': 66921}), False)
        gross, _, prevented = self.scorer.hit.call_args.args[2:]
        self.assertAlmostEqual(gross, 66921*1024/(1024-563))
        self.assertAlmostEqual(prevented['healer', '2,33086,55'], gross-66921)
        self.adapter.skill(action(3, {'0': 93881834, '13': 0}), False)
        self.adapter.skill(action(4, {'0': 100}), False)
        self.assertEqual(self.scorer.hit.call_count, 1)
        self.assertEqual(self.adapter.audit['netDamage'], 66921)
        self.assertEqual(self.adapter.audit['healthMissingHits'], 3)
        self.assertEqual(self.adapter.audit['missingEffectiveDamageHits'], 1)

    def test_health_cap_time_order_fallback_and_real_changes(self):
        def snapshot(time, cap, player=True):
            return NS(time=time, dataType="Battle", id="target", isPlayerState=player, hpMax=cap)
        self.adapter.index_health([snapshot(5,255), snapshot(10,0), snapshot(11,10,False),
                                   snapshot(900,300), snapshot(126,100), snapshot(126,150)])
        self.assertEqual(self.adapter.health_at('target', 126, 3), (100, 'healthLookaheadHits'))
        self.assertEqual(self.adapter.health_at('target', 126, 4), (100, 'healthKnownHits'))
        self.assertEqual(self.adapter.health_at('target', 126, 5), (150, 'healthKnownHits'))
        self.assertEqual(self.adapter.health_at('target', 1000, 10), (300, 'healthKnownHits'))
        self.adapter.buff(buff('2,9334,1', 'healer', '1'))
        self.adapter.buff(buff('2,33086,55', 'other', '2'))
        self.adapter.source_order = 4
        self.adapter.skill(action(2, {'0': 999999999, '9': 10, '13': 0}), False)
        self.scorer.hit.assert_called_with(126, 'target', 100, {}, {})
        self.assertEqual(self.adapter.audit['cappedHits'], 1)
        self.assertEqual(self.adapter.audit['nominalOverCap'], 999999999-100)
        self.assertEqual(self.adapter.audit['shieldOverCap'], 10)
        self.assertEqual(self.adapter.audit['mitigationEstimated'], self.adapter.audit['mitigationOverCap'])

    def test_cap_reserves_shield_then_proportional_mitigation(self):
        self.adapter.index_health([NS(time=1,dataType='Battle',isPlayerState=True,id='target',hpMax=100)])
        self.adapter.buff(buff('2,9334,1', 'healer', '1'))
        self.adapter.buff(buff('2,33086,55', 'other', '2'))
        self.adapter.buff(buff('2,31981,1', 'healer', '3'))
        self.adapter.skill(action(2, {'1': 70, '9': 20, '13': 10}), False)
        gross, shields, mitigations = self.scorer.hit.call_args.args[2:]
        self.assertEqual(gross, 100)
        self.assertEqual(shields, {('healer', '2,9334,1'):20})
        self.assertAlmostEqual(sum(mitigations.values()),10)
        self.assertAlmostEqual(mitigations['other', '2,33086,55']/mitigations['healer', '2,31981,1'],563/51)
        self.assertEqual(self.adapter.audit['shieldAttributedEligible'], 20)
        self.assertAlmostEqual(self.adapter.audit['mitigationAttributedEligible'], 10)
        self.adapter.skill(action(3, {'1': 90, '9': 20, '13': 0}), False)
        self.scorer.hit.assert_called_with(189, 'target', 100, {('healer', '2,9334,1'):10}, {})
        self.assertEqual(self.adapter.audit['shieldOverCap'], 10)

    def test_debt_20399_creator_is_the_buff_source_not_necessarily_the_recipient(self):
        self.adapter.buff(buff('2,20399,4', 'pet', '15', isInitial=True))
        self.adapter.skill(action(2, {'8': 3892}), False)
        self.scorer.settle_debt.assert_called_once_with(126, 'target', 'healer', 3892, '"1,1,1"')
        self.adapter.skill(action(3, {'8': 2710}, caster='other'), False)
        self.assertEqual(self.adapter.audit['debt20399Identified'], 6602)
        self.assertEqual(self.adapter.audit['debt20399PaidByCreator'], 3892)
        self.assertEqual(self.adapter.audit['debt20399PaidByOther'], 2710)
        self.assertEqual(self.adapter.audit['debt20399SourceUnknown'], 0)

    def test_unconfirmed_ziku_excess_and_hp_heal_share_the_physical_wound(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        self.adapter.skill(action(1, {'0': 6000, '13': 6000}), False)
        self.adapter.buff(buff('2,20399,1', 'other', '1', 2))
        self.adapter.skill(action(3, {'8': 160, '6': 40}), False)
        self.adapter.skill(action(4, {'0': 6000, '13': 6000}), False)
        self.scorer.settle_debt.assert_called_once_with(189, 'target', 'healer', 100, '"1,1,1"')
        self.scorer.heal_packet.assert_called_once_with(189, 'target', 'healer', (
            (40, '"1,1,1"', 'ordinary'), (60, '"1,1,1"', 'debt')))
        _, audit = self.adapter.raid.score()
        # 40 HP and 60 unassigned absorption share the 1,760 budget. The 100
        # known cost/clear use that same 17.6-point price and cancel each other.
        self.assertEqual(audit['ordinary'], 704)
        self.assertAlmostEqual(audit['debt'], 2816)
        self.assertAlmostEqual(audit['ziku'], -1760)
        self.assertAlmostEqual(audit['debtByOrigin']['playerApplied'], 1760)
        self.assertEqual(audit['debtByOrigin']['unknown'], 1056)
        self.assertEqual(audit['debtByOrigin']['nonPlayerApplied'], 0)
        self.assertEqual(self.adapter.audit['debt20399Identified'], 100)

    def test_kumu_overlap_preserves_only_later_provable_ziku_settlement(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        self.adapter.buff(buff('2,20399,1', 'other', '1', 1))
        self.adapter.buff(buff('2,20554,1', 'boss', '2', 2))
        self.adapter.skill(action(3, {'8': 40}), False)
        self.adapter.buff(buff('2,20554,1', 'boss', '2', 4, stack=0, delete=True))
        self.adapter.skill(action(5, {'8': 120}), False)
        # The first 40 could have paid either grant. At least 60 of the later
        # payment is within 自苦's 100 capacity under either possibility.
        self.scorer.settle_debt.assert_called_once_with(315, 'target', 'healer', 60, '"1,1,1"')
        self.assertEqual([call.args[3] for call in self.scorer.heal.call_args_list], [40, 60])
        _, audit = self.adapter.raid.score()
        self.assertEqual((audit['debt'], audit['ziku'], audit['budget']), (0, 0, 0))
        self.assertEqual(self.adapter.audit['debtObserved'], 160)
        self.assertEqual(self.adapter.audit['debt20399Identified'], 60)

    def test_absorb_grants_use_the_same_current_maximum_as_physical_hits(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 1024)]
        self.adapter.temporary.cap['target'] = 2048
        self.adapter.buff(buff('2,20399,1', 'other', '1', 1))
        self.adapter.buff(buff('2,20554,1', 'boss', '2', 2))
        self.assertEqual(self.scorer.ziku.call_args.args[2].pressure.capacity, 20)
        self.assertEqual(self.scorer.absorb.call_args.args[2].amount, 2048)

    def test_two_live_ziku_owners_prove_the_debt_type_within_their_combined_balance(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 10240)]
        self.adapter.buff(buff('2,20399,1', 'other', '1', 1))
        self.adapter.buff(buff('2,20399,1', 'healer', '2', 2))
        self.adapter.skill(action(3, {'8': 250}), False)
        self.scorer.settle_debt.assert_called_once_with(189, 'target', 'healer', 200, '"1,1,1"')
        self.scorer.heal.assert_called_once_with(189, 'target', 'healer', 50, '"1,1,1"', channel='debt')
        _, audit = self.adapter.raid.score()
        self.assertEqual((audit['debt'], audit['ziku'], audit['budget']), (0, 0, 0))
        self.assertEqual(self.adapter.audit['debt20399SourceUnknown'], 200)

    def test_baiye_coverage_does_not_grant_an_unobserved_transfer(self):
        self.adapter.buff(buff('2,22691,1', 'pet', '16'))
        self.adapter.skill(action(2, {'0': 3340, '13': 3340}), False)
        self.scorer.hit.assert_called_once_with(126,'target',3340,{}, {})
        self.assertEqual(self.adapter.audit['baiyeCoveredHits'], 1)

    def test_common_child_resolves_same_frame_parent_without_requiring_row_order(self):
        parent = buff('2,122,7', 'healer', '11')
        parent.dataType = 'Buff'
        child = buff('2,33086,55', 'healer', '12')
        child.dataType = 'Buff'
        self.adapter.index_health([child, parent])
        self.adapter.buff(child)
        self.adapter.skill(action(2, {'0': 461, '13': 461}), False)
        self.assertEqual(self.scorer.hit.call_args.args[-1], {('healer','2,122,7'): 563})
        # 不同来源、目标、时间和等级不能仅凭数值认作该父技能。
        self.adapter.buff(buff('2,33086,55', 'other', '13', frame=3))
        self.adapter.buff(buff('2,33086,55', 'healer', '12', frame=3, stack=0, delete=True))
        self.adapter.skill(action(4, {'0': 461, '13': 461}), False)
        self.assertEqual(self.scorer.hit.call_args.args[-1], {('other','2,33086,55'): 563})

    def test_gu_huo_uses_actual_parent_effective_heal_and_respects_host_and_expiry(self):
        self.adapter.player_state(NS(id='target',hp=60,hpMax=100))
        self.adapter.buff(buff('2,2316,9','healer','1',end=9))
        def heal(frame, target, skill='6252', level=32):
            e = action(frame, {'6': 500, '14': 100}, target=target)
            e.id = skill
            e.full_id = f'"1,{skill},{level}"'
            self.adapter.skill(e, False)
        heal(2, 'other')
        self.assertEqual(self.adapter.audit['guHuoEstimatedRaw'], 60)
        self.assertEqual(self.adapter.gu_huo_effective['healer'], 40)
        self.scorer.heal.assert_called_with(126,'target','healer',60,'4,2,2316,9')
        heal(3,'target')
        heal(4,'other','33613',1)  # 附魔回血
        heal(10,'other')
        self.assertEqual(self.adapter.audit['guHuoEstimatedRaw'], 60)
        self.adapter.buff(buff('2,2316,10','healer','1',frame=11))
        heal(12,'other')
        self.assertEqual(self.adapter.audit['guHuoEstimatedRaw'], 135)
        self.adapter.death('target')
        heal(13,'other')
        self.assertEqual(self.adapter.audit['guHuoEstimatedRaw'], 135)

    def test_logged_absorbed_gu_huo_is_not_a_second_synthetic_raid_heal(self):
        cleared = action(2, {'8': 60})
        cleared.id, cleared.full_id, cleared.dataType = '2231', '"1,2231,1"', 'Skill'
        self.adapter.index_health([cleared])
        self.adapter.player_state(NS(id='target', hp=40, hpMax=100))
        self.adapter.buff(buff('2,2316,9', 'healer', '1', end=9))
        parent = action(2, {'6': 100, '14': 100}, target='other')
        parent.id, parent.full_id = '6252', '"1,6252,32"'
        self.adapter.raid.pay = Mock()
        self.adapter.skill(parent, False)
        self.adapter.skill(cleared, False)
        calls = self.adapter.raid.pay.call_args_list
        self.assertEqual([c.args[3:6] for c in calls], [
            ('ordinary', parent.full_id, 100), ('debt', cleared.full_id, 60)])
        self.assertEqual(self.adapter.deficits['target'], 60)
        self.assertEqual(sum(c.args[2] == 'healer' and c.args[1] == 'target'
                             for c in self.scorer.heal.call_args_list), 1)

    def test_penetrating_sword_keeps_actual_absorb_only_in_both_models(self):
        self.adapter.health_snapshots['target'] = [(0, 0, 1024)]
        self.adapter.buff(buff('2,33086,55', 'other', 1))
        self.adapter.buff(buff('2,20398,1', 'healer', 2))
        hit = action(2, {'0': 110, '9': 90, '13': 110})
        hit.id, hit.level = '46438', 10
        self.adapter.skill(hit, False)
        self.scorer.hit.assert_called_once_with(126, 'target', 200, {('healer', '2,20398,1'): 90}, {})
        self.assertEqual(self.adapter.raid.segments[0][2][0].protection,
                         [(126, 'healer', 'shield', '2,20398,1', 90)])

    def test_boosted_mixed_packet_preserves_separate_healing_and_absorbed_fractions(self):
        self.adapter.buff(buff('2,31886,1', 'other', 1))
        self.adapter.skill(action(2, {'6': 100, '8': 1129}), False)
        parts = self.scorer.heal_packet.call_args.args[-1]
        self.assertEqual([(p[0], p[2]) for p in parts], [(100, 'ordinary'), (1129, 'debt')])
        self.assertEqual(parts[0][1].shares, (('other', '2,31886,1', 1),))
        self.assertEqual(parts[1][1].shares, (('other', '2,31886,1', 105/1129),))

    def test_implicit_gu_huo_uses_the_hosts_multiplier_and_buff_owner(self):
        self.adapter.buff(buff('2,2316,9', 'healer', 1))
        self.adapter.buff(buff('2,31886,1', 'other', 2))
        parent = action(2, {'6': 150, '14': 100}, target='other')
        parent.id, parent.full_id = '6252', '"1,6252,32"'
        self.adapter.skill(parent, False)
        time, target, caster, amount, skill = self.scorer.heal.call_args.args
        self.assertEqual((time, target, caster, amount, skill.skill), (126, 'target', 'healer', 72, '4,2,2316,9'))
        self.assertEqual(skill.shares, (('other', '2,31886,1', 205/1229),))
        self.assertEqual(self.adapter.audit['ordinaryRaw'], 150+72)
