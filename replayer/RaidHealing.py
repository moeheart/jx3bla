"""逐目标的满血致死窗口及同格治疗分摊。所有时间均为 JCL 毫秒。"""
from dataclasses import dataclass, field
from collections import defaultdict
from itertools import accumulate
from math import hypot

from replayer.HealingSkills import credit_table, protection_entries
from replayer.Ziku import ZikuPricing

RHPS_MODEL_REVISION = 14


class NeedlePayment(tuple):
    """One matched first heal, shared by every rHPS window its buff overlaps."""


class HpLossEvent(str):
    """Preserve the skill ID in ledgers and give one observed loss its own identity."""
    def __new__(cls, skill, amount=0):
        event = super().__new__(cls, skill)
        event.amount = amount
        return event


def window_denominator(positive, direct_loss):
    """Only a direct HP cost reduces supply. Smooth its cancellation with positive heals."""
    if not direct_loss:
        return positive
    overlap = 2 * min(positive, direct_loss) / (1 + min(positive, direct_loss) / max(positive, direct_loss))
    return hypot(positive - direct_loss, overlap)


@dataclass(frozen=True, slots=True)
class BoostedHeal:
    """Attribution fixed when the heal lands, including the order within a JCL frame."""
    skill: str
    shares: tuple  # (provider, buff full ID, fraction of this recorded heal)


@dataclass(frozen=True, eq=False, slots=True)
class DebtPacket:
    """One JCL [8] may both clear earlier grants and supply a current wound."""
    skill: str | BoostedHeal
    amount: int


@dataclass
class Hit:
    time: int
    net: float
    gross: float
    protection: list
    payments: list = field(default_factory=list)
    absorb: object = None
    temporary: float = 0
    lethal: bool = False
    needles: tuple = ()
    rescue: float = 0.

    @property
    def rescue_fraction(self):
        return self.rescue / (self.gross - self.net) if self.rescue else 0.


def damage_layers(damages, threshold):
    """累计伤害区间与向左平移 threshold 的区间求交，枚举非零 (起击, 截止击, 差分量)。"""
    prefix = list(accumulate(damages, initial=0))
    first = last = 0
    while first < len(damages) and last < len(damages):
        end = prefix[first + 1]
        shifted_end = prefix[last + 1] - threshold
        overlap = min(end, shifted_end) - max(prefix[first], prefix[last] - threshold)
        if overlap > 0:
            yield first, last, overlap
        if end <= shifted_end:
            first += 1
        if shifted_end <= end:
            last += 1


def _cell_rates(windows, count):
    """求覆盖每个治疗格的费率之和。窗口左右端均单调，每个费率入队、出队各一次。"""
    opened = closed = 0
    # 前半队列存后缀和，后半只需一个总和。移出大费率时仍保留小费率的精度。
    front_sums = []
    back_sum = 0.
    for cell in range(count):
        while opened < len(windows) and windows[opened][0] <= cell:
            back_sum += windows[opened][2]
            opened += 1
        while closed < opened and windows[closed][1] <= cell:
            if not front_sums:
                front_sums = list(accumulate(rate for _, _, rate in reversed(windows[closed:opened])))
                back_sum = 0.
            front_sums.pop()
            closed += 1
        yield back_sum + (front_sums[-1] if front_sums else 0.)


class RaidHealing:
    def __init__(self):
        self.active = {}
        self.segments = []
        self.missing_hits = 0
        self._without_cap = []
        self.life_windows = []
        self.ziku_pricing = ZikuPricing()
        self.ziku_clearances = []

    def reset(self, target=None):
        if target is None:
            self.active.clear()
        else:
            self.active.pop(target, None)

    def _cell(self, target, cap, cell):
        current = self.active.get(target)
        if current is None or current[0] != cap:
            hits = []
            self.active[target] = cap, hits
            self.segments.append((target, cap, hits))
        else:
            hits = current[1]
        hits.append(cell)

    def absorb(self, time, target, cap, estimated_amount, needles=()):
        """Open a pressure cell. The caller can finalize an opening's amount from later JCL evidence."""
        if cap is not None and cap > 0:
            self._cell(target, cap, Hit(time, 0, 0, [], absorb=estimated_amount, needles=needles))

    def hit(self, time, target, cap, net, gross, shields, reductions, full_cap=None, needles=()):
        if cap is None:
            self.missing_hits += 1
            self.reset(target)
            return
        lethal = net >= (full_cap or cap)
        if lethal:
            self.reset(target)
        protection = [(time, owner, channel, skill, value)
                      for channel, amounts in (("shield", shields), ("mitigation", reductions))
                      for owner, skill, value in protection_entries(amounts, channel)]
        rescue = max(0, gross - (full_cap or cap)) if not lethal else 0
        hit = Hit(time, net, gross, protection, lethal=lethal, needles=needles, rescue=rescue)
        self._cell(target, cap, hit)
        if lethal:
            # 无法由普通回血挽救的一击不能让前一段的安全治疗或防护获得压力分。
            self.reset(target)
        return hit

    def _payment(self, target, payment, activated):
        if target in self.active:
            self.active[target][1][-1].payments.append(payment)
        elif activated:
            # A witnessed grant and settlement do not require a guessed lethal threshold.
            self._without_cap.append((target, payment))

    def pay(self, time, target, caster, channel, skill, amount, debt_origin="unknown", absorb_active=0):
        if amount > 0:
            activated = amount if absorb_active is True else min(amount, max(0, absorb_active))
            self._payment(target, (time, caster, channel, skill, debt_origin, activated, amount), activated)

    def needle_first(self, target, payment):
        self._payment(target, payment, False)

    def ziku(self, time, target, grant, absorb_active=False, *, frame=None, unit=None, transfer=None, earliest=None, evidence_frame=None):
        self._payment(target, (time, grant.owner, "ziku", grant.skill, absorb_active, grant), absorb_active)
        if frame is not None:
            self.ziku_pricing.opening(frame, target, grant, unit, transfer, earliest,
                                      frame if evidence_frame is None else evidence_frame)

    def adjustment(self, time, target, owner, channel, skill, amount, grant=None):
        if amount:
            self._without_cap.append((target, (time, owner, channel, skill, grant, amount)))

    def clear_ziku(self, time, target, caster, skill, origin, parts):
        amount = sum(value for _, value in parts)
        if amount:
            payment = (time, caster, "debt", skill, origin, parts, amount)
            self._payment(target, payment, True)
            self.ziku_clearances.append((payment, parts))

    def unlocated_ziku(self, time, target, caster, skill, origin, amount):
        if amount:
            self._payment(target, (time, caster, "unlocatedDebt", skill, origin, amount), False)

    def window_debit(self, time, target, owner, channel, skill, loss):
        """A witnessed loss belongs to windows covering this event in replay order."""
        if loss > 0:
            self._payment(target, (time, owner, channel, skill, -loss), False)

    def _ziku_payments(self, limits):
        """Preserve real clearances when a later, payment-inferred grant is disproved."""
        remaining = dict(limits)
        parts_by_payment, excess_by_payment = {}, {}
        if not limits:
            return remaining, parts_by_payment, excess_by_payment
        pricing = self.ziku_pricing
        by_slot = defaultdict(list)
        limited_slots = {slot for grant, slot in pricing.slot_groups.items() if id(grant) in limits}
        for grant, slot in pricing.slot_groups.items():
            capacity = getattr(grant.pressure, 'capacity', None)
            if slot in limited_slots and pricing.knows(grant) and capacity is not None:
                remaining.setdefault(id(grant), capacity)
                by_slot[slot].append(grant)
        # Reserve confirmed assignments first. An overflow may only use a
        # preceding grant in the very same live slot and replay segment.
        rows = []
        for payment, parts in self.ziku_clearances:
            accepted, overflows = [], []
            for grant, amount in parts:
                key = id(grant)
                used = min(amount, remaining[key]) if key in remaining else amount
                if key in remaining:
                    remaining[key] -= used
                if used:
                    accepted.append((grant, used))
                if amount > used:
                    overflows.append((grant, amount - used))
            if overflows:
                rows.append((payment, accepted, overflows))
        for payment, accepted, overflows in rows:
            rejected = 0
            for grant, amount in overflows:
                for earlier in by_slot.get(pricing.slot_groups.get(grant), ()):
                    if earlier is grant:
                        break
                    key = id(earlier)
                    used = min(amount, remaining[key])
                    if used:
                        accepted.append((earlier, used))
                        remaining[key] -= used
                        amount -= used
                    if not amount:
                        break
                rejected += amount
            if payment is not None:
                parts_by_payment[id(payment)] = accepted
                excess_by_payment[id(payment)] = rejected
        return remaining, parts_by_payment, excess_by_payment

    def score(self, on_window=None, on_credit=None, only_target=None):
        """回调为本地逐层、逐口审计；正常复盘仅保存可直接展示的技能与目标汇总。"""
        totals = credit_table()
        losses = defaultdict(float)
        needle_points = {}
        debt_packets = {}
        settlements = []
        allocations, layers, cleared, skipped, unique_excess, limits, shared_excess = self.ziku_pricing.plan(only_target=only_target)
        balances, allowed_parts, rejected = self._ziku_payments(limits)
        dependencies = set()
        if only_target is not None:
            for grant, target in self.ziku_pricing.grants.items():
                if target == only_target:
                    dependencies.update(spend.target for spend, _ in allocations.get(id(grant), ()))
        recovered = {packet: sum(amount for _, amount in parts) for packet, (_, parts) in cleared.items()}
        hit_debits = {}
        defense_rates, grant_rates = {}, {}
        audit = dict(windows=0, budget=0., unclaimed=0., ordinary=0., debt=0., shield=0., ziku=0.,
                     mitigation=0., missingHealthHits=self.missing_hits, lethalSingleHits=0,
                     physicalWindows=0, physicalBudget=0., zikuExpiry=0., maxHpLoss=0., maxHpBudget=0.,
                     zikuShieldLinkedRaw=0., zikuGrantCellRaw=0., zikuReconstructedRaw=0.,
                     zikuRecoveredPaymentRaw=0., zikuReconstructedEstimatedRaw=0.,
                     zikuUnresolvedShieldRaw=skipped, zikuLinkedPoints=0., zikuGrantCellPoints=0.,
                     zikuReconstructedPoints=0., zikuEstimatedSkills={}, zikuSoleHitExcessRaw=0.,
                     zikuRejectedPaymentRaw=0., zikuRejectedInferredGrantRaw=0., zikuSharedHitEstimateRaw=0.,
                     directHpLoss=0., healBoost=0., healBoostByBuff={}, healBoostByChannel={},
                     debtByOrigin=dict(playerApplied=0., nonPlayerApplied=0., unknown=0.))

        def record(target, time, caster, channel, skill, raw, points):
            audit[channel] += points
            entry = totals[caster][target, skill, channel]
            entry[0] += points
            entry[1] += 1
            if on_credit:
                on_credit(dict(time=time, target=target, caster=caster, skill=skill,
                               channel=channel, amount=raw, points=points))

        def award(target, payment, points, debt_sources=None):
            if not points:
                return
            if payment[1] is None:
                # Observed protection with no creditable provider still shares the window.
                audit["unclaimed"] += points
                return
            if isinstance(payment, NeedlePayment):
                # Exactly one source packet, even if its cast time, later hits
                # and several HP ceilings each give it a share of a window.
                entry = needle_points.setdefault(id(payment), [target, payment, 0.])
                entry[2] += points
                return
            time, caster, channel, skill = payment[:4]
            raw = payment[-1]
            if isinstance(skill, DebtPacket):
                # Price each part in its own window, then credit the original
                # packet and each of its received-healing boosts exactly once.
                entry = debt_packets.setdefault(skill, (target, time, caster, defaultdict(float)))
                entry[3][payment[4]] += points
                return
            if isinstance(skill, HpLossEvent):
                # Overlapping windows each price this loss; the source JCL
                # event and its raw HP amount still appear once in the result.
                losses[target, time, caster, channel, id(skill), skill] += points
                return
            if isinstance(skill, BoostedHeal):
                # Split this payment's final window credit. The supply, budget and
                # split among competing heals were already computed on the full heal.
                gained = 0.
                raw_gained = 0.
                for provider, buff, fraction in skill.shares:
                    part = min(points - gained, points * fraction)
                    raw_part = min(raw - raw_gained, raw * fraction)
                    gained += part
                    raw_gained += raw_part
                    record(target, time, provider, "healBoost", buff, raw_part, part)
                    by_buff = audit["healBoostByBuff"]
                    by_buff[buff] = by_buff.get(buff, 0.) + part
                by_channel = audit["healBoostByChannel"]
                by_channel[channel] = by_channel.get(channel, 0.) + gained
                points -= gained
                raw -= raw_gained
                skill = skill.skill
            if channel == "debt":
                if debt_sources is None:
                    audit["debtByOrigin"][payment[4]] += points
                else:
                    total = sum(debt_sources.values())
                    for origin, value in debt_sources.items():
                        audit["debtByOrigin"][origin] += points * (value / total)
            if points:
                record(target, time, caster, channel, skill, raw, points)

        def settle(target, payment):
            if payment[2] == "debt":
                if isinstance(payment[-2], list):
                    settlements.append((target, payment))
                else:
                    award(target, payment, payment[-2])
            elif payment[2] in ("ziku", "zikuExpiry"):
                settlements.append((target, payment))

        for target, payment in self._without_cap:
            if only_target is None or target == only_target:
                settle(target, payment)
        # Repeated exports of one replay must not spend the same temporary HP twice.
        def ignore(*_):
            pass

        # A transferred debt uses the shield recipient's price even when
        # only the debt recipient's results are requested. Other targets'
        # windows provide rates without contributing to the displayed budget.
        source_audit = dict(audit)
        life_windows = [w for w in self.life_windows
                        if only_target is None or w.target == only_target or w.target in dependencies]
        for window in life_windows:
            for hit, _ in window.damage:
                if hit is not None:
                    hit.temporary = 0
        for window in life_windows:
            display = only_target is None or window.target == only_target
            window.score(award if display else ignore, audit if display else source_audit)
        for target, cap, hits in self.segments:
            display = only_target is None or target == only_target
            if not display and target not in dependencies:
                continue
            local_award, local_audit, report = (award, audit, on_window) if display else (ignore, source_audit, None)
            ordinary_hits = []
            pending_payments = []
            for hit in hits:
                if display:
                    for payment in hit.payments:
                        settle(target, payment)
                # 普通回血不能阻止满血也会重伤的单击，且不能借用其前后的治疗。
                if hit.lethal:
                    self._ordinary(target, cap, ordinary_hits, pending_payments, local_award, local_audit, report,
                                   defense_rates, grant_rates)
                    ordinary_hits, pending_payments = [], []
                    local_audit["lethalSingleHits"] += 1
                elif hit.gross > 0 or hit.absorb is not None:
                    ordinary_hits.append(hit)
                    # 按防护前的伤害开窗。该击消耗的防护等效为受击后立即发生的治疗。
                    cell = list(hit.protection)
                    unknown = hit.gross - hit.net - sum(p[-1] for p in cell)
                    if unknown > 0:
                        cell.append((hit.time, None, "unattributed", "", unknown))
                    pending_payments.append(cell)
                if pending_payments:
                    for p in hit.payments:
                        if p[2] in ("ordinary", "maxHpLoss", "directHpLoss", "ziku", "unlocatedDebt"):
                            pending_payments[-1].append(p)
                        elif p[2] == "debt" and isinstance(p[-2], list):
                            amount = rejected.get(id(p), 0)
                            if amount:
                                pending_payments[-1].append((*p[:4], "unknown", 0, amount))
                        elif p[2] == "debt" and p[-1] > p[-2]:
                            wound = p[-1] - p[-2] - recovered.get(p[3], 0)
                            if wound > 0:
                                pending_payments[-1].append((*p[:-1], wound))
            self._ordinary(target, cap, ordinary_hits, pending_payments, local_award, local_audit, report,
                           defense_rates, grant_rates)
        def debit(target, owner, skill, nominal, shares):
            linked, price = 0., 0.
            for spend, fraction in shares:
                marginal = defense_rates.get(id(spend.hit), 0.) * spend.eligible
                key = (id(spend.hit), target, owner, skill)
                row = hit_debits.setdefault(key, [spend.hit.time, 0., 0.])
                row[1] -= nominal * fraction
                row[2] -= nominal * fraction * marginal
                linked += fraction
                price += fraction * marginal
            return max(0., 1 - linked), price

        prices = {}
        for target, payment in settlements:
            if payment[2] != "ziku":
                continue
            grant = payment[-1]
            nominal = getattr(getattr(grant, "pressure", None), "capacity", None)
            nominal = nominal if nominal is not None else grant.paid
            if id(grant) in limits:
                field = "zikuRejectedInferredGrantRaw" if grant in self.ziku_pricing.inferred_layers else "zikuRejectedPaymentRaw"
                audit[field] += nominal - limits[id(grant)]
                nominal = limits[id(grant)]
            shares = allocations.get(id(grant), ())
            unlinked, price = debit(target, grant.owner, grant.skill, nominal, shares)
            audit["zikuSoleHitExcessRaw"] += unique_excess.get(id(grant), 0.)
            audit["zikuSharedHitEstimateRaw"] += shared_excess.get(id(grant), 0.)
            if (unlinked > 1e-12 or id(grant) in unique_excess or id(grant) in shared_excess
                    or any(spend.instance in self.ziku_pricing.estimated for spend, _ in shares)):
                audit["zikuEstimatedSkills"].setdefault(grant.owner, {})[grant.skill] = True
            fallback = grant_rates.get(id(grant), 0.)
            prices[id(grant)] = price + unlinked * fallback
            audit["zikuLinkedPoints"] -= nominal * price
            audit["zikuGrantCellPoints"] -= nominal * unlinked * fallback
            audit["zikuShieldLinkedRaw"] += nominal * (1 - unlinked)
            audit["zikuGrantCellRaw"] += nominal * unlinked
            if unlinked > 1e-12:
                cost = -nominal * unlinked
                award(target, (*payment[:4], cost), cost * fallback)
        for layer in layers:
            if only_target is None or layer.target == only_target:
                _, prices[id(layer)] = debit(layer.target, layer.owner, layer.skill, layer.unit, layer.shares)
                audit["zikuEstimatedSkills"].setdefault(layer.owner, {})[layer.skill] = True
                audit["zikuReconstructedRaw"] += layer.unit
                audit["zikuReconstructedPoints"] -= layer.unit * prices[id(layer)]
                if layer.instance in self.ziku_pricing.estimated:
                    audit["zikuReconstructedEstimatedRaw"] += layer.unit
        for (_, target, owner, skill), (time, raw, points) in hit_debits.items():
            award(target, (time, owner, "ziku", skill, raw), points)
        for target, payment in settlements:
            if payment[2] == "zikuExpiry":
                grant = payment[-2]
                refund = min(payment[-1], balances.get(id(grant), payment[-1]))
                award(target, (*payment[:-1], refund), refund * prices.get(id(grant), 0.))
            elif payment[2] == "debt":
                parts = allowed_parts.get(id(payment), payment[-2])
                points = sum(amount * prices.get(id(grant), 0.) for grant, amount in parts)
                award(target, payment, points)
        for packet, (payment, parts) in cleared.items():
            time, target, caster = payment[:3]
            if only_target is None or target == only_target:
                audit["zikuRecoveredPaymentRaw"] += recovered[packet]
                if caster is not None:
                    points = sum(amount * prices[id(layer)] for layer, amount in parts)
                    award(target, (time, caster, "debt", packet, "playerApplied", recovered[packet]), points)
        for (target, time, caster, channel, _, event), points in losses.items():
            record(target, time, caster, channel, str(event), -event.amount, points)
        for target, payment, points in needle_points.values():
            award(target, tuple(payment), points)
        for packet, (target, time, caster, sources) in debt_packets.items():
            award(target, (time, caster, "debt", packet.skill, None, packet.amount), sum(sources.values()), sources)
        return totals, audit

    @staticmethod
    def _ordinary(target, cap, hits, payments, award, audit, on_window, defense_rates, grant_rates):
        # 第 i 格收入第 i 击之后、下一击之前的治疗；同毫秒依照原日志顺序。
        # 使用可回血原量（含过量），窗口供给是全队前缀和之差。
        positive = [0.]
        unattributed = [0.]
        direct = [0.]
        ceiling = [0.]
        for hit, cell in zip(hits, payments):
            gains = losses = cuts = unknown = 0.
            rescue_rate = hit.rescue_fraction
            for event in cell:
                if event[2] in ("ziku", "unlocatedDebt"):
                    continue
                value = event[-1]
                if value > 0:
                    if rescue_rate and event[2] in ("shield", "mitigation", "unattributed"):
                        value *= 1 - rescue_rate
                    gains += value
                    if event[1] is None:
                        unknown += value
                elif event[2] == "directHpLoss":
                    losses -= value
                else:
                    cuts -= value
            positive.append(positive[-1] + gains)
            unattributed.append(unattributed[-1] + unknown)
            direct.append(direct[-1] + losses)
            ceiling.append(ceiling[-1] + cuts)
            if hit.rescue:
                # Only protection already in effect could prevent this portion
                # of the hit. Its residual supply can participate in later windows.
                audit["windows"] += 1
                audit["physicalWindows"] += 1
                audit["budget"] += hit.rescue
                audit["physicalBudget"] += hit.rescue
                if on_window:
                    prevented = hit.gross - hit.net
                    on_window(dict(target=target, start=hit.time, end=hit.time,
                                   required=hit.rescue, budget=hit.rescue, supply=prevented, denominator=prevented,
                                   directLoss=0., ceilingLoss=0., assigned=sum(p[-1] for p in hit.protection) * rescue_rate))
        windows = []
        # Non-Ziku therapy absorption opens a wound with its own budget. Its payment
        # participates alongside ordinary healing, giving the same budget out once.
        has_absorb = any(hit.absorb is not None or hit.temporary for hit in hits)
        physical = [hit.gross - hit.rescue for hit in hits]
        pressure = [max(0., damage-hit.temporary) if hit.absorb is None else min(cap, max(0, getattr(hit.absorb, "amount", hit.absorb) or 0))
                    for damage, hit in zip(physical, hits)] if has_absorb else physical
        if has_absorb:
            for _, _, weight in damage_layers(physical, cap):
                audit["physicalWindows"] += 1
                audit["physicalBudget"] += weight
        for left, right, weight in damage_layers(pressure, cap):
            if not has_absorb:
                audit["physicalWindows"] += 1
                audit["physicalBudget"] += weight
            supply = positive[right] - positive[left]
            # These needles were active when the window opened. A needle that
            # starts inside the window is already in the prefix sum once.
            needles = hits[left].needles
            if needles:
                supply += sum(payment[-1] for payment in needles)
            loss = direct[right] - direct[left]
            denominator = window_denominator(supply, loss)
            audit["windows"] += 1
            audit["budget"] += weight
            if denominator:
                rate = weight / denominator
                windows.append((left, right, rate))
                for payment in needles:
                    award(target, payment, payment[-1] * rate)
            else:
                audit["unclaimed"] += weight
            if on_window:
                cut = ceiling[right] - ceiling[left]
                unknown = unattributed[right] - unattributed[left]
                assigned = (supply - unknown - loss - cut) * weight / denominator if denominator else 0.
                on_window(dict(target=target, start=hits[left].time, end=hits[right].time,
                               required=weight, budget=weight, supply=supply, denominator=denominator,
                               directLoss=loss, ceilingLoss=cut, assigned=assigned))
        if windows or any(hit.rescue for hit in hits):
            for hit, cell, rate in zip(hits, payments, _cell_rates(windows, len(payments))):
                if hit.rescue or rate:
                    defense_rate = hit.rescue_fraction + (1 - hit.rescue_fraction) * rate
                    if hit.protection or hit.gross > hit.net:
                        # Even when all observed protection on a hit was
                        # uncredited (e.g. a refilled competing shield), its
                        # physical unit price is known and may settle a debt.
                        defense_rates[id(hit)] = defense_rate
                    for event in cell:
                        if event[2] == "ziku":
                            grant_rates[id(event[-1])] = rate
                            continue
                        if event[2] == "unlocatedDebt":
                            # Its type is known, so it still supplies no second
                            # wound. Only the payment cell's price is observable.
                            event = (*event[:2], "debt", *event[3:])
                        event_rate = defense_rate if event[2] in ("shield", "mitigation", "unattributed") else rate
                        award(target, event, event[-1] * event_rate)
