# Created by moeheart at 07/30/2022
# 数值统计的窗口文件.

import tkinter as tk
from tkinter import ttk
import os
import re
from Constants import HEALING_GUIDE_URL
from tools.Functions import *
import threading
from tkinter import messagebox
from tools.StaticJson import *
from functools import partial
from replayer.TableConstructor import ToolTip
from window.Window import Window
from window.SwordHealingView import healer_name, healing_players, sword_number, sword_numbers
from equip.EquipmentFallback import EQUIPMENT_FALLBACK_WARNING
from tools.RecordQuality import is_effect_warning_only
import webbrowser

class CombatTrackerWindow(Window):
    '''
    专案组窗口的展示类.
    '''

    def handler_adaptor(self, fun,  **kwds):
        return lambda event, fun=fun, kwds=kwds: fun(event, **kwds)

    def handler(self, event, id, stat):
        """事件处理函数"""
        self.setPlayer(id, stat)

    def show_right_help(self):
        explanations = {
            "thps": "按同一目标的掉血与治疗时间匹配，使用首领和难度指定的标准半衰期和份额。",
            "hps": "按游戏治疗面板统计有效治疗。",
            "ohps": "统计含溢出的总治疗。",
        }
        if self.stat == "rhps":
            revision = self.data.get("modelRevision", 1)
            if revision >= 5:
                detail = "按每名受击队员的承伤确定窗口。窗内的普通治疗按各治疗者的治疗原量占比分配贡献，包括过量治疗。"
            elif revision >= 2:
                detail = "按每名受击队员的承伤确定窗口。各治疗者分别按虚拟血条能补的缺口计算治疗量，再按比例分配贡献。"
            else:
                detail = "本场采用早期 rHPS 算法，按队员的掉血与回满状态结算团队治疗贡献。"
            messagebox.showinfo(title=self.rightTitle.cget("text"), message=detail)
        elif self.stat in explanations:
            messagebox.showinfo(title=self.rightTitle.cget("text"), message=explanations[self.stat])
        elif self.stat in ["rdps", "ndps", "mrdps", "mndps"]:
            url = "https://www.jx3box.com/bps/48857"
            webbrowser.open(url)
        else:
            messagebox.showinfo(title='注意', message="暂时没有详细说明！")

    def setStat(self, stat):
        '''
        使左半部分显示指定的统计类型.
        '''
        self.stat = stat
        titles = {"rhps": "rHPS", "thps": "tHPS", "hps": "面板HPS", "ohps": "oHPS",
                  "rdps": "rDPS", "ndps": "nDPS", "mrdps": "mrDPS", "mndps": "mnDPS"}
        self.rightTitle.configure(text=titles[stat])
        data = getattr(self.act, stat, {}) or {}
        is_healing = stat in ("rhps", "thps")
        if is_healing:
            self.healingGuideButton.place(x=275, y=10)
        else:
            self.healingGuideButton.place_forget()
        players = healing_players(data) if is_healing else data.get("player", {})
        boss = getattr(getattr(self.act, "info", None), "boss", None)
        is_tian = boss == "田承嗣" or getattr(self.act, "rhps", {}).get("swordAnalysisRevision")
        numbers = sword_numbers(players.values()) if is_healing and is_tian else set()
        sword = self.swordView.get() if numbers else 0
        if sword and sword not in numbers:
            sword = 0
            self.swordView.set(0)
        for n, button in getattr(self, "swordButtons", {}).items():
            if numbers and (n == 0 or n in numbers):
                button.grid(row=0, column=n)
            else:
                button.grid_remove()
        self.data = dict(data, player={pid: row for pid, row in players.items()
                                     if not is_healing or sword_number(row) == sword})
        estimated = data.get("status") == "estimated" or bool(data.get("estimatedPlayers"))
        if estimated or is_effect_warning_only(data):
            self.rightTitle.configure(text="%s：仅供参考" % self.rightTitle.cget("text"))
        elif data.get("status") == "incomplete":
            self.rightTitle.configure(text="%s：待校准" % stat)
            for table in (self.table, self.table2):
                for row in table:
                    for cell in row:
                        cell.configure(text="")
            self.table[0][0].configure(text="50级属性待校准")
            self.highlightPlayer = ""
        dataT = []
        for key, row in self.data.get("player", {}).items():
            dataT.append([key, row])
        dataT.sort(key=lambda x: -x[1].get("sumPerSec", x[1].get("hps", 0)))

        max = 0
        maxID = ""
        highlightAppear = 0

        for i in range(len(self.bars)):
            if i < len(dataT):
                name = healer_name(dataT[i][1]) if sword else dataT[i][1]["name"]
                self.bars[i][0].configure(text=name)
                if "hps" in dataT[i][1]:
                    value = dataT[i][1]["hps"]
                else:
                    value = dataT[i][1]["dps"]
                self.bars[i][2].configure(text="%d" % value)
                if max == 0:
                    max = value
                    maxID = dataT[i][0]
                rate = value / max if max else 0
                self.bars[i][1]['value'] = rate
                occ = dataT[i][1]["occ"]

                if occ.endswith("w"):
                    occ = occ[:-1]
                if occ[-1] in ["d", "t", "h", "p", "m"]:
                    occ = occ[:-1]
                self.bars[i][1].configure(style="bar%s.Horizontal.TProgressbar" % occ)
                self.bars[i][1].bind('<Button-1>', self.handler_adaptor(self.handler, id=dataT[i][0], stat=stat))
                self.bars[i][3] = dataT[i][0]
                if dataT[i][0] == self.highlightPlayer:
                    highlightAppear = 1
            else:
                self.bars[i][0].configure(text="")
                self.bars[i][2].configure(text="")
                self.bars[i][1]['value'] = 0
                self.bars[i][3] = ""

        if highlightAppear:
            self.setPlayer(self.highlightPlayer, stat)
        elif maxID != "":
            self.setPlayer(maxID, stat)

    def setPlayer(self, id, stat):
        '''
        使右半部分显示对应玩家的统计类型.
        '''
        data = self.data
        if id not in data["player"]:
            return
        player = data["player"][id]
        duration = player.get("adjustedTime", self.act.time) if sword_number(player) else self.act.time
        dataT = []
        for key in data["player"][id].get("namedSkill", {}):
            dataT.append([key, data["player"][id]["namedSkill"][key]])
        dataT.sort(key=lambda x: -x[1]["sum"])
        for i in range(50):
            if i < len(dataT):
                name = dataT[i][0]
                self.table[i][0].configure(text=name)
                num = dataT[i][1]["num"]
                self.table[i][1].configure(text="%d" % num)
                sum = dataT[i][1]["sum"]
                self.table[i][2].configure(text="%d" % sum)
                sumPerSec = int(sum / duration * 1000) if duration else 0
                self.table[i][3].configure(text="%d" % sumPerSec)
                percent = dataT[i][1]["percent"]
                self.table[i][4].configure(text=parseCent(percent) + '%')
            else:
                self.table[i][0].configure(text="")
                self.table[i][1].configure(text="")
                self.table[i][2].configure(text="")
                self.table[i][3].configure(text="")
                self.table[i][4].configure(text="")

        dataT = []
        show = "namedTarget"
        if stat in ["rdps", "mrdps"]:
            show = "namedSource"
            self.header2[1].configure(text="覆盖率")
        else:
            self.header2[1].configure(text="次数")


        # print(data["player"][id][show])
        for key in data["player"][id].get(show, {}):
            dataT.append([key, data["player"][id][show][key]])
        dataT.sort(key=lambda x: -x[1]["sum"])
        for i in range(50):
            if i < len(dataT):
                name = dataT[i][0]
                self.table2[i][0].configure(text=name)

                if show == "namedSource":
                    cover = dataT[i][1].get("cover", -1)
                    if cover == -1:
                        coverStr = "N/A"
                    else:
                        coverStr = parseCent(cover) + '%'
                    self.table2[i][1].configure(text=coverStr)
                else:
                    num = dataT[i][1]["num"]
                    self.table2[i][1].configure(text="%d" % num)

                sum = dataT[i][1].get("sum", -1)
                if sum == -1:
                    self.table2[i][2].configure(text="N/A")
                    self.table2[i][3].configure(text="N/A")
                else:
                    self.table2[i][2].configure(text="%d" % sum)
                    sumPerSec = int(sum / duration * 1000) if duration else 0
                    self.table2[i][3].configure(text="%d" % sumPerSec)

                percent = dataT[i][1].get("percent", -1)
                if percent == -1:
                    self.table2[i][4].configure(text="N/A")
                else:
                    self.table2[i][4].configure(text=parseCent(percent) + '%')
            else:
                self.table2[i][0].configure(text="")
                self.table2[i][1].configure(text="")
                self.table2[i][2].configure(text="")
                self.table2[i][3].configure(text="")
                self.table2[i][4].configure(text="")

        for i in range(len(self.bars)):
            if self.bars[i][3] == id:
                self.bars[i][0].configure(bg='#777777')
                self.bars[i][2].configure(bg='#777777')
            else:
                self.bars[i][0].configure(bg='#f0f0f0')
                self.bars[i][2].configure(bg='#f0f0f0')
        self.highlightPlayer = id

        effective = data.get("effectiveTime", self.act.time)
        sumTime = parseTime(player.get("sumTime", self.act.time) / 1000)
        effectiveTime = parseTime(player.get("effectiveTime", effective) / 1000)
        adjustedTime = parseTime(player.get("adjustedTime", effective) / 1000)
        self.middleLabel.configure(text="总时间：%s  有效时间：%s  调整时间：%s" % (sumTime, effectiveTime, adjustedTime))

    def loadWindow(self):
        '''
        使用tkinter绘制窗口。
        '''

        window = tk.Toplevel()
        window.title('战斗统计')
        window.geometry('1140x750')
        window.protocol('WM_DELETE_WINDOW', self.final)
        self.window = window
        status = getattr(self.act, "rdpsStatus", {})
        estimated = status.get("status") == "estimated" or bool(status.get("estimatedPlayers"))
        warnings = []
        if estimated:
            warnings.append(status.get("warning", EQUIPMENT_FALLBACK_WARNING))
        if is_effect_warning_only(status):
            warnings.append("部分装备特效尚未核验，rDPS 按现有模型估算。")
        elif status.get("status") == "incomplete" and status.get("reason"):
            warnings.append(status["reason"])
        self.attributeWarningLabel = tk.Label(window, text="\n".join(warnings), fg="#995500",
                                             justify="left", wraplength=1120)
        self.attributeWarningLabel.place(x=10, y=720)
        if len(warnings) > 1:
            window.geometry('1140x780')

        # 柱状图部分

        frameUp = tk.Frame(window, width=560, height=700)
        frameUp.place(x=0, y=0)

        frameButtons = tk.Frame(frameUp, width=560, height=50)
        frameButtons.place(x=0, y=0)
        choices = tk.Frame(frameButtons)
        choices.place(x=30, y=0)
        self.swordView = tk.IntVar(master=window)
        self.swordButtons = {
            n: tk.Radiobutton(choices, text=title, variable=self.swordView, value=n,
                              command=lambda: self.setStat(self.stat))
            for n, title in enumerate(("查看全程", "查看剑1", "查看剑2"))
        }

        for x, stat, title, description in (
                (30, "rhps", "rHPS", "团队治疗贡献。点击右侧标题可查看本场采用的计分规则。"),
                (80, "thps", "tHPS", "使用当前首领和难度的标准参数计算个人轴疗。"),
                (130, "hps", "面板HPS", "游戏面板口径的有效治疗。"),
                (180, "ohps", "oHPS", "包含溢出的总治疗。")):
            button = tk.Button(frameButtons, text=title, height=1, command=partial(self.setStat, stat), bg='#00ff77')
            ToolTip(button, description)
            button.place(x=x, y=20)
        f = partial(self.setStat, "rdps")
        b5 = tk.Button(frameButtons, text='rDPS', height=1, command=f, bg='#ff7777')
        ToolTip(b5, "全称raid DPS，是将伤害值中的增益部分转移给增益来源后得到的值。\nrDPS可以反映各种增益的强度，并且适用于对比不同战斗中的表现。")
        b5.place(x=280, y=20)
        f = partial(self.setStat, "ndps")
        b6 = tk.Button(frameButtons, text='nDPS', height=1, command=f, bg='#ff7777')
        ToolTip(b6, "全称natrual DPS，指自然计算所有伤害的值。\nnDPS会受到各种增益的影响，且不能反映自身对团队的增益，因此只能用来计算全团伤害与BOSS血量的比较。")
        b6.place(x=330, y=20)
        f = partial(self.setStat, "mrdps")
        b7 = tk.Button(frameButtons, text='mrDPS', height=1, command=f, bg='#ff7777')
        ToolTip(b7, "全称main-target raid DPS，是只考虑主目标的rDPS。\n如果有些阶段只能转火、打分身、打双目标，则这个阶段没有主目标。\n用于衡量单体与群攻的差别。")
        b7.place(x=380, y=20)
        f = partial(self.setStat, "mndps")
        b8 = tk.Button(frameButtons, text='mnDPS', height=1, command=f, bg='#ff7777')
        ToolTip(b8, "全称main-target natrual DPS，是只考虑主目标的nDPS。\n如果有些阶段只能转火、打分身、打双目标，则这个阶段没有主目标。\n用于衡量单体与群攻的差别。")
        b8.place(x=440, y=20)

        rhps = getattr(self.act, "rhps", {}) or {}
        row_count = max(30, len(rhps.get("player", {})))
        canvas = tk.Canvas(frameUp, width=560, height=650)
        canvas.place(x=0, y=50)  # 放置canvas的位置
        frameBar = tk.Frame(canvas)  # 把frame放在canvas里
        frameBar.place(width=540, height=650) #frame的长宽，和canvas差不多的
        vbar = tk.Scrollbar(canvas, orient=tk.VERTICAL) #竖直滚动条
        vbar.place(x=540, width=20, height=650)
        vbar.configure(command=canvas.yview)
        canvas.config(yscrollcommand=vbar.set)  # 设置
        canvas.create_window((0, 0), window=frameBar, anchor="nw")
        frameBar.bind("<Configure>", lambda event, area=canvas: area.configure(scrollregion=area.bbox("all")))

        s = ttk.Style()
        s.theme_use('clam')
        s.configure("TProgressbar", thickness=30)
        for i in [0,1,2,3,4,5,6,7,8,9,10,21,22,23,24,25,211,212,213,214,215,34]:
            color = getColor(str(i))
            s.configure("bar%d.Horizontal.TProgressbar" % i, background=color, lightcolor=color,
                darkcolor=color)

        self.frameBar = frameBar
        self.bars = []
        for i in range(row_count):
            frameSingleBar = tk.Frame(frameBar)
            name = tk.Label(frameSingleBar, text="placeholder", width=20)
            name.grid(row=0, column=0)

            progressBar = ttk.Progressbar(frameSingleBar, style="bar0.Horizontal.TProgressbar",
                                          orient="horizontal", length=200)
            progressBar['maximum'] = 1
            progressBar['value'] = 0.5
            progressBar.grid(row=0, column=1)

            value = tk.Label(frameSingleBar, text="0", width=20)
            value.grid(row=0, column=2)

            frameSingleBar.grid(row=i, column=0)
            self.bars.append([name, progressBar, value, "", frameSingleBar])

        # 时间部分
        frameMiddle = tk.Frame(window, width=560, height=20)
        frameMiddle.place(x=0, y=700)
        self.middleLabel = tk.Label(frameMiddle, text="test")
        self.middleLabel.place(x=100, y=0)

        # 列表部分
        frameDown = tk.Frame(window, width=560, height=350)
        frameDown.place(x=560, y=0)

        l = tk.Label(frameDown, text="Title", font=('Arial', 18))
        l.place(x=50, y=0)
        self.rightTitle = l

        b = tk.Button(frameDown, text='详细介绍', height=1, command=self.show_right_help)
        b.place(x=430, y=10)
        self.healingGuideButton = tk.Button(frameDown, text='rHPS 与 tHPS 说明',
                                           command=lambda: webbrowser.open(HEALING_GUIDE_URL))

        canvas = tk.Canvas(frameDown, width=560, height=350, scrollregion=(0, 0, 540, 24*50)) #创建canvas
        canvas.place(x=0, y=50)  # 放置canvas的位置
        frameTable = tk.Frame(canvas)  # 把frame放在canvas里
        frameTable.place(width=540, height=350) #frame的长宽，和canvas差不多的
        vbar = tk.Scrollbar(canvas, orient=tk.VERTICAL) #竖直滚动条
        vbar.place(x=540, width=20, height=350)
        vbar.configure(command=canvas.yview)
        canvas.config(yscrollcommand=vbar.set)  # 设置
        canvas.create_window((270, 24*50*0.5), window=frameTable)  #create_window

        l1 = tk.Label(frameTable, text="名称")
        l1.grid(row=0, column=0)
        l2 = tk.Label(frameTable, text="次数")
        l2.grid(row=0, column=1)
        l3 = tk.Label(frameTable, text="数值")
        l3.grid(row=0, column=2)
        l4 = tk.Label(frameTable, text="每秒")
        l4.grid(row=0, column=3)
        l5 = tk.Label(frameTable, text="比例")
        l5.grid(row=0, column=4)
        self.header1 = [l1, l2, l3, l4, l5]
        self.table = []
        for i in range(50):
            l1 = tk.Label(frameTable, text="xxx", width=20)
            l1.grid(row=i+1, column=0)
            l2 = tk.Label(frameTable, text="xxx", width=10)
            l2.grid(row=i+1, column=1)
            l3 = tk.Label(frameTable, text="xxx", width=15)
            l3.grid(row=i+1, column=2)
            l4 = tk.Label(frameTable, text="xxx", width=10)
            l4.grid(row=i+1, column=3)
            l5 = tk.Label(frameTable, text="xxx", width=10)
            l5.grid(row=i+1, column=4)
            self.table.append([l1, l2, l3, l4, l5])

        frameDown2 = tk.Frame(window, width=560, height=350)
        frameDown2.place(x=560, y=350)

        canvas = tk.Canvas(frameDown2, width=560, height=350, scrollregion=(0, 0, 540, 24*50)) #创建canvas
        canvas.place(x=0, y=50)  # 放置canvas的位置
        frameTable2 = tk.Frame(canvas)  # 把frame放在canvas里
        frameTable2.place(width=540, height=350) #frame的长宽，和canvas差不多的
        vbar = tk.Scrollbar(canvas, orient=tk.VERTICAL) #竖直滚动条
        vbar.place(x=540, width=20, height=350)
        vbar.configure(command=canvas.yview)
        canvas.config(yscrollcommand=vbar.set)  # 设置
        canvas.create_window((270, 24*50*0.5), window=frameTable2)  #create_window

        l1 = tk.Label(frameTable2, text="技能")
        l1.grid(row=0, column=0)
        l2 = tk.Label(frameTable2, text="次数")
        l2.grid(row=0, column=1)
        l3 = tk.Label(frameTable2, text="数值")
        l3.grid(row=0, column=2)
        l4 = tk.Label(frameTable2, text="每秒")
        l4.grid(row=0, column=3)
        l5 = tk.Label(frameTable2, text="比例")
        l5.grid(row=0, column=4)
        self.header2 = [l1, l2, l3, l4, l5]
        self.table2 = []
        for i in range(50):
            l1 = tk.Label(frameTable2, text="xxx", width=20)
            l1.grid(row=i+1, column=0)
            l2 = tk.Label(frameTable2, text="xxx", width=10)
            l2.grid(row=i+1, column=1)
            l3 = tk.Label(frameTable2, text="xxx", width=15)
            l3.grid(row=i+1, column=2)
            l4 = tk.Label(frameTable2, text="xxx", width=10)
            l4.grid(row=i+1, column=3)
            l5 = tk.Label(frameTable2, text="xxx", width=10)
            l5.grid(row=i+1, column=4)
            self.table2.append([l1, l2, l3, l4, l5])

        self.setStat("rhps")

    def __init__(self, act):
        '''
        构造方法.
        '''
        super().__init__()
        self.act = act
        self.highlightPlayer = ""
        self.stat = "rhps"
