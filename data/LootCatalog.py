"""Public item allowlist and encounter units shared by the desktop and the service."""
from collections import Counter
from functools import lru_cache
import hashlib
import json

from tools.ResourcePath import get_resource_path

SEASON_START = 1793203200  # 2026-10-29 00:00 Asia/Shanghai
LOOT_REVISION = 3  # 9.0.4 difficulty and session attribution. Unversioned uploads use revision 1.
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


def can_replace_previous(opened, items, previous_opened, previous_items):
    """Compare complete regular lists reconstructed for the same boss and difficulty."""
    if abs(opened - previous_opened) > 12 * 3600:
        return False
    current = Counter({n: q for n, q in items.items() if catalog()[n]['kind'] in REGULAR})
    previous = Counter({n: q for n, q in previous_items.items() if catalog()[n]['kind'] in REGULAR})
    shared = sum((current & previous).values())
    return 2 * shared > max(sum(current.values()), sum(previous.values()))


def battle_id(mid,boss,opened,items):
    return hashlib.sha256(encode([opened,fingerprint(mid,boss,items)])).hexdigest()


def validated_previous(mid, boss, opened, items, previous):
    """Check the previous battle's public core against the corrected battle."""
    if not isinstance(previous, dict) or set(previous) != {'battle', 'opened', 'items'}:
        raise ValueError('旧战斗标识字段有误')
    old_opened = previous['opened']
    if type(old_opened) is not int or old_opened < SEASON_START:
        raise ValueError('旧战斗时间无效')
    old_items = previous['items']
    if not isinstance(old_items, dict) or len(old_items) > 50:
        raise ValueError('旧战斗常规掉落清单无效')
    for name, quantity in old_items.items():
        if (not isinstance(name, str) or boss not in sources(name, mid) or catalog()[name]['kind'] not in REGULAR
                or type(quantity) is not int or not 1 <= quantity <= 20):
            raise ValueError('旧战斗常规掉落含有无效的物品或数量')
    required = expected(mid, boss)
    if regular_counts(old_items) != required or regular_counts(items) != required:
        raise ValueError('关联战斗的常规掉落不完整')
    old_id = battle_id(mid, boss, old_opened, old_items)
    if previous['battle'] != old_id or not can_replace_previous(opened, items, old_opened, old_items):
        raise ValueError('旧战斗标识或对应关系不一致')
    return {'battle': old_id, 'opened': old_opened, 'items': dict(old_items)}
