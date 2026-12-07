"""Actual 以身承剑 intervals used for Tian Chengsi's healer breakdown."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from operator import attrgetter


@dataclass(frozen=True)
class SwordWindow:
    target: str
    start: int
    end: int
    number: int
    # Half-open offsets in the original event stream, including same-ms ordering.
    start_index: int
    end_index: int
    start_evidence: str = 'buff'


@dataclass(frozen=True)
class PressureGrant:
    """Start supported by a carrier-only hit and a later removal of the actual Buff."""
    time: int
    caster: str
    target: str
    instanceID: str | None
    removal_time: int
    id = '34866'
    stack = 1


def pressure_grants(events, info, stop):
    bosses = {key for key, npc in info.npc.items() if str(npc.templateID) == '139382'}
    swords = {key for key, npc in info.npc.items() if str(npc.templateID) in ('140386', '141799')}
    recovered = {}
    if not bosses or not swords:
        return recovered
    observed_grants = set()
    removals = (True, 'true', '1', 1)
    sword = None
    accept_hits = False
    first_hit = None
    for index in range(stop):
        event = events[index]
        kind = event.dataType
        if kind == 'Scene' and event.id in swords and event.enter:
            if event.id != sword:
                sword, accept_hits, first_hit = event.id, True, None
        elif kind in ('Scene', 'Death') and event.id == sword:
            # The actual Buff can be removed just after the sword leaves.
            sword, accept_hits = None, False
        elif kind == 'Shout' and event.id in bosses and event.content.strip('"') in (
                '抬头看好了——这一剑，送你们上路！', '哼哼！不错，那么第二剑呢？',
                '小看你们了，狼牙军，全军准备！', '来战！正好让本将看看唐廷的斤两！'):
            sword, accept_hits, first_hit = None, False, None
        elif (accept_hits and kind == 'Skill' and getattr(event, 'id', None) == '46438'
              and event.caster in bosses and event.target in info.player
              and (getattr(event, 'damage', 0) > 0 or getattr(event, 'damageEff', 0) > 0)):
            if first_hit is None:
                first_hit = index
            elif events[first_hit].target != event.target:
                # Conflicting carriers in one round cannot identify a single start.
                accept_hits, first_hit = False, None
        elif kind == 'Buff' and event.id == '34866' and event.caster in bosses and event.target in info.player:
            instance = (event.caster, event.target, getattr(event, 'instanceID', None))
            if event.stack > 0 and getattr(event, 'isValid', True) and getattr(event, 'delete', False) not in removals:
                # The observed grant wins even when its packet follows the first hit.
                accept_hits, first_hit = False, None
                observed_grants.add(instance)
            elif event.stack == 0:
                hit = events[first_hit] if first_hit is not None else None
                if (hit and hit.target == event.target and hit.caster == event.caster
                        and getattr(event, 'isValid', True) and getattr(event, 'delete', None) in removals):
                    if instance not in observed_grants:
                        recovered[first_hit] = PressureGrant(hit.time, hit.caster, hit.target,
                                                             instance[2], event.time)
                    accept_hits, first_hit = False, None
                observed_grants.discard(instance)
    return recovered


def find_sword_windows(events, info, boss, start, end):
    """Match grants to removals. Only a missing removal uses the sword exit or expiry."""
    if boss != '田承嗣' or end <= start:
        return []
    templates = {key: str(npc.templateID) for key, npc in info.npc.items()}
    bosses = {key for key, template in templates.items() if template in ('139113', '139329', '139382')}
    if not bosses:
        return []
    heroic = '139382' in templates.values()
    buff = '34866' if heroic else '34329'
    swords = {key: 2 if template == '141799' else 1 for key, template in templates.items()
              if template in ('140384', '140386', '141799')}
    windows = []
    time_of = attrgetter('time')
    first = bisect_left(events, start, key=time_of)
    stop = bisect_right(events, end, key=time_of)
    recovered = pressure_grants(events, info, stop) if heroic else {}
    grant = None
    phase = last_number = 0
    sword_exit = None
    expiry = None

    def close(time, index, explicit=False):
        nonlocal grant
        if grant is None:
            return
        if not explicit:
            if sword_exit is not None and sword_exit < (time, index):
                time, index = sword_exit
            if expiry is not None and expiry <= time:
                time = expiry
                index = bisect_left(events, expiry, key=time_of)
        begin = max(start, grant.time)
        if begin < time:
            windows.append(SwordWindow(grant.target, begin, time, last_number,
                                       max(first, first_in_window), index,
                                       'pressure' if isinstance(grant, PressureGrant) else 'buff'))
        grant = None

    for index in range(stop):
        event = events[index]
        if index in recovered:
            event, kind = recovered[index], 'Buff'
        else:
            kind = event.dataType
        if (kind == 'Shout' and heroic and event.id in bosses and
                event.content.strip('"') == '哼哼！不错，那么第二剑呢？'):
            phase = 2
            continue
        if kind in ('Scene', 'Death'):
            if kind == 'Scene' and event.enter:
                if event.id in swords:
                    phase = swords[event.id]
            elif grant is not None:
                if event.id == grant.target:
                    close(event.time, index)
                elif swords.get(event.id) == last_number and sword_exit is None:
                    sword_exit = (event.time, index)
            continue
        if kind != 'Buff' or event.id != buff or event.target not in info.player or event.caster not in bosses:
            continue
        active = (event.stack > 0 and getattr(event, 'isValid', True)
                  and getattr(event, 'delete', False) not in (True, 'true', '1', 1))
        same = grant is not None and event.target == grant.target
        instance = getattr(event, 'instanceID', None)
        same_instance = same and (instance is None or grant_instance is None or instance == grant_instance)
        if not active:
            if same_instance:
                close(event.time, index, explicit=True)
            continue
        refresh = (same_instance and phase <= last_number and sword_exit is None and
                   (expiry is None or event.time <= expiry))
        if not refresh:
            close(event.time, index)
            number = max(phase, last_number + 1)
            if number > (2 if heroic else 1):
                continue
            last_number = number
            grant, grant_instance = event, instance
            # A pressure-based window includes the hit proving its start.
            first_in_window = index if index in recovered else index + 1
            sword_exit = None
        frame, end_frame = getattr(event, 'frame', 0), getattr(event, 'end', 0)
        expiry = event.time + round((end_frame - frame) * 62.5) if end_frame > frame > 0 else None
    close(end, stop)
    return windows
