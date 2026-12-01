"""Track only therapy actually intercepted by 20399, back to its grant."""
from collections import deque
from dataclasses import dataclass
from replayer.HealingAbsorb import AbsorbOpening


@dataclass(eq=False)
class ZikuGrant:
    time: int | None
    owner: str
    skill: str
    layers: int
    paid: int = 0
    pressure: AbsorbOpening | None = None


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

    def update(self, event, owner, unit, opened, active):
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
            grant = ZikuGrant(opened, owner, event.full_id.strip('"'), added)
            for balance in (self.least_spent, self.most_spent):
                balance.append(OpenGrant(grant, unit, added, added * unit if unit is not None else None))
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
