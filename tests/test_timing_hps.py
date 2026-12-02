import math
import unittest
from types import SimpleNamespace

from replayer.TimingHps import TimingHps
from replayer.RaidHealing import BoostedHeal, Hit, HpLossEvent
from replayer.TemporaryLife import LifeWindow
from replayer.JclTimingHps import JclTimingHps
from test_jcl_timing_hps import action, buff


def utility(amount, capacity):
    return capacity*(1-2**(-amount/capacity))/math.log(2)


class TimingHpsTest(unittest.TestCase):
    def setUp(self):
        self.score = TimingHps(10, .2)
        self.info = SimpleNamespace(player={"a": 1, "b": 1}, getName=str, getOcc=lambda _: "2h")

    def export(self):
        return self.score.export(20000, self.info, {})

    def test_two_window_parts_of_one_cap_drop_export_one_raw_loss(self):
        loss = HpLossEvent('2,6214,1', 24)
        for at, cut in ((1,10),(2,14)):
            window = LifeWindow('target','a','2,6214,1',50,1,filled=50)
            window.damage.append((None,20))
            self.score.life_fill(at,'target','a','heal',50,window)
            self.score.adjustment(3,'target','a','maxHpLoss',loss,-cut,window=window)
        details = []
        row = self.score.export(20000,self.info,{},on_detail=lambda *args: details.append(args))['player']['a']
        cuts = [d for d in details if d[3]=='maxHpLoss']
        self.assertEqual(len(cuts),1)
        self.assertEqual(row['rawChannels']['maxHpLoss'],-24)
        self.assertAlmostEqual(cuts[0][-1],-24*utility(20,10)/50)

    def test_protection_is_bound_and_ordinary_is_personal(self):
        self.score.heal(0, "target", "a", 500)
        self.score.hit(100, "target", 100, {"a": 30}, {"a": 20, "b": 10})
        self.score.heal(10100, "target", "a", 40)
        self.score.heal(10100, "target", "b", 40)
        result = self.export()
        row = result["player"]["a"]
        self.assertAlmostEqual(row["sum"], utility(50+20, 20))
        self.assertAlmostEqual(row["channels"]["shield"], utility(50, 20)*.6)
        self.assertAlmostEqual(row["channels"]["mitigation"], utility(50, 20)*.4)
        self.assertAlmostEqual(row["channels"]["ordinary"], utility(70, 20)-utility(50, 20))
        self.assertEqual(row["rawChannels"]["ordinary"], 540)
        self.assertAlmostEqual(result["player"]["b"]["sum"], utility(10+20, 20))
        self.assertAlmostEqual(result["sum"], sum(r["sum"]/20 for r in result["player"].values()))
        self.assertEqual(result,self.export())

    def test_new_prefilled_hit_can_start_below_an_old_one(self):
        self.score.hit(0, "target", 100, {}, {})
        self.score.hit(1000, "target", 100, {"a":100}, {})
        self.score.heal(1000, "target", "a", 10)
        expected = utility(100,20)+utility(10*2**(-.1),20)
        self.assertAlmostEqual(self.export()["player"]["a"]["sum"],expected)

    def test_life_exclusions_and_jcl_order(self):
        self.score.hit(1000, "alive", 100, {}, {})
        self.score.hit(1000, "dead", 100, {}, {})
        self.score.reset("dead")
        self.score.heal(1000, "dead", "a", 200)
        self.score.heal(1000, "alive", "a", 20)
        self.score.reset()
        self.score.heal(3000, "alive", "a", 200)
        self.score.hit(3000, "alive", 100, {}, {})
        self.assertAlmostEqual(self.export()["player"]["a"]["sum"],utility(20,20))

    def test_self_debt_payments_and_expiry_balance_for_each_q_regardless_of_timing(self):
        grant = SimpleNamespace(owner="a", skill="2,20399,1", pressure=SimpleNamespace(capacity=100))
        self.score.ziku(0, "t", grant)
        self.score.settle_debt(5000, "t", "a", 4, "1,42,1")
        self.score.settle_debt(80000, "t", "b", 6, "1,55,1")
        self.score.adjustment(90000, "t", "a", "zikuExpiry", grant.skill, 90)
        for share in (.2, 1):
            for half_life in (2, 50):
                out = self.score.export(90000, self.info, {}, {"share": share, "halfLifeSeconds": half_life})
                a, b = out["player"]["a"], out["player"]["b"]
                rate = utility(1, share)
                self.assertAlmostEqual(a["channels"]["ziku"], -100*rate)
                self.assertAlmostEqual(a["channels"]["zikuExpiry"], 90*rate)
                self.assertAlmostEqual(a["channels"]["debt"], 4*rate)
                self.assertAlmostEqual(b["channels"]["debt"], 6*rate)
                self.assertAlmostEqual(out["sum"], 0)

    def test_absorb_opens_only_a_matching_opportunity_at_its_grant(self):
        opening = SimpleNamespace(amount=None)
        self.score.heal(10, 't', 'a', 30)
        self.score.absorb(10, 't', opening)
        self.score.heal(10010, 't', 'a', 30)
        self.score.heal(10010, 'other', 'b', 20)
        self.assertEqual(self.export()['player']['a']['sum'], 0)
        opening.amount = 100
        out = self.export()['player']
        self.assertAlmostEqual(out['a']['sum'], utility(15, 20))
        self.assertEqual(out['b']['sum'], 0)
        self.assertEqual(out['a']['rawChannels']['ordinary'], 60)
        self.assertEqual(out['a']['rawChannels']['shield'], 0)

    def test_absorb_and_settlement_do_not_duplicate_actual_therapy(self):
        self.score.absorb(0, 't', 100)
        self.score.heal(0, 't', 'a', 10, channel="debt")
        self.score.heal(0, 't', 'a', 8)
        self.score.reset('t')
        self.score.heal(1, 't', 'a', 10)
        out = self.export()['player']['a']
        self.assertAlmostEqual(out['channels']['debt'], utility(10, 20))
        self.assertAlmostEqual(out['channels']['ordinary'], utility(18, 20) - utility(10, 20))
        self.assertEqual(out['rawChannels'], {'debt': 10, 'ordinary': 18, 'shield': 0,
                                              'mitigation': 0, 'ziku': 0})

    def test_skill_and_interval_points_conserve_all_channels(self):
        self.score.hit(0, "t", 100, {("a","2,9334,1"): 10}, {("a","2,122,7"): 15})
        self.score.heal(1, "t", "a", 80, "1,6252,32")
        self.score.settle_debt(2, "t", "a", 70, "1,6252,32")
        self.score.settle_debt(3, "t", "a", 30, "1,2526,31")
        awards = []
        row = self.score.export(100, self.info, {}, on_credit=lambda *p: awards.append(p))["player"]["a"]
        self.assertEqual(len(row["skill"]),5)
        self.assertAlmostEqual(sum(entry["sum"] for entry in row["skill"].values()),row["sum"])
        self.assertAlmostEqual(sum(entry["sum"] for entry in row["namedSkill"].values()),row["sum"])
        self.assertAlmostEqual(sum(value for _, _, value in awards),row["sum"])
        self.assertAlmostEqual(sum(value for time, _, value in awards if time in (2,3)),row["channels"]["debt"])

    def test_received_boost_uses_healers_scored_packet_without_spending_providers_queue(self):
        skill, buff = '1,42,1', '2,5795,1'
        self.score.hit(0, 'target', 100, {}, {})
        self.score.heal(0, 'target', 'a', 100, BoostedHeal(skill, (('b', buff, .2),)))
        self.score.heal(0, 'target', 'b', 100, skill)
        self.score.settle_debt(10000, 'target', 'a', 60, BoostedHeal(skill, (('b', buff, .2),)))
        self.score.heal(5000, 'other', 'a', 50, skill)
        info = SimpleNamespace(player={'a','b','idle'}, getName=str, getOcc=lambda _: '2h')
        credits = []
        for share in (.2, 1):
            out = self.score.export(20000, info, {}, {'share': share, 'halfLifeSeconds': 10},
                                    on_credit=lambda *row: credits.append(row), only_target='target',
                                    include_players=['idle'])
            a, b = out['player']['a'], out['player']['b']
            immediate, debt = utility(100, share*100), 60*utility(1, share)
            self.assertAlmostEqual(a['channels']['ordinary'], immediate*.8)
            self.assertAlmostEqual(a['channels']['debt'], debt*.8)
            self.assertAlmostEqual(b['channels']['ordinary'], immediate)
            self.assertAlmostEqual(b['channels']['healBoost'], .2*(immediate+debt))
            self.assertEqual((a['rawChannels']['ordinary'], b['rawChannels']['healBoost']), (80, 32))
            self.assertAlmostEqual(out['sum'] * 20, 2*immediate+debt)
            self.assertAlmostEqual(sum(v for _,_,v in credits), out['sum']*20)
            self.assertEqual(b['skill']['healBoost,'+buff]['num'], 2)
            self.assertEqual(out['player']['idle']['sum'], 0)
            credits.clear()

    def test_same_packet_heal_and_debt_share_one_rate_in_either_order(self):
        heal = (50, BoostedHeal('1,42,1', (('b', '2,5795,1', .4),)), 'ordinary')
        debt = (50, '1,42,1', 'debt')
        for parts in ((heal, debt), (debt, heal)):
            score = TimingHps(10, .2)
            score.absorb(0, 'target', 100)
            score.heal_packet(0, 'target', 'a', parts)
            out = score.export(1000, self.info, {})
            expected = utility(100, 20)
            self.assertAlmostEqual(out['player']['a']['channels']['ordinary'], .3*expected)
            self.assertAlmostEqual(out['player']['a']['channels']['debt'], .5*expected)
            self.assertAlmostEqual(out['player']['b']['channels']['healBoost'], .2*expected)

    def test_tongming_splits_mixed_heal_and_confirmed_ziku_after_scoring_both_legs(self):
        players = {'healer', 'other', 'ling', 'target'}
        info = SimpleNamespace(player=players, getName=str, getOcc=lambda _: '2h')
        for provider in ('other', 'healer'):
            adapter = JclTimingHps(TimingHps(10, .2), players, [])
            adapter.health_snapshots['target'] = [(0, 0, 102400)]
            adapter.skill(action(0, {'0': 60000, '13': 60000}, caster='boss'), False)
            adapter.buff(buff('2,20399,1', 'ling', 1, stack=2))
            adapter.buff(buff('2,31886,1', provider, 2))
            adapter.skill(action(2, {'6': 100, '14': 100, '8': 1129}), False)
            adapter.skill(action(3, {'0': 60000, '13': 60000}, caster='boss'), False)

            # Remove 同命: 1024 pays debt. Its 205 extra pays 105 debt + 100 HP.
            thps = adapter.scorer.export(1000, info, {})['player']
            unit = utility(1, .2)
            ordinary = utility(100*2**(-.126/10), 12000)
            self.assertAlmostEqual(thps['healer']['channels']['debt'], 1024*unit)
            self.assertAlmostEqual(thps[provider]['channels']['healBoost'], ordinary + 105*unit)
            self.assertAlmostEqual(thps['healer']['channels']['ordinary'], 0)
            self.assertAlmostEqual(thps[provider]['rawChannels']['healBoost'], 205)

            # rHPS has 17,600 budget and 100 ordinary supply. The signed
            # account uses this grant's 176-point price; the booster still
            # owns 105 of the 1,129 clear and the entire 100 HP heal.
            rhps, audit = adapter.raid.score()
            self.assertEqual(audit['debt'], 1024 * 176)
            self.assertAlmostEqual(audit['healBoostByChannel']['debt'], 105 * 176)
            self.assertAlmostEqual(audit['healBoostByChannel']['ordinary'], 17600)
            self.assertAlmostEqual(rhps[provider]['target', '2,31886,1', 'healBoost'][0], 205 * 176)

    def test_temporary_fill_spent_and_cut_use_the_same_source_and_capacity_once(self):
        hit = Hit(60, 90, 90, [])
        w = LifeWindow('target', 'b', '2,17894,2', 80, 1, filled=80, clipped=30,
                       damage=[(hit, 50)])
        boosted_fill = BoostedHeal('1,42,1', (('b', '2,5795,1', .2),))
        self.score.life_fill(30, 'target', 'a', boosted_fill, 80, w)
        self.score.hit(60, 'target', 90, {}, {}, life_hit=hit)
        self.score.heal(60, 'target', 'a', 50)
        self.score.adjustment(90, 'target', 'b', 'maxHpLoss', w.skill, -30, window=w)
        a, b = (self.export()['player'][k] for k in ('a', 'b'))
        rate = utility(50, 16)/80
        self.assertAlmostEqual(a['sum'], 64*rate + utility(50, 8))
        self.assertEqual(a['rawChannels']['ordinary'], 64+50)
        self.assertEqual(b['rawChannels']['maxHpLoss'], -30)
        self.assertAlmostEqual(b['channels']['healBoost'], 16*rate)
        self.assertAlmostEqual(b['channels']['maxHpLoss'], -30*rate)

    def test_safe_temporary_hp_cut_cancels_fill_for_all_parameter_sets(self):
        w = LifeWindow('target', 'b', '2,17894,2', 100, 1, filled=60, clipped=60)
        self.score.life_fill(0, 'target', 'a', '1,42,1', 60, w)
        self.score.adjustment(9000, 'target', 'b', 'maxHpLoss', w.skill, -60, window=w)
        for share in (.2, 1):
            out = self.score.export(10000, self.info, {}, {'halfLifeSeconds': 3, 'share': share})
            self.assertEqual((out['player']['a']['sum'],out['player']['b']['sum']), (0.,0.))
            self.assertEqual(out['player']['b']['rawChannels']['maxHpLoss'], -60)

    def test_unattributed_cut_earns_only_actual_consumption_and_cannot_inflate_funding(self):
        hit = Hit(60, 90, 90, [])
        w = LifeWindow('target', None, '2,17894,2', 100, 1, filled=80, clipped=60,
                       damage=[(hit, 50)])
        self.score.life_fill(30, 'target', 'a', '1,42,1', 80, w)
        self.score.hit(60, 'target', 90, {}, {}, life_hit=hit)
        self.score.heal(60, 'target', 'b', 50)
        a, b = (self.export()['player'][k] for k in ('a', 'b'))
        # 60 returned without an owner, leaving 20 provable consumed. The second
        # healer can still match the remaining 70 damage, at its usual share.
        self.assertAlmostEqual(a['sum'], utility(20, 20))
        self.assertAlmostEqual(b['sum'], utility(50, 14))
