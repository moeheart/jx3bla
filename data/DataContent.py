# Created by moeheart at 09/03/2021
# 复盘日志内容集合，主要包含复盘的全局数据与单条数据的通用形式，兼容jx3dat与jcl。

from equip.EquipmentFallback import REQUIRED_EQUIPMENT_SLOTS
from replayer.Name import SKILL_NAME
from tools.Names import LUOYANG_FIRST_NERF, isFutuMap
from replayer.boss.futujilu.Names import DISPLAY_NAMES

def get_reflected_damage(event, info):
    """Return (reflecting player, original NPC attacker, logged amount).

    Only the independently emitted JCL reaction result is supported. Keep the
    incoming record immutable, and never infer a returned hit from Buff stacks
    or mix it with an ordinary/effective hit from another importer.
    """
    amount = getattr(event, 'reflectionDamage', 0)
    raw = getattr(event, 'fullResult', {})
    if (getattr(event, 'resultType', None) == 1 and amount > 0
            and int(raw.get('5', 0)) == amount
            and getattr(event, 'damage', 0) == 0 and getattr(event, 'damageEff', 0) == 0
            and getattr(event, 'heal', 0) == 0 and getattr(event, 'healEff', 0) == 0
            and int(raw.get('13', 0)) == 0
            and event.caster in info.npc and event.target in info.player):
        return event.target, event.caster, amount
    return None


class SingleData():
    '''
    单条日志，包含全部形式。
    具体形式均继承自此类。
    在子类的文档中会说明具体内容的意义，来源参考：
    https://github.com/tinymins/MY/wiki/MY-Combat-Log-DS
    https://github.com/tinymins/MY/wiki/MY-Recount-Data-Structure
    https://www.jx3box.com/bbs/27776
    注意：来源均为luaTable转写的dict，下标从1开始.
    '''

    def setByJcl(self, jclItem):
        pass

    def setByJx3dat(self, jx3datItem):
        pass

    def getType(self):
        return self.dataType

    def __init__(self):
        self.dataType = "Empty"

class SingleDataBuff(SingleData):
    '''
    Buff事件，对应jx3dat-5, jcl-13
    buff事件包括：
      time: 毫秒数，对应jx3dat[3], jcl[4]
      frame: 逻辑帧，对应jx3dat[x], jcl[2]
      caster: 来源ID，对应jx3dat[5], jcl[6][10]
      target: 目标ID，对应jx3dat[6], jcl[6][1]
      id: buffID，对应jx3dat[7], jcl[6][5]
      level: buff等级，对应jx3dat[8], jcl[6][9]
      delete: 是否为消亡，对应jx3dat[10], jcl[6][2]
      stack: buff层数，对应jx3dat[11], jcl[6][6]
      end: 消亡预计的逻辑帧，对应jx3dat[12], jcl[6][7]
      cancel: 是否可以点掉，对应jx3dat[13], jcl[6][4]
      isValid: JCL 当前实例是否生效，对应jcl[6][11]；旧格式缺失时默认有效
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.time = int(item[3])
        self.frame = int(item[1])
        # JCL Buff slot identifies concurrent instances of the same ID/level.
        self.instanceID = item[5].get("3")
        self.isInitial = item[5].get("8") in (True, "true", "1", 1)
        # The plugin's BUFF_UPDATE schema calls field 11 bIsValid. An
        # inactive instance can retain nonzero stacks until it is deleted.
        self.isValid = item[5].get("11", "true") not in (False, "false", "0", 0)
        self.caster = item[5]["10"]
        self.target = item[5]["1"]
        self.id = item[5]["5"]
        self.level = int(item[5]["9"])
        self.full_id = "2,%s,%d" % (self.id, self.level)
        self.delete = item[5]["2"]
        self.stack = int(item[5]["6"])
        self.end = int(item[5]["7"])
        self.cancel = item[5]["4"]

    def setByJx3dat(self, item):
        '''
        从jx3dat形式的item获取事件信息并记录.
        params:
        - item: jx3dat形式的事件信息.
        '''
        self.time = int(item["3"])
        self.frame = int(item["1"])
        self.caster = item["5"]
        self.target = item["6"]
        self.id = item["7"]
        self.level = int(item["8"])
        self.full_id = item["9"]
        self.delete = item["10"]
        self.stack = int(item["11"])
        self.end = int(item["12"])
        self.cancel = item["13"]

    def __init__(self):
        self.dataType = "Buff"

class SingleDataSkill(SingleData):
    '''
    技能事件，对应jx3dat-1, jcl-21
    技能事件包括：
      time: 毫秒数，对应jx3dat[3], jcl[4]
      caster: 来源ID，对应jx3dat[5], jcl[6][1]
      target: 目标ID，对应jx3dat[6], jcl[6][2]
      scheme: 种类, 对应jx3dat[7], jcl[6][4]
      id: 技能ID，对应jx3dat[8], jcl[6][5]
      level: 技能等级，对应jx3dat[9], jcl[6][6]
      full_id: 完整ID，对应jx3dat[10, jcl[6][4-6]（推导）
      effect: 结果，对应jx3dat[11], jcl无内容（需要修复jx3dat逻辑）
      heal: 治疗, 对应jx3dat[12], jcl[6][9][6]
      healEff: 有效治疗, 对应jx3dat[13], jcl[6][9][14]
      damage: 伤害, 对应jx3dat[14], jcl[6][9][0-4]（推导）
      damageEff: 有效伤害, 对应jx3dat[15], jcl[6][9][13]
      fullResult: 完整结果, 对应jx3dat[16], jcl[6][9]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.timestamp = int(item[2])
        self.time = int(item[3])
        self.frame = int(item[1])
        self.caster = item[5]["1"]
        self.target = item[5]["2"]
        self.scheme = int(item[5]["4"])
        self.id = item[5]["5"]
        self.level = int(item[5]["6"])
        self.full_id = '"%d,%s,%d"'%(self.scheme, self.id, self.level)
        self.effect = 0
        self.heal = int(item[5]["9"].get("6", 0))
        self.healEff = int(item[5]["9"].get("14", 0))
        self.damage = int(item[5]["9"].get("0", 0)) + int(item[5]["9"].get("1", 0)) + \
                      int(item[5]["9"].get("2", 0)) + int(item[5]["9"].get("3", 0)) + \
                      int(item[5]["9"].get("4", 0))
        self.damageEff = int(item[5]["9"].get("13", 0))
        self.fullResult = item[5]["9"]
        # JCL 21 的独立会心标志。结果表自身的 [7] 是吸血。
        critical = item[5].get("7")
        self.isCritical = None if critical is None else critical in (True, "true", "1", 1)
        # JCL emits reflected damage as a separate resultType=1 record with
        # result[5], retaining the original attacker and defender. Keep those
        # identities and ordinary damage intact; the tracker owns attribution.
        self.resultType = int(item[5].get("3", 0))
        self.reflectionDamage = int(self.fullResult.get("5", 0))

    def setByJx3dat(self, item):
        '''
        从jx3dat形式的item获取事件信息并记录.
        params:
        - item: jx3dat形式的事件信息.
        '''
        self.timestamp = int(item["2"])
        self.time = int(item["3"])
        self.caster = item["5"]
        self.target = item["6"]
        self.scheme = int(item["7"])
        self.id = item["8"]
        self.level = int(item["9"])
        self.full_id = item["10"]
        self.effect = int(item["11"])
        self.heal = int(item["12"])
        self.healEff = int(item["13"])
        self.damage = int(item["14"])
        self.damageEff = int(item["15"])
        self.fullResult = item["16"]
        # The legacy importer has no verified equivalent discriminator.
        self.resultType = None
        self.reflectionDamage = 0

    def __init__(self):
        self.dataType = "Skill"

class SingleDataDeath(SingleData):
    '''
    重伤事件，对应jx3dat-3, jcl-28
    重伤事件包括：
      time: 毫秒数，对应jx3dat[3], jcl[4]
      id: 重伤者ID，对应jx3dat[5], jcl[6][1]
      killer: 击杀者ID，对应jx3dat[6], jcl[6][2]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.time = int(item[3])
        self.id = item[5]["1"]
        if "2" in item[5]:
            self.killer = item[5]["2"]
        else:
            self.killer = "0"

    def setByJx3dat(self, item):
        '''
        从jx3dat形式的item获取事件信息并记录.
        params:
        - item: jx3dat形式的事件信息.
        '''
        self.time = int(item["3"])
        self.id = item["5"]
        self.killer = item["6"]

    def __init__(self):
        self.dataType = "Death"

class SingleDataShout(SingleData):
    '''
    喊话事件，对应jx3dat-8, jcl-14
    喊话事件包括：
      time: 毫秒数，对应jx3dat[3], jcl[4]
      content: 喊话内容, 对应jx3dat[5], jcl[6][1]
      id: 喊话者ID, 对应jx3dat[6], jcl[6][2]
      name: 喊话者名字, 对应jx3dat[7], jcl[6][4]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        # print("[JclDebug]", item)
        self.time = int(item[3])
        if "1" in item[5]:
            self.content = item[5]["1"]
        else:
            self.content = ""
        self.id = item[5]["2"]
        self.name = item[5]["4"]

    def setByJx3dat(self, item):
        '''
        从jx3dat形式的item获取事件信息并记录.
        params:
        - item: jx3dat形式的事件信息.
        '''
        # print("[DataShout]", item)
        self.time = int(item["3"])
        self.content = item["5"]
        self.id = item["6"]
        self.name = item["7"]

    def __init__(self):
        self.dataType = "Shout"

class SingleDataSystem(SingleData):
    """JCL type 18 local/system messages, distinct from NPC/player Shout."""

    def setByJcl(self, item):
        self.time = int(item[3])
        self.content = item[5].get("1", "").strip('"')
        self.channel = item[5].get("2", "").strip('"')

    def __init__(self):
        self.dataType = "System"


class SingleDataBattle(SingleData):
    '''
    战斗状态变化事件，对应jx3dat-10, jcl-5/9
    战斗状态变化事件包括：
      time: 毫秒数，对应jx3dat[3], jcl[4]
      id: ID, 对应jx3dat[6], jcl[6][1]
      fight: 是否为进战, 对应jx3dat[7], jcl[6][2]
      hp: 当前气血, 对应jx3dat[10], jcl[6][3]
      hpMax: 气血上限, 对应jx3dat[11], jcl[6][4]
      mp: 当前内力, 对应jx3dat[12], jcl[6][5]
      mpMax: 内力上限, 对应jx3dat[13], jcl[6][6]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.time = int(item[3])
        self.id = item[5]["1"]
        self.isPlayerState = item[4] == "5"
        self.fight = item[5]["2"]
        if self.fight == "true":
            self.fight = 1
        elif self.fight == "false":
            self.fight = 0
        self.hp = int(item[5]["3"])
        self.hpMax = int(item[5]["4"])
        self.mp = int(item[5]["5"])
        self.mpMax = int(item[5]["6"])

    def setByJx3dat(self, item):
        '''
        从jx3dat形式的item获取事件信息并记录.
        params:
        - item: jx3dat形式的事件信息.
        '''
        self.time = int(item["3"])
        self.id = item["6"]
        self.fight = item["7"]
        if self.fight == "true":
            self.fight = 1
        elif self.fight == "false":
            self.fight = 0
        self.hp = int(item["10"])
        self.hpMax = int(item["11"])
        self.mp = int(item["12"])
        self.mpMax = int(item["13"])

    def __init__(self):
        self.dataType = "Battle"

class SingleDataScene(SingleData):
    '''
    进入或离开场景事件，对应jx3dat-6, jcl-2/3/6/7/10/11
    战斗状态变化事件包括：
      time: 毫秒数，对应jx3dat[3], jcl[4]
      id: ID, 对应jx3dat[7], jcl[6][1]
      enter: 是否为进入场景，1为是，0为否，对应jx3dat[5], jcl[5]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.time = int(item[3])
        self.id = item[5]["1"]
        if item[4] in ["2", "6", "10"]:
            self.enter = 1
        else:
            self.enter = 0

    def setByJx3dat(self, item):
        '''
        从jx3dat形式的item获取事件信息并记录.
        params:
        - item: jx3dat形式的事件信息.
        '''
        self.time = int(item["3"])
        self.id = item["7"]
        self.enter = int(item["5"])

    def __init__(self):
        self.dataType = "Scene"

class SingleDataCast(SingleData):
    '''
    施放技能事件，对应jx3dat-NaN, jcl-19
    施放技能事件：
      time: 毫秒数，对应jcl[4]
      caster: 施放者ID，对应jcl[6][1]
      id: 技能ID, 对应jcl[6][2]
      level: 技能等级，对应jcl[6][3]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.time = int(item[3])
        self.frame = int(item[1])
        self.caster = item[5]["1"]
        self.id = item[5]["2"]
        self.level = int(item[5]["3"])
        self.full_id = "1,%s,%d" % (self.id, self.level)

    def setByJx3dat(self, item):
        '''
        jx3dat暂无此记录.
        '''
        pass

    def __init__(self):
        self.dataType = "Cast"

class SingleDataAlert(SingleData):
    '''
    系统警告事件，对应jx3dat-NaN, jcl-19
    系统警告事件：
      time: 毫秒数，对应jcl[4]
      type: 信息类型（MSG_NOTICE_GREEN，MSG_NOTICE_YELLOW，MSG_NOTICE_RED中的一个），对应jcl[6][1]
      content: 信息内容, 对应jcl[6][2]
    '''

    def setByJcl(self, item):
        '''
        从jcl形式的item获取事件信息并记录.
        params:
        - item: jcl形式的事件信息.
        '''
        self.time = int(item[3])
        self.type = item[5]["1"]
        if "2" in item[5]:
            self.content = item[5]["2"]
        else:
            self.content = ""

    def setByJx3dat(self, item):
        '''
        jx3dat有，但是回头再确认吧.
        '''
        pass

    def __init__(self):
        self.dataType = "Alert"

class NPCdata():
    '''
    单条NPC数据。玩家也属于特殊的NPC。
    '''

    def __init__(self):
        self.name = "未知"
        self.occ = "0"
        self.xf = "0"  # 心法
        self.equipScore = 0
        self.equip = {}
        self.qx = {}
        self.matchingEquipmentXinfa = set()
        self._scoreWithoutItems = False
        self._changedLoadout = False

    def observeOtherEquipment(self, xinfa, equipment):
        """Only a measured matching loadout authorizes reuse for another kungfu."""
        if not equipment:
            return
        selected = {row["1"]: row for row in self.equip.values()}
        other = {row["1"]: row for row in equipment.values() if isinstance(row, dict) and row.get("1")}
        fields = ("2", "3", "4", "5", "6", "7")
        for slot in selected.keys() & other.keys() & REQUIRED_EQUIPMENT_SLOTS:
            if any(key in other[slot] and selected[slot].get(key) != other[slot][key] for key in fields):
                self.matchingEquipmentXinfa.discard(xinfa)
                return
        if (REQUIRED_EQUIPMENT_SLOTS <= selected.keys() & other.keys()
                and all(all(key in other[slot] for key in fields) for slot in REQUIRED_EQUIPMENT_SLOTS)):
            self.matchingEquipmentXinfa.add(xinfa)

    def updateEquipment(self, score, equipment):
        """Complete the first combat loadout, including information reported later."""
        positive = str(score).isdigit() and int(score) > 0
        if not equipment:
            if positive and not int(self.equipScore or 0) and not self._changedLoadout:
                self.equipScore = score
                self._scoreWithoutItems = True
            return
        slots = {item["1"]: item for item in self.equip.values()}
        incoming = {item["1"]: item for item in equipment.values()
                    if isinstance(item, dict) and item.get("1") and item.get("2")
                    and item.get("3") not in (None, "", "0", 0)}
        combat = incoming.keys() & REQUIRED_EQUIPMENT_SLOTS
        changed = any((slots[k]["2"], slots[k]["3"]) != (incoming[k]["2"], incoming[k]["3"])
                      for k in combat & slots.keys())
        complete = REQUIRED_EQUIPMENT_SLOTS <= slots.keys()
        if changed and (self._scoreWithoutItems or not complete):
            # The standalone score was followed by different items.
            self.equipScore = 0
            self._scoreWithoutItems = False
        if changed and complete:
            # A late weapon swap must not change haste for the preceding fight.
            self._changedLoadout = True
            return
        if self._changedLoadout and not REQUIRED_EQUIPMENT_SLOTS <= combat:
            return
        if combat:
            self._changedLoadout = False
            if positive:
                if not int(self.equipScore or 0) or changed or self._scoreWithoutItems:
                    self.equipScore = score
                self._scoreWithoutItems = False
            elif self._scoreWithoutItems and REQUIRED_EQUIPMENT_SLOTS <= combat:
                self._scoreWithoutItems = False
        elif positive and not int(self.equipScore or 0) and not self._changedLoadout:
            self.equipScore = score
            self._scoreWithoutItems = True
        if equipment == self.equip:
            return

        for slot, item in incoming.items():
            previous = slots.get(slot, {})
            if previous.get("2") == item["2"] and previous.get("3") == item["3"]:
                combined = {**item, **previous}
                # A complete item's explicit zero is evidence (e.g. an
                # unenchanted weapon before someone applies a timed whetstone).
                # Short identity/placeholder reports can still gain modifiers.
                if not all(field in previous for field in ("4", "5", "6", "7")):
                    for field in ("4", "6", "7"):
                        if previous.get(field) in (None, "", "0", 0) and field in item:
                            combined[field] = item[field]
                    if isinstance(item.get("5"), dict):
                        combined["5"] = {**item["5"], **(previous.get("5") or {})}
                item = combined
            slots[slot] = item
        self.equip = {str(n): item for n, item in enumerate(slots.values(), 1)}

class OverallData():
    '''
    全局数据.
    全局数据包括以下信息，会根据用途更新.
      player: 角色信息，dict格式
        [key]: 角色ID，对应jx3dat多处，jcl-4[1].
        name: 角色名字符串，对应jx3dat-9, jcl-4[2].
        occ: 心法代码，对应jx3dat-10, jcl-4[4]，注意需要经过一步转换.
        equip: 装备，对应jx3dat-18, jcl-4[6].
        qx: 奇穴，jx3dat暂无，jcl-4[7].
        equipScore: 装分.
        xf: 心法.
      npc: NPC信息，dict格式.
        [key], NPCID，对应jx3dat多处，jcl-7[1].
        name: 名字字符串.
        templateID: 模板ID.
      skill: 技能名缓存，对应jx3dat-11, jcl暂无此数据（需要从解包中手动读，暂时不做实现，何必呢）
      server: 服务器，对应jx3dat-19, jcl-1[2][2].
      map: 地图（记录名称而非ID），对应jx3dat-20, jcl-文件名.
      boss: BOSS名称，对应jx3dat-文件名，jcl-文件名.
      battleTime: 战斗开始时间戳，对应jx3dat-4, jcl-1[2][3].
      sumTime: 战斗时长毫秒数，对应jx3dat-7, jcl-1[3].
    '''

    def getSkillName(self, full_id):
        '''
        根据技能ID获取技能名.
        '''
        full_id = full_id.strip('"')
        lvl0_id = ','.join(full_id.split(',')[0:2])+',0'
        if full_id in self.skill:
            return self.skill[full_id]["1"].strip('"')
        if full_id == "2,30945,4" and (getattr(self, "battleTime", 0) or 0) >= LUOYANG_FIRST_NERF:
            return "愈·会心"
        if lvl0_id in DISPLAY_NAMES and isFutuMap(getattr(self, "map", None)):
            return DISPLAY_NAMES[lvl0_id]
        return SKILL_NAME.get(full_id, SKILL_NAME.get(lvl0_id, full_id))

    def getOcc(self, key):
        '''
        根据玩家或NPC的ID获取心法，防止player和npc类中不存在的问题.
        '''
        if key in self.player:
            return self.player[key].occ
        else:
            return "0"

    def getName(self, key):
        '''
        根据玩家或NPC的ID获取名字，防止player和npc类中不存在的问题.
        '''
        if key in self.player:
            return self.player[key].name
        elif key in self.npc:
            return self.npc[key].name
        else:
            return key

    def addPlayer(self, key, name, occ, xinfaCode):
        '''
        添加一个玩家信息. 如果有装备和奇穴信息，需要手动增补.
        parmas:
        - key: 玩家ID。
        - name: 玩家的名字.
        - occ: 门派代码.
        - xinfaCode: 具体心法的代码.
        returns:
        - flag: 如果是第一次添加玩家信息为True, 否则为False
        '''
        if key not in self.player:
            self.player[key] = NPCdata()
            self.player[key].name = name.strip('"')
            self.player[key].occ = occ
            self.player[key].equip = {}
            self.player[key].xinfaCode = xinfaCode
            return True
        elif self.player[key].name in ("", key, "未知") or self.player[key].occ in ("", "0"):
            self.player[key].name = name.strip('"')
            self.player[key].occ = occ
            self.player[key].xinfaCode = xinfaCode
            return True
        elif self.player[key].equip == {}:
            return True
        else:
            return False

    def addNPC(self, key, name):
        '''
        添加一个NPC.
        parmas:
        - key: NPC的ID。
        - name: NPC的名字.
        '''
        if key not in self.npc:
            self.npc[key] = NPCdata()
            self.npc[key].name = name.strip('"')
            self.npc[key].templateID = "0"
            self.npc[key].x = 0
            self.npc[key].y = 0
            self.npc[key].z = 0
            self.npc[key].firstX = 0;
            self.npc[key].firstY = 0;
            self.npc[key].firstZ = 0;
            self.npc[key].dir = 0

    def addDoodad(self, key, templateID):
        '''
        添加一个交互物件.
        parmas:
        - key: NPC的ID。
        - templateID: 交互物件模板ID.
        '''
        if key not in self.npc:
            self.doodad[key] = NPCdata()
            self.doodad[key].templateID = templateID

    def __init__(self):
        self.player = {}
        self.npc = {}
        self.doodad = {}

