"""个人治疗轴。每人独立匹配同一目标此前的伤口，保护量只能预填生效的那一击。"""
import heapq
import math
import sys
from collections import defaultdict
from replayer.HealingSkills import credit_table, protection_entries, skill_details
from replayer.RaidHealing import BoostedHeal, HpLossEvent


_LN2 = math.log(2)
_CHANNELS = ("ordinary", "shield", "mitigation", "debt", "ziku")


def _channels():
    return dict.fromkeys(_CHANNELS, 0.)


def _parameters(seconds, share):
    if not all(math.isfinite(v) and v > 0 for v in (seconds, share)):
        raise ValueError("tHPS 半衰期和份额必须为有限正数")
    return seconds, share


def _utility(amount, capacity):
    return -capacity * math.expm1(-_LN2 * amount / capacity) / _LN2


def _allocate(groups, now, healing):
    """高度为 s/b - m/(qD)。未来供给对所有伤口有相同的时间因子，等高时可合并。"""
    score = 0.
    while healing > 0 and groups:
        neg_height, log_mass = heapq.heappop(groups)
        height = -neg_height
        if height == -math.inf:
            groups.clear()
            break
        # mass 是组内 sum(qD * 2**(-s/b))，用对数表示以支持长轴。
        log_drop = math.log2(healing) - now - log_mass
        drop = 2.**log_drop if log_drop < 1024 else math.inf
        gap = height + groups[0][0] if groups else math.inf
        last = math.isinf(gap) or drop < gap
        if last:
            spent, used_drop = healing, drop
        else:
            if not gap:
                spent = 0.
            elif math.isinf(drop):
                spent = 2.**(math.log2(healing) + math.log2(gap) - log_drop)
            else:
                spent = healing * (gap / drop)
            used_drop = gap
        marginal_log = min(0., height-now)
        if math.isinf(used_drop):
            score += 2.**(math.log2(spent) - log_drop + marginal_log) / _LN2
        else:
            integral = -math.expm1(-_LN2*used_drop) / (_LN2*used_drop) if used_drop else 1.
            score += spent * 2.**marginal_log * integral
        if last:
            heapq.heappush(groups, (-(height-drop), log_mass))
            break
        healing -= spent
        new_height, next_mass = heapq.heappop(groups)
        hi, lo = max(log_mass, next_mass), min(log_mass, next_mass)
        heapq.heappush(groups, (new_height, hi + math.log1p(2.**(lo-hi))/_LN2))
    return score


class TimingHps:
    def __init__(self, half_life_seconds, share):
        self.half_life_seconds, self.share = _parameters(half_life_seconds, share)
        self._active = {}
        self._segments = []

    def _append(self, target, event):
        if target not in self._active:
            self._active[target] = []
            self._segments.append((target, self._active[target]))
        self._active[target].append(event)

    def hit(self, time_ms, target, gross, shield_by_player, mitigation_by_player, life_hit=None):
        if gross > 0:
            self._append(target, (time_ms, "hit", gross, shield_by_player, mitigation_by_player, life_hit))

    def absorb(self, time_ms, target, estimated_amount):
        """A grant creates a matching opportunity at application time, with no protection credit."""
        self._append(target, (time_ms, "absorb", estimated_amount))

    def heal(self, time_ms, target, caster, raw, skill="普通治疗", channel="ordinary"):
        if raw > 0:
            self._append(target, (time_ms, "heal", caster, raw, skill, channel))

    def heal_packet(self, time_ms, target, caster, parts):
        """The HP and debt fields on one JCL heal share a single marginal rate."""
        parts = tuple((amount, skill, channel) for amount, skill, channel in parts if amount > 0)
        if parts:
            self._append(target, (time_ms, "packet", caster, parts))

    def settle_debt(self, time_ms, target, caster, amount, skill):
        """A directly evidenced payment uses the same unit as the debt it cancels."""
        if amount > 0:
            self.adjustment(time_ms, target, caster, "debt", skill, amount)

    def reset(self, target=None):
        """排除段或生命结束后，下一段不能使用上一段的伤口。"""
        if target is None:
            self._active.clear()
        else:
            self._active.pop(target, None)

    def ziku(self, time_ms, target, grant):
        self._append(target, (time_ms, "ziku", grant))

    def adjustment(self, time_ms, target, owner, channel, skill, amount, window=None, scored_amount=None):
        if amount:
            signed = amount if scored_amount is None else scored_amount
            self._append(target, (time_ms, "adjustment", owner, channel, skill, amount, signed, window))

    def life_fill(self, time_ms, target, owner, skill, amount, window):
        if amount > 0:
            self._append(target, (time_ms, "lifeFill", owner, skill, amount, window))

    @staticmethod
    def _funded_life(segments, share):
        """Value each fill and cut against the same positive supply for this ceiling."""
        windows = {}
        positive_supply = defaultdict(float)
        for _, events in segments:
            for event in events:
                if event[1] in ("lifeFill", "adjustment") and event[-1] is not None:
                    window = event[-1]
                    windows[id(window)] = window
                    if event[1] == "lifeFill":
                        positive_supply[id(window)] += event[-2]
        absorbed = defaultdict(float)
        rates = {}
        for key, window in windows.items():
            consumed = 0.
            for hit, amount in window.funded_damage():
                consumed += amount
                if hit is not None:
                    absorbed[id(hit)] += amount
            capacity = min(share * window.original_size, sys.float_info.max)
            supply = positive_supply[key]
            rates[key] = _utility(consumed, capacity) / supply if consumed and supply > 0 and capacity else 0.
        return absorbed, rates

    def _score_segment(self, events, award, half_life_seconds, share, absorbed, life_rates):
        # 同毫秒保留日志顺序；单次排序也兼容旧文件中的逆序时间戳。
        ordered = sorted(events, key=lambda e: e[0])
        origin = previous_time = ordered[0][0]
        half_life_ms = half_life_seconds * 1000
        wounds = []
        matched = {}
        heaps = defaultdict(list)
        for time_ms, kind, *data in ordered:
            if time_ms != previous_time and half_life_ms < 1/1075:
                # For this half-life a one-millisecond delay rounds to zero in binary64.
                wounds.clear()
                heaps.clear()
                matched.clear()
                origin = time_ms
            previous_time = time_ms
            now = (time_ms-origin)/half_life_ms
            if kind == "hit":
                gross, shields, mitigation, life_hit = data
                if life_hit is not None:
                    gross -= min(life_hit.net, absorbed.get(id(life_hit), 0.))
                capacity = min(share*gross, sys.float_info.max)
                if capacity <= 0:
                    continue
                pinned = {}
                protection = defaultdict(list)
                for channel, parts in (("shield", shields), ("mitigation", mitigation)):
                    for caster, skill, amount in protection_entries(parts, channel):
                        protection[caster].append((channel, skill, amount))
                for caster, parts in protection.items():
                    amount = sum(part[2] for part in parts)
                    pinned[caster] = amount/capacity
                    scale = _utility(amount, capacity)/amount
                    for channel, skill, part in parts:
                        award(time_ms, caster, channel, skill, part, part*scale)
                wounds.append((now, math.log2(capacity)-now, pinned))
            elif kind == "absorb":
                opening, = data
                amount = getattr(opening, "amount", opening) or 0.
                capacity = min(share * amount, sys.float_info.max)
                if capacity > 0:
                    wounds.append((now, math.log2(capacity) - now, {}))
            elif kind in ("heal", "packet"):
                if kind == "heal":
                    caster, amount, skill, channel = data
                else:
                    caster, parts = data
                    amount = sum(part[0] for part in parts)
                groups = heaps[caster]
                # 只为实际治疗此目标的角色建立机会队列，并只推进到该人的最后一口。
                for i in range(matched.get(caster, 0), len(wounds)):
                    birth, log_mass, pinned = wounds[i]
                    heapq.heappush(groups, (pinned.get(caster, 0.)-birth, log_mass))
                matched[caster] = len(wounds)
                points = _allocate(groups, now, amount)
                if kind == "heal":
                    award(time_ms, caster, channel, skill, amount, points)
                else:
                    rate = points / amount
                    for part, skill, channel in parts:
                        award(time_ms, caster, channel, skill, part, part * rate)
            elif kind == "ziku":
                grant, = data
                nominal = getattr(getattr(grant, "pressure", None), "capacity", None)
                amount = grant.paid if nominal is None else nominal
                if amount:
                    award(time_ms, grant.owner, "ziku", grant.skill, -amount, -amount * _utility(1., share))
            elif kind == "lifeFill":
                owner, skill, amount, window = data
                award(time_ms, owner, "ordinary", skill, amount, amount * life_rates[id(window)])
            elif kind == "adjustment":
                owner, channel, skill, amount, signed, window = data
                # Grant, direct payment and natural expiry transfer the same
                # units, even when different people pay at different times.
                rate = _utility(1., share) if window is None else life_rates[id(window)]
                award(time_ms, owner, channel, skill, amount, signed * rate)

    def export(self, duration_ms, info, occ_detail, parameters=None, skill_name=None, on_credit=None,
               only_target=None, include_players=(), on_detail=None):
        """复用同一份原始事件，分别计算标准参数和本地自定义参数。"""
        seconds, share = self.half_life_seconds, self.share
        if parameters is not None:
            seconds, share = _parameters(parameters["halfLifeSeconds"], parameters["share"])
        raw, credited = defaultdict(_channels), defaultdict(_channels)
        details = credit_table()
        losses = defaultdict(float)
        def record(time, caster, channel, skill, amount, points):
            inputs = raw[caster]
            inputs[channel] = inputs.get(channel, 0.) + amount
            channels = credited[caster]
            channels[channel] = channels.get(channel, 0.) + points
            if points:
                entry = details[caster][target, skill, channel]
                entry[0] += points
                entry[1] += 1
                if on_credit:
                    on_credit(time, caster, points)
                if on_detail:
                    on_detail(time, caster, target, channel, skill, points)

        def award(time, caster, channel, skill, amount, points):
            if isinstance(skill, HpLossEvent):
                losses[time, caster, channel, id(skill), skill] += points
                return
            if isinstance(skill, BoostedHeal):
                remaining, raw_remaining = points, amount
                for owner, buff, fraction in skill.shares:
                    cut = min(remaining, points * fraction)
                    raw_cut = min(raw_remaining, amount * fraction)
                    record(time, owner, "healBoost", buff, raw_cut, cut)
                    remaining -= cut
                    raw_remaining -= raw_cut
                skill, amount, points = skill.skill, raw_remaining, remaining
            record(time, caster, channel, skill, amount, points)

        segments = self._segments if only_target is None else [s for s in self._segments if s[0] == only_target]
        absorbed, life_rates = self._funded_life(segments, share)
        for target, events in segments:
            self._score_segment(events, award, seconds, share, absorbed, life_rates)
            for (time, caster, channel, _, event), points in losses.items():
                record(time, caster, channel, str(event), -event.amount, points)
            losses.clear()
        for caster in include_players:
            raw.setdefault(caster, _channels())
        players = {}
        for caster, inputs in raw.items():
            if caster not in info.player:
                continue
            channels = credited[caster]
            total = math.fsum(channels.values())
            hps = total*1000/duration_ms if duration_ms > 0 else 0.
            players[caster] = {"name": info.getName(caster), "occ": occ_detail.get(caster) or info.getOcc(caster),
                               "sum": total, "hps": hps, "channels": channels, "rawChannels": inputs,
                               **skill_details(details[caster], info, total,
                                               skill_name or getattr(info, "getSkillName", str))}
        return {"status": "available", "halfLifeSeconds": seconds, "share": share,
                "effectiveTime": duration_ms, "sum": math.fsum(p["hps"] for p in players.values()),
                "player": players}
