"""按地图难度和首领冻结的 tHPS 半衰期（秒）。实战复盘只读配置。"""
from tools.Names import MAP_TRADITIONAL, getIDFromMap, getNickToBoss


RAID_SHARE = 0.2
# 第 7 版统一已确认自苦清债、负值和返还的换算率，并区分未确认的吸收来源。
THPS_MODEL_REVISION = 7
# 洛阳之战正式服初版依据见 docs/9.0/tHPS洛阳实战初始参数.md。
HALF_LIFE_SECONDS = {
    "828": {"突利和顺": 35, "田承嗣": 40, "伊曼双子": 45, "阿史那承庆": 45, "史朝义": 50},
    "835": {"突利和顺": 50, "田承嗣": 25, "伊曼双子": 55, "阿史那承庆": 8, "史朝义": 20},
    "836": {"突利和顺": 50, "田承嗣": 10, "伊曼双子": 15, "阿史那承庆": 8, "史朝义": 11},
}


def get_thps_config(map_detail, boss):
    """返回该难度和首领的固定参数。没有校准的遭遇返回 None。"""
    map_name = MAP_TRADITIONAL.get(map_detail, map_detail)
    map_id = str(map_name)
    if map_id not in HALF_LIFE_SECONDS:
        map_id = getIDFromMap(map_name)
    seconds_by_boss = HALF_LIFE_SECONDS.get(map_id)
    if seconds_by_boss is None:
        return None
    boss = {"伊曼雙子": "伊曼双子", "阿史那承慶": "阿史那承庆"}.get(boss, boss)
    seconds = seconds_by_boss.get(getNickToBoss(boss, map_id))
    if seconds is None:
        return None
    return {"halfLifeSeconds": seconds, "share": 1.0 if map_id == "828" else RAID_SHARE}
