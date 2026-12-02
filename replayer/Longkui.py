"""Evidence from a witnessed PC 龙葵 grant, its [9] hits and later 自苦 stacks."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from copy import copy
from dataclasses import dataclass

from replayer.HealingAbsorb import ZIKU_IDS
from replayer.Name import THERAPY_ABSORB_BUFFS
from replayer.TemporaryLife import CAP_EFFECTS


@dataclass
class ShieldSegment:
    witness: object
    start: int
    end: int
    close: int | None = None


@dataclass(frozen=True)
class ShieldHit:
    layers: int
    later_absorb: int
    total_absorb: int
    breaks: bool


def debt_levels(events):
    """Use the caster's observed rank for missing reports of the same buff in this fight.

    PC talent 28700 alone cannot distinguish ranks 2 and 4. The PC and 悟
    conversion scripts also consult recipes not included in JCL player records.
    A zero-stack report still identifies the actual buff and rank.
    """
    observed = defaultdict(set)
    for event in events:
        if (event.dataType == 'Buff' and event.id in ZIKU_IDS
                and event.caster not in (None, '', '0', 0) and getattr(event, 'isValid', True)
                and not getattr(event, 'isInitial', False)):
            observed[event.caster, event.id].add(event.full_id.strip('"'))
    levels = {}
    for key, ranks in observed.items():
        if len(ranks) == 1:
            rank, = ranks
            if rank in THERAPY_ABSORB_BUFFS:
                levels[key] = rank
    return levels


def shield_evidence(events, talents, cast_frames=None):
    """The start/stop and stack reports may arrive after the corresponding Skill."""
    casts, segments, hits, debts, changes = (defaultdict(list) for _ in range(5))
    deaths, hp_changes, last_hp = defaultdict(int), defaultdict(list), {}
    death_times = defaultdict(list)
    fixed_closures = defaultdict(set)
    strong, field = defaultdict(dict), {}
    open_slots = {}
    for order, e in enumerate(events):
        if e.dataType == 'Death':
            death_times[e.id].append(e.time)
            deaths[e.id] += 1
            continue
        if (e.dataType == 'Battle' and getattr(e, 'isPlayerState', False)
                and getattr(e, 'hpMax', 0) not in (0, 255)):
            if e.id in last_hp and last_hp[e.id] != e.hpMax:
                hp_changes[e.id].append(e.time)
            last_hp[e.id] = e.hpMax
        frame = getattr(e, 'frame', None)
        if frame is None or not hasattr(e, 'target'):
            continue
        life = e.target, deaths[e.target]
        if e.dataType == 'Skill':
            # 28699 is the target-side heal of the PC 同梦 grant. 39665 can
            # accompany it in the same frame. Neither skill alone proves a shield.
            if e.id in ('28699', '39919'):
                casts[life, e.caster].append((frame, order, e))
                if e.id == '39919':
                    field[id(e)] = .75 if any(end >= frame for end in strong[life].values()) else .5
            raw = int(getattr(e, 'fullResult', {}).get('9', 0))
            if raw > 0:
                hits[life].append((frame, order, e, raw))
            continue
        if e.dataType != 'Buff':
            continue
        key = life, e.caster
        if e.id in ('24223', '2774'):
            slot = e.id, getattr(e, 'instanceID', 0)
            if e.stack and e.delete not in (True, 'true', '1', 1) and getattr(e, 'isValid', True):
                strong[life][slot] = e.end
            else:
                strong[life].pop(slot, None)
        if e.full_id.strip('"') in CAP_EFFECTS:
            changes[life].append(frame)
        if e.id == '20399':
            debts[key].append(e)
        if (not e.stack or e.delete in (True, 'true', '1', 1)) and getattr(e, 'end', 0) > frame + 1:
            fixed_closures[life, frame].add((getattr(e, 'instanceID', None), e.caster))
        if e.id != '20398' or not getattr(e, 'isValid', True):
            continue
        slot = getattr(e, 'instanceID', None)
        if slot in (None, 0, '0') or not getattr(e, 'end', 0):
            continue
        identity = key, slot
        active = e.stack and e.delete not in (True, 'true', '1', 1)
        segment = open_slots.get(identity)
        if active:
            if segment is None or segment.end < frame:
                segment = ShieldSegment(e, frame, e.end)
                open_slots[identity] = segment
                segments[key].append(segment)
            segment.end = e.end
        elif segment is not None:
            segment.close = frame
            del open_slots[identity]
        elif not getattr(e, 'isInitial', False):
            segments[key].append(ShieldSegment(e, frame, e.end, frame))

    starts, instructions, competing, fractions = {}, {}, {}, {}
    for key, group in segments.items():
        life, owner = key
        target_hits = hits.get(life, ())
        frames = [h[0] for h in target_hits]
        candidates = casts.get(key, ())
        previous_end = -1
        for seq, seg in enumerate(group):
            e = seg.witness
            stop = min(seg.end, seg.close) if seg.close is not None else seg.end
            # Match the actual slot expiry to the witnessed target-side cast.
            # 同梦 lasts 7 s, or 9 s with 绽蕊. 岚微香馥 uses the base slot.
            matching = [c for frame, _, c in candidates if previous_end < frame <= seg.start
                        and any(abs(e.end - frame - ticks) <= 2 for ticks in (112, 144))]
            prior_end = previous_end
            previous_end = stop
            if getattr(e, 'isInitial', False):
                continue
            if cast_frames is not None and len(matching) == 1:
                cast_frames[life[0], owner, e.instanceID, e.end] = matching[0].frame
            if len(matching) == 1 and matching[0].id == '39919':
                fractions[life[0], owner, e.instanceID, e.end] = field[id(matching[0])]
            if len(matching) == 1 and (not e.stack or matching[0].frame < seg.start):
                cast = matching[0]
                seg.start = cast.frame
                witness = copy(e)
                witness.time, witness.frame = cast.time, cast.frame
                witness.stack, witness.delete = 1, False
                starts[id(cast)] = witness
            elif not e.stack:
                continue
            bounded = target_hits[bisect_left(frames, seg.start):bisect_right(frames, stop)]
            if not bounded:
                continue
            future = [frame for frame, _, _ in candidates if frame > seg.start]
            if seq + 1 < len(group):
                future.append(group[seq + 1].start)
            last = min(future, default=float('inf'))
            # A stack increase proves at least that many *new* layers. Hidden
            # layers paid between snapshots can only increase this lower bound.
            # The caster can also receive other targets' transfers through 28704.
            layers = 0
            can_locate = life[0] != owner or (talents.get(owner) and '28704' not in talents[owner])
            if (can_locate and (seq == 0 or prior_end + 160 < seg.start)
                    and not any(seg.start <= f <= stop for f in changes.get(life, ()))):
                previous = {}
                for d in debts.get(key, ()):
                    if d.frame >= last or d.frame > stop + 160:
                        break
                    slot = getattr(d, 'instanceID', None)
                    if slot in (None, 0, '0') or not getattr(d, 'isValid', True):
                        continue
                    active = d.stack if d.delete not in (True, 'true', '1', 1) else 0
                    old, expiry = previous.get(slot, (0, 0))
                    if expiry < d.frame:
                        old = 0
                    if (bounded[0][0] <= d.frame and not getattr(d, 'isInitial', False)
                            and d.end - 160 <= stop and d.end - 128 >= seg.start):
                        if any(bounded[0][2].time <= t <= d.time for t in hp_changes.get(life[0], ())):
                            layers = 0
                            break
                        layers += max(0, active - old)
                    previous[slot] = active, d.end
            total = remaining = sum(h[3] for h in bounded)
            for frame, _, h, raw in bounded:
                remaining -= raw
                # 破盾、驱散及死亡均可移除气劲。只有同击掉血、
                # 当帧唯一化解、且目标仍存活时才将提前移除用于容量约束。
                through = (int(h.fullResult.get('13', 0)) > 0 and sum(x[0] == frame for x in bounded) == 1
                           and not any(abs(t - h.time) <= 63 for t in death_times.get(life[0], ())))
                broken = through and seg.close == frame and frame < seg.end - 1
                if through and (life, frame) in fixed_closures:
                    competing[id(h)] = fixed_closures[life, frame]
                instructions[id(h), e.instanceID, owner] = ShieldHit(layers, remaining, total, broken)
    return starts, instructions, competing, fractions
