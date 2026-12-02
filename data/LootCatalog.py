"""Public item allowlist and encounter units shared by the desktop and the service."""
from collections import Counter
from functools import lru_cache
import hashlib
import json

from tools.ResourcePath import get_resource_path

SEASON_START = 1793203200  # 2026-10-29 00:00 Asia/Shanghai
LOOT_REVISION = 2  # 9.0.3 attribution rules. Unversioned uploads use revision 1.
MAPS = {828:'10人普通洛阳之战', 835:'25人普通洛阳之战', 836:'25人英雄洛阳之战'}
BOSSES = ('突利和顺', '田承嗣', '伊曼双子', '阿史那承庆', '史朝义')
REGULAR = ('装备','套装牌','大附魔')


@lru_cache(maxsize=1)
def catalog():
    with open(get_resource_path('equip/resources/cangshengtf/luoyang_loot.json'),encoding='utf8') as f:
        return json.load(f)


def sources(name,mid):
    return catalog().get(name,{}).get('sources',{}).get(str(mid),[])


def expected(mid,boss):
    return dict(zip(REGULAR, ((2 if boss<=3 else 3,0,1) if mid==828 else (4,3,int(mid==835)))))


def regular_counts(items):
    counts=Counter(dict.fromkeys(REGULAR,0))
    for name,qty in items.items():
        kind=catalog()[name]['kind']
        if kind in REGULAR:
            counts[kind]+=qty
    return counts


def encode(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf8')


def fingerprint(mid,boss,items):
    core={n:q for n,q in items.items() if catalog()[n]['kind'] in REGULAR}
    return hashlib.sha256(encode([mid,boss,core])).hexdigest()


def battle_id(mid,boss,opened,items):
    return hashlib.sha256(encode([opened,fingerprint(mid,boss,items)])).hexdigest()
