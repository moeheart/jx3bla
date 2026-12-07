# Created by moeheart at 08/08/2022
# 治疗复盘窗口展示类。

import threading
import tkinter as tk
from tkinter import messagebox
import webbrowser
import pyperclip

from Constants import get_logs_url
from equip.EquipmentFallback import EQUIPMENT_FALLBACK_WARNING
from tools.RecordQuality import is_effect_warning_only
from replayer.TableConstructor import TableConstructor
from tools.Functions import *
from window.ReviewWindow import ReviewerWindow
from window.Window import Window
from window.QixueDisplay import format_qixue
from window.SwordHealingView import healer_name, sword_number, sword_numbers
from window.ToolTip import ToolTip
from tools.ResourcePath import get_icon_path

def getDirection(key):
    if "delay" in key:
        return -1
    else:
        return 1

class SingleSkillDisplayer():
    '''
    单个技能展示类，用于整理并显示单独的技能。
    '''

    def getSkillPercent(self, name, key):
        '''
        获取对应统计数据的百分数.
        params:
        - name: results中的分类，用于计算百分位数.
        - key: results中的键，用于计算百分位数.
        returns:
        - num: 记录总数量.
        - percent: 排名百分位.
        - color: 排名颜色.
        '''
        if name in self.rank and key in self.rank[name]:
            # 查找成功
            num = self.rank[name][key]["num"]
            percent = self.rank[name][key]["percent"]
            color = getRankColor(percent)
            return num, percent, color
        else:
            # 查找失败
            return 0, 0, "#000000"

    def export_image(self, frame, pos):
        '''
        导出为带图片类型的tk.Label，并显示在frame的对应位置.
        params:
        - frame: Tkinter定义的窗口类，当前复盘的展示窗口.
        - pos: 1-8的数字，对应显示的位置.
        '''
        assert pos >= 0 and pos <= 7
        y = 0
        if pos >= 4:
            y = 100
            x = (pos - 4) * 180
        else:
            x = pos * 180

        subFrame = tk.Frame(frame, width=180, height=95)
        subFrame.place(x=x, y=y)
        subFrame.photo = tk.PhotoImage(file=get_icon_path(self.iconID))
        label = tk.Label(subFrame, image=subFrame.photo)
        label.place(x=5, y=25)
        ToolTip(label, self.skillName)

        labelY = 45 - 9 * len(self.attrib)
        for line in self.attrib:
            text1 = "%s：" % line[1]
            label1 = tk.Label(subFrame, text=text1, justify="left")
            label1.place(x=60, y=labelY)
            text = ""
            if line[0] == "int":
                text = "%d\n" % line[2]
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "percent":
                text = "%s%%\n" % parseCent(line[2])
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "delay":
                text = "%dms\n" % line[2]
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "plus":
                text = "%d+%d\n" % (line[2], line[5])
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "rate":
                text = "%d(%.2f)\n" % (line[2], line[5])
                num, percent, color = self.getSkillPercent(line[6], line[7])
            elif line[0] == "digit2":
                text = "%.2f\n" % line[2]
                num, percent, color = self.getSkillPercent(line[3], line[4])
            else:
                num, percent, color = 0, 0, "#000000"
            if num > 0:
                descText = "排名：%d%%\n数量：%d" % (percent, num)
            else:
                descText = "排名未知"
            label2 = tk.Label(subFrame, text=text, justify="left", fg=color)
            label2.place(x=120, y=labelY)
            ToolTip(label2, descText)
            labelY += 18

    def export_text(self, frame, pos):
        '''
        导出为纯文本类型的tk.Label，并显示在window的对应位置.
        params:
        - frame: Tkinter定义的窗口类，当前复盘的展示窗口.
        - pos: 1-8的数字，对应显示的位置.
        '''
        assert pos >= 0 and pos <= 7
        y = 0
        if pos >= 4:
            y = 100
            x = (pos - 4) * 180
        else:
            x = pos * 180

        subFrame = tk.Frame(frame, width=180, height=95)
        subFrame.place(x=x, y=y)

        labelY = 45 - 9 * len(self.attrib)
        for line in self.attrib:
            text1 = "%s：" % line[1]
            label1 = tk.Label(subFrame, text=text1, justify="left")
            label1.place(x=10, y=labelY)
            text = ""
            if line[0] == "int":
                text = "%d\n" % line[2]
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "percent":
                text = "%s%%\n" % parseCent(line[2])
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "delay":
                text = "%dms\n" % line[2]
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "plus":
                text = "%d+%d\n" % (line[2], line[5])
                num, percent, color = self.getSkillPercent(line[3], line[4])
            elif line[0] == "rate":
                text = "%d(%.2f)\n" % (line[2], line[5])
                num, percent, color = self.getSkillPercent(line[6], line[7])
            elif line[0] == "digit2":
                text = "%.2f\n" % line[2]
                num, percent, color = self.getSkillPercent(line[3], line[4])
            else:
                num, percent, color = 0, 0, "#000000"
            if num > 0:
                descText = "排名：%d%%\n数量：%d" % (percent, num)
            else:
                descText = "排名未知"
            label2 = tk.Label(subFrame, text=text, justify="left", fg=color)
            label2.place(x=80, y=labelY)
            ToolTip(label2, descText)
            labelY += 18

    def setDoubleRaw(self, style, desc, value1, name1, key1, value2, name2, key2):
        '''
        设置两项式的统计结果.
        - style: 显示风格, "plus"表示A+B, "rate"表示A(B).
        - desc: 统计结果的描述.
        - value1: 第一项统计结果的值.
        - name1: 第一项在results中的分类，用于计算百分位数.
        - key1: 第一项在results中的键，用于计算百分位数.
        - value2: 第二项统计结果的值.
        - name2: 第二项在results中的分类，用于计算百分位数.
        - key2: 第二项在results中的键，用于计算百分位数.
        '''
        self.attrib.append([style, desc, value1, name1, key1, value2, name2, key2])

    def setDouble(self, style, desc, name, key1, key2):
        '''
        设置两项式的统计结果, 并从results中直接获取.
        - style: 显示风格, "plus"表示A+B, "rate"表示A(B).
        - desc: 统计结果的描述.
        - name: 第一项在results中的分类，用于计算百分位数.
        - key1: 第一项在results中的键，用于计算百分位数.
        - key2: 第二项在results中的键，用于计算百分位数.
        '''
        self.setDoubleRaw(style, desc, self.skill[name].get(key1, 0), name, key1, self.skill[name].get(key2, 0), name, key2)

    def setSingleRaw(self, style, desc, value, name, key):
        '''
        设置一条统计结果.
        - style: 显示风格, "int"表示整数, "percent"表示百分数.
        - desc: 统计结果的描述.
        - value: 统计结果的值.
        - name: 在results中的分类，用于计算百分位数.
        - key: 在results中的键，用于计算百分位数.
        '''
        self.attrib.append([style, desc, value, name, key])

    def setSingle(self, style, desc, name, key):
        '''
        设置一条统计结果, 并从results中直接获取.
        - style: 显示风格, "int"表示整数, "percent"表示百分数.
        - desc: 统计结果的描述.
        - name: 在results中的分类，用于计算百分位数.
        - key: 在results中的键，用于计算百分位数.
        '''
        self.setSingleRaw(style, desc, self.skill[name].get(key, 0), name, key)

    def setStackedBuff(self, name, prefix=""):
        """Use the recorded presence and stack metrics; older replays can omit either."""
        for key, style, label in (("coverAll", "percent", prefix + "覆盖率"),
                                  ("cover", "digit2", prefix + "均层" if prefix else "全程均层"),
                                  ("stack", "digit2", "队员记录均层")):
            if key in self.skill.get(name, {}):
                self.setSingle(style, label, name, key)

    def setImage(self, iconID, skillName):
        '''
        设置技能图标.
        params:
        - iconID: 图标ID.
        - skillName: 技能名，用于鼠标滑过时显示对应的技能.
        '''
        self.withImage = True
        self.iconID = iconID
        self.skillName = skillName

    def __init__(self, skill, rank):
        '''
        初始化.
        params:
        - skill: 技能统计的结果.
        - rank: 排名列表.
        '''
        self.withImage = False
        self.attrib = []
        self.skill = skill
        self.rank = rank

class HealerDisplayWindow(Window):
    '''
    治疗复盘窗口基类，实现部分通用功能.
    '''

    def getMaskName(self, name):
        '''
        获取名称打码的结果。事实上只需要对统计列表中的玩家打码.
        params:
        - name: 打码之前的玩家名.
        '''
        s = name.strip('"')
        if s == "":
            return s
        elif self.mask == 0:
            return s
        else:
            return s[0] + '*' * (len(s) - 1)

    def exportEquipment(self):
        '''
        导出装备信息到剪贴板.
        '''
        copyText = self.result["equip"]["raw"]
        pyperclip.copy(copyText)
        messagebox.showinfo(title='提示', message='复制成功！')

    def OpenInWeb(self):
        '''
        打开网页版的复盘界面.
        '''
        url = get_logs_url('/%s/%d' % (self.occ, self.result["overall"]["shortID"]))
        webbrowser.open(url)

    def renderOverall(self):
        '''
        渲染全局信息(Part 1).
        '''
        window = self.window
        # Part 1: 全局
        frame1 = tk.Frame(window, width=200, height=230, highlightthickness=1, highlightbackground=self.themeColor)
        frame1.place(x=10, y=10)
        frame1sub = tk.Frame(frame1)
        frame1sub.place(x=0, y=0)
        tb = TableConstructor(self.config, frame1sub)
        tb.AppendContext("复盘版本：", justify="right")
        tb.AppendContext(self.result["overall"]["edition"])
        tb.EndOfLine()
        tb.AppendContext("玩家ID：", justify="right")
        tb.AppendContext(self.result["overall"]["playerID"], color=self.themeColor)
        tb.EndOfLine()
        tb.AppendContext("服务器：", justify="right")
        tb.AppendContext(self.result["overall"]["server"])
        tb.EndOfLine()
        tb.AppendContext("战斗时间：", justify="right")
        tb.AppendContext(self.result["overall"]["battleTimePrint"])
        tb.EndOfLine()
        tb.AppendContext("生成时间：", justify="right")
        tb.AppendContext(self.result["overall"]["generateTimePrint"])
        tb.EndOfLine()
        tb.AppendContext("地图：", justify="right")
        tb.AppendContext(self.result["overall"]["map"])
        tb.EndOfLine()
        bossPrint = self.result["overall"]["boss"]
        if self.result["overall"].get("win", 1) == 0:
            bossPrint = bossPrint + "(未通关)"
        tb.AppendContext("首领：", justify="right")
        tb.AppendContext(bossPrint, color="#ff0000")
        tb.EndOfLine()
        tb.AppendContext("人数：", justify="right")
        tb.AppendContext("%.2f"%self.result["overall"].get("numPlayer", 0))
        tb.EndOfLine()
        tb.AppendContext("战斗时长：", justify="right")
        tb.AppendContext(self.result["overall"]["sumTimePrint"])
        tb.EndOfLine()
        tb.AppendContext("数据种类：", justify="right")
        status = self.result["overall"].get("attributeStatus", {})
        estimated = status.get("status") == "estimated" or bool(status.get("estimatedPlayers"))
        if estimated:
            warning = status.get("warning", EQUIPMENT_FALLBACK_WARNING)
            if status.get("status") == "incomplete" and status.get("reason"):
                warning += "\n" + status["reason"]
            tb.AppendHeader("%s/rDPS参考" % self.result["overall"]["dataType"], warning, color="#995500")
        elif is_effect_warning_only(status):
            tb.AppendHeader("%s/rDPS参考" % self.result["overall"]["dataType"],
                            "部分装备特效尚未核验；rDPS 与表现分按现有模型计算，仅供参考。", color="#995500")
        elif status.get("status") == "incomplete":
            tb.AppendHeader("%s/rDPS待校准" % self.result["overall"]["dataType"],
                            status.get("reason", "装备或目标属性缺少验证数据。"), color="#995500")
        else:
            tb.AppendContext(self.result["overall"]["dataType"])
        tb.EndOfLine()

    def renderEquipment(self):
        '''
        渲染装备信息(Part 2).
        '''
        window = self.window
        # Part 2: 装备
        frame2 = tk.Frame(window, width=170, height=230, highlightthickness=1, highlightbackground=self.themeColor)
        frame2.place(x=220, y=10)
        frame2sub = tk.Frame(frame2)
        frame2sub.place(x=0, y=0)
        if self.result["equip"]["available"] == 0:
            text = EQUIPMENT_FALLBACK_WARNING + "。\n在进入战斗后打开团队装分面板即可获取。\n如果是第一视角也可以自动获取。"
            tk.Label(frame2, text=text, justify="left", wraplength=160).place(x=0, y=0)
        else:
            tb = TableConstructor(self.config, frame2sub)
            tb.AppendContext("装备分数：", justify="right")
            color4 = "#000000"
            if "大橙武" in self.result["equip"]["sketch"]:
                color4 = "#ffcc00"
            tb.AppendContext("%s"%self.result["equip"]["score"], color=color4)
            tb.EndOfLine()
            tb.AppendContext("详情：", justify="right")
            tb.AppendContext(self.result["equip"]["sketch"])
            tb.EndOfLine()
            # tb.AppendContext("强化：", justify="right")
            # tb.AppendContext(self.result["equip"].get("forge", ""))
            # tb.EndOfLine()
            tb.AppendContext("根骨：", justify="right")
            tb.AppendContext("%d"%self.result["equip"]["spirit"])
            tb.EndOfLine()
            tb.AppendContext("治疗量：", justify="right")
            tb.AppendContext("%d(%d)"%(self.result["equip"]["heal"], self.result["equip"]["healBase"]))
            tb.EndOfLine()
            tb.AppendContext("会心：", justify="right")
            tb.AppendContext("%s(%d)"%(self.result["equip"]["critPercent"], self.result["equip"]["crit"]))
            tb.EndOfLine()
            tb.AppendContext("会心效果：", justify="right")
            tb.AppendContext("%s(%d)"%(self.result["equip"]["critpowPercent"], self.result["equip"]["critpow"]))
            tb.EndOfLine()
            tb.AppendContext("加速：", justify="right")
            tb.AppendContext("%s(%d)"%(self.result["equip"]["hastePercent"], self.result["equip"]["haste"]))
            tb.EndOfLine()
            b2 = tk.Button(frame2, text='导出', height=1, command=self.exportEquipment)
            b2.place(x=110, y=180)

    def renderHeal(self):
        '''
        渲染治疗信息(Part 3).
        '''
        window = self.window
        # Part 3: 治疗
        frame3 = tk.Frame(window, width=340, height=150, highlightthickness=1, highlightbackground=self.themeColor)
        frame3.place(x=400, y=10)
        records = self.result["healer"]["table"]
        available = sword_numbers(records) if self.result["overall"].get("boss") == "田承嗣" else set()
        selected = tk.IntVar(master=frame3)
        if available:
            controls = tk.Frame(frame3)
            controls.place(x=0, y=0)
            for n in sorted({0, *available}):
                title = f"查看剑{n}" if n else "查看全程"
                tk.Radiobutton(controls, text=title, variable=selected, value=n,
                               command=lambda: populate()).pack(side="left")
            canvas = tk.Canvas(frame3, width=320, height=124, highlightthickness=0)
            canvas.place(x=0, y=22)
            scroll = tk.Scrollbar(frame3, command=canvas.yview)
            scroll.place(relx=1, y=22, height=124, anchor="ne")
            canvas.configure(yscrollcommand=scroll.set)
            frame3sub = tk.Frame(canvas)
            canvas.create_window((0, 0), window=frame3sub, anchor="nw")
            frame3sub.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        else:
            frame3sub = tk.Frame(frame3)
            frame3sub.place(x=0, y=0)
        metrics = (("rhps", "rHPS", "按承伤致死窗口分摊的团队治疗贡献。"),
                   ("thps", "tHPS", "使用当前首领和难度的标准参数计算个人轴疗。"),
                   ("hps", "面板HPS", "游戏面板口径的有效治疗。"),
                   ("ohps", "oHPS", "含溢出的总治疗。"))
        displayer = SingleSkillDisplayer(self.result["skill"], self.rank)

        def populate():
            for child in frame3sub.winfo_children():
                child.destroy()
            tb = TableConstructor(self.config, frame3sub)
            tb.AppendHeader("玩家名", "", width=13)
            n = selected.get()
            rows = [record for record in records if sword_number(record) == n]
            columns = [column for column in metrics if not n or any(column[0] in row for row in rows)]
            for _, title, description in columns:
                tb.AppendHeader(title, description)
            tb.EndOfLine()
            for record in rows:
                tb.AppendContext(self.getMaskName(healer_name(record)), color=getColor(record["occ"]), width=13)
                for key, _, _ in columns:
                    legacy = {"hps": "healEff", "ohps": "heal"}.get(key)
                    value = record.get(key, record.get(legacy, "—"))
                    if not n and record["name"] == self.result["overall"]["playerID"] and value != "—":
                        num, percent, color = displayer.getSkillPercent("healer", key)
                        tip = "排名：%d%%\n数量：%d" % (percent, num) if num > 0 else "排名未知"
                        tb.AppendHeader(value, tip, color=color)
                    else:
                        tb.AppendContext(value)
                tb.EndOfLine()
            if available:
                canvas.yview_moveto(0)

        populate()

    def renderQx(self):
        '''
        渲染奇穴信息(Part 4).
        '''
        window = self.window
        # Part 4: 奇穴
        frame4 = tk.Frame(window, width=340, height=70, highlightthickness=1, highlightbackground=self.themeColor)
        frame4.place(x=400, y=170)
        text = format_qixue(self.result.get("qixue"))
        tk.Label(frame4, text=text, justify="left", wraplength=330).place(x=0, y=0)

    def renderSkill(self):
        '''
        渲染技能信息，需要派生类实现(Part 5).
        '''
        pass

    def renderReplay(self):
        '''
        渲染回放信息，需要派生类实现(Part 6).
        '''
        pass

    def renderTeam(self):
        '''
        渲染团队信息，需要派生类实现(Part 7).
        '''
        pass

    def openReviewerWindow(self):
        '''
        打开专案组窗口.
        '''
        self.reviewerWindow.start()

    def openHelp(self):
        '''
        打开心法的介绍网页.
        '''
        url = "https://www.jx3box.com/bps/31349"
        webbrowser.open(url)

    def renderRate(self):
        '''
        渲染评分信息，需要派生类实现(Part 8).
        '''
        window = self.window
        # Part 8: 打分
        frame8 = tk.Frame(window, width=210, height=200, highlightthickness=1, highlightbackground=self.themeColor)
        frame8.place(x=320, y=620)

        if "review" in self.result:
            # 支持专案组模块
            status = self.result.get("overall", {}).get("attributeStatus", {})
            reference = status.get("status") in ("incomplete", "estimated") or bool(status.get("estimatedPlayers"))
            tk.Label(frame8, text="参考评分：" if reference else "综合评分：").place(x=30, y=20)
            score = self.result["review"]["score"]
            descText = "仅供参考，不参与正式排名。" if reference else "排名未知"
            color = "#aaaaaa"
            # if "numReplays" in self.result["overall"]:
            #     numReplays = self.result["overall"]["numReplays"]
            #     scoreRank = self.result["overall"]["scoreRank"]
            #     descText = "排名：%d%%\n数量：%d" % (scoreRank, numReplays)
            #     color = getRankColor(scoreRank)

            if not reference and self.rank["review"]["score"]["num"] > 0:
                numReplays = self.rank["review"]["score"]["num"]
                scoreRank = self.rank["review"]["score"]["percent"]
                descText = "排名：%d%%\n数量：%d" % (scoreRank, numReplays)
                color = getRankColor(scoreRank)

            scoreLabel = tk.Label(frame8, text="%d" % score, fg=color)
            scoreLabel.place(x=100, y=20)
            ToolTip(scoreLabel, descText)

            numReview = self.result["review"]["num"]
            tk.Label(frame8, text="共有%d条手法建议。" % numReview).place(x=30, y=50)
            b2 = tk.Button(frame8, text='在[专案组]中查看', height=1, command=self.openReviewerWindow)
            b2.place(x=60, y=80)
            # tk.Label(frame8, text="本模块仅可作为提高手法的参考，").place(x=20, y=110)
            # tk.Label(frame8, text="请勿使用本模块出警！").place(x=20, y=130)
            tk.Label(frame8, text="本模块所用的内容基于早期版本，").place(x=20, y=110)
            tk.Label(frame8, text="可能已经失效，仅供参考！").place(x=20, y=130)
            b3 = tk.Button(frame8, text='心法帮助', height=1, command=self.openHelp)
            b3.place(x=80, y=160)
            self.reviewerWindow = ReviewerWindow(self.result, self.themeColor)
        else:
            tk.Label(frame8, text="复盘生成时的版本尚不支持此功能。").place(x=10, y=20)

    def renderAdvertise(self):
        '''
        渲染广告信息，需要派生类实现(Part 9).
        '''
        pass

    def initWindow(self):
        '''
        对窗口进行初始化.
        '''
        window = tk.Toplevel()
        self.window = window
        window.geometry('750x900')
        window.title(self.title)
        window.protocol('WM_DELETE_WINDOW', self.final)

    def loadWindow(self):
        '''
        使用tkinter绘制详细复盘窗口。
        '''
        self.initWindow()
        self.renderOverall()
        self.renderEquipment()
        self.renderHeal()
        self.renderQx()
        self.renderSkill()
        self.renderReplay()
        self.renderTeam()
        self.renderRate()
        self.renderAdvertise()
        if hasattr(self, 'replayTimeline'):
            self.replayTimeline.fit_window()

    def setThemeColor(self, color):
        '''
        设置主题色，用于界面展示.
        params:
        - color: 主题色
        '''
        self.themeColor = color

    def __init__(self, config, result):
        '''
        初始化.
        params:
        - config: 设置类.
        - result: 复盘逻辑返回的结果.
        '''
        super().__init__()
        self.config = config
        self.mask = self.config.item["general"]["mask"]
        self.result = result["result"]
        self.rank = result["rank"]
        self.themeColor = "#000000"  # 默认为黑色
