# Created by moeheart at 09/03/2021
# 复盘日志内容集合，主要包含复盘的全局数据与单条数据的通用形式，兼容jx3dat与jcl。

from data.DataContent import *
from tools.LoadData import *
from tools.Names import *
from tools.Functions import *

def _merge_talents(previous, reported):
    """Fill sparse JCL talent slots, keeping the latest identified choice."""
    merged = previous.copy()
    for slot, talent in reported.items():
        skill = str(talent.get("2", "")) if isinstance(talent, dict) else ""
        if skill.isdecimal() and (skill != "0" or slot not in merged):
            merged[slot] = talent
    return merged


class RawDataLoader():
    '''
    直接读取数据文件的类。
    '''

    def parseFile(self, path, filename):
        '''
        读取文件。
        params:
        - path: 文件路径
        - filename: 文件名
        returns:
        - bld: 战斗复盘数据.
        '''

        if path == "":
            name = filename
        else:
            name = "%s\\%s" % (path, filename)

        bld = BattleLogData(self.window)

        if self.window is not None:
            if self.config.item["general"]["datatype"] == "jx3dat":
                bossname = getNickToBoss(filename.split('/')[-1].split('\\')[-1].split('_')[1])
            else:
                bossname = getNickToBoss(filename.split('/')[-1].split('\\')[-1].split('-')[-1].split('.')[0].split('(')[0])
            self.window.setNotice({"t1": "正在读取[%s]..." % bossname, "c1": "#000000"})

        if self.config.item["general"]["datatype"] == "jcl":
            bld.loadFromJcl(name)
        elif self.config.item["general"]["datatype"] == "jx3dat":
            bld.loadFromJx3dat(name)
        else:
            raise Exception("未知的数据类型")

        if self.window.lastBld is not None:
            bld.merge(self.window.lastBld)  # 融合上次的记录
            self.window.lastBld = None

        return bld

    def __init__(self, config, filelist, path, window=None, bldDict={}):
        '''
        初始化.
        params:
        - config: 设置类.
        - bldDict: 复盘数据存储类，key为文件名，value为BattleLogData形式的数据。
        - filelist: 需要读取的文件列表。
        - path: 路径。
        - window: 主窗体，用于显示进度。
        - bldDict: 已有的复盘数据，用于缓存从而节省读取时间。
        '''
        self.config = config
        self.bldDict = bldDict
        self.window = window
        for filename in filelist:
            if filename[0] not in self.bldDict:
                self.bldDict[filename[0]] = self.parseFile(path, filename[0])

class BattleLogData():
    '''
    复盘日志维护类.
    '''

    def _collectBossCorpseSpawns(self):
        # JCL 12 describes a doodad, whereas JCL 10 records its entry. A
        # periodic snapshot of a corpse already in the scene is not a spawn.
        positions, snapshots, entries = {}, {}, {}
        for time, kind, entity, pos in sorted(self._corpseWorldEvents, key=lambda row: row[0]):
            if kind == "8" and pos is not None and any(pos):
                positions[entity] = (time, pos)
            elif kind in ("7", "8"):
                positions.pop(entity, None)
            elif kind == "6" and entity in positions and time - positions[entity][0] > 250:
                # Re-entry invalidates coordinates from an earlier appearance.
                # The fresh metadata can also precede the entry by a packet.
                del positions[entity]
            elif kind == "12":
                snapshots.setdefault(entity, (time, pos))
            elif kind == "10" and entity not in entries:
                # Save positions as observed at entry, even if the matching
                # doodad metadata packet arrives afterwards.
                entries[entity] = (time, positions.copy())
            elif kind == "11" and (entity not in entries or entity not in snapshots):
                # A departure between the two packets separates distinct sightings.
                snapshots[entity] = (time, None)
        self.bossCorpseSpawns = []
        for doodad, (time, bosses) in entries.items():
            if doodad not in snapshots:
                continue
            seen, pos = snapshots[doodad]
            if pos is None or not any(pos) or abs(time - seen) > 250:
                continue
            matches = [npc for npc, (_, coordinates) in bosses.items() if coordinates == pos]
            if len(matches) == 1:
                self.bossCorpseSpawns.append((time, matches[0], doodad))

    def loadFromJcl(self, filePath):
        '''
        由jcl文件读取复盘信息并转化.
        params:
        - filePath: jcl文件的路径.
        '''
        self.dataType = "jcl"
        self.info.map, self.info.boss = getJclEncounter(filePath)
        corpseBody = {("835", "突利和顺"): "139306", ("836", "突利和顺"): "139360",
                      ("828", "田承嗣"): "139113"}.get((getIDFromMap(self.info.map), self.info.boss))
        ltaDict = LuaTableAnalyserToDict()
        firstBattleInfo = True
        self.info.recountMarkers = []
        self.info.jclPath = filePath

        print("读取文件：%s" % filePath)
        with open(filePath, "rb") as f:
            raw = f.read()
        try:
            s = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            s = raw.decode("gb18030")
        jclRaw = s.rstrip('\n').split('\n')

        maxN = len(jclRaw)
        nowN = 0
        nowI = 0

        playerNameDict = {}
        summonDict = {}
        # A JCL damage event can precede its NPC snapshot. Keep explicit owner
        # evidence separately from display-name guesses for the final repair.
        summonOwnerEvidence = {}

        for line in jclRaw:
            # 维护进度条
            nowN += 1
            percent = nowN * 100 // maxN
            if percent != nowI:
                nowI = percent
                if self.window is not None:
                    self.window.setNotice({"t2": "已读取：%d%%" % nowI, "c2": "#0000ff", "readPercent": nowI})

            if not line.rstrip('\r'):
                continue
            jclItem = line.split('\t')
            jclItem[5] = ltaDict.analyseJcl(jclItem[4], jclItem[5])
            # 读取单条数据
            if jclItem[4] == "13":
                singleData = SingleDataBuff()
            elif jclItem[4] == "21":
                singleData = SingleDataSkill()
                # 召唤物修正
                if jclItem[5]["1"] in summonDict:
                    jclItem[5]["1"] = summonDict[jclItem[5]["1"]]
            elif jclItem[4] == "28":
                singleData = SingleDataDeath()
            elif jclItem[4] == "14":
                singleData = SingleDataShout()
            elif jclItem[4] == "18":
                singleData = SingleDataSystem()
                singleData.setByJcl(jclItem)
                # Messages may precede/follow combat. Retain them for evidence
                # without changing log[0]/log[-1] used by every replay mode.
                self.systemMessages.append(singleData)
                continue
            elif jclItem[4] in ["5"]:
                singleData = SingleDataBattle()
                if jclItem[5]["1"] not in self.info.player:
                    self.info.addPlayer(jclItem[5]["1"], jclItem[5]["1"], "0", "0")
            elif jclItem[4] in ["9"]:
                singleData = SingleDataBattle()
            elif jclItem[4] in ["2", "3", "6", "7"]:
                singleData = SingleDataScene()
                if corpseBody and jclItem[4] in ("6", "7"):
                    self._corpseWorldEvents.append((int(jclItem[3]), jclItem[4], jclItem[5]["1"], None))
            elif jclItem[4] in ["19"]:
                singleData = SingleDataCast()
            elif jclItem[4] in ["15"]:
                singleData = SingleDataAlert()
            else:
                # 读取全局数据
                if jclItem[4] == "1":
                    payload = jclItem[5]
                    self.info.recountMarkers.append((
                        payload["1"] in ("true", "1"), payload["2"].strip('"'),
                        int(jclItem[2]), int(jclItem[3]), int(jclItem[1]), int(payload.get("3", 0)),
                    ))
                    if firstBattleInfo:
                        self.info.server = jclItem[5]["2"].split(':')[2].split('_')[1]  # 分隔符为两个冒号
                        self.info.battleTime = int(jclItem[5]["2"].split(':')[4])
                        firstBattleInfo = False
                        self.info.sumTime = 0
                    else:
                        self.info.sumTime = int(jclItem[5]["3"])
                elif jclItem[4] == "4":
                    # print("[PlayerTest]", jclItem[5])
                    xinfa = jclItem[5]["4"]
                    self.info.addPlayer(jclItem[5]["1"], jclItem[5]["2"], jclItem[5]["3"], xinfa)
                    player = self.info.player[jclItem[5]["1"]]
                    known_xinfa = xinfa not in ("", "0")
                    if known_xinfa and player.xf in ("", "0"):
                        player.xf = player.xinfaCode = xinfa
                    if player.xf == xinfa or not known_xinfa:
                        player.updateEquipment(jclItem[5].get("5"), jclItem[5].get("6"))
                        talents = jclItem[5].get("7")
                        previous_xinfa = getattr(player, "qxXinfa", None)
                        if isinstance(talents, dict) and talents and (known_xinfa or previous_xinfa in (None, "", "0")):
                            previous = player.qx if known_xinfa and xinfa == previous_xinfa else {}
                            player.qx = _merge_talents(previous, talents)
                            player.qxXinfa = xinfa
                    else:
                        player.observeOtherEquipment(xinfa, jclItem[5].get("6"))
                    playerNameDict[player.name] = jclItem[5]["1"]
                elif jclItem[4] == "8":
                    first = False
                    if jclItem[5]["1"] not in self.info.npc:
                        first = True
                    self.info.addNPC(jclItem[5]["1"], jclItem[5]["2"])
                    self.info.npc[jclItem[5]["1"]].templateID = jclItem[5]["3"]
                    self.info.npc[jclItem[5]["1"]].x = int(jclItem[5]["5"])
                    self.info.npc[jclItem[5]["1"]].y = int(jclItem[5]["6"])
                    self.info.npc[jclItem[5]["1"]].z = int(jclItem[5]["7"])
                    self.info.npc[jclItem[5]["1"]].dir = int(jclItem[5]["8"])
                    if corpseBody:
                        npc = self.info.npc[jclItem[5]["1"]]
                        pos = (npc.x, npc.y, npc.z) if npc.templateID == corpseBody else None
                        self._corpseWorldEvents.append((int(jclItem[3]), "8", jclItem[5]["1"], pos))
                    if first:
                        self.info.npc[jclItem[5]["1"]].firstX = int(jclItem[5]["5"])
                        self.info.npc[jclItem[5]["1"]].firstY = int(jclItem[5]["6"])
                        self.info.npc[jclItem[5]["1"]].firstZ = int(jclItem[5]["7"])
                    summonOwnerEvidence.setdefault(jclItem[5]["1"], set()).add(
                        (jclItem[5]["4"], jclItem[5]["3"]))
                    # 判断召唤物
                    if '的' in jclItem[5]["2"]:
                        possiblePlayerName = '的'.join(jclItem[5]["2"].strip('"').split('的')[:-1])
                        if possiblePlayerName in playerNameDict:
                            summonDict[jclItem[5]["1"]] = playerNameDict[possiblePlayerName]
                    if jclItem[5]["4"] != "0":
                        summonDict[jclItem[5]["1"]] = jclItem[5]["4"]

                elif jclItem[4] in ("10", "11") and corpseBody:
                    self._corpseWorldEvents.append((int(jclItem[3]), jclItem[4], jclItem[5]["1"], None))
                elif jclItem[4] == "12":
                    self.info.addDoodad(jclItem[5]["1"], jclItem[5]["2"])
                    self.info.doodad[jclItem[5]["1"]].x = int(jclItem[5]["3"])
                    self.info.doodad[jclItem[5]["1"]].y = int(jclItem[5]["4"])
                    self.info.doodad[jclItem[5]["1"]].z = int(jclItem[5]["5"])
                    if corpseBody:
                        doodad = self.info.doodad[jclItem[5]["1"]]
                        # Native template 1392 is 世界或副本BOSS遗体.
                        pos = (doodad.x, doodad.y, doodad.z) if jclItem[5]["2"] == "1392" else None
                        self._corpseWorldEvents.append((int(jclItem[3]), "12", jclItem[5]["1"], pos))

                # TODO: 完整的player信息
                continue
            singleData.setByJcl(jclItem)
            if jclItem[4] in ("5", "28"):
                singleData.timestamp = int(jclItem[2])
            if jclItem[4] in ("5", "21"):
                singleData.sourceLine = nowN
            self.log.append(singleData)

        # Repair only events that still carry an NPC ID. A unique explicit
        # player owner (and unchanged template) is required across this log.
        # Reused IDs, unknown owners and non-player owners remain untouched;
        # an NPC's display name is not evidence for retrospective ownership.
        lateOwners = {}
        for npc_id, evidence in summonOwnerEvidence.items():
            if len(evidence) == 1:
                owner, template = next(iter(evidence))
                if owner in self.info.player and npc_id not in self.info.player:
                    lateOwners[npc_id] = owner
        self.info.summonOwners = lateOwners
        for event in self.log:
            if event.dataType == "Skill" and event.caster in lateOwners:
                event.caster = lateOwners[event.caster]

        # print(playerNameDict)
        # print(summonDict)

        #读取全局数据
        self.info.skill = {}
        if corpseBody:
            self._collectBossCorpseSpawns()
        print("[Map]", self.info.map)
        print("[Boss]", self.info.boss)


    def loadFromJx3dat(self, filePath):
        '''
        由jx3dat文件读取复盘信息并转化.
        params:
        - filePath: jx3dat文件的路径.
        '''
        self.dataType = "jx3dat"
        print("读取文件：%s" % filePath)
        f = open(filePath, "r")
        s = f.read()
        ltaDict = LuaTableAnalyserToDict(self.window)
        result = ltaDict.analyse(s)

        # 读取全局数据
        # TODO: 完整的player信息
        print("[MAP]", result["20"])
        self.info.skill = result["11"]
        self.info.server = result["19"].strip('"')
        self.info.map = getMapFromID(result["20"])
        self.info.boss = filePath.split('/')[-1].split('\\')[-1].split('_')[1]
        self.info.battleTime = int(result["4"])
        self.info.sumTime = int(result["7"])

        for line in result["9"]:
            if result["10"][line] == "0":
                self.info.addNPC(line, result["9"][line])
            else:
                self.info.addPlayer(line, result["9"][line], result["10"][line], "0")
                if line in result["18"] and result["18"][line] != {}:
                    self.info.player[line].xf = result["18"][line]["1"]
                    self.info.player[line].equipScore = result["18"][line]["2"]
                    self.info.player[line].equip = result["18"][line]["3"]

        # 读取单条数据
        for key in result["16"]:
            value = result["16"][key]
            if value["4"] == "5":
                singleData = SingleDataBuff()
            elif value["4"] == "1":
                singleData = SingleDataSkill()
            elif value["4"] == "3":
                singleData = SingleDataDeath()
            elif value["4"] == "8":
                singleData = SingleDataShout()
            elif value["4"] == "10":
                singleData = SingleDataBattle()
                if value["6"] in self.info.npc:
                    self.info.npc[value["6"]].templateID = value["9"]
            elif value["4"] == "6":
                singleData = SingleDataScene()
            else:
                continue
            singleData.setByJx3dat(value)
            self.log.append(singleData)

    def merge(self, bld2):
        '''
        将另一条战斗复盘记录合并到自身的前方.
        params:
        - bld2: 需要融合的战斗记录
        returns:
        - 融合结果, 0代表成功
        '''
        if self.dataType != bld2.dataType:
            return 1
        if self.info.server != bld2.info.server:
            return 1
        if self.info.map != bld2.info.map:
            return 1
        if self.info.boss != bld2.info.boss:
            return 1

        self.info.battleTime = bld2.info.battleTime
        self.info.sumTime += bld2.info.sumTime
        self.info.recountMarkers = (getattr(bld2.info, "recountMarkers", [])
                                    + getattr(self.info, "recountMarkers", []))
        self.info.skill = concatDict(self.info.skill, bld2.info.skill)
        for key in self.info.player.keys() & bld2.info.player.keys():
            current, earlier = self.info.player[key], bld2.info.player[key]
            if current.name == earlier.name and current.xf == earlier.xf:
                if current.xf not in ("", "0") and getattr(earlier, "qxXinfa", None) == current.xf:
                    latest = current.qx if getattr(current, "qxXinfa", None) == current.xf else {}
                    current.qx = _merge_talents(earlier.qx, latest)
                    current.qxXinfa = current.xf
                score, equipment = current.equipScore, current.equip
                current.equipScore, current.equip = earlier.equipScore, earlier.equip
                current._changedLoadout = earlier._changedLoadout
                current._scoreWithoutItems = earlier._scoreWithoutItems
                current.updateEquipment(score, equipment)
        self.info.player = concatDict(self.info.player, bld2.info.player)
        self.info.npc = concatDict(self.info.npc, bld2.info.npc)
        self.log = bld2.log + self.log
        self.systemMessages = bld2.systemMessages + self.systemMessages
        self._corpseWorldEvents = getattr(bld2, "_corpseWorldEvents", []) + self._corpseWorldEvents
        if self._corpseWorldEvents:
            self._collectBossCorpseSpawns()
        return 0

    def __init__(self, window=None):
        self.log = []
        self.systemMessages = []
        self._corpseWorldEvents = []
        self.bossCorpseSpawns = []
        self.window = window
        self.info = OverallData()
        self.dataType = "unknown"

if __name__ == "__main__":
    bld = BattleLogData()
    bld.loadFromJx3dat("2021-09-06-22-44-32_极境试炼木桩_4.fstt.jx3dat")
    #print(bld.log)
    #for line in bld.log:
    #    print(line.dataType)
    print(bld.info.map)
    print(bld.info.boss)
    for line in bld.info.player:
        print(bld.info.player[line].xf)
        print(bld.info.player[line].name)
        print(bld.info.player[line].equip)
    bld.loadFromJcl("2021-09-06-22-44-32-帮会领地-极境试炼木桩.jcl")
    #print(bld.log)
    #for line in bld.log:
    #    print(line.dataType)
    print(bld.info.map)
    print(bld.info.boss)
    for line in bld.info.player:
        print(bld.info.player[line].xf)
        print(bld.info.player[line].name)
        print(bld.info.player[line].equip)
