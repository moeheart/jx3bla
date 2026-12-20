"""将 JCL 的命中、实际化解和实际清债转换为逐人 tHPS 输入。"""
from bisect import bisect_right
from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from replayer import Name
from replayer.HealingAbsorb import AbsorbOpening, ZIKU_IDS, absorb_buffs, absorb_capacity
from replayer.HealingPenetration import raid_penetration
from replayer.Longkui import debt_levels, shield_evidence
from replayer.RaidHealing import BoostedHeal, DebtPacket, HpLossEvent, NeedlePayment, RaidHealing
from replayer.ReceivedHealing import ReceivedHealing
from replayer.RaidProtection import RaidShield, meihua_capacity, shield_capacity
from replayer.TemporaryLife import TemporaryLife, CAP_EFFECTS
from replayer.TimingHps import TimingHps
from replayer.Ziku import ZikuGrant, ZikuInstance, payments_before_snapshot


SCHOOLS = ('Physics', 'Solar', 'Neutral', 'Lunar', 'Poison')


# 2231.1–5 的传导基础比例；2316 的奇数等级为普通，偶数等级为带 6892。
GU_HUO_PERCENT = (30, 35, 40, 45, 60)
GU_HUO_SKILLS = {"冰蚕牵丝", "醉舞九天", "千蝶吐瑞", "圣手织天", "迷仙引梦",
                 "蝶旋", "蝶池", "玄水蛊", "女娲补天", "蛊虫献祭"}


def gu_huo_amount(event, buff_level):
    """可识别疗伤蛊术的有效治疗产生的原始传导量。调用处核对宿主及覆盖。"""
    if not 1 <= buff_level <= 10:
        return 0
    key = event.full_id.strip('"')
    name = Name.SKILL_NAME.get(key, Name.SKILL_NAME.get(key.rsplit(',', 1)[0] + ',0', ''))
    if name not in GU_HUO_SKILLS:
        return 0
    effective = int(event.fullResult.get("14", 0))
    percent = GU_HUO_PERCENT[(buff_level - 1) // 2]
    return effective * percent * (125 if buff_level % 2 == 0 else 100) // 10000


def update_gu_huo_host(hosts, event):
    if event.id == '3579' and event.full_id.strip('"').startswith('1,3579,') and 1 <= event.level <= 10:
        # 2448 的 Apply 由确认中蛊的宿主向补天反向施放 3579。JCL 的 2316 更新可能稍晚。
        frame = getattr(event, 'frame', None)
        hosts[event.target] = (event.caster, event.level, 0 if frame is None else frame + 480, None)
        return
    if event.id != '2316':
        return
    owner = event.caster
    slot = getattr(event, 'instanceID', None)
    if event.stack and event.delete not in (True, 'true', '1', 1) and getattr(event, 'isValid', True):
        hosts[owner] = (event.target, event.level, getattr(event, 'end', 0), slot)
    elif owner in hosts and hosts[owner][0] == event.target and (not slot or hosts[owner][3] == slot):
        hosts.pop(owner)


def gu_huo_transfer(hosts, event):
    host = hosts.get(event.caster)
    if not host:
        return None
    target, level, end, _ = host
    frame = getattr(event, 'frame', None)
    if end and frame is not None and frame > end:
        hosts.pop(event.caster)
        return None
    if target == event.target:
        return None
    amount = gu_huo_amount(event, level)
    return (target, amount) if amount > 0 else None


class JclTimingHps:
    def __init__(self, scorer, players, bad_periods, summon_owners=None, game_edition=161, combat_start=None):
        self.scorer = scorer
        self.raid = RaidHealing()
        self.players = players
        self.summon_owners = summon_owners or {}
        self.received = ReceivedHealing(players, self.summon_owners, game_edition)
        self.game_edition = game_edition
        self.absorb_buffs = absorb_buffs(game_edition)
        self.resist_profiles = Name.RESIST_BY_SCHOOL_DICT
        if game_edition >= 162:
            # 10132 钻心印、剜骨痕、陨铁震荡均为全系易伤，每层 +1024/1024。
            self.resist_profiles = {**self.resist_profiles, **{
                f'2,{key},1': dict.fromkeys(SCHOOLS, -1024) for key in ('34272', '34273', '36082')}}
        self.combat_start = combat_start
        self.bad_periods = bad_periods
        self.period_index = 0
        self.excluded = False
        self.shields = {}
        self.shield_panels = {}
        self.raid_shield_estimates = set()
        self.meihua_casts = {}
        self.tongmeng_sources = set()
        self.longkui_starts, self.longkui_hits, self.shield_closures, self.longkui_fractions = {}, {}, {}, {}
        self.longkui_talents = {}
        self.ziku_blocked_forms = {}
        if hasattr(players, 'items'):
            for player, data in players.items():
                talents = (getattr(data, 'qx', None) or {}).values()
                self.longkui_talents[player] = {str(t.get('2')) for t in talents if isinstance(t, dict)}
        self.protection_sequence = 0
        self.resists = {}
        self.debts = {}
        self.early_ziku = {}
        self.prepaid_ziku = defaultdict(int)
        self.early_ziku_credits = {}
        self.baiye = {}
        self.health_snapshots = {}
        self.parents = defaultdict(set)
        self.parent_slots = defaultdict(set)
        self.gu_huo_hosts = {}
        self.gu_huo_effective = defaultdict(float)
        self.logged_gu_huo = set()
        self.absorbed_gu_huo = set()
        self.deficits = {}
        self.deficit_caps = {}
        self.source_order = float('inf')
        self.audit = dict.fromkeys((
            'hits', 'netDamage', 'grossDamage', 'shieldObserved', 'shieldAttributed',
            'shieldAmbiguous', 'shieldUnknown', 'shieldExcluded', 'mitigationEstimated', 'mitigationAttributed',
            'mitigationUnattributed', 'mitigationUnresolvedHits', 'ordinaryRaw',
            'debtObserved', 'debtAttributed', 'debtTimed', 'debtUnknownOpening', 'lifeStealRaw',
            'baiyeBuffUpdatesSeen', 'baiyeCoveredHits',
            'nominalDamage', 'actualDamage', 'missingEffectiveDamageHits', 'effectiveOnlyHits',
            'effectiveAbovePositiveNominalHits', 'healthKnownHits', 'healthLookaheadHits', 'healthMissingHits',
            'healthMissingNominal', 'healthMissingActual', 'effectiveOnlyAmount',
            'cappedHits', 'nominalOverCap', 'shieldOverCap', 'mitigationOverCap',
            'shieldEligible', 'shieldAttributedEligible', 'mitigationEligible', 'mitigationAttributedEligible',
            'debt20399Identified', 'debt20399PaidByCreator', 'debt20399PaidByOther', 'debt20399SourceUnknown',
            'zikuCharged', 'zikuUnknownGrant', 'zikuConcurrentAbsorbs', 'zikuUnlocatedAmount', 'zikuUnobservedGrant',
            'absorbPressureGrants', 'absorbPressureAmount', 'absorbPressureUnknown', 'absorbPressureFromPayments',
            'guHuoEstimatedRaw', 'guHuoEstimatedEffective',
            'raidShieldObserved', 'raidShieldAttributed', 'raidShieldUnresolved',
            'raidShieldMeihuaFillExcluded', 'raidShieldCapacityEstimated',
            'raidShieldCapacityUnknown', 'raidShieldOverlappingHits',
            'raidShieldPreexistingMeihua', 'raidShieldNonplayer',
            'raidMitigationEstimated', 'raidMitigationAttributed', 'raidMitigationTeam',
            'raidMitigationUnattributed', 'raidMitigationUnresolvedHits',
            'raidAbsorbPressureGrants', 'raidAbsorbPressureAmount', 'raidAbsorbPressureUnknown',
            'raidAbsorbPressureFromPayments', 'raidZikuGrants', 'raidZikuNominal', 'raidZikuExpiry',
            'raidZikuUnmatchedPaymentRaw',
            'earlyZikuPaid', 'earlyZikuPartialLayer',
            'longkuiInconsistentHits', 'longkuiObservedGrants',
            'maxHpObservedGrants', 'maxHpEstimatedGrants', 'maxHpUnknownCuts',
            'maxHpEstimatedClipped', 'maxHpUnattributedCut',
        ), 0)
        self.audit['absorbPressureByBuff'] = {}
        self.audit['raidAbsorbPressureByBuff'] = {}
        self.temporary = TemporaryLife(self.raid, self.players, self.audit, self.scorer)

    def start_raid_window(self, target, time=None, frame=None):
        """Start new damage and funding ledgers with the target's current buff state."""
        # These are input tables or indexes built once by index_health. Buff balances,
        # pending payments, HP and the source's live state must remain independent.
        shared = (self.players, self.summon_owners, self.absorb_buffs, self.bad_periods,
                  self.shield_panels, self.longkui_talents, self.health_snapshots, self.meihua_casts,
                  self.tongmeng_sources, self.logged_gu_huo, self.absorbed_gu_huo, self.received.fengxiu,
                  self.temporary.needle_first, self.temporary.needle_packets, self.temporary.needle_grants,
                  self.temporary.needle_stops, self.temporary.observed, self.temporary.deferred,
                  self.temporary.ambiguous_drops, self.early_ziku, self.longkui_starts, self.longkui_hits,
                  self.shield_closures, self.longkui_fractions)
        memo = {id(index): index for index in shared}
        memo[id(self.early_ziku_credits)] = {}
        raid = RaidHealing()
        raid.ziku_pricing.levels = self.raid.ziku_pricing.levels
        raid.ziku_pricing.cast_frames = self.raid.ziku_pricing.cast_frames
        for states in self.shields.values():
            raid.ziku_pricing.uncertain.update(b['raidShield'].order for b in states.values())
        memo[id(self.raid)] = raid
        if self.scorer is not None:
            memo[id(self.scorer)] = TimingHps(self.scorer.half_life_seconds, self.scorer.share)
        # A pre-existing 大针/禅语 still determines the target's HP ceiling and any
        # cut on expiry. Its still-live needle participates in overlapping rHPS
        # windows, but no earlier physical funding or damage enters the new budget.
        live = self.temporary.live
        active = self.temporary.live_needles
        targets = {target}
        if '28704' in self.longkui_talents.get(target, ()):
            targets.update(live)
            targets.update(active)
        for recipient in targets:
            needles = self.temporary.active_needles(recipient, time, frame)
            for windows in live.get(recipient, {}).values():
                for original in windows:
                    fresh = replace(original, filled=0, clipped=0, payments=list(needles), damage=[], cuts=[])
                    memo[id(original)] = fresh
                    if fresh.eligible:
                        raid.life_windows.append(fresh)
        memo[id(live)] = defaultdict(dict, {t: deepcopy(live.get(t, {}), memo) for t in targets})
        memo[id(active)] = defaultdict(dict, {t: dict(active.get(t, {})) for t in targets})
        return deepcopy(self, memo)

    def index_health(self, events):
        """只有 JCL 5 的非零绝对上限可封顶；255 是比例血条。"""
        self.health_snapshots.clear()
        self.parents.clear()
        self.parent_slots.clear()
        self.logged_gu_huo.clear()
        self.meihua_casts.clear()
        self.tongmeng_sources.clear()
        self.absorbed_gu_huo.clear()
        if self.game_edition >= 161:
            self.raid.ziku_pricing.levels = debt_levels(events)
            self.early_ziku = payments_before_snapshot(events, self.absorb_buffs)
            (self.longkui_starts, self.longkui_hits, self.shield_closures,
             self.longkui_fractions) = shield_evidence(events, self.longkui_talents, self.raid.ziku_pricing.cast_frames)
        needle_terms = ReceivedHealing(self.players, self.summon_owners, self.game_edition)
        needle_targets = set()
        if self.game_edition >= 160:
            boundaries = [time for time, _ in self.bad_periods]
            if self.combat_start is not None:
                boundaries.append(self.combat_start)
            self.temporary.index(events, boundaries)
            self.received.index(events)
            needle_terms.fengxiu = self.received.fengxiu
            # Only the 悟 first heal can receive a player-provided healing boost.
            needle_targets = {m.pulse.target for m in self.temporary.needle_packets.values()
                              if m.payment[3] == 'needleFirst,1,23951,115'}
        for order, event in enumerate(events):
            if (event.dataType == 'Battle' and getattr(event, 'isPlayerState', False)
                    and event.id in self.players and event.hpMax > 0 and event.hpMax != 255):
                self.health_snapshots.setdefault(event.id, []).append((event.time, order, event.hpMax))
            elif event.dataType == 'Buff':
                self._parent(event)
                if event.target in needle_targets:
                    needle_terms.buff(event)
            elif event.dataType == 'Death' and event.id in needle_targets:
                needle_terms.reset(event.id)
            elif needle_targets and id(event) in self.temporary.needle_packets:
                match = self.temporary.needle_packets[id(event)]
                time, caster, channel, skill, raw = match.payment
                fractions, _ = needle_terms.packet_fractions(event.target, getattr(event, 'frame', None),
                    caster, skill, raw, int(event.fullResult.get('8', 0)))
                match.payment = NeedlePayment((time, caster, channel, self._raid_heal_skill(skill, fractions), raw))
            elif event.dataType == 'Skill' and event.id in ('15054', '44413'):
                key = (event.caster, event.target, getattr(event, 'frame', event.time))
                self.meihua_casts[key] = event if key not in self.meihua_casts else None
            elif event.dataType == 'Skill' and event.id in ('28699', '39665'):
                self.tongmeng_sources.add(event.caster)
            elif event.dataType == 'Skill' and (event.heal or event.fullResult.get('8')) and self._is_gu_huo(event):
                evidence = (getattr(event, 'frame', event.time), event.caster, event.target)
                if event.heal > 0:
                    self.logged_gu_huo.add(evidence)
                elif int(event.fullResult.get('8', 0)) > 0:
                    self.absorbed_gu_huo.add(evidence)
        for entries in self.health_snapshots.values():
            entries.sort()

    def player_state(self, event):
        if event.id not in self.players or event.hpMax in (0, 255):
            return
        self.deficit_caps[event.id] = event.hpMax
        self.temporary.state(event)
        self.raid.ziku_pricing.observe_health(event.id, event.hpMax)
        self.deficits[event.id] = min(event.hpMax, max(0, event.hpMax - event.hp))
        current = self.raid.active.get(event.id)
        if current and current[0] != self.temporary.base_cap(event.id, event.hpMax) and id(event) not in self.temporary.deferred:
            self.raid.reset(event.id)

    @staticmethod
    def _is_gu_huo(event):
        key = event.full_id.strip('"')
        return Name.SKILL_NAME.get(key, Name.SKILL_NAME.get(key.rsplit(',', 1)[0] + ',0')) == "蛊惑众生"

    @staticmethod
    def _raid_heal_skill(skill, fractions):
        if not fractions:
            return skill
        shares = tuple((provider, buff, share) for (provider, buff), share in fractions.items())
        return BoostedHeal(skill, shares)

    def _transfer(self, event):
        """JCL 未逐笔记录的传导按宿主、母技能和母治疗有效量推算。"""
        caster = event.caster
        transfer = gu_huo_transfer(self.gu_huo_hosts, event)
        if not transfer:
            return
        target, amount = transfer
        level = self.gu_huo_hosts[caster][1]
        evidence = (getattr(event, 'frame', event.time), caster, target)
        if evidence in self.logged_gu_huo:
            return
        absorbed = evidence in self.absorbed_gu_huo
        deficit = self.deficits.get(target, 0)
        paid = 0 if absorbed else min(amount, deficit)
        self.deficits[target] = deficit - paid
        self.gu_huo_effective[caster] += paid
        self.audit['guHuoEstimatedRaw'] += amount
        self.audit['guHuoEstimatedEffective'] += paid
        # 以 2316 的实际等级保留该次传导来源；明细合并为蛊惑众生。
        skill = "4,2,2316," + str(level)
        if not absorbed:
            # Here the parent [14] gives only the base transfer. jx3sim's
            # applyHeal resolves the host's own received-healing effects once.
            frame = getattr(event, 'frame', None)
            coefficient, _ = self.received.terms(target, frame, caster)
            raid_amount = amount * max(0, 1024 + coefficient) // 1024
            shares = self.received.fractions(target, frame, caster, "2,2316," + str(level))
            raid_skill = self._raid_heal_skill(skill, shares)
            self.audit['ordinaryRaw'] += raid_amount
            self.raid.pay(event.time, target, caster, "ordinary", raid_skill, raid_amount)
            if raid_amount:
                reserved = self.temporary.change(target, min(raid_amount, deficit), event.time, caster, raid_skill, raid_amount)
                if self.scorer is not None:
                    self.scorer.heal(event.time, target, caster, raid_amount-reserved, raid_skill)
        return target, skill, amount, paid

    def health_at(self, target, time, source_order):
        entries = self.health_snapshots.get(target)
        if not entries:
            return None, 'healthMissingHits'
        pos = bisect_right(entries, (time, source_order, float('inf')))
        if pos:
            return entries[pos-1][2], 'healthKnownHits'
        return entries[0][2], 'healthLookaheadHits'

    def advance(self, time):
        while self.period_index < len(self.bad_periods):
            boundary, excluded = self.bad_periods[self.period_index]
            if time < boundary:
                break
            self.period_index += 1
            if excluded and not self.excluded:
                if self.scorer is not None:
                    self.scorer.reset()
                self.raid.reset()
                for states in self.shields.values():
                    self.raid.ziku_pricing.continued.update((self.raid.ziku_pricing.phase + 1, b['raidShield'].order)
                                                           for b in states.values() if b['closed'] is None)
                self.raid.ziku_pricing.phase += 1
                self.early_ziku_credits.clear()
                self.temporary.exclude()
                # Retain stack counts: a reduction after the gap is not a new
                # grant. Later payments must not change an earlier segment's score.
                for instances in self.debts.values():
                    for entry in instances.values():
                        entry.update(opened=None, pressureActive=False, pressureOpening=None)
                        if 'ziku' in entry:
                            entry['ziku'].detach_openings()
            self.excluded = bool(excluded)

    def death(self, target):
        if target in self.players:
            if self.scorer is not None:
                self.scorer.reset(target)
            self.raid.reset(target)
            self.raid.ziku_pricing.end_life(target)
            self.raid.ziku_pricing.death_lives[target] += 1
            self.ziku_blocked_forms.pop(target, None)
            self.temporary.reset(target)
            self.received.reset(target)
            self.deficits.pop(target, None)
            self.gu_huo_hosts = {owner: host for owner, host in self.gu_huo_hosts.items()
                                 if target not in (owner, host[0])}
            for table in (self.shields, self.resists, self.debts, self.baiye):
                table.pop(target, None)

    def buff(self, event):
        if event.target not in self.players:
            return
        full_id = event.full_id.strip('"')
        self.advance(event.time)
        if not self.excluded:
            pricing = self.raid.ziku_pricing
            pricing.latest_frame[pricing.phase] = getattr(event, 'frame', event.time)
        if event.id == '7913':
            if event.stack and event.delete not in (True, 'true', '1', 1) and getattr(event, 'isValid', True):
                self.ziku_blocked_forms[event.target] = getattr(event, 'end', 0) or float('inf')
                self.raid.ziku_pricing.uncertain.update(b['raidShield'].order for b in self.shields.get(event.target, {}).values()
                                                        if b['closed'] is None)
            else:
                self.ziku_blocked_forms.pop(event.target, None)
        if self.game_edition >= 160:
            self.received.buff(event)
        self._parent(event)
        update_gu_huo_host(self.gu_huo_hosts, event)
        if self.game_edition >= 160 and full_id in CAP_EFFECTS:
            self.advance(event.time)
            cap, _ = self.health_at(event.target, event.time, self.source_order)
            enabled = not self.excluded and (self.combat_start is None or event.time >= self.combat_start)
            self.temporary.buff(event, cap, enabled)
            self.raid.ziku_pricing.observe_health(event.target, self.temporary.cap.get(event.target))
        elif id(event) in self.temporary.needle_stops:
            # A different, unrelated buff can reuse the same JCL instance slot.
            self.temporary.stop_needle(event)
        if event.id == '22691':
            # 莲的主人和覆盖可见，JCL 未提供莲逐笔代受的伤量及原击关联。
            self.audit['baiyeBuffUpdatesSeen'] += 1
            self._update(self.baiye, event, full_id, None)
        meihua = event.id == '9334' and event.level in (1, 2, 3, 4)
        if meihua or full_id in Name.ABSORB_DICT:
            self._update(self.shields, event, full_id, Name.RESTRICTED_SHIELD_SCHOOLS.get(full_id))
        if full_id in self.resist_profiles:
            self._update(self.resists, event, full_id, self.resist_profiles[full_id])
        if full_id in self.absorb_buffs:
            self.advance(event.time)
            self._update(self.debts, event, full_id, None)

    def _parent(self, event):
        key = event.full_id.strip('"')
        levels = Name.COMMON_MITIGATION_PARENTS.get(key, ())
        shield_levels = Name.COMMON_SHIELD_PARENTS.get(key, ())
        if shield_levels:
            levels += tuple(('shield', level) for level in shield_levels)
        if (levels and event.stack and event.delete not in (True, 'true', '1', 1)
                and getattr(event, 'isValid', True) and event.target in self.players):
            frame = getattr(event, 'frame', event.time)
            for level in levels:
                self.parents[frame, event.target, event.caster, level].add(key)
                slot = getattr(event, "instanceID", None)
                if slot is not None and str(slot).isdecimal():
                    self.parent_slots[frame,event.target,event.caster,level,int(slot)].add(key)

    def _parent_ids(self, key, slot):
        frame, target, caster, level = key
        if slot is not None and str(slot).isdecimal():
            # 子槽紧邻父槽，父子状态更新偶尔跨一帧。仍需来源、目标、子等级均吻合。
            previous_slot = int(slot) - 1
            candidates = set()
            for sampled in (frame - 1, frame, frame + 1):
                candidates.update(self.parent_slots.get((sampled,target,caster,level,previous_slot), ()))
            if candidates:
                return candidates
        return self.parents.get(key, ())

    def _open_absorb(self, event, full_id, cap, layers):
        # Without an absolute HP reference an enormous fixed NPC shield has no
        # safe one-life bound. Use only payments that can be traced to this grant.
        capacity = absorb_capacity(full_id, cap, layers, self.game_edition) if cap is not None else None
        opening = AbsorbOpening(full_id, capacity, cap)
        # 自苦 is a signed cost on the original grant, never a second wound.
        if event.id in ZIKU_IDS:
            return opening
        row = self.audit['absorbPressureByBuff'].setdefault(full_id, dict(grants=0, layers=0, estimatedAmount=0,
                                                                          unknownGrants=0))
        row['grants'] += 1
        row['layers'] += layers
        row['estimatedAmount'] += opening.amount
        row['unknownGrants'] += opening.capacity is None
        self.audit['absorbPressureGrants'] += 1
        self.audit['absorbPressureAmount'] += opening.amount
        self.audit['absorbPressureUnknown'] += opening.capacity is None
        self.audit['raidAbsorbPressureByBuff'][full_id] = row
        self.audit['raidAbsorbPressureGrants'] += 1
        self.audit['raidAbsorbPressureAmount'] += opening.amount
        self.audit['raidAbsorbPressureUnknown'] += opening.capacity is None
        if cap is not None:
            needles = self.temporary.active_needles(event.target, event.time, getattr(event, 'frame', None))
            self.raid.absorb(event.time, event.target, self.temporary.base_cap(event.target, cap), opening, needles)
            if self.scorer is not None:
                self.scorer.absorb(event.time, event.target, opening)
        return opening

    def _confirm_absorb(self, opening, amount):
        if opening is None or opening.capacity is not None:
            return
        before = opening.amount
        opening.confirmed_paid += amount
        if opening.skill not in self.audit['absorbPressureByBuff']:
            return
        increase = opening.amount - before
        self.audit['absorbPressureFromPayments'] += increase
        self.audit['absorbPressureAmount'] += increase
        self.audit['absorbPressureByBuff'][opening.skill]['estimatedAmount'] += increase
        if opening.skill in self.audit['raidAbsorbPressureByBuff']:
            self.audit['raidAbsorbPressureFromPayments'] += increase
            self.audit['raidAbsorbPressureAmount'] += increase

    def _debt_state(self, event, full_id, source, previous, in_fight):
        maximum, _ = self.health_at(event.target, event.time, self.source_order)
        maximum = self.temporary.cap.get(event.target, maximum)
        active = event.stack and event.delete not in (True, 'true', '1', 1) and getattr(event, 'isValid', True)
        added = max(0, event.stack - previous.get('stack', 0)) if active else 0
        state = {}
        grant = None
        observed_grant = None
        if event.id in ZIKU_IDS:
            ziku = previous.get('ziku') or ZikuInstance()
            state['ziku'] = ziku
            unit = absorb_capacity(full_id, maximum, 1, self.game_edition)
            # The first visible count is the *remaining* layers. A partially
            # paid leading layer does not regain its full capacity on observation.
            paid = self.prepaid_ziku.pop(id(event), 0) if active else 0
            observed_grant = self.early_ziku_credits.pop(id(event), None) if active else None
            remainder = paid % unit if active and unit else 0
            grant = ziku.update(event, source, unit, event.time if in_fight else None, active, remainder,
                                observed_grant)
            added = grant.layers if grant else 0
            if grant is not None:
                self.raid.ziku_pricing.slot_groups[grant] = self.raid.ziku_pricing.phase, ziku
            if grant is not None and previous:
                inferred = added - max(0, event.stack - previous.get('stack', 0))
                if inferred > 0:
                    self.raid.ziku_pricing.inferred_layers[grant] = inferred
                    if getattr(event, 'end', 0) == previous.get('end'):
                        self.raid.ziku_pricing.previous_reports[grant] = previous['frame']
        state['pressureActive'] = previous.get('pressureActive', bool(added and in_fight))
        # Once two grants coexist an undifferentiated [8] cannot establish either
        # grant's size. Ziku's FIFO ledger retains any individually evidenced parts.
        same_expiry = getattr(event, 'end', 0) == previous.get('end')
        state['pressureOpening'] = previous.get('pressureOpening') if not added and same_expiry else None
        if added and in_fight:
            opening = self._open_absorb(event, full_id, maximum, added)
            if not previous:
                state['pressureOpening'] = opening
            if grant is not None:
                if opening.capacity is not None:
                    opening.capacity -= remainder
                    self.audit['earlyZikuPartialLayer'] += remainder
                    if source in self.players:
                        self.audit['raidZikuNominal'] += opening.capacity
                    if observed_grant is not None:
                        opening.capacity += observed_grant.paid
                grant.pressure = opening
                if source in self.players and observed_grant is None:
                    self.audit['raidZikuGrants'] += 1
                    if self.scorer is not None:
                        self.scorer.ziku(event.time, event.target, grant)
                    self._raid_ziku(event, grant, unit, previous=previous)
        return state

    def _raid_ziku(self, event, grant, unit, frame=None, previous=None):
        talents = self.longkui_talents.get(grant.owner)
        transfer = ('28704' in talents) if talents and event.id == '20399' else None
        report = getattr(event, 'frame', event.time)
        latest = report if frame is None else frame
        evidence_frame = latest
        if not event.stack or event.delete in (True, 'true', '1', 1):
            self.raid.ziku_pricing.deletion_evidence[grant] = report
        earliest = latest - 160
        if previous:
            earliest = max(earliest, previous['frame'])
        elif 0 < getattr(event, 'end', 0) - report <= 160:
            # A new slot lasts 8 or 10 seconds on PC, always 10 on 悟.
            # Refreshed stacks may retain the old expiry; only use it for
            # the first report. A preceding [8] is a further upper bound.
            shortest = 128 if event.id == '20399' else 160
            earliest = max(earliest, event.end - 160)
            latest = min(latest, event.end - shortest + 1)
        self.raid.ziku(grant.time, event.target, grant, absorb_active=True,
                       frame=latest, unit=unit, transfer=transfer, earliest=earliest, evidence_frame=evidence_frame)

    def _update(self, table, event, full_id, profile):
        instances = table.setdefault(event.target, {})
        slot = getattr(event, 'instanceID', None)
        key = slot if slot not in (None, '0', 0) else (full_id, event.caster)
        previous = instances.get(key)
        source = event.target if table is self.resists and event.id == '8424' else self.summon_owners.get(event.caster, event.caster)
        same = previous and previous['id'] == full_id and previous['source'] == source
        frame = getattr(event, 'frame', event.time)
        live = same and previous['closed'] is None
        in_fight = not getattr(event, 'isInitial', False)
        debt_state = {}
        if table is self.debts:
            if event.id in ZIKU_IDS:
                unresolved = (getattr(event, 'isInitial', False) or
                              not event.stack and not live and id(event) not in self.early_ziku_credits)
                self.raid.ziku_pricing.reports[self.raid.ziku_pricing.phase, source, event.target, event.id].append((frame, unresolved, event.stack, getattr(event, 'end', frame), key))
            live = live and (not previous['end'] or frame <= previous['end'])
            in_fight = in_fight and not self.excluded and (self.combat_start is None or event.time >= self.combat_start)
            if (same and previous['closed'] is None and 'ziku' in previous and in_fight and
                    previous['end'] and frame >= previous['end'] and
                    (not event.stack or event.delete in (True, 'true', '1', 1))):
                for grant, amount in previous['ziku'].expired(frame):
                    if grant.owner in self.players:
                        self.raid.adjustment(event.time, event.target, grant.owner, 'zikuExpiry', grant.skill, amount, grant)
                        if self.scorer is not None:
                            self.scorer.adjustment(event.time, event.target, grant.owner, 'zikuExpiry', grant.skill, amount)
                        self.audit['raidZikuExpiry'] += amount
            debt_state = self._debt_state(event, full_id, source, previous if live else {}, in_fight)
        if not event.stack or event.delete in (True, 'true', '1', 1):
            if same:
                # 盾破/清债会先写同帧的 BUFF 删除，再写结算；只宽限这一帧。
                previous['closed'] = getattr(event, 'frame', None)
                if table is self.shields and full_id.startswith(('2,20398,', '2,70173,')):
                    order = previous['raidShield'].order
                    self.raid.ziku_pricing.shield_ends[order] = frame
                    if not self.excluded and getattr(event, 'isValid', True):
                        self.raid.ziku_pricing.closed.add(order)
                if previous['closed'] is None:
                    instances.pop(key)
            return
        if not getattr(event, 'isValid', True):
            if same:
                instances.pop(key)
            return
        opened = event.time if in_fight else None
        end = getattr(event, 'end', 0)
        if live:
            opened = previous['opened']
            if table is self.debts and (event.stack > previous['stack']
                    or event.stack == previous['stack'] and end != previous['end']):
                # 刷新后的新旧欠量共存，JCL 没给它们各自的剩余额度。
                opened = None
        parent_key = (frame, event.target, event.caster, str(event.level))
        if (full_id.startswith('2,33086,') and same and previous['closed'] is None
                and not self._parent_ids(parent_key, slot)):
            parent_key = previous['parent']
        instances[key] = dict(id=full_id, source=source, profile=profile, stack=event.stack, parent=parent_key, slot=slot,
                              opened=opened, end=end, closed=None, frame=frame, **debt_state)
        if table is self.shields or table is self.resists:
            state = instances[key]
            continuous = live and (not previous['end'] or frame <= previous['end'])
            self.protection_sequence += 1
            if table is self.resists:
                reactivated = (not continuous or event.stack > previous['stack'] or end > previous['end'])
                state['raidOrder'] = self.protection_sequence if reactivated else previous['raidOrder']
            else:
                self._update_raid_shield(state, previous if continuous else None, event)
                if full_id.startswith(('2,20398,', '2,70173,')):
                    order = state['raidShield'].order
                    family = '20399' if event.id == '20398' else '71160'
                    self.raid.ziku_pricing.cycles[source, family].setdefault(order, (event.target, frame))
                    cast_frame = self.raid.ziku_pricing.cast_frames.get((event.target, source, slot, end))
                    if cast_frame is not None:
                        self.raid.ziku_pricing.cast_starts[order] = cast_frame
                    self.raid.ziku_pricing.shield_ends[order] = end or frame
                    self.raid.ziku_pricing.nominal_ends[order] = end or frame
                    if end:
                        # 7 s, extended to 9 s in the PC script. Include a
                        # clock frame on either side of the nominal application.
                        self.raid.ziku_pricing.shield_starts.setdefault(order, min(frame, end - 144) - 1)
                    if not end:
                        self.raid.ziku_pricing.unknown_expiry.add(order)
                    if (not in_fight or self.excluded or self.ziku_blocked_forms.get(event.target, -1) >= frame
                            or self.combat_start is not None and event.time < self.combat_start):
                        self.raid.ziku_pricing.uncertain.add(order)

    def _update_raid_shield(self, state, previous, event):
        full_id, source = state['id'], state['source']
        if full_id.startswith('2,70173,'):
            frame, target, caster, level = state['parent']
            shield_parent = (frame, target, caster, ('shield', level))
            if previous and not self._parent_ids(shield_parent, state['slot']):
                shield_parent = previous['shieldParent']
            state['shieldParent'] = shield_parent
        if previous and previous['stack'] == state['stack']:
            state['raidShield'] = previous['raidShield']
            return
        meihua = event.id == '9334'
        capacity = None
        if self.game_edition >= 160:
            if meihua:
                frame = getattr(event, 'frame', event.time)
                # The JCL can deliver the buff shortly after the cast or in reverse order.
                casts = [self.meihua_casts[key] for offset in (0, -1, 1, -2, 2)
                         if (key := (event.caster, event.target, frame + offset)) in self.meihua_casts]
                cast = casts[0] if len(casts) == 1 else None
                capacity = meihua_capacity(self.shield_panels.get(source), cast)
            else:
                snapshot, _ = self.health_at(event.target, event.time, self.source_order)
                maximum = self.temporary.cap.get(event.target, snapshot)
                capacity = shield_capacity(full_id, maximum, self.shield_panels.get(event.target),
                                           self.shield_panels.get(source))
                if full_id == '2,20398,1' and maximum:
                    # 龙葵子技能添加一管盾后按奇穴实际扣除70%（同梦）或25%（零尘）。
                    talents = self.longkui_talents.get(source, ())
                    fraction = self.longkui_fractions.get((event.target, source, state['slot'], state['end']))
                    if fraction is not None:
                        capacity -= int(maximum * (1 - fraction))
                    elif '28700' in talents or source in self.tongmeng_sources:
                        capacity -= int(maximum * .7)
                    elif '34943' in talents:
                        capacity -= int(maximum * .25)
        if previous:
            # A layer change updates the grant by its delta, retaining prior depletion.
            shield = previous['raidShield']
            if capacity is not None and shield.remaining is not None:
                shield.capacity = capacity * state['stack']
                shield.remaining = max(0, min(shield.capacity, shield.remaining + capacity * (state['stack'] - previous['stack'])))
            state['raidShield'] = shield
            return
        self.audit['raidShieldCapacityUnknown' if capacity is None else 'raidShieldCapacityEstimated'] += 1
        state['raidShield'] = RaidShield(self.protection_sequence, None if capacity is None else capacity * state['stack'],
                                        meihua, bool(getattr(event, 'isInitial', False)))
        if full_id == '2,20398,1' and self.game_edition >= 160:
            state['raidShield'].max_health = min(snapshot, maximum) if snapshot and maximum else maximum

    def _raid_shield(self, event, absorb, schools, record=True, longkui_spends=None):
        """Allocate observed damage absorption in activation order, spending each shield once."""
        credited = {}
        observed = [b for _, b in self._active(self.shields, event)
                    if not b['profile'] or not schools or any(s in b['profile'] for s in schools)]
        if record and observed and all(not b['id'].startswith(('2,20398,', '2,70173,')) for b in observed):
            # These actual [9]s occurred with only other shield types visible.
            # They cannot enlarge a later shield whose cast and slot are paired.
            pricing = self.raid.ziku_pricing
            key = pricing.phase, event.target, pricing.death_lives[event.target]
            pricing.other_shield_hits[key].add(len(pricing.observed_hits[key]))
        buffs = [b for b in observed if b['raidShield'].remaining != 0]
        if len(observed) > 1:
            self.raid.ziku_pricing.estimated.update(b['raidShield'].order for b in observed)
        if not record:
            self.raid.ziku_pricing.uncertain.update(b['raidShield'].order for b in observed)
        constrained = [(b, self.longkui_hits[id(event), b['slot'], b['source']]) for b in observed
                       if b['id'] == '2,20398,1' and (id(event), b['slot'], b['source']) in self.longkui_hits]
        fixed = set()
        reserved = 0
        if len(constrained) == 1:
            b, evidence = constrained[0]
            shield = b['raidShield']
            if len(observed) == 1 and evidence.breaks:
                # The parser estimates HP between snapshots. A sole witnessed
                # shield that actually breaks on a hit to HP supplies its [9].
                reserved = absorb
            elif shield.max_health and shield.remaining is not None:
                lower = (evidence.layers * shield.max_health + 99) // 100
                # If the HP estimate contradicts the entire [9] budget, the
                # layer estimate cannot uniquely locate it on this hit.
                if lower <= min(evidence.total_absorb, shield.capacity):
                    reserved = min(shield.remaining, max(0, lower - shield.spent - evidence.later_absorb))
                elif record:
                    self.audit['longkuiInconsistentHits'] += 1
                if evidence.breaks:
                    reserved = max(reserved, min(shield.remaining, absorb))
                # A flat, fixed-capacity competitor that also broke through to HP
                # must retain its remaining balance. Panel- and HP-based shields
                # only have estimated capacities and do not give this guarantee.
                closures = self.shield_closures.get(id(event), ())
                for other in buffs:
                    other_shield = other['raidShield']
                    terms = Name.DAMAGE_SHIELD_CAPACITY.get(other['id'], ())
                    if ((other['slot'], other['source']) in closures and terms and all(not t[2] for t in terms)
                            and not other_shield.initial_snapshot and other_shield.remaining is not None):
                        fixed.add(other_shield.order)
                if fixed:
                    other_amount = sum(o['raidShield'].remaining for o in buffs if o['raidShield'].order in fixed)
                    reserved = min(reserved, max(0, absorb - other_amount))
            reserved = min(reserved, absorb)
            if reserved:
                shield.observe(reserved)
                if b['source'] in self.players:
                    credited[b['source'], b['id']] = reserved
                    if longkui_spends is not None:
                        longkui_spends.append((b, reserved))
                    if record and len(observed) > 1:
                        self.raid_shield_estimates.add((b['source'], b['id']))
        if record:
            self.audit['raidShieldObserved'] += absorb
            self.audit['raidShieldOverlappingHits'] += int(len(buffs) > 1)
        remaining = absorb - reserved
        fixed_used = 0
        if reserved:
            buffs = [b for b in buffs if b['raidShield'].remaining != 0]
        for index, buff in enumerate(sorted(buffs, key=lambda b: (b['raidShield'].order not in fixed, b['raidShield'].order))):
            if remaining <= 0:
                break
            shield = buff['raidShield']
            if shield.remaining is None and index + 1 < len(buffs):
                # Unknown preceding capacity makes this and later pieces indistinguishable.
                if record:
                    self.audit['shieldAmbiguous'] += remaining
                break
            used, amount = shield.consume(remaining)
            if shield.order in fixed:
                fixed_used += used
            if shield.meihua and record:
                field = 'raidShieldPreexistingMeihua' if shield.initial_snapshot else 'raidShieldMeihuaFillExcluded'
                self.audit[field] += used - amount
            owner, skill = buff['source'], buff['id']
            if 'shieldParent' in buff:
                parents = self._parent_ids(buff['shieldParent'], buff['slot'])
                if len(parents) == 1:
                    skill = next(iter(parents))
            if owner in self.players and amount > 0:
                credited[owner, skill] = credited.get((owner, skill), 0) + amount
                if longkui_spends is not None and skill.startswith(('2,20398,', '2,70546,')):
                    longkui_spends.append((buff, amount))
                if record and (shield.meihua or len(buffs) > 1):
                    self.raid_shield_estimates.add((owner, skill))
            elif record and amount:
                self.audit['raidShieldNonplayer'] += amount
            remaining -= used
            if remaining <= 0:
                break
        else:
            if record:
                self.audit['shieldUnknown'] += remaining
        if record:
            attributed = sum(credited.values())
            self.audit['raidShieldAttributed'] += attributed
            self.audit['raidShieldUnresolved'] += remaining
            self.audit['shieldObserved'] += absorb
            self.audit['shieldAttributed'] += attributed
            self.audit['shieldExcluded'] += absorb - remaining - attributed
        if longkui_spends is not None and len(observed) > 1 and fixed_used < absorb:
            positive = {b['raidShield'].order for b, _ in longkui_spends}
            for b in observed:
                if b['id'].startswith(('2,20398,', '2,70173,')) and b['raidShield'].order not in positive:
                    longkui_spends.append((b, 0))
        return credited

    def _fill_meihua(self, event, effective):
        # [6] 已扣治疗吸收；[14] 是实际回到气血的部分。剩余治疗可回填梅花盾，
        # 这只补充实际可消耗的盾量，不会增加授盾者的初盾预算。
        if event.heal > effective and event.target in self.shields:
            for _, buff in self._active(self.shields, event):
                if buff['raidShield'].meihua and buff['closed'] is None:
                    buff['raidShield'].fill(event.heal - effective)

    @staticmethod
    def _active(table, event):
        instances = table.get(event.target)
        if not instances:
            return ()
        frame = getattr(event, 'frame', None)
        if frame is not None:
            expired = [key for key, b in instances.items() if
                       (b['closed'] is not None and b['closed'] != frame)
                       or b['end'] > 0 and (frame > b['end'] or frame == b['end'] and 'pressureActive' in b)]
            retained = set()
            for key in expired:
                # A naturally expired 自苦 may get a delayed explicit removal after
                # a Skill [8]. Keep its balance until that removal confirms a refund.
                entry = instances[key]
                if 'ziku' not in entry or entry['closed'] is not None:
                    del instances[key]
                else:
                    retained.add(key)
            if retained:
                return tuple((key, value) for key, value in instances.items() if key not in retained)
        return instances.items()

    def _raid_mitigation(self, event, portions, absorb, unidentified_damage=0):
        buffs = self._active(self.resists, event)
        if not buffs:
            return 0., {}
        missing = False
        if unidentified_damage or absorb and len(portions) != 1:
            # 混合伤害或整击被挡时 [9] 没有分系，只能反推与系别无关的减伤。
            if any(len({b['profile'].get(s, 0) for s in SCHOOLS}) > 1 for _, b in buffs):
                missing = True
            else:
                portions = portions + [(SCHOOLS[0], absorb+unidentified_damage)]
        elif absorb:
            school, damage = portions[0]
            portions = [(school, damage + absorb)]
        total_saved = 0.
        credited = {}
        for school, damage in portions:
            rates = {}
            winner = None
            vulnerability = 0
            for _, b in buffs:
                value = b['profile'].get(school, 0)
                if not value:
                    continue
                owner = b['source'] if b['id'] != '2,2573,1' else None
                if value < 0:
                    vulnerability -= value * b['stack']
                elif b['id'].startswith('2,33086,'):
                    # 通用子减伤取强。重复槽、层数及同人的并列效果只算一次。
                    parents = self._parent_ids(b['parent'], b['slot'])
                    skill = next(iter(parents)) if len(parents) == 1 else b['id']
                    if skill.startswith('2,8424,'):
                        owner = event.target  # 坚定由被保护者自身提供。
                    if winner is None or (value, b['raidOrder']) > winner[:2]:
                        winner = value, b['raidOrder'], (owner, skill)
                else:
                    key = owner, b['id']
                    rates[key] = rates.get(key, 0) + value * b['stack']
            if winner:
                best, _, key = winner
                rates[key] = rates.get(key, 0) + best
            denominator = 1024 + vulnerability - sum(rates.values())
            if denominator <= 0:
                missing = True
                continue
            for key, value in rates.items():
                if value > 0:
                    amount = damage * value / denominator
                    total_saved += amount
                    if key[0] in self.players:
                        credited[key] = credited.get(key, 0.) + amount
                    elif key[1] == '2,2573,1':
                        self.audit['raidMitigationTeam'] += amount
        personal = sum(credited.values())
        for prefix in ('mitigation', 'raidMitigation'):
            self.audit[prefix + 'UnresolvedHits'] += int(missing)
            self.audit[prefix + 'Estimated'] += total_saved
            self.audit[prefix + 'Attributed'] += personal
            self.audit[prefix + 'Unattributed'] += total_saved - personal
        return total_saved, credited

    def _hit(self, event, penetration):
        result = event.fullResult
        absorb = max(0, int(result.get('9', 0)))
        actual = max(0, int(result.get('13', 0)))
        nominal = max(event.damage, 0)
        cap, quality = self.health_at(event.target, event.time, self.source_order)
        self.audit[quality] += 1
        self.audit['nominalDamage'] += nominal
        self.audit['actualDamage'] += actual
        self.audit['missingEffectiveDamageHits'] += int(nominal > 0 and '13' not in result)
        self.audit['effectiveOnlyHits'] += int(nominal == 0 and actual > 0)
        self.audit['effectiveAbovePositiveNominalHits'] += int(0 < nominal < actual)
        # 有真实气血上限时建模原始治疗需求。[13] 依赖该击前队友回了多少血。
        # 从未看到真实上限时回退到实际掉血，避免把无界的剧情伤害写进轴。
        if cap is None:
            baseline = actual
            self.audit['healthMissingNominal'] += nominal
            self.audit['healthMissingActual'] += actual
        else:
            baseline = nominal or actual
            if not nominal:
                self.audit['effectiveOnlyAmount'] += actual
        if not baseline and not absorb:
            return
        portions = [(school, amount) for i, school in enumerate(SCHOOLS)
                    if (amount := int(result.get(str(i), 0))) > 0]
        longkui_spends = []
        shields = self._raid_shield(event, absorb, [s for s, _ in portions], longkui_spends=longkui_spends) if absorb else {}
        if nominal and nominal != baseline:
            portions = [(s, amount*baseline/nominal) for s, amount in portions]
        unknown_school = baseline if not portions else 0
        if raid_penetration(event, self.game_edition, penetration):
            saved, mitigations = 0., {}
            self.audit['raidPenetratingHits'] = self.audit.get('raidPenetratingHits', 0) + 1
        else:
            saved, mitigations = self._raid_mitigation(event, portions, absorb, unknown_school)
        after_shield = baseline + absorb
        total = after_shield + saved
        full_cap = self.temporary.cap.get(event.target, cap)
        if absorb:
            pricing = self.raid.ziku_pricing
            reliable_hp = None
            if quality == 'healthKnownHits':
                if cap == full_cap:
                    reliable_hp = full_cap
                elif cap is not None and full_cap is not None:
                    # The last absolute HP snapshot may precede an observed
                    # flat HP buff. Its table delta is exact per stack. Reject
                    # estimates from percentages and unexplained differences.
                    bars = [w for group in self.temporary.live.get(event.target, {}).values() for w in group]
                    if (bars and all(CAP_EFFECTS[w.skill] == ('flat', w.size // w.stacks)
                                     and w.size % w.stacks == 0 and w.eligible for w in bars)
                            and cap + sum(w.size for w in bars) == full_cap):
                        reliable_hp = full_cap
            pricing.observed_hits[pricing.phase, event.target, pricing.death_lives[event.target]].append(
                (getattr(event, 'frame', event.time), absorb, reliable_hp))
        # A fully absorbed hit or matching nominal and effective HP loss supports
        # an over-cap reconstruction. A truncated hit may actually have killed
        # its target; do not present its overkill as a rescue.
        saved_over_cap = (full_cap is not None and baseline < full_cap < total and
                          ((not nominal and not actual and absorb > 0) or
                           (nominal > 0 and '13' in result and nominal == actual)))
        original_protection = shields, mitigations
        if full_cap is None or total <= full_cap:
            net, shield_eligible, mitigation_eligible, gross = baseline, absorb, saved, total
        else:
            # 先还原盾，再还原更早结算的减伤；已足以满血致死的伤害不因封顶给保护者加分。
            net = min(baseline, full_cap)
            shield_eligible = min(after_shield, full_cap) - net
            mitigation_eligible = full_cap - min(after_shield, full_cap)
            gross = full_cap
            self.audit['cappedHits'] += 1
            self.audit['nominalOverCap'] += baseline - net
            self.audit['shieldOverCap'] += absorb - shield_eligible
            self.audit['mitigationOverCap'] += saved - mitigation_eligible
            if absorb > shield_eligible:
                shares = shield_eligible / absorb
                shields = {k: v*shares for k, v in shields.items()} if shares else {}
            if saved > mitigation_eligible:
                shares = mitigation_eligible / saved
                mitigations = {k: v*shares for k, v in mitigations.items()} if shares else {}
        self.audit['shieldEligible'] += shield_eligible
        self.audit['shieldAttributedEligible'] += sum(shields.values())
        self.audit['mitigationEligible'] += mitigation_eligible
        self.audit['mitigationAttributedEligible'] += sum(mitigations.values())
        base_cap = self.temporary.base_cap(event.target, cap)
        needles = self.temporary.active_needles(event.target, event.time, getattr(event, 'frame', None))
        raid_shields, raid_mitigations = original_protection if saved_over_cap else (shields, mitigations)
        hit = self.raid.hit(event.time, event.target, base_cap, net, total if saved_over_cap else gross,
                            raid_shields, raid_mitigations,
                            full_cap=full_cap, needles=needles)
        for buff, raw in longkui_spends:
            fraction = 1 if saved_over_cap else shield_eligible / absorb
            family = '20399' if buff['id'].startswith('2,20398,') else '71160'
            talents = self.longkui_talents.get(buff['source'])
            if family == '20399' and (not talents or '34943' in talents):
                self.raid.ziku_pricing.nonphysical_start.add(buff['raidShield'].order)
            if family == '20399' and event.target != buff['source'] and (not talents or '28704' in talents):
                self.raid.ziku_pricing.possible_transfer.add(buff['raidShield'].order)
            if buff['raidShield'].initial_snapshot or hit is None or hit.lethal:
                self.raid.ziku_pricing.uncertain.add(buff['raidShield'].order)
            self.raid.ziku_pricing.spend(getattr(event, 'frame', event.time), event.target, buff['source'],
                                         family, buff['raidShield'].order, buff['end'], hit, raw, fraction, full_cap, absorb)
        if self.scorer is not None:
            if hit is not None and self.temporary.live.get(event.target):
                self.scorer.hit(event.time, event.target, gross, shields, mitigations, life_hit=hit)
            else:
                self.scorer.hit(event.time, event.target, gross, shields, mitigations)
        self.audit['hits'] += 1
        if event.target in self.baiye and self._active(self.baiye, event):
            self.audit['baiyeCoveredHits'] += 1
        self.audit['netDamage'] += net
        self.audit['grossDamage'] += gross
        return hit

    def _settle_absorbed_healing(self, event, amount):
        """Split [8] into confirmed settlement and ordinary wound supply, without losing either."""
        states = [state for _, state in self._active(self.debts, event)]
        witness = self.early_ziku.get(id(event))
        if (witness is not None and not states and witness.caster in self.players
                and (self.combat_start is None or event.time >= self.combat_start)):
            # Record only the actual intercepted amount. The first payment is
            # the earliest observed instant for this otherwise unseen grant.
            key = id(witness)
            grant = self.early_ziku_credits.get(key)
            if grant is None:
                grant = ZikuGrant(event.time, witness.caster, witness.full_id.strip('"'), 0)
                self.early_ziku_credits[key] = grant
                self.audit['raidZikuGrants'] += 1
                maximum, _ = self.health_at(event.target, event.time, self.source_order)
                maximum = self.temporary.cap.get(event.target, maximum)
                unit = absorb_capacity(grant.skill, maximum, 1, self.game_edition)
                self._raid_ziku(witness, grant, unit, getattr(event, 'frame', event.time))
                if self.scorer is not None:
                    self.scorer.ziku(event.time, event.target, grant)
            grant.paid += amount
            self.prepaid_ziku[key] += amount
            self.audit['earlyZikuPaid'] += amount
            self.audit['raidZikuNominal'] += amount
            self.audit['zikuCharged'] += amount
            if event.caster in self.players:
                self.audit['debtAttributed'] += amount
                self.audit['debtTimed'] += amount
                if witness.id == '20399':
                    self.audit['debt20399Identified'] += amount
                    who = 'debt20399PaidByCreator' if event.caster == grant.owner else 'debt20399PaidByOther'
                    self.audit[who] += amount
            return amount, 'playerApplied', 'unknown', [(grant, amount)]
        ziku = [state['ziku'] for state in states if 'ziku' in state]
        frame = getattr(event, 'frame', event.time)
        all_ziku = bool(ziku) and len(ziku) == len(states)
        available = sum(instance.confirmed_available(frame) for instance in ziku) if all_ziku else 0
        parts = []
        if len(states) == 1 and ziku:
            parts = ziku[0].consume(frame, amount)
        else:
            for instance in ziku:
                instance.uncertain_payment(frame, amount)
        located = sum(value for _, value in parts)
        # Several possible layer/slot owners can still prove the debt *type*.
        # Only the lower bound actually left under all possible allocations qualifies.
        direct = max(located, min(amount, available))
        timed = sum(value for grant, value in parts if grant.time is not None)
        if ziku:
            charged = sum(value for grant, value in parts if grant.time is not None and grant.owner in self.players)
            self.audit['zikuCharged'] += charged
            self.audit['zikuUnknownGrant'] += amount - charged
            if len(states) > 1:
                self.audit['zikuConcurrentAbsorbs'] += amount
            else:
                self.audit['zikuUnlocatedAmount'] += amount - located
                self.audit['zikuUnobservedGrant'] += located - charged
            for grant, value in parts:
                self._confirm_absorb(grant.pressure, value)
                if event.caster in self.players and grant.skill.startswith('2,20399,'):
                    self.audit['debt20399Identified'] += value
                    if grant.owner not in self.players:
                        self.audit['debt20399SourceUnknown'] += value
                    elif grant.owner == event.caster:
                        self.audit['debt20399PaidByCreator'] += value
                    else:
                        self.audit['debt20399PaidByOther'] += value
            if (event.caster in self.players and direct > located and
                    all(state['id'].startswith('2,20399,') for state in states)):
                self.audit['debt20399Identified'] += direct - located
                owners = {state['source'] for state in states}
                if owners == {event.caster}:
                    self.audit['debt20399PaidByCreator'] += direct - located
                elif event.caster not in owners and all(owner in self.players for owner in owners):
                    self.audit['debt20399PaidByOther'] += direct - located
                else:
                    self.audit['debt20399SourceUnknown'] += direct - located
        elif len(states) == 1:
            state = states[0]
            opening = state['pressureOpening']
            self._confirm_absorb(opening, amount)
            if state['opened'] is not None:
                timed = amount
            # No absolute HP: no wound was opened. Only the unique witnessed
            # [8] can count positively, once, with no opportunity for other heals.
            if state['pressureActive'] and opening is not None and opening.max_health is None:
                direct = amount
        sources = {state["source"] for state in states}
        origin = "unknown"
        if sources and all(s in self.players for s in sources):
            origin = "playerApplied"
        elif sources and all(s not in self.players and s not in (None, 0, "0") for s in sources):
            origin = "nonPlayerApplied"
        if event.caster in self.players:
            self.audit['debtAttributed'] += amount
            self.audit['debtTimed'] += timed
            self.audit['debtUnknownOpening'] += amount - timed
        # A live 自苦 icon cannot identify the excess over its balance or decide
        # which simultaneous debuff intercepted a heal. [8] is still real supply.
        return direct, origin, "unknown" if ziku else origin, parts if ziku else None

    def skill(self, event, penetration):
        self.advance(event.time)
        target, caster = event.target, event.caster
        if not self.excluded:
            pricing = self.raid.ziku_pricing
            pricing.latest_frame[pricing.phase] = getattr(event, 'frame', event.time)
        result = event.fullResult
        if id(event) in self.longkui_starts:
            self.buff(self.longkui_starts[id(event)])
            if not self.excluded:
                self.audit['longkuiObservedGrants'] += 1
        if event.id == '3579' and target in self.players and caster in self.players:
            update_gu_huo_host(self.gu_huo_hosts, event)
        # 游戏实际扣血 [13] 和实际回血 [14] 更新宿主缺口，只用于个人蛊惑有效量估计。
        effective = max(0, int(result.get("14", 0)))
        damage = int(result.get("13", 0))
        # Current formal-client 天策·灭 explicitly calls CustomDamage on its caster.
        # Boss mechanics can also show the player hitting themself, including on healers.
        direct_cost = (damage > 0 and self.game_edition >= 161 and caster == target and caster in self.players
                       and event.full_id.strip('"') == '1,423,1' and getattr(event, 'resultType', None) == 0)
        if (damage or effective) and target in self.players:
            deficit = max(0, self.deficits.get(target, 0) + damage - effective)
            self.deficits[target] = min(deficit, self.deficit_caps.get(target, deficit))
        stolen = int(result.get('7', 0))
        if stolen and caster in self.deficits:
            self.deficits[caster] = max(0, self.deficits[caster] - stolen)
        if self.excluded:
            absorb = int(result.get('9', 0))
            if absorb and target in self.shields:
                schools = [school for i, school in enumerate(SCHOOLS) if int(result.get(str(i), 0)) > 0]
                self._raid_shield(event, absorb, schools, record=False)
            self._fill_meihua(event, effective)
            if damage or effective:
                self.temporary.change(target, effective-damage, event.time, direct_cost=direct_cost)
            if stolen:
                self.temporary.change(caster, stolen, event.time)
            return
        transfer = None
        if target in self.players:
            needle = None
            if event.full_id.strip('"') in ('1,23951,70', '1,23951,115'):
                cap, _ = self.health_at(target, event.time, self.source_order)
                needle = self.temporary.needle(event, cap, self.combat_start is None or event.time >= self.combat_start)
            raid_skill = debt_skill = needle or event.full_id
            debt = int(result.get('8', 0))
            if self.game_edition >= 160 and (event.heal or debt):
                heal_shares, debt_shares = self.received.packet_fractions(
                    target, getattr(event, 'frame', None), caster, raid_skill, event.heal, debt)
                debt_skill = self._raid_heal_skill(debt_skill, debt_shares)
                raid_skill = self._raid_heal_skill(raid_skill, heal_shares)
            hit = None
            if direct_cost:
                loss = HpLossEvent(event.full_id, damage)
                self.raid.window_debit(event.time, target, caster, "directHpLoss", loss, damage)
                for group in self.temporary.live.get(target, {}).values():
                    for window in group:
                        if window.eligible:
                            window.payments.append((event.time, caster, "directHpLoss", loss, -damage))
                if self.scorer is not None:
                    self.scorer.adjustment(event.time, target, caster, "directHpLoss", event.full_id, -damage)
            elif event.damage > 0 or int(result.get('13', 0)) > 0 or int(result.get('9', 0)) > 0:
                hit = self._hit(event, penetration)
            if damage:
                self.temporary.change(target, -damage, event.time, hit=hit, direct_cost=direct_cost)
            ordinary_packet = event.effect != 7 and event.full_id.strip('"') != '1,23951,70'
            booked_needle = id(event) in self.temporary.booked_pulses
            if booked_needle and not (ordinary_packet or needle):
                # An ordered parent/child match can identify a raid first heal
                # even where the personal axis keeps its previous packet rules.
                self.audit['ordinaryRaw'] += event.heal
            reserved = 0
            if effective or event.heal:
                reserved = self.temporary.change(target, effective, event.time, caster if ordinary_packet or needle else None,
                                                 raid_skill, event.heal, booked_needle=booked_needle)
            self._fill_meihua(event, effective)
            if ordinary_packet or needle:
                self.audit['debtObserved'] += debt
                direct = 0
                if debt:
                    direct, direct_origin, wound_origin, parts = self._settle_absorbed_healing(event, debt)
                remaining_debt = debt - direct
                active_debts = ()
                recoverable = remaining_debt > 0 and target in self.raid.ziku_pricing.shield_targets
                if recoverable:
                    active_debts = [s for _, s in self._active(self.debts, event)]
                    recoverable = not active_debts or (len(active_debts) == 1 and 'ziku' in active_debts[0])
                raid_debt = DebtPacket(debt_skill, debt) if direct or recoverable else debt_skill
                if recoverable:
                    pricing = self.raid.ziku_pricing
                    key = pricing.phase, target, pricing.death_lives[target]
                    identity = (active_debts[0]['source'], active_debts[0]['id']) if active_debts else None
                    payment = (event.time, target, caster if caster in self.players else None, raid_debt, remaining_debt)
                    pricing.receipts[key].append((getattr(event, 'frame', event.time), payment, identity))
                if direct and parts and caster not in self.players:
                    self.raid.ziku_clearances.append((None, parts))
                if caster in self.players:
                    axis_heal = event.heal - reserved
                    wound_debt = debt - direct
                    if event.heal > 0:
                        # JCL [6] 已经扣除了 [8]；[14] 仅为真正回到 HP 的部分。
                        if self.scorer is not None and axis_heal > 0 and not wound_debt:
                            self.scorer.heal(event.time, target, caster, axis_heal, raid_skill)
                        if not booked_needle:
                            self.raid.pay(event.time, target, caster, "ordinary", raid_skill, event.heal)
                        self.audit['ordinaryRaw'] += event.heal
                        if self._is_gu_huo(event):
                            self.gu_huo_effective[caster] += effective
                        elif effective and caster in self.gu_huo_hosts:
                            transfer = self._transfer(event)
                    if direct:
                        if parts is None:
                            self.raid.pay(event.time, target, caster, "debt", raid_debt, direct, direct_origin,
                                          absorb_active=direct)
                        else:
                            matched = [(g, value) for g, value in parts if self.raid.ziku_pricing.knows(g)]
                            self.raid.clear_ziku(event.time, target, caster, raid_debt, direct_origin, matched)
                            unresolved = direct - sum(value for _, value in matched)
                            self.audit['raidZikuUnmatchedPaymentRaw'] += unresolved
                            self.raid.unlocated_ziku(event.time, target, caster, raid_debt, direct_origin, unresolved)
                        if self.scorer is not None:
                            self.scorer.settle_debt(event.time, target, caster, direct, debt_skill)
                    if wound_debt:
                        self.raid.pay(event.time, target, caster, "debt", raid_debt, wound_debt, wound_origin)
                        if self.scorer is not None:
                            if axis_heal > 0:
                                # Both parts of one hit share a single axis allocation.
                                self.scorer.heal_packet(event.time, target, caster, ((axis_heal, raid_skill, "ordinary"),
                                                                                   (wound_debt, debt_skill, "debt")))
                            else:
                                self.scorer.heal(event.time, target, caster, wound_debt, debt_skill, channel="debt")
        if caster in self.players:
            if stolen > 0:
                skill = "3," + event.full_id
                reserved = self.temporary.change(caster, stolen, event.time, caster, skill, stolen)
                if self.scorer is not None:
                    self.scorer.heal(event.time, caster, caster, stolen-reserved, skill)
                self.raid.pay(event.time, caster, caster, "ordinary", skill, stolen)
                self.audit['lifeStealRaw'] += stolen
                self.audit['ordinaryRaw'] += stolen
        return transfer
