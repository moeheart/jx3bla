# Created by moeheart at 08/30/2021
# 维护装备信息类.

import csv
import os
import re
import zlib
from collections.abc import Mapping
from functools import lru_cache

from tools.ResourcePath import get_resource_path
from tools.Attribute import CURRENT_GAME_EDITION
from tools.Names import EQUIPMENT_10090

# 10087 → 10090 只替换这批武器的 Magic5Type 引用，原词条本身不变。
# docs/160/evidence/dongfang10132/weapon-evidence.json 记录 488 件武器的核对结果。
WEAPON_STRAIN_10090 = {
    '7904': '22932', '21891': '39948', '11800': '38234', '32497': '39231',
    '35882': '52754', '39395': '39300', '40099': '89961', '33919': '33989',
}

KNOWN_NON_NUMERIC_EFFECTS = frozenset({
    "atExecuteScript", "atSetEquipmentRecipe", "atSkillEventHandler", "atSetEquipmentSkill",
})


def is_unmodeled_effect_warning(warning):
    if not isinstance(warning, str):
        return False
    source, separator, effect = warning.rpartition(": ")
    return bool(source and separator and effect in KNOWN_NON_NUMERIC_EFFECTS)


class _PackedEquipmentRows(Mapping):
    """Keep every equipment column, decoding only the rows queried by a replay."""

    block_size = 256

    def __init__(self):
        self._index = {}
        self._blocks = []
        # Cache byte blocks and row numbers, without retaining the mapping itself.
        unpack = lru_cache(maxsize=4)(lambda block: zlib.decompress(block).decode('utf-8').split('\n'))
        self._read = lru_cache(maxsize=512)(lambda block, row: unpack(block)[row].split('\t'))

    def add_file(self, scene, source):
        rows = []
        for line in source:
            row = line.rstrip('\n')
            item_id = row.split('\t', 1)[0]
            self._index[f'{scene},{item_id}'] = len(self._blocks) * self.block_size + len(rows)
            rows.append(row)
            if len(rows) == self.block_size:
                self._blocks.append(zlib.compress('\n'.join(rows).encode('utf-8'), 1))
                rows.clear()
        if rows:
            self._blocks.append(zlib.compress('\n'.join(rows).encode('utf-8'), 1))

    def __getitem__(self, key):
        block, row = divmod(self._index[key], self.block_size)
        return self._read(self._blocks[block], row)

    def __contains__(self, key):
        return key in self._index

    def __iter__(self):
        return iter(self._index)

    def __len__(self):
        return len(self._index)


class EquipmentInfo():
    '''
    装备信息类，包括属性的读取与获得。
    '''

    TABLE_DICTS = ('data', 'attrib', 'attribParameters', 'enchant', 'enchantNames',
                   'enchantAttributes', 'color', 'set', 'setNames', 'itemColor', 'headerID')
    RESOURCE_FILES = ('Custom_Trinket.tab', 'Custom_Armor.tab', 'Custom_Weapon.tab', 'attrib.tab',
                      'enchant.tab', 'item.txt', 'other.tab', 'Set.tab', 'StrengthableAttrib.tab')

    def openTextFile(self, path):
        '''
        兼容读取不同编码的静态资源文件。
        目前优先尝试 utf-8 / utf-8-sig，失败后回退到 gbk。
        '''
        path = get_resource_path(path)
        last_error = None
        for encoding in ["utf-8", "utf-8-sig", "gbk"]:
            try:
                f = open(path, 'r', encoding=encoding)
                f.readline()
                f.seek(0)
                return f
            except UnicodeDecodeError as e:
                last_error = e
                try:
                    f.close()
                except:
                    pass
            except LookupError as e:
                last_error = e
        if last_error is not None:
            raise last_error
        return open(path, 'r')

    def getAttribute(self, full_id, attribute):
        '''
        通过带标签的ID获取装备特定的属性。
        params:
        - full_id: 装备带标签的编号，例如6,12345.
        - attribute: 要查找的属性，必须是表头中的一项.
        returns:
        - 属性值
        '''
        if full_id not in self.data:
            return 0
        header_key = "%s,%s"%(full_id.split(',')[0], attribute)
        if header_key not in self.headerID:
            return 0
        return self.data[full_id][self.headerID[header_key]]

    def getFeature(self, full_id, refineLevel=0):
        '''
        通过装备ID获取关心的所有属性.

        params:
        - full_id: 装备带标签的编号，例如6,12345.
        returns:
        - 字典，为对应的装备属性列表.
        '''

        result = {}
        result["name"] = self.getAttribute(full_id, "Name")
        result["set"] = self.getAttribute(full_id, "SetID")
        if full_id not in self.data:
            raise KeyError("装备未收录于当前正式服底表: %s" % full_id)
        for i in range(1, 17):
            attribName = "Magic%dType"%i
            attribID = self.getAttribute(full_id, attribName)
            if i == 5 and self.useWeaponStrain10090 and full_id.startswith('8,'):
                attribID = WEAPON_STRAIN_10090.get(attribID, attribID)
            if attribID in ["", "0", 0, "atInvalid"]:
                continue
            attribRes = self.attrib[attribID]
            attributes = self.staticAttribute(attribRes[0], attribRes[1], "装备%s词条%s" % (full_id, attribID),
                                              self.attribParameters.get(attribID, {}).get('value2', ''))
            for name, value in attributes.items():
                # 当前客户端只精炼 Magic 词条；白字武器伤害、攻速、基础防御不参与。
                if name in self.strengthable:
                    rate = self.REFINE_PERMILLE[refineLevel]
                    value = (value * (1000 + rate) + 500) // 1000
                result[name] = result.get(name, 0) + value

        for i in range(1, 11):
            attribName = "Base%dType"%i
            attribType = self.getAttribute(full_id, attribName)
            attribVName = "Base%dMax"%i
            attribValue = self.getAttribute(full_id, attribVName)
            if attribValue in ["", "0", 0, "atInvalid"]:
                continue
            if attribType not in result:
                result[attribType] = int(attribValue)
            else:
                result[attribType] += int(attribValue)

        for i in range(1, 4):
            name = "DiamondAttributeID%d"%i
            result[name] = self.getAttribute(full_id, name)

        return result

    REFINE_PERMILLE = (0, 5, 13, 24, 38, 55, 75, 98, 124)

    def getGemAttribute(self, attribID, level):
        """返回已激活孔的属性；50级使用当前客户端 GetSlotAttrib 的数值流程。"""
        if not 1 <= level <= 8:
            raise ValueError("五行石等级超出1至8: %s" % level)
        name, value = self.attrib[attribID]
        attributes = self.staticAttribute(name, value, "镶嵌词条%s" % attribID)
        result = {}
        for name, value in attributes.items():
            # SO3ItemHouseX64.dll 1.6.0.9503 RVA 216C0：仅缩放 Value1Strable。
            # 原生依次做 double 乘法/除法，最后 cvttsd2si 向零截断，不能提前取整。
            if name in self.strengthable:
                factor = level * 0.195 if level <= 6 else (level * 0.65 - 3.2) * 1.3
                scaled = float(value) * factor
                scaled *= 1355.0
                scaled /= 27800.0
                value = int(scaled)
            result[name] = value
        return result

    def staticAttribute(self, name, value, source, value2=''):
        """只返回可直接相加的数值；脚本/技能效果 ID 不能充当面板数值。"""
        if not name or name == "atInvalid":
            return {}
        if name in KNOWN_NON_NUMERIC_EFFECTS:
            warning = "%s: %s" % (source, name)
            self.unsupportedEffects.add(warning)
            # Keep the exact effect identity. Its numeric-looking parameters
            # are IDs/levels, never character panel attributes. AttributeDisplay
            # resolves only audited identities in the actual kungfu context.
            self.effects.append({'type': name, 'value1': str(value or ''),
                                 'value2': str(value2 or ''), 'source': source,
                                 'warning': warning})
            return {}
        try:
            return {name: int(value or 0)}
        except (ValueError, TypeError):
            self.unsupportedEffects.add("%s: %s" % (source, name))
            return {}

    def readRows(self, path):
        with self.openTextFile(path) as source:
            yield from csv.DictReader(source, delimiter="\t")


    def loadSingleFile(self, path, scene):
        '''
        从文件中读取装备，并打上对应的标签保存在data中.
        params:
        - path: 文件路径
        - scene: 表的编号，可能是6,7,8
        '''
        with self.openTextFile(path) as f:
            first = next(f, None)
            header = first.strip('\n').split('\t') if first is not None else []
            if isinstance(self.data, _PackedEquipmentRows):
                self.data.add_file(scene, f)
            else:
                for line in f:
                    content = line.strip('\n').split('\t')
                    new_id = "%d,%s"%(scene, content[0])
                    self.data[new_id] = content

        for i in range(len(header)):
            header_key = "%d,%s"%(scene, header[i])
            self.headerID[header_key] = i

    def LoadFromStaticData(self):
        '''
        从解包中读取所有装备的属性。
        '''
        TRINKET_PATH = self.resourceRoot + '/Custom_Trinket.tab'
        ARMOR_PATH = self.resourceRoot + '/Custom_Armor.tab'
        WEAPON_PATH = self.resourceRoot + '/Custom_Weapon.tab'
        self.loadSingleFile(TRINKET_PATH, 6)
        self.loadSingleFile(ARMOR_PATH, 7)
        self.loadSingleFile(WEAPON_PATH, 8)

        ATTRIB_PATH = self.resourceRoot + '/attrib.tab'
        first = True
        with self.openTextFile(ATTRIB_PATH) as f:
            for line in f:
                if first:
                    first = False
                else:
                    content = line.strip('\n').split('\t')
                    self.attrib[content[0]] = [content[2], content[3]]  # 只记录最简单的形式
                    self.attribParameters[content[0]] = {'value2': content[5]}

        ENCHANT_PATH = self.resourceRoot + '/enchant.tab'
        # 以列名读取全部四条附魔效果；五彩石条件与普通附魔共用同一源表。
        for row in self.readRows(ENCHANT_PATH):
            self.enchantNames[row['ID']] = row['Name']
            self.enchantAttributes[row['ID']] = [
                (row.get('Attribute%dID' % i, ''), row.get('Attribute%dValue1' % i, ''),
                 row.get('Attribute%dValue2' % i, ''))
                for i in range(1, 5)
            ]
            self.enchant[row['ID']] = [
                row.get(column % i, '')
                for i in range(1, 4)
                for column in ('Attribute%dID', 'Attribute%dValue1', 'DiamondCount%d', 'DiamondIntensity%d')
            ]

        ITEM_PATH = self.resourceRoot + '/item.txt'
        first = True
        with self.openTextFile(ITEM_PATH) as f:
            for line in f:
                if first:
                    first = False
                else:
                    content = line.strip('\n').split('\t')
                    id = content[0]
                    text = content[5]
                    res = re.search("SpiStone ([0-9]+)", text)
                    if res:
                        number = res.group(1)
                        self.itemColor[id] = number

        OTHER_PATH = self.resourceRoot + '/other.tab'
        first = True
        with self.openTextFile(OTHER_PATH) as f:
            for line in f:
                if first:
                    first = False
                else:
                    content = line.strip('\n').split('\t')
                    if content[3] in self.itemColor:
                        self.color[content[0]] = self.enchant[self.itemColor[content[3]]]  # 记录五彩石

        SET_PATH = self.resourceRoot + '/Set.tab'
        for row in self.readRows(SET_PATH):
            self.setNames[row['ID']] = row['Name']
            self.set[row['ID']] = [
                (int(column.split('_')[0]), value)
                for column, value in row.items()
                if re.fullmatch(r'\d+_\d+', column) and value not in ('', '0', None)
            ]

        for row in self.readRows(self.resourceRoot + '/StrengthableAttrib.tab'):
            if row['Value1Strable'] == '1':
                self.strengthable.add(row['AttribType'])

    def load_for_replay(self, table_cache):
        """Share fully loaded lookup tables within the current desktop session."""
        if table_cache is None:
            self.LoadFromStaticData()
            return

        # Frozen builds may resolve individual resources from different directories.
        sources = []
        for name in self.RESOURCE_FILES:
            path = get_resource_path(os.path.join(self.resourceRoot, name))
            stat = os.stat(path)
            sources.append((path, stat.st_size, stat.st_mtime_ns))
        key = (type(self), self.gameEdition, tuple(sources))
        if key in table_cache:
            vars(self).update(table_cache[key])
            return

        self.data = _PackedEquipmentRows()
        self.LoadFromStaticData()
        tables = {name: getattr(self, name) for name in self.TABLE_DICTS}
        tables['strengthable'] = self.strengthable
        table_cache.clear()
        table_cache[key] = tables

    def __init__(self, gameEdition=CURRENT_GAME_EDITION, *, battle_time=0):
        self.gameEdition = CURRENT_GAME_EDITION
        # 多场复盘只共享原表。未提供战斗时间的历史数据工具沿用原始表值。
        self.useWeaponStrain10090 = (battle_time or 0) >= EQUIPMENT_10090
        self.resourceRoot = 'equip/resources/cangshengtf'
        for name in self.TABLE_DICTS:
            setattr(self, name, {})
        self.strengthable = set()
        self.unsupportedEffects = set()
        self.effects = []
