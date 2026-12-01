"""Rank a recorded full-fight rDPS independently of equipment-model precision."""
import math
import re
from functools import lru_cache
from pathlib import Path

from tools.Names import getGameEditionFromTime, getIDFromMap
from tools.RecordQuality import get_record_quality, parse_statistics


_UNSET = object()


def official_rdps_map(map_detail, game_edition):
    return str(game_edition) in ("161", "162") and (
        str(map_detail) in ("835", "836") or getIDFromMap(map_detail) in ("835", "836"))


def rdps_evidence(statistics):
    """Keep only facts needed for admission in the existing small quality cache."""
    overall = statistics.get("overall", {})
    skill = statistics.get("skill")
    general = skill.get("general") if isinstance(skill, dict) else None
    value = general.get("rdps") if isinstance(general, dict) else None
    if not (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0):
        return {}
    if not isinstance(overall, dict):
        return {}
    own_key = str(overall.get("mykey", ""))
    attributes = overall.get("attributeStatus", {})
    missing = attributes.get("missingEquipmentPlayers", {}) if isinstance(attributes, dict) else {}
    own = missing.get(own_key) if isinstance(missing, dict) else None
    return {"value": value, "ndps": general.get("ndps"), "key": own_key, "player": overall.get("playerID", ""),
            "ownWithoutReference": isinstance(own, dict) and own.get("hasReference") is not True}


@lru_cache(maxsize=128)
def _team_players(path, signature):
    """Read the same full-fight actor statistic used by getRdps before integer display."""
    act = parse_statistics(path.read_text(encoding="utf-8-sig"))
    players = act["act"]["rdps"]["player"]
    result = {}
    for key, row in players.items():
        damage = row.get("dps")
        if isinstance(damage, (int, float)) and not isinstance(damage, bool) and math.isfinite(damage):
            external = any(name != "自身伤害" and item.get("sum", 0) > 0
                           for name, item in row.get("namedSource", {}).items() if isinstance(item, dict))
            result[key] = (row.get("name"), damage, external)
    stat = path.stat()
    if signature != (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns):
        raise ValueError("Changed team statistics")
    return result


def _team_evidence(facts, battle_id):
    if not isinstance(battle_id, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", battle_id):
        return None
    path = Path("database/ActorStat", battle_id).resolve()
    try:
        stat = path.stat()
        players = _team_players(path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        row = players.get(facts["key"])
        if row and row[0] == facts["player"] and row[1] > 0 and int(row[1]) == facts["value"]:
            return row
    except (OSError, AttributeError, ValueError, TypeError, SyntaxError, KeyError, RecursionError):
        pass
    return None


def missing_healer_rdps(statistics):
    """The affected older client looked up personal damage in its healing table."""
    if not isinstance(statistics, dict):
        return False
    facts = rdps_evidence(statistics)
    if (facts.get("value") != 0 or isinstance(facts.get("ndps"), bool) or facts.get("ndps") != 0
            or not facts["player"] or not facts["key"]):
        return False
    healer = statistics.get("healer")
    table = healer.get("table") if isinstance(healer, dict) else None
    return isinstance(table, list) and all(isinstance(row, dict) and row.get("name") != facts["player"]
                                           for row in table)


def recover_healer_rdps(statistics, battle_id, *, team_identity):
    """Return a verified positive buff-only rDPS for the missing-healer-row defect."""
    if not missing_healer_rdps(statistics) or not team_identity:
        return None
    if not isinstance(battle_id, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", battle_id):
        return None
    overall = statistics["overall"]
    map_detail, boss, started, edition = team_identity
    map_id = str(map_detail) if str(map_detail) in ("835","836") else getIDFromMap(map_detail)
    if (getIDFromMap(overall.get("map")) != map_id or not isinstance(started, int)
            or not official_rdps_map(map_id, getGameEditionFromTime(map_id, started))
            or overall.get("boss") != boss or overall.get("battleTime") != started):
        return None
    replay_editions = {f"{name}复盘pro v{edition}" for name in ("奶毒","灵素","奶秀","奶花","奶歌")}
    if overall.get("edition") not in replay_editions:
        return None
    try:
        actor = parse_statistics(Path("database/ActorStat", battle_id).read_text(encoding="utf-8-sig"))["act"]
        key = str(overall["mykey"])
        row = actor["rdps"]["player"][key]
        if key in actor["ndps"]["player"] or row.get("name") != overall["playerID"]:
            return None
        amount = row["dps"]
        if not isinstance(amount,(int,float)) or isinstance(amount,bool) or not math.isfinite(amount) or int(amount) < 1:
            return None
        gains = [name for name,item in row["namedSkill"].items() if item["sum"] > 0]
        if gains and all(name.endswith("(增益)") for name in gains):
            return int(amount)
    except (OSError, AttributeError, ValueError, TypeError, SyntaxError, KeyError, RecursionError):
        pass
    return None


def ranking_quality(statistics, map_detail, game_edition, *, stored_rdps=_UNSET, quality=None,
                    evidence=None, battle_id=None):
    """Return a display/sampling decision without changing source quality or reupload priority."""
    source = quality if quality is not None else get_record_quality(statistics)
    if not official_rdps_map(map_detail, game_edition):
        return source
    facts = rdps_evidence(statistics) if evidence is None else evidence
    value = facts.get("value")
    status = source["status"]
    eligible = (value is not None and (stored_rdps is _UNSET or stored_rdps == value)
                and status != "unavailable" and not source.get("targetProfileUnavailable")
                and not source.get("referenceUnavailable"))
    partial = (source.get("unresolvedTargets") or source.get("equipmentErrors")
               or source.get("unparsedAttributes") or source.get("staticAttributes") in ("missing", "partial")
               or facts.get("ownWithoutReference"))
    if eligible and (value == 0 or partial):
        team = _team_evidence(facts, battle_id)
        ndps = facts.get("ndps")
        attributed = isinstance(ndps, (int, float)) and not isinstance(ndps, bool) and math.isfinite(ndps) and ndps != value
        eligible = team is not None and (not partial or attributed or team[2])
    if not eligible:
        basis = "unavailable"
    elif source["precise"]:
        basis = "verified"
    elif partial:
        basis = "partial_attribution"
    elif source["estimated"] or source["missingEquipmentPlayerCount"]:
        basis = "estimated_equipment"
    elif source.get("unmodeledEffects"):
        basis = "unmodeled_effects"
    else:
        basis = "reported"
    result = {**source, "rankEligible": {**source["rankEligible"], "rdps": eligible},
              "rdpsRankBasis": basis}
    if eligible and not source["precise"]:
        result["rdpsRanking"] = "computed"
    return result
