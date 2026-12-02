"""Build the shipped public Luoyang loot catalogue from an unpacked official client.

Usage: python -m tools.BuildLootCatalog PATH_TO_UNPACK_RESULT PATH_TO_SKILLEVENT_TXT
The input is static game data. No recordings, chat databases or role directories are read.
"""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
import re

from tools.Attribute import ATTRIB_TYPE


BOSSES = ('突利和顺', '田承嗣', '伊曼双子', '阿史那承庆', '史朝义')
MAPS = (828, 835, 836)
RESOURCE = Path(__file__).resolve().parents[1] / 'equip/resources/cangshengtf'
MENU = re.compile(r'\[1\] = (\d+),\s*\[2\] = (\d+),\s*\[3\] = (\d+),\s*\[4\] = "([^"]+)"')


def table(path, encoding='gb18030'):
    with path.open(encoding=encoding, newline='') as f:
        yield from csv.DictReader(f, delimiter='\t', quoting=csv.QUOTE_NONE)


def category(name, tab, subtype):
    if name.startswith(('苍黎', '元元', '神兵玉匣·苍黎', '神兵玉匣·元元')) and tab==5:
        return '套装牌'
    if name.startswith(('神兵玉匣·', '藏剑武器·')) or tab in (6,7) or tab==8 and subtype in ('4','5','7'):
        return '装备'
    if name.startswith(('定尘血玉','定尘血石')):
        return '大附魔'
    if tab==8 or name in ('法藏因地','四十八大愿上','四十八大愿下'):
        return '额外掉落'
    return '材料'


def clean_text(text):
    return ' '.join(text.replace('\\n', ' ').replace('\\', ' ').split())


def display_text(raw):
    return [clean_text(s) for s in re.findall(r'text="([^"]+)"', raw) if clean_text(s)]


def attribute(key, value):
    weapon = {'DamageBase': '基础伤害', 'DamageRand': '浮动伤害', 'AttackSpeedBase': '攻击间隔（帧）'}
    for prefix, school in (('atMeleeWeapon', '近战'), ('atRangeWeapon', '远程')):
        if key.startswith(prefix) and key[len(prefix):] in weapon:
            return f'{school}{weapon[key[len(prefix):]]} +{value}'
    special = {'atMagicShield': '内功防御', 'atActiveThreatCoefficient': '威胁系数'}
    name = special.get(key) or ATTRIB_TYPE.get(key, [key])[0]
    for prefix, school in (('SolarAndLunar','阴阳内功'), ('Physics','外功'), ('Solar','阳性'),
                           ('Lunar','阴性'), ('Neutral','混元'), ('Poison','毒性'), ('AllType','全'), ('Magic','内功')):
        if key.startswith('at' + prefix):
            if name == key:
                name = {'AttackPowerBase':'攻击', 'CriticalStrike':'会心'}.get(key[2+len(prefix):], key)
            if key not in special:
                name = school + name
            break
    return f'{name} +{value}'


def equipment_summary(row, magic_keys):
    """Auction-style main attribute, equipment traits and rolled secondary stats."""
    main = '套装' if row['SetID'] not in ('', '0') else row['MagicKind']
    labels = [main]
    if '精简' in row['MagicType'] or row['BelongSchool'] == '精简':
        labels.append('精简')
    if 'atSkillEventHandler' in magic_keys or row['SkillID'] not in ('', '0'):
        labels.append('特效')
    secondary = []
    for key in magic_keys:
        stat = ATTRIB_TYPE.get(key, [''])[0]
        if stat == '防御':
            stat = '外防' if key == 'atPhysicsShieldBase' else '内防'
        elif stat == '会心效果':
            stat = '会效'
        if stat in ('会心', '会效', '破防', '无双', '破招', '加速', '外防', '内防', '闪避', '招架', '御劲', '拆招'):
            if stat not in secondary:
                secondary.append(stat)
    if not secondary and main == '治疗':
        secondary.append('纯疗')
    return ' '.join(labels + secondary)


def generate(root, event_file):
    menu=root/'ui/Scheme/Case'
    sources=defaultdict(lambda:defaultdict(set))
    def add(key, mid, boss):
        if mid in MAPS:
            boss='伊曼双子' if boss.startswith('伊曼') else boss
            if boss in BOSSES:
                sources[key][str(mid)].add(BOSSES.index(boss)+1)
    book_names={3496:'法藏因地',3497:'四十八大愿上',3498:'四十八大愿下'}
    for mid in MAPS:
        raw=(menu/f'DungeonBossItem/MapID{mid}.lua').read_text(encoding='gb18030')
        for tab,idx,variant,boss in MENU.findall(raw):
            key=int(tab),int(idx)
            if key==(5,8029) and int(variant) in book_names:
                key=(5,8029,int(variant))
            add(key,mid,boss)
    indices={(int(x['MapID']),int(x['BossIndex'])):x['BOSS'] for x in table(menu/'cyclopaedia/DungeonBoss.txt') if x['MapID'].isdigit() and x['BossIndex'].isdigit()}
    for tab in (5,6,7,8):
        for row in table(menu/f'ItemSourceList_{tab}.txt'):
            if row['ItemIndex'].isdigit():
                for mid,idx in re.findall(r'(\d+)-(\d+)',row['SourceBoss']):
                    add((tab,int(row['ItemIndex'])),int(mid),indices.get((int(mid),int(idx)),''))
    for row in table(menu/'cyclopaedia/DungeonDrop.txt'):
        if row['BelongMapID'].isdigit() and row['TabType'].isdigit() and row['ID'].isdigit():
            for b in row['Get_Desc'].removeprefix('{[').removesuffix(']}').split(','):
                add((int(row['TabType']),int(row['ID'])),int(row['BelongMapID']),b)
    attrib={r['ID']:r for r in table(RESOURCE/'attrib.tab','utf8')}
    enchants={r['ID']:r['AttriName'] for r in table(RESOURCE/'enchant.tab','utf8')}
    event_text = {}
    for row in table(event_file, 'utf-8-sig'):
        if row['IsMobile'] != '1' and row['Desc']:
            event_text[row['ID']] = display_text(row['Desc'])
    wanted=defaultdict(list); result={}
    for tab,file in ((5,'Other'),(6,'Custom_Weapon'),(7,'Custom_Armor'),(8,'Custom_Trinket')):
        for row in table(root/f'settings/item/{file}.tab'):
            if not row['ID'].isdigit():continue
            key=tab,int(row['ID']); name=row['Name']
            if key not in sources or not name or name=='书':continue
            record=result.setdefault(name,{'kind':category(name,tab,row['SubType']), 'ranged':tab==6 and row['SubType']=='1','sources':{},'variants':[]})
            for mid,bs in sources[key].items():
                record['sources'][mid]=sorted(set(record['sources'].get(mid,[]))|bs)
            stats=[]; special=[]; magic_keys=[]
            for i in range(1,7):
                k=row.get(f'Base{i}Type');val=row.get(f'Base{i}Min')
                if k and k!='atInvalid' and val and val!='0':stats.append(attribute(k,val))
            for i in range(1,17):
                a=attrib.get(row.get(f'Magic{i}Type'))
                if not a or a['ModifyType']=='atInvalid':continue
                k=a['ModifyType'];v=a['Param1Min']
                magic_keys.append(k)
                if k == 'atSkillEventHandler':
                    special.extend(event_text.get(v) or [f'装备触发效果（编号 {v}，客户端未给出说明）'])
                else:stats.append(attribute(k,v))
            variant={'template':f'{tab}/{key[1]}','maps':sorted(map(int,sources[key])),
                     'level':row.get('Level',''), 'quality':row.get('Quality',''),
                     'attributes':stats,'effects':special,'description':[]}
            if record['kind'] == '装备' and tab != 5:
                variant['summary'] = equipment_summary(row, magic_keys)
            if row.get('SkillID','') not in ('','0'):
                variant['effects'].append(f"使用技能 {row['SkillID']} · 等级 {row.get('SkillLevel','')}")
            record['variants'].append(variant);wanted[row['UiID']].append(variant)
    for row in table(menu/'item.txt'):
        if row['ItemID'] not in wanted:continue
        for text,font in re.findall(r'text="([^"]*)"([^>]*?)(?:/>|</text>|>)',row['Desc']):
            text=clean_text(re.sub(r'<ENCHANT (\d+)>',lambda m:enchants.get(m[1],m[0]),text))
            if not text:continue
            for v in wanted[row['ItemID']]:
                target='effects' if text.startswith(('装备：','使用：','使用技能：')) else 'description'
                if text not in v[target]:v[target].append(text)
                if text.startswith(('使用：','使用技能：')):
                    v['effects']=[e for e in v['effects'] if not e.startswith('使用技能 ')]
    for code,name in book_names.items():
        result[name]={'kind':'额外掉落','ranged':False,'sources':{mid:sorted(bs) for mid,bs in sources[5,8029,code].items()},'variants':[]}
    # This in-game display name is observed on the normal 25-player final boss.
    result.setdefault('神兵玉匣·普通洛阳之战·招',{'kind':'装备','ranged':False,'sources':{'835':[5]},'variants':[],
                                               'summary':'武器兑换'})
    for name, item in result.items():
        if item['kind'] != '装备':
            continue
        for variant in item['variants']:
            if variant['template'].startswith('5/'):
                grade = re.search(r'(\d+品)(特效武器|武器)', ' '.join(variant['description']))
                variant['summary'] = ' '.join(grade.groups()) if grade else (
                    '藏剑 轻剑 重剑' if name.startswith('藏剑武器·') else '武器兑换')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('event_file',type=Path,help='UTF-8 客户端 skillevent.txt')
    args=parser.parse_args()
    catalog=generate(args.root,args.event_file)
    (RESOURCE/'luoyang_loot.json').write_text(json.dumps(catalog,ensure_ascii=False,sort_keys=True,separators=(',',':')),encoding='utf8')
