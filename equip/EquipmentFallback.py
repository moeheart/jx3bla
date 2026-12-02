"""Reference equipment averages for missing current-season JCL equipment."""
from copy import deepcopy
from functools import lru_cache
import json
import math

from equip.CangshengAttributeData import (
    PRIMARY, RESOURCE_ROOT, adapt_youluo_equipment, adapt_youluo_ratings, kungfu_data,
    make_base_attributes, profile_school, school_matches, static_attributes,
)
from tools.Attribute import CURRENT_GAME_EDITION
from tools.Functions import getOccType


EQUIPMENT_FALLBACK_WARNING = "装备读取失败，数值仅供参考"
REQUIRED_EQUIPMENT_SLOTS = frozenset(map(str, range(2, 13))) | {"0"}


def missing_equipment_slots(equipment):
    return sorted(slot for slot in REQUIRED_EQUIPMENT_SLOTS
                  if not isinstance(equipment.get(slot), dict)
                  or str(equipment[slot].get("id", "")).strip() in ("", "0"))


def valid_equipment_stats(equipment):
    return (bool(equipment) and all(key.startswith('at') and type(value) in (int, float) and math.isfinite(value)
                                    for key, value in equipment.items())
            and any(value > 0 for value in equipment.values()))


@lru_cache(maxsize=1)
def average_equipment_data():
    return json.loads((RESOURCE_ROOT / "average_equipment.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _primary_stat(occ):
    # Use the same current-client main-stat conversion that the panel applies.
    for row in kungfu_data()['occupations'][occ]['raw_attributes']:
        source, _, target = row['attribute'].partition('_TO_')
        if source.title() in PRIMARY and target.endswith(('ATTACK_POWER_COF', 'THERAPY_POWER_COF')):
            return 'at' + source.title() + 'Base'
    raise ValueError('缺少心法主属性换算：' + occ)


_SCHOOL_STATS = ('AttackPowerBase', 'CriticalStrike', 'CriticalDamagePowerBase', 'OvercomeBase')
_SCOPES = ('Physics', 'Solar', 'Lunar', 'Neutral', 'Poison', 'Magic', 'SolarAndLunar')


def _role_equipment(equipment, donor_occ, occ):
    """Translate equivalent item budgets before averaging different kungfus."""
    if occ.rstrip('w') == donor_occ.rstrip('w') or static_attributes(occ).get('atAdaptAttributeType') == 1:
        # 幽罗 natively adapts the original gear, including weapon damage, once.
        return equipment
    source, target = profile_school(donor_occ), profile_school(occ)
    if static_attributes(donor_occ).get('atAdaptAttributeType') == 1:
        equipment = adapt_youluo_ratings(adapt_youluo_equipment(equipment))
    result = equipment.copy()
    old, new = _primary_stat(donor_occ), _primary_stat(occ)
    if old != new:
        result[old], result[new] = equipment.get(new, 0), equipment.get(old, 0)
    dual = occ.rstrip('w') in ('10d', '10t')
    if source != target or (dual and donor_occ.rstrip('w') not in ('10d', '10t')):
        for stat in _SCHOOL_STATS:
            translated = 0
            for scope in _SCOPES:
                key = 'at' + scope + ('Overcome' if (scope, stat) == ('Magic', 'OvercomeBase') else stat)
                if key not in equipment:
                    continue
                if scope == 'Magic' and source != 'Physics' and target != 'Physics':
                    continue  # Generic internal ratings apply to both kungfus.
                amount = result.pop(key)
                if school_matches(scope, source):
                    translated += amount
            if translated:
                schools = ('Solar', 'Lunar') if dual else (target,)
                for school in schools:
                    key = 'at' + school + stat
                    result[key] = result.get(key, 0) + translated
    return result


def _role_average(occ, samples, kind):
    total = {}
    count = 0
    for donor_occ, equipment, weight in samples:
        if getOccType(donor_occ) != getOccType(occ):
            continue
        if weight <= 0 or not valid_equipment_stats(equipment):
            continue
        for key, value in _role_equipment(equipment, donor_occ, occ).items():
            total[key] = total.get(key, 0) + weight * value
        count += weight
    if not count:
        return None
    base = make_base_attributes({key: value / count for key, value in total.items()}, occ)
    base['_estimated'] = {'kind': kind, 'occ': occ, 'role': getOccType(occ), 'sampleCount': count,
                          'warning': EQUIPMENT_FALLBACK_WARNING, 'staticOnly': True}
    base['_baseSource'] += '; ' + kind
    return base


def make_average_base_attributes(occ, teammates=()):
    """Average equipment only, then apply this exact kungfu's client profile.

    Prefer this fight's equipped teammates in the same role. If none exist,
    use recorded current-season equipment for the same kungfu, then role.
    """
    if occ not in kungfu_data()['occupations']:
        return None
    reference = _role_average(occ, teammates, 'team-role-average')
    if reference is not None:
        return reference
    data = average_equipment_data()
    if data.get("gameEdition") != CURRENT_GAME_EDITION or data.get("level") != 50:
        raise ValueError("Average equipment is not a current formal 50-level profile")
    sample_occ = occ if occ in data["occupations"] else data.get("aliases", {}).get(occ)
    sample = data["occupations"].get(sample_occ)
    if sample is None:
        samples = ((key, row['equipment'], row['sampleCount']) for key, row in data['occupations'].items())
        reference = _role_average(occ, samples, 'recorded-role-average')
        if reference is not None:
            reference['_estimated']['sourceDates'] = list(data['sourceDates'])
        return reference
    equipment = sample["equipment"]
    if sample["sampleCount"] <= 0 or not valid_equipment_stats(equipment):
        raise ValueError("Invalid average equipment profile: " + occ)
    base = make_base_attributes(equipment, occ)
    base["_estimated"] = {
        "kind": "average-equipment", "occ": occ, "sampleOcc": sample_occ,
        "sampleCount": sample["sampleCount"],
        "sourceDates": deepcopy(sample.get("sourceDates", data.get("sourceDates", []))),
        "warning": EQUIPMENT_FALLBACK_WARNING,
        "staticOnly": True,
        "unmodeledEffectTypes": deepcopy(sample.get("unmodeledEffectTypes", [])),
    }
    base["_baseSource"] += "; average equipment from current formal-server JCL"
    return base
