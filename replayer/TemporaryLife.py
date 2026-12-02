"""Observed or reconstructed temporary HP ceilings for the chapter 79 raid windows."""
from collections import defaultdict
from dataclasses import dataclass, field
from replayer.RaidHealing import HpLossEvent, NeedlePayment, window_denominator


# Current formal-client Buff.tab / buff2.tab. 18816 is a festival NPC's namesake.
CAP_EFFECTS = {"2,6214,1": ("flat", 56), "2,17894,1": ("percent", 717),
               "2,17894,2": ("percent", 1536), "2,70619,1": ("percent", 1229)}
NEEDLES = {"24911": ("17894", "1,23951,70"), "100121": ("70619", "1,23951,115")}


def live(event):
    return event.stack and event.delete not in (True, "true", "1", 1) and getattr(event, "isValid", True)


def buff_slot(event):
    slot = getattr(event, "instanceID", None)
    return slot if slot not in (None, 0, "0") else (event.full_id.strip('"'), event.caster)


@dataclass
class NeedleMatch:
    pulse: object
    grant: object
    early: bool
    observed_end: bool
    payment: NeedlePayment

    def live_at(self, time, frame=None):
        # A witnessed removal is processed in JCL order, including its own frame.
        if self.observed_end:
            return True
        start = getattr(self.grant, "frame", None)
        end = getattr(self.grant, "end", 0)
        if start is None or not end or end <= start:
            return False
        if frame is not None:
            return frame < end
        return time is None or time < self.grant.time + (end - start) * 62.5


def unique_neighbours(samples, events, before, after):
    """One monotone time cursor at each side. Supply and sample lists are in JCL order."""
    left = right = 0
    for sample in samples:
        while left < len(events) and events[left].time < sample.time-before:
            left += 1
        right = max(left, right)
        while right < len(events) and events[right].time <= sample.time+after:
            right += 1
        yield events[left] if right == left+1 else None


@dataclass
class LifeWindow:
    target: str
    owner: str
    skill: str
    size: int
    stacks: int
    eligible: bool = True
    filled: float = 0
    clipped: float = 0
    payments: list = field(default_factory=list)
    damage: list = field(default_factory=list)
    cuts: list = field(default_factory=list)
    # Funded heights within this extra bar. Replacing a window at a sword boundary
    # starts with no funded heights, even when the underlying HP bar is already full.
    funded_bands: list = field(default_factory=list, init=False, repr=False)

    def __post_init__(self):
        self.original_size = self.size
        self.local_clipped = self.clipped

    def fund(self, height, amount):
        end = height + amount
        if self.funded_bands and self.funded_bands[-1][1] == height:
            height = self.funded_bands.pop()[0]
        self.funded_bands.append((height, end))

    def trim_funding(self, height):
        """Dropping to a new HP level removes only the previously filled heights above it."""
        spent = 0.
        while self.funded_bands and self.funded_bands[-1][1] > height:
            lo, hi = self.funded_bands.pop()
            spent += hi - max(height, lo)
            if lo < height:
                self.funded_bands.append((lo, height))
        return spent

    def funded_damage(self):
        """Only extra HP actually filled, then spent, can replace physical damage."""
        room = max(0, self.filled - self.local_clipped)
        for hit, amount in self.damage:
            share = min(room, amount)
            if share:
                yield hit, share
            room -= share
            if not room:
                break

    def score(self, award, audit):
        spent = 0
        for hit, amount in self.funded_damage():
            if hit is not None:
                hit.temporary += amount
            spent += amount
        supply = sum(max(0, p[-1]) for p in self.payments)
        direct_loss = sum(-p[-1] for p in self.payments if p[2] == "directHpLoss")
        denominator = window_denominator(supply, direct_loss)
        if spent and denominator:
            rate = spent / denominator
            audit["maxHpBudget"] += spent
            audit["budget"] += spent
            audit["windows"] += 1
            for p in self.payments:
                award(self.target, p, p[-1] * rate)
            for p in self.cuts:
                # The last field is the scored part of the cut. Keep its full
                # raw amount at the original instant for the audit callback.
                award(self.target, p[:-1], p[-1] * rate)


class TemporaryLife:
    def __init__(self, raid, players, audit, scorer=None):
        self.raid, self.players, self.audit = raid, players, audit
        self.scorer = scorer
        self.cap, self.hp = {}, {}
        self.live = defaultdict(dict)
        self.needle_first = {}
        self.needle_packets = {}
        self.needle_grants = {}
        self.needle_stops = {}
        self.live_needles = defaultdict(dict)
        self.booked_pulses = set()
        self.early_open = set()
        self.observed = {}
        self.deferred = {}
        self.pending_states = {}
        self.needle_ends = {}
        self.ambiguous_drops = set()

    def index(self, events, boundaries=()):
        self.needle_first.clear()
        self.needle_packets.clear()
        self.needle_grants.clear()
        self.needle_stops.clear()
        casts, starts, packets = defaultdict(list), defaultdict(list), defaultdict(list)
        changes, buffs, last, positions = defaultdict(list), defaultdict(list), {}, {}
        drops, stacks = defaultdict(list), {}
        deaths = defaultdict(list)
        for i, e in enumerate(events):
            if e.dataType == "Buff" and getattr(e, "full_id", "").strip('"') in CAP_EFFECTS:
                buffs[e.target].append(e)
                positions[id(e)] = i
                key = (e.target, getattr(e, 'instanceID', None), e.id, e.caster)
                after = e.stack if live(e) else 0
                if stacks.get(key, 0) > after:
                    drops[e.target, getattr(e, 'frame', e.time)].append(e)
                stacks[key] = after
                if live(e) and not getattr(e, "isInitial", False):
                    starts[e.caster, e.target, e.id].append(e)
            elif e.dataType == "Skill":
                if e.id in NEEDLES:
                    casts[e.caster, e.target, e.id].append(e)
                    positions[id(e)] = i
                elif getattr(e, "full_id", "").strip('"') in ("1,23951,70", "1,23951,115") and e.heal > 0:
                    packets[e.caster, e.target, e.full_id.strip('"')].append(e)
                    positions[id(e)] = i
            elif e.dataType == "Battle" and getattr(e, "isPlayerState", False) and e.hpMax not in (0, 255):
                prev = last.get(e.id)
                if prev and prev.hpMax != e.hpMax and e.time-prev.time <= 250:
                    changes[e.id].append((prev, e))
                    positions[id(e)] = i
                last[e.id] = e
            elif e.dataType == "Death":
                deaths[e.id].append(i)
        # When several different sources lower a ceiling in the same logic frame
        # JCL has no intermediate HP. Source order cannot identify which HP was cut.
        for simultaneous in drops.values():
            if len({e.caster for e in simultaneous}) > 1:
                self.ambiguous_drops.update(id(e) for e in simultaneous)
        matched = []
        for (owner, target, cast), items in casts.items():
            buff_id, packet = NEEDLES[cast]
            pulses, grants = packets[owner,target,packet], starts[owner,target,buff_id]
            # Keep the physical bar and personal axis on their original matching
            # rules. A Skill row can also describe a buff tick with the same ID.
            for p, g in zip(unique_neighbours(items, pulses, 65, 65), unique_neighbours(items, grants, 65, 500)):
                if p is not None and g is not None:
                    self.needle_first[id(p)] = g
            items = [event for event in items if event.full_id.strip('"').startswith("1," + cast + ",")]
            pulse_casts = {id(p): c for p, c in zip(pulses, unique_neighbours(pulses, items, 65, 65))}
            grant_casts = {id(g): c for g, c in zip(grants, unique_neighbours(grants, items, 500, 65))}
            for c, p, g in zip(items, unique_neighbours(items, pulses, 65, 65), unique_neighbours(items, grants, 65, 500)):
                if g is None:
                    continue
                if p is None and positions[id(c)] and getattr(c, "sourceLine", None) is not None:
                    # The native cast synchronously emits the 23951 child. In JCL
                    # it can be immediately before the parent, with a separate
                    # periodic packet later in the same frame. Require raw lines.
                    previous = events[positions[id(c)] - 1]
                    if (pulse_casts.get(id(previous)) is c
                            and getattr(previous, "sourceLine", None) == c.sourceLine - 1
                            and getattr(c, "frame", None) is not None and getattr(previous, "frame", None) == c.frame):
                        p = previous
                if p is None or pulse_casts[id(p)] is not c or grant_casts[id(g)] is not c:
                    continue
                low, high = sorted((positions[id(g)], positions[id(p)]))
                if (not any(low < death < high for death in deaths.get(g.target, ()))
                        and not any(min(g.time, p.time) < t <= max(g.time, p.time) for t in boundaries)):
                    matched.append((p, g))
        for p, g in matched:
            skill = "needleFirst," + p.full_id.strip('"')
            payment = NeedlePayment((p.time, p.caster, "ordinary", skill, p.heal))
            match = NeedleMatch(p, g, positions[id(p)] < positions[id(g)], False, payment)
            self.needle_packets[id(p)] = self.needle_grants[id(g)] = match
        if matched:
            self._index_needle_stops(events)
        for target, transitions in changes.items():
            near = unique_neighbours((state for _, state in transitions), buffs[target], 125, 125)
            for (prev, state), b in zip(transitions, near):
                if b and ((state.hpMax > prev.hpMax and live(b)) or state.hpMax < prev.hpMax):
                    self.observed[id(b)] = (prev.hpMax, state.hpMax)
                    if positions[id(state)] < positions[id(b)]:
                        self.deferred[id(state)] = id(b)

    def _index_needle_stops(self, events):
        targets = {m.grant.target for m in self.needle_grants.values()}
        pending = {}
        for e in events:
            if e.dataType == "Death" and e.id in targets:
                pending = {key: match for key, match in pending.items() if key[0] != e.id}
                continue
            if e.dataType != "Buff" or e.target not in targets:
                continue
            key = e.target, buff_slot(e)
            old = pending.get(key)
            new = self.needle_grants.get(id(e))
            if old:
                same = e.full_id == old.grant.full_id
                same_owner = e.caster in (old.grant.caster, None, 0, "0")
                if not live(e) and same and same_owner:
                    old.observed_end = True
                    self.needle_stops[id(e)] = old
                    del pending[key]
                elif live(e) and (new is not None or not same or not same_owner):
                    self.needle_stops[id(e)] = old
                    del pending[key]
            if new:
                pending[key] = new

    def state(self, event):
        # Some clients record the new cap just before its Buff update. Preserve
        # the pre-cut HP until we have charged the uniquely correlated effect.
        if id(event) in self.deferred:
            self.pending_states[self.deferred[id(event)]] = event
            return
        self.cap[event.id] = event.hpMax
        self.hp[event.id] = event.hp
        self._sync_funding(event.id)

    def _sync_funding(self, target):
        # A health snapshot or ceiling change may erase earlier funding without a
        # corresponding damage packet. It can retire those heights but cannot earn credit.
        if not self.live.get(target) or target not in self.hp or target not in self.cap:
            return
        for w, floor in self._layers(self.live[target], self.cap[target]):
            w.trim_funding(min(w.size, max(0, self.hp[target] - floor)))

    @staticmethod
    def _layers(active, cap):
        windows = [w for group in active.values() for w in group]
        floor = cap - sum(w.size for w in windows)
        for window in windows:
            yield window, floor
            floor += window.size

    def reset(self, target):
        self.live_needles.pop(target, None)
        self.live.pop(target, None)
        self.cap.pop(target, None)
        self.hp.pop(target, None)

    def base_cap(self, target, fallback):
        cap = self.cap.get(target, fallback)
        if cap is None:
            return None
        return max(1, cap - sum(w.size for group in self.live.get(target, {}).values() for w in group))

    def exclude(self):
        self.live_needles.clear()
        for states in self.live.values():
            for windows in states.values():
                for w in windows:
                    w.eligible = False

    def active_needles(self, target, time=None, frame=None):
        active = self.live_needles.get(target)
        if not active:
            return ()
        return tuple(m.payment for m in active.values() if m.live_at(time, frame))

    def buff(self, e, fallback, enabled=True, early=False):
        if not early:
            self.stop_needle(e)
        match = self.needle_grants.get(id(e))
        if match and (not early or match.early):
            self._start_needle(match, enabled)
        self._buff(e, fallback, enabled, early)
        snapshot = self.pending_states.pop(id(e), None)
        if snapshot is not None:
            self.cap[e.target] = snapshot.hpMax
            self.hp[e.target] = snapshot.hp
        self._sync_funding(e.target)

    def _buff(self, e, fallback, enabled, early):
        target, skill = e.target, e.full_id.strip('"')
        if id(e) in self.early_open and not early:
            self.early_open.discard(id(e))
            return
        key = buff_slot(e)
        active = self.live[target]
        old = active.get(key, [])
        if old and old[-1].skill != skill:
            if not live(e):
                return  # delayed deletion for a slot now holding a different effect
            # A reused slot proves the old effect ended, but not who lost HP then.
            if target in self.cap:
                self.cap[target] = max(1, self.cap[target] - sum(w.size for w in old))
            active.pop(key)
            old = []
        if old and e.caster not in (None, 0, '0') and any(w.owner not in (None, e.caster) for w in old):
            # A conflicting source in the same slot cannot own an earlier grant
            # unambiguously. Preserve its size, but withhold personal cut attribution.
            for w in old:
                w.owner = None
        before = sum(w.stacks for w in old)
        after = e.stack if live(e) else 0
        if before == after:
            return
        observed = self.observed.get(id(e))
        old_cap = observed[0] if observed else self.cap.get(target, fallback)
        if not old_cap:
            return
        if after > before:
            kind, rate = CAP_EFFECTS[skill]
            size = observed[1]-old_cap if observed else (
                rate*(after-before) if kind == 'flat' else old_cap*rate*(after-before)//1024)
            if not observed and getattr(e, "isInitial", False) and kind == 'percent':
                size = old_cap * rate * (after-before) // (1024+rate*(after-before))
            if size <= 0:
                return
            window = LifeWindow(target, e.caster, skill, size, after-before,
                                enabled and not getattr(e, "isInitial", False))
            if window.eligible:
                window.payments.extend(self.active_needles(target, e.time, getattr(e, "frame", None)))
            active.setdefault(key, []).append(window)
            if not enabled or getattr(e, "isInitial", False):
                # The state snapshot already includes an initial buff.
                if not getattr(e, "isInitial", False):
                    self.cap[target] = old_cap + size
                return
            self.raid.life_windows.append(window)
            self.cap[target] = old_cap + size
            self.audit["maxHpObservedGrants" if observed else "maxHpEstimatedGrants"] += 1
            return
        remaining = before-after
        removed = []
        hp = self.hp.get(target)
        heights = {id(w): min(w.size, max(0, hp-floor)) for w, floor in self._layers(active, old_cap)} if hp is not None else {}
        while remaining and old:
            window = old[-1]
            n = min(remaining, window.stacks)
            size = window.size*n//window.stacks
            removed.append((window, size))
            if n == window.stacks:
                old.pop()
            else:
                window.stacks -= n
                window.size -= size
            remaining -= n
        if not old:
            active.pop(key, None)
            if skill.startswith(('2,17894,','2,70619,')):
                self.needle_ends[e.caster, target, skill.split(',')[1]] = getattr(e, 'frame', e.time)
        new_cap = observed[1] if observed else max(1, old_cap - sum(x for _, x in removed))
        self.cap[target] = new_cap
        if hp is None:
            self.audit["maxHpUnknownCuts"] += int(enabled)
            return
        cut = max(0, hp-new_cap)
        self.hp[target] = min(hp, new_cap)
        if not enabled or not cut:
            return
        loss = HpLossEvent(skill)
        for window, size in removed:
            part = min(size, cut)
            if not part:
                continue
            cut -= part
            self.audit["maxHpEstimatedClipped"] += part
            window.clipped += part
            local = window.trim_funding(max(0, heights[id(window)] - part))
            window.local_clipped += local
            if window.owner in self.players and id(e) not in self.ambiguous_drops:
                loss.amount += part
                if window.eligible:
                    window.cuts.append((e.time, window.owner, "maxHpLoss", loss, -part, -local))
                    if self.scorer is not None:
                        self.scorer.adjustment(e.time, target, window.owner, "maxHpLoss", loss, -part,
                                               window=window, scored_amount=-local)
                # The closing bar values only HP funded in this fragment.
                # Other covering windows witness the full loss at this instant,
                # including the fall of a ceiling already active on entry.
                self.raid.window_debit(e.time, target, window.owner, "maxHpLoss", loss, part)
                for group in active.values():
                    for other in group:
                        if other is not window and other.eligible:
                            other.payments.append((e.time, window.owner, "maxHpLoss", loss, -part))
            else:
                self.audit["maxHpUnattributedCut"] += part

    def needle(self, event, fallback, enabled):
        match = self.needle_packets.get(id(event))
        if match and match.early:
            self._start_needle(match, enabled)
        first = self.needle_first.get(id(event))
        if first:
            if first.time >= event.time and id(first) not in self.early_open:
                self.buff(first, fallback, enabled, early=True)
                self.early_open.add(id(first))
            return "needleFirst," + event.full_id.strip('"')
        full = event.full_id.strip('"')
        if full in ("1,23951,70", "1,23951,115"):
            buff = "2,17894," if full.endswith(",70") else "2,70619,"
            for windows in self.live.get(event.target, {}).values():
                if any(w.owner == event.caster and w.skill.startswith(buff) for w in windows):
                    return "needlePulse," + full
            if self.needle_ends.get((event.caster, event.target, buff.split(',')[1])) == getattr(event, 'frame', event.time):
                return "needlePulse," + full

    def stop_needle(self, event):
        match = self.needle_stops.get(id(event))
        if match:
            active = self.live_needles.get(event.target)
            slot = buff_slot(event)
            if active and active.get(slot) is match:
                del active[slot]

    def _start_needle(self, match, enabled):
        grant = match.grant
        if not enabled or grant.caster not in self.players or id(match.pulse) in self.booked_pulses:
            return
        # A grant can precede the measured heal. The packet and its attribution
        # are indexed at the real heal; window membership begins at the grant.
        if not match.live_at(grant.time, getattr(grant, "frame", None)):
            return
        payment = match.payment
        self.raid.needle_first(grant.target, payment)
        self.live_needles[grant.target][buff_slot(grant)] = match
        self.booked_pulses.add(id(match.pulse))
        for group in self.live[grant.target].values():
            for other in group:
                if other.eligible:
                    other.payments.append(payment)

    def change(self, target, amount, time, owner=None, skill=None, raw=0, hit=None, direct_cost=False,
               booked_needle=False):
        before = self.hp.get(target)
        cap = self.cap.get(target)
        if cap is None or before is None:
            return 0
        after = min(cap, max(0, before+amount))
        self.hp[target] = after
        active = self.live.get(target)
        if not active:
            return 0
        reserved = 0
        local_fill = 0
        for w, floor in self._layers(active, cap):
            if not w.eligible:
                continue
            if raw > 0 and owner in self.players and not booked_needle:
                w.payments.append((time, owner, "ordinary", skill, raw))
            old_height = min(w.size, max(0, before-floor))
            new_height = min(w.size, max(0, after-floor))
            if new_height > old_height and raw > local_fill and owner in self.players:
                amount_filled = min(new_height - old_height, raw - local_fill)
                local_fill += amount_filled
                w.fund(old_height, amount_filled)
                fresh = min(w.original_size - w.filled, amount_filled)
                if fresh > 0:
                    w.filled += fresh
                    if self.scorer is not None:
                        self.scorer.life_fill(time, target, owner, skill, fresh, w)
                    reserved += fresh
            elif new_height < old_height:
                spent = w.trim_funding(new_height)
                if spent and not direct_cost:
                    w.damage.append((hit, spent))
        return reserved
