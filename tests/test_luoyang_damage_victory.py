"""Evidence-only Luoyang fallback, including the ordinary JCL -> Actor entry point."""
from contextlib import redirect_stdout
import io
from socket import socket
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from replayer.boss.luoyangzhizhan.DamageVictory import damage_verdict
from tools.ValidateLuoyangLastTwo import event


def state(time=1000, target="boss", maximum=10000, fight=1):
    return event("Battle", time, id=target, fight=fight, hpMax=maximum, hp=maximum)


def hit(time=3000, amount=9900, target="boss", caster="p0"):
    return event("Skill", time, caster=caster, target=target, damageEff=amount)


def active_players(count):
    return [event("Skill", 2000, caster="boss", target=f"p{i}", damageEff=200) for i in range(count)]


def verdict(events, bodies=None, boss="突利和顺", map_name="828", end=40000, recorded_end=90000, reset=None):
    npcs = {"boss": "137976"} if bodies is None else bodies
    info = NS(player={f"p{i}" for i in range(30)}, npc={k: NS(templateID=v) for k, v in npcs.items()})
    replay = NS(bld=NS(info=info, log=sorted(events, key=lambda e:e.time)), detail={"resetTime":reset})
    return damage_verdict(replay, boss, map_name, 1000, end, recorded_end)


class DamageVictoryTests(unittest.TestCase):
    def test_exact_threshold_needs_player_effective_damage_on_the_correct_difficulty(self):
        for amount, passes in ((9899, False), (9900, True)):
            row = verdict([state(), hit(amount=amount)])
            self.assertEqual(row is not None, passes)
            if row:
                self.assertTrue(row["inferred"])
                self.assertEqual((row["time"], row["participants"], row["bodies"][0]["playerDamage"]),
                                 (3000, 1, 9900))
        wrong = [state(), hit(amount=9899), hit(caster="npc", amount=100),
                 event("Skill", 3200, caster="p0", target="boss", damage=100, damageEff=0)]
        self.assertIsNone(verdict(wrong))
        self.assertIsNone(verdict([state(), hit()], map_name="25人普通洛阳之战"))
        self.assertIsNone(verdict([state(), hit()], boss="田承嗣"))

    def test_unstable_or_missing_health_absolute_or_conflicting_bars_abstain(self):
        for events in ([hit()], [state(maximum=255), hit()],
                       [state(maximum=11000), state(1100, maximum=10000), hit()]):
            self.assertIsNone(verdict(events))
        # A second entity with the same body template cannot complete the old bar.
        bodies = {"boss":"137976", "respawn":"137976", "clone":"139306"}
        for amounts in ((5000, 4900), (9900, 9900)):
            self.assertIsNone(verdict([state(), state(target="respawn"), hit(amount=amounts[0]),
                hit(4000, amounts[1], "respawn")], bodies=bodies))
        self.assertIsNone(verdict([state(), hit(amount=100), hit(4000, 9900, "clone")], bodies=bodies))
        self.assertIsNotNone(verdict([state(), hit()], bodies=bodies))

    def test_jcl_summon_requires_explicit_unambiguous_player_owner(self):
        from test_luoyang_corpse_jcl import TuliCorpseJclTests
        loader = TuliCorpseJclTests()
        for owner, passes in ((10, True), (0, False)):
            records = [(1000, 4, '{10,"测试",2,10002}'), (1000, 8, loader.boss),
                       (1000, 9, "{20,true,10000,10000,0,0}"),
                       (1200, 21, "{31,20,0,1,101,1,false,0,{[13]=9900,[1]=9900}}"),
                       (1201, 8, '{31,"同名召唤物",50000,%d,0,0,0,0}' % owner)]
            data = loader.load(records)
            row = damage_verdict(NS(bld=data, detail={}), "突利和顺", data.info.map, 1000, 2000, 2000)
            self.assertEqual(row is not None, passes)

    def test_boss_healing_only_subtracts_actual_hp_restored_after_player_damage(self):
        def heal(t, amount):
            return event("Skill", t, caster="npc", target="boss", heal=20000, healEff=amount)
        row = verdict([state(), heal(1100, 5000), hit(amount=10000), heal(4000, 100), heal(4900, 0)])
        self.assertEqual((row["bodies"][0]["playerDamage"], row["bodies"][0]["bossHealing"]),
                         (10000, 100))
        self.assertIsNone(verdict([state(), hit(amount=10000), heal(4000, 101)]))

    def test_single_body_templates_and_five_second_exit_cutoff(self):
        for name, templates in (("突利和顺", ("137976", "139306", "139360")),
                                ("田承嗣", ("139113", "139329", "139382")),
                                ("阿史那承庆", ("138376", "139323", "139378")),
                                ("史朝义", ("138261", "139312", "139365"))):
            for map_name, template in zip(("828","835","836"), templates):
                with self.subTest(boss=name, map_name=map_name):
                    kwargs = dict(boss=name, map_name=map_name, bodies={"boss":template})
                    for exit_time, cutoff in ((8000, 8000), (8001, 3000)):
                        row = verdict([state(), hit(), state(exit_time, fight=0)], **kwargs)
                        self.assertEqual(row["time"], cutoff)
                        self.assertEqual(row["bodies"][0]["visibleHPPercent"], 100)

    def test_twins_require_two_distinct_nearly_depleted_bars_in_every_difficulty(self):
        for map_name, night, fire in (("洛阳之战","138932","138933"),
                                      ("835","139319","139322"), ("836","139373","139376")):
            with self.subTest(map_name=map_name):
                kwargs = dict(boss="伊曼双子", map_name=map_name, bodies={"night":night,"fire":fire})
                events = [state(target="night"), state(target="fire", maximum=2000),
                          hit(2000, 9900, "night"), hit(3000, 1979, "fire")]
                self.assertIsNone(verdict(events, **kwargs))
                # Overkill on 寂夜 does not make up the missing point on 逐焰.
                self.assertIsNone(verdict(events + [hit(3500, 9999, "night")], **kwargs))
                row = verdict(events + [hit(3500, 1, "fire")], **kwargs)
                self.assertEqual({b["template"] for b in row["bodies"]}, {night, fire})
                self.assertEqual(row["time"], 3500)
                self.assertIsNone(verdict(events, boss="伊曼双子", map_name=map_name, bodies={"night":night}))

    def test_shi_25_visible_bar_requires_a_clipped_final_hit_and_immediate_same_body_exit(self):
        for map_name, template in (("835", "139312"), ("836", "139365")):
            kwargs = dict(boss="史朝义", map_name=map_name, bodies={"boss":template, "unused":template})
            for amount, nominal, delay, expected in ((6929, 9000, 50, False), (6930, 9000, 0, True),
                                                      (7000, 9000, 1500, True), (7070, 9000, 50, True),
                                                      (7071, 9000, 50, False), (7000, 9000, 1501, False),
                                                      (7000, 7000, 50, False)):
                with self.subTest(map_name=map_name, amount=amount, nominal=nominal, delay=delay):
                    clipped = event("Skill", 3000, caster="p0", target="boss", damage=nominal, damageEff=amount)
                    row = verdict([state(), clipped, state(3000+delay, fight=0)], **kwargs)
                    self.assertEqual(row is not None, expected)
                    if row:
                        self.assertEqual(row["bodies"][0]["visibleHPPercent"], 70)
            clipped = event("Skill", 3000, caster="p0", target="boss", damage=9000, damageEff=7000)
            self.assertIsNone(verdict([state(), clipped], **kwargs))
            self.assertIsNone(verdict([state(), clipped, state(3500, "unused", fight=0)], **kwargs))
            # A clipped earlier hit cannot stand in for the actual killing blow.
            self.assertIsNone(verdict([state(), clipped, hit(3100, 1), state(3500, fight=0)], **kwargs))
        self.assertIsNone(verdict([state(), clipped, state(3500, fight=0)], boss="史朝义",
                                  map_name="828", bodies={"boss":"138261"}))

    def test_mass_death_window_counts_distinct_participants_inclusive_of_12_seconds(self):
        events = [state(), *active_players(10), hit(), event("Death", 5000, id="p1"),
                  event("Death", 5001, id="p1"), event("Death", 12000, id="p2")]
        self.assertIsNone(verdict(events+[event("Death", 17000, id="p3")]))
        row = verdict(events+[event("Death", 17002, id="p3"), event("Death", 17003, id="npc")])
        self.assertEqual((row["participants"], row["maxDeathsIn12s"]), (10, 2))
        # The denominator includes active healers and tanks, excludes bystanders,
        # and may not exceed the group's actual size.
        limited = [state(), *active_players(5), hit(), event("Death", 7000, id="p1"),
                   event("Death", 7001, id="p2")]
        self.assertIsNone(verdict(limited))
        self.assertIsNone(verdict([state(), *active_players(20), hit(),
                       *(event("Death", 7100, id=p) for p in ("p1", "p2", "p3"))]))
        normal = [state(), *active_players(30), hit()]
        deaths = [event("Death", 8000, id=f"p{i}") for i in range(8)]
        row = verdict(normal+deaths[:-1], map_name="835", bodies={"boss":"139306"})
        self.assertEqual((row["participants"], row["maxDeathsIn12s"]), (25, 7))
        self.assertIsNone(verdict(normal+deaths, map_name="835", bodies={"boss":"139306"}))

    def test_trimmed_end_does_not_hide_a_wipe_or_admit_late_bystanders(self):
        events = [state(), *active_players(5), hit(), state(3100, fight=0),
                  event("Death", 4000, id="p1"), event("Death", 9000, id="p2")]
        # Unrelated self-heals after the encounter cannot dilute those two deaths.
        events += [event("Skill", 10000, caster=f"p{i}", target=f"p{i}", healEff=100) for i in range(5,10)]
        self.assertIsNone(verdict(events, end=3100))
        row = verdict(events, end=3100, recorded_end=3999)
        self.assertEqual((row["time"],row["participants"],row["maxDeathsIn12s"]), (3100,5,0))

    def test_post_cutoff_deaths_count_only_people_who_participated_before_cutoff(self):
        events = [state(), *active_players(5), hit(), state(3100, fight=0),
                  event("Death", 4000, id="p1"),
                  event("Skill", 4200, caster="p8", target="p8", healEff=50),
                  event("Death", 5000, id="p8"), event("Death", 6000, id="p9")]
        row = verdict(events, end=3100)
        self.assertEqual((row["participants"], row["maxDeathsIn12s"]), (5,1))
        self.assertIsNone(verdict(events+[event("Death", 8000, id="p2")], end=3100))

    def test_terminal_entity_cannot_reengage_or_receive_new_damage_across_a_cutoff(self):
        base = [state(), hit(), state(3100, fight=0)]
        self.assertIsNotNone(verdict(base))
        for extra in (state(3300), hit(3300, 1), state(35000), hit(35000, 1)):
            with self.subTest(event=extra.dataType, time=extra.time):
                self.assertIsNone(verdict(base+[extra], end=3100))
        self.assertIsNone(verdict([state(), hit()], reset=3200))

    def test_same_entity_scene_leave_and_reenter_cannot_combine_two_pulls(self):
        self.assertIsNone(verdict([state(), hit(2000, 6000), event("Scene", 3000, id="boss", enter=0),
                            event("Scene", 7000, id="boss", enter=1), hit(8000, 3900)]))

    def test_heroic_shi_continues_through_short_damaging_scene_gap_only(self):
        shi = dict(boss="史朝义", map_name="836", bodies={"boss":"139365", "add":"139363"})
        before = [state(), hit(3000, 9900), event("Scene", 4000, id="boss", enter=0)]
        active_hit = hit(5000, 2)
        returned = event("Scene", 6000, id="boss", enter=1)
        continued = hit(6100, 1)
        valid = [*before, active_hit, returned, continued]
        self.assertEqual(verdict(valid, **shi)["time"], 6100)
        clipped = event("Skill", 6100, caster="p0", target="boss", damage=1000, damageEff=900)
        measured_clear = [state(), hit(3000, 6000), before[-1], hit(5000, 100), returned,
                          clipped, state(6300, fight=0)]
        row = verdict(measured_clear, **shi)
        self.assertEqual((row["time"], row["bodies"][0]["visibleHPPercent"]), (6300, 70))
        # An actual terminal disappearance with no further hits is still allowed.
        self.assertEqual(verdict(before, **shi)["time"], 3000)
        self.assertEqual(verdict(before+[state(4500, fight=0)], **shi)["time"], 4500)
        self.assertEqual(verdict(valid+[state(4999)], **shi)["time"], 6100)  # same live battle state
        for map_name, template in (("835","139312"), ("828","138261")):
            self.assertIsNone(verdict(valid, boss="史朝义", map_name=map_name, bodies={"boss":template}))
        self.assertIsNone(verdict(valid, boss="田承嗣", map_name="836", bodies={"boss":"139382"}))
        invalid = {
            "longer than two seconds": [*before, active_hit, event("Scene", 6001, id="boss", enter=1), continued],
            "no hit during gap": [*before, returned, continued],
            "NPC damage": [*before, hit(5000,100,caster="npc"), returned, continued],
            "other target": [*before, hit(5000,2,target="add"), returned, continued],
            "zero effective damage": [*before, hit(5000,0), returned, continued],
            "old battle ended": [*before, state(3500, fight=0), active_hit, returned, continued],
            "state changed while away": [*valid, state(5100, fight=0), state(5400)],
            "prior fight flag changed during gap": [state(fight=0), *valid[1:], state(5400)],
            "no return": [*before, active_hit],
            "no hit after return": [*before, active_hit, returned],
            "NPC hit after return": [*before, active_hit, returned, hit(6100,1,caster="npc")],
        }
        for reason, events in invalid.items():
            with self.subTest(reason=reason):
                self.assertIsNone(verdict(events, **shi))
        self.assertIsNone(verdict(valid, end=5500, **shi))

    def test_actor_preserves_strong_chest_time_and_infers_only_when_missing(self):
        from replayer.ActorReplayPro import ActorProReplayer
        from tools.ValidateLuoyang import ValidationWindow, make_config
        from test_luoyang_corpse_jcl import TuliCorpseJclTests

        loader = TuliCorpseJclTests()
        records = [(1000, 4, '{10,"测试",2,10002}'), (1000, 8, loader.boss),
                   (1000, 9, "{20,true,10000,10000,0,0}"), (1020, 5, "{10,true,10000,10000,0,0}"),
                   (2100, 5, "{10,false,10000,10000,0,0}")]
        for amount, chest, time, rule in ((9900, True, 1530, "突利和顺专属宝箱"),
                                          (2000, True, 1530, "突利和顺专属宝箱"),
                                          (9900, False, 1300, "main_damage_99_without_mass_deaths"),
                                          (4000, False, None, "未观测到通关事件")):
            damage_row = (1300, 21, "{10,20,0,1,101,1,false,0,{[13]=%d,[1]=%d}}" % (amount,amount))
            chest_rows = [(1530, 8, '{26,"突利和顺宝箱",140044,0,0,0,0,0}'), (1530, 6, "{26}")]
            for last in (0, 1):
                bld = loader.load(sorted(records + [damage_row] + (chest_rows if chest else []), key=lambda r:r[0]))
                bld.info.battleTime, bld.info.sumTime, bld.info.server = 1796017000, 1100, "测试服"
                config = make_config()
                config.item["actor"]["failthreshold"] = 10
                with patch.object(socket, "connect", side_effect=AssertionError("offline")), redirect_stdout(io.StringIO()):
                    actor = ActorProReplayer(config, ["test.jcl",0,last], "", {"test.jcl":bld}, ValidationWindow())
                    self.assertEqual(actor.FirstStageAnalysis(), 0)
                    actor.SecondStageAnalysis()
                # Only an actual unsuccessful non-last pull gets the old failure cutoff.
                expected_end = time if time is not None else (2100 if last else 1001)
                self.assertEqual((actor.win, actor.finalTime, actor.detail["winReason"]), (bool(time), expected_end, rule))
                self.assertEqual([e["rule"] for e in actor.detail.get("winEvidence", [])], [rule] if time else [])

    def test_legacy_failure_prefix_cannot_resurrect_an_invalidated_pressure_exit(self):
        from replayer.ActorReplayPro import ActorProReplayer
        from tools.ValidateLuoyang import ValidationWindow, make_config
        from test_luoyang_corpse_jcl import TuliCorpseJclTests
        records = [(1000, 4, '{10,"测试",2,10002}'), (1000, 8, '{20,"阿史那承庆",139323,0,0,0,0,0}'),
                   (1000, 9, "{20,true,10000,10000,0,0}"), (1020, 5, "{10,true,10000,10000,0,0}"),
                   (12000, 21, "{10,20,0,1,101,1,false,0,{[13]=2000,[1]=2000}}"),
                   (12050, 13, "{10,false,1,false,35875,1,2000,false,1,20,true}"),
                   (12100, 9, "{20,false,8000,10000,0,0}"),
                   (18000, 9, "{20,true,8000,10000,0,0}"),
                   (18300, 21, "{10,20,0,1,101,1,false,0,{[13]=100,[1]=100}}"),
                   (25000, 5, "{10,false,10000,10000,0,0}")]
        for last, events, expected_win in ((0, records, 0), (1, records, 0), (1, records[:7], 1)):
            bld = TuliCorpseJclTests().load(events, boss="阿史那承庆(139323)")
            bld.info.battleTime, bld.info.sumTime, bld.info.server = 1796017000, events[-1][0]-1000, "测试服"
            config = make_config()
            config.item["actor"]["failthreshold"] = 10
            with patch.object(socket, "connect", side_effect=AssertionError("offline")), redirect_stdout(io.StringIO()):
                actor = ActorProReplayer(config, ["test.jcl",0,last], "", {"test.jcl":bld}, ValidationWindow())
                self.assertEqual(actor.FirstStageAnalysis(), 0)
                actor.SecondStageAnalysis()
            self.assertEqual(actor.win, expected_win)
            if not expected_win:
                self.assertEqual(actor.detail["winEvidence"], [])
