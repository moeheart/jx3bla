"""Infer one opening grant of maintainable tank/healer buffs from JCL recipients."""
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class OpeningBuffRule:
    milliseconds: int
    attribute: str
    per_stack: int
    skill_hits: tuple = ()
    talent: str = ""


# Exact formal-server level-50 effects. Left Spin gains 24s per cast, up to
# 120s from repeated casts. The cap of 100 belongs to strength, not duration.
SELF_CHAOSHENG = "2,4246,2"
RULES = {
    "2,29294,1": OpeningBuffRule(60000, "atSpiritBase", 45, ("6894", "22792", "3038", "26666", "32750"), "31208"),  # 秋肃
    "2,20938,1": OpeningBuffRule(24000, "atSpiritBase", 45, ("6251", "33330", "44541", "44542")),  # 左旋右转
    "2,23543,1": OpeningBuffRule(60000, "atSpiritBase", 45, ("14138", "14139", "14389", "14393"), "18819"),  # 庄周梦
    "2,6214,1": OpeningBuffRule(25000, "atVitalityBase", 96, ("6617",)),  # 禅语
    "2,8504,1": OpeningBuffRule(30000, "atVitalityBase", 96, ("13423",)),  # 振奋
    "2,70684,1": OpeningBuffRule(24000, "atSpiritBase", 45, ("100461",)),  # 罗裳·悟
    "2,71435,1": OpeningBuffRule(60000, "atSpiritBase", 45, ("100120",)),  # 秋肃·悟
    "2,71437,1": OpeningBuffRule(60000, "atSpiritBase", 45, ("102349",)),  # 金缕·悟
    "2,71438,1": OpeningBuffRule(90000, "atSpiritBase", 45, ("101498",)),  # 濯莲·悟
    "2,70489,1": OpeningBuffRule(15000, "atVitalityBase", 96, ("101340",)),  # 盾挡·悟·奇卷
    "2,71417,1": OpeningBuffRule(20000, "atVitalityBase", 96, ("102333",)),  # 狮吼·悟
    "2,71433,2": OpeningBuffRule(60000, "atVitalityBase", 96, ("102355",)),  # 净琉璃·悟，圣焰令
    SELF_CHAOSHENG: OpeningBuffRule(300000, "atVitalityBase", 960, talent="14678"),  # 圣浴明心完整引导后的自身朝圣
}
SKILL_EFFECTS = {skill: effect for effect, rule in RULES.items() for skill in rule.skill_hits}
ZHUANGZHOU_HOTS = {"9454", "9457", "9459", "9462", "9463", "9466"}
# Formal buff/buff2.tab, same AppendType and GlobalExclude=1. The two lion
# roar scripts also refuse a recipient already carrying the other aura.
# A short or different-level peer may replace a grant without being eligible
# for its own inferred opening.
EXCLUSIVE_OPENINGS = {"2,8504,1": "2,70489,1", "2,70489,1": "2,8504,1",
                      "2,6214,1": "2,71417,1", "2,71417,1": "2,6214,1",
                      "2,4246,1": SELF_CHAOSHENG, SELF_CHAOSHENG: "2,4246,1",
                      "2,71433,1": "2,71433,2", "2,71433,2": "2,71433,1",
                      "2,16911,1": "2,23543,1", "2,23543,1": "2,16911,1"}
TRACKED_GROUPS = RULES.keys() | EXCLUSIVE_OPENINGS.keys()


@dataclass(frozen=True)
class OpeningBoost:
    source: str
    stack: int
    expires: float
    slot: str | None = None


def panel_stack(rule, base):
    # nSpiritBase/nVitalityBase are the flat base values. The displayed
    # final primary stat can include percentage multipliers from kungfu.
    if not base or "_estimated" in base:
        return 0
    if set(base.get("_warnings", ())) - set(base.get("_unmodeledEffects", ())):
        return 0
    raw = base.get("_raw", {})
    value = raw.get(rule.attribute, 0)
    if rule.attribute == "atSpiritBase":
        value += raw.get("atBasePotentialAdd", 0)
    return min(100, int(value // rule.per_stack))


def infer_opening_boosts(events, players, start, end, base_attributes=None):
    """Return recipient -> exact effect -> opening grant for this encounter.

    A native state recorded before the pull takes precedence. Otherwise use
    the recipient's first buff update or a proven skill hit on that player.
    A known provider's observed strength takes precedence over a gear-derived
    estimate. Neither profession alone nor a hit on a different player proves
    that the skill or its optional talent reached this recipient.
    """
    base_attributes = base_attributes or {}
    strengths = {}
    first_update = {}
    hits = defaultdict(dict)
    for player, details in players.items():
        if any(talent.get("2") == "14678" for talent in getattr(details, "qx", {}).values()):
            hits[player, SELF_CHAOSHENG][player] = start
    before_pull = {}
    deaths = {}
    last_pre_pull_death = {}
    for event in events:
        if event.time > end:
            break
        if event.dataType == "Death":
            if event.time >= start:
                deaths.setdefault(event.id, event.time)
            else:
                last_pre_pull_death[event.id] = event.time
                for (target, _), slots in before_pull.items():
                    if target == event.id:
                        slots.clear()
            continue
        if event.dataType not in ("Skill", "Buff") or event.target not in players or event.caster not in players:
            continue
        target, source = event.target, event.caster
        if event.dataType == "Skill":
            effect = SKILL_EFFECTS.get(event.id)
            if effect and event.scheme == 1 and event.effect != 7:
                # Retain the last pre-pull grant if a later hit only confirms
                # the same provider. A grant in combat supplies no pre-pull timestamp.
                if event.time < start:
                    hits[target, effect][source] = event.time
                else:
                    hits[target, effect].setdefault(source, event.time)
            continue
        effect = event.full_id.strip('"')
        valid = getattr(event, "isValid", True)
        removed = event.delete in (True, "true", "1", 1) or event.stack == 0
        active = valid and not removed and 0 < event.stack <= 100
        if active and event.time < start and effect in EXCLUSIVE_OPENINGS:
            before_pull.setdefault((target, EXCLUSIVE_OPENINGS[effect]), {}).clear()
        if effect not in RULES:
            if event.time >= start and event.id in ZHUANGZHOU_HOTS and active:
                hits[target, "2,23543,1"].setdefault(source, event.time)
            continue
        pair = target, effect
        slot = getattr(event, "instanceID", None)
        frame, end_frame = getattr(event, "frame", 0), getattr(event, "end", 0)
        remaining_ms = (end_frame - frame) * 62.5
        if effect == SELF_CHAOSHENG:
            # Short raid pulses use the same ID and ten times the strength.
            # A long self-grant proves the channel-completion talent even
            # without the caster's talent list or a trustworthy vitality panel.
            if event.time >= start and (target != source or not active or remaining_ms <= 30000):
                continue
            if event.time < start and active and remaining_ms <= 0:
                continue
        if event.time < start:
            slots = before_pull.setdefault(pair, {})
            key = slot if slot is not None else source
            if active:
                duration = remaining_ms if remaining_ms > 0 else RULES[effect].milliseconds
                slots.clear()
                slots[key] = OpeningBoost(source, event.stack, event.time + duration, slot)
            else:
                slots.pop(key, None)
        elif active or removed:
            first_update.setdefault(pair, (source, event.stack if active else 0, slot, event.time))
            if active:
                strengths.setdefault((effect, source), event.stack)

    live_at_pull = {}
    for pair, slots in before_pull.items():
        live = [opening for opening in slots.values() if opening.expires > start]
        if live:
            opening = max(live, key=lambda buff: buff.stack)
            live_at_pull[pair] = opening
            if pair[1] != SELF_CHAOSHENG:
                strengths[pair[1], opening.source] = opening.stack

    result = defaultdict(dict)
    evidence_order = {}
    for target, effect in sorted(first_update.keys() | hits.keys() | live_at_pull.keys()):
        pair = target, effect
        if pair in before_pull:
            opening = live_at_pull.get(pair)
            if not opening:
                continue
            observed = float("-inf")
        else:
            rule = RULES[effect]
            if pair in first_update:
                source, stack, slot, observed = first_update[pair]
            else:
                eligible = []
                for source in hits[pair]:
                    talents = getattr(players[source], "qx", {})
                    if (not rule.talent or (effect, source) in strengths or
                            any(talent.get("2") == rule.talent for talent in talents.values())):
                        eligible.append(source)
                if len(eligible) != 1:
                    continue
                source, stack, slot = eligible[0], 0, None
                observed = hits[pair][source]
            stack = stack or strengths.get((effect, source)) or panel_stack(rule, base_attributes.get(source))
            if not stack:
                continue
            granted = min(start, hits.get(pair, {}).get(source, start))
            if target in last_pre_pull_death and (granted == start or granted <= last_pre_pull_death[target]):
                continue
            opening = OpeningBoost(source, stack, granted + rule.milliseconds, slot)
        expires = min(opening.expires, deaths.get(target, end), end)
        if expires > start:
            result[target][effect] = OpeningBoost(opening.source, opening.stack, expires, opening.slot)
            evidence_order[pair] = (observed, -opening.stack)
    for (target, effect), order in evidence_order.items():
        other = EXCLUSIVE_OPENINGS.get(effect)
        if other in result[target] and (order, effect) > (evidence_order[target, other], other):
            del result[target][effect]
    return dict(result)
