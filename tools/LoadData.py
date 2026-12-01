# Created by moeheart at 09/06/2021
# 读取数据的方法库，维护从jx3dat, jcl读取数据的方法。

import re


_SCALAR = r"(?:-?[0-9]+|true|false)"
_INDEXED = rf"\[-?[0-9]+\]={_SCALAR}"
# JCL 13 has ten fields, with an optional validity flag. JCL 21 has eight
# scalar fields followed by the combat-result table. Other layouts use the Lua reader.
_BUFF_TABLE = re.compile(rf"\{{({_SCALAR}(?:,{_SCALAR}){{9,10}})\}}\r?")
_SKILL_TABLE = re.compile(rf"\{{({_SCALAR}(?:,{_SCALAR}){{7}}),"
                         rf"\{{((?:{_INDEXED}(?:,{_INDEXED})*)?)\}}\}}\r?")
_RESULT_FIELD = re.compile(rf"\[(-?[0-9]+)\]=({_SCALAR})")
_POSITIONS = tuple(str(index) for index in range(1, 12))


class LuaTableAnalyserToDict():
    '''
    LuaTable到dict形式的python dict的解析类，中间维护一个显示百分比的算法。
    dict形式更能还原LuaTable原本的结构，只使用字典，不再有数组形式.
    '''

    def parseLuatable(self, n, maxn):
        '''
        递归地将Luatable转为dict.
        注意字符串存储在类本身的self.s中，在递归中复用，为了节省空间
        params:
        - n: 起始位置.
        - maxn: 字符串长度.
        returns:
        - nowDict: 结果dict.
        - nowi: 当前递归的结束位置.
        '''

        nowi = n
        nowDict = {}
        nowKey = ""
        nowItem = ""
        nowLabel = 1
        keyStart = 0
        keyQuote = 0
        keyDash = 0

        while True:
            if nowi > self.nextI:
                self.lastPercent += 1
                if self.hasWindow:
                    self.window.setNotice({"t2": "已读取：%d%%" % self.lastPercent, "c2": "#0000ff",
                                           "readPercent": self.lastPercent})
                self.nextI = int((self.lastPercent + 1) * self.maxn / 100)

            c = self.s[nowi]
            if c == "[" and keyQuote != 1:
                keyStart = 1
            elif c == "{" and keyQuote != 1:
                jdata, pn = self.parseLuatable(nowi + 1, maxn)
                nowi = pn
                nowItem = jdata
            elif keyStart == 1:
                if c == "]":
                    keyStart = 0
                else:
                    nowKey += c
            elif keyStart == 0:
                if c == '\\':
                    keyDash = 1
                if c == '"' and not keyDash:
                    keyQuote = (keyQuote + 1) % 2
                if c != '\\':
                    keyDash = 0
                if c == "," and keyQuote != 1:
                    if nowKey != "":
                        nowDict[nowKey] = nowItem
                    else:
                        nowDict[str(nowLabel)] = nowItem
                    nowItem = ""
                    nowKey = ""
                    nowLabel += 1
                elif c == "}":
                    if nowItem != "":
                        if nowKey != "":
                            nowDict[nowKey] = nowItem
                        else:
                            nowDict[str(nowLabel)] = nowItem
                    return nowDict, nowi
                elif c != '=':
                    # print(c, nowItem)
                    nowItem += c
            nowi += 1
            if nowi >= maxn:
                break
        return nowDict, nowi

    def analyseJcl(self, kind, payload):
        """Read common Buff and skill layouts; preserve Lua spelling, including numeric keys."""
        if not self.hasWindow:
            if kind == "13":
                match = _BUFF_TABLE.fullmatch(payload)
                if match:
                    return dict(zip(_POSITIONS, match[1].split(",")))
            elif kind == "21":
                match = _SKILL_TABLE.fullmatch(payload)
                if match:
                    fields = dict(zip(_POSITIONS, match[1].split(",")))
                    fields["9"] = dict(_RESULT_FIELD.findall(match[2]))
                    return fields
        return self.analyse(payload, delta=1)

    def analyse(self, s, delta=8):
        '''
        进行转换.
        params:
        - s: 需要转换的字符串形式的luatable
        - delta: 偏移量，表示起始位置（自然读取时会用return 开始）
        returns:
        - res: 转换后的dict
        '''
        self.s = s
        self.lastPercent = 0
        self.maxn = len(self.s)
        self.nextI = int((self.lastPercent + 1) * self.maxn / 100)
        res, _ = self.parseLuatable(delta, self.maxn)
        self.s = ""
        return res

    def __init__(self, window=None):
        self.hasWindow = False
        if window is not None:
            self.hasWindow = True
            self.window = window

