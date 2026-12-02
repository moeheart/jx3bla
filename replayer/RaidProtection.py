"""Capacity estimates for actual JCL [9] damage absorbs (distinct from healing debt)."""
from dataclasses import dataclass
from typing import Optional

from equip.CangshengAttributeData import formal_parameters
from replayer import Name


MEIHUA_WHITE = (20, 25, 30, 35, 40, 43, 46, 49, 52, 55, 58, 61, 64, 67,
                70, 73, 76, 79, 82, 85, 88, 91, 94, 97, 500)


def meihua_capacity(panel, cast):
    """50级15054/44413。取随机白字中值，无对应命中时按25级及面板会心期望估计。"""
    if not panel or not panel.get('治疗'):
        return None
    level = cast.level if cast else 25
    if not 1 <= level <= 75:
        return None
    rank = min(level, 25)
    rand = 5 * (1 + (rank > 8) + (rank > 15) + (rank > 20))
    white = 2 * MEIHUA_WHITE[rank - 1] + rand
    frame = 266.6246544 if level <= 25 else (241.28928 + (level - 25) * 5.82) * .85 * 1.3
    ap = int(panel['治疗'] * frame / (16 * formal_parameters()['nTherapyAPToDPS'] / 100))
    # 44413 使用会心期望结算，天音知脉说明“吸收量提高90%”；15054取真实会心（可见时）。
    tianyin = cast and cast.id == '44413'
    critical = None if tianyin else getattr(cast, 'isCritical', None)
    probability = max(0, min(1, panel.get('会心', 0))) if critical is None else int(critical)
    effect = panel.get('会心效果', 1.75) + panel.get('额外会心效果', 0)
    amount = int((white + ap) * (1 + probability * (effect - 1)))
    return int(amount * 1.9) if tianyin else amount


def shield_capacity(full_id, target_hp, recipient, caster):
    terms = Name.DAMAGE_SHIELD_CAPACITY.get(full_id, ())
    if not terms:
        return None
    total = 0
    for attribute, flat, coef in terms:
        # 复合分系盾的几个容量相互独立，JCL [9] 无逐系消耗量。
        if len(terms) > 1 and attribute.endswith('DamageAbsorb') and attribute != 'atGlobalDamageAbsorb':
            return None
        if attribute.endswith('BySelfMaxLife'):
            stat = target_hp
        elif 'BySelf' in attribute or 'BySpirit' in attribute or 'ByAgility' in attribute:
            panel = recipient if 'BySelf' in attribute else caster
            field = {'Spirit': '根骨', 'Agility': '身法', 'Vitality': '体质'}[attribute.split('By')[-1].replace('Self', '')]
            stat = (panel or {}).get(field)
        elif attribute.endswith('ByParryValue'):
            # 雄峦的 A 是自身拆招值的千分制系数。
            stat = (recipient or {}).get('拆招')
            flat, coef = 0, flat
        elif coef:
            # 原始常量盾 B 非零时另有运行时修正，不能把 A 当作精确容量。
            return None
        else:
            stat = 0
        if coef and stat is None:
            return None
        total += flat + int((stat or 0) * coef / 1024)
    return max(0, total)


@dataclass
class RaidShield:
    order: int
    capacity: Optional[int]
    meihua: bool
    initial_snapshot: bool
    max_health: Optional[int] = None
    spent: int = 0

    def __post_init__(self):
        self.remaining = self.capacity
        self.initial_left = self.capacity
        self.possible_fill = 0

    def fill(self, overflow):
        if self.remaining is not None:
            self.remaining = min(self.capacity, self.remaining + overflow)
        else:
            self.possible_fill += overflow

    def consume(self, amount):
        used = amount if self.remaining is None else min(amount, self.remaining)
        self.spent += used
        if self.remaining is not None:
            self.remaining -= used
        credit = used
        if self.meihua:
            if self.initial_snapshot:
                credit = 0  # 初次看见时可能已全部由后续治疗填充。
            elif self.initial_left is not None:
                credit = min(used, self.initial_left)
                self.initial_left -= credit
            else:
                # 没有属性时只能确认超过可见回填上界的部分来自初盾。
                possible = min(used, self.possible_fill)
                self.possible_fill -= possible
                credit -= possible
        return used, credit

    def observe(self, amount):
        """Spend an observed 龙葵 [9] payment, even if HP underestimated its size."""
        self.spent += amount
        if self.remaining is not None:
            self.remaining = max(0, self.remaining - amount)
