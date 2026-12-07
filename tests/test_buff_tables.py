"""Regression coverage for extraction and replay table selection."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from data.DataContent import OverallData, SingleDataBuff
from equip.AttributeDisplay import AttributeDisplay
from replayer import Name
from replayer.CombatTracker import CombatTracker, getResistedAmounts
from replayer.OpeningBoosts import OpeningBoost, infer_opening_boosts
from release.NameGenerator import build_tables, parse_buff
from tools.Attribute import COEFF50, CURRENT_GAME_EDITION


RESOURCE = Path(__file__).resolve().parents[1] / "equip/resources/cangshengtf"


def buff(*attributes):
    row = {"ID": "123", "Level": "3"}
    for index, (attribute, value) in enumerate(attributes, 1):
        row["BeginAttrib%d" % index] = attribute
        row["BeginValue%dA" % index] = str(value)
    return row


class BuffGenerationTests(unittest.TestCase):
    def test_multiple_attributes_levels_and_fraction(self):
        row = buff(("atTherapyPowerBase", 20), ("atTherapyPowerBase", 7),
                   ("atAllDamageAddPercent", "102.4"))
        row.update(ActiveAttrib1="atPhysicsAttackPowerBase", ActiveValue1A="999")
        _, boost, _, therapy = parse_buff(row)
        self.assertEqual(boost["atTherapyPowerBase"], 27)
        self.assertEqual(boost["atAllDamageAddPercent"], 102.4)
        self.assertNotIn("atPhysicsAttackPowerBase", boost)
        self.assertEqual(therapy["atTherapyPowerBase"], 27)

    def test_absorb_coefficient_and_therapy_absorb_are_not_damage_shields(self):
        self.assertFalse(parse_buff(buff(("atDamageAbsorbShieldCoefficient", 102)))[0])
        self.assertFalse(parse_buff(buff(("atGlobalTherapyAbsorb", 200)))[0])
        self.assertTrue(parse_buff(buff(("atGlobalDamageAbsorbBySelfMaxLife", 0)))[0])

    def test_single_school_is_not_global_and_invalid_numbers_fail(self):
        resistance = parse_buff(buff(("atLunarDamageCoefficient", -307)))[2]
        self.assertEqual(resistance, {"Lunar": 307})
        with self.assertRaises(ValueError):
            parse_buff(buff(("atAllDamageAddPercent", "bad")))
        self.assertFalse(parse_buff(buff(("atPhysicsDamageCoefficient", "")))[2])

    def test_full_regeneration_matches_committed_tables(self):
        for key, value in build_tables(RESOURCE).items():
            self.assertEqual(value, getattr(Name, key), key)

    def test_current_source_and_verified_regressions(self):
        manifest = json.loads((RESOURCE / "source_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["client_version"], "1.6.0.10009")
        self.assertEqual(manifest["client_mode"], "zhcn_hd")
        self.assertEqual(manifest["game_edition"], CURRENT_GAME_EDITION)
        core_files = set(manifest["core_update"]["files"])
        self.assertEqual(len(core_files), 14)
        for source in manifest["files"]:
            self.assertEqual(hashlib.sha256((RESOURCE / source["name"]).read_bytes()).hexdigest(), source["sha256"])
            if source["name"] in core_files:
                self.assertEqual(source["client_version"], "1.6.0.10009")
                self.assertEqual(source["extraction_date"], "2026-10-29")
                self.assertIn("hd-20261029", source["source_path"])
        # These same-name strain buffs must stay on their precise IDs/levels.
        for identifier in (29294, 20938, 23543):
            self.assertEqual(Name.BOOST_DICT["2,%d,1" % identifier], {"atStrainBase": 7})
        self.assertEqual(Name.BOOST_DICT["2,23107,1"]["atStrainBase"], 34)
        self.assertEqual(Name.BOOST_DICT["2,2197,4"]["atAgilityBasePercentAdd"], 307)
        self.assertEqual(Name.BOOST_DICT["2,22847,5"]["atPhysicsShieldBase"], 0)
        self.assertNotIn("2,9336,1", Name.RESIST_DICT)
        self.assertEqual(Name.RESIST_DICT["2,33086,30"], 307)
        self.assertEqual(Name.RESIST_DICT["2,33086,15"], 154)
        self.assertIn("2,9337,2", Name.THERAPY_DICT)
        self.assertAlmostEqual(COEFF50["会心"], 9.609 * 990)
        self.assertAlmostEqual(COEFF50["加速"], 10.21 * 990)


class ReplayProfileTests(unittest.TestCase):
    def tracker(self, map_name, players=False, opening=None):
        info = OverallData()
        info.map, info.battleTime, info.skill = map_name, 1793577600, {}
        history = SimpleNamespace(badPeriodDpsLog=[], badPeriodHealerLog=[], critPeriodHealerLog=[],
                                  critPeriodSum=0, mainTargets=[], startTime=0, finalTime=10000)
        if players:
            info.player = {name: SimpleNamespace(name=name, occ="4p") for name in ("target", "a", "b", "shield")}
        return CombatTracker(info, history, {name: "4p" for name in info.player}, {}, {},
                             opening or {},
                             {name: None for name in info.player}, boss="阿史那承庆")

    def event(self, source="a", slot="1", stack=1, time=1000, level=15, id="33086", valid=None):
        item = ["0", "0", "0", str(time), "13", {"1": "target", "2": "false", "3": slot,
                "4": "true", "5": id, "6": str(stack), "7": "0", "9": str(level), "10": source}]
        result = SingleDataBuff()
        if valid is not None:
            item[5]["11"] = "true" if valid else "false"
        result.setByJcl(item)
        return result

    def test_runtime_uses_formal_tables_and_reports_missing_targets(self):
        tracker = self.tracker("25人普通洛阳之战")
        self.assertIs(tracker.boostDict, Name.BOOST_DICT)
        self.assertIs(tracker.resistDict, Name.RESIST_BY_SCHOOL_DICT)
        self.assertEqual(tracker.bosslvl, 53)
        self.assertEqual(tracker.rdpsStatus["gameEdition"], CURRENT_GAME_EDITION)
        tracker.export(10000, 10000, 10000, {})
        self.assertEqual(tracker.generateJson()["rdps"]["status"], "incomplete")

    def test_school_reduction_and_unknown_absorbed_school(self):
        only_lunar = {"buff": ["player", 0, {"Lunar": 512}]}
        self.assertEqual(getResistedAmounts({"0": "100"}, only_lunar, 100), {})
        self.assertEqual(getResistedAmounts({"3": "100"}, only_lunar, 100), {"buff": 100})
        self.assertEqual(getResistedAmounts({}, only_lunar, 0, 100), {})
        uniform = {"buff": ["player", 0, {school: 512 for school in ("Physics", "Solar", "Lunar", "Neutral", "Poison")} ]}
        self.assertEqual(getResistedAmounts({}, uniform, 0, 100), {"buff": 100})

    def test_unknown_school_does_not_ignore_school_specific_effects(self):
        buffs = {"global": ["a", 0, {school: 256 for school in ("Physics", "Solar", "Neutral", "Lunar", "Poison")}],
                 "lunar": ["b", 0, {"Lunar": 256}]}
        self.assertEqual(getResistedAmounts({}, buffs, 0, 100), {})

    def test_signed_vulnerability_full_reduction_and_mixed_school_damage(self):
        buffs = {"reduce": ["a", 0, {"Physics": 512}], "vulnerable": ["b", 0, {"Physics": -256}]}
        self.assertEqual(getResistedAmounts({"0": "300"}, buffs, 300), {"reduce": 200})
        buffs["vulnerable"][2]["Physics"] = -768
        self.assertEqual(getResistedAmounts({"0": "500"}, buffs, 500), {"reduce": 200})
        buffs["vulnerable"][2]["Physics"] = 512
        self.assertEqual(getResistedAmounts({"0": "1"}, buffs, 1), {})
        mixed = {"physical": ["a", 0, {"Physics": 512}], "lunar": ["b", 0, {"Lunar": 256}]}
        self.assertEqual(getResistedAmounts({"0": "100", "3": "300"}, mixed, 400, 200),
                         {"physical": 100, "lunar": 100})

    def test_shared_reduction_preserves_slots_sources_and_removes_one(self):
        tracker = self.tracker("25人普通洛阳之战", players=True)
        tracker.shieldDict["target"] = "shield"
        tracker.recordBuff(self.event(source="a", slot="11"))
        tracker.recordBuff(self.event(source="b", slot="12"))
        tracker.recordBuff(self.event(source="a", slot="13"))
        records = tracker.resistBuff["target"]
        self.assertEqual(len(records), 3)
        self.assertEqual([record[0] for record in records.values()], ["a", "b", "a"])
        self.assertTrue(all(record[3] == "2,33086,15" for record in records.values()))
        tracker.recordBuff(self.event(source="a", slot="11", stack=0, time=1100))
        tracker.checkRemoveBuff(1149)
        self.assertEqual(len(records), 3)
        tracker.checkRemoveBuff(1150)
        self.assertEqual(len(records), 2)
        self.assertNotIn(("2,33086,15", "slot", "11"), records)
        self.assertIn(("2,33086,15", "slot", "12"), records)
        # A refresh cancels only that slot's delayed removal.
        tracker.recordBuff(self.event(source="b", slot="12", stack=0, time=1200))
        tracker.recordBuff(self.event(source="b", slot="12", time=1220))
        tracker.checkRemoveBuff(1250)
        self.assertEqual(len(records), 2)
        tracker.recordSkill(SimpleNamespace(id="999", level=1, scheme=1, full_id="1,999,1", caster="a",
                            target="target", time=1300, damage=100, damageEff=100, heal=0, healEff=0,
                            effect=0, fullResult={"0": "100", "13": "100"}))
        first = tracker.timing.scorer.export(10000, tracker.info, {})["player"]
        # b 最近一次重新生效，同强时优先。移除 b 后第二击才归 a。
        self.assertEqual(tracker.timing.audit["mitigationUnattributed"], 0)
        self.assertIn("mitigation,2,33086,15", first["b"]["skill"])
        self.assertNotIn("a", first)
        tracker.recordBuff(self.event(source="b", slot="12", stack=0, time=1350, valid=False))
        tracker.recordSkill(SimpleNamespace(id="999", level=1, scheme=1, full_id="1,999,1", caster="a",
                            target="target", time=1500, frame=2, damage=100, damageEff=100, heal=0, healEff=0,
                            effect=0, fullResult={"0":"100","13":"100"}))
        result = tracker.timing.scorer.export(10000, tracker.info, {})["player"]
        self.assertIn("mitigation,2,33086,15", result["a"]["skill"])
        self.assertEqual(first["b"]["sum"], result["b"]["sum"])
        self.assertNotIn("shield", result)

    def test_new_unknown_level_does_not_use_zero_level_numeric_effect(self):
        new = self.tracker("25人普通洛阳之战", players=True)
        new.resistDict = {"2,33086,0": {"Physics": 102}}
        new.recordBuff(self.event(level=999))
        self.assertEqual(new.resistBuff["target"], {})

    def test_qiusu_removing_old_slot_preserves_new_live_instance(self):
        tracker = self.tracker("25人普通洛阳之战", players=True)
        tracker.recordBuff(self.event(source='a', slot='81635', id='29294', level=1, stack=81, valid=True))
        counter = tracker.boostCounter['target']
        # The actual clear deletes another slot while 81635 is still active.
        tracker.recordBuff(self.event(source='a', slot='81771', id='29294', level=1, stack=0, time=1100))
        key = ('2,29294,1', 'slot', '81635')
        self.assertEqual(counter.boost[key]['effect']['atStrainBase'], 567)
        tracker.recordBuff(self.event(source='a', slot='81635', id='29294', level=1, stack=81, valid=False, time=1200))
        self.assertEqual(counter.boost, {})
        tracker.recordBuff(self.event(source='a', slot='81635', id='29294', level=1, stack=81, valid=True, time=1300))
        self.assertIn(key, counter.boost)

    def test_boost_expiry_and_refresh_use_log_end_frame(self):
        tracker = self.tracker('25人普通洛阳之战', players=True)
        buff = self.event(id='29294', level=1, stack=81)
        buff.frame, buff.end = 100, 116  # One second remaining at t=1000.
        tracker.recordBuff(buff)
        counter = tracker.boostCounter['target']
        tracker.checkRemoveBuff(1999)
        self.assertTrue(counter.boost)
        buff.time, buff.frame, buff.end = 1900, 114, 146
        tracker.recordBuff(buff)  # Refreshed expiry is t=3900, not t=2000.
        tracker.checkRemoveBuff(2000)
        self.assertTrue(counter.boost)
        tracker.checkRemoveBuff(3900)
        self.assertFalse(counter.boost)

    def test_only_eligible_recipients_and_actual_first_strength_are_inferred(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a', 'b', 'absent')}
        def qiu(source, target, stack, time, **kwargs):
            event = self.event(source=source, id='29294', level=1, stack=stack, time=time, **kwargs)
            event.target = target
            return event
        events = [qiu('a', 'target', 95, 1, valid=False), qiu('a', 'a', 74, 10000),
                  qiu('b', 'target', 87, 70000), qiu('a', 'target', 100, 80000),
                  self.event(source='a', id='20854', level=1, stack=95, time=90000)]
        openings = infer_opening_boosts(events, players, 0, 100000)
        self.assertEqual(openings, {'a': {'2,29294,1': OpeningBoost('a', 74, 60000, '1')},
                                    'target': {'2,29294,1': OpeningBoost('b', 87, 60000, '1')}})

    def test_precise_prepull_state_including_deletion_and_expiry(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a', 'b')}
        pre = self.event(id='29294', level=1, stack=87, time=-5000)
        pre.frame, pre.end = 100, 196
        late = self.event(id='29294', level=1, stack=100, time=6000)
        self.assertEqual(infer_opening_boosts([pre, late], players, 0, 80000)['target']['2,29294,1'],
                         OpeningBoost('a', 87, 1000, '1'))
        deleted = self.event(id='29294', level=1, stack=0, time=-200)
        self.assertFalse(infer_opening_boosts([pre, deleted, late], players, 0, 80000))
        pre.end = 132
        self.assertFalse(infer_opening_boosts([pre, late], players, 0, 80000))

    def test_landing_skill_and_real_base_can_recover_a_buffless_pull(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a', 'b')}
        def hit(skill, source='a', target='target'):
            return SimpleNamespace(dataType='Skill', time=1000, scheme=1, id=skill, target=target,
                                   caster=source, effect=0)
        base = {'a': {'根骨': 7000, '_raw': {'atSpiritBase': 3500, 'atBasePotentialAdd': 100}}}
        self.assertFalse(infer_opening_boosts([hit('6894')], players, 0, 80000, base))
        players['a'].qx = {'9': {'2': '31208'}}
        for skill, effect, expires in [('6894', '29294', 60000), ('33330', '20938', 24000),
                                       ('100120', '71435', 60000), ('101498', '71438', 80000)]:
            with self.subTest(skill=skill):
                self.assertEqual(infer_opening_boosts([hit(skill)], players, 0, 80000, base),
                                 {'target': {'2,%s,1' % effect: OpeningBoost('a', 80, expires)}})
        base['a']['_estimated'] = {}
        self.assertFalse(infer_opening_boosts([hit('100120')], players, 0, 80000, base))
        del base['a']['_estimated']
        base['b'] = base['a']
        self.assertFalse(infer_opening_boosts([hit('100120'), hit('100120', 'b')], players, 0, 80000, base))

    def test_removed_opening_slot_does_not_resurrect_or_remove_a_real_refresh(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a', 'b')}
        remove = self.event(id='29294', level=1, stack=0, time=1200, slot='old', valid=False)
        remove.delete = 'true'
        new = self.event(id='29294', level=1, stack=87, time=2000, slot='new')
        openings = infer_opening_boosts([remove, new], players, 0, 10000)
        self.assertEqual(openings['target']['2,29294,1'], OpeningBoost('a', 87, 10000, 'old'))
        tracker = self.tracker('25人普通洛阳之战', players=True, opening=openings)
        counter = tracker.boostCounter['target']
        tracker.recordBuff(remove)
        self.assertFalse(counter.boost)
        tracker.recordBuff(new)
        remove.time = 3000
        tracker.recordBuff(remove)
        self.assertEqual(len(counter.boost), 1)
        tracker.recordDeath(SimpleNamespace(id='target', time=4000))
        self.assertFalse(counter.boost)
        self.assertEqual(counter.boostCover['2,29294,1'].buffTimeIntegral(), 87 * (1200 + 2000))

    def test_opening_expires_once_and_never_removes_new_real_slots(self):
        seed = {'target': {'2,29294,1': OpeningBoost('a', 72, 3000)}}
        tracker = self.tracker('25人普通洛阳之战', players=True, opening=seed)
        counter = tracker.boostCounter['target']
        refresh = self.event(id='29294', level=1, stack=95, time=2000, slot='new')
        tracker.recordBuff(refresh)
        tracker.checkRemoveBuff(3000)
        self.assertEqual([entry['stack'] for entry in counter.boost.values()], [95])
        tracker = self.tracker('25人普通洛阳之战', players=True, opening=seed)
        tracker.checkRemoveBuff(6000)
        self.assertFalse(tracker.boostCounter['target'].boost)

    def test_death_caps_the_opening_but_not_a_later_grant(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a')}
        events = [SimpleNamespace(dataType='Death', time=500, id='target'),
                  self.event(id='29294', level=1, stack=87, time=1500)]
        self.assertEqual(infer_opening_boosts(events, players, 0, 60000),
                         {'target': {'2,29294,1': OpeningBoost('a', 87, 500, '1')}})

    def test_prepull_skill_hit_uses_remaining_time_and_cannot_cross_death(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a')}
        base = {'a': {'_raw': {'atSpiritBase': 4500}}}
        hit = SimpleNamespace(dataType='Skill', time=-11000, scheme=1, id='6251', target='target',
                              caster='a', effect=0)
        death = SimpleNamespace(dataType='Death', time=-10000, id='target')
        self.assertEqual(infer_opening_boosts([hit], players, 0, 60000, base),
                         {'target': {'2,20938,1': OpeningBoost('a', 100, 13000)}})
        self.assertFalse(infer_opening_boosts([hit, death], players, 0, 60000, base))

    def test_only_sustainable_tank_buffs_are_seeded_and_exclusive_group_is_granted_once(self):
        players = {name: SimpleNamespace(qx={}) for name in ('a', 'b', 'target')}
        events = [self.event(id=id, level=1, stack=88, time=time)
                  for time, id in enumerate(('33210', '71690', '70160', '71436', '8504', '70489', '71433'), 1)]
        self.assertEqual(infer_opening_boosts(events, players, 0, 60000),
                         {'target': {'2,8504,1': OpeningBoost('a', 88, 30000, '1')}})
        hit = SimpleNamespace(dataType='Skill', time=1200, scheme=1, id='101340', target='target',
                              caster='b', effect=0)
        base = {'b': {'_raw': {'atVitalityBase': 9504}}}
        opening = infer_opening_boosts([hit], players, 0, 60000, base)
        self.assertEqual(opening['target']['2,70489,1'], OpeningBoost('b', 99, 15000))
        hit.id = '102355'
        self.assertEqual(infer_opening_boosts([hit], players, 0, 60000, base),
                         {'target': {'2,71433,2': OpeningBoost('b', 99, 60000)}})
        tracker = self.tracker('25人普通洛阳之战', players=True, opening=opening)
        tracker.recordBuff(events[4])
        self.assertEqual([boost['id'] for boost in tracker.boostCounter['target'].boost.values()], ['2,8504,1'])

    def test_chaosheng_uses_only_the_channelled_self_tail(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a')}
        burst = self.event(id='4246', level=2, stack=76, time=1000)
        burst.frame, burst.end = 32, 64
        self_burst = self.event(id='4246', level=2, stack=76, time=2000)
        self_burst.target, self_burst.frame, self_burst.end = 'a', 48, 96
        self.assertFalse(infer_opening_boosts([burst, self_burst], players, 0, 360000))
        players['a'].qx = {'1': {'2': '14678'}}
        base = {'a': {'_raw': {'atVitalityBase': 7300}}}
        self.assertEqual(infer_opening_boosts([burst, self_burst], players, 0, 360000, base),
                         {'a': {'2,4246,2': OpeningBoost('a', 7, 300000)}})
        players['a'].qx.clear()
        tail = self.event(id='4246', level=2, stack=7, time=10000, slot='tail')
        tail.target, tail.frame, tail.end = 'a', 200, 4996
        self.assertEqual(infer_opening_boosts([burst, self_burst, tail], players, 0, 360000),
                         {'a': {'2,4246,2': OpeningBoost('a', 7, 300000, 'tail')}})

    def test_non_sustainable_peer_replaces_an_opening_without_getting_one(self):
        players = {name: SimpleNamespace(qx={}) for name in ('target', 'a')}
        for sustained, level, short, short_level in [('71433', 2, '71433', 1),
                                                      ('23543', 1, '16911', 1), ('4246', 2, '4246', 1)]:
            with self.subTest(effect=sustained):
                long = self.event(source='target', id=sustained, level=level, stack=7, time=10000, slot='long')
                long.frame, long.end = 16, 4600
                burst = self.event(id=short, level=short_level, stack=76, time=1000, slot='short')
                key = '2,%s,%s' % (sustained, level)
                opening = infer_opening_boosts([burst, long], players, 0, 60000)
                self.assertEqual(set(opening['target']), {key})
                tracker = self.tracker('25人普通洛阳之战', players=True, opening=opening)
                tracker.recordBuff(burst)
                counter = tracker.boostCounter['target']
                self.assertEqual([entry['id'] for entry in counter.boost.values()], [burst.full_id])
                tracker.recordBuff(long)
                self.assertEqual([entry['id'] for entry in counter.boost.values()], [key])
                long.time, burst.time = -2000, -1000
                self.assertFalse(infer_opening_boosts([long, burst], players, 0, 60000))

    def test_other_zyhr_cast_cannot_replace_existing_buff_provider(self):
        tracker = self.tracker('25人普通洛阳之战', players=True)
        tracker.recordBuff(self.event(source='a', id='20854', level=1, stack=84))
        cast = SimpleNamespace(id='27674', level=1, scheme=1, full_id='1,27674,1', caster='b',
            target='target', time=1100, damage=0, damageEff=0, heal=0, healEff=0, effect=0, fullResult={})
        tracker.recordSkill(cast)
        self.assertEqual(tracker.boostCounter['target'].zyhr, 'a')
        tracker.recordBuff(self.event(source='b', slot='2', id='20854', level=1, stack=84, time=1200))
        self.assertEqual(tracker.boostCounter['target'].zyhr, 'b')

    def test_first_zyhr_proc_uses_cast_until_buff_record_arrives(self):
        tracker = self.tracker('25人普通洛阳之战', players=True)
        cast = SimpleNamespace(id='27674', level=1, scheme=1, full_id='1,27674,1', caster='b',
            target='target', time=1100, damage=0, damageEff=0, heal=0, healEff=0, effect=0, fullResult={})
        tracker.recordSkill(cast)
        self.assertEqual(tracker.boostCounter['target'].zyhr, 'b')
        tracker.recordBuff(self.event(source='a', id='20854', level=1, stack=84, time=1200))
        self.assertEqual(tracker.boostCounter['target'].zyhr, 'a')

    def test_nonzero_stack_invalid_instance_stops_immediately_and_can_reactivate(self):
        tracker = self.tracker("25人普通洛阳之战", players=True)
        tracker.recordBuff(self.event(slot="248", valid=True))
        tracker.recordBuff(self.event(slot="249", source="b", valid=True))
        invalid = self.event(slot="248", valid=False, time=1100)
        self.assertEqual(invalid.stack, 1)
        tracker.recordBuff(invalid)
        records = tracker.resistBuff["target"]
        self.assertEqual(list(records), [("2,33086,15", "slot", "249")])
        tracker.recordBuff(self.event(slot="248", valid=True, time=1200))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[("2,33086,15", "slot", "248")][0], "a")

    def test_shield_instance_validity_preserves_other_source_and_canonical_name(self):
        tracker = self.tracker("25人普通洛阳之战", players=True)
        tracker.recordBuff(self.event(id="9334", level=1, slot="11", valid=True))
        tracker.recordBuff(self.event(id="9334", level=1, slot="12", source="b", valid=True))
        tracker.recordBuff(self.event(id="9334", level=1, slot="11", valid=False, time=1100))
        self.assertEqual(list(tracker.absorbBuff["target"]), [("2,9334,1", "slot", "12")])
        tracker.recordSkill(SimpleNamespace(id="999", level=1, scheme=1, full_id="1,999,1", caster="a",
                            target="target", time=1200, damage=0, damageEff=0, heal=0, healEff=0,
                            effect=0, fullResult={"9": "100"}))
        result = tracker.timing.scorer.export(10000, tracker.info, {})["player"]
        self.assertIn("shield,2,9334,1", result["b"]["skill"])
        self.assertNotIn("a", result)

    def test_panel_includes_response_heals_and_confines_sidecar_corrections_to_hps(self):
        tracker = self.tracker("25人普通洛阳之战", players=True)
        def heal(skill, effective):
            return SimpleNamespace(time=2000, target="target", caster="a", effect=0,
                                   full_id=skill, heal=1000, healEff=effective)
        tracker.recordPanelHeal(heal('"1,29748,1"', 125))
        tracker.recordPanelHeal(heal('"1,23951,70"', 50))
        tracker.recordPanelHeal(heal('"2,631,29"', 100))
        native, totals, mismatch = tracker.getPanelHps(2999, {"a": 1.999})
        self.assertEqual(native["player"]["a"]["hps"],275)
        self.assertEqual(native["player"]["a"]["adjustedTime"],1000)
        self.assertIsNone(totals)
        self.assertFalse(mismatch)
        tracker.info.panelHealingLedger = {"a": {"1,29748,1": 137, "1,23951,70": 50, "2,631,29": 100}}
        matched, totals, mismatch = tracker.getPanelHps(2999, {})
        row = matched["player"]["a"]
        self.assertEqual((row["hps"], row["sum"], row["adjustedTime"]), (95,287,2999))
        self.assertEqual(sum(entry["sum"] for entry in row["namedSkill"].values()),287)
        self.assertFalse(row["targetsAvailable"])
        self.assertEqual(row["namedTarget"],{})
        self.assertEqual((totals,mismatch),({"a":287},{"a"}))
        self.assertNotIn("num", row["skill"]['"1,29748,1"'])

    def test_panel_preserves_signed_effective_and_healing_before_npc_entry(self):
        tracker = self.tracker("25人普通洛阳之战", players=True)
        def event(frame, target, effective):
            return SimpleNamespace(time=frame*63, frame=frame, target=target, caster="a", effect=0,
                                   full_id='"1,23951,122"', heal=3995, healEff=effective)
        tracker.recordPanelHeal(event(1, "a", -17099))
        signed_raw = event(2, "a", -6570)
        signed_raw.heal = -6570
        tracker.recordPanelHeal(signed_raw)
        tracker.recordPanelHeal(event(17, "pet", 2001))
        tracker.recordPanelHeal(event(20, "pet", 2001))
        hps, _, _ = tracker.getPanelHps(1000, {})
        self.assertEqual(hps["player"]["a"]["sum"],-13097)
        tracker.info.panelHealingLedger = {"a": {"1,23951,122": -15098}}
        hps, _, mismatch = tracker.getPanelHps(1000, {})
        self.assertEqual(hps["player"]["a"]["sum"],-15098)
        self.assertEqual(mismatch, {"a"})

    def test_new_equipment_does_not_make_up_a_panel(self):
        display = AttributeDisplay()
        self.assertEqual(display.status["status"], "supported")
        self.assertIsNone(display.GetBaseAttrib("", "22h"))
        self.assertIsNone(display.GetPanelAttrib("", "22h"))
        self.assertIsNone(display.Display("", "22h"))
        self.assertEqual(display.ac.CalculateAll(""), {})
        self.assertEqual(display.GetRawEquipmentFeature("7,112206")["atPhysicsShieldBase"], 29)
        with self.assertRaises(KeyError):
            display.GetRawEquipmentFeature("7,999999999")


if __name__ == "__main__":
    unittest.main()
