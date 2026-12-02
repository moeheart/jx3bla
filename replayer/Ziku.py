"""Track only therapy actually intercepted by 20399, back to its grant."""
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from replayer.HealingAbsorb import AbsorbOpening, ZIKU_IDS, absorb_capacity


def payments_before_snapshot(events, absorb_buffs):
    """Find paid [8] packets preceding the first non-initial report of a 自苦 slot.

    Formal scripts apply 20399 for 8 or 10 seconds and 71160 for 10 seconds.
    Using the shortest duration bounds the *latest* possible application. A
    deletion can arrive on either side of its settling Skill in one JCL frame.
    The caller also excludes other live debts observable at payment time.
    """
    shortest_frames = {'20399': 8 * 16, '71160': 10 * 16}
    payments = defaultdict(list)
    reports = defaultdict(set)
    lives = defaultdict(int)
    seen = set()
    terminated = {}
    windows = []
    for event in events:
        if event.dataType == 'Death':
            lives[event.id] += 1
            continue
        frame = getattr(event, 'frame', None)
        if frame is None:
            continue
        if event.dataType == 'Skill':
            if getattr(event, 'fullResult', {}).get('8'):
                payments[event.target, lives[event.target]].append((frame, id(event)))
            continue
        if event.dataType != 'Buff':
            continue
        skill = event.full_id.strip('"')
        if skill not in absorb_buffs:
            continue
        slot = getattr(event, 'instanceID', None)
        life = (event.target, lives[event.target])
        identity = (life, slot, skill, event.caster)
        reports[life, frame].add(identity)
        active = event.stack and event.delete not in (True, 'true', '1', 1)
        if (event.id in ZIKU_IDS and identity not in seen and slot not in (None, 0, '0')
                and not getattr(event, 'isInitial', False) and getattr(event, 'isValid', True)
                and getattr(event, 'end', 0) > frame):
            start = max(event.end - shortest_frames[event.id], terminated.get(identity, -1) + 1)
            windows.append((identity, start, frame - bool(active), event))
        if active:
            seen.add(identity)
        else:
            seen.discard(identity)
            terminated[identity] = frame

    matches = {}
    for sequence in payments.values():
        sequence.sort()
    for identity, start, stop, witness in windows:
        life = identity[0]
        sequence = payments.get(life, ())
        left = bisect_left(sequence, (start, -1))
        right = bisect_right(sequence, (stop, float('inf')))
        for frame, event_id in sequence[left:right]:
            if reports.get((life, frame), set()) - {identity} or event_id in matches:
                matches[event_id] = None
            else:
                matches[event_id] = witness
    return {key: event for key, event in matches.items() if event is not None}


@dataclass(eq=False)
class ZikuGrant:
    time: int | None
    owner: str
    skill: str
    layers: int
    paid: int = 0
    pressure: AbsorbOpening | None = None


@dataclass
class ShieldSpend:
    frame: int
    target: str
    life: int
    death_life: int
    instance: int
    hit: object
    layers: float
    eligible: float
    hp: int
    raw_ceiling: float


@dataclass(eq=False)
class ConvertedLayer:
    owner: str
    target: str
    skill: str
    unit: int
    frame: int
    end: int
    instance: int
    shares: list


class ZikuPricing:
    """Match observed layers to spent shield within one life and phase.

    The conversion script carries fractional 1%-of-HP layers within a shield.
    The FIFO below values that balance in units of the shield recipient's HP.
    The debt itself is denominated in the actual debt recipient's layer size.
    """
    def __init__(self):
        self.entries = defaultdict(list)
        self.phase = 0
        self.lives = defaultdict(int)
        self.death_lives = defaultdict(int)
        self.health = {}
        self.grants = {}
        self.shield_ends = {}
        self.closed = set()
        self.latest_frame = {}
        self.nominal_ends = {}
        self.observed_hits = defaultdict(list)
        self.zero_share_hits = defaultdict(list)
        self.other_shield_hits = defaultdict(set)
        self.cast_frames = {}
        self.cast_starts = {}
        self.shield_starts = {}
        self.nonphysical_start = set()
        self.deletion_evidence = {}
        self.inferred_layers = {}
        self.previous_reports = {}
        self.cycles = defaultdict(dict)
        self.slot_groups = {}
        self.life_cutoffs = {}
        self.continued = set()
        self.shield_targets = set()
        self.uncertain = set()
        self.estimated = set()
        self.unknown_expiry = set()
        self.possible_transfer = set()
        self.levels = {}
        self.receipts = defaultdict(list)
        self.reports = defaultdict(list)

    def knows(self, grant):
        return grant in self.grants

    def end_life(self, target):
        self.life_cutoffs[self.phase, target, self.lives[target]] = self.latest_frame.get(self.phase, -1)
        self.lives[target] += 1

    def observe_health(self, target, hp):
        if hp:
            if target in self.health and self.health[target] != hp:
                # The script uses HP at conversion. Do not infer a layer from
                # an earlier HP ceiling when a change happened in between.
                self.end_life(target)
            self.health[target] = hp

    def spend(self, frame, target, owner, family, instance, end, hit, raw, eligible_fraction, hp, absorbed):
        if hp and hit is not None:
            self.observe_health(target, hp)
            spend = ShieldSpend(frame, target, self.lives[target], self.death_lives[target], instance, hit,
                                raw * 100 / hp, eligible_fraction, hp, absorbed * 100 / hp)
            self.shield_ends.setdefault(instance, end or frame)
            if not raw:
                # A live overlapping shield can receive zero in the positive
                # estimate. This hit may price a proven debt from its cycle;
                # it never generates debt or entitles anyone to payment.
                self.zero_share_hits[self.phase, owner, family].append(spend)
                return
            self.shield_targets.add(target)
            self.entries[self.phase, owner, family].append((frame, 0, spend))

    def opening(self, frame, target, grant, unit, transfer, earliest, evidence_frame):
        family = grant.skill.split(',')[1]
        life = self.lives[target]
        source_lives = dict(self.lives) if target == grant.owner and transfer is not False else {}
        item = (target, life, grant, unit, transfer, source_lives, earliest, frame)
        self.grants[grant] = target
        # Reserve each shield target's own witnessed layers first. A caster's
        # simultaneous transfer may then use only the remaining sources; an
        # ambiguous transfer cannot erase its teammate's already located grant.
        priority = 2 if family == '20399' and target == grant.owner and transfer else 1
        self.entries[self.phase, grant.owner, family].append((evidence_frame, priority, item))

    @staticmethod
    def _live_layers(reports, before):
        slots = {}
        for frame, _, stack, expiry, slot in reports:
            if frame >= before:
                break
            slots[slot] = stack, expiry
        return sum(stack for stack, expiry in slots.values() if expiry >= before)

    def _closed_before(self, owner, family, target, transfer, previous, frame):
        witnessed = False
        for instance, (recipient, first_frame) in self.cycles[owner, family].items():
            if recipient != target and not (target == owner and family == '20399' and transfer is not False):
                continue
            start = self.shield_starts.get(instance, first_frame)
            end = self.shield_ends[instance]
            if start > frame or end < previous - 160:
                continue
            if end >= previous or instance in self.unknown_expiry and instance not in self.closed:
                return False
            witnessed = True
        return witnessed

    def _physical_limit(self, phase, target, life, report, grant, unit, origins, issued):
        """Bound payment-derived additions in a complete, isolated generation.

        Bound payment-only inference with ALL raw shields on the recipient, even
        those currently attributed to another provider. Positive stack reports
        and incomplete, transferred or changing-HP generations are not clipped.
        """
        if not unit:
            return None
        ids = {s.instance for s in origins}
        if len(ids) != 1:
            return None
        first = origins[0]
        inst = first.instance
        end = self.shield_ends[inst]
        start = self.cast_starts.get(inst, self.shield_starts.get(inst))
        key = phase, target, first.death_life
        if (start is None or first.target != target or first.life != life
                or inst in self.uncertain or inst in self.possible_transfer or inst in self.nonphysical_start
                or (phase, inst) in self.continued or self.latest_frame.get(phase, -1) < end
                or self.life_cutoffs.get((phase, target, life), float('inf')) < report):
            return None
        family = grant.skill.split(',')[1]
        if self._live_layers(self.reports[phase, grant.owner, target, family], start):
            return None
        # Earlier damage absorbs could still have generated a pre-existing
        # debt. Never subtract them using a guessed prior shield allocation.
        history = self.observed_hits[key]
        prior = self.other_shield_hits[key] if inst in self.cast_starts else ()
        if any(start - 160 <= f < start and i not in prior for i, (f, _, _) in enumerate(history)):
            return None
        hits = [(raw, hp) for f, raw, hp in history if start <= f <= min(end, report)]
        if not hits or any(hp != first.hp for _, hp in hits):
            return None
        layers = sum(raw for raw, _ in hits) * 100 // first.hp
        return max(0, layers * unit - issued[inst])

    def plan(self, on_instance=None, only_target=None):
        """Resolve source quantities before any rHPS window prices are known."""
        allocations = {}
        generated = []
        generations = defaultdict(list)
        possible = defaultdict(list)
        transfers = defaultdict(list)
        skipped = defaultdict(float)
        unique_excess = {}
        shared_excess = {}
        limited = {}
        ambiguous = set(self.uncertain)
        for (phase, owner, family), sequence in self.entries.items():
            balances = []
            by_instance = defaultdict(list)
            claims = []
            issued = defaultdict(int)
            used_on_hit = defaultdict(float)
            all_spends = [item for _, kind, item in sequence if not kind]
            all_spends.extend(self.zero_share_hits[phase, owner, family])
            for frame, kind, item in sorted(sequence, key=lambda row: row[:2]):
                if not kind:
                    balance = [item, item.layers]
                    balances.append(balance)
                    by_instance[item.instance, item.life].append(balance)
                    continue
                target, life, grant, unit, transfer, source_lives, earliest, latest = item
                nominal = getattr(grant.pressure, "capacity", None)
                nominal = grant.paid if nominal is None else nominal
                linked_life = [spend for spend in all_spends if spend.frame <= frame
                               and self.shield_ends[spend.instance] + 160 >= frame
                               and (spend.target == target or target == owner and transfer is not False)]
                report = self.deletion_evidence.get(grant, frame)
                period = [spend for spend in all_spends if spend.frame <= report
                          and self.shield_ends[spend.instance] + 160 >= frame
                          and (spend.target == target or target == owner and transfer is not False)]
                bound = self._physical_limit(phase, target, life, report, grant, unit, period, issued)
                previous = self.previous_reports.get(grant)
                if unit and previous is not None and self._closed_before(owner, family, target, transfer, previous, frame):
                    # A complete stack report already included every conversion
                    # from these ended shields. An intervening [8] cannot add
                    # new layers in a descending report with the same expiry.
                    bound = 0
                if bound is not None:
                    if grant in self.deletion_evidence and grant.pressure is None and not grant.layers:
                        admissible = bound
                    else:
                        # A raw stack increase is independent evidence. A
                        # decrease that appears larger than our modeled FIFO
                        # remainder only infers new layers from earlier [8]s.
                        inferred = self.inferred_layers.get(grant, 0) * unit
                        admissible = max(nominal - inferred, bound)
                    if nominal > admissible:
                        nominal = limited[id(grant)] = admissible
                ids = {spend.instance for spend in linked_life}
                if len(ids) == 1:
                    issued[next(iter(ids))] += nominal
                certain_layers = grant.layers - self.inferred_layers.get(grant, 0)
                count = max(certain_layers, (nominal + unit - 1) // unit) if unit else 0
                if not count and not nominal:
                    # A physically disproved inference requests no shield
                    # capacity and cannot invalidate the rest of its cycle.
                    allocations[id(grant)] = []
                    continue
                balances = [b for b in balances if b[1] > 1e-12 and self.shield_ends[b[0].instance] >= frame - 160]
                local = [b for b in balances if b[0].target == target and b[0].life == life
                         and self.shield_ends[b[0].instance] >= earliest]
                candidates = local
                if target == owner and family == '20399' and transfer is not False:
                    remote = [b for b in balances if b[0].target != owner and self.shield_ends[b[0].instance] >= earliest
                              and b[0].life == source_lives.get(b[0].target, 0)]
                    if remote:
                        candidates = local + remote if transfer else []
                witnessed = candidates
                candidates = [b for b in witnessed if b[0].frame <= latest]
                if not candidates and len({id(b[0].hit) for b in witnessed}) == 1:
                    # Buff end is a client clock estimate. If one actual hit
                    # is the only possible source before the first real payment
                    # or report, that observation identifies the hit directly.
                    candidates = witnessed
                sources = {b[0].instance for b in candidates}
                shares, remaining = [], count
                if len(sources) == 1 and count:
                    for balance in candidates:
                        spend, available = balance
                        used = min(available, remaining)
                        shares.append((spend, used / count))
                        balance[1] -= used
                        used_on_hit[id(spend.hit)] += used
                        remaining -= used
                        if remaining <= 1e-12:
                            break
                elif sources:
                    for balance in candidates:
                        ambiguous.add(balance[0].instance)
                        balance[1] = 0
                claims.append((target, earliest, frame, sources if remaining <= 1e-12 else set()))
                if remaining > 1e-12 and count:
                    # Layer size and competing shields can be estimates, while
                    # the grant is observed. If its *only* possible physical
                    # hit is known, the excess has that hit's price too. This
                    # creates neither a second spend nor extra inferred layers.
                    origins = [spend for spend in linked_life
                               if (spend.target == target and spend.life == life
                                   or target == owner and transfer is not False and spend.target != owner)]
                    payment_only = grant in self.inferred_layers or grant in self.deletion_evidence
                    if len({id(spend.hit) for spend in origins}) == 1 and (not payment_only or bound is not None):
                        spend = origins[0]
                        inst = spend.instance
                        stop = self.shield_ends[inst]
                        start = self.cast_starts.get(inst, self.shield_starts.get(inst))
                        hit_count = (sum(start <= f <= stop for f, _, _ in self.observed_hits[phase, target, spend.death_life])
                                     if start is not None else 0)
                        if (spend.target == target and hit_count == 1 and inst not in self.uncertain
                                and inst not in self.possible_transfer
                                and (phase, inst) not in self.continued and spend.frame <= frame
                                and self.latest_frame.get(phase, -1) >= stop):
                            shares.append((spend, remaining / count))
                            unique_excess[id(grant)] = nominal * remaining / count
                            used_on_hit[id(spend.hit)] += remaining
                            claims[-1] = target, earliest, frame, {inst}
                    elif bound is not None and len(ids) == 1 and origins:
                        # Multiple hits in a single identified generation:
                        # estimate the remaining assignment in proportion to
                        # its credited shield spends, respecting each raw [9].
                        available = min(remaining, max(0., bound / unit - (count - remaining)))
                        pool = {}
                        for spend in origins:
                            key = id(spend.hit)
                            row = pool.setdefault(key, [spend, 0.])
                            row[1] += spend.layers
                        pool = {k:v for k,v in pool.items() if v[0].raw_ceiling > used_on_hit[k] + 1e-10}
                        extra = 0.
                        while available > 1e-10 and pool:
                            total_weight = sum(w for _, w in pool.values())
                            if not total_weight:
                                # The positive estimate has used every possible
                                # point on its hits. Allocate the rest only to
                                # the remaining physical capacities.
                                for key, row in pool.items():
                                    row[1] = row[0].raw_ceiling - used_on_hit[key]
                                total_weight = sum(w for _, w in pool.values())
                            assigned = 0.
                            for key, (spend, weight) in list(pool.items()):
                                if not weight:
                                    continue
                                room = spend.raw_ceiling - used_on_hit[key]
                                take = min(room, available * weight / total_weight)
                                shares.append((spend, take / count))
                                used_on_hit[key] += take
                                for balance in witnessed:
                                    if balance[0] is spend:
                                        balance[1] = max(0., balance[1] - take)
                                assigned += take
                                if room - take <= 1e-10:
                                    del pool[key]
                            extra += assigned
                            available -= assigned
                        if extra:
                            shared_excess[id(grant)] = nominal * extra / count
                            if remaining - extra <= 1e-10:
                                claims[-1] = target, earliest, frame, ids
                allocations[id(grant)] = shares
            previous_capacity = {}
            all_spent = defaultdict(float)
            for (instance, _), chunks in by_instance.items():
                all_spent[instance] += sum(spend.layers for spend, _ in chunks)
            for (instance, epoch), chunks in by_instance.items():
                first = chunks[0][0]
                end = self.shield_ends[instance]
                key = phase, first.target, first.death_life
                cutoff = min(self.latest_frame.get(phase, -1),
                             self.life_cutoffs.get((phase, first.target, epoch), float('inf')))
                possible[key].append((first.frame, end + 160, instance))
                can_transfer = instance in self.possible_transfer and all_spent[instance] >= 5
                if can_transfer:
                    transfers[phase, owner].append((first.frame, end + 160, instance))
                # A coalesced report that could belong to this shield but did
                # not match it completely precludes an additional inferred debit.
                conflicts = [hi for t, _, hi, ids in claims
                             if t == first.target and first.frame <= hi <= end + 160 and instance not in ids]
                skill = self.levels.get((owner, family))
                reports = self.reports.get((phase, owner, first.target, family), ())
                conflicts.extend(f for f, unresolved, _, _, _ in reports
                                 if first.frame <= f <= end + 160 and unresolved)
                # A later, explicit clear of every observed slot separates
                # subsequent hits from an ambiguous earlier grant. Drop its
                # entire prefix, including any fractional shield balance.
                resume = None
                if conflicts:
                    slots = {}
                    for f, _, stack, expiry, slot in reports:
                        slots[slot] = (stack, expiry)
                        if (f >= max(conflicts) and not stack and
                                not any(n and e > f for n, e in slots.values())):
                            resume = f
                            break
                # A visible stack bounds what was left of earlier conversions.
                # Apart from separately matched [8], its unseen part cannot be
                # booked a second time as an extra layer. Later hits can still
                # produce fresh debt in their own right.
                last_report = max((f for f, _, _, _, _ in reports
                                   if first.frame <= f <= end + 160), default=None)
                # In a continuous series of applications the outstanding stack
                # count can be capped. Without a confirming decrease, use an
                # upper bound and decline extra layers that could hit that cap.
                prior_end, prior_layers = previous_capacity.get(key, (-1, 0))
                if prior_end < first.frame:
                    prior_layers = 0
                prior_layers = max(prior_layers, self._live_layers(reports, first.frame))
                upper = prior_layers + int(sum(spend.layers for spend, _ in chunks) + 1e-10)
                previous_capacity[key] = end + 160, upper
                reason = None
                if instance in self.uncertain or (phase, instance) in self.continued:
                    reason = 'ambiguousOrIncomplete'
                elif can_transfer:
                    reason = 'transferUnobserved'
                elif not skill:
                    reason = 'unknownLevel'
                elif (conflicts or instance in ambiguous) and resume is None:
                    reason = 'unresolvedReport'
                elif upper > (120 if family == '20399' else 100):
                    reason = 'stackLimit'
                elif instance not in self.closed and instance in self.unknown_expiry:
                    reason = 'unknownCycle'
                if reason:
                    if only_target is None or first.target == only_target:
                        skipped[reason] += sum(remaining * spend.hp / 100 for spend, remaining in chunks)
                    if on_instance:
                        on_instance(phase, owner, first, reason, chunks)
                    continue
                if on_instance:
                    on_instance(phase, owner, first, "eligible", chunks)
                unit = absorb_capacity(skill, first.hp)
                if not unit:
                    continue
                # Consume only complete 1%-of-HP layers within this instance.
                # The unconverted fraction dies with the shield. Never carry it
                # into a later cast or round each hit independently.
                parts, need = [], 1.
                for spend, available in chunks:
                    if resume is not None and spend.frame <= resume:
                        if only_target is None or first.target == only_target:
                            skipped['unresolvedBeforeClear'] += available * spend.hp / 100
                        continue
                    if instance in self.estimated and last_report is not None and spend.frame <= last_report:
                        if only_target is None or first.target == only_target:
                            skipped['boundedBySnapshot'] += available * spend.hp / 100
                        continue
                    while available > 1e-10:
                        take = min(available, need)
                        parts.append((spend, take))
                        available -= take
                        need -= take
                        if need <= 1e-10:
                            # Both PC and 悟 execute once per 16 game frames.
                            # A removal settles the residual immediately. A
                            # heal cannot pay this layer before either trigger.
                            nominal_end = self.nominal_ends.get(instance, end)
                            ready = spend.frame + (nominal_end - spend.frame) % 16
                            if instance in self.closed:
                                ready = min(ready, end)
                            if ready <= cutoff:
                                duration = 128 if family == '20399' else 160
                                layer = ConvertedLayer(owner, first.target, skill, unit, ready,
                                                       ready + duration, instance, parts)
                                generated.append(layer)
                                generations[key].append(layer)
                            elif only_target is None or first.target == only_target:
                                skipped['beforeConversion'] += spend.hp / 100
                            parts, need = [], 1.
        cleared = {}
        for key, receipts in self.receipts.items():
            layers = generations.get(key)
            if not layers:
                continue
            balances = {layer: layer.unit for layer in layers}
            for frame, payment, identity in receipts:
                candidates = [layer for layer in layers if layer.frame <= frame < layer.end and balances[layer]
                              and (identity is None or identity == (layer.owner, layer.skill))]
                origins = {inst for lo, hi, inst in possible[key] if lo <= frame <= hi}
                origins.update(inst for lo, hi, inst in transfers[key[:2]] if lo <= frame <= hi)
                if not candidates or len(origins) != 1 or not origins.isdisjoint(self.estimated):
                    continue
                parts, left = [], payment[-1]
                for layer in candidates:
                    used = min(left, balances[layer])
                    parts.append((layer, used))
                    balances[layer] -= used
                    left -= used
                    if not left:
                        break
                cleared[payment[3]] = (payment, parts)
        return allocations, generated, cleared, dict(skipped), unique_excess, limited, shared_excess


@dataclass
class OpenGrant:
    grant: ZikuGrant
    unit: int | None
    stacks: int
    remaining: int | None

    def layers_left(self):
        if not self.unit:
            return self.stacks
        return (self.remaining + self.unit - 1) // self.unit


class ZikuInstance:
    """JCL identifies a slot and total stacks but not a payment's grant. Use FIFO within that slot."""
    def __init__(self):
        # Two FIFO balances bound how far the cursor could have advanced when
        # JCL [8] also had another active absorption effect on the same target.
        self.least_spent = deque()
        self.most_spent = deque()
        self.frame = None
        self.stacks = 0

    def reconcile(self, frame):
        if self.frame is None or frame == self.frame:
            return
        # The stack reduction/deletion often precedes the Skill [8] in the same
        # frame. Discard unpaid removed layers only after its payments were seen.
        for balance in (self.least_spent, self.most_spent):
            self._discard_removed(balance)
        self.frame = None

    def detach_openings(self):
        """Keep FIFO balances across an excluded phase, but freeze earlier match scores."""
        detached = {}
        for balance in (self.least_spent, self.most_spent):
            for entry in balance:
                old = entry.grant
                if old not in detached:
                    detached[old] = ZikuGrant(None, old.owner, old.skill, old.layers)
                entry.grant = detached[old]

    def expired(self, frame):
        """Refund only confirmed unused capacity from grants debited in this segment."""
        self.reconcile(frame)
        return [(entry.grant, entry.remaining) for entry in self.most_spent
                if entry.remaining and entry.grant.pressure is not None and entry.grant.time is not None]

    def _discard_removed(self, balance):
        excess = sum(g.layers_left() for g in balance) - self.stacks
        while excess > 0 and balance:
            grant = balance[0]
            layers = grant.layers_left()
            if layers <= excess:
                balance.popleft()
                excess -= layers
            else:
                grant.stacks = layers - excess
                if grant.unit is not None:
                    grant.remaining = grant.stacks * grant.unit
                break

    def update(self, event, owner, unit, opened, active, prepaid_remainder=0, observed_grant=None):
        frame = getattr(event, 'frame', event.time)
        self.reconcile(frame)
        stack = event.stack if active else 0
        # JCL can coalesce two stack reports. In between, [8] may already
        # prove that some old layers were paid. Compare against the maximum
        # remaining layers before this update, not the previous report alone.
        remaining = min(self.stacks, sum(g.layers_left() for g in self.least_spent))
        added = max(0, stack - remaining)
        self.frame, self.stacks = frame, stack
        if added:
            grant = observed_grant or ZikuGrant(opened, owner, event.full_id.strip('"'), added)
            grant.layers = added
            for balance in (self.least_spent, self.most_spent):
                balance.append(OpenGrant(grant, unit, added, added * unit - prepaid_remainder if unit is not None else None))
            return grant

    def uncertain_payment(self, frame, amount):
        self.reconcile(frame)
        self._allocate(self.most_spent, amount)

    def confirmed_available(self, frame):
        """Lower bound even if every earlier ambiguous [8] was paid from this slot."""
        self.reconcile(frame)
        return sum(entry.remaining or 0 for entry in self.most_spent)

    def consume(self, frame, amount):
        self.reconcile(frame)
        low = self._allocate(self.least_spent, amount)
        high = self._allocate(self.most_spent, amount)
        parts = []
        # For a fixed-size FIFO payment, its overlap with one grant is smallest
        # at one of the two extreme cursor positions. Only that amount is certain.
        for grant in low:
            confirmed = min(low[grant], high.get(grant, 0))
            if confirmed:
                grant.paid += confirmed
                parts.append((grant, confirmed))
        return parts

    @staticmethod
    def _allocate(balance, amount):
        parts = {}
        while amount > 0 and balance:
            grant = balance[0]
            if grant.remaining is None and len(balance) > 1:
                # Without per-layer HP or a known crossing, the application time is ambiguous.
                break
            consumed = amount if grant.remaining is None else min(amount, grant.remaining)
            if grant.remaining is not None:
                grant.remaining -= consumed
            if consumed:
                parts[grant.grant] = consumed
                amount -= consumed
            if grant.remaining == 0:
                balance.popleft()
        return parts
