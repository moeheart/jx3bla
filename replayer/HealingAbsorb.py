"""Nominal, pre-payment capacity of a newly applied healing absorb."""
from dataclasses import dataclass
from replayer import Name


# These are the PC and 悟 healing-absorb effects of the player's 龙葵自苦.
# Only they can incur a negative credit. An NPC with the same display name cannot.
ZIKU_IDS = frozenset({"20399", "71160"})

# 浮屠寂庐 10132，35909/1 的 atGlobalTherapyAbsorb。保留 10009 原始生成表。
NAIL_CAPACITY = 12000
ABSORBS_162 = {**Name.THERAPY_ABSORB_BUFFS, "2,35909,1": (NAIL_CAPACITY, 0)}


def absorb_buffs(game_edition):
    if game_edition >= 162:
        return ABSORBS_162
    return Name.THERAPY_ABSORB_BUFFS if game_edition >= 160 else Name.LEGACY_THERAPY_ABSORB_BUFFS


@dataclass
class AbsorbOpening:
    """Pressure on the healing axis, never a physical hit or a change to current HP."""
    skill: str
    capacity: int | None
    max_health: int | None
    confirmed_paid: int = 0

    @property
    def amount(self):
        value = self.capacity if self.capacity is not None else self.confirmed_paid
        return min(value, self.max_health) if self.max_health is not None else value


def absorb_capacity(full_id, max_health, stacks=1, game_edition=160):
    """Estimate one new grant in HP. Return None for unmodeled IDs or missing required HP.

    The caller supplies new stacks, not live stacks, and caps the activation
    separately. Integer rounding is per layer, as in the 自苦 consumption ledger.
    """
    table = absorb_buffs(game_edition)
    parameters = table.get(full_id.strip('"'))
    if parameters is None:
        return None
    flat, life = parameters
    if stacks <= 0:
        return 0
    if life:
        if max_health is None or max_health <= 0:
            return None
        flat += int(max_health * life // 1024)
    return flat * stacks
