"""Split the measured recipient-side healing multiplier between its evidenced sources."""
from replayer import Name


# JCL Buff sources of these named player effects identify the actual provider.
# Include self-only received-healing effects: they still affect another healer's cast.
# Generic formation / NPC and equipment procs can modify the denominator without
# proving the actual provider. Exclude such effects from the personal numerator.
PROVIDER_BUFFS = {
    '31886',                     # 听风同命：万花给自己和搭档各挂一次
    '5795', '33484', '20884',    # 云袖、雪海、龙葵自苦增疗
    '12361', '12400',            # 棠梨的两端，分别按实际目标结算
    '4503', '6338', '6339', '9832',  # 劫后、取法、舍利心
    '203', '6310', '24825',      # 啸如虎、踏北邙、金瓯
    '71093', '71101', '71654',   # 悟绕梁、百啭、高山流水·绕梁
    '15385',                     # 万花冬去春来，Exclude=0，多来源可共存
}

# 70176 is a scoped rollback buff created inside the native skill hit.
# 71615 is the source-specific 云袖·悟 marker; 31328 records 雪海's end heal.
# None provides a persistent, general multiplier to every incoming heal.
ROLLBACK_BUFFS = {'70176'}
CUSTOM_HEALS = {'23951', '41604'}
YUNXIU_WU = '2,71615,1'
YUNXIU_WU_SKILLS = {'100086', '100095', '100362'}


class ReceivedHealing:
    def __init__(self, players, summon_owners=None, game_edition=161):
        self.players = players
        self.summon_owners = summon_owners or {}
        self.active = {}
        self.current_tables = game_edition >= 160
        self.game_edition = game_edition
        self.fengxiu = {}

    def index(self, events):
        """Index native wind-sleeve casts/684 coverage for recipient-authored 5795."""
        self.fengxiu.clear()
        if not self.current_tables:
            return
        for event in events:
            if event.dataType == 'Buff' and event.id == '684' and event.level in (1, 3):
                if (not event.stack or event.delete in (True, 'true', '1', 1)
                        or not getattr(event, 'isValid', True)):
                    continue
            elif event.dataType != 'Skill' or event.id not in ('505', '555'):
                continue
            source = self.summon_owners.get(event.caster, event.caster)
            if event.target in self.players and source in self.players:
                self.fengxiu.setdefault((event.target, getattr(event, 'frame', event.time)), set()).add(source)

    def reset(self, target=None):
        if target is None:
            self.active.clear()
        else:
            self.active.pop(target, None)

    def buff(self, event):
        if not self.current_tables or event.target not in self.players or event.id in ROLLBACK_BUFFS:
            return
        full_id = event.full_id.strip('"')
        coefficient = Name.THERAPY_DICT.get(full_id, {}).get('atBeTherapyCoefficient', 0)
        if full_id == YUNXIU_WU:
            # 三个原生招式检查自己的71615，然后只在此次命中内挂70176.10并回滚。
            coefficient = Name.THERAPY_DICT['2,70176,10']['atBeTherapyCoefficient']
        if full_id == '2,35862,1' and self.game_edition >= 162:
            # 千疮百孔，10132 Buff.tab 的受疗系数与层数上限。
            coefficient, exclusive, max_stack = -410, True, 3
        elif not coefficient:
            return
        else:
            exclusive, max_stack = Name.RECEIVED_HEALING_STACK_RULES.get(full_id, (True, 1))
        if full_id == '2,34376,1' and self.game_edition == 162:
            max_stack = 10  # 10121 changes only the stack cap of 失魂.
        slot = getattr(event, 'instanceID', None)
        if slot in ('0', 0):
            slot = None
        key = event.id if exclusive else (event.id, slot or event.caster)
        target_buffs = self.active.get(event.target)
        if (event.stack <= 0 or event.delete in (True, 'true', '1', 1)
                or not getattr(event, 'isValid', True)):
            current = target_buffs.get(key) if target_buffs else None
            if current and current[:3] == (full_id, event.caster, slot):
                del target_buffs[key]
            return
        if target_buffs is None:
            target_buffs = self.active[event.target] = {}
        provider = self.summon_owners.get(event.caster, event.caster)
        if event.id == '12400':
            # 王母挥袂在搭档身上授予12361，搭档用18507反向对七秀挂12400。
            provider = event.target
        if event.id == '5795' and event.caster == event.target:
            # 原生5795用受益者的ID发出，684和技能505/555才携带风袖的施放者。
            frame = getattr(event, 'frame', event.time)
            candidates = set()
            for offset in (-2, -1, 0, 1, 2):
                candidates.update(self.fengxiu.get((event.target, frame + offset), ()))
            provider = next(iter(candidates)) if len(candidates) == 1 else None
            if not candidates:
                old = target_buffs.get(key)
                if old and old[:4] == (full_id, event.caster, slot, getattr(event, 'end', 0)):
                    provider = old[5]
        target_buffs[key] = (full_id, event.caster, slot, getattr(event, 'end', 0),
                             coefficient * min(event.stack, max_stack),
                             provider if event.id in PROVIDER_BUFFS or full_id == YUNXIU_WU else None)

    def _terms(self, target, frame, healer=None, skill_id=None):
        entries = self.active.get(target)
        if not entries:
            return 0, 0, {}
        total, positives, providers = 0, 0, {}
        expired = []
        for key, (full_id, _, _, end, value, source) in entries.items():
            if end and frame is not None and frame >= end:
                expired.append(key)
                continue
            if full_id == YUNXIU_WU and (source != healer or skill_id not in YUNXIU_WU_SKILLS):
                continue
            total += value
            positives += max(0, value)
            if source is not None and value > 0 and source in self.players:
                k = (source, full_id)
                providers[k] = providers.get(k, 0) + value
        for key in expired:
            del entries[key]
        return total, positives, providers

    def terms(self, target, frame, healer=None):
        """Return (signed total /1024 coefficient, attributable positive numerators)."""
        total, _, providers = self._terms(target, frame)
        return total, providers

    def _packet_terms(self, target, frame, healer, full_id):
        skill = full_id.replace('"', '')
        skill_id = None
        if skill != 'needleFirst,1,23951,115':
            fields = skill.split(',')
            if len(fields) != 3 or fields[0] not in ('1', '2') or fields[1] in CUSTOM_HEALS:
                return 0, 0, {}
            if fields[0] == '1':
                skill_id = fields[1]
        return self._terms(target, frame, healer, skill_id)

    def fractions(self, target, frame, healer, full_id, channel='ordinary'):
        """Shares of a settled heal when only one of [6] or [8] is present."""
        if channel not in ('ordinary', 'debt'):
            return {}
        total, positives, providers = self._packet_terms(target, frame, healer, full_id)
        if not providers or 1024 + total <= 0:
            return {}
        # With strong anti-healing the base heal without positive effects can be
        # zero. Split at most the actual awarded heal, retaining provider ratios.
        denominator = max(1024 + total, positives)
        return {key: value / denominator for key, value in providers.items()}

    def packet_fractions(self, target, frame, healer, full_id, ordinary, debt):
        """Attribute the observed [6] and [8] legs without changing either amount."""
        if not debt:
            return (self.fractions(target, frame, healer, full_id) if ordinary else {}), {}
        if not ordinary:
            return {}, self.fractions(target, frame, healer, full_id, 'debt')
        total, positives, providers = self._packet_terms(target, frame, healer, full_id)
        if not providers or 1024 + total <= 0:
            return {}, {}
        # The no-positive counterfactual still pays the debt first. Consequently
        # the measured uplift occupies the ordinary remainder before the debt.
        extra = (ordinary + debt) * min(1, positives / (1024 + total))
        extra_ordinary = min(ordinary, extra)
        extra_debt = max(0, extra - extra_ordinary)
        ordinary_share = {k: p / positives * (extra_ordinary / ordinary) for k, p in providers.items()}
        debt_share = {k: p / positives * (extra_debt / debt) for k, p in providers.items()} if extra_debt else {}
        return ordinary_share, debt_share
