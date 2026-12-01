"""Rebuild the statistics-page categories from the bundled item templates and public loot catalogue."""

import csv
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "equip/resources/cangshengtf"
OUTPUT = ROOT / "serverFunc/resources/loot-groups.json"
TABLES = {
    5: "other.tab",
    6: "Custom_Weapon.tab",
    7: "Custom_Armor.tab",
    8: "Custom_Trinket.tab",
}
ARMOR = {"2": "上衣", "3": "帽子", "6": "腰带", "8": "下装", "9": "鞋", "10": "护腕"}
TRINKETS = {"4": "项链", "5": "戒指", "7": "腰坠"}
COSMETICS = {"11": "腰部挂件", "14": "背部挂件", "17": "面部挂件", "19": "宠物"}
TOKEN_SLOTS = {"帽": "帽子", "衣": "上衣", "腰": "腰带", "腰带": "腰带", "腕": "护腕", "护腕": "护腕", "鞋": "鞋"}
SLOT_ORDER = ("帽子", "上衣", "腰带", "护腕", "鞋")

# The order here is the order used by the browser, including slots with zero observations.
GROUPS = {
    "装备": ("主武器", "武器匣", "暗器", "帽子", "上衣", "腰带", "护腕", "下装", "鞋", "项链", "腰坠", "戒指"),
    "套装牌": SLOT_ORDER,
    "大附魔": SLOT_ORDER,
    "材料": ("神兵材料", "强化与镶嵌", "项链附魔", "腰坠附魔", "戒指附魔", "暗器附魔", "通用附魔", "生活技艺"),
    "额外掉落": ("宠物", "腰部挂件", "背部挂件", "面部挂件", "外观道具", "书籍", "侠客道具", "宝箱", "代币"),
}


def display_group(name, kind, tab, template):
    if tab == 6:
        return "装备", {"0": "主武器", "1": "暗器"}[template["SubType"]]
    if tab == 7:
        return "装备", ARMOR[template["SubType"]]
    if tab == 8:
        subtype = template["SubType"]
        if subtype in TRINKETS:
            return "装备", TRINKETS[subtype]
        return "额外掉落", COSMETICS[subtype]
    if kind == "套装牌":
        # A class-specific token and its class-agnostic box both occupy the same slot.
        piece = name.removeprefix("神兵玉匣·").split("·")[0]
        return "套装牌", TOKEN_SLOTS[piece[2:]]
    if kind == "大附魔":
        return "大附魔", TOKEN_SLOTS[name.split("·")[-1]]
    if name.startswith(("神兵玉匣·", "藏剑武器·")):
        return "装备", "武器匣"
    if name.startswith(("镇渊石·", "河清砂·")):
        slot = name.split("·")[1].split("（")[0]
        return "材料", "通用附魔" if slot == "附魔" else slot + "附魔"
    if name in ("泽天陨铁", "铸天玄晶"):
        return "材料", "神兵材料"
    if "五彩石" in name or name.startswith("五行石"):
        return "材料", "强化与镶嵌"
    if name in ("地脉玄元", "玛瑙", "猫眼石"):
        return "材料", "生活技艺"
    if name in ("法藏因地", "四十八大愿上", "四十八大愿下"):
        return "额外掉落", "书籍"
    if name.startswith("探幽宝藏·"):
        return "额外掉落", "宝箱"
    if name.startswith("云鬓脂·") or name == "帝煞玄甲":
        return "额外掉落", "外观道具"
    if template and template["_CATEGORY"] == "红尘侠影":
        return "额外掉落", "侠客道具"
    if template and template["_CATEGORY"] == "数值代币道具":
        return "额外掉落", "代币"
    raise ValueError(f"未知掉落类型 {name}")


def generate():
    catalog = json.loads((RESOURCES / "luoyang_loot.json").read_text("utf8"))
    templates = {variant["template"] for item in catalog.values() for variant in item["variants"]}
    resolved = {}
    for tab, filename in TABLES.items():
        with (RESOURCES / filename).open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE):
                key = f"{tab}/{row['ID']}"
                if key in templates:
                    resolved[key] = (tab, row)
    by_group = {category: {group: [] for group in groups} for category, groups in GROUPS.items()}
    for name, item in sorted(catalog.items()):
        matches = [resolved[v["template"]] for v in item["variants"]] or [(None, None)]
        choices = {display_group(name, item["kind"], tab, row) for tab, row in matches}
        if len(choices) != 1:
            raise ValueError(f"同名物品的模板分类不一致 {name}: {choices}")
        category, group = choices.pop()
        by_group[category][group].append(name)
    return by_group


if __name__ == "__main__":
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(generate(), ensure_ascii=False, indent=2) + "\n", encoding="utf8")
