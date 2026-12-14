"""Public item allowlist and encounter units shared by the desktop and the service."""
from collections import Counter
from functools import lru_cache
import hashlib
import json

from tools.Names import LUOYANG_FIRST_NERF
from tools.ResourcePath import get_resource_path

SEASON_START = 1793203200  # 2026-10-29 00:00 Asia/Shanghai
LOOT_REVISION = 4  # 9.1.0 distribution batches. Unversioned uploads use revision 1.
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


def can_replace_previous(opened, items, previous_opened, previous_items, *, mid=None, boss=None, revision=LOOT_REVISION):
    """Compare complete regular lists reconstructed for the same boss and difficulty."""
    if abs(opened - previous_opened) > 12 * 3600:
        return False
    current = Counter({n: q for n, q in items.items() if catalog()[n]['kind'] in REGULAR})
    previous = Counter({n: q for n, q in previous_items.items() if catalog()[n]['kind'] in REGULAR})
    shared = sum((current & previous).values())
    current_size, previous_size = sum(current.values()), sum(previous.values())
    if 2 * shared > max(current_size, previous_size):
        return True
    # Removing a stage-chest ranged item and correcting the last slot can
    # replace two of the four 10-player final-boss drops. Keep the exact
    # original timestamp mandatory for this exception, not the 12 h window.
    return (revision >= 4 and mid == 828 and boss == 5 and opened == previous_opened >= LUOYANG_FIRST_NERF
            and current_size == previous_size == 4 and shared == 2
            and sum(q for n, q in (previous - current).items() if catalog()[n]['ranged']) == 1)


def battle_id(mid,boss,opened,items):
    return hashlib.sha256(encode([opened,fingerprint(mid,boss,items)])).hexdigest()


def validated_previous(mid, boss, opened, items, previous, *, revision=LOOT_REVISION):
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
    if previous['battle'] != old_id or not can_replace_previous(
            opened, items, old_opened, old_items, mid=mid, boss=boss, revision=revision):
        raise ValueError('旧战斗标识或对应关系不一致')
    return {'battle': old_id, 'opened': old_opened, 'items': dict(old_items)}
