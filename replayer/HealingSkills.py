"""保留逐口得分的通道、技能与目标，同时合并同名技能供界面展示。"""
from collections import defaultdict
from replayer import Name


def protection_entries(amounts, channel):
    for key, amount in amounts.items():
        owner, skill = key if isinstance(key, tuple) else (key, channel)
        if amount > 0:
            yield owner, skill, amount


def credit_table():
    return defaultdict(lambda: defaultdict(lambda: [0., 0]))


def healing_credit_key(skill, channel):
    return skill if channel == "ordinary" else channel + "," + skill


def skill_details(credits, info, total, skill_name):
    skills, names, targets = {}, {}, {}
    for (target, skill, channel), (points, count) in credits.items():
        needle = skill.startswith(("needleFirst,", "needlePulse,"))
        if needle:
            name = "大针（首跳）" if skill.startswith("needleFirst,") else "大针（持续治疗）"
            if channel == "debt":
                name += "（清除治疗吸收）"
        elif channel == "ordinary" and skill.startswith("3,"):
            name = skill_name(skill[2:]) + "（吸血）"
        elif skill == "shield":
            name = "护盾化解（技能未确定）"
        elif skill == "mitigation":
            name = "减伤（技能未确定）"
        elif skill.startswith("2,33086,") and channel == "mitigation":
            name = "通用减伤 " + skill.split(",")[-1] + "%（父技能未确定）"
        elif channel in ("shield", "mitigation"):
            label = skill_name(skill)
            if not label or label == skill:
                label = Name.PROTECTION_INTERNAL_NAMES.get(skill) or skill
            name = label + ("（护盾化解）" if channel == "shield" else "（减伤）")
        elif channel == "debt":
            name = skill_name(skill) + "（清除治疗吸收）"
        elif channel == "healBoost":
            name = skill_name(skill) + "（受疗增益）"
        elif channel == "ziku":
            name = "自苦（负治疗）"
        elif channel == "zikuExpiry":
            name = "自苦（自然消失）"
        elif channel == "maxHpLoss":
            name = skill_name(skill) + "（上限回落截血）"
        elif channel == "directHpLoss":
            name = skill_name(skill) + "（直接扣血）"
        else:
            name = skill_name(skill)
        key = healing_credit_key(skill, channel)
        for table, label in ((skills, key), (names, name), (targets, info.getName(target))):
            entry = table.setdefault(label, {"sum": 0., "num": 0})
            entry["sum"] += points
            entry["num"] += count
        skills[key]["name"] = name
        if needle:
            skills[key]["sourceSkill"] = skill.split(',', 1)[1]
        if channel in ("mitigation", "maxHpLoss") or skill.startswith("4,"):
            skills[key]["includesEstimate"] = True
            names[name]["includesEstimate"] = True
    for table in (skills, names, targets):
        for entry in table.values():
            entry["percent"] = entry["sum"] / total if total else 0.
    return dict(skill=skills, namedSkill=names, namedTarget=targets)
