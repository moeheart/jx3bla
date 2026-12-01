# Created by moeheart at 03/21/2025
# 年勒的定制复盘库。
# 功能待定。

from window.SpecificBossWindow import SpecificBossWindow
from replayer.boss.Base import SpecificReplayerPro
from replayer.TableConstructorMeta import TableConstructorMeta
from tools.Functions import *
from tools.Names import getIDFromMap

import tkinter as tk


class NianleWindow(SpecificBossWindow):
    '''
    年勒的定制复盘窗口类。
    '''

    def loadWindow(self):
        '''
        使用tkinter绘制详细复盘窗口。
        '''
        self.constructWindow("年勒", "1200x800")
        window = self.window

        frame1 = tk.Frame(window)
        frame1.pack()

        # 通用格式：
        # 0 ID, 1 门派, 2 有效DPS, 3 团队-心法DPS/治疗量, 4 装分, 5 详情, 6 被控时间

        tb = TableConstructorMeta(self.config, frame1)

        self.constructCommonHeader(tb, "")
        # tb.AppendHeader("图腾伤害", "对图腾造成的伤害。")
        tb.AppendHeader("心法复盘", "心法专属的复盘模式，只有很少心法中有实现。")
        tb.EndOfLine()

        for i in range(len(self.effectiveDPSList)):
            line = self.effectiveDPSList[i]
            self.constructCommonLine(tb, line)

            # tb.AppendContext(int(line["battle"]["yztzDamage"]), color="#000000")

            # 心法复盘
            if line["name"] in self.occResult:
                tb.GenerateXinFaReplayButton(self.occResult[line["name"]], line["name"])
            else:
                tb.AppendContext("")
            tb.EndOfLine()

        self.constructNavigator()

    def __init__(self, config, effectiveDPSList, detail, occResult, analysedBattleData):
        super().__init__(config, effectiveDPSList, detail, occResult, analysedBattleData)


class NianleReplayer(SpecificReplayerPro):

    def countFinal(self):
        '''
        战斗结束时需要处理的流程。包括BOSS的通关喊话和全团脱战。
        '''

        print("[Damage]", self.sumDamage)
        if self.bossMaxHp > 0 and self.sumDamage > self.bossMaxHp * 0.9:
            self.win = 1

        self.countFinalOverall()
        self.changePhase(self.finalTime, 0)
        self.bh.setEnvironmentInfo(self.bhInfo)
        self.bh.printEnvironmentInfo()
        # print(self.bh.log)

    def getResult(self):
        '''
        生成复盘结果的流程。需要维护effectiveDPSList, potList与detail。
        '''

        self.countFinal()

        bossResult = []
        for id in self.bld.info.player:
            if id in self.statDict:
                res = self.getBaseList(id)
                bossResult.append(res)
        self.statList = bossResult

        # if self.win == 1:
        #     print("[Debug] Win!!! Yet disabled for debugging")
        #     self.win = 0

        return self.statList, self.potList, self.detail, self.stunCounter

    def recordDeath(self, item, deathSource):
        '''
        在有玩家重伤时的额外代码。
        params
        - item 复盘数据，意义同茗伊复盘。
        - deathSource 重伤来源。
        '''
        pass

    def analyseSecondStage(self, event):
        '''
        处理单条复盘数据时的流程，在第二阶段复盘时，会以时间顺序不断调用此方法。
        params
        - item 复盘数据，意义同茗伊复盘。
        '''

        self.checkTimer(event.time)

        if event.dataType == "Skill":
            if event.target in self.bld.info.player:
                if event.heal > 0 and event.effect != 7 and event.caster in self.hps:  # 非化解
                    self.hps[event.caster] += event.healEff

                if event.caster in self.bld.info.npc and event.heal == 0 and event.scheme == 1:
                    # 尝试记录技能事件
                    name = "s%s" % event.id
                    if int(event.id) >= 39845 and int(event.id) <= 39855 and event.time - self.lastYwt > 1000:
                        self.bh.setEnvironment("39855", "阎王帖", "341", event.time, 0, 1, "招式命中玩家",
                                               "skill")
                        self.lastYwt = event.time
                        if event.time - self.lastGroupYwt >= 30000:
                            self.bh.setCritPeriod(event.time, event.time + 18000, False, True)
                            self.lastGroupYwt = event.time

                    elif name not in self.bhBlackList and event.time - self.bhTime.get(name, 0) > 3000:
                        self.bhTime[name] = event.time
                        skillName = self.bld.info.getSkillName(event.full_id)
                        if "," not in skillName and skillName != "阎王帖":
                            key = "s%s" % event.id
                            if key in self.bhInfo or self.debug:
                                self.bh.setEnvironment(event.id, skillName, "341", event.time, 0, 1, "招式命中玩家",
                                                       "skill")

            else:
                if event.caster in self.bld.info.player and event.caster in self.statDict:
                    # self.stat[event.caster][2] += event.damageEff
                    if event.target in self.bld.info.npc:
                        if self.bld.info.getName(event.target) in ["年勒"]:
                            self.bh.setMainTarget(event.target)
                            self.sumDamage += event.damageEff

        elif event.dataType == "Buff":
            if event.target not in self.bld.info.player:
                return

            if event.caster in self.bld.info.npc and event.stack > 0:
                # 尝试记录buff事件
                name = "b%s" % event.id
                if name not in self.bhBlackList and event.time - self.bhTime.get(name, 0) > 5000:
                    self.bhTime[name] = event.time
                    skillName = self.bld.info.getSkillName(event.full_id)
                    if "," not in skillName:
                        key = "b%s" % event.id
                        if key in self.bhInfo or self.debug:
                            self.bh.setEnvironment(event.id, skillName, "341", event.time, 0, 1, "玩家获得气劲", "buff")

            # if event.id == "28050":  # 红宝石
            #     if event.stack == 1:
            #         self.bh.setCall("28050", "红宝石", "2654", event.time, 5000, event.target, "红宝石点名")
            #
            # if event.id == "28052":  # 蓝宝石
            #     if event.stack == 1:
            #         self.bh.setCall("28052", "蓝宝石", "2653", event.time, 5000, event.target, "蓝宝石点名")
            #
            # if event.id == "28054":  # 绿宝石
            #     if event.stack == 1:
            #         self.bh.setCall("28054", "绿宝石", "2652", event.time, 5000, event.target, "绿宝石点名")

        elif event.dataType == "Shout":
            if event.content in ['"无根无名人，归来无家门。"', '"無根無名人，歸來無家門。"']:
                self.bh.setBadPeriod(self.startTime, event.time - 1000, True, True)
            elif event.content in ['"我败了"', '"我敗了"']:
                self.win = 1
                self.bh.setBadPeriod(event.time, self.finalTime, True, True)
            elif event.content in ['"三更雨，道迷离。"', '"三更雨，道迷離。"']:
                pass
            elif event.content in ['"白刃见，阎罗现。"', '"白刃見，閻羅現。"']:
                pass
            elif event.content in ['"天南身无生。"', '"天南身無生。"']:
                pass
            elif event.content in ['"九泉难送魂!"', '"九泉難送魂!"']:
                pass
            elif event.content in ['"地北首离分!"', '"地北首離分!"']:
                pass
            elif event.content in ['"七魄钉棺内!"', '"七魄釘棺內!"']:
                pass
            elif event.content in ['"一技四十载，可度百岁魂！"', '"一技四十載，可度百歲魂！"']:
                pass
            else:
                self.bh.setEnvironment("0", event.content, "341", event.time, 0, 1, "喊话", "shout")

        elif event.dataType == "Scene":  # 进入、离开场景
            if event.id in self.bld.info.npc and self.bld.info.npc[event.id].name in ["年勒宝箱", "年勒寶箱"]:
                self.win = 1
                self.bh.setBadPeriod(event.time, self.finalTime, True, True)
            if event.id in self.bld.info.npc and event.enter and self.bld.info.npc[event.id].name != "":
                name = "n%s" % self.bld.info.npc[event.id].templateID
                skillName = self.bld.info.npc[event.id].name
                if name not in self.bhBlackList and event.time - self.bhTime.get(name, 0) > 3000:
                    self.bhTime[name] = event.time
                    if "的" not in skillName:
                        key = "n%s" % self.bld.info.npc[event.id].templateID
                        # if key in self.bhInfo or self.debug:
                        #     self.bh.setEnvironment(self.bld.info.npc[event.id].templateID, skillName, "341", event.time, 0,
                        #                        1, "NPC出现", "npc")

        elif event.dataType == "Death":  # 重伤记录
            if event.id in self.bld.info.npc and self.bld.info.getName(event.id) in ["年勒"]:
                self.win = 1
                self.bh.setBadPeriod(event.time, self.finalTime, True, True)

        elif event.dataType == "Battle":  # 战斗状态变化
            pass

        elif event.dataType == "Alert":  # 系统警告框
            pass

        elif event.dataType == "Cast":  # 施放技能事件，jcl专属
            if event.caster in self.bld.info.npc:  # 记录非玩家施放的技能
                name = "c%s" % event.id
                if name not in self.bhBlackList and event.time - self.bhTime.get(name, 0) > 2000:
                    self.bhTime[name] = event.time
                    skillName = self.bld.info.getSkillName(event.full_id)
                    if "," not in skillName:
                        key = "c%s" % event.id
                        if key in self.bhInfo or self.debug:
                            self.bh.setEnvironment(event.id, skillName, "341", event.time, 0, 1, "招式开始运功", "cast")

    def analyseFirstStage(self, item):
        '''
        处理单条复盘数据时的流程，在第一阶段复盘时，会以时间顺序不断调用此方法。
        params
        - item 复盘数据，意义同茗伊复盘。
        '''
        pass

    def initBattle(self):
        '''
        在战斗开始时的初始化流程，当第二阶段复盘开始时运行。
        '''
        self.initBattleBase()
        self.activeBoss = "年勒"
        self.debug = 1

        self.initPhase(1, 1)

        self.immuneStatus = 0
        self.immuneHealer = 0
        self.immuneTime = 0

        self.lastYwt = 0
        self.lastGroupYwt = 0

        self.sumDamage = 0

        self.bhBlackList.extend(["s39748",  # 普攻
                                 "s39747", "b30260",  # 三更雨
                                 "s39807", "b30034", "b30035", "s39810",  # 淬毒
                                 "s39839", "s39840",  # 溅射（毒池）
                                 "s39819", "s39821", "s39824",  # 三连
                                 "s39792", "b30031",  # 毒雾环境
                                 "s39803",  # 丧魂刺
                                 "s39800",  # 断喉
                                 ])
        self.bhBlackList = self.mergeBlackList(self.bhBlackList, self.config)

        self.bhInfo = {"c40093": ["9568", "#ff0000", 3000],  # 三更雨
                       "c40150": ["2777", "#ff7700", 1250],  # 淬毒
                       "c39806": ["2778", "#ff7700", 1500],  # 毒刺
                       "c39814": ["4529", "#ff7700", 1500],  # 瘴月弧
                       "c39808": ["4528", "#ff7700", 1500],  # 瘴月弧
                       "c40097": ["4519", "#0000ff", 2500],  # 瘴气圈地
                       "s39855": ["4568", "#0077ff", 0],  # 阎王帖 所有等级都用这个
                       "c39822": ["4531", "#ff0077", 2000],  # 九泉沸
                       "c39820": ["4530", "#ff0077", 2000],  # 七魄钉
                       "c39817": ["4529", "#ff0077", 2000],  # 三步血
                       "c39798": ["4522", "#ff3300", 3000],  # 断喉
                       "c40722": ["4522", "#77ff00", 2000],  # 丧魂刺
                       }

        # 年勒数据格式：
        # ？

        self.bossMaxHp = 0

        map_id = getIDFromMap(self.bld.info.map)
        if map_id == "706":
            self.bh.critPeriodDesc = "[阎王帖]期间，从第一次伤害出现到第五次伤害出现."
            self.bossMaxHp = 1347840000 * 0.7
        elif map_id == "707":
            self.bh.critPeriodDesc = "[阎王帖]期间，从第一次伤害出现到第七次伤害出现."
            self.bossMaxHp = 8736000000 * 0.85
        elif map_id == "708":
            self.bh.critPeriodDesc = "[阎王帖]期间，从第一次伤害出现到第七次伤害出现."
            self.bossMaxHp = 16255680000

        for line in self.bld.info.player:
            pass
            # self.statDict[line]["battle"] = {"yztzDamage": 0}

    def __init__(self, bld, occDetailList, startTime, finalTime, battleTime, bossNamePrint, config):
        '''
        对类本身进行初始化。
        '''
        super().__init__(bld, occDetailList, startTime, finalTime, battleTime, bossNamePrint)
        self.config = config
