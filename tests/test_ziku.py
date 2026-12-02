import unittest
from types import SimpleNamespace as NS

from replayer.HealingIntervals import HealingIntervalRecorder, interval_stats
from replayer.JclTimingHps import JclTimingHps
from replayer.TimingHps import TimingHps


class ZikuTests(unittest.TestCase):
    def setUp(self):
        self.players = {"ling", "other", "target"}
        self.info = NS(player=self.players, getName=str, getOcc=lambda _: "212h")
        self.adapter = JclTimingHps(TimingHps(1, .2), self.players, [])
        self.adapter.index_health([NS(dataType="Battle", id="target", isPlayerState=True,
                                      hpMax=10240, time=0)])

    def buff(self, frame, stack, *, owner="ling", slot="1", initial=False, end=50, id="20399"):
        self.adapter.buff(NS(frame=frame, time=frame*100, target="target", caster=owner,
                             instanceID=slot, id=id, level=1, full_id=f"2,{id},1",
                             delete=stack == 0, stack=stack, end=end, isInitial=initial))

    def skill(self, frame, result, caster="other"):
        self.adapter.skill(NS(frame=frame, time=frame*100, target="target", caster=caster,
                              fullResult=result, damage=result.get("0", 0), heal=0,
                              effect=0, full_id="1,999,1", id="999"), False)

    def test_fifo_paid_only_refreshed_partial_and_signed_interval(self):
        self.skill(1, {"0": 6000, "13": 6000})
        # The two hits create 1,760 budget. Give the interval equally much
        # regular healing so its grant price is one throughout this FIFO test.
        self.adapter.raid.pay(150, 'target', 'other', 'ordinary', 'heal', 1760)
        self.buff(2, 2)
        self.skill(3, {"8": 40})
        self.buff(4, 3)
        self.buff(5, 1)
        self.skill(5, {"8": 190})
        self.buff(50, 0)
        self.skill(51, {"0": 6000, "13": 6000})
        self.assertEqual(self.adapter.audit["zikuCharged"], 230)
        recorder = HealingIntervalRecorder(self.info, NS(startTime=0,finalTime=6000,badPeriodHealerLog=[]), {})
        def capture(event):
            recorder.add("rhps", event["time"], event["caster"], event["points"])
        totals, audit = self.adapter.raid.score(on_credit=capture)
        self.assertEqual((audit["ziku"], audit["zikuExpiry"]), (-300, 70))
        self.assertEqual(audit["debt"], 230)
        self.assertEqual(totals["ling"]["target","2,20399,1","ziku"], [-300, 2])
        scorer = self.adapter.scorer
        standard = scorer.export(6000,self.info,{},on_credit=lambda t,c,p: recorder.add("thps",t,c,p))
        custom = scorer.export(6000,self.info,{},parameters={"halfLifeSeconds":2,"share":1})
        ling = standard["player"]["ling"]
        self.assertEqual((ling["rawChannels"]["ziku"], ling["rawChannels"]["zikuExpiry"]), (-300, 70))
        self.assertEqual(ling["sum"], sum(s["sum"] for s in ling["namedSkill"].values()))
        self.assertLess(ling["sum"], 0)
        self.assertLess(custom["player"]["ling"]["sum"], ling["sum"])
        local = recorder.export(True)
        first = interval_stats(local, [[200,300]])["players"]["ling"]["sum"]
        second = interval_stats(local, [[400,500]])["players"]["ling"]["sum"]
        self.assertEqual((first["rhps"],second["rhps"]),(-200,-100))
        refund = interval_stats(local, [[5000,5100]])["players"]["ling"]["sum"]
        self.assertEqual(refund["rhps"], 70)
        self.assertAlmostEqual(first["thps"]+second["thps"]+refund["thps"],ling["sum"])

    def test_open_absorb_keeps_payment_eligible_after_the_physical_window(self):
        self.skill(1, {"0": 6000, "13": 6000})
        self.adapter.raid.pay(150, 'target', 'other', 'ordinary', 'heal', 1760)
        self.buff(2, 2)
        self.skill(3, {"0": 6000, "13": 6000})
        self.skill(4, {"8": 70})
        totals,audit = self.adapter.raid.score()
        self.assertEqual((audit["ziku"],audit["debt"]),(-200,70))
        self.assertEqual(totals["other"]["target", "1,999,1", "debt"], [70, 1])

    def test_expiry_partial_payment_same_frame_deletion_and_slot_reuse(self):
        self.buff(1, 2,end=3)
        self.skill(2, {"8": 10}, caster="npc")
        self.buff(3, 0,end=3)
        self.skill(4, {"8": 800})
        self.buff(5, 1)
        self.buff(6, 0)
        self.skill(6, {"8": 70})
        self.buff(7, 3,end=8)
        self.buff(8, 0,end=8)
        row = self.adapter.scorer.export(6000,self.info,{})["player"]["ling"]
        self.assertEqual((row["rawChannels"]["ziku"], row["rawChannels"]["zikuExpiry"]), (-600, 490))
        self.assertEqual(row["namedSkill"]["自苦（负治疗）"]["num"],3)

    def test_unseen_initial_and_concurrent_owners_are_not_assigned(self):
        self.buff(1, 1,initial=True)
        self.skill(2, {"8": 40})
        self.buff(3, 2)
        self.skill(4, {"8": 100})
        self.buff(5, 1,owner="other",slot="2")
        self.skill(6, {"8": 15})
        self.assertEqual(self.adapter.audit["zikuCharged"],40)
        self.assertEqual(self.adapter.audit["zikuUnknownGrant"],115)

    def test_known_capacity_and_ambiguous_payments_bound_later_charges(self):
        self.buff(1, 1)
        self.buff(2, 2)
        self.buff(3, 1,owner="other",slot="2")
        self.skill(4, {"8": 40})
        self.buff(5, 0,owner="other",slot="2")
        self.skill(6, {"8": 120})
        row = self.adapter.scorer.export(6000,self.info,{})["player"]["ling"]
        # Ambiguous payments cannot change the known capacity charged on two grants.
        self.assertEqual(row["rawChannels"]["ziku"],-200)
        self.skill(7, {"8": 400})
        self.assertEqual(self.adapter.audit["zikuCharged"],120)
        self.assertEqual(self.adapter.audit["zikuUnknownGrant"],440)

    def test_capacity_is_a_hard_upper_bound_even_on_last_grant(self):
        self.buff(1, 1)
        self.skill(2, {"8": 160})
        self.skill(3, {"8": 50})
        self.assertEqual(self.adapter.audit["zikuCharged"],100)
        self.assertEqual(self.adapter.audit["zikuUnknownGrant"],110)

    def test_natural_expiry_does_not_take_a_same_frame_payment(self):
        self.buff(1, 5, end=4)
        self.skill(4, {"8": 40})
        self.buff(4, 0, end=4)
        self.skill(4, {"8": 10})
        self.assertEqual(self.adapter.audit["zikuCharged"],0)
        self.assertEqual(self.adapter.audit["debtObserved"],50)

    def test_payments_before_first_report_and_partial_remaining_layer(self):
        buff = NS(dataType='Buff', time=800, frame=8, target='target', caster='ling',
                  instanceID='1', id='20399', full_id='2,20399,1', level=1, stack=2,
                  end=129, delete=False, isInitial=False)
        def paid(frame, amount):
            return NS(dataType='Skill', time=frame*100, frame=frame, target='target', caster='other',
                      fullResult={'8': amount}, damage=0, heal=0, effect=0, full_id='1,999,1', id='999')
        first, last = paid(3, 150), paid(10, 150)
        state = NS(dataType='Battle', id='target', isPlayerState=True, hpMax=10240, time=0)
        self.adapter.index_health([state, first, buff, last])
        self.skill(1, {"0": 6000, "13": 6000})
        self.adapter.raid.pay(150, 'target', 'other', 'ordinary', 'heal', 1760)
        self.adapter.skill(first, False)
        self.adapter.buff(buff)
        self.adapter.skill(last, False)
        self.skill(12, {"0": 6000, "13": 6000})
        _, audit = self.adapter.raid.score()
        self.assertEqual((audit['ziku'], audit['debt']), (-300, 300))
        self.assertEqual(self.adapter.audit['earlyZikuPartialLayer'], 50)
        row = self.adapter.scorer.export(2000,self.info,{})['player']['ling']
        self.assertEqual(row['rawChannels']['ziku'], -300)
        self.assertEqual(row['namedSkill']['自苦（负治疗）']['num'], 1)

    def test_deletion_only_requires_a_unique_unexpired_source(self):
        from replayer.Ziku import payments_before_snapshot
        def closed(skill, frame=8, *, initial=False, end=129):
            return NS(dataType='Buff', time=frame*100, frame=frame, target='target', caster='ling',
                      instanceID=skill, id=skill, full_id=f'2,{skill},1', stack=0,
                      end=end, delete=True, isInitial=initial)
        hit=NS(dataType='Skill',time=800,frame=8,target='target',fullResult={'8':46})
        first=closed('20399')
        index=lambda events: payments_before_snapshot(events,self.adapter.absorb_buffs)
        self.assertIs(index([first,hit]).get(id(hit)),first)
        self.assertIs(index([hit,first]).get(id(hit)),first)
        for events in ([hit,closed('20399',initial=True)], [hit,closed('20399',end=8)],
                       [hit,NS(dataType='Death',id='target'),first],
                       [hit,closed('20399',frame=170,end=293)], [first,hit,closed('20554')],
                       [first,hit,closed('71160')]):
            self.assertNotIn(id(hit),index(events))

    def test_stack_update_includes_new_layers_even_if_the_net_count_is_unchanged(self):
        self.buff(1, 4)
        self.skill(2, {"8": 250})
        self.buff(3, 4)
        self.skill(4, {"8": 400})
        self.assertEqual(self.adapter.audit["zikuCharged"],600)
        self.assertEqual(self.adapter.audit["zikuUnknownGrant"],50)
