# Created by moeheart at 09/12/2021
# 复盘相关方法的基类库，此处进行过修改，读取文件的逻辑实际由DataController完成.

from tools.Functions import *
from tools.LoadData import *
from tools.Names import *
from tools.ChannelRank import channel_rank_group, channel_upload_result
from tools.RecordQuality import is_metric_rank_eligible
from tools.OfficialRdps import ranking_quality
from tools.Rank import percentile_rank, rank_metric_value
from tools.HealingSegments import segment_samples
from tools.HealingRank import axis_group, healing_group, personal_healing, recorded_standard_thps
from tools.ReplayRevision import mark_recalculation
from data.BattleLogData import RawDataLoader
# from replayer.Percent import *
from Constants import *

import time
import json
import hashlib
import urllib.request

class RankCalculator():
    '''
    排名计算类.
    实现由统计数据到排名的计算方法，在本体复盘和服务器处理排名时调用.
    '''

    def getSkillPercent(self, occ, map, boss, name, key, value):
        '''
        获取对应统计数据的百分数.
        params:
        - occ: 对应的心法.
        - map: 地图编号.
        - boss: BOSS名称.
        - name: results中的分类，用于计算百分位数.
        - key: results中的键，用于计算百分位数.
        - value: 对应的值.
        returns:
        - num: 记录总数量.
        - percent: 排名百分位.
        '''
        if name in ("general","stat") and key == "rdps":
            eligible = ranking_quality(self.result, map, self.game_edition, stored_rdps=value,
                                       battle_id=getattr(self, "battle_id", None))["rankEligible"]["rdps"]
        else:
            eligible = is_metric_rank_eligible(self.result, key)
        if not eligible:
            return 0, -1
        if key == "thps":
            value, timing_revision = recorded_standard_thps(self.result, map, boss)
            if value is None:
                return 0, -1
        skill = self.result.get("skill", {}).get(name, {})
        value = rank_metric_value(key, value, skill)
        if value is None:
            return (0, -1) if key == "delay" else (0, 0)
        group = channel_rank_group(name, key, skill)
        if key == "thps":
            group = axis_group(map, boss, timing_revision)
        else:
            group = healing_group(group, key, self.result)
        percent_key = "%s-%s-%s-%s-%s-%s" % (occ, map, boss, group, key, self.game_edition)
        # print("[key]", percent_key)
        # print("[data]", self.percent_data.keys())
        if percent_key in self.percent_data:
            # 计算百分位数流程
            result = self.percent_data[percent_key]
            num = result["num"]
            table = json.loads(result["value"])
            return num, percentile_rank(value, table)
        else:
            # 缺省值流程
            return 0, 0

    def getRankFromStat(self, occ):
        '''
        通过统计数据从self.result中获取百分比排名.
        params:
        - occ: 复盘心法.
        returns:
        - rank: 排名，dict形式
        '''
        self.rank = {}
        map = getIDFromMap(self.result["overall"]["map"])
        boss = self.result["overall"]["boss"]
        # 枚举skill中的所有结果.
        for name in self.result["skill"]:
            self.rank[name] = {}
            for key in self.result["skill"][name]:
                if key in ("delaySamples", "ahps", "chps", "innerDps", "outerDps"):
                    continue
                value = self.result["skill"][name][key]
                num, percent = self.getSkillPercent(occ, map, boss, name, key, value)
                self.rank[name][key] = {"num": num, "percent": percent}
        healer = self.result.get("healer") or {}
        if healer:
            own = self.rank.setdefault("healer", {})
            player = self.result["overall"].get("playerID")
            for row in healer.get("table") or ():
                if player and row.get("name") == player:
                    for metric in ("healEff", "heal", "rhps", "hps", "ohps"):
                        if metric in row:
                            num, percent = self.getSkillPercent(occ, map, boss, "healer", metric, row[metric])
                            own[metric] = {"num":num,"percent":percent}
            timing, _ = recorded_standard_thps(self.result,map,boss)
            if timing is None:
                own.pop("thps",None)
            else:
                num, percent = self.getSkillPercent(occ,map,boss,"healer","thps",timing)
                own["thps"] = {"num":num,"percent":percent}
        # Full-fight leaderboard values use the same stored integer metrics as the publisher.
        stat = {}
        for name, fields in (("general",("rdps","ndps","mrdps","mndps")),("healer",("rhps","hps"))):
            skill = self.result.get("skill", {}).get(name,{})
            for key in fields:
                value = skill.get(key)
                if type(value) in (float,int):
                    num,percent = self.getSkillPercent(occ,map,boss,"stat",key,int(value))
                    stat[key] = {"num":num,"percent":percent}
        if stat:
            self.rank["stat"] = stat
        for segment, metric, group, value in segment_samples(healer.get("segments"),map,boss,
                complete=is_metric_rank_eligible(self.result,"rhps")):
            sample = self.percent_data.get(f"{occ}-{map}-{boss}-{group}-{metric}-{self.game_edition}")
            if sample:
                thresholds = sample["value"]
                if isinstance(thresholds,str):
                    thresholds = json.loads(thresholds)
                self.rank.setdefault("segments",{}).setdefault(segment,{})[metric] = {
                    "num":sample["num"],"percent":percentile_rank(value,thresholds)}

        # print("[Rank0]", occ, self.rank)
        return self.rank

    def getScoreRankFromStat(self, occ):
        '''
        通过统计数据从self.result中获取分数排名, 由于分数需要在其他排名的基础上得到，这里是一个特殊流程.
        params:
        - occ: 复盘心法.
        returns:
        - res: score这一项的数量与排名.
        '''
        # 记录分数，这里是一个特别判定
        map = getIDFromMap(self.result["overall"]["map"])
        boss = self.result["overall"]["boss"]
        res = {"score": {"num": 0, "percent": -1}}
        if "review" in self.result and "score" in self.result["review"]:
            value = self.result["review"]["score"]
            num, percent = self.getSkillPercent(occ, map, boss, "stat", "score", value)
            res = {"score": {"num": num, "percent": percent}}
        return res

    def __init__(self, result, percent_data, game_edition, battle_id=None):
        '''
        初始化.
        params:
        - result: 复盘类中的result.
        - percent_data: 百分位排名数据.
        - game_edition: 战斗时的游戏版本
        '''
        self.result = result
        self.percent_data = percent_data
        self.game_edition = game_edition
        self.battle_id = battle_id


class ReplayerBase():
    '''
    复盘方法基类.
    '''

    def getRankFromStat(self, occ):
        '''
        通过统计数据从self.result中获取百分比排名, 并保存在self.rank中.
        params:
        - occ: 复盘心法.
        '''
        status = getattr(self, "actorData", {}).get("attributeStatus", {})
        if status:
            self.result["overall"]["attributeStatus"] = status
        mark_recalculation(self.result, self.result['overall']['map'], self.result['overall']['boss'])
        damage = getattr(getattr(self, "act", None), "rdps", {})
        if "attributionRevision" in damage:
            self.result["overall"]["rdpsAttributionRevision"] = damage["attributionRevision"]
        panel = getattr(getattr(self, "act", None), "hps", {})
        if "modelRevision" in panel:
            self.result["overall"]["panelHpsRevision"] = panel["modelRevision"]
        raid = getattr(getattr(self, "act", None), "rhps", {})
        if "modelRevision" in raid:
            self.result["overall"]["rhpsModelRevision"] = raid["modelRevision"]
        if "healthCoverage" in raid:
            self.result["overall"]["rhpsHealthCoverage"] = raid["healthCoverage"]
        tracker = getattr(self, "act", None)
        player = getattr(self, "mykey", None)
        if tracker is not None and player is not None:
            # Specialized DPS reports also pass here before ranking and upload.
            measured = personal_healing(tracker, player)
            if any(key in measured for key in ("rhps", "thps", "segments")):
                self.result.setdefault("healer", {"table": []}).update(measured)
                if "thps" in measured:
                    self.result["skill"].setdefault("healer", {})["thps"] = int(measured["thps"]["hps"])
        marginal = getattr(tracker, "marginal", {})
        row = marginal.get("players", {}).get(getattr(self, "mykey", None), {})
        for field in ("innerDps", "outerDps"):
            if row.get(field) is not None:
                self.result["skill"].setdefault("general", {})[field] = row[field]
        rc = RankCalculator(self.result, self.window.stat_percent, self.gameEdition)
        self.rank = rc.getRankFromStat(occ)

    def getScoreRankFromStat(self, occ):
        '''
        通过统计数据从self.result中获取分数排名, 并保存在self.rank中.
        params:
        - occ: 复盘心法.
        returns:
        - res: score这一项的数量与排名.
        '''
        status = getattr(self, "actorData", {}).get("attributeStatus", {})
        if status:
            self.result["overall"]["attributeStatus"] = status
        rc = RankCalculator(self.result, self.window.stat_percent, self.gameEdition)
        res = rc.getScoreRankFromStat(occ)
        return res

    def getHash(self):
        '''
        获取战斗结果的哈希值.
        '''
        hashStr = ""
        nameList = []
        for key in self.bld.info.player:
            nameList.append(self.bld.info.player[key].name)
        nameList.sort()
        battleMinute = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.result["overall"]["battleTime"]))
        hashStr = battleMinute + self.result["overall"]["map"] + "".join(nameList) + self.mykey
        hashres = hashlib.md5(hashStr.encode(encoding="utf-8")).hexdigest()
        return hashres

    def prepareUpload(self):
        '''
        准备上传复盘结果，并向服务器上传.
        '''
        # if "beta" in EDITION:
        #     return
        status = self.actorData.get("attributeStatus", {})
        if self.win == 0:
            return
        if self.actorData.get("winInferred"):
            self.result["overall"]["winInferred"] = True
        if status:
            self.result["overall"]["attributeStatus"] = status
        upload = {}
        upload["server"] = self.result["overall"]["server"]
        upload["id"] = self.result["overall"]["playerID"]
        upload["occ"] = self.occ
        # Older servers require a numeric field in their upload envelope.
        upload["score"] = self.result.get("review", {}).get("score", -1)
        upload["battledate"] = time.strftime("%Y-%m-%d", time.localtime(self.result["overall"]["battleTime"]))
        upload["mapdetail"] = self.result["overall"]["map"]
        upload["boss"] = self.result["overall"]["boss"]
        upload["statistics"] = channel_upload_result(self.result)
        if "thpsCustom" in upload["statistics"].get("healer", {}):
            upload["statistics"] = {**upload["statistics"], "healer": {
                k: v for k, v in upload["statistics"]["healer"].items() if k != "thpsCustom"}}
        upload["public"] = self.public
        upload["edition"] = EDITION
        upload["editionfull"] = parseEdition(EDITION)
        upload["replayedition"] = self.result["overall"]["edition"]
        upload["userid"] = self.config.item["user"]["uuid"]
        upload["battletime"] = self.result["overall"]["battleTime"]
        upload["submittime"] = int(time.time())
        upload["hash"] = self.getHash()
        upload["battleID"] = self.battleID

        uploadData = {"type": "replay", "data": upload, "anchor": self.result}
        # print("[UploadData]", uploadData)
        self.window.addUploadData(uploadData)

        # Jdata = json.dumps(upload)
        # jpost = {'jdata': Jdata}
        # jparse = urllib.parse.urlencode(jpost).encode('utf-8')
        # # print(jparse)
        # resp = urllib.request.urlopen(get_api_url('/uploadReplayPro'), data=jparse)
        # res = json.load(resp)
        # # print(res)
        # if res["result"] != "fail":
        #     self.result["overall"]["shortID"] = res["shortID"]
        # else:
        #     self.result["overall"]["shortID"] = "数据保存出错"
        # return res

    def __init__(self, config, fileNameInfo, path="", bldDict={}, window=None, actorData={}):
        '''
        初始化.
        params:
        - config: 设置类.
        - fileNameInfo: 需要复盘的文件名组合，格式为[文件名, 尝试次数, 是否为最后一次]
        - path: 路径.
        - bldDict: 战斗数据缓存.
        - window: 主窗口，用于显示进度条.
        - actorData: 演员复盘得到的统计记录.
        '''
        self.numTry = fileNameInfo[1]
        self.lastTry = fileNameInfo[2]
        self.bldDict = {}
        self.config = config
        self.window = window
        self.fileNameInfo = fileNameInfo[0]
        self.equip = {}
        if fileNameInfo[0] not in bldDict:
            # self.parseFile(path)
            self.bldDict = RawDataLoader(config, [fileNameInfo], path, window).bldDict
            bldDict[fileNameInfo[0]] = self.bldDict[fileNameInfo[0]]
        else:
            self.bldDict = bldDict
        if actorData != {}:
            self.actorData = actorData
            self.startTime = actorData["startTime"]
            self.finalTime = actorData["finalTime"]
            self.win = actorData["win"]
            self.bossBh = actorData["bossBh"]
            self.battleDict = actorData["battleDict"]
            self.unusualDeathDict = actorData["unusualDeathDict"]
            self.deathDict = actorData["deathDict"]
            self.act = actorData["act"]
            self.battleID = actorData["hash"]
            self.equip = actorData["equip"]
            self.jsonEquip = actorData["jsonEquip"]
            self.strEquip = actorData["strEquip"]
            self.beginTime = actorData["beginTime"]
            self.gameEdition = getGameEditionFromTime(actorData["mapid"], self.beginTime)
        # self.myname = myname
        self.failThreshold = config.item["actor"]["failthreshold"]
        self.public = config.item["general"].get("public", 1)
        self.config = config
        self.bld = bldDict[fileNameInfo[0]]
        self.result = {}

