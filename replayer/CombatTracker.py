# Created by moeheart at 07/10/2022
# 战斗数据统计，维护伤害、治疗的统计及展示。

from tools.Functions import *
from replayer import Name
from tools.Names import EQUIPMENT_10090, GAMEEDITION_RAW, LUOYANG_FIRST_NERF, getGameEditionFromTime, getIDFromMap
from tools.Attribute import ATTRIB_TYPE, CURRENT_GAME_EDITION
from equip.CangshengAttributeData import CangshengAttributeData, calculate_attributes, get_target_profiles
from equip.EquipmentFallback import EQUIPMENT_FALLBACK_WARNING
from equip.EquipmentInfo import is_unmodeled_effect_warning
from data.DataContent import get_reflected_damage
from replayer.MarginalStats import MarginalStats
from replayer.OpeningBoosts import EXCLUSIVE_OPENINGS, TRACKED_GROUPS
from replayer.JclTimingHps import JclTimingHps
from replayer.HealingIntervals import HealingIntervalRecorder, effective_healing_duration
from replayer.HealingSkills import skill_details
from replayer.RaidHealing import RHPS_MODEL_REVISION
from replayer.RecountCredits import RecountCredits
from replayer.TimingHps import TimingHps
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
from tools.ReplayRevision import SWORD_ANALYSIS_REVISION, RDPS_ATTRIBUTION_REVISION
from functools import lru_cache
import math
import time
import weakref

SUM_TIME = 0
SUM1 = 0
SUM2 = 0
SUM3 = 0
SUM4 = 0
SUM5 = 0

# Only the logged damage child goes through Skill_SuperCustomDamageToPlayer.
# Both enchant wrappers pass level 1, even when cast at level 2. The thrown
# weapon keeps its level. Wujie evidence is specific to each child.
FIXED_ENCHANT_DAMAGE = frozenset(("1,37561,1", "1,37562,1"))
# See docs/160/evidence/dongfang10132/full-cycle/fixed-damage-evidence.json.
FIXED_ENCHANT_WUJIE = frozenset(('4pw', '5dw', '7pw', '23w', '2dw', '4mw', '8w', '24w', '212dw', '214w'))
FIXED_EQUIPMENT_WUJIE_BY_SKILL = {
    **dict.fromkeys(FIXED_ENCHANT_DAMAGE, FIXED_ENCHANT_WUJIE),
    "1,40789,1": ('2dw',),   # 护手
    "1,42837,1": (),   # 腰带、护手持续伤害
    "1,38966,9": ('212dw',),   # 暗器
    "1,38966,10": (),
    "1,38966,13": (),
    "1,38966,14": ('7pw',),
}
FIXED_EQUIPMENT_DAMAGE = frozenset(FIXED_EQUIPMENT_WUJIE_BY_SKILL)
PROC_SOURCES = {'1,29532,1': 'zyhr', '1,21827,1': 'mhsn'}
# This limits only the detailed split for one provider on one hit. A very
# large set of concurrent effects still receives its exact joint damage.
MAX_SHAPLEY_EFFECTS = 10


def canonicalSkillId(skill):
    """JCL quotes a full ID. A partial or malformed ID must never match."""
    if isinstance(skill, str) and len(skill) >= 2 and skill[0] == skill[-1] == '"':
        return skill[1:-1]
    return skill


def damagePortions(event):
    schools = ("Physics", "Solar", "Neutral", "Lunar", "Poison")
    portions = [(school, int(event.fullResult.get(str(index), 0)))
                for index, school in enumerate(schools)]
    return [(school, value) for school, value in portions if value > 0] or [(None, 1)]


def getResistedAmounts(fullResult, buffs, damage, absorb=0):
    """Estimate reduction per damage school using the existing additive model.

    JCL result 0..4 are physical, solar, neutral, lunar and poison damage.
    A completely absorbed hit has no identifiable school. Attribution is
    possible only when every active effect is identical for all five schools.
    """
    schools = ("Physics", "Solar", "Neutral", "Lunar", "Poison")
    portions = [(school, int(fullResult.get(str(index), 0)))
                for index, school in enumerate(schools)
                if int(fullResult.get(str(index), 0)) > 0]
    if len(portions) == 1:
        portions = [(portions[0][0], portions[0][1] + absorb)]
    elif not portions:
        if any(len({buff[2].get(school, 0) for school in schools}) != 1
               for buff in buffs.values()):
            return {}
        portions = [(None, damage + absorb)]
    # For mixed-school hits, the log gives no per-school absorbed amounts.
    # Attribute the recorded damage only instead of guessing that split.
    amounts = {}
    for school, value in portions:
        coefficients = {}
        for key, buff in buffs.items():
            profile = buff[2]
            if school is not None:
                coefficient = profile.get(school, 0)
            else:
                values = [profile.get(item, 0) for item in schools]
                coefficient = values[0] if len(set(values)) == 1 else 0
            coefficients[key] = coefficient
        total = sum(coefficients.values())
        if total >= 1024:
            continue
        origin = value / (1 - total / 1024)
        for key, coefficient in coefficients.items():
            if coefficient > 0:
                amounts[key] = amounts.get(key, 0) + origin * coefficient / 1024
    return {key: int(value) for key, value in amounts.items() if value > 0}

def getDamageCoeff(occ, attrib, targetBoosts, lvl=53, isPoZhao=0, isSangRou=1, isPiaoHuang=0, debug=0,
                   gameEdition=CURRENT_GAME_EDITION, targetProfile=None, isFixedEquipmentDamage=False):
    '''
    根据最终面板属性和目标增益获取伤害系数.
    params:
    - occ: 心法.
    - attrib: 最终面板属性.
    - targetBoosts: 目标增益.
    - lvl: 目标等级. 会决定目标的防御，从而影响无视防御的结果.
    - isPoZhao: 是否是破招伤害.
    - isSangRou: 是否是桑柔类型. 这种类型的伤害同样受治疗量影响.
    - debug: 是否打印中间步骤，用于检查错误
    - gameEdition: 保留调用参数；计算固定为当前 50 级正式服与实际目标防御.
    - targetProfile: 当前目标 NPC 的 level 和五学校 shieldBase；新版不猜测缺失值.
    '''

    global SUM1
    startTime = time.time()

    finalCoefficient = ((1 + attrib.get("玩法最终伤害", 0) / 1024) *
                        (1 + attrib.get("活动最终伤害", 0) / 1024))
    if isFixedEquipmentDamage:
        # Skill_SuperCustomDamageToPlayer passes a precomputed damage value.
        # Its NPC branch uses only these two source multipliers; AP, crit,
        # overcome, strain, normal damage bonuses and NPC debuffs do not
        # change that value. Attribute observed damage rather than rebuilding
        # the fixed amount or its native level adjustment.
        return finalCoefficient

    base = attrib.get("攻击", 0)
    if isPoZhao:
        base = attrib.get("破招", 0)
    if isSangRou:
        base += attrib.get("治疗", 0)
    if base == 0:
        base = 1  # 为了防止属性空缺时将对应的数值整个丢弃的问题
    criticalEffect = min(attrib.get("会心效果", 0), 3)
    criticalEffect += attrib.get("额外会心效果", 0)
    crit = 1 + min(attrib.get("会心", 0), 1) * (criticalEffect - 1)
    over = 1 + attrib.get("破防", 0)
    strain = 1 + attrib.get("无双", 0)
    damageAdd1 = 1 + attrib.get("伤害变化", 0) / 1024
    targetBoostsDict = {}
    for boost in targetBoosts:
        for key in boost:
            targetBoostsDict[key] = targetBoostsDict.get(key, 0) + boost[key]
    playerType = attrib["类型"]
    # ATTRIB_TYPE 顺序为外功、阳性、阴性、混元、毒性，区别于 JCL 伤害字段顺序。
    schools = {1: "Physics", 2: "Solar", 3: "Lunar", 4: "Neutral", 5: "Poison"}
    if not isinstance(targetProfile, dict):
        raise ValueError("Cangsheng rDPS requires an explicit target NPC defense profile")
    if playerType not in schools:
        raise ValueError("Unknown damage school for Cangsheng rDPS: %r" % playerType)
    school = schools[playerType]
    targetLevel = targetProfile.get("level")
    shieldBySchool = targetProfile.get("shieldBase")
    shieldBase = shieldBySchool.get(school) if isinstance(shieldBySchool, dict) else None
    if (not isinstance(targetLevel, int) or isinstance(targetLevel, bool) or targetLevel <= 0
            or not isinstance(shieldBase, (int, float)) or isinstance(shieldBase, bool)
            or not 0 <= shieldBase < float("inf")):
        raise ValueError("Incomplete Cangsheng NPC level/%s defense: %r" % (school, targetProfile))
    # GlobalParam.lua fPhysicsShieldParam/fMagicShieldParam = 10.912.
    # 数值压缩参数.lua GetCofValue50ByLevel: <=30 =>330; otherwise 33*level-660.
    # 使用目标等级；53 级防御分母为 11883.168，不是玩家 50 级的 10802.88。
    levelFactor = 330 if targetLevel <= 30 else 33 * targetLevel - 660
    shieldParam = 10.912 * levelFactor

    availableBoostDict = {}
    for boost in targetBoostsDict:
        if boost in ATTRIB_TYPE:
            desc = ATTRIB_TYPE[boost]
            if desc[playerType+1] == 1:
                availableBoostDict[desc[0]] = availableBoostDict.get(desc[0], 0) + targetBoostsDict[boost]

    damageAdd2 = 1 + availableBoostDict.get("受伤增加", 0) / 1024
    shieldBase += availableBoostDict.get("防御", 0)
    shieldBase += shieldBase * availableBoostDict.get("防御%", 0) / 1024
    shieldBase = max(shieldBase, 0)
    shieldBase -= shieldBase * attrib.get("无视防御A", 0) / 1024
    shieldBase = max(shieldBase, 0)
    shieldRate = 1 - min(shieldBase / (shieldBase + shieldParam), 0.75)

    endTime = time.time()
    SUM1 += endTime - startTime

    if debug:
        print("[Calculate]", base, crit, over, strain, damageAdd1, damageAdd2, shieldRate)
    if isPiaoHuang:
        return base * damageAdd2
    npcCoefficient = attrib.get('非侠士伤害系数', 1)
    return base * crit * over * strain * damageAdd1 * damageAdd2 * shieldRate * npcCoefficient * finalCoefficient

class BoostCounter():
    '''
    统计增益，计算增益的来源的贡献占比.
    '''

    def calculateCoeff(self, target, skill):
        """Rebuild the ranking shares and whole-player loss for one buff state."""
        category, school = skill
        self.attributeData.school = school
        outgoing = self.boost
        incoming = self.targetBoost[target]
        # Defense and target debuffs affect coefficients, not the attacker's panel.
        # Keep effect order and multiplicity, including independent copies of a buff.
        base = self.attributeData.baseAttrib
        if not base or '_raw' not in base:
            raise ValueError('50级属性计算缺少真实装备和心法输入：' + self.occ)
        baseItems = tuple(base['_raw'].items())
        if self._panelBase != baseItems:
            self._panelForEffects.cache_clear()
            self._panelBase = baseItems
        effectsByKey = {key: tuple(record['effect'].items()) for key, record in outgoing.items()}

        def coefficient(panel, effects):
            return getDamageCoeff(self.occ, panel, effects, lvl=self.lvl, isPoZhao=category == "破招",
                isSangRou=category == "桑柔", gameEdition=self.gameEdition,
                targetProfile=self.targetProfiles[target],
                isFixedEquipmentDamage=category in FIXED_EQUIPMENT_DAMAGE or category == "1,29532,1")

        def attributes(keys):
            return self._panelForEffects(school, tuple(effectsByKey[key] for key in keys))

        ownPanel = attributes(key for key, record in outgoing.items() if record['source'] == self.playerid)
        coeffSelf = coefficient(ownPanel, (record['effect'] for record in incoming.values()
                                           if record['source'] == self.playerid))
        finalPanel = attributes(outgoing)
        targetEffects = [record['effect'] for record in incoming.values()]
        coeffAll = coefficient(finalPanel, targetEffects)
        separate = {}
        # Leave-one-instance coefficients are shared by both metrics. In the
        # marginal ledger, multiple instances of one effect ID form one switch.
        removed = {}
        trigger = getattr(self, PROC_SOURCES[category]) if category in PROC_SOURCES else None
        if trigger is not None and trigger != "0":
            coeffSelf = 0
            separate[category] = {'source': trigger, 'id': category, 'amount': coeffAll}

        def recordRemoval(key, record, coeffWithout):
            source = record['source']
            effect = record.get('id', key)
            separate[key] = {'source': source, 'id': effect, 'amount': coeffAll - coeffWithout}
            if source in self.marginalPlayers and source != trigger:
                removed.setdefault(source, {}).setdefault(effect, []).append(coeffWithout)

        for key, record in outgoing.items():
            if record['source'] != self.playerid:
                reduced = attributes(otherKey for otherKey in outgoing if otherKey != key)
                recordRemoval(key, record, coefficient(reduced, targetEffects))
        for key, record in incoming.items():
            if record['source'] != self.playerid:
                otherEffects = (other['effect'] for otherKey, other in incoming.items() if otherKey != key)
                recordRemoval(key, record, coefficient(finalPanel, otherEffects))

        # The attacker's coefficient ratio is independent of the external denominator.
        ownRate = min(1.0, max(0.0, safe_divide(coeffSelf, coeffAll)))
        positiveTotal = sum(max(0.0, item['amount']) for item in separate.values())
        rates = {}
        if positiveTotal > 0:
            for key, value in separate.items():
                if value['amount'] > 0:
                    rates[key] = {'source': value['source'], 'id': value['id'],
                                  'rate': value['amount'] / positiveTotal * (1 - ownRate)}
        rates['self'] = {'source': self.playerid, 'rate': ownRate}
        if positiveTotal == 0 and ownRate < 1:
            rates['self']['unassignedRate'] = 1 - ownRate
        self.rdpsRate.setdefault(target, {})[skill] = rates

        # Each player's counterfactual keeps every other player's effects.
        # Excluding several channels at once also handles caps and cross-pool
        # interactions where all the single-effect removals may be zero.
        def without(provider, disabled):
            def keep(key, record):
                return record['source'] != provider or record.get('id', key) not in disabled

            panel = finalPanel
            if any(not keep(key, record) for key, record in outgoing.items()):
                panel = attributes(key for key, record in outgoing.items() if keep(key, record))
            effects = (record['effect'] for key, record in incoming.items() if keep(key, record))
            return coefficient(panel, effects)

        shares = None
        if math.isfinite(coeffAll) and coeffAll > 0:
            shares = {}
            for provider, channels in removed.items():
                for effect, value in self.localEffectShares(provider, channels, coeffAll, without).items():
                    if value:
                        shares[provider, effect] = value
        self.marginalRate.setdefault(target, {})[skill] = shares

    @staticmethod
    def localEffectShares(provider, channels, full, without):
        """Split a provider's exact removal loss across its active effects."""
        effects = list(channels)
        if len(effects) > MAX_SHAPLEY_EFFECTS:
            return {'同源团辅合计': (full - without(provider, set(effects))) / full}
        if len(effects) == 1:
            effect = effects[0]
            removed = channels[effect]
            missing = removed[0] if len(removed) == 1 else without(provider, {effect})
            return {effect: (full - missing) / full}

        n = len(effects)
        fullMask = (1 << n) - 1
        values = [None] * (fullMask + 1)
        values[fullMask] = full
        for index, effect in enumerate(effects):
            if len(channels[effect]) == 1:
                values[fullMask ^ (1 << index)] = channels[effect][0]
        for mask, value in enumerate(values):
            if value is None:
                disabled = {effect for j, effect in enumerate(effects) if not mask & (1 << j)}
                values[mask] = without(provider, disabled)

        weights = [1 / (n * math.comb(n - 1, size)) for size in range(n)]
        shares = {}
        for index, effect in enumerate(effects):
            bit = 1 << index
            shares[effect] = math.fsum((values[mask | bit] - value) * weights[mask.bit_count()]
                                       for mask, value in enumerate(values) if not mask & bit) / full
        return shares

    def skillCategory(self, skill, skillName):
        skill = canonicalSkillId(skill)
        if skill in PROC_SOURCES:
            return skill
        if skill in FIXED_EQUIPMENT_DAMAGE and (
                not self.occ.endswith('w') or self.occ in FIXED_EQUIPMENT_WUJIE_BY_SKILL[skill]):
            return skill
        if skillName in ("破", "破·虚空"):
            return "破招"
        if skillName in ("商阳指", "阳明指", "桑柔"):
            return "桑柔"
        return "all"

    def refreshRates(self, target, key):
        flags = self.needUpdate.setdefault(target, {})
        if flags.get(key, True):
            self.targetBoost.setdefault(target, {})
            self.calculateCoeff(target, key)
            flags[key] = False

    def getRate(self, target, skill, skillName, damageSchool=None):
        if target not in self.targetProfiles or self.attributeData.baseAttrib is None:
            if target not in self.targetProfiles:
                self.unresolvedTargets.add(target)
            return {'self': {'source': self.playerid, 'rate': 1.0}}
        key = self.skillCategory(skill, skillName), damageSchool
        self.refreshRates(target, key)
        return self.rdpsRate[target][key]

    def getRateForEvent(self, event, skillName):
        """Weight mixed damage by the schools actually recorded in JCL."""
        portions = damagePortions(event)
        if portions[0][0] is None:
            return self.getRate(event.target, event.full_id, skillName)
        total = sum(value for _, value in portions)
        combined = {}
        for school, damage in portions:
            rates = self.getRate(event.target, event.full_id, skillName, school)
            for key, value in rates.items():
                combined.setdefault(key, {"source": value["source"], "id": value.get("id", key), "rate": 0.0})
                combined[key]["rate"] += value["rate"] * damage / total
                if 'unassignedRate' in value:
                    combined[key]['unassignedRate'] = (combined[key].get('unassignedRate', 0.0)
                                                        + value['unassignedRate'] * damage / total)
        return combined

    def recordMarginalHit(self, stats, event, skillName):
        skill = canonicalSkillId(event.full_id)
        category = self.skillCategory(event.full_id, skillName)
        trigger = getattr(self, PROC_SOURCES[skill]) if skill in PROC_SOURCES else None
        amount = event.damageEff
        shares = {}
        if trigger in self.marginalPlayers and trigger != self.playerid:
            shares[trigger, 'trigger:' + skill] = amount

        unmodeled = 0
        if event.target not in self.targetProfiles or self.attributeData.baseAttrib is None:
            unmodeled = amount
        else:
            portions = damagePortions(event)
            total = sum(value for _, value in portions)
            for school, damage in portions:
                key = category, school
                self.refreshRates(event.target, key)
                rates = self.marginalRate[event.target][key]
                schoolAmount = amount * damage / total
                if rates is None:
                    unmodeled += schoolAmount
                    continue
                for channel, rate in rates.items():
                    shares[channel] = shares.get(channel, 0.0) + schoolAmount * rate

        # An unowned proc remains direct observed damage. Its dependence on a
        # trigger is unknown and it cannot be copied to a generic extra DPS.
        if trigger is not None and trigger not in self.marginalPlayers:
            unmodeled = amount
        stats.record_hit(event.time, self.playerid, skill, amount, shares,
                         template=trigger is None)
        if unmodeled:
            stats.record_unmodeled(unmodeled, owner=self.playerid, template=trigger is None)

    def SetUpdateFlag(self, target="all"):
        '''
        设定所有数值为需要更新的状态. 通常在增益变化时调用.
        params:
        - target: 增益变化的目标. 为"all"时影响所有目标.
        '''

        if target == "all":
            for targetid in self.rdpsRate:
                for skill in self.rdpsRate[targetid]:
                    self.needUpdate[targetid][skill] = True
        else:
            if target in self.rdpsRate:
                for skill in self.rdpsRate[target]:
                    self.needUpdate[target][skill] = True

    def updateTargetBoostCover(self, id, time):
        """Keep canonical coverage active while any independent copy remains."""
        if id not in self.boostCover:
            self.boostCover[id] = BuffCounter(id, self.startTime, self.finalTime)
        remaining = max((boost.get("stack", 1)
                         for boosts in self.targetBoost.values() for key, boost in boosts.items()
                         if boost.get("id", key) == id), default=0)
        self.boostCover[id].setState(time, remaining)

    def removeTargetBoost(self, targetid, id, time, instance=None):
        '''
        移除一个目标增益.
        params:
        - targetid: 目标ID.
        - id: 增益的id，一般是buffID.
        - time: 事件发生的时间.
        '''
        key = instance if instance is not None else id
        if targetid not in self.targetBoost:
            self.targetBoost[targetid] = {}
        elif key in self.targetBoost[targetid]:
            id = self.targetBoost[targetid][key].get("id", id)
            del self.targetBoost[targetid][key]
            if self.targetBoost[targetid] == {}:
                del self.targetBoost[targetid]
            self.SetUpdateFlag(targetid)
        if instance is not None:
            self.updateTargetBoostCover(id, time)
        else:
            if id not in self.boostCover:
                self.boostCover[id] = BuffCounter(id, self.startTime, self.finalTime)
            self.boostCover[id].setState(time, 0)

    def addTargetBoost(self, targetid, id, effect, source, stack, time, instance=None):
        '''
        添加一个目标增益.
        params:
        - targetid: 目标ID.
        - id: 增益的id，一般是buffID.
        - effect: 增益效果，用一个dict控制.
        - source: 增益来源.
        - stack: buff层数.
        - time: 事件发生的时间.
        '''
        if source == "0":
            source = self.playerid
        if targetid not in self.targetBoost:
            self.targetBoost[targetid] = {}
        effectCopy = effect.copy()
        tmp = {"effect": effectCopy, "source": source}
        key = instance if instance is not None else id
        old_id = self.targetBoost[targetid].get(key, {}).get("id", id)
        if instance is not None:
            tmp.update(id=id, stack=stack)
        for attribute in tmp["effect"]:
            tmp["effect"][attribute] *= stack
        if key not in self.targetBoost[targetid] or tmp != self.targetBoost[targetid][key]:
            self.targetBoost[targetid][key] = tmp
            self.SetUpdateFlag(targetid)
        if instance is not None:
            if old_id != id:
                self.updateTargetBoostCover(old_id, time)
            self.updateTargetBoostCover(id, time)
        else:
            if id not in self.boostCover:
                self.boostCover[id] = BuffCounter(id, self.startTime, self.finalTime)
            self.boostCover[id].setState(time, stack)

    def removeBoost(self, id, time, instance=None):
        '''
        移除一个自身增益.
        params:
        - id: 增益的id，一般是buffID.
        - time: 事件发生的时间.
        '''
        key = instance if instance is not None else id
        if instance is not None and id in self.boost:
            # A real log instance supersedes the pre-pull inferred copy.
            del self.boost[id]
            self.SetUpdateFlag()
        if key in self.boost:
            del self.boost[key]
            self.SetUpdateFlag()
        if id not in self.boostCover:
            self.boostCover[id] = BuffCounter(id, self.startTime, self.finalTime)
        remaining = max((boost.get('stack', 1) for boostKey, boost in self.boost.items()
                         if boost.get('id', boostKey) == id), default=0)
        self.boostCover[id].setState(time, remaining)

    def addBoost(self, id, effect, source, stack, time, instance=None):
        '''
        添加一个自身增益.
        params:
        - id: 增益的id，一般是buffID.
        - effect: 增益效果，用一个dict控制.
        - source: 增益来源.
        - stack: buff层数.
        - time: 事件发生的时间.
        '''
        effectCopy = effect.copy()
        tmp = {"effect": effectCopy, "source": source}
        key = instance if instance is not None else id
        if instance is not None:
            tmp.update(id=id, stack=stack)
            if id in self.boost:
                del self.boost[id]
                self.SetUpdateFlag()
        if id != "2,70018,2":
            for attribute in tmp["effect"]:
                tmp["effect"][attribute] *= stack
        if key not in self.boost or tmp != self.boost[key]:
            self.boost[key] = tmp
            self.SetUpdateFlag()
        if id not in self.boostCover:
            self.boostCover[id] = BuffCounter(id, self.startTime, self.finalTime)
        remaining = max((boost.get('stack', stack) for boostKey, boost in self.boost.items()
                         if boost.get('id', boostKey) == id), default=stack)
        self.boostCover[id].setState(time, remaining)

    def setSpecificSkill(self, name, source):
        '''
        设置特殊技能的来源. 主要是梅花三弄和逐云寒蕊.
        params:
        - name: 技能名.
        - source: 来源ID.
        '''
        if name in ("mhsn", "zyhr") and getattr(self, name) != source:
            setattr(self, name, source)
            self.SetUpdateFlag()

    def __init__(self, playerid, occ, startTime, finalTime, baseAttribute=None, lvl=53, gameEdition=CURRENT_GAME_EDITION, targetProfiles=None, marginalPlayers=()):
        '''
        构造方法.
        params:
        - playerid: 玩家自身的ID.
        - occ: 玩家的心法.
        - startTime: 战斗记录的开始时间. 用于计算增益覆盖率.
        - finalTime: 战斗记录的结束时间. 用于计算增益覆盖率.
        - baseAttribute: 玩家的基本属性. 留空时会按照默认属性进行计算.
        - lvl: BOSS等级.
        '''
        self.playerid = playerid
        self.occ = occ
        self.gameEdition = CURRENT_GAME_EDITION
        self.targetProfiles = targetProfiles or {}
        self.unresolvedTargets = set()
        self.boost = {}
        self.targetBoost = {"all": {}}
        # rdps伤害系数. 第一级是目标（all表示全目标），第二级是技能ID（all表示通用技能）
        # 其中source表示来源玩家ID，rate表示倍率，boost表示增益ID
        self.rdpsRate = {}
        self.marginalPlayers = marginalPlayers
        self.marginalRate = {}
        self.basicAttribute = {}
        self.attributeData = CangshengAttributeData(occ)
        if baseAttribute is not None:
            self.attributeData.baseAttrib = baseAttribute
        # Scope the bounded cache to this combatant's replay. The closure references
        # only the attribute calculator, so it cannot keep the BoostCounter alive.
        attributeData = self.attributeData
        @lru_cache(maxsize=128)
        def panelForEffects(school, effects):
            attributeData.school = school
            attributeData.setBoosts(dict(items) for items in effects)
            return attributeData.getFinalAttrib()

        self._panelForEffects = panelForEffects
        self._panelBase = None
        self.mhsn = "0"  # 梅花三弄
        self.zyhr = "0"  # 逐云寒蕊
        self.needUpdate = {}
        self.lvl = lvl
        # print("[Lvl]", lvl)
        # 尝试统计覆盖率
        self.boostCover = {}
        self.startTime = startTime
        self.finalTime = finalTime

class StatRecorder():
    '''
    统计类的基类，实现分类统计、获取名称相关的方法.
    '''
    SPECIAL_NAME_DICT = {
        "6209": "王母挥袂(辞致)",
        "6211": "风袖低昂(晚晴)",
        '"1,6249,3"': "上元点鬟·双鸾",
        '"1,6249,1"': "翔鸾舞柳·双鸾",
        "15181": "宫(疏影横斜)",
        "8571": "心法减伤",
        "21112": "凌然天风", 
        "3307": "田螺阵",
        "15914": "斩无常",
        '2,23543,1': "庄周梦",
    }
    
    def specificName(self, id, full_id):
        '''
        根据full_id做大量特殊判定，从而实现类似于合并的效果。
        params:
        - id: 技能或buff的ID.
        - full_id: 三名ID表示法.
        '''
        if id in self.SPECIAL_NAME_DICT:
            return self.SPECIAL_NAME_DICT[id]
        elif full_id in self.SPECIAL_NAME_DICT:
            return self.SPECIAL_NAME_DICT[full_id]
        else:
            return ""

    def getSkillName(self, full_id, info):
        '''
        根据full_id做许多特殊判定，从而实现类似于合并的效果。
        '''
        res = full_id
        l = len(full_id.split(','))
        if l == 3:
            id = full_id.split(',')[1]
            res = info.getSkillName(full_id)
            resNew = self.specificName(id, full_id)
            if resNew != "":
                res = resNew
            area = full_id.split(',')[0]
            if full_id in self.note:
                res = res + "(%s)" % self.note[full_id]
            elif area == '"2':
                res = res + "(持续)"
        elif l == 4:
            real_id = ','.join(full_id.split(',')[1:])
            area = full_id.split(',')[0]
            id = real_id.split(',')[1]
            res = info.getSkillName(real_id)
            resNew = self.specificName(id, real_id)
            if resNew != "":
                res = resNew
            if real_id in self.note:
                res = res + "(%s)" % self.note[real_id]
            else:
                nameArray = ["未知", "化解", "减伤", "吸血", "蛊惑", "响应", "增益", "反弹"]
                res = "%s(%s)" % (res, nameArray[int(area)])
                if area == "3":
                    res = "吸血"
                elif area == "4":
                    res = "蛊惑众生"
        return res

    def addNote(self, skill, note):
        '''
        为对应的技能人工指定一个备注. 用于*阵眼增益等名称.
        params:
        - skill: 对应的技能全名.
        - note: 需要添加的备注.
        '''
        self.note[skill] = note

    def __init__(self):
        self.note = {}

class HealCastRecorder(StatRecorder):
    '''
    治疗量统计类.
    记录为"A用B技能治疗C，值为D效果为E"，按A-(此类)-B-D的顺序逐层封装.
    '''

    def export(self, time, info, panel_names=False):
        '''
        统计结束时的后处理.
        params:
        - time: 战斗时间.
        - info: bld的info类
        '''
        self.namedSkill.clear()
        self.namedTarget.clear()
        self.sum = 0
        for skill in self.skill:
            self.sum += self.skill[skill]["sum"]
        for skill in self.skill:
            self.skill[skill]["percent"] = self.skill[skill]["sum"] / self.sum if self.sum else 0.
            if panel_names:
                key = canonicalSkillId(skill)
                name = info.getSkillName(key)
                self.skill[skill]["name"] = name if name and name != key else "#" + key.split(",", 1)[-1]
            else:
                self.skill[skill]["name"] = self.getSkillName(skill, info)
        self.hps = self.sum * 1000 / time if time > 0 else 0
        for skill in self.skill:
            if self.skill[skill]["name"] not in self.namedSkill:
                self.namedSkill[self.skill[skill]["name"]] = {"sum": self.skill[skill]["sum"],
                                                              "num": self.skill[skill]["num"],
                                                              "percent": self.skill[skill]["percent"]}
            else:
                for key in ["sum", "num", "percent"]:
                    self.namedSkill[self.skill[skill]["name"]][key] += self.skill[skill][key]

        for target in self.target:
            self.target[target]["percent"] = self.target[target]["sum"] / self.sum if self.sum else 0.
            name = info.getName(target)
            if name not in self.namedTarget:
                self.namedTarget[info.getName(target)] = {}
                for key in ["sum", "num", "percent"]:
                    self.namedTarget[info.getName(target)][key] = self.target[target][key]
            else:
                for key in ["sum", "num", "percent"]:
                    self.namedTarget[info.getName(target)][key] += self.target[target][key]

    def record(self, target, skill, value):
        '''
        记录一次治疗事件.
        params:
        - target: 目标ID(可以是数字或文字).
        - skill: 技能ID(可以是数字或文字).
        - value: 数值.
        '''
        if skill not in self.skill:
            self.skill[skill] = {"sum": 0, "num": 0}
        # if target not in self.skill[skill]["targets"]:
        #     self.skill[skill]["targets"][target] = 0
        # self.skill[skill]["targets"][target] += value
        self.skill[skill]["sum"] += value
        self.skill[skill]["num"] += 1

        # 目标和技能分成两种方式统计
        if target not in self.target:
            self.target[target] = {"sum": 0, "num": 0}
        self.target[target]["sum"] += value
        self.target[target]["num"] += 1

    def __init__(self, allied):
        '''
        构造方法.
        params:
        - allied: 是否为友方.
        '''
        super().__init__()
        self.skill = {}
        self.namedSkill = {}
        self.target = {}
        self.namedTarget = {}
        self.sum = 0
        self.hps = 0

class RHpsRecorder():
    '''
    rHPS统计类.
    记录为"A用B技能治疗C，值为D效果为E"，按(此类)-C-A-B-D的顺序暂存每条信息，并统计累计的治疗量.
    将所有涉及治疗量的部分暂存，并提供结算方法.
    '''

    def popTarget(self, target, recorder):
        '''
        结算对应目标暂存的数据到统计类中.
        params:
        - target: 需要结算的目标.
        - recorder: HealCastRecorder类的数组.
        '''
        if target in self.records:
            rate = safe_divide(self.effHps[target], self.sumHps[target])
            for line in self.records[target]:
                if line["caster"] in recorder:
                    amount = line["heal"] * rate
                    recorder[line["caster"]].record(target, line["full_id"], amount)
                    if self.credits is not None:
                        self.credits.record_healing("legacy", line["time"], line["caster"], target,
                                                   "ordinary", line["full_id"], amount)

        self.records[target] = []
        self.effHps[target] = 0
        self.sumHps[target] = 0

    def record(self, caster, target, heal, healEff, full_id, status):
        '''
        暂存一条信息.
        params:
        - caster: 事件的施放者
        - target: 事件的目标
        - heal: 治疗量/化解量
        - healEff: 有效治疗量/化解量
        - full_id: 事件的完整id
        - status: 目标的血量状态
        '''
        if target in self.records and status != 0:
            line = {"caster": caster, "heal": heal, "healEff": healEff, "full_id": full_id}
            if self.credits is not None:
                line["time"] = self.credits.time
            self.records[target].append(line)
            self.effHps[target] += healEff
            self.sumHps[target] += heal

    def __init__(self, info, credits=None):
        self.credits = credits
        self.records = {}
        self.effHps = {}
        self.sumHps = {}
        for player in info.player:
            self.records[player] = []
            self.effHps[player] = 0
            self.sumHps[player] = 0
            
class DpsCastRecorder(StatRecorder):
    '''
    伤害统计类.
    记录为"A用B技能攻击C，值为D效果为E"，按A-(此类)-B-D的顺序逐层封装.
    '''

    def export(self, time, info, player, boostCounter, badPeriodLog):
        '''
        统计结束时的后处理.
        params:
        - time: 战斗时间.
        - info: bld的info类
        - player: 统计对象的ID.
        - boostCounter: 增益统计类的dict，用于计算覆盖率.
        - badPeriodLog: 不参与统计的片段, log形式, 用于计算覆盖率.
        '''
        self.sum = 0
        for skill in self.skill:
            self.sum += self.skill[skill]["sum"]
        for skill in self.skill:
            self.skill[skill]["percent"] = safe_divide(self.skill[skill]["sum"], self.sum)
            self.skill[skill]["name"] = self.getSkillName(skill, info)
        self.dps = self.sum / time * 1000 if time > 0 else 0

        # print("[dps]", self.skill)

        for skill in self.skill:
            if self.skill[skill]["name"] not in self.namedSkill:
                self.namedSkill[self.skill[skill]["name"]] = {"sum": self.skill[skill]["sum"],
                                                              "num": self.skill[skill]["num"],
                                                              "percent": self.skill[skill]["percent"]}
            else:
                for key in ["sum", "num", "percent"]:
                    self.namedSkill[self.skill[skill]["name"]][key] += self.skill[skill][key]

        for target in self.target:
            self.target[target]["percent"] = safe_divide(self.target[target]["sum"], self.sum)
            name = info.getName(target)
            if name not in self.namedTarget:
                self.namedTarget[info.getName(target)] = {}
                for key in ["sum", "num", "percent"]:
                    self.namedTarget[info.getName(target)][key] = self.target[target][key]
            else:
                for key in ["sum", "num", "percent"]:
                    self.namedTarget[info.getName(target)][key] += self.target[target][key]

        self.sourceDamage = 0
        if "自身伤害" in self.source:
            self.sourceDamage = self.source["自身伤害"]["sum"]

        timelines = boostCounter[player].boostCover if boostCounter and player in boostCounter else {}

        def coverage(counter):
            if time <= 0:
                return {"cover": 0, "uptime": 0}
            return {"cover": counter.buffTimeIntegral(badPeriodLog) / time,
                    "uptime": counter.buffTimeIntegral(badPeriodLog, presence_only=True) / time}

        for source in self.source:
            self.source[source]["percent"] = safe_divide(self.source[source]["sum"], self.sourceDamage)
            self.source[source]["name"] = self.getSkillName(source, info)
            name = self.source[source]["name"]
            if name not in self.namedSource:
                self.namedSource[name] = {}
                for key in ["sum", "num", "percent"]:
                    self.namedSource[name][key] = self.source[source][key]
            else:
                for key in ["sum", "num", "percent"]:
                    self.namedSource[name][key] += self.source[source][key]
            # 在此计算覆盖率
            sourceBuff = source[2:]
            if sourceBuff in timelines:
                self.namedSource[name].update(coverage(timelines[sourceBuff]))
            else:
                self.namedSource[name].setdefault("cover", -1)

        # 加入个人buff
        for boost, counter in timelines.items():
            name = self.getSkillName(boost, info)
            if name not in self.namedSource and "%s(增益)" % name not in self.namedSource:
                self.namedSource[name] = {"sum": -1, **coverage(counter)}

        # print("[NamedSource]", self.namedSource)

    def recordSimple(self, skill, value):
        '''
        在rdps事件中计算伤害数值.
        '''
        if skill not in self.skill:
            self.skill[skill] = {"sum": 0, "num": 0}
        self.skill[skill]["sum"] += value
        self.skill[skill]["num"] += 1

    def recordSource(self, source, value):
        '''
        在rdps事件中计算自己的rdps去向.
        '''
        if source not in self.source:
            self.source[source] = {"sum": 0, "num": 0}
        self.source[source]["sum"] += value
        self.source[source]["num"] += 1
    
    def record(self, target, skill, value):
        '''
        记录一次伤害事件.
        params:
        - target: 目标ID(可以是数字或文字).
        - skill: 技能ID(可以是数字或文字).
        - value: 数值.
        '''
        if skill not in self.skill:
            self.skill[skill] = {"sum": 0, "num": 0}
        self.skill[skill]["sum"] += value
        self.skill[skill]["num"] += 1

        # 目标和技能分成两种方式统计
        if target not in self.target:
            self.target[target] = {"sum": 0, "num": 0}
        self.target[target]["sum"] += value
        self.target[target]["num"] += 1
    
    def __init__(self, allied):
        '''
        构造方法.
        params:
        - allied: 是否为友方.
        '''
        super().__init__()
        self.skill = {}
        self.namedSkill = {}
        self.target = {}
        self.namedTarget = {}
        self.source = {}
        self.namedSource = {}
        self.sum = 0
        self.dps = 0

class CombatTracker():
    '''
    战斗数据统计类.
    '''

    def getRhps(self, player, type="rhps"):
        '''
        获取对应角色的rhps. 用于解决rhps为0时的判定问题.
        params:
        - player: 角色数字ID.
        - type: 种类，可以是 "rhps"、"thps"、"hps" 或 "ohps"。
        returns:
        - res: rhps. 找不到角色时返回0
        '''
        if type == "thps":
            return getattr(self, "thps", {}).get("player", {}).get(player, {}).get("hps", 0)
        if type == "rhps":
            if player in self.rhps["player"]:
                return self.rhps["player"][player]["hps"]
            else:
                return 0
        elif type == "hps":
            if player in self.hps["player"]:
                return self.hps["player"][player]["hps"]
            else:
                return 0
        elif type == "ohps":
            if player in self.ohps["player"]:
                return self.ohps["player"][player]["hps"]
            else:
                return 0
        return 0

    def getRdps(self, player, type="rdps"):
        '''
        获取对应角色的dps(默认获取rdps，但也可以是其它类型). 用于解决rdps为0时的判定问题.
        params:
        - player: 角色数字ID.
        - type: 种类. 可以是"rdps", "ndps", "mrdps", "mndps".
        returns:
        - res: rdps. 找不到角色时返回0
        '''
        if type == "rdps":
            if player in self.rdps["player"]:
                return self.rdps["player"][player]["dps"]
            else:
                return 0
        elif type == "ndps":
            if player in self.ndps["player"]:
                return self.ndps["player"][player]["dps"]
            else:
                return 0
        elif type == "mrdps":
            if player in self.mrdps["player"]:
                return self.mrdps["player"][player]["dps"]
            else:
                return 0
        elif type == "mndps":
            if player in self.mndps["player"]:
                return self.mndps["player"][player]["dps"]
            else:
                return 0
        else:
            return 0

    def generateJson(self):
        '''
        将结果导出为json.
        '''
        res = {}
        res["hps"] = self.hps
        res["ohps"] = self.ohps
        res["rhps"] = self.rhps
        if hasattr(self, "thps"):
            res["thps"] = self.thps
        if hasattr(self, "thpsCustom"):
            res["thpsCustom"] = self.thpsCustom
        res["ndps"] = self.ndps
        res["rdps"] = self.rdps
        res["mndps"] = self.mndps
        res["mrdps"] = self.mrdps

        # 上传使用汇总表；本地明细仍供复盘、缓存和重复导出使用。
        for key, metric in res.items():
            packed = metric.copy()
            for table in ("player", "displayPlayers"):
                if table in metric:
                    packed[table] = {pid: {k: v for k, v in row.items() if k != "skill"}
                                     for pid, row in metric[table].items()}
            res[key] = packed
        res["rdpsStatus"] = self.rdpsStatus.copy()
        if hasattr(self, "marginal"):
            res["marginal"] = {k: v for k, v in self.marginal.items() if k != "timeline"}
        return res
        
    def getStatInHps(self, objSource, objTarget, totalTime=-1, panel_away=None):
        '''
        以dict的形式整理统计治疗结果.
        '''
        for player in objSource:
            if panel_away is not None:
                adjustedTime = max(1000, round(totalTime) - round(panel_away.get(player, 0) * 1000))
            elif totalTime != -1:
                adjustedTime = totalTime
            elif player in self.stunTime:
                adjustedTime = max(0, self.timeHealer - self.stunTime[player].buffTimeIntegral(
                    exclude=self.badPeriodHealerLog))
            else:
                adjustedTime = self.timeHealer
            objSource[player].export(adjustedTime, self.info, panel_names=panel_away is not None)
            if panel_away is not None:
                objSource[player].hps = int(objSource[player].sum * 1000 // adjustedTime)
            if adjustedTime > 0 and (objSource[player].sum > 0 or panel_away is not None and objSource[player].skill):
                occ = self.info.getOcc(player)
                if player in self.occDetailList:
                    occ = self.occDetailList[player]
                objTarget["player"][player] = {"sum": objSource[player].sum,
                                         "hps": objSource[player].hps,
                                         "sumPerSec": objSource[player].hps,
                                         "skill": objSource[player].skill,
                                         "namedSkill": objSource[player].namedSkill,
                                         "namedTarget": objSource[player].namedTarget,
                                         "name": self.info.getName(player),
                                         "occ": occ,
                                         "sumTime": self.time if panel_away is None else totalTime,
                                         "effectiveTime": self.timeHealer if totalTime == -1 else totalTime,
                                         "adjustedTime": adjustedTime}
                objTarget["sum"] += objTarget["player"][player]["sumPerSec"]
                
    def getStatInDps(self, objSource, objTarget, subType="target", boostCounter=None):
        '''
        以dict的形式整理统计伤害结果.
        params:
        - objSource: 整理源对象.
        - objTarget: 整理目标对象.
        - subType: 整理时附带哪个信息. target为目标(通常用于ndps), source为队友(通常用于rdps)
        - boostCounter: 增益统计类的dict. 用于计算覆盖率.
        '''
        badPeriodDpsLog = self.badPeriodDpsLog
        # print("[objSource]", objSource)
        for player in objSource:
            badPeriodInterval = IntervalCounter(self.startTime, self.finalTime)
            badPeriodInterval.recordLog(badPeriodDpsLog)
            if player in self.stunTime:
                adjustedTime = max(0, self.timeDps - self.stunTime[player].buffTimeIntegral(
                    exclude=badPeriodDpsLog))
                badPeriodInterval.recordLog(self.stunTime[player].log)
            else:
                adjustedTime = self.timeDps
            badPeriodLog = badPeriodInterval.export()
            objSource[player].export(adjustedTime, self.info, player, boostCounter=boostCounter, badPeriodLog=badPeriodLog)
            # print("objSource[player].dps", objSource[player].dps)
            if objSource[player].dps > 0:
                occ = self.info.getOcc(player)
                if player in self.occDetailList:
                    occ = self.occDetailList[player]
                objTarget["player"][player] = {"sum": objSource[player].sum,
                                         "dps": objSource[player].dps,
                                         "sumPerSec": objSource[player].dps,
                                         "skill": objSource[player].skill,
                                         "namedSkill": objSource[player].namedSkill,
                                         "name": self.info.getName(player),
                                         "occ": occ,
                                         "sumTime": self.time,
                                         "effectiveTime": self.timeDps,
                                         "adjustedTime": adjustedTime}
                if subType == "target":
                    objTarget["player"][player]["namedTarget"] = objSource[player].namedTarget
                else:
                    objTarget["player"][player]["namedSource"] = objSource[player].namedSource
                objTarget["sum"] += objTarget["player"][player]["sumPerSec"]

    def getRaidHealing(self, timing):
        def record(event):
            self.healingIntervalRecorder.add("rhps", event["time"], event["caster"], event["points"])
            if self.recountCredits is not None:
                self.recountCredits.record_healing("rhps", event["time"], event["caster"], event["target"],
                                                  event["channel"], event["skill"], event["points"])

        totals, audit = timing.raid.score(on_credit=record)
        for key, value in timing.audit.items():
            if key.startswith("raidAbsorbPressure"):
                audit["absorbPressure" + key[len("raidAbsorbPressure"):]] = value
            elif key.startswith(("raid", "maxHp")):
                audit[key] = value
        result = {"sum": 0., "player": {}, "audit": audit, "modelRevision": RHPS_MODEL_REVISION,
                  "effectiveTime": self.timeHealer, "status": "available"}
        for caster, credits in totals.items():
            row = self.raidHealingRow(timing, caster, credits, self.time, self.timeHealer, audit)
            result["player"][caster] = row
            result["sum"] += row["hps"]
        return result

    def raidHealingRow(self, timing, caster, credits, elapsed, effective, audit=None):
        channels = dict.fromkeys(("ordinary", "shield", "mitigation", "debt", "ziku", "zikuExpiry", "maxHpLoss",
                                  "healBoost", "directHpLoss"), 0.)
        for (_, _, channel), (points, _) in credits.items():
            channels[channel] += points
        total = sum(channels.values())
        formatter = StatRecorder()
        details = skill_details(credits, self.info, total, lambda skill: formatter.getSkillName(skill, self.info))
        estimates = getattr(timing, "raid_shield_estimates", ())
        debt_estimates = (audit or {}).get("zikuEstimatedSkills", {}).get(caster, {})
        for key, item in details["skill"].items():
            if ((key.startswith("shield,") and (caster, key[7:]) in estimates)
                    or (key.startswith("ziku,") and key[5:] in debt_estimates)):
                item["includesEstimate"] = True
                details["namedSkill"][item["name"]]["includesEstimate"] = True
        hps = total * 1000 / effective if effective else 0.
        return {"sum": total, "hps": hps, "sumPerSec": hps, **details, "channels": channels,
                "name": self.info.getName(caster), "occ": self.occDetailList.get(caster) or self.info.getOcc(caster),
                "sumTime": elapsed, "effectiveTime": effective, "adjustedTime": effective}

    def recordSwordHealing(self, window, events):
        effective = effective_healing_duration(self.timing.bad_periods, window.start, window.end)
        if not effective:
            return
        prior = events[window.start_index - 1] if window.start_index else None
        boundary = events[window.start_index] if window.start_evidence == 'pressure' else prior
        frame = getattr(boundary, "frame", None) if boundary and boundary.time == window.start else None
        timing = self.timing.start_raid_window(window.target, window.start, frame)
        # A heal aimed at someone else can still transfer to the sword bearer via 蛊惑.
        for order in range(window.start_index, window.end_index):
            event = events[order]
            timing.source_order = order
            if event.dataType == "Skill":
                timing.skill(event, event.id in self.penetrationID)
            elif event.dataType == "Buff":
                timing.buff(event)
            elif event.dataType == "Death":
                timing.death(event.id)
            elif event.dataType == "Battle" and getattr(event, "isPlayerState", False):
                timing.player_state(event)
        healers = [pid for pid in self.info.player
                   if getOccType(self.occDetailList.get(pid) or self.info.getOcc(pid)) == "healer"]
        elapsed = window.end - window.start
        totals, audit = timing.raid.score(only_target=window.target)
        metrics = {}
        if window.target in timing.health_snapshots or totals:
            metrics["rhps"] = {pid: self.raidHealingRow(timing, pid, totals.get(pid, {}), elapsed, effective, audit)
                               for pid in healers}
        if timing.scorer is not None:
            formatter = StatRecorder()
            for key, params in (("thps", self.standard_thps), ("thpsCustom", self.custom_thps)):
                if not params or (key == "thpsCustom" and params == self.standard_thps):
                    continue
                result = timing.scorer.export(effective, self.info, self.occDetailList, params,
                    skill_name=lambda skill: formatter.getSkillName(skill, self.info),
                    only_target=window.target, include_players=healers)
                metrics[key] = result["player"]
        for key, players in metrics.items():
            display = self.swordHealingRows.setdefault(key, {})
            for caster in healers:
                row = players[caster]
                row.update(name=f"*{row['name']}（剑{window.number}）", sourcePlayer=caster, swordNumber=window.number,
                           swordTarget=window.target, startTime=window.start, endTime=window.end,
                           swordStartEvidence=window.start_evidence,
                           sumTime=elapsed, effectiveTime=effective, adjustedTime=effective)
                display[f"*sword{window.number}:{caster}"] = row

    def getPanelHps(self, duration, away):
        """同一战斗的面板存档有逐技能合计，可补回 JCL 缺行；仅用 JCL 时按事件算。"""
        ledger = getattr(self.info, "panelHealingLedger", None)
        table = {"sum": 0, "player": {}, "modelRevision": 2, "effectiveTime": duration,
                 "timingSource": getattr(self.info, "panelTimingSource", "jcl"),
                 "source": "panel" if ledger is not None else "jcl"}
        casters = self.hpsCast.copy()
        corrected = set()
        difference = 0
        panel_targets = getattr(self.info, "panelHealingTargets", None) or {}
        if ledger is not None:
            for player in self.info.player:
                recorded = {canonicalSkillId(key): values["sum"]
                            for key, values in self.hpsCast[player].skill.items() if values["sum"]}
                observed = {skill: value for skill, value in ledger.get(player, {}).items() if value}
                targets = panel_targets.get(player)
                if targets is not None and sum(targets.values()) != sum(observed.values()):
                    targets = None
                recorded_targets = {key: value["sum"] for key, value in self.hpsCast[player].target.items()
                                    if value["sum"]}
                if recorded == observed and (targets is None
                        or recorded_targets == {key: value for key, value in targets.items() if value}):
                    continue
                corrected.add(player)
                difference += sum(observed.values()) - sum(recorded.values())
                recorder = HealCastRecorder(1)
                for skill, points in observed.items():
                    recorder.skill['"' + skill + '"'] = {"sum": points, "num": 0}
                if targets is not None:
                    recorder.target = {target: {"sum": points, "num": 0} for target, points in targets.items()}
                casters[player] = recorder
        self.getStatInHps(casters, table, totalTime=duration, panel_away=away or {})
        for player in corrected:
            row = table["player"].get(player)
            if row:
                row["targetsAvailable"] = bool(casters[player].target)
                # 面板合计校正后，JCL 的正有效命中次数无法解释差额。
                for entries in (row["skill"], row["namedSkill"], row["namedTarget"]):
                    for entry in entries.values():
                        entry.pop("num", None)
        table["audit"] = {"correctedPlayers": len(corrected), "effectiveDifference": difference}
        totals = {player: sum(skills.values()) for player, skills in ledger.items()} if ledger is not None else None
        return table, totals, corrected

    def export(self, time, timeDps, timeHealer, stunTime, panel_time=None, panel_away=None):
        '''
        统计结束时的后处理.
        params:
        - time: 战斗时间.
        - timeDps: dps的有效战斗时间.
        - timeHealer: 治疗的有效战斗时间.
        - stunTime: 眩晕的额外调整时间.
        '''

        self.time = time
        panel_time = (time // 1000) * 1000 if panel_time is None else panel_time
        self.timeDps = timeDps
        self.timeHealer = timeHealer
        self.stunTime = stunTime
        self.healingIntervalRecorder.begin_scoring()
        if self.recountCredits is not None:
            for metric in ("rhps", "thps"):
                self.recountCredits.healing[metric].clear()
        formatter = StatRecorder()
        def skill_name(skill):
            return formatter.getSkillName(skill, self.info)
        if self.standard_thps:
            self.thps = self.timing.scorer.export(timeHealer, self.info, self.occDetailList,
                include_players=self.info.player if timeHealer > 0 else (),
                skill_name=skill_name, on_credit=lambda t, c, p: self.healingIntervalRecorder.add("thps", t, c, p),
                on_detail=self.recountCredits.record_thps if self.recountCredits is not None else None)
            self.thps["modelRevision"] = THPS_MODEL_REVISION
            self.thps["audit"] = self.timing.audit.copy()
            self.thps["visibility"] = {"outsideRosterTransfer": "buffOnly", "extraHealth": "temporaryHp"}
        if self.custom_thps:
            if self.custom_thps == self.standard_thps:
                self.thpsCustom = self.thps
            else:
                self.thpsCustom = self.timing.scorer.export(timeHealer, self.info, self.occDetailList, self.custom_thps, skill_name=skill_name)
                self.thpsCustom["modelRevision"] = THPS_MODEL_REVISION
        self.checkRemoveBuff(self.finalTime)

        # 脱战时对缓冲区的结算.
        for player in self.hpStatus:
            self.rhpsRecorder.popTarget(player, self.rhpsCast)

        # hps
        self.hps, panel_totals, panel_mismatch = self.getPanelHps(panel_time, panel_away)

        # ohps
        ohps = {"sum": 0, "player": {}}
        self.getStatInHps(self.ohpsCast, ohps)
        self.ohps = ohps

        # rhps
        rhps = {"sum": 0, "player": {}}
        self.getStatInHps(self.rhpsCast, rhps)
        self.rhpsLegacy = rhps
        timing = getattr(self, "timing", None)
        has_windows = timing and timing.health_snapshots and (timing.raid.segments or not timing.raid.missing_hits)
        has_absorb = timing and (timing.audit.get("raidAbsorbPressureGrants") or timing.audit.get("raidZikuGrants"))
        if timing is not None and (has_windows or has_absorb):
            if self.recountCredits is not None:
                self.recountCredits.healing["legacy"].clear()
            self.rhps = self.getRaidHealing(timing)
            if not has_windows and timing.raid.missing_hits:
                self.rhps["healthCoverage"] = "absorbOnly"
        else:
            self.rhps = dict(rhps, modelRevision=1, status="legacyNoHealth")
        self.rhps["calculatorRevision"] = RHPS_MODEL_REVISION
        if self.swordHealingRows is not None:
            for key in ("rhps", "thps", "thpsCustom"):
                metric = getattr(self, key, None)
                if metric is not None and (key != "thpsCustom" or metric is not self.thps):
                    metric.update(swordAnalysisRevision=SWORD_ANALYSIS_REVISION, displayPlayers=self.swordHealingRows.get(key, {}))

        self.healingIntervals = self.healingIntervalRecorder.export(
            self.thps.get("status") == "available", self.rhps.get("status") == "available",
            panel_time=panel_time, effective_time=self.timeHealer, panel_away=panel_away,
            panel_totals=panel_totals, panel_mismatch=panel_mismatch)

        # ndps
        ndps = {"sum": 0, "player": {}}
        self.getStatInDps(self.ndpsCast, ndps, "target")
        self.ndps = ndps
        
        # mndps
        mndps = {"sum": 0, "player": {}}
        self.getStatInDps(self.mndpsCast, mndps, "target")
        self.mndps = mndps
        
        # rdps
        rdps = {"sum": 0, "player": {}, "attributionRevision": RDPS_ATTRIBUTION_REVISION}
        self.getStatInDps(self.rdpsCast, rdps, "source", self.boostCounter)
        self.rdps = rdps
        
        # mrdps
        mrdps = {"sum": 0, "player": {}, "attributionRevision": RDPS_ATTRIBUTION_REVISION}
        self.getStatInDps(self.mrdpsCast, mrdps, "source", self.boostCounter)
        self.mrdps = mrdps
        unresolved = sorted({target for counter in self.boostCounter.values()
                             for target in counter.unresolvedTargets})
        if unresolved:
            self.rdpsStatus.update(status="incomplete", reason="部分受击目标缺少当前防御数据。",
                                   unresolvedTargets=unresolved)
        self.rdps.update(self.rdpsStatus)
        self.mrdps.update(self.rdpsStatus)
        self.marginal = self.marginalStats.export(self.info, self.occDetailList, timeDps, self.rdpsStatus, self.startTime)
        self.marginal['durationMs'] = self.finalTime - self.startTime

        # print("[ohps]", self.ohps)

    def recordDeath(self, event):
        self.checkRemoveBuff(event.time)
        counter = self.boostCounter.get(event.id)
        if counter is not None:
            for instance, boost in list(counter.boost.items()):
                effect = boost.get("id")
                if effect in TRACKED_GROUPS:
                    counter.removeBoost(effect, event.time, instance=instance)
                    self.playerBoostRemove.pop((event.id, instance), None)

    def recordBuff(self, event):
        '''
        记录buff事件.
        '''
        # if "左旋右转" in self.info.getSkillName(event.full_id):
        # if event.id == "23543":
        #     print("[NameBuff]", event.time, event.id, event.caster, event.target, event.full_id, event.stack)

        if self.timing is not None:
            self.timing.buff(event)
        self.checkRemoveBuff(event.time)
        full_id = event.full_id.strip('"')
        active = event.stack != 0
        active = active and getattr(event, "isValid", True) and event.delete not in (True, "true", "1", 1)
        # Keep raw stacks available to boss timelines. Only the current
        # profile's numeric accounting consumes the instance validity flag.
        inactiveInstance = not getattr(event, 'isValid', True)
        instance = getattr(event, "instanceID", None)
        instanceKey = (full_id, "slot", str(instance)) if instance is not None else (full_id, "source", event.caster)
        # Runtime buff rows in the current client have exact levels only.
        # UI names at level zero do not authorize a numeric-effect fallback.
        isMeihuaShield = event.id == '9334' and event.level in (1, 2, 3, 4)

        # 记录一些单独的buff
        if isMeihuaShield and event.target in self.boostCounter and active:  # 记录梅花三弄的来源
            self.shieldDict[event.target] = event.caster
            self.boostCounter[event.target].setSpecificSkill("mhsn", event.caster)
            # 检查庄周梦效果，用独立的方式判定
            # 这里是因为笙簧刷新会有盾的真空期，但是庄周梦在游戏里做了特殊判定，因此这里也要做特殊判定
            # 群侠万变版本庄周梦逻辑修改，这里暂时关闭
            # if event.level in [2, 4]:
            #     effect_id = "2,23543,1"
            #     boostValue = self.boostDict[effect_id]
            #     source = event.caster
            #     self.boostCounter[event.target].addBoost(effect_id, boostValue, source, event.stack, event.time)
                # print("[AddShield]", self.boostCounter[event.target].boost)

        # if event.id == "9334" and event.target not in self.boostCounter:  # 记录梅花三弄的来源
        #     print("[ShieldTest]", event.id, event.target, self.info.getName(event.target))

        if event.id == '20854' and active and (event.target in self.boostCounter):
            # Current JCL records the actual provider per recipient. Another
            # player's cast must not steal an already active PiaoHuang buff.
            self.zyhrDict[event.target] = event.caster
            self.boostCounter[event.target].setSpecificSkill("zyhr", event.caster)

        if event.id == "23107":
            if event.caster != event.target:
                self.hlsjCaster = event.caster
            elif event.caster != self.hlsjCaster:
                event.caster = self.hlsjCaster  # 对号令三军不准确的情况进行强制修正

        # 记录化解buff
        if (full_id in self.absorbDict or isMeihuaShield) and event.target in self.absorbBuff:
            if active:
                record = [event.caster, event.time]
                record.append(full_id)
                self.absorbBuff[event.target][instanceKey] = record
                if instanceKey in self.buffRemove[event.target]:
                    del self.buffRemove[event.target][instanceKey]
                    self.updateRemoveTime()

                # print("[GetAbsorbBuff]", event.id, event.time, event.target, event.caster)
            elif instanceKey in self.absorbBuff[event.target]:
                # 进行延迟移除
                if inactiveInstance:
                    self.absorbBuff[event.target].pop(instanceKey, None)
                    self.buffRemove[event.target].pop(instanceKey, None)
                    self.updateRemoveTime()
                elif event.id != "9334":
                    self.buffRemove[event.target][instanceKey] = {"time": event.time + 50}
                    self.updateRemoveTime()
                else:  # 盾有更长的黏着时间
                    self.buffRemove[event.target][instanceKey] = {"time": event.time + 500}
                    self.updateRemoveTime()
                # del self.absorbBuff[event.target][full_id]
                # print("[DelAbsorbBuff]", event.id, event.time, event.target, event.caster)

        # 记录减伤buff
        if full_id in self.resistDict and event.target in self.resistBuff:
            # 33086 is shared by many skills and can coexist. A removal
            # must remove only its own slot, not every copy at that level.
            resistKey = instanceKey
            resistValue = self.resistDict[full_id]
            if active:
                # Only legacy Meihua parent buffs have that special source
                # correction. 33086 also represents Chun Ni, Tian Di, etc.
                if event.id in ["9336", "9337"] and self.shieldDict.get(event.target, "0") != "0":
                    event.caster = self.shieldDict[event.target]
                if event.id == "8424":
                    event.caster = event.target
                resistValue = {school: value * event.stack for school, value in resistValue.items()}
                record = [event.caster, event.time, resistValue]
                record.append(full_id)
                self.resistBuff[event.target][resistKey] = record
                if resistKey in self.buffRemove[event.target]:
                    del self.buffRemove[event.target][resistKey]
            elif inactiveInstance:
                # Invalidated (for example superseded) buffs still have a
                # stack. Their numerical effects stop immediately.
                self.resistBuff[event.target].pop(resistKey, None)
                self.buffRemove[event.target].pop(resistKey, None)
                self.updateRemoveTime()
            elif resistKey in self.resistBuff[event.target]:
                # 进行延迟移除
                self.buffRemove[event.target][resistKey] = {"time": event.time + 50}
                self.removeTime = min(self.removeTime, event.time + 50)
                self.updateRemoveTime()
            # if event.id == "9336":
            #     print("[Buff9336]", event.time, event.id, event.stack)

        # 记录增益buff
        if full_id in self.boostDict and event.target in self.boostCounter:
            skipFlag = False
            effect_id = full_id
            boostValue = self.boostDict[effect_id]
            source = event.caster
            if event.caster not in self.rdpsCast:
                source = event.target
            if (effect_id == "2,20938,1" and event.caster not in self.rdpsCast
                    and self.zxyzCaster in self.rdpsCast):
                # Current JCL identifies the provider on each buff instance.
                # BUFF_UPDATE can precede the first 6251 event: overwriting a
                # valid caster with the initial "0" silently drops its rDPS.
                # Keep the cast-based fallback only for a missing provider.
                source = self.zxyzCaster
            if effect_id in ["2,26820,1", "2,26821,1", "2,27541,1"]:  # 一些环境buff
                source = "*环境增益"
            # 不考虑战斗中的常驻buff
            if event.id in ["362", "673"]:  # 雷、袖气
                skipFlag = True
                # source = event.target
            # 阵眼特殊判定
            if event.id in self.zhenyanExclude:
                source = "*阵眼增益"
                zhenyanName = "%s阵" % self.zhenyanExclude[event.id]
                self.rdpsCast["*阵眼增益"].addNote(full_id, zhenyanName)
                self.mrdpsCast["*阵眼增益"].addNote(full_id, zhenyanName)
                self.rdpsCast[event.target].addNote(full_id, zhenyanName)
                self.mrdpsCast[event.target].addNote(full_id, zhenyanName)
            elif event.id in ZHENYAN_DICT:
                skipFlag = True
            if not skipFlag:
                instance = instanceKey
                expiryKey = (event.target, instance)
                if effect_id in TRACKED_GROUPS:
                    counter = self.boostCounter[event.target]
                    if active:
                        # All catalogued auras are globally exclusive within their
                        # native buff group. The new effective slot can arrive
                        # before the old slot's deletion, even from the same caster.
                        group = (effect_id, EXCLUSIVE_OPENINGS.get(effect_id, effect_id))
                        for old, boost in list(counter.boost.items()):
                            if old != instance and boost.get('id') in group:
                                counter.removeBoost(boost['id'], event.time, instance=old)
                                self.playerBoostRemove.pop((event.target, old), None)
                    else:
                        openingInstance = (effect_id, 'opening')
                        openingKey = (event.target, openingInstance)
                        pending = self.playerBoostRemove.get(openingKey)
                        if pending is not None:
                            opening = pending['opening']
                            sameSlot = opening.slot is not None and opening.slot == getattr(event, 'instanceID', None)
                            removed = event.stack == 0 or event.delete in (True, "true", "1", 1)
                            if sameSlot or (source == opening.source and opening.slot is None and removed):
                                counter.removeBoost(effect_id, event.time, instance=openingInstance)
                                del self.playerBoostRemove[openingKey]
                if active:
                    self.boostCounter[event.target].addBoost(effect_id, boostValue, source, event.stack, event.time, instance=instance)
                    frame, end = getattr(event, 'frame', 0), getattr(event, 'end', 0)
                    if end > frame:
                        expires = event.time + (end - frame) * 62.5
                        self.playerBoostRemove[expiryKey] = {'time': expires, 'id': effect_id}
                        self.removeTime = min(self.removeTime, expires)
                    else:
                        self.playerBoostRemove.pop(expiryKey, None)
                else:
                    self.boostCounter[event.target].removeBoost(effect_id, event.time, instance=instance)
                    self.playerBoostRemove.pop(expiryKey, None)
            
        # 记录一部分buff的出现情况，尝试用这些buff反推玩家流派
        if event.id in ["9889"]:
            self.buffAppearCounter[event.target]["9889"] = 1

    def updateRemoveTime(self):
        '''
        更新最近的移除时间，一般在移除事项变化时调用.
        '''
        earliestTime = 9999999999
        for target in self.buffRemove:
            for id in self.buffRemove[target]:
                if self.buffRemove[target][id]["time"] < earliestTime:
                    earliestTime = self.buffRemove[target][id]["time"]
        for boost in self.boostRemove:
            if self.boostRemove[boost]["time"] < earliestTime:
                earliestTime = self.boostRemove[boost]["time"]
        for pending in self.playerBoostRemove.values():
            earliestTime = min(earliestTime, pending['time'])
        self.removeTime = earliestTime
        # print("[Update111]Update", self.removeTime)

    def checkRemoveBuff(self, time):
        '''
        在事件开始前将待移除列表的buff尝试移除的方法.
        params:
        - time: 本次事件的时间.
        '''
        if time < self.removeTime:
            return
        expired = [(key, pending) for key, pending in self.playerBoostRemove.items() if pending['time'] <= time]
        for key, pending in sorted(expired, key=lambda item: item[1]['time']):
            target, instance = key
            self.boostCounter[target].removeBoost(pending['id'], pending['time'], instance=instance)
            del self.playerBoostRemove[key]

        # print("[Remove]Try removing...", self.removeTime, time)
        # print("[Before]")
        # print(self.buffRemove)
        # print(self.boostRemove)

        for target in self.buffRemove:
            toRemove = []
            for id in self.buffRemove[target]:
                if self.buffRemove[target][id]["time"] <= time:
                    # 执行移除
                    toRemove.append(id)
            #         print("[id]", id)
            # print("[toRemove]", toRemove)
            for id in toRemove:
                if id in self.absorbBuff[target]:
                    del self.absorbBuff[target][id]
                    # if id in ["2,9334,2", "2,9334,4"]:
                    #     self.boostCounter[target].removeBoost("2,23543,1", time)
                if id in self.resistBuff[target]:
                    del self.resistBuff[target][id]
                del self.buffRemove[target][id]

        # A refresh can move the first inserted source's expiry past another
        # source. Settle in expiry order so canonical coverage stays ordered
        # even when the next event occurs after several copies have expired.
        toRemove = sorted((key for key, pending in self.boostRemove.items()
                           if pending["time"] <= time),
                          key=lambda key: self.boostRemove[key]["time"])
        for key in toRemove:
            pending = self.boostRemove[key]
            for player in self.boostCounter:
                self.boostCounter[player].removeTargetBoost(pending["target"], pending["boost"],
                    pending["time"] if "instance" in pending else time,
                    instance=pending.get("instance"))
        for key in toRemove:
            del self.boostRemove[key]

        self.updateRemoveTime()

        # print("[After]")
        # print(self.buffRemove)
        # print(self.boostRemove)

    def hasLidiTalent(self, caster):
        # 洗髓经第六层第四项为立地成佛。缺失或不可读的该层按常用选择推定。
        player = self.info.player[caster]
        talents = getattr(player, "qx", None)
        slot = talents.get("6") if isinstance(talents, dict) else None
        if not isinstance(slot, dict):
            return True
        talent_id = str(slot.get("2", ""))
        xinfa = getattr(player, "qxXinfa", "10002")
        if xinfa == "10002":
            return not talent_id.isdecimal() or talent_id in ("0", "17750")
        # 未标心法的快照中，明心和不畏为洗髓独有。两心法均有狮啸，洗髓选项为三。
        if xinfa in ("", "0"):
            if talent_id == "18623":
                return str(slot.get("1")) != "3"
            return talent_id not in ("5933", "17745")
        return True

    def addSourceTargetBoost(self, event, effect_id, duration):
        """Infer an Exclude=0 NPC debuff from its triggering skill.

        NPC buff changes are absent from the checked JCL samples. A repeated cast refreshes only
        this caster's copy; other casters and targets retain their own expiry.
        Key by buff ID rather than level so one caster's level change replaces
        their previous effect without touching another caster's effect.
        """
        instance = (effect_id.split(",")[1], "source", event.caster)
        for counter in self.boostCounter.values():
            counter.addTargetBoost(event.target, effect_id, self.boostDict[effect_id],
                                   event.caster, 1, event.time, instance=instance)
        self.boostRemove[(event.target, instance)] = {
            "time": event.time + duration, "target": event.target,
            "boost": effect_id, "instance": instance}
        self.updateRemoveTime()

    def recordPanelHeal(self, event):
        """面板独立使用整份 JCL 内的实际治疗，不受首领裁剪或治疗排除时间影响。"""
        if event.effect == 7 or event.caster not in self.hpsCast or event.heal <= 0 or event.healEff == 0:
            return
        self.hpsCast[event.caster].record(event.target, event.full_id, event.healEff)
        self.healingIntervalRecorder.add("hps", event.time, event.caster, event.healEff)

    def recordSkill(self, event):
        '''
        记录技能事件.
        '''

        if self.recountCredits is not None:
            self.recountCredits.observe(event)
        self.recordPanelHeal(event)
        if self.timing is not None:
            transfer = self.timing.skill(event, event.id in self.penetrationID)
            if transfer:
                host, skill, amount, paid = transfer
                self.ohpsCast[event.caster].record(host, skill, amount)
                self.rhpsRecorder.record(event.caster, host, amount, paid, skill, self.hpStatus[host]["status"])
        self.checkRemoveBuff(event.time)
        # 一些全局事件
        if event.id == "27674":  # 是否是逐云寒蕊
            self.zyhrCaster = event.caster
            for player, counter in self.boostCounter.items():
                active = any(value.get('id', key) == '2,20854,1' for key, value in counter.boost.items())
                if not active:
                    # The first proc can precede its BUFF_UPDATE by a few
                    # frames. Use the cast only while no live source exists.
                    self.zyhrDict[player] = event.caster
                    counter.setSpecificSkill('zyhr', event.caster)

        if event.id == "6251":  # 左旋右转记录
            self.zxyzCaster = event.caster

        # 判断施放者需不需要更新*阵眼增益
        if event.caster in self.zhenyanInfer:
            minus, plus = self.zhenyanInfer[event.caster].scan(event.time)
            if minus != "0":
                full_id = "2,%s,%d" % (minus, ZHENYAN_DICT[minus][5])
                self.boostCounter[event.caster].removeBoost(full_id, event.time)
            if plus != "0":
                full_id = "2,%s,%d" % (plus, ZHENYAN_DICT[plus][5])
                boostValue = self.boostDict[full_id]
                self.boostCounter[event.caster].addBoost(full_id, boostValue, "*阵眼增益", 1, event.time)
                zhenyanName = "%s阵" % ZHENYAN_DICT[plus][0]
                self.rdpsCast["*阵眼增益"].addNote(full_id, zhenyanName)
                self.mrdpsCast["*阵眼增益"].addNote(full_id, zhenyanName)
                self.rdpsCast[event.caster].addNote(full_id, zhenyanName)
                self.mrdpsCast[event.caster].addNote(full_id, zhenyanName)

        # 先判断是否进入了无效区间或关键区间
        while self.excludePosDps < len(self.badPeriodDpsLog) and event.time > self.badPeriodDpsLog[self.excludePosDps][0]:
            self.excludeStatusDps = self.badPeriodDpsLog[self.excludePosDps][1]
            self.excludePosDps += 1
        while self.excludePosHealer < len(self.badPeriodHealerLog) and event.time > self.badPeriodHealerLog[self.excludePosHealer][0]:
            self.excludeStatusHealer = self.badPeriodHealerLog[self.excludePosHealer][1]
            self.excludePosHealer += 1
        if event.target not in self.hpStatus:
            self.hpStatus[event.target] = {"damage": 0, "healNotFull": 0, "healFull": 0, "estimateHP": 0, "status": 0,
                                           "fullTime": 0}

        # 先检验是否有需要移除的buff
        self.checkRemoveBuff(event.time)

        if (event.heal > 0 and event.effect != 7 and event.caster in self.ohpsCast
                and not self.excludeStatusHealer and canonicalSkillId(event.full_id) != "1,23951,70"):
            self.ohpsCast[event.caster].record(event.target, event.full_id, event.heal)
            self.rhpsRecorder.record(event.caster, event.target, event.heal, event.healEff,
                                     event.full_id, self.hpStatus[event.target]["status"])
        # 根据治疗事件更新血量状态
        if event.heal > 0 and event.target in self.hpStatus:
            if event.heal == event.healEff:
                self.hpStatus[event.target]["healNotFull"] = event.time
                if self.hpStatus[event.target]["status"] != 1:
                    self.hpStatus[event.target]["status"] = 2  # 非伤害导致的不满血
            else:
                self.hpStatus[event.target]["healFull"] = event.time
                if self.hpStatus[event.target]["status"] in [1, 2]:
                    self.hpStatus[event.target]["status"] = 3  # 满血后的缓冲期
                    self.hpStatus[event.target]["fullTime"] = event.time

            if self.hpStatus[event.target]["status"] == 3 and event.time - self.hpStatus[event.target]["fullTime"] > 5000:  # 缓冲期阈值
                self.hpStatus[event.target]["fullTime"] = 0
                self.hpStatus[event.target]["status"] = 0  # 满血期
                self.rhpsRecorder.popTarget(event.target, self.rhpsCast)  # rHPS结算
                # if event.target in self.info.player:
                #     print("[PopTarget]", event.time, event.target, self.info.player[event.target].name)

            self.hpStatus[event.target]["estimateHP"] += event.heal
            if self.hpStatus[event.target]["estimateHP"] > 0:
                self.hpStatus[event.target]["estimateHP"] = 0
                self.hpStatus[event.target]["healFull"] = event.time

        # 根据伤害事件更新血量状态
        if event.damage > 0 and event.target in self.hpStatus:
            self.hpStatus[event.target]["damage"] = event.time
            self.hpStatus[event.target]["estimateHP"] -= event.damage
            self.hpStatus[event.target]["status"] = 1  # 已受伤


        # 来源于化解的aps
        absorb = int(event.fullResult.get("9", 0))
        if absorb > 0 and event.target in self.absorbBuff:
            # print("[RawAbsorb]", event.time, event.target, absorb)

            # 根据化解更新血量状态
            if self.hpStatus[event.target]["status"] == 0:  # 满血状态产生化解
                self.hpStatus[event.target]["status"] = 3
                self.hpStatus[event.target]["fullTime"] = event.time
                self.hpStatus[event.target]["healFull"] = event.time

            # 目前只记录一个化解的buff，如果单次击破了某个化解盾导致有两个buff都参与了化解，那么其实无法统计到具体的化解量
            if not self.excludeStatusHealer:
                calcBuff = ["0", "0", 0]
                for key in self.absorbBuff[event.target]:
                    res = self.absorbBuff[event.target][key]
                    effectID = res[2]
                    if res[0] not in self.rhpsCast:
                        continue
                    if calcBuff[1] == "0" or "9334" in calcBuff[0] or ("9334" not in effectID and res[1] > calcBuff[2]):
                        calcBuff = [effectID, res[0], res[1]]
                # TODO 2,2542,1 这种npc来源的buff也可以统计一下，但是现在占比不高先无限期延期吧
                if calcBuff[1] != "0":
                    # 记录化解
                    # print("[复盘aHPS]", self.info.getSkillName(calcBuff[0]), event.time, event.target, absorb, calcBuff[0])
                    self.rhpsRecorder.record(calcBuff[1], event.target, absorb, absorb, "1," + calcBuff[0],
                                             self.hpStatus[event.target]["status"])

        # 来自于减伤的aps
        sumDamage = event.damage + absorb
        if sumDamage > 0 and event.target in self.resistBuff and not self.excludeStatusHealer and event.id not in self.penetrationID:
            # print("[Damage]", event.time, event.target, sumDamage)
            # 考虑所有减伤，如果减伤之和大于100%，则不做统计，这种情况一般不可能发生.
            resisted = getResistedAmounts(event.fullResult, self.resistBuff[event.target], event.damage, absorb)
            for key, damageResist in resisted.items():
                res = self.resistBuff[event.target][key]
                effectID = res[3]
                source = "*团队增益" if effectID == "2,2573,1" else res[0]
                if source in self.rhpsCast and damageResist < 1000000:
                    self.rhpsRecorder.record(source, event.target, damageResist, damageResist, "2," + effectID,
                                             self.hpStatus[event.target]["status"])

        # 从吸血推测HPS
        xixue = int(event.fullResult.get("7", 0))
        if xixue > 0 and event.caster in self.ohpsCast and not self.excludeStatusHealer:
            # print("[Xixue]", event.time, event.caster, xixue)
            self.ohpsCast[event.caster].record(event.caster, "3," + event.full_id, xixue)
            # if self.hpStatus[event.caster]["damage"] > self.hpStatus[event.caster]["healFull"] or \
            #   self.hpStatus[event.caster]["healNotFull"] > self.hpStatus[event.caster]["healFull"]:
            if self.hpStatus[event.caster]["status"] in [1, 2]:
                self.rhpsRecorder.record(event.caster, event.caster, xixue, xixue, "3," + event.full_id,
                                         self.hpStatus[event.caster]["status"])

            self.hpStatus[event.caster]["estimateHP"] += xixue
            if self.hpStatus[event.caster]["estimateHP"] > 0:
                self.hpStatus[event.caster]["estimateHP"] = 0
                self.hpStatus[event.caster]["healFull"] = event.time

        # if self.info.getSkillName(event.full_id) == "盾飞":
        #     print("[Dunfei]", event.full_id, event.caster, self.info.getName(event.caster), event.time, event.damageEff)

        # 记录主动增益技能
        if event.id in ["3980"]:  # 戒火斩
            # print("[YishangDetect]", event.time, event.id, event.caster, self.info.getName(event.caster))
            for player in self.boostCounter:
                # if event.target in self.boostCounter[player].targetBoost and "2,23305,1" in self.boostCounter[player].targetBoost[event.target]:
                #     continue  # 在有秋肃时跳过结算
                effect_id = "2,4058,1"
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, event.caster, 1, event.time)
                self.boostRemove[effect_id + event.target] = {"time": event.time + 15000, "target": event.target, "boost": effect_id}
                self.updateRemoveTime()
        # elif event.id in ["180"] and self.occDetailList.get(event.caster, "") == "2h":  # 秋肃
        #     # print("[YishangDetect]", event.time, event.id, event.caster, self.info.getName(event.caster))
        #     for player in self.boostCounter:
        #         if event.target in self.boostCounter[player].targetBoost and "2,4058,1" in self.boostCounter[player].targetBoost[event.target]:
        #             self.boostCounter[player].removeTargetBoost(event.target, "2,4058,1", event.time)  # 在有戒火斩时移除
        #         effect_id = "2,23305,1"
        #         boostValue = self.boostDict[effect_id]
        #         self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, event.caster, 1, event.time)
        #         self.boostRemove[effect_id + event.target] = {"time": event.time + 40000, "target": event.target, "boost": effect_id}
        #         self.updateRemoveTime()
        elif event.id in ["403"] and self.occDetailList.get(event.caster, "") == "3d":  # 傲血破风
            #print("[YishangDetect1]", event.time, event.id, event.caster, self.info.getName(event.caster))
            for player in self.boostCounter:
                if event.target in self.boostCounter[player].targetBoost and "2,12717,30" in self.boostCounter[player].targetBoost[event.target]:
                    continue  # 在有高等级时跳过结算
                effect_id = "2,661,30"
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, "*低等级增益", 1, event.time)
                self.boostRemove[effect_id + event.target] = {"time": event.time + 14000, "target": event.target, "boost": effect_id}
                self.updateRemoveTime()
        elif event.id in ["403"] and self.occDetailList.get(event.caster, "") == "3t":  # 铁牢破风
            #print("[YishangDetect2]", event.time, event.id, event.caster, self.info.getName(event.caster))
            for player in self.boostCounter:
                if event.target in self.boostCounter[player].targetBoost and "2,661,30" in self.boostCounter[player].targetBoost[event.target]:
                    self.boostCounter[player].removeTargetBoost(event.target, "2,661,30", event.time)  # 在有低等级时移除
                effect_id = "2,12717,30"
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, event.caster, 1, event.time)
                self.boostRemove[effect_id + event.target] = {"time": event.time + 14000, "target": event.target, "boost": effect_id}
                self.updateRemoveTime()
        elif event.id in ["13778", "24894"]:  # 乘龙箭
            #print("[YishangDetect1]", event.time, event.id, event.caster, self.info.getName(event.caster))
            source = event.caster
            if self.occDetailList.get(event.caster, "") == "10d":
                source = "*低等级增益"
            for player in self.boostCounter:
                effect_id = "2,3465,1"
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, source, 1, event.time)
                self.boostRemove[effect_id + event.target] = {"time": event.time + 10000, "target": event.target, "boost": effect_id}
                self.updateRemoveTime()
        elif event.id in ("201", "202", "203", "24883") and self.occDetailList.get(event.caster) == "1t":
            # 能读到被动额外命中（24883/1）时，普通韦陀不刷新覆盖。
            if event.id == "24883":
                triggered = event.level == 1
            else:
                triggered = event.caster not in self.lidiProcSources
            if triggered and event.scheme == 1 and event.target in self.info.npc and self.hasLidiTalent(event.caster):
                self.addSourceTargetBoost(event, "2,566,6", 20000)
        elif event.id in ["13050"]:  # 盾飞
            lvl = 1
            # Archived 13540 Lua checks 戍边 (44566/1), not specialization.
            # Formal 10009 tables retain that skill mapping; NPC buff changes
            # are unlogged, so the selected talent is our level inference.
            qixue = getattr(self.info.player.get(event.caster), "qx", {})
            if any(str(talent.get("2")) == "44566" and str(talent.get("3")) == "1"
                   for talent in qixue.values()):
                lvl = 2
            self.addSourceTargetBoost(event, "2,8248,%d" % lvl, 25000)
        elif event.id in ["100869"]:  # 戒火斩·悟
            for player in self.boostCounter:
                effect_id = "2,70188,2"  # 无界的通用伤害提高
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, event.caster, 1, event.time)
                self.boostRemove[effect_id + event.target] = {"time": event.time + 15000, "target": event.target, "boost": effect_id}
                self.updateRemoveTime()
        # elif event.id in ["3963"]:  # 烈日斩
        #     # print("[YishangDetect]", event.time, event.id, event.caster, self.info.getName(event.caster))
        #     source = event.caster
        #     if self.occDetailList.get(event.caster, "") == "10d":
        #         source = "*低等级增益"
        #     for player in self.boostCounter:
        #         effect_id = "2,4418,1"
        #         boostValue = self.boostDict[effect_id]
        #         self.boostCounter[player].addTargetBoost(event.target, effect_id, boostValue, source, 1, event.time)
        #         self.boostRemove[effect_id + event.target] = {"time": event.time + 12000, "target": event.target, "boost": effect_id}
        #         self.updateRemoveTime()

        # print("[skill]", event.damageEff, event.damageEff > 0, event.caster in self.ndpsCast, event.target in self.info.npc, not self.excludeStatusDps)
            
        # 记录DPS, 这里只记录对NPC的伤害（防止灭之类的技能被统计）
        if event.damageEff > 0 and event.caster in self.ndpsCast and event.target in self.info.npc and not self.excludeStatusDps and event.id not in ["35990", "36026", "36735", "36734"]:
            self.ndpsCast[event.caster].record(event.target, event.full_id, event.damageEff)
            # print("[DpsRecord]", event.time, event.damageEff)
            # rDPS
            if event.caster in self.boostCounter:
                counter = self.boostCounter[event.caster]
                skillName = self.info.getSkillName(event.full_id)
                rdpsRate = counter.getRateForEvent(event, skillName)
                if 'unassignedRate' in rdpsRate['self']:
                    unassigned = event.damageEff * rdpsRate['self']['unassignedRate']
                    self.rdpsUnassignedDamage += unassigned
                    if event.target in self.mainTargets and event.caster in self.mndpsCast:
                        self.mrdpsUnassignedDamage += unassigned
                counter.recordMarginalHit(self.marginalStats, event, skillName)

                # if self.info.getSkillName(event.full_id) == "破" and '2,20938,1' in rdpsRate:
                #     print("[PoZyhr]", rdpsRate, event.caster, self.info.getName(event.caster), event.damageEff)

                for key in rdpsRate:
                    # if key in ["2,10208,1", '"2,10208,1"']:
                    #     print("[rdpsRate]", rdpsRate, key)
                    #
                    # if self.info.getSkillName(key) == "毫针":
                    #     print("[Haozhen]", rdpsRate, key)

                    if key == "self":
                        owner, skill, source = event.caster, event.full_id, "自身伤害"
                    elif rdpsRate[key]["source"] in self.rdpsCast:
                        owner = rdpsRate[key]["source"]
                        skill = source = "6,%s" % rdpsRate[key].get("id", key)
                    else:
                        continue
                    amount = event.damageEff * rdpsRate[key]["rate"]
                    self.rdpsCast[owner].recordSimple(skill, amount)
                    self.rdpsCast[event.caster].recordSource(source, amount)
                    if self.recountCredits is not None:
                        self.recountCredits.record_damage(owner, skill, event.target, amount)

                if event.target in self.mainTargets and event.caster in self.mndpsCast:
                    self.mndpsCast[event.caster].record(event.target, event.full_id, event.damageEff)
                    # mrDPS
                    if event.caster in self.boostCounter:
                        for key in rdpsRate:
                            if key == "self":
                                self.mrdpsCast[event.caster].recordSimple(event.full_id, event.damageEff * rdpsRate[key]["rate"])
                                self.mrdpsCast[event.caster].recordSource("自身伤害", event.damageEff * rdpsRate[key]["rate"])
                            elif rdpsRate[key]["source"] in self.mrdpsCast:
                                keyName = "6,%s" % rdpsRate[key].get("id", key)
                                self.mrdpsCast[rdpsRate[key]["source"]].recordSimple(keyName, event.damageEff * rdpsRate[key]["rate"])
                                self.mrdpsCast[event.caster].recordSource(keyName, event.damageEff * rdpsRate[key]["rate"])


        self.recordReflection(event)

    def recordReflection(self, event):
        """Attribute a native JCL reflected result without altering its hit.

        result[5] is the already returned amount, once across damage schools.
        Its original attacker remains the NPC and defender remains the player;
        neither the player's outgoing boosts nor an inferred Buff percentage
        should be applied again. Distinct same-frame results remain distinct.
        """
        reflected = get_reflected_damage(event, self.info)
        if (reflected is None or event.target not in self.ndpsCast or self.excludeStatusDps
                or not self.startTime <= event.time <= self.finalTime):
            return
        if event in self._recordedReflectionEvents:
            return
        self._recordedReflectionEvents.add(event)
        owner, target, amount = reflected
        skill = '7,%s' % event.full_id.strip('"')
        self.ndpsCast[owner].record(target, skill, amount)
        self.marginalStats.record_hit(event.time, owner, skill, amount, {}, template=False)
        self.rdpsCast[owner].recordSimple(skill, amount)
        if self.recountCredits is not None:
            self.recountCredits.record_damage(owner, skill, target, amount)
        self.rdpsCast[owner].recordSource('自身伤害', amount)
        if target in self.mainTargets and owner in self.mndpsCast:
            self.mndpsCast[owner].record(target, skill, amount)
            self.mrdpsCast[owner].recordSimple(skill, amount)
            self.mrdpsCast[owner].recordSource('自身伤害', amount)

    def recordShout(self, event):
        '''
        记录喊话事件.
        '''
        if event.content in ['"朕没有错！是天下人负了朕！"', '"朕沒有錯！是天下人負了朕！"']:
            if self.bossYishang < 30:
                self.bossYishang += 2
            else:
                self.bossYishang += 2
            bossID = []
            for id in self.info.npc:
                if self.info.getName(id) in ["李重茂", "镜影·李重茂", "鏡影·李重茂"]:
                    bossID.append(id)
            for bossid in bossID:
                for player in self.info.player:
                    effect_id = "2,24973,1"
                    boostValue = self.boostDict[effect_id]
                    self.boostCounter[player].addTargetBoost(bossid, effect_id, boostValue, "*环境增益", self.bossYishang, event.time)
        if event.content in ['"可恶，偏偏在这个时候..."', '"可惡，偏偏在這個時候..."']:
            bossID = []
            for id in self.info.npc:
                if self.info.getName(id) in ["和正"]:
                    bossID.append(id)
            for bossid in bossID:
                effect_id = "2,25715,1"
                boostValue = self.boostDict[effect_id]
                for player in self.info.player:
                    self.boostCounter[player].addTargetBoost(bossid, effect_id, boostValue, "*环境增益", 1, event.time)
                self.boostRemove[effect_id + bossid] = {"time": event.time + 20000, "target": bossid, "boost": effect_id}
        if event.content in ['"可恶...这是怎么了？"', '"可惡… 這是怎麼了？"']:
            bossID = []
            for id in self.info.npc:
                if self.info.getName(id) in ["岑伤", "岑傷"]:
                    bossID.append(id)
            for bossid in bossID:
                effect_id = "2,26734,1"
                boostValue = self.boostDict[effect_id]
                for player in self.info.player:
                    self.boostCounter[player].addTargetBoost(bossid, effect_id, boostValue, "*环境增益", 1, event.time)
                self.boostRemove[effect_id + bossid] = {"time": event.time + 40000, "target": bossid, "boost": effect_id}

    def __init__(self, info, bh, occDetailList, zhenyanInfer, stunCounter, boostPredict, baseAttribDict, boss=None,
                 custom_thps=None, healing_bounds=None, panel_bounds=None, shield_panels=None, collect_recount=False,
                 lidi_proc_sources=()):
        '''
        构造方法，需要读取角色或玩家信息。
        params:
        - info: bld读取的玩家信息.
        - bh: BOSS复盘得到的战斗记录基本信息，用于计算无效时间.
        - occDetailList: 具体心法信息.
        - zhenyanInfer: 阵眼的推测结果.
        - stunCounter: 眩晕时间计数.
        - boostPredict: 各队员开场携带的增益、层数、来源和失效时间.
        - baseAttribDict: 玩家的基础属性表. 一般是在ActorReplay中通过装备分析得到.
        - TODO 还要扩充装备表，之后应该会整理成一个全的
        '''
        self.info = info
        self.lidiProcSources = lidi_proc_sources
        self.recountCredits = RecountCredits() if collect_recount else None
        self.healingIntervalRecorder = HealingIntervalRecorder(info, bh, occDetailList, healing_bounds, panel_bounds)
        self.standard_thps = get_thps_config(info.map, boss or getattr(info, "boss", ""))
        self.swordHealingRows = {} if (boss or getattr(info, "boss", "")) == "田承嗣" and self.standard_thps else None
        self.custom_thps = custom_thps
        timing_config = self.standard_thps or custom_thps
        scorer = None
        self.thps = {"status": "unconfigured", "player": {}}
        if timing_config:
            scorer = TimingHps(timing_config["halfLifeSeconds"], timing_config["share"])
        self.gameEdition = int(getGameEditionFromTime(getIDFromMap(info.map), info.battleTime) or 0)
        # The season ID above belongs to the raid. Older raids entered after the
        # level-50 patch use the new client coefficients, too.
        healing_edition = max(161, self.gameEdition) if info.battleTime >= GAMEEDITION_RAW['161'][2][0][0] else self.gameEdition
        self.timing = JclTimingHps(scorer, info.player, bh.badPeriodHealerLog, getattr(info, "summonOwners", {}),
                                   healing_edition, healing_bounds[0] if healing_bounds else None)
        self.timing.shield_panels = (shield_panels if shield_panels is not None else {
            player: calculate_attributes(base["_raw"], occDetailList[player])
            for player, base in baseAttribDict.items()
            if base and base.get("_raw") and not base.get("_estimated") and player in occDetailList
        })
        self.marginalStats = MarginalStats()
        self.isCangsheng = True  # Current runtime profile; retained for result consumers.
        self.boostDict = Name.BOOST_DICT
        self.absorbDict = Name.ABSORB_DICT
        self.resistDict = self.timing.resist_profiles
        self.therapyDict = Name.THERAPY_DICT
        if info.battleTime >= EQUIPMENT_10090:
            # 神兵·无双 uses the observed stack count. Level 17 stays at 15.
            self.boostDict = self.boostDict.copy()
            for level, strain in enumerate((57, 64, 72, 77, 84), start=18):
                self.boostDict[f'2,29608,{level}'] = {'atStrainBase': strain}
            self.boostDict['2,29608,28'] = {'atStrainBase': 52}  # 游刃·无双，事件 3237
        if info.battleTime >= LUOYANG_FIRST_NERF:
            # 10121 changed the 1280 healer belt and rings. Only consume actual Buff
            # events and leave the shared tables untouched for older replays.
            self.therapyDict = self.therapyDict.copy()
            self.boostDict['2,30945,4'] = {'atAllTypeCriticalStrike': 1142,
                                           'atAllTypeCriticalDamagePowerBase': 280}
            for level, value in ((7, 63), (8, 126), (9, 63), (10, 126)):
                key = f'2,30949,{level}'
                self.boostDict[key] = {'atAllTypeCriticalDamagePowerBase': value}
                self.therapyDict.pop(key, None)
        self.rdpsStatus = {"status": "supported", "gameEdition": CURRENT_GAME_EDITION}
        self.targetProfiles = get_target_profiles(info)
        estimated = {player: value["_estimated"] for player, value in baseAttribDict.items()
                     if value is not None and value.get("_estimated")}
        warnings = sorted({warning for value in baseAttribDict.values() if value is not None
                           for warning in value.get('_warnings', [])})
        effects = sorted({warning for value in baseAttribDict.values() if value is not None
                          for warning in value.get('_unmodeledEffects', [])}
                         | {warning for warning in warnings if is_unmodeled_effect_warning(warning)})
        invalid = [warning for warning in warnings if not is_unmodeled_effect_warning(warning)]
        missing = any(value is None for value in baseAttribDict.values())
        self.rdpsStatus['staticAttributes'] = ('partial' if missing or invalid else
                                             'estimated' if estimated else 'available')
        if effects:
            self.rdpsStatus['unmodeledEffects'] = effects
        if invalid:
            self.rdpsStatus['unparsedAttributes'] = invalid
        if not self.targetProfiles:
            self.rdpsStatus['targetProfileUnavailable'] = True
        if estimated:
            self.rdpsStatus.update(status="estimated", estimatedPlayers=estimated,
                warning=EQUIPMENT_FALLBACK_WARNING, reason=EQUIPMENT_FALLBACK_WARNING)
        if not self.targetProfiles or missing or invalid:
            self.rdpsStatus.update(status="incomplete", reason="部分玩家装备或当前地图首领属性缺少验证数据。")
        elif effects:
            self.rdpsStatus.update(status="incomplete", reason="部分装备特效尚未核验，rDPS按已知模型计算，数值与本场排序仅供参考。")
        self.occDetailList = occDetailList

        self.hpsCast = {}
        self.ohpsCast = {}
        self.rhpsCast = {}
        self.absorbBuff = {}
        self.resistBuff = {}
        self.buffRemove = {}  # buff延迟删除
        self.rhpsRecorder = RHpsRecorder(info, self.recountCredits)
        self.hpStatus = {}
        self.boostRemove = {}
        self.playerBoostRemove = {}
        self.removeTime = 9999999999  # 下一次移除事件的时间
        
        self.ndpsCast = {}
        self.rdpsCast = {}
        self.rdpsUnassignedDamage = 0.0
        self.mrdpsUnassignedDamage = 0.0
        self.mndpsCast = {}
        self.mrdpsCast = {}
        self.boostCounter = {}

        self.shieldDict = {}  # 梅花三弄记录
        self.zyhrDict = {}  # 逐云寒蕊记录
        self.zyhrCaster = "0"
        self.zxyzCaster = "0"  # 左旋右转
        self.hlsjCaster = "0"  # 号令三军施放者暂存
        # TODO 这里直接做一个通用逻辑

        # 无效时间相关
        self.badPeriodDpsLog = bh.badPeriodDpsLog
        self.badPeriodHealerLog = bh.badPeriodHealerLog
        self.excludePosDps = 0
        self.excludeStatusDps = 0
        self._recordedReflectionEvents = weakref.WeakSet()
        self.excludePosHealer = 0
        self.excludeStatusHealer = 0

        # 等效治疗相关

        # dps相关
        self.mainTargets = bh.mainTargets
        self.zhenyanInfer = zhenyanInfer
        for player in self.zhenyanInfer:
            self.zhenyanInfer[player].initScan()
        self.zhenyanExclude = {}  # 需要单独计算的*阵眼增益，并记录阵法名
        for baseid in ZHENYAN_DICT:
            for symbolid in ZHENYAN_DICT[baseid][2]:
                self.zhenyanExclude[symbolid] = ZHENYAN_DICT[baseid][0]
            for symbolid in ZHENYAN_DICT[baseid][3]:
                self.zhenyanExclude[symbolid] = ZHENYAN_DICT[baseid][0]
            for symbolid in ZHENYAN_DICT[baseid][4]:
                self.zhenyanExclude[symbolid] = ZHENYAN_DICT[baseid][0]

        self.bosslvl = 53
        if "10人" in info.map:
            self.bosslvl -= 1
        elif "英雄" in info.map:
            self.bosslvl += 1

        self.startTime = bh.startTime
        self.finalTime = bh.finalTime
        self.bossYishang = 0  # 用于控制整体的BOSS易伤
        self.bossName = ""

        self.rdpsCast["*阵眼增益"] = DpsCastRecorder(1)
        self.mrdpsCast["*阵眼增益"] = DpsCastRecorder(1)
        self.rdpsCast["*低等级增益"] = DpsCastRecorder(1)
        self.mrdpsCast["*低等级增益"] = DpsCastRecorder(1)
        self.rdpsCast["*环境增益"] = DpsCastRecorder(1)
        self.mrdpsCast["*环境增益"] = DpsCastRecorder(1)
        self.rdpsCast["*团队增益"] = DpsCastRecorder(1)
        self.mrdpsCast["*团队增益"] = DpsCastRecorder(1)

        self.rhpsCast["*团队增益"] = HealCastRecorder(1)

        numTiance = 0
        numTielao = 0
        tielaoID = ""
        numQixiu = 0
        numYunchang = 0
        yunchangID = ""
        for player in info.player:
            # 统计天策和七秀的个数
            if self.occDetailList[player] in ["3", "3d", "3t"]:
                numTiance += 1
                if self.occDetailList[player] == "3t":
                    numTielao += 1
                    tielaoID = player
            if self.occDetailList[player] in ["5", "5d", "5h"]:
                numQixiu += 1
                if self.occDetailList[player] == "5h":
                    numYunchang += 1
                    yunchangID = player

        self.buffAppearCounter = {}

        for player in info.player:
            # 治疗
            self.hpsCast[player] = HealCastRecorder(1)
            self.ohpsCast[player] = HealCastRecorder(1)
            self.rhpsCast[player] = HealCastRecorder(1)
            self.absorbBuff[player] = {}
            self.resistBuff[player] = {}
            self.buffRemove[player] = {}
            self.hpStatus[player] = {"damage": 0, "healNotFull": 0, "healFull": 0, "estimateHP": 0, "status": 0, "fullTime": 0}
            # 输出
            self.ndpsCast[player] = DpsCastRecorder(1)
            self.mndpsCast[player] = DpsCastRecorder(1)
            self.rdpsCast[player] = DpsCastRecorder(1)
            self.mrdpsCast[player] = DpsCastRecorder(1)
            # 增益统计
            self.boostCounter[player] = BoostCounter(player, self.occDetailList[player], bh.startTime, bh.finalTime,
                baseAttribDict[player], lvl=self.bosslvl, targetProfiles=self.targetProfiles, marginalPlayers=info.player)
            self.shieldDict[player] = "0"
            self.zyhrDict[player] = "0"
            for effect_id, opening in boostPredict.get(player, {}).items():
                instance = (effect_id, 'opening')
                self.boostCounter[player].addBoost(effect_id, self.boostDict[effect_id], opening.source, opening.stack,
                                                   healing_bounds[0] if healing_bounds else bh.startTime, instance=instance)
                self.playerBoostRemove[player, instance] = {'time': opening.expires, 'id': effect_id, 'opening': opening}
                self.removeTime = min(self.removeTime, opening.expires)
            if numTiance > 0:
                effect_id = "2,362,8"
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addBoost(effect_id, boostValue, "*团队增益", 1, bh.startTime)
                # if numTielao == 1:
                #     self.boostCounter[player].addBoost(effect_id, boostValue, tielaoID, 1, bh.startTime)
                # else:
                #     self.boostCounter[player].addBoost(effect_id, boostValue, "*低等级增益", 1, bh.startTime)
            if numQixiu > 0:
                effect_id = "2,673,11"
                boostValue = self.boostDict[effect_id]
                self.boostCounter[player].addBoost(effect_id, boostValue, "*团队增益", 1, bh.startTime)
                # if numYunchang == 1:
                #     self.boostCounter[player].addBoost(effect_id, boostValue, yunchangID, 1, bh.startTime)
                # else:
                #     self.boostCounter[player].addBoost(effect_id, boostValue, "*低等级增益", 1, bh.startTime)
            self.buffAppearCounter[player] = {}
            
            
        for player in info.npc:
            self.hpsCast[player] = HealCastRecorder(0)
            self.ohpsCast[player] = HealCastRecorder(0)
            self.hpStatus[player] = {"damage": 0, "healNotFull": 0, "healFull": 0, "estimateHP": 0, "status": 0,
                                     "fullTime": 0}
            # 输出
            self.ndpsCast[player] = DpsCastRecorder(0)

        self.penetrationID = {"41823": 1,
                              "42003": 1,
                              "41861": 1,
                              "41899": 1,
                              "42272": 1,
                              "42856": 1,
                              "41693": 1,
                              "41694": 1,
                              "41842": 1,
                              "41713": 1,
                              "41714": 1,
                              "41716": 1,}

